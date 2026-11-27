#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Watch Blender's viewfinder stream on the Mac, in a web browser (no iPhone needed).

Connects to the add-on's video port and re-serves the JPEG frames as MJPEG:

    python3 tools/view_stream.py --host 127.0.0.1 --port 9102
    -> open http://localhost:8090

Blender renders only while someone watches, using the last stream request
(960x540 @ 30 fps by default). Allowed from this Mac (127.0.0.1) only.
"""

import argparse
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender_addon"))

from iphone_vcam.net import protocol as proto  # noqa: E402

PAGE = b"""<!doctype html><html><head><meta charset="utf-8"><title>iPhone VCam stream</title>
<style>body{margin:0;background:#111;color:#aaa;font:13px system-ui}img{display:block;max-width:100vw;
max-height:calc(100vh - 24px);margin:auto}p{margin:4px 8px}</style></head><body>
<img src="/stream"><p id="s">iPhone VCam: Blender viewfinder stream</p></body></html>"""


class FrameRelay:
    """Reads the Blender video stream in a thread and keeps the newest JPEG."""

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.cond = threading.Condition()
        self.jpeg = None
        self.frame_id = -1
        self.frames = 0
        self.skipped_h264 = 0
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stopped.set()
        with self.cond:
            self.cond.notify_all()

    def _run(self):
        while not self.stopped.is_set():
            try:
                with socket.create_connection((self.host, self.port), timeout=3) as sock:
                    sock.settimeout(0.5)
                    reader = proto.VideoFrameReader()
                    while not self.stopped.is_set():
                        try:
                            data = sock.recv(1 << 16)
                        except socket.timeout:
                            continue
                        if not data:
                            break
                        for header, payload in reader.feed(data):
                            if header.codec != proto.CODEC_JPEG:
                                self.skipped_h264 += 1  # this tool only shows JPEG frames
                                continue
                            with self.cond:
                                self.jpeg, self.frame_id = payload, header.frame_id
                                self.frames += 1
                                self.cond.notify_all()
            except (OSError, proto.ProtocolError):
                pass
            self.stopped.wait(1.0)  # Blender not started yet / restarted: retry

    def wait_next(self, last_id, timeout=2.0):
        with self.cond:
            self.cond.wait_for(lambda: self.frame_id != last_id or self.stopped.is_set(), timeout)
            return self.jpeg, self.frame_id


def make_handler(relay):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(PAGE)
            elif self.path == "/stream":
                self.send_response(200)
                self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                last = -1
                try:
                    while not relay.stopped.is_set():
                        jpeg, last_new = relay.wait_next(last)
                        if jpeg is None or last_new == last:
                            continue
                        last = last_new
                        self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                         + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
                except (BrokenPipeError, ConnectionResetError):
                    return
            else:
                self.send_error(404)

    return Handler


def serve(host, port, http_port):
    relay = FrameRelay(host, port)
    relay.start()
    server = ThreadingHTTPServer(("127.0.0.1", http_port), make_handler(relay))
    server.daemon_threads = True
    return relay, server


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1", help="Mac running Blender")
    ap.add_argument("--port", type=int, default=proto.DEFAULT_VIDEO_PORT, help="add-on video port")
    ap.add_argument("--http-port", type=int, default=8090, help="local web page port")
    args = ap.parse_args(argv)
    relay, server = serve(args.host, args.port, args.http_port)
    print(f"[view_stream] open http://localhost:{server.server_address[1]}  (Ctrl+C to quit)")
    try:
        t0, n0 = time.perf_counter(), 0
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        while True:
            time.sleep(2)
            t, n = time.perf_counter(), relay.frames
            print(f"[view_stream] {(n - n0) / (t - t0):.1f} fps")
            t0, n0 = t, n
    except KeyboardInterrupt:
        pass
    finally:
        relay.stop()
        server.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
