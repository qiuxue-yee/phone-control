"""Send packets to one ChatGPT chat from a dedicated, minimized browser.

The browser uses its own profile (study/.browser), logged in once with `study login`.
Images go in as file uploads: no focus, clipboard, keyboard or mouse. One launch per study session.
"""

import subprocess
import time
import winreg
from pathlib import Path

PROFILE = Path(__file__).resolve().parent / ".browser"
HOME = "https://chatgpt.com/"

EDITOR = "[contenteditable=true][role=textbox]"
# Tried in order. On a conversation page "附加文件" silently ignores images; "添加照片" works on both pages.
FILES = [f'input[type=file][aria-label="{name}"]' for name in
         ("添加照片", "Add photos", "附加照片或视频", "附加文件", "Attach files")]
SEND = ('button[data-composer-primary-action]:is([aria-label="发送"],[aria-label="Send"],[aria-label="Send prompt"]),'
        "button[data-testid=send-button]")
STOP = ('button[data-composer-primary-action]:is([aria-label*="停止"],[aria-label*="Stop"]),'
        "button[data-testid=stop-button]")
SENT = "main [data-accepted-prompt-id]"
LOGIN = '[data-testid="login-button"],a[href*="/auth/login"]'
CHALLENGE = 'iframe[src*="challenges.cloudflare.com"]'
PROGRESS = "[role=progressbar]"
# Thumbnails in the composer: a 'blob:' preview while uploading, replaced once the upload is done.
ATTACHED = """(e,n)=>{
  const f=e.closest('form')||document.body, imgs=[...f.querySelectorAll('img')];
  return imgs.length>=n && imgs.every(i=>!(i.src||'').startsWith('blob:')) }"""
CHAT_MODE = """()=>{
  const b=[...document.querySelectorAll('button')].find(e=>/^(聊天|Chat)$/.test(e.innerText.trim()));
  if(b && b.getAttribute('aria-pressed')==='false'){ b.click(); return 'switched' }
  return b ? 'chat' : 'none' }"""

ARGS = [
    "--start-minimized", "--window-position=-32000,-32000",
    "--disable-blink-features=AutomationControlled",
    "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
    "--disable-background-timer-throttling", "--disk-cache-size=104857600",
]


def edge_path():
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe") as k:
                return winreg.QueryValue(k, None)
        except OSError:
            continue
    return r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"


def in_use(profile=PROFILE):
    """True while some Edge process runs on the dedicated profile."""
    import psutil
    key = str(profile).lower()
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            if (p.info["name"] or "").lower() == "msedge.exe" and key in " ".join(p.info["cmdline"] or []).lower():
                return True
        except psutil.Error:
            continue
    return False


def login(profile=PROFILE):
    """Open the dedicated profile as a plain Edge window (not automated) so any sign-in method works."""
    if in_use(profile):
        raise RuntimeError("专用浏览器正在被 study 使用，请先 study stop")
    profile.mkdir(exist_ok=True)
    subprocess.Popen([edge_path(), f"--user-data-dir={profile}", "--no-first-run", HOME])
    return "已打开专用浏览器。登录 ChatGPT 后关掉窗口即可"


class Sender:
    def __init__(self, profile=PROFILE, notify=lambda text: None, log=lambda event, **kw: None):
        self.profile, self.notify, self.log = Path(profile), notify, log
        self.pw = self.ctx = self.page = None
        self.chat = None          # the conversation URL after the first send

    # ---- browser lifecycle ---------------------------------------------------------------------------------
    def open(self):
        from playwright.sync_api import sync_playwright
        if not self.profile.exists():
            raise RuntimeError("还没登录过专用浏览器，请先运行 study login")
        if in_use(self.profile):
            raise RuntimeError("专用浏览器已经开着（可能是 study login 的窗口），请关掉后重试")
        self.pw = self.pw or sync_playwright().start()
        self.ctx = self.pw.chromium.launch_persistent_context(
            str(self.profile), channel="msedge", headless=False, no_viewport=True,
            ignore_default_args=["--enable-automation"], args=ARGS)
        self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        self._window("minimized")
        self.page.goto(self.chat or HOME, wait_until="domcontentloaded", timeout=45000)
        self.ready(lambda: True)
        if not self.chat:
            # ChatGPT restores the last text typed on its new-chat page (often our own previous first prompt).
            # Nobody types in this dedicated browser, so a new chat always starts empty.
            self._clear()
        self.log("sender_open", chat=bool(self.chat))

    def close(self):
        for step in (lambda: self.ctx and self.ctx.close(), lambda: self.pw and self.pw.stop()):
            try:
                step()
            except Exception:  # noqa: BLE001 - closing a dead browser
                pass
        self.ctx = self.page = self.pw = None

    def alive(self):
        try:
            return self.page is not None and not self.page.is_closed() and bool(self.ctx.pages)
        except Exception:  # noqa: BLE001
            return False

    def _window(self, state):
        cdp = self.ctx.new_cdp_session(self.page)
        wid = cdp.send("Browser.getWindowForTarget")["windowId"]
        if state == "normal":
            cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "normal"}})
            cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"left": 120, "top": 60, "width": 1200, "height": 900}})
            self.page.bring_to_front()
        else:
            cdp.send("Browser.setWindowBounds", {"windowId": wid, "bounds": {"windowState": "minimized"}})
        cdp.detach()

    # ---- page state ------------------------------------------------------------------------------------------
    def problem(self):
        """None when the page can take a message, else a short reason."""
        p = self.page
        if p.locator(CHALLENGE).count() or "just a moment" in (p.title() or "").lower():
            return "verify"
        if p.locator(LOGIN).count():
            return "login"
        if not p.locator(EDITOR).count():
            return "loading"
        return None

    def ready(self, ok, wait=600):
        """Wait until the page can take a message. Shows the window when the user must log in or verify."""
        deadline = time.monotonic() + wait
        shown = False
        while ok():
            why = self.problem()
            if why is None:
                if shown:
                    self._window("minimized")
                    self.log("sender_resumed")
                if self.page.evaluate(CHAT_MODE) == "switched":
                    self.log("chat_mode_switched")
                return True
            if why in ("login", "verify") and not shown:
                self._window("normal")
                self.notify("请在弹出的窗口里登录 ChatGPT 或点一下验证，完成后自动继续")
                self.log("sender_wait", reason=why)
                shown = True
            if time.monotonic() > deadline:
                raise RuntimeError("ChatGPT 页面一直没准备好" if why == "loading" else "等待登录或验证超时")
            self.page.wait_for_timeout(1000 if why == "loading" else 2000)
        return False

    def _retry(self, fn, tries=3):
        for i in range(tries):
            try:
                return fn()
            except Exception:  # noqa: BLE001 - transient DOM state
                if i == tries - 1:
                    raise
                time.sleep(0.3)

    def _clear(self):
        try:
            self.page.locator(EDITOR).first.fill("")
            self.page.evaluate("""()=>document.querySelectorAll(
                'button[aria-label*="移除"],button[aria-label*="Remove"],button[data-testid*="remove-file"]').forEach(b=>b.click())""")
        except Exception:  # noqa: BLE001
            pass

    # ---- one packet ------------------------------------------------------------------------------------------
    def send(self, folder, ok=lambda: True, trace=lambda stage: None):
        """'sent', 'skipped:<reason>', 'uncertain', or None when cancelled before anything was typed."""
        folder = Path(folder)
        prompt = (folder / "prompt.txt").read_text(encoding="utf8")
        files = [str(f) for f in [folder / "study.png", *sorted(folder.glob("study-*.png"))] if f.exists()]
        if not self.alive():
            self.close()
            self.open()
        p = self.page
        here = p.url.split("?")[0]
        if self.chat and here != self.chat and "local-" not in here:
            p.goto(self.chat, wait_until="domcontentloaded", timeout=45000)
        if not self.ready(ok):
            return None
        busy_until = time.monotonic() + 120
        while p.locator(STOP).count():
            if not ok():
                return None
            if time.monotonic() > busy_until:
                return "skipped:上一条回答两分钟还没写完"
            p.wait_for_timeout(300)
        editor = p.locator(EDITOR).first
        if self._retry(lambda: editor.inner_text()).strip():
            # Only this program types here; ChatGPT restores our own last prompt as a draft after a reload.
            self._clear()
            self.log("draft_cleared")
        before = p.locator(SENT).count()
        trace("attach")
        if files and not self._attach(files):
            self._clear()
            return "skipped:图片没能附上"
        self._retry(lambda: editor.fill(prompt, timeout=8000))
        deadline = time.monotonic() + 45
        button = p.locator(SEND).first
        while True:
            if (button.count() and button.is_enabled() and not p.locator(PROGRESS).count()
                    and editor.evaluate(ATTACHED, len(files))):
                break
            if time.monotonic() > deadline:
                self._clear()
                return "skipped:图片上传超时"
            p.wait_for_timeout(150)
        trace("submit")
        p.evaluate("s=>document.querySelector(s).click()", SEND)
        # From here on never retry: the message may be out.
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if p.locator(SENT).count() > before:
                trace("readback")
                self._remember_chat()
                return "sent"
            p.wait_for_timeout(150)
        return "uncertain"

    def _attach(self, files):
        """Put the images in the composer; True once a thumbnail per image shows up."""
        p = self.page
        editor = p.locator(EDITOR).first
        shown = "e=>(e.closest('form')||document.body).querySelectorAll('img').length"
        for sel in FILES:
            field = p.locator(sel)
            if not field.count():
                continue
            self._retry(lambda: field.first.set_input_files(files, timeout=8000))
            deadline = time.monotonic() + 2.5
            while time.monotonic() < deadline:
                if editor.evaluate(shown) >= len(files):
                    return True
                p.wait_for_timeout(150)
            self.log("attach_ignored", input=sel)
            self._clear()
        return False

    def _remember_chat(self):
        """The first send gets a temporary 'local-…' address; keep the real one once the server assigns it."""
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            url = self.page.url.split("?")[0]
            if "/c/" in url and "local-" not in url:
                self.chat = url
                return
            self.page.wait_for_timeout(250)
