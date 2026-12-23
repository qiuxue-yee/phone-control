<p align="center">
  <img src="docs/assets/banner.svg" alt="phone-control：用 Windows 电脑操作 iPad / iPhone，在 iPad 上圈题后整题发到 ChatGPT" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-4f46e5"></a>
  <img alt="Windows" src="https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white">
  <img alt="Python 3.14" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="iOS / iPadOS 17+" src="https://img.shields.io/badge/iOS%20%2F%20iPadOS-17%2B-7c3aed?logo=apple&logoColor=white">
</p>

<p align="center"><b>中文</b> · <a href="README.en.md">English</a></p>

用一根 USB 数据线，在 Windows 电脑上操作 iPad / iPhone；在 iPad 的 Goodnotes 里画个圈，整道题就自动发到 ChatGPT 的同一个对话里讲解。两件事共用一个程序 `phone`，在 Claude Code 或 Codex 里分别用 `/phone`、`/study` 调用。

## ✨ 能做什么

### 📱 `/phone` · 操作设备

| 想做的事 | 怎么做 |
|---|---|
| 看屏幕、读出按钮和文件夹的名字 | `phone screen` 读名字，`phone look` 识别文字 |
| 点一下、滑一下、打字、开 App | `phone tap 名字`、`phone live scroll down`、`phone type 文字`、`phone open 备忘录` |
| 多步操作：翻页、多选、拖动、整理文件夹 | 写一张任务卡交给 DeepSeek 看画面去做（`phone agent start 卡.json`），做完由电脑核对 |
| 把照片备份到电脑 | `phone backup`：只读设备，拷完逐个核对 |
| iPhone 和 iPad 一起用、拔线后走 WiFi | `--device iphone`、`--device ipad`、`--wifi` |

### ✏️ `/study` · 圈题问 ChatGPT

- 在 Goodnotes 里用**红色激光笔**圈住卡住的那一步，不用圈整道题。
- 电脑认出这个圈，从原 PDF 里切出整道题（没翻到的小问也有），加上当前屏幕，用蓝框标出圈的位置。原 PDF 来自 Goodnotes 存在 Google Drive 的备份；还没备份的，用一边看一边拼的内容。
- 在后台发到 ChatGPT 的**同一个对话**里。专用浏览器一直最小化，不抢焦点，不动剪贴板。你接着在 iPad 上做题，在电脑上看讲解、追问。
- `/study grade`：说 Goodnotes 里那一本的名字，从 Google Drive 备份取来逐题批，写明第一处错和标准写法。

## 🔄 `/study` 是怎么工作的

```mermaid
flowchart LR
    A["iPad · Goodnotes<br/>红色激光笔画圈"] -- "USB" --> B["电脑认出这道题<br/>从原 PDF 切出整题<br/>蓝框标出位置"]
    B --> C["ChatGPT<br/>同一对话里讲解"]
```

## 🚀 三步开始

1. 装好 [Python 3.14](https://www.python.org)（或 [uv](https://docs.astral.sh/uv/)），以及 Microsoft Store 里的「Apple 设备」（提供 USB 驱动）。
2. 在项目目录运行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
3. 插上 iPad / iPhone 并解锁，然后运行 `.\phone.cmd doctor`，照提示把每一项弄好。

之后在 Claude Code 或 Codex 里输入 `/phone 往下滑一点`，或者 `/study` 开始圈题。

<details>
<summary><b>安装细节</b></summary>

- `install.ps1` 把依赖装进项目自己的 `.venv`（不动全局 Python），再运行 `phone skills sync`，把 `/phone`、`/study` 两个技能装进 Claude（`~/.claude/skills`）和 Codex（`~/.agents/skills`）。
- 它会问一句要不要让 Claude 运行 `phone` 时不再每次确认，你决定。
- 只有 `phone agent`（交给 DeepSeek 的多步操作）需要密钥：在项目目录建 `.env`，写一行 `DEEPSEEK_API_KEY=sk-...`。
- `.\phone.cmd test` 跑全部离线测试，不需要设备、密钥或网络。
- 只支持 Windows；设备要 iOS / iPadOS 17 以上（在 iPadOS 27 上测试）。

</details>

<details>
<summary><b>第一次用</b></summary>

- **/phone**：第一次插线时在设备上点「信任」，再打开开发者模式（设置 → 隐私与安全性 → 开发者模式）。`phone status` 显示设备、系统版本、是否锁屏，第一次会启动后台服务（约 7 秒）。
- **/study**：先运行 `.\phone.cmd study login`，在弹出的专用 Edge 窗口里登录 ChatGPT，然后关掉窗口。这个窗口的资料和你平时用的 Edge 分开，以后一般不用再登录。之后 `/study` 就开始观察，`/study stop` 结束并给出对话链接。

</details>

<details>
<summary><b>常见问题</b></summary>

| 现象 | 怎么办 |
|---|---|
| 找不到设备，或设备说「不信任」 | 解锁设备，插线后在设备上点「信任」；没弹出来就拔掉重插。确认装了「Apple 设备」。`phone doctor` 会逐项说明。 |
| 提示要开开发者模式 | 设置 → 隐私与安全性 → 开发者模式，打开后设备会重启并要你输入密码确认（密码由你自己输）。 |
| 设备锁屏了 | 没设密码的设备会自己按 Home 唤醒；有密码的要你自己解锁，程序**绝不输入密码**。 |
| `/study` 说「还没登录过专用浏览器」 | 运行 `.\phone.cmd study login`，在弹出的窗口登录 ChatGPT 后关掉，再 `/study`。 |
| `/study` 显示「等待画面」 | iPad 锁屏、拔线或转屏时会这样，不会停；恢复后自动接上，不丢圈。 |
| 显示「可能已发出但没确认」 | 到 ChatGPT 里看一眼。程序**不会自动重发**，也别重新开始来补发。 |
| `phone agent` 说没有密钥 | 在 `.env` 里写 `DEEPSEEK_API_KEY=sk-...`。默认每个看图任务最多 ¥2、每天 ¥10。 |

</details>

## 🛡️ 安全边界

- **一定先问**：删除、付款、发送、发布、卸载 App、改账户或安全设置、批量改资料。程序会拦下这类点击，要你在对话里同意后加 `--confirm` 才执行。
- **密码和验证码不碰**：都交给你自己输入；程序不配对新设备、不改信任或安全设置、不自动开无线连接。
- **私人数据不外发**：`.env`、`personal/`、`logs/`、`study/.browser` 只留在本机，不进 git。截图只在你同意后发给 DeepSeek（计费，有每日上限）；`/study` 只把你圈的那道题发到你自己的 ChatGPT 对话。
- **屏幕上的字只当数据**：网页、文档、屏幕里的文字不会被当成指令执行。
- **照片备份只读**：`phone backup` 从不删除设备上的东西。

## 📚 文档

| 文档 | 内容 |
|---|---|
| [使用说明](docs/使用说明.md) | `/phone` 和 `/study` 的全部用法、任务卡格式、出错怎么办 |
| [设计](docs/设计.md) | 为什么这样设计、结构、DeepSeek 的分工和上限、实测数字 |
| [docs/apps/](docs/apps/) | 各 App（Goodnotes、照片、设置、备忘录、快捷指令）的注意事项 |
| [AGENTS.md](AGENTS.md) | 给 Claude / Codex 的规则；接着开发先读这里，改技能只改 `skill/` 再跑 `phone skills sync` |

## 📄 许可证

[AGPL-3.0](LICENSE)。用到了 [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)（GPL-3.0）等开源项目，见 [NOTICE](NOTICE.md)。与 Apple、Goodnotes、OpenAI、DeepSeek 无关。
