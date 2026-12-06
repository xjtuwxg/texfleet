"""Configuration, persistent UI state and the access token.

Everything lives in one directory: $TEXFLEET_HOME, else $XDG_CONFIG_HOME/texfleet, else ~/.config/texfleet.

    config.json   user-edited settings (roots, port, bind addresses, remote machines)
    state.json    written by texfleet (pinned / manually added / hidden projects)
    token         random access token, mode 0600
    server.json   pid, port and addresses of the running server
    server.log    output of a server started in the background by `texfleet ensure`
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import threading

DEFAULT_PORT = 7878

# Directories never descended into when discovering projects, listing or searching files.
IGNORED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".cache", ".idea", ".vscode",
    ".ipynb_checkpoints", "site-packages", ".eggs", "target", ".next", ".texfleet-trash",
}


def home_dir() -> str:
    d = os.environ.get("TEXFLEET_HOME")
    if not d:
        base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
        d = os.path.join(base, "texfleet")
    os.makedirs(d, mode=0o700, exist_ok=True)
    return d


def path_in_home(name: str) -> str:
    return os.path.join(home_dir(), name)


def short_hostname() -> str:
    return socket.gethostname().split(".")[0] or "local"


def _default_roots() -> list:
    ws = os.path.expanduser("~/workspace")
    return ["~/workspace"] if os.path.isdir(ws) else ["~"]


def default_config() -> dict:
    return {
        "name": short_hostname(),
        "roots": _default_roots(),
        "port": DEFAULT_PORT,
        "bind": ["127.0.0.1"],
        "machines": [],
        "discover_depth": 3,
    }


def load_config() -> dict:
    cfg = default_config()
    p = path_in_home("config.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            user = json.load(f)
        if not isinstance(user, dict):
            raise SystemExit(f"{p}: expected a JSON object")
        cfg.update(user)
    if isinstance(cfg.get("bind"), str):
        cfg["bind"] = [cfg["bind"]]
    cfg["roots"] = [norm(r) for r in cfg.get("roots") or []]
    return cfg


def save_config(cfg: dict) -> None:
    out = dict(cfg)
    out["roots"] = [unexpand(r) for r in out.get("roots", [])]
    write_json(path_in_home("config.json"), out)


def norm(p: str) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(p)))


def unexpand(p: str) -> str:
    h = os.path.expanduser("~")
    if p == h:
        return "~"
    if p.startswith(h + os.sep):
        return "~" + p[len(h):]
    return p


def write_json(path: str, obj, mode: int = 0o600) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def get_token() -> str:
    p = path_in_home("token")
    try:
        with open(p, encoding="utf-8") as f:
            tok = f.read().strip()
        if tok:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(tok + "\n")
    return tok


class State:
    """Small JSON store for things the UI changes: pinned, added and hidden projects."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._path = path_in_home("state.json")
        data = read_json(self._path, {}) or {}
        self.pinned = list(data.get("pinned", []))
        self.added = list(data.get("added", []))
        self.hidden = list(data.get("hidden", []))

    def _save(self) -> None:
        write_json(self._path, {"pinned": self.pinned, "added": self.added, "hidden": self.hidden})

    def update(self, key: str, path: str, on: bool) -> None:
        with self._lock:
            lst = getattr(self, key)
            if on and path not in lst:
                lst.append(path)
            elif not on and path in lst:
                lst.remove(path)
            self._save()
