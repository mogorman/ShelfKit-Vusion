#!/usr/bin/env python3
"""Partial refreshes: when the server picks one, and that the tag ends up with the right picture.

    .venv\\Scripts\\python.exe ShelfKit-Server\\tests\\partial_test.py

No hardware. The hub is multihub_test's fake; behind it a model of the tag does what
jupiter/europa/src/img_rx.c does with the frames, checksums included. Exit code 0 = passed.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import multihub_test as mh                                              # noqa: E402
from multihub_test import EUROPA, check, deliver, wait_for              # noqa: E402
from shelfkit import app as app_mod, eco, hubhost, partial, serial_link              # noqa: E402
from shelfkit.store import Store                                        # noqa: E402

FW = " fw=1.3.0-93 avg=20uA life=900d{img} radio=0 pf=00"


class Tag:
    """The glass, and what img_rx.c makes of a transfer."""

    def __init__(self):
        self.bw = self.red = b"\xff" * partial.PLANE
        self.known = False          # glass_ok: false after a reset
        self.status = None
        self.kinds: list[str] = []
        self.preset = 0

    def take(self, frames):
        for f in map(bytes, frames):
            op = f[0]
            if op == hubhost.OP_BEGIN:
                self.part = int.from_bytes(f[2:4], "little") if len(f) in (4, 5) and f[1] == 1 else None
                self.preset = f[4] if len(f) == 5 and self.part is not None else 0
                self.planes, self.file = [b"", b""], b""
            elif op == hubhost.OP_CHUNK:
                self.planes[f[1]] += f[4:]
            elif op == hubhost.OP_ZCHUNK:
                self.file += f[4:]
            elif op == hubhost.OP_ZEND:
                self.planes[f[1]], self.file = eco.decode(self.file), b""
            elif op == hubhost.OP_END:
                self.end()

    def end(self):
        first, second = self.planes
        if self.part is None:
            self.bw, self.red, self.known, self.status = first, second, True, 1
            self.kinds.append("full")
        elif self.known and first == self.bw and self.part == partial.crc(self.red):
            self.bw, self.status = second, 1
            self.kinds.append("partial")
        else:
            self.status = 5
            self.kinds.append("refused")


def picture(path: Path, text: str, red: int = 20, box: int = 0) -> Path:
    image = Image.new("RGB", (152, 296), "white")
    draw = ImageDraw.Draw(image)
    draw.fontmode = "1"
    draw.rectangle((0, 0, 151, red), fill="red")
    draw.text((10, 60), text, fill="black")
    if box:
        draw.rectangle((0, 100, 151, 100 + box), fill="black")
    image.save(path)
    return path


def main() -> int:
    check("the checksum is libmf's crc_ccitt()", partial.crc(b"123456789") == 0x6F91,
          hex(partial.crc(b"123456789")))
    check("changed pixels are counted", partial.changed(b"\xff\x00", b"\xfe\x01") == 2)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as name, \
            mock.patch.object(hubhost, "BEGIN_SETTLE_S", 0.02), \
            mock.patch.object(hubhost, "PUSH_SETTLE_S", 0.0), \
            mock.patch.object(hubhost, "decode_settle", lambda _z: 0.01), \
            mock.patch.object(app_mod, "REPO_ROOT", Path(name)), \
            mock.patch.object(serial_link, "_make_serial", mh.make_port), \
            mock.patch.object(serial_link, "port_id", lambda p: (p or "").casefold()), \
            mock.patch.object(serial_link, "usb_board", lambda p: None), \
            mock.patch.object(app_mod, "available_ports", lambda: []):
        run(Path(name))
    print(f"\n{len(mh.FAILED)} failed" if mh.FAILED else "\nall passed")
    return 1 if mh.FAILED else 0


def run(tmp: Path) -> None:
    store = Store(tmp / "p.db")
    app, hub, _juno = mh.two_hubs(store)
    tag = Tag()
    real = app._send_plain, app._send_batch

    def one(key, addr, payload, *a, **k):
        ok = real[0](key, addr, payload, *a, **k)
        if ok and addr == EUROPA and payload[0] in (1, 2, 3, 11, 12):
            tag.take([payload])
        return ok

    def many(key, addr, frames, *a, **k):
        ok = real[1](key, addr, frames, *a, **k)
        if ok and addr == EUROPA:
            tag.take(frames)
        return ok

    app._send_plain, app._send_batch = one, many
    app.tagkeys.concerns = lambda *_a: False        # locks have their own tests

    def poll(img="", pf=0):
        hub.poll(EUROPA, 0x11, FW.format(img=img).replace("pf=00", f"pf={pf:02x}"))

    def push(what: str, path: Path, want: str) -> None:
        app.enqueue("image", EUROPA, what, path=str(path), fit="stretch", dither="threshold")
        n = len(tag.kinds)
        done = deliver(app, hub, EUROPA, 0x11, timeout=12)
        got = tag.kinds[n:]
        frames = app._stage(str(path), "stretch", "threshold")[0]
        right = want == "refused" or (tag.bw, tag.red) == (frames.bw, frames.red)
        check(f"{what}: {want}", done and got == [want] and right, (done, got, right))

    poll()
    wait_for(lambda: app._fw_tuple(EUROPA) == (1, 2, 0, 93) and app._board_of(EUROPA) == 0x11)

    print("which refresh")
    p = [picture(tmp / f"n{i}.png", f"value {i}") for i in range(14)]
    push("the first picture", p[0], "full")
    push("a new number", p[1], "partial")
    push("the same picture again", p[1], "full")
    push("other red", picture(tmp / "red.png", "value 1", red=40), "full")
    push("back to the first red", p[0], "full")
    push("a mostly new picture", picture(tmp / "box.png", "value 1", box=150), "full")
    push("back", p[0], "full")
    for i in range(1, 11):
        push(f"{i} in a row", p[i], "partial")
    push("the eleventh", p[11], "full")
    app.partial.glass[EUROPA]["full_at"] -= 25 * 3600
    push("a day later", p[12], "full")
    app.prefs["partial_refresh"] = False
    push("switched off in Settings", p[13], "full")
    app.prefs["partial_refresh"] = True
    app.tag_fw[EUROPA].update(version="1.2.0", build=92)
    push("older firmware", p[1], "full")
    app.tag_fw[EUROPA]["build"] = 93
    app.tag_meta[EUROPA]["board"] = 0x14
    check("a Callisto never", app.partial._partial(EUROPA, partial.Frames(tag.bw, tag.red), "a", time.time()) is None)
    app.tag_meta[EUROPA]["board"] = 0x11

    print("two pictures waiting: the second is drawn over the first")
    for i in (2, 3):
        app.enqueue("image", EUROPA, f"value {i}", path=str(p[i]), fit="stretch", dither="threshold")
    n = len(tag.kinds)
    deliver(app, hub, EUROPA, 0x11)
    check("both partial, the last one shows", tag.kinds[n:] == ["partial", "partial"]
          and tag.bw == app._stage(str(p[3]), "stretch", "threshold")[0].bw, tag.kinds[n:])

    print("the tag shows something else than the server thinks")
    tag.bw = b"\x55" * partial.PLANE                # the code of a lock, another server ...
    push("over an unknown picture", p[4], "refused")
    check("the glass was left alone", tag.bw == b"\x55" * partial.PLANE)
    poll(" img=5/0")
    check("the whole picture is queued", wait_for(lambda: mh.jobs(app, EUROPA, "pending")))
    n = len(tag.kinds)
    deliver(app, hub, EUROPA, 0x11)
    check("and shown", tag.kinds[n:] == ["full"]
          and tag.bw == app._stage(str(p[4]), "stretch", "threshold")[0].bw, tag.kinds[n:])
    poll(" img=1/146")
    time.sleep(0.3)
    check("a good report queues nothing", not mh.jobs(app, EUROPA, "pending"))
    push("quick again after that", p[5], "partial")

    print("named partial waveforms")
    app.prefs["partial_fast"] = True
    push("fast is refused without the poll flag", p[1], "partial")
    check("... and stays on the clean waveform", tag.preset == 0, tag.preset)
    poll(" img=1/20", pf=8)
    check("the tag reports named partial waveforms", wait_for(
        lambda: app.tag_meta.get(EUROPA, {}).get("partial_preset") is True))
    push("fast with the capability flag", p[2], "partial")
    check("... sends the fast preset", tag.preset == 1, tag.preset)
    app.prefs["partial_fast"] = False
    push("fast switched off", p[0], "partial")
    check("... goes back to the clean preset", tag.preset == 0, tag.preset)

    print("a restarted tag")
    tag.known = False
    poll()                                          # no img=: nothing drawn since it started
    wait_for(lambda: EUROPA not in app.partial.glass)
    push("after a restart of the tag", p[6], "full")

    print("a picture that never changes")
    push("a new picture", p[7], "partial")
    now, name = time.time(), app.tag_push[EUROPA][0]
    day, good = 24 * 3600, {"load": {"temp_c": 21}}
    app.tag_meta[EUROPA].update(good)
    app.tags[0x0777], app.tag_push[0x0777] = 1, ("x.png", now - 90 * day, "gone")    # silent for ever
    step = lambda days, **k: app.redraw.step(now + days * day)  # noqa: E731
    presence = mock.patch.object(app, "presence", lambda a, _now=None: "online" if a == EUROPA else "silent")
    with presence, mock.patch.object(app, "_vdd_of", lambda a, _n: {"volts": app.volts}):
        app.volts = 3.0
        check("not within a week", step(6.9) is None)
        app.prefs["redraw_days"] = 0
        check("never, when that is the setting", step(30) is None)
        app.prefs["redraw_days"] = 7
        app.volts = 2.4
        check("not on a weak cell", step(8) is None)
        app.volts = 3.0
        app.tag_meta[EUROPA]["load"] = {"temp_c": 9}
        check("a cool tag waits", step(8) is None and app.redraw.last == 0)
        app.tag_meta[EUROPA]["load"] = {"temp_c": -3}
        check("a freezing one keeps waiting", step(20) is None)
        app.tag_meta[EUROPA]["load"] = {"temp_c": 9}
        with mock.patch.object(app, "airtime", lambda _k: {"percent": 80}):
            check("not when the hub is short of air time", step(11) is None)
        check("but not for ever", step(11) == EUROPA)
        check("one waits at a time", step(12) is None and len(mh.jobs(app, EUROPA, "pending")) == 1)
        app.enqueue("image", EUROPA, "newer", path=str(p[8]), fit="stretch", dither="threshold")
        check("a newer picture takes its place", [j["label"] for j in mh.jobs(app, EUROPA, "pending")] == ["newer"])
        n = len(tag.kinds)
        deliver(app, hub, EUROPA, 0x11)
        check("and is a full refresh", tag.kinds[n:] == ["full"], tag.kinds[n:])
        now, name = time.time(), app.tag_push[EUROPA][0]
        app.redraw.last, app.redraw.tried = 0.0, {}         # the clock here went back
        check("a week after that one", step(5) is None and step(11) == EUROPA)
        n, before = len(tag.kinds), (tag.bw, tag.red)
        deliver(app, hub, EUROPA, 0x11)
        check("the same pixels, in full, under the same name", tag.kinds[n:] == ["full"] and (tag.bw, tag.red) == before
              and app.tag_push[EUROPA][0] == name, (tag.kinds[n:], app.tag_push[EUROPA]))
        check("and then it is done", step(1) is None)
    app.tag_push.pop(0x0777)

    print("the picture goes with a new id")
    app._rename_tag(EUROPA, 0x0222)
    check("what it shows is kept", 0x0222 in app.partial.glass and EUROPA not in app.partial.glass)
    mh.close(app)
    store.close()


if __name__ == "__main__":
    sys.exit(main())
