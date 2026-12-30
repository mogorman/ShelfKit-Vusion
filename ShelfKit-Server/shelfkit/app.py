"""Everything shelfkit-server does, with no UI attached.

`App` owns the panes (one per serial port: any number of hubs, and a tag's debug port),
their logs, the tags that announced themselves and the image push. A tag belongs to the hub
that last heard it, and everything sent to it goes out there: see hub_key_for(). The web layer turns its methods into HTTP calls; nothing in here
knows that a browser exists.

Cursors: each pane keeps a monotonically increasing `seq` per logged line, so a
client can ask for "everything after N" instead of re-reading the whole log. A
`Clear` bumps the pane's `epoch`, which tells the client to wipe what it shows.
"""

from __future__ import annotations

import base64
import functools
import itertools
import json
import os
import re
import sys
import threading
import time
from collections import OrderedDict, deque
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import displays as displays_mod, hub_types, hubhost, prefs as prefs_mod, serial_link, server_status, updates as updates_mod
from . import ws_bridge
from .firmware import board_name as firmware_board_name
from .flasher import Flasher, axsdb_problem, resolve_axsdb, same_port
from .gpio_config import GpioConfig
from .hub_display import PANELS as HUB_PANELS, HubDisplay
from .channels import Channels
from .own_tags import OwnTags
from .partial import Frames, PartialRefresh
from .redraw import SOURCE as REDRAW
from .redraw import Redraw
from .tagkeys import TagKeys, resend_picture, restore_picture
from .serial_link import DEFAULT_BAUD, PortSpec, SerialWorker, available_ports

MAX_LOG_LINES = 5000
RESET_PULSE_S = 0.1  # how long the momentary Reset button holds RTS asserted

# Image push defaults. The editor's fit mode and dither come from
# shelfkit.preview (one pipeline for the preview and the bytes that are sent).
# The tag's identity opcode, from common/shelflink/inc/shelfmsg.h
SM_OP_SET_ID = 7
# Erases the tag's flash and resets it into a fresh random identity
SM_OP_WIPE = 8
SM_OP_SET_POLL = 13     # shelfmsg.h: [1..2] idle check-in interval in seconds, little endian
SM_OP_SET_RAIL = 15     # shelfmsg.h: [1] 0 = NFC tap, 1 = battery saver (no tap wake)
# The first Axsem tag firmware that knows SM_OP_SET_RAIL. An older one ACKs the frame (the link
# layer answers before the application looks) and ignores it, so the server would record a
# mode the tag never took: older or unknown firmware is refused instead.
RAIL_MIN_FW = (1, 1, 0, 62)
GANYMEDE_TAP_FW = (1, 3, 0, 95)     # the first Ganymede firmware that wakes for a phone, or not
# 128-byte chunks, windowed sends, SM_OP_SET_RADIO and multicast updates (Axsem 1.1.0-63)
BIG_MIN_FW = (1, 1, 0, 63)
SM_OP_SET_RADIO = 16
# The band (EU 868 / US 915 MHz) as a setting of the tag and the hub
BAND_MIN_FW = (1, 2, 0, 85)
SM_OP_MC_JOIN, SM_OP_MC_DONE, SM_OP_MC_STATUS, SM_OP_MC_MISS = 17, 18, 19, 20


def SM_MC_ADDR(group: int) -> int:
    return 0xFF00 | (group & 0xFF)
# What the tag inspector offers. A tag that was never told anything runs on its firmware
# default, SHELF_POLL_IDLE_S in the tag's shelf_config.h.
POLL_INTERVALS_S = (60, 300, 1800, 7200)
POLL_DEFAULT_S = 300
# What a hub banner can advertise ("*** ShelfKit hub ... dump=1 batch=1 ..."):
#   dump    forwards tag DATA payloads (flash read-back)
#   batch   B lines: several DATA frames per command
#   show    D lines: an image on the hub's own panel
#   unarm   U<addr>: take a pre-arm back
#   wait    W<addr><hh>: a one-shot "wait hh*10 s" in one tag's next poll reply
#   bgshow  the hub keeps answering polls while its own panel refreshes
HUB_FLAGS = ("dump", "batch", "show", "unarm", "wait", "bgshow", "win", "mc", "own")
RE_HUB_RADIO = re.compile(r"\bradio=(\d+)")
RE_HUB_RADIO_NAME = re.compile(r"\b(?:radio|chip)=([A-Za-z]\w*)")   # cc2531, cc2510, CC2500
RE_HUB_CHANNEL = re.compile(r"\bch=(\d+)")
RE_HUB_BAND = re.compile(r"\bband=(\w+)")      # from 1.2.0-85; older hubs are EU only
RE_HUB_PANEL = re.compile(r"\bpanel=(\d+x\d+)")   # its own, from 1.2.0-86; before that 152x296
RE_PANEL_OK = re.compile(r"^(OK panel (\d+x\d+)|ERR \w+)")
RE_HUB_BOARD = re.compile(r"\bboard=([0-9a-fA-F]{2})\b")
RE_HUB_FASTBAUD = re.compile(r"\bfastbaud=(\d+)")
RE_BAUD_OK = re.compile(r"^(OK baud (\d+)|ERR baud|ERR busy)")
HUB_FAST_BAUD = 460800
# Which radio a hub has, from the board id in its banner, or from its radio name when the
# firmware is older than board ids. "axsem" is the only one with radio profiles (F<hh>).
HUB_BOARD_RADIO = {0xA1: "axsem", 0xA2: "cc2531", 0xA3: "cc2500", 0xA5: "cc2500"}
HUB_NAME_RADIO = {"cc2531": "cc2531", "cc2510": "cc2500", "cc2500": "cc2500"}
# ... and the one a tag board talks to (shelfboard.h: 0x2x are the Saturn ZBS243 labels)
TAG_BOARD_RADIO = {0x11: "axsem", 0x12: "cc2500", 0x13: "cc2531", 0x14: "axsem",
                   **{board: "cc2531" for board in range(0x20, 0x27)}}
# ... and the other way round: the board a tag must be when it has not reported one, by the
# radio of the hub that hears it. One tag model per radio so far. A tag reports its board only
# until a hub acknowledges it (then hourly), so a hub that ran before the server swallows it.
HUB_RADIO_TAG_BOARD = {"axsem": 0x11, "cc2500": 0x12, "cc2531": 0x13}
# The band a tag board starts on, the one its antenna is matched to (SHELF_RADIO_HOME). A board
# that is not listed is an EU one. A tag can be told to use the other band.
TAG_BOARD_BAND = {0x14: "us"}
HUB_BAND_TAG_BOARD = {"eu": 0x11, "us": 0x14}
# A tag two hubs hear at once stays with the hub that had it: a poll of the same check-in
# through another hub within this long does not move it.
HUB_STICKY_S = 2.0
HUB_LOUDER_DB = 3           # two hubs hear a tag: the one this much louder serves it
HUB_MISSES = 2              # check-ins its hub may miss before a quieter one takes over
HUB_ANSWERS_S = 0.12        # hubs report the same check-in this far apart at most (a few ms, measured)
AWAKE_S = 4.0               # a tag that acknowledged nothing this long after its check-in is asleep
HUBS_SETTING = "hubs.added"       # the panes added on the Hubs screen: [{"key", "name"}]
HUB_ORDER_SETTING = "hubs.order"  # the order the Hubs screen lists them in: [pane key, ...]
RESTART_OPEN_SETTING = "restart.open"  # one-shot: pane keys that were open before a restart
RE_PANE_KEY = re.compile(r"[a-z0-9]{1,16}")
MAX_PANES = 12
# What the tag logs when it has handled one (see jupiter/europa/src/fw_rx.c): "id set 0102"
# or "id set FAILED, ...". The link-layer ACK only proves the frame arrived.
RE_ID_RESULT = re.compile(r"id set (\S+)")
RE_WIPED = re.compile(r"factory reset")
# How long the tag takes to erase its flash after BEGIN (it is busy there, so the
# first chunk would otherwise be lost and need a retry).
FLASH_ERASE_SETTLE_S = 0.6
# A repeat of the poll that started the transfer can still arrive in its first moments.
FLASH_POLL_GRACE_S = 3.0
# How long to wait for the tag's own log line after an identity frame
ID_CONFIRM_S = 6.0
# A flash read-back page: the tag streams it in ~26-byte frames
DUMP_PAGE_TIMEOUT_S = 12.0
DUMP_MAX = 0x10000          # the default read-back window; Ganymede's W25Q80: flashdump.flash_size
REPO_ROOT = Path(__file__).resolve().parents[2]
# Tag ids below this are reserved (0 and 1, the latter being the hub).
FIRST_TAG_ID = 0x0100

# A tag announces itself on the hub's UART log as "POLL src=<node id>".
RE_POLL = re.compile(r"^POLL src=([0-9a-fA-F]{4,8})\b")
# the hub prints the tag's supply voltage as vdd=XXXX (volts*256, 3.00 V -> 0x0300)
# The hub logs what it told the tag: cmd=01 "data follows, keep listening", 00 "nothing queued".
RE_RSP = re.compile(r"^RSP ([0-9a-fA-F]{4,8}) cmd=([0-9a-fA-F]{2})\b")
# Only the first poll after a tag resets (power-up, OTA update) and a poll the user started
# by tapping the tag carry these (firmware version + power):
#   POLL src=15b3 ... fw=0.0.1-7 avg=50uA life=516d
RE_POLL_FW = re.compile(r"\bfw=(\d+)\.(\d+)\.(\d+)-(\d+) avg=(\d+)uA life=(\d+)d\b")
RE_POLL_VDD = re.compile(r"\bvdd=([0-9a-fA-F]{4})\b")
# 1.1.0-63 polls: the radio profile the tag stores and its flags (SM_PF_*)
RE_POLL_RADIO = re.compile(r"\bradio=(\d+) pf=([0-9a-fA-F]{2})\b")
RE_RADIO_OK = re.compile(r"^(OK radio (\d+)(?: band=(\w+))?|ERR radio|ERR busy)")
SM_PF_RAIL_OFF, SM_PF_FALLBACK, SM_PF_TAP, SM_PF_PARTIAL_PRESET = 0x01, 0x02, 0x04, 0x08
# ... and how the battery holds up (1.1.0-63 extended polls: after a reset, a tap, hourly)
RE_POLL_LOAD = re.compile(r"\bsag=([0-9a-fA-F]{2}) temp=(-?\d+) esag=([0-9a-fA-F]{2})\b")
RX_LOAD_A = 0.0095          # the step the receiver puts on the cell when sag= is sampled
VDD_SETTLE_UP_S = 1800      # readings this soon after a reset are still recovering
VDD_SETTLE_PUSH_S = 600     # ... and this soon after a transfer
VDD_MEDIAN_N = 7            # settled readings the shown level is the median of
# seconds since the tag's boot, as the hub prints it: up=2760s (16 bits: wraps after 18 h)
RE_POLL_BOARD = re.compile(r"\bboard=([0-9a-fA-F]{2})\b")   # shelfboard.h id, 1.1.0-69
# the hub's receive level of the poll ("hubrssi=" is the tag's view of the hub: not this)
RE_POLL_RSSI = re.compile(r"\brssi=(-?\d+)\b")
RE_POLL_UP = re.compile(r"\bup=(\d+)s\b")
# the tag's last panel refresh since boot (1.1.0-51+, tap polls): img=<result>/<0.1 s>,
# result 1 = done, 0 = the panel never reacted, 2 = still busy when the wait ran out
RE_POLL_IMG = re.compile(r"\bimg=(\d+)/(\d+)\b")
REFRESH_RESULT = {0: "panel did not react", 1: "done", 2: "timed out",
                  3: "refused, made for another screen size", 4: "broken off, not all of it arrived",
                  5: "partial, refused: it showed another picture"}
# ... and why the picture of the last push is not on the glass, for the Fleet screen
NOT_SHOWN = {
    0: "The tag's panel did not react, so it still shows the old picture.",
    2: "The tag's panel did not finish its refresh in time. The picture may be incomplete.",
    3: "The tag refused the picture: it was made for another screen size.",
    4: "The picture did not arrive in one piece, so the tag kept the old one. Send it again.",
}
NOT_SHOWN_OLD_GANYMEDE = ("The tag dropped the picture, and its firmware cannot say why. "
                          "Update it to 1.1.1-72 or newer to find out.")
IMG_WHY_FW = (1, 1, 1, 72)      # Ganymede from this build says why
BUSY_FIX_FW = (1, 1, 0, 68)     # Europa before this could not read its panel: 0 means nothing
# A tap on the tag (any phone or NFC reader near it) makes the tag poll at once with the
# fw= report (jupiter/europa/src/main.c, nfc_info). The only other poll with it is the first after a
# reset, about a second after boot, so an fw= poll from a tag that has been up a while is a
# tap. The hub hears it over the radio: apps get it (@app.on_tap) without the phone page.
TAP_MIN_UPTIME_S = 30
# one tap can bring two such polls (the 5 s follow-up repeats it when the first went
# unanswered, and a phone held there can re-trigger the field): count it once
TAP_DEBOUNCE_S = 20.0

# Average CR2450 (3 V lithium coin cell): voltage is almost flat until the cell
# is nearly empty, so this is a monotonic estimate, not a coulomb count.
# (voltage, remaining %), linear in between.
CR2450_CURVE = ((3.0, 100), (2.9, 88), (2.8, 72), (2.7, 52), (2.6, 32),
                (2.5, 16), (2.4, 6), (2.3, 0))


def battery_level(volts: float) -> float:
    """Remaining capacity of an average CR2450 in percent, unrounded (for differences)."""
    if volts >= 3.0:
        return 100.0
    if volts <= 2.3:
        return 0.0
    for (hi_v, hi_p), (lo_v, lo_p) in zip(CR2450_CURVE, CR2450_CURVE[1:]):
        if lo_v <= volts <= hi_v:
            frac = (hi_v - volts) / (hi_v - lo_v)
            return hi_p - frac * (hi_p - lo_p)
    return 0.0


def uptime_text(seconds: int) -> str:
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 2 * 3600:
        return f"{seconds // 60} min"
    return f"{seconds / 3600:.1f} h"


def firmware_spans(rows) -> list[dict]:
    """Group (time, volts, firmware) readings into runs of one version, in time order."""
    spans: list[dict] = []
    for at, _volts, fw in rows:
        if spans and spans[-1]["version"] == fw:
            spans[-1]["last_at"] = at
            spans[-1]["count"] += 1
        else:
            spans.append({"version": fw, "first_at": at, "last_at": at, "count": 1})
    return spans


def battery_percent(volts: float) -> int:
    """Remaining capacity of an average CR2450, in percent, from its voltage."""
    return round(battery_level(volts))


# Hubble-calibrated Europa (0x11, AX8052F143 + Vusion 2.6" BWR) steady-state power model.
# Measured directly on 5F6C without a switching regulator (Documentation/power-study-hubble-2026-12-15.md):
#   battery saver:     ~1.5-2.5 uA true + ~1 uA CR2450 self-discharge -> 3.0 uA
#   NFC tap sleep:     6.0 uA; up to 1.1.1-81 the rail was held: +343.3 uA @ 3.0 V -> 346.0 uA
#   idle check-in:     705 uAs per 36.2 ms poll (wake + radio + 15 dBm TX + FULLRX)
#   ECO image push:    195 mAs (~76 mAs ECO RX + 117.9 mAs 21.6 s IL0373 BWR refresh)
#   CR2450 capacity:   620 mAh nominal (85 % = 527 mAh usable to 2.0 V)
EUROPA_CELL_MAH = 620.0
EUROPA_USABLE_FRAC = 0.85
EUROPA_SLEEP_OFF_UA = 3.0
EUROPA_SLEEP_HOLD_UA = 346.0    # NFC tap before EUROPA_NFC_LOW_FW: the rail was held on
EUROPA_SLEEP_NFC_UA = 6.0       # NFC tap since then: rail off, +2.6 uA for the wake (2026-12-21)
EUROPA_NFC_LOW_FW = (1, 1, 1, 82)
EUROPA_POLL_UAS = 705.0
EUROPA_PUSH_UAS = 195_000.0


@functools.lru_cache(maxsize=256)
def _europa_power_cached(interval: float, off: bool, pushes: float, low_nfc: bool) -> dict:
    nfc_ua = EUROPA_SLEEP_NFC_UA if low_nfc else EUROPA_SLEEP_HOLD_UA
    sleep_ua = EUROPA_SLEEP_OFF_UA if off else nfc_ua
    poll_ua = EUROPA_POLL_UAS / interval
    push_ua = pushes * EUROPA_PUSH_UAS / 86400.0
    avg_ua = sleep_ua + poll_ua + push_ua
    life_days = round((EUROPA_CELL_MAH * 1000.0) / avg_ua / 24.0)
    usable_days = round((EUROPA_CELL_MAH * EUROPA_USABLE_FRAC * 1000.0) / avg_ua / 24.0)
    alt_sleep = nfc_ua if off else EUROPA_SLEEP_OFF_UA
    alt_avg = alt_sleep + poll_ua + push_ua
    alt_days = round((EUROPA_CELL_MAH * 1000.0) / alt_avg / 24.0)
    return {
        "avg_ua": round(avg_ua, 1),
        "sleep_ua": round(sleep_ua, 1),
        "poll_ua": round(poll_ua, 1),
        "push_ua": round(push_ua, 1),
        "life_days": life_days,
        "usable_days": usable_days,
        "cell_mah": EUROPA_CELL_MAH,
        "rail_off": off,
        "poll_s": round(interval),
        "alt_avg_ua": round(alt_avg, 1),
        "alt_life_days": alt_days,
        "nfc_delta_ua": round(nfc_ua - EUROPA_SLEEP_OFF_UA, 1),
        "push_ua_per_day": round(EUROPA_PUSH_UAS / 86400.0, 2),
    }


def estimate_europa_power(poll_s: float | None, rail_off: bool | int | None,
                          pushes_per_day: float = 0.0,
                          fw: tuple | None = None) -> dict:
    """Steady-state average current and CR2450 life estimate for a Europa tag.

    `fw` is its (major, minor, patch, build): NFC tap costs far less from EUROPA_NFC_LOW_FW on.
    """
    interval = max(10.0, float(poll_s or POLL_DEFAULT_S))
    off = bool(rail_off)
    pushes = max(0.0, float(pushes_per_day))
    low_nfc = (fw or ()) >= EUROPA_NFC_LOW_FW
    return dict(_europa_power_cached(interval, off, pushes, low_nfc))
# V: the hub prints its banner again; firmware without it says "ERR cmd"
RE_VERSION_ANSWER = re.compile(r"^(\*\*\* ShelfKit hub|ERR )")
RE_PONG = re.compile(r"^PONG\b")
# The hub's answer to G0 / G1 (green activity flashes off / on). An older hub says "ERR cmd".
RE_LED_OK = re.compile(r"^OK led ([01])")
# Lines only a hub prints: seeing one proves the port is a hub, so it may be sent a heartbeat.
# (A tag's debug port is never sent one: its UART RX pin is also the panel's reset.)
RE_HUB_BOOT = re.compile(r"^\*\*\* ShelfKit hub")
RE_HUB_LINE = re.compile(r"^(POLL src=|OTHER src=|RSP |PONG\b|SENT |\*\*\* ShelfKit hub)")
# The heartbeat: 'P' must answer 'PONG'. Sent when the hub's port opens, then whenever the hub
# has said nothing for HEARTBEAT_QUIET_S (tags may poll only every few minutes, or not at all).
HEARTBEAT_TIMEOUT_S = 2.0
HEARTBEAT_TRIES = 3
HEARTBEAT_QUIET_S = 120.0
HEARTBEAT_TICK_S = 10.0
# after opening: let a board that resets on open print its banner first
HEARTBEAT_OPEN_DELAY_S = 0.5
# What the board says when it comes up. Which one appears after a reset tells us
# which BOOT-pin level the firmware needs (see App.pulse_reset).
RE_BOOTLOADER = re.compile(r"^AX8052 Bootloader")
RE_FIRMWARE = re.compile(r"^\*\*\* ShelfKit ")
# How long after a reset pulse we still attribute a boot banner to that reset.
RESET_ATTRIBUTION_S = 4.0
# Connect all: how long a hub gets to print its banner after a reset, and to come to a verdict
CONNECT_BOOT_S = 4.0
CONNECT_CHECK_S = 25.0
PORT_LIST_TTL_S = 5.0  # cache list_ports(): it is an OS enumeration, not free
PORT_LIST_LINUX_MAX_TTL_S = 30.0  # ... on Linux, while the folders of _linux_port_stamp() are unchanged
FW_LIST_TTL_S = 2.0    # cache Release/ scan alongside its directory mtime
STATE_AGE_TTL_S = 1.0  # rebuild cached /api/state JSON at most once per second for age fields
STATE_VERSION_MAX_S = 5.0  # an open page gets the whole state at least this often
PNG_CACHE_MAX = 32     # content-addressed preview PNGs kept in RAM
POLL_WAIT_MAX_S = 5.0  # upper bound on /api/poll?wait= long-poll wait
_RADIO_PROFILES_VIEW = {
    band: {str(k): v[0] for k, v in table.items()}
    for band, table in hubhost.RADIO_BANDS.items()
}


def _linux_port_stamp() -> tuple | None:
    """Changes when a serial port or its /dev/serial/by-id name comes or goes. None: not on Linux."""
    if not sys.platform.startswith("linux"):
        return None

    def changed_at(folder: str) -> int:
        try:
            return os.stat(folder).st_mtime_ns
        except OSError:
            return 0
    return tuple(changed_at(f) for f in ("/dev", "/sys/class/tty", "/dev/serial/by-id"))


def _stamp() -> str:
    return datetime.now().strftime("%H:%M:%S.%f")[:-3]


def pane_key(name: str, index: int) -> str:
    """A URL-safe pane key derived from the device name."""
    safe = "".join(ch for ch in name.lower() if ch.isalnum())
    return safe or chr(ord("a") + index)


def build_specs(ports: list[str], baud: int) -> tuple[list[PortSpec], bool]:
    """Two panes from CLI arguments; returns (specs, whether to open at startup).
    Hubs added on the Hubs screen come on top of these: see App._restore_hubs()."""
    detected = [device for device, _ in available_ports()]
    specs: list[PortSpec] = []
    for i, raw in enumerate(ports[:2]):
        name, sep, port = raw.partition("=")
        if not sep:
            name, port = chr(ord("A") + i), raw
        specs.append(PortSpec(name.strip() or chr(ord("A") + i), port.strip(), baud,
                              explicit=True))
    while len(specs) < 2:
        used = {spec.port for spec in specs}
        free = next((dev for dev in detected if dev not in used), "")
        specs.append(PortSpec(chr(ord("A") + len(specs)), free, baud, guessed=True))
    return specs, bool(ports)



def _gpio_text(port: str | None) -> str | None:
    """'reset=GPIO17, boot=GPIO27 on /dev/gpiochip0' when the port's lines are GPIO pins."""
    from . import gpio_lines
    pins = gpio_lines.mapped(port)
    return pins.describe() if pins else None

class Pane:
    """One port, its worker and its ring buffer of log lines."""

    def __init__(self, key: str, spec: PortSpec, on_line, on_wake=None) -> None:
        self.key = key
        self.spec = spec  # what the user asked for
        # The worker keeps its own copy: that is what the open port is using, so
        # a changed port/baud can be noticed and reopened.
        self.worker = SerialWorker(replace(spec), on_line=on_line)
        self._on_wake = on_wake
        # (seq, arrival, stamp, text); arrival orders lines across both panes.
        self.log: deque[tuple[int, int, str, str]] = deque(maxlen=MAX_LOG_LINES)
        self.seq = 0
        self.last_at = 0.0
        self.epoch = 0
        # Wakes anything waiting for a line (the image push waits for SENT/PONG).
        self.cond = threading.Condition()
        self.hub_seen = False   # it printed a line only a hub prints (RE_HUB_LINE)
        self.hub_role = False   # the user added it as a hub (kept across restarts)
        self.added = False      # made on the Hubs screen, not one of the two from the start
        self.hb_lock = threading.Lock()     # one heartbeat (or LED/baud/radio change) at a time
        # Removed on the Hubs screen: no port, not opened, not listed, also across restarts
        # and over a port on the command line, until "Add hub" brings it back.
        self.removed = False
        # Disabled on the Hubs screen: keeps its port and settings, but the port stays closed,
        # also across restarts, until it is enabled again.
        self.disabled = False
        # The port went away by itself (the PC slept, the cable came out): keep trying to open it.
        self.reconnect = False
        self.label: str | None = None       # the user's own name for this hub ("Living room")
        self.band: str | None = None        # this hub's own "eu" | "us"; None = as in Settings
        self.profile: int | None = None     # ... and its own radio profile (the channel)
        self.type: str | None = None        # what Add hub was told it is (hub_types.py)
        # the last heartbeat: state None (not checked) | "checking" | "ok" | "fail"
        self.heartbeat: dict = {"state": None, "at": None, "ms": None, "why": None}
        # the hub LED setting this hub has confirmed ("OK led 0|1"); None = not sent since
        # the port opened or the hub reset (the hub forgets it on reset)
        self.led_sent: bool | None = None

    def add(self, arrival: int, text: str) -> None:
        self.seq += 1
        self.last_at = time.time()      # wall clock: "did the hub just speak?"
        self.log.append((self.seq, arrival, _stamp(), text))
        with self.cond:
            self.cond.notify_all()
        if self._on_wake is not None:
            self._on_wake()

    def clear(self) -> None:
        self.log.clear()
        self.epoch += 1
        if self._on_wake is not None:
            self._on_wake()

    def since(self, cursor: int) -> list[list]:
        if cursor >= self.seq or not self.log:
            return []
        need = self.seq - cursor
        n = len(self.log)
        if need < n:
            return [
                [seq, stamp, text]
                for seq, _arrival, stamp, text in itertools.islice(self.log, n - need, n)
                if seq > cursor
            ]
        return [
            [seq, stamp, text]
            for seq, _arrival, stamp, text in self.log
            if seq > cursor
        ]

    def state(self) -> dict:
        worker = self.worker
        return {
            "key": self.key,
            "name": self.spec.name,
            "label": self.label,
            "band": self.band,
            "profile": self.profile,
            "type": self.type,
            "port": self.spec.port,
            "device": serial_link.device_of(self.spec.port),     # what a /dev/serial/by-id name is now
            "hub_ip": (ws_bridge.bridge_peer_ip(self.spec.port)
                       if ws_bridge.is_ws(self.spec.port) else None),
            "baud": self.spec.baud,
            "live_baud": worker.live_baud,
            "open": worker.is_open,
            "status": worker.status,
            "dtr": worker.dtr,
            "rts": worker.rts,
            "removed": self.removed,
            "disabled": self.disabled,
            # reset/boot on Raspberry Pi GPIO pins instead of RTS/DTR, e.g. "reset=GPIO17, ..."
            "gpio": _gpio_text(self.spec.port),
            "lines": worker.rx_lines,
            "bytes": worker.rx_bytes,
            "epoch": self.epoch,
            "cursor": self.seq,
            # a closed port has no heartbeat to speak of
            "heartbeat": dict(self.heartbeat) if worker.is_open else {"state": None},
        }


class App:
    """The panes plus the image push, safe to call from request threads."""

    def __init__(self, specs: list[PortSpec], auto_open: bool = False, store=None,
                 display_opts: dict | None = None, gpio_locked: set[str] | None = None,
                 bridge_hub: bool = False) -> None:
        self.lock = threading.RLock()
        self._arrivals = itertools.count(1)
        self.status = "ready"
        self.bridge_hub = bridge_hub      # send 'bridge' to the ESP32 hub link at startup
        self.sending = False
        # True while the hub redraws its own panel: its serial line is also the panel's
        # reset, so nothing may be written to it until the refresh is done.
        self.display_busy = False
        self._arming: set[int] = set()      # tags whose pre-arm is awaiting the hub's answer
        self.pane_caps: dict[str, dict] = {}    # the last hub banner, read out, per pane
        # Which pane (hub) last heard a tag, and when: everything for it goes there
        self.tag_hub: dict[int, str] = {}
        self._tag_hub_at: dict[int, float] = {}
        self._tag_levels: dict[int, dict] = {}  # addr -> {hub: [dBm, check-ins since it heard it]}
        # Which tags the hub holds a pre-arm for, as far as the server knows (addr -> when
        # sent). Cleared by the reply that consumed it, a cmd=00 reply, U, a hub reset, or
        # age. Keeps the hub's 32 slots for the tags that poll soonest.
        self._armed: dict[int, float] = {}
        self._armed_on: dict[int, str] = {}     # ... and the pane of the hub that holds it
        self._armed_also: dict[int, set] = {}   # ... and the other hubs that say it too
        self._poll_prev: dict[int, float] = {}  # a tag's check-in before its last one
        self._stagger_at: dict[int, float] = {} # when a tag was last asked to shift (W)
        self._poll_cmd_lock = threading.Lock()  # one L/W command to the hub at a time
        self._air: deque = deque()              # (when, seconds, pane key) a hub transmitted
        self.progress = ""
        self.tags: dict[int, int] = {}
        self.partial = PartialRefresh(self)     # what each tag's glass shows, for a quick refresh
        self.redraw = Redraw(self)              # a full refresh now and then; the server starts it
        self.own = OwnTags(self)            # which tags the hubs answer, and who else is around
        # How a pushed image is fitted and dithered when its job does not say
        self.fit = "cover"
        self.dither = "threshold"
        # Bookkeeping the Fleet/Queue/Logs screens show: when a tag was last
        # heard, and what it was last sent. Wall-clock seconds (persisted, so a
        # restart keeps the ages meaningful); ages go over the wire.
        self.tag_seen: dict[int, float] = {}
        # addr -> {hub: (cmd in its last poll reply, when)}: a push only reaches a tag that was
        # told "data follows"; after cmd=00 it closes its receiver within ~250 ms. Per hub,
        # because every hub that hears a check-in answers it: see _told_nothing().
        self.rsp_cmd: dict[int, dict[str, tuple[int, float]]] = {}
        self._acked: dict[int, float] = {}      # when a tag last acknowledged a frame
        self._asleep: set[int] = set()          # tags whose last send ended because they slept
        self.tag_vdd: dict[int, tuple[int, float]] = {}  # addr -> (raw*256, seen_at)
        self.tag_up: dict[int, int] = {}                # addr -> seconds the tag says it has been up
        self._vdd_hist: dict[int, deque] = {}            # addr -> (at, raw, uptime) recent
        # addr -> what the tag reported on its last tapped poll: firmware, power, when
        self.tag_fw: dict[int, dict] = {}
        # NFC taps the tags reported: addr -> (last uptime, when), addr -> when last counted
        self._tap_up: dict[int, tuple[int, float]] = {}
        self._tap_at: dict[int, float] = {}
        # name, when, render key (the key lets the Fleet show the frame as a thumb)
        self.tag_push: dict[int, tuple[str, float, str | None]] = {}
        # what the tag said about the picture of that push: (error or None, when it said so)
        self.tag_shown: dict[int, tuple[str | None, float]] = {}
        # Editable per tag: alias, notes, and fleet-map position
        self.tag_meta: dict[int, dict] = {}
        self.send_to: int | None = None
        self.last_answer: str | None = None   # the hub's last SENT/ERR answer
        self._ports = (0.0, [])               # (fetched_at, [(device, description)])
        self.dump: dict = {"active": False}    # the last flash read-back
        # Outbound commands wait here until their tag polls (see enqueue())
        self.queue: list[dict] = []
        self._jobs = itertools.count(1)
        self.closing = False                   # the server stops: what runs now is not a failure
        self.transfer_result: bool | None = None
        self.transfer_error: str | None = None  # why it failed, when that is known
        # The DTR (BOOT) level that makes the board run its firmware rather than
        # the serial bootloader. The documented mapping is "released", but the
        # only authority is the board itself: pulse_reset() watches what comes up
        # and flips this if it guessed wrong.
        self.boot_state = False
        self._reset_at: tuple[str, float] | None = None   # (pane key, deadline)
        self.store = store                      # shelfkit.store.Store, or None
        self.inkhost = None                     # InkServices AppHost, see start_inkservices()
        self.templates = None                   # TemplateService, made with it
        self.integrations = None                # the smart home, see start_integrations()
        self.channels = Channels(self)          # the meeting and the work channel
        self.tagkeys = TagKeys(self)            # which tags are locked to us, and their keys
        self.server_base: str | None = None     # http://<bound address>:<port>, set by make_server
        self.started_at: float = time.time()
        self.supervised: bool = False           # True when launched under shelfkit.supervisor
        self._restart_cb = None                 # registered by shelfkit-server.py
        self.prefs = dict(prefs_mod.DEFAULTS)   # the Settings screen's values
        self.flash = Flasher(self)              # firmware flashing: debugger, RP2350, or bootloader
        self.keys: list[str] = []
        self.panes: dict[str, Pane] = {}
        self._restart_open: list[str] = []
        self.hub_order: list[str] = []          # how the Hubs screen lists them; see hub_list()
        # the last "Connect all": {"active", "at", "hubs": {key: {"state", "text"}}}
        self.hub_connect: dict = {"active": False, "at": None, "hubs": {}}
        self._connect_reset = threading.Lock()  # resets one at a time: see _connect_hub()
        # Live poll wakeup & state caching: long_poll is enabled by webapp.make_server()
        # (left False in single-threaded callers like Demo/sim/world.py).
        self.long_poll = False
        self._services_ready = threading.Event()
        self._services_ready.set()
        self._poll_cond = threading.Condition()
        self._wake_gen = 0
        self._state_rev = 1
        self._state_version = 1
        self._state_version_at = 0.0
        self._state_cache_key = None
        self._state_cache_encoded: tuple[bytes, bytes | None, int, float] | None = None
        self._ports_lock = threading.Lock()
        self._ports_rev = 0
        self._ports_stamp: tuple | None = None
        self._fw_lock = threading.Lock()
        self._fw_scan = threading.Lock()        # one request reads the files, the others wait for it
        self._fw_cache: tuple[str, int, float, list[dict]] | None = None
        self._fw_rev = 0
        self._png_cache: OrderedDict[tuple[str, str], bytes] = OrderedDict()
        for i, spec in enumerate(specs):
            key = pane_key(spec.name, i)
            self.keys.append(key)
            self.panes[key] = self._new_pane(key, spec)
        self._restore()
        # Settings > Raspberry Pi GPIO; claimed before any port opens, so a pane's first
        # open already drives the pins. gpio_locked = panes given --gpio-* on the command line.
        self.gpio = GpioConfig(self, gpio_locked)
        self.updates = updates_mod.Updates(self)    # a newer release on GitHub; the server starts it
        self.gpio.apply_all()
        self.hubdisp = HubDisplay(self, display_opts)
        self.hubdisp.start()
        self._fastbaud_failed: set[str] = set() # panes whose bridge failed fast UART negotiation
        threading.Thread(target=self._heartbeat_loop, name="hub-heartbeat", daemon=True).start()
        to_open: list[str] = []
        if auto_open:
            for key in list(self.keys):
                if key == self.tag_key() and not self.prefs["show_tag_port"]:
                    continue                 # hidden in Settings: leave that port alone
                if self.panes[key].removed or self.panes[key].disabled:
                    continue                 # removed or disabled on the Hubs screen
                to_open.append(key)
        for key in self._restart_open:
            if (key in self.panes and not self.panes[key].removed
                    and not self.panes[key].disabled and key not in to_open):
                to_open.append(key)
        for key in to_open:
            self.open_pane(key)
        if auto_open and self.bridge_hub:
            self._send_bridge(self.hub_key())
        if auto_open:
            # The hub's boot banner is one-shot: ask for it again so the Hub tab
            # is populated even when the server starts after the app booted.
            self._probe_hub_banner(self.hub_key())

    def _new_pane(self, key: str, spec: PortSpec) -> Pane:
        return Pane(key, spec, on_line=lambda text: self._on_line(key, text),
                    on_wake=self.wake_pollers)

    def wait_services(self, timeout: float = 30.0) -> None:
        """Wait until background start-up services (inkservices, templates, integrations) finish."""
        if not self._services_ready.is_set():
            self._services_ready.wait(timeout)

    def wake_pollers(self) -> None:
        """Wake any /api/poll request waiting for new lines, events or state changes."""
        with self._poll_cond:
            self._wake_gen += 1
            self._poll_cond.notify_all()

    def _touch(self) -> None:
        """Mark App state changed so cached snapshots invalidate and long-pollers wake at once."""
        with self.lock:
            self._state_rev += 1
        self.wake_pollers()

    # ── persistence ────────────────────────────────────────────────────────
    def _restore_hubs(self, saved: dict) -> None:
        """The hubs added on the Hubs screen; _restore() gives each its port."""
        for entry in saved.get(HUBS_SETTING) or []:
            if not isinstance(entry, dict):
                continue
            key, name = str(entry.get("key") or ""), str(entry.get("name") or "")
            if not RE_PANE_KEY.fullmatch(key) or key in self.panes:
                continue
            pane = self._new_pane(key, PortSpec(name or key, ""))
            pane.added = True
            self.keys.append(key)
            self.panes[key] = pane

    def _save_hubs(self) -> None:
        with self.lock:
            added = [{"key": key, "name": self.panes[key].spec.name}
                     for key in self.keys if self.panes[key].added]
        self._save_setting(HUBS_SETTING, added)

    def _restore(self) -> None:
        """Bring back what the last run knew: settings, tags and their content."""
        if self.store is None:
            return
        saved = self.store.settings()
        stored_prefs = saved.get(prefs_mod.SETTING_KEY)
        if isinstance(stored_prefs, dict):
            self.prefs, _ = prefs_mod.clean(stored_prefs)
        restart_open = saved.get(RESTART_OPEN_SETTING)
        if restart_open is not None:
            self.store.forget_setting(RESTART_OPEN_SETTING)
            if isinstance(restart_open, list):
                self._restart_open = [str(k) for k in restart_open if isinstance(k, str)]
        self._restore_hubs(saved)
        order = saved.get(HUB_ORDER_SETTING)
        if isinstance(order, list):
            self.hub_order = [k for k in order if isinstance(k, str)]
        for key, pane in self.panes.items():
            port = saved.get(f"pane.{key}.port")
            pane.hub_role = pane.added or bool(saved.get(f"pane.{key}.hub"))
            baud = saved.get(f"pane.{key}.baud")
            pane.label = str(saved.get(f"pane.{key}.label") or "") or None
            band = saved.get(f"pane.{key}.band")
            pane.band = band if band in hubhost.RADIO_BANDS else None
            profile = saved.get(f"pane.{key}.profile")
            pane.profile = profile if profile in hubhost.RADIO_PROFILES else None
            pane.disabled = bool(saved.get(f"pane.{key}.disabled"))
            kind = saved.get(f"pane.{key}.type")
            pane.type = kind if kind in hub_types.BY_ID else None
            if saved.get(f"pane.{key}.removed"):
                pane.removed = True
                pane.spec.port = pane.worker.spec.port = ""
                port = None
            if port and not pane.spec.explicit:
                pane.spec.port = str(port)
                pane.worker.spec.port = str(port)
            if isinstance(baud, int) and baud > 0:
                pane.spec.baud = baud
                pane.worker.spec.baud = baud
        # the port build_specs() guessed for an unnamed pane may be an added hub's
        taken = {serial_link.port_id(p.spec.port) for p in self.panes.values() if p.added and p.spec.port}
        for key, pane in self.panes.items():
            if pane.spec.guessed and serial_link.port_id(pane.spec.port) in taken:
                pane.spec.port = pane.worker.spec.port = ""
            elif saved.get(f"pane.{key}.port"):
                pane.spec.guessed = False
            # it had a hub on this port last time: listed as one before it is opened
            pane.hub_seen = same_port(str(saved.get(f"pane.{key}.hub_port") or ""),
                                      pane.spec.port)
        for row in self.store.tags():
            addr = int(row["hex_id"], 16)
            self.tags[addr] = int(row["seen_count"] or 0)
            if row["last_seen"]:
                self.tag_seen[addr] = float(row["last_seen"])
            if row.get("fw_version") is not None and row.get("fw_at"):
                self.tag_fw[addr] = {
                    "version": row["fw_version"], "build": int(row["fw_build"] or 0),
                    "avg_ua": int(row["avg_ua"] or 0), "life_days": int(row["life_days"] or 0),
                    "at": float(row["fw_at"]),
                }
            if row["push_name"]:
                self.tag_push[addr] = (
                    row["push_name"],
                    float(row["push_at"] or 0),
                    row["push_key"],
                )
            self.tag_meta[addr] = {
                "alias": row["alias"],
                "notes": row["notes"],
                "row": row["grid_row"],
                "col": row["grid_col"],
                "poll_s": row.get("poll_s"),
                "nfc_url": row.get("nfc_url"),
                "rail_off": row.get("rail_off"),
                "radio": row.get("radio"),
                "board": row.get("board"),
            }
            if row.get("hub_pane") in self.panes:
                self.tag_hub[addr] = row["hub_pane"]
        threading.Thread(target=self._restore_label_thumbs, name="restore-thumbs",
                         daemon=True).start()

    def _restore_label_thumbs(self) -> None:
        """Give back the Fleet thumbnail of a service label whose frame was never stored.

        Before the fix in enqueue(), a queued push kept its render only in the in-memory
        cache, so after a restart the thumbnail was gone. The label file is still on disk:
        render it again and point the tag at that frame. (Its text is what the label says
        now; for a service label that is the same tag id, alias and note.)
        """
        with self.lock:
            pushes = {addr: p for addr, p in self.tag_push.items() if p[0].startswith("service-")}
        if not pushes:
            return
        try:
            from . import preview
        except Exception:  # noqa: BLE001 - no Pillow, no thumbnails anyway
            return
        for addr, (name, at, key) in pushes.items():
            label = REPO_ROOT / "ShelfKit-Server" / "data" / "service" / name
            if not label.is_file():
                continue
            try:
                if key and self.store.bitmap_png(key) is not None:
                    continue
                rendered = preview.render(label, "stretch", "threshold", self._display_of(addr))
                self.store.put_bitmap(rendered, name=name)
                self.store.record_push(f"{addr:04X}", name, rendered.key, at=at)
            except Exception:  # noqa: BLE001 - a thumbnail is not worth a failed start
                continue
            with self.lock:
                if self.tag_push.get(addr) == (name, at, key):
                    self.tag_push[addr] = (name, at, rendered.key)

    def _save_setting(self, key: str, value) -> None:
        if self.store is not None:
            self.store.set_setting(key, value)

    # ── page settings ─────────────────────────────────────────────────────
    def set_prefs(self, options: dict) -> dict:
        """Validate and store the Settings screen's values. Nothing is stored on error."""
        with self.lock:
            merged, problems = prefs_mod.clean(options, self.prefs)
            if "axsdb_path" in options and not problems:
                why = axsdb_problem(merged["axsdb_path"])
                if why:
                    problems.append(why)
                elif merged["axsdb_path"]:
                    # keep the program itself, not the folder it was found in
                    merged["axsdb_path"] = resolve_axsdb(merged["axsdb_path"])[0] or ""
            changes, port_problems = self._plan_ports(options)
            problems += port_problems
            if problems:
                return {"ok": False, "error": "; ".join(problems), "prefs": self._prefs_view()}
            hiding = self.prefs["show_tag_port"] and not merged["show_tag_port"]
            self.prefs = merged
        self._touch()
        self._save_setting(prefs_mod.SETTING_KEY, merged)
        if "hub_led" in options:
            threading.Thread(target=self.sync_hub_led, daemon=True).start()
        if "own_only" in options:
            self.own.sync_soon()
        if "hub_radio" in options or "hub_band" in options:
            threading.Thread(target=self.sync_hub_radio, daemon=True).start()
        for key, port in changes.items():
            self._set_pane_port(key, port)
        tag = self.tag_key()
        if hiding and tag and not (self.flash.active and self.flash.pane == tag):
            self.close_pane(tag)             # nobody can see it, so don't hold the port
        return {"ok": True, "prefs": self._prefs_view()}

    def _prefs_view(self) -> dict:
        """The stored prefs plus the two ports, which live with the panes."""
        with self.lock:
            view = dict(self.prefs)
            hub, tag = self.hub_key(), self.tag_key()
            view["hub_port"] = self.panes[hub].spec.port if hub in self.panes else ""
            view["tag_port"] = self.panes[tag].spec.port if tag in self.panes else ""
            return view

    def _plan_ports(self, options: dict) -> tuple[dict, list[str]]:
        """The ports in `options` that would change, as {pane key: port}, and why not."""
        hub, tag = self.hub_key(), self.tag_key()
        wanted: dict[str, str] = {}
        problems: list[str] = []
        for name, key in (("hub_port", hub), ("tag_port", tag)):
            if name not in options or key is None:
                continue
            value = options[name]
            if not isinstance(value, str) or len(value.strip()) > 200:
                problems.append(f"{name} must be text of at most 200 characters")
                continue
            wanted[key] = value.strip().strip('"')
        final = [wanted.get(key, self.panes[key].spec.port) for key in (hub, tag) if key]
        used = [port.casefold() for port in final if port]
        # only a request that sets a port is checked: a clash already there (from the
        # command line or an older run) must not block saving the tag size or a shelf name
        if wanted and len(used) != len(set(used)):
            problems.append("The hub and the tag can't use the same port")
        changes = {key: port for key, port in wanted.items()
                   if port != self.panes[key].spec.port}
        for key in changes:
            name = self.panes[key].spec.name
            if self.flash.active and self.flash.pane == key:
                problems.append(f"{name} is being used to flash. Wait for it to finish")
            user = self._port_user(changes[key], key) if changes[key] else None
            if user is not None and user.key not in (hub, tag):
                problems.append(f"{changes[key]} is already used by {user.spec.name}")
            if self.is_hub(key) and self._transfer_running():
                problems.append("The hub is busy with a transfer. Wait for it before "
                                "changing its port")
        return changes, problems

    def _set_pane_port(self, key: str, port: str) -> None:
        """Point a pane at another port, keeping it open if it was open."""
        pane = self.panes[key]
        was_open = pane.worker.is_open
        if was_open:
            pane.worker.close()
        self._new_device(key)
        with self.lock:
            pane.spec.port = port
            pane.worker.spec.port = port
        if port and pane.removed:
            self._unremove(pane)
        self.gpio.apply(pane)
        self._save_setting(f"pane.{key}.port", port)
        self._event("settings", None, f"{pane.spec.name} port: {port or 'none'}")
        if was_open and port:
            self.open_pane(key)

    def aliases_csv(self) -> str:
        with self.lock:
            rows = [{"hex": f"{addr:04X}", **(self.tag_meta.get(addr) or {})}
                    for addr in sorted(self.tags)]
        return prefs_mod.aliases_to_csv(rows)

    def import_aliases(self, text: str) -> dict:
        """Apply a CSV of aliases. Tags not yet heard get a row, so the file can be
        loaded before the shelf is powered up; a blank cell clears that field."""
        entries, problems = prefs_mod.parse_aliases(text)
        for entry in entries:
            hex_id = entry.pop("hex")
            self.set_tag(hex_id, **entry)
        if entries:
            self._event("import", None, f"{len(entries)} tag(s) from a CSV")
        return {"ok": bool(entries) or not problems, "imported": len(entries),
                "problems": problems}

    def voltage_history(self, hex_id: str, since: float, until: float,
                        max_points: int = 1200) -> dict:
        """A tag's voltage readings in [since, until] for the chart, plus the drain over it.

        The drain is a least-squares line through every reading (one noisy reading cannot
        swing it, unlike last minus first), given in mV per day. The mA figure turns the
        CR2450 curve's percentage change into charge of a 620 mAh cell - an approximation,
        because the voltage of a lithium coin cell is nearly flat for most of its life.
        """
        hex_id = hex_id.upper()
        rows = self.store.voltage_fw_between(hex_id, since, until) if self.store else []
        points = [(t, v) for t, v, _fw in rows]
        out = {"hex_id": hex_id, "since": since, "until": until, "count": len(points),
               "points": [], "stats": None, "firmware": firmware_spans(rows)}
        if not points:
            return out
        n = len(points)
        t0 = points[0][0]
        xs = [(t - t0) / 86400.0 for t, _v in points]          # days since the first reading
        vs = [v for _t, v in points]
        slope = None
        if n >= 2 and xs[-1] > 0:
            mx, mv = sum(xs) / n, sum(vs) / n
            var = sum((x - mx) ** 2 for x in xs)
            if var > 0:
                slope = sum((x - mx) * (v - mv) for x, v in zip(xs, vs)) / var   # V per day
        span_h = (points[-1][0] - t0) / 3600.0
        pct_first, pct_last = battery_percent(vs[0]), battery_percent(vs[-1])
        ua = None
        if span_h >= 1.0 and pct_first >= pct_last:
            ua = round((pct_first - pct_last) / 100.0 * 620000.0 / span_h)   # uA, 620 mAh
        # The same estimate off the trend line's two ends instead of the first and last
        # reading, and without rounding to whole percents (1 % is 6 mAh): a short stretch
        # picked on the Diagnostics plot would otherwise hang on two noisy readings.
        ua_trend = None
        if slope is not None and span_h >= 1.0:
            mx = sum(xs) / n
            mv = sum(vs) / n
            used = battery_level(mv - slope * mx) - battery_level(mv + slope * (xs[-1] - mx))
            ua_trend = round(max(0.0, used) / 100.0 * 620000.0 / span_h, 1)
        out["stats"] = {
            "first_at": points[0][0], "last_at": points[-1][0],
            "first_v": round(vs[0], 3), "last_v": round(vs[-1], 3),
            "min_v": round(min(vs), 3), "max_v": round(max(vs), 3),
            "mean_v": round(sum(vs) / n, 3), "span_h": round(span_h, 2),
            "drain_mv_per_day": None if slope is None else round(-slope * 1000.0, 2),
            "drain_net_mv": round((vs[0] - vs[-1]) * 1000.0, 1),
            "drain_ua_estimate": ua,
            "drain_ua_trend": ua_trend,
        }
        if n > max_points:                     # thin out evenly, keep the newest reading
            step = n / max_points
            points = [points[int(i * step)] for i in range(max_points - 1)] + [points[-1]]
        out["points"] = [[round(t, 1), round(v, 3)] for t, v in points]
        return out

    def rssi_history(self, hex_id: str, since: float, until: float,
                     max_points: int = 1200) -> dict:
        """A tag's hub-side signal readings in [since, until] for the chart."""
        hex_id = hex_id.upper()
        points = self.store.rssi_between(hex_id, since, until) if self.store else []
        out = {"hex_id": hex_id, "since": since, "until": until, "count": len(points),
               "points": [], "stats": None}
        if not points:
            return out
        n = len(points)
        t0 = points[0][0]
        rs = [dbm for _t, dbm in points]
        out["stats"] = {
            "first_at": points[0][0], "last_at": points[-1][0],
            "first_dbm": rs[0], "last_dbm": rs[-1],
            "min_dbm": min(rs), "max_dbm": max(rs),
            "mean_dbm": round(sum(rs) / n, 1),
            "span_h": round((points[-1][0] - t0) / 3600.0, 2),
        }
        if n > max_points:                     # thin out evenly, keep the newest reading
            step = n / max_points
            points = [points[int(i * step)] for i in range(max_points - 1)] + [points[-1]]
        out["points"] = [[round(t, 1), dbm] for t, dbm in points]
        return out

    # ── archived power measurements ──────────────────────────────────────────
    # A measurement is one stretch of a tag's voltage history under one battery and one
    # firmware. Archiving closes the current one - its readings, stats and the firmware the
    # tag last reported are kept as they are - and the next measurement starts there. The
    # raw readings stay in the voltage table as well; the archive holds its own copy.
    POWER_REASONS = {"battery": "New battery", "firmware": "New firmware", "other": "Other"}
    POWER_RUN_POINTS = 800

    def power_runs(self, hex_id: str) -> dict:
        hex_id = hex_id.upper()
        if self.store is None:
            return {"hex_id": hex_id, "current_since": 0.0, "runs": []}
        return {"hex_id": hex_id, "current_since": self.store.last_power_run_end(hex_id),
                "runs": self.store.power_runs(hex_id),
                "installs": self.store.fw_installs(hex_id)}

    def fw_history(self, hex_id: str) -> dict:
        """Which firmware a tag ran when: its installs and every report it sent.

        reports: [at, version, avg_ua, uptime_s]. avg_ua is the tag's own estimate, averaged
        since its boot, so it only compares between reports with a similar uptime.
        """
        hex_id = hex_id.upper()
        if self.store is None:
            return {"hex_id": hex_id, "installs": [], "reports": []}
        return {"hex_id": hex_id, "installs": self.store.fw_installs(hex_id),
                "reports": self.store.fw_reports(hex_id)}

    # ── Diagnostics: the fleet at once (diagstats.py) ───────────────────────
    def diag_fleet(self, since: float, until: float, only=None) -> dict:
        from . import diagstats
        if self.store is None:
            return {"since": since, "until": until, "tags": [], "firmware": [], "totals": {}}
        return diagstats.fleet(self.store, since, until, POLL_DEFAULT_S, only)

    def diag_band(self, since: float, until: float, exclude: str | None = None) -> dict:
        from . import diagstats
        if self.store is None:
            return {"since": since, "until": until, "tags": 0, "points": []}
        return diagstats.band(self.store, since, until, exclude)

    def diag_tag(self, hex_id: str) -> dict:
        from . import diagstats
        hex_id = hex_id.upper()
        if self.store is None:
            return {"hex_id": hex_id, "checkins": None, "jobs": []}
        return diagstats.tag(self.store, hex_id, POLL_DEFAULT_S)

    def power_run(self, run_id: int) -> dict | None:
        return self.store.power_run(run_id) if self.store is not None else None

    def archive_power(self, hex_id: str, reason: str, note: str = "") -> dict:
        hex_id = hex_id.upper()
        if self.store is None:
            return {"ok": False, "error": "no database"}
        if reason not in self.POWER_REASONS:
            return {"ok": False, "error": f"reason is one of {', '.join(self.POWER_REASONS)}"}
        now = time.time()
        since = self.store.last_power_run_end(hex_id)
        history = self.voltage_history(hex_id, since, now, max_points=self.POWER_RUN_POINTS)
        if not history["count"]:
            return {"ok": False, "error": "no readings since the last archive: nothing to keep"}
        rssi = self.rssi_history(hex_id, since, now, max_points=self.POWER_RUN_POINTS)
        fw = self._fw_of(int(hex_id, 16), now)
        fw_text = f"{fw['version']}-{fw['build']}" if fw else None
        note = (note or "").strip()[:200] or None
        stats = {**history["stats"], "count": history["count"]}
        rssi_stats = {**rssi["stats"], "count": rssi["count"]} if rssi["stats"] else None
        run_id = self.store.add_power_run(hex_id, since or stats["first_at"], now,
                                          reason, note, fw_text, stats, history["points"],
                                          rssi_stats, rssi["points"] or None)
        drain = stats.get("drain_mv_per_day")
        self._event("power", hex_id,
                    f"measurement archived ({self.POWER_REASONS[reason].lower()}"
                    + (f", fw {fw_text}" if fw_text else "")
                    + f"): {history['count']} readings over {stats['span_h']:.1f} h"
                    + (f", {drain:.1f} mV/day" if drain is not None else ""))
        return {"ok": True, "id": run_id, **self.power_runs(hex_id)}

    def delete_power_run(self, run_id: int) -> dict:
        if self.store is None:
            return {"ok": False, "error": "no database"}
        run = self.store.power_run(run_id)
        if run is None or not self.store.delete_power_run(run_id):
            return {"ok": False, "error": f"no archived measurement {run_id}"}
        # its readings are still in the voltage table: they rejoin the measurement after
        # the archive before it, or the current one if this was the newest
        self._event("power", run["hex_id"], f"archived measurement {run_id} deleted")
        return {"ok": True, **self.power_runs(run["hex_id"])}

    def _event(self, event: str, hex_id: str | None = None, detail: str | None = None) -> None:
        if self.store is not None:
            self.store.add_event(event, hex_id, detail)
        if self.integrations is not None:
            self.integrations.changed()         # only wakes its own thread
        self.wake_pollers()

    def events(self, since: int = 0, limit: int = 500) -> list[list]:
        """Event log rows newer than `since` (durable; backs the Logs screen)."""
        if self.store is None:
            return []
        return self.store.events_since(since, limit)

    def tag_events(self, hex_id: str, limit: int = 2000) -> dict:
        """One tag's own event log, oldest first (the Diagnostics screen)."""
        hex_id = hex_id.upper()
        limit = max(1, min(int(limit), 5000))
        rows = self.store.events_for(hex_id, limit) if self.store is not None else []
        return {"hex_id": hex_id, "events": rows}

    def event_cursor(self) -> int:
        return self.store.latest_event_id() if self.store is not None else 0

    def bitmap_png(self, key: str, kind: str) -> bytes | None:
        """A rendered frame's PNG: from the render cache, else from the store (LRU-cached)."""
        if not key:
            return None
        preview = sys.modules.get("shelfkit.preview")
        if preview is not None:
            rendered = preview.cached(key)
            if rendered is not None:
                return rendered.original_png if kind == "original" else rendered.device_png
        cache_key = (key, kind)
        with self.lock:
            hit = self._png_cache.get(cache_key)
            if hit is not None:
                self._png_cache.move_to_end(cache_key)
                return hit
        if self.store is not None:
            data = self.store.bitmap_png(key, kind)
            if data is not None:
                with self.lock:
                    self._png_cache[cache_key] = data
                    while len(self._png_cache) > PNG_CACHE_MAX:
                        self._png_cache.popitem(last=False)
            return data
        return None

    def set_tag(self, hex_id: str, **fields) -> dict | None:
        """Edit a tag's alias/notes/map position, in memory and on disk."""
        try:
            addr = int(hex_id, 16)
        except (TypeError, ValueError):
            return None
        clean: dict = {}
        for name in ("alias", "notes", "grid_row", "grid_col"):
            if name not in fields:
                continue
            value = fields[name]
            if name in ("grid_row", "grid_col"):
                try:
                    clean[name] = int(value) if value not in (None, "") else None
                except (TypeError, ValueError):
                    continue
            else:
                text = ("" if value is None else str(value)).strip()
                clean[name] = text or None
        if "alias" in clean and clean["alias"] is not None:
            clean["alias"] = clean["alias"][:24]
        with self.lock:
            meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                   "row": None, "col": None})
            if "alias" in clean:
                meta["alias"] = clean["alias"]
            if "notes" in clean:
                meta["notes"] = clean["notes"]
            if "grid_row" in clean:
                meta["row"] = clean["grid_row"]
            if "grid_col" in clean:
                meta["col"] = clean["grid_col"]
            hex_code = f"{addr:04X}"
        self._touch()
        if self.store is not None:
            self.store.update_tag(hex_code, **clean)
        return dict(meta, hex_id=hex_code)

    def set_layout(self, tags, shelf_names=None) -> dict:
        """Place many tags at once: a drag on the shelf wall renumbers a whole shelf.

        tags: [{"hex": "0100", "grid_row": 2, "grid_col": 1}, ...]; null row/col = not on a
        shelf. shelf_names, when given, replaces the shelf-name pref in the same request, so
        reordering shelves moves their names with them. Nothing is changed unless every
        entry is valid.
        """
        if not isinstance(tags, list) or len(tags) > 2000:
            return {"ok": False, "error": "tags must be a list"}
        moves = []
        for entry in tags:
            if not isinstance(entry, dict):
                return {"ok": False, "error": "every tag entry must be an object"}
            try:
                addr = int(str(entry.get("hex")), 16)
                if not 0 < addr <= 0xFFFF:
                    raise ValueError
                place = [None if entry.get(k) in (None, "") else int(entry.get(k))
                         for k in ("grid_row", "grid_col")]
            except (TypeError, ValueError):
                return {"ok": False, "error": f"bad tag entry {entry!r}"}
            moves.append((f"{addr:04X}", place))
        if shelf_names is not None:
            result = self.set_prefs({"shelf_names": shelf_names})
            if not result["ok"]:
                return result
        for hex_id, (row, col) in moves:
            self.set_tag(hex_id, grid_row=row, grid_col=col)
        return {"ok": True, "moved": len(moves)}


    def _checked_in(self, addr: int) -> None:
        self.channels.checked_in(addr)
        self._pump_queue(addr)
        self._rearm_pending()               # its second command, or a slot that came free
        self._maybe_stagger(addr)

    def _told_nothing(self, addr: int) -> bool:
        """The tag just checked in and heard "nothing queued": its receiver is closing, so a
        push now would only burn hub time. When hubs gave different answers the tag heard the
        loudest one; about equally loud, it may be awake and is worth a try. Under self.lock."""
        now = time.time()
        answers = {k: a for k, a in self.rsp_cmd.get(addr, {}).items() if now - a[1] < 3.0}
        if not answers:
            return False
        last = max(at for _cmd, at in answers.values())
        levels = self._tag_levels.get(addr, {})
        loud = {0: -999.0, 1: -999.0}
        for k, (cmd, at) in answers.items():
            if last - at < 1.0:                 # the same check-in
                level = (levels.get(k) or [None])[0]
                loud[1 if cmd else 0] = max(loud[1 if cmd else 0], -998.0 if level is None else level)
        return loud[0] > -999.0 and loud[0] - loud[1] >= HUB_LOUDER_DB or loud[1] == -999.0

    def _gone_to_sleep(self, addr: int, started: float) -> bool:
        """A send that failed: is there any point in repeating it? Not when the tag has
        acknowledged nothing since it checked in and its listening window is long over: that
        is minutes of sending to a sleeping tag, which also keeps the hub from hearing its next
        check-in. A send that began without a check-in waits for one, as before."""
        with self.lock:
            seen = self.tag_seen.get(addr, 0.0)
            if (self._acked.get(addr, 0.0) >= seen or time.time() - seen < AWAKE_S
                    or started - seen > AWAKE_S):
                return False
            self._asleep.add(addr)
        self.last_answer = "the tag is asleep"
        return True

    # ── logging ────────────────────────────────────────────────────────────
    def _on_line(self, key: str, text: str) -> None:
        self.note(key, text)

    def note(self, key: str, text: str) -> None:
        """Append one line to a pane's log (board output or a "what I am doing" note)."""
        learn = None
        event: tuple[str, str | None, str | None] | None = None
        counted: int | None = None
        hub_booted = False
        fw_event = None
        shown_event = None
        fw_store = None
        volt_store = None
        rssi_store = None
        radio_store = None
        board_store = None
        hub_store = None
        hub_found = False
        tap = None
        polled: int | None = None
        with self.lock:
            pane = self.panes.get(key)
            if pane is None:
                return
            pane.add(next(self._arrivals), text)
            if RE_HUB_LINE.match(text):
                hub_found = not pane.hub_seen
                pane.hub_seen = True
                if text.startswith("*** ShelfKit hub"):
                    # kept: the banner scrolls out of the log, the hub stays the same (a
                    # reset or a reflash prints a new one, which replaces this)
                    self.pane_caps[key] = self._read_banner(key, text)
            rsp = RE_RSP.match(text)
            if rsp:
                rsp_addr, rsp_val = int(rsp.group(1), 16), int(rsp.group(2), 16)
                self.rsp_cmd.setdefault(rsp_addr, {})[key] = (rsp_val, time.time())
                # cmd=01 consumed the pre-arm; cmd=00 says the hub had none either way
                also = self._armed_also.get(rsp_addr)
                if self._armed_on.get(rsp_addr, key) == key:
                    self._disarmed(rsp_addr)
                    if also:                    # one that did not hear this check-in
                        threading.Timer(1.0, self._unarm_also, (rsp_addr, also)).start()
                elif also:
                    also.discard(key)
                if self._hub_radio_kind(key) in (None, "axsem"):
                    self._air_add(hubhost.air_s(hubhost.POLL_RSP_LEN, self._hub_radio(key)), key)
            match = RE_POLL.match(text)
            if match:
                addr = int(match.group(1), 16)
                level = RE_POLL_RSSI.search(text)
                if self._heard_by(addr, key, int(level.group(1)) if level else None):
                    hub_store = (f"{addr:04X}", key)
                polled = addr
                self.tags[addr] = self.tags.get(addr, 0) + 1
                if " dup" not in text:
                    self._poll_prev[addr] = self.tag_seen.get(addr, 0.0)
                self.tag_seen[addr] = time.time()
                fw = RE_POLL_FW.search(text)
                up_seen = RE_POLL_UP.search(text)
                if up_seen:
                    self.tag_up[addr] = int(up_seen.group(1))
                flags = RE_POLL_RADIO.search(text)
                pf_tap = (bool(int(flags.group(2), 16) & SM_PF_TAP)
                          if flags and RE_POLL_LOAD.search(text) else None)
                if flags is None and RE_POLL_BOARD.search(text):
                    # Juno and Mariner before 1.3.0-95 leave the flags out: more likely the
                    # report after a refresh or the hourly one than a tap
                    pf_tap = False
                prev_fw = self.tag_fw.get(addr)
                if self._is_tap(addr, fw is not None,
                                int(up_seen.group(1)) if up_seen else None, " dup" in text,
                                pf_tap=pf_tap):
                    tap = f"{addr:04X}"
                # the hourly battery report of 1.1.0-63 carries the version too: not news
                hourly = (pf_tap is False and up_seen is not None
                          and int(up_seen.group(1)) >= TAP_MIN_UPTIME_S and prev_fw is not None
                          and fw is not None
                          and f"{prev_fw['version']}-{prev_fw['build']}"
                          == f"{fw.group(1)}.{fw.group(2)}.{fw.group(3)}-{fw.group(4)}")
                load = RE_POLL_LOAD.search(text)
                if load:
                    sag, temp, esag = (int(load.group(1), 16), int(load.group(2)),
                                       int(load.group(3), 16))
                    meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                           "row": None, "col": None})
                    meta["load"] = {
                        "sag_v": None if sag == 0xFF else round(sag / 256.0, 3),
                        "r_ohm": None if sag == 0xFF else round(sag / 256.0 / RX_LOAD_A, 1),
                        "temp_c": None if temp == -128 else temp,
                        "epd_sag_v": None if esag == 0xFF else round(esag / 256.0, 3),
                        "at": time.time(),
                    }
                if fw:
                    major, minor, patch, build, avg, life = (int(g) for g in fw.groups())
                    up = RE_POLL_UP.search(text)
                    uptime = int(up.group(1)) if up else None
                    self.tag_fw[addr] = {
                        "version": f"{major}.{minor}.{patch}", "build": build,
                        "avg_ua": avg, "life_days": life, "at": time.time(),
                        "uptime_s": uptime,
                    }
                    fw_store = None if hourly else (f"{addr:04X}", self.tag_fw[addr])
                    self._confirm_firmware(addr, build)
                    img = RE_POLL_IMG.search(text)
                    if " dup" not in text:
                        self.partial.reported(addr, int(img.group(1)) if img else None)
                    refresh = ""
                    if img:
                        result = int(img.group(1))
                        refresh = (f", last refresh {REFRESH_RESULT.get(result, result)}"
                                   f" in {int(img.group(2)) / 10:.1f} s")
                        why = self._not_shown(addr, result, text, (major, minor, patch, build))
                        push, told = self.tag_push.get(addr), self.tag_shown.get(addr)
                        if push is not None and why is not False:
                            if why and (told is None or told[1] < push[1] or told[0] != why):
                                shown_event = ("fail", f"{addr:04X}", f"{push[0]} is not on the screen. {why}")
                            self.tag_shown[addr] = (why, time.time())
                    fw_event = None if hourly else ("firmware", f"{addr:04X}",
                                f"{major}.{minor}.{patch}-{build}, avg {avg} uA, ~{life} d"
                                + (f", up {uptime_text(uptime)}" if uptime is not None else "")
                                + refresh)
                radio = RE_POLL_RADIO.search(text)
                if radio:
                    profile, flags = int(radio.group(1)), int(radio.group(2), 16)
                    board = RE_POLL_BOARD.search(text)
                    if (board and TAG_BOARD_BAND.get(int(board.group(1), 16)) == "us"
                            and (self._fw_tuple(addr) or ()) < BAND_MIN_FW):
                        profile |= hubhost.RADIO_US     # US only, and it doesn't say so
                    meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                           "row": None, "col": None})
                    rail_off = 1 if flags & SM_PF_RAIL_OFF else 0
                    if meta.get("radio") != profile or meta.get("rail_off") != rail_off:
                        radio_store = (f"{addr:04X}", profile, rail_off)
                    meta["radio"] = profile
                    meta["rail_off"] = rail_off
                    meta["radio_fallback"] = bool(flags & SM_PF_FALLBACK)
                    meta["partial_preset"] = bool(flags & SM_PF_PARTIAL_PRESET)
                board = RE_POLL_BOARD.search(text)
                if board:
                    meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                           "row": None, "col": None})
                    board_id = int(board.group(1), 16)
                    if meta.get("board") != board_id:
                        board_store = (f"{addr:04X}", board_id)
                    meta["board"] = board_id
                rssi = RE_POLL_RSSI.search(text)
                if rssi:
                    meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                           "row": None, "col": None})
                    level = int(rssi.group(1))
                    meta["rssi"] = level
                    rssi_store = (f"{addr:04X}", level)
                vdd = RE_POLL_VDD.search(text)
                if vdd:
                    vraw = int(vdd.group(1), 16)
                    self.tag_vdd[addr] = (vraw, time.time())
                    up_now = int(up_seen.group(1)) if up_seen else None
                    self._vdd_hist.setdefault(addr, deque(maxlen=24)).append(
                        (time.time(), vraw, up_now))
                    volt_store = (f"{addr:04X}", vraw, time.time(),
                                  (load.group(1), load.group(2), load.group(3)) if load else None)
                counted = addr
                event = ("sync", f"{addr:04X}", None)
            if RE_BOOTLOADER.match(text):
                learn = "bootloader"
                event = ("bootloader", None, text.strip()[:48])
            elif RE_FIRMWARE.match(text):
                self._reset_at = None      # the firmware came up: nothing to learn
                event = ("boot", None, text.strip()[:48])
                hub_booted = key == self.hub_key() or text.startswith("*** ShelfKit hub")
                if hub_booted:
                    pane.led_sent = None        # a reset hub is back at its built-in default
            led = RE_LED_OK.match(text)
            if led:
                pane.led_sent = led.group(1) == "1"
        if hub_store is not None and self._armed_on.get(counted, key) != key:
            self._unarm(counted)            # the hub it left must not answer for it
        if text.startswith("OTHER src="):
            self.own.heard(key, text)
        if hub_found:
            # remembered with its port, so the next start knows it before its first poll
            self._save_setting(f"pane.{key}.hub_port", pane.spec.port)
        if counted is not None:
            # the tag is listening right now: hand it its next queued command, once every hub
            # that can hear it has said what it answered
            if self._peers(key):
                threading.Timer(HUB_ANSWERS_S, self._checked_in, (counted,)).start()
            else:
                self._checked_in(counted)
            if polled is not None:
                self._arm_tag_poll_delay(polled)
        if hub_booted:
            with self.lock:
                self._forget_arms(key)          # a reset hub forgot every pre-arm
                self.own.restarted(key)
                self._fastbaud_failed.discard(key)
            self._rearm_pending()
            threading.Thread(target=self._reapply_poll_delays, name="poll-cadence",
                             daemon=True).start()
            threading.Timer(HEARTBEAT_OPEN_DELAY_S, self._on_hub_boot, args=(key,)).start()
        if counted is not None:
            self._store_poll(counted, [e for e in (event, fw_event, shown_event) if e is not None],
                             hub_store, radio_store, board_store, fw_store, volt_store, rssi_store)
        elif event is not None:
            self._event(*event)
        if tap is not None:
            self._event("tap", tap, "NFC tap, reported by the tag")
            if self.integrations is not None:
                self.integrations.tapped(tap)
            if self.inkhost is not None:
                # the app's callback may fetch or draw: not on the serial reader's thread
                threading.Thread(target=self._tap_app, args=(tap,), name=f"tap-{tap}",
                                 daemon=True).start()
        if learn:
            self._learn_boot_state(key)

    def _store_poll(self, addr: int, events: list[tuple], hub, radio, board, fw, volt, rssi=None) -> None:
        """Everything one check-in said, in one transaction: seven commits cost an SD card more.
        Called after the tag had its answer, as it listens for about 2 s only."""
        if self.store is not None:
            voltage = None
            if volt is not None:
                _hex, raw, at, load = volt
                extra = {}
                if load is not None:
                    sag, temp, esag = int(load[0], 16), int(load[1]), int(load[2], 16)
                    extra = {"sag": None if sag == 0xFF else sag,
                             "temp": None if temp == -128 else temp,
                             "esag": None if esag == 0xFF else esag}
                voltage = (raw, at, extra)
            # The store owns the counter, so a restart continues the same number.
            self.tags[addr] = self.store.record_poll(
                f"{addr:04X}", hub_pane=hub[1] if hub else None,
                radio=radio[1] if radio else None, rail_off=radio[2] if radio else None,
                board=board[1] if board else None, fw_info=fw[1] if fw else None,
                voltage=voltage, rssi=rssi[1] if rssi else None, events=events)
        if self.integrations is not None:
            self.integrations.changed()
        self.wake_pollers()

    def _not_shown(self, addr: int, result: int, text: str, fw: tuple) -> str | None | bool:
        """Why the last picture is not on the glass, None when it is, False when the report
        does not tell. `result`: the tag's img= code (shelfmsg.h SM_POLL_IMG_ST)."""
        if result == 1:
            return None
        if result == 0:
            board = RE_POLL_BOARD.search(text)
            if (int(board.group(1), 16) if board else self._board_of(addr)) == 0x13:
                return NOT_SHOWN_OLD_GANYMEDE if fw < IMG_WHY_FW else NOT_SHOWN[0]
            if fw < BUSY_FIX_FW:
                return False
        return NOT_SHOWN.get(result, False)

    def _is_tap(self, addr: int, extended: bool, uptime: int | None, dup: bool,
                now: float | None = None, pf_tap: bool | None = None) -> bool:
        """Whether this poll is the tag reporting an NFC tap (see TAP_MIN_UPTIME_S).
        Called for every poll, under self.lock. `pf_tap`: what a 1.1.0-63 tag says itself
        (SM_PF_TAP), which tells a tap from its hourly report; None for older tags."""
        now = time.time() if now is None else now
        before = self._tap_up.get(addr)
        if uptime is not None:
            self._tap_up[addr] = (uptime, now)
        if not extended or dup or uptime is None or pf_tap is False:
            return False
        # the uptime went back without its 16 bits wrapping: the tag was reset, and this is
        # its boot report (late when the hub missed the first ones)
        reset = uptime < TAP_MIN_UPTIME_S or (
            before is not None and uptime < before[0]
            and before[0] + (now - before[1]) < 0xFFFF - 60)
        if reset:
            self._tap_at.pop(addr, None)     # a tap before the reset is no repeat of the next
            return False
        if now - self._tap_at.get(addr, 0.0) < TAP_DEBOUNCE_S:
            return False
        self._tap_at[addr] = now
        return True

    def _tap_app(self, hex_id: str) -> None:
        """Hand a tap to the app on that tag (its @app.on_tap), if it has one."""
        try:
            self.inkhost.tapped(hex_id)
        except Exception as exc:  # noqa: BLE001 - never take the serial side down
            self._event("tap", hex_id, f"the app's on_tap failed: {exc}"[:200])

    def log_rows(self, pane_filter: str | None = None, grep: str | None = None,
                 tail: int | None = None, use_regex: bool = False,
                 after: int | None = None) -> dict:
        """Filtered log lines across panes, sorted by arrival time.

        Snapshots the deques under self.lock and filters outside it so a caller
        can never stall the serial reader threads.
        """
        import re as _re

        want = (pane_filter or "").strip().lower() or None
        pattern = None
        literal = None
        if grep:
            if len(grep) > 200:
                raise ValueError("grep filter is limited to 200 characters")
            if use_regex:
                try:
                    pattern = _re.compile(grep, _re.IGNORECASE)
                except _re.error:
                    literal = grep.lower()
            else:
                literal = grep.lower()

        with self.lock:
            raw: list[tuple[int, str, str, str]] = []
            ports: dict[str, str | None] = {}
            max_arrival = 0
            for key in self.keys:
                pane = self.panes[key]
                ports[pane.spec.name] = pane.spec.port
                if want and want not in (key.lower(), pane.spec.name.strip().lower(),
                                         (pane.label or "").lower()):
                    continue
                for _seq, arrival, stamp, text in pane.log:
                    if arrival > max_arrival:
                        max_arrival = arrival
                    raw.append((arrival, stamp, pane.spec.name, text))

        raw.sort(key=lambda row: row[0])
        rows: list[tuple[int, str, str, str]] = []
        for row in raw:
            arrival, _stamp, _name, text = row
            if after is not None and arrival <= after:
                continue
            if pattern is not None and not pattern.search(text):
                continue
            if literal is not None and literal not in text.lower():
                continue
            rows.append(row)
        total = len(rows)
        if tail is not None and tail > 0 and total > tail:
            rows = rows[-tail:]
        lines = [f"[{stamp} {name}] {text}" for _a, stamp, name, text in rows]
        return {
            "total": total,
            "returned": len(lines),
            "last_arrival": max_arrival,
            "panes": ports,
            "lines": lines,
        }

    def combined_log(self, pane_filter: str | None = None, grep: str | None = None,
                     tail: int | None = None, use_regex: bool = False,
                     after: int | None = None) -> str:
        """Every pane's lines merged by arrival time, as one copyable block."""
        info = self.log_rows(pane_filter=pane_filter, grep=grep, tail=tail,
                             use_regex=use_regex, after=after)
        ports = ", ".join(f"{name}={port or '?'}" for name, port in info["panes"].items())
        header = (
            f"=== ShelfKit log: {ports} - {info['returned']}"
            + (f"/{info['total']}" if info["returned"] != info["total"] else "")
            + f" lines, {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ==="
        )
        return "\n".join([header, *info["lines"]])

    def _busy_reasons(self) -> list[str]:
        reasons: list[str] = []
        with self.lock:
            if self.flash.active:
                reasons.append("wired flash in progress")
            if self.sending:
                reasons.append("radio transfer / OTA in progress")
            if self.dump.get("active"):
                reasons.append("flash read-back in progress")
            if self.display_busy:
                reasons.append("hub display update in progress")
            mc = getattr(self, "_mc", None)
            if mc and mc.get("state") not in ("done", "failed"):
                reasons.append(f"multicast update in progress ({mc.get('state')})")
            if any(j.get("state") == "running" for j in self.queue):
                reasons.append("queued job currently running")
        return reasons

    def admin_status(self) -> dict:
        """Process-level status for local tooling and the restart supervisor."""
        import os as _os
        with self.lock:
            panes = {
                key: {
                    "name": p.spec.name,
                    "port": p.spec.port,
                    "baud": p.spec.baud,
                    "status": p.worker.status,
                    "open": p.worker.is_open,
                    "removed": p.removed,
                    "is_hub": self.is_hub(key),
                }
                for key, p in self.panes.items()
            }
            sending = bool(self.sending)
            flash_active = bool(self.flash.active)
            queue_len = len(self.queue)
        return {
            "ok": True,
            "pid": _os.getpid(),
            "started_at": self.started_at,
            "uptime_s": round(max(0.0, time.time() - self.started_at), 2),
            "supervised": bool(self.supervised and self._restart_cb is not None),
            "sending": sending,
            "flash_active": flash_active,
            "busy": self._busy_reasons(),
            "queue_len": queue_len,
            "panes": panes,
        }

    def request_restart(self, force: bool = False) -> tuple[bool, int, dict]:
        """Request a clean supervisor-managed restart (localhost only, checked in webapp)."""
        import os as _os
        from . import supervisor as _sup

        if not (self.supervised and self._restart_cb is not None):
            return False, 409, {
                "ok": False,
                "error": "server is not running under the restart supervisor "
                         "(start shelfkit-server.py without --no-supervise)",
            }
        busy = self._busy_reasons()
        if busy and not force:
            return False, 409, {
                "ok": False,
                "error": "server is busy (" + "; ".join(busy) + "); wait or pass force=true",
                "busy": busy,
            }
        # Verify Python syntax BEFORE shutting down the running server, so a broken edit
        # never leaves the user with no server running.
        server_dir = Path(__file__).resolve().parent.parent
        errors = _sup.check_syntax(server_dir)
        if errors:
            return False, 422, {
                "ok": False,
                "error": "refusing to restart: Python syntax errors found",
                "errors": errors,
            }
        with self.lock:
            open_keys = [k for k in self.keys if self.panes[k].worker.is_open]
        self._save_setting(RESTART_OPEN_SETTING, open_keys)
        self._event("restart", None, "server restart requested")
        self._restart_cb()
        return True, 200, {
            "ok": True,
            "restarting": True,
            "pid": _os.getpid(),
            "started_at": self.started_at,
        }

    # ── state ──────────────────────────────────────────────────────────────
    def hub_key(self) -> str:
        """The primary hub, used for anything that is not about one tag: the pane named
        'hub', else the first known to be a hub, else the first that received anything,
        else the first pane. A disabled or removed one counts only when there is nothing
        better, and a disabled hub still goes before a port that may not be one."""
        with self.lock:
            named = [k for k in self.keys
                     if self.panes[k].spec.name.strip().lower() == "hub"]
            listed = [k for k in self.keys if not self.panes[k].removed]
            live = [k for k in listed if not self.panes[k].disabled]
            known = [k for k in listed if self.panes[k].hub_seen or self.panes[k].hub_role]
            for group in ([k for k in named if k in live],
                          [k for k in known if k in live],
                          [k for k in named if k in listed],
                          known,
                          named,
                          [k for k in self.keys if self.panes[k].worker.rx_lines]):
                if group:
                    return group[0]
            return self.keys[0]

    def _known_hub(self, key: str) -> bool:
        """The pane is a hub for certain: named "hub", added as one, or it has printed
        something only a hub prints. Only such a port is written to unasked - never a tag's
        debug port, whose RX pin is also the panel's reset."""
        pane = self.panes.get(key)
        return pane is not None and not pane.removed and (
            pane.spec.name.strip().lower() == "hub" or pane.hub_seen or pane.hub_role)

    def is_hub(self, key: str) -> bool:
        """A known hub, or the primary pane, which gets the benefit of the doubt."""
        return key in self.panes and (key == self.hub_key() or self._known_hub(key))

    def hub_keys(self) -> list[str]:
        """Every hub pane that is not removed, the primary one first."""
        with self.lock:
            first = self.hub_key()
            hubs = [k for k in self.keys if self.is_hub(k) and not self.panes[k].removed]
            return sorted(hubs, key=lambda k: k != first)

    def hub_list(self) -> list[str]:
        """Every hub pane that is not removed, in the order the user gave them; one that has
        no place yet comes last. Only for showing: which hub is the primary one does not
        depend on it."""
        with self.lock:
            place = {key: i for i, key in enumerate(self.hub_order)}
            hubs = [k for k in self.keys if self.is_hub(k) and not self.panes[k].removed]
            return sorted(hubs, key=lambda k: place.get(k, len(place)))

    def set_hub_order(self, keys) -> dict:
        """List the hubs in this order. Hubs left out keep their order, after the others."""
        if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
            return {"ok": False, "error": "keys must be a list of pane keys"}
        with self.lock:
            known = self.hub_list()
            unknown = [k for k in keys if k not in known]
            if unknown:
                return {"ok": False, "error": f"no hub {unknown[0]}"}
            wanted = list(dict.fromkeys(keys))
            self.hub_order = wanted + [k for k in known if k not in wanted]
            order = list(self.hub_order)
        self._save_setting(HUB_ORDER_SETTING, order)
        self._touch()
        return {"ok": True}

    def hub_key_for(self, addr: int | None = None) -> str:
        """The hub to reach a tag through: the one that last heard it, else (that one is
        closed, or the tag was never heard) an open one with the radio its board uses, else
        the primary hub."""
        with self.lock:
            if addr is None:
                return self.hub_key()
            pane = self.panes.get(self.tag_hub.get(addr, ""))
            if pane is not None and not pane.removed and pane.worker.is_open:
                return pane.key
            want = TAG_BOARD_RADIO.get((self.tag_meta.get(addr) or {}).get("board"))
            if want:
                kinds = {k: self._hub_radio_kind(k) for k in self.hub_keys()
                         if self.panes[k].worker.is_open}
                if want == "axsem":
                    band = self._tag_band(addr)
                    kinds = {k: kind for k, kind in kinds.items() if self._hub_band(k) == band}
                # a hub whose banner names no radio counts as an Axsem one, after the others
                for match in (want, None) if want == "axsem" else (want,):
                    for k, kind in kinds.items():
                        if kind == match:
                            return k
            return self.hub_key()

    def _hub_radio_kind(self, key: str) -> str | None:
        """"axsem" | "cc2531" | "cc2500", or None when that is not known (yet)."""
        caps = self.pane_caps.get(key)
        if not caps:
            return None
        name = (caps.get("radio_name") or "").lower()
        return (HUB_BOARD_RADIO.get(caps.get("board"))
                or HUB_NAME_RADIO.get(name)
                or (None if name else "axsem"))     # firmware from before radio= and board=

    def _hub_band(self, key: str) -> str:
        """"eu" | "us": the band an Axsem hub runs on (its banner's band=)."""
        return (self.pane_caps.get(key) or {}).get("band") or "eu"

    def _tag_band(self, addr: int) -> str:
        """"eu" | "us": the band a tag keeps, else the one its board starts on."""
        with self.lock:
            code = (self.tag_meta.get(addr) or {}).get("radio")
            if code is not None:
                return hubhost.split_code(code)[1]
            return TAG_BOARD_BAND.get(self._board_of(addr), "eu")

    def _board_of(self, addr: int) -> int | None:
        """The board id of a tag (shelfboard.h): what it reported, else what the radio and band
        of the hub that hears it say (HUB_RADIO_TAG_BOARD, HUB_BAND_TAG_BOARD), else None."""
        with self.lock:
            board = (self.tag_meta.get(addr) or {}).get("board")
            if board is not None:
                return board
            key = self.tag_hub.get(addr)
            kind = self._hub_radio_kind(key) if key else None
            if kind == "axsem":
                return HUB_BAND_TAG_BOARD.get(self._hub_band(key))
            return HUB_RADIO_TAG_BOARD.get(kind)

    def _heard_by(self, addr: int, key: str, rssi: int | None = None) -> bool:
        """A tag polled through `key`. True when that gave it another hub than it had.
        Called under self.lock.

        Every hub that hears a check-in answers it at the same moment, and the tag gets the
        loudest answer. So the loudest hub has to serve it: a quieter one's "data follows" is
        lost under the other's "nothing queued", and the tag goes back to sleep."""
        now = time.time()
        old = self.tag_hub.get(addr)
        levels = self._tag_levels.setdefault(addr, {})
        again = now - self._tag_hub_at.get(addr, 0.0) <= HUB_STICKY_S    # the same check-in
        if not again:
            for k in self._peers(key):
                levels.setdefault(k, [None, 0])     # a hub that may turn out not to hear it
            for entry in levels.values():
                entry[1] += 1
        if rssi is not None:
            before = (levels.get(key) or [None])[0]
            levels[key] = [rssi if before is None else (before + rssi) / 2, 0]
        if old not in (None, key):
            mine, its = levels.get(key), levels.get(old)
            lead = mine[0] - its[0] if mine and its and None not in (mine[0], its[0]) else 0
            pane = self.panes.get(old)
            here = (pane is not None and pane.worker.is_open and its is not None
                    and its[0] is not None and its[1] <= HUB_MISSES)
            if lead < HUB_LOUDER_DB and again or lead <= -HUB_LOUDER_DB and here:
                self._tag_hub_at.setdefault(addr, now)
                if not again:
                    self._tag_hub_at[addr] = now
                return False
        self.tag_hub[addr] = key
        self._tag_hub_at[addr] = now
        return old != key

    def _peers(self, key: str) -> set[str]:
        """The other open hubs on the same radio: they can hear the same tags."""
        with self.lock:
            kind = self._hub_radio_kind(key)
            return {k for k in self.hub_keys()
                    if k != key and self.panes[k].worker.is_open and self.pane_caps.get(k)
                    and self._hub_radio_kind(k) == kind and self._hub_band(k) == self._hub_band(key)
                    and self._hub_radio(k) == self._hub_radio(key)}

    def _peers_on(self, key: str, profile: int) -> list[str]:
        """The other open 868/915 MHz hubs on this profile, on the same band."""
        with self.lock:
            return [k for k in self.hub_keys()
                    if k != key and self.panes[k].worker.is_open and self._hub_radio_kind(k) == "axsem"
                    and self._hub_band(k) == self._hub_band(key) and self._hub_radio(k) == profile]

    def _transfer_running(self) -> bool:
        """Something is using a hub. Transfers run one at a time over all hubs (the sessions
        that join one are part of it), so this holds for every hub."""
        return bool(self.sending or self.display_busy or self.dump.get("active")
                    or any(job["state"] == "running" for job in self.queue))

    def _hub_title(self, key: str) -> str | None:
        """The fleet name of the hub on a pane ("Galileo"), once its banner was seen."""
        return (self.pane_caps.get(key) or {}).get("board_name")

    def _radio_text(self, key: str) -> str | None:
        """"868.3 MHz", "cc2531 ch 25": the radio a hub runs, for its badge."""
        caps = self.pane_caps.get(key)
        if not caps:
            return None
        if caps.get("radio_name"):
            channel = caps.get("channel")
            return caps["radio_name"] + (f" ch {channel}" if channel is not None else "")
        if self._hub_radio_kind(key) != "axsem":
            return None
        return f"{hubhost.radio_profile(caps.get('radio') or 0, self._hub_band(key))[1]:g} MHz"

    def _hub_tags(self) -> dict[str, int]:
        """How many tags each pane's hub serves."""
        out: dict[str, int] = {}
        first = self.hub_key()
        for addr in self.tags:
            key = self.tag_hub.get(addr, first)
            out[key] = out.get(key, 0) + 1
        return out

    def _pane_state(self, key: str, counts: dict[str, int]) -> dict:
        """One pane for /api/state: the port, and what is known of the hub behind it."""
        pane = self.panes[key]
        hub = self.is_hub(key)
        return {**pane.state(), "is_hub": hub, "added": pane.added,
                "title": self._hub_title(key) if hub else None,
                "radio_text": self._radio_text(key) if hub else None,
                "caps": self._scan_caps(pane) if hub else None,
                "tags": counts.get(key, 0) if hub else 0,
                "airtime": self.airtime(key) if hub else None}

    def tag_key(self) -> str | None:
        """The optional serial link to a tag's debug UART: the first pane that is no hub."""
        return next((key for key in self.keys if not self.is_hub(key)), None)

    def _port_list(self) -> list[list[str]]:
        """The detected ports, cached outside App.lock: this is an OS enumeration and
        must not stall serial hub threads or HTTP clicks on a Raspberry Pi."""
        now = time.monotonic()
        with self._ports_lock:
            fetched, ports = self._ports
            if fetched > 0.0 and now - fetched <= PORT_LIST_TTL_S:
                return ports
            if fetched > 0.0 and self._ports_stamp is not None and now - fetched <= PORT_LIST_LINUX_MAX_TTL_S:
                stamp = _linux_port_stamp()
                if stamp == self._ports_stamp:
                    return ports
        stamp = _linux_port_stamp()
        fresh = [list(port) for port in available_ports()]
        with self._ports_lock:
            if fresh != self._ports[1]:
                self._ports_rev += 1
            self._ports = (now, fresh)
            self._ports_stamp = stamp
        return fresh

    def _state_key(self) -> tuple:
        """Cheap fingerprint of every mutable piece of App state. Called under self.lock."""
        now_m = time.monotonic()
        while self._air and now_m - self._air[0][0] > 3600.0:
            self._air.popleft()
            self._state_rev += 1
        mc = getattr(self, "_mc", None)
        mc_sig = (
            (mc["state"], len(mc["targets"]),
             int(time.time()) if mc["state"] == "joining" else 0)
            if mc else None
        )
        flash = self.flash
        hd = self.hubdisp
        return (
            self._state_rev,
            self.status,
            self.sending,
            self.send_to,
            self.progress,
            self.display_busy,
            len(self.tags),
            sum(self.tags.values()),
            len(self.tag_push),
            len(self.tag_fw),
            len(self.tag_vdd),
            len(self.tag_shown),
            tuple((j["id"], j["state"], j.get("error")) for j in self.queue),
            tuple(
                (k, p.seq, p.epoch, p.spec.port, p.spec.baud,
                 p.worker.is_open, p.worker.status, p.worker.dtr, p.worker.rts,
                 p.worker.rx_lines, p.disabled, p.removed, p.label, p.band, p.profile,
                 p.heartbeat.get("state"), p.heartbeat.get("at"), p.heartbeat.get("ms"))
                for k, p in self.panes.items()
            ),
            flash.active, flash.log_n, flash.result, flash.method, flash.file, flash.error,
            self.dump.get("active"), self.dump.get("have"), self.dump.get("error"), self.dump.get("id"),
            hd.last_at, hd.last_result, tuple(hd.config.items()), tuple(hd.shown or ()),
            len(self.own.others), len(self.own.ignored or ()), len(self.own.released or ()),
            self.channels.rev,
            len(self.tagkeys.keys),
            tuple((a, t.get("stage"), t.get("code")) for a, t in self.tagkeys.talks.items()),
            self.tagkeys.seen or "",
            self.updates.available(),
            self._ports_rev,
            self._fw_rev,
            id(self.prefs),
            self.hub_connect.get("active"),
            self.hub_connect.get("at"),
            mc_sig,
            len(self._air),
            tuple(self.hub_order),
        )

    def _current_state_version_locked(self) -> tuple[int, tuple]:
        """Update and return (state_version, state_key). Caller holds self.lock."""
        key = self._state_key()
        now = time.monotonic()
        # The key can miss a change (made after its log line, or in a field it leaves out), so a
        # version never counts as current for longer than this.
        if key != self._state_cache_key or now - self._state_version_at >= STATE_VERSION_MAX_S:
            self._state_version_at = now
            self._state_version += 1
            self._state_cache_key = key
            self._state_cache_encoded = None
        return self._state_version, key

    def state(self) -> dict:
        # Refresh slow OS/filesystem caches outside self.lock so radio threads and clicks never wait.
        ports = self._port_list()
        fw_cands = self.firmware_candidates()
        with self.lock:
            now = time.time()          # wall clock: these ages survive a restart
            state_version, _ = self._current_state_version_locked()
            detail = {}
            counts = self._hub_tags()
            pane_states = [self._pane_state(key, counts) for key in self.keys]

            # Pre-index active queue jobs once in O(Q) instead of scanning per tag.
            pending_nfc: set[int] = set()
            pending_rail: dict[int, bool] = {}
            pending_radio: dict[int, object] = {}
            pending_band: dict[int, object] = {}
            pending_poll: dict[int, object] = {}
            for j in self.queue:
                if j["state"] in ("pending", "running"):
                    ja = j["addr"]
                    jk = j["kind"]
                    if jk == "nfc":
                        pending_nfc.add(ja)
                    elif jk == "rail":
                        pending_rail[ja] = bool(j["params"].get("off"))
                    elif jk == "radio":
                        pending_radio[ja] = j["params"].get("profile")
                        pending_band[ja] = j["params"].get("band")
                    elif jk == "interval":
                        pending_poll[ja] = j["params"].get("seconds")

            band_boards = (None, *HUB_BAND_TAG_BOARD.values())
            for addr, count in self.tags.items():
                push = self.tag_push.get(addr)
                told = self.tag_shown.get(addr)
                if told is not None and (push is None or told[1] <= push[1]):
                    told = None                     # about an earlier picture
                meta = self.tag_meta.get(addr) or {}
                board = self._board_of(addr)
                fw_tup = self._fw_tuple(addr)
                fw_cmp = fw_tup or ()
                need_rail = GANYMEDE_TAP_FW if board == 0x13 else RAIL_MIN_FW
                preset = displays_mod.preset_for_board(board)
                code = meta.get("radio")
                if code is not None:
                    radio_prof, tag_band = hubhost.split_code(code)
                else:
                    radio_prof, tag_band = None, TAG_BOARD_BAND.get(board, "eu")
                detail[str(addr)] = {
                    "count": count,
                    "seen": round(now - self.tag_seen.get(addr, now), 1),
                    "up": self.tag_up.get(addr),
                    "alias": meta.get("alias"),
                    "notes": meta.get("notes"),
                    "row": meta.get("row"),
                    "col": meta.get("col"),
                    # the idle check-in interval: what the tag last acknowledged (None =
                    # never set, it runs on the firmware default) and what is still queued
                    "poll_s": meta.get("poll_s"),
                    "poll_default_s": POLL_DEFAULT_S,
                    # the link a phone opens, as last read back from the tag's NFC chip,
                    # and whether a write is still queued
                    "nfc_url": meta.get("nfc_url"),
                    "nfc_pending": addr in pending_nfc,
                    # the power mode the tag acknowledged (None = never set: the firmware
                    # default, NFC tap), a change still queued, and whether its firmware
                    # can take one at all
                    "rail_off": meta.get("rail_off"),
                    "rail_pending": pending_rail.get(addr),
                    "rail_supported": fw_tup is not None and fw_tup >= need_rail,
                    # the radio profile it stores (from its poll), a change still queued,
                    # and whether it is on its fallback (profile 0) right now
                    "radio": radio_prof,
                    "radio_fallback": meta.get("radio_fallback"),
                    "band": tag_band,
                    # its board id (shelfboard.h; None = not known), whether it is only
                    # worked out from its hub (_board_of), and the panel that board has
                    "board": board,
                    "board_assumed": meta.get("board") is None,
                    "panel": [preset.width, preset.height],
                    # the pane of the hub that last heard it (None: not known)
                    "hub": self.tag_hub.get(addr),
                    "board_name": firmware_board_name(board),
                    "radio_pending": pending_radio.get(addr),
                    "band_pending": pending_band.get(addr),
                    "band_supported": fw_cmp >= BAND_MIN_FW,
                    # False = a 2.4 GHz board: the 868/915 MHz profiles are not for it
                    "radio_bands": board in band_boards,
                    "radio_supported": fw_cmp >= BIG_MIN_FW,
                    "poll_pending_s": pending_poll.get(addr),
                    "vdd": self._vdd_of(addr, now),
                    "key": self.tagkeys.view(addr),     # locked to us? (tagkeys.py)
                    "fw": self._fw_of(addr, now),
                    "power_est": (
                        estimate_europa_power(meta.get("poll_s"), meta.get("rail_off"),
                                              fw=fw_tup)
                        if board in (None, 0x11) else None
                    ),
                    "push": (
                        {
                            "name": push[0],
                            "age": round(now - push[1], 1),
                            "thumb": (
                                f"api/preview.png?t={push[2]}&kind=device" if push[2] else None
                            ),
                            # from the tag's report since: is it on the glass, and if not, why
                            "shown": told is not None and told[0] is None,
                            "error": told[0] if told is not None else None,
                        }
                        if push is not None
                        else None
                    ),
                }
            return {
                "panes": pane_states,
                "ports": ports,
                "tags": [[addr, count] for addr, count in sorted(self.tags.items())],
                "tag_info": detail,
                "others": self.own.view(),      # heard, but not ours (own_tags.py)
                "released": sorted(f"{a:04X}" for a in self.own._released()),   # another ShelfKit runs them
                "channels": self.channels.view(),       # the work channel (channels.py)
                "keys": self.tagkeys.summary(),
                "hub": self.hub_key(),          # the primary one
                "hub_order": self.hub_list(),
                "hub_connect": {**self.hub_connect, "hubs": dict(self.hub_connect["hubs"])},
                "hubs": [{name: p[name] for name in
                          ("key", "name", "label", "title", "port", "open", "disabled", "status",
                           "radio_text",
                           "tags", "caps", "heartbeat", "airtime")}
                         for p in pane_states if p["is_hub"] and not p["removed"]],
                "display_hub": self.display_key(),
                "sending": self.sending,
                "send_to": self.send_to,
                "progress": self.progress,
                "status": self.status,
                "reset_ms": int(RESET_PULSE_S * 1000),
                "max_lines": MAX_LOG_LINES,
                "firmware": fw_cands,
                "dump": self.dump,
                "queue": self.queue_jobs(),
                "airtime": self.airtime(),
                "hub_caps": self.hub_capabilities(),
                "hub_display": self.hubdisp.info(),
                "prefs": self._prefs_view(),
                "update": self.updates.available(),     # a newer release: "v1.5.0" (updates.py)
                "hub_poll": {
                    "delay_s": self.prefs["hub_poll_delay_s"],
                    "tags": dict(self.prefs["tag_poll_delay_s"]),
                },
                "pi": self.gpio.model,           # shows Settings > Raspberry Pi GPIO
                "flash": self.flash.info(),
                "multicast": self.mc_state(),
                # the names of the radio profiles, per band; tag_info has each tag's band
                "radio_profiles": _RADIO_PROFILES_VIEW,
                "hub_band": self._hub_band(self.hub_key()),
                "state_version": state_version,
            }

    def state_encoded(self, need_gzip: bool = True) -> tuple[bytes, bytes | None, int]:
        """(raw_json_bytes, gzipped_bytes_or_none, state_version), cached until state changes
        or STATE_AGE_TTL_S passes so repeated /api/state calls don't re-serialise or re-zip.

        Pass `need_gzip=False` when the caller splices raw bytes into a larger envelope
        (such as poll_encoded) so gzip does not run twice.
        """
        self._port_list()
        self.firmware_candidates()
        now_m = time.monotonic()
        with self.lock:
            ver, key = self._current_state_version_locked()
            cached = self._state_cache_encoded
            if cached is None or cached[2] != ver or now_m - cached[3] >= STATE_AGE_TTL_S:
                cached = None
        if cached is None:
            st = self.state()
            raw, gz, ver = json.dumps(st, separators=(",", ":")).encode("utf-8"), None, st["state_version"]
            at = time.monotonic()
        else:
            raw, gz, ver, at = cached
        if need_gzip and gz is None and len(raw) >= 512:
            import gzip
            packed = gzip.compress(raw, compresslevel=4)
            gz = packed if len(packed) < len(raw) else None
        with self.lock:
            if self._state_version == ver:
                self._state_cache_encoded = (raw, gz, ver, at)
        return raw, gz, ver

    def _has_poll_updates(self, cursors: dict[str, str], event_cursor: int,
                          state_version: int | None) -> bool:
        """True if new lines, new events, a state change, or shutdown is ready for a poller."""
        if self.closing:
            return True
        if self.event_cursor() > event_cursor:
            return True
        with self.lock:
            for key in self.keys:
                pane = self.panes[key]
                epoch, seq = _split_cursor(cursors.get(key))
                if epoch != pane.epoch or pane.seq > seq:
                    return True
            if state_version is not None:
                ver, _ = self._current_state_version_locked()
                if ver != state_version:
                    return True
        return False

    def _wait_poll(self, cursors: dict[str, str], event_cursor: int,
                   state_version: int | None, wait: float) -> None:
        """Sleep on _poll_cond until something changes for this poller or `wait` expires."""
        if wait <= 0.0 or not self.long_poll:
            return
        deadline = time.monotonic() + min(wait, POLL_WAIT_MAX_S)
        while True:
            with self._poll_cond:
                gen = self._wake_gen
            if self._has_poll_updates(cursors, event_cursor, state_version):
                return
            left = deadline - time.monotonic()
            if left <= 0.0:
                return
            with self._poll_cond:
                if self._wake_gen != gen:
                    continue
                self._poll_cond.wait(timeout=min(left, 0.5))

    def _collect_panes(self, cursors: dict[str, str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        with self.lock:
            for key in self.keys:
                pane = self.panes[key]
                epoch, seq = _split_cursor(cursors.get(key))
                if epoch != pane.epoch:
                    seq = 0  # the pane was cleared: send what is there now
                out[key] = {
                    "lines": pane.since(seq),
                    "epoch": pane.epoch,
                    "cursor": pane.seq,
                    "reset": epoch != pane.epoch,
                }
        return out

    def poll(self, cursors: dict[str, str], event_cursor: int = 0,
             state_version: int | None = None, wait: float = 0.0) -> dict:
        """New log lines per pane plus new events. Cursors are "epoch:seq".

        When `state_version` is given and matches the server's current state version,
        `state` is omitted and `state_unchanged: True` is returned instead.
        """
        if wait > 0.0:
            self._wait_poll(cursors, event_cursor, state_version, wait)
        self._port_list()
        self.firmware_candidates()
        out = self._collect_panes(cursors)
        evs = self.events(event_cursor)
        ec = self.event_cursor()
        with self.lock:
            cur_ver, _ = self._current_state_version_locked()
        if state_version is not None and cur_ver == state_version:
            return {
                "panes": out,
                "events": evs,
                "event_cursor": ec,
                "state_unchanged": True,
                "state_version": cur_ver,
            }
        return {
            "panes": out,
            "state": self.state(),
            "events": evs,
            "event_cursor": ec,
            "state_version": cur_ver,
        }

    def poll_encoded(self, cursors: dict[str, str], event_cursor: int = 0,
                     state_version: int | None = None, wait: float = 0.0) -> tuple[bytes, bytes | None]:
        """HTTP fast path for /api/poll: reuses cached state JSON bytes when state changed,
        and skips state completely when `state_version` is already current."""
        if wait > 0.0:
            self._wait_poll(cursors, event_cursor, state_version, wait)
        self._port_list()
        self.firmware_candidates()
        out = self._collect_panes(cursors)
        evs = self.events(event_cursor)
        ec = self.event_cursor()
        with self.lock:
            cur_ver, _ = self._current_state_version_locked()
        if state_version is not None and cur_ver == state_version:
            raw = json.dumps({
                "panes": out,
                "events": evs,
                "event_cursor": ec,
                "state_unchanged": True,
                "state_version": cur_ver,
            }, separators=(",", ":")).encode("utf-8")
            return raw, None
        state_raw, _state_gz, ver = self.state_encoded(need_gzip=False)
        prefix = json.dumps({
            "panes": out,
            "events": evs,
            "event_cursor": ec,
            "state_version": ver,
        }, separators=(",", ":")).encode("utf-8")
        # Splice cached state JSON bytes directly into the wrapper object without re-encoding.
        raw = prefix[:-1] + b',"state":' + state_raw + b"}"
        return raw, None

    # ── port control ───────────────────────────────────────────────────────
    def open_pane(self, key: str, port: str | None = None, baud=None) -> None:
        pane = self.panes.get(key)
        if pane is None:
            return
        if self.flash.active and self.flash.pane == key:
            with self.lock:
                self.status = f"{pane.spec.name} is being used to flash, wait for it to finish"
            return
        if pane.disabled:
            with self.lock:
                self.status = f"{pane.label or pane.spec.name} is disabled, enable it first"
            return
        with self.lock:
            if port is not None and port.strip():
                pane.spec.port = port.strip()
            if baud not in (None, ""):
                try:
                    pane.spec.baud = max(300, int(baud))
                except (TypeError, ValueError):
                    self.status = f"bad baud rate {baud!r}"
                    return
            if not pane.spec.port:
                self.status = f"pick a port for {pane.spec.name} first"
                return
            changed = False
            if not same_port(pane.spec.port, pane.worker.spec.port):
                self._new_device(key)        # whatever was learned is about the old port
            if pane.worker.is_open:
                if (pane.worker.spec.port, pane.worker.spec.baud) == (
                    pane.spec.port,
                    pane.spec.baud,
                ):
                    return
                changed = True
        if changed:
            pane.worker.close()  # baud/port changed: reopen with the new settings
        pane.worker.spec.port = pane.spec.port
        pane.worker.spec.baud = pane.spec.baud
        if pane.removed:
            self._unremove(pane)             # opening a port is adding the hub back
        self.gpio.apply(pane)                # the pane's GPIO pins follow it to a new port
        pane.worker.open()
        if pane.disabled:                    # disabled while it was opening
            pane.worker.close()
        with self.lock:
            self.status = f"{pane.spec.name}: {pane.worker.status}"
            opened = pane.worker.is_open
            lines = (
                f"DTR {'asserted' if pane.worker.dtr else 'released'}, "
                f"RTS {'asserted' if pane.worker.rts else 'released'}"
            )
        if opened:
            # Say what the lines were left at: opening a port re-applies them, and
            # on this board an asserted RTS is a held reset.
            self.note(pane.key, f"# {pane.spec.port} open @ {pane.spec.baud} 8N1, {lines}")
            # Remember the port for next time - as a pre-filled choice, not as an
            # automatic open: opening re-applies the modem lines.
            self._save_setting(f"pane.{key}.port", pane.spec.port)
            pane.spec.guessed = False
            if not pane.hub_seen and self._is_hub_port(key, pane.spec.port):
                pane.hub_seen = True
            with self.lock:
                pane.heartbeat = {"state": None, "at": None, "ms": None, "why": None}
                pane.led_sent = None
                self.own.restarted(key)
                self._fastbaud_failed.discard(key)
            if self._heartbeat_target(key):
                threading.Timer(HEARTBEAT_OPEN_DELAY_S, self.heartbeat,
                                args=(key, "port opened")).start()
            self._save_setting(f"pane.{key}.baud", pane.spec.baud)
            self._event("open", None, f"{pane.spec.name}={pane.spec.port}")

    def _is_hub_port(self, key: str, port: str) -> bool:
        """Whether a port is known to have a hub on it: it had one last time, or its USB ids
        are a Juno stick's. (Voyager's two ports share theirs, and only one is a hub.)"""
        known = self.store.setting(f"pane.{key}.hub_port") if self.store is not None else None
        return (same_port(str(known or ""), port)
                or (serial_link.usb_board(port) or "").startswith("Juno"))

    def _new_device(self, key: str) -> None:
        """A pane is about to talk to another device: forget what the old one was."""
        with self.lock:
            self.panes[key].hub_seen = False
            self.pane_caps.pop(key, None)
            self._forget_arms(key)

    def _port_user(self, port: str, key: str | None = None) -> Pane | None:
        """The listed pane (other than `key`) that has this port, under either of its names."""
        want = serial_link.port_id(port)
        with self.lock:
            others = [p for k, p in self.panes.items()
                      if k != key and not p.removed and p.spec.port]
        return next((p for p in others if serial_link.port_id(p.spec.port) == want), None)

    def add_hub_of_type(self, options: dict) -> dict:
        """The Add hub window: {"type", "port" or "host" and "tcp_port", "baud", "label", "reset",
        "boot"}. Adds the hub, then gives it its name and its GPIO pins. "warning" says what of that
        did not work: the hub is there either way."""
        kind = hub_types.BY_ID.get(str(options.get("type") or ""))
        if kind is None:
            return {"ok": False, "error": "unknown hub type"}
        on_pi = kind["connect"] == "pi"
        if on_pi and not self.gpio.model:
            return {"ok": False, "error": "This hub needs ShelfKit to run on a Raspberry Pi"}
        port = options.get("port")
        if kind["connect"] == "wifi":
            try:
                port = hub_types.bridge_url(options.get("host"), options.get("tcp_port"))
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
        label = " ".join(str(options.get("label") or "").split())
        problem = self._label_problem(label)
        pins = {role: str(options.get(role) or "").strip() if on_pi else "" for role in ("reset", "boot")}
        problem = problem or (self.gpio.problem(pins, free_port=port) if on_pi else None)
        if problem:
            return {"ok": False, "error": problem}
        result = self.add_hub(port, options.get("baud"))
        if not result["ok"]:
            return result
        key, warnings = result["key"], []
        pane = self.panes[key]
        pane.type = kind["id"]
        self._save_setting(f"pane.{key}.type", kind["id"])
        if label:
            named = self.rename_hub(key, label)
            if not named["ok"]:
                warnings.append(named["error"])
        if on_pi and any(pins.values()):
            claimed = self.gpio.configure({"chip": self.gpio.chip, "panes": {pane.spec.name: pins}})
            if not claimed["ok"]:
                warnings.append(f"GPIO pins: {claimed['error']}")
        return {**result, "warning": "; ".join(warnings) or None}

    def add_hub(self, port: str | None, baud=None, name: str | None = None,
                key: str | None = None) -> dict:
        """Add a hub on `port`, next to the ones there are, and open it. It takes the first
        pane when that one has no hub yet, else it gets a pane of its own (`key`, or the next
        free letter), which comes back after a restart. Returns ok and its "key"."""
        port = (port or "").strip().strip('"')
        if not port or len(port) > 200:
            return {"ok": False, "error": "Pick a serial port"}
        name = (name or "").strip()[:24]
        if key is not None and not RE_PANE_KEY.fullmatch(key):
            return {"ok": False, "error": "a pane key is 1 to 16 lower case letters and digits"}
        user = self._port_user(port)
        with self.lock:
            primary = self.panes[self.hub_key()]
            vacant = (primary.removed or not primary.spec.port
                      or (primary.spec.guessed and not primary.worker.is_open))
            target = user or (primary if key is None and vacant else None)
        if user is not None and self._known_hub(user.key) and user.worker.is_open:
            return {"ok": False, "error": f"{port} is already used by "
                    f"{user.label or self._hub_title(user.key) or user.spec.name}"}
        if target is not None:
            was = target.hub_role
            self._set_role(target, True)
            if target.worker.is_open:    # right device, listed as a debug port: keep it open
                threading.Thread(target=self.heartbeat, args=(target.key, "added as a hub"),
                                 daemon=True).start()
                return {"ok": True, "key": target.key}
            result = self.add_pane(target.key, port, baud)
            if not result["ok"]:
                self._set_role(target, was)
            return {**result, "key": target.key}

        with self.lock:
            if len(self.keys) >= MAX_PANES:
                return {"ok": False, "error": f"at most {MAX_PANES} ports"}
            if key is None:
                key = next(k for k in "cdefghijklmnopqrstuvwxyz" if k not in self.panes)
            elif key in self.panes:
                return {"ok": False, "error": f"there is already a pane {key}"}
            names = {p.spec.name.casefold() for p in self.panes.values()}
            if name.casefold() in names:
                return {"ok": False, "error": f"there is already a port named {name}"}
            if not name:
                name = next(n for n in (f"Hub {i}" for i in itertools.count(2))
                            if n.casefold() not in names)
            pane = self._new_pane(key, PortSpec(name, ""))
            pane.added = pane.hub_role = True
            self.keys.append(key)
            self.panes[key] = pane
        result = self.add_pane(key, port, baud)
        if not result["ok"]:
            self._drop_pane(key)         # nothing half-added is listed or stored
            return result
        self._save_hubs()
        return {**result, "key": key}

    def _label_problem(self, label: str, key: str | None = None) -> str | None:
        """Why pane `key` (None: a new one) can't have this name."""
        if len(label) > 24:
            return "a name is at most 24 characters"
        for other in list(self.panes.values()):
            for used in (other.label, other.spec.name, other.key):
                if label and other.key != key and used and used.casefold() == label.casefold():
                    return f"there is already a hub or port named {used}"
        return None

    def rename_hub(self, key: str, label: str | None) -> dict:
        """The user's own name for a hub; empty = back to its board name. Only what is shown
        changes: the pane keeps its key and its name on the command line and in the log."""
        label = " ".join((label or "").split())
        with self.lock:
            pane = self.panes.get(key)
            if pane is None:
                return {"ok": False, "error": f"no pane {key}"}
            problem = self._label_problem(label, key)
            if problem:
                return {"ok": False, "error": problem}
            pane.label = label or None
        self._save_setting(f"pane.{key}.label", label)
        self._event("settings", None, f"{pane.spec.name} "
                    + (f"renamed to {label}" if label else "has no name of its own any more"))
        return {"ok": True, "key": key}

    def set_hub_radio(self, key: str, options: dict) -> dict:
        """This hub's own "band" and "profile" (the channel), kept over its resets and ours.
        A missing one stays as it is; None or "" = the one from Settings. Sent at once when
        the hub's port is open, else when it opens."""
        pane = self.panes.get(key)
        if pane is None or not self.is_hub(key):
            return {"ok": False, "error": f"no hub {key}"}
        band = options.get("band", pane.band) or None
        if band is not None and band not in hubhost.RADIO_BANDS:
            return {"ok": False, "error": f"unknown radio band {band}"}
        profile = options.get("profile", pane.profile)
        if profile in (None, ""):
            profile = None
        elif isinstance(profile, bool) or profile not in hubhost.RADIO_PROFILES:
            return {"ok": False, "error": f"unknown radio profile {profile}"}
        if self._hub_radio_kind(key) not in (None, "axsem"):
            return {"ok": False, "error": "this hub's radio has no 868/915 MHz band"}
        caps = self.pane_caps.get(key) or {}
        if caps.get("banner"):
            if band not in (None, "eu") and not caps.get("band_set"):
                return {"ok": False,
                        "error": "this hub's firmware is EU only: flash 1.2.0-85 or later"}
            if profile and caps.get("radio") is None:
                return {"ok": False,
                        "error": "this hub's firmware has one channel: flash 1.1.0-63 or later"}
        pane.band, pane.profile = band, profile
        self._save_setting(f"pane.{key}.band", band or "")
        self._save_setting(f"pane.{key}.profile", profile)
        self._event("settings", None, f"{pane.label or pane.spec.name} radio: band "
                    f"{band.upper() if band else 'as in Settings'}, profile "
                    f"{'as in Settings' if profile is None else profile}")
        if not pane.worker.is_open:
            return {"ok": True, "key": key, "sent": False}
        result = self.sync_hub_radio(key)
        if not result["ok"]:
            return {"ok": False, "error": f"saved, but the hub did not switch: {result['error']}"}
        return {"ok": True, "key": key, "sent": True}

    def _hub_radio_want(self, key: str) -> int:
        """The radio profile this hub should run now: 0 while it looks for new tags."""
        return 0 if key in self.channels.visits else self.hub_home_profile(key)

    def hub_home_profile(self, key: str) -> int:
        """The hub's own radio profile, else the one from Settings."""
        pane = self.panes.get(key)
        if pane is not None and pane.profile is not None:
            return pane.profile
        return int(self.prefs.get("hub_radio", 0) or 0)

    def _set_role(self, pane: Pane, hub: bool) -> None:
        pane.hub_role = hub
        if not pane.added:
            self._save_setting(f"pane.{pane.key}.hub", hub)

    def _drop_pane(self, key: str) -> None:
        """Take an added pane out of the list and out of the settings."""
        with self.lock:
            pane = self.panes[key]
            # a new dict and list: a request thread may be walking the old ones
            self.keys = [k for k in self.keys if k != key]
            self.panes = {k: p for k, p in self.panes.items() if k != key}
            self._fastbaud_failed.discard(key)
        pane.worker.close()
        if self.store is not None:
            for field in ("port", "baud", "removed", "hub_port", "label", "band", "profile",
                          "disabled", "type"):
                self.store.forget_setting(f"pane.{key}.{field}")

    def remove_pane(self, key: str) -> dict:
        """Remove a hub (or the tag debug port): close it, forget its port and free its
        GPIO pins. Tags, aliases and the queue stay. Kept across restarts, even when the
        command line names a port for it, until add_pane()."""
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": f"no pane {key}"}
        if self.flash.active and self.flash.pane == key:
            return {"ok": False, "error": f"{pane.spec.name} is being used to flash. "
                    "Wait for it to finish"}
        if self.is_hub(key) and self._transfer_running():
            return {"ok": False, "error": "The hub is busy with a transfer. Wait for it first"}
        old_port = pane.spec.port
        pane.worker.close()
        self._new_device(key)
        with self.lock:
            # its tags find their hub again at their next poll
            self.tag_hub = {a: k for a, k in self.tag_hub.items() if k != key}
            pane.removed = True
            pane.disabled = False
            pane.label = pane.band = pane.profile = pane.type = None
            pane.heartbeat = {"state": None, "at": None, "ms": None, "why": None}
            pane.spec.port = pane.worker.spec.port = ""
            self.status = f"{pane.spec.name} removed"
        self.gpio.apply(pane)                # no port: settings pins are given back
        if old_port and pane.spec.name in self.gpio.locked:
            from . import gpio_lines
            gpio_lines.release(old_port)     # pins from the command line, too
        if self.store is not None:
            self.store.forget_hub(key)
        if pane.added:
            self._drop_pane(key)
            self._save_hubs()
        else:
            self._set_role(pane, False)
            self._save_setting(f"pane.{key}.port", "")
            self._save_setting(f"pane.{key}.hub_port", "")
            self._save_setting(f"pane.{key}.label", "")
            self._save_setting(f"pane.{key}.band", "")
            self._save_setting(f"pane.{key}.type", None)
            self._save_setting(f"pane.{key}.profile", None)
            self._save_setting(f"pane.{key}.disabled", False)
            self._save_setting(f"pane.{key}.removed", True)
        self._event("settings", None, f"{pane.spec.name} removed"
                    + (f" (was {old_port})" if old_port else ""))
        return {"ok": True}

    def add_pane(self, key: str, port: str | None, baud=None) -> dict:
        """Add a hub (or debug port) on `port`: listed again and opened there."""
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": f"no pane {key}"}
        port = (port or "").strip().strip('"')
        if not port or len(port) > 200:
            return {"ok": False, "error": "Pick a serial port"}
        user = self._port_user(port, key)
        if user is not None:
            return {"ok": False, "error": f"{port} is already used by {user.spec.name}"}
        if not pane.removed and pane.worker.is_open:
            return {"ok": False, "error": f"{pane.spec.name} is already on {pane.spec.port}. "
                    "Remove it first"}
        self._new_device(key)                # another device: read its banner afresh
        was_removed, was_disabled = pane.removed, pane.disabled
        if was_disabled:                     # adding it by hand is enabling it
            self._set_disabled(pane, False)
        self.open_pane(key, port, baud)      # also un-removes it and claims its GPIO pins
        if not pane.worker.is_open:
            status = pane.worker.status
            if was_removed:                  # stays removed: nothing half-added is listed
                pane.removed = True
                pane.spec.port = pane.worker.spec.port = ""
                self.gpio.apply(pane)
                self._save_setting(f"pane.{key}.removed", True)
                self._save_setting(f"pane.{key}.port", "")
            if was_disabled:
                self._set_disabled(pane, True)
            return {"ok": False, "error": f"{port} didn't open: {status}"}
        self._event("settings", None, f"{pane.spec.name} added on {port}")
        return {"ok": True}

    def change_port(self, key: str, port: str | None, baud=None) -> dict:
        """Move a listed hub (or debug port) to another serial port and open it there.
        If the new port won't open, the old port and baud are put back (and reopened when
        they were open)."""
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": f"no pane {key}"}
        if pane.removed:
            return {"ok": False, "error": f"{pane.spec.name} is removed. Add it instead"}
        port = (port or "").strip().strip('"')
        if not port or len(port) > 200:
            return {"ok": False, "error": "Pick a serial port"}
        if baud not in (None, ""):
            try:
                baud = max(300, int(baud))
            except (TypeError, ValueError):
                return {"ok": False, "error": f"bad baud rate {baud!r}"}
        user = self._port_user(port, key)
        if user is not None:
            return {"ok": False, "error": f"{port} is already used by {user.spec.name}"}
        if self.flash.active and (self.flash.pane == key or same_port(self.flash.port or "", port)):
            return {"ok": False, "error": "That port is being used to flash. Wait for it to finish"}
        if self.is_hub(key) and self._transfer_running():
            return {"ok": False, "error": "The hub is busy with a transfer. Wait for it first"}
        old_port, old_baud = pane.spec.port, pane.spec.baud
        was_open = pane.worker.is_open
        if was_open and same_port(old_port, port) and baud in (None, "", old_baud):
            return {"ok": True}
        if pane.disabled:                    # write it down; it opens when it is enabled
            if self._known_hub(key):
                self._set_role(pane, True)   # still a hub, though the new port has not said so
            if not same_port(old_port, port):
                self._new_device(key)
            with self.lock:
                pane.spec.port = pane.worker.spec.port = port
                pane.spec.baud = pane.worker.spec.baud = baud or old_baud
                pane.spec.guessed = False
            self.gpio.apply(pane)
            self._save_setting(f"pane.{key}.port", pane.spec.port)
            self._save_setting(f"pane.{key}.baud", pane.spec.baud)
            self._event("settings", None, f"{pane.spec.name} moved to {port} (disabled)")
            return {"ok": True}
        self._new_device(key)                # another device: read its banner afresh
        if was_open:
            pane.worker.close()
        self.open_pane(key, port, baud)
        if not pane.worker.is_open:
            status = pane.worker.status
            with self.lock:
                pane.spec.port = pane.worker.spec.port = old_port
                pane.spec.baud = pane.worker.spec.baud = old_baud
            self.gpio.apply(pane)
            if was_open and old_port:
                self.open_pane(key)
            return {"ok": False, "error": f"{port} didn't open: {status}"
                    + (f". Kept {old_port}" if old_port else "")}
        if pane.type and not same_port(old_port, port):
            pane.type = None                 # what it was added as says how it was connected
            self._save_setting(f"pane.{key}.type", None)
        self._event("settings", None, f"{pane.spec.name} moved to {port}"
                    + (f" (was {old_port})" if old_port and not same_port(old_port, port) else ""))
        return {"ok": True}

    def _unremove(self, pane) -> None:
        pane.removed = False
        self._save_setting(f"pane.{pane.key}.removed", False)

    def _send_bridge(self, key: str) -> None:
        """Put the ESP32 hub link into transparent bridge mode, or reuse one."""
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return
        base = pane.seq

        def seen(*needles: str) -> bool:
            with self.lock:
                return any(any(n in text for n in needles)
                           for seq, _a, _s, text in pane.log if seq > base)

        self.note(key, "# entering hub bridge (waiting for the ESP32 console)")
        pane.worker.write(b"P\n")
        time.sleep(0.6)
        if seen("PONG", "*** ShelfKit hub", "bridge: transparent"):
            self.note(key, "# hub bridge already active")
        else:
            deadline = time.monotonic() + 12.0
            confirmed = False
            while time.monotonic() < deadline:
                if seen("bridge: transparent", "PONG", "*** ShelfKit hub"):
                    confirmed = True
                    break
                pane.worker.write(b"bridge\n")
                time.sleep(1.0)
            if not confirmed:
                self.note(key, "# hub bridge not confirmed; check the ESP32 is flashing")
                return
            self.note(key, "# hub bridge active; reboot the ESP32 to leave it")
        self._probe_hub_banner(key)

    def _probe_hub_banner(self, key: str) -> None:
        """Ask the hub to reprint its one-shot boot banner with 'V'."""
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return
        with self.lock:
            if any("*** ShelfKit hub" in text for _s, _a, _st, text in pane.log):
                return
            base = pane.seq
        for _ in range(3):
            pane.worker.write(b"V\n")
            end = time.monotonic() + 0.7
            while time.monotonic() < end:
                with self.lock:
                    if any("*** ShelfKit hub" in text for seq, _a, _s, text in pane.log
                           if seq > base):
                        return
                time.sleep(0.05)

    def close_pane(self, key: str) -> None:
        pane = self.panes.get(key)
        if pane is None:
            return
        pane.reconnect = False               # closed on purpose: it stays closed
        pane.worker.close()
        with self.lock:
            self.status = f"{pane.spec.name}: closed"
        self._touch()

    def _set_disabled(self, pane: Pane, disabled: bool) -> None:
        pane.disabled = disabled
        self._save_setting(f"pane.{pane.key}.disabled", disabled)

    def set_hub_enabled(self, key: str, enabled: bool) -> dict:
        """Disable a hub: close its port and leave it closed, also across restarts, with its
        name, port and radio settings kept. Enabling opens the port again; "open" says whether
        that worked."""
        pane = self.panes.get(key)
        if pane is None or pane.removed:
            return {"ok": False, "error": f"no hub {key}"}
        title = pane.label or self._hub_title(key) or pane.spec.name
        if enabled:
            if pane.disabled:
                self._set_disabled(pane, False)
                self._event("settings", None, f"{title} enabled")
            if pane.spec.port and not pane.worker.is_open:
                self.open_pane(key)
            return {"ok": True, "key": key, "open": pane.worker.is_open,
                    "status": pane.worker.status if pane.spec.port else "no port set"}
        if pane.disabled:
            return {"ok": True, "key": key, "open": False}
        if not self.is_hub(key):
            return {"ok": False, "error": f"{pane.spec.name} is not a hub"}
        if self.flash.active and self.flash.pane == key:
            return {"ok": False, "error": f"{title} is being used to flash. "
                    "Wait for it to finish"}
        if self._transfer_running():
            return {"ok": False, "error": "The hub is busy with a transfer. Wait for it first"}
        self._set_disabled(pane, True)
        self.own.silence(key)
        pane.worker.close()
        with self.lock:
            self._forget_arms(key)           # what waits for its tags is armed again later
            pane.heartbeat = {"state": None, "at": None, "ms": None, "why": None}
            self.status = f"{title} disabled"
        self._event("settings", None, f"{title} disabled")
        return {"ok": True, "key": key, "open": False}

    # ── connect all ────────────────────────────────────────────────────────
    def open_hubs(self) -> list[str]:
        """At the start of a server nobody watches (--open-hubs): open every enabled hub, and keep
        trying one whose port is not there yet, as USB can be late when a computer starts."""
        keys = [k for k in self.hub_list() if self._known_hub(k) and self.panes[k].spec.port
                and not self.panes[k].disabled and not self.panes[k].worker.is_open]
        for key in keys:
            self.panes[key].reconnect = True        # _heartbeat_loop does the rest
        return keys

    def connect_hubs(self) -> dict:
        """Open every enabled hub, check that each answers, and reset one that does not. Runs
        in the background, all hubs at once; /api/state has the progress in "hub_connect"."""
        with self.lock:
            if self.hub_connect["active"]:
                return {"ok": False, "error": "Already connecting the hubs"}
            # a port that was only guessed for an unused pane is not a hub to open
            keys = [k for k in self.hub_list() if not self.panes[k].disabled
                    and (self._known_hub(k)
                         or (self.panes[k].spec.port and not self.panes[k].spec.guessed))]
            if not keys:
                return {"ok": False, "error": "There is no enabled hub to connect"}
            self.hub_connect = {"active": True, "at": time.time(), "hubs": {
                k: {"state": "working", "text": "Waiting"} for k in keys}}
        threading.Thread(target=self._connect_all, args=(keys,), name="hub-connect",
                         daemon=True).start()
        return {"ok": True, "keys": keys}

    def _connect_all(self, keys: list[str]) -> None:
        threads = [threading.Thread(target=self._connect_one, args=(key,), daemon=True)
                   for key in keys]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        with self.lock:
            good = sum(hub["state"] == "ok" for hub in self.hub_connect["hubs"].values())
            self.hub_connect["active"] = False
        self._event("hub", None, f"connect all: {good} of {len(keys)} hubs ready")

    def _connect_one(self, key: str) -> None:
        try:
            state, text = self._connect_hub(key)
        except Exception as exc:  # noqa: BLE001 - one hub must not leave the job running
            state, text = "failed", f"{type(exc).__name__}: {exc}"
        self._connect_step(key, text, state)

    def _connect_step(self, key: str, text: str, state: str = "working") -> None:
        with self.lock:
            self.hub_connect["hubs"][key] = {"state": state, "text": text}

    def _connect_hub(self, key: str) -> tuple[str, str]:
        """One hub of Connect all: ("ok" | "failed", what to tell the user)."""
        pane = self.panes[key]
        busy = ("ok", "Busy with a transfer or a flash, left alone")
        if self._hub_busy(key):
            return busy if pane.worker.is_open or self.flash.pane == key else (
                "failed", "Closed, and a transfer is running. Try again after it")
        if not pane.spec.port:
            return "failed", "No port set"
        if pane.worker.lost:                 # unplugged and back: the old handle is dead
            pane.worker.close()
        if not pane.worker.is_open:
            self._connect_step(key, "Opening the port")
            self.open_pane(key)
            if not pane.worker.is_open:
                return "failed", f"The port didn't open: {pane.worker.error or 'closed'}"
        if not self._heartbeat_target(key):
            return "ok", "Port open. Not checked: nothing there has said it is a hub yet"

        self._connect_step(key, "Checking that it answers")
        verdict = self._connect_check(key)
        if verdict == "ok":
            return "ok", "Answers"
        if verdict == "busy":
            return busy
        # One reset at a time: the BOOT level a board needs is learned from what comes up
        # after *our* reset (pulse_reset), and that is remembered for one pane only.
        with self._connect_reset:
            if self._hub_busy(key):
                return busy
            self._connect_step(key, "No answer, resetting it")
            with self.lock:
                start = pane.seq
            if verdict == "fail" and self.pulse_reset(key):
                if self._wait_line(key, RE_HUB_BOOT, start, CONNECT_BOOT_S):
                    time.sleep(HEARTBEAT_OPEN_DELAY_S)
                verdict = self._connect_check(key)
                if verdict == "ok":
                    return "ok", "Answers after a reset"
                if verdict == "busy":
                    return busy
        # A hub that is a USB device itself (Juno, Voyager) has no reset line on its port:
        # opening the port again is what can bring that one back.
        if verdict == "fail" and not self._hub_busy(key):
            self._connect_step(key, "Still no answer, opening the port again")
            pane.worker.close()
            self.open_pane(key)
            if not pane.worker.is_open:
                return "failed", f"No answer, and the port didn't open again: " \
                                 f"{pane.worker.error or 'closed'}"
            verdict = self._connect_check(key)
            if verdict == "ok":
                return "ok", "Answers after opening the port again"
            if verdict == "busy":
                return busy
        if not pane.worker.is_open:
            return "failed", "The port was closed meanwhile"
        return "failed", "No answer, also not after a reset. Unplug it and plug it back in"

    def _connect_check(self, key: str) -> str:
        """A fresh heartbeat: "ok", "fail", "busy" (a transfer started) or "closed". One that
        is already on its way (the port just opened) counts too."""
        pane = self.panes[key]
        began = time.time()
        end = time.monotonic() + CONNECT_CHECK_S
        while time.monotonic() < end:
            if self._hub_busy(key):
                return "busy"
            if not pane.worker.is_open:
                return "closed"
            result = self.heartbeat(key, "connect all")
            if result.get("state") in ("ok", "fail") and (result.get("at") or 0) >= began:
                return result["state"]
            time.sleep(0.05)
        return "fail"

    # ── the hub's heartbeat ────────────────────────────────────────────────
    def _heartbeat_target(self, key: str) -> bool:
        """Every port known to be a hub, not only the primary one's."""
        return self._known_hub(key)

    def _hub_busy(self, key: str) -> bool:
        """A transfer, read-back or flash owns the hub's command channel right now."""
        return (self.flash.active and self.flash.pane == key) or self._transfer_running()

    def heartbeat(self, key: str, why: str = "check") -> dict:
        """Send the hub 'P' and wait for 'PONG' (a few tries). Records the result on the
        pane, notes a change in its log and the event log, and returns it."""
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return {"state": None, "error": "the port is not open"}
        if not self._heartbeat_target(key):
            return {"state": None, "error": "not a hub port"}
        if not pane.hb_lock.acquire(blocking=False):
            return dict(pane.heartbeat)                  # one is already on its way
        try:
            with self.lock:
                before = pane.heartbeat.get("state")
                pane.heartbeat = dict(pane.heartbeat, state="checking", why=why)
            answered_ms = None
            for _try in range(HEARTBEAT_TRIES):
                if self._hub_busy(key) or not pane.worker.is_open:
                    break                                # a transfer proves more than we would
                with self.lock:
                    start = pane.seq
                sent = time.monotonic()
                if not pane.worker.write(b"P\n"):
                    break
                if self._wait_line(key, RE_PONG, start, HEARTBEAT_TIMEOUT_S):
                    answered_ms = round((time.monotonic() - sent) * 1000)
                    break
            # Auto-recovery: if the hub is still at 460800 from an earlier server run, or
            # reset back to 115200 while we were at 460800, try the other speed before giving up.
            if answered_ms is None and not self._hub_busy(key) and pane.worker.is_open \
                    and pane.spec.baud == DEFAULT_BAUD and not serial_link.fixed_speed(pane.spec.port):
                cur = pane.worker.live_baud
                alt = (HUB_FAST_BAUD if cur == DEFAULT_BAUD and key not in self._fastbaud_failed
                       else DEFAULT_BAUD if cur != DEFAULT_BAUD else None)
                if alt is not None and pane.worker.set_baud(alt):
                    time.sleep(0.02)
                    with self.lock:
                        start = pane.seq
                    sent = time.monotonic()
                    if pane.worker.write(b"P\n") and self._wait_line(
                            key, RE_PONG, start, min(HEARTBEAT_TIMEOUT_S, 0.5)):
                        answered_ms = round((time.monotonic() - sent) * 1000)
                        self.note(key, f"# hub UART: reconnected at {alt} baud")
                    else:
                        pane.worker.set_baud(pane.spec.baud)
            if answered_ms is None and self._hub_busy(key):
                with self.lock:                          # not a verdict: try again later
                    pane.heartbeat = dict(pane.heartbeat, state=before)
                return dict(pane.heartbeat)
            ok = answered_ms is not None
            if ok:
                self.hub_capabilities(probe=True, key=key)   # V, when its banner was missed
                self.sync_hub_led(locked=True, key=key)
                self.negotiate_hub_baud(locked=True, key=key)
                self.own.sync(key, locked=True)
            with self.lock:
                pane.heartbeat = {"state": "ok" if ok else "fail", "at": time.time(),
                                  "ms": answered_ms, "why": why}
                result = dict(pane.heartbeat)
            if ok and before != "ok":
                self.note(key, f"# heartbeat: the hub answers ({answered_ms} ms, {why})")
                if before == "fail":
                    self._event("hub", None, f"the hub on {pane.spec.port} answers again")
            elif not ok and before != "fail":
                self.note(key, f"# heartbeat: no PONG to P after {HEARTBEAT_TRIES} tries ({why})"
                               " - is the hub's firmware running, and is this its port?")
                self._event("hub", None,
                            f"the hub on {pane.spec.port} does not answer ({why})")
            return result
        finally:
            pane.hb_lock.release()

    def sync_hub_led(self, locked: bool = False, key: str | None = None) -> None:
        """Tell every hub (or only `key`) the LED setting (G0 / G1) unless it already confirmed it. The hub
        starts with its flashes on, so with the setting on nothing is sent until it changes:
        a hub without the G command is then never bothered. `locked`: the caller holds the
        heartbeat lock (it is the one waiting for the hub's answers)."""
        if key is None:
            for each in self.hub_keys():
                self.sync_hub_led(key=each)
            return
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open or not self._heartbeat_target(key):
            return
        want = bool(self.prefs.get("hub_led", True))
        if pane.led_sent == want or (pane.led_sent is None and want):
            return
        if not locked and not pane.hb_lock.acquire(blocking=False):
            return                              # the heartbeat in flight will do it
        try:
            if self._hub_busy(key):
                return                          # after the transfer: the next heartbeat
            with self.lock:
                start = pane.seq
            if pane.worker.write(b"G1\n" if want else b"G0\n"):
                if not self._wait_line(key, RE_LED_OK, start, HEARTBEAT_TIMEOUT_S):
                    self.note(key, "# hub LED: no answer to G - flash a newer hub firmware "
                                   "to switch its LED off")
        finally:
            if not locked:
                pane.hb_lock.release()

    def negotiate_hub_baud(self, locked: bool = False, key: str | None = None) -> bool:
        """Auto-negotiate the hub's fast UART speed (460800, 4x) when its banner advertises
        fastbaud=. Only upgrades a port configured at the default 115200; if the adapter or
        wiring drops the confirmation PONG, reverts cleanly to 115200 (the hub auto-reverts
        after 3 s too)."""
        key = key or self.hub_key()
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open or not self._heartbeat_target(key):
            return False
        if pane.spec.baud != DEFAULT_BAUD or key in self._fastbaud_failed \
                or serial_link.fixed_speed(pane.spec.port):
            return False
        if not locked and not pane.hb_lock.acquire(blocking=False):
            return False
        try:
            if self._hub_busy(key):
                return False
            caps = self.hub_capabilities(probe=True, key=key)
            want = caps.get("fastbaud")
            if not want or want <= DEFAULT_BAUD or want % DEFAULT_BAUD != 0:
                return False
            if pane.worker.live_baud == want:
                return True
            mult = want // DEFAULT_BAUD
            with self.lock:
                start = pane.seq
            if not pane.worker.write(f"H{mult}\n".encode("ascii")):
                return False
            match = self._wait_line(key, RE_BAUD_OK, start, HEARTBEAT_TIMEOUT_S)
            if match is None or match.group(2) is None:
                return False                     # ERR busy / older hub: try again later
            got = int(match.group(2))
            if not pane.worker.set_baud(got):
                self._fastbaud_failed.add(key)
                self.note(key, f"# hub UART: driver refused {got} baud, staying at {pane.spec.baud}")
                return False
            time.sleep(0.03)
            confirmed = False
            for _ in range(2):
                with self.lock:
                    start = pane.seq
                if pane.worker.write(b"P\n") and self._wait_line(
                        key, RE_PONG, start, min(HEARTBEAT_TIMEOUT_S, 0.8)):
                    confirmed = True
                    break
            if not confirmed:
                pane.worker.set_baud(pane.spec.baud)
                self._fastbaud_failed.add(key)
                self.note(key, f"# hub UART: no PONG at {got} baud, staying at {pane.spec.baud}")
                return False
            self.note(key, f"# hub UART: {got} baud ({mult}x, auto-negotiated)")
            self._event("hub", None, f"hub UART at {got} baud ({mult}x)")
            return True
        finally:
            if not locked:
                pane.hb_lock.release()

    def _on_hub_boot(self, key: str) -> None:
        """After the hub prints its boot banner: upgrade UART speed first, then restore its
        radio profile and LED setting in order so commands never overlap a baud switch."""
        self.negotiate_hub_baud(key=key)
        self.sync_hub_radio(key)
        if not self.prefs.get("hub_led", True):
            self.sync_hub_led(key=key)
        self.own.sync(key)

    def sync_hub_radio(self, key: str | None = None) -> dict:
        """Put every Axsem hub (or only `key`) on its own band and radio profile, else
        on those from Settings
        (F<hh>) when its banner says it runs another. A hub without profiles (no radio= in the banner) is left alone
        unless the setting asks for one it cannot run."""
        if key is None:
            results = [self.sync_hub_radio(each) for each in self.hub_keys()]
            return results[0] if results else {"ok": False, "error": "no hub"}
        want = self._hub_radio_want(key)
        pane = self.panes.get(key)
        band = (pane.band if pane else None) or self.prefs.get("hub_band") or "auto"
        if pane is None or not pane.worker.is_open:
            return {"ok": False, "error": "no open hub port"}
        caps = self.hub_capabilities(probe=True, key=key)
        if self._hub_radio_kind(key) not in (None, "axsem"):
            return {"ok": True, "radio": None}      # a 2.4 GHz hub: the setting is not for it
        have = caps.get("radio")
        if have is None:
            if want:
                self.note(key, "# hub radio: this hub firmware has no radio profiles - "
                               "flash 1.1.0-63 or later to leave profile 0")
            return {"ok": want == 0, "radio": None}
        if band == "auto":          # stay on the band it was built with, or runs on now
            band = self._hub_band(key)
        if band != "eu" and not caps.get("band_set"):
            self.note(key, "# hub radio: this hub firmware is EU only - flash 1.2.0-85 or later "
                           "for the US band")
            return {"ok": False, "error": "the hub firmware has no US band"}
        if have == want and self._hub_band(key) == band:
            return {"ok": True, "radio": have, "band": band}
        for _ in range(20):                  # a transfer may hold the radio: wait for it
            if not self._hub_busy(key):
                break
            time.sleep(1.0)
        with pane.hb_lock:
            with self.lock:
                start = pane.seq
            if not pane.worker.write(f"F{hubhost.radio_code(want, band):02X}\n".encode("ascii")):
                return {"ok": False, "error": "port closed"}
            match = self._wait_line(key, RE_RADIO_OK, start, HEARTBEAT_TIMEOUT_S)
        if match is None or match.group(2) is None:
            answer = match.group(1) if match else "no answer"
            self.note(key, f"# hub radio: could not switch to {band.upper()} profile {want} ({answer})")
            return {"ok": False, "error": answer}
        got, band = int(match.group(2)), match.group(3) or "eu"
        with self.lock:
            seen = self.pane_caps.get(key)
            if seen is not None:
                seen["band"] = band
                seen["radio"] = got          # the banner is not printed again
            self._forget_arms(key)           # pre-arms went with the old radio setup
            self.status = f"hub now on {band.upper()} radio profile {got}"
        self._event("radio", None, f"hub on profile {got}: "
                    + hubhost.radio_profile(got, band)[0])
        return {"ok": True, "radio": got, "band": band}

    def _heartbeat_loop(self) -> None:
        """Check each hub again when it has been quiet for a while, or did not answer."""
        while True:
            time.sleep(HEARTBEAT_TICK_S)
            for key in self.hub_keys():
                try:
                    self._heartbeat_due(key)
                except Exception:  # noqa: BLE001 - the checker must keep running
                    pass

    def _heartbeat_due(self, key: str) -> None:
        pane = self.panes.get(key)
        if pane is None or not self._heartbeat_target(key):
            return
        if pane.worker.is_open and pane.worker.lost:
            pane.reconnect = True
        if pane.reconnect:
            self._reconnect(key)
        if not pane.worker.is_open:
            return
        hb = pane.heartbeat
        quiet = time.time() - max(pane.last_at or 0.0, hb.get("at") or 0.0)
        failing = hb.get("state") == "fail" and time.time() - (hb.get("at") or 0) > 30
        if (quiet >= HEARTBEAT_QUIET_S or failing or hb.get("state") is None) \
                and not self._hub_busy(key):
            result = self.heartbeat(key, "hub was quiet" if hb.get("state") else "first check")
            # a bridge that lost its Wi-Fi leaves a dead connection that never reports an error
            if result.get("state") == "fail" and serial_link.is_network(pane.spec.port) \
                    and pane.worker.is_open:
                self.note(key, "# connecting to the bridge again")
                pane.worker.close()
                pane.reconnect = True

    def _reconnect(self, key: str) -> None:
        """Open a port that went away by itself again, and reset the hub when it then stays silent:
        one that lost its power with the PC may come up in the wrong state. Called every
        HEARTBEAT_TICK_S until the port opens."""
        pane = self.panes[key]
        if pane.disabled or pane.removed:
            pane.reconnect = False
        if not pane.reconnect or self._hub_busy(key) or self.hub_connect["active"]:
            return
        if pane.worker.lost:                 # the old handle stays dead, also when the port is back
            self.note(key, f"# {pane.spec.port} was lost ({pane.worker.error or 'no reason given'}), "
                           "trying to open it again")
            self._event("hub", None, f"lost the connection to the hub on {pane.spec.port}")
            pane.worker.close()
        if not pane.worker.is_open:
            self.open_pane(key)
        if pane.worker.is_open:
            pane.reconnect = False
            text = self._connect_hub(key)[1]
            self.note(key, f"# {pane.spec.port} is open again. {text}")

    def clear_pane(self, key: str) -> None:
        pane = self.panes.get(key)
        if pane is not None:
            with self.lock:
                pane.clear()

    def set_line(self, key: str, line: str, value: bool) -> None:
        pane = self.panes.get(key)
        if pane is None or line not in ("dtr", "rts"):
            return
        pane.worker.set_line(line, value)
        with self.lock:
            self.status = f"{pane.spec.name}: {line.upper()} {'asserted' if value else 'released'}"
        self._touch()

    def toggle_line(self, key: str, line: str) -> None:
        pane = self.panes.get(key)
        if pane is None or line not in ("dtr", "rts"):
            return
        pane.worker.toggle(line)
        with self.lock:
            self.status = (
                f"{pane.spec.name}: {line.upper()} "
                f"{'asserted' if getattr(pane.worker, line) else 'released'}"
            )
        self._touch()

    SEND_EOL = {"none": b"", "lf": b"\n", "cr": b"\r", "crlf": b"\r\n"}

    def send_raw(self, key: str, text: str, as_hex: bool = False, eol: str = "lf") -> dict:
        """Debug: write what the user typed to a pane's port, byte for byte.

        text is sent as UTF-8, or as raw bytes when as_hex is set ("50 0A", "500a", "0x50,0x0a").
        eol is appended after it: none | lf | cr | crlf. The line is echoed into the pane's log
        as "# > ..." so the log shows what was sent next to what came back. This goes around
        the command queue on purpose - it is for poking the board - so it is refused while a
        flash owns the port.
        """
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": f"no pane {key}"}
        if self.flash.active and self.flash.pane == key:
            return {"ok": False, "error": f"{pane.spec.name} is being used to flash"}
        if eol not in self.SEND_EOL:
            return {"ok": False, "error": "eol must be none, lf, cr or crlf"}
        if as_hex:
            digits = re.sub(r"0x|[\s,:;_-]", "", text, flags=re.I)
            if not digits or len(digits) % 2 or re.search(r"[^0-9a-fA-F]", digits):
                return {"ok": False, "error": "hex needs whole bytes, e.g. 50 0A"}
            payload = bytes.fromhex(digits)
        else:
            payload = text.encode("utf-8")
        payload += self.SEND_EOL[eol]
        if not payload:
            return {"ok": False, "error": "nothing to send"}
        if len(payload) > 4096:
            return {"ok": False, "error": "at most 4096 bytes at a time"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"{pane.spec.name}: open the port first"}
        if not pane.worker.write(payload):
            return {"ok": False, "error": pane.worker.error or "write failed"}
        shown = payload.hex(" ") if as_hex else text
        self.note(key, f"# > {shown}{'' if as_hex else ' [' + eol.upper() + ']' if eol != 'none' else ''}")
        return {"ok": True, "sent": len(payload)}

    def pulse_reset(self, key: str) -> bool:
        """Assert RTS, then release it on a timer - a push button, not a toggle.

        The release is always scheduled, even if asserting failed: a reset line
        left held would keep the board in reset, which is the one state this
        button must never end in.

        Before the pulse the BOOT pin (DTR) is put where the *firmware* runs. A
        BOOT pin held in bootloader mode is the one way a reset can come up in
        the serial bootloader instead of the application, and then the board is
        not polling and the log looks like "it keeps resetting".
        """
        pane = self.panes.get(key)
        if pane is None:
            return False
        if not pane.worker.is_open:
            with self.lock:
                self.status = f"{pane.spec.name}: reset needs an open port"
            return False

        if pane.worker.dtr != self.boot_state:
            pane.worker.set_line("dtr", self.boot_state)
            self.note(
                key,
                "# BOOT (DTR) set to "
                f"{'asserted' if self.boot_state else 'released'} so the firmware runs",
            )

        if pane.worker.live_baud != pane.spec.baud:
            pane.worker.set_baud(pane.spec.baud)      # catch the 115200 boot banner cleanly
        pane.worker.set_line("rts", True)
        self.note(key, f"# reset pulsed ({int(RESET_PULSE_S * 1000)} ms)")
        threading.Timer(RESET_PULSE_S, self._release_reset, args=(key,)).start()
        with self.lock:
            self.status = f"{pane.spec.name}: reset pulsed"
            self._reset_at = (key, time.monotonic() + RESET_ATTRIBUTION_S)
        return True

    def _learn_boot_state(self, key: str) -> None:
        """The board came up in the bootloader: flip BOOT and reset once more.

        The flasher holds the BOOT pin one way to get the bootloader; which way
        is "released" depends on the board and the adapter. Rather than trust a
        comment, watch what actually came up after our own reset pulse.
        """
        with self.lock:
            pending = self._reset_at
            if pending is None or pending[0] != key or time.monotonic() > pending[1]:
                return          # not our reset, or the firmware came up fine
            self._reset_at = None          # one correction per reset
            self.boot_state = not self.boot_state
            learned = self.boot_state
        self.note(
            key,
            "# board came up in the serial bootloader - the BOOT pin was holding it there",
        )
        self.note(
            key,
            "# learned: DTR "
            f"{'asserted' if learned else 'released'} runs the firmware; resetting again",
        )
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return
        pane.worker.set_line("dtr", learned)
        threading.Timer(0.2, self._reset_once, args=(key, False)).start()

    def _release_reset(self, key: str) -> None:
        pane = self.panes.get(key)
        if pane is not None:
            pane.worker.set_line("rts", False)

    def _reset_once(self, key: str, attribute: bool) -> None:
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return
        if pane.worker.live_baud != pane.spec.baud:
            pane.worker.set_baud(pane.spec.baud)      # catch the 115200 boot banner cleanly
        pane.worker.set_line("rts", True)
        self.note(key, "# reset pulsed again")
        threading.Timer(RESET_PULSE_S, self._release_reset, args=(key,)).start()
        if attribute:
            with self.lock:
                self._reset_at = (key, time.monotonic() + RESET_ATTRIBUTION_S)

    # ── identity ────────────────────────────────────────────────────────────
    def next_tag_id(self) -> int:
        """The lowest free id at or above FIRST_TAG_ID."""
        with self.lock:
            used = set(self.tags)
        candidate = FIRST_TAG_ID
        while candidate in used:
            candidate += 1
        return candidate

    def assign_id(self, addr: int, hex_id: str | None = None) -> dict:
        """Give a tag a new wireless id (SM_OP_SET_ID), and move its record.

        One DATA frame over the hub port the console already has open - the same
        path images and firmware updates use, so nothing is reopened. The tag
        stores the id, reads it back and only then moves its radio address, so a
        successful ACK means the id will still be there after a reset.
        """
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}

        if hex_id in (None, ""):
            new = self.next_tag_id()
        else:
            try:
                new = int(str(hex_id).strip().replace("0x", ""), 16)
            except ValueError:
                return {"ok": False, "error": f"{hex_id!r} is not a hex id"}
        if new < 2:
            return {"ok": False, "error": "0 and 1 are reserved (1 is the hub)"}
        if new > 0xFFFF:
            return {"ok": False, "error": "node ids are 16 bits"}
        if new == addr:
            return {"ok": False, "error": f"{new:04X} is already that tag's id"}
        with self.lock:
            if new in self.tags:
                return {"ok": False, "error": f"{new:04X} is in use by another tag"}
        if new >= 0x10000:
            return {"ok": False, "error": "no free id left"}

        payload = bytes([SM_OP_SET_ID, new & 0xFF, new >> 8])
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        with self.lock:
            self.status = f"assigning {new:04X} to {addr:04X} ..."
        self.own.expect(new)                    # or the hub would ignore its first check-in
        with self.lock:
            start = self.panes[key].seq
        if not self._send_frame(key, addr, payload, cancel):
            with self.lock:
                self.status = f"{addr:04X} did not acknowledge the id change"
            return {"ok": False, "error": "the tag did not acknowledge"}

        # the ACK only says the frame arrived; the tag stores the record, reads it
        # back and only then moves its radio address. Wait for it to say so.
        answer = self._wait_line(key, RE_ID_RESULT, start, ID_CONFIRM_S)
        if answer is None:
            with self.lock:
                self.status = f"{addr:04X} did not confirm the id change"
            return {"ok": False,
                    "error": "the tag did not confirm - is it awake? see the Console log",
                    "old": f"{addr:04X}", "id": f"{new:04X}"}
        verdict = answer.group(1)
        if verdict.upper().startswith("FAILED"):
            with self.lock:
                self.status = f"{addr:04X} could not store {new:04X}"
            return {"ok": False,
                    "error": f"the tag could not store the id ({verdict}) - see the Console log",
                    "old": f"{addr:04X}", "id": f"{new:04X}"}

        self._rename_tag(addr, new)
        with self.lock:
            self.status = f"{addr:04X} is now {new:04X}"
            had_link = bool((self.tag_meta.get(new) or {}).get("nfc_url"))
        self._event("assign", f"{new:04X}", f"was {addr:04X}")
        if had_link:
            # its NFC link still ends in the old id: point it at the new one
            self.queue_nfc_link(new)
        return {"ok": True, "old": f"{addr:04X}", "id": f"{new:04X}"}

    # ── wireless firmware update ────────────────────────────────────────────
    def firmware_candidates(self) -> list[dict]:
        """The HEX files a tag could be updated with: Release/ newest first.

        Cached per (folder, dir_mtime_ns) with a short TTL so /api/poll doesn't
        glob Release/ and stat every file several times a second.
        """
        folder = REPO_ROOT / "Release"
        folder_str = str(folder)
        now = time.monotonic()
        try:
            dir_mtime = folder.stat().st_mtime_ns
        except OSError:
            with self._fw_lock:
                if self._fw_cache is not None and self._fw_cache[3]:
                    self._fw_rev += 1
                self._fw_cache = None
            return []
        with self._fw_lock:
            hit = self._fw_cache
            if hit is not None and hit[0] == folder_str and hit[1] == dir_mtime and now - hit[2] < FW_LIST_TTL_S:
                return hit[3]
        with self._fw_scan:
            with self._fw_lock:
                again = self._fw_cache
            if again is not hit and again is not None and again[:2] == (folder_str, dir_mtime):
                return again[3]                 # read while this one waited
            return self._scan_firmware(folder, dir_mtime)

    def _scan_firmware(self, folder: Path, dir_mtime: int) -> list[dict]:
        from . import firmware
        from .flasher import axsem_image

        now = time.monotonic()
        entries = []
        try:
            with os.scandir(folder) as it:
                for entry in it:
                    low = entry.name.lower()
                    if not low.endswith(".hex"):
                        continue
                    # AX8052 images, and Ganymede's (EFR32FG22, 24-bit OTA): the serial flasher leaves
                    # those to Simplicity Commander, but the radio can carry them
                    if not (axsem_image(entry.name) or low.startswith("shelfkit-ganymede")):
                        continue
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    entries.append((st.st_mtime, st.st_size, entry.name, Path(entry.path)))
        except OSError:
            entries = []
        entries.sort(key=lambda item: item[0], reverse=True)
        found = []
        for mtime, size, name, path in entries[:12]:
            board = firmware.file_board(path)
            found.append({
                "name": name,
                "path": str(path),
                "size": size,
                "at": round(mtime, 1),
                "ok": not name.count("-full-"),   # a bundle carries the bootloader
                "build": (firmware.file_info(path) or {}).get("text"),   # version+build stamped in it
                "board": board,                     # board id stamped in it (None = before ids)
                "board_name": firmware.board_name(board),
            })
        with self._fw_lock:
            old = self._fw_cache[3] if self._fw_cache is not None else None
            if found != old:
                self._fw_rev += 1
            self._fw_cache = (str(folder), dir_mtime, now, found)
        return found

    def _confirm_firmware(self, addr: int, reported_build: int) -> None:
        """The tag just told us what it runs. Settle any firmware job waiting on it:
        the build we sent means the flash took; anything else means it didn't."""
        with self.lock:
            for job in self.queue:
                if not (job["kind"] == "firmware" and job["addr"] == addr
                        and job["state"] == "confirming"):
                    continue
                expected = job["params"].get("build")
                if expected is None:
                    job["state"] = "done"      # no build recorded: treat delivery as success
                elif reported_build == expected:
                    job["state"] = "done"
                    self.note(self.hub_key(),
                              f"# {addr:04X} confirmed, running build {reported_build:04x}")
                else:
                    job["state"] = "failed"
                    job["error"] = (f"tag still reports build {reported_build:04x}, "
                                    f"not the sent {expected:04x} - the update did not take")
                    self.note(self.hub_key(),
                              f"# {addr:04X} reports build {reported_build:04x}, not the sent "
                              f"{expected:04x}: the update did not take (weak link?)")
                break

    def flash_firmware(self, addr: int, path: str) -> dict:
        """Stream a new application to a tag (SM_OP_FW_*), over the hub port.

        The tag stores it in its SPI flash, verifies the CRC and resets; the
        bootloader then programs it and clears the marker. Nothing is opened or
        closed here: it is the port the console already holds.
        """
        from . import firmware

        key = self.hub_key_for(addr)
        try:
            image, entry, payloads = firmware.prepare(Path(path), self._fw_chunk(addr, key))
        except firmware.ImageError as exc:
            return {"ok": False, "error": str(exc)}
        wrong = firmware.check_board(image, self._board_of(addr))
        if wrong:
            return {"ok": False, "error": wrong}
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}
        with self.lock:
            if self.sending:
                return {"ok": False, "error": "another transfer is running"}
            self.sending = True
            self.send_to = addr
            self.progress = ""
            self._cancel = threading.Event()
            self.status = f"flashing {Path(path).name} to {addr:04X} ..."
            cancel = self._cancel
        name = Path(path).name
        stamp = firmware.build_info(image)
        self._event("flash", f"{addr:04X}",
                    f"{name} ({len(image)} B" + (f", {stamp['text']}" if stamp else "") + ")")
        rssi = (self.tag_meta.get(addr) or {}).get("rssi")
        if rssi is not None and rssi < -88:
            self.note(key, f"# weak signal to {addr:04X} (rssi {rssi} dBm): the transfer may "
                           f"fail or be slow - move it closer to the hub if it does not take")
        threading.Thread(
            target=self._flash_worker,
            args=(key, addr, image, payloads, name, cancel, rssi),
            name="flash-firmware",
            daemon=True,
        ).start()
        return {"ok": True, "frames": len(payloads),
                "entry": f"{entry:04X}", "bytes": len(image),
                "transfer": "24-bit" if firmware.is_24bit(image) else "16-bit"}

    def _fw_chunk(self, addr: int, key: str) -> int:
        # a Ganymede image goes as BEGIN24/CHUNK24 (27-byte chunks on a 31-byte link)
        from . import firmware
        return firmware.SM_FW_CHUNK_BIG if self._big(addr, key) else firmware.SM_FW_CHUNK

    def _fw_ahead(self, addr: int, path: str) -> None:
        """Read a queued update now, not when its tag checks in and listens (firmware.prepare)."""
        from . import firmware
        try:
            firmware.prepare(Path(path), self._fw_chunk(addr, self.hub_key_for(addr)))
        except Exception:  # noqa: BLE001 - its own turn reports what is wrong with it
            pass

    def _flash_worker(self, key: str, addr: int, image: bytes, payloads: list[bytes], name: str,
                      cancel, rssi=None) -> None:
        from . import firmware

        weak = rssi is not None and rssi < -90      # a weak link drops frames: settle between them
        pace = 0.05 if weak else 0.0
        total = len(payloads)
        # BEGIN erases the whole update area first: Ganymede's W25Q80 takes ~45 ms a 4 KB
        # sector, ~0.7 s for 60 KB and ~2.7 s for the full 240 KB window
        settle = max(FLASH_ERASE_SETTLE_S, firmware.erase_s(image) + 0.2)
        ok = False
        up_before = self._tap_up.get(addr)
        try:
            if not self._ping_hub(key, cancel):
                self.note(key, "# hub did not answer P - right port, hub flashed?")
                return
            self._unarm_all(keep=addr)      # the hub is tied up for a while: see _unarm_all
            self.tagkeys.firmware(addr, image)
            # Batched like an image (B lines of BATCH_FRAMES): the tag erases every sector at
            # BEGIN and acknowledges a chunk before it writes it (~1-3 ms for 28 bytes), so
            # chunks can follow back to back. Halves an update's time on the hub and the
            # tag's receiver time (Documentation/parallel-push-investigation.md, option 1).
            # BEGIN still goes alone, followed by the erase settle.
            step = self._step_for(key)
            if self._big(addr, key):
                step = 32       # windows of up to 8 big frames, see _send_window
            elif weak:
                step = 1
            self.note(key, f"# firmware {name}: {len(image)} B, {total} frames -> {addr:04X}"
                      + (f", {step} per command" if step > 1 else "")
                      + (" (weak signal, paced)" if weak else ""))
            started = time.time()
            index = 0
            while index < len(payloads):
                group = payloads[index:index + (1 if index == 0 else step)]
                if cancel.is_set():
                    self.note(key, f"# cancelled at frame {index + 1}/{total}")
                    return
                # A tag that is storing an update never polls: its poll timer steps aside
                # while the transfer runs. A poll from it now means it restarted (a weak
                # battery resets it during the flash erase) or gave the update up, and it
                # still acknowledges every frame at the link level while throwing the
                # data away. Carrying on ended with "has the new firmware" for a tag
                # that stayed on its old one.
                with self.lock:
                    polled = self.tag_seen.get(addr, 0.0) > started + FLASH_POLL_GRACE_S
                if polled:
                    self.transfer_error = self._why_polled(addr, up_before)
                    self.note(key, f"# {addr:04X} polled at frame {index + 1}/{total}, so the rest "
                                   f"would be thrown away. Stopped: {self.transfer_error}")
                    return
                sent_ok = (self._send_frame(key, addr, group[0], cancel) if len(group) == 1
                           else self._send_batch(key, addr, group, cancel))
                if not sent_ok:
                    if cancel.is_set():
                        self.note(key, f"# cancelled at frame {index + 1}/{total}")
                    else:
                        self.transfer_error = f"it stopped answering at frame {index + 1}/{total} ({self.last_answer})"
                        self.note(key, f"# gave up at frame {index + 1}/{total} "
                                       f"(last hub answer: {self.last_answer}) - the part "
                                       f"already in the tag is kept for a resume")
                    return
                before = index
                index += len(group)
                with self.lock:
                    self.progress = f"{index}/{total}"
                if before == 0:
                    # BEGIN makes the tag erase its flash: give it room before
                    # the first chunk, else that frame just needs a retry
                    cancel.wait(settle)
                elif weak:
                    cancel.wait(pace)
                if index // 100 != before // 100:
                    self.note(key, f"# frame {index}/{total}")
            ok = True
            self.note(key, f"# {addr:04X} got every frame - it confirms when it reports "
                           "the new version after the reset")
        except Exception as exc:  # noqa: BLE001 - never leave the bar stuck
            self.note(key, f"# flash error: {exc}")
            self._event("error", f"{addr:04X}", str(exc)[:120])
        finally:
            with self.lock:
                self.transfer_result = ok
                self.sending = False
                self.send_to = None
                self.progress = ""
                self.status = ("firmware delivered - the tag confirms when it reports "
                               "the new version" if ok
                               else "firmware not sent - see the log")
                more = any(j["addr"] == addr and j["state"] == "pending" for j in self.queue)
            if ok and not more:
                self._unarm(addr)               # drop any pre-arm a retry left behind
            self._event("ok" if ok else "fail", f"{addr:04X}", name)

    def _why_polled(self, addr: int, before: tuple[int, float] | None) -> str:
        """Why a tag checked in halfway its update. Its uptime tells a restart (a weak battery)
        from an update it gave up because too little of it arrived."""
        with self.lock:
            now, rssi = self._tap_up.get(addr), (self.tag_meta.get(addr) or {}).get("rssi")
        heard = f" ({rssi} dBm)" if rssi is not None else ""
        if before is None or now is None or now[1] <= before[1]:
            return f"it restarted or gave the update up. Check its battery and its signal{heard}"
        expected = (before[0] + now[1] - before[1]) % 65536         # the tag sends 16 bits
        if min((now[0] - expected) % 65536, (expected - now[0]) % 65536) <= 60:
            return f"it gave the update up, too little of it arrived. Weak signal{heard}: move it or a hub closer"
        return "it restarted. Check its battery"

    # ── multicast firmware update (1.1.0-63, shelfmsg.h SM_OP_MC_*) ──────────
    MC_GROUP = 1
    MC_LEAD_S = 60.0            # slack past the slowest target's poll interval
    MC_MAX_DELAY_S = 6500.0     # JOIN carries the delay in 0.1 s, 16 bits

    def mc_supported(self, addr: int) -> tuple[bool, str | None]:
        have = self._fw_tuple(addr)
        if have is None:
            return False, "its firmware version is not known yet"
        if have < BIG_MIN_FW:
            return False, "it runs firmware older than 1.1.0-63"
        return True, None

    def mc_update(self, addrs, path: str) -> dict:
        """Send one firmware image to several tags at once.

        Each tag is told at its next check-in (JOIN, a queued job) when the broadcast
        starts and how long to listen; it erases its update area and sleeps. At that time
        the hub sends every chunk once to the group address, nobody acknowledges. Then
        each tag is asked at its next check-in which chunks it missed (STATUS -> MISS),
        gets those one by one, and FW_END: it checks the CRC and installs the update.
        """
        from . import firmware

        if getattr(self, "_mc", None) and self._mc.get("state") not in ("done", "failed"):
            return {"ok": False, "error": "a multicast update is already running"}
        try:
            image, _entry = firmware.check_image(Path(path))
        except firmware.ImageError as exc:
            return {"ok": False, "error": str(exc)}
        if firmware.is_24bit(image):
            return {"ok": False, "error": "multicast carries 16-bit (Europa) updates only: "
                                          "update Ganymede tags one at a time"}
        wanted = []
        for value in addrs or []:
            try:
                wanted.append(int(value, 16) if isinstance(value, str) else int(value))
            except (TypeError, ValueError):
                continue
        # one broadcast comes from one hub: the first of the tags' hubs that can do it
        hubs = list(dict.fromkeys(self.hub_key_for(a) for a in wanted)) or [self.hub_key()]
        key = next((k for k in hubs
                    if self.hub_capabilities(probe=True, key=k).get("mc")), None)
        if key is None:
            return {"ok": False, "error": "the hub firmware cannot multicast (needs 1.1.0-63)"}
        targets, skipped = [], []
        for addr in wanted:
            ok, why = self.mc_supported(addr)
            if ok and self.hub_key_for(addr) != key:
                ok, why = False, "it is on another hub than the rest"
            if ok:
                why = firmware.check_board(image, self._board_of(addr))
                ok = why is None
            (targets.append(addr) if ok else skipped.append(f"{addr:04X}: {why}"))
        if not targets:
            return {"ok": False, "error": "no tag can take a multicast update",
                    "skipped": skipped}
        csize = firmware.SM_FW_CHUNK_BIG
        payloads = list(firmware.frames(image, csize))
        chunks = payloads[1:-1]
        profile = self._hub_radio(key)
        # the broadcast itself, with the hub's gaps, twice over for safety
        send_s = sum(hubhost.air_s(len(c) + hubhost.W_HDR, profile) + 0.02 for c in chunks)
        window = int(min(255, max(30, 2 * send_s + 20)))
        slowest = max(((self.tag_meta.get(a) or {}).get("poll_s") or POLL_DEFAULT_S)
                      for a in targets)
        delay = min(self.MC_MAX_DELAY_S, slowest + self.MC_LEAD_S)
        start_at = time.time() + delay
        self._mc = {
            "state": "joining", "key": key, "name": Path(path).name, "image": image, "csize": csize,
            "chunks": chunks, "end": payloads[-1], "crc": firmware.crc16(image),
            "group": self.MC_GROUP, "start_at": start_at, "window_s": window,
            "targets": {f"{a:04X}": "waiting" for a in targets}, "skipped": skipped,
            "cancel": threading.Event(),
        }
        for addr in targets:
            self.enqueue("mcjoin", addr, f"multicast update {Path(path).name}: join")
        threading.Thread(target=self._mc_worker, name="mc-update", daemon=True).start()
        self._event("flash", None, f"multicast {Path(path).name} to {len(targets)} tag(s) "
                    f"in {int(delay)} s, window {window} s")
        return {"ok": True, "targets": [f"{a:04X}" for a in targets], "skipped": skipped,
                "start_in_s": int(delay), "window_s": window, "chunks": len(chunks)}

    def mc_state(self) -> dict | None:
        mc = getattr(self, "_mc", None)
        if not mc:
            return None
        return {"state": mc["state"], "name": mc["name"], "targets": dict(mc["targets"]),
                "skipped": list(mc["skipped"]), "window_s": mc["window_s"],
                "start_in_s": max(0, int(mc["start_at"] - time.time())),
                "chunks": len(mc["chunks"])}

    def mc_cancel(self) -> dict:
        mc = getattr(self, "_mc", None)
        if not mc or mc["state"] in ("done", "failed"):
            return {"ok": False, "error": "no multicast update is running"}
        mc["cancel"].set()
        mc["state"] = "failed"
        with self.lock:
            for job in self.queue:
                if job["state"] == "pending" and job["kind"] in ("mcjoin", "mcrepair"):
                    job["state"] = "cancelled"
        return {"ok": True}

    def _mc_join(self, addr: int) -> dict:
        mc = getattr(self, "_mc", None)
        hex_code = f"{addr:04X}"
        if not mc or mc["state"] != "joining" or hex_code not in mc["targets"]:
            return {"ok": False, "error": "no multicast update is waiting for this tag"}
        delay_ds = int((mc["start_at"] - time.time()) * 10)
        if delay_ds < 50:
            mc["targets"][hex_code] = "missed"
            return {"ok": False, "error": "it checked in too late for the broadcast: "
                                          "send it the firmware on its own"}
        image = mc["image"]
        frame = bytes([SM_OP_MC_JOIN, mc["group"], delay_ds & 0xFF, delay_ds >> 8,
                       mc["window_s"], len(image) & 0xFF, len(image) >> 8,
                       mc["crc"] & 0xFF, mc["crc"] >> 8, mc["csize"]])
        key = self.hub_key_for(addr)
        if key != mc["key"]:
            mc["targets"][hex_code] = "missed"
            return {"ok": False, "error": "it moved to another hub than the one that broadcasts: "
                                          "send it the firmware on its own"}
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        if not self._send_frame(key, addr, frame, cancel):
            return {"ok": False, "error": "the tag did not acknowledge the join"}
        mc["targets"][hex_code] = "joined"
        self.note(key, f"# {hex_code} joined the multicast update, listens in {delay_ds / 10:.0f} s")
        return {"ok": True}

    def _mc_worker(self) -> None:
        mc = self._mc
        cancel = mc["cancel"]
        key = mc["key"]
        if cancel.wait(max(0.0, mc["start_at"] - time.time()) + 1.0):
            return
        joined = [h for h, st in mc["targets"].items() if st == "joined"]
        with self.lock:
            for job in self.queue:          # too late now: the broadcast is starting
                if job["state"] == "pending" and job["kind"] == "mcjoin":
                    job["state"] = "failed"
                    job["error"] = "checked in after the broadcast started"
            for h, st in mc["targets"].items():
                if st == "waiting":
                    mc["targets"][h] = "missed"
        if not joined:
            mc["state"] = "failed"
            self.note(key, "# multicast: no tag joined, nothing sent")
            return
        # the hub must be free: wait out a transfer that is still running (the tags listen
        # for the whole window, which has slack for this)
        end = time.time() + mc["window_s"] / 2
        while True:
            with self.lock:
                if not self.sending:
                    self.sending = True
                    self.send_to = SM_MC_ADDR(mc["group"])
                    self.status = f"multicast {mc['name']} to {len(joined)} tag(s) ..."
                    break
            if time.time() > end or cancel.wait(0.5):
                mc["state"] = "failed"
                self.note(key, "# multicast: the hub stayed busy, broadcast not sent")
                return
        mc["state"] = "sending"
        group_addr = SM_MC_ADDR(mc["group"])
        sent = 0
        try:
            chunks = mc["chunks"]
            pos = 0
            win = 0
            while pos < len(chunks) and not cancel.is_set():
                group = hubhost.batch_groups(chunks[pos:], extra=hubhost.W_HDR)[0]
                win = (win + 1) & 0xFF
                if self._mc_line(key, group_addr, group, win):
                    sent += len(group)
                pos += len(group)
                with self.lock:
                    self.progress = f"{pos}/{len(chunks)}"
            for _ in range(2):              # DONE: back to polling (the window would do it too)
                win = (win + 1) & 0xFF
                self._mc_line(key, group_addr, [bytes([SM_OP_MC_DONE])], win)
        finally:
            with self.lock:
                self.sending = False
                self.send_to = None
                self.progress = ""
                self.status = f"multicast sent ({sent}/{len(mc['chunks'])} chunks)"
        self.note(key, f"# multicast: {sent}/{len(mc['chunks'])} chunks broadcast, "
                       f"asking {len(joined)} tag(s) for what they missed")
        mc["state"] = "repairing"
        for hex_code in joined:
            mc["targets"][hex_code] = "repair"
            self.enqueue("mcrepair", int(hex_code, 16), f"multicast update {mc['name']}: repair")

    def _mc_line(self, key: str, group_addr: int, frames: list, win: int) -> bool:
        pane = self.panes[key]
        line = (hubhost.build_window_line("M", group_addr, frames, win, any_order=True)
                + "\n").encode("ascii")
        for _ in range(3):
            with self.lock:
                start = pane.seq
            if not pane.worker.write(line):
                return False
            match = self._wait_line(key, hubhost.RE_SENT, start, hubhost.CMD_TIMEOUT_S)
            if match is not None and int(match.group(1), 16) == group_addr \
                    and match.group(2) == "ok":
                self._air_for([bytes(hubhost.W_HDR) + bytes(f) for f in frames], 1, key)
                return True
            time.sleep(0.3)
        return False

    def _mc_repair(self, addr: int) -> dict:
        mc = getattr(self, "_mc", None)
        hex_code = f"{addr:04X}"
        if not mc or hex_code not in mc["targets"]:
            return {"ok": False, "error": "no multicast update for this tag"}
        key = self.hub_key_for(addr)
        pane = self.panes[key]
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        pattern = re.compile(rf"^DATA src={hex_code}\b.*\bmiss=([0-9a-fA-F]*)", re.I)
        with self.lock:
            start = pane.seq
        if not self._send_frame(key, addr, bytes([SM_OP_MC_STATUS]), cancel):
            return {"ok": False, "error": "the tag did not acknowledge STATUS"}
        match = self._wait_line(key, pattern, start, 5.0)
        if match is None:
            return {"ok": False, "error": "no MISS report from the tag"}
        report = bytes.fromhex(match.group(1))
        count = report[0] | (report[1] << 8) if len(report) >= 3 else 0
        if count == 0 or count != len(mc["chunks"]):
            mc["targets"][hex_code] = "lost"
            return {"ok": False, "error": "the tag holds no multicast data (it missed the "
                                          "join or restarted): send it the firmware on its own"}
        bitmap = report[3:]
        missing = [i for i in range(count) if i // 8 < len(bitmap) and bitmap[i // 8] >> (i % 8) & 1]
        self.note(key, f"# {hex_code}: {count - len(missing)}/{count} chunks from the broadcast, "
                       f"{len(missing)} to repair")
        frames = [mc["chunks"][i] for i in missing] + [mc["end"]]
        self.tagkeys.firmware(addr, mc["image"])
        if not self._send_batch(key, addr, frames, cancel, 60.0):
            mc["targets"][hex_code] = "repair failed"
            return {"ok": False, "error": f"repair stopped ({self.last_answer})"}
        mc["targets"][hex_code] = "installed"
        if all(st in ("installed", "missed", "lost", "repair failed")
               for st in mc["targets"].values()):
            mc["state"] = "done"
        self._event("ok", hex_code, f"multicast {mc['name']}: {len(missing)} repaired, installing")
        return {"ok": True}

    # ── forgetting tags ─────────────────────────────────────────────────────
    def forget_tags(self, addrs, not_seen_for: float | None = None) -> dict:
        """Delete tags from the server: selected ones, or everything silent for a while.

        Only the server's own bookkeeping goes: aliases, notes, map positions,
        counters, the last frame and the log lines about that id. Nothing is sent
        to the tag. It keeps its wireless id; at its next check-in it is one of the tags
        nearby that are not ours (own_tags.py), or, with an older hub, simply back.
        """
        with self.lock:
            now = time.time()
            targets: set[int] = set()
            for value in addrs or []:
                try:
                    targets.add(int(value, 16) if isinstance(value, str) else int(value))
                except (TypeError, ValueError):
                    continue
            if not_seen_for is not None:
                for addr in list(self.tags):
                    seen = self.tag_seen.get(addr)
                    # a tag set to check in every 2 h is not "silent" after 15 minutes:
                    # give it two of its own intervals before it counts
                    own = (self.tag_meta.get(addr) or {}).get("poll_s") or 0
                    limit = max(float(not_seen_for), 2.1 * own + 30.0)
                    if seen is None or now - seen >= limit:
                        targets.add(addr)
            # never pull the rug out from under a transfer, and only report ids
            # that really were known ("forgot 1" for an unknown id would be a lie)
            for addr in list(targets):
                if self.sending and self.send_to == addr:
                    targets.discard(addr)
            targets &= set(self.tags)
            prefs_changed = False
            for addr in targets:
                self.tags.pop(addr, None)
                self.tag_seen.pop(addr, None)
                self.tag_push.pop(addr, None)
                self.tag_shown.pop(addr, None)
                self.partial.forget(addr)
                self.tag_meta.pop(addr, None)
                self.tag_hub.pop(addr, None)
                self._tag_hub_at.pop(addr, None)
                if self.prefs["tag_poll_delay_s"].pop(f"{addr:04X}", None) is not None:
                    prefs_changed = True
            hexes = sorted(f"{addr:04X}" for addr in targets)

        if prefs_changed:
            self._save_setting(prefs_mod.SETTING_KEY, dict(self.prefs))
        if hexes and self.store is not None:
            self.store.forget_tags(hexes)
        if hexes and self.inkhost is not None:
            self.inkhost.forget_tags(hexes)
        if hexes:
            self.own.forgotten(targets)
            self.own.sync_soon()                # its hub stops answering it, too
            shown = ", ".join(hexes[:6]) + (f" +{len(hexes) - 6}" if len(hexes) > 6 else "")
            self._event("forget", None, f"{len(hexes)} tag(s): {shown}")
            with self.lock:
                self.status = f"forgot {len(hexes)} tag(s)"
        return {"forgot": len(hexes), "hexes": hexes}

    @staticmethod
    def _no_caps(key: str) -> dict:
        return {"key": key, "banner": None, **{flag: None for flag in HUB_FLAGS}}

    @staticmethod
    def _read_banner(key: str, line: str) -> dict:
        """A hub's start-up line, read out."""
        caps: dict = {"key": key, "banner": line.strip()}
        for flag in HUB_FLAGS:
            caps[flag] = f"{flag}=1" in line
        # radio=<digits> is an Axsem hub's profile; the others name their chip and channel
        for name, pattern, base in (("radio", RE_HUB_RADIO, 10), ("channel", RE_HUB_CHANNEL, 10),
                                    ("fastbaud", RE_HUB_FASTBAUD, 10), ("board", RE_HUB_BOARD, 16)):
            match = pattern.search(line)
            caps[name] = int(match.group(1), base) if match else None
        match = RE_HUB_RADIO_NAME.search(line)
        caps["radio_name"] = match.group(1) if match else None
        match = RE_HUB_BAND.search(line)
        caps["band"] = match.group(1).lower() if match else "eu"
        caps["band_set"] = match is not None        # it can be told to change bands
        match = RE_HUB_PANEL.search(line)
        caps["panel"] = match.group(1) if match else None
        caps["board_name"] = firmware_board_name(caps["board"])
        return caps

    def _scan_caps(self, pane) -> dict:
        return dict(self.pane_caps.get(pane.key) or self._no_caps(pane.key))

    def hub_capabilities(self, probe: bool = False, key: str | None = None) -> dict:
        """What the hub on pane `key` (default: the primary one) can do, from its boot banner.

        A hub prints `*** ShelfKit hub, node 0001 net 5a dump=1` when it can forward
        tag DATA payloads, which the flash read-back needs. Without that marker a
        read will relay frames but drop their bytes, so the page says so up front
        instead of failing mysteriously.
        """
        key = key or self.hub_key()
        pane = self.panes.get(key)
        if pane is None:
            return self._no_caps(key)
        caps = self._scan_caps(pane)
        if caps["banner"] is None and probe:
            # The banner is printed once, at boot. If the server started later it
            # is not in the log, so ask the hub to say it again. This is why an
            # otherwise capable hub reported "does not batch".
            with self.lock:
                start = pane.seq
            if pane.worker.write(b"V\n"):
                # the banner itself, not just any line: a tag's poll may come in before it
                self._wait_line(key, RE_VERSION_ANSWER, start, 1.5)
            caps = self._scan_caps(pane)
        return caps

    # ── flash read-back ─────────────────────────────────────────────────────
    def read_flash(self, addr: int, start: int = 0, length: int = 0x3000) -> dict:
        """Read a range of a tag's SPI flash back over the radio.

        The tag serves one page at a time; each reply frame appears in the hub
        pane's log as `flash=<hex>`, so the bytes are collected from there. Runs
        in a worker: a page takes a few seconds and the page keeps polling.
        """
        from . import flashdump

        limit = flashdump.flash_size(self._board_of(addr), DUMP_MAX)
        if length <= 0 or length > limit or start < 0 or start + length > limit:
            return {"ok": False, "error": f"range 0x{start:X}+{length} is outside the flash"}
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}
        with self.lock:
            if self.sending:
                return {"ok": False, "error": "a transfer is running"}
            if self.dump.get("active"):
                return {"ok": False, "error": "a read-back is already running"}
            self.dump = {"active": True, "id": f"{addr:04X}", "start": start,
                         "length": length, "have": 0, "summary": [], "error": None}
            cancel = threading.Event()
            self._dump_cancel = cancel
            self.status = f"reading 0x{start:04X}..0x{start + length - 1:04X} from {addr:04X}"
        self._event("dump", f"{addr:04X}", f"0x{start:04X}+{length}")
        threading.Thread(target=self._dump_worker,
                         args=(key, addr, start, length, cancel),
                         name="flash-read", daemon=True).start()
        return {"ok": True, "start": start, "length": length}

    def _dump_worker(self, key: str, addr: int, start: int, length: int, cancel) -> None:
        from . import flashdump

        pane = self.panes[key]
        lines: list[str] = []
        have: dict[int, bytes] = {}
        error = None
        try:
            if not self._ping_hub(key, cancel):
                error = "the hub did not answer P"
                return
            for page in range(start, start + length, flashdump.PAGE):
                if cancel.is_set():
                    error = "cancelled"
                    return
                want = min(flashdump.PAGE, start + length - page)
                with self.lock:
                    from_seq = pane.seq
                if not self._send_frame(key, addr,
                                        flashdump.request_payload(page, want), cancel):
                    error = f"{addr:04X} did not acknowledge the request for 0x{page:04X}"
                    return
                deadline = time.monotonic() + DUMP_PAGE_TIMEOUT_S + want / 512.0
                got = 0
                relays = 0             # DATA frames from the tag that carried no dump
                while time.monotonic() < deadline and got < want:
                    with self.lock:
                        fresh = [entry for entry in pane.log if entry[0] > from_seq]
                    for seq, _arrival, _stamp, line in fresh:
                        lines.append(line)
                        parsed = flashdump.parse_line(line)
                        if parsed and page <= parsed[1] < page + want:
                            if parsed[1] not in have:
                                have[parsed[1]] = parsed[2]
                                got += len(parsed[2])
                            continue
                        if re.search(rf"DATA src={addr:04x}\b", line):
                            relays += 1
                    if fresh:
                        from_seq = fresh[-1][0]
                    with self.lock:
                        self.dump["have"] = sum(len(chunk) for chunk in have.values())
                    if got < want and not got and relays >= 5:
                        # the tag answered, the hub printed its frame, but the bytes
                        # never made it into the log: an older hub firmware
                        error = ("the hub is dropping the payload - flash the hub with this "
                                 "build: its banner must end in dump=1 and its DATA "
                                 "lines in flash=...")
                        return
                    if got < want:
                        time.sleep(0.05)
                if got < want:
                    error = f"page 0x{page:04X} did not arrive complete ({got}/{want} B)"
                    return
        except Exception as exc:  # noqa: BLE001 - a read must not kill the worker
            error = f"{type(exc).__name__}: {exc}"
        finally:
            data = flashdump.assemble(lines, length, start)
            frames = sum(1 for line in lines if flashdump.parse_line(line))
            # an empty buffer describes nothing: saying "identity: blank" for a read
            # that received no bytes would be a lie, and a harmful one here
            notes = flashdump.summary(data, start, frames) if frames else []
            received = sum(1 for value in data if value != 0xFF)
            result = {"active": False, "ok": error is None, "id": f"{addr:04X}",
                      "start": start, "length": length, "frames": frames,
                      "received": received, "summary": notes, "error": error}
            if frames:                 # a partial dump is still worth keeping
                folder = REPO_ROOT / "ShelfKit-Server" / "data" / "dumps"
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
                    base = folder / f"flash-{addr:04X}-{stamp}"
                    base.with_suffix(".bin").write_bytes(bytes(data))
                    base.with_suffix(".txt").write_text(
                        flashdump.hexdump(bytes(data), start), encoding="utf-8")
                    result.update({"bin": base.with_suffix(".bin").name,
                                   "txt": base.with_suffix(".txt").name,
                                   "bin_path": str(base.with_suffix(".bin")),
                                   "txt_path": str(base.with_suffix(".txt"))})
                except OSError as exc:
                    result["error"] = f"saved in memory only: {exc}"
            with self.lock:
                self.transfer_result = error is None
                self.dump = result
                self.status = (f"read 0x{start:04X}+{length} from {addr:04X}" if error is None
                               else f"read failed: {error}")
            self._event("ok" if error is None else "fail", f"{addr:04X}", "flash read")

    def dump_file(self, kind: str) -> Path | None:
        """The last read-back's .bin or .txt, for the download links."""
        with self.lock:
            path = self.dump.get(f"{kind}_path")
        return Path(path) if path else None

    def service_image(self, addr: int, note: str | None = None,
                      alias: str | None = None, staged=None) -> dict:
        """Draw this tag's service label and push it over the air.

        The label carries what a tag in hand needs to be identified: the node id,
        the alias and a note (the tag's stored note unless one is given). It is
        generated at panel size, so it is rendered with fit=stretch and
        dither=threshold - dithering text makes it illegible - and pushed through
        the same wireless path as any other image. The hub port is the only serial
        link involved, and the tag needs nothing plugged in.
        """
        from . import service_image

        with self.lock:
            meta = self.tag_meta.get(addr) or {}
            used_alias = alias if alias is not None else meta.get("alias")
            used_note = note if note is not None else meta.get("notes")
            now = time.time()
            fw, vdd = self._fw_of(addr, now), self._vdd_of(addr, now)
            label = self._service_label_args(addr)
        used_note = (used_note or "").strip()

        path = REPO_ROOT / "ShelfKit-Server" / "data" / "service" / f"service-{addr:04X}.png"
        try:
            service_image.write(path, addr, used_alias, used_note, fw=fw, battery=vdd, **label)
        except Exception as exc:  # noqa: BLE001 - Pillow or font trouble
            return {"ok": False, "error": f"cannot draw the label: {exc}"}

        if not self.send(addr, fit="stretch", dither="threshold",
                         image_path=str(path), staged=staged):
            return {"ok": False, "error": self.status, "image": str(path)}
        return {"ok": True, "id": f"{addr:04X}", "alias": used_alias,
                "note": used_note, "image": str(path)}

    PAINT_MAX = 16 * 1024 * 1024
    UPLOAD_MAX = PAINT_MAX
    IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff")

    @staticmethod
    def _image_folder(where: str = "") -> Path:
        base = Path(where).expanduser() if where else (
            REPO_ROOT / "ShelfKit-Server" / "data" / "paint")
        try:
            return base.resolve()
        except OSError:
            return base

    def list_images(self, where: str = "") -> dict:
        """Image files in the server's picture folder, newest first (the Paint list)."""
        folder = self._image_folder(where)
        if not folder.is_dir():
            if where:
                return {"ok": False, "error": f"{where} is not a folder"}
            return {"ok": True, "dir": str(folder), "files": []}
        files = []
        for path in folder.iterdir():
            if not path.is_file() or path.suffix.lower() not in self.IMAGE_SUFFIXES:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            files.append({"name": path.name, "path": str(path), "size": stat.st_size,
                          "at": round(stat.st_mtime, 1)})
        files.sort(key=lambda row: (row["at"], row["name"]), reverse=True)
        return {"ok": True, "dir": str(folder), "files": files[:100]}

    def upload_image(self, name: str, data: str, where: str = "") -> dict:
        """Save a base64 image into the picture folder (the Paint dialog's Upload)."""
        folder = self._image_folder(where)
        if not folder.is_dir():
            try:
                if not where:
                    folder.mkdir(parents=True, exist_ok=True)
                else:
                    raise OSError
            except OSError:
                return {"ok": False, "error": f"{where or 'the image folder'} is not a folder"}
        safe = Path(name).name
        if not safe or Path(safe).suffix.lower() not in self.IMAGE_SUFFIXES:
            return {"ok": False, "error": f"{name or 'that file'} is not an image"}
        try:
            raw = base64.b64decode(data.encode("ascii"), validate=True)
        except (ValueError, UnicodeEncodeError, base64.binascii.Error):
            return {"ok": False, "error": "the file data is not base64"}
        if not raw:
            return {"ok": False, "error": "the file is empty"}
        if len(raw) > self.UPLOAD_MAX:
            return {"ok": False,
                    "error": f"the image is {len(raw) // 1024} kB, the upload limit is "
                             f"{self.UPLOAD_MAX // 1024 // 1024} MB"}
        try:
            path = folder / safe
            path.write_bytes(raw)
        except OSError as exc:
            return {"ok": False, "error": f"couldn't save {safe}: {exc}"}
        with self.lock:
            self.status = f"uploaded {safe}"
        return {"ok": True, "path": str(path)}

    def delete_image(self, path: str) -> dict:
        """Delete one image file from the picture folder; nothing else is deletable."""
        candidate = Path(path).expanduser()
        if candidate.suffix.lower() not in self.IMAGE_SUFFIXES:
            return {"ok": False, "error": "only image files can be deleted here"}
        if not candidate.is_file():
            return {"ok": False, "missing": True, "error": "that file is not there anymore"}
        try:
            candidate.unlink()
        except OSError as exc:
            return {"ok": False, "error": f"cannot delete {candidate.name}: {exc}"}
        with self.lock:
            self.status = f"deleted {candidate.name}"
        return {"ok": True}

    def paint_image(self, addr: int, data: str = "", path: str | None = None) -> dict:
        """Queue a painted or uploaded image for one tag (the Paint dialog).

        The browser canvas exports a 152x296 PNG at the panel's own size, so it is
        staged with fit=stretch and dither=threshold: what was painted is what is
        shown. `path` selects an image already in the picture folder instead.
        """
        if addr not in self.tags:
            return {"ok": False, "error": f"unknown tag {addr:04X}"}
        if path:
            candidate = Path(path).expanduser()
            if candidate.suffix.lower() not in self.IMAGE_SUFFIXES:
                return {"ok": False, "error": "that file is not an image"}
            if not candidate.is_file():
                return {"ok": False, "error": "that image file is not there anymore"}
            result = self.enqueue("image", addr, f"painted {addr:04X}", path=str(candidate),
                                  fit="stretch", dither="threshold")
            if not result.get("ok"):
                return result
            return {"ok": True, "path": str(candidate), "queued": result["queued"],
                    "addr": result["addr"], "label": result["label"]}
        if not data or len(data) > (self.PAINT_MAX * 4) // 3 + 8:
            return {"ok": False, "error": "the painted image is too large"}
        try:
            raw = base64.b64decode(data, validate=True)
        except (ValueError, base64.binascii.Error):
            return {"ok": False, "error": "the painted image is not valid base64"}
        if len(raw) > self.PAINT_MAX or not raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return {"ok": False, "error": "the painted image is not a PNG"}

        folder = self._image_folder()
        try:
            folder.mkdir(parents=True, exist_ok=True)
            name = f"paint-{addr:04X}-{datetime.now().strftime('%Y%m%d-%H%M%S-%f')}.png"
            image_path = folder / name
            image_path.write_bytes(raw)
            cutoff = time.time() - 7 * 86400
            for old in folder.iterdir():
                try:
                    if old.is_file() and old.stat().st_mtime < cutoff:
                        old.unlink()
                except OSError:
                    pass
        except OSError as exc:
            return {"ok": False, "error": f"cannot save the painting: {exc}"}

        result = self.enqueue("image", addr, f"painted {addr:04X}", path=str(image_path),
                              fit="stretch", dither="threshold")
        if not result.get("ok"):
            return result
        return {"ok": True, "path": str(image_path), "queued": result["queued"],
                "addr": result["addr"], "label": result["label"]}

    def factory_reset(self, addr: int) -> dict:
        """Wipe a tag's flash and let it come back as a new tag (SM_OP_WIPE).

        Useful when a tag carries an identity that should never have existed: it
        erases the identity record, the pending update marker and the image
        window, resets, and then generates a fresh random id. The server's row for
        the old id is dropped, because that id will not be heard again.
        """
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}
        if self.sending and self.send_to == addr:
            return {"ok": False, "error": "a transfer to that tag is running"}
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        with self.lock:
            self.status = f"factory resetting {addr:04X} ..."
        with self.lock:
            start = self.panes[key].seq
        if not self._send_frame(key, addr, bytes([SM_OP_WIPE]), cancel):
            return {"ok": False, "error": "the tag did not acknowledge"}
        if self._wait_line(key, RE_WIPED, start, ID_CONFIRM_S) is None:
            return {"ok": False, "error": "the tag did not confirm the reset - see the Console log"}
        self.tagkeys.wiped(addr)                # its key went with the rest
        # the row goes first: forgetting a tag also drops its log lines, and the
        # record of the wipe itself should survive that
        self.forget_tags([addr])
        self._event("wipe", f"{addr:04X}", "factory reset")
        with self.lock:
            self.status = f"{addr:04X} wiped, it will come back with a new id"
        return {"ok": True, "old": f"{addr:04X}"}

    def set_poll_interval(self, addr: int, seconds) -> dict:
        """Tell a tag how often to check in when idle (SM_OP_SET_POLL).

        One DATA frame, like an id change. The tag writes the interval to the
        configuration sector of its SPI flash, reads it back and uses it from its next
        check-in on - and after every reset. The link-layer ACK is the confirmation:
        the tag's own log is not visible from here.
        """
        try:
            seconds = int(seconds)
        except (TypeError, ValueError):
            return {"ok": False, "error": "the interval must be a number of seconds"}
        if seconds not in POLL_INTERVALS_S:
            return {"ok": False, "error": f"{seconds} s is not one of the offered intervals"}
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        with self.lock:
            self.status = f"setting {addr:04X} to check in every {seconds} s ..."
        payload = bytes([SM_OP_SET_POLL, seconds & 0xFF, seconds >> 8])
        if not self._send_frame(key, addr, payload, cancel):
            with self.lock:
                self.status = f"{addr:04X} did not acknowledge the new interval"
            return {"ok": False, "error": "the tag did not acknowledge"}
        hex_code = f"{addr:04X}"
        with self.lock:
            meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                   "row": None, "col": None})
            meta["poll_s"] = seconds
            self.status = f"{hex_code} now checks in every {seconds} s"
        if self.store is not None:
            self.store.update_tag(hex_code, poll_s=seconds)
        self._event("interval", hex_code, f"{seconds} s")
        return {"ok": True, "id": hex_code, "seconds": seconds}

    def _fw_tuple(self, addr: int) -> tuple | None:
        info = self.tag_fw.get(addr)
        if info is None:
            return None
        try:
            return tuple(int(x) for x in str(info["version"]).split(".")) + (int(info["build"]),)
        except (KeyError, TypeError, ValueError):
            return None

    def _step_for(self, key: str) -> int:
        """DATA frames per command a hub takes."""
        caps = self.hub_capabilities(probe=True, key=key)
        return hubhost.BATCH_FRAMES if caps.get("batch") else 1

    def _big(self, addr: int, key: str | None = None) -> bool:
        """128-byte chunks and windowed sends: the tag runs 1.1.0-63 or later and the hub
        advertises win=1 (a frame over 32 bytes would be refused by an older one)."""
        have = self._fw_tuple(addr)
        return (have is not None and have >= BIG_MIN_FW
                and bool(self.hub_capabilities(key=key or self.hub_key_for(addr)).get("win")))

    def _frames_for(self, addr: int, frames: list, key: str) -> list:
        """A transfer's frames in the chunk size this tag takes."""
        return hubhost.rechunk(frames, hubhost.BIG_CHUNK) if self._big(addr, key) else list(frames)

    def _heavy(self, frames) -> bool:
        """A raw photo or a firmware image: runs alone (see MAX_SESSIONS)."""
        return sum(len(f) for f in frames) > self.HEAVY_BYTES

    def rail_supported(self, addr: int) -> tuple[bool, str | None]:
        """(the tag's firmware takes SM_OP_SET_RAIL, or why not)."""
        info = self.tag_fw.get(addr)
        if info is None:
            return False, ("its firmware version is not known yet: it is reported on the "
                           "first check-in after a reset or a tap")
        try:
            have = tuple(int(x) for x in str(info["version"]).split(".")) + (int(info["build"]),)
        except (KeyError, TypeError, ValueError):
            return False, "its firmware version could not be read"
        need = GANYMEDE_TAP_FW if self._board_of(addr) == 0x13 else RAIL_MIN_FW
        if have < need:
            want = ".".join(str(x) for x in need[:3]) + f"-{need[3]}"
            got = f"{info['version']}-{info['build']}"
            return False, f"it runs {got}; the power mode needs {want} or later"
        return True, None

    def set_rail_mode(self, addr: int, off) -> dict:
        """Switch a tag between NFC tap and battery saver (SM_OP_SET_RAIL).

        One DATA frame. The tag stores the mode next to its check-in interval and, when it
        changed, restarts into it right after the ACK - so its next poll reports the version
        like any reset. The ACK is the confirmation, as for the interval.
        """
        off = bool(off)
        ok, why = self.rail_supported(addr)
        if not ok:
            return {"ok": False, "error": f"{addr:04X}: {why}"}
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        mode = "battery saver" if off else "NFC tap"
        with self.lock:
            self.status = f"setting {addr:04X} to {mode} ..."
        if not self._send_frame(key, addr, bytes([SM_OP_SET_RAIL, 1 if off else 0]), cancel):
            with self.lock:
                self.status = f"{addr:04X} did not acknowledge the power mode"
            return {"ok": False, "error": "the tag did not acknowledge"}
        hex_code = f"{addr:04X}"
        with self.lock:
            meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                   "row": None, "col": None})
            meta["rail_off"] = 1 if off else 0
            self.status = f"{hex_code} now runs in {mode} mode"
        if self.store is not None:
            self.store.update_tag(hex_code, rail_off=1 if off else 0)
        self._event("rail", hex_code, mode)
        return {"ok": True, "id": hex_code, "off": off}

    def queue_rail_mode(self, addr: int, mode) -> dict:
        """Queue a power-mode change ("hold" or "off") for the tag's next check-in."""
        if mode not in ("hold", "off"):
            return {"ok": False, "error": "the mode must be hold or off"}
        ok, why = self.rail_supported(addr)
        if not ok:
            return {"ok": False, "error": f"{addr:04X}: {why}"}
        off = mode == "off"
        label = "battery saver" if off else "NFC tap"
        return self.enqueue("rail", addr, label, off=off)

    def _radio_refusal(self, addr: int, band: str) -> str | None:
        """Why this tag can't be told to use a profile of this band, or None."""
        have = self._fw_tuple(addr)
        if have is None or have < BIG_MIN_FW:
            return f"{addr:04X}: radio profiles need 1.1.0-63 or later"
        if have < BAND_MIN_FW and band != self._tag_band(addr):
            return f"{addr:04X}: changing the band needs 1.2.0-85 or later"
        return None

    def set_tag_radio(self, addr: int, profile, band: str | None = None) -> dict:
        """Store a band and radio profile in the tag (SM_OP_SET_RADIO). It is sent on the hub's
        current profile; the tag restarts into the new one after the ACK. Until the hub
        moves too, the tag finds it again through its fallback (every 6 missed polls it
        tries profile 0 of the same band, then its own). After a band change that means
        until the hub is on that band."""
        profile = int(profile)
        band = band or self._tag_band(addr)
        why = self._radio_refusal(addr, band)
        if why:
            return {"ok": False, "error": why}
        code = hubhost.radio_code(profile, band)
        # firmware without a band setting takes the bare profile number
        wire = code if self._fw_tuple(addr) >= BAND_MIN_FW else profile
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return {"ok": False, "error": "no open hub port"}
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        if not self._send_frame(key, addr, bytes([SM_OP_SET_RADIO, wire]), cancel):
            return {"ok": False, "error": "the tag did not acknowledge"}
        hex_code = f"{addr:04X}"
        with self.lock:
            meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                   "row": None, "col": None})
            meta["radio"] = code
            self.status = f"{hex_code} now keeps {band.upper()} radio profile {profile}"
        if self.store is not None:
            self.store.update_tag(hex_code, radio=code)
        self._event("radio", hex_code, f"{band.upper()} profile {profile}")
        return {"ok": True, "id": hex_code, "profile": profile, "band": band}

    def queue_tag_radio(self, addr: int, profile, band: str | None = None) -> dict:
        """Queue a profile change; `band` None keeps the tag's band."""
        try:
            profile = int(profile)
        except (TypeError, ValueError):
            return {"ok": False, "error": "the profile must be a number"}
        if profile not in hubhost.RADIO_PROFILES:
            return {"ok": False, "error": f"unknown radio profile {profile}"}
        if band is not None and band not in hubhost.RADIO_BANDS:
            return {"ok": False, "error": f"unknown radio band {band}"}
        band = band or self._tag_band(addr)
        why = self._radio_refusal(addr, band)
        if why:
            return {"ok": False, "error": why}
        label = f"radio profile {profile}: {hubhost.radio_profile(profile, band)[0]}"
        return self.enqueue("radio", addr, label, profile=profile, band=band)

    def queue_radio_all(self, profile, band: str | None = None) -> dict:
        """Queue a profile for every known tag that can take one; list the rest."""
        queued, skipped = [], []
        for addr in sorted(self.tag_seen):
            result = self.queue_tag_radio(addr, profile, band)
            (skipped if result.get("ok") is False or result.get("error") else queued).append(
                f"{addr:04X}")
        return {"ok": bool(queued), "queued": queued, "skipped": skipped}

    def queue_poll_interval(self, addr: int, seconds) -> dict:
        """Queue an interval change for the tag's next check-in (it only listens then)."""
        try:
            seconds = int(seconds)
        except (TypeError, ValueError):
            return {"ok": False, "error": "the interval must be a number of seconds"}
        if seconds not in POLL_INTERVALS_S:
            return {"ok": False, "error": f"{seconds} s is not one of the offered intervals"}
        return self.enqueue("interval", addr, f"check in every {seconds} s", seconds=seconds)

    # ── the NFC link (SM_OP_NFC_WRITE) ──────────────────────────────────────
    def nfc_link_for(self, addr: int) -> tuple[str | None, str | None]:
        """(the link this tag's NFC chip should hold, or None and why not)."""
        from . import nfclink

        base, local = self.tag_page_base()
        if not base:
            return None, "the server does not know its own address yet"
        if local:
            return None, ("only this computer can open the tag pages: set Settings > "
                          "Tag pages for phones > Address phones use first")
        return nfclink.tag_url(base, f"{addr:04X}"), None

    def queue_nfc_link(self, addr: int) -> dict:
        """Queue writing the tag's NFC link for its next check-in."""
        url, problem = self.nfc_link_for(addr)
        if url is None:
            return {"ok": False, "error": problem}
        return self.enqueue("nfc", addr, f"NFC link {url}")

    def _read_nfc(self, key: str, addr: int, length: int, cancel) -> bytes | None:
        """Read `length` bytes of the tag's NFC chip from the CC on, over the radio.

        Same path as a flash read-back (SM_OP_FLASH_DUMP), with SM_DUMP_NFC in the
        address: the tag answers with DATA frames the hub prints as flash=...
        """
        from . import flashdump, nfclink

        pane = self.panes[key]
        start = nfclink.SM_DUMP_NFC | nfclink.CC_ADDR
        with self.lock:
            from_seq = pane.seq
        if not self._send_frame(key, addr, flashdump.request_payload(start, length), cancel):
            return None
        have: dict[int, bytes] = {}
        deadline = time.monotonic() + DUMP_PAGE_TIMEOUT_S
        while time.monotonic() < deadline and not cancel.is_set():
            with self.lock:
                fresh = [entry for entry in pane.log if entry[0] > from_seq]
            for _seq, _arrival, _stamp, line in fresh:
                parsed = flashdump.parse_line(line)
                if (parsed and int(parsed[0], 16) == addr
                        and start <= parsed[1] < start + length):
                    have[parsed[1] - start] = parsed[2]
            if fresh:
                from_seq = fresh[-1][0]
            data = bytearray(length)
            got = 0
            for off, chunk in have.items():
                part = chunk[:length - off]
                data[off:off + len(part)] = part
                got += len(part)
            if got >= length:
                return bytes(data)
            time.sleep(0.05)
        return None

    def write_nfc_link(self, addr: int) -> dict:
        """Make the tag's NFC chip open <phone address>/tag/<ID>.

        Reads the chip, writes only the pages that differ (the CC first, the start of the
        message last), then reads it back: the link-layer ACK only says a frame arrived,
        and a tag without SM_OP_NFC_WRITE (firmware before 1.1.0-54) ignores it.
        """
        from . import nfclink

        url, problem = self.nfc_link_for(addr)
        if url is None:
            return {"ok": False, "error": problem}
        try:
            want = nfclink.image(url)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        key = self.hub_key_for(addr)
        pane = self.panes.get(key)
        if pane is None:
            return {"ok": False, "error": "no hub pane"}
        if not pane.worker.is_open:
            return {"ok": False, "error": f"open the {pane.spec.name} port first"}
        cancel = threading.Event()
        if not self._ping_hub(key, cancel):
            return {"ok": False, "error": "the hub did not answer P"}
        hex_code = f"{addr:04X}"
        with self.lock:
            self.status = f"writing the NFC link of {hex_code} ..."
        have = self._read_nfc(key, addr, len(want), cancel)
        lo = nfclink.CC_ADDR
        if self._board_of(addr) == 0x13:        # an NTAG I2C: its container stays (nfclink.py)
            if nfclink.CC_ADDR + len(want) > nfclink.NTAG_HI:
                return {"ok": False, "error": "the link does not fit this tag's NFC chip"}
            if have is None:
                return {"ok": False, "error": "the tag did not send its NFC chip"}
            want = have[:4] + want[4:]
            lo = nfclink.NTAG_LO
        frames = nfclink.write_frames(want, have, lo)
        for frame in frames:
            if not self._send_frame(key, addr, frame, cancel):
                return {"ok": False, "error": "the tag did not acknowledge the NFC write"}
            # the tag writes up to 7 EEPROM pages (~20 ms each) before it listens again
            time.sleep(0.25)
        back = self._read_nfc(key, addr, len(want), cancel) if frames else have
        if back is None:
            return {"ok": False, "error": "the tag did not send its NFC chip back"}
        if back != want:
            if back[:4] != want[:4] and back[4:] == want[4:]:
                why = (f"the chip kept its capability container ({back[:4].hex(' ')}): "
                       "phones may still see it as read-only")
            else:
                why = ("the chip does not hold the link - does the tag run firmware "
                       "1.1.0-54 or newer?")
            with self.lock:
                self.status = f"{hex_code}: NFC link not written"
            return {"ok": False, "error": why}
        now = time.time()
        with self.lock:
            meta = self.tag_meta.setdefault(addr, {"alias": None, "notes": None,
                                                   "row": None, "col": None})
            meta["nfc_url"] = url
            self.status = f"{hex_code} now opens {url}"
        if self.store is not None:
            self.store.update_tag(hex_code, nfc_url=url, nfc_at=now)
        self._event("nfc", hex_code, url if frames else f"{url} (already there)")
        return {"ok": True, "id": hex_code, "url": url, "written": len(frames)}

    def _fw_of(self, addr: int, now: float) -> dict | None:
        """Firmware version and power figures from the tag's last tapped poll, if any."""
        info = self.tag_fw.get(addr)
        if info is None:
            return None
        return {**info, "age": round(now - info["at"], 1)}

    def _vdd_of(self, addr: int, now: float) -> dict | None:
        """The battery level, or None if no reading has arrived yet.

        A coin cell reads low for a while after a load: up to 350 mV right after a reset
        or an update, some 20 mV after a panel refresh, recovering over 5-30 minutes. So
        the level shown is the median of the last settled readings (up 30 min since the
        reset, 10 min since a transfer); until there is one, the newest, marked settling.
        `last` is always the newest reading as it came."""
        pair = self.tag_vdd.get(addr)
        if pair is None:
            return None
        raw, seen_at = pair
        pushed = (self.tag_push.get(addr) or (None, 0.0))[1] or 0.0
        settled = [r for at, r, up in self._vdd_hist.get(addr, ())
                   if (up is None or up >= VDD_SETTLE_UP_S) and at - pushed >= VDD_SETTLE_PUSH_S
                   and now - at < 4 * 3600]
        settling = not settled
        if settled:
            pick = sorted(settled[-VDD_MEDIAN_N:])
            shown = pick[len(pick) // 2]
        else:
            shown = raw
        volts = round(shown / 256.0, 2)
        out = {"raw": shown, "volts": volts, "percent": battery_percent(volts),
               "age": round(now - seen_at, 1), "settling": settling,
               "last": round(raw / 256.0, 3)}
        load = (self.tag_meta.get(addr) or {}).get("load")
        if load:
            out["load"] = dict(load, age=round(now - load["at"], 1))
        return out

    def _rename_tag(self, old: int, new: int) -> None:
        """Re-key every in-memory table and the stored row after an assignment."""
        with self.lock:
            for table in (self.tags, self.tag_seen, self.tag_push, self.tag_shown, self.tag_meta, self.tag_fw,
                          self.tag_hub, self._tag_hub_at, self._tag_levels):
                if old in table:
                    table[new] = table.pop(old)
            self.partial.renamed(old, new)
            for job in self.queue:              # what still waits for it is for its new id
                if job["addr"] == old and job["state"] == "pending":
                    job["addr"] = new
        self._touch()
        if self.store is not None:
            self.store.rename_tag(f"{old:04X}", f"{new:04X}")
        if self.inkhost is not None:            # the tag's app data follows it
            self.inkhost.rename_tag(f"{old:04X}", f"{new:04X}")
        self.tagkeys.renamed(old, new)
        self.own.sync_soon()                    # the old id is no longer ours

    def send_last_again(self, addr: int, source: str | None = None) -> bool:
        """The last picture it was sent, pixel for pixel."""
        try:
            return resend_picture(self, addr, REPO_ROOT / "ShelfKit-Server" / "data" / "service", source)
        except Exception as exc:  # noqa: BLE001 - runs on a thread of its own
            self.note(self.hub_key_for(addr), f"# {addr:04X}: its picture could not be sent again: {exc}")
            return False

    def show_again(self, addr: int) -> bool:
        """Put back what a tag showed before the code of its lock."""
        self.partial.forget(addr)
        try:
            return restore_picture(self, addr, REPO_ROOT / "ShelfKit-Server" / "data" / "service")
        except Exception as exc:  # noqa: BLE001 - the tag is locked, that is what counts
            self.note(self.hub_key_for(addr), f"# {addr:04X}: its picture could not be sent again: {exc}")
            return False

    # ── InkServices ────────────────────────────────────────────────────────
    def start_inkservices(self, root=None, image_dir=None):
        """Load the apps in inkapps/ and let them push through this App's queue.

        Needs the store (bindings live there); without one there are no apps.
        """
        from .inkservices import host as ink_host
        from .templates.service import TemplateService

        if self.store is None:
            return None
        kwargs = {}
        if root is not None:
            kwargs["root"] = root
        if image_dir is not None:
            kwargs["image_dir"] = image_dir
        # tests give their own folder; the templates' pictures go next to the apps'
        kwargs_templates = {"image_dir": Path(image_dir) / "templates"} if image_dir else {}
        self.inkhost = ink_host.AppHost(self.store, self.enqueue, self.ink_tag_info, **kwargs)
        self.inkhost.status = lambda: server_status.status(self, self.inkhost.machine)
        self.inkhost.on_emit = lambda *a: self.integrations and self.integrations.emitted(*a)
        self.inkhost.on_change = lambda hex_id: self.integrations and self.integrations.changed()
        self.templates = TemplateService(self.store, self.enqueue, self.ink_tag_info,
                                         self.picture_on, show_app=self.inkhost.bind,
                                         apps=lambda: {
                                             i: item.app.title for i, item in self.inkhost.loaded.items()
                                             if item.app is not None and not item.disabled}, **kwargs_templates)
        return self.inkhost

    def start_integrations(self, **kwargs):
        """The smart home side (integrations/): MQTT devices and Home Assistant links. Needs
        the templates, so call it after start_inkservices(). It connects to nothing until the
        owner sets it up."""
        from .integrations.service import Integrations

        if self.templates is None:
            return None
        self.integrations = Integrations(self, **kwargs)
        self.integrations.start()
        return self.integrations

    def presence(self, addr: int, now: float | None = None) -> str:
        """online | late | silent. The same rule as tagRows() in static/app.js: one missed
        check-in of the tag's own interval is late, two is silent."""
        with self.lock:
            seen = self.tag_seen.get(addr)
            poll_s = (self.tag_meta.get(addr) or {}).get("poll_s") or POLL_DEFAULT_S
            late, silent = self.prefs["late_after_s"], self.prefs["silent_after_s"]
        if seen is None:
            return "silent"
        age = (time.time() if now is None else now) - seen
        if age <= max(late, poll_s * 1.1 + 30):
            return "online"
        return "late" if age <= max(silent, poll_s * 2.1 + 30) else "silent"

    def tag_facts(self) -> dict[str, dict]:
        """What the smart home may know about each tag's hardware, by hex id."""
        from . import displays
        now, out = time.time(), {}
        with self.lock:
            for addr in self.tags:
                meta, fw = self.tag_meta.get(addr) or {}, self.tag_fw.get(addr)
                push, told = self.tag_push.get(addr), self.tag_shown.get(addr)
                waiting = any(j["addr"] == addr and j["kind"] in ("image", "service")
                              and j["state"] in ("pending", "running") for j in self.queue)
                if waiting:
                    picture = "waiting"
                elif push is None:
                    picture = None
                elif told is None or told[1] <= push[1]:
                    picture = "sent"
                else:
                    picture = "failed" if told[0] else "shown"
                board = self._board_of(addr)
                vdd = self._vdd_of(addr, now)
                out[f"{addr:04X}"] = {
                    "alias": meta.get("alias"), "board": board,
                    "model": firmware_board_name(board) if board is not None else None,
                    "presence": self.presence(addr, now), "seen_at": self.tag_seen.get(addr),
                    "volts": vdd["volts"] if vdd else None,
                    "percent": vdd["percent"] if vdd else None,
                    "rssi": meta.get("rssi"), "temp": (meta.get("load") or {}).get("temp_c"),
                    "fw": f"{fw['version']}-{fw['build']}" if fw else None,
                    "picture": picture, "push": push,
                    # only the AX8052 tags report NFC taps
                    "taps": board in (None, *HUB_BAND_TAG_BOARD.values()),
                }
        return out

    def picture_waiting(self, hex_id: str) -> bool:
        """A picture for the tag is queued and has not started: a newer one replaces it for free."""
        addr = int(hex_id, 16)
        with self.lock:
            return any(j["addr"] == addr and j["kind"] == "image" and j["state"] == "pending"
                       and j["params"].get("source") for j in self.queue)

    def picture_on(self, hex_id: str) -> str | None:
        """The file name of the picture a tag will end up with: the last one queued for it,
        else the one on its glass. None when it has none, or said it did not show it."""
        addr = int(hex_id, 16)
        with self.lock:
            for job in reversed(self.queue):
                if (job["addr"] == addr and job["kind"] in ("image", "service")
                        and job["state"] in ("pending", "running")):
                    return Path(job["params"].get("path") or "").name
            push, told = self.tag_push.get(addr), self.tag_shown.get(addr)
            if push is None or (told is not None and told[1] > push[1] and told[0]):
                return None
            return push[0]

    def tag_page_base(self) -> tuple[str | None, bool]:
        """(address the tag pages are reached at, whether only this computer can open it).
        Settings' "Address phones use" wins: that is a reverse proxy, or a name."""
        from urllib.parse import urlparse

        public = (self.prefs.get("public_url") or "").rstrip("/")
        if public:
            return public, False
        base = self.server_base
        host = urlparse(base).hostname if base else None
        return base, host in (None, "localhost", "::1") or str(host).startswith("127.")

    def _service_label_args(self, addr: int) -> dict:
        """What service_image.write() needs to draw this tag's label for its own panel:
        the display preset (Ganymede's 800x480 BWRY, Europa's 152x296 BWR, ...), the
        board id the planet-and-moon emblem is picked by, its poll interval and the
        last poll's RSSI. The label is drawn at panel size and pushed with
        fit=stretch, dither=threshold, so it reaches the glass pixel for pixel."""
        with self.lock:
            meta = self.tag_meta.get(addr) or {}
            board, poll_s, rssi = self._board_of(addr), meta.get("poll_s"), meta.get("rssi")
        return {"display": self._display_of(addr), "board_id": board,
                "poll_s": poll_s, "rssi": rssi}

    def _display_of(self, addr: int) -> str:
        """The display preset id of a tag, from its board (_board_of): Ganymede (0x13) is
        the 7.4" BWRY, Callisto the 2.2" BWR, Io the 4.4" BWR, an unknown one the default 2.6" BWR."""
        from . import displays
        return displays.preset_for_board(self._board_of(addr)).id

    def _panel_of(self, addr: int) -> list[int]:
        """[width, height] of a tag's panel in pixels, as its frames are drawn."""
        from . import displays
        preset = displays.preset_for_board(self._board_of(addr))
        return [preset.width, preset.height]

    def ink_tag_info(self, hex_id: str) -> dict:
        """What an app may know about a tag: alias, notes, battery volts, display."""
        try:
            addr = int(hex_id, 16)
        except ValueError:
            return {}
        with self.lock:
            meta = dict(self.tag_meta.get(addr) or {})
            vdd = self._vdd_of(addr, time.time())
            board = self._board_of(addr)
        from . import displays
        return {"alias": meta.get("alias"), "notes": meta.get("notes"),
                "battery": vdd["volts"] if vdd else None,
                # None (default preset) while its board is not known
                "display": displays.preset_for_board(board).id if board is not None else None}

    # ── the image push ─────────────────────────────────────────────────────
    def _wait_line(self, key: str, pattern, start: int, timeout: float):
        """Wait for a log line that arrived after `start` and matches `pattern`.

        The image push talks to the hub over the port the Console pane already
        has open: closing and reopening it for every transfer re-applies DTR/RTS,
        and a glitch on RTS is a reset pulse on the board. So we write the frame
        and watch the pane's log for the hub's answer instead.
        """
        pane = self.panes.get(key)
        if pane is None:
            return None
        end = time.monotonic() + timeout
        while True:
            with self.lock:
                looked = pane.seq
                for seq, _arrival, _stamp, text in reversed(pane.log):
                    if seq <= start:
                        break
                    match = pattern.match(text)
                    if match:
                        return match
                remaining = end - time.monotonic()
            if remaining <= 0:
                return None
            # Pane.add() wakes this as soon as a line lands; one that landed since the look above
            # already did, so don't wait for it
            with pane.cond:
                if pane.seq == looked:
                    pane.cond.wait(remaining)

    def _ping_hub(self, key: str, cancel) -> bool:
        """'P' must answer 'PONG' - the cheap check that the right port is open.

        Skipped when the hub produced a line within the last couple of seconds:
        right after a poll that is exactly the case, and spending a 3 s ping
        there is what made a queued command land after the tag had gone back to
        sleep.
        """
        pane = self.panes[key]
        if pane.last_at and time.time() - pane.last_at < 2.0:
            return True
        for _attempt in range(3):
            if cancel.is_set():
                return False
            with self.lock:
                start = pane.seq
            if not pane.worker.write(b"P\n"):
                return False
            if self._wait_line(key, RE_PONG, start, hubhost.CMD_TIMEOUT_S):
                return True
        return False

    # ── several transfers at once ─────────────────────────────────────────
    # Most of a compressed label's transfer is waiting: ~2 s after BEGIN while the tag resets
    # its panel, and ~0.5-2.5 s after each ZEND while it decodes a plane (Europa; Ganymede only
    # checks its file at ZEND and decodes at END: 0.5 s, hubhost.decode_settle). The hub's radio is
    # idle all that time. So the image worker runs a small scheduler: a tag that polls while
    # another transfer is waiting gets its own BEGIN at once, and each session sends its next
    # batch as soon as its own wait is over (Documentation/parallel-push-investigation.md,
    # option 1). Capped, because a tag stays awake with its receiver on from BEGIN to END:
    # interleaving many long transfers would keep every tag listening for all of them.
    YIELD_WINDOW_S = 1.5    # a tag is listening this long after its poll
    MAX_SESSIONS = 3        # transfers in flight at once (compressed labels)
    HEAVY_FRAMES = 100      # a transfer longer than this (raw photo, firmware) runs alone
    HEAVY_BYTES = 3200      # the same in bytes, so 128-byte chunks are judged alike
    SESSION_WINDOW_S = 12.0 # how long a joining tag's frame may be retried before it is deferred
    ADMIT_POLL_S = 0.05     # how often a waiting scheduler looks for a tag that just polled

    def _session_admit(self, busy: set[int], cancel):
        """Start a queued transfer for another tag that is listening now: its BEGIN, then
        it waits out its own panel reset while the others carry on. None if there is none.
        It goes out through that tag's own hub, which need not be the first transfer's."""
        with self.lock:
            now = time.time()
            job = None
            for j in self.queue:
                if (j["state"] != "pending" or j["kind"] not in ("image", "service")
                        or j["addr"] in busy or not j["params"].get("staged")
                        or j.get("not_before", 0.0) > now
                        or now - self.tag_seen.get(j["addr"], 0.0) > self.YIELD_WINDOW_S):
                    continue
                if self._told_nothing(j["addr"]):
                    continue            # told "nothing queued": its receiver is closing
                if self._heavy(j["params"]["staged"][0]):
                    continue
                key = self.hub_key_for(j["addr"])
                if (not self.panes[key].worker.is_open
                        or not self.hub_capabilities(key=key).get("batch")):
                    continue            # frame by frame it would hold the others up
                job = j
                break
            if job is None:
                return None
            job["state"] = "running"
            job["in_session"] = True
        self._job_started(job)
        addr = job["addr"]
        frames = self._frames_for(addr, self.partial.plan(addr, job["params"]["staged"][0], key), key)
        if not frames:
            self._session_fail(job, "no frames")
            return None
        self.note(key, f"# {addr:04X} joins: {len(frames)} frames alongside the running transfer")
        if not self._send_frame(key, addr, frames[0], cancel, window=self.SESSION_WINDOW_S):
            self._session_defer(job, f"first frame not acknowledged ({self.last_answer})")
            return None
        return {"job": job, "key": key, "addr": addr, "frames": frames, "sent": 1,
                "ready_at": time.monotonic() + hubhost.BEGIN_SETTLE_S}

    def _session_step(self, session: dict, step: int, cancel,
                      window: float | None = None) -> tuple[bool, bool]:
        """Send a session's next group. (sent ok, transfer complete)."""
        frames, key = session["frames"], session["key"]
        group = _cut_at_zend(frames[session["sent"]:session["sent"] + step])
        if not group:
            return True, True
        if len(group) == 1:
            ok = self._send_frame(key, session["addr"], group[0], cancel, window=window)
        else:
            ok = self._send_batch(key, session["addr"], group, cancel, window=window)
        if not ok:
            return False, False
        session["sent"] += len(group)
        now = time.monotonic()
        session["ready_at"] = (now + hubhost.decode_settle(group[-1])
                               if group[-1] and group[-1][0] == hubhost.OP_ZEND else now)
        return True, session["sent"] >= len(frames)

    def _session_fail(self, job: dict, why: str) -> None:
        with self.lock:
            job["state"] = "failed"
            job["error"] = why
            job.pop("in_session", None)
        self._job_log(job, result="failed", error=why, ended_at=time.time())
        self._event("fail", f"{job['addr']:04X}", job["label"])

    def _session_defer(self, job: dict, why: str) -> None:
        """A joining transfer that did not get through goes back to the queue (like a
        deferred job): it starts again from BEGIN at the tag's next poll."""
        if job.get("stop"):
            with self.lock:
                job["state"] = "cancelled"
                job.pop("in_session", None)
            self._job_log(job, result="cancelled", ended_at=time.time())
            return
        slept = self._slept(job)
        if not slept and job.get("tries", 0) + 1 >= self.JOB_TRIES:
            self._session_fail(job, why)
            return
        with self.lock:
            job["tries"] = job.get("tries", 0) + (0 if slept else 1)
            job["state"] = "pending"
            job["error"] = why
            job["not_before"] = time.time() + self.JOB_RETRY_S
            job.pop("in_session", None)
        self._job_log(job, result="pending", tries=job["tries"], error=why[:200])
        self.note(self.hub_key_for(job["addr"]), f"# {job['addr']:04X}: {why}, will retry at its next poll")
        self._prearm(job["addr"])

    def _session_done(self, key: str, job: dict) -> None:
        """A joined transfer finished: the same bookkeeping the main one gets."""
        addr = job["addr"]
        params = job["params"]
        name = Path(params.get("path") or f"service-{addr:04X}.png").name
        render_key = params["staged"][1] if params.get("staged") else None
        with self.lock:
            job["state"] = "done"
            job["error"] = None
            job.pop("in_session", None)
            self.tag_push[addr] = (name, time.time(), render_key)
        self.partial.done(addr)
        self._job_log(job, result="done", error=None, ended_at=time.time())
        self.note(key, f"# {addr:04X} has the image, its panel is refreshing")
        if self.store is not None:
            try:
                self.store.record_push(f"{addr:04X}", name, render_key)
            except Exception as exc:  # noqa: BLE001 - storage must not break a push
                self.note(key, f"# storage: {exc}")
        self._event("ok", f"{addr:04X}", job["label"])

    # ── air time and pre-arms ─────────────────────────────────────────────
    def _air_add(self, seconds: float, key: str) -> None:
        now = time.time()
        with self.lock:
            self._air.append((now, seconds, key))
            while self._air and now - self._air[0][0] > 3600:
                self._air.popleft()

    def _hub_radio(self, key: str | None = None) -> int:
        """The radio profile a hub last said it runs (0 for a hub without profiles)."""
        seen = self.pane_caps.get(key or self.hub_key()) or {}
        return seen.get("radio") or 0

    def airtime(self, key: str | None = None) -> dict | None:
        """A hub's (the primary one's without `key`) estimated transmission time over the
        last hour, against the duty cycle of its profile's sub-band (1 % of 868.0-868.6 MHz
        = 36 s per hour on profile 0). None for a 2.4 GHz hub: no duty cycle applies."""
        if key is not None and self._hub_radio_kind(key) not in (None, "axsem"):
            return None
        key = key or self.hub_key()
        now = time.time()
        profile = self._hub_radio(key)
        band = self._hub_band(key)
        budget = hubhost.duty_budget_s(profile, band)
        with self.lock:
            total = sum(sec for at, sec, hub in self._air if hub == key and now - at <= 3600)
            armed = self._arms_on(key)
        return {"last_hour_s": round(total, 2), "budget_s": budget,
                "percent": round(100 * total / budget, 1), "armed": armed,
                "radio": profile, "radio_label": hubhost.radio_profile(profile, band)[0], "band": band,
                "radio_want": self._hub_radio_want(key)}

    def _air_for(self, payloads: list[bytes], attempts: int, key: str) -> None:
        """Book a command's frames: each once, plus the extra attempts the hub reported."""
        if not payloads or self._hub_radio_kind(key) not in (None, "axsem"):
            return
        profile = self._hub_radio(key)
        self.channels.count(profile, len(payloads), attempts)
        extra = max(0, attempts - 1) * hubhost.air_s(len(payloads[0]), profile)
        self._air_add(sum(hubhost.air_s(len(p), profile) for p in payloads) + extra, key)

    def _arms_on(self, key: str) -> int:
        """How many pre-arms the hub on this pane holds. Called under self.lock."""
        return (sum(1 for a in self._armed if self._armed_on.get(a) == key)
                + sum(1 for keys in self._armed_also.values() if key in keys))

    def _disarmed(self, addr: int) -> str | None:
        """Forget a pre-arm: the pane of the hub that held it, or None. Under self.lock."""
        self._armed.pop(addr, None)
        return self._armed_on.pop(addr, None)

    def _forget_arms(self, key: str) -> None:
        """The hub on this pane lost its pre-arms. Called under self.lock."""
        for levels in self._tag_levels.values():
            levels.pop(key, None)       # who it hears has to be seen again
        for keys in self._armed_also.values():
            keys.discard(key)
        for addr in [a for a, k in self._armed_on.items() if k == key]:
            self._disarmed(addr)

    def _unarm(self, addr: int) -> None:
        """Take a pre-arm back from the hub that holds it (hub firmware with U); without it
        the arm just runs out."""
        with self.lock:
            key = self._disarmed(addr)
            pane = self.panes.get(key) if key else None
        self._unarm_also(addr)
        if pane is None or not pane.worker.is_open:
            return
        if self.hub_capabilities(key=key).get("unarm"):
            pane.worker.write(f"U{addr:04x}\n".encode("ascii"))

    def _arm_also(self, addr: int, key: str) -> None:
        """Every hub that hears a tag answers its check-in, at the same moment, and the tag
        gets the loudest answer. So all of them say "data follows": each hub on the same radio,
        but for those known to have missed its last check-ins. Only the tag's own hub sends."""
        with self.lock:
            levels = self._tag_levels.get(addr, {})
            have = self._armed_also.get(addr) or set()
            new = {k for k in self._peers(key) - have
                   if (levels.get(k) or [None, 0])[1] <= HUB_MISSES
                   and self._arms_on(k) < self.PREARM_SLOTS
                   and self.hub_capabilities(key=k).get("unarm")}
            if new:                 # a new set: _unarm_also() must not take these back
                self._armed_also[addr] = have | new
        for k in new:
            self.panes[k].worker.write(f"Q{addr:04x}\n".encode("ascii"))

    def _unarm_also(self, addr: int, keys: set | None = None) -> None:
        """Take those back; `keys`: only if they are still the ones of that time."""
        with self.lock:
            if keys is not None and self._armed_also.get(addr) is not keys:
                return
            left = list(self._armed_also.pop(addr, ()))
        for k in left:
            pane = self.panes.get(k)
            if pane is not None and pane.worker.is_open:
                pane.worker.write(f"U{addr:04x}\n".encode("ascii"))

    def _unarm_all(self, keep: int | None = None) -> None:
        """Before the hub is tied up (a long transfer, its own panel): a tag polling now
        would be told "data follows", hold its receiver for the whole window and get
        nothing. Re-armed by _rearm_pending() afterwards."""
        with self.lock:
            addrs = [a for a in self._armed if a != keep]
        for addr in addrs:
            self._unarm(addr)

    def _predicted_poll(self, addr: int) -> float:
        """When a tag should check in next: its last poll plus its interval (default 300 s)."""
        with self.lock:
            seen = self.tag_seen.get(addr, 0.0)
            own = (self.tag_meta.get(addr) or {}).get("poll_s") or POLL_DEFAULT_S
        return seen + own if seen else 0.0

    STAGGER_GAP_S = 2.0         # two check-ins closer than this compete for the hub
    STAGGER_EVERY_S = 3600.0    # ask one tag to shift at most this often

    def _maybe_stagger(self, addr: int) -> None:
        """Spread tags whose check-ins have drifted together (option 3 of the investigation).

        When an idle tag polls within STAGGER_GAP_S of another tag, ask the hub (W) to make
        its NEXT reply say "wait one interval plus 10 s": that one interval comes out 10 s
        longer and the two tags drift apart. Free for the tag (one longer gap), understood
        by every tag firmware, and only for tags at their steady idle rate - never one with
        work queued or in its fast burst."""
        now = time.time()
        with self.lock:
            key = self.hub_key_for(addr)
            if not self.hub_capabilities(key=key).get("wait"):
                return
            if self.prefs.get("tag_poll_delay_s", {}).get(f"{addr:04X}") is not None:
                return
            if now - self._stagger_at.get(addr, 0.0) < self.STAGGER_EVERY_S:
                return
            if any(j["addr"] == addr and j["state"] in ("pending", "running") for j in self.queue):
                return
            prev = self._poll_prev.get(addr, 0.0)
            seen = self.tag_seen.get(addr, 0.0)
            own = (self.tag_meta.get(addr) or {}).get("poll_s") or POLL_DEFAULT_S
            gap = seen - prev
            if not prev or abs(gap - own) > 0.15 * own:
                return                  # not at its idle rate (burst, cooldown, back-off)
            close = any(other != addr and abs(t - seen) < self.STAGGER_GAP_S
                        and self.tag_hub.get(other, key) == key     # on the same hub
                        for other, t in self.tag_seen.items())
            if not close:
                return
            wait = int(own // 10) + 1   # tens of seconds: one interval plus 10 s
            if wait > 255:
                return
            self._stagger_at[addr] = now
            pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            return
        pane.worker.write(f"W{addr:04x}{wait:02x}\n".encode("ascii"))
        self.note(key, f"# {addr:04X} checks in within {self.STAGGER_GAP_S:.0f} s of "
                       f"another tag: its next interval is {wait * 10} s to spread them")

    # ── tag poll cadence (hub delay hints) ─────────────────────────────────
    # L<hh> is the hub-wide floor, in 10 s units, held in the hub's RAM until reset.
    # W<addr><hh> is a one-shot hint for that tag's next poll reply: the server sends
    # it after every poll for a tag with its own override, so the next reply carries it.
    RE_DELAY_ANSWER = re.compile(r"^(OK (?:delay|wait)|ERR \w+)")
    DELAY_WAIT_S = 1.0

    def _send_delay(self, command: str, what: str, answer: str) -> bool:
        key = self.hub_key()
        pane = self.panes.get(key)
        if pane is None or not pane.worker.is_open:
            self.note(key, f"# poll cadence: {what} not sent, the hub port is not open")
            return False
        with self._poll_cmd_lock:
            with self.lock:
                start = pane.seq
            if not pane.worker.write(command.encode("ascii")):
                self.note(key, f"# poll cadence: {what} not sent, the hub port is not open")
                return False
            match = self._wait_line(key, self.RE_DELAY_ANSWER, start, self.DELAY_WAIT_S)
        if match is None or match.group(1) != answer:
            reply = match.group(1) if match else "no answer"
            self.note(key, f"# poll cadence: the hub did not take {what} ({reply})")
            return False
        return True

    def _hub_poll(self) -> dict:
        with self.lock:
            return {"delay_s": self.prefs["hub_poll_delay_s"],
                    "tags": dict(self.prefs["tag_poll_delay_s"])}

    def _send_tag_wait(self, addr: int, seconds: int) -> bool:
        return self._send_delay(f"W{addr:04x}{seconds // prefs_mod.POLL_DELAY_STEP_S:02x}\n",
                                f"the {seconds} s cadence for {addr:04X}", "OK wait")

    def _arm_tag_poll_delay(self, addr: int) -> None:
        """After a poll, put the tag's own override on the hub for its next reply."""
        with self.lock:
            seconds = self.prefs["tag_poll_delay_s"].get(f"{addr:04X}")
        if seconds is None:
            return
        threading.Thread(target=self._send_tag_wait, args=(addr, seconds),
                         name=f"poll-wait-{addr:04x}", daemon=True).start()

    def _reapply_poll_delays(self) -> None:
        """The hub's L/W state is RAM: after it boots, send the stored values again."""
        with self.lock:
            delay = self.prefs.get("hub_poll_delay_s", 0)
            tags = dict(self.prefs.get("tag_poll_delay_s", {}))
        pane = self.panes.get(self.hub_key())
        if pane is None or not pane.worker.is_open:
            return
        if delay:
            self._send_delay(f"L{delay // prefs_mod.POLL_DELAY_STEP_S:02x}\n",
                             f"the stored {delay} s cadence", "OK delay")
        for hex_id, seconds in sorted(tags.items()):
            self._send_tag_wait(int(hex_id, 16), seconds)

    def set_hub_poll_delay(self, delay_s) -> dict:
        """The global cadence for all tags: store it, then ask the hub to use it."""
        problem = prefs_mod.poll_delay_problem(delay_s)
        if problem:
            return {"ok": False, "error": problem}
        seconds = prefs_mod._poll_delay_seconds(delay_s)
        with self.lock:
            self.prefs["hub_poll_delay_s"] = seconds
            prefs = dict(self.prefs)
        self._save_setting(prefs_mod.SETTING_KEY, prefs)
        ok = self._send_delay(f"L{seconds // prefs_mod.POLL_DELAY_STEP_S:02x}\n",
                              f"the {seconds} s cadence", "OK delay")
        if ok:
            detail = f"every {seconds} s" if seconds else "back to the normal rate"
            self._event("poll", None, f"all tags: {detail}")
        return {"ok": ok, "hub_poll": self._hub_poll()}

    def set_tag_poll_delay(self, hex_id, delay_s) -> dict:
        """One tag's cadence: 0 takes its override off, back to the global hint."""
        problem = prefs_mod.tag_poll_delay_problem(hex_id, delay_s)
        if problem:
            return {"ok": False, "error": problem}
        addr = int(str(hex_id).strip(), 16)
        hex_code = f"{addr:04X}"
        seconds = prefs_mod._poll_delay_seconds(delay_s)
        with self.lock:
            tags = dict(self.prefs["tag_poll_delay_s"])
            if seconds:
                tags[hex_code] = seconds
            else:
                tags.pop(hex_code, None)
            self.prefs["tag_poll_delay_s"] = tags
            prefs = dict(self.prefs)
        self._save_setting(prefs_mod.SETTING_KEY, prefs)
        ok = self._send_delay(
            f"W{addr:04x}{seconds // prefs_mod.POLL_DELAY_STEP_S:02x}\n",
            (f"the {seconds} s cadence" if seconds else "normal cadence") + f" for {hex_code}",
            "OK wait")
        if ok:
            detail = f"every {seconds} s" if seconds else "back to the hub's cadence"
            self._event("poll", hex_code, detail)
        return {"ok": ok, "hub_poll": self._hub_poll()}

    def _send_batch(self, key: str, addr: int, frames: list[bytes], cancel,
                    window: float | None = None) -> bool:
        """Several DATA frames. Those a locked tag wants sealed go on their own (tagkeys.py)."""
        run: list[bytes] = []
        for frame in frames:
            if not self.tagkeys.concerns(addr, frame):
                run.append(frame)
                continue
            if run and not self._send_run(key, addr, run, cancel, window):
                return False
            run = []
            if not self._send_frame(key, addr, frame, cancel, window):
                return False
        return not run or self._send_run(key, addr, run, cancel, window)

    def _send_run(self, key: str, addr: int, frames: list[bytes], cancel, window) -> bool:
        ok = (self._send_plain(key, addr, frames[0], cancel, window) if len(frames) == 1
              else self._send_lines(key, addr, frames, cancel, window))
        if ok:
            self.tagkeys.passed(addr, frames)
        return ok

    def _send_lines(self, key: str, addr: int, frames: list[bytes], cancel,
                    window: float | None = None) -> bool:
        """Several DATA frames in one 'B' line: one SENT answer for the batch."""
        if self._big(addr, key):
            return self._send_window(key, addr, frames, cancel, window)
        pane = self.panes[key]
        line = (hubhost.build_batch_line(addr, frames) + "\n").encode("ascii")
        end = time.monotonic() + (window or hubhost.CMD_RETRY_WINDOW_S)
        started = time.time()
        self.last_answer = None
        attempt = 0
        while time.monotonic() < end:
            if cancel.is_set():
                return False
            if attempt:
                # The pre-arm is consumed by the poll it was sent for. Without a
                # fresh one, every retry hammers a tag that is asleep and gets
                # nowhere: re-arm, so the next poll answers "data coming".
                self._prearm(addr, key)
            attempt += 1
            with self.lock:
                start = pane.seq
            if not pane.worker.write(line):
                self.last_answer = "port closed"
                return False
            match = self._wait_line(key, hubhost.RE_SENT, start, hubhost.CMD_TIMEOUT_S)
            if match is not None:
                self._air_for(frames, int(match.group(3)), key)
                self.last_answer = match.group(2)
                if int(match.group(1), 16) == addr and match.group(2) == "ok":
                    self._acked[addr] = time.time()
                    return True
            else:
                self.last_answer = "no answer"
            if self._gone_to_sleep(addr, started):
                return False
            # The tag listens only for a moment after its poll, so a failed batch
            # must not be re-sent as fast as the hub answers: pace it.
            if cancel.wait(hubhost.BATCH_RETRY_S):
                return False
        return False

    def _send_window(self, key: str, addr: int, frames: list[bytes], cancel,
                     window: float | None = None) -> bool:
        """The frames as 'N' windows (1.1.0-63): the hub sends a window back to back and only
        its last frame waits for an ACK, which says how many arrived in order. The next
        window starts from there (go-back-N)."""
        pane = self.panes[key]
        span = window or hubhost.CMD_RETRY_WINDOW_S
        end = time.monotonic() + span
        started = time.time()
        self.last_answer = None
        pos = 0
        attempt = 0
        while pos < len(frames):
            if cancel.is_set() or time.monotonic() >= end:
                return False
            group = hubhost.batch_groups(frames[pos:], extra=hubhost.W_HDR)[0]
            self._win_id = (getattr(self, "_win_id", 0) + 1) & 0xFF
            line = (hubhost.build_window_line("N", addr, group, self._win_id) + "\n").encode("ascii")
            if attempt:
                self._prearm(addr, key)          # see _send_batch
            with self.lock:
                start = pane.seq
            if not pane.worker.write(line):
                self.last_answer = "port closed"
                return False
            match = self._wait_line(key, hubhost.RE_SENT, start, hubhost.CMD_TIMEOUT_S)
            count = 0
            if match is not None:
                self.last_answer = match.group(2)
                if int(match.group(1), 16) == addr and match.group(2) == "ok":
                    count = min(int(match.group(4) or 0), len(group))
                    self._air_for(group, int(match.group(3)), key)
            else:
                self.last_answer = "no answer"
            if count:
                self._acked[addr] = time.time()
                pos += count
                attempt = 0
                end = time.monotonic() + span      # progress: the window starts again
                continue
            attempt += 1
            if self._gone_to_sleep(addr, started) or cancel.wait(hubhost.BATCH_RETRY_S):
                return False
        return True

    def _send_frame(self, key: str, addr: int, payload: bytes, cancel,
                    window: float | None = None) -> bool:
        """One reliable DATA frame, sealed when the tag is locked and wants it so (tagkeys.py)."""
        if self.tagkeys.concerns(addr, payload):
            return self.tagkeys.send(key, addr, payload, cancel, window)
        ok = self._send_plain(key, addr, payload, cancel, window)
        if ok:
            self.tagkeys.passed(addr, [payload])
        return ok

    def _send_plain(self, key: str, addr: int, payload: bytes, cancel,
                    window: float | None = None) -> bool:
        """The frame as it is: write the S line, wait for its SENT answer."""
        pane = self.panes[key]
        line = (hubhost.build_line("S", addr, payload) + "\n").encode("ascii")
        end = time.monotonic() + (window or hubhost.CMD_RETRY_WINDOW_S)
        started = time.time()
        self.last_answer = None
        attempt = 0
        while time.monotonic() < end:
            if cancel.is_set():
                return False
            if attempt:
                self._prearm(addr, key)      # see _send_batch: a stale pre-arm is no pre-arm
            attempt += 1
            with self.lock:
                start = pane.seq
            if not pane.worker.write(line):
                self.last_answer = "port closed"
                return False
            match = self._wait_line(key, hubhost.RE_SENT, start, hubhost.CMD_TIMEOUT_S)
            if match is not None:
                self._air_for([payload], int(match.group(3)), key)
                self.last_answer = match.group(2)
                if int(match.group(1), 16) == addr and match.group(2) == "ok":
                    self._acked[addr] = time.time()
                    return True
            else:
                self.last_answer = "no answer"
            if self._gone_to_sleep(addr, started):
                return False
            # The tag only listens for a moment after its poll, so a failed batch
            # must not be re-sent as fast as the hub answers: pace it, or the retry
            # lands after the window has closed and burns the whole transfer.
            if not cancel.wait(hubhost.BATCH_RETRY_S):
                continue
            # No answer, an ERR line or a fail: the hub is busy or the frame was
            # damaged. A repeat is safe - the tag acknowledges and ignores it.
            time.sleep(hubhost.CMD_RETRY_PAUSE_S)
        return False

    # ── the command queue ──────────────────────────────────────────────────
    # A tag listens for 3 s after each poll, so a command fired at an arbitrary
    # moment would usually be lost. Everything outbound is therefore queued and
    # delivered when its tag next announces itself.

    def _stage(self, path, fit, dither, display=None, grey=None):
        """Render an image into DATA frames now, so the transfer can start the
        instant a tag polls.

        A tag listens for well under two seconds after it reports, and the time
        between "the poll arrived" and "the first frame is on the wire" has to fit
        inside that. Rendering a PNG there is the one part that can be done before
        the poll, so it is. It also surfaces a bad image when the user clicks rather
        than a minute later.

        `grey`, an EXPERIMENT (SM_IMG_GREY in shelfmsg.h): (plane, plane, 14 waveform bytes) are
        sent instead, to draw on top of what the glass shows; the picture is only for the page.
        """
        from . import preview

        rendered = preview.render(Path(path), fit, dither, display)
        if grey:
            frames = list(hubhost.image_messages(grey[0], grey[1]))
            return [frames[0] + bytes([2]) + grey[2]] + frames[1:], rendered
        return Frames(rendered.bw, rendered.red, rendered.compress), rendered

    def enqueue(self, kind: str, addr: int, label: str, _row: dict | None = None, **params) -> dict:
        """`_row`: the stored job this one goes on with, see restore_queue()."""
        with self.lock:
            if kind in ("image", "service"):
                try:
                    if kind == "service":
                        from . import service_image as _svc
                        meta = self.tag_meta.get(addr) or {}
                        now = time.time()
                        label_path = (REPO_ROOT / "ShelfKit-Server" / "data" / "service"
                                      / f"service-{addr:04X}.png")
                        _svc.write(
                            label_path, addr,
                            params.get("alias") if params.get("alias") is not None
                            else meta.get("alias"),
                            (params.get("note") if params.get("note") is not None
                             else meta.get("notes") or "").strip(),
                            fw=self._fw_of(addr, now), battery=self._vdd_of(addr, now),
                            **self._service_label_args(addr),
                        )
                        params["path"] = str(label_path)
                        fit, dither = "stretch", "threshold"
                    else:
                        fit = params.get("fit") or self.fit
                        dither = params.get("dither") or self.dither
                    frames, rendered = self._stage(params.get("path"), fit, dither,
                                                   self._display_of(addr), params.get("grey"))
                    params["staged"] = (frames, rendered.key)
                    if self.store is not None:
                        # The sender only gets the key and the frames, so keep the frame
                        # now: the Fleet thumbnail must outlive the in-memory render cache
                        # (16 entries) and a restart.
                        try:
                            self.store.put_bitmap(rendered, name=Path(params["path"]).name)
                        except Exception:  # noqa: BLE001 - storage must not block a push
                            pass
                    params["staged_note"] = (
                        f"{rendered.source[0]}x{rendered.source[1]}"
                        f"{f', rotation {rendered.angle} deg' if rendered.angle else ''}"
                        f" -> {rendered.fitted[0]}x{rendered.fitted[1]}, {fit}, {dither}"
                    )
                except Exception as exc:  # noqa: BLE001 - report at click time
                    return {"ok": False, "error": f"cannot prepare the image: {exc}"}
            replaced = []
            if kind in ("interval", "nfc", "rail", "radio", "lockstop"):
                # only the newest choice matters: drop one that is still waiting
                replaced += [j for j in self.queue
                             if j["addr"] == addr and j["state"] == "pending" and j["kind"] == kind]
            if kind in ("image", "service"):        # no use showing the old picture once more first
                replaced += [j for j in self.queue if j["addr"] == addr and j["state"] == "pending"
                             and j["params"].get("source") == REDRAW]
            source = params.get("source")
            if source:
                # One pending image per tag from the same source (an InkService app):
                # a newer screen replaces the one still waiting, so a burst of button
                # presses costs the tag one transfer, not one per press. A job that
                # is already running is left alone.
                replaced += [j for j in self.queue
                             if j["addr"] == addr and j["state"] == "pending"
                             and j["params"].get("source") == source]
            if replaced:
                self.queue = [j for j in self.queue if not any(j is r for r in replaced)]
            job = {"id": next(self._jobs), "kind": kind, "addr": addr,
                   "label": label, "params": params,
                   "created": _row["queued_at"] if _row else time.time(),
                   "state": "pending", "error": None,
                   # A delivery that fails is retried at that tag's next poll instead of
                   # holding the worker (and every other tag) for the whole retry window.
                   "tries": 0, "not_before": 0.0}
            self.queue.append(job)
            self.status = f"queued: {label} for {addr:04X}"
        if kind == "firmware":
            threading.Thread(target=self._fw_ahead, args=(addr, str(params.get("path") or "")),
                             name="fw-ahead", daemon=True).start()
        for old in replaced:
            self._job_log(old, result="replaced", ended_at=time.time())
        if _row:
            job["db"], job["started"] = _row["id"], _row["first_start_at"]
            self._job_log(job, result="pending")
            self._prearm(addr)
            return {"ok": True, "queued": job["id"], "addr": f"{addr:04X}",
                    "label": label, "state": "pending"}
        if self.store is not None:
            try:
                job["db"] = self.store.add_job(f"{addr:04X}", kind, label, job["created"],
                                               self._job_params(params))
            except Exception:  # noqa: BLE001 - the history must not block a push
                pass
        self._prearm(addr)
        self._event("queue", f"{addr:04X}", label)
        return {"ok": True, "queued": job["id"], "addr": f"{addr:04X}",
                "label": label, "state": "pending"}

    # ── the queue after a restart ──────────────────────────────────────────
    NOT_AGAIN = {"read": "read it again", "mcjoin": "start the multicast update again",
                 "mcrepair": "start the multicast update again"}    # they need what was in memory
    ONCE = ("wipe", "id")       # never repeated when it may have happened already

    @staticmethod
    def _job_params(params: dict) -> dict:
        """What enqueue() needs to make the job again. The frames are made from the picture."""
        out = {k: v for k, v in params.items() if k not in ("staged", "staged_note")}
        if params.get("staged"):
            out["render"] = params["staged"][1]
        return out

    def restore_queue(self) -> int:
        """Queue again what still waited, or was being sent, when the server stopped. Call it
        before the apps and templates start: a newer screen then replaces the old one."""
        if self.store is None:
            return 0
        restored, dropped = 0, 0
        for row in self.store.unfinished_jobs():
            addr, kind, params = int(row["hex_id"], 16), row["kind"], row["params"]
            why = None
            try:
                if kind in self.NOT_AGAIN:
                    why = f"the server restarted: {self.NOT_AGAIN[kind]}"
                elif kind in self.ONCE and row["result"] == "running":
                    why = "the server stopped while this ran: look at the tag before you try again"
                elif kind == "lock":            # the key exchange starts over, with a new code
                    result = self.tagkeys.queue(addr, bool(params.get("show", True)))
                    why = result.get("error") or "replaced"
                else:
                    why = self._restore_job(row, addr, kind, params)
            except Exception as exc:  # noqa: BLE001 - one bad row must not stop the start
                why = f"could not be queued again: {exc}"
            if why in (None, "replaced"):
                restored += 1
            else:
                dropped += 1
                self._event("fail", row["hex_id"], f"{row['label']}: {why}"[:200])
            if why is not None:
                self.store.update_job(row["id"], result="replaced" if why == "replaced" else "failed",
                                      error=None if why == "replaced" else why[:200], ended_at=time.time())
        if restored:
            self._event("queue", None, f"{restored} command(s) from before the restart")
        return restored

    def _restore_job(self, row: dict, addr: int, kind: str, params: dict) -> str | None:
        """Put one stored job back under its own row. -> why not, or None."""
        render = params.pop("render", None)
        if kind == "image":
            from . import preview
            path = Path(params.get("path") or "")
            same = False
            if path.is_file():
                try:
                    same = preview.render(path, params.get("fit") or self.fit, params.get("dither") or self.dither,
                                          self._display_of(addr)).key == render
                except Exception:  # noqa: BLE001 - not a picture any more
                    pass
            if not same:                        # the file is gone or shows something else by now
                png = self.bitmap_png(render, "device") if render else None
                if png is None:
                    return "its picture is gone: send it again"
                folder = self.store.path.parent / "restored"
                folder.mkdir(parents=True, exist_ok=True)
                # the same name: it says which template or app the picture is of
                path = folder / (path.name or f"{addr:04X}.png")
                path.write_bytes(png)
                params.update(path=str(path), fit="stretch", dither="threshold")
        result = self.enqueue(kind, addr, row["label"], _row=row, **params)
        return None if result.get("ok") else str(result.get("error"))

    RE_IMG_ANSWER = re.compile(r"^(OK img|ERR \w+)")

    def display_key(self) -> str:
        """The hub whose own panel lists the tags: the primary one, unless that is closed or
        has no panel and another open hub does."""
        key = self.hub_key()
        if (self.panes[key].worker.is_open
                and self.hub_capabilities(key=key).get("show") is not False):
            return key
        return next((k for k in self.hub_keys() if self.panes[k].worker.is_open
                     and self.hub_capabilities(key=k).get("show")), key)

    def set_hub_panel(self, key: str, want: str) -> tuple[str | None, str]:
        """Make the hub draw for the panel its board has (E<n>). -> (HUB_PANELS name, "") or
        (None, why not). The hub forgets it at a reset, so this runs before every drawing and
        only sends when its banner says something else. The caller holds `display_busy`."""
        caps = self.hub_capabilities(probe=True, key=key)
        have = next((name for name, (_n, size, _land) in HUB_PANELS.items()
                     if size == caps.get("panel")), "2.6")
        if want in ("auto", have):
            return have, ""
        if caps.get("panel") is None:
            return None, "this hub firmware only knows the 2.6\" panel: flash 1.2.0-86 or later"
        number, size, _land = HUB_PANELS[want]
        pane = self.panes[key]
        with pane.hb_lock:
            with self.lock:
                start = pane.seq
            if not pane.worker.write(f"E{number}\n".encode("ascii")):
                return None, "the hub port is closed"
            match = self._wait_line(key, RE_PANEL_OK, start, HEARTBEAT_TIMEOUT_S)
        if match is None or match.group(2) != size:
            return None, f"the hub did not switch panels: {match.group(1) if match else 'no answer'}"
        with self.lock:
            seen = self.pane_caps.get(key)
            if seen is not None:
                seen["panel"] = size         # the banner is not printed again
        return want, ""

    def show_on_hub(self, bw, red) -> tuple[bool, str]:
        """Draw two planes on the hub's own panel over the open hub port.

        The caller holds `display_busy`. A repeated chunk is harmless (the hub ignores
        a chunk that is not the next one), BEGIN and END are sent once. The hub collects the
        picture in its flash and draws it after END. The serial line is also the panel's
        reset, so from END until its answer (~25 s) the port refuses every other write.
        """
        key = self.display_key()
        pane = self.panes[key]
        if not pane.worker.is_open:
            return False, "the hub port is closed"
        if not self._ping_hub(key, threading.Event()):
            return False, "the hub did not answer P"
        if not self.hub_capabilities(probe=True, key=key).get("show"):
            return False, "the hub firmware has no serial image command (banner lacks show=1)"
        self._unarm_all()       # re-armed by the display's caller when the panel is done
        msgs = list(hubhost.image_messages(bw, red, hubhost.SER_CHUNK, compress=False))
        for i, msg in enumerate(msgs):
            edge = i == 0 or i == len(msgs) - 1
            timeout = (hubhost.SHOW_BEGIN_TIMEOUT_S if i == 0
                       else hubhost.SHOW_END_TIMEOUT_S if edge else 2.0)
            line = (hubhost.build_img_line(msg) + "\n").encode("ascii")
            answer = None
            for _attempt in range(1 if edge else 5):
                with self.lock:
                    start = pane.seq
                last = i == len(msgs) - 1
                if not pane.worker.write(line, quiet_s=timeout if last else 0.0):
                    return False, "the hub port closed during the transfer"
                try:
                    match = self._wait_line(key, self.RE_IMG_ANSWER, start, timeout)
                finally:
                    if last:
                        pane.worker.end_quiet()
                answer = match.group(1) if match else None
                if answer == "OK img":
                    break
                time.sleep(0.2)
            if answer != "OK img":
                return False, f"message {i + 1}/{len(msgs)}: {answer or 'no answer'}"
        return True, ""

    def _prearm(self, addr: int, key: str | None = None) -> None:
        """Tell the tag's hub (`key`, when a transfer already runs over it) that data is
        queued for addr, so its next poll reply says "stay listening". Best effort: an
        older hub just answers ERR cmd."""
        with self.lock:
            key = key or self.hub_key_for(addr)
            moved = self._armed_on.get(addr, key) != key
        if moved:
            self._unarm(addr)           # the old hub must not answer for it any more
        with self.lock:
            pane = self.panes.get(key)
            ok = pane is not None and pane.worker.is_open and not self.display_busy
            # The hub holds PREARM_SLOTS tags. When they are taken, this tag waits for a slot
            # (_rearm_pending() hands them out, soonest poll first) instead of getting
            # "ERR full" and a poll that closes on cmd=00.
            if ok and addr not in self._armed and self._arms_on(key) >= self.PREARM_SLOTS:
                ok = False
        if not ok:
            return
        with self.lock:
            self._armed[addr] = time.time()
            self._armed_on[addr] = key
            start = pane.seq
        self._arm_also(addr, key)
        with self.lock:
            if addr in self._arming:        # one confirmation at a time per tag
                pane.worker.write(f"Q{addr:04x}\n".encode("ascii"))
                return
            self._arming.add(addr)
        pane.worker.write(f"Q{addr:04x}\n".encode("ascii"))
        threading.Thread(target=self._confirm_prearm, args=(key, addr, start),
                         name=f"prearm-{addr:04x}", daemon=True).start()

    RE_PREARM_ANSWER = re.compile(r"^(OK data|ERR \w+)")
    PREARM_TRIES = 4
    PREARM_WAIT_S = 0.6

    def _confirm_prearm(self, key: str, addr: int, start: int) -> None:
        """A pre-arm nobody answered is a push that silently misses its poll: the hub
        prints `OK data` for every Q it takes, so wait for it, send the Q again if it
        does not come, and leave a line in the log either way a tag was NOT armed."""
        pane = self.panes.get(key)
        answer = None
        try:
            for attempt in range(self.PREARM_TRIES):
                match = self._wait_line(key, self.RE_PREARM_ANSWER, start, self.PREARM_WAIT_S)
                if match is not None:
                    answer = match.group(1)
                    break
                with self.lock:
                    wanted = (self._armed_on.get(addr, key) == key      # it has not moved
                              and any(j["state"] == "pending" and j["addr"] == addr
                                      for j in self.queue))
                if (not wanted or pane is None or not pane.worker.is_open
                        or self.display_busy):
                    return                  # cancelled or delivered meanwhile: nothing to arm
                with self.lock:
                    start = pane.seq
                pane.worker.write(f"Q{addr:04x}\n".encode("ascii"))
                self.note(key, f"# pre-arm {addr:04X}: no answer from the hub, "
                               f"sent again ({attempt + 2}/{self.PREARM_TRIES})")
            if answer is None:
                with self.lock:
                    if self._armed_on.get(addr) == key:
                        self._disarmed(addr)
                self.note(key, f"# pre-arm {addr:04X}: the hub never answered, "
                               "the tag's next poll will NOT be flagged")
            elif answer != "OK data":
                with self.lock:
                    if self._armed_on.get(addr) == key:
                        self._disarmed(addr)
                self.note(key, f"# pre-arm {addr:04X}: the hub refused it ({answer}), "
                               "the tag's next poll will NOT be flagged")
        finally:
            with self.lock:
                self._arming.discard(addr)

    PREARM_SLOTS = 32       # the hub remembers this many tags at once (PREARM_SLOTS in its main.c)
    ARM_STALE_S = 2 * 3600.0  # forget an arm the hub never consumed (longest idle interval)

    def _rearm_pending(self, only: int | None = None) -> None:
        """Make sure the hub still has a pre-arm for every tag with a pending command.

        The tag parks its radio the moment a poll reply says nothing is queued, so a
        push can only reach it if the reply says "data follows" - and that needs the
        hub to hold a pre-arm when the poll arrives. A pre-arm is lost when the hub
        resets, when it was sent while the hub display owned the port, and when a
        tag's second queued command is still waiting after the first one started.
        Called for those moments; `only` limits it to one tag."""
        with self.lock:
            now = time.time()
            # an arm the hub never reported back (a lost RSP line) does not hold a slot for ever
            for addr, at in list(self._armed.items()):
                if now - at > self.ARM_STALE_S:
                    self._disarmed(addr)
            addrs: list[int] = []
            for job in self.queue:
                if job["state"] == "pending" and job["addr"] not in addrs:
                    addrs.append(job["addr"])
            if only is not None:
                addrs = [a for a in addrs if a == only]
            hub_of = {a: self.hub_key_for(a) for a in addrs}
            armed = [a for a in addrs if self._armed_on.get(a) == hub_of[a]]
            # not armed, or armed on a hub the tag has left
            addrs = [a for a in addrs if self._armed_on.get(a) != hub_of[a]]
            free = {key: self.PREARM_SLOTS - self._arms_on(key) for key in hub_of.values()}
        for addr in armed:              # another hub may have used up its arm
            self._arm_also(addr, hub_of[addr])
        # the tags that will poll soonest get the free slots of their own hub
        addrs.sort(key=self._predicted_poll)
        for addr in addrs:
            if free[hub_of[addr]] > 0:
                free[hub_of[addr]] -= 1
                self._prearm(addr)

    def queue_jobs(self) -> list[dict]:
        with self.lock:
            now = time.time()
            return [{"id": job["id"], "kind": job["kind"],
                     "addr": f"{job['addr']:04X}", "label": job["label"],
                     "state": job["state"], "age": round(now - job["created"], 1),
                     "error": job["error"]} for job in self.queue]

    def cancel_queue(self) -> dict:
        """Drop everything still pending, and stop the one that is running."""
        with self.lock:
            cancelled = 0
            dropped = []
            for job in self.queue:
                if job["state"] == "pending":
                    job["state"] = "cancelled"
                    cancelled += 1
                    dropped.append(job)
            if self.sending and self._cancel is not None:
                self._cancel.set()
            if self.dump.get("active") and getattr(self, "_dump_cancel", None):
                self._dump_cancel.set()
            self.status = (f"cancelled {cancelled} queued command(s)" if cancelled
                           else "nothing was queued")
        for job in dropped:
            self._job_log(job, result="cancelled", ended_at=time.time())
        for addr in {job["addr"] for job in dropped}:
            self._unarm(addr)
        if cancelled:
            self._event("cancel", None, f"{cancelled} queued command(s)")
        return {"ok": True, "cancelled": cancelled}

    def cancel_job(self, job_id: int) -> dict:
        """Cancel one queued command: drop it if it is waiting, stop it if it is running."""
        with self.lock:
            job = next((j for j in self.queue if j["id"] == job_id), None)
            if job is None:
                return {"ok": False, "error": f"no queued command {job_id}"}
            hex_code = f"{job['addr']:04X}"
            if job["state"] == "pending":
                job["state"] = "cancelled"
                self.status = f"cancelled the {job['kind']} command for {hex_code}"
                unarm = not any(j["addr"] == job["addr"] and j["state"] == "pending"
                                for j in self.queue)
            elif job["state"] == "running" and job.get("in_session"):
                job["stop"] = True      # a transfer that joined another: stopped on its own
                self.status = f"stopping the {job['kind']} command for {hex_code} ..."
                return {"ok": True, "stopping": True}
            elif job["state"] == "running":
                # the same stop the "Cancel all" button gives the running command
                stopped = False
                if self.sending and self._cancel is not None:
                    self._cancel.set()
                    stopped = True
                if self.dump.get("active") and getattr(self, "_dump_cancel", None):
                    self._dump_cancel.set()
                    stopped = True
                if not stopped:
                    return {"ok": False, "error": "it is a single frame already on its way"}
                self.status = f"stopping the {job['kind']} command for {hex_code} ..."
                return {"ok": True, "stopping": True}
            else:
                return {"ok": False, "error": "it has already finished"}
        self._job_log(job, result="cancelled", ended_at=time.time())
        self._event("cancel", hex_code, f"{job['kind']} command")
        if unarm:
            self._unarm(job["addr"])    # nothing left for it: its poll must not say "data"
        return {"ok": True, "cancelled": 1}

    def _job_log(self, job: dict, **fields) -> None:
        """Keep a queued command's progress in the database (Diagnostics: push timing)."""
        if self.store is None or not job.get("db") or self.closing:
            return
        try:
            self.store.update_job(job["db"], **fields)
        except Exception:  # noqa: BLE001 - the history must not break the queue
            pass

    def _job_started(self, job: dict) -> None:
        now = time.time()
        fields = {"result": "running", "last_start_at": now}
        if not job.get("started"):
            job["started"] = now
            fields["first_start_at"] = now
        self._job_log(job, **fields)

    LONG_JOBS = ("image", "service", "firmware", "read")    # run in a worker of their own
    JOB_TRIES = 2        # attempts before a queued delivery is reported failed
    JOB_RETRY_S = 5.0    # and the pause before it is offered again
    SLEPT_TRIES = 10     # check-ins it may sleep through (nothing was sent then: no failed attempt)

    def _slept(self, job: dict) -> bool:
        """This job ended because its tag slept: it waits for the next check-in instead."""
        with self.lock:
            if job["addr"] not in self._asleep:
                return False
            self._asleep.discard(job["addr"])
            job["slept"] = job.get("slept", 0) + 1
            return job["slept"] <= self.SLEPT_TRIES

    def _pump_queue(self, addr: int) -> None:
        """The tag at addr just polled: start its next pending command."""
        with self.lock:
            # A hub does one thing at a time, and there is one long transfer at a time over
            # all hubs: those share their state (sending, dump, transfer_result). A tag that
            # polls on any hub meanwhile is picked up by _after_job().
            key = self.hub_key_for(addr)
            if (self.sending or self.dump.get("active") or self.display_busy
                    or (self.flash.blocks_hub and self.flash.pane in (None, key))
                    or any(j["state"] == "running"
                           and (j["kind"] in self.LONG_JOBS or j.get("hub") == key)
                           for j in self.queue)):
                return
            now = time.time()
            if self._told_nothing(addr):
                # told "nothing queued", the tag is closing its receiver: a push now would burn
                # ~100 s of hub time on frames nobody hears. Stay pending; the caller re-arms
                # the hub for the tag's next poll.
                return
            job = next((j for j in self.queue
                        if j["state"] == "pending" and j["addr"] == addr
                        and j.get("not_before", 0.0) <= now), None)
            if job is None:
                return
            job["state"] = "running"
            job["hub"] = key
        self._job_started(job)
        threading.Thread(target=self._run_job, args=(job,),
                         name=f"job-{job['id']}", daemon=True).start()

    def _wait_transfer(self, timeout: float = 300.0) -> bool | None:
        """Wait for a threaded action to finish; None when it never did."""
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                busy = self.sending or self.dump.get("active")
                result = self.transfer_result
            if not busy:
                return result
            time.sleep(0.05)
        return None

    def _run_job(self, job: dict) -> None:
        kind, addr, params = job["kind"], job["addr"], job["params"]
        ok, error, outcome = False, None, None
        self._asleep.discard(addr)
        try:
            if kind in self.LONG_JOBS:      # (a short one may run beside a long one's end)
                with self.lock:
                    self.transfer_result = self.transfer_error = None
            if kind == "image":
                if not self.send(addr, image_path=params.get("path"),
                                 fit=params.get("fit"), dither=params.get("dither"),
                                 staged=params.get("staged")):
                    error = self.status
                else:
                    outcome = self._wait_transfer()
            elif kind == "firmware":
                started = self.flash_firmware(addr, str(params.get("path") or ""))
                if started.get("ok"):
                    outcome = self._wait_transfer()
                else:
                    error = started.get("error")
            elif kind == "service":
                started = self.service_image(addr, params.get("note"),
                                             params.get("alias"),
                                             staged=params.get("staged"))
                if started.get("ok"):
                    outcome = self._wait_transfer()
                else:
                    error = started.get("error")
            elif kind == "read":
                started = self.read_flash(addr, params.get("start", 0),
                                          params.get("length", 0x3000))
                if started.get("ok"):
                    outcome = self._wait_transfer()
                else:
                    error = started.get("error")
            elif kind == "id":
                finished = self.assign_id(addr, params.get("id"))
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "wipe":
                finished = self.factory_reset(addr)
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "interval":
                finished = self.set_poll_interval(addr, params.get("seconds"))
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "mcjoin":
                finished = self._mc_join(addr)
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "mcrepair":
                finished = self._mc_repair(addr)
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "radio":
                finished = self.set_tag_radio(addr, params.get("profile"), params.get("band"))
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "rail":
                finished = self.set_rail_mode(addr, params.get("off"))
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind in ("lock", "unlock"):
                finished = self.tagkeys.step(addr) if kind == "lock" else self.tagkeys.unlock(addr)
                if "again" in finished:         # the next step, at a next check-in
                    with self.lock:
                        if job["state"] == "running":
                            job["state"] = "pending"
                            job["not_before"] = time.time() + finished["again"]
                    self._prearm(addr)
                    self._after_job()
                    return
                ok, error = bool(finished.get("ok")), finished.get("error")
                if ok:
                    self._after_lock(addr) if kind == "lock" else self.channels.unlocked(addr)
            elif kind == "lockstop":
                finished = self.tagkeys.stop(addr)
                ok, error = bool(finished.get("ok")), finished.get("error")
            elif kind == "nfc":
                finished = self.write_nfc_link(addr)
                ok, error = bool(finished.get("ok")), finished.get("error")
            else:
                error = f"unknown queued command {kind!r}"
        except Exception as exc:  # noqa: BLE001 - one job must not kill the queue
            error = f"{type(exc).__name__}: {exc}"
        if outcome is not None:
            ok = bool(outcome)
        if not ok and error is None:
            error = (self.transfer_error if kind in self.LONG_JOBS else None) or "did not complete"
        slept = not ok and kind != "lock" and self._slept(job)
        if slept or not ok and kind != "lock" and job.get("tries", 0) < self.JOB_TRIES:
            with self.lock:
                job["tries"] = job.get("tries", 0) + (0 if slept else 1)
                job["state"] = "pending"       # back in the queue, not failed
                job["error"] = error
                job["not_before"] = time.time() + self.JOB_RETRY_S
            self._job_log(job, result="pending", tries=job["tries"], error=str(error)[:200])
            self.note(
                self.hub_key_for(addr),
                f"# {job['label']}: {addr:04X} did not hear it and is asleep, waiting for its next poll"
                if slept else
                f"# {job['label']} deferred (attempt {job['tries']}/{self.JOB_TRIES}),"
                " will retry at the next poll",
            )
            self._prearm(addr)                 # so that poll is armed when it comes
            self._after_job()
            return
        with self.lock:
            # A firmware "done" only means every frame was radio-acked by the hub; the
            # tag proves it took the update by rebooting and reporting the new build.
            job["state"] = "confirming" if (ok and kind == "firmware") else ("done" if ok else "failed")
            job["error"] = None if ok else error
            self.status = (f"{job['label']} delivered to {addr:04X}" if ok
                           else f"{job['label']} failed: {error}")
        self._job_log(job, result="done" if ok else "failed", ended_at=time.time(),
                      tries=job.get("tries", 0) + 1, error=None if ok else str(error)[:200])
        self._event("ok" if ok else "fail", f"{addr:04X}", job["label"])
        with self.lock:
            more = any(j["addr"] == addr and j["state"] == "pending" for j in self.queue)
        if not more:
            self._unarm(addr)       # a retry's arm would keep it listening for nothing
        self._after_job()

    def _after_lock(self, addr: int) -> None:
        """The tag is ours now: a phone that taps it should open our page, not the last owner's."""
        url, _why = self.nfc_link_for(addr)
        if url and (self.tag_meta.get(addr) or {}).get("nfc_url") != url:
            self.queue_nfc_link(addr)

    def _after_job(self) -> None:
        """The hub is free again: give back the pre-arms a long transfer took away, and
        start the next job for a tag that polled while this one ran and is still listening
        (Documentation/parallel-push-investigation.md, option 2) instead of making it wait
        out another whole interval."""
        self._rearm_pending()
        now = time.time()
        with self.lock:
            recent = sorted({j["addr"] for j in self.queue if j["state"] == "pending"
                             and now - self.tag_seen.get(j["addr"], 0.0) <= self.YIELD_WINDOW_S})
        for addr in recent:
            self._pump_queue(addr)

    def send(self, addr: int, fit: str | None = None, dither: str | None = None,
             image_path: str | None = None, staged=None) -> bool:
        with self.lock:
            if self.sending:
                self.status = "a transfer is already running"
                return False
            if self.display_busy:
                self.status = "the hub is redrawing its display, try again in a moment"
                return False
            if not image_path:
                self.status = "no image to send"
                return False
            image = Path(image_path)
            key = self.hub_key_for(addr)
            pane = self.panes[key]
            port = pane.spec.port
            if not port:
                self.status = "the hub pane has no port set"
                return False
            fit = fit or self.fit
            dither = dither or self.dither

        if not pane.worker.is_open:
            # The user asked for this, so open it rather than refusing - but say so,
            # because opening a port re-applies the modem lines.
            self.open_pane(key)
            if not pane.worker.is_open:
                with self.lock:
                    self.status = f"cannot open {port}: {pane.worker.error or 'unknown error'}"
                return False

        with self.lock:
            self.sending = True
            self.send_to = addr
            self.progress = ""
            self._cancel = threading.Event()
            self.status = f"sending {image.name} to {addr:04X} via {port} ..."
            cancel = self._cancel
        self._event("push", f"{addr:04X}", f"{image.name} ({fit}, {dither})")
        threading.Thread(
            target=self._send_worker,
            args=(key, port, addr, image, fit, dither, cancel, staged),
            name="send-image",
            daemon=True,
        ).start()
        return True

    def cancel(self) -> None:
        with self.lock:
            event = getattr(self, "_cancel", None)
            if not self.sending or event is None:
                return
            event.set()
            self.status = "cancelling after the current frame ..."

    def _send_worker(
        self, key: str, port: str, addr: int, path: Path, fit: str, dither: str, cancel,
        staged=None,
    ) -> None:
        """Mirrors hubhost.send_image(), with a cancellation check per frame.

        Runs over the port the pane already has open - see _wait_line() for why
        it must not close and reopen it. The frames come from shelfkit.preview,
        the same render the editor showed, so the preview cannot lie.
        """
        ok = False
        rendered = None
        try:
            self.note(key, f"# {path.name} -> {addr:04X} via {port}")

            try:
                from . import preview
            except Exception as exc:  # noqa: BLE001
                self.note(key, f"# previews need Pillow: {exc}")
                return

            if staged is not None:
                frames, render_key = staged
                self.note(key, f"# {path.name}: pre-rendered, {len(frames)} frames")
            else:
                try:
                    rendered = preview.render(path, fit, dither, self._display_of(addr))
                except Exception as exc:  # noqa: BLE001
                    self.note(key, f"# cannot render {path.name}: {exc}")
                    return
                self.note(
                    key,
                    f"# {path.name}: {rendered.source[0]}x{rendered.source[1]}"
                    f"{f', rotation {rendered.angle} deg' if rendered.angle else ''}"
                    f" -> {rendered.fitted[0]}x{rendered.fitted[1]}, {fit}, {dither}",
                )
                frames = Frames(rendered.bw, rendered.red, rendered.compress)
                render_key = rendered.key

            if not self._ping_hub(key, cancel):
                self.note(key, "# hub did not answer P - right port, hub flashed?")
                return
            # No pre-arm here (P8, power audit 2026-12-12): every push starts from the tag's
            # poll (_pump_queue), whose reply was already flagged by the pre-arm sent when the
            # job was queued. A Q sent now would only arm the NEXT poll, after the transfer:
            # the tag is told "data follows" with nothing queued, holds its receiver for the
            # whole listen window and stays in burst polling. A frame that fails re-arms
            # (_send_frame / _send_batch), and so does a deferred job.
            step = self._step_for(key)
            frames = self._frames_for(addr, self.partial.plan(addr, frames, key), key)
            self.note(
                key,
                f"# {len(frames)} DATA frames to send"
                + (" (128-byte chunks, windowed)" if self._big(addr, key) else "")
                + (f", {step} per command" if step > 1 else " (hub does not batch)"),
            )
            # Let the tag settle into receive after its poll before the first frame:
            # see hubhost.PUSH_SETTLE_S - without it every pre-rendered push failed 4/4.
            if cancel.wait(hubhost.PUSH_SETTLE_S):
                return
            if not frames:
                return
            heavy = self._heavy(frames)
            if heavy:
                # a long transfer ties the hub up: other tags polling meanwhile would be
                # told "data follows" and listen for nothing (re-armed when it is over)
                self._unarm_all(keep=addr)
            # Frame one is BEGIN: the tag resets the panel on it and cannot
            # acknowledge anything for a couple of seconds. Sent alone, with the
            # settle after it; in a batch the next frames land in that hole
            # and the whole batch fails on frame 2 (seen on hardware as BAT 2/8).
            if not self._send_frame(key, addr, frames[0], cancel):
                if cancel.is_set():
                    self.note(key, f"# cancelled at frame 1/{len(frames)}")
                else:
                    self.transfer_error = f"it stopped answering at frame 1/{len(frames)} ({self.last_answer})"
                    self.note(key, f"# gave up at frame 1/{len(frames)} "
                                   f"(last hub answer: {self.last_answer})")
                return
            with self.lock:
                self.progress = f"1/{len(frames)}"
            main = {"job": None, "key": key, "addr": addr, "frames": frames, "sent": 1,
                    "ready_at": time.monotonic() + hubhost.BEGIN_SETTLE_S}
            sessions = [main]
            main_ok = None
            # Serve whichever session's wait is over; while all of them wait, let a tag
            # that just polled join (compressed labels only, MAX_SESSIONS at a time).
            while sessions:
                if cancel.is_set():
                    for other in sessions:
                        if other is not main:
                            self._session_fail(other["job"], "cancelled with the running transfer")
                    self.note(key, f"# cancelled at frame {main['sent'] + 1}/{len(frames)}"
                              if main in sessions else "# cancelled")
                    break
                for other in [x for x in sessions if x is not main and x["job"].get("stop")]:
                    sessions.remove(other)
                    with self.lock:
                        other["job"]["state"] = "cancelled"
                        other["job"].pop("in_session", None)
                    self._job_log(other["job"], result="cancelled", ended_at=time.time())
                if (step > 1 and not heavy and main in sessions
                        and len(sessions) < self.MAX_SESSIONS):
                    joined = self._session_admit({x["addr"] for x in sessions}, cancel)
                    if joined is not None:
                        sessions.append(joined)
                        continue
                now = time.monotonic()
                ready = [x for x in sessions if x["ready_at"] <= now]
                if not ready:
                    wait = min(x["ready_at"] for x in sessions) - now
                    cancel.wait(min(wait, self.ADMIT_POLL_S)
                                if step > 1 and not heavy and main in sessions else wait)
                    continue
                current = min(ready, key=lambda x: x["ready_at"])
                before = current["sent"]
                sent_ok, complete = self._session_step(
                    current, step, cancel,
                    window=None if current is main else self.SESSION_WINDOW_S)
                if current is main:
                    with self.lock:
                        self.progress = f"{main['sent']}/{len(frames)}"
                    if sent_ok and main["sent"] // 50 != before // 50:
                        self.note(key, f"# frame {main['sent']}/{len(frames)}")
                if not sent_ok:
                    sessions.remove(current)
                    if current is main:
                        main_ok = False
                        if not cancel.is_set():
                            self.transfer_error = f"it stopped answering at frame {before + 1}/{len(frames)} ({self.last_answer})"
                            self.note(key, f"# gave up at frame {before + 1}/{len(frames)} "
                                           f"(last hub answer: {self.last_answer})")
                    else:
                        self._session_defer(current["job"],
                                            f"batch not acknowledged ({self.last_answer})")
                    continue
                if complete:
                    sessions.remove(current)
                    if current is main:
                        main_ok = True
                    else:
                        self._session_done(current["key"], current["job"])
            if main_ok is not True:
                return
            # Done as far as the hub is concerned. The tag acknowledged END and now
            # refreshes its panel on its own (about 15 s, radio parked): nothing more
            # can be sent to it or learned from it until its next poll, so the queue
            # moves on to the next tag instead of waiting the refresh out here.
            ok = True
            self.partial.done(addr)
            self.note(key, f"# {addr:04X} has the image, its panel is refreshing")
        except Exception as exc:  # noqa: BLE001 - never leave the bar stuck on Cancel
            self.note(key, f"# send error: {exc}")
            self._event("error", f"{addr:04X}", str(exc)[:120])
        finally:
            with self.lock:
                if ok:
                    self.tag_push[addr] = (path.name, time.time(), render_key)
                self.transfer_result = ok
                self.sending = False
                self.send_to = None
                self.progress = ""
                self.status = "image sent" if ok else "not sent - see the log"
                more = any(j["addr"] == addr and j["state"] == "pending" for j in self.queue)
            if ok and not more:
                self._unarm(addr)               # drop any pre-arm a retry left behind
            if self.store is not None:
                # Durable: the Fleet row and its thumbnail survive a restart.
                try:
                    if rendered is not None:
                        self.store.put_bitmap(rendered, name=path.name)
                    if ok:
                        self.store.record_push(
                            f"{addr:04X}", path.name, render_key
                        )
                except Exception as exc:  # noqa: BLE001 - storage must not break a push
                    self.note(key, f"# storage: {exc}")
                self._event("ok" if ok else "fail", f"{addr:04X}", path.name)


def _cut_at_zend(group: list[bytes]) -> list[bytes]:
    """A ZEND closes its batch: the tag decodes the plane right after it and cannot
    acknowledge frames that would follow in the same batch."""
    for k, frame in enumerate(group):
        if frame and frame[0] == hubhost.OP_ZEND:
            return group[:k + 1]
    return group


def _split_cursor(value: str | None) -> tuple[int, int]:
    """Parse an "epoch:seq" cursor, tolerating a missing or malformed one."""
    if not value:
        return 0, 0
    epoch, _, seq = str(value).partition(":")
    try:
        return int(epoch), int(seq or 0)
    except ValueError:
        return 0, 0
