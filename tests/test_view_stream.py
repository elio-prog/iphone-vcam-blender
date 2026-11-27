# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/view_stream.py: the add-on's video stream re-served as MJPEG over HTTP."""

import threading
import time
import urllib.request

import numpy as np

import view_stream
from iphone_vcam.net.video_tx import VideoServer


def test_mjpeg_page_and_stream():
    video = VideoServer(host="127.0.0.1", port=0, encoder=lambda img, q: b"\xff\xd8JPEG\xff\xd9")
    video.start()
    relay, http = view_stream.serve("127.0.0.1", video.port, 0)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        end = time.perf_counter() + 3
        while not video.has_viewers and time.perf_counter() < end:
            time.sleep(0.01)
        assert video.has_viewers
        base = f"http://127.0.0.1:{http.server_address[1]}"
        assert b"/stream" in urllib.request.urlopen(base + "/", timeout=2).read()
        stop = threading.Event()

        def pump():
            img = np.zeros((4, 4, 4), np.uint8)
            while not stop.is_set():
                video.submit(img, 1, 0)
                time.sleep(0.02)

        threading.Thread(target=pump, daemon=True).start()
        resp = urllib.request.urlopen(base + "/stream", timeout=3)
        assert "multipart/x-mixed-replace" in resp.headers["Content-Type"]
        chunk = resp.read1(200) + resp.read1(200)
        assert b"--frame" in chunk and b"Content-Type: image/jpeg" in chunk and b"\xff\xd8JPEG" in chunk
        stop.set()
        resp.close()
    finally:
        relay.stop()
        http.shutdown()
        video.stop()
