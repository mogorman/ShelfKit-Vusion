"""The web UI: a tiny JSON/HTTP front end over shelfkit.app.

Standard library only - `http.server` with one thread per request and one
long-lived poll connection per browser tab. The API is small and boring:

    GET  /                     the page
    GET  /app.js /style.css    its assets
    GET  /api/state            everything the UI needs to draw itself
    GET  /api/flash            the flash status and log, plus the .hex files in Release/
    POST /api/flash            {"method": "debugger"|"rp2350"|"gpio"|"serial", "path": "...hex", "port": "COM5",
                               "allow_partial": false}  start flashing (one at a time); "port"
                               is any serial port ("pane": "tag" still works)
    POST /api/flash/cancel     stop it (the chip may be left half-programmed)
    GET  /api/voltage?tag=0100&since=<unix>&until=<unix>   a tag's voltage readings and drain
    GET  /api/rssi?tag=0100&since=<unix>&until=<unix>      a tag's signal-strength readings (hub rssi)
    GET  /api/events?tag=0100&limit=2000   one tag's own event log, oldest first
    GET  /api/diag/fleet?since=&until=&tags=0100,0101   every tag's drain, check-ins and pushes; firmware compared
    GET  /api/diag/band?since=&until=&exclude=0100   the fleet's normal voltage change (quartiles)
    GET  /api/diag/tag?tag=0100   one tag's last 24 h of check-ins and its recent queued commands
    GET  /api/power-runs?tag=0100   a tag's archived power measurements (+ where the current starts)
    GET  /api/power-runs?id=7       one archived measurement with its readings
    GET  /api/fw-history?tag=0100   which firmware a tag ran when: installs and every report
    POST /api/paint            {"tag": "0100", "data": "<base64 PNG>"}
                               queue a panel-size painted image for that tag
    GET  /api/images           list the server's picture folder (Paint's saved images)
    POST /api/image/upload     {"dir": "", "name": "photo.png", "data": "<base64>"}
    POST /api/image/delete     {"path": "/abs/or/relative.png"}
    POST /api/hub-poll         {"delay_s": 0}  all tags' poll cadence (0 = their normal
                               rate, else 10..2550 in steps of 10), sent to the hub
    POST /api/tags/0100/poll   {"delay_s": 0}  one tag's cadence (0 = follow the hub)
    POST /api/power-runs       {"tag": "0100", "reason": "battery"|"firmware"|"other", "note": ""}
                               archive the current measurement and start a new one
    POST /api/power-runs/delete    {"id": 7}
    GET  /api/aliases.csv      every tag's alias, notes, shelf and slot as a CSV download
    POST /api/aliases          {"csv": "hex_id,alias,..."}  apply a CSV (blank cells clear)
    POST /api/prefs            {"late_after_s": 330, ...}  page settings, validated and stored
    GET  /api/gpio             Settings > Raspberry Pi GPIO: {pi, chip, panes: [...]}
    POST /api/gpio             {"chip": "", "panes": {"hub": {"reset": "17", "boot": "27"}}}
    GET  /api/hub-display      the hub panel's tag list: config, ids on the glass, last result
    POST /api/hub-display      {"enabled": true, "timeout_s": 300, "min_interval_s": 60,
                               "title": "...", "show_alias": true, "stats": true,
                               "stats_interval_s": 1800, "rotate": 90, "refresh": true}
    GET  /api/poll?c=a:1:12&e=0  new log lines per pane, new events, and the state
                               (e=tail: only events from now on)
    GET  /api/log              both logs merged, as plain text (optional ?tail=N&pane=hub&grep=...&format=json)
    GET  /api/admin/status     process pid, uptime, supervisor state (localhost only)
    POST /api/admin/restart    clean supervised restart (localhost only)
    GET  /api/preview.png?t=<key>&kind=original|device   a rendered frame
    POST /api/pane/<key>/open      {"port": "...", "baud": 115200}
    POST /api/pane/<key>/close
    POST /api/pane/<key>/clear
    POST /api/pane/<key>/line      {"line": "dtr"|"rts", "value": true|false}
    POST /api/pane/<key>/toggle    {"line": "dtr"}
    POST /api/pane/<key>/remove    close it, forget its port and GPIO pins (kept across restarts)
    POST /api/pane/<key>/add       {"port": "/dev/serial0", "baud": 115200} add it there and open
                                   (a key that does not exist yet makes a hub pane with that key)
    POST /api/hubs/add             {"port": "COM5", "baud": 115200, "name": ""} add another hub;
                                   answers with its pane "key". With a "type" it is what the Add hub
                                   window sends: {"type": "galileo-wifi", "host", "tcp_port", "port", "baud",
                                   "label", "reset", "boot"}; "warning" = added, but not all of it
    GET  /api/hubs/types           the hub types, with the usual settings for this computer
    POST /api/hubs/order           {"keys": ["b", "a"]} the order the Hubs screen lists them in
    POST /api/hubs/connect         open every enabled hub, check that it answers, reset it if not;
                                   progress is in the state's "hub_connect"
    POST /api/pane/<key>/enable    {"enabled": false} close a hub and keep it closed, settings
                                   kept; true opens it again
    POST /api/pane/<key>/port      {"port": "COM5", "baud": 115200} move a listed pane to that port
    POST /api/pane/<key>/rename    {"label": "Living room"}  your own name for a hub; "" = none
    POST /api/pane/<key>/radio     {"band": "eu"|"us"|"", "profile": 0..6|""}  this hub's own; "" = as in Settings
    POST /api/pane/<key>/reset     one 100 ms RTS pulse
    POST /api/pane/<key>/send      {"text": "P", "hex": false, "eol": "lf"|"cr"|"crlf"|"none"}
                                   debug: write those bytes to the port, echoed in the log
    POST /api/cancel
    POST /api/tags/<hex>           {"alias": "...", "notes": "...", "grid_row": 1, "grid_col": 3}
    POST /api/tags/layout          {"tags": [{"hex", "grid_row", "grid_col"}], "shelf_names": {}}
    POST /api/tags/<hex>/assign    {"id": "0100"}  (empty = next free) over the hub port
    POST /api/tags/<hex>/flash     {"path": "Release/shelfkit-europa-....hex"}  OTA firmware update
    POST /api/firmware/multicast   {"tags": ["0100", ...], "path": "..."}  one broadcast, many tags
    POST /api/firmware/multicast/cancel
    POST /api/tags/<hex>/forget    delete the server's record of one tag
    POST /api/tags/<hex>/wipe      wipe the tag's flash and reset it into a new id
    POST /api/tags/<hex>/interval  {"seconds": 300}  idle check-in interval, stored on the tag
    POST /api/tags/<hex>/rail      {"mode": "hold"|"off"}  power mode: NFC tap or battery saver
    POST /api/pane/<key>/visit     {"on": true|false}  10 minutes on the channel of new tags, then back
    POST /api/tags/<hex>/radio     {"profile": 0..6, "band": "eu"|"us"}  the radio profile the tag keeps (no band: its own)
    POST /api/radio/move           {"profile": 0..6, "band": ...}  queue that profile for every tag that takes it
    POST /api/tags/<hex>/nfc       {}  queue writing <phone address>/tag/<ID> to the tag's NFC chip
    POST /api/tags/<hex>/service   draw this tag's service label and push it
    POST /api/tags/<hex>/read      {"start": 0, "length": 12288} SPI flash read-back
    POST /api/queue/cancel         cancel every queued command, or {"id": 7} for one
    GET  /api/dump.bin /api/dump.txt   the last read-back
    /api/templates*                templates and their variables: see templates/web.py
    POST /api/tags/add             {"id": "3F2A"}: a tag nearby that isn't ours yet is ours.
                                   "lock": true also locks it to us, if its firmware can
    POST /api/tags/ignore          {"id": "3F2A"}: a tag nearby is somebody else's: don't ask
    POST /api/tags/release         {"id", "released": true}: another ShelfKit runs this tag now; our hubs
                                   stop answering it, we keep its name and history. false = take it back
    POST /api/tags/<id>/lock       {"code": true}: a key exchange; the tag shows a code
    POST /api/tags/<id>/lock/code  {"match": true}: the code is the same on both screens
    POST /api/tags/<id>/unlock     open to every ShelfKit again
    GET  /api/keys/recovery        the code that brings all keys back; POST {"code"} enters one
                                   (both only on this computer)
    POST /api/tags/forget          {"addrs": [...]} or {"not_seen_for": 600}

State that has to outlive the process lives in shelfkit/store.py (one SQLite
file): settings, tag metadata, rendered bitmaps and the event log.

    GET  /api/updates          this version, the newest release, and an install that runs (updates.py)
    POST /api/updates/check    look on GitHub now
    POST /api/updates/install  {"version": "v1.5.0"}  install the release the page showed

Everything is served under a path as well when one is given (--base-path /shelfkit). The page's own
addresses are relative, so a reverse proxy may also take the path off.

make_server() binds to 127.0.0.1 unless told otherwise (the tests rely on it);
shelfkit-server.py passes 0.0.0.0 by default so the LAN can reach the page.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import hub_types
from .app import App

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Static asset cache: name -> (stamp, raw, gz_or_none, etag, content_type).
# Read again whenever the file changes on disk (its _stamp).
_ASSET_CACHE: dict[str, tuple[tuple, bytes, bytes | None, str, str]] = {}
_ASSET_LOCK = threading.Lock()
_COMPRESSIBLE_TYPES = ("application/json", "text/", "application/javascript")
_GZIP_MIN_BYTES = 512
_CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                  ".css": "text/css; charset=utf-8"}


def _etag_matches(header: str | None, etag: str) -> bool:
    if not header:
        return False
    for part in header.split(","):
        token = part.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == etag:
            return True
    return False


def _stamp(name: str) -> tuple:
    """Changes with the file. The page's also changes with the files whose versions it carries."""
    stat = (STATIC_DIR / name).stat()
    own = (stat.st_mtime_ns, stat.st_size)
    return (own, *(_stamp(other) for other in _VERSIONED)) if name == "index.html" else own


def _etag(raw: bytes) -> str:
    return f'"{hashlib.sha256(raw).hexdigest()[:16]}"'


def _version(etag: str) -> str:
    """The start of its ETag: app.js compares the two."""
    return etag.strip('"')[:8]


def _with_versions(page: bytes) -> bytes:
    """index.html with ?v=<content hash> behind its files, so that a browser can keep them for good
    and never mixes two versions. window.__assetVer has them for the scripts app.js loads."""
    versions = {name: _version(_etag((STATIC_DIR / name).read_bytes())) for name in _VERSIONED}
    for name in ("style.css", "app.js"):
        page = page.replace(f'"./{name}"'.encode(), f'"./{name}?v={versions[name]}"'.encode(), 1)
    script = f"<script>window.__assetVer={json.dumps(versions, separators=(',', ':'))};</script>\n  "
    return page.replace(b"<script>", script.encode() + b"<script>", 1)


def _warm_assets() -> None:
    """Compress everything right after the start, so that the first visitor does not wait for it."""
    for name in ("index.html", *_VERSIONED):
        try:
            _load_asset(name)
        except OSError:
            pass                                       # a request for it says what is wrong


def _load_asset(name: str) -> tuple[bytes, bytes | None, str, str]:
    """Read, ETag, and pre-compress a static asset once per version of the file."""
    path = STATIC_DIR / name
    stamp = _stamp(name)
    with _ASSET_LOCK:
        hit = _ASSET_CACHE.get(name)
        if hit is not None and hit[0] == stamp:
            return hit[1], hit[2], hit[3], hit[4]
    raw = path.read_bytes()
    if name == "index.html":
        raw = _with_versions(raw)
    content_type = _CONTENT_TYPES[path.suffix]
    etag = _etag(raw)
    gz = None
    if len(raw) >= _GZIP_MIN_BYTES and content_type.startswith(_COMPRESSIBLE_TYPES):
        compressed = gzip.compress(raw, compresslevel=6)
        if len(compressed) < len(raw):
            gz = compressed
    with _ASSET_LOCK:
        _ASSET_CACHE[name] = (stamp, raw, gz, etag, content_type)
    return raw, gz, etag, content_type


# Only these are served, so a request path can never escape STATIC_DIR.
ASSETS = {
    "/": "index.html",
    "/index.html": "index.html",
    "/app.js": "app.js",
    "/apps.js": "apps.js",               # the Apps screen
    "/templates.js": "templates.js",     # the Templates screen and the Fleet popout
    "/updates.js": "updates.js",         # Settings > Updates, and its notice in the sidebar
    "/locks.js": "locks.js",               # the new-tag card, locking, the recovery code
    "/integrations.js": "integrations.js",   # Settings > Smart home, and the Link button
    "/aimodel.js": "aimodel.js",         # the model and effort picker in those chats
    "/airefs.js": "airefs.js",           # pictures pasted in the AI chats (Templates, Develop)
    "/develop.js": "develop.js",         # the Develop screen, Settings > AI services
    "/codeedit.js": "codeedit.js",       # its highlighter and go-to-definition
    "/diag.js": "diag.js",               # the Diagnostics screen
    "/diagfleet.js": "diagfleet.js",     # its Fleet mode
    "/style.css": "style.css",
    "/inkapps.html": "inkapps.html",     # InkServices + InkLayout development page
}
_VERSIONED = sorted((name for name in ASSETS.values() if not name.endswith(".html")),
                    key=("style.css", "app.js").__contains__, reverse=True)      # what a page needs first


class Handler(BaseHTTPRequestHandler):
    server_version = "ShelfKit-Server"
    protocol_version = "HTTP/1.1"
    wbufsize = 64 * 1024               # headers and body go out together,
    disable_nagle_algorithm = True     # and at once
    app: App = None  # set by serve()
    base_path = ""   # "/shelfkit": also serve everything under it

    # ── plumbing ───────────────────────────────────────────────────────────
    def log_message(self, fmt: str, *args) -> None:  # noqa: A003 - base class name
        """Silence the access log: the UI polls several times a second."""

    def handle_expect_100(self) -> bool:
        """The client waits for this one before it sends its body, so it can't stay in the buffer."""
        go_on = super().handle_expect_100()
        self.wfile.flush()
        return go_on

    def _accepts_gzip(self) -> bool:
        return "gzip" in (self.headers.get("Accept-Encoding") or "").lower()

    def _send(self, status: int, body: bytes, content_type: str, cache: str = "no-store",
              etag: str | None = None, pre_gz: bytes | None = None) -> None:
        compressible = content_type.startswith(_COMPRESSIBLE_TYPES)
        use_gz = False
        out = body
        if compressible and self._accepts_gzip():
            if pre_gz is not None:
                out = pre_gz
                use_gz = True
            elif len(body) >= _GZIP_MIN_BYTES:
                compressed = gzip.compress(body, compresslevel=2)   # a third of the time of level 4
                if len(compressed) < len(body):
                    out = compressed
                    use_gz = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(out)))
        if use_gz:
            self.send_header("Content-Encoding", "gzip")
        if compressible:
            self.send_header("Vary", "Accept-Encoding")
        if etag is not None:
            self.send_header("ETag", etag)
        # Dynamic API responses use no-store; the page uses no-cache + ETag so a reload
        # revalidates cheaply (304) and still picks up changes after a restart. Its files
        # are kept for good under the version it asks for (_with_versions).
        # Preview PNGs opt in to max-age + immutable: their token is a content hash.
        self.send_header("Cache-Control", cache)
        self.end_headers()
        self.wfile.write(out)

    def _send_304(self, etag: str, cache: str = "no-cache", vary: bool = False) -> None:
        self.send_response(HTTPStatus.NOT_MODIFIED)
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", cache)
        if vary:
            self.send_header("Vary", "Accept-Encoding")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self._send(status, raw, "application/json")

    def _error(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._json({"error": message}, status)

    def _is_local_admin(self) -> bool:
        """Loopback peer, not proxied, and Host header points to loopback (blocks DNS rebinding)."""
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return False
        if self.headers.get("X-Forwarded-For") or self.headers.get("Forwarded"):
            return False
        host = (self.headers.get("Host") or "").strip().lower()
        if host:
            if host.startswith("["):
                hostname = host.partition("]")[0] + "]"
            else:
                hostname = host.partition(":")[0]
            if hostname not in ("127.0.0.1", "localhost", "[::1]"):
                return False
        return True

    def _body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _under_base(self) -> bool:
        """Take --base-path off the address. False when the answer was a redirect to it."""
        base = self.base_path
        path, mark, query = self.path.partition("?")
        if base and path == base:           # the page's relative addresses need the slash
            self.send_response(HTTPStatus.MOVED_PERMANENTLY)
            self.send_header("Location", f"{base}/{mark}{query}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        if base and path.startswith(base + "/"):
            self.path = "/" + self.path[len(base):].lstrip("/")
        return True

    # ── routes ─────────────────────────────────────────────────────────────
    def do_GET(self) -> None:  # noqa: N802 - base class name
        if not self._under_base():
            return None
        url = urlparse(self.path)
        path = unquote(url.path)
        query = parse_qs(url.query)

        if path.startswith(("/tag/", "/t/")):            # /tag/<ID>: what an NFC tap opens
            self.app.wait_services()
            from .inkservices import phone as inkphone
            if inkphone.handle_get(self, path, url.query):
                return None
        if path in ASSETS:
            return self._serve_asset(ASSETS[path], (query.get("v") or [""])[0])
        if path == "/api/inkapps" or path.startswith(("/api/inkapps/", "/api/layout/")):
            if path.startswith("/api/inkapps"):
                self.app.wait_services()
            from .inkservices import web as inkweb
            if inkweb.handle_get(self, path, query):
                return None
        if path.startswith("/api/dev/"):
            self.app.wait_services()
            from .inkservices import develop as inkdev
            if inkdev.handle_get(self, path, query):
                return None
        if path == "/api/ai" or path.startswith("/api/ai/"):
            from .ai import web as aiweb
            if aiweb.handle_get(self, path, query):
                return None
        if path == "/api/integrations" or path.startswith("/api/integrations/"):
            self.app.wait_services()
            from .integrations import web as intweb
            if intweb.handle_get(self, path, query):
                return None
        if path == "/api/templates" or path.startswith("/api/templates/"):
            self.app.wait_services()
            from .templates import web as tplweb
            if tplweb.handle_get(self, path, query):
                return None
        if path == "/api/keys/recovery":
            if not self._is_local_admin():
                return self._error("only on the computer ShelfKit runs on", HTTPStatus.FORBIDDEN)
            return self._json({"code": self.app.tagkeys.show_recovery()})
        if path == "/api/state":
            raw, gz, _ver = self.app.state_encoded()
            return self._send(HTTPStatus.OK, raw, "application/json", pre_gz=gz)
        if path == "/api/hub-display":
            return self._json(self.app.hubdisp.info())
        if path == "/api/hubs/types":
            return self._json({"types": hub_types.listing(self.app.gpio.model)})
        if path == "/api/gpio":
            return self._json(self.app.gpio.info())
        if path == "/api/flash":
            from . import flasher
            from .app import REPO_ROOT
            return self._json({"flash": self.app.flash.info(full=True),
                               "files": flasher.hex_files(REPO_ROOT / "Release")})
        if path == "/api/images":
            folder = (query.get("dir") or [""])[0].strip()
            result = self.app.list_images(folder)
            return self._json(result, HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST)
        if path == "/api/voltage":
            import time as _time
            try:
                until = float((query.get("until") or [_time.time()])[0])
                since = float((query.get("since") or [until - 86400.0 * 7])[0])
            except ValueError:
                return self._error("since and until are unix times")
            tag = (query.get("tag") or [""])[0].strip().upper()
            if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                return self._error("tag is a hex id such as 0100")
            return self._json(self.app.voltage_history(tag, since, until))
        if path == "/api/rssi":
            import time as _time
            try:
                until = float((query.get("until") or [_time.time()])[0])
                since = float((query.get("since") or [until - 86400.0 * 7])[0])
            except ValueError:
                return self._error("since and until are unix times")
            tag = (query.get("tag") or [""])[0].strip().upper()
            if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                return self._error("tag is a hex id such as 0100")
            return self._json(self.app.rssi_history(tag, since, until))
        if path in ("/api/diag/fleet", "/api/diag/band"):
            import time as _time
            try:
                until = float((query.get("until") or [_time.time()])[0])
                since = float((query.get("since") or [until - 86400.0 * 7])[0])
            except ValueError:
                return self._error("since and until are unix times")
            if until <= since:
                return self._error("until comes after since")
            if path == "/api/diag/fleet":
                only = [t.strip().upper() for t in (query.get("tags") or [""])[0].split(",")
                        if t.strip()]
                if any(len(t) > 4 or any(c not in "0123456789ABCDEF" for c in t) for t in only):
                    return self._error("tags is a comma list of hex ids such as 0100,0101")
                return self._json(self.app.diag_fleet(since, until, only or None))
            exclude = (query.get("exclude") or [""])[0].strip().upper() or None
            return self._json(self.app.diag_band(since, until, exclude))
        if path == "/api/diag/tag":
            tag = (query.get("tag") or [""])[0].strip().upper()
            if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                return self._error("tag is a hex id such as 0100")
            return self._json(self.app.diag_tag(tag))
        if path == "/api/events":
            tag = (query.get("tag") or [""])[0].strip().upper()
            if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                return self._error("tag is a hex id such as 0100")
            try:
                limit = int((query.get("limit") or ["2000"])[0])
            except ValueError:
                return self._error("limit is a number")
            return self._json(self.app.tag_events(tag, limit))
        if path == "/api/fw-history":
            tag = (query.get("tag") or [""])[0].strip().upper()
            if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                return self._error("tag is a hex id such as 0100")
            return self._json(self.app.fw_history(tag))
        if path == "/api/power-runs":
            run = (query.get("id") or [""])[0]
            if run:
                try:
                    found = self.app.power_run(int(run))
                except ValueError:
                    return self._error("id is a number")
                if found is None:
                    return self._error(f"no archived measurement {run}", HTTPStatus.NOT_FOUND)
                return self._json(found)
            tag = (query.get("tag") or [""])[0].strip().upper()
            if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                return self._error("tag is a hex id such as 0100")
            return self._json(self.app.power_runs(tag))
        if path == "/api/aliases.csv":
            return self._send(HTTPStatus.OK, self.app.aliases_csv().encode("utf-8"),
                              "text/csv; charset=utf-8")
        if path == "/api/poll":
            cursors = parse_cursors((query.get("c") or [""])[0])
            event_text = (query.get("e") or ["0"])[0]
            try:
                event_cursor = self.app.event_cursor() if event_text == "tail" else int(event_text)
            except ValueError:
                event_cursor = 0
            state_version = None
            v_raw = (query.get("v") or [""])[0].strip()
            if v_raw:
                try:
                    state_version = int(v_raw)
                except ValueError:
                    state_version = None
            wait_s = 0.0
            w_raw = (query.get("wait") or [""])[0].strip()
            if w_raw:
                try:
                    wait_s = max(0.0, min(5.0, float(w_raw)))
                except ValueError:
                    wait_s = 0.0
            raw, gz = self.app.poll_encoded(cursors, event_cursor, state_version=state_version, wait=wait_s)
            return self._send(HTTPStatus.OK, raw, "application/json", pre_gz=gz)
        if path == "/api/preview.png":
            return self._serve_preview(
                (query.get("t") or [""])[0], (query.get("kind") or ["device"])[0]
            )
        if path in ("/api/dump.bin", "/api/dump.txt"):
            kind = "bin" if path.endswith(".bin") else "txt"
            file = self.app.dump_file(kind)
            if file is None or not file.is_file():
                return self._error("no read-back yet", HTTPStatus.NOT_FOUND)
            body = file.read_bytes()
            if kind == "bin":
                content_type = "application/octet-stream"
            else:
                content_type = "text/plain; charset=utf-8"
            self._send(HTTPStatus.OK, body, content_type, cache="no-store")
            return
        if path == "/api/log":
            pane_f = (query.get("pane") or [""])[0].strip() or None
            grep = (query.get("grep") or [""])[0] or None
            use_regex = (query.get("re") or [""])[0].strip().lower() in ("1", "true", "yes")
            tail_raw = (query.get("tail") or [""])[0].strip()
            tail = None
            if tail_raw:
                try:
                    tail = int(tail_raw)
                except ValueError:
                    return self._error("tail is a positive integer")
                if tail <= 0:
                    return self._error("tail is a positive integer")
            after_raw = (query.get("after") or [""])[0].strip()
            after = None
            if after_raw:
                try:
                    after = int(after_raw)
                except ValueError:
                    return self._error("after is an integer arrival counter")
            fmt = (query.get("format") or [""])[0].strip().lower()
            try:
                if fmt == "json":
                    return self._json(self.app.log_rows(
                        pane_filter=pane_f, grep=grep, tail=tail,
                        use_regex=use_regex, after=after,
                    ))
                text = self.app.combined_log(
                    pane_filter=pane_f, grep=grep, tail=tail,
                    use_regex=use_regex, after=after,
                )
            except ValueError as exc:
                return self._error(str(exc))
            return self._send(
                HTTPStatus.OK,
                text.encode("utf-8", "replace"),
                "text/plain; charset=utf-8",
            )
        if path == "/api/updates":
            return self._json(self.app.updates.info())
        if path == "/api/admin/status":
            if not self._is_local_admin():
                return self._error("admin endpoints are localhost-only", HTTPStatus.FORBIDDEN)
            return self._json(self.app.admin_status())
        return self._error(f"no such path {path}", HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802 - base class name
        if not self._under_base():
            return None
        path = unquote(urlparse(self.path).path)
        if path.startswith(("/tag/", "/t/")):   # tag page forms: urlencoded, own origin check
            self.app.wait_services()
            from .inkservices import phone as inkphone
            if inkphone.handle_post(self, path):
                return None
        # A page on another site can POST here too (a plain form needs no permission), and
        # this server drives serial ports and runs the flasher. Browsers always say which
        # site a POST came from, so refuse one that is not this page.
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self._error("cross-site request refused", HTTPStatus.FORBIDDEN)
        if path.startswith("/hook/"):            # /hook/<token>
            self.app.wait_services()
            from .integrations import web as intweb
            if intweb.handle_hook(self, path):
                return None
        body = self._body()
        if path.startswith(("/api/inkapps/", "/api/layout/")):
            if path.startswith("/api/inkapps/"):
                self.app.wait_services()
            from .inkservices import web as inkweb
            if inkweb.handle_post(self, path, body):
                return None
        if path.startswith("/api/dev/"):
            self.app.wait_services()
            from .inkservices import develop as inkdev
            if inkdev.handle_post(self, path, body):
                return None
        if path.startswith("/api/ai/"):
            from .ai import web as aiweb
            if aiweb.handle_post(self, path, body):
                return None
        if path.startswith("/api/integrations/"):
            self.app.wait_services()
            from .integrations import web as intweb
            if intweb.handle_post(self, path, body):
                return None
        if path.startswith("/api/templates/"):
            self.app.wait_services()
            from .templates import web as tplweb
            if tplweb.handle_post(self, path, body):
                return None
        parts = [part for part in path.split("/") if part]
        # every endpoint is /api/<something>
        if not parts or parts[0] != "api":
            return self._error(f"no such path {path}", HTTPStatus.NOT_FOUND)

        try:
            if parts == ["api", "admin", "restart"]:
                if not self._is_local_admin():
                    return self._error("admin endpoints are localhost-only", HTTPStatus.FORBIDDEN)
                _ok, status, payload = self.app.request_restart(force=bool(body.get("force")))
                return self._json(payload, status)
            if parts == ["api", "flash"]:
                result = self.app.flash.start(
                    str(body.get("method") or ""), str(body.get("path") or ""),
                    body.get("pane"), bool(body.get("allow_partial")), body.get("port"),
                    bootloader=bool(body.get("bootloader")), check=bool(body.get("check")))
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.CONFLICT
                return self._json({**result, "state": self.app.state()}, status)
            if parts == ["api", "flash", "cancel"]:
                return self._json({**self.app.flash.cancel(), "state": self.app.state()})
            if parts == ["api", "updates", "check"]:
                return self._json(self.app.updates.check())
            if parts == ["api", "updates", "install"]:
                result = self.app.updates.install(str(body.get("version") or ""))
                return self._json({**result, **self.app.updates.info(), "error": result.get("error")},
                                  HTTPStatus.OK if result["ok"] else HTTPStatus.CONFLICT)
            if parts == ["api", "prefs"]:
                result = self.app.set_prefs(body)
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST
                return self._json({**result, "state": self.app.state()}, status)
            if parts == ["api", "hub-poll"]:
                # {"delay_s": 0} all tags poll at their normal rate; 10..2550 in steps of 10
                result = self.app.set_hub_poll_delay(body.get("delay_s"))
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST
                return self._json({**result, "state": self.app.state()}, status)
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "poll":
                # {"delay_s": 0} the tag follows the hub again; 10..2550 overrides it
                result = self.app.set_tag_poll_delay(parts[2], body.get("delay_s"))
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST
                return self._json({**result, "state": self.app.state()}, status)
            if parts == ["api", "paint"]:
                # {"tag": "0100", "data": "<base64 PNG at panel size>"}
                tag = str(body.get("tag") or "").strip().upper()
                if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                    return self._error("tag is a hex id such as 0100")
                result = self.app.paint_image(int(tag, 16), str(body.get("data") or ""),
                                              str(body.get("path") or "") or None)
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST
                return self._json({"result": result, "state": self.app.state()}, status)
            if parts == ["api", "image", "upload"]:
                result = self.app.upload_image(
                    str(body.get("name") or ""), str(body.get("data") or ""),
                    str(body.get("dir") or ""))
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST
                return self._json({"result": result, "state": self.app.state()}, status)
            if parts == ["api", "image", "delete"]:
                result = self.app.delete_image(str(body.get("path") or ""))
                if not result["ok"]:
                    status = (HTTPStatus.NOT_FOUND if result.get("missing")
                              else HTTPStatus.BAD_REQUEST)
                else:
                    status = HTTPStatus.OK
                return self._json({"result": result, "state": self.app.state()}, status)
            if parts == ["api", "power-runs"]:
                # {"tag": "0100", "reason": "battery"|"firmware"|"other", "note": "..."}
                tag = str(body.get("tag") or "").strip().upper()
                if not tag or len(tag) > 4 or any(c not in "0123456789ABCDEF" for c in tag):
                    return self._error("tag is a hex id such as 0100")
                result = self.app.archive_power(tag, str(body.get("reason") or ""),
                                                str(body.get("note") or ""))
                return self._json(result, HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST)
            if parts == ["api", "power-runs", "delete"]:
                try:
                    run_id = int(body.get("id"))
                except (TypeError, ValueError):
                    return self._error("id is a number")
                result = self.app.delete_power_run(run_id)
                return self._json(result, HTTPStatus.OK if result["ok"] else HTTPStatus.NOT_FOUND)
            if parts == ["api", "aliases"]:
                result = self.app.import_aliases(str(body.get("csv") or ""))
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "hub-display"]:
                # {"enabled": true, "timeout_s": 300, "min_interval_s": 60, "title": "...",
                #  "show_alias": true, "stats": true, "stats_interval_s": 1800, "rotate": 90,
                #  "panel": "auto"|"2.6"|"2.2",
                #  "refresh": true (redraw now)}
                self.app.hubdisp.configure(refresh=bool(body.get("refresh")), **{
                    k: v for k, v in body.items() if k != "refresh"})
                return self._json(self.app.hubdisp.info())
            if parts == ["api", "gpio"]:
                # {"chip": "", "panes": {"hub": {"reset": "17", "boot": "27:high"}}}
                return self._json(self.app.gpio.configure(body))
            if parts == ["api", "cancel"]:
                self.app.cancel()
                return self._json(self.app.state())
            if parts == ["api", "queue", "cancel"]:
                if body.get("id") is not None:
                    try:
                        result = self.app.cancel_job(int(body["id"]))
                    except (TypeError, ValueError):
                        return self._error("id is a number")
                else:
                    result = self.app.cancel_queue()
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "tags", "forget"]:
                # batch: {"addrs": [...]} or {"not_seen_for": 600}
                result = self.app.forget_tags(
                    body.get("addrs") or [], body.get("not_seen_for"))
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "tags", "add"]:
                try:                            # {"id": "3F2A"}: a tag nearby that is ours
                    addr = int(str(body.get("id")), 16)
                except ValueError:
                    return self._error("id is a tag's 4-digit hex id")
                result = self.app.own.add(addr)
                if result["ok"] and body.get("lock") and self.app.tagkeys.supported(addr):
                    result = {**self.app.tagkeys.queue(addr), "id": result["id"]}
                return self._json({**result, "state": self.app.state()},
                                  HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST)
            if parts == ["api", "tags", "release"]:
                try:
                    addr = int(str(body.get("id")), 16)
                except ValueError:
                    return self._error("id is a tag's 4-digit hex id")
                result = self.app.own.release(addr, body.get("released") is not False)
                return self._json({"result": result, "state": self.app.state()},
                                  HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST)
            if parts == ["api", "tags", "ignore"]:
                try:
                    addr = int(str(body.get("id")), 16)
                except ValueError:
                    return self._error("id is a tag's 4-digit hex id")
                self.app.own.ignore(addr)
                return self._json({"ok": True, "state": self.app.state()})
            if parts == ["api", "keys", "recovery"]:
                if not self._is_local_admin():
                    return self._error("only on the computer ShelfKit runs on", HTTPStatus.FORBIDDEN)
                return self._json(self.app.tagkeys.recover(str(body.get("code") or "")))
            if len(parts) in (4, 5) and parts[1] == "tags" and parts[3] in ("lock", "unlock"):
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                if parts[4:] == ["code"]:
                    result = self.app.tagkeys.confirm(addr, body.get("match") is True)
                elif parts[3] == "lock":
                    result = self.app.tagkeys.queue(addr, body.get("code") is not False)
                else:
                    result = self.app.enqueue("unlock", addr, "unlock")
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "tags", "layout"]:
                # the shelf wall's drag and drop: {"tags": [{"hex", "grid_row", "grid_col"}],
                # "shelf_names": {...} (optional)}
                result = self.app.set_layout(body.get("tags"), body.get("shelf_names"))
                status = HTTPStatus.OK if result["ok"] else HTTPStatus.BAD_REQUEST
                return self._json({**result, "state": self.app.state()}, status)
            if len(parts) == 3 and parts[1] == "tags":
                # Tag metadata: alias, notes and the fleet-map position. The only
                # things on a tag the user types rather than the board reporting.
                updated = self.app.set_tag(parts[2], **body)
                if updated is None:
                    return self._error(f"bad tag id {parts[2]}")
                return self._json({"tag": updated, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "read":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                try:
                    start = int(str(body.get("start") or "0"), 0)
                    length = int(str(body.get("length") or hex(0x3000)), 0)
                except ValueError:
                    return self._error("start/length must be numbers")
                result = self.app.enqueue("read", addr, "read flash",
                                          start=start, length=length)
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "service":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.enqueue("service", addr, "service label",
                                          note=body.get("note"), alias=body.get("alias"))
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "greytest":
                # EXPERIMENT (Documentation/plans/2026-12-27-europa-grayscale.md), only for a tag with a
                # SHELF_GREY_TEST build: {path, planes?: [base64, base64], wave?: 14 bytes}
                if not self._is_local_admin():
                    return self._error("only on this computer", HTTPStatus.FORBIDDEN)
                grey = None
                if body.get("planes"):
                    one, two = (base64.b64decode(p) for p in body["planes"])
                    grey = (one, two, bytes(body["wave"]))
                    if len(one) != 5624 or len(two) != 5624 or len(grey[2]) != 14:
                        return self._error("two planes of 5624 bytes and a wave of 14")
                return self._json({"result": self.app.enqueue(
                    "image", int(parts[2], 16), "grey test", path=str(body.get("path") or ""),
                    fit="stretch", dither="threshold", grey=grey)})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "wipe":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.enqueue("wipe", addr, "factory reset")
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "interval":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.queue_poll_interval(addr, body.get("seconds"))
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "radio":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.queue_tag_radio(addr, body.get("profile"), body.get("band"))
                if result.get("ok"):
                    self.app.channels.by_hand(addr, int(body["profile"]))
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "radio", "move"]:
                result = self.app.queue_radio_all(body.get("profile"), body.get("band"))
                for hex_id in result["queued"]:
                    self.app.channels.by_hand(int(hex_id, 16), int(body["profile"]))
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "rail":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.queue_rail_mode(addr, body.get("mode"))
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "nfc":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.queue_nfc_link(addr)
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "forget":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                result = self.app.forget_tags([addr])
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "firmware", "multicast"]:
                result = self.app.mc_update(body.get("tags") or [], str(body.get("path") or ""))
                return self._json({"result": result, "state": self.app.state()})
            if parts == ["api", "firmware", "multicast", "cancel"]:
                return self._json({"result": self.app.mc_cancel(), "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "flash":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                path = str(body.get("path") or "")
                from . import firmware
                stamp = firmware.file_info(Path(path)) if path else None
                label = (Path(path).name or "firmware") + (f" {stamp['text']}" if stamp else "")
                result = self.app.enqueue("firmware", addr, label, path=path,
                                          build=stamp["build"] if stamp else None)
                return self._json({"result": result, "state": self.app.state()})
            if len(parts) == 4 and parts[1] == "tags" and parts[3] == "assign":
                try:
                    addr = int(parts[2], 16)
                except ValueError:
                    return self._error(f"bad tag id {parts[2]}")
                wanted = str(body.get("id") or "")
                result = self.app.enqueue("id", addr, f"set id {wanted}", id=wanted)
                return self._json({"result": result, "state": self.app.state()})
            if path == "/api/hubs/add" and body.get("type"):
                return self._pane_result(self.app.add_hub_of_type(body))
            if path == "/api/hubs/add":
                return self._pane_result(self.app.add_hub(
                    body.get("port"), body.get("baud"), body.get("name")))
            if path == "/api/hubs/order":
                return self._pane_result(self.app.set_hub_order(body.get("keys")))
            if path == "/api/hubs/connect":
                return self._pane_result(self.app.connect_hubs())
            if len(parts) == 4 and parts[1] == "pane":
                return self._pane_command(parts[2], parts[3], body)
        except Exception as exc:  # noqa: BLE001 - a bad request must not kill the server
            return self._error(f"{type(exc).__name__}: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)
        return self._error(f"no such path {path}", HTTPStatus.NOT_FOUND)

    def _pane_result(self, result: dict) -> None:
        self._json({**result, "state": self.app.state()},
                   HTTPStatus.OK if result["ok"] else HTTPStatus.CONFLICT)

    def _pane_command(self, key: str, action: str, body: dict) -> None:
        if key not in self.app.panes:
            if action == "add":
                return self._pane_result(self.app.add_hub(
                    body.get("port"), body.get("baud"), body.get("name"), key=key))
            return self._error(f"no pane {key}", HTTPStatus.NOT_FOUND)
        if action == "open":
            self.app.open_pane(key, body.get("port"), body.get("baud"))
        elif action == "close":
            self.app.close_pane(key)
        elif action in ("remove", "add", "port"):
            if action == "remove":
                result = self.app.remove_pane(key)
            elif action == "add":
                result = self.app.add_pane(key, body.get("port"), body.get("baud"))
            else:
                result = self.app.change_port(key, body.get("port"), body.get("baud"))
            return self._pane_result(result)
        elif action == "enable":
            if not isinstance(body.get("enabled"), bool):
                return self._error("enabled must be true or false")
            return self._pane_result(self.app.set_hub_enabled(key, body["enabled"]))
        elif action == "rename":
            return self._pane_result(self.app.rename_hub(key, str(body.get("label") or "")))
        elif action == "radio":
            return self._pane_result(self.app.set_hub_radio(key, body))
        elif action == "visit":
            channels = self.app.channels
            return self._pane_result(channels.end_visit(key) if body.get("on") is False else channels.visit(key))
        elif action == "clear":
            self.app.clear_pane(key)
        elif action == "heartbeat":
            self.app.heartbeat(key, "asked from the page")
        elif action == "line":
            line = str(body.get("line") or "").lower()
            if line not in ("dtr", "rts"):
                return self._error("line must be dtr or rts")
            self.app.set_line(key, line, bool(body.get("value")))
        elif action == "toggle":
            line = str(body.get("line") or "").lower()
            if line not in ("dtr", "rts"):
                return self._error("line must be dtr or rts")
            self.app.toggle_line(key, line)
        elif action == "reset":
            self.app.pulse_reset(key)
        elif action == "send":
            result = self.app.send_raw(
                key, str(body.get("text") or ""), bool(body.get("hex")), str(body.get("eol") or "lf")
            )
            if not result.get("ok"):
                return self._error(result.get("error") or "not sent")
        else:
            return self._error(f"no action {action}", HTTPStatus.NOT_FOUND)
        return self._json(self.app.state())

    def _serve_preview(self, token: str, kind: str) -> None:
        """A preview PNG: kind=original (colour) or kind=device (1:1 BWR).

        Served from the render cache first, then from the store - a stored frame
        keeps working across a restart, which is what makes Fleet thumbnails
        permanent.
        """
        norm = "original" if kind == "original" else "device"
        etag = f'"{token}-{norm}"' if token else None
        cache = "max-age=3600, immutable"
        if etag and _etag_matches(self.headers.get("If-None-Match"), etag):
            return self._send_304(etag, cache=cache)
        body = self.app.bitmap_png(token, norm)
        if body is None:
            return self._error("that preview has expired - render it again", HTTPStatus.NOT_FOUND)
        # The token is a hash of the render inputs, so this document never changes.
        self._send(HTTPStatus.OK, body, "image/png", cache=cache, etag=etag)

    def _serve_asset(self, name: str, version: str = "") -> None:
        try:
            raw, gz, etag, content_type = _load_asset(name)
        except OSError as exc:
            return self._error(f"cannot read {name}: {exc}", HTTPStatus.INTERNAL_SERVER_ERROR)
        # an old version's address gets the file of now, which nobody may keep under that name
        cache = "max-age=31536000, immutable" if version and version == _version(etag) else "no-cache"
        if _etag_matches(self.headers.get("If-None-Match"), etag):
            return self._send_304(etag, cache=cache, vary=True)
        self._send(HTTPStatus.OK, raw, content_type, cache=cache, etag=etag, pre_gz=gz)


def parse_cursors(value: str) -> dict[str, str]:
    """Parse the poll query: "hub=1:12,tag=0:3" -> {"hub": "1:12", "tag": "0:3"}.

    The separator between the pane name and its cursor is "=", and the cursor
    itself is "epoch:seq". Splitting on ":" first - which is what a "hub:1:12"
    form would suggest - silently turns the key into "hub=1", the lookup misses,
    and every poll then returns the whole buffer again. That is the bug that made
    the console look like it was re-printing: keep the "=" split first.
    A "hub:1:12" form is also accepted for older callers.
    """
    cursors: dict[str, str] = {}
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        key, sep, cursor = part.partition("=")
        if not sep:                      # legacy "hub:1:12"
            key, _, cursor = part.partition(":")
        epoch, _, seq = cursor.partition(":")
        if key:
            cursors[key] = f"{epoch}:{seq}"
    return cursors


def lan_address() -> str:
    """This machine's address on the local network.

    Connecting a UDP socket sends nothing; it only makes the OS pick the interface
    it would route through. 192.0.2.1 is a documentation address (RFC 5737)."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class QuietServer(ThreadingHTTPServer):
    """A browser or proxy that drops a keep-alive connection (reload, closed tab, a
    phone going to sleep) is normal: don't print a traceback for it."""

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def clean_base_path(text: str | None) -> str:
    """"/shelfkit/" -> "/shelfkit"; "" and "/" mean none. ValueError when it can't be one."""
    path = "/" + (text or "").strip().strip("/")
    if path == "/":
        return ""
    if not re.fullmatch(r"(/[A-Za-z0-9_-]{1,40}){1,4}", path):
        raise ValueError("use letters, digits, - and _, such as /shelfkit")
    if path.split("/")[1] in ("api", "tag", "t", "hook"):
        raise ValueError(f"/{path.split('/')[1]} is ShelfKit's own")
    return path


def make_server(app: App, host: str = "127.0.0.1", port: int = 8765, base_path: str = "") -> ThreadingHTTPServer:
    handler = type("ShelfKitHandler", (Handler,), {"app": app, "base_path": base_path})
    server = QuietServer((host, port), handler)
    server.daemon_threads = True
    app.long_poll = True
    threading.Thread(target=_warm_assets, name="asset-warm", daemon=True).start()
    # where the tag pages are, unless Settings names the address phones use (a proxy)
    bound, real_port = server.server_address[:2]
    shown = lan_address() if bound in ("0.0.0.0", "::", "") else bound
    app.server_base = f"http://{shown}{'' if real_port == 80 else f':{real_port}'}{base_path}"
    return server


def serve(app: App, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    """Start serving in a background thread; returns the running server."""
    server = make_server(app, host, port)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    return server
