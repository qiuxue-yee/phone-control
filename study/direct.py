"""One answer session per run. Never search history or retry uncertain requests."""
import base64
import json
import shutil
import subprocess
import time
from pathlib import Path
from uuid import UUID, uuid4

import psutil


def executable(target):
    found = shutil.which(target + ".exe") or shutil.which(target + ".cmd")
    if not found and target == "claude":
        choices = list(Path.home().glob(".vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude.exe"))
        if len(choices) == 1:
            found = str(choices[0])
    if not found:
        raise ValueError(f"请先安装并登录 {target}")
    return found


def account(target, exe, *, identity=False):
    args = ["login", "status"] if target == "codex" else ["auth", "status"]
    p = subprocess.run([exe, *args], capture_output=True, timeout=10,
                       creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode:
        return False
    if target == "codex":
        return b"Logged in using ChatGPT" in p.stderr + p.stdout
    info = json.loads(p.stdout)
    if not (info.get("loggedIn") and info.get("subscriptionType") and info.get("authMethod") == "claude.ai"):
        return False
    if identity:
        if not info.get("email") or not info.get("orgId"):
            return False
        return info["email"], info["orgId"], info["subscriptionType"]
    return True


def request(target, thread, files, text):
    if target == "codex":
        args = ["exec", "--sandbox", "read-only"]
        if thread:
            args += ["resume", thread]
        args += ["--skip-git-repo-check", "--json"]
        for f in files:
            args += ["-i", str(f.resolve())]
        return args, text.encode()
    blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/png",
               "data": base64.b64encode(f.read_bytes()).decode()}} for f in files]
    blocks.append({"type": "text", "text": text})
    line = {"type": "user", "message": {"role": "user", "content": blocks}}
    args = ["-p", "--input-format", "stream-json", "--output-format", "json", "--tools", ""]
    args += ["--resume", thread] if thread else ["--session-id", str(uuid4())]
    return args, (json.dumps(line) + "\n").encode()


def receipt(target, thread, data):
    if target == "claude":
        result = json.loads(data)
        if result.get("is_error") or not result.get("result"):
            return None
        ident = result["session_id"]
    else:
        rows = [json.loads(line) for line in data.splitlines() if line.strip()]
        ids = [r["thread_id"] for r in rows if r["type"] == "thread.started"]
        if len(ids) != 1 or rows[-1]["type"] != "turn.completed" or not any(
            r.get("item", {}).get("type") == "agent_message" for r in rows
        ):
            return None
        ident = ids[0]
    return ident if str(UUID(ident)) == ident and (not thread or ident == thread) else None


class Direct:
    def __init__(self, target, root):
        self.target, self.root = target, root
        self.exe = executable(target)
        self.thread = None
        self.failed = False
        self.owner = account(target, self.exe, identity=True)
        if not self.owner:
            raise ValueError("请确认所选客户端已登录套餐账号")

    def send(self, path, ok, trace):
        if self.failed:
            return False
        if not ok():
            return None
        self.failed = True
        files = [path / "study.png", *sorted(path.glob("study-*.png"))]
        if not all(f.is_file() for f in files) or account(self.target, self.exe, identity=True) != self.owner:
            return False
        args, payload = request(self.target, self.thread, files, (path / "prompt.txt").read_text(encoding="utf8"))
        if not ok():
            self.failed = False
            return None
        (path / "attempt").touch(exist_ok=False)
        trace("attach")
        proc = subprocess.Popen([self.exe, *args], cwd=self.root, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW)
        deadline = time.monotonic() + 300
        trace("submit")
        try:
            while ok() and time.monotonic() < deadline:
                try:
                    data, _ = proc.communicate(payload, timeout=.25)
                    break
                except subprocess.TimeoutExpired:
                    payload = None
            else:
                return False
        finally:
            if proc.poll() is None:
                for child in reversed(psutil.Process(proc.pid).children(recursive=True)):
                    try:
                        child.kill()
                    except psutil.NoSuchProcess:
                        pass
                proc.kill()
                proc.wait()
        if proc.returncode:
            return False
        expected = args[-1] if not self.thread and self.target == "claude" else self.thread
        ident = receipt(self.target, expected, data)
        if not ident:
            return False
        if not self.thread:
            (self.root / "resume.txt").write_text(
                ("codex resume " if self.target == "codex" else "claude --resume ") + ident, encoding="utf8")
        self.thread = ident
        self.failed = False
        trace("readback")
        trace("answer_observed")
        return True
