#!/usr/bin/env python3
"""Compare a flasher read-back of a flash region against the built image.

Usage: verify_region.py <image.hex> <base_addr> <readback.bin>
Checks every byte of readback.bin against the image at base_addr.. (gaps and the
tail past the image are FF). Prints MATCH, or the first differing address.
"""
import sys


def load(path):
    d, base = {}, 0
    for raw in open(path):
        raw = raw.strip()
        if not raw.startswith(":"):
            continue
        b = bytes.fromhex(raw[1:])
        n, addr, rtype = b[0], int.from_bytes(b[1:3], "big"), b[3]
        payload = b[4:4 + n]
        if rtype == 0:
            for i in range(len(payload)):
                d[base + addr + i] = payload[i]
        elif rtype == 2:
            base = int.from_bytes(payload, "big") << 16
    return d


def main():
    image, base_s, read_path = sys.argv[1], int(sys.argv[2], 0), sys.argv[3]
    d = load(image)
    got = open(read_path, "rb").read()
    for i, b in enumerate(got):
        a = base_s + i
        exp = d.get(a, 0xFF)
        if b != exp:
            print("MISMATCH at 0x%04X: tag=0x%02X  image=0x%02X" % (a, b, exp))
            sys.exit(1)
    print("MATCH: %d bytes @ 0x%04X equal the built image" % (len(got), base_s))


if __name__ == "__main__":
    main()
