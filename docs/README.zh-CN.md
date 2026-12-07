<div align="center">

# texfleet

**在一个浏览器标签页里，管理你所有机器上的 LaTeX 论文。**

浏览各台服务器上的项目，在线编辑论文，在装有 TeX 的机器上编译，左右对照阅读 PDF，并支持双向 SyncTeX。<br>
为“研究代码仓库 + AI 助手一起写论文”的工作流而设计。

[![PyPI](https://img.shields.io/pypi/v/texfleet?color=2f5d8a)](https://pypi.org/project/texfleet/)
[![Python](https://img.shields.io/pypi/pyversions/texfleet?color=2f5d8a)](https://pypi.org/project/texfleet/)
[![Tests](https://github.com/xjtuwxg/texfleet/actions/workflows/test.yml/badge.svg)](https://github.com/xjtuwxg/texfleet/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2f5d8a)](../LICENSE)

[English](../README.md) · **简体中文**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/workspace-dark.jpg">
  <img alt="texfleet 工作区：文件树、LaTeX 编辑器和带 SyncTeX 高亮的 PDF 预览" src="images/workspace-light.jpg" width="100%">
</picture>

</div>

## 亮点

- **一个面板看全部机器**：笔记本、实验室服务器、GPU 服务器上的项目一目了然，包括其中的论文、git 状态，以及正在这些项目里运行的 tmux 会话。
- **在数据所在的机器上写作**：通过 `ssh`（支持 Tailscale 主机名）远程编辑和编译。不对外暴露任何端口，远程机器也不需要手动安装。
- **与 AI 助手协同**：磁盘上的修改会直接刷新到编辑器并高亮改动行；与你未保存的修改冲突时会提示，而不是直接覆盖；论文文件一变就自动重新编译 PDF。
- **读过整篇论文的 AI**：选中文字按 `⌘K`，由你已在用的 Claude Code、Codex 或 opencode（使用你现有的订阅）给出修改建议，以行内 diff 显示。每篇论文一个会话，全文都在上下文里，texfleet 会显示 agent 已经看过哪些内容。
- **完整的 LaTeX 工作流**：`latexmk` 编译、可点击跳转的错误列表、`⌘J` 定位光标在 PDF 中的位置、双击 PDF 跳回源码。
- **轻量**：纯 Python 标准库实现，约 800 KB，不依赖 Node 和数据库，支持 Linux 与 macOS。

## 安装

```sh
uv tool install texfleet          # 或：pipx install texfleet   ·   pip install texfleet
```

更喜欢单文件？每个 [release](https://github.com/xjtuwxg/texfleet/releases) 都附带一个独立的 zipapp：

```sh
curl -fLo ~/.local/bin/texfleet https://github.com/xjtuwxg/texfleet/releases/latest/download/texfleet
chmod +x ~/.local/bin/texfleet
```

需要 Python 3.9+。用来编译论文的机器需要安装 TeX Live（`latexmk`、`synctex`）。

## 快速开始

```sh
texfleet open                           # 后台启动并打开浏览器
```

添加其他机器，然后刷新面板：

```sh
texfleet add-machine lab --ssh lab-server       # 任意 ssh 别名或 Tailscale 主机名
texfleet add-machine gpu --ssh gpu-box
texfleet stop && texfleet open
```

如果某台远程机器还没装 texfleet，面板上会出现 **Install texfleet** 按钮，点一下即可通过 `ssh` 自动复制过去。

<div align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/dashboard-dark.jpg">
  <img alt="texfleet 面板：列出两台机器上的项目" src="images/dashboard-light.jpg" width="100%">
</picture>
</div>

## 工作原理

```
 浏览器 ──► texfleet（你的笔记本） ──ssh -L──► lab-server 上的 texfleet   （编辑、latexmk、synctex）
              localhost:7878         └─ssh -L──► gpu-box 上的 texfleet
```

每台机器运行的是同一个 `texfleet`。本地的 texfleet 通过 `ssh HOST texfleet ensure` 拉起远程实例，再经由 `ssh -L` 隧道与之通信。
你也可以用 `texfleet serve --bind 127.0.0.1 --bind tailscale` 把某台服务器直接开放到自己的 tailnet 上。

## 功能

| | |
|---|---|
| **项目** | 自动发现根目录下的 git 仓库和论文目录 · 默认只显示最近活跃的论文项目，其余（包括不含 LaTeX 的目录）点一下展开 · 置顶、筛选、手动添加 · git 分支与改动 · 每个项目的 tmux 会话 |
| **编辑器** | CodeMirror，LaTeX 语法高亮 · 标签页、自动保存、拼写检查、Vim 键位 · 快速打开、全项目搜索 · 带 `\todo` 和字数统计的大纲 |
| **编译** | `latexmk`（pdfLaTeX / XeLaTeX / LuaLaTeX）或自定义命令 · 错误与警告定位到文件和行 |
| **PDF** | 基于 pdf.js，支持文字选择和链接 · 双指缩放 · 双向 SyncTeX |
| **数据** | CSV/TSV 表格视图 · 图片预览 · 单文件 `git diff` · 拖拽上传 |
| **AI** | 用预设或自定义指令改写选中内容 · 整节逐段审阅 · 行内逐词 diff，可接受、编辑或拒绝 · 就论文提问 · 让 agent 直接改文件或修复编译错误 |

<details>
<summary><b>AI agent</b></summary>

texfleet 本身不调用任何模型 API，而是在论文所在的机器上，以非交互模式运行你已安装并登录的 agent 命令行（`claude`、`codex` 或 `opencode`），因此用的是你现有的订阅。在 **✦ AI** 标签页中选择 agent 和模式：

- **论文会话**（默认）：每篇论文、每个 agent 一个会话。第一次请求会发送整篇论文（主文件及所有 `\input` 的文件）和你的笔记；之后的请求续接同一个会话，只发送自上次以来改动过的文件。AI 标签页和大纲会显示 agent 看过哪些文件、之后是否有改动、上下文占用了多少，以及改过哪些章节。点 `Copy terminal command` 可在终端里继续同一段对话（如 `claude --resume …`）。
- **快速**：单次请求，只发送选中段落及其前后文，适合小修改。

要逐章节修改，在大纲里把鼠标移到某一节上点 **✦**（或在 `⌘K` 弹框里点 **Review section…**）。agent 会逐段给出修改建议，每条都以 diff 形式显示在原文中，逐条接受或拒绝即可；`Next ↓` 跳到下一条，**Review next section →** 用同样的指令继续审阅下一节。改动过的文件会发回会话，所以 agent 知道你采纳了哪些建议。未处理的建议在刷新页面后仍会保留。

主文件旁的 `.texfleet-notes.md` 用来写长期有效的说明（投稿会议、术语、写作风格），每个会话开始时都会发送。改写只读取文件；**Edit files** 和 **✦ Fix** 会让 agent 直接修改文件，texfleet 随后自动刷新并重新编译。在某台机器的配置里设置 `"ai": {"enabled": false}` 可关闭此功能，或用 `"ai": {"agents": {"claude": {"model": "…", "args": [...]}}}` 给 agent 传参数。

</details>

<details>
<summary><b>快捷键</b></summary>

| macOS | Linux | |
|---|---|---|
| `⌘S` | `Ctrl-S` | 保存（并编译） |
| `⌘↵` | `Ctrl-Enter` | 编译（加 `⇧` 强制完整重编） |
| `⌘P` | `Ctrl-P` | 跳转到文件 |
| `⇧⌘F` | `Ctrl-Shift-F` | 全项目搜索 |
| `⌘J` | `Ctrl-J` | 在 PDF 中定位光标 |
| `⌘K` | `Ctrl-K` | 用 AI 改写选中内容（或当前段落） |
| `⌘/` · `⌘B` · `⌘I` | `Ctrl-/` · `Ctrl-B` · `Ctrl-I` | 注释 · `\textbf` · `\emph` |
| 双击 PDF | | 跳转到对应源码行 |

</details>

<details>
<summary><b>配置</b></summary>

配置文件为 `~/.config/texfleet/config.json`，所有字段都是可选的：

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

根目录下的文件夹满足以下任一条件即算作项目：是 git 仓库、含有 `.texfleet.json`、或直接包含带
`\documentclass` 的 `.tex` 文件，所以没有 git 的论文目录也能被发现。texfleet 最多向下查找
`discover_depth` 层，且不进入已识别项目的子目录；其他位置的项目可以用 **+ Add folder** 手动添加。

单篇论文的编译设置写在主 `.tex` 文件旁的 `.texfleet.json` 中：

```json
{ "engine": "lualatex", "args": ["-shell-escape"] }
```

也可以写 `{ "command": "make" }` 使用自定义编译命令；自定义命令请加上 `-synctex=1`，否则源码与 PDF 之间无法互相跳转。
没有配置文件时默认运行 `latexmk -pdf -synctex=1`，也可以用 `% !TeX program = xelatex` 指定引擎。

运行 `texfleet service install` 可设置开机/登录自启（Linux 为 systemd 用户服务，macOS 为 launchd）。

</details>

<details>
<summary><b>安全</b></summary>

- 默认只监听 `127.0.0.1`，远程机器只通过 `ssh` 访问。
- 每个请求都需要随机访问令牌（HttpOnly、SameSite=Strict 的 cookie 或 Bearer 头）；写操作还要求带自定义请求头，从而拦截跨站请求。
- 文件访问仅限于配置的根目录；原始文件响应带有沙箱 CSP。
- 编译以当前用户身份运行 `latexmk`；除非你主动开启，否则 shell escape 保持关闭。

</details>

## 科研项目组织建议

- 每个项目一个 git 仓库，放在它的**主机器**上（也就是存放数据、跑实验的那台）；每个版本的论文放在单独的目录里，例如 `paper/<会议>/main.tex`，每节一个文件。
- **用项目名命名 tmux 会话**：面板会显示 AI 助手在哪里运行，点一下即可复制 attach 命令。
- 用脚本从 `results/` 生成表格和图片，这样无论你还是 AI 助手都不需要手动改数字。

## 开发

```sh
git clone https://github.com/xjtuwxg/texfleet && cd texfleet
python3 -m texfleet serve --open     # 从源码运行
make test                            # python3 -m unittest discover -s tests
make dist                            # 在 dist/texfleet 生成单文件 zipapp
```

前端为原生 ES 模块，内置 [CodeMirror 5](https://codemirror.net/5/)（MIT）和 [pdf.js](https://mozilla.github.io/pdf.js/)（Apache-2.0），见 `scripts/vendor.sh`。

## 许可证

[MIT](../LICENSE)
