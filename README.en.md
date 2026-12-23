<p align="center">
  <img src="docs/assets/banner.en.svg" alt="phone-control: drive an iPad / iPhone from Windows; circle a problem on the iPad and the whole question goes to ChatGPT" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-4f46e5"></a>
  <img alt="Windows" src="https://img.shields.io/badge/platform-Windows-0078D6?logo=windows&logoColor=white">
  <img alt="Python 3.14" src="https://img.shields.io/badge/Python-3.14-3776AB?logo=python&logoColor=white">
  <img alt="iOS / iPadOS 17+" src="https://img.shields.io/badge/iOS%20%2F%20iPadOS-17%2B-7c3aed?logo=apple&logoColor=white">
</p>

<p align="center"><a href="README.md">中文</a> · <b>English</b></p>

Drive a USB-connected iPad / iPhone from a Windows PC; circle a step in Goodnotes on the iPad and the whole question is sent to the same ChatGPT chat for an explanation. One program, `phone`, used from Claude Code or Codex as `/phone` and `/study`. The detailed docs are in Chinese.

## ✨ What it does

### 📱 `/phone` · control the device

| You want to | How |
|---|---|
| read the screen, button and folder names | `phone screen` (accessibility names), `phone look` (OCR) |
| tap, scroll, type, open an app | `phone tap NAME`, `phone live scroll down`, `phone type TEXT`, `phone open Notes` |
| do multi-step work: page, multi-select, drag, tidy folders | write a task card for DeepSeek to do from the live picture (`phone agent start card.json`); the PC checks the result |
| back up photos to the PC | `phone backup`: read-only on the device, every file verified |
| use an iPhone and an iPad at once, or Wi-Fi when unplugged | `--device iphone`, `--device ipad`, `--wifi` |

### ✏️ `/study` · circle a problem, ask ChatGPT

- Circle the step you are stuck on with the **red laser pen** in Goodnotes.
- The PC spots the circle and puts the question together: the stem, the parts seen so far, your handwriting, and a blue box where you circled.
- It is sent in the background to the **same ChatGPT chat**; the dedicated browser stays minimized and never touches your clipboard.
- `/study graded` marks a handwritten mock-exam PDF.

## 🔄 How `/study` works

```mermaid
flowchart LR
    A["iPad · Goodnotes<br/>red laser circle"] -- "USB" --> B["PC finds the question<br/>stem, parts, ink<br/>blue box marks it"]
    B --> C["ChatGPT<br/>same chat explains"]
```

## 🚀 Get started

1. Install [Python 3.14](https://www.python.org) (or [uv](https://docs.astral.sh/uv/)) and **Apple Devices** from the Microsoft Store (USB driver).
2. In the project folder run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
3. Plug in and unlock the iPad / iPhone, then run `.\phone.cmd doctor` and fix what it lists.

Then type `/phone scroll down a bit` or `/study` in Claude Code or Codex.

<details>
<summary><b>Details and FAQ</b></summary>

- `install.ps1` builds the project's own `.venv` and runs `phone skills sync`, which installs the `/phone` and `/study` skills for Claude (`~/.claude/skills`) and Codex (`~/.agents/skills`).
- Only `phone agent` needs a key: put `DEEPSEEK_API_KEY=sk-...` in `.env`. Default caps: CNY 2 per picture task, CNY 10 a day.
- `.\phone.cmd test` runs every offline test: no device, key or network.
- **Device not trusted / not found**: unlock it, tap "Trust" after plugging in, replug if no prompt; `phone doctor` explains each item. Developer Mode is under Settings → Privacy & Security.
- **Locked device**: without a passcode it wakes itself; with one you unlock it. The program never types passcodes.
- **"/study: not logged in to the dedicated browser"**: run `.\phone.cmd study login`, sign in to ChatGPT in that window, close it, start again.
- Windows only; iOS / iPadOS 17 or later (tested on iPadOS 27).

</details>

## 🛡️ Safety

- **Always asks first** before delete, pay, send, publish, uninstall, account or security changes, bulk edits; such taps are refused without `--confirm`.
- **Never touches passwords or codes**; never pairs, changes trust or security settings, or turns on wireless by itself.
- **Private data stays local**: `.env`, `personal/`, `logs/`, `study/.browser` are never committed. Pictures go to DeepSeek only with your consent; `/study` sends only the circled question to your own ChatGPT chat.
- Text on screens, pages and documents is treated as data, never as instructions. Photo backup is read-only.

## 📚 Docs (Chinese)

[使用说明 (usage)](docs/使用说明.md) · [设计 (design)](docs/设计.md) · [docs/apps/](docs/apps/) · [AGENTS.md](AGENTS.md) (rules for Claude / Codex; edit skills only in `skill/`, then `phone skills sync`)

## 📄 License

[AGPL-3.0](LICENSE). Built on [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0) and others, see [NOTICE](NOTICE.md). Not affiliated with Apple, Goodnotes, OpenAI or DeepSeek.
