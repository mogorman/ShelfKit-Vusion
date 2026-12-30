"""Partial refreshes: a Europa changes its black/white pixels in 2 s instead of 15.

The tag draws from the picture on its glass to the new one, so the server has to know what the
glass shows. It remembers that per tag, in memory: after a restart, or whenever it is not sure,
the first picture simply goes out as a full refresh. A wrong idea does no harm either. The tag
compares checksums, draws nothing when they differ and says so (img=5), and reported() sends
the whole picture. The message is SM_IMG_PARTIAL in shelfmsg.h; the measurements behind the
waveform and the limits here are in Documentation/partial-refresh.md.
"""

from __future__ import annotations

import threading
import time

from . import hubhost

BOARD = 0x11                    # Europa: the only panel with a waveform for it
MIN_FW = (1, 2, 0, 93)          # released as 1.3.0-93; the test build on AC09 was 1.2.0-93
MIN_FW_PRESET = (1, 3, 0, 98)   # first build with named partial waveforms (or SM_PF_PARTIAL_PRESET)
PLANE = 152 * 296 // 8
MAX_IN_A_ROW = 10               # then a full one: each leaves a little ghosting
MAX_AGE_S = 24 * 3600           # the panel's datasheet wants a full refresh a day
MAX_CHANGED = 0.30              # a mostly new picture looks better from a full refresh

SM_IMG_PARTIAL = 1              # shelfmsg.h
SM_IMG_PARTIAL_WAVE_CLEAN = 0
SM_IMG_PARTIAL_WAVE_FAST = 1


class Frames(list):
    """One picture's DATA frames, with the planes they were made from."""

    def __init__(self, bw, red, compress=True):
        self.bw, self.red = bytes(bw), bytes(red)
        super().__init__(hubhost.image_messages(self.bw, self.red, compress=compress))


def _make_crc_table() -> tuple[int, ...]:
    out = []
    for byte in range(256):
        v = byte
        for _ in range(8):
            v = (v >> 1) ^ (0x8408 if v & 1 else 0)
        out.append(v)
    return tuple(out)


_CRC_TABLE = _make_crc_table()


def crc(data: bytes) -> int:
    """CRC-CCITT, LSB first, from FFFF: libmf's crc_ccitt()."""
    value = 0xFFFF
    table = _CRC_TABLE
    for byte in data:
        value = (value >> 8) ^ table[(value ^ byte) & 0xFF]
    return value


def changed(old: bytes, new: bytes) -> int:
    """How many pixels differ."""
    return (int.from_bytes(old, "big") ^ int.from_bytes(new, "big")).bit_count()


class PartialRefresh:
    def __init__(self, app):
        self.app = app
        self.glass: dict[int, dict] = {}    # addr -> bw, red, count, full_at, partial, at
        self.going: dict[int, dict] = {}    # what is being sent; on the glass once done()

    def plan(self, addr: int, frames, key: str) -> list:
        """The frames to send now for this picture: a partial refresh when that will do."""
        self.going.pop(addr, None)
        now = time.time()
        if not isinstance(frames, Frames):
            return list(frames)
        part = self._partial(addr, frames, key, now)
        old = self.glass.get(addr)
        self.going[addr] = {"bw": frames.bw, "red": frames.red, "partial": part is not None,
                            "count": old["count"] + 1 if part else 0,
                            "full_at": old["full_at"] if part else now}
        return list(frames) if part is None else part

    def _partial(self, addr: int, frames: Frames, key: str, now: float) -> list | None:
        app, old = self.app, self.glass.get(addr)
        if (old is None or not app.prefs.get("partial_refresh", True)
                or len(frames.bw) != PLANE or app._board_of(addr) != BOARD
                or (app._fw_tuple(addr) or ()) < MIN_FW
                or old["count"] >= MAX_IN_A_ROW or not 0 <= now - old["full_at"] < MAX_AGE_S
                or old["red"] != frames.red):
            return None
        pixels = changed(old["bw"], frames.bw)
        # the same picture again: somebody wants it redrawn, and only a full one does that
        if not 0 < pixels <= MAX_CHANGED * PLANE * 8:
            return None
        part = list(hubhost.image_messages(old["bw"], frames.bw))
        if sum(map(len, part)) > max(app.HEAVY_BYTES, sum(map(len, frames))):
            return None                     # the air time would cost more than the panel saves
        preset = (SM_IMG_PARTIAL_WAVE_FAST if app.prefs.get("partial_fast", False)
                  and self._can_preset(addr) else SM_IMG_PARTIAL_WAVE_CLEAN)
        part[0] += bytes([SM_IMG_PARTIAL]) + crc(old["red"]).to_bytes(2, "little")
        if preset != SM_IMG_PARTIAL_WAVE_CLEAN:
            part[0] += bytes([preset])
        app.note(key, f"# {addr:04X}: partial refresh {old['count'] + 1}/{MAX_IN_A_ROW}, "
                      f"{100 * pixels / (PLANE * 8):.1f} % of the pixels change"
                      + (" (fast waveform)" if preset else ""))
        return part

    def _can_preset(self, addr: int) -> bool:
        meta = self.app.tag_meta.get(addr) or {}
        return bool(meta.get("partial_preset")) or (self.app._fw_tuple(addr) or ()) >= MIN_FW_PRESET

    def done(self, addr: int) -> None:
        """The tag has the whole picture and is drawing it."""
        shown = self.going.pop(addr, None)
        if shown is None:
            self.glass.pop(addr, None)
        else:
            self.glass[addr] = dict(shown, at=time.time())

    def forget(self, addr: int) -> None:
        """Somebody else drew on it, or it restarted: the next picture is a full refresh."""
        self.glass.pop(addr, None)

    def renamed(self, old: int, new: int) -> None:
        if old in self.glass:
            self.glass[new] = self.glass.pop(old)

    def reported(self, addr: int, result: int | None) -> None:
        """The tag's full report: how its last refresh went, None = none since it started.
        Called under the App's lock."""
        shown = self.glass.get(addr)
        if shown is None or result == 1:
            return
        self.forget(addr)
        if result is None or not shown["partial"]:
            return
        if any(j["addr"] == addr and j["state"] in ("pending", "running")
               and j["kind"] in ("image", "service") for j in self.app.queue):
            return                          # a newer picture is on its way, and goes out whole
        threading.Thread(target=self._again, args=(addr, shown), daemon=True,
                         name=f"whole-{addr:04X}").start()

    def _again(self, addr: int, shown: dict) -> None:
        app = self.app
        app.note(app.hub_key_for(addr), f"# {addr:04X} did not do the partial refresh: sending the whole picture")
        app.send_last_again(addr)
