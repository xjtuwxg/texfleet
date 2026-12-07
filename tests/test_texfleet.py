"""Tests for texfleet. Run: python3 -m unittest discover -s tests"""

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from texfleet import files, latex, projects  # noqa: E402


def read(p):
    with open(p) as f:
        return f.read()

LOG = r"""This is pdfTeX, Version 3.141592653-2.6-1.40.25 (TeX Live 2023/Debian) (preloaded format=pdflatex)
(./main.tex
LaTeX2e <2023-11-01>
(/usr/share/texlive/texmf-dist/tex/latex/base/article.cls
Document Class: article 2023/05/17 v1.4n Standard LaTeX document class
)
(./sections/intro.tex
LaTeX Warning: Citation `foo2020' on page 1 undefined on input line 7.

./sections/intro.tex:12: Undefined control sequence.
l.12 \badmacro
              {x}
Overfull \hbox (12.3pt too wide) in paragraph at lines 15--17
[]\OT1/cmr/m/n/10 text
)
(./sections/eval.tex
Package hyperref Warning: Token not allowed in a PDF string (Unicode):
(hyperref)                removing `math shift' on input line 3.

)
! Emergency stop.
<*> main.tex

LaTeX Warning: There were undefined references.
)
"""


class LogParsing(unittest.TestCase):
    def setUp(self):
        self.issues = latex.parse_log(LOG, "/p")

    def find(self, sev, text):
        return [i for i in self.issues if i["severity"] == sev and text in i["message"]]

    def test_file_line_error(self):
        e = self.find("error", "Undefined control sequence")
        self.assertEqual(len(e), 1)
        self.assertEqual(e[0]["file"], "/p/sections/intro.tex")
        self.assertEqual(e[0]["line"], 12)
        self.assertIn("l.12", e[0]["raw"])

    def test_warning_file_from_paren_stack(self):
        w = self.find("warning", "Citation `foo2020'")
        self.assertEqual(w[0]["file"], "/p/sections/intro.tex")
        self.assertEqual(w[0]["line"], 7)

    def test_multiline_package_warning(self):
        w = self.find("warning", "hyperref: Token not allowed")
        self.assertEqual(len(w), 1)
        self.assertEqual(w[0]["file"], "/p/sections/eval.tex")
        self.assertEqual(w[0]["line"], 3)
        self.assertIn("removing", w[0]["message"])

    def test_badbox(self):
        b = self.find("badbox", "Overfull")
        self.assertEqual(b[0]["line"], 15)
        self.assertEqual(b[0]["file"], "/p/sections/intro.tex")

    def test_bang_error_and_global_warning(self):
        self.assertTrue(self.find("error", "Emergency stop"))
        w = self.find("warning", "There were undefined references")
        self.assertEqual(w[0]["file"], "/p/main.tex")

    def test_blg(self):
        iss = latex.parse_blg('Warning--empty publisher in x2020\nI was expecting a `,\' '
                              'or a `}\'---line 14 of file refs.bib\n', "/p")
        self.assertEqual(iss[0]["severity"], "warning")
        self.assertEqual(iss[1]["file"], "/p/refs.bib")
        self.assertEqual(iss[1]["line"], 14)


class TempTree(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="texfleet-test-"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
        return p


class Outline(TempTree):
    def test_follows_inputs_and_finds_todos(self):
        main = self.write("paper/main.tex", "\\documentclass{article}\n\\begin{document}\n"
                          "\\begin{abstract}x\\end{abstract}\n\\input{sec/intro}\n"
                          "% \\section{Commented out}\n\\include{sec/eval.tex}\n"
                          "\\bibliography{refs}\n\\end{document}\n")
        self.write("paper/sec/intro.tex", "\\section{Intro \\label{s:i}}\ntext \\todo{fix this}\n"
                   "\\subsection*{Why \\emph{now}?}\n")
        self.write("paper/sec/eval.tex", "\\section[short]{Evaluation}\n% TODO: more runs\n"
                   "\\newcommand{\\pending}[1]{#1}\n")
        out = latex.outline(main)
        titles = [(i["kind"], i["title"]) for i in out["items"]]
        self.assertEqual(titles, [("abstract", "Abstract"), ("section", "Intro"),
                                  ("subsection", "Why now?"), ("section", "Evaluation"),
                                  ("bibliography", "References")])
        self.assertEqual(out["items"][1]["line"], 1)
        self.assertTrue(out["items"][1]["file"].endswith("sec/intro.tex"))
        todos = [(t["kind"], t["text"]) for t in out["todos"]]
        self.assertEqual(todos, [("todo", "fix this"), ("TODO", "more runs")])
        self.assertEqual(len(out["files"]), 3)
        self.assertGreater(latex.word_count(main), 3)

    def test_paper_detection_and_ranking(self):
        self.write("proj/.git/HEAD", "ref: refs/heads/main\n")
        self.write("proj/paper/figures/fig-preview.tex", "\\documentclass{standalone}\n")
        self.write("proj/paper/main.tex", "% comment\n\\documentclass[sigconf]{acmart}\n")
        self.write("proj/paper/macros.tex", "\\newcommand{\\x}{y}\n")
        self.write("proj/notes/draft.tex", "%\\documentclass{article}\n")
        found = projects.discover([self.tmp], 3)
        self.assertEqual(found, [os.path.join(self.tmp, "proj")])
        papers, _ = projects.find_papers(os.path.join(self.tmp, "proj"))
        self.assertEqual([p["rel"] for p in papers], ["paper/main.tex", "paper/figures/fig-preview.tex"])
        self.assertTrue(papers[1]["minor"])
        self.assertEqual(papers[0]["class"], "acmart")

    def test_papers_without_git_and_new_repos(self):
        self.write("group/nogit/main.tex", "\\documentclass{article}\n")
        self.write("group/nogit/sec/intro.tex", "\\documentclass{article}\n")   # inside a project: not separate
        found = projects.discover([self.tmp], 3)
        self.assertEqual(found, [os.path.join(self.tmp, "group", "nogit")])
        if shutil.which("git"):
            repo = os.path.join(self.tmp, "fresh")
            subprocess.run(["git", "init", "-q", "-b", "draft", repo], check=True)
            self.write("fresh/main.tex", "\\documentclass{article}\n")
            self.assertEqual(projects.git_info(repo), {"branch": "draft", "dirty": 1, "ahead": 0, "behind": 0})

    def test_engine_detection(self):
        main = self.write("p/main.tex", "% !TeX program = xelatex\n\\documentclass{article}\n")
        self.assertEqual(latex.detect_engine(main, {}), "xelatex")
        self.write("p/.texfleet.json", json.dumps({"papers": {"main.tex": {"command": "make"}}}))
        argv, shown = latex.build_command(main)
        self.assertEqual(shown, "make")


class Files(TempTree):
    def test_sandbox(self):
        sb = files.Sandbox([os.path.join(self.tmp, "root")])
        os.makedirs(os.path.join(self.tmp, "root"))
        self.assertEqual(sb.resolve(os.path.join(self.tmp, "root", "a.tex")),
                         os.path.join(self.tmp, "root", "a.tex"))
        for bad in (os.path.join(self.tmp, "root", "..", "x"), os.path.join(self.tmp, "rootx"), "/etc/passwd"):
            with self.assertRaises(files.FsError) as cm:
                sb.resolve(bad)
            self.assertEqual(cm.exception.status, 403)

    def test_write_conflict(self):
        p = self.write("a.tex", "one")
        v = files.read_text(p)["version"]
        time.sleep(0.01)
        with open(p, "w") as f:
            f.write("changed by agent")
        with self.assertRaises(files.FsError) as cm:
            files.write_text(p, "mine", v, force=False)
        self.assertEqual(cm.exception.status, 409)
        files.write_text(p, "mine", v, force=True)
        self.assertEqual(read(p), "mine")

    def test_search_skips_build_products(self):
        self.write("main.tex", "hello world\n")
        self.write("main.log", "hello from the log\n")
        r = files.search(self.tmp, "hello")
        self.assertEqual([x["path"] for x in r["results"]], ["main.tex"])
        r = files.search(self.tmp, "hello", glob="*.log")
        self.assertEqual([x["path"] for x in r["results"]], ["main.log"])


class Server(TempTree):
    def setUp(self):
        super().setUp()
        os.environ["TEXFLEET_HOME"] = os.path.join(self.tmp, "home")
        from texfleet import server
        self.root = os.path.join(self.tmp, "ws")
        self.write("ws/proj/main.tex", "\\documentclass{article}\n\\begin{document}\nHi\n\\end{document}\n")
        cfg = {"name": "testbox", "roots": [self.root], "port": 0, "bind": ["127.0.0.1"],
               "machines": [], "discover_depth": 3}
        self.ready = threading.Event()

        def on_ready(binds, port, token):
            self.port, self.token = port, token
            self.ready.set()
        self.thread = threading.Thread(target=server.serve, args=(cfg, True, on_ready), daemon=True)
        self.thread.start()
        self.assertTrue(self.ready.wait(20), "server did not start")

    def req(self, method, path, body=None, headers=None, auth=True):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = dict(headers or {})
        if auth:
            hdrs["Authorization"] = f"Bearer {self.token}"
        if body is not None and not isinstance(body, bytes):
            body = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        c.request(method, path, body=body, headers=hdrs)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, dict(r.getheaders()), data

    def test_auth_and_csrf(self):
        self.assertEqual(self.req("GET", "/api/info", auth=False)[0], 401)
        self.assertEqual(self.req("GET", "/api/info")[0], 200)
        st, hdrs, _ = self.req("GET", f"/?token={self.token}", auth=False)
        self.assertEqual(st, 303)
        self.assertIn("HttpOnly", hdrs["Set-Cookie"])
        cookie = hdrs["Set-Cookie"].split(";")[0]
        self.assertEqual(self.req("GET", "/api/info", headers={"Cookie": cookie}, auth=False)[0], 200)
        p = os.path.join(self.root, "proj", "main.tex")
        st, _, _ = self.req("POST", "/api/stat", {"paths": [p]})
        self.assertEqual(st, 403)   # no X-Texfleet header
        st, _, data = self.req("POST", "/api/stat", {"paths": [p]}, {"X-Texfleet": "1"})
        self.assertEqual(st, 200)
        self.assertIsNotNone(json.loads(data)[p])

    def test_files_roundtrip_and_sandbox(self):
        p = os.path.join(self.root, "proj", "main.tex")
        st, _, data = self.req("GET", "/api/projects")
        self.assertEqual([x["name"] for x in json.loads(data)["projects"]], ["proj"])
        st, _, data = self.req("GET", f"/m/testbox/api/file?path={p}")
        self.assertEqual(st, 200)
        f = json.loads(data)
        st, _, data = self.req("POST", "/m/local/api/file",
                               {"path": p, "content": "new", "base": f["version"]}, {"X-Texfleet": "1"})
        self.assertEqual(st, 200)
        self.assertEqual(read(p), "new")
        st, _, _ = self.req("POST", "/api/file", {"path": p, "content": "x", "base": f["version"]},
                            {"X-Texfleet": "1"})
        self.assertEqual(st, 409)
        self.assertEqual(self.req("GET", "/api/file?path=/etc/hostname")[0], 403)
        st, _, data = self.req("POST", f"/api/upload?path={self.root}/proj/fig.png", b"\x89PNG..",
                               {"X-Texfleet": "1", "Content-Type": "application/octet-stream"})
        self.assertEqual(st, 200)
        st, hdrs, data = self.req("GET", f"/api/raw?path={self.root}/proj/fig.png")
        self.assertEqual((st, data, hdrs["Content-Type"]), (200, b"\x89PNG..", "image/png"))

    def test_static_and_unknown_machine(self):
        st, _, data = self.req("GET", "/", auth=False)
        self.assertEqual(st, 200)
        self.assertIn(b"texfleet", data)
        self.assertEqual(self.req("GET", "/static/js/app.js", auth=False)[0], 200)
        self.assertEqual(self.req("GET", "/static/../server.py", auth=False)[0], 404)
        self.assertEqual(self.req("GET", "/m/nowhere/api/info")[0], 502)

    def test_ai_endpoints(self):
        st, _, data = self.req("GET", "/api/ai/agents")
        self.assertEqual(st, 200)
        self.assertIn("agents", json.loads(data))
        main = os.path.join(self.root, "proj", "main.tex")
        st, _, data = self.req("GET", f"/api/ai/session?main={main}&agent=claude")
        self.assertEqual((st, json.loads(data)["exists"]), (200, False))
        st, _, _ = self.req("POST", "/api/ai/run", {"agent": "nope", "mode": "quick", "action": "edit",
                                                    "main": main}, {"X-Texfleet": "1"})
        self.assertEqual(st, 404)
        st, _, _ = self.req("POST", "/api/ai/run", {"agent": "claude", "mode": "quick", "action": "edit",
                                                    "main": "/etc/hosts"}, {"X-Texfleet": "1"})
        self.assertEqual(st, 403)


FAKE_CLAUDE = r"""#!/usr/bin/env python3
# Stands in for `claude -p --output-format stream-json`: records its argv and prompt, answers.
import json, os, sys
argv = sys.argv[1:]
prompt = sys.stdin.read()
with open(os.environ["FAKE_AGENT_LOG"], "a") as f:
    f.write(json.dumps({"argv": argv, "prompt": prompt}) + "\n")
sid = argv[argv.index("--resume") + 1] if "--resume" in argv else "sess-1"
import re
m = re.search(r'<lines file="([^"]+)" from="\d+" to="\d+">\n\s*(\d+)\| ', prompt)
answer = "```latex\nREVISED\n```\n- tightened"
if m:   # a section review: rewrite the first line that was sent
    answer = (f'<edit file="{m.group(1)}" lines="{m.group(2)}">\nREVISED LINE\n</edit>\n'
              '<why>clearer</why>\n<edit file="nope.tex" lines="1">x</edit><summary>fine</summary>')
def out(ev):
    print(json.dumps(ev), flush=True)
out({"type": "system", "subtype": "init", "session_id": sid})
out({"type": "assistant", "session_id": sid, "message": {"content": [
    {"type": "tool_use", "name": "Read", "input": {"file_path": "sec/a.tex"}},
    {"type": "text", "text": answer}],
    "usage": {"input_tokens": 10, "cache_read_input_tokens": 1000, "cache_creation_input_tokens": 0}}})
out({"type": "result", "subtype": "success", "is_error": False, "session_id": sid,
     "result": answer, "modelUsage": {"m": {"contextWindow": 200000}}})
"""


class Agents(TempTree):
    def setUp(self):
        super().setUp()
        os.environ["TEXFLEET_HOME"] = os.path.join(self.tmp, "home")
        self.log = os.path.join(self.tmp, "agent.log")
        os.environ["FAKE_AGENT_LOG"] = self.log
        fake = self.write("bin/claude", FAKE_CLAUDE)
        os.chmod(fake, 0o755)
        self.main = self.write("paper/main.tex", "\\documentclass{article}\n\\begin{document}\n"
                               "\\input{sec/a}\n\\input{sec/b}\n\\end{document}\n")
        self.a = self.write("paper/sec/a.tex", "\\section{Intro}\nAlpha text.\n")
        self.b = self.write("paper/sec/b.tex", "\\section{Design}\nBeta text.\n")
        from texfleet import agents
        self.agents = agents
        self.ai = agents.AI({"ai": {"agents": {"claude": {"path": fake}, "codex": {"enabled": False},
                                               "opencode": {"enabled": False}}}})

    def run_job(self, **req):
        base = {"agent": "claude", "main": self.main, "cwd": os.path.dirname(self.main), "file": self.a,
                "line_from": 2, "line_to": 2, "selection": "Alpha text.", "instruction": "polish"}
        job = self.ai.start(dict(base, **req))
        for _ in range(200):
            if job.state != "running":
                break
            time.sleep(0.05)
        calls = [json.loads(ln) for ln in read(self.log).splitlines()]
        return job.view(), calls[-1]

    def test_helpers(self):
        self.assertEqual(self.agents.extract_latex("ok:\n```latex\nA\nB\n```\n- why"), ("A\nB", "ok:\n\n- why"))
        self.assertEqual(self.agents.extract_latex("plain"), ("plain", ""))
        self.assertEqual(self.agents.strip_notes(self.agents.NOTES_TEMPLATE), "")
        self.assertIn("ACM CCS", self.agents.strip_notes(self.agents.NOTES_TEMPLATE.replace(
            "Venue and page limit:", "Venue and page limit: ACM CCS")))

    def test_quick_edit(self):
        view, call = self.run_job(mode="quick", action="edit", before="\\section{Intro}")
        self.assertEqual(view["state"], "done", view["error"])
        self.assertEqual((view["replacement"], view["remarks"]), ("REVISED", "- tightened"))
        self.assertIn("--no-session-persistence", call["argv"])
        self.assertEqual(call["argv"][call["argv"].index("--tools") + 1], "Read,Grep,Glob")
        self.assertIn("<passage>\nAlpha text.\n</passage>", call["prompt"])
        self.assertIn('section "Intro"', call["prompt"])
        self.assertNotIn("Beta text.", call["prompt"])      # quick mode does not send the paper
        self.assertFalse(self.ai.sessions.describe(self.main, "claude")["exists"])

    def test_session_sends_paper_then_changes(self):
        self.write("paper/.texfleet-notes.md", "Venue: USENIX Security\n")
        view, call = self.run_job(mode="session", action="edit")
        self.assertEqual(view["state"], "done", view["error"])
        self.assertNotIn("--resume", call["argv"])
        for text in ("Alpha text.", "Beta text.", "\\input{sec/a}", "USENIX Security"):
            self.assertIn(text, call["prompt"])
        d = self.ai.sessions.describe(self.main, "claude")
        self.assertEqual((d["session_id"], d["turns"], d["context_tokens"], d["context_window"]),
                         ("sess-1", 1, 1010, 200000))
        self.assertEqual({f["status"] for f in d["files"]}, {"current"})
        time.sleep(0.01)
        self.write("paper/sec/b.tex", "\\section{Design}\nBeta text, revised by hand.\n")
        d = self.ai.sessions.describe(self.main, "claude")
        self.assertEqual({os.path.basename(f["path"]): f["status"] for f in d["files"]},
                         {"main.tex": "current", "a.tex": "current", "b.tex": "changed"})
        view, call = self.run_job(mode="session", action="task", instruction="fix it", selection="")
        self.assertEqual(call["argv"][call["argv"].index("--resume") + 1], "sess-1")
        self.assertIn("acceptEdits", call["argv"])
        self.assertIn("revised by hand", call["prompt"])
        self.assertNotIn("Alpha text.", call["prompt"])     # unchanged files are not sent again
        d = self.ai.sessions.describe(self.main, "claude")
        self.assertEqual((d["turns"], {f["status"] for f in d["files"]}), (2, {"current"}))
        self.ai.sessions.save(self.main, "claude", None)
        self.assertFalse(self.ai.sessions.describe(self.main, "claude")["exists"])

    def test_section_review(self):
        self.write("paper/main.tex", "\\documentclass{article}\n\\begin{document}\n\\input{sec/a}\n"
                   "\\section{Design}\n\\input{sec/b}\n\\end{document}\n")
        self.write("paper/sec/b.tex", "Beta text.\n\n\\subsection{Detail}\nGamma text.\n")
        sec = latex.section_spans(self.main, self.main, 4)
        self.assertEqual([(os.path.basename(s["file"]), s["line_from"], s["line_to"]) for s in sec["spans"]],
                         [("main.tex", 4, 4), ("b.tex", 1, 5)])     # the \input line itself is left out
        view, call = self.run_job(mode="session", action="review", file=self.main, line_from=4,
                                  instruction="polish", selection="")
        self.assertEqual(view["state"], "done", view["error"])
        self.assertIn("4| \\section{Design}", call["prompt"])
        self.assertIn("3| \\subsection{Detail}", call["prompt"])
        self.assertEqual(view["summary"], "fine")
        self.assertEqual([(e["line_from"], e["original"], e["revised"], e["why"]) for e in view["edits"]],
                         [(4, "\\section{Design}", "REVISED LINE", "clearer")])   # the bad file is dropped
        with self.assertRaises(self.agents.AiError):
            self.ai.start({"agent": "claude", "mode": "quick", "action": "review", "main": self.main,
                           "cwd": self.tmp, "file": self.main, "line_from": 2})

    def test_unknown_or_missing_agent(self):
        with self.assertRaises(self.agents.AiError):
            self.ai.start({"agent": "codex", "mode": "quick", "action": "edit", "cwd": self.tmp})
        with self.assertRaises(self.agents.AiError):
            self.ai.start({"agent": "claude", "mode": "session", "action": "edit", "cwd": self.tmp})


class Packaging(unittest.TestCase):
    def test_zipapp_runs(self):
        from texfleet.remote import package_bytes
        data = package_bytes()
        self.assertTrue(data.startswith(b"#!/usr/bin/env python3\n"))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "texfleet")
            with open(p, "wb") as f:
                f.write(data)
            out = subprocess.run([sys.executable, p, "version"], capture_output=True, text=True,
                                 env=dict(os.environ, TEXFLEET_HOME=d))
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertTrue(out.stdout.startswith("texfleet "))


@unittest.skipUnless(shutil.which("latexmk") and shutil.which("synctex"), "needs TeX")
class RealBuild(TempTree):
    def test_build_and_synctex(self):
        main = self.write("p/main.tex", "\\documentclass{article}\n\\begin{document}\n"
                          "\\section{One}\nHello world.\n\n\\input{two}\n\\end{document}\n")
        self.write("p/two.tex", "Second file \\undefinedmacro{} here.\n")
        b = latex.Builder()
        b.start(main)
        for _ in range(300):
            if b.get(main).state == "done":
                break
            time.sleep(0.1)
        st = b.status(main)
        self.assertEqual(st["state"], "done")
        self.assertFalse(st["ok"])
        errs = [i for i in st["issues"] if i["severity"] == "error"]
        self.assertEqual(errs[0]["file"], os.path.join(self.tmp, "p", "two.tex"))
        self.assertEqual(errs[0]["line"], 1)
        self.assertTrue(st["pdf_version"] and st["synctex"])
        boxes = latex.synctex_view(main, main, 4)
        self.assertTrue(boxes)
        hit = latex.synctex_edit(main, boxes[0]["page"], boxes[0]["h"] + 2, boxes[0]["v"] - 2)
        self.assertEqual(hit["file"], main)
        self.assertEqual(hit["line"], 4)


if __name__ == "__main__":
    unittest.main()
