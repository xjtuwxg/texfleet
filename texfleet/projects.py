"""Project discovery: git repositories (or folders holding a LaTeX document) under the roots,
the LaTeX papers inside each project, git status and the tmux sessions working in them."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from texfleet.config import IGNORED_DIRS, norm

DOCCLASS = re.compile(r"^[^%\n]*\\documentclass\s*(?:\[[^\]]*\])?\s*\{([^}]+)\}", re.M)
PAPER_SCAN_DEPTH = 4
PAPER_SCAN_MAX_ENTRIES = 6000
CACHE_SECONDS = 30


def doc_class(path: str):
    """The document class if `path` is a root LaTeX document, else None."""
    try:
        with open(path, "rb") as f:
            head = f.read(16384).decode("utf-8", errors="replace")
    except OSError:
        return None
    m = DOCCLASS.search(head)
    return m.group(1).strip() if m else None


def _is_project_dir(path: str, names) -> bool:
    if ".git" in names or ".texfleet.json" in names:
        return True
    return any(n.endswith(".tex") and doc_class(os.path.join(path, n)) for n in names)


def discover(roots, depth: int) -> list:
    """Directories under the roots that are projects. A project's subdirectories are not searched."""
    found = []
    for root in roots:
        if not os.path.isdir(root):
            continue
        stack = [(root, 0)]
        while stack:
            path, d = stack.pop()
            try:
                names = os.listdir(path)
            except OSError:
                continue
            if path != root and _is_project_dir(path, names):
                found.append(path)
                continue
            if d >= depth:
                continue
            for n in sorted(names, reverse=True):
                if n.startswith(".") or n in IGNORED_DIRS or n.endswith(".egg-info"):
                    continue
                full = os.path.join(path, n)
                if os.path.isdir(full) and not os.path.islink(full):
                    stack.append((full, d + 1))
        # A root that is itself a project (e.g. roots = ["~/workspace/my-paper"]).
        try:
            if _is_project_dir(root, os.listdir(root)) and root not in found:
                found.append(root)
        except OSError:
            pass
    return found


def load_project_config(project: str) -> dict:
    p = os.path.join(project, ".texfleet.json")
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def find_papers(project: str) -> list:
    """Root .tex documents inside a project, most likely main papers first."""
    cfg = load_project_config(project)
    papers = []
    seen = set()
    for rel in cfg.get("papers", []) or []:
        full = norm(os.path.join(project, rel))
        if os.path.isfile(full):
            papers.append({"main": full, "rel": os.path.relpath(full, project),
                           "class": doc_class(full) or "?", "configured": True})
            seen.add(full)
    entries = 0
    newest = 0.0
    stack = [(project, 0)]
    while stack:
        path, d = stack.pop()
        try:
            names = os.listdir(path)
        except OSError:
            continue
        entries += len(names)
        if entries > PAPER_SCAN_MAX_ENTRIES:
            break
        for n in names:
            full = os.path.join(path, n)
            if n.endswith(".tex"):
                try:
                    newest = max(newest, os.path.getmtime(full))
                except OSError:
                    pass
                if full in seen:
                    continue
                cls = doc_class(full)
                if cls:
                    papers.append({"main": full, "rel": os.path.relpath(full, project),
                                   "class": cls})
            elif d < PAPER_SCAN_DEPTH and not n.startswith(".") and n not in IGNORED_DIRS \
                    and not n.endswith(".egg-info") and os.path.isdir(full) \
                    and not os.path.islink(full):
                stack.append((full, d + 1))

    def rank(p):
        name = os.path.basename(p["main"])
        standalone = p["class"] in ("standalone", "minimal")
        preview = "preview" in name
        is_main = name in ("main.tex", "paper.tex", "ms.tex", "thesis.tex")
        return (not p.get("configured"), standalone or preview, not is_main,
                p["rel"].count(os.sep), p["rel"])

    papers.sort(key=rank)
    for p in papers:
        p["minor"] = p["class"] in ("standalone", "minimal") or "preview" in os.path.basename(p["main"])
    return papers, newest


def git_info(path: str):
    if not os.path.exists(os.path.join(path, ".git")) or not shutil.which("git"):
        return None
    try:
        out = subprocess.run(["git", "-C", path, "status", "--porcelain=v1", "-b"],
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    lines = out.stdout.splitlines()
    branch, ahead, behind = "?", 0, 0
    if lines and lines[0].startswith("## "):
        head = lines[0][3:]
        if head.startswith("No commits yet on "):
            head = head[len("No commits yet on "):]
        branch = head.split("...")[0].split(" ")[0]
        m = re.search(r"ahead (\d+)", head)
        ahead = int(m.group(1)) if m else 0
        m = re.search(r"behind (\d+)", head)
        behind = int(m.group(1)) if m else 0
        lines = lines[1:]
    return {"branch": branch, "dirty": len(lines), "ahead": ahead, "behind": behind}


def git_status(path: str) -> dict:
    out = subprocess.run(["git", "-C", path, "status", "--porcelain=v1", "-z", "-uall"],
                         capture_output=True, timeout=20)
    if out.returncode != 0:
        return {"repo": False, "error": out.stderr.decode(errors="replace").strip()}
    files = []
    parts = out.stdout.decode("utf-8", errors="replace").split("\0")
    i = 0
    while i < len(parts):
        ent = parts[i]
        i += 1
        if len(ent) < 4:
            continue
        x, y, p = ent[0], ent[1], ent[3:]
        item = {"x": x, "y": y, "path": p}
        if x in "RC":
            item["from"] = parts[i]
            i += 1
        files.append(item)
    info = git_info(path) or {}
    log = subprocess.run(["git", "-C", path, "log", "-n", "20",
                          "--format=%h%x09%an%x09%ct%x09%s"],
                         capture_output=True, text=True, timeout=10)
    commits = []
    for line in log.stdout.splitlines():
        h, a, t, s = (line.split("\t", 3) + ["", "", "", ""])[:4]
        commits.append({"hash": h, "author": a, "time": int(t or 0), "subject": s})
    return {"repo": True, "branch": info.get("branch"), "ahead": info.get("ahead", 0),
            "behind": info.get("behind", 0), "files": files, "commits": commits}


def git_diff(repo: str, path: str, rev: str = "HEAD") -> str:
    rel = os.path.relpath(path, repo)
    tracked = subprocess.run(["git", "-C", repo, "ls-files", "--error-unmatch", "--", rel],
                             capture_output=True, timeout=10).returncode == 0
    if tracked:
        cmd = ["git", "-C", repo, "diff", "--no-color", rev, "--", rel]
    else:
        cmd = ["git", "-C", repo, "diff", "--no-color", "--no-index", "--", "/dev/null", rel]
    out = subprocess.run(cmd, capture_output=True, timeout=20)
    return out.stdout.decode("utf-8", errors="replace")


def tmux_sessions() -> list:
    """tmux panes of this user, so the dashboard can show where agents and shells are running."""
    if not shutil.which("tmux"):
        return []
    fmt = "#{session_name}\t#{window_index}\t#{pane_index}\t#{pane_current_path}\t" \
          "#{pane_current_command}\t#{session_attached}\t#{session_activity}"
    try:
        out = subprocess.run(["tmux", "list-panes", "-a", "-F", fmt],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return []
    panes = []
    for line in out.stdout.splitlines():
        f = line.split("\t")
        if len(f) < 7:
            continue
        panes.append({"session": f[0], "window": f[1], "pane": f[2], "path": f[3],
                      "command": f[4], "attached": f[5] not in ("", "0"),
                      "activity": int(f[6] or 0)})
    return panes


class Projects:
    def __init__(self, cfg: dict, state) -> None:
        self.cfg = cfg
        self.state = state
        self._lock = threading.Lock()
        self._cache = None
        self._cache_time = 0.0

    def _describe(self, path: str) -> dict:
        papers, newest = find_papers(path)
        try:
            newest = max(newest, os.path.getmtime(os.path.join(path, ".git", "index")))
        except OSError:
            pass
        root = next((r for r in self.cfg["roots"] if path.startswith(r + os.sep)), None)
        return {"path": path, "name": os.path.basename(path) or path,
                "group": os.path.relpath(os.path.dirname(path), root) if root else "",
                "root": root, "papers": papers, "git": git_info(path),
                "modified": newest or os.path.getmtime(path),
                "pinned": path in self.state.pinned,
                "added": path in self.state.added}

    def list(self, refresh: bool = False) -> list:
        with self._lock:
            if not refresh and self._cache is not None \
                    and time.time() - self._cache_time < CACHE_SECONDS:
                return self._mark(self._cache)
        paths = discover(self.cfg["roots"], int(self.cfg.get("discover_depth", 3)))
        for p in self.state.added:
            if os.path.isdir(p) and p not in paths:
                paths.append(p)
        paths = [p for p in paths if p not in self.state.hidden]
        with ThreadPoolExecutor(max_workers=8) as ex:
            projects = list(ex.map(self._describe, paths))
        with self._lock:
            self._cache = projects
            self._cache_time = time.time()
        return self._mark(projects)

    def _mark(self, projects: list) -> list:
        for p in projects:
            p["pinned"] = p["path"] in self.state.pinned
        return projects

    def invalidate(self) -> None:
        with self._lock:
            self._cache = None

    def project_of(self, path: str):
        """The project directory containing `path` (longest match), if any."""
        best = None
        for p in self.list():
            pp = p["path"]
            if (path == pp or path.startswith(pp + os.sep)) and (best is None or len(pp) > len(best)):
                best = pp
        return best
