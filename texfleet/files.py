"""File-system operations, confined to the configured roots and manually added projects."""

from __future__ import annotations

import mimetypes
import os
import re
import shutil
import time

from texfleet.config import IGNORED_DIRS, norm

MAX_TEXT = 8 * 1024 * 1024          # largest file opened in the editor
MAX_SEARCH_FILE = 2 * 1024 * 1024   # larger files are skipped by search
TEXT_EXTS = {
    ".tex", ".sty", ".cls", ".bib", ".bst", ".bbl", ".ltx", ".dtx", ".ins", ".tikz", ".pgf",
    ".txt", ".md", ".rst", ".py", ".js", ".mjs", ".ts", ".json", ".jsonl", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".csv", ".tsv", ".sh", ".zsh", ".bash", ".c", ".h", ".cc", ".cpp",
    ".hpp", ".rs", ".go", ".java", ".log", ".blg", ".aux", ".html", ".css", ".xml", ".svg",
}
# Build products that would drown real matches unless asked for with a file filter.
SEARCH_SKIP = (".aux", ".log", ".bbl", ".blg", ".fls", ".fdb_latexmk", ".out", ".toc", ".lof",
               ".lot", ".synctex", ".bcf", ".run.xml", ".nav", ".snm", ".pdf", ".min.js", ".map")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("text/plain", ".tex")
mimetypes.add_type("text/plain", ".bib")
mimetypes.add_type("text/plain", ".log")
mimetypes.add_type("text/markdown", ".md")
mimetypes.add_type("image/svg+xml", ".svg")


class FsError(Exception):
    def __init__(self, status: int, msg: str) -> None:
        super().__init__(msg)
        self.status = status
        self.msg = msg


class Sandbox:
    """Decides which paths the API may touch: anything under a root or an added project."""

    def __init__(self, roots, extra=None) -> None:
        self.roots = [norm(r) for r in roots]
        self.extra = extra if extra is not None else []

    def allowed_bases(self):
        bases = []
        for r in list(self.roots) + list(self.extra):
            bases.append(norm(r))
            try:
                bases.append(os.path.realpath(r))
            except OSError:
                pass
        return bases

    def resolve(self, path: str) -> str:
        if not path:
            raise FsError(400, "missing path")
        p = norm(path)
        for base in self.allowed_bases():
            if p == base or p.startswith(base.rstrip(os.sep) + os.sep):
                return p
        raise FsError(403, f"path outside the configured roots: {path}")


def version_of(st: os.stat_result) -> str:
    return f"{st.st_mtime_ns}-{st.st_size}"


def stat_entry(path: str):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {"mtime": st.st_mtime, "size": st.st_size, "version": version_of(st),
            "dir": os.path.isdir(path)}


def list_dir(path: str) -> list:
    if not os.path.isdir(path):
        raise FsError(404, f"not a directory: {path}")
    out = []
    try:
        names = os.listdir(path)
    except PermissionError:
        raise FsError(403, f"permission denied: {path}")
    for name in names:
        if name in (".git", ".DS_Store", ".texfleet-trash"):
            continue
        full = os.path.join(path, name)
        try:
            st = os.stat(full)
        except OSError:  # dangling symlink
            continue
        is_dir = os.path.isdir(full)
        out.append({"name": name, "dir": is_dir, "size": 0 if is_dir else st.st_size,
                    "mtime": st.st_mtime, "link": os.path.islink(full)})
    out.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    return out


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:8192]


def read_text(path: str) -> dict:
    try:
        st = os.stat(path)
    except FileNotFoundError:
        raise FsError(404, f"no such file: {path}")
    if os.path.isdir(path):
        raise FsError(400, f"is a directory: {path}")
    if st.st_size > MAX_TEXT:
        raise FsError(413, f"file too large to edit ({st.st_size} bytes)")
    with open(path, "rb") as f:
        data = f.read()
    if looks_binary(data):
        return {"binary": True, "size": st.st_size, "version": version_of(st)}
    try:
        text = data.decode("utf-8")
        enc = "utf-8"
    except UnicodeDecodeError:
        text = data.decode("latin-1")
        enc = "latin-1"
    return {"content": text, "encoding": enc, "size": st.st_size, "version": version_of(st),
            "mtime": st.st_mtime}


def write_text(path: str, content: str, base_version, force: bool, encoding: str = "utf-8") -> dict:
    """Write a file unless it changed on disk since `base_version` was read (409)."""
    exists = os.path.exists(path)
    if exists and not force and base_version:
        cur = version_of(os.stat(path))
        if cur != base_version:
            raise FsError(409, "file changed on disk")
    if not exists and not os.path.isdir(os.path.dirname(path)):
        raise FsError(404, "parent directory does not exist")
    data = content.encode(encoding or "utf-8", errors="replace")
    # Write in place (not rename) so hard links, permissions and inotify watchers survive.
    mode = os.stat(path).st_mode if exists else None
    with open(path, "wb") as f:
        f.write(data)
    if mode is not None:
        os.chmod(path, mode & 0o7777)
    st = os.stat(path)
    return {"version": version_of(st), "mtime": st.st_mtime, "size": st.st_size}


def make_dir(path: str) -> None:
    if os.path.exists(path):
        raise FsError(409, "already exists")
    os.makedirs(path)


def new_file(path: str) -> None:
    if os.path.exists(path):
        raise FsError(409, "already exists")
    if not os.path.isdir(os.path.dirname(path)):
        raise FsError(404, "parent directory does not exist")
    open(path, "x").close()


def rename(src: str, dst: str) -> None:
    if not os.path.exists(src):
        raise FsError(404, "no such file")
    if os.path.exists(dst):
        raise FsError(409, "destination exists")
    os.rename(src, dst)


def delete(path: str, trash_root: str) -> str:
    """Move a file or directory into texfleet's trash folder rather than deleting it outright."""
    if not os.path.lexists(path):
        raise FsError(404, "no such file")
    trash = os.path.join(trash_root, time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(trash, exist_ok=True)
    dst = os.path.join(trash, os.path.basename(path))
    shutil.move(path, dst)
    return dst


def save_upload(path: str, stream, length: int) -> None:
    if os.path.exists(path):
        raise FsError(409, "already exists")
    remaining = length
    with open(path, "wb") as f:
        while remaining > 0:
            chunk = stream.read(min(65536, remaining))
            if not chunk:
                break
            f.write(chunk)
            remaining -= len(chunk)


def guess_mime(path: str) -> str:
    mt, _ = mimetypes.guess_type(path)
    if mt:
        return mt
    ext = os.path.splitext(path)[1].lower()
    return "text/plain; charset=utf-8" if ext in TEXT_EXTS else "application/octet-stream"


def walk_files(root: str, limit: int = 30000):
    """Yield (relpath, fullpath) for files under root, skipping ignored directories."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if d not in IGNORED_DIRS and not d.endswith(".egg-info"))
        for fn in sorted(filenames):
            full = os.path.join(dirpath, fn)
            yield os.path.relpath(full, root), full
            n += 1
            if n >= limit:
                return


def list_files(root: str, limit: int = 30000) -> dict:
    files = [rel for rel, _ in walk_files(root, limit + 1)]
    return {"files": files[:limit], "truncated": len(files) > limit}


def search(root: str, query: str, regex: bool = False, case: bool = False,
           glob: str = "", limit: int = 1000, budget: float = 8.0) -> dict:
    if not query:
        return {"results": [], "truncated": False}
    flags = 0 if case else re.IGNORECASE
    try:
        pat = re.compile(query if regex else re.escape(query), flags)
    except re.error as e:
        raise FsError(400, f"bad regex: {e}")
    import fnmatch
    globs = [g.strip() for g in glob.split(",") if g.strip()]
    results = []
    deadline = time.monotonic() + budget
    truncated = False
    for rel, full in walk_files(root):
        if time.monotonic() > deadline or len(results) >= limit:
            truncated = True
            break
        if not globs and rel.endswith(SEARCH_SKIP):
            continue
        if globs and not any(fnmatch.fnmatch(rel, g) or fnmatch.fnmatch(os.path.basename(rel), g)
                             for g in globs):
            continue
        try:
            if os.path.getsize(full) > MAX_SEARCH_FILE:
                continue
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if looks_binary(data):
            continue
        text = data.decode("utf-8", errors="replace")
        if not pat.search(text):
            continue
        for i, line in enumerate(text.split("\n"), 1):
            m = pat.search(line)
            if m:
                results.append({"path": rel, "line": i, "col": m.start(),
                                "len": m.end() - m.start(), "text": line[:300]})
                if len(results) >= limit:
                    truncated = True
                    break
    return {"results": results, "truncated": truncated}
