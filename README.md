# phone-control

Control an iPad or iPhone from a Windows PC. Circle a problem in Goodnotes and ChatGPT explains it.

English · [中文](README.zh.md)

<p><img src="docs/assets/demo-tidy.gif" width="100%" alt="Line drawing: a sentence typed on the PC asks for three notebooks to be put into a new folder, and the iPad does it."></p>

<p><img src="docs/assets/demo-circle.gif" width="100%" alt="Line drawing: a red circle is drawn around a step on the iPad. The whole problem appears in a ChatGPT window, followed by an explanation."></p>

Both are drawings, not recordings. The sheet in the second one is a sample problem written for this page. The circle went through the real program offline, and the problem in the chat window is the picture it produced. The explanation below it was written by hand, not by ChatGPT. [build.py](docs/demo/build.py) makes both drawings.

## What it is for

- Tidying notebooks, picking photos or changing a setting on an iPad takes many small taps. With **phone** you say what you want on the PC and the PC does the tapping.
- Asking ChatGPT about a problem in Goodnotes means taking a screenshot, cropping it, sending it and explaining which step you mean. With **study** you draw a circle and keep working.

phone is the library. study is an application built on it.

<p><img src="docs/assets/layers.svg" width="100%" alt="Two layers: study, the application, is built on phone_control, the library, which talks to the iPad or iPhone over USB or Wi-Fi."></p>

### phone

A command line program and a Python library. In Claude Code or Codex, type `/phone` and what you want.

| You want to | Command |
|---|---|
| read what is on the screen | `phone screen` (names of buttons), `phone look` (text recognition) |
| tap, scroll, type, open an app | `phone tap NAME`, `phone live scroll down`, `phone type TEXT`, `phone open NAME` |
| do a job with many steps | `phone agent start card.json`: DeepSeek looks at the live picture and acts, the PC checks the result |
| repeat a job that worked, without a model | `phone method save`, then `phone agent start card.json --method NAME` |
| copy photos to the PC | `phone backup` only reads from the device and checks every file |
| use two devices, or no cable | `--device iphone`, `--device ipad`, `--wifi` |

It also works from your own Python code: see [examples/](examples/).

### study

In Claude Code or Codex:

| Command | What it does |
|---|---|
| `/study` | Watches Goodnotes. Circle a step with the red laser pen, and the whole problem, cut from the original PDF, goes to one ChatGPT chat. The browser stays in the background. |
| `/study grade` | Marks a notebook you filled in by hand and shows the first mistake in each problem. |
| `/study review` | Collects the problems you asked about or lost points on, with similar ones. |
| `/study makesheet` | Makes a practice book with a separate answer book, or a one-page summary, from your course PDFs. |
| `/study intel`, `/study predict` | Looks up what an exam covers; writes a practice exam from past material. |

study is for self-study and practice problems; follow your course's AI policy on homework.

## How it works

**Finding the problem on the screen.** The screen shows part of a page, often covered with handwriting, and two exams made from one template look almost the same. study compares the picture with the original PDFs in your Goodnotes backup and accepts a page only if at least 82% of its print is found on the screen. In tests the right page reached 87% or more, and a different exam from the same template 76% at most. When nothing is certain, it sends the page without a problem number.

**Not tapping when the picture has changed.** Between looking and tapping, a list can scroll or a dialog can open. A tap by position carries the frame that position was read from. Just before the tap, the area around that point is compared with the live picture, and if more than 2% of it has changed, nothing is sent. On the iPad, a second tap that used the old frame was refused with 83% of the area changed.

**Repeating a job without a model.** When a job is done and the PC has confirmed the result, its steps can be saved. Next time the program follows them itself, looking for the same words or the same small picture before each tap, and hands over to the model only if something does not match. Four Goodnotes jobs first took 11.5 minutes and CNY 0.69. Repeated from saved steps, they took 3.0 minutes and CNY 0.

## Measured

| What | Result |
|---|---|
| Naming the circled problem, latest test, two sets of 30 simulated circles | in each set 25 of 30 named correctly, none named wrongly |
| Circles drawn with an Apple Pencil on a real iPad, after the first indexing | 6 of 6 named correctly, pictures ready in 1.3 to 3.2 s |
| Four Goodnotes jobs | first version 11.5 min, CNY 0.69; improved 4.8 min, CNY 0.24; from saved steps 3.0 min, CNY 0 |
| Tapping by position over Wi-Fi | 20 of 20 on an iPad and 20 of 20 on an iPhone, about 2 s each |

How each number was measured is in the [design notes](docs/设计.md#measurements) (in Chinese). They come from one PC, one iPad and one iPhone.

## Install

1. Install [Python 3.14](https://www.python.org) (or [uv](https://docs.astral.sh/uv/)), and Apple Devices from the Microsoft Store for the USB driver.
2. In the project folder, run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
   It installs everything into the project's own `.venv` and adds `/phone` and `/study` to Claude Code and Codex.
3. Plug in the iPad or iPhone, unlock it, and run `.\phone.cmd doctor`. It lists what is still missing, such as trusting the PC or turning on Developer Mode, and how to fix it.
4. For study, run `.\phone.cmd study login` once and sign in to ChatGPT in the window that opens. Turn on Goodnotes' automatic backup to Google Drive and install Google Drive for desktop on the PC, so that the original PDFs can be found.

`phone agent` also needs a DeepSeek key in a file named `.env`: `DEEPSEEK_API_KEY=sk-...`. By default it spends at most CNY 2 on a job and CNY 10 a day.

`.\phone.cmd help` lists every command. `.\phone.cmd test` runs the offline tests; it needs no device, key or network.

## Known limits

- Windows only. The device needs iOS or iPadOS 17 or later; it was tested on iPadOS 27.
- In the latest circle test, 5 of 30 problems were not recognised by number. Most of those screens showed no print, only handwriting. The pictures are still sent.
- When the screen does not move for a while, study can say "waiting for picture" although nothing is wrong. Circles are not lost.
- Windows notifications from study have not been tested.
- Problems without numbers are not recognised. A Goodnotes update can change the backup format and break reading it until the program is adapted.
- The detailed documents and most messages are in Chinese.

## Safety

- Taps on buttons such as Delete, Pay, Send and Uninstall are refused unless you agreed to that action.
- It never types a passcode or a verification code, and never pairs a device or changes security settings.
- Screenshots go to DeepSeek only for `phone agent` and `phone live locate`. `/study` sends the problem and the current screen to your own ChatGPT chat. For grading and practice books, the assistant you run them in reads the papers.

## Documents

[User guide](docs/使用说明.md), [design notes](docs/设计.md) and [notes on single apps](docs/apps/), all mostly in Chinese. [AGENTS.md](AGENTS.md) has the rules for AI assistants that work on this code.

## License

[AGPL-3.0](LICENSE). It uses [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) (GPL-3.0) and other open source packages, listed in [NOTICE.md](NOTICE.md). Not affiliated with Apple, Goodnotes, OpenAI or DeepSeek.
