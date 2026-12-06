"""Remote machines. A texd server can stand in front of other machines' texd servers:

  ssh transport   `ssh HOST texd ensure` starts texd there if needed and reports its port and
                  token, then `ssh -N -L` forwards a local port to it. Nothing is exposed on
                  the network; this works with any ssh alias, including Tailscale hostnames.
  url transport   talk to a texd that listens on a reachable address (e.g. its Tailscale IP)
                  directly, with the token from the config (or fetched over ssh).

Requests to /m/<name>/api/... are forwarded to that machine's /api/... unchanged.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import zipfile

from texd import __version__

SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=20",
            "-o", "ServerAliveCountMax=3"]
DEFAULT_REMOTE_CMD = "~/.local/bin/texd"


class RemoteError(Exception):
    pass


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _wait_port(host: str, port: int, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            time.sleep(0.15)
    return False


class Machine:
    def __init__(self, spec: dict) -> None:
        self.name = spec["name"]
        self.ssh = spec.get("ssh")
        self.url = spec.get("url")
        self.token = spec.get("token")
        self.remote_cmd = spec.get("command", DEFAULT_REMOTE_CMD)
        self.status = "idle"         # idle | connecting | online | error
        self.error = ""
        self.remote_version = None
        self.host = None
        self.port = None
        self.tunnel = None
        self._lock = threading.Lock()
        self.last_ok = 0.0

    def describe(self) -> dict:
        return {"name": self.name, "kind": "ssh" if self.ssh and not self.url else "url",
                "ssh": self.ssh, "url": self.url, "status": self.status, "error": self.error,
                "version": self.remote_version, "self": False}

    def _ssh(self, command: str, stdin: bytes = None, timeout: float = 40):
        argv = ["ssh"] + SSH_OPTS + [self.ssh, command]
        return subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout)

    def _remote_ensure(self) -> dict:
        try:
            out = self._ssh(f"{self.remote_cmd} ensure")
        except subprocess.TimeoutExpired:
            raise RemoteError(f"ssh {self.ssh}: timed out")
        err = out.stderr.decode(errors="replace").strip()
        if out.returncode == 127 or "not found" in err.lower() and not out.stdout.strip():
            raise RemoteError(f"texd is not installed on {self.ssh} ({self.remote_cmd}). "
                              f"Deploy it from the dashboard or run: texd deploy {self.ssh}")
        if out.returncode != 0:
            raise RemoteError(f"ssh {self.ssh} failed ({out.returncode}): {err[-400:]}")
        lines = [l for l in out.stdout.decode(errors="replace").splitlines() if l.startswith("{")]
        if not lines:
            raise RemoteError(f"unexpected reply from {self.ssh}: {out.stdout[:200]!r}")
        return json.loads(lines[-1])

    def _alive(self) -> bool:
        if self.url:
            return self.status == "online"
        return self.tunnel is not None and self.tunnel.poll() is None and self.port is not None

    def ensure(self) -> None:
        with self._lock:
            if self.status == "online" and self._alive():
                return
            self.status = "connecting"
            self.error = ""
            try:
                self._connect()
                self.status = "online"
                self.last_ok = time.time()
            except Exception as e:  # noqa: BLE001
                self.status = "error"
                self.error = str(e)
                self.close_tunnel()
                raise RemoteError(self.error)

    def _connect(self) -> None:
        if self.url:
            u = urllib.parse.urlparse(self.url)
            self.host = u.hostname
            self.port = u.port or 80
            if not self.token:
                if not self.ssh:
                    raise RemoteError("url machines need a token (or an ssh alias to fetch it)")
                self.token = self._remote_ensure()["token"]
        else:
            info = self._remote_ensure()
            self.token = info["token"]
            self.remote_version = info.get("version")
            self.close_tunnel()
            lport = _free_port()
            fwd = f"127.0.0.1:{lport}:{info.get('host', '127.0.0.1')}:{info['port']}"
            self.tunnel = subprocess.Popen(
                ["ssh"] + SSH_OPTS + ["-N", "-o", "ExitOnForwardFailure=yes", "-L", fwd, self.ssh],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
            self.host, self.port = "127.0.0.1", lport
            if not _wait_port("127.0.0.1", lport, 15):
                err = b""
                if self.tunnel.poll() is not None:
                    err = self.tunnel.stderr.read()
                raise RemoteError(f"ssh tunnel to {self.ssh} failed: "
                                  f"{err.decode(errors='replace').strip()[-300:]}")
        # Verify end to end.
        status, _, body = self.request("GET", "/api/info", {}, None, check=False)
        if status != 200:
            raise RemoteError(f"{self.name}: /api/info returned {status}: {body[:200]!r}")
        self.remote_version = json.loads(body).get("version")

    def close_tunnel(self) -> None:
        if self.tunnel is not None:
            try:
                self.tunnel.terminate()
                self.tunnel.wait(timeout=3)
            except Exception:  # noqa: BLE001
                pass
            self.tunnel = None

    def open(self, method: str, path: str, headers: dict, body):
        """Send a request; returns the live http.client response (caller streams it)."""
        conn = http.client.HTTPConnection(self.host, self.port, timeout=180)
        hdrs = {k: v for k, v in headers.items()
                if k.lower() in ("content-type", "content-length", "x-texd", "accept",
                                 "if-none-match", "range")}
        hdrs["Authorization"] = f"Bearer {self.token}"
        conn.request(method, path, body=body, headers=hdrs)
        return conn, conn.getresponse()

    def request(self, method, path, headers, body, check=True):
        conn, resp = self.open(method, path, headers, body)
        try:
            data = resp.read()
            return resp.status, resp.getheaders(), data
        finally:
            conn.close()

    def deploy(self, payload: bytes) -> str:
        if not self.ssh:
            raise RemoteError("deploy needs an ssh alias for this machine")
        target = self.remote_cmd
        q = shlex.quote
        # `~` must stay unquoted for the remote shell to expand it.
        if target.startswith("~/"):
            tgt = "~/" + q(target[2:])
        else:
            tgt = q(target)
        script = (f"t={tgt}; mkdir -p \"$(dirname \"$t\")\" && cat > \"$t.tmp\" && "
                  f"chmod 755 \"$t.tmp\" && mv \"$t.tmp\" \"$t\" && \"$t\" version")
        out = self._ssh(script, stdin=payload, timeout=120)
        if out.returncode != 0:
            raise RemoteError(out.stderr.decode(errors="replace").strip()[-400:] or
                              f"deploy failed ({out.returncode})")
        with self._lock:
            self.status = "idle"
            self.close_tunnel()
        return out.stdout.decode(errors="replace").strip()


class Hub:
    def __init__(self, cfg: dict) -> None:
        self.machines = {}
        for spec in cfg.get("machines", []) or []:
            if not isinstance(spec, dict) or not spec.get("name"):
                continue
            if not spec.get("ssh") and not spec.get("url"):
                continue
            if spec["name"] in (cfg["name"], "local"):
                continue
            self.machines[spec["name"]] = Machine(spec)

    def get(self, name: str) -> Machine:
        m = self.machines.get(name)
        if m is None:
            raise RemoteError(f"unknown machine: {name}")
        return m

    def close(self) -> None:
        for m in self.machines.values():
            m.close_tunnel()


# ---------------------------------------------------------------- packaging

def package_bytes() -> bytes:
    """This texd as a runnable zipapp: the archive we run from, or one built from the source tree."""
    loader = globals().get("__loader__")
    archive = getattr(loader, "archive", None)
    if archive and os.path.isfile(archive):
        with open(archive, "rb") as f:
            return f.read()
    pkg_dir = os.path.dirname(os.path.abspath(__file__))
    buf = io.BytesIO()
    buf.write(b"#!/usr/bin/env python3\n")
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("__main__.py", "from texd.cli import main\nmain()\n")
        for dirpath, dirnames, filenames in os.walk(pkg_dir):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            for fn in filenames:
                if fn.endswith((".pyc", ".pyo")):
                    continue
                full = os.path.join(dirpath, fn)
                arc = os.path.join("texd", os.path.relpath(full, pkg_dir))
                z.write(full, arc)
    return buf.getvalue()


def python_ok() -> bool:
    return sys.version_info >= (3, 8)


__all__ = ["Hub", "Machine", "RemoteError", "package_bytes", "__version__"]
