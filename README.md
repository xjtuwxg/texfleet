<div align="center">

# texfleet

**Your LaTeX papers on every machine, in one browser tab.**

Browse projects across your servers, edit the paper, compile it where TeX lives,<br>
and read the PDF side by side, with two-way SyncTeX. Built for research repos where an AI agent co-writes the paper.

[![PyPI](https://img.shields.io/pypi/v/texfleet?color=2f5d8a)](https://pypi.org/project/texfleet/)
[![Python](https://img.shields.io/pypi/pyversions/texfleet?color=2f5d8a)](https://pypi.org/project/texfleet/)
[![Tests](https://github.com/xjtuwxg/texfleet/actions/workflows/test.yml/badge.svg)](https://github.com/xjtuwxg/texfleet/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2f5d8a)](LICENSE)

**English** · [简体中文](docs/README.zh-CN.md)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/workspace-dark.jpg">
  <img alt="texfleet workspace: file tree, LaTeX editor and PDF preview with a SyncTeX highlight" src="docs/images/workspace-light.jpg" width="100%">
</picture>

</div>

## Highlights

- **One dashboard for all your machines.** Projects on your laptop, lab server and GPU box, with
  their papers, git status, and the tmux sessions working in them.
- **Write where the data is.** Edit and compile on the remote machine over `ssh` (Tailscale names work).
  Nothing is exposed to the network, and nothing has to be installed by hand on the remote.
- **Live with your AI agent.** Edits made on disk appear in place with the changed lines highlighted.
  Conflicts with your unsaved edits are caught, not overwritten, and the PDF rebuilds when paper files change.
- **AI that has read your paper.** Select text, press `⌘K`, and Claude Code, Codex or opencode (the CLI
  you already use, with your subscription) proposes a revision as an inline diff. A per-paper session keeps
  the whole paper in context, and texfleet shows what the agent has seen.
- **A real LaTeX loop.** `latexmk` builds, a clickable problems list, `⌘J` to find the cursor in the PDF,
  and double-click the PDF to jump back to the source.
- **Tiny.** Pure Python standard library, ~800 KB, no Node and no database. Runs on Linux and macOS.

## Install

```sh
uv tool install texfleet          # or: pipx install texfleet   ·   pip install texfleet
```

Prefer a single file? Every [release](https://github.com/xjtuwxg/texfleet/releases) ships a standalone zipapp:

```sh
curl -fLo ~/.local/bin/texfleet https://github.com/xjtuwxg/texfleet/releases/latest/download/texfleet
chmod +x ~/.local/bin/texfleet
```

Requires Python 3.9+. To compile papers, the machine that builds them needs TeX Live (`latexmk`, `synctex`).

## Quick start

```sh
texfleet open                           # start in the background and open the browser
```

Add your other machines, then reload the dashboard:

```sh
texfleet add-machine lab --ssh lab-server       # any ssh alias or Tailscale hostname
texfleet add-machine gpu --ssh gpu-box
texfleet stop && texfleet open
```

If texfleet isn't installed on a remote, the dashboard offers **Install texfleet**, which copies itself over `ssh`.

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/dashboard-dark.jpg">
  <img alt="texfleet dashboard listing projects on two machines" src="docs/images/dashboard-light.jpg" width="100%">
</picture>
</div>

## How it works

```
 browser ──► texfleet (your laptop) ──ssh -L──► texfleet on lab-server   (edits, latexmk, synctex)
               localhost:7878        └─ssh -L──► texfleet on gpu-box
```

Every machine runs the same `texfleet`. Your local one starts the others with
`ssh HOST texfleet ensure` and talks to them through `ssh -L` tunnels. You can also expose
one server on your tailnet directly with `texfleet serve --bind 127.0.0.1 --bind tailscale`.

## Features

| | |
|---|---|
| **Projects** | Git repos and paper folders found under your roots · recently active papers first; the rest, and folders without LaTeX, one click away · pin, filter, add folders · git branch and changes · tmux sessions per project |
| **Editor** | CodeMirror with LaTeX highlighting · tabs, autosave, spell check, Vim keys · quick open, project search · outline with `\todo` items and word count |
| **Build** | `latexmk` with pdfLaTeX, XeLaTeX or LuaLaTeX, or your own command · errors and warnings mapped to files and lines |
| **PDF** | pdf.js viewer with text selection and links · pinch zoom · SyncTeX in both directions |
| **Data** | CSV/TSV as tables · images · per-file `git diff` · drag-and-drop upload |
| **AI** | Revise a selection with presets or your own instruction · review a whole section paragraph by paragraph · inline word diffs to accept, edit or reject · ask about the paper · let the agent edit files or fix a build error |

<details>
<summary><b>AI agents</b></summary>

texfleet does not call a model API. It runs the agent CLI you have installed and signed in to on the machine
where the paper lives (`claude`, `codex` or `opencode`), in its non-interactive mode, so it uses your
existing subscription. Pick the agent and the mode in the **✦ AI** tab:

- **Paper session** (default): one conversation per paper and agent. The first request sends the whole
  paper (main file and every `\input` file) and your notes; later requests resume the same conversation
  and send only the files that changed since. The AI tab and the outline show which files the agent has
  seen and whether they changed since, how full its context is, and which sections it revised.
  `Copy terminal command` continues the same conversation in a terminal (`claude --resume …`).
- **Quick**: a one-off request with the passage and the text around it, for small fixes.

To go through a paper section by section, hover a section in the Outline and click **✦** (or use
**Review section…** in the `⌘K` box). The agent suggests edits paragraph by paragraph; each appears in the
text as a diff to accept or reject, `Next ↓` moves through them, and **Review next section →** continues
with the same instruction. Because changed files go back to the session, the agent knows which of its
suggestions you kept. Unresolved suggestions survive a page reload.

`.texfleet-notes.md` next to the main file holds standing notes (venue, terminology, style) that start
every session. Revisions only read files; **Edit files** and **✦ Fix** let the agent change files, and
texfleet reloads and rebuilds. Set `"ai": {"enabled": false}` in a machine's config to turn this off, or
`"ai": {"agents": {"claude": {"model": "…", "args": [...]}}}` to pass options to an agent.

</details>

<details>
<summary><b>Keyboard shortcuts</b></summary>

| macOS | Linux | |
|---|---|---|
| `⌘S` | `Ctrl-S` | save (and build) |
| `⌘↵` | `Ctrl-Enter` | build (`⇧` forces a full rebuild) |
| `⌘P` | `Ctrl-P` | go to file |
| `⇧⌘F` | `Ctrl-Shift-F` | search project |
| `⌘J` | `Ctrl-J` | show cursor position in the PDF |
| `⌘K` | `Ctrl-K` | revise the selection (or paragraph) with AI |
| `⌘/` · `⌘B` · `⌘I` | `Ctrl-/` · `Ctrl-B` · `Ctrl-I` | comment · `\textbf` · `\emph` |
| double-click PDF | | jump to the source line |

</details>

<details>
<summary><b>Configuration</b></summary>

`~/.config/texfleet/config.json`. Every key is optional:

```json
{
  "name": "laptop",
  "roots": ["~/workspace"],
  "discover_depth": 3,
  "port": 7878,
  "bind": ["127.0.0.1"],
  "machines": [
    {"name": "lab", "ssh": "lab-server"},
    {"name": "gpu", "ssh": "gpu-box", "command": "/opt/bin/texfleet"}
  ]
}
```

A folder under a root is a project if it is a git repo, has a `.texfleet.json`, or holds a
`.tex` file with `\documentclass`, so papers without git are found too. texfleet looks up to
`discover_depth` levels below each root and not inside a project's subfolders; add anything
else with **+ Add folder**.

Per-paper build settings go in `.texfleet.json` next to the main `.tex` file:

```json
{ "engine": "lualatex", "args": ["-shell-escape"] }
```

or `{ "command": "make" }` to run your own build. Add `-synctex=1` to a custom build
command to keep source↔PDF jumps. Without a config file, texfleet runs
`latexmk -pdf -synctex=1`, and `% !TeX program = xelatex` picks the engine.

Run `texfleet service install` to start texfleet at login (systemd user unit on Linux, launchd on macOS).

</details>

<details>
<summary><b>Security</b></summary>

- Listens on `127.0.0.1` by default and reaches remotes only through `ssh`.
- Every request needs a random access token, sent as an HttpOnly, SameSite=Strict cookie or a Bearer header.
  Write requests also need a custom header, which blocks cross-site requests.
- File access is limited to your configured roots. Raw files are served with a sandboxing CSP.
- Builds run `latexmk` as you. Shell escape stays off unless you enable it.

</details>

## Tips for research projects

- Keep one git repo per project on its **home machine**, the one with the data and the runs, and
  put each paper version in its own folder: `paper/<venue>/main.tex` with one file per section.
- **Name tmux sessions after projects.** The dashboard shows where each agent is running, and a
  click copies the attach command.
- Generate tables and figures from `results/` with scripts. Then neither you nor the agent
  hand-edits numbers.

## Development

```sh
git clone https://github.com/xjtuwxg/texfleet && cd texfleet
python3 -m texfleet serve --open     # run from source
make test                            # python3 -m unittest discover -s tests
make dist                            # build the single-file zipapp in dist/texfleet
```

The UI is vanilla ES modules with vendored [CodeMirror 5](https://codemirror.net/5/) (MIT) and
[pdf.js](https://mozilla.github.io/pdf.js/) (Apache-2.0); see `scripts/vendor.sh`.

## License

[MIT](LICENSE)
