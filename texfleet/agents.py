"""AI agents: drive the coding-agent CLIs installed on this machine to revise LaTeX.

texfleet never talks to a model API itself. It runs the agent CLI the user already installed and
signed in to (Claude Code, Codex, opencode) in its non-interactive JSON mode, in the paper's
directory, on the machine where the paper lives:

    claude -p --output-format stream-json ...      [--resume <session>]
    codex exec --json ...                          (codex exec resume <session>)
    opencode run --format json ...                 [--session <session>]

Two ways to ask:

  quick     one-off call with the passage and a little surrounding text; no session is kept.
  session   a long-running conversation per paper and agent. The first turn sends the whole paper
            (main file and every \\input file, in reading order) plus the author's notes file;
            later turns resume the same conversation and send only the files that changed since
            the agent last saw them. texfleet records which version of each file the agent has
            seen, which is what the UI shows as the session's context.

The session is the agent's own: `claude --resume <id>`, `codex resume <id>` or
`opencode -s <id>` continue it in a terminal.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid

from texfleet import latex
from texfleet.config import path_in_home, read_json, write_json
from texfleet.files import version_of

JOB_TIMEOUT = 20 * 60
MAX_PAPER_CHARS = 1_500_000        # larger papers are not sent whole
MAX_JOBS = 60
NOTES_NAME = ".texfleet-notes.md"
NOTES_TEMPLATE = """\
<!-- Notes for the AI. texfleet sends this file to the agent at the start of every paper session.
     Write what it should always keep in mind; these comment lines are not sent. -->

Venue and page limit:

Terminology (use / avoid):

Style:
"""

# id, display name, executable
KNOWN = (("claude", "Claude Code", "claude"), ("codex", "Codex", "codex"), ("opencode", "opencode", "opencode"))

# Agent CLIs are often installed outside the PATH of a non-interactive ssh shell.
EXTRA_DIRS = ("~/.local/bin", "~/.claude/local", "~/.npm-global/bin", "~/.opencode/bin", "~/.bun/bin",
              "~/.volta/bin", "~/.cargo/bin", "~/bin", "/opt/homebrew/bin", "/usr/local/bin")


class AiError(Exception):
    def __init__(self, status: int, msg: str) -> None:
        super().__init__(msg)
        self.status = status
        self.msg = msg


def search_dirs() -> list:
    dirs = [os.path.expanduser(d) for d in EXTRA_DIRS]
    dirs += sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin")), reverse=True)
    return [d for d in dirs if os.path.isdir(d)]


def find_executable(name: str, override: str = "") -> str:
    if override:
        p = os.path.expanduser(override)
        return p if os.path.isfile(p) and os.access(p, os.X_OK) else ""
    p = shutil.which(name)
    if p:
        return p
    for d in search_dirs():
        c = os.path.join(d, name)
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""


def agent_env(exe: str) -> dict:
    env = dict(os.environ)
    # npm-installed CLIs need `node` next to them on PATH.
    extra = [os.path.dirname(exe)] + search_dirs()
    env["PATH"] = os.pathsep.join(dict.fromkeys(extra + env.get("PATH", "").split(os.pathsep)))
    env.setdefault("NO_COLOR", "1")
    return env


# ---------------------------------------------------------------- prompts

ROLE = ("You are helping the author revise an academic paper written in LaTeX. The author works in "
        "texfleet, a LaTeX editor, and sends you passages or tasks from it.")

EDIT_RULES = """\
Reply with the revised passage only, inside a single fenced block that starts with ```latex. After the
block you may add at most three short bullet points about the most important changes.
- Keep LaTeX commands, \\label, \\cite, \\ref and math intact unless the instruction says otherwise.
- Keep the passage's language, and keep its line breaks where the text did not change.
- Do not edit any files."""

ASK_RULES = "Answer concisely, in the language the author used. Do not edit any files."

REVIEW_RULES = """\
Go through the section paragraph by paragraph. For each paragraph that clearly benefits from the
instruction, suggest one edit; skip paragraphs that are already good. Use the line numbers shown:

<edit file="FILE" lines="FIRST-LAST">
the new text for those whole lines, without line numbers
<why>one short sentence on what changed and why</why>
</edit>

- An edit replaces whole lines: usually one paragraph, or a few sentences of one.
- Keep LaTeX commands, \\label, \\cite, \\ref, math, figures and tables intact unless the instruction
  says otherwise, and keep the language of the text.
- Keep the whole paper in mind: terminology, notation and claims must stay consistent with it.
- After the edits, add <summary>one or two sentences about the section</summary>.
- Do not edit any files."""

TASK_RULES = """\
Make the change by editing the files directly, in the current directory. Keep the edits focused on
the task. Do not run LaTeX: texfleet rebuilds the PDF when files change. When you are done, list the
files you changed and summarize the changes in a few bullet points."""


def file_block(path: str, base: str, text: str) -> str:
    return f'<file path="{os.path.relpath(path, base)}">\n{text}\n</file>'


def strip_notes(text: str) -> str:
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    template = re.sub(r"<!--.*?-->", "", NOTES_TEMPLATE, flags=re.S)
    labels = {ln.strip() for ln in template.splitlines() if ln.strip()}
    if all(ln.strip() in labels for ln in text.splitlines() if ln.strip()):
        return ""     # still the untouched template
    return text


def read_notes(main: str) -> str:
    try:
        with open(os.path.join(os.path.dirname(main), NOTES_NAME), encoding="utf-8") as f:
            return strip_notes(f.read())
    except OSError:
        return ""


def paper_files(main: str) -> list:
    return latex.outline(main)["files"]


def current_versions(paths) -> dict:
    out = {}
    for p in paths:
        try:
            out[p] = version_of(os.stat(p))
        except OSError:
            out[p] = None
    return out


def read_file(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def section_at(main: str, file: str, line: int) -> str:
    """Title of the section a source line belongs to (approximate: same file only)."""
    title = ""
    try:
        items = latex.outline(main)["items"]
    except OSError:
        return ""
    for it in items:
        if it["file"] == file and it["line"] <= line:
            title = it["title"]
    return title


def task_prompt(req: dict, main: str, quick: bool) -> str:
    action = req["action"]
    base = os.path.dirname(main) if main else req["cwd"]
    instr = (req.get("instruction") or "").strip()
    parts = []
    if req.get("file"):
        where = os.path.relpath(req["file"], base)
        if req.get("line_from"):
            where += f", lines {req['line_from']}-{req.get('line_to') or req['line_from']}"
        sec = section_at(main, req["file"], req.get("line_from") or 1) if main else ""
        if sec:
            where += f' (section "{sec}")'
    else:
        where = ""
    if action == "review":
        rv = req["_review"]
        parts.append(f'Review the {rv["kind"]} "{rv["title"]}" (below, with line numbers).\n'
                     f"Instruction: {instr or 'Polish the writing: clarity, flow and grammar.'}")
        parts.append(REVIEW_RULES)
        parts.append(rv["numbered"])
        return "\n\n".join(parts)
    if action == "edit":
        parts.append(f"Revise the passage below from {where}.\nInstruction: {instr or 'Polish the writing.'}")
        parts.append(EDIT_RULES)
    elif action == "ask":
        parts.append(f"Question about {'the passage below from ' + where if req.get('selection') else 'the paper'}:"
                     f"\n{instr}")
        parts.append(ASK_RULES)
    else:
        parts.append(f"Task: {instr}" + (f"\nLocation: {where}" if where else ""))
        if req.get("log"):
            parts.append("Relevant lines of the LaTeX log:\n<log>\n" + req["log"][-4000:] + "\n</log>")
        parts.append(TASK_RULES)
    if quick and (req.get("before") or req.get("after")):
        parts.append("Surrounding text, for reference only (do not revise it):\n"
                     f"<before>\n{req.get('before', '')}\n</before>\n<after>\n{req.get('after', '')}\n</after>")
    if req.get("selection"):
        parts.append(f"<passage>\n{req['selection']}\n</passage>")
    return "\n\n".join(parts)


MAX_SECTION_CHARS = 150_000


def prepare_review(main: str, file: str, line: int) -> dict:
    """The section at file:line with its lines numbered, plus a snapshot of those lines."""
    try:
        sec = latex.section_spans(main, file, line)
    except ValueError as e:
        raise AiError(400, str(e))
    base = os.path.dirname(main)
    cache, snap, blocks, total = {}, {}, [], 0
    for sp in sec["spans"]:
        f = sp["file"]
        if f not in cache:
            cache[f] = read_file(f).split("\n")
        lines = cache[f][sp["line_from"] - 1:sp["line_to"]]
        snap.setdefault(f, {}).update({sp["line_from"] + i: t for i, t in enumerate(lines)})
        total += sum(len(t) for t in lines)
        width = len(str(sp["line_to"]))
        body = "\n".join(f"{sp['line_from'] + i:>{width}}| {t}" for i, t in enumerate(lines))
        blocks.append(f'<lines file="{os.path.relpath(f, base)}" from="{sp["line_from"]}" '
                      f'to="{sp["line_to"]}">\n{body}\n</lines>')
    if total > MAX_SECTION_CHARS:
        raise AiError(413, f'"{sec["title"]}" is too long to review at once ({total:,} characters): '
                           "review its subsections instead")
    sec["numbered"] = "\n".join(blocks)
    sec["snapshot"] = snap
    sec["base"] = base
    return sec


EDIT_BLOCK = re.compile(r'<edit\s+file="([^"]+)"\s+lines="(\d+)(?:\s*-\s*(\d+))?"\s*>(.*?)</edit>'
                        r'(?:\s*<why>(.*?)</why>)?', re.S)


def parse_review(text: str, rv: dict):
    """The <edit> blocks of a review answer, checked against the lines that were sent."""
    snap, base = rv["snapshot"], rv["base"]
    edits, taken = [], {}
    for m in EDIT_BLOCK.finditer(text):
        f = os.path.normpath(os.path.join(base, m.group(1)))
        a = int(m.group(2))
        b = int(m.group(3) or a)
        lines = snap.get(f, {})
        if b < a or not all(n in lines for n in range(a, b + 1)):
            continue
        if any(n in taken.get(f, set()) for n in range(a, b + 1)):
            continue    # overlaps an earlier edit
        body = m.group(4)
        why = re.search(r"<why>(.*?)</why>", body, re.S)
        why = why.group(1) if why else (m.group(5) or "")
        body = re.sub(r"<why>.*?</why>", "", body, flags=re.S)
        body = re.sub(r"^\s*```[a-z]*\s*\n|\n\s*```\s*$", "", body.strip("\n"))
        body = body.strip("\n")
        original = "\n".join(lines[n] for n in range(a, b + 1))
        if body.strip() == original.strip():
            continue
        taken.setdefault(f, set()).update(range(a, b + 1))
        edits.append({"file": f, "line_from": a, "line_to": b, "original": original,
                      "revised": body, "why": why.strip()})
    summary = re.search(r"<summary>(.*?)</summary>", text, re.S)
    edits.sort(key=lambda e: (rv["order"].get(e["file"], 0), e["line_from"]))
    return edits, summary.group(1).strip() if summary else ""


def extract_latex(text: str):
    """Split an agent's answer into (revised passage, remarks)."""
    blocks = list(re.finditer(r"```[ \t]*(?:latex|tex)?[ \t]*\n(.*?)\n?```", text, re.S))
    if not blocks:
        return text.strip(), ""
    m = max(blocks, key=lambda b: len(b.group(1)))
    remarks = (text[:m.start()] + text[m.end():]).strip()
    return m.group(1), remarks


# ---------------------------------------------------------------- adapters

class Adapter:
    id = ""
    name = ""
    exe_name = ""

    def __init__(self, exe: str, opts: dict) -> None:
        self.exe = exe
        self.opts = opts or {}

    def argv(self, job) -> list:
        raise NotImplementedError

    def parse(self, ev: dict, job) -> None:
        raise NotImplementedError

    def resume_command(self, sid: str, cwd: str) -> str:
        return ""

    def extra_args(self) -> list:
        return [str(a) for a in self.opts.get("args", [])]


class Claude(Adapter):
    id, name, exe_name = "claude", "Claude Code", "claude"

    def argv(self, job) -> list:
        a = [self.exe, "-p", "--output-format", "stream-json", "--verbose", "--strict-mcp-config"]
        if job.action == "task":
            a += ["--tools", "Read,Grep,Glob,Edit,Write", "--permission-mode", "acceptEdits"]
        else:
            a += ["--tools", "Read,Grep,Glob"]
        if job.resume:
            a += ["--resume", job.resume]
        elif job.mode == "quick":
            a += ["--no-session-persistence"]
        if job.system:
            a += ["--append-system-prompt", job.system]
        if self.opts.get("model"):
            a += ["--model", str(self.opts["model"])]
        return a + self.extra_args()

    def parse(self, ev: dict, job) -> None:
        t = ev.get("type")
        if ev.get("session_id") and job.mode == "session":
            job.session_id = ev["session_id"]
        if t == "system" and ev.get("subtype") == "compact_boundary":
            job.compacted = True
            job.add("info", "The agent compacted the conversation: older context is now a summary.")
        elif t == "assistant":
            msg = ev.get("message") or {}
            u = msg.get("usage") or {}
            if u:
                job.context_tokens = (u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0)
                                      + u.get("cache_creation_input_tokens", 0))
            for c in msg.get("content") or []:
                if c.get("type") == "text" and c.get("text", "").strip():
                    job.add("text", c["text"])
                elif c.get("type") == "tool_use":
                    job.add_tool(c.get("name", "tool"), c.get("input") or {})
        elif t == "rate_limit_event":
            info = (ev.get("rate_limit_info") or {}).get("unifiedWindows") or {}
            job.limits = {k: round(100 * (v.get("utilization") or 0)) for k, v in info.items()
                          if isinstance(v, dict)}
        elif t == "result":
            if ev.get("is_error"):
                job.fail(ev.get("result") or ev.get("subtype") or "the agent reported an error")
            else:
                job.answer = ev.get("result") or job.answer
            usage = ev.get("modelUsage") or ev.get("model_usage_since_last_result") or {}
            for mu in usage.values():
                if isinstance(mu, dict) and mu.get("contextWindow"):
                    job.context_window = mu["contextWindow"]

    def resume_command(self, sid, cwd):
        return f"cd {shell_quote(cwd)} && {os.path.basename(self.exe)} --resume {sid}"


class Codex(Adapter):
    id, name, exe_name = "codex", "Codex", "codex"

    def argv(self, job) -> list:
        # Writing needs Codex's Linux sandbox (bubblewrap / user namespaces). Where that cannot run,
        # the user can set {"ai": {"agents": {"codex": {"sandbox": "danger-full-access"}}}}.
        sandbox = str(self.opts.get("sandbox") or "workspace-write") if job.action == "task" else "read-only"
        a = [self.exe, "exec"]
        if job.resume:
            a += ["resume", job.resume]
        a += ["--json", "--skip-git-repo-check", "-c", f'sandbox_mode="{sandbox}"']
        if job.mode == "quick":
            a += ["--ephemeral"]
        if self.opts.get("model"):
            a += ["-m", str(self.opts["model"])]
        return a + self.extra_args() + ["-"]

    def parse(self, ev: dict, job) -> None:
        t = ev.get("type")
        if t == "thread.started" and job.mode == "session":
            job.session_id = ev.get("thread_id") or job.session_id
        elif t in ("item.completed", "item.started"):
            it = ev.get("item") or {}
            kind = it.get("type")
            if kind == "agent_message" and t == "item.completed":
                job.answer = it.get("text", "")
                job.add("text", job.answer)
            elif kind == "command_execution" and t == "item.started":
                job.requests += 1
                job.add("tool", "$ " + str(it.get("command", ""))[:300])
            elif kind == "file_change" and t == "item.completed":
                job.requests += 1
                if it.get("status") == "failed":
                    job.add("error", SANDBOX_HINT)
                    return
                for ch in it.get("changes") or []:
                    job.add_tool("Edit", {"file_path": ch.get("path", "")})
            elif kind == "error":
                job.add("error", it.get("message", "error"))
        elif t == "turn.completed":
            # Codex reports input tokens summed over every model request of the thread: the
            # growth during this turn, per request, approximates the current context size.
            cum = (ev.get("usage") or {}).get("input_tokens") or 0
            if cum:
                job.cum_input = cum
                job.context_tokens = max(0, cum - job.prev_cum) // max(1, job.requests)
        elif t in ("turn.failed", "error"):
            err = ev.get("error") or {}
            job.fail(err.get("message") if isinstance(err, dict) else str(ev.get("message") or err))

    def resume_command(self, sid, cwd):
        return f"cd {shell_quote(cwd)} && {os.path.basename(self.exe)} resume {sid}"


class OpenCode(Adapter):
    id, name, exe_name = "opencode", "opencode", "opencode"

    def argv(self, job) -> list:
        a = [self.exe, "run", "--format", "json"]
        if job.resume:
            a += ["--session", job.resume]
        a += ["--auto"] if job.action == "task" else ["--agent", "plan"]
        if self.opts.get("model"):
            a += ["--model", str(self.opts["model"])]
        return a + self.extra_args()

    def parse(self, ev: dict, job) -> None:
        if ev.get("sessionID") and job.mode == "session":
            job.session_id = ev["sessionID"]
        part = ev.get("part") or {}
        t = ev.get("type")
        if t == "text" and part.get("text", "").strip():
            mid = part.get("messageID")
            if mid != job._last_msg:
                job._last_msg = mid
                job.answer = ""
            job.answer += part["text"]
            job.add("text", part["text"])
        elif t == "tool_use":
            st = part.get("state") or {}
            job.add_tool(part.get("tool", "tool"), st.get("input") or {})
        elif t == "step_finish":
            tok = part.get("tokens") or {}
            cache = tok.get("cache") or {}
            n = (tok.get("input") or 0) + (cache.get("read") or 0) + (cache.get("write") or 0)
            if n:
                job.context_tokens = n
        elif t == "error":
            err = ev.get("error") or {}
            data = err.get("data") if isinstance(err, dict) else None
            job.fail((data or {}).get("message") if isinstance(data, dict) else str(err))

    def resume_command(self, sid, cwd):
        return f"cd {shell_quote(cwd)} && {os.path.basename(self.exe)} -s {sid}"


SANDBOX_HINT = ("Codex could not write the file. Its sandbox may not work on this machine (for example on "
                "Ubuntu 24.04+, which restricts unprivileged user namespaces; installing bubblewrap can "
                "help). To let Codex edit without its sandbox, set \"ai\": {\"agents\": {\"codex\": "
                "{\"sandbox\": \"danger-full-access\"}}} in texfleet's config.json on this machine.")

ADAPTERS = {c.id: c for c in (Claude, Codex, OpenCode)}


def shell_quote(s: str) -> str:
    return s if re.match(r"^[\w@%+=:,./~-]+$", s) else "'" + s.replace("'", "'\\''") + "'"


# ---------------------------------------------------------------- jobs

class Job:
    _counter = 0
    _lock = threading.Lock()

    def __init__(self, req: dict, adapter: Adapter) -> None:
        with Job._lock:
            Job._counter += 1
            self.id = f"{Job._counter}-{uuid.uuid4().hex[:6]}"
        self.req = req
        self.adapter = adapter
        self.agent = adapter.id
        self.mode = req["mode"]
        self.action = req["action"]
        self.main = req.get("main") or ""
        self.cwd = req["cwd"]
        self.resume = ""
        self.system = ""
        self.prompt = ""
        self.state = "running"        # running | done | error | stopped
        self.events = []
        self.answer = ""
        self.error = ""
        self.session_id = ""
        self.context_tokens = 0
        self.context_window = 0
        self.compacted = False
        self.limits = {}
        self.started = time.time()
        self.finished = 0.0
        self.proc = None
        self.stopped = False
        self.touched = set()
        self.sent_versions = {}
        self.cum_input = 0          # codex: input tokens summed over the thread
        self.prev_cum = 0
        self.requests = 1
        self._last_msg = None

    def add(self, kind: str, text: str) -> None:
        self.events.append({"k": kind, "text": text, "t": round(time.time() - self.started, 1)})

    def add_tool(self, name: str, inp: dict) -> None:
        path = inp.get("file_path") or inp.get("filePath") or inp.get("path") or ""
        if path and name.lower() in ("edit", "write", "multiedit", "patch"):
            self.touched.add(os.path.normpath(os.path.join(self.cwd, path)))
        detail = path and os.path.relpath(os.path.join(self.cwd, path), self.cwd)
        detail = detail or inp.get("pattern") or inp.get("command") or inp.get("description") or ""
        self.add("tool", f"{name} {str(detail)[:200]}".strip())

    def fail(self, msg: str) -> None:
        self.error = (msg or "error").strip()[:4000]
        self.add("error", self.error)

    def view(self, since: int = 0) -> dict:
        out = {"id": self.id, "agent": self.agent, "mode": self.mode, "action": self.action,
               "state": self.state, "events": self.events[since:], "n": len(self.events),
               "started": self.started, "finished": self.finished, "error": self.error,
               "context_tokens": self.context_tokens, "context_window": self.context_window,
               "limits": self.limits, "session_id": self.session_id,
               "file": self.req.get("file"), "line_from": self.req.get("line_from"),
               "line_to": self.req.get("line_to"), "instruction": self.req.get("instruction", ""),
               "label": self.req.get("label", ""), "touched": sorted(self.touched)}
        if self.state != "running":
            out["answer"] = self.answer
            if self.action == "edit" and self.answer and not self.error:
                out["replacement"], out["remarks"] = extract_latex(self.answer)
            if self.action == "review" and self.answer and not self.error:
                out["edits"], out["summary"] = parse_review(self.answer, self.req["_review"])
        if self.action == "review":
            rv = self.req["_review"]
            out["section"] = {"title": rv["title"], "level": rv["level"], "spans": rv["spans"]}
        return out


# ---------------------------------------------------------------- sessions

class Sessions:
    """Per paper and agent: the agent's session id and the file versions it has seen."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._path = path_in_home("ai-sessions.json")
        self.data = read_json(self._path, {}) or {}
        self.busy = set()

    @staticmethod
    def key(main: str, agent: str) -> str:
        return f"{agent}:{main}"

    def get(self, main: str, agent: str) -> dict:
        return self.data.get(self.key(main, agent))

    def save(self, main: str, agent: str, s) -> None:
        with self._lock:
            if s is None:
                self.data.pop(self.key(main, agent), None)
            else:
                self.data[self.key(main, agent)] = s
            write_json(self._path, self.data)

    def describe(self, main: str, agent: str, adapter: Adapter = None) -> dict:
        s = self.get(main, agent)
        notes = os.path.join(os.path.dirname(main), NOTES_NAME)
        out = {"exists": bool(s), "agent": agent, "notes_path": notes,
               "notes_exists": os.path.exists(notes), "busy": self.key(main, agent) in self.busy}
        paths = paper_files(main)
        cur = current_versions(paths)
        seen = (s or {}).get("files", {})
        files = []
        for p in paths:
            if p not in seen:
                st = "new" if s else "none"
            elif cur.get(p) is None:
                st = "missing"
            else:
                st = "current" if seen[p] == cur[p] else "changed"
            files.append({"path": p, "status": st, "chars": _size(p)})
        out["files"] = files
        if s:
            out.update({k: s.get(k) for k in ("session_id", "created", "updated", "turns",
                                              "context_tokens", "context_window", "compacted",
                                              "history", "limits")})
            if adapter:
                out["resume_command"] = adapter.resume_command(s["session_id"], os.path.dirname(main))
        return out

    def prepare(self, job: Job) -> None:
        """Turn a request into the prompt for a session turn: the whole paper on the first turn,
        the changed files later."""
        main, agent = job.main, job.agent
        s = self.get(main, agent)
        base = os.path.dirname(main)
        paths = paper_files(main)
        cur = current_versions(paths)
        head = []
        if s and s.get("session_id"):
            job.resume = s["session_id"]
            job.prev_cum = s.get("cum_input") or 0
            seen = s.get("files", {})
            changed = [p for p in paths if cur.get(p) and seen.get(p) != cur[p]]
            gone = [p for p in seen if p not in cur or cur.get(p) is None]
            if changed:
                blocks = [file_block(p, base, read_file(p)) for p in changed]
                head.append("These files of the paper changed since you last saw them (edited by the "
                            "author or another tool). Their current content replaces what you saw "
                            "before:\n\n" + "\n\n".join(blocks))
            if gone:
                head.append("These files are no longer part of the paper: " +
                            ", ".join(os.path.relpath(p, base) for p in gone))
            job.sent_versions = dict(seen)
            for p in changed:
                job.sent_versions[p] = cur[p]
            for p in gone:
                job.sent_versions.pop(p, None)
        else:
            blocks, total = [], 0
            for p in paths:
                try:
                    text = read_file(p)
                except OSError:
                    continue
                total += len(text)
                blocks.append(file_block(p, base, text))
            if total > MAX_PAPER_CHARS:
                raise AiError(413, f"the paper is too large to send whole ({total:,} characters)")
            intro = (f"{ROLE} This is a long-running editing session for the paper "
                     f"{os.path.relpath(main, base)}: the author will send passages and tasks one at a "
                     "time. Revise each with the whole paper in mind: its contributions, terminology, "
                     "notation and style. Below is the full source of the paper (main file first, then "
                     "every \\input file in reading order). Later messages tell you when files change. "
                     "Bibliography and figure files are not included; read them from disk if needed.")
            head.append(intro + "\n\n<paper>\n" + "\n\n".join(blocks) + "\n</paper>")
            notes = read_notes(main)
            if notes:
                head.append("The author's standing notes for this paper:\n<notes>\n" + notes + "\n</notes>")
            job.sent_versions = {p: cur[p] for p in paths if cur.get(p)}
        job.prompt = "\n\n".join(head + ["---", task_prompt(job.req, main, quick=False)])

    def finish(self, job: Job) -> None:
        if not job.session_id or job.state != "done":
            return
        s = self.get(job.main, job.agent) or {"created": time.time(), "turns": 0, "history": []}
        if s.get("session_id") and s["session_id"] != job.session_id:
            s = {"created": time.time(), "turns": 0, "history": []}
        versions = dict(job.sent_versions)
        if job.action == "task":
            # The agent knows the edits it made itself: do not send those files back to it.
            for p, v in current_versions(job.touched).items():
                if p in versions and v:
                    versions[p] = v
        s.update(session_id=job.session_id, updated=time.time(), turns=s.get("turns", 0) + 1,
                 files=versions, context_tokens=job.context_tokens,
                 context_window=job.context_window or s.get("context_window"),
                 compacted=bool(s.get("compacted") or job.compacted), limits=job.limits or s.get("limits"),
                 cum_input=job.cum_input or s.get("cum_input", 0))
        hist = s.setdefault("history", [])
        hist.append({"time": time.time(), "action": job.action, "label": job.req.get("label", ""),
                     "instruction": (job.req.get("instruction") or "")[:200], "file": job.req.get("file"),
                     "line_from": job.req.get("line_from"), "line_to": job.req.get("line_to")})
        del hist[:-200]
        self.save(job.main, job.agent, s)


def _size(p: str) -> int:
    try:
        return os.path.getsize(p)
    except OSError:
        return 0


# ---------------------------------------------------------------- the AI service

class AI:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg.get("ai") if isinstance(cfg.get("ai"), dict) else {}
        self.enabled = self.cfg.get("enabled", True) is not False
        self.jobs = {}
        self.sessions = Sessions()
        self._agents = None
        self._agents_at = 0.0
        self._lock = threading.Lock()

    def agent_opts(self, aid: str) -> dict:
        o = (self.cfg.get("agents") or {}).get(aid)
        return o if isinstance(o, dict) else {}

    def agents(self, refresh: bool = False) -> list:
        if self._agents is not None and not refresh and time.time() - self._agents_at < 300:
            return self._agents
        out = []
        for aid, name, exe_name in KNOWN:
            opts = self.agent_opts(aid)
            if opts.get("enabled") is False:
                continue
            exe = find_executable(exe_name, opts.get("path", ""))
            version = ""
            if exe:
                try:
                    r = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10,
                                       env=agent_env(exe), stdin=subprocess.DEVNULL)
                    version = (r.stdout.strip() or r.stderr.strip()).splitlines()[0][:80] if (r.stdout or r.stderr) else ""
                except (OSError, subprocess.TimeoutExpired, IndexError):
                    version = ""
            out.append({"id": aid, "name": name, "path": exe, "version": version, "available": bool(exe)})
        self._agents, self._agents_at = out, time.time()
        return out

    def adapter(self, aid: str) -> Adapter:
        for a in self.agents():
            if a["id"] == aid:
                if not a["available"]:
                    raise AiError(404, f"{a['name']} is not installed on this machine")
                return ADAPTERS[aid](a["path"], self.agent_opts(aid))
        raise AiError(404, f"unknown agent: {aid}")

    # ------------------------------------------------------------ running

    def start(self, req: dict) -> Job:
        if not self.enabled:
            raise AiError(403, "AI features are disabled in this machine's config")
        if req.get("action") not in ("edit", "ask", "task", "review"):
            raise AiError(400, "action must be edit, ask, task or review")
        if req.get("mode") not in ("quick", "session"):
            raise AiError(400, "mode must be quick or session")
        if req["mode"] == "session" and not req.get("main"):
            raise AiError(400, "a paper session needs a main .tex file")
        adapter = self.adapter(req.get("agent") or "")
        if req["action"] == "review":
            if not req.get("main") or not req.get("file") or not req.get("line_from"):
                raise AiError(400, "a section review needs the paper and the section heading")
            rv = prepare_review(req["main"], req["file"], req["line_from"])
            rv["order"] = {f: i for i, f in enumerate(dict.fromkeys(sp["file"] for sp in rv["spans"]))}
            req["_review"] = rv
            req["selection"] = ""
        job = Job(req, adapter)
        if job.mode == "session":
            key = Sessions.key(job.main, job.agent)
            with self._lock:
                if key in self.sessions.busy:
                    raise AiError(409, "the paper session is busy with another request")
                self.sessions.busy.add(key)
            try:
                self.sessions.prepare(job)
            except Exception:
                self.sessions.busy.discard(key)
                raise
        else:
            job.prompt = task_prompt(req, job.main, quick=True)
            job.system = ROLE if adapter.id == "claude" else ""
            if adapter.id != "claude":
                job.prompt = ROLE + "\n\n" + job.prompt
        with self._lock:
            self.jobs[job.id] = job
            done = [j for j in self.jobs.values() if j.state != "running"]
            for j in sorted(done, key=lambda j: j.started)[:max(0, len(self.jobs) - MAX_JOBS)]:
                self.jobs.pop(j.id, None)
        threading.Thread(target=self._run, args=(job,), daemon=True).start()
        return job

    def _run(self, job: Job) -> None:
        err_tail = []
        try:
            argv = job.adapter.argv(job)
            job.add("info", f"{job.adapter.name}: {'resuming the paper session' if job.resume else 'new paper session' if job.mode == 'session' else 'quick request'}")
            job.proc = subprocess.Popen(argv, cwd=job.cwd, env=agent_env(job.adapter.exe),
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, start_new_session=True)

            def feed():
                try:
                    job.proc.stdin.write(job.prompt.encode("utf-8"))
                    job.proc.stdin.close()
                except OSError:
                    pass

            def drain():
                for raw in iter(job.proc.stderr.readline, b""):
                    err_tail.append(raw.decode("utf-8", errors="replace"))
                    del err_tail[:-40]

            threading.Thread(target=feed, daemon=True).start()
            et = threading.Thread(target=drain, daemon=True)
            et.start()
            timer = threading.Timer(JOB_TIMEOUT, lambda: self._kill(job))
            timer.start()
            try:
                for raw in iter(job.proc.stdout.readline, b""):
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except ValueError:
                        job.add("info", line[:500])
                        continue
                    if isinstance(ev, dict):
                        try:
                            job.adapter.parse(ev, job)
                        except Exception as e:  # noqa: BLE001 - an unexpected event must not kill the job
                            job.add("info", f"[texfleet] could not read an event: {e}")
                rc = job.proc.wait()
                et.join(2)
            finally:
                timer.cancel()
                job.proc.stdout.close()
                job.proc.stderr.close()
            if job.stopped:
                job.state = "stopped"
            elif job.error:
                job.state = "error"
            elif rc != 0:
                job.fail("".join(err_tail).strip()[-2000:] or f"{job.adapter.name} exited with code {rc}")
                job.state = "error"
            elif not job.answer and job.action != "task":
                job.fail("the agent returned no answer")
                job.state = "error"
            else:
                job.state = "done"
        except Exception as e:  # noqa: BLE001
            job.fail(f"could not run {job.adapter.name}: {e}")
            job.state = "error"
        job.finished = time.time()
        job.proc = None
        if job.mode == "session":
            try:
                self.sessions.finish(job)
            finally:
                self.sessions.busy.discard(Sessions.key(job.main, job.agent))

    def _kill(self, job: Job) -> None:
        p = job.proc
        if p:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                pass

    def stop(self, jid: str) -> None:
        job = self.jobs.get(jid)
        if job and job.state == "running":
            job.stopped = True
            self._kill(job)

    def job(self, jid: str, since: int = 0) -> dict:
        job = self.jobs.get(jid)
        if not job:
            raise AiError(404, "no such AI job (the server may have restarted)")
        return job.view(since)

    def notes(self, main: str) -> str:
        p = os.path.join(os.path.dirname(main), NOTES_NAME)
        if not os.path.exists(p):
            with open(p, "w", encoding="utf-8") as f:
                f.write(NOTES_TEMPLATE)
        return p
