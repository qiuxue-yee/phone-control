"""Apps, links, Shortcuts, Safari automation and device data (no screen)."""
from __future__ import annotations

from .base import *  # noqa: F401,F403


class AppsMixin:
    # ---- apps, links, Shortcuts ---------------------------------------------
    async def _launch(self, bundle_id: str, url: Optional[str] = None):
        import plistlib
        from pymobiledevice3.remote.core_device.app_service import AppServiceService
        options = {"arguments": [], "environmentVariables": {}, "standardIOUsesPseudoterminals": True,
                   "startStopped": False, "terminateExisting": False, "user": {"shortName": "mobile"},
                   "platformSpecificOptions": plistlib.dumps({})}
        if url:
            options["payloadURL"] = {"relative": url}
        if getattr(self, "_web", None):
            # while a Safari automation session is open, iOS refuses to launch apps (CoreDevice error 10002)
            await self.web_close()
            await asyncio.sleep(0.5)
        async with AppServiceService(self.rsd) as svc:
            await svc.invoke("com.apple.coredevice.feature.launchapplication",
                             {"applicationSpecifier": {"bundleIdentifier": {"_0": bundle_id}},
                              "options": options, "standardIOIdentifiers": {}})
        self._expect_change()

    async def apps(self) -> dict[str, str]:
        """Display name -> bundle id, for every app (cached)."""
        if self._apps is None:
            from pymobiledevice3.services.installation_proxy import InstallationProxyService
            svc = InstallationProxyService(lockdown=await self.lockdown())
            raw = await svc.get_apps(application_type="Any")
            self._apps = {}
            for bid, info in raw.items():
                if "hidden" in (info.get("SBAppTags") or []):
                    continue                      # background components, not home-screen apps
                for key in ("CFBundleDisplayName", "CFBundleName"):
                    if info.get(key):
                        self._apps.setdefault(info[key], bid)
        return self._apps

    async def open_app(self, name: str) -> dict:
        """Open an app by its name (e.g. 设置, 微信, Goodnotes) or bundle id."""
        apps = await self.apps()
        bid = name if "." in name and name in apps.values() else apps.get(name)
        if not bid:
            low = name.lower()
            match = [n for n in apps if low in n.lower()]
            bid = apps[min(match, key=len)] if match else None
        if not bid:
            return {"not_found": name, "hint": "try ./phone apps to list names"}
        await self._launch(bid)
        self._log(f"open {name} ({bid})")
        return {"opened": name, "bundle": bid}

    async def open_url(self, url: str, bundle: Optional[str] = None) -> dict:
        """Open a link in the right app: http(s)->Safari, shortcuts://->Shortcuts, prefs:->Settings."""
        if not bundle:
            scheme = url.split(":", 1)[0].lower()
            bundle = {"http": "com.apple.mobilesafari", "https": "com.apple.mobilesafari",
                      "shortcuts": "com.apple.shortcuts", "prefs": "com.apple.Preferences",
                      "app-prefs": "com.apple.Preferences"}.get(scheme)
            if not bundle:
                return {"error": f"which app handles {scheme}:// ? pass its bundle id"}
        await self._launch(bundle, url)
        self._log(f"url {url}")
        return {"opened_url": url, "in": bundle}

    async def shortcut(self, name: str, text: Optional[str] = None) -> dict:
        """Run an iPad Shortcut by name, optionally passing text as its input."""
        url = "shortcuts://run-shortcut?name=" + urllib.parse.quote(name)
        if text is not None:
            url += "&input=text&text=" + urllib.parse.quote(text)
        return await self.open_url(url)

    # ---- Safari automation ---------------------------------------------------
    async def _web_driver(self):
        if getattr(self, "_web", None) is None:
            from pymobiledevice3.services.webinspector import WebinspectorService, SAFARI
            from pymobiledevice3.services.web_protocol.driver import WebDriver
            insp = WebinspectorService(lockdown=await self.lockdown())
            await insp.connect()
            session = await insp.automation_session(await insp.open_app(SAFARI, 5.0))
            d = WebDriver(session)
            await d.start_session()
            self._web = (insp, session, d)
        return self._web[2]

    async def web_close(self):
        if getattr(self, "_web", None):
            insp, session, _ = self._web
            self._web = None
            for f in (session.stop_session, insp.close):
                try:
                    await f()
                except Exception:  # noqa: BLE001
                    pass

    async def web(self, url: Optional[str] = None, js: Optional[str] = None) -> dict:
        """Safari automation window (kept open between calls). Opens URL and/or runs JS; returns title, url and
        page text (or the JS result). Click with JS, e.g. js="document.querySelector('a').click()".
        Note: this window may not share your normal Safari logins."""
        for attempt in (1, 2):
            try:
                d = await self._web_driver()
                if url:
                    await d.get(url)
                out = {"url": await d.get_current_url(), "title": await d.execute_script("return document.title")}
                if js:
                    code = js if re.match(r"\s*(return\b|var |let |const |function)", js) or ";" in js else "return " + js
                    out["result"] = await d.execute_script(code)
                    await asyncio.sleep(0.6)
                    out["url_after"] = await d.get_current_url()
                else:
                    out["text"] = (await d.execute_script("return document.body ? document.body.innerText : ''"))[:4000]
                self._log(f"web {url or ''} {js or ''}"[:120])
                return out
            except Exception:  # noqa: BLE001  (session went away: reopen once)
                await self.web_close()
                if attempt == 2:
                    raise

    # ---- device data (no screen at all) ---------------------------------------
    async def storage(self, top: int = 15) -> list[dict]:
        from pymobiledevice3.services.installation_proxy import InstallationProxyService
        svc = InstallationProxyService(lockdown=await self.lockdown())
        apps = await svc.get_apps(application_type="User", calculate_sizes=True)
        rows = [{"app": i.get("CFBundleDisplayName") or i.get("CFBundleName") or b, "bundle": b,
                 "GB": round(((i.get("StaticDiskUsage") or 0) + (i.get("DynamicDiskUsage") or 0)) / 1e9, 2)}
                for b, i in apps.items()]
        return sorted(rows, key=lambda r: -r["GB"])[:top]


    async def uninstall(self, name: str, confirm: bool = False) -> dict:
        """Remove one app by its exact display name or bundle id (no fuzzy match). Without confirm: only says
        what would be removed. Its data on the device goes with it; the account is not touched."""
        apps = await self.apps()
        bid = name if name in apps.values() else apps.get(name)
        if not bid:
            return {"not_found": name, "hint": "exact name as `phone apps` lists it, or the bundle id"}
        if not confirm:
            return {"refused": f"uninstall {name} ({bid})", "why": "needs --confirm after the user said yes in chat"}
        from pymobiledevice3.services.installation_proxy import InstallationProxyService
        svc = InstallationProxyService(lockdown=await self.lockdown())
        await svc.uninstall(bid)
        self._apps = None
        still = bid in (await self.apps()).values()
        self._log(f"uninstall {name} ({bid}) -> {'still there' if still else 'removed'}")
        return {"uninstalled": name, "bundle": bid, "verified_gone": not still}


