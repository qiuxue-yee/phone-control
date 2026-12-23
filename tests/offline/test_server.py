"""Who starts and who stops the shared stream process (phase 5, A), several real processes, no device: a stand-in
serve-web (fake_serve_web.py, started through the PHONE_SERVE_WEB_CMD test hook) on a free port, lock and state
files in a temporary folder (PHONE_STATE_DIR). Checks: readers starting together start it once; the starter
leaving keeps it for the others; the last one out stops it; a process that dies while starting does not cause a
second start; a stream process this project did not start, or another program on the port, is never stopped."""
import json
import multiprocessing as mp
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

FAKE = HERE / "fake_serve_web.py"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def port_open(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.3).close()
        return True
    except OSError:
        return False


def _reader(env, port, start_evt, hold_s, out_path):
    """One independent program: Device.connect (read-only), read for HOLD_S, close; report what happened."""
    os.environ.update(env)
    start_evt.wait(30)
    from phone_control import Device
    t0 = time.monotonic()
    d = Device.connect(read_only=True, port=port, timeout=30, fresh=False)
    first = d.latest()
    seen = first.seq
    end = time.monotonic() + hold_s
    while time.monotonic() < end:
        try:
            seen = d.wait_frame(seen, timeout=1).seq
        except Exception:  # noqa: BLE001
            pass
    owned = d.owns_stream
    msg = d.close()
    Path(out_path).write_text(json.dumps({"owned": owned, "release": msg, "frames": seen,
                                          "connect_s": round(time.monotonic() - t0 - hold_s, 2)}))


def _start_and_die(env, port, ready):
    """Takes the start lock, launches the stream process, then dies before it is up (lock abandoned)."""
    os.environ.update(env)
    from phone_control._server import Server
    s = Server(port=port)
    c = s.claim()
    c.__enter__()
    cmd, _ = s._command()
    s.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    import psutil
    from phone_control._server import _state_file
    from phone_control._xlock import atomic_write
    atomic_write(_state_file(port), json.dumps({"pid": s.proc.pid, "create_time": psutil.Process(s.proc.pid)
                                                .create_time(), "port": port}).encode())
    ready.set()
    os._exit(7)


class Ownership(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.port = free_port()
        self.log = self.dir / "launches.txt"
        self.env = {"PHONE_STATE_DIR": str(self.dir / "state"),
                    "PHONE_SERVE_WEB_CMD": json.dumps([sys.executable, str(FAKE), "pymobiledevice3", "serve-web",
                                                       "--http-port", "{port}", "--log", str(self.log),
                                                       "--slow-start", "1.0"])}
        self._old = {k: os.environ.get(k) for k in self.env}
        os.environ.update(self.env)
        self.ctx = mp.get_context("spawn")
        self.extra = []

    def tearDown(self):
        for k, v in self._old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        import psutil
        for pid in self.launched() + self.extra:            # never leave a stand-in running
            try:
                p = psutil.Process(pid)
                for c in p.children(recursive=True) + [p]:
                    c.kill()
            except psutil.Error:
                pass
        time.sleep(0.2)
        self.tmp.cleanup()

    def launched(self):
        try:
            return [int(x) for x in self.log.read_text().split()]
        except OSError:
            return []

    def readers(self, holds):
        start = self.ctx.Event()
        outs = [self.dir / f"r{i}.json" for i in range(len(holds))]
        ps = [self.ctx.Process(target=_reader, args=(self.env, self.port, start, h, str(o)))
              for h, o in zip(holds, outs)]
        [p.start() for p in ps]
        time.sleep(1.0)                                      # all are waiting at the start line
        start.set()
        return ps, outs

    def test_three_readers_start_once_last_out_stops(self):
        ps, outs = self.readers([1.0, 3.0, 5.0])
        [p.join(60) for p in ps]
        res = [json.loads(o.read_text()) for o in outs]
        self.assertEqual(len(self.launched()), 1, res)      # started once, though all asked at the same moment
        self.assertEqual(sum(r["owned"] for r in res), 1)
        self.assertTrue(all(r["frames"] > 3 for r in res), res)
        self.assertEqual([r["release"] for r in res[:2]], ["left running (another reader is connected)"] * 2)
        self.assertTrue(res[2]["release"].startswith("stopped"), res[2])
        time.sleep(0.5)
        self.assertFalse(port_open(self.port))
        self.assertFalse((self.dir / "state" / f"serve-web-{self.port}.json").exists())

    def test_starter_leaves_first_others_keep_reading(self):
        ps, outs = self.readers([0.5])                       # the starter
        late_start = self.ctx.Event()
        late_out = self.dir / "late.json"
        time.sleep(0.2)
        late = self.ctx.Process(target=_reader, args=(self.env, self.port, late_start, 4.0, str(late_out)))
        late.start()
        late_start.set()
        ps[0].join(60)
        r0 = json.loads(outs[0].read_text())
        self.assertTrue(r0["owned"])
        self.assertTrue(port_open(self.port))                # still served for the late reader
        late.join(60)
        rl = json.loads(late_out.read_text())
        self.assertFalse(rl["owned"])
        self.assertTrue(rl["release"].startswith("stopped"), rl)   # the last one out stops it, whoever started it
        self.assertEqual(len(self.launched()), 1)

    def test_starter_dies_while_starting_no_second_start(self):
        ready = self.ctx.Event()
        p = self.ctx.Process(target=_start_and_die, args=(self.env, self.port, ready))
        p.start()
        self.assertTrue(ready.wait(30))
        p.join(10)
        ps, outs = self.readers([1.0])
        ps[0].join(60)
        r = json.loads(outs[0].read_text())
        self.assertEqual(len(self.launched()), 1, r)         # waited for the dead starter's process, used it
        self.assertFalse(r["owned"])
        self.assertTrue(r["release"].startswith("stopped"), r)   # the state file proves this project started it

    def test_foreign_stream_process_is_never_stopped(self):
        pr = subprocess.Popen([sys.executable, str(FAKE), "pymobiledevice3", "serve-web", "--http-port",
                               str(self.port), "--log", str(self.dir / "foreign.txt")])
        self.extra.append(pr.pid)
        deadline = time.monotonic() + 20
        while not port_open(self.port) and time.monotonic() < deadline:
            time.sleep(0.1)
        ps, outs = self.readers([1.0])
        ps[0].join(60)
        r = json.loads(outs[0].read_text())
        self.assertEqual(r["release"], "left running (not started by phone_control)")
        self.assertIsNone(pr.poll())
        self.assertEqual(self.launched(), [])

    def test_same_process_two_devices_and_a_leftover_input_connection(self):
        """Regression (real device, 2026-12-18): the service's leftover keep-alive input connection counted as a
        reader, so the stream process outlived the service. Now: a second open Device in the same process keeps
        it; once none is open, leftover connections of this process do not."""
        from phone_control import Device
        a = Device.connect(read_only=True, port=self.port, timeout=30, fresh=False)
        b = Device.connect(read_only=True, port=self.port, timeout=30, fresh=False)
        extra = socket.create_connection(("127.0.0.1", self.port))      # like an idle HTTP input connection
        try:
            self.assertEqual(a.close(), "left running (another reader is connected)")
            self.assertTrue(port_open(self.port))
            self.assertTrue(b.close().startswith("stopped"))
            time.sleep(0.5)
            self.assertFalse(port_open(self.port))
            self.assertEqual(len(self.launched()), 1)
        finally:
            extra.close()

    def test_failed_start_releases_only_what_nobody_reads(self):
        """A start that fails after launching the stream process (here: the caller's on_server step raises) stops
        that process again; but while another stream of this process reads it, it stays."""
        from phone_control.stream import Stream

        def boom(_):
            raise RuntimeError("caller step failed")
        with self.assertRaises(RuntimeError):
            Stream(port=self.port).start(timeout=30, on_server=boom, fresh=False)
        time.sleep(0.5)
        self.assertFalse(port_open(self.port))
        a = Stream(port=self.port).start(timeout=30, fresh=False)
        try:
            with self.assertRaises(RuntimeError):
                Stream(port=self.port).start(timeout=30, on_server=boom, fresh=False)
            self.assertIsNotNone(a.wait_frame(a.seq, timeout=5))      # the first reader keeps reading
            self.assertTrue(port_open(self.port))
        finally:
            a.close()

    def test_usb_problems_say_what_to_do(self):
        """No device, not paired, no USB service, locked: each a reason and an instruction (stand-in exceptions
        with the names pymobiledevice3 uses; these states cannot be made safely on the real device)."""
        from phone_control._server import usb_problem
        cases = {"NoDeviceConnectedError": ("no_device", "plug it in"), "NotPairedError": ("not_paired", "Trust"),
                 "UserDeniedPairingError": ("not_paired", "Trust"), "ConnectionFailedToUsbmuxdError": ("no_usbmux", "Apple"),
                 "PasscodeRequiredError": ("locked", "unlock"), "OSError": ("no_device", "cable")}
        for name, (reason, hint) in cases.items():
            r, msg = usb_problem(type(name, (Exception,), {})())
            self.assertEqual(r, reason, name)
            self.assertIn(hint, msg, name)

    def test_other_program_on_the_port_is_refused_and_untouched(self):
        s = socket.socket()
        s.bind(("127.0.0.1", self.port))
        s.listen(1)
        try:
            from phone_control import Device, StreamError
            with self.assertRaises(StreamError) as cm:
                Device.connect(read_only=True, port=self.port, timeout=5)
            self.assertEqual(cm.exception.kind, "busy")
            self.assertEqual(self.launched(), [])
        finally:
            s.close()


class Wireless(unittest.TestCase):
    """12-20: study left a Wi-Fi reader running after `study stop`, and a Wi-Fi tunnel still opening never noticed the
    cable was back."""

    def test_stop_wireless_ends_only_that_devices_reader(self):
        from phone_control._server import stop_wireless
        code = "import time; time.sleep(60)"
        mine = subprocess.Popen([sys.executable, "-c", code, "phone_control._wireless", "--http-port", "1",
                                 "--udid", "00008000-AAAA", "--auto"])
        other = subprocess.Popen([sys.executable, "-c", code, "phone_control._wireless", "--http-port", "2",
                                  "--udid", "00008000-BBBB"])
        usb = subprocess.Popen([sys.executable, "-c", code, "serve-web", "--udid", "00008000-AAAA"])
        try:
            time.sleep(0.5)
            self.assertGreaterEqual(stop_wireless("00008000-aaaa"), 1)
            mine.wait(5)
            self.assertIsNone(other.poll())
            self.assertIsNone(usb.poll())
        finally:
            for pr in (mine, other, usb):
                pr.kill()

    def test_cable_back_while_the_wifi_tunnel_is_still_opening(self):
        import asyncio
        from unittest import mock
        from phone_control import _wireless
        answers = iter([False, False, True, True, True])

        async def wired(serial):
            return next(answers)

        async def hangs(serial, port, usb):
            await asyncio.sleep(60)                  # a Wi-Fi tunnel that never finishes opening

        with mock.patch.object(_wireless, "wired", wired), mock.patch.object(_wireless, "stream", hangs):
            t0 = time.monotonic()
            asyncio.run(_wireless.serve("X", 1, True, every=0.05))
            self.assertLess(time.monotonic() - t0, 2)


if __name__ == "__main__":
    unittest.main()
