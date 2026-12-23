"""Stand-in for `pymobiledevice3 ... display serve-web` in the offline checks (its command line carries the words
pymobiledevice3 and serve-web, so the stream code treats it as one). Serves /codec and /stream.bin (a keyframe
for every new reader, then a changed frame every 0.2 s) and records each start in --log (one line: pid).

    python fake_serve_web.py pymobiledevice3 serve-web --http-port N --log FILE [--slow-start S]
"""
import json
import os
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def main(argv):
    port = int(argv[argv.index("--http-port") + 1])
    log = argv[argv.index("--log") + 1]
    slow = float(argv[argv.index("--slow-start") + 1]) if "--slow-start" in argv else 0.0
    with open(log, "a") as f:
        f.write(f"{os.getpid()}\n")
    from test_live import DH, DW, aus, msg
    a = aus()
    time.sleep(slow)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE if hasattr(socket, "SO_EXCLUSIVEADDRUSE")
                   else socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(16)

    def serve(c):
        try:
            f = c.makefile("rb")
            line = f.readline()
            if not line:
                return
            path = line.split()[1]
            while f.readline() not in (b"\r\n", b""):
                pass
            if path == b"/codec":
                data = json.dumps({"codec": "hev1", "description": "",
                                   "display": {"width": DW, "height": DH, "rotation": 0}}).encode()
                c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(data) + data)
                return
            if path == b"/stream.bin":
                c.sendall(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                seq = [(2, a[0])] + [(1, a[1 + i % 2]) for i in range(100000)]
                for typ, payload in seq:
                    m = msg(typ, payload)
                    c.sendall(f"{len(m):x}\r\n".encode() + m + b"\r\n")
                    time.sleep(0.2)
            c.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        except OSError:
            pass
        finally:
            try:
                c.close()
            except OSError:
                pass

    while True:
        c, _ = srv.accept()
        threading.Thread(target=serve, args=(c,), daemon=True).start()


if __name__ == "__main__":
    main(sys.argv)
