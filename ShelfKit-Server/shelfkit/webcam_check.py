"""webcam_check.py - grab one webcam frame and compare two averaged regions.

The robot pushes a frame to an e-paper label sitting under a webcam, then runs
this to check the glass actually changed: average the pixels in region A and
region B of the same camera frame, and report whether those average colours
agree (within a per-channel tolerance). One capture, sampled in memory - no
temp frame, no PIL.

    python ShelfKit-Server/shelfkit/webcam_check.py \
        --region 100,120,140,160 --region 500,300,540,340
    python ShelfKit-Server/shelfkit/webcam_check.py \
        --region 0,0,20,20 --region 600,400,620,420 --expect same --tolerance 40
    python ShelfKit-Server/shelfkit/webcam_check.py \
        --region 100,120,140,160 --region 500,300,540,340 --save /tmp/frame.png
        # --save dumps the frame so you can pick exact regions
    python ShelfKit-Server/shelfkit/webcam_check.py --list           # which camera is which
    python ShelfKit-Server/shelfkit/webcam_check.py --device /dev/video2 \
        --region 0,0,20,20 --region 600,400,620,420                  # a specific camera

A region is x1,y1,x2,y2 (corners may be given in any order); the whole box is
averaged. A single pixel is a degenerate region (x,y,x,y).

Exit code is the verdict: 0 = pass, 1 = fail. Capture errors (no device, no
ffmpeg) are reported on stderr and exit 2.

Resolution: without --size, the largest size the camera supports is probed
(top-down over a common UVC list). Pass --size WxH to force an exact size.

Only stdlib plus ffmpeg on PATH.
"""

import argparse
import glob
import json
import os
import subprocess
import sys

# Top-down; the first the camera accepts is the largest it supports that we try.
DEFAULT_SIZES = [
    "2592x1944", "2048x1536", "1920x1080", "1600x1200",
    "1280x960", "1280x720", "800x600", "640x480", "320x240",
]

FFMPEG = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "v4l2"]


def die(msg):
    """Print to stderr and exit 2 - a setup/capture error, not a verdict."""
    print(msg, file=sys.stderr)
    raise SystemExit(2)


def parse_region(raw):
    """'x1,y1,x2,y2' as a tuple of ints; exit 2 on anything that is not."""
    parts = raw.split(",")
    if len(parts) != 4:
        die(f"region must be x1,y1,x2,y2, got {raw!r}")
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        die(f"region must be x1,y1,x2,y2, got {raw!r}")


def parse_size(raw):
    parts = raw.lower().split("x")
    if len(parts) != 2:
        die(f"--size must be WxH, got {raw!r}")
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        die(f"--size must be WxH, got {raw!r}")


def capture(device, size, quiet=False):
    """One frame from the v4l2 device as raw RGB24 bytes.

    Returns the bytes, or None when quiet and this size is unsupported.
    A missing ffmpeg or a forced-size failure is fatal (exit 2).
    """
    args = (FFMPEG + ["-video_size", f"{size[0]}x{size[1]}", "-i", device]
            + ["-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    try:
        proc = subprocess.run(args, capture_output=True, check=False)
    except FileNotFoundError:
        die("ffmpeg not found on PATH")
    if proc.returncode != 0 or not proc.stdout:
        if quiet:
            return None
        err = proc.stderr.decode("utf-8", "replace").strip()
        die(f"capture failed: {err or proc.returncode}")
    return proc.stdout


def probe_size(device):
    """Largest size the camera accepts: the first default whose capture succeeds."""
    for s in DEFAULT_SIZES:
        if capture(device, parse_size(s), quiet=True) is not None:
            return parse_size(s)
    die(f"no supported size found for {device} (tried: {', '.join(DEFAULT_SIZES)})")


def list_devices():
    """The v4l2 cameras as 'videoN  <driver name>', so --device has something to pick."""
    nodes = sorted(glob.glob("/sys/class/video4linux/video[0-9]*"),
                   key=lambda p: int(p.rsplit("/", 1)[1][5:]))
    if not nodes:
        print("no v4l2 devices found under /sys/class/video4linux", file=sys.stderr)
        return 1
    for node in nodes:
        name_file = os.path.join(node, "name")
        name = open(name_file).read().strip() if os.path.exists(name_file) else "?"
        print(f"{node.rsplit('/', 1)[1]}  {name}")
    return 0


def region_avg(raw, w, x1, y1, x2, y2):
    """Average RGB over the inclusive box [x1..x2] x [y1..y2]; exit 2 if outside.

    Corner order does not matter. The sum runs per row over the whole x-range
    (C-speed byte sums), so even a full-frame region at 2592x1944 is fast.
    """
    h = len(raw) // (w * 3)
    x1, x2 = sorted((x1, x2))
    y1, y2 = sorted((y1, y2))
    if x1 < 0 or y1 < 0 or x2 >= w or y2 >= h:
        die(f"region {x1},{y1}-{x2},{y2} is outside the {w}x{h} frame")
    n = (x2 - x1 + 1) * (y2 - y1 + 1)
    row_bytes = (x2 - x1 + 1) * 3
    rs = gs = bs = 0
    for y in range(y1, y2 + 1):
        seg = raw[(y * w + x1) * 3:(y * w + x1) * 3 + row_bytes]
        rs += sum(seg[0::3])
        gs += sum(seg[1::3])
        bs += sum(seg[2::3])
    return [rs / n, gs / n, bs / n]


def compare(a, b, tol, expect):
    """Verdict for two average RGBs: per-channel deltas, agreement, and pass."""
    delta = [abs(a[i] - b[i]) for i in range(3)]
    within = all(d <= tol for d in delta)
    return {
        "delta": [round(d, 2) for d in delta],
        "within_tolerance": within,
        "pass": within if expect == "same" else (not within),
    }


def save_frame(raw, size, path):
    """Raw RGB24 -> PNG via ffmpeg, so --save needs no PIL. Exits 2 on failure."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}",
           "-i", "pipe:0", path]
    proc = subprocess.run(cmd, input=raw, capture_output=True, check=False)
    if proc.returncode != 0:
        die(f"save failed: {proc.stderr.decode('utf-8','replace').strip()}")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Compare two averaged regions in one webcam frame; exit 0 = pass.")
    ap.add_argument("--list", action="store_true",
                    help="list the v4l2 cameras (node + name) and exit")
    ap.add_argument("--region", action="append", metavar="X1,Y1,X2,Y2",
                    help="two regions, as x1,y1,x2,y2 (give this flag twice)")
    ap.add_argument("--device", default="/dev/video0",
                    help="v4l2 node, e.g. /dev/video2 (default /dev/video0); --list to find which")
    ap.add_argument("--size", help="force WxH; default is the largest the camera accepts")
    ap.add_argument("--tolerance", type=int, default=20,
                    help="per-channel tolerance for 'same' (default 20)")
    ap.add_argument("--expect", choices=["same", "different"], default="different",
                    help="what a pass means: regions agree (same) or not (different, default)")
    ap.add_argument("--save", metavar="PATH", help="also write the frame here (e.g. a .png)")
    ap.add_argument("--selftest", action="store_true", help="run the offline logic check and exit")
    args = ap.parse_args(argv)

    if args.list:
        return list_devices()
    if args.selftest:
        return selftest()

    if len(args.region or []) != 2:
        ap.error("two --region x1,y1,x2,y2 arguments are required (or --selftest)")
    a_r, b_r = parse_region(args.region[0]), parse_region(args.region[1])
    size = parse_size(args.size) if args.size else probe_size(args.device)
    raw = capture(args.device, size)
    h = len(raw) // (size[0] * 3)
    avg_a = region_avg(raw, size[0], *a_r)
    avg_b = region_avg(raw, size[0], *b_r)
    if args.save:
        save_frame(raw, (size[0], h), args.save)

    verdict = compare(avg_a, avg_b, args.tolerance, args.expect)
    print(json.dumps({
        "device": args.device,
        "size": [size[0], h],
        "a": {"region": list(a_r), "rgb": [round(v, 2) for v in avg_a]},
        "b": {"region": list(b_r), "rgb": [round(v, 2) for v in avg_b]},
        **verdict,
    }))
    return 0 if verdict["pass"] else 1


def selftest():
    """No camera, no ffmpeg: the region averaging and the verdict, asserted."""
    # compare(): agree, borderline, over-tolerance, and both polarities.
    assert compare([10, 20, 30], [10, 20, 30], 20, "same")["pass"] is True
    assert compare([10, 20, 30], [30, 40, 50], 20, "same")["pass"] is True   # exactly tol
    assert compare([10, 20, 30], [31, 40, 50], 20, "same")["pass"] is False  # over tol
    assert compare([10, 20, 30], [31, 40, 50], 20, "different")["pass"] is True
    assert compare([10, 20, 30], [10, 20, 30], 20, "different")["pass"] is False

    # region_avg(): row-major RGB24. Build a 2x2 with known colours.
    raw = bytes([0, 0, 0,          # (0,0) black
                 255, 255, 255,    # (1,0) white
                 1, 2, 3,          # (0,1)
                 4, 5, 6])         # (1,1)
    assert region_avg(raw, 2, 0, 0, 0, 0) == [0.0, 0.0, 0.0]       # one pixel
    assert region_avg(raw, 2, 1, 0, 1, 0) == [255.0, 255.0, 255.0]
    assert region_avg(raw, 2, 0, 0, 1, 0) == [127.5, 127.5, 127.5]   # top row
    assert region_avg(raw, 2, 0, 0, 1, 1) == [65.0, 65.5, 66.0]    # whole 2x2
    assert region_avg(raw, 2, 1, 1, 0, 0) == [65.0, 65.5, 66.0]    # corners swapped
    try:
        region_avg(raw, 2, 0, 0, 9, 9)
    except SystemExit:
        pass
    else:
        raise AssertionError("out-of-bounds region did not raise")

    print("selftest ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
