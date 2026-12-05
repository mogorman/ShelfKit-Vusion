#!/usr/bin/env python3
"""Build the ShelfKit Flipper app with ufbt into a .fap.

ufbt (a pip package, installed by the devbox init_hook into .venv) reads
application.fam in this directory and compiles the app against the Flipper
SDK it downloads to ~/.ufbt. The first build downloads the SDK + ARM
toolchain (a few hundred MB).

  python3 build.py        # build, copy the .fap to ../Release/

Usage on the Flipper: copy the resulting .fap to the Flipper's apps folder
(Internal/shelfkit.fap) via a firmware updater or USB.

On a NixOS box with a stub-ld loader (this one) ufbt's generic-linux
arm-none-eabi toolchain can't exec; we repoint each tool's interpreter +
rpath at the runnable nix glibc first (idempotent, no-op off NixOS).
"""
import glob
import os
import shutil
import subprocess
import sys

APP_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(APP_DIR)
APP_NAME = "shelfkit"
UFBT_HOME = os.path.expanduser("~/.ufbt")


def run(cmd, cwd, env=None):
    print(f"$ {' '.join(cmd)}   (in {cwd})", flush=True)
    subprocess.run(cmd, cwd=cwd, check=True, env=env)


def is_nixos():
    try:
        with open("/etc/os-release") as fh:
            return "nixos" in fh.read().lower()
    except OSError:
        return False


def ensure_ufbt():
    ufbt = shutil.which("ufbt")
    if ufbt:
        return ufbt
    cand = os.path.join(REPO_ROOT, ".venv", "bin", "ufbt")
    if os.path.exists(cand):
        return cand
    sys.exit(
        "ufbt not on PATH -- enter the devbox first (devbox shell) so the "
        "init_hook creates .venv with ufbt, or: python3 -m venv .venv && "
        ".venv/bin/pip install ufbt")


def _nix_libdirs():
    # A running nix binary's interpreter gives us the glibc lib dir (libc/libm/
    # libdl); the other host libs the toolchain's cc1 needs (libstdc++,
    # libgcc_s, libz) live elsewhere in the nix store.
    patchelf = shutil.which("patchelf")
    bash = shutil.which("bash")
    if not (patchelf and bash):
        return None
    try:
        interp = subprocess.check_output([patchelf, "--print-interpreter", bash],
                                         text=True).strip()
    except subprocess.CalledProcessError:
        return None
    glibc = os.path.dirname(interp)

    def first(pattern):
        m = glob.glob(pattern)
        return os.path.dirname(m[0]) if m else None

    stdcxx = first("/nix/store/*/lib/libstdc++.so.6")
    gccs = first("/nix/store/*/lib/libgcc_s.so.1")
    zlib = first("/nix/store/*/lib/libz.so.1")
    if not stdcxx:
        return None
    return interp, [d for d in (glibc, stdcxx, gccs, zlib) if d]


def patchelf_toolchain():
    # On stub-ld NixOS the SDK's generic-linux host tools (the toolchain's
    # python3, every arm-none-eabi-*, codegen helpers) can't exec: their ELF
    # interpreter is /lib64/ld-linux-x86-64.so.2, which this box maps to a
    # no-op stub. Repoint each dynamic host ELF at the runnable nix glibc and
    # an rpath that includes its own lib dir (python3 needs libpython there).
    # ufbt re-extracts the toolchain only when its VERSION file is missing or
    # changes, so the patches survive subsequent builds. We re-patch every
    # dynamic host ELF on each run (not just unpatched ones) so the rpath always
    # carries the full lib set; no-op off NixOS, without patchelf, or before the
    # SDK is deployed.
    if not is_nixos() or not shutil.which("patchelf") or not os.path.isdir(UFBT_HOME):
        return
    rt = _nix_libdirs()
    if not rt:
        return
    interp, libdirs = rt
    patched = 0
    for root, _dirs, files in os.walk(UFBT_HOME):
        for name in files:
            tool = os.path.join(root, name)
            if not (os.path.isfile(tool) and os.access(tool, os.X_OK)):
                continue
            cur = subprocess.run(["patchelf", "--print-interpreter", tool],
                                 capture_output=True, text=True)
            if cur.returncode != 0 or not cur.stdout.strip():
                continue  # not a dynamic ELF
            tool_lib = os.path.join(os.path.dirname(os.path.dirname(tool)), "lib")
            rpath = ":".join(dict.fromkeys([*libdirs, tool_lib]))
            if subprocess.run(["patchelf", "--set-interpreter", interp,
                               "--force-rpath", "--set-rpath", rpath,
                               tool]).returncode == 0:
                patched += 1
            else:
                print("patchelf failed (skipping): " + tool, file=sys.stderr)
    if patched:
        print(f"NixOS: repointed {patched} generic-linux tool(s) -> nix glibc " + libdirs[0])


def main():
    ufbt = ensure_ufbt()

    # ufbt downloads the SDK + toolchain on first build. Patch the toolchain
    # now that it may exist; if the first pass dies before/while it's being
    # downloaded, re-patch and retry once (mirrors the old fbt retry).
    # --force-rpath (DT_RPATH) on each tool means its dlopen'd extensions (e.g.
    # python3's zlib -> libz) resolve through the tool's own rpath, so no
    # LD_LIBRARY_PATH is needed (which would poison the nix host tools).
    patchelf_toolchain()
    try:
        run([ufbt], APP_DIR)
    except subprocess.CalledProcessError:
        if not is_nixos():
            raise
        patchelf_toolchain()
        run([ufbt], APP_DIR)

    built = glob.glob(os.path.join(APP_DIR, "dist", "*.fap"))
    if not built:
        sys.exit("build finished but no .fap found under "
                 + os.path.join(APP_DIR, "dist"))

    out_dir = os.path.join(REPO_ROOT, "Release")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, APP_NAME + ".fap")
    shutil.copy2(sorted(built)[0], out)
    print(f"\nWrote {out}")
    print("Copy it to the Flipper's apps folder and run it.")


if __name__ == "__main__":
    main()
