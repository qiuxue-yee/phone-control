"""Use a fresh local App Server connection to rejoin one interactive thread."""
import base64
import json
import queue
import subprocess
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

import psutil


def desktop_guard():
    """Bind the existing packaged desktop windows, never a title or foreground window."""
    import ctypes
    from ctypes import wintypes as wt

    user = ctypes.WinDLL("user32", use_last_error=True)
    visit = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user.EnumWindows.argtypes = (visit, wt.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
    user.IsWindowVisible.argtypes = (wt.HWND,)
    user.GetWindowTextLengthW.argtypes = (wt.HWND,)

    def owner(hwnd):
        pid = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return pid.value

    windows = {}
    @visit
    def collect(hwnd, _):
        if user.IsWindowVisible(hwnd) and user.GetWindowTextLengthW(hwnd):
            try:
                proc = psutil.Process(owner(hwnd))
                path = Path(proc.exe())
                if (path.name.lower() in ("chatgpt.exe", "codex.exe")
                        and path.parent.parent.name.lower().startswith("openai.codex_")):
                    windows[hwnd] = proc
            except psutil.Error:
                pass
        return True

    user.EnumWindows(collect, 0)
    if not windows:
        raise RuntimeError("请先打开 Codex 桌面窗口")

    def present():
        return any(user.IsWindowVisible(hwnd) and owner(hwnd) == proc.pid and proc.is_running()
                   for hwnd, proc in windows.items())
    return present


class WriterBusy(RuntimeError):
    """The desktop still owns the thread. No new input has been submitted."""


class AppServer:
    def __init__(self, exe, root):
        self.root = Path(root).resolve()
        self.proc = subprocess.Popen(
            [exe, "app-server", "--stdio"], cwd=self.root, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.mail = queue.Queue()
        self.seq = 0
        self.thread = None
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        try:
            self.call("initialize", {
                "clientInfo": {"name": "study", "title": "Study", "version": "8.3"},
                "capabilities": {"experimentalApi": True},
            })
            self.write({"method": "initialized"})
            self.owner = self.account()
        except BaseException:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.proc.stdout:
                self.mail.put(json.loads(line))
        finally:
            self.mail.put(None)

    def write(self, row):
        self.proc.stdin.write(json.dumps(row, ensure_ascii=False).encode() + b"\n")
        self.proc.stdin.flush()

    def next_event(self, deadline, ok):
        while ok() and time.monotonic() < deadline:
            try:
                event = self.mail.get(timeout=0.1)
            except queue.Empty:
                continue
            if event is None:
                raise RuntimeError("Codex 已关闭")
            if "method" in event and "id" in event:
                self.write({"id": event["id"], "error": {"code": -32601, "message": "Unsupported request"}})
                raise RuntimeError("Codex 请求额外操作，已暂停投递")
            return event
        raise RuntimeError("已暂停或等待 Codex 超时")

    def call(self, method, params, ok=lambda: True, timeout=20):
        self.seq += 1
        if not ok():
            raise RuntimeError("已暂停")
        self.write({"id": self.seq, "method": method, "params": params})
        # Once a queue write has left this process we need its receipt to undo
        # an unconsumed submission if pause arrived in the meantime.
        if method == "thread/queue/add":
            ok = lambda: True
            timeout = min(timeout, 5)
        deadline = time.monotonic() + timeout
        while True:
            event = self.next_event(deadline, ok)
            if event.get("id") == self.seq:
                if "error" in event:
                    if (method == "thread/resume"
                            and "already has an active writer" in event["error"].get("message", "")):
                        raise WriterBusy("原对话正由桌面端使用")
                    raise RuntimeError(f"Codex 无法完成 {method}")
                return event["result"]

    def account(self):
        a = self.call("account/read", {"refreshToken": False}).get("account") or {}
        if a.get("type") != "chatgpt" or not a.get("planType") or not a.get("email"):
            raise RuntimeError("请先确认 Codex 已登录 ChatGPT 套餐")
        return a["email"], a.get("workspaceName"), a["planType"]

    def visible(self, ok):
        # An indexed lookup of this exact thread only. Do not enumerate other chats.
        rows = self.call("thread/list", {"includedThreadIds": [self.thread], "limit": 1,
                                         "currentAccountOnly": True, "archived": False}, ok)["data"]
        return len(rows) == 1 and rows[0]["id"] == self.thread

    def latest(self, ok, *, full=False):
        rows = self.call("thread/turns/list", {
            "threadId": self.thread, "limit": 1, "sortDirection": "desc",
            "itemsView": "full" if full else "notLoaded",
        }, ok)["data"]
        return rows[0] if rows else None

    def begin(self, ok, trace):
        self.desktop_turn = None
        params = {"sandbox": "read-only", "approvalPolicy": "never"}
        if self.thread is None:
            reply = self.call("thread/start", dict(params, cwd=str(self.root)), ok)
            self.thread = str(UUID(reply["thread"]["id"]))
        else:
            deadline = time.monotonic() + 180
            delay = 1
            while ok():
                if not self.visible(ok):
                    raise RuntimeError("原对话已归档或不可见")
                last = self.latest(ok)
                # Another process may see "interrupted" while the owner is still streaming.
                if not last or last["status"] == "failed":
                    raise RuntimeError("请先核对原对话")
                if last["status"] == "completed" and not self.queued(ok):
                    try:
                        reply = self.call("thread/resume", dict(params, threadId=self.thread,
                                                                 excludeTurns=True), ok)
                    except WriterBusy:
                        if not self.queued(ok):
                            self.desktop_turn = last["id"]
                            break
                    else:
                        state = reply["thread"]
                        if (state["id"] != self.thread or state["status"]["type"] != "idle"
                                or self.latest(ok)["id"] != last["id"]):
                            raise RuntimeError("对话在连接时发生变化")
                        break
                if delay == 1:
                    trace("busy")
                until = min(deadline, time.monotonic() + delay)
                while ok() and time.monotonic() < until:
                    time.sleep(0.1)
                if time.monotonic() >= deadline:
                    raise WriterBusy("桌面尚未释放会话，未发送")
                delay = min(delay * 2, 2)
            else:
                return False
        if not ok():
            return False
        if self.account() != self.owner:
            raise RuntimeError("当前工作空间已变化")
        return ok()

    def queued(self, ok):
        return self.call("thread/queue/list", {"threadId": self.thread, "limit": 1}, ok)["data"]

    @staticmethod
    def matches(actual, items):
        def signature(content):
            return [(i["type"], i.get("url") if i["type"] == "image" else i.get("text"))
                    for i in content]
        return signature(actual) == signature(items)

    def enqueue(self, items, ok, trace):
        # Use the owner's native queue. Never start a second turn or take over its writer.
        last = self.latest(ok)
        if (not last or last["id"] != self.desktop_turn or last["status"] != "completed"
                or not self.visible(ok) or self.queued(ok) or not ok()):
            return False
        key = str(uuid4())
        trace("submit")
        entry = self.call("thread/queue/add", {
            "threadId": self.thread, "clientUserMessageId": key, "input": items,
        }, ok)["queuedSubmission"]
        if entry["clientUserMessageId"] != key or not self.matches(entry["input"], items):
            return False
        trace("desktop_queue")
        consumed = False
        started = time.monotonic()
        check = started
        try:
            while ok() and time.monotonic() - started < 300:
                if time.monotonic() < check:
                    time.sleep(0.08)
                    continue
                check = time.monotonic() + 0.65
                last = self.latest(ok)
                if not last or last["id"] == self.desktop_turn:
                    if time.monotonic() - started > 20:
                        return False
                    continue
                if last["status"] == "failed":
                    return False
                if last["status"] != "completed":
                    continue
                current = self.latest(ok, full=True)
                if (not current or current["id"] != last["id"]
                        or current["status"] != "completed" or not self.visible(ok)):
                    return False
                users = [i for i in current["items"] if i["type"] == "userMessage"]
                if (len(users) != 1 or users[0].get("clientId") != key
                        or not self.matches(users[0]["content"], items)):
                    return False
                consumed = True
                if not any(i["type"] == "agentMessage" and i.get("text") for i in current["items"]):
                    return False
                trace("answer_observed")
                trace("readback")
                return True
            return False
        finally:
            if not consumed:
                # Never remove a user's own queued message, or an edited submission.
                pending = self.call("thread/queue/list", {"threadId": self.thread, "limit": 100},
                                    timeout=3)["data"]
                for row in pending:
                    if (row["id"] == entry["id"] and row["clientUserMessageId"] == key
                            and self.matches(row["input"], items)):
                        result = self.call("thread/queue/delete", {
                            "threadId": self.thread, "queuedSubmissionId": row["id"],
                        }, timeout=3)
                        if result["deleted"]:
                            trace("queue_removed")
                        break

    def submit(self, files, text, ok, trace):
        if not self.begin(ok, trace):
            return False
        items = [{"type": "image", "url": "data:image/png;base64," +
                  base64.b64encode(f.read_bytes()).decode("ascii")} for f in files]
        items.append({"type": "text", "text": text})
        if not ok():
            return False
        trace("attach")
        if not ok():
            return False
        if self.desktop_turn is not None:
            return self.enqueue(items, ok, trace)
        trace("submit")
        result = self.call("turn/start", {"threadId": self.thread, "input": items}, ok)
        turn_id = result["turn"]["id"]
        deadline = time.monotonic() + 300
        answered = False
        while True:
            event = self.next_event(deadline, ok)
            params = event.get("params", {})
            if params.get("threadId") != self.thread:
                continue
            if event.get("method") == "item/completed" and params.get("turnId") == turn_id:
                item = params.get("item", {})
                if item.get("type") == "agentMessage" and item.get("text"):
                    if not answered:
                        trace("answer_observed")
                    answered = True
            if event.get("method") == "turn/completed" and params["turn"]["id"] == turn_id:
                if params["turn"]["status"] != "completed" or not answered:
                    return False
                break
        current = self.latest(ok, full=True)
        if not current or current["id"] != turn_id or current["status"] != "completed":
            return False
        messages = [i["content"] for i in current["items"] if i["type"] == "userMessage"]
        if len(messages) != 1:
            return False
        if not self.matches(messages[0], items):
            return False
        if not self.visible(ok):
            return False
        trace("readback")
        return True

    def close(self):
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=4)
        except (subprocess.TimeoutExpired, OSError):
            if self.proc.poll() is None:
                try:
                    for child in reversed(psutil.Process(self.proc.pid).children(recursive=True)):
                        try:
                            child.kill()
                        except psutil.NoSuchProcess:
                            pass
                except psutil.NoSuchProcess:
                    pass
                self.proc.kill()
                self.proc.wait()
        self.reader.join(2)
        self.proc.stdout.close()


class CodexDelivery:
    """Release the writer after each turn so the desktop can take follow-ups."""

    def __init__(self, exe, root):
        self.exe = exe
        self.root = root
        self.thread = None
        self.server = AppServer(exe, root)
        self.owner = self.server.owner
        self.close()  # Recheck the active login in a fresh process when the first question arrives.
        self.failed = False

    def close(self):
        if self.server is not None:
            self.server.close()
            self.server = None

    def send(self, path, ok, trace):
        if self.failed:
            return False
        if not ok():
            return None
        self.failed = True
        files = [path / "study.png", *sorted(path.glob("study-*.png"))]
        prompt = (path / "prompt.txt").read_text(encoding="utf8")
        if not prompt.strip() or len(files) > 4 or not all(f.is_file() for f in files):
            return False
        attempted = False

        def record(stage):
            nonlocal attempted
            if stage == "submit":
                (path / "attempt").touch(exist_ok=False)
                attempted = True
            if stage == "busy":
                (self.root / "waiting").touch()
            if stage in ("submit", "readback"):
                (self.root / "waiting").unlink(missing_ok=True)
            trace(stage)

        try:
            if (path / "attempt").exists():
                return False
            if self.server is None:
                self.server = AppServer(self.exe, self.root)
            if self.server.owner != self.owner:
                raise RuntimeError("账号或工作空间已变化")
            self.server.thread = self.thread
            if not self.server.submit(files, prompt, ok, record):
                if not attempted and not ok():
                    self.failed = False
                    return None
                return False
            self.thread = self.server.thread
            self.failed = False
            return True
        except WriterBusy:
            (self.root / "writer-held").touch()
            raise
        except RuntimeError:
            if not attempted and not ok():
                self.failed = False
                return None
            raise
        finally:
            (self.root / "waiting").unlink(missing_ok=True)
            self.close()
