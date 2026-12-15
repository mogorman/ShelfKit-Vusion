"""Flash a tag or hub from the web page: vendor debugger, AXSDB (RP2350 adapter or the Pi's
GPIO pins), or serial bootloader.

Four methods, one status view. All run in a background thread and report the same four
steps, so the page shows them the same way:

    connect  ->  erase  ->  program  ->  run

debugger   Runs  `axsdb.exe --eraseall --flashprog <file.hex>`  from AXSDB's own `bin`
           folder (it reads init.tcl from there). The tool prints one line per phase:

               Programming Serial 39DC0854     connect (the debugger found the chip)
               Bulk erase...                   erase
               Flash program...                program
               Run program...                  run

           and its exit code says whether it worked. `--eraseall` wipes the WHOLE chip,
           bootloader included, so only a `*-full-*.hex` (bootloader + application) is a
           safe thing to give it. Anything else needs `allow_partial`.

rp2350     Uses the normal-unlock Python client in ShelfKit-Firmware/tooling/axsdb_tool.
           It preflights every page, erases/programs/verifies each 1 KiB page, compares the
           full application readback, preserves calibration, then resets and runs the target.
           A locked chip is refused (bulk-flash.cmd erases those). A partial image needs allow_partial.

gpio       The same client and steps as rp2350, with the debug wire on a Raspberry Pi's own
           header pins (axsdb_gpio.py). Offered on a Pi only. It does everything in one go: a chip that
           still has its original firmware, and so its lock, is erased completely and reset first,
           and an application gets the newest bootloader with it.

serial     The same protocol as ShelfKit-Firmware/tooling/axsem-flasher.py (kept as the
           command-line tool): hold BOOT (DTR) through a reset (RTS) to enter the mask-ROM
           bootloader at 38400, `?` for the banner, `K` to erase the application, the HEX
           lines, `R` to run. The port belongs to one of the server's panes, so that pane is
           closed for the transfer and reopened afterwards.

Nothing is flashed while a push, a read-back or the hub's panel redraw is running, and
the queue holds its commands until the flash is over.
"""

from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import replace
from pathlib import Path

from . import serial_link

BOOTLOADER_BAUD = 38400
AXSDB_TIMEOUT_S = 180            # a stuck debugger must not hold the page forever
PROGRAM_TRIES = 2           # a byte that did not take: the whole image again
ERASE_WAIT_S = 15.0
LOG_LINES = 400

STEPS = ("connect", "erase", "program", "run")
LABELS = {
    "debugger": {"connect": "Find the chip", "erase": "Erase the chip",
                 "program": "Write the firmware", "run": "Start the program"},
    "serial": {"connect": "Enter the bootloader", "erase": "Erase the application",
               "program": "Write the firmware", "run": "Start the program"},
    "rp2350": {"connect": "Connect and preflight", "erase": "Erase, write and verify pages",
               "program": "Verify the full image", "run": "Start the program"},
}
LABELS["gpio"] = LABELS["rp2350"]
METHOD_NAMES = {"debugger": "debugger", "serial": "serial bootloader", "rp2350": "RP2350 AXSDB",
                "gpio": "Raspberry Pi GPIO pins"}

RE_SERIAL = re.compile(r"^\s*Programming\s+Serial\s+(\S+)", re.I)
RE_ERASE = re.compile(r"^\s*Bulk\s+erase", re.I)
RE_PROGRAM = re.compile(r"^\s*Flash\s+program", re.I)
RE_RUN = re.compile(r"^\s*Run\s+program", re.I)

AXSDB_NAMES = ("axsdb.exe", "axsdb")

# Cache resolve_axsdb() for 30 s, keyed on (setting, AXSDB_NAMES, PATH), so /api/poll
# does not scan PATH with shutil.which() on every request.
_AXSDB_CACHE: dict[tuple, tuple[float, tuple[str | None, bool]]] = {}
_AXSDB_TTL_S = 30.0
# Cache hex_files() per folder using the folder's mtime_ns + 2 s TTL (so in-place file
# overwrites are also noticed promptly while avoiding repeated directory globs per poll).
_HEX_CACHE: dict[str, tuple[int, float, list[dict]]] = {}
_HEX_TTL_S = 2.0


def _printable(text: str) -> str:
    """Keep only printable ASCII; a wrong-baud reply is otherwise unreadable noise."""
    return "".join(ch for ch in text if 32 <= ord(ch) < 127).strip()


def resolve_axsdb(setting: str) -> tuple[str | None, bool]:
    """Find axsdb from the Settings value. Returns (path or None, found by itself).

    The setting may name the program or the folder holding it. Empty means "look for
    it": on PATH, then the default ON Semiconductor install.
    """
    text = (setting or "").strip().strip('"')
    key = (text, AXSDB_NAMES, os.environ.get("PATH", ""))
    now = time.monotonic()
    hit = _AXSDB_CACHE.get(key)
    if hit is not None and now - hit[0] < _AXSDB_TTL_S:
        return hit[1]
    result = _resolve_axsdb_uncached(text)
    if len(_AXSDB_CACHE) > 32:
        _AXSDB_CACHE.clear()
    _AXSDB_CACHE[key] = (now, result)
    return result


def _resolve_axsdb_uncached(text: str) -> tuple[str | None, bool]:
    if text:
        path = Path(text).expanduser()
        if path.is_dir():
            for name in AXSDB_NAMES:
                if (path / name).is_file():
                    return str(path / name), False
            return None, False
        if path.is_file() and path.name.lower() in AXSDB_NAMES:
            return str(path), False
        return None, False
    import shutil

    found = shutil.which("axsdb")
    if found:
        return found, True
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
        if base:
            candidate = Path(base) / "ON Semiconductor" / "AXSDB" / "bin" / "axsdb.exe"
            if candidate.is_file():
                return str(candidate), True
    return None, False


def axsdb_problem(setting: str) -> str | None:
    """Why this Settings value can't be used, or None. Empty is always fine."""
    if not (setting or "").strip():
        return None
    exe, _ = resolve_axsdb(setting)
    if exe is None:
        return ("No axsdb.exe was found there. Give the path to axsdb.exe, or to the folder "
                "that holds it, such as C:\\Program Files (x86)\\ON Semiconductor\\AXSDB\\bin")
    return None


def same_port(a: str, b: str) -> bool:
    return bool(a) and bool(b) and a.strip().casefold() == b.strip().casefold()


# Release/ also holds the other boards' builds (Io, Ganymede, Saturn, Juno, Mariner, Voyager,
# Hubble, AXSDB: Documentation/fleet/README.md). They are not AX8052 images: never offer them to a
# Europa tag or a Galileo hub. The AX8052 ones are shelfkit-europa*, shelfkit-callisto*, shelfkit-galileo* and
# shelfkit-ax8052-bootloader*. The names before the fleet layout (2026-12-15) are listed too.
OTHER_FAMILIES = ("shelfkit-io", "shelfkit-ganymede", "shelfkit-saturn", "shelfkit-juno",
                  "shelfkit-mariner", "shelfkit-voyager", "shelfkit-hubble", "shelfkit-axsdb",
                  "shelfkit-texas", "shelfkit-silabs", "shelfkit-solum", "shelfkit-g1probe",
                  "shelfkit-rp2350", "shelfkit-power-meter")
# board ids (shelfboard.h) of the images this flasher may program: Europa, Callisto, Galileo
AX8052_BOARDS = (0x11, 0x14, 0xA1)


def axsem_image(name: str) -> bool:
    return not name.lower().startswith(OTHER_FAMILIES)


def hex_kind(name: str) -> str:
    low = name.lower()
    if "-code-" in low:
        return "code"
    if "-full-" in low:
        return "full"
    if "bootloader" in low:
        return "bootloader"
    if "hub" in low or "galileo" in low:
        return "hub"
    return "app"


def hex_files(folder: Path) -> list[dict]:
    """Every .hex in Release/, newest first, with what kind of image it is."""
    key = str(folder)
    now = time.monotonic()
    try:
        dir_mtime = folder.stat().st_mtime_ns
    except OSError:
        _HEX_CACHE.pop(key, None)
        return []
    hit = _HEX_CACHE.get(key)
    if hit is not None and hit[0] == dir_mtime and now - hit[1] < _HEX_TTL_S:
        return [dict(item) for item in hit[2]]
    try:
        entries = []
        with os.scandir(folder) as it:
            for entry in it:
                if entry.name.lower().endswith(".hex") and axsem_image(entry.name):
                    try:
                        st = entry.stat()
                    except OSError:
                        continue
                    entries.append((st.st_mtime, st.st_size, entry.name, Path(entry.path)))
        entries.sort(key=lambda item: item[0], reverse=True)
    except OSError:
        return []
    from . import firmware
    out = []
    for mtime, size, name, path in entries:
        info = firmware.file_info(path)
        out.append({"name": name, "path": str(path), "size": size,
                    "kind": hex_kind(name), "build": info["text"] if info else None,
                    "mtime": mtime})
    _HEX_CACHE[key] = (dir_mtime, now, out)
    return [dict(item) for item in out]


def _split_vector(line: str) -> list[str]:
    """The AX8052 bootloader moves the reset vector (0x0000-0x0002), then compares it wrongly:
    it always reports a write error for that record and drops what comes after the vector. So
    the vector goes as a record of its own, and the rest of the record after it."""
    raw = bytes.fromhex(line[1:]) if line.startswith(":") else b""
    if len(raw) < 5 or raw[1:4] != b"\0\0\0" or raw[0] < 3:
        return [line]
    out = []
    for at, data in ((0, raw[4:7]), (3, raw[7:4 + raw[0]])):
        if data:
            row = bytes([len(data), 0, at, 0]) + data
            out.append(":" + (row + bytes([-sum(row) & 0xFF])).hex().upper())
    return out


class Flasher:
    """One flash at a time, with the progress the page draws."""

    def __init__(self, app) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._proc: subprocess.Popen | None = None
        self.active = False
        self.pane: str | None = None
        self.port: str | None = None    # the serial port a serial flash holds
        self.on_hub_port = False        # a serial flash through the hub's own port
        self._reset()

    @property
    def blocks_hub(self) -> bool:
        """True while a flash holds the hub's port; the debugger and a flash through
        any other port leave the hub free to carry on."""
        return self.active and self.on_hub_port

    def _reset(self) -> None:
        self.method = None
        self.file = None
        self.check = False            # only looking whether the chip answers
        self.locked = False           # the chip answered, and has its original firmware's lock
        self.steps = {key: {"state": "waiting", "detail": ""} for key in STEPS}
        self.result = None            # "ok" | "failed" | "cancelled"
        self.error = None
        self.serial_no = None
        self.started = None
        self.finished = None
        self.log: list[str] = []
        self.log_n = 0

    # ── what the page reads ───────────────────────────────────────────────
    def info(self, full: bool = False) -> dict:
        with self._lock:
            labels = LABELS.get(self.method or "debugger")
            out = {
                "active": self.active,
                "method": self.method,
                "file": self.file,
                "check": self.check,
                "locked": self.locked,
                "pane": self.pane,
                "port": self.port,
                "steps": [{"key": key, "label": labels[key], **self.steps[key]}
                          for key in STEPS],
                "result": self.result,
                "error": self.error,
                "serial": self.serial_no,
                "started": self.started,
                "finished": self.finished,
                "log_n": self.log_n,
            }
            if full:
                out["log"] = list(self.log)
        exe, detected = resolve_axsdb(self.app.prefs.get("axsdb_path", ""))
        out["axsdb"] = {"path": self.app.prefs.get("axsdb_path", ""), "exe": exe,
                        "found": exe is not None, "detected": detected,
                        "offered": os.name == "nt"}     # the vendor's debugger is a Windows program
        if getattr(getattr(self.app, "gpio", None), "model", None):
            from . import axsdb_gpio
            out["gpio"] = axsdb_gpio.info(self.app)
        else:
            out["gpio"] = None
        return out

    # ── recording ─────────────────────────────────────────────────────────
    def _wake(self) -> None:
        wake = getattr(self.app, "wake_pollers", None)
        if wake is not None:
            wake()

    def _say(self, text: str) -> None:
        with self._lock:
            self.log.append(f"{time.strftime('%H:%M:%S')}  {text}")
            if len(self.log) > LOG_LINES:
                del self.log[:len(self.log) - LOG_LINES]
            self.log_n += 1
        self._wake()

    def _step(self, key: str, state: str, detail: str | None = None) -> None:
        with self._lock:
            self.steps[key]["state"] = state
            if detail is not None:
                self.steps[key]["detail"] = detail
        self._wake()

    def _running(self) -> str | None:
        with self._lock:
            return next((k for k in STEPS if self.steps[k]["state"] == "running"), None)

    def _advance(self, to: str) -> None:
        """Mark every step before `to` done and `to` running."""
        with self._lock:
            for key in STEPS:
                if key == to:
                    break
                if self.steps[key]["state"] in ("waiting", "running"):
                    self.steps[key]["state"] = "done"
            self.steps[to]["state"] = "running"

    # ── starting ──────────────────────────────────────────────────────────
    def start(self, method: str, path: str, pane_key: str | None = None,
              allow_partial: bool = False, port: str | None = None,
              bootloader: bool = False, check: bool = False) -> dict:
        """Start a flash. A serial flash goes through `port` when given (any serial port:
        a hub's or debug port's own, or one no pane uses), else through pane `pane_key`.
        Over GPIO: `bootloader` adds the newest bootloader in Release/ to an application, and
        `check` only looks whether the chip answers (no file needed, nothing is written).
        An application always gets the bootloader there, unless `allow_partial`."""
        app = self.app
        if check and method != "gpio":
            return {"ok": False, "error": "Only the GPIO wiring can be checked."}
        if method not in ("debugger", "serial", "rp2350", "gpio"):
            return {"ok": False, "error": "Choose the USB debugger, RP2350 AXSDB, or serial bootloader."}
        if method == "gpio":
            from . import axsdb_gpio
            problem = axsdb_gpio.problem(app)
            if problem:
                return {"ok": False, "error": problem}
            if check:
                return self._launch(method, None, axsdb_gpio.wired_pane(app), None)
        file = Path(str(path or ""))
        if file.suffix.lower() != ".hex" or not file.is_file():
            return {"ok": False, "error": "Pick a .hex file that exists."}
        kind = hex_kind(file.name)
        if not axsem_image(file.name):
            return {"ok": False, "error": f"{file.name} is built for another chip family, "
                                          "not the AX8052 this flasher programs."}
        from .firmware import board_name, file_board
        board = file_board(file)
        if board is not None and board not in AX8052_BOARDS:
            return {"ok": False, "error": f"{file.name} is built for {board_name(board)}, "
                                          "not an AX8052 board (Europa, Callisto or Galileo)."}

        exe = None
        if method == "debugger":
            exe, _ = resolve_axsdb(app.prefs.get("axsdb_path", ""))
            if exe is None:
                return {"ok": False,
                        "error": "AXSDB wasn't found. Set its location in Settings."}
            if kind != "full" and not allow_partial:
                return {"ok": False, "needs_confirm": True,
                        "error": f"{file.name} has no bootloader in it, and the debugger erases "
                                 "the whole chip first. Flash a *-full-* image, or confirm "
                                 "that you want the bootloader gone."}
        if method == "gpio" and (bootloader or kind in ("app", "hub") and not allow_partial) and kind != "full":
            from . import axsdb_gpio
            try:
                file = axsdb_gpio.with_bootloader(file)
            except (OSError, ValueError) as exc:
                return {"ok": False, "error": str(exc)}
            kind = "full"
        if method in ("rp2350", "gpio") and kind != "full" and not allow_partial:
            adapter = "RP2350" if method == "rp2350" else "GPIO"
            return {"ok": False, "needs_confirm": True,
                    "error": f"{file.name} has no bootloader in it, and the {adapter} full flash "
                             "erases every application page through 0xFBFF. Flash a *-full-* "
                             "image, or confirm that you want the bootloader gone."}
        pane = None
        spec = None
        if method == "gpio":
            from . import axsdb_gpio
            pane = axsdb_gpio.wired_pane(app)
        if method in ("serial", "rp2350"):
            port = str(port or "").strip().strip('"')
            if port:
                if len(port) > 200:
                    return {"ok": False, "error": "Pick a serial port."}
                # a port a pane holds goes through that pane: it is closed and reopened
                pane = next((p for p in app.panes.values()
                             if not p.removed and p.spec.port
                             and serial_link.port_id(p.spec.port) == serial_link.port_id(port)), None)
                if pane is None:
                    spec = serial_link.PortSpec(name=port, port=port)
            else:
                pane = app.panes.get(pane_key or "")
                if pane is None or not pane.spec.port:
                    return {"ok": False, "error": "Pick a serial port."}
            if pane is not None:
                spec = pane.spec
        if method == "serial" and serial_link.is_network(spec.port):
            return {"ok": False, "error": "This hub is behind a Wi-Fi bridge, which has no wires to its RESET "
                                          "and BOOT. Connect it to a serial adapter to flash it."}
        if method == "rp2350" and serial_link.usb_board(spec.port) != "AXSDB (RP2350)":
            return {"ok": False, "error": f"{spec.port} is not an RP2350 AXSDB "
                                          "(USB CAFE:4014). Pick the adapter's port."}
        return self._launch(method, file, pane, spec, exe)

    def _launch(self, method: str, file: Path | None, pane, spec, exe: str | None = None) -> dict:
        app = self.app
        name = file.name if file is not None else "the wiring check"
        with app.lock:
            if self.active:
                return {"ok": False, "error": "A flash is already running. Wait for it to finish."}
            # The debugger never touches the hub, and a flash through another serial port
            # doesn't either, so those run alongside it. Only a flash of the hub itself (its
            # own port, or the GPIO pins it is wired to) has to wait for the hub to be idle.
            on_hub = method == "gpio" and pane is not None
            if method in ("serial", "rp2350"):
                on_hub = any((pane is not None and pane.key == key)
                             or serial_link.port_id(spec.port) == serial_link.port_id(app.panes[key].spec.port)
                             for key in app.hub_keys())
            if on_hub and app._transfer_running():
                return {"ok": False,
                        "error": "The hub is busy with a transfer on this port. Wait for it, "
                                 "or flash through the other port."}
            self.active = True
            self.on_hub_port = on_hub
            self.pane = pane.key if pane is not None else None
            self.port = spec.port if spec is not None else None
            app.status = f"flashing {name}"
        self._cancel.clear()
        with self._lock:
            self._reset()
            self.method = method
            self.file = name
            self.check = file is None
            self.started = time.time()
        self._say(f"Flashing {name} with the {METHOD_NAMES[method]}" if file is not None else
                  f"Checking the wiring to the {METHOD_NAMES[method]}: nothing is written")
        app._event("flash", None, f"{name} via {method}")
        runner = {"debugger": self._run_debugger, "serial": self._run_serial,
                  "rp2350": self._run_rp2350, "gpio": self._run_gpio}[method]
        args = {"debugger": (exe, file), "gpio": (file, pane)}.get(method, (pane, spec, file))
        threading.Thread(target=self._guard, args=(runner, *args), name="flash",
                         daemon=True).start()
        return {"ok": True}

    def cancel(self) -> dict:
        if not self.active:
            return {"ok": False, "error": "Nothing is being flashed."}
        self._cancel.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        self._say("Stop requested. The chip may be left half-programmed.")
        return {"ok": True}

    def _guard(self, runner, *args) -> None:
        """Run a flash; whatever happens, finish the record and free the hub."""
        result, error = "failed", None
        try:
            result, error = runner(*args)
        except Exception as exc:  # noqa: BLE001 - a flash must always end in a result
            error = f"{type(exc).__name__}: {exc}"
        if self._cancel.is_set() and result != "ok":
            result, error = "cancelled", "Stopped before it finished. Flash again to recover."
        running = self._running()
        if running is not None:
            self._step(running, "done" if result == "ok" else "failed")
        with self._lock:
            self.result = result
            self.error = error
            self.finished = time.time()
        self._say({"ok": "The chip answers." if self.check else "Flashed.", "cancelled": "Cancelled."}.get(result, f"Failed. {error or ''}"))
        self.app._event("flash", None, f"{self.file}: {result}" + (f" ({error})" if error else ""))
        with self.app.lock:
            self.active = False
            self.pane = None
            self.port = None
            self.app.status = {"ok": "flash finished", "cancelled": "flash cancelled"}.get(
                result, "flash failed")
        self._wake()

    # ── the debugger ──────────────────────────────────────────────────────
    def _run_debugger(self, exe: str, file: Path) -> tuple[str, str | None]:
        import subprocess

        cmd = [exe, "--eraseall", "--flashprog", str(file)]
        self._say("Running: " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
        self._advance("connect")
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                cwd=str(Path(exe).parent),            # init.tcl is read from here
                bufsize=0, creationflags=flags)
        except OSError as exc:
            return "failed", f"Couldn't start AXSDB: {exc}"
        self._proc = proc
        timer = threading.Timer(AXSDB_TIMEOUT_S, proc.kill)
        timer.start()
        tail: list[str] = []
        pending = ""
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                pending += chunk.decode("utf-8", "replace")
                # a progress bar redraws its line with \r, so split on either
                *lines, pending = re.split(r"\r\n|\r|\n", pending)
                for line in lines:
                    self._axsdb_line(line, tail)
            if pending.strip():
                self._axsdb_line(pending, tail)
            code = proc.wait()
        finally:
            timer.cancel()
            self._proc = None
        if self._cancel.is_set():
            return "cancelled", None
        if code == 0:
            return "ok", None
        reason = " ".join(tail[-3:]) or "AXSDB gave no reason"
        return "failed", f"AXSDB exited with code {code}. {reason}"

    def _axsdb_line(self, line: str, tail: list[str]) -> None:
        text = line.strip()
        if not text:
            return
        self._say(text)
        tail.append(text)
        match = RE_SERIAL.match(text)
        if match:
            with self._lock:
                self.serial_no = match.group(1)
            self._step("connect", "running", f"Serial {match.group(1)}")
        elif RE_ERASE.match(text):
            self._advance("erase")
        elif RE_PROGRAM.match(text):
            self._advance("program")
        elif RE_RUN.match(text):
            self._advance("run")

    # ── the RP2350 AXSDB ──────────────────────────────────────────────────
    def _run_rp2350(self, pane, spec, file: Path) -> tuple[str, str | None]:
        from .rp2350 import run_flash

        app = self.app
        was_open = pane is not None and pane.worker.is_open
        if was_open:
            pane.worker.close()
            self._say(f"Closed {spec.port} for the transfer")
        try:
            return run_flash(self, serial_link.resolve_port(spec.port), file)
        finally:
            if was_open:
                pane.worker.open()
                self._say(f"Reopened {pane.spec.port}")
                app.note(pane.key, "# reopened after flashing")

    # ── the Raspberry Pi's GPIO pins ──────────────────────────────────────
    def _run_gpio(self, file: Path | None, pane=None) -> tuple[str, str | None]:
        from . import axsdb_gpio
        return axsdb_gpio.run(self, file, pane)

    # ── the serial bootloader ─────────────────────────────────────────────
    def _run_serial(self, pane, spec, file: Path) -> tuple[str, str | None]:
        """Flash through `spec.port`. `pane` is the pane that owns the port, or None for a
        port no pane uses; a pane's port is closed for the transfer and reopened after."""
        app = self.app
        was_open = pane is not None and pane.worker.is_open
        if was_open:
            pane.worker.close()
            self._say(f"Closed {spec.port} for the transfer")
        ser = None
        try:
            spec = replace(spec, baud=BOOTLOADER_BAUD)
            ser = serial_link._make_serial(spec)
            serial_link._set_line(ser, "dtr", False)
            serial_link._set_line(ser, "rts", False)
            try:
                ser.open()
            except Exception as exc:  # noqa: BLE001 - pyserial raises several types
                return "failed", f"Couldn't open {spec.port}: {exc}"
            return self._bootloader_flash(ser, file)
        finally:
            if ser is not None:
                try:
                    ser.close()
                except Exception:  # noqa: BLE001
                    pass
            if was_open:
                pane.worker.open()
                self._say(f"Reopened {pane.spec.port}")
                app.note(pane.key, "# reopened after flashing")

    @staticmethod
    def _read_line(ser, wait: float) -> str:
        """One line from the port, or what arrived when `wait` seconds ran out."""
        end = time.time() + wait
        buf = bytearray()
        while time.time() < end:
            chunk = ser.read(1)
            if not chunk:
                continue
            if chunk in (b"\n", b"\r"):
                if buf:
                    break
                continue
            buf += chunk
        return buf.decode("utf-8", "replace").strip()

    def _drain(self, ser) -> list[str]:
        out = []
        for _ in range(20):
            line = self._read_line(ser, 0.05)
            if not line:
                break
            out.append(line)
        return out

    def _errors(self, ser) -> list[str]:
        """What the bootloader complained about. It reads back what it wrote, and answers only
        when something is wrong, or for a record type it has no use for."""
        said = self._drain(ser)
        for line in said:
            self._say(f"Bootloader: {line}")
        return [line for line in said if "ERR" in line and "ignored" not in line]

    def _erase_and_program(self, ser, file: Path) -> tuple[str, str | None] | None:
        """None = written, and the bootloader has no complaints."""
        self._advance("erase")
        ser.write(b"K")
        end = time.time() + ERASE_WAIT_S
        answer = ""
        while time.time() < end and "OK" not in answer:
            answer = self._read_line(ser, 1.0)
            if answer:
                self._say(f"Erase: {answer}")
        if "OK" not in answer:
            return "failed", "The bootloader didn't confirm the erase."

        lines = [ln.strip() for ln in file.read_text(encoding="ascii", errors="replace").splitlines()
                 if ln.strip()]
        self._advance("program")
        self._say(f"Programming {len(lines)} lines")
        errors = []
        for index, line in enumerate(lines, start=1):
            if self._cancel.is_set():
                return "cancelled", None
            parts = _split_vector(line)
            for part in parts:
                vector = part.startswith(":03000000")
                if vector:              # whatever is said before it is about something else
                    errors += self._errors(ser)
                ser.write((part + "\n").encode())
                time.sleep(0.01)        # the bootloader has no flow control
                if vector:
                    errors += self._errors(ser)[1:]
            if index % 20 == 0 or index == len(lines):
                self._step("program", "running", f"{index}/{len(lines)}")
        errors += self._errors(ser)
        return ("failed", f"The bootloader reported: {errors[0]}") if errors else None

    def _bootloader_flash(self, ser, file: Path) -> tuple[str, str | None]:
        self._advance("connect")
        # BOOT (DTR) held low through a reset (RTS) selects the bootloader, and it
        # must STAY low: the AX8052 bootloader jumps to the installed app the moment
        # BOOT reads high, so releasing it before '?' lets the app steal the reset
        # and the banner never comes (worse over the hub's WS, whose round-trip is
        # far longer than a direct serial port). _run_serial's reopen releases it.
        banner = ""
        for attempt in range(3):
            # BOOT low through a reset pulse enters the serial bootloader. Redo
            # the whole dance on each attempt: if the first reset raced the app
            # or the line was noisy, a fresh pulse is what recovers it.
            serial_link._set_line(ser, "rts", False)
            serial_link._set_line(ser, "dtr", True)
            serial_link._set_line(ser, "rts", True)
            time.sleep(0.1)
            serial_link._set_line(ser, "rts", False)
            time.sleep(0.1)              # the bootloader starts at 38400
            self._drain(ser)
            ser.write(b"?")
            time.sleep(0.1)
            # The hub's bootloader prints its OTA lines (``OTA hdr``/``OTA none``)
            # before the command banner. Judging only the first line makes a
            # healthy bootloader look wrong, so keep reading lines and accept the
            # banner wherever it appears.
            banner = ""
            end = time.time() + 2.0
            while time.time() < end:
                line = _printable(self._read_line(ser, 0.25))
                if not line:
                    continue
                banner = line
                self._say(f"Banner: {line}")
                if "Bootloader" in line:
                    break
            if "Bootloader" in banner:
                break
        else:
            return "failed", ("The chip didn't answer as a bootloader"
                              + (f" (it said: {banner})" if banner else "")
                              + ". Check the cable, the power, and that BOOT/RESET are "
                                "wired to the firmware pins.")
        self._step("connect", "running", banner)
        if self._cancel.is_set():
            return "cancelled", None

        for attempt in range(PROGRAM_TRIES):
            result = self._erase_and_program(ser, file)
            if result is None or result[0] != "failed":
                break
            if attempt + 1 < PROGRAM_TRIES:
                self._say(f"{result[1]}. Erasing and writing it once more")
        if result is not None:
            return result

        self._advance("run")
        time.sleep(0.1)
        ser.write(b"R")
        # The application re-inits its UART at 115200 as soon as 'R' runs it, so
        # move the port now (after the byte is out) instead of waiting for the
        # reopen; otherwise the app's boot banner is read at 38400 and is garbage.
        try:
            ser.flush()
            ser.baudrate = 115200
        except (OSError, ValueError, AttributeError):
            pass
        serial_link._set_line(ser, "dtr", False)   # release BOOT; the app owns PB3 now
        time.sleep(0.1)
        return "ok", None
