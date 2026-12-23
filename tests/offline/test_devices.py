"""Two devices plugged in (no real device): every connection the service opens goes to the device it serves, and
--device iphone / ipad / nothing picks the right serial."""
import asyncio
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from phone_control.service import client as phone  # noqa: E402
from phone_control.service import Phone  # noqa: E402

IPHONE = "00008000-1111111111111111"
IPAD = "00008000-2222222222222222"


class FakeLockdown:
    def __init__(self, serial):
        self.udid = serial
        self.all_values = {"DeviceClass": {IPHONE: "iPhone", IPAD: "iPad"}[serial]}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class TwoDevices(unittest.TestCase):
    """create_using_usbmux() without a serial returns the FIRST device (the iPhone), as the real one does."""

    def setUp(self):
        self.asked: list = []
        self.removed: list = []

        async def create_using_usbmux(serial=None, **kw):
            self.asked.append(serial)
            return FakeLockdown(serial or IPHONE)
        self.patches = [mock.patch("pymobiledevice3.lockdown.create_using_usbmux", create_using_usbmux)]
        test = self

        class FakeProxy:
            def __init__(self, lockdown):
                self.ld = lockdown

            async def get_apps(self, application_type="Any", calculate_sizes=False):
                test.used = self.ld.udid
                names = ["Goodnotes"] if self.ld.udid == IPAD else ["设置", "澳觅", "澳觅极速版"]
                return {"com.x." + n: {"CFBundleDisplayName": n, "StaticDiskUsage": 1e9} for n in names
                        if "com.x." + n not in [b for _, b in test.removed]}

            async def uninstall(self, bid, *a, **k):
                test.removed.append((self.ld.udid, bid))
        self.patches.append(mock.patch("pymobiledevice3.services.installation_proxy.InstallationProxyService", FakeProxy))

        class FakeInspector:
            def __init__(self, lockdown):
                test.used = lockdown.udid

            async def connect(self):
                pass

            async def open_app(self, *a):
                return "app"

            async def automation_session(self, app):
                return types.SimpleNamespace()

        class FakeDriver:
            def __init__(self, session):
                pass

            async def start_session(self):
                pass
        self.patches.append(mock.patch("pymobiledevice3.services.webinspector.WebinspectorService", FakeInspector))
        self.patches.append(mock.patch("pymobiledevice3.services.web_protocol.driver.WebDriver", FakeDriver))
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def _phone(self, serial):
        p = Phone.__new__(Phone)          # no stream, no log file: only what these calls need
        p.udid, p.serial, p._apps, p._web = serial, serial, None, None
        p._log = lambda what: None
        return p

    def test_apps_storage_web_use_the_served_device(self):
        p = self._phone(IPAD)
        apps = asyncio.run(p.apps())
        self.assertEqual(self.used, IPAD)
        self.assertIn("Goodnotes", apps)
        rows = asyncio.run(p.storage())
        self.assertEqual(self.used, IPAD)
        self.assertEqual(rows[0]["app"], "Goodnotes")
        asyncio.run(p._web_driver())
        self.assertEqual(self.used, IPAD)
        self.assertEqual(self.asked, [IPAD, IPAD, IPAD])

    def test_iphone_service_still_gets_iphone(self):
        p = self._phone(IPHONE)
        self.assertIn("设置", asyncio.run(p.apps()))
        self.assertEqual(self.asked, [IPHONE])


class Uninstall(TwoDevices):
    def test_needs_confirm_and_exact_name(self):
        p = self._phone(IPHONE)
        out = asyncio.run(p.uninstall("澳觅"))
        self.assertIn("refused", out)
        self.assertEqual(self.removed, [])
        self.assertIn("not_found", asyncio.run(p.uninstall("澳", confirm=True)))      # no fuzzy match
        self.assertEqual(self.removed, [])

    def test_removes_on_the_served_device_only(self):
        p = self._phone(IPHONE)
        out = asyncio.run(p.uninstall("澳觅", confirm=True))
        self.assertEqual(self.removed, [(IPHONE, "com.x.澳觅")])
        self.assertTrue(out["verified_gone"])
        self.assertIn("澳觅极速版", asyncio.run(p.apps()))


class PickDevice(unittest.TestCase):
    def setUp(self):
        self.saved = None
        self.ps = [mock.patch.object(phone, "list_devices", lambda: [IPHONE, IPAD]),
                   mock.patch.object(phone, "device_classes",
                                     lambda serials=None: {IPHONE: "iphone", IPAD: "ipad"}),
                   mock.patch.object(phone, "saved_device", lambda: self.saved)]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in self.ps:
            p.stop()

    def test_by_class(self):
        self.assertEqual(phone.pick_device("ipad"), (IPAD, None))
        self.assertEqual(phone.pick_device("iPhone"), (IPHONE, None))

    def test_by_serial_still_works(self):
        self.assertEqual(phone.pick_device(IPAD.replace("-", "")), (IPAD, None))

    def test_by_the_end_of_the_serial(self):
        self.assertEqual(phone.pick_device("222222"), (IPAD, None))
        self.assertIsNone(phone.pick_device("0000")[0])                       # unknown end: no guess
        self.assertNotIn(IPAD, phone.pick_device("9999")[1])                  # messages show only the end

    def test_two_devices_need_a_choice(self):
        serial, msg = phone.pick_device(None)
        self.assertIsNone(serial)
        self.assertIn("--device iphone", msg)

    def test_switch_choice_is_the_default(self):
        self.saved = IPAD
        self.assertEqual(phone.pick_device(None), (IPAD, None))

    def test_unplugged_saved_choice_is_ignored(self):
        self.saved = "00008000-3333333333333333"
        self.assertIsNone(phone.pick_device(None)[0])

    def test_missing_class(self):
        with mock.patch.object(phone, "list_devices", lambda: [IPHONE]):
            serial, msg = phone.pick_device("ipad")
        self.assertIsNone(serial)
        self.assertIn("iPad", msg)


class StudyPicksTheIpad(unittest.TestCase):
    """study (checkup.select_device(family='iPad')) with an iPhone plugged in next to the iPad: the iPad; its stream
    stops and hints use the iPad's own port."""

    def test_family_picks_among_two_wired(self):
        from phone_control import checkup

        class Mux:
            def __init__(self, serial):
                self.serial, self.connection_type = serial, "USB"

        async def list_devices():
            return [Mux(IPHONE), Mux(IPAD)]
        checked = []

        async def check(serial, require_usb=False, family=None):
            checked.append(serial)
            return serial

        async def product_type(serial):
            return {IPHONE: "iPhone18,1", IPAD: "iPad14,8"}[serial]
        with mock.patch.object(checkup.usbmux, "list_devices", list_devices), \
                mock.patch.object(checkup, "check", check), mock.patch.object(checkup, "product_type", product_type):
            self.assertEqual(asyncio.run(checkup.select_device("iPad")), IPAD)
            with self.assertRaises(RuntimeError):
                asyncio.run(checkup.select_device(None))                     # no family: one cable only
        self.assertEqual(checked, [IPAD])

    def test_hint_names_the_real_port(self):
        sys.path.insert(0, str(ROOT / "study"))
        import live
        self.assertIn("8776", live.device_hint("busy", "port 8776 is used by another program (x.exe)"))
        self.assertNotIn("8766", live.device_hint("busy", "port 8776 is used by another program (x.exe)"))

    def test_unstick_only_the_ipads_stream(self):
        sys.path.insert(0, str(ROOT / "study"))
        import live
        from phone_control import _server
        killed, asked = [], []

        def find_server(port):
            asked.append(port)
            return types.SimpleNamespace(pid=7), ["python", "serve-web", "--udid", IPHONE]
        with mock.patch.object(_server, "stream_port", lambda s: 8776), \
                mock.patch.object(_server, "find_server", find_server), \
                mock.patch.object(_server, "_tree_top", lambda pr: pr), \
                mock.patch.object(_server, "kill_tree", killed.append):
            self.assertFalse(live._unstick_stream(IPAD))                     # it serves the iPhone: left alone
        self.assertEqual(asked, [8776])
        self.assertEqual(killed, [])


if __name__ == "__main__":
    unittest.main()
