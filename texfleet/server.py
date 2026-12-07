"""HTTP server: static UI, the JSON API for this machine, and proxying to remote machines.

URL layout
  /                       the UI (index.html)
  /static/...             UI assets (public)
  /auth                   POST {"token"} -> sets the session cookie
  /api/...                this machine's API
  /hub/machines           this machine plus configured remote machines
  /hub/deploy/<name>      copy this texfleet to a remote machine over ssh
  /m/<machine>/api/...    the API of <machine> (this one, or proxied to a remote)

Every /api, /hub and /m request needs the token (cookie or "Authorization: Bearer").
Every POST also needs the "X-Texfleet: 1" header, which a cross-site form cannot send.
"""

from __future__ import annotations

import hmac
import json
import os
import pkgutil
import platform
import re
import shutil
import socket
import socketserver
import sys
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from texfleet import __version__, agents, files, latex, projects
from texfleet.config import State, get_token, path_in_home, write_json
from texfleet.files import FsError
from texfleet.remote import Hub, RemoteError, package_bytes

MAX_BODY = 64 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, status: int, msg: str) -> None:
        super().__init__(msg)
        self.status = status
        self.msg = msg


class Raw:
    """A non-JSON response body (file contents)."""

    def __init__(self, path: str, mime: str, download: bool = False) -> None:
        self.path = path
        self.mime = mime
        self.download = download


class App:
    def __init__(self, cfg: dict) -> None:
        self.cfg = cfg
        self.name = cfg["name"]
        self.token = get_token()
        self.state = State()
        self.sandbox = files.Sandbox(cfg["roots"], self.state.added)
        self.projects = projects.Projects(cfg, self.state)
        self.builder = latex.Builder()
        self.ai = agents.AI(cfg)
        self.hub = Hub(cfg)
        self.started = time.time()
        self._static_cache = {}
        self.cookie = f"texfleet_{cfg.get('port', 7878)}"

    # ------------------------------------------------------------ helpers

    def check_token(self, tok: str) -> bool:
        return bool(tok) and hmac.compare_digest(tok.encode(), self.token.encode())

    def static(self, rel: str):
        if rel in self._static_cache:
            return self._static_cache[rel]
        if ".." in rel.split("/"):
            return None
        try:
            data = pkgutil.get_data("texfleet", "static/" + rel)
        except (OSError, ValueError):
            data = None
        if data is not None and "vendor/" in rel:
            self._static_cache[rel] = data   # vendor files never change at runtime
        return data

    def p(self, q: dict, key: str = "path") -> str:
        return self.sandbox.resolve(q.get(key, ""))

    def main_of(self, q: dict) -> str:
        main = self.p(q, "main")
        if not main.endswith(".tex") or not os.path.isfile(main):
            raise ApiError(400, f"not a .tex file: {main}")
        return main

    # ------------------------------------------------------------ local API

    def api(self, method: str, path: str, q: dict, body, handler) -> object:
        route = (method, path)
        if route == ("GET", "/api/info"):
            return {"name": self.name, "hostname": socket.gethostname(), "version": __version__,
                    "platform": f"{platform.system()} {platform.machine()}",
                    "python": platform.python_version(), "roots": self.cfg["roots"],
                    "home": os.path.expanduser("~"), "tools": latex.tools(),
                    "pid": os.getpid(), "started": self.started}
        if route == ("GET", "/api/projects"):
            return {"projects": self.projects.list(refresh=q.get("refresh") == "1"),
                    "tmux": projects.tmux_sessions()}
        if route == ("POST", "/api/projects/pin"):
            self.state.update("pinned", self.p(body), bool(body.get("on", True)))
            return {"ok": True}
        if route == ("POST", "/api/projects/add"):
            path = files.norm(body.get("path", ""))
            if not os.path.isdir(path):
                raise ApiError(404, f"not a directory: {path}")
            self.state.update("added", path, True)
            self.state.update("hidden", path, False)
            self.projects.invalidate()
            return {"ok": True, "path": path}
        if route == ("POST", "/api/projects/hide"):
            path = self.p(body)
            self.state.update("hidden", path, True)
            self.state.update("added", path, False)
            self.state.update("pinned", path, False)
            self.projects.invalidate()
            return {"ok": True}
        if route == ("GET", "/api/project"):
            path = self.p(q)
            if not os.path.isdir(path):
                raise ApiError(404, f"not a directory: {path}")
            papers, _ = projects.find_papers(path)
            return {"path": path, "name": os.path.basename(path), "papers": papers,
                    "git": projects.git_info(path)}
        if route == ("GET", "/api/ls"):
            return {"path": self.p(q), "entries": files.list_dir(self.p(q))}
        if route == ("POST", "/api/ls"):
            out = {}
            for p in body.get("paths", [])[:200]:
                try:
                    out[p] = files.list_dir(self.sandbox.resolve(p))
                except FsError:
                    out[p] = None
            return out
        if route == ("GET", "/api/file"):
            return files.read_text(self.p(q))
        if route == ("GET", "/api/raw"):
            path = self.p(q)
            if not os.path.isfile(path):
                raise ApiError(404, "no such file")
            return Raw(path, files.guess_mime(path), q.get("download") == "1")
        if route == ("POST", "/api/file"):
            res = files.write_text(self.p(body), body.get("content", ""),
                                   body.get("base"), bool(body.get("force")),
                                   body.get("encoding") or "utf-8")
            return res
        if route == ("POST", "/api/stat"):
            out = {}
            for p in body.get("paths", [])[:500]:
                try:
                    out[p] = files.stat_entry(self.sandbox.resolve(p))
                except FsError:
                    out[p] = None
            return out
        if route == ("POST", "/api/mkdir"):
            files.make_dir(self.p(body))
            return {"ok": True}
        if route == ("POST", "/api/touch"):
            files.new_file(self.p(body))
            return {"ok": True}
        if route == ("POST", "/api/rename"):
            files.rename(self.p(body, "from"), self.p(body, "to"))
            return {"ok": True}
        if route == ("POST", "/api/delete"):
            path = self.p(body)
            proj = self.p(body, "project") if body.get("project") else os.path.dirname(path)
            if path == proj:
                raise ApiError(400, "refusing to delete the project directory itself")
            return {"ok": True, "trash": files.delete(path, path_in_home("trash"))}
        if route == ("POST", "/api/upload"):
            dest = self.p(q)
            length = int(handler.headers.get("Content-Length") or 0)
            if length > MAX_BODY:
                raise ApiError(413, "upload too large")
            files.save_upload(dest, handler.rfile, length)
            handler._body_consumed = True
            return {"ok": True, "path": dest}
        if route == ("GET", "/api/files"):
            return files.list_files(self.p(q))
        if route == ("GET", "/api/search"):
            return files.search(self.p(q), q.get("q", ""), q.get("regex") == "1",
                                q.get("case") == "1", q.get("glob", ""))
        if route == ("POST", "/api/build"):
            main = self.main_of(body)
            b = self.builder.start(main, force=bool(body.get("force")))
            return {"id": b.id, "state": b.state}
        if route == ("POST", "/api/build/stop"):
            self.builder.stop(self.main_of(body))
            return {"ok": True}
        if route == ("GET", "/api/build"):
            return self.builder.status(self.main_of(q), int(q.get("since", "0") or 0))
        if route == ("GET", "/api/synctex/view"):
            try:
                return {"boxes": latex.synctex_view(self.main_of(q), self.p(q, "file"),
                                                    int(q.get("line", "1")), int(q.get("col", "0")))}
            except RuntimeError as e:
                raise ApiError(501, str(e))
        if route == ("GET", "/api/synctex/edit"):
            try:
                res = latex.synctex_edit(self.main_of(q), int(q.get("page", "1")),
                                         float(q.get("x", "0")), float(q.get("y", "0")))
            except RuntimeError as e:
                raise ApiError(501, str(e))
            if res is None:
                raise ApiError(404, "no source position found (was the PDF built with SyncTeX?)")
            return res
        if route == ("GET", "/api/outline"):
            out = latex.outline(self.main_of(q))
            return out
        if route == ("GET", "/api/wordcount"):
            return {"words": latex.word_count(self.main_of(q))}
        if route == ("GET", "/api/git"):
            path = self.p(q)
            if not shutil.which("git"):
                return {"repo": False, "error": "git is not installed"}
            return projects.git_status(path)
        if route == ("GET", "/api/git/diff"):
            return {"diff": projects.git_diff(self.p(q, "repo"), self.p(q), q.get("rev", "HEAD"))}
        if path.startswith("/api/ai/"):
            try:
                return self.ai_api(route, q, body)
            except agents.AiError as e:
                raise ApiError(e.status, e.msg)
        raise ApiError(404, f"no such endpoint: {method} {path}")

    def ai_api(self, route, q: dict, body) -> object:
        ai = self.ai
        if route == ("GET", "/api/ai/agents"):
            return {"enabled": ai.enabled, "agents": ai.agents(refresh=q.get("refresh") == "1")}
        if route == ("POST", "/api/ai/run"):
            req = {k: body.get(k) for k in ("agent", "mode", "action", "instruction", "selection",
                                            "before", "after", "label", "log")}
            for k in ("selection", "before", "after", "instruction", "label", "log"):
                req[k] = str(req[k] or "")
            req["main"] = self.main_of(body) if body.get("main") else ""
            req["file"] = self.p(body, "file") if body.get("file") else ""
            for k in ("line_from", "line_to"):
                req[k] = int(body.get(k) or 0) or None
            proj = self.p(body, "project") if body.get("project") else ""
            req["cwd"] = os.path.dirname(req["main"]) if req["main"] else \
                (proj or os.path.dirname(req["file"]) or "")
            if not req["cwd"] or not os.path.isdir(req["cwd"]):
                raise ApiError(400, "no paper, project or file given")
            return ai.start(req).view()
        if route == ("GET", "/api/ai/job"):
            return ai.job(q.get("id", ""), int(q.get("since", "0") or 0))
        if route == ("POST", "/api/ai/stop"):
            ai.stop(str(body.get("id", "")))
            return {"ok": True}
        if route == ("GET", "/api/ai/session"):
            main = self.main_of(q)
            aid = q.get("agent", "")
            adapter = None
            try:
                adapter = ai.adapter(aid)
            except agents.AiError:
                pass
            return ai.sessions.describe(main, aid, adapter)
        if route == ("POST", "/api/ai/session/reset"):
            ai.sessions.save(self.main_of(body), str(body.get("agent", "")), None)
            return {"ok": True}
        if route == ("POST", "/api/ai/notes"):
            return {"path": ai.notes(self.main_of(body))}
        raise ApiError(404, f"no such endpoint: {route[0]} {route[1]}")

    def hub_api(self, method: str, path: str, body) -> object:
        if (method, path) == ("GET", "/hub/machines"):
            me = {"name": self.name, "kind": "local", "status": "online", "error": "",
                  "version": __version__, "self": True}
            return {"self": self.name, "machines": [me] + [m.describe() for m in
                                                           self.hub.machines.values()]}
        m = re.match(r"^/hub/(deploy|connect)/([^/]+)$", path)
        if m and method == "POST":
            mach = self.hub.get(urllib.parse.unquote(m.group(2)))
            if m.group(1) == "deploy":
                out = mach.deploy(package_bytes())
                mach.ensure()
                return {"ok": True, "output": out, "machine": mach.describe()}
            mach.status = "idle"
            mach.close_tunnel()
            mach.ensure()
            return {"ok": True, "machine": mach.describe()}
        raise ApiError(404, f"no such endpoint: {method} {path}")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = f"texfleet/{__version__}"
    app: App = None  # set by make_handler
    quiet = True

    def log_message(self, fmt, *args) -> None:  # noqa: D401
        if not self.quiet:
            sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_HEAD(self):
        self.dispatch("GET", head=True)

    # ------------------------------------------------------------ responses

    def send_json(self, status: int, obj, extra_headers=None) -> None:
        data = json.dumps(obj, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra_headers or []):
            self.send_header(k, v)
        self.end_headers()
        if not self._head:
            self.wfile.write(data)

    def send_bytes(self, status: int, data: bytes, mime: str, cache: str = "no-cache",
                   etag: str = None) -> None:
        if etag and self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
        self.end_headers()
        if not self._head:
            self.wfile.write(data)

    def send_file(self, raw: Raw) -> None:
        size = os.path.getsize(raw.path)
        self.send_response(200)
        self.send_header("Content-Type", raw.mime)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        # Uploaded SVG/HTML must not run script in the UI's origin.
        self.send_header("Content-Security-Policy", "sandbox; default-src 'none'; "
                         "img-src data: 'self'; style-src 'unsafe-inline'")
        self.send_header("X-Content-Type-Options", "nosniff")
        if raw.download:
            name = os.path.basename(raw.path).replace('"', "")
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        self.end_headers()
        if self._head:
            return
        with open(raw.path, "rb") as f:
            shutil.copyfileobj(f, self.wfile, 256 * 1024)

    # ------------------------------------------------------------ dispatch

    def authed(self) -> bool:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer ") and self.app.check_token(auth[7:].strip()):
            return True
        cookies = self.headers.get("Cookie", "")
        for part in cookies.split(";"):
            k, _, v = part.strip().partition("=")
            if k == self.app.cookie and self.app.check_token(v):
                return True
        return False

    def read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise ApiError(413, "request too large")
        return self.rfile.read(length) if length else b""

    def dispatch(self, method: str, head: bool = False) -> None:
        self._head = head
        self._body_consumed = False
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        q = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query, keep_blank_values=True).items()}
        try:
            if path in ("/", "/index.html"):
                return self.serve_index(q)
            if path.startswith("/static/"):
                return self.serve_static(path[len("/static/"):])
            if path == "/favicon.ico":
                return self.serve_static("favicon.svg")
            if path == "/auth" and method == "POST":
                return self.handle_auth()
            if path == "/ping":
                return self.send_json(200, {"ok": True, "version": __version__})
            if not self.authed():
                self.close_connection_if_body(method)
                return self.send_json(401, {"error": "unauthorized"})
            if method == "POST" and self.headers.get("X-Texfleet") != "1":
                self.close_connection_if_body(method)
                return self.send_json(403, {"error": "missing X-Texfleet header"})
            if path.startswith("/m/"):
                _, _, rest = path.partition("/m/")
                name, _, sub = rest.partition("/")
                name = urllib.parse.unquote(name)
                if name in (self.app.name, "local"):
                    return self.local_api(method, "/" + sub, q)
                return self.proxy(method, name, "/" + sub + ("?" + url.query if url.query else ""))
            if path.startswith("/api/"):
                return self.local_api(method, path, q)
            if path.startswith("/hub/"):
                body = self.json_body(method)
                return self.send_json(200, self.app.hub_api(method, path, body))
            self.send_json(404, {"error": "not found"})
        except ApiError as e:
            self.send_json(e.status, {"error": e.msg})
        except FsError as e:
            self.send_json(e.status, {"error": e.msg})
        except RemoteError as e:
            self.send_json(502, {"error": str(e)})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            try:
                self.send_json(500, {"error": f"{type(e).__name__}: {e}"})
            except OSError:
                pass

    def close_connection_if_body(self, method: str) -> None:
        if method == "POST" and int(self.headers.get("Content-Length") or 0):
            self.close_connection = True

    def json_body(self, method: str):
        if method != "POST":
            return {}
        raw = self.read_body()
        if not raw:
            return {}
        try:
            body = json.loads(raw)
        except ValueError:
            raise ApiError(400, "invalid JSON body")
        if not isinstance(body, dict):
            raise ApiError(400, "JSON body must be an object")
        return body

    def local_api(self, method: str, path: str, q: dict) -> None:
        if not path.startswith("/api/"):
            raise ApiError(404, "not found")
        is_upload = path == "/api/upload"
        body = {} if is_upload else self.json_body(method)
        try:
            res = self.app.api(method, path, q, body, self)
        except OSError as e:
            if is_upload and not self._body_consumed:
                self.close_connection = True
            raise ApiError(500 if not isinstance(e, PermissionError) else 403, str(e))
        except (ApiError, FsError):
            if is_upload and not self._body_consumed:
                self.close_connection = True
            raise
        if isinstance(res, Raw):
            return self.send_file(res)
        self.send_json(200, res)

    def proxy(self, method: str, name: str, sub: str) -> None:
        mach = self.app.hub.get(name)
        body = self.read_body() if method == "POST" else None
        mach.ensure()
        try:
            conn, resp = mach.open(method, sub, dict(self.headers.items()), body)
        except OSError:
            # The tunnel may have died silently: reconnect once.
            mach.status = "idle"
            mach.ensure()
            conn, resp = mach.open(method, sub, dict(self.headers.items()), body)
        try:
            self.send_response(resp.status)
            length = resp.getheader("Content-Length")
            for k in ("Content-Type", "Content-Length", "Cache-Control", "ETag",
                      "Content-Disposition", "Content-Security-Policy", "X-Content-Type-Options"):
                v = resp.getheader(k)
                if v is not None:
                    self.send_header(k, v)
            if length is None:
                self.close_connection = True
            self.end_headers()
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                if not self._head:
                    self.wfile.write(chunk)
        finally:
            conn.close()

    # ------------------------------------------------------------ pages

    def serve_index(self, q: dict) -> None:
        tok = q.get("token")
        if tok:
            if self.app.check_token(tok):
                # Trade the token in the URL for a cookie and drop it from the address bar.
                self.send_response(303)
                self.send_header("Location", "/")
                self.send_header("Set-Cookie", self.cookie_header(tok))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        data = self.app.static("index.html")
        if data is None:
            return self.send_json(500, {"error": "UI assets missing"})
        data = data.replace(b"__VERSION__", __version__.encode())
        self.send_bytes(200, data, "text/html; charset=utf-8", "no-cache")

    def cookie_header(self, tok: str) -> str:
        return f"{self.app.cookie}={tok}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000"

    def handle_auth(self) -> None:
        if self.headers.get("X-Texfleet") != "1":
            return self.send_json(403, {"error": "missing X-Texfleet header"})
        body = self.json_body("POST")
        tok = str(body.get("token", "")).strip()
        if not self.app.check_token(tok):
            time.sleep(0.5)
            return self.send_json(401, {"error": "wrong token"})
        self.send_json(200, {"ok": True}, [("Set-Cookie", self.cookie_header(tok))])

    def serve_static(self, rel: str) -> None:
        data = self.app.static(rel)
        if data is None:
            return self.send_json(404, {"error": "not found"})
        ext = os.path.splitext(rel)[1]
        mime = {".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
                ".svg": "image/svg+xml", ".html": "text/html", ".json": "application/json"
                }.get(ext, "application/octet-stream")
        etag = '"%s-%08x"' % (__version__, zlib.crc32(data))
        self.send_bytes(200, data, mime + ("; charset=utf-8" if mime.startswith("text") else ""),
                        "no-cache", etag)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self) -> None:
        # HTTPServer.server_bind() calls socket.getfqdn(), a reverse DNS lookup that can block
        # for many seconds on macOS. server_name is never used, so skip it.
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


def resolve_bind(addr: str) -> str:
    if addr == "tailscale":
        import subprocess
        try:
            out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True,
                                 timeout=5)
            ip = out.stdout.split()[0]
        except (OSError, IndexError, subprocess.TimeoutExpired):
            raise SystemExit("could not determine the Tailscale IPv4 address (is tailscale up?)")
        return ip
    if addr == "localhost":
        return "127.0.0.1"
    return addr


def serve(cfg: dict, quiet: bool = False, on_ready=None) -> None:
    app = App(cfg)
    handler = type("BoundHandler", (Handler,), {"app": app, "quiet": True})
    binds = [resolve_bind(b) for b in cfg["bind"]] or ["127.0.0.1"]
    port = int(cfg.get("port", 7878))
    servers = []
    for addr in binds:
        try:
            srv = Server((addr, port), handler)
        except OSError as e:
            for s in servers:
                s.server_close()
            raise SystemExit(f"cannot listen on {addr}:{port}: {e}")
        port = srv.server_address[1]
        servers.append(srv)
    app.cookie = f"texfleet_{port}"
    cfg["port"] = port
    info = {"pid": os.getpid(), "port": port, "binds": binds, "version": __version__,
            "name": app.name}
    write_json(path_in_home("server.json"), info)
    threads = []
    for srv in servers[1:]:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        threads.append(t)
    if not quiet:
        print(f"texfleet {__version__} serving {app.name} (roots: {', '.join(cfg['roots'])})")
        for addr in binds:
            print(f"  http://{addr}:{port}/?token={app.token}")
        if app.hub.machines:
            print(f"  remote machines: {', '.join(app.hub.machines)}")
        sys.stdout.flush()
    if on_ready:
        on_ready(binds, port, app.token)
    try:
        servers[0].serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        for s in servers:
            s.server_close()
        app.hub.close()
        cur = None
        try:
            with open(path_in_home("server.json")) as f:
                cur = json.load(f)
        except (OSError, ValueError):
            pass
        if cur and cur.get("pid") == os.getpid():
            try:
                os.remove(path_in_home("server.json"))
            except OSError:
                pass
