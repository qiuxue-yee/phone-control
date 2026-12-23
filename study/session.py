"""One study session: watch the iPad, turn each circle into a packet, send it to one chat.

`start` launches a background worker (this file with a job folder) through phone_control.jobs, the same
background runner the DeepSeek agent uses. The folder is logs/jobs/study-<date>-<time>-<id>/: job.json,
control.json (pause/stop, written by the CLI), state.json (written by the worker), events.jsonl, error.txt
(the worker's output), summary.md, packets/. Folders older than 7 days are deleted at the next start.
"""

import argparse
import json
import queue
import sys
import threading
import time
import traceback
from pathlib import Path
from uuid import uuid4

from phone_control import jobs
from phone_control.jobs import Log, State, read, write

ROOT = Path(__file__).resolve().parent
HOME = jobs.HOME
KIND = "study"
clock = time.monotonic
TARGETS = ("chatgpt", "codex")
DEFAULTS = {"target": "chatgpt", "style": "visual", "queue": 5, "send": True, "grade": "here"}
KEEP_DAYS = 7
NO_PAGE = "没看到纸面：请把一页练习放大到屏幕中间"
PHASES = {"connecting": "正在连接", "observing": "观察中", "waiting_frames": "等待画面",
          "paused": "已暂停", "stopped": "已停止"}


# ---- settings and status ----------------------------------------------------------------------------------

def settings(home, overrides=None):
    data = read(home / "study-settings.json", {}) or {}
    data = {k: v for k, v in data.items() if k in DEFAULTS}       # old files may carry dropped keys
    values = {**DEFAULTS, **data, **(overrides or {})}
    if (values["target"] not in TARGETS or values["style"] not in ("visual", "brief")
            or type(values["queue"]) is not int or not 1 <= values["queue"] <= 10
            or type(values["send"]) is not bool or values["grade"] not in ("here", "codex")):
        raise ValueError("无效设置：target 选 chatgpt/codex，style 选 visual/brief，queue 取 1–10，send 选 on/off，"
                         "grade 选 here/codex")
    return values


def status_line(d):
    st = read(d / "state.json", {}) or {}
    line = PHASES.get(st.get("phase"), "正在启动")
    if st.get("target"):
        line += " · " + st["target"]
    if st.get("sent") or st.get("phase") == "observing":
        line += f" · 已发 {st.get('sent', 0)} 题"
    if st.get("skipped"):
        line += f"，跳过 {st['skipped']}"
    if st.get("hint"):
        line += " · " + st["hint"]
    return line


def dev(d):
    """What happened in the latest session, from its own files."""
    return jobs.report(d, status_line) if d else "暂无学习记录"


# ---- CLI side ----------------------------------------------------------------------------------------------

def control(command, options=None, home=HOME):
    options = options or {}
    with jobs.locked(home):
        d, running = jobs.latest(KIND, home)
        if command == "settings":
            config = settings(home, options)
            if options:
                write(home / "study-settings.json", config)
            return json.dumps(config, ensure_ascii=False)
        if command == "dev":
            return dev(d)
        if command == "login":
            if running:
                raise RuntimeError("正在学习中，请先 study stop")
            from sender import login
            return login()
        if command != "start":
            if not running:
                if d and (d / "summary.md").exists():
                    return (d / "summary.md").read_text(encoding="utf8")
                return "未运行"
            if command in ("pause", "resume", "stop"):
                jobs.set_mode(d, {"pause": "pause", "resume": "run", "stop": "stop"}[command])
            if command != "stop":
                time.sleep(0.3)
                return status_line(d)
        elif running:
            return "已经在运行 · " + status_line(d)
        else:
            prefs = settings(home, options.get("preferences"))
            send = prefs["send"] if options.get("send") is None else options["send"]
            opts = {**prefs, "send": send, "mock": bool(options.get("mock"))}
            if send and prefs["target"] == "chatgpt" and not opts["mock"]:
                from sender import PROFILE
                if not PROFILE.exists():
                    raise RuntimeError("还没登录过专用浏览器：请先运行 study login")
            serial = None
            if not opts["mock"]:
                from phone_control.checkup import ready_device
                serial = opts["serial"] = ready_device(family="iPad")
            other = jobs.device_busy(serial, KIND, home)
            if other:
                raise RuntimeError(f"这台设备正在跑 {other} 任务，同一台设备一次只做一件事：先停掉它（phone {other} stop）")
            d = jobs.new_folder(KIND, home)
            jobs.launch(KIND, d, [str(ROOT / "session.py")], opts, serial=serial, home=home, cwd=ROOT)
    # Wait outside the lock.
    deadline = clock() + (40 if command == "stop" else 20)
    while clock() < deadline:
        alive = jobs.latest(KIND, home) == (d, True)
        if command == "stop":
            if not alive and (d / "summary.md").exists():
                end_wireless((read(d / "job.json", {}) or {}).get("serial"))     # a worker that ended badly too
                return (d / "summary.md").read_text(encoding="utf8")
        else:
            phase = (read(d / "state.json", {}) or {}).get("phase")
            if phase in ("observing", "waiting_frames") or not alive:
                if not alive and (d / "summary.md").exists():
                    return "没能开始 · " + (d / "summary.md").read_text(encoding="utf8")
                return status_line(d)
        time.sleep(0.1)
    return "正在停止，稍后用 status 看" if command == "stop" else status_line(d)


# ---- worker side -----------------------------------------------------------------------------------------

class Outbox:
    """Packets wait here in order; one sender thread works them off."""

    def __init__(self, limit, log, state, notify):
        self.jobs = queue.Queue(limit)
        self.log, self.state, self.notify = log, state, notify
        self.halted = False
        self.last = None

    def put(self, folder, box, stamp):
        if self.last and self.last[0] == tuple(box) and 0 <= stamp - self.last[1] < 1.0:
            self.log.record("duplicate", folder.name)
            return False
        try:
            self.jobs.put_nowait(folder)
        except queue.Full:
            self.log.record("overflow", folder.name)
            self.state.bump("skipped")
            self.notify("画圈太快，这一题没排上队")
            return False
        self.last = tuple(box), stamp
        self.log.record("queued", folder.name, depth=self.jobs.qsize())
        return True

    def work(self, stop, paused, transport):
        while not stop.is_set():
            try:
                folder = self.jobs.get(timeout=0.2)
            except queue.Empty:
                continue
            while paused.is_set() and not stop.is_set():
                time.sleep(0.2)
            if stop.is_set():
                break
            if self.halted:
                self.log.record("not_sent", folder.name)
                continue
            try:
                result = transport(folder, lambda: not stop.is_set(),
                                   lambda stage, f=folder: self.log.record(stage, f.name))
            except Exception as exc:  # noqa: BLE001 - skip this one, keep going
                traceback.print_exc()
                result = f"skipped:出错了（{type(exc).__name__}）"
            (folder / "state.txt").write_text(
                {"sent": "已发送", None: "未发送（已停止）"}.get(result) or
                ("没发：" + result.split(":", 1)[1] if result.startswith("skipped:") else "可能已发出，未确认"),
                encoding="utf8")
            if result == "sent":
                n = self.state.bump("sent")
                self.state.update(hint="")
                self.log.record("sent", folder.name, n=n)
            elif result is None:
                self.log.record("cancelled", folder.name)
            elif result.startswith("skipped:"):
                reason = result.split(":", 1)[1]
                self.state.bump("skipped")
                self.log.skips.append(reason)
                self.log.record("skipped", folder.name, reason=reason)
                self.notify(f"这题没发：{reason}")
            else:
                self.halted = True
                self.log.uncertain += 1
                n = self.state.data.get("sent", 0) + 1
                hint = f"第 {n} 题可能已发出但没确认，已停止发送，请到 ChatGPT 里看一眼"
                self.state.update(hint=hint)
                self.log.record("uncertain", folder.name)
                self.notify(hint)


def run(d, opts):
    def notify(text):
        jobs.notify(text, "Study")

    label = "ChatGPT" if opts["target"] == "chatgpt" else "Codex"
    if not opts.get("send"):
        label += "（只在本地留图，不发送）"
    state = State(d, target=label, sent=0, skipped=0)
    log = Log(d)
    log.record("start", send=bool(opts.get("send")), target=opts["target"], mock=bool(opts.get("mock")))
    events = queue.Queue(8)
    out = Outbox(opts["queue"], log, state, notify)
    threads = []
    phase = {"camera": "connecting"}

    def show(camera_phase=None, hint=None):
        if camera_phase:
            phase["camera"] = camera_phase
        kw = {"phase": "paused" if paused.is_set() else phase["camera"]}
        if hint is not None:
            kw["hint"] = hint
        elif camera_phase == "observing" and state.data.get("hint", "").startswith(("等待画面", "没找到", "画面")):
            kw["hint"] = ""
        state.update(**kw)

    def spawn(name, fn):
        def guarded():
            try:
                fn()
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                log.record("fault", where=name, kind=type(exc).__name__, msg=str(exc)[:300])
                state.update(hint=f"{'发送端' if name == 'sender' else name} 出错：{exc}"[:160])
                if name == "sender":
                    notify(f"发送端没准备好：{exc}"[:150])
        th = threading.Thread(target=guarded, name=name, daemon=True)
        th.start()
        threads.append(th)

    def sender():
        if opts["target"] == "codex":
            from codex_session import CodexDelivery
            from direct import executable

            client = CodexDelivery(executable("codex"), d)
            mapping = {True: "sent", False: "uncertain", None: None}
            try:
                out.work(stop, paused, lambda f, ok, tr: mapping[client.send(f, ok, tr)])
            finally:
                client.close()
            return
        from sender import Sender

        client = Sender(notify=notify, log=log.record)
        try:
            client.open()
            log.record("sender_ready")

            def send(folder, ok, trace):
                result = client.send(folder, ok, trace)
                if client.chat and state.data.get("chat") != client.chat:
                    state.update(chat=client.chat)
                return result
            out.work(stop, paused, send)
        finally:
            client.close()

    def on_control(mode):
        log.record("stop_requested" if mode == "stop" else mode)
        if mode != "stop":
            show()
    control_ = jobs.Control(d, on_control)
    stop, paused = control_.stop, control_.paused
    stream = backups = None
    try:
        if opts.get("mock"):
            show("observing")
            stop.wait(120)
            return
        from delivery import packet
        from live import camera
        from pages import Library, Refresher, Seen
        from prepared import Prepared
        import review

        import cv2 as cv
        cv.setNumThreads(3)
        if opts.get("send"):
            spawn("sender", sender)                     # browser and iPad start at the same time
        spawn("camera", lambda: camera(events, stop, paused, serial=opts.get("serial"),
                                       on_state=show, metric=log.record))
        stream = Prepared(Library(), Seen(log=log.record))      # kept across reconnects: earlier pages stay known
        backups = Refresher(open(d / "pages.txt", "ab"))        # noqa: SIM115 - the process writes to it
        packets = d / "packets"
        no_page = False
        while not stop.is_set():
            try:
                im, box, stamp = events.get(timeout=0.15)
            except queue.Empty:
                stream.collect()
                if backups.poll():
                    stream.finder.submit(stream.library.reload)
                continue
            if box is None:
                stream.observe(im)
                if bool(stream.book.visible) == no_page:
                    no_page = not no_page
                    state.update(hint=NO_PAGE if no_page else "")
                del im
                continue
            if paused.is_set():
                continue
            ident = uuid4().hex
            log.record("detected", ident)
            prompt, pics, note = stream.select(im, box)
            folder = packet(prompt, pics, packets, ident=ident)
            log.record("assembled", ident, images=len(pics), note=note)
            del pics, im
            circled = stream.circled
            if opts.get("send"):
                if out.put(folder, box, stamp) and note:
                    notify(note)
            else:
                state.bump("kept")
            try:
                review.asked(ident, circled, folder)       # for the review before the exam; never costs the circle
            except Exception:  # noqa: BLE001
                traceback.print_exc()
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        log.record("fault", where="main", kind=type(exc).__name__, msg=str(exc)[:300])
        state.update(hint=f"出错了：{exc}"[:160])
    finally:
        stop.set()
        for th in threads:
            th.join(timeout=15)
        if backups:
            backups.close()
        if stream:
            stream.close()
        end_wireless(opts.get("serial"))
        finish(d, state, log, opts)


def end_wireless(serial):
    """Study may have switched to a Wi-Fi reader (cable out): it never outlives study. USB streams stay."""
    if not serial:
        return
    try:
        from phone_control._server import stop_wireless
        stop_wireless(serial)
    except Exception:  # noqa: BLE001
        traceback.print_exc()


def finish(d, state, log, opts):
    s = state.data
    minutes, seconds = divmod(int(time.time() - s["started"]), 60)
    lines = [f"学习 {minutes} 分 {seconds} 秒，已发 {s.get('sent', 0)} 题" +
             (f"，本地留图 {s['kept']} 题" if s.get("kept") else "") + "。"]
    if log.skips:
        from collections import Counter
        lines.append("跳过 " + "，".join(f"{r} {n} 次" for r, n in Counter(log.skips).items()) + "。")
    if log.uncertain:
        lines.append("有一题可能已发出但没确认，请到 ChatGPT 里核对，不要重发。")
    if s.get("chat"):
        lines.append(f"对话：{s['chat']}")
    if s.get("hint") and not log.uncertain:
        lines.append("最后提示：" + s["hint"])
    state.update(phase="stopped")
    log.record("stop", sent=s.get("sent", 0), skipped=s.get("skipped", 0))
    (d / "summary.md").write_text("\n".join(lines), encoding="utf8")


def cli():
    parser = argparse.ArgumentParser(prog="study")
    sub = parser.add_subparsers(dest="command", required=True)
    for key in ("start", "settings", "status", "stop", "pause", "resume", "dev", "login"):
        p = sub.add_parser(key)
        if key in ("start", "settings"):
            p.add_argument("--target", choices=TARGETS)
            p.add_argument("--style", choices=("visual", "brief"))
            p.add_argument("--queue", type=int)
        if key == "settings":
            p.add_argument("--send", choices=("on", "off"), help="默认是否发送")
            p.add_argument("--grade", choices=("here", "codex"), help="批改在当前对话做，还是交给 Codex（可能计费）")
        if key == "start":
            p.add_argument("--send", dest="send", action="store_const", const=True, help="这次发送")
            p.add_argument("--local", dest="send", action="store_const", const=False, help="这次只在本地留图")
            p.add_argument("--mock", action="store_true", help=argparse.SUPPRESS)
    args = vars(parser.parse_args())
    cmd = args.pop("command")
    prefs = {k: args.pop(k) for k in ("target", "style", "queue", "grade") if args.get(k) is not None}
    if cmd == "settings":
        if args.get("send"):
            prefs["send"] = args["send"] == "on"
        print(control(cmd, prefs))
    elif cmd == "start":
        print(control(cmd, {"preferences": prefs, "send": args.get("send"), "mock": args.get("mock")}))
    else:
        print(control(cmd))


if __name__ == "__main__":
    run(Path(sys.argv[1]), json.loads(sys.stdin.buffer.read()))
