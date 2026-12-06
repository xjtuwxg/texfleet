<div align="center">

# texfleet

**在一个浏览器标签页里，管理你所有机器上的 LaTeX 论文。**

浏览各台服务器上的项目，在线编辑论文，在装有 TeX 的机器上编译，左右对照阅读 PDF，并支持双向 SyncTeX。<br>
为“研究代码仓库 + AI 助手一起写论文”的工作流而设计。

[![PyPI](https://img.shields.io/pypi/v/texfleet?color=2f5d8a)](https://pypi.org/project/texfleet/)
[![Python](https://img.shields.io/pypi/pyversions/texfleet?color=2f5d8a)](https://pypi.org/project/texfleet/)
[![Tests](https://github.com/xjtuwxg/texfleet/actions/workflows/test.yml/badge.svg)](https://github.com/xjtuwxg/texfleet/actions/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-2f5d8a)](https://github.com/xjtuwxg/texfleet/blob/main/LICENSE)

[English](https://github.com/xjtuwxg/texfleet/blob/main/README.md) · **简体中文**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/xjtuwxg/texfleet/main/docs/images/workspace-dark.jpg">
  <img alt="texfleet 工作区：文件树、LaTeX 编辑器和带 SyncTeX 高亮的 PDF 预览" src="https://raw.githubusercontent.com/xjtuwxg/texfleet/main/docs/images/workspace-light.jpg" width="100%">
</picture>

</div>

## 亮点

- **一个面板看全部机器**：笔记本、实验室服务器、GPU 服务器上的项目一目了然，包括其中的论文、git 状态，以及正在这些项目里运行的 tmux 会话。
- **在数据所在的机器上写作**：通过 `ssh`（支持 Tailscale 主机名）远程编辑和编译。不对外暴露任何端口，远程机器也不需要手动安装。
- **与 AI 助手协同**：磁盘上的修改会直接刷新到编辑器并高亮改动行；与你未保存的修改冲突时会提示，而不是直接覆盖；论文文件一变就自动重新编译 PDF。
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
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/xjtuwxg/texfleet/main/docs/images/dashboard-dark.jpg">
  <img alt="texfleet 面板：列出两台机器上的项目" src="https://raw.githubusercontent.com/xjtuwxg/texfleet/main/docs/images/dashboard-light.jpg" width="100%">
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
| **项目** | 自动发现根目录下的 git 仓库和论文目录 · 置顶、筛选、手动添加 · git 分支与改动 · 每个项目的 tmux 会话 |
| **编辑器** | CodeMirror，LaTeX 语法高亮 · 标签页、自动保存、拼写检查、Vim 键位 · 快速打开、全项目搜索 · 带 `\todo` 和字数统计的大纲 |
| **编译** | `latexmk`（pdfLaTeX / XeLaTeX / LuaLaTeX）或自定义命令 · 错误与警告定位到文件和行 |
| **PDF** | 基于 pdf.js，支持文字选择和链接 · 双指缩放 · 双向 SyncTeX |
| **数据** | CSV/TSV 表格视图 · 图片预览 · 单文件 `git diff` · 拖拽上传 |

<details>
<summary><b>快捷键</b></summary>

| macOS | Linux | |
|---|---|---|
| `⌘S` | `Ctrl-S` | 保存（并编译） |
| `⌘↵` | `Ctrl-Enter` | 编译（加 `⇧` 强制完整重编） |
| `⌘P` | `Ctrl-P` | 跳转到文件 |
| `⇧⌘F` | `Ctrl-Shift-F` | 全项目搜索 |
| `⌘J` | `Ctrl-J` | 在 PDF 中定位光标 |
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
  "port": 7878,
  "bind": ["127.0.0.1"],
  "machines": [
    {"name": "lab", "ssh": "lab-server"},
    {"name": "gpu", "ssh": "gpu-box", "command": "/opt/bin/texfleet"}
  ]
}
```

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

[MIT](https://github.com/xjtuwxg/texfleet/blob/main/LICENSE)
