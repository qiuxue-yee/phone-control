"""Single entry: daily study (start/stop/...), graded mock exams, replay and tests."""

import argparse
import sys
import unittest
from pathlib import Path

DAILY = {"start", "status", "stop", "pause", "resume", "settings", "dev", "login"}

if __name__ == "__main__" and sys.argv[1:2] and sys.argv[1] in DAILY:
    from session import cli

    try:
        cli()
    except (ValueError, OSError, RuntimeError, KeyError) as e:
        sys.exit(f"已停止 · {e}")
    sys.exit(0)

if __name__ == "__main__" and sys.argv[1:2] == ["kit"]:   # exam-prep PDFs: find, build, check, tex
    sys.path.insert(0, str(Path(__file__).resolve().parent / "kit"))
    from studypdf import cli as kit_cli

    sys.exit(kit_cli(sys.argv[2:]))

if __name__ == "__main__" and sys.argv[1:2] == ["review"]:   # problems circled or marked down, for reviewing
    from review import cli as review_cli

    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(review_cli(sys.argv[2:]))
    except (ValueError, OSError, RuntimeError, KeyError) as e:
        sys.exit(f"已停止 · {e}")

ROOT = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(prog="study", description="iPad 画圈 → ChatGPT 讲题")
    modes = parser.add_subparsers(dest="mode")
    help_text = {
        "start": "开始学习（后台观察 iPad，画圈就发）", "stop": "停止并显示小结", "status": "看现在的状态",
        "pause": "暂停", "resume": "继续", "settings": "改设置（回答端、是否发送）",
        "dev": "看最近一次出了什么问题", "login": "第一次用：在专用浏览器里登录 ChatGPT",
    }
    for mode, text in help_text.items():
        modes.add_parser(mode, help=text)
    g = modes.add_parser("graded", help="准备逐题材料或复核成绩")
    g.add_argument("pdf", nargs="?", type=Path, metavar="答卷", help="Goodnotes 笔记本的名字，或 .goodnotes、PDF 的路径")
    g.add_argument("--original", help="题目 PDF（作业写在空白纸上、或答卷是扫描件时用）")
    g.add_argument("--solution", help="答案 PDF 或 none")
    g.add_argument("--rubric", help="细则 PDF")
    g.add_argument("--codex", action="store_true", help="已授权把本包交给独立 Codex 会话，可能计费")
    g.add_argument("--scores", type=Path, help="传入材料目录及成绩 JSON 复核")
    replay = modes.add_parser("replay", help="用录好的视频跑一遍认圈和拼题")
    replay.add_argument("--video", type=Path, required=True)
    replay.add_argument("--realtime", action="store_true")
    replay.add_argument("--stress", action="store_true")
    replay.add_argument("--loops", type=int, default=1)
    replay.add_argument("--send", action="store_true", help="用专用浏览器真发到新对话")
    modes.add_parser("review", help="问过的题和批改丢分的题，可以直接拼成练习本")
    modes.add_parser("kit", help="复习资料：截题、合并、拆分、检查、编译（kit help 看用法）")
    test = modes.add_parser("test", help="离线快速检查")
    test.add_argument("--video", type=Path, help="追加已标注视频回放")
    args = parser.parse_args()
    if args.mode == "graded":
        from graded.prepare import prepare
        from graded.report import report, session

        if not args.pdf:
            g.error("请给笔记本名字或文件路径")
        if args.scores:
            report(args.pdf, args.scores)
        else:
            out = prepare(args.pdf, args.original, args.solution, args.rubric)
            from session import HOME, settings

            if args.codex or settings(HOME)["grade"] == "codex":
                session(out)
            else:
                print("批改在当前对话做：看图逐题写 scores.json，再加 --scores 出报告")
    elif args.mode == "replay":
        from video_replay import run

        if args.loops < 1:
            replay.error("循环次数须为正数")
        run(args.video, args.realtime, "stress" if args.stress else "clean", args.loops, args.send)
    elif args.mode == "test":
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
        ok = unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful()
        if args.video:
            from video_replay import regression

            ok = regression(args.video) and ok
        return int(not ok)
    else:
        parser.print_help()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ModuleNotFoundError as e:
        if e.name not in {"pymupdf", "playwright"}:
            raise
        sys.exit(r"此命令需要完整环境。请在项目根目录运行 install.ps1 后重试。")
    except (ValueError, TypeError, OSError, RuntimeError, KeyError) as e:
        sys.exit(f"已停止 · {e}")
