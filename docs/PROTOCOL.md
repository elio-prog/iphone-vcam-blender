# iPhone VCam — Protocol v0

Source of truth for the wire format between the iPhone app and the Blender add-on.
Any change here must update, **in the same commit**: this file, the golden vectors
(`tests/golden/*.json`), the Python side (`blender_addon/iphone_vcam/net/protocol.py`)
and the Swift side, and bump `v`.

| Channel | Transport | Default port | Direction | Format |
|---|---|---|---|---|
| Control | TCP | 9100 | both | JSON, one object per line (`\n`) |
| Pose | UDP | 9101 | iPhone → Mac | one JSON datagram per pose (v1: 48-byte binary) |
| Video | TCP | 9102 | Mac → iPhone | 28-byte header + payload |

The Mac (Blender) is the server for both TCP channels; the iPhone connects to it.
Ports are configurable. v0 discovery: the Blender panel shows the Mac's local IP,
typed manually in the app.

Everything is little-endian. Text is UTF-8.

## 1. Control — TCP, JSON lines

- One JSON object per line, terminated by `\n`. Empty lines are ignored.
- Every object has a string field `t` (message type).
- Receivers **must not** depend on key order, whitespace or number formatting.
- Receivers **must ignore unknown fields** (forward compatibility).
- A message with an unknown `t`, a missing required field or a wrong type is
  rejected (logged and dropped); the connection stays open.
- Maximum line length: 65 536 bytes. A longer line closes the connection.
- Numbers: JSON numbers, finite. `true`/`false` are **not** numbers.

### 1.1 iPhone → Blender

| `t` | Required fields | Optional fields |
|---|---|---|
| `hello` | `v` int (protocol version), `sid` string (session UUID, new at each app launch) | `device` string, `ui` string (`landscapeRight` in v0) |
| `clock_ping` | `t0` number (phone clock, seconds) | |
| `cmd` | `cmd` string, see below | |
| `bye` | | |

Commands (`t = "cmd"`):

| `cmd` | Fields |
|---|---|
| `recenter` | — |
| `record` | `on` bool (required) |
| `set` | at least one of `lens_mm` (> 0), `scale` (> 0), `smooth` (0–1) |
| `transport` | `action` in `play` \| `pause` \| `scrub`; `frame` int required when `scrub` |
| `select_camera` | `name` string |
| `stream` | `w` int > 0, `h` int > 0, `fps` number > 0; optional `quality` int 1–100, `codec` `"jpeg"` (default) or `"h264"` |

```jsonc
{"t":"hello","v":0,"sid":"6f1c…","device":"iPhone 15 Pro","ui":"landscapeRight"}
{"t":"clock_ping","t0":123.456789}
{"t":"cmd","cmd":"recenter"}
{"t":"cmd","cmd":"record","on":true}
{"t":"cmd","cmd":"set","lens_mm":24,"scale":1.0,"smooth":0.15}
{"t":"cmd","cmd":"transport","action":"scrub","frame":120}
{"t":"cmd","cmd":"select_camera","name":"Camera.001"}
{"t":"cmd","cmd":"stream","w":960,"h":540,"fps":30,"quality":70,"codec":"h264"}
{"t":"bye"}
```

### 1.2 Blender → iPhone

| `t` | Required fields | Optional fields |
|---|---|---|
| `welcome` | `v` int, `cameras` string[], `active` string or null, `fps` number (scene fps), `pose_port` int, `video_port` int | `pose_formats` string[] (`"json"`, `"binary"`: what the pose port accepts) |
| `clock_pong` | `t0` number (echoed), `t1` number (host clock, seconds) | |
| `state` | `frame` int | `recording` bool, `lens_mm` number, `scale` number, `smooth` number, `take` string or null, `playing` bool, `camera` string, `tracking` string, `frame_start` int, `frame_end` int, `cameras` string[], `codec` `"jpeg"` or `"h264"` (what Blender actually sends to this phone) |
| `error` | `msg` string | |

```jsonc
{"t":"welcome","v":0,"cameras":["Camera","Camera.001"],"active":"Camera","fps":24,"pose_port":9101,"video_port":9102}
{"t":"clock_pong","t0":123.456789,"t1":98765.4321}
{"t":"state","frame":121,"recording":true,"lens_mm":24,"scale":1.0,"smooth":0.15,"take":"Take_003","playing":true,
 "frame_start":1,"frame_end":250,"cameras":["Camera","Camera.001"]}
{"t":"error","msg":"..."}
```

### 1.3 Session rules

1. The iPhone opens the TCP connection and sends `hello` first. Blender answers
   `welcome`. If `v` differs, Blender sends `error` and closes.
2. `state` is sent on every change and at least 5× per second. Control is
   bidirectional: a lens changed in Blender updates the phone HUD.
3. If the TCP connection drops, Blender stops recording cleanly (bakes what was
   captured), freezes the camera and waits for a reconnection.
4. Only one phone at a time in v0. A new connection replaces the previous client.
5. **Liveness** (Wi-Fi can vanish without any TCP reset):
   - Blender sends `state` at least 5×/s; the phone considers the link lost after
     **1.5 s** without any byte from Blender, closes and reconnects every second.
   - The phone sends `clock_ping` at least every **1 s** (heartbeat, and keeps the
     clock sync fresh); Blender treats the phone as disconnected after **3 s** of silence.
   - On reconnection the phone reuses its `sid` (same ARKit session): Blender keeps
     the recenter anchor. A new `sid` means a new ARKit world.

### 1.4 Versioning

Adding an **optional** field is backward compatible (receivers ignore unknown fields)
and keeps `v`. Only a breaking change (new required field, changed meaning or
format) increments `v`. History of compatible additions in v0:

- 2026-11-26: `state.frame_start`, `state.frame_end`, `state.cameras` (timeline
  scrubber and camera picker on the phone).
- 2026-11-26: `stream.codec`, `state.codec` and the codec-2 payload format
  (section 3.2). An older phone sends no `codec` and keeps getting JPEG.
- 2026-11-26: Bonjour / QR discovery (section 4b), no message change.
- 2026-11-26: `welcome.pose_formats`; binary poses (section 2.2) accepted on the UDP port.

## 2. Pose — UDP

One datagram per ARKit frame (~60 Hz), no retransmission.

### 2.1 v0: JSON

```json
{"t":"pose","sid":"6f1c…","seq":4512,"ts":98765.4402,"p":[0.12,1.43,-0.30],"q":[0.0,0.38,0.0,0.92],"trk":"normal"}
```

| Field | Type | Meaning |
|---|---|---|
| `t` | `"pose"` | |
| `sid` | string | session id, same as in `hello` |
| `seq` | int ≥ 0 | increments by 1 per pose sent |
| `ts` | number | capture time (`ARFrame.timestamp`) converted to the **host** clock with the sync offset; `0` while not synced |
| `p` | number[3] | position in metres |
| `q` | number[4] | rotation quaternion, order **x, y, z, w** (`mathutils.Quaternion` wants `w, x, y, z`!) |
| `trk` | string | `normal` \| `limited` \| `notAvailable` |

- Frame: **raw ARKit (right-handed, Y-up world)**, camera → world. Conversion to
  Blender happens only in `core/transform.py` (see `docs/COORDINATES.md`).
- `q` need not be exactly unit length; receivers normalise. A zero quaternion is invalid.
- If `trk` ≠ `normal`, Blender freezes the camera and the HUD shows it.
- **Newest wins**: a pose whose `seq` ≤ last applied `seq` for the same `sid` is
  dropped. A new `sid` resets the counter (app restarted).
- Only datagrams coming from the IP of the connected TCP client are accepted.
- Maximum datagram size: 1 024 bytes.

### 2.2 Binary (48 bytes) — used over Wi-Fi since add-on / app 1.3.0

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 2 | bytes | magic `"VC"` |
| 2 | 1 | u8 | version (`1`) |
| 3 | 1 | u8 | type (`1` = pose) |
| 4 | 4 | u32 | seq |
| 8 | 8 | f64 | ts |
| 16 | 12 | f32×3 | px, py, pz |
| 28 | 16 | f32×4 | qx, qy, qz, qw |
| 44 | 1 | u8 | trk (0 normal, 1 limited, 2 notAvailable) |
| 45 | 3 | — | padding (zero) |

The binary pose carries no `sid`: the session is identified by the source address
of the TCP client that sent `hello` (a restarted app sends a new `hello`, which
resets the seq gate). JSON and binary share the same seq gate.

- Negotiation: Blender lists what its UDP port accepts in `welcome.pose_formats`
  (`["json","binary"]`). The phone sends binary only if `"binary"` is listed;
  otherwise (older add-on) JSON. An older phone keeps sending JSON, still accepted.
- Over USB the poses stay JSON lines on the TCP stream (section 3b): the cable has
  bandwidth to spare and the bridge turns each line into one UDP datagram.
- The version byte (`1`) is the binary pose format's own version, not the protocol `v`.

## 3. Video — TCP, framed

Each frame = fixed 28-byte header + `len` bytes of payload.

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 2 | bytes | magic `"VF"` |
| 2 | 1 | u8 | version (`0`) |
| 3 | 1 | u8 | codec (`1` = JPEG, `2` = H.264, section 3.2) |
| 4 | 4 | u32 | frame_id (increments per frame sent) |
| 8 | 4 | u32 | pose_seq (seq of the pose used to render this frame) |
| 12 | 8 | u64 | render_time_ns (host clock, ns) |
| 20 | 2 | u16 | w |
| 22 | 2 | u16 | h |
| 24 | 4 | u32 | len (payload bytes, ≤ 16 MiB) |

- Bad magic, unknown version or `len` > 16 MiB → the receiver closes the connection.
- `pose_seq` lets the phone measure motion-to-photon latency:
  `now − capture_time(pose_seq)`.
- JPEG: the sender never queues: while a frame is being sent, the next one
  overwrites the single pending slot. The phone decodes off the main thread and
  displays only the newest frame. (H.264: see 3.2.)
- Blender renders only while at least one viewer is connected, at the fps of the
  last `stream` request (default 960×540 @ 30 fps, quality 70; limits 1920×1080,
  60 fps, quality 10–95). The phone sends `stream` after every `welcome`, then
  opens the video port; it reconnects to it every second if it drops.
- Allowed viewers: the IP of the phone that sent `hello` (authorised before the
  `welcome` is sent) and 127.0.0.1 (`tools/view_stream.py`). Several viewers may
  watch at once; each skips frames independently if it is slow.
- The codec is chosen per viewer IP by the `stream` request of that phone
  (`codec`, default JPEG). Blender falls back to JPEG when it cannot encode H.264
  (no PyAV, e.g. Blender < 5.1); `state.codec` tells the phone. A phone must
  accept both codecs whatever it asked for: the codec of each frame is in its header.

### 3.2 H.264 payload (codec 2)

- Payload = one or more **access units** (one coded picture each), each prefixed by
  its length as **u32 little-endian**, then the Annex B bytes (start codes
  `00 00 01` / `00 00 00 01`). `w`/`h` in the header are the coded size (even).
- Encoder (add-on side, through PyAV), first one that opens: macOS `h264_videotoolbox`, then `libx264`;
  Windows `h264_nvenc`, `h264_amf`, `h264_qsv`, then `libx264` (all low latency, no B-frames). High profile,
  **no B-frames**, BT.709 limited range tagged in the stream, a keyframe (IDR with
  SPS + PPS in front) every second, and on demand: new viewer, codec switch,
  size/fps/quality change, resync.
- Bitrate: `w × h × fps × (0.1 + 0.2 × quality / 100)` bit/s (960×540 @ 30, q70:
  3.7 Mbit/s at most; a still scene costs almost nothing).
- **Every access unit must be decoded, in order**: the following pictures are
  coded against it. Several units in one payload happen (the encoder's latency
  trick resubmits the previous picture, which comes out in front of the next one);
  display only the last one.
- Newest-wins adapted to H.264: a viewer's pending message may carry up to **3**
  pictures; beyond that the sender drops everything pending, waits for a keyframe
  and asks the encoder for one. A keyframe replaces whatever is pending.
- The phone skips pictures until its first keyframe (joined mid-stream, or after a
  decode error), then shows them all. At worst the image freezes ≤ 1 s.

## 3b. USB transport (v1)

Same messages, different plumbing. Over the cable the Mac connects to the phone
through usbmuxd (macOS unix socket `/var/run/usbmuxd`; Windows Apple Mobile Device Service on TCP `127.0.0.1:27015`; plist protocol: `ListDevices`,
`Connect` with the port in network byte order). The app listens **on loopback
only** (where usbmuxd delivers), so these ports are unreachable from the Wi-Fi:

| Phone port | Content | Mac side (add-on USB bridge) |
|---|---|---|
| 9200 | control JSON lines, exactly as on TCP 9100 | relayed both ways to the local control server |
| 9201 | poses: one v0 pose JSON per line (`\n`) | each line sent as one UDP datagram to the local pose port |
| 9202 | video frames, same framing as TCP 9102 | relayed from the local video server |

- The bridge opens 9200, then 9201 and 9202, and appears to Blender as 127.0.0.1.
- When the Mac connects on 9200, the app switches to USB and drops its Wi-Fi
  connection (no ping-pong between the two); if the cable goes, it falls back to
  Wi-Fi when an address is configured.
- On the TCP pose stream the phone keeps newest-wins: if more than 2 poses are
  waiting to be written, the next one is skipped.
- Over USB Blender sets the preview anti-stutter delay to 0.

## 4. Clock sync

NTP-style ping-pong on the control channel:

1. Phone sends `clock_ping` with `t0` (phone clock).
2. Host answers `clock_pong` with the same `t0` and `t1` (host clock).
3. Phone notes `t2` (phone clock) on reception.

`rtt = t2 − t0`, `offset = t1 − (t0 + t2) / 2`, `host_time = phone_time + offset`.

Keep the sample with the **smallest RTT** among the last 20 pings. Re-sync every 30 s.

## 4b. Discovery (v1)

The phone finds Blender without typing an IP, in this order: USB cable (section 3b),
Bonjour, QR code, manual address. (Compatible addition, `v` unchanged.)

- **Bonjour**: while started, the add-on registers `_iphvcam._tcp` (macOS `dns-sd -R`; Windows 10 1809+ `DnsServiceRegister`, else Bonjour's `dns-sd.exe`,
  name `Blender – <computer name>`) on the control port with TXT `v=<protocol version>`,
  `ip=<Mac LAN IPv4>`, `port=<control port>`. The phone browses (`NWBrowser`, Info.plist
  `NSBonjourServices`), ignores entries without `ip`/`port`, with `ip=127.0.0.1` or
  another `v`, and connects to `ip:port` directly (pose/video ports come in `welcome`).
- **Auto-connect** (phone): when not connected and not on USB, it connects to the
  Blender it used last (same Bonjour name, or same IP), or to the only one found.
  If that Blender's IP changes (DHCP), the same name is followed. "Se déconnecter"
  turns auto-connect off until the next manual connection.
- **QR code**: the panel shows `iphvcam://<ip>:<control port>` as a QR code (port
  optional, default 9100). Scanned with the Camera app it opens VCam (URL scheme
  `iphvcam`), which connects to that address.

## 5. Golden vectors

`tests/golden/*.json` hold decoded/encoded examples, valid and invalid, shared by
the Python and Swift test suites:

| File | Content |
|---|---|
| `control.json` | control lines → expected object; invalid lines |
| `pose_json.json` | pose datagrams → expected pose; invalid datagrams |
| `pose_binary.json` | 48-byte poses as hex → expected pose; invalid ones |
| `video_header.json` | 28-byte headers as hex → expected fields; invalid ones |
| `qr.json` | QR codes made by the add-on's encoder; Swift decodes them with Apple's `CIDetector` |
| `video_h264.json` | 5 H.264 payloads from the Mac's encoder, and pixel colours expected after decoding them all (regenerate: `tests/golden/make_h264_golden.py`) |
| `clock_sync.json` | ping/pong samples → expected offset and RTT |

Floats in binary vectors are chosen to be exact in f32.
