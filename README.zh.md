# phone-control

用 Windows 电脑操作 iPad 或 iPhone。在 Goodnotes 里圈一道题，ChatGPT 就来讲解。

[English](README.md) · 中文

<p><img src="docs/assets/demo-tidy.gif" width="100%" alt="线条动画：在电脑上打一句话，让 iPad 把三本笔记放进一个新文件夹，iPad 自己做完。"></p>

<p><img src="docs/assets/demo-circle.gif" width="100%" alt="线条动画：在 iPad 上用红圈圈住一步，整道题出现在 ChatGPT 窗口里，下面是讲解。"></p>

两段都是画的，不是录像。第二段里的题是专门为这个页面写的样题。那个圈离线走了一遍真程序，聊天窗口里的整道题就是程序输出的图。下面的讲解是手写的例子，不是 ChatGPT 的回答。两段动画都由 [build.py](docs/demo/build.py) 生成。

## 解决什么

- 在 iPad 上整理笔记本、选照片、改设置，要点很多下。用 **phone**，在电脑上说一句要什么，由电脑去点。
- 拿 Goodnotes 里的题去问 ChatGPT，要截图、裁剪、发送，还要说明卡在哪一步。用 **study**，画个圈就行，接着做题。

phone 是底层库，study 是用它做的应用。

<p><img src="docs/assets/layers.zh.svg" width="100%" alt="两层：study 是应用，建在底层库 phone_control 上；底层库通过 USB 或 WiFi 和 iPad、iPhone 打交道。"></p>

### phone

既是命令行程序，也是 Python 库。在 Claude Code 或 Codex 里输入 `/phone` 加上要做的事。

| 想做的事 | 命令 |
|---|---|
| 看屏幕上有什么 | `phone screen`（按钮的名字）、`phone look`（识别文字） |
| 点、滑、打字、开 App | `phone tap 名字`、`phone live scroll down`、`phone type 文字`、`phone open 名字` |
| 做一件要很多步的事 | `phone agent start card.json`：DeepSeek 看着实时画面去做，电脑核对结果 |
| 重做一件做成过的事，不用模型 | 先 `phone method save`，再 `phone agent start card.json --method 名字` |
| 把照片拷到电脑 | `phone backup`：只读设备，每个文件都核对 |
| 两台设备一起用，或者不插线 | `--device iphone`、`--device ipad`、`--wifi` |

也可以在自己的 Python 程序里用，见 [examples/](examples/)。

### study

在 Claude Code 或 Codex 里：

| 命令 | 做什么 |
|---|---|
| `/study` | 看着 Goodnotes。用红色激光笔圈住一步，从原 PDF 切出的整道题就发到同一个 ChatGPT 对话里。浏览器一直在后台。 |
| `/study grade` | 批改手写的那一本，指出每道题第一处错。 |
| `/study review` | 把问过的题、丢分的题收在一起，再配上同类题。 |
| `/study makesheet` | 用课程 PDF 做练习本和单独的答案本，或一页总结。 |
| `/study intel`、`/study predict` | 查考试考什么；用以前的材料出一份模拟卷。 |

study 用于自学和练习题；作业请遵守课程的 AI 规定。

## 怎么做到的

**认出屏幕上是哪道题。** 屏幕只露出一页的一部分，常常盖着手写，同一个模板出的两份卷子又几乎一样。study 拿画面和 Goodnotes 备份里的原 PDF 比，原页上的印刷字至少 82% 能在屏幕上找到才算。测试里对的那页都在 87% 以上，同模板的别的卷子最多 76%。拿不准时只发这一页，不写题号。

**画面变了就不点。** 从看到点之间，列表可能滚动，也可能弹出对话框。按位置点的时候，都带着读出这个位置的那一帧。点之前，先拿那个点周围和实时画面比，变了超过 2% 就什么也不发。在 iPad 上，用旧的一帧再点第二下时被拒绝了，那一块变了 83%。

**做过的事不用模型再做一遍。** 一件事做完、电脑也核对过，就可以把步骤存下来。下次程序自己照着做，每次点之前先找到同样的字或同样的一小块图，对不上才交给模型。四个 Goodnotes 任务第一次用了 11.5 分钟、¥0.69；照存下的步骤做，3.0 分钟、¥0。

## 实测数字

| 测了什么 | 结果 |
|---|---|
| 认出圈的是哪道题，最近一轮，两组各 30 个模拟的圈 | 每组 30 个认对 25 个，没有认错的 |
| 真 iPad 上用 Apple Pencil 画圈，第一次建完索引之后 | 6 个全认对，1.3 到 3.2 秒备好图 |
| 四个 Goodnotes 任务 | 最初 11.5 分钟、¥0.69；改进后 4.8 分钟、¥0.24；照存下的步骤 3.0 分钟、¥0 |
| WiFi 下按位置点 | iPad 20 次、iPhone 20 次全对，每次约 2 秒 |

每个数字怎么测的，见[设计](docs/设计.md#measurements)。都来自一台电脑、一台 iPad 和一台 iPhone。

## 怎么装

1. 装好 [Python 3.14](https://www.python.org)（或 [uv](https://docs.astral.sh/uv/)），再从 Microsoft Store 装「Apple 设备」，它提供 USB 驱动。
2. 在项目文件夹里运行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```
   它把依赖都装进项目自己的 `.venv`，并把 `/phone`、`/study` 加进 Claude Code 和 Codex。
3. 插上 iPad 或 iPhone 并解锁，运行 `.\phone.cmd doctor`。它会列出还缺什么（例如信任这台电脑、打开开发者模式）和怎么弄好。
4. 要用 study，先运行一次 `.\phone.cmd study login`，在弹出的窗口里登录 ChatGPT。在 Goodnotes 里打开自动备份到 Google Drive，电脑上装好 Google Drive 桌面版，这样才能找到原 PDF。

`phone agent` 还需要 DeepSeek 密钥，写在 `.env` 文件里：`DEEPSEEK_API_KEY=sk-...`。默认每个任务最多花 ¥2，每天最多 ¥10。

`.\phone.cmd help` 列出全部命令。`.\phone.cmd test` 跑离线测试，不需要设备、密钥或网络。

## 已知不足

- 只支持 Windows。设备要 iOS 或 iPadOS 17 以上，在 iPadOS 27 上测试过。
- 最近一轮圈题测试，30 道有 5 道没认出题号，多半是屏幕上只有手写、没有印刷字。图照样会发。
- 屏幕一段时间不动，study 可能误显示"等待画面"。不会丢圈。
- study 的 Windows 通知没有测过。
- 没有编号的题认不出。Goodnotes 更新后备份格式可能变，要改程序才能再读。
- 详细文档和大部分提示是中文。

## 安全

- 点到「删除」「付款」「发送」「卸载」这类按钮，没有你对那一步的同意就会被拒绝。
- 不输入锁屏密码和验证码，不配对设备，不改安全设置。
- 只有 `phone agent` 和 `phone live locate` 会把截图发给 DeepSeek。`/study` 把题目和当前屏幕发到你自己的 ChatGPT 对话。批改和做练习本时，你用的那个 AI 助手会读这些卷子。

## 文档

[使用说明](docs/使用说明.md)、[设计](docs/设计.md)、[各 App 的注意事项](docs/apps/)。[AGENTS.md](AGENTS.md) 是给 AI 助手改这份代码时的规则。

## 许可证

[AGPL-3.0](LICENSE)。用到了 [pymobiledevice3](https://github.com/doronz88/pymobiledevice3)（GPL-3.0）等开源项目，见 [NOTICE.md](NOTICE.md)。与 Apple、Goodnotes、OpenAI、DeepSeek 无关。
