#!/usr/bin/env python3
"""Console for the AX8052 flasher on an ESP32-S3.

Uses pyserial. No other packages.
DTR and RTS stay off so opening the port does not reset the ESP32-S3.

    python flash.py COM5 help
    python flash.py COM5 unlock
    python flash.py COM5 read 0 40
    python flash.py COM5 read 0 8000 --out firmware.bin
    python flash.py COM5 write 0 00000000
    python flash.py COM5 flash firmware.bin --addr 0x200 --steps 4
    python flash.py COM5 erase
    python flash.py COM5 setkey FFFFFFFFFFFFFFFF
    python flash.py COM5 pc
    python flash.py COM5 readpcon
    python flash.py COM5 steps 4

Addresses and lengths on read, dump, and write are hex, as on the console.
steps takes a decimal count from 1 to 16.
"""

from __future__ import print_function

import argparse
import os
import re
import serial
import sys
import time

READ_LINE = re.compile(r"^([0-9A-Fa-f]{4}):((?:\s+[0-9A-Fa-f]{2})+)\s*$")
HEX_KEY = re.compile(r"^[0-9A-Fa-f]{16}$")
HEX_BYTES = re.compile(r"^[0-9A-Fa-f]*$")
CHUNK = 96
VERIFY_CHUNK = 512
# ESP32 USB-CDC RX buffer is ~256 bytes; a line longer than that bursts faster
# than loop() drains it and drops bytes (mangled hex -> 'xfer range'). 96 ->
# ~199-char lines, the same proven-safe length as the old write chunk.
XFER_CHUNK = 96
CALIB = 0xFC00
SCAN_LINES = 29

FAIL_EXACT = {
    "ack",
    "pc reply",
    "calibration page",
    "write range",
    "write needs an even address and an even length",
    "range exceeds code space",
    "code config ack",
    "short dump reply",
    "setkey range",
    "setkey reply",
    "erase reply",
    "erase incomplete",
    "status after erase",
    "steps 1..16",
    "key needs 16 hex digits",
    "setkey needs 16 hex digits",
    "read <addr> <len>",
    "write <addr> <hexbytes>",
    "unknown, help",
    "line too long",
    "capture setup failed",
    "poll none",
}


class Port(object):
    def __init__(self, name):
        try:
            self.s = serial.Serial(name, 115200, timeout=0.02, write_timeout=2)
        except (serial.SerialException, OSError) as exc:
            raise OSError("cannot open %s (%s)" % (name, exc))
        self.s.dtr = False
        self.s.rts = False
        self.s.reset_input_buffer()
        self.s.reset_output_buffer()

    def close(self):
        if self.s is not None:
            self.s.close()
            self.s = None

    def write(self, text):
        data = text.encode("ascii")
        written = self.s.write(data)
        if written != len(data):
            raise OSError("short write (%d of %d)" % (written, len(data)))
        self.s.flush()

    def read_some(self):
        count = min(self.s.in_waiting, 4096)
        return self.s.read(count) if count else b""


def parse_hex(text):
    value = text.strip().lower()
    if value.startswith("0x"):
        value = value[2:]
    if not value or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("not hex: %s" % text)
    return int(value, 16)


def parse_number(text):
    return int(text, 0)


def parse_dump(text):
    out = bytearray()
    for line in text.splitlines():
        match = READ_LINE.match(line.strip())
        if not match:
            continue
        for part in match.group(2).split():
            out.append(int(part, 16))
    return out


def failure_line(text):
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("locked:") or stripped.startswith("link:") or stripped.startswith("stop:"):
            return stripped
        if stripped.startswith("read:"):
            return stripped
        if stripped.startswith("write fail"):
            return stripped
        if stripped in FAIL_EXACT:
            return stripped
    return None


def drain(port, settle=0.25, cap=3.0):
    # Opening the port pulses DTR/RTS, which resets the ESP32, so its boot banner
    # lands after we start reading. A plain quiet-wait returns during the
    # pre-banner silence and the first command hits a chip still in boot ROM.
    # Wait until output has appeared AND gone quiet (banner printed + settled);
    # cap covers the already-idle case where nothing is ever printed.
    deadline = time.monotonic() + cap
    quiet = time.monotonic()
    saw = False
    while time.monotonic() < deadline:
        if port.read_some():
            saw = True
            quiet = time.monotonic()
        else:
            time.sleep(0.02)
        if saw and time.monotonic() - quiet >= settle:
            return


def transact(port, cmd, seconds, done, quiet=False):
    if not quiet:
        print(">> " + cmd)
    port.write(cmd + "\n")
    deadline = time.monotonic() + seconds
    got = ""
    while time.monotonic() < deadline:
        chunk = port.read_some()
        if chunk:
            got += chunk.decode("ascii", "replace")
            if failure_line(got) or done(got):
                # The needle can land mid-stream (a read-back's first line, with
                # 7 more lines still coming), so a single read drops straggers.
                # Drain until the port is quiet: the remaining bytes arrive over
                # ~10 ms, so this costs little and never truncates a block.
                drain_deadline = time.monotonic() + 1.0
                while time.monotonic() < drain_deadline:
                    time.sleep(0.02)
                    d = port.read_some()
                    if d:
                        got += d.decode("ascii", "replace")
                    else:
                        break
                if not quiet:
                    sys.stdout.write(got)
                    if got and not got.endswith("\n"):
                        sys.stdout.write("\n")
                bad = failure_line(got)
                if bad:
                    raise RuntimeError(bad)
                return got
        time.sleep(0.04)
    if got and not quiet:
        sys.stdout.write(got)
        if not got.endswith("\n"):
            sys.stdout.write("\n")
    raise TimeoutError("timeout waiting after %s" % cmd)


def expect(port, cmd, seconds, needle, count=1, quiet=False):
    def done(text):
        return text.count(needle) >= count
    return transact(port, cmd, seconds, done, quiet=quiet)


def expect_retry(port, cmd, seconds, needle, count=1, retries=3, stats=None, quiet=False):
    """expect(), re-sent after a stall or link error.

    A timed-out or desynced chunk is safe to repeat: the ESP32 re-enters debug and
    re-unlocks on every write, and the final read-back still has to match. The
    settle delay lets a brown-out reboot finish re-bannering before the next attempt.
    """
    attempt = 0
    while True:
        try:
            return expect(port, cmd, seconds, needle, count, quiet=quiet)
        except (TimeoutError, RuntimeError) as exc:
            attempt += 1
            if attempt > retries:
                raise
            reason = "timeout" if isinstance(exc, TimeoutError) else str(exc)
            print("  retry %d/%d after %s" % (attempt, retries, reason))
            if stats is not None:
                stats["retries"] += 1
            time.sleep(2.0)
            drain(port)


def load_image(path, addr):
    with open(path, "rb") as fh:
        data = bytearray(fh.read())
    if not data:
        raise ValueError("empty image")
    if addr & 1:
        raise ValueError("address must be even")
    if len(data) & 1:
        data.append(0xFF)
    if addr + len(data) > CALIB:
        raise ValueError("image reaches the calibration page")
    return data


def load_hex(path):
    """Parse an Intel .hex into (bytes, base_addr) for the debug-port flash.

    Builds a byte array over [low, high] filled with FF, placing each present
    byte, so a sparse image (the bootloader is mostly FF) flashes the same as
    its .bin would. Gaps flash as FF no-ops; erase first to clear stale bits.
    """
    if not os.path.isfile(path):
        raise ValueError("hex file not found: %s" % path)
    base = 0
    data = {}
    for raw in open(path, "r"):
        raw = raw.strip()
        if not raw.startswith(":"):
            continue
        b = bytes.fromhex(raw[1:])
        n, addr, rtype = b[0], int.from_bytes(b[1:3], "big"), b[3]
        payload = b[4:4 + n]
        if rtype == 0:
            for i in range(len(payload)):
                data[base + addr + i] = payload[i]
        elif rtype == 2:
            base = int.from_bytes(payload, "big") << 16
    if not data:
        raise ValueError("empty hex: %s" % path)
    lo, hi = min(data), max(data)
    out = bytearray(b"\xFF" * (hi - lo + 1))
    for a, v in data.items():
        out[a - lo] = v
    if lo + len(out) > 0x10000:
        raise ValueError("hex exceeds code space")
    if hi + 1 > CALIB:
        raise ValueError("hex reaches the calibration page")
    return out, lo


def check_key(text):
    if not HEX_KEY.match(text):
        raise ValueError("key needs 16 hex digits")
    return text.upper()


def check_write_chunk(addr, hex_bytes):
    if addr & 1:
        raise ValueError("address must be even")
    if not HEX_BYTES.match(hex_bytes) or (len(hex_bytes) & 1) or len(hex_bytes) == 0:
        raise ValueError("write needs an even number of hex digits")
    nbytes = len(hex_bytes) // 2
    if nbytes > CHUNK or (nbytes & 1):
        raise ValueError("write takes an even length, at most 128 bytes")
    if addr + nbytes > CALIB:
        raise ValueError("image reaches the calibration page")


def read_memory(port, addr, length, out_path):
    if length <= 0 or addr + length > 0x10000:
        raise ValueError("range exceeds code space")
    last = addr + ((length - 1) // 16) * 16
    needle = "%04X:" % last
    seconds = 15 + (length * 8) // 100
    reply = expect(port, "read %X %X" % (addr, length), seconds, needle)
    data = parse_dump(reply)
    if len(data) != length:
        raise ValueError("read back %d bytes, asked for %d" % (len(data), length))
    if out_path:
        with open(out_path, "wb") as fh:
            fh.write(data)
        print("saved %s (%d bytes)" % (out_path, len(data)))
    return data


def program(port, addr, data, steps, retries=3, per_block=False):
    stats = {"retries": 0}

    # Erase first: the bulk erase clears the flash AND the unlock key, so the
    # unlock below must follow it (the port is not unlocked after an erase).
    t = time.monotonic()
    expect_retry(port, "erase", 90, "erase done", retries=retries, stats=stats)
    erase_s = time.monotonic() - t

    t = time.monotonic()
    expect_retry(port, "unlock", 20, "unlocked 1", retries=retries, stats=stats)
    unlock_s = time.monotonic() - t

    t = time.monotonic()
    if per_block:
        # The old, slow way: every block is its own connect+resync (~1s/block).
        # The link resets on each block, so accumulated bit-bang drift cannot
        # carry across blocks. Use it to A/B the fast path or debug a flaky bus.
        write_blocks = 0; write_max = 0.0
        off = 0
        while off < len(data):
            n = min(CHUNK, len(data) - off)
            chunk = data[off:off + n]
            if any(b != 0xFF for b in chunk):
                tb = time.monotonic()
                hex_bytes = "".join("%02X" % b for b in chunk)
                expect_retry(port, "write %04X %s" % (addr + off, hex_bytes), 40, "write ok",
                             retries=retries, stats=stats, quiet=True)
                dt = time.monotonic() - tb
                if dt > write_max:
                    write_max = dt
                write_blocks += 1
                print(".", end="", flush=True)
            off += n
        sys.stdout.write("\n")
        sys.stdout.flush()
        stage_s = 0.0
        write_s = time.monotonic() - t
        print("  per-block: %d blocks, slowest %.2fs" % (write_blocks, write_max))
    else:
        # Fast way: stage the whole image with short no-debug lines, then one
        # connect session writes it all (the chip never leaves the halted debug
        # bus between blocks, so no per-block re-sync).
        xfer_blocks = 0
        off = 0
        while off < len(data):
            n = min(XFER_CHUNK, len(data) - off)
            chunk = data[off:off + n]
            hex_bytes = "".join("%02X" % b for b in chunk)
            expect_retry(port, "xfer %X %s" % (off, hex_bytes), 10, "xfer ok",
                         retries=retries, stats=stats, quiet=True)
            xfer_blocks += 1
            print(".", end="", flush=True)
            off += n
        sys.stdout.write("\n")
        sys.stdout.flush()
        stage_s = time.monotonic() - t
        t = time.monotonic()
        expect_retry(port, "commit %04X" % addr, 120, "write ok", retries=retries, stats=stats)
        write_s = time.monotonic() - t
        print("  staged %d xfer in %.2fs, commit %.2fs" % (xfer_blocks, stage_s, write_s))

    t = time.monotonic(); verify_blocks = 0; verify_max = 0.0
    off = 0
    while off < len(data):
        n = min(VERIFY_CHUNK, len(data) - off)
        chunk = data[off:off + n]
        if any(b != 0xFF for b in chunk):  # trust the verified erase for all-FF regions
            tb = time.monotonic()
            # The ESP32 sub-chunks the read into 128-byte pieces, so a chunk >128
            # prints several rows; wait for the LAST row's address or we return
            # after the first 128 bytes.
            last = addr + off + ((n - 1) // 16) * 16
            reply = expect(port, "read %04X %X" % (addr + off, n), 15 + (n * 8) // 100, "%04X:" % last, quiet=True)
            back = parse_dump(reply)
            if len(back) != n:
                raise ValueError("read back %d bytes at %04X, expected %d" % (len(back), addr + off, n))
            for i in range(n):
                if back[i] != chunk[i]:
                    raise ValueError("mismatch at %04X: flash %02X image %02X" % (addr + off + i, back[i], chunk[i]))
            dt = time.monotonic() - tb
            if dt > verify_max:
                verify_max = dt
            verify_blocks += 1
            print(".", end="", flush=True)
        off += n
    sys.stdout.write("\n")
    sys.stdout.flush()
    verify_s = time.monotonic() - t

    print("image matches")
    print("flash timing: erase %.2fs | unlock %.2fs | stage %.2fs | program %.2fs | "
          "verify %.2fs (%d blocks, slowest %.2fs) | retries %d"
          % (erase_s, unlock_s, stage_s, write_s, verify_s, verify_blocks, verify_max, stats["retries"]))
    if steps:
        expect(port, "steps %X" % steps, 40, "pc ", steps + 1)


def _write_split(reply):
    """The firmware's own t=/bb= from the 'write ok' line, as a suffix."""
    match = re.search(r"t=(\d+) bb=(\d+)", reply or "")
    if not match:
        return ""
    return " [firmware %sms, bit-bang %sms]" % (match.group(1), match.group(2))


def flashboot(port, retries=3):
    """Flash the bootloader embedded in the ESP32 -- no image over serial.

    erase -> unlock -> flashboot. The firmware writes its built-in bootloader in
    one session and read-back-verifies every word itself, so no host image is
    needed. For a host-verified flash use the normal `flash` command instead.
    """
    stats = {"retries": 0}
    t = time.monotonic()
    expect_retry(port, "erase", 90, "erase done", retries=retries, stats=stats)
    erase_s = time.monotonic() - t
    t = time.monotonic()
    expect_retry(port, "unlock", 20, "unlocked 1", retries=retries, stats=stats)
    unlock_s = time.monotonic() - t
    t = time.monotonic()
    reply = expect_retry(port, "flashboot", 120, "write ok", retries=retries, stats=stats)
    boot_s = time.monotonic() - t
    print("bootloader flashed (embedded in ESP32, no serial data, word-verified by firmware)")
    print("flash timing: erase %.2fs | unlock %.2fs | flashboot %.2fs | retries %d%s"
          % (erase_s, unlock_s, boot_s, stats["retries"], _write_split(reply)))


def flashtag(port, retries=3):
    """Flash the bootloader+tag image embedded in the ESP32 -- no serial data.

    erase -> unlock -> flashtag. The embedded image is the combined vusion-full
    (bootloader + tag application + the 0xD7FE jump vector), so a blank tag gets
    everything in one operation. The firmware stages it and word-verifies the
    read-back itself; for a host-verified flash use the normal `flash` command.
    """
    stats = {"retries": 0}
    t = time.monotonic()
    expect_retry(port, "erase", 90, "erase done", retries=retries, stats=stats)
    erase_s = time.monotonic() - t
    t = time.monotonic()
    expect_retry(port, "unlock", 20, "unlocked 1", retries=retries, stats=stats)
    unlock_s = time.monotonic() - t
    t = time.monotonic()
    reply = expect_retry(port, "flashtag", 120, "write ok", retries=retries, stats=stats)
    tag_s = time.monotonic() - t
    print("tag flashed (bootloader+tag embedded in ESP32, no serial data, word-verified by firmware)")
    print("flash timing: erase %.2fs | unlock %.2fs | flashtag %.2fs | retries %d%s"
          % (erase_s, unlock_s, tag_s, stats["retries"], _write_split(reply)))


def _console_ready(port, seconds=3.0):
    """Wait for a freshly opened ESP32-S3 to finish booting.

    Opening the USB-CDC port can reset the ESP32; a command sent during the
    boot banner is dropped. The help text ends with this marker, so use it
    (or just the timeout) before sending anything.
    """
    end = time.monotonic() + seconds
    buf = ""
    while time.monotonic() < end:
        chunk = port.read_some()
        if chunk:
            buf += chunk.decode("ascii", "replace")
            if "Do not power the AX8052 from 5 V." in buf:
                return True
        time.sleep(0.02)
    return False


def _relay_enter(port):
    print(">> uart")
    _console_ready(port)
    port.write("uart\n")
    time.sleep(0.5)
    # Do not drain here: the ESP32's "uart:" line and the bootloader's OTA
    # lines are useful, and uart_flash() scans them for the banner.


def _read_line(port, seconds):
    deadline = time.monotonic() + seconds
    buf = ""
    while time.monotonic() < deadline:
        chunk = port.read_some()
        if chunk:
            buf += chunk.decode("ascii", "replace")
            if "\n" in buf:
                return buf
        time.sleep(0.02)
    return buf


def uart_flash(port, hex_path, line_delay=0.02):
    """Flash a .hex file through the ESP32 UART0 bridge.

    The `uart` console command makes the ESP32 enter the AX8052 bootloader and
    relay this port to its UART0 at 38400. We then speak the bootloader protocol
    directly (same as axsem-flasher.py): ? -> banner, K -> erase OK, hex lines,
    R -> run. The relay is fully transparent and has no exit; it ends when the
    ESP32 is physically reset.
    """
    if not os.path.isfile(hex_path):
        raise ValueError("hex file not found: %s" % hex_path)
    with open(hex_path, "r") as fh:
        lines = [ln.rstrip("\r\n") for ln in fh if ln.strip()]
    if not lines:
        raise ValueError("empty hex file")

    _relay_enter(port)
    banner = ""
    for _ in range(3):
        port.write("?")
        # The bootloader emits its OTA lines (``OTA hdr``/``OTA none``) before
        # the command banner. Keep reading lines and accept "Bootloader"
        # wherever it turns up; the first line alone is not the answer.
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            line = _read_line(port, 0.3)
            if not line:
                continue
            banner += line
            sys.stdout.write(line)
            if not line.endswith("\n"):
                sys.stdout.write("\n")
            if "Bootloader" in banner:
                break
        if "Bootloader" in banner:
            break
    if "Bootloader" not in banner:
        raise RuntimeError("no bootloader banner (chip not in boot mode, or TX not wired back)")
    port.write("K")
    reply = _read_line(port, 30)
    if reply:
        sys.stdout.write(reply)
        if not reply.endswith("\n"):
            sys.stdout.write("\n")
    if "OK" not in reply:
        raise RuntimeError("erase not confirmed: %r" % reply.strip())
    print("programming %d hex lines" % len(lines))
    for ln in lines:
        port.write(ln + "\n")
        time.sleep(line_delay)
    time.sleep(0.2)
    # A rejected record prints "ERR-..." and success prints nothing.  '?'
    # guarantees a banner after everything sent has been processed, so any
    # queued ERR lines arrive before it.
    port.write("?")
    text = ""
    end = time.monotonic() + 2.5
    while time.monotonic() < end:
        chunk = port.read_some()
        if chunk:
            text += chunk.decode("ascii", "replace")
            if "Bootloader" in text:
                break
        else:
            time.sleep(0.02)
    errors = [ln.strip() for ln in text.splitlines() if "ERR-" in ln]
    if errors:
        raise RuntimeError("bootloader rejected the image: " + "; ".join(errors))
    port.write("R")
    time.sleep(0.3)
    print("done")


def uart_probe(port):
    """Enter the UART0 bridge, print the AX8052 bootloader banner, then exit.

    No erase, no flash -- just confirms the boot dance (GPIO36) and the
    PB3/PB4/PB5 wiring. Fails if the banner lacks 'Bootloader'.
    """
    _relay_enter(port)
    banner = ""
    for _ in range(3):
        port.write("?")
        line = _read_line(port, 3)
        if line:
            sys.stdout.write(line if line.endswith("\n") else line + "\n")
        if "Bootloader" in line:
            banner = line
            break
    if "Bootloader" not in banner:
        raise RuntimeError("no bootloader banner (check the PB3/PB4/PB5 wiring, or the chip has no bootloader yet)")
    print("banner OK -- chip is in the bootloader")


def uart_raw(port, seconds=9):
    """Enter the UART0 bridge and dump every raw byte for `seconds`.

    Diagnostic only: shows the chip's exact boot stream (jedec/hdr/none/banner,
    or a repeating jedec line if it is reset-looping) without the probe's
    one-line-per-pass parsing.
    """
    _relay_enter(port)
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        d = port.read_some()
        if d:
            sys.stdout.write(d.decode("latin1"))
            sys.stdout.flush()


def uart_bridge(port, seconds=10):
    """Send 'bridge' to the ESP32 (boots the hub APP, BOOT high) and dump raw.

    The bridge has no exit command - it runs until the ESP32 reboots. Reopening
    the port resets the ESP32 back to the console, so this is self-recovering.
    Diagnostic: shows whether the hub actually boots the app (banner at 115200).
    """
    print(">> bridge")
    port.write("bridge\n")
    time.sleep(0.4)  # let the ESP32 enter the bridge and reset the hub
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        d = port.read_some()
        if d:
            sys.stdout.write(d.decode("latin1"))
            sys.stdout.flush()


def pcr(port, seconds=15):
    """Post-mortem on the running app: send 'pcr' and dump the output.

    The ESP32 halts the core WITHOUT a reset and reports the PC plus the
    UART/baud-timer/stack SFRs. Use after 'bridge' (or the server's --bridge)
    once the app has gone silent: the PC says which loop owns the core, and
    the U0/T0 registers say whether the transmitter's clock is still alive.
    """
    port.write("pcr\n")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        d = port.read_some()
        if d:
            sys.stdout.write(d.decode("latin1"))
            sys.stdout.flush()


def app(port, seconds=12):
    """Cold-boot the app and dump it: send 'app' and read the output.

    BOOT stays high and the chip is reset, so the AX8052 bootloader auto-runs the
    flashed app exactly as on a power-up (the working tags' path). Compare with
    'bridge'/the server, which start the app with 'R' while BOOT is held low.
    """
    port.write("app\n")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        d = port.read_some()
        if d:
            sys.stdout.write(d.decode("latin1"))
            sys.stdout.flush()


def diag(port, seconds=30):
    """Send 'diag' to the ESP32 and dump its raw output for `seconds`.

    The ESP32's cmd_diag releases the debug bus, boots the hub via the UART
    boot-dance (BOOT + reset), and dumps A (boot), B? (after '?'), C (after
    'R'). Pin-disconnect diagnostic: a hub banner here means the debug 4-wire
    bus was disrupting clock init.
    """
    port.write("diag\n")
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        d = port.read_some()
        if d:
            sys.stdout.write(d.decode("latin1"))
            sys.stdout.flush()


def run_command(port, args):
    cmd = args.cmd
    if cmd == "help":
        expect(port, "help", 5, "Do not power the AX8052 from 5 V.")
    elif cmd == "pins":
        expect(port, "pins", 5, "DBG_EN")
    elif cmd == "key":
        expect(port, "key " + check_key(args.hexkey), 5, "key ok")
    elif cmd == "setkey":
        expect(port, "setkey " + check_key(args.hexkey), 30, "setkey ok")
    elif cmd in ("unlock", "status"):
        expect(port, cmd, 20, "unlocked ")
    elif cmd in ("read", "dump"):
        read_memory(port, parse_hex(args.addr), parse_hex(args.length), args.out)
    elif cmd == "write":
        addr = parse_hex(args.addr)
        check_write_chunk(addr, args.hex)
        expect(port, "write %04X %s" % (addr, args.hex.upper()), 30, "write ok")
    elif cmd == "flash":
        if args.image.lower().endswith(".hex"):
            data, addr = load_hex(args.image)
        else:
            data = load_image(args.image, args.addr)
            addr = args.addr
        program(port, addr, data, args.steps, retries=getattr(args, "retries", 3),
                per_block=getattr(args, "per_block", False))
    elif cmd == "flashboot":
        flashboot(port, retries=getattr(args, "retries", 3))
    elif cmd == "flashtag":
        flashtag(port, retries=getattr(args, "retries", 3))
    elif cmd == "erase":
        expect(port, "erase", 90, "erase done")
    elif cmd == "pc":
        expect(port, "pc", 20, "pc ")
    elif cmd == "readpcon":
        expect(port, "pcon", 20, "pcon ")
    elif cmd == "pcr":
        pcr(port)
    elif cmd == "reset":
        expect(port, "reset", 20, "pc ")
    elif cmd == "step":
        expect(port, "step", 20, "pc ")
    elif cmd == "steps":
        if args.n < 1 or args.n > 16:
            raise ValueError("steps must be 1..16")
        expect(port, "steps %X" % args.n, 40, "pc ", args.n + 1)
    elif cmd == "loop":
        expect(port, "loop", 10, "loop high")
    elif cmd in ("bits", "bitsod"):
        expect(port, cmd, 15, "zeros ")
    elif cmd in ("wire5", "wire6"):
        expect(port, cmd, 20, "zeros ", 5)
    elif cmd == "trace":
        expect(port, "trace", 20, "trace listen lows")
    elif cmd == "sense":
        expect(port, "sense", 15, "sense CLK drive")
    elif cmd == "scan":
        def done(text):
            return len(re.findall(r"(?m)^scan \d+ ", text)) >= SCAN_LINES
        transact(port, "scan", 30, done)
    elif cmd == "uart":
        uart_flash(port, args.hexfile, line_delay=getattr(args, "line_delay", 0.02))
    elif cmd == "probe":
        uart_probe(port)
    elif cmd == "raw":
        uart_raw(port, getattr(args, "seconds", 9))
    elif cmd == "bridge":
        uart_bridge(port, getattr(args, "seconds", 10))
    elif cmd == "diag":
        diag(port, getattr(args, "seconds", 30))
    elif cmd == "app":
        app(port)
    else:
        raise ValueError("unknown command %s" % cmd)


def build_parser():
    parser = argparse.ArgumentParser(
        description="Drive the AX8052 flasher console on an ESP32-S3.")
    parser.add_argument("port", help="serial port of the ESP32-S3")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("help", help="print the console command list")
    sub.add_parser("pins", help="print the ESP32 GPIO numbers")

    key = sub.add_parser("key", help="keep the unlock key in the ESP32")
    key.add_argument("hexkey", help="16 hex digits, high byte first")
    setkey = sub.add_parser("setkey", help="program the debug key into the chip")
    setkey.add_argument("hexkey", help="16 hex digits, high byte first")

    sub.add_parser("unlock", help="open the port and print status")
    sub.add_parser("status", help="same as unlock")

    for name in ("read", "dump"):
        reader = sub.add_parser(name, help="read code flash")
        reader.add_argument("addr", help="hex start address")
        reader.add_argument("length", help="hex byte count")
        reader.add_argument("--out", help="also write the raw bytes to this file")

    writer = sub.add_parser("write", help="program one hex chunk, at most 128 bytes")
    writer.add_argument("addr", help="even hex address, below FC00")
    writer.add_argument("hex", help="even number of hex digits")

    image = sub.add_parser("flash", help="write a .bin, read it back, compare")
    image.add_argument("image", help="firmware file")
    image.add_argument("--addr", default="0", type=parse_number, help="start address, decimal or 0x hex")
    image.add_argument("--steps", default=0, type=int, help="after a match, step the core 1..16 times")
    image.add_argument("--retries", default=3, type=int,
                       help="re-send a timed-out or failed chunk this many times (default 3)")
    image.add_argument("--per-block", action="store_true",
                       help="old slow path: each block its own connect+resync (~1s/block)")

    fb = sub.add_parser("flashboot",
                        help="flash the bootloader built into the ESP32 (no serial data)")
    fb.add_argument("--retries", default=3, type=int,
                    help="re-send a timed-out or failed step this many times (default 3)")

    ft = sub.add_parser("flashtag",
                        help="flash the bootloader+tag image built into the ESP32 (no serial data)")
    ft.add_argument("--retries", default=3, type=int,
                    help="re-send a timed-out or failed step this many times (default 3)")

    uart = sub.add_parser("uart", help="flash a .hex through the UART0 bootloader bridge")
    uart.add_argument("hexfile", help="Intel-hex firmware file")
    uart.add_argument("--line-delay", default=0.02, type=float,
                      help="seconds between hex lines (default 0.01)")
    sub.add_parser("probe", help="enter the UART bridge, print the bootloader banner, exit (no flash)")
    raw = sub.add_parser("raw", help="enter the UART bridge and dump raw bytes (diagnostic)")
    raw.add_argument("--seconds", default=9, type=int, help="how long to capture (default 9)")
    br = sub.add_parser("bridge", help="boot the hub app and dump raw bytes (diagnostic)")
    br.add_argument("--seconds", default=10, type=int, help="how long to capture (default 10)")
    dg = sub.add_parser("diag", help="release debug bus, boot via UART, dump stream (diagnostic)")
    sub.add_parser("app", help="cold-boot the app (BOOT high + reset), dump @115200 (diagnostic)")
    dg.add_argument("--seconds", default=30, type=int, help="how long to capture (default 30)")

    sub.add_parser("erase", help="secure-erase the main flash and the debug key")
    sub.add_parser("pc", help="print the program counter")
    sub.add_parser("readpcon", help="read PCON (0x87): WDTRESET/SWRESET status of the last reset")
    sub.add_parser("pcr", help="post-mortem: halt the RUNNING core (no reset), pc + uart/timer sfrs")
    sub.add_parser("reset", help="reset the CPU, leave it halted, print the counter")
    sub.add_parser("step", help="execute one instruction and print the counter")
    steps = sub.add_parser("steps", help="reset, then step N times, in one session")
    steps.add_argument("n", type=int, help="decimal count 1..16")

    sub.add_parser("loop", help="check that DATA_IN follows DATA_OUT")
    sub.add_parser("bits", help="96 clocks with the buffer driving")
    sub.add_parser("bitsod", help="96 clocks with DATA_OUT released")
    sub.add_parser("wire5", help="sample the GPIO5 data wire")
    sub.add_parser("wire6", help="sample the GPIO6 data wire")
    sub.add_parser("trace", help="trace CLK, DBG_EN, RESET_N, and DATA")
    sub.add_parser("sense", help="read the four debug pins")
    sub.add_parser("scan", help="read the header pins")
    return parser


def main(argv):
    # python flash.py COM5 firmware.bin  is the flash command.
    if len(argv) >= 2 and not argv[1].startswith("-") and os.path.isfile(argv[1]):
        argv = [argv[0], "flash"] + argv[1:]
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "steps", 0) < 0 or getattr(args, "steps", 0) > 16:
        parser.error("steps must be 0..16")
    port = Port(args.port)
    try:
        drain(port)
        run_command(port, args)
    finally:
        port.close()


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, TimeoutError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        sys.exit(1)
