"""LaTeX support: builds (latexmk or a per-paper command), log parsing, SyncTeX and outlines."""

from __future__ import annotations

import bisect
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time

BUILD_TIMEOUT = 15 * 60
ENGINES = {"pdflatex": "-pdf", "xelatex": "-xelatex", "lualatex": "-lualatex"}
MAGIC_PROGRAM = re.compile(r"^%\s*!\s*TeX\s+(?:TS-)?program\s*=\s*(\w+)", re.I | re.M)


def tools() -> dict:
    return {name: bool(shutil.which(name)) for name in
            ("latexmk", "pdflatex", "xelatex", "lualatex", "bibtex", "biber", "synctex")}


def paper_config(main: str) -> dict:
    """Settings for one paper from .texfleet.json next to the main file:
    {"engine": "pdflatex|xelatex|lualatex", "command": "make", "args": ["-shell-escape"]}
    A file can also hold {"papers": {"main.tex": {...}}} to configure several papers."""
    p = os.path.join(os.path.dirname(main), ".texfleet.json")
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    per = data.get("papers")
    if isinstance(per, dict) and isinstance(per.get(os.path.basename(main)), dict):
        return per[os.path.basename(main)]
    return {k: v for k, v in data.items() if k != "papers"}


def detect_engine(main: str, cfg: dict) -> str:
    if cfg.get("engine") in ENGINES:
        return cfg["engine"]
    try:
        with open(main, encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
    except OSError:
        head = ""
    m = MAGIC_PROGRAM.search(head)
    if m and m.group(1).lower() in ENGINES:
        return m.group(1).lower()
    return "pdflatex"


def build_command(main: str, force: bool = False):
    cfg = paper_config(main)
    name = os.path.basename(main)
    if cfg.get("command"):
        return ["/bin/sh", "-c", cfg["command"]], cfg["command"]
    engine = detect_engine(main, cfg)
    extra = [str(a) for a in cfg.get("args", [])]
    stem = os.path.splitext(name)[0]
    if shutil.which("latexmk"):
        cmd = ["latexmk", ENGINES[engine], "-interaction=nonstopmode", "-file-line-error",
               "-synctex=1"] + extra
        # A PDF built without SyncTeX (e.g. by `make`) looks up to date to latexmk: force once.
        if force or not os.path.exists(os.path.join(os.path.dirname(main), stem + ".synctex.gz")):
            cmd.append("-g")
        cmd.append(name)
        return cmd, " ".join(cmd)
    if not shutil.which(engine):
        raise RuntimeError(f"neither latexmk nor {engine} is installed on this machine")
    tex = f"{engine} -interaction=nonstopmode -file-line-error -synctex=1 {' '.join(extra)} {name}"
    script = f"{tex} && {{ grep -q '\\\\bibdata' {stem}.aux && bibtex {stem} || true; }} " \
             f"&& {tex} && {tex}"
    return ["/bin/sh", "-c", script], script


class Build:
    def __init__(self, main: str) -> None:
        self.main = main
        self.id = 0
        self.state = "idle"        # idle | running | done
        self.ok = None
        self.started = 0.0
        self.finished = 0.0
        self.command = ""
        self.log = ""
        self.returncode = None
        self.proc = None
        self.rerun = False
        self.issues = None


class Builder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._builds = {}

    def get(self, main: str) -> Build:
        with self._lock:
            b = self._builds.get(main)
            if b is None:
                b = self._builds[main] = Build(main)
            return b

    def start(self, main: str, force: bool = False) -> Build:
        b = self.get(main)
        with self._lock:
            if b.state == "running":
                b.rerun = True    # build again once the current run ends
                return b
            b.id += 1
            b.state = "running"
            b.ok = None
            b.started = time.time()
            b.finished = 0.0
            b.log = ""
            b.issues = None
            b.rerun = False
        threading.Thread(target=self._run, args=(b, force), daemon=True).start()
        return b

    def stop(self, main: str) -> None:
        b = self.get(main)
        if b.proc and b.state == "running":
            try:
                os.killpg(b.proc.pid, signal.SIGTERM)
            except OSError:
                pass

    def _run(self, b: Build, force: bool) -> None:
        cwd = os.path.dirname(b.main)
        env = dict(os.environ)
        # Unwrapped log lines make file/line parsing reliable.
        env.update(max_print_line="10000", error_line="254", half_error_line="238",
                   TEXFLEET_MAIN=os.path.basename(b.main))
        try:
            argv, b.command = build_command(b.main, force)
            b.log = f"$ {b.command}\n"
            b.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                      start_new_session=True)
            timer = threading.Timer(BUILD_TIMEOUT, lambda: _kill(b.proc))
            timer.start()
            try:
                for raw in iter(b.proc.stdout.readline, b""):
                    b.log += raw.decode("utf-8", errors="replace")
                b.returncode = b.proc.wait()
            finally:
                timer.cancel()
                b.proc.stdout.close()
        except Exception as e:  # noqa: BLE001 - report anything to the UI
            b.log += f"\n[texfleet] build failed to start: {e}\n"
            b.returncode = -1
        b.issues = collect_issues(b.main)
        errors = sum(1 for i in b.issues if i["severity"] == "error")
        b.ok = b.returncode == 0 and errors == 0
        b.log += f"\n[texfleet] exit code {b.returncode}, {errors} error(s), " \
                 f"{time.time() - b.started:.1f}s\n"
        with self._lock:
            b.finished = time.time()
            b.state = "done"
            b.proc = None
            again = b.rerun
        if again:
            self.start(b.main)

    def status(self, main: str, since: int = 0) -> dict:
        b = self.get(main)
        stem = os.path.splitext(main)[0]
        pdf = stem + ".pdf"
        issues = b.issues
        if issues is None and b.state != "running":
            issues = collect_issues(main)   # show problems from a build texfleet did not run
        try:
            pdf_st = os.stat(pdf)
            pdf_version = f"{pdf_st.st_mtime_ns}-{pdf_st.st_size}"
        except OSError:
            pdf_version = None
        return {"id": b.id, "state": b.state, "ok": b.ok, "started": b.started,
                "finished": b.finished, "command": b.command, "returncode": b.returncode,
                "log": b.log[since:] if since <= len(b.log) else b.log, "log_len": len(b.log),
                "issues": issues or [], "pdf": pdf, "pdf_version": pdf_version,
                "synctex": os.path.exists(stem + ".synctex.gz") or os.path.exists(stem + ".synctex"),
                "rerun": b.rerun}


def _kill(proc) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


# ---------------------------------------------------------------- log parsing

FILE_LINE_ERROR = re.compile(r"^(?P<file>(?:/|\./|\.\./|[\w\-])[^:\n]*?\.\w+):(?P<line>\d+): (?P<msg>.*)$")
WARNING = re.compile(r"^(?:LaTeX|Package (?P<pkg>[\w\-.]+)|Class (?P<cls>[\w\-.]+)) Warning: (?P<msg>.*)$")
BADBOX = re.compile(r"^(?P<kind>Overfull|Underfull) \\[hv]box .*?(?:at lines? (?P<line>\d+)|has occurred while \\output is active|in alignment at lines (?P<line2>\d+))")
INPUT_LINE = re.compile(r"on input line (\d+)")
FILE_TOKEN = re.compile(r"\(([^()\s]+)")


def _scan_parens(line: str, stack: list) -> None:
    """Track which file TeX is reading from the "(./file.tex ... )" nesting in its log."""
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c == "(":
            m = FILE_TOKEN.match(line, i)
            tok = m.group(1) if m else ""
            if tok and ("/" in tok or re.search(r"\.\w{1,8}$", tok)):
                stack.append(tok)
                i = m.end()
                continue
            stack.append(None)
        elif c == ")":
            if stack:
                stack.pop()
        i += 1


def _current(stack: list):
    for f in reversed(stack):
        if f:
            return f
    return None


def parse_log(text: str, base: str) -> list:
    issues = []
    stack = []
    lines = text.split("\n")

    def resolve(f):
        if not f:
            return None
        return os.path.normpath(f if os.path.isabs(f) else os.path.join(base, f))

    def add(sev, msg, f, ln, raw=""):
        issues.append({"severity": sev, "message": msg.strip(), "file": resolve(f),
                       "line": int(ln) if ln else None, "raw": raw})

    i = 0
    while i < len(lines):
        line = lines[i]
        m = FILE_LINE_ERROR.match(line)
        if m and not line.startswith("("):
            ctx = []
            j = i + 1
            while j < len(lines) and j < i + 6 and lines[j].strip():
                ctx.append(lines[j])
                j += 1
            add("error", m.group("msg"), m.group("file"), m.group("line"), "\n".join(ctx))
            i += 1
            continue
        if line.startswith("! "):
            ln = None
            for j in range(i + 1, min(i + 12, len(lines))):
                mm = re.match(r"l\.(\d+)", lines[j])
                if mm:
                    ln = mm.group(1)
                    break
            add("error", line[2:], _current(stack), ln)
            i += 1
            continue
        m = WARNING.match(line)
        if m:
            msg = m.group("msg")
            pkg = m.group("pkg") or m.group("cls")
            j = i + 1
            # Continuation lines are indented ("(pkg)   ...") or plain until a blank line.
            while j < len(lines) and lines[j].strip() and j < i + 8 and \
                    (lines[j].startswith(" ") or (pkg and lines[j].startswith(f"({pkg})"))):
                cont = lines[j]
                if pkg and cont.startswith(f"({pkg})"):
                    cont = cont[len(pkg) + 2:]
                msg += " " + cont.strip()
                j += 1
            mm = INPUT_LINE.search(msg)
            sev = "warning"
            label = f"{pkg}: " if pkg else ""
            add(sev, label + msg, _current(stack), mm.group(1) if mm else None)
            _scan_parens(line, stack)
            i = j
            continue
        m = BADBOX.match(line)
        if m:
            add("badbox", line, _current(stack), m.group("line") or m.group("line2"))
            i += 1
            continue
        _scan_parens(line, stack)
        i += 1
    return _dedupe(issues)


def parse_blg(text: str, base: str) -> list:
    issues = []
    for line in text.split("\n"):
        if line.startswith("Warning--"):
            issues.append({"severity": "warning", "message": "BibTeX: " + line[9:].strip(),
                           "file": None, "line": None, "raw": ""})
        elif re.search(r"---line (\d+) of file (.+)$", line):
            m = re.search(r"---line (\d+) of file (.+)$", line)
            f = m.group(2).strip()
            issues.append({"severity": "error", "message": "BibTeX error",
                           "file": os.path.normpath(os.path.join(base, f)),
                           "line": int(m.group(1)), "raw": line})
    return issues


def _dedupe(issues: list) -> list:
    seen = set()
    out = []
    for it in issues:
        key = (it["severity"], it["message"], it["file"], it["line"])
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


def collect_issues(main: str) -> list:
    base = os.path.dirname(main)
    stem = os.path.splitext(main)[0]
    out = []
    for ext, parser in ((".log", parse_log), (".blg", parse_blg)):
        try:
            with open(stem + ext, encoding="utf-8", errors="replace") as f:
                out += parser(f.read(), base)
        except OSError:
            pass
    order = {"error": 0, "warning": 1, "badbox": 2}
    out.sort(key=lambda i: order.get(i["severity"], 3))
    return out


# ---------------------------------------------------------------- SyncTeX

def _synctex_records(text: str) -> list:
    recs = []
    cur = None
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        if k == "Output":
            cur = {}
            recs.append(cur)
        elif cur is not None and k in ("Page", "x", "y", "h", "v", "W", "H"):
            try:
                cur[k] = float(v)
            except ValueError:
                pass
    return [r for r in recs if "Page" in r]


def synctex_view(main: str, file: str, line: int, col: int = 0) -> list:
    """Source position -> boxes in the PDF ({page, h, v, W, H} in PDF points, origin top-left)."""
    if not shutil.which("synctex"):
        raise RuntimeError("synctex is not installed on this machine")
    pdf = os.path.splitext(main)[0] + ".pdf"
    base = os.path.dirname(main)
    rel = os.path.relpath(file, base)
    names = [rel, "./" + rel, file]
    # Blank lines and preamble lines have no records: fall back to the nearest lines.
    tries = [(line, n) for n in names] + \
            [(line + d, rel) for d in (1, -1, 2, -2, 3, -3, 5, -5) if line + d > 0]
    for ln, cand in tries:
        out = subprocess.run(["synctex", "view", "-i", f"{ln}:{col}:{cand}", "-o", pdf],
                             cwd=base, capture_output=True, text=True, timeout=15)
        recs = _synctex_records(out.stdout)
        if recs:
            return [{"page": int(r["Page"]), "x": r.get("x", 0), "y": r.get("y", 0),
                     "h": r.get("h", 0), "v": r.get("v", 0), "W": r.get("W", 0),
                     "H": r.get("H", 0)} for r in recs]
    return []


def synctex_edit(main: str, page: int, x: float, y: float):
    """PDF position -> {file, line, column}."""
    if not shutil.which("synctex"):
        raise RuntimeError("synctex is not installed on this machine")
    pdf = os.path.splitext(main)[0] + ".pdf"
    base = os.path.dirname(main)
    out = subprocess.run(["synctex", "edit", "-o", f"{page}:{x:.2f}:{y:.2f}:{pdf}"],
                         cwd=base, capture_output=True, text=True, timeout=15)
    res = {}
    for line in out.stdout.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            if k in ("Input", "Line", "Column") and k not in res:
                res[k] = v.strip()
    if "Input" not in res:
        return None
    f = res["Input"]
    f = os.path.normpath(f if os.path.isabs(f) else os.path.join(base, f))
    return {"file": f, "line": max(1, int(res.get("Line", "1") or 1)),
            "column": max(0, int(res.get("Column", "0") or 0))}


# ---------------------------------------------------------------- outline

OUTLINE = re.compile(
    r"\\(?P<cmd>part|chapter|section|subsection|subsubsection|paragraph)\*?\s*(?:\[[^\]]*\])?\s*\{"
    r"|\\(?P<inc>input|include|subfile|subfileinclude)\s*\{(?P<incarg>[^}]+)\}"
    r"|\\(?P<imp>import|subimport|inputfrom|includefrom)\s*\{(?P<impdir>[^}]*)\}\s*\{(?P<impfile>[^}]+)\}"
    r"|\\begin\s*\{(?P<env>abstract)\}"
    r"|\\(?P<appendix>appendix)\b"
    r"|\\(?P<bib>bibliography|printbibliography)\b"
)
TODO = re.compile(
    r"\\(?P<cmd>todo|TODO|pending|fixme|FIXME|XXX|tbd|TBD|note|NOTE|missing)\b\s*(?:\[[^\]]*\])?\s*(?:\{(?P<arg>[^{}]*))?"
    r"|%\s*(?P<tag>TODO|FIXME|XXX|HACK)\b[:\s]*(?P<rest>.*)"
)
DEFINITION = re.compile(r"\\(?:(?:re)?newcommand|providecommand|def|let|DeclareRobustCommand)\b")
LEVELS = {"part": 0, "chapter": 1, "section": 2, "subsection": 3, "subsubsection": 4, "paragraph": 5}


def strip_comments(text: str) -> str:
    """Blank out % comments (keeping offsets and newlines) so regexes skip commented-out code."""
    out = []
    for line in text.split("\n"):
        i = 0
        cut = None
        while i < len(line):
            c = line[i]
            if c == "\\":
                i += 2
                continue
            if c == "%":
                cut = i
                break
            i += 1
        out.append(line if cut is None else line[:cut] + " " * (len(line) - cut))
    return "\n".join(out)


def _braced(text: str, start: int) -> str:
    depth = 1
    i = start
    while i < len(text) and depth:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
        i += 1
    return text[start:i - 1] if depth == 0 else text[start:start + 120]


def _clean_title(t: str) -> str:
    t = re.sub(r"\\label\{[^}]*\}", "", t)
    t = re.sub(r"\\(?:emph|textbf|textit|texttt|textsc|mbox)\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\[a-zA-Z]+\*?\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\[a-zA-Z]+\*?", "", t)
    t = re.sub(r"[{}~]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t[:160]


def _resolve_input(base: str, arg: str):
    arg = arg.strip()
    cand = os.path.normpath(os.path.join(base, arg))
    for p in (cand, cand + ".tex"):
        if os.path.isfile(p):
            return p
    return None


def outline(main: str) -> dict:
    root_dir = os.path.dirname(main)
    items, todos, files = [], [], []
    visited = set()

    def visit(path: str, depth: int) -> None:
        if path in visited or depth > 20:
            return
        visited.add(path)
        files.append(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                raw = f.read()
        except OSError:
            return
        nl = [i for i, c in enumerate(raw) if c == "\n"]

        def line_of(pos):
            return bisect.bisect_right(nl, pos - 1) + 1

        for i, ln in enumerate(raw.split("\n"), 1):
            if DEFINITION.search(ln):
                continue
            for m in TODO.finditer(ln):
                txt = m.group("arg") if m.group("cmd") else m.group("rest")
                kind = m.group("cmd") or m.group("tag")
                todos.append({"file": path, "line": i, "kind": kind,
                              "text": (txt or "").strip()[:160]})
                break
        text = strip_comments(raw)
        for m in OUTLINE.finditer(text):
            ln = line_of(m.start())
            if m.group("cmd"):
                title = _clean_title(_braced(text, m.end()))
                items.append({"level": LEVELS[m.group("cmd")], "kind": m.group("cmd"),
                              "title": title, "file": path, "line": ln})
            elif m.group("inc"):
                # \input paths are relative to the main file's directory, not the includer.
                p = _resolve_input(root_dir, m.group("incarg"))
                if p:
                    visit(p, depth + 1)
            elif m.group("imp"):
                d = m.group("impdir")
                imp_base = os.path.join(os.path.dirname(path) if m.group("imp").startswith("sub")
                                        else root_dir, d)
                p = _resolve_input(imp_base, m.group("impfile"))
                if p:
                    visit(p, depth + 1)
            elif m.group("env"):
                items.append({"level": 2, "kind": "abstract", "title": "Abstract",
                              "file": path, "line": ln})
            elif m.group("appendix"):
                items.append({"level": 1, "kind": "appendix", "title": "Appendix",
                              "file": path, "line": ln})
            elif m.group("bib"):
                items.append({"level": 2, "kind": "bibliography", "title": "References",
                              "file": path, "line": ln})

    visit(main, 0)
    return {"items": items, "todos": todos, "files": files}


INPUT_ANY = re.compile(r"\\(?P<inc>input|include|subfile|subfileinclude)\s*\{(?P<incarg>[^}]+)\}"
                       r"|\\(?P<imp>import|subimport|inputfrom|includefrom)\s*\{(?P<impdir>[^}]*)\}\s*\{(?P<impfile>[^}]+)\}")


def reading_order(main: str) -> list:
    """Every source line of the paper in the order TeX reads it: [(file, line_number, text)].
    An \\input line is followed by the lines of the file it inputs."""
    root_dir = os.path.dirname(main)
    out, visited = [], set()

    def visit(path: str, depth: int) -> None:
        if path in visited or depth > 20:
            return
        visited.add(path)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                raw = f.read()
        except OSError:
            return
        for i, (ln, code) in enumerate(zip(raw.split("\n"), strip_comments(raw).split("\n")), 1):
            out.append((path, i, ln))
            for m in INPUT_ANY.finditer(code):
                if m.group("inc"):
                    p = _resolve_input(root_dir, m.group("incarg"))
                else:
                    base = os.path.join(os.path.dirname(path) if m.group("imp").startswith("sub")
                                        else root_dir, m.group("impdir"))
                    p = _resolve_input(base, m.group("impfile"))
                if p:
                    visit(p, depth + 1)
            if re.match(r"\s*\\end\s*\{document\}", code) and path == main:
                return

    visit(main, 0)
    return out


def section_spans(main: str, file: str, line: int) -> dict:
    """The source lines of the outline item at file:line, up to the next item of the same or a
    higher level, as contiguous spans: {"title", "level", "spans": [{file, line_from, line_to}]}."""
    items = outline(main)["items"]
    item = next((it for it in items if it["file"] == file and it["line"] == line), None)
    if item is None:
        raise ValueError(f"no section heading at {file}:{line}")
    level = item["level"]
    starts = {(it["file"], it["line"]): it["level"] for it in items}
    seq = reading_order(main)
    try:
        i0 = next(i for i, (f, n, _) in enumerate(seq) if (f, n) == (file, line))
    except StopIteration:
        raise ValueError(f"{file}:{line} is not part of the paper")
    spans = []
    for f, n, text in seq[i0:]:
        if (f, n) != (file, line) and starts.get((f, n), 99) <= level:
            break
        if re.match(r"\s*\\end\s*\{document\}", text):
            break
        if INPUT_ANY.fullmatch(text.strip()):
            continue    # structure, not text: the input file's lines follow
        if spans and spans[-1]["file"] == f and spans[-1]["line_to"] == n - 1:
            spans[-1]["line_to"] = n
        else:
            spans.append({"file": f, "line_from": n, "line_to": n})
    return {"title": item["title"], "level": level, "kind": item["kind"], "spans": spans}


def word_count(main: str) -> int:
    """Rough word count of the paper text (commands and math removed)."""
    total = 0
    for path in outline(main)["files"]:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                t = strip_comments(f.read())
        except OSError:
            continue
        t = re.sub(r"\$\$.*?\$\$|\$[^$]*\$|\\\[.*?\\\]", " ", t, flags=re.S)
        t = re.sub(r"\\begin\{(equation|align|figure|table|tikzpicture)\*?\}.*?\\end\{\1\*?\}",
                   " ", t, flags=re.S)
        t = re.sub(r"\\(?:cite\w*|ref|label|cref|Cref|eqref|autoref|input|include|usepackage)"
                   r"\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", t)
        t = re.sub(r"\\[a-zA-Z@]+\*?", " ", t)
        total += len(re.findall(r"[A-Za-z0-9][\w'\-]*", t))
    return total
