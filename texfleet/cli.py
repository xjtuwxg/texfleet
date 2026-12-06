"""Command line: texfleet serve | open | url | ensure | stop | deploy | add-machine | install | service."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import signal
import subprocess
import sys
import time
import urllib.request

from texfleet import __version__
from texfleet.config import (get_token, home_dir, load_config, norm, path_in_home, read_json,
                         save_config)

USAGE = """\
texfleet: a lightweight web editor for LaTeX papers on your local and remote machines.

  texfleet serve [--port N] [--bind ADDR]... [--root DIR]...   run the server in the foreground
  texfleet open                                start in the background if needed, open the browser
  texfleet url                                 print the URL (with access token) of the running server
  texfleet stop                                stop the background server
  texfleet add-machine NAME --ssh HOST         add a remote machine reached over ssh (or --url URL)
  texfleet deploy HOST                         copy this texfleet to HOST:~/.local/bin/texfleet over ssh
  texfleet install [DIR]                       install this texfleet as DIR/texfleet (default ~/.local/bin)
  texfleet service install                     start texfleet at login (systemd user unit / launchd)
  texfleet ensure                              (used over ssh) start if needed, print port and token
  texfleet version

Config: %s/config.json
"""


def _running():
    """server.json of a live server, else None."""
    info = read_json(path_in_home("server.json"))
    if not info:
        return None
    try:
        os.kill(int(info["pid"]), 0)
    except (OSError, KeyError, ValueError):
        return None
    host = _connect_host(info)
    try:
        with urllib.request.urlopen(f"http://{host}:{info['port']}/ping", timeout=2) as r:
            pong = json.load(r)
        if pong.get("ok"):
            info["live_version"] = pong.get("version")
            return info
    except (OSError, ValueError):
        return None
    return None


def _connect_host(info: dict) -> str:
    binds = info.get("binds") or ["127.0.0.1"]
    if "127.0.0.1" in binds:
        return "127.0.0.1"
    b = binds[0]
    return "127.0.0.1" if b in ("0.0.0.0", "") else b


def _self_argv() -> list:
    """How to re-run this texfleet (from a zipapp or from the source tree)."""
    loader = getattr(sys.modules["texfleet"], "__loader__", None)
    archive = getattr(loader, "archive", None)
    if archive:
        return [sys.executable, archive]
    src = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return [sys.executable, "-c", f"import sys; sys.path.insert(0, {src!r}); "
                                  "from texfleet.cli import main; main()"]


def _start_background() -> dict:
    log = open(path_in_home("server.log"), "ab")
    subprocess.Popen(_self_argv() + ["serve", "--quiet"], stdin=subprocess.DEVNULL, stdout=log,
                     stderr=log, start_new_session=True, close_fds=True)
    deadline = time.time() + 10
    while time.time() < deadline:
        info = _running()
        if info:
            return info
        time.sleep(0.15)
    raise SystemExit(f"texfleet did not start; see {path_in_home('server.log')}")


def _stop(info: dict) -> None:
    try:
        os.kill(int(info["pid"]), signal.SIGTERM)
    except OSError:
        return
    for _ in range(50):
        try:
            os.kill(int(info["pid"]), 0)
        except OSError:
            return
        time.sleep(0.1)


def ensure() -> dict:
    info = _running()
    if info and info.get("live_version") != __version__:
        _stop(info)          # an older texfleet after `texfleet deploy`: replace it
        info = None
    if not info:
        info = _start_background()
    return info


def cmd_ensure(_args) -> None:
    info = ensure()
    print(json.dumps({"port": info["port"], "host": _connect_host(info), "token": get_token(),
                      "version": __version__, "name": info.get("name")}))


def _url(info: dict) -> str:
    return f"http://{_connect_host(info)}:{info['port']}/?token={get_token()}"


def cmd_serve(args) -> None:
    cfg = load_config()
    if args.port is not None:
        cfg["port"] = args.port
    if args.bind:
        cfg["bind"] = args.bind
    if args.root:
        cfg["roots"] = [norm(r) for r in args.root]
    if args.name:
        cfg["name"] = args.name
    info = _running()
    if info and int(info["port"]) == int(cfg["port"]):
        raise SystemExit(f"texfleet is already running on port {info['port']} (pid {info['pid']}); "
                         "`texfleet stop` first")

    def term(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, term)

    def ready(binds, port, token):
        if args.open:
            _open_browser(f"http://{binds[0]}:{port}/?token={token}")

    from texfleet.server import serve
    serve(cfg, quiet=args.quiet, on_ready=ready)


def _open_browser(url: str) -> None:
    opener = "open" if platform.system() == "Darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        print(url)


def cmd_open(_args) -> None:
    info = ensure()
    url = _url(info)
    print(url)
    _open_browser(url)


def cmd_url(_args) -> None:
    info = _running()
    if not info:
        raise SystemExit("texfleet is not running (start it with `texfleet open` or `texfleet serve`)")
    for b in info.get("binds", []):
        print(f"http://{'127.0.0.1' if b == '0.0.0.0' else b}:{info['port']}/?token={get_token()}")


def cmd_stop(_args) -> None:
    info = _running()
    if not info:
        print("texfleet is not running")
        return
    _stop(info)
    print(f"stopped texfleet (pid {info['pid']})")


def cmd_deploy(args) -> None:
    from texfleet.remote import Machine, package_bytes
    m = Machine({"name": args.host, "ssh": args.host, "command": args.command})
    print(m.deploy(package_bytes()))
    print(f"installed texfleet on {args.host}:{args.command}")


def cmd_add_machine(args) -> None:
    if not args.ssh and not args.url:
        raise SystemExit("give --ssh HOST and/or --url URL")
    cfg = load_config()
    machines = [m for m in cfg.get("machines", []) if m.get("name") != args.name]
    spec = {"name": args.name}
    if args.ssh:
        spec["ssh"] = args.ssh
    if args.url:
        spec["url"] = args.url
    if args.token:
        spec["token"] = args.token
    if args.command:
        spec["command"] = args.command
    machines.append(spec)
    cfg["machines"] = machines
    save_config(cfg)
    print(f"added {args.name}; restart texfleet (`texfleet stop && texfleet open`) to pick it up")


def cmd_install(args) -> None:
    from texfleet.remote import package_bytes
    d = os.path.expanduser(args.dir)
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, "texfleet")
    import zipfile
    if os.path.exists(dst) and not zipfile.is_zipfile(dst) and not args.force:
        # e.g. the launcher script of a pip/pipx/uv installation: leave it alone.
        raise SystemExit(f"{dst} exists and is not a texfleet zipapp (installed with pip, pipx "
                         "or uv?); use --force to replace it")
    data = package_bytes()
    tmp = dst + ".tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.chmod(tmp, 0o755)
    os.replace(tmp, dst)
    print(f"installed {dst}")
    if d not in os.environ.get("PATH", "").split(os.pathsep):
        print(f"note: {d} is not on your PATH")


def cmd_service(args) -> None:
    import shutil
    import zipfile
    exe = shutil.which("texfleet") or os.path.expanduser("~/.local/bin/texfleet")
    if not os.path.exists(exe):
        raise SystemExit("texfleet is not on PATH; install it (pipx/uv tool install texfleet, "
                         "or `texfleet install`) first")
    exe = os.path.realpath(exe)
    # A zipapp runs through this interpreter; a pip/uv launcher script runs as is.
    argv = ([sys.executable, exe] if zipfile.is_zipfile(exe) else [exe]) + ["serve", "--quiet"]
    if platform.system() == "Darwin":
        plist = os.path.expanduser("~/Library/LaunchAgents/dev.texfleet.plist")
        if args.action == "uninstall":
            subprocess.run(["launchctl", "unload", plist])
            if os.path.exists(plist):
                os.remove(plist)
            print(f"removed {plist}")
            return
        os.makedirs(os.path.dirname(plist), exist_ok=True)
        log = path_in_home("server.log")
        with open(plist, "w") as f:
            f.write(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.texfleet</string>
  <key>ProgramArguments</key><array>
    {"".join(f"<string>{a}</string>" for a in argv)}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>{os.environ.get('PATH', '/usr/bin:/bin')}</string>
  </dict>
  <key>StandardOutPath</key><string>{log}</string>
  <key>StandardErrorPath</key><string>{log}</string>
</dict></plist>
""")
        subprocess.run(["launchctl", "unload", plist], stderr=subprocess.DEVNULL)
        subprocess.run(["launchctl", "load", plist], check=True)
        print(f"installed and loaded {plist}")
        return
    unit_dir = os.path.expanduser("~/.config/systemd/user")
    unit = os.path.join(unit_dir, "texfleet.service")
    if args.action == "uninstall":
        subprocess.run(["systemctl", "--user", "disable", "--now", "texfleet"])
        if os.path.exists(unit):
            os.remove(unit)
        print(f"removed {unit}")
        return
    os.makedirs(unit_dir, exist_ok=True)
    with open(unit, "w") as f:
        f.write(f"""[Unit]
Description=texfleet LaTeX web editor
After=network-online.target

[Service]
ExecStart={" ".join(shlex.quote(a) for a in argv)}
Environment=PATH={os.environ.get('PATH', '/usr/bin:/bin')}
Restart=on-failure

[Install]
WantedBy=default.target
""")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "--user", "enable", "--now", "texfleet"], check=True)
    print(f"installed {unit} and started it (systemctl --user status texfleet)")


def main(argv=None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    if sys.version_info < (3, 9):
        raise SystemExit("texfleet needs Python 3.9 or newer")
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(USAGE % home_dir())
        return
    p = argparse.ArgumentParser(prog="texfleet", add_help=True)
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int)
    s.add_argument("--bind", action="append",
                   help="address to listen on; repeatable; 'tailscale' = this machine's Tailscale IP")
    s.add_argument("--root", action="append", help="directory to expose; repeatable")
    s.add_argument("--name", help="machine name shown in the UI")
    s.add_argument("--open", action="store_true", help="open the browser")
    s.add_argument("--quiet", action="store_true")
    sub.add_parser("open")
    sub.add_parser("url")
    sub.add_parser("stop")
    sub.add_parser("ensure")
    sub.add_parser("version")
    d = sub.add_parser("deploy")
    d.add_argument("host")
    d.add_argument("--command", default="~/.local/bin/texfleet", help="install path on the remote")
    a = sub.add_parser("add-machine")
    a.add_argument("name")
    a.add_argument("--ssh")
    a.add_argument("--url")
    a.add_argument("--token")
    a.add_argument("--command", help="texfleet path on the remote (default ~/.local/bin/texfleet)")
    i = sub.add_parser("install")
    i.add_argument("dir", nargs="?", default="~/.local/bin")
    i.add_argument("--force", action="store_true", help="replace an existing non-zipapp texfleet")
    sv = sub.add_parser("service")
    sv.add_argument("action", choices=["install", "uninstall"])
    args = p.parse_args(argv)
    {"serve": cmd_serve, "open": cmd_open, "url": cmd_url, "stop": cmd_stop,
     "ensure": cmd_ensure, "deploy": cmd_deploy, "add-machine": cmd_add_machine,
     "install": cmd_install, "service": cmd_service,
     "version": lambda _a: print(f"texfleet {__version__}")}[args.cmd](args)


if __name__ == "__main__":
    main()
