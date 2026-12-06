# texd

A lightweight web editor and project browser for LaTeX papers that live on your
dev machines. Open a browser on your MacBook, pick a machine and a project, edit
the paper, compile it on the machine that has TeX, and read the PDF next to the
source, with SyncTeX jumps in both directions.

texd is built for the "research repo + AI agent writes the paper" workflow:

- **Dashboard over all machines.** Every machine's projects (git repos and paper
  folders), their LaTeX documents, git branch and dirty state, and the tmux
  sessions running inside them (click one to copy `ssh -t host tmux attach -t …`).
- **Editor.** CodeMirror with LaTeX highlighting, tabs, autosave, browser spell
  check, optional Vim keys, quick open (`⌘P`), project search, and an outline
  with `\todo`/`\TODO`/`\pending` items.
- **Agent-friendly.** Files changed on disk are reloaded in place, keeping your
  cursor, and the changed lines flash. If you had unsaved edits you get
  Compare / Use disk / Overwrite instead of a silent clobber. When any file of
  the paper changes on disk, the PDF is rebuilt automatically (toggle in Settings).
- **Build and preview.** `latexmk` (or your own command) runs on the machine that
  holds the project. The log is parsed into a clickable Problems list with gutter
  markers. pdf.js renders the PDF with text selection and working links;
  `⌘J` shows the cursor's line in the PDF, and double-clicking the PDF opens the source line.
- **Data and figures too.** CSV/TSV files open as tables, images inline,
  `git diff` per file, and drag-and-drop upload into the tree.
- **Lightweight.** Python 3.8+ standard library only. No pip install, no Node at
  runtime. One ~800 KB file (`texd`) that runs on Linux and macOS (system
  `/usr/bin/python3` is fine).

## How it fits together

```
 MacBook browser ──► texd (hub) ──ssh -L tunnel──► texd on cs-mir  (latexmk, synctex)
   localhost:7878     │          └─ssh -L tunnel──► texd on dev
                      └─ also serves the Mac's own folders, if you want
```

Every machine runs the same `texd`. The hub reaches each remote with
`ssh HOST ~/.local/bin/texd ensure`, which starts texd there if it isn't running
and returns its port and token. The hub then opens an `ssh -N -L` tunnel, so
nothing listens on the network and every ssh alias works, including Tailscale
MagicDNS names. If texd is missing on a machine, the dashboard offers
**Install texd**, which copies the hub's own `texd` over ssh.

## Quick start

On **cs-mir** (or any Linux machine):

```sh
cd ~/workspace/llm-ai/texd
make install                 # -> ~/.local/bin/texd (a single zipapp file)
texd serve --open            # or: texd open  (starts it in the background)
```

`texd serve` prints a URL containing the access token. Opening it once sets a
cookie, so later visits don't need the token.

On the **MacBook** (Apple silicon or Intel, nothing to compile):

```sh
mkdir -p ~/.local/bin
scp cs-mir:.local/bin/texd ~/.local/bin/texd      # the same file works on macOS
texd add-machine cs-mir --ssh cs-mir
texd add-machine dev --ssh dev
texd open                                         # opens http://127.0.0.1:7878 in your browser
texd service install                              # optional: start at login (launchd)
```

The Mac needs non-interactive ssh (keys or an agent) to the hosts, the same
setup `ssh cs-mir true` already needs. texd on cs-mir and dev is started
automatically, or installed from the dashboard if it is missing.

### Alternative: open cs-mir directly over Tailscale

Skip the Mac hub and let cs-mir listen on its Tailscale address as well:

```sh
texd serve --bind 127.0.0.1 --bind tailscale     # then browse to http://cs-mir:7878
```

Only devices on your tailnet can reach it, and the token is still required.
cs-mir can itself be the hub for dev (`texd add-machine dev --ssh dev` on cs-mir).
Clipboard buttons need a secure context, so on a plain-http non-localhost origin
texd falls back to `execCommand('copy')`.

## Configuration

`~/.config/texd/config.json` (all keys optional):

```json
{
  "name": "cs-mir",
  "roots": ["~/workspace"],
  "port": 7878,
  "bind": ["127.0.0.1"],
  "discover_depth": 3,
  "machines": [
    {"name": "dev", "ssh": "dev"},
    {"name": "gpu", "ssh": "gpu-box", "command": "/opt/texd/texd"},
    {"name": "cs-mir-ts", "url": "http://cs-mir:7878", "token": "…"}
  ]
}
```

- `roots` are scanned for projects, and the API refuses paths outside them.
  Folders added with **+ Add folder** are allowed too.
- A **project** is a directory with `.git` or `.texd.json`, or a folder holding
  a `.tex` file with `\documentclass`. A **paper** is any `.tex` file in a project
  (up to 4 levels deep) that has `\documentclass`. Standalone figure previews are
  listed separately.
- Pins, added folders and hidden projects are stored in `state.json`. The token
  is stored in `token`, and deleted files go to `trash/`, all in the same directory.

Per-paper build settings go in `.texd.json` next to the main file:

```json
{ "engine": "lualatex", "args": ["-shell-escape"] }
```

```json
{ "papers": { "main.tex": { "command": "make" } } }
```

Without a command, texd runs
`latexmk -pdf -interaction=nonstopmode -file-line-error -synctex=1 main.tex`.
The engine comes from `% !TeX program = xelatex` or `.texd.json`. Any
`latexmkrc` is honored. If you use a custom `command`, add `-synctex=1` to it
to keep PDF/source jumping. A project-root `.texd.json` can also list papers
explicitly: `{"papers": ["paper/acm/main.tex"]}`.

## Keyboard

| Keys (⌘ on macOS, Ctrl elsewhere) | |
|---|---|
| ⌘S | save (and build, if "build on save" is on) |
| ⌘↵ / ⇧⌘↵ | build / force full rebuild |
| ⌘P | go to file |
| ⇧⌘F | search the project |
| ⌘J | show the cursor's position in the PDF |
| double-click PDF | jump to the source line |
| ⌘/ · ⌘B · ⌘I | comment · `\textbf{}` · `\emph{}` |
| ⌘F / ⌥G | find / go to line (in the editor) |
| pinch / ⌘-scroll on PDF | zoom |

## Organizing projects across machines

A layout that works well with texd and with AI agents:

```
~/workspace/<area>/<Project>/      one git repo per research project, on its "home" machine
    AGENTS.md                      how to run code/evals and how to build the paper (`make -C paper/acm`)
    <package>/ tests/ tools/       implementation
    bench/ results/                evaluation inputs and outputs (big raw data git-ignored)
    paper/<venue>/main.tex         one directory per paper version or venue (acm/, arxiv/, …)
    paper/<venue>/sections/*.tex   one file per section, so agents and you edit different files
    paper/<venue>/figures/ generated/   figures and tables generated from results/ by scripts
```

- **One home machine per project.** Keep the repo, its data, and its runs in
  one place (e.g. cs-mir for the paper and evals, dev for experiments) and sync
  through git, not by copying files. The dashboard shows each machine's projects
  side by side, so you don't need the same project everywhere.
- **Build where TeX is.** cs-mir has TeX Live and dev has none, so build papers
  on cs-mir. On dev you can still browse and edit; building a paper there needs
  TeX Live installed on dev.
- **Name tmux sessions after projects** (`tmux new -s agentkey -c ~/workspace/…/AgentKey`).
  The card then shows where an agent is running, and one click copies the attach command.
- **Generated tables and figures** go in `paper/generated/` from a script over
  `results/`, so the numbers in the paper can be regenerated, and agents
  regenerate instead of hand-editing numbers.
- **Pin** the 3–5 projects you are actively writing; everything else stays one
  filter away.

## Security model

- Binds to `127.0.0.1` by default. Remote machines are reached through ssh
  tunnels. Use `--bind tailscale` (or an explicit address) to expose a server.
- Every API request needs the token, sent as an HttpOnly SameSite=Strict cookie
  or `Authorization: Bearer`. POSTs also need an `X-Texd` header, which
  cross-site pages cannot send. This matters on shared machines, where other
  users can reach a localhost port.
- File access is limited to the configured roots and added folders. Raw files
  are served with a sandboxing CSP, so an uploaded SVG/HTML file can't run
  script in the UI.
- A build runs `latexmk` (or your configured command) as you. Shell escape stays
  off unless you add it to `args`.

## Commands

```
texd serve [--port N] [--bind ADDR|tailscale]... [--root DIR]... [--open]
texd open | url | stop | version
texd add-machine NAME --ssh HOST [--command PATH] | --url URL --token T
texd deploy HOST            copy this texd to HOST:~/.local/bin/texd
texd install [DIR]          install as DIR/texd (default ~/.local/bin)
texd service install|uninstall     systemd user unit (Linux) / launchd agent (macOS)
texd ensure                 used by the hub over ssh: start if needed, print port and token
```

## Development

```
texd/                 Python package (stdlib only)
  server.py           HTTP server, auth, routing, proxy to remotes
  files.py            sandboxed file operations, search
  projects.py         project/paper discovery, git, tmux
  latex.py            builds, log parsing, SyncTeX, outline, word count
  remote.py           hub: ssh tunnels, remote ensure/deploy, zipapp packaging
  cli.py              command line
  static/             UI: vanilla ES modules + vendored CodeMirror 5 and pdf.js 4 (legacy build)
scripts/vendor.sh     re-fetch the vendored libraries
tests/                python3 -m unittest discover -s tests   (works on Python 3.9+)
```

Run from the source tree with `python3 -m texd serve`. `make dist` builds
`dist/texd`. During development the UI files are re-read on each request, so
reload the browser to pick up changes. Restart the server after Python changes.
