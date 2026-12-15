"""Durable state for the server: one SQLite file, no ORM.

Everything the server would otherwise forget on restart lives here — the editor's
image and render options, the port each pane was using, what each tag was last
seen doing and last sent, the rendered bitmaps themselves (so thumbnails and
previews survive a bounce), and an append-only event log that backs the Logs
screen.

One connection, guarded by a lock: the app calls in from HTTP threads, the
per-pane reader threads and the image-push thread. SQLite in WAL mode handles
that fine at this scale, and a lock keeps it simple enough to reason about.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

SCHEMA_VERSION = 19
MAX_EVENTS = 5000      # keep the newest N; the Logs screen never shows more
MAX_BITMAPS = 64       # content store ceiling (each row ~15 KB of blobs)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,          -- JSON
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tags (
    hex_id      TEXT PRIMARY KEY,      -- '0100', 4 uppercase hex, no prefix
    alias       TEXT,
    notes       TEXT,
    grid_row    INTEGER,               -- fleet-map position, both null until set
    grid_col    INTEGER,
    last_seen   REAL,                  -- unix time of the last POLL
    seen_count  INTEGER NOT NULL DEFAULT 0,
    last_status TEXT,
    battery     INTEGER,
    push_name   TEXT,                  -- last content pushed to this tag
    push_key    TEXT,                  -- the bitmap it was rendered into
    push_at     REAL,
    fw_version  TEXT,                  -- '0.0.1', from the tag's last NFC-tapped poll
    fw_build    INTEGER,
    avg_ua      INTEGER,               -- average current since the tag's boot
    life_days   INTEGER,               -- estimated battery life from that
    fw_at       REAL,                  -- when that report arrived
    poll_s      INTEGER,               -- idle check-in interval the tag acknowledged (SM_OP_SET_POLL)
    nfc_url     TEXT,                  -- the link its NFC chip holds, as read back after writing it
    nfc_at      REAL,
    rail_off    INTEGER,               -- power mode the tag acknowledged (SM_OP_SET_RAIL): 1 = battery saver
    radio       INTEGER,               -- radio profile the tag stores (SM_OP_SET_RADIO / its poll)
    board       INTEGER,               -- board id it reports (shelfboard.h, poll byte 23, 1.1.0-69)
    hub_pane    TEXT,                  -- key of the pane (hub) that last heard it
    uid         TEXT,                  -- random and permanent: it follows a new hex id, so the smart
    created_at  REAL NOT NULL          -- home keeps knowing the tag (integrations/)
);

CREATE TABLE IF NOT EXISTS bitmaps (
    key          TEXT PRIMARY KEY,     -- render key (hash of source + options)
    name         TEXT,
    source       TEXT,
    fit          TEXT,
    dither       TEXT,
    angle        INTEGER,
    width        INTEGER NOT NULL,
    height       INTEGER NOT NULL,
    midtone      REAL,
    bw           BLOB,                 -- 5624-byte transport planes
    red          BLOB,
    original_png BLOB NOT NULL,
    device_png   BLOB NOT NULL,
    created_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS bitmaps_created ON bitmaps(created_at DESC);

CREATE TABLE IF NOT EXISTS events (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    at     REAL NOT NULL,
    hex_id TEXT,
    event  TEXT NOT NULL,              -- sync|push|ok|fail|error|boot|bootloader
    detail TEXT
);
CREATE INDEX IF NOT EXISTS events_at ON events(at DESC);
""" + """
CREATE TABLE IF NOT EXISTS voltage (    -- every supply-voltage reading a tag has reported
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    hex_id TEXT NOT NULL,
    at     REAL NOT NULL,
    raw    INTEGER NOT NULL,           -- volts * 256, as the tag sends it
    fw     TEXT,                       -- the firmware the tag ran then, '1.1.0-49' (null: unknown)
    sag    INTEGER,                    -- 1.1.0-63 hourly: rested minus receiver-on VDD, 1/256 V
    temp   INTEGER,                    -- ... die temperature, deg C
    esag   INTEGER                     -- ... rested minus mid-refresh VDD, 1/256 V
);
CREATE INDEX IF NOT EXISTS voltage_tag_at ON voltage(hex_id, at);
CREATE INDEX IF NOT EXISTS voltage_at ON voltage(at);

CREATE TABLE IF NOT EXISTS rssi (       -- the hub's read of each tag's signal, one per poll
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    hex_id TEXT NOT NULL,
    at     REAL NOT NULL,
    dbm    INTEGER NOT NULL             -- signed dBm, as the hub prints rssi=
);
CREATE INDEX IF NOT EXISTS rssi_tag_at ON rssi(hex_id, at);

CREATE TABLE IF NOT EXISTS fw_reports ( -- every firmware report: the first poll after each reset
    id       INTEGER PRIMARY KEY AUTOINCREMENT,  -- (power-up, update, flashing) and each NFC tap
    hex_id   TEXT NOT NULL,
    at       REAL NOT NULL,
    version  TEXT NOT NULL,            -- '1.1.0-49'
    avg_ua   INTEGER,                  -- the tag's software ammeter: average since its boot
    uptime_s INTEGER                   -- seconds since that boot (16 bits on the tag); null: unknown
);
CREATE INDEX IF NOT EXISTS fw_reports_tag_at ON fw_reports(hex_id, at);

CREATE TABLE IF NOT EXISTS power_runs ( -- an archived power measurement: one battery / firmware
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    hex_id     TEXT NOT NULL,
    started_at REAL NOT NULL,          -- the previous archive (or 0: from the first reading)
    ended_at   REAL NOT NULL,          -- when it was archived; the next measurement starts here
    reason     TEXT NOT NULL,          -- battery | firmware | other
    note       TEXT,
    fw         TEXT,                   -- the firmware the tag last reported, e.g. 1.1.0-34
    stats      TEXT,                   -- JSON: App.voltage_history()'s stats at archive time
    points     TEXT,                   -- JSON [[t, volts], ...], its own copy of the readings
    rssi_stats TEXT,                   -- JSON: App.rssi_history()'s stats at archive time
    rssi_points TEXT                   -- JSON [[t, dBm], ...], its own copy of the readings
);
CREATE INDEX IF NOT EXISTS power_runs_tag ON power_runs(hex_id, ended_at);

CREATE TABLE IF NOT EXISTS app_bindings ( -- InkServices: the app that owns a tag's screen.
    hex_id       TEXT PRIMARY KEY,     -- one app per tag. The app's own config and data
    app_id       TEXT NOT NULL,        -- live in its own database (inkservices/appstore.py)
    last_hash    TEXT,                 -- sha1 of the last queued planes: skip identical pushes
    last_push_at REAL
);

CREATE TABLE IF NOT EXISTS templates (  -- label layouts with variables (templates/service.py)
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    display    TEXT NOT NULL,          -- the one display preset it is drawn for
    layout     TEXT NOT NULL,          -- InkLayout; variables are read as data.<name>
    variables  TEXT NOT NULL,          -- JSON [{name, label, type, default, options}]
    layouts    TEXT NOT NULL DEFAULT '{}',   -- JSON {display: layout} for other panels
    pictures   TEXT NOT NULL DEFAULT '{}',   -- JSON {name.png: base64}, for <image>
    rev        INTEGER NOT NULL,       -- goes up when the layout or the variables change
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_templates ( -- the template that owns a tag's screen. A tag is
    hex_id      TEXT PRIMARY KEY,      -- in here or in app_bindings, never in both
    template_id TEXT NOT NULL,
    vals        TEXT NOT NULL,         -- JSON {name: {value, source, at}}
    rev         INTEGER NOT NULL       -- the template's rev its last queued picture was drawn from
);

CREATE TABLE IF NOT EXISTS links (      -- template fields and app settings that follow a value in
    hex_id      TEXT NOT NULL,         -- Home Assistant, on a topic or at an address. A link lives
    name        TEXT NOT NULL,         -- as long as the tag shows that template or runs that app
    template_id TEXT NOT NULL,         -- of an app: "app:<its id>"
    source      TEXT NOT NULL,         -- JSON {entity, attribute, title, round, unit, urgent}
    PRIMARY KEY (hex_id, name, template_id)
);

CREATE TABLE IF NOT EXISTS schedules (  -- which template or app a tag shows when (templates/schedule.py)
    hex_id      TEXT PRIMARY KEY,
    steps       TEXT NOT NULL,         -- JSON [{days: [0 = Monday], at: "07:00", show: id or "app:<id>"}]
    applied     TEXT                   -- the moment last acted on: what the owner does after it stays
);

CREATE TABLE IF NOT EXISTS tag_kept (   -- the values of the templates in a tag's schedule while another
    hex_id      TEXT NOT NULL,         -- one is shown. Also keeps their links
    template_id TEXT NOT NULL,
    vals        TEXT NOT NULL,
    PRIMARY KEY (hex_id, template_id)
);

CREATE TABLE IF NOT EXISTS house_keys ( -- the secret every tag's key follows from (tagkeys.py),
    secret      TEXT PRIMARY KEY,      -- the newest is in use. Never sent, never logged
    at          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_keys (   -- a locked tag's key. Forgetting a tag keeps it: without
    hex_id      TEXT PRIMARY KEY,      -- it nobody can change that tag any more
    key         TEXT NOT NULL,
    at          REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (       -- every queued command, for push timing in Diagnostics
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    hex_id         TEXT NOT NULL,
    kind           TEXT NOT NULL,      -- image | service | firmware | interval | nfc | ...
    label          TEXT,
    queued_at      REAL NOT NULL,
    first_start_at REAL,               -- the tag polled and the transfer began
    last_start_at  REAL,               -- the newest attempt (a retry starts again)
    ended_at       REAL,
    result         TEXT NOT NULL,      -- pending | running | done | failed | replaced | cancelled
    tries          INTEGER NOT NULL DEFAULT 0,
    error          TEXT,
    params         TEXT                -- JSON: what a restarted server needs to queue it again
);
CREATE INDEX IF NOT EXISTS jobs_tag_at ON jobs(hex_id, queued_at);
"""


class Store:
    """The server's memory across restarts."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA synchronous=NORMAL")
            self._migrate()
        self._trim_events()
        # Cached MAX(id) of events so idle polls skip SQLite completely.
        # Invalidated/updated on every insert or delete on `events`.
        self._latest_event_id = self._query_latest_event_id()
        # In-memory cache of raw JSON strings from `settings`, decoded on every read: a caller may
        # change what it gets.
        # This process is the only writer of the database.
        self._settings_raw: dict[str, str] = {}
        with self._lock:
            for row in self._db.execute("SELECT key, value FROM settings"):
                self._settings_raw[row["key"]] = row["value"]

    # ── schema ─────────────────────────────────────────────────────────────
    def _migrate(self) -> None:
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version >= SCHEMA_VERSION:
            return
        if version == 0:
            self._db.executescript(_SCHEMA)
        else:
            # columns that are already there are skipped: a half-migrated file must open
            have = {row[1] for row in self._db.execute("PRAGMA table_info(tags)")}
            added = []
            if version == 1:
                added += ["fw_version TEXT", "fw_build INTEGER", "avg_ua INTEGER",
                          "life_days INTEGER", "fw_at REAL"]
            if version <= 5:
                added.append("poll_s INTEGER")
            if version <= 7:
                added += ["nfc_url TEXT", "nfc_at REAL"]
            if version <= 9:
                added.append("rail_off INTEGER")
            if version <= 10:
                added.append("radio INTEGER")
                columns = {row[1] for row in self._db.execute("PRAGMA table_info(voltage)")}
                for column in ("sag INTEGER", "temp INTEGER", "esag INTEGER"):
                    if columns and column.split()[0] not in columns:
                        self._db.execute(f"ALTER TABLE voltage ADD COLUMN {column}")
            if version <= 11:
                added.append("board INTEGER")
            if version <= 12:
                added.append("hub_pane TEXT")
            if version <= 14:
                added.append("uid TEXT")
            if version <= 16:
                columns = {row[1] for row in self._db.execute("PRAGMA table_info(jobs)")}
                if columns and "params" not in columns:
                    self._db.execute("ALTER TABLE jobs ADD COLUMN params TEXT")
            if version <= 17:
                columns = {row[1] for row in self._db.execute("PRAGMA table_info(templates)")}
                for column in ("layouts", "pictures"):
                    if columns and column not in columns:
                        self._db.execute(f"ALTER TABLE templates ADD COLUMN {column} TEXT NOT NULL DEFAULT '{{}}'")
                keyed = [row[1] for row in self._db.execute("PRAGMA table_info(links)") if row[5]]
                if keyed and "template_id" not in keyed:         # one field name per template now, not per tag
                    self._db.execute("ALTER TABLE links RENAME TO links_17")
                    self._db.execute("CREATE TABLE links (hex_id TEXT NOT NULL, name TEXT NOT NULL, template_id "
                                     "TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (hex_id, name, template_id))")
                    self._db.execute("INSERT INTO links SELECT hex_id, name, template_id, source FROM links_17")
                    self._db.execute("DROP TABLE links_17")
            if version <= 18:
                columns = {row[1] for row in self._db.execute("PRAGMA table_info(power_runs)")}
                for column in ("rssi_stats TEXT", "rssi_points TEXT"):
                    if columns and column.split()[0] not in columns:
                        self._db.execute(f"ALTER TABLE power_runs ADD COLUMN {column}")
            for column in added:
                if column.split()[0] not in have:
                    self._db.execute(f"ALTER TABLE tags ADD COLUMN {column}")
            # Older databases can predate any of these columns whatever their
            # user_version says (a branch imported the newer schema first), so
            # check the actual table rather than trusting the version alone.
            columns = {row[1] for row in self._db.execute("PRAGMA table_info(voltage)")}
            for name, decl in (("fw", "TEXT"), ("sag", "INTEGER"),
                               ("temp", "INTEGER"), ("esag", "INTEGER")):
                if columns and name not in columns:
                    self._db.execute(f"ALTER TABLE voltage ADD COLUMN {name} {decl}")
            self._db.executescript(_SCHEMA)     # IF NOT EXISTS: adds voltage, power_runs, fw_reports
            self._db.execute("UPDATE tags SET uid=lower(hex(randomblob(6))) WHERE uid IS NULL")
            if version <= 6:
                self._backfill_fw()
        self._db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        self._db.commit()

    def _backfill_fw(self) -> None:
        """Rebuild the firmware history from the event log, once (schema 7).

        Until then only a tag's latest report was kept; the "firmware" events still hold the
        older ones (without the uptime). Every voltage reading then gets the version the tag
        had last reported when it was taken.
        """
        rows = self._db.execute(
            "SELECT at, hex_id, detail FROM events WHERE event='firmware' AND hex_id IS NOT NULL "
            "ORDER BY at").fetchall()
        for row in rows:
            match = re.match(r"(\d+\.\d+\.\d+-\d+), avg (\d+) uA", row["detail"] or "")
            if match:
                self._db.execute(
                    "INSERT INTO fw_reports(hex_id, at, version, avg_ua) VALUES(?,?,?,?)",
                    (row["hex_id"], row["at"], match.group(1), int(match.group(2))))
        # the report and the reading of one poll arrive together: allow a second
        self._db.execute(
            "UPDATE voltage SET fw=(SELECT r.version FROM fw_reports r WHERE r.hex_id=voltage.hex_id "
            "AND r.at<=voltage.at+1 ORDER BY r.at DESC LIMIT 1) WHERE fw IS NULL")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # ── settings ───────────────────────────────────────────────────────────
    def setting(self, key: str, default=None):
        with self._lock:
            raw = self._settings_raw.get(key)
        if raw is None:
            return default
        try:
            return json.loads(raw)
        except ValueError:
            return default

    def set_setting(self, key: str, value) -> None:
        raw = json.dumps(value)
        with self._lock:
            self._db.execute(
                "INSERT INTO settings(key, value, updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, raw, time.time()),
            )
            self._db.commit()
            self._settings_raw[key] = raw

    def settings(self) -> dict:
        with self._lock:
            items = list(self._settings_raw.items())
        out = {}
        for key, raw in items:
            try:
                out[key] = json.loads(raw)
            except ValueError:
                continue
        return out

    def forget_setting(self, key: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM settings WHERE key=?", (key,))
            self._db.commit()
            self._settings_raw.pop(key, None)

    # ── tags ───────────────────────────────────────────────────────────────
    def tags(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM tags ORDER BY hex_id").fetchall()
        return [dict(row) for row in rows]

    def _ensure_tag(self, hex_id: str, at: float) -> None:
        self._db.execute(
            "INSERT INTO tags(hex_id, created_at, uid) VALUES(?,?,lower(hex(randomblob(6)))) "
            "ON CONFLICT(hex_id) DO NOTHING",
            (hex_id, at),
        )

    def touch_tag(self, hex_id: str, status: str | None = None, at: float | None = None) -> int:
        """A tag announced itself: bump its counter and remember when. Returns the count."""
        when = time.time() if at is None else at
        with self._lock:
            self._ensure_tag(hex_id, when)
            if status is None:
                self._db.execute(
                    "UPDATE tags SET last_seen=?, seen_count=seen_count+1 WHERE hex_id=?",
                    (when, hex_id),
                )
            else:
                self._db.execute(
                    "UPDATE tags SET last_seen=?, seen_count=seen_count+1, last_status=? WHERE hex_id=?",
                    (when, status, hex_id),
                )
            self._db.commit()
            row = self._db.execute("SELECT seen_count FROM tags WHERE hex_id=?", (hex_id,)).fetchone()
        return int(row["seen_count"]) if row else 0

    def _running_fw(self, hex_id: str) -> str | None:
        """The firmware of its last report, such as 1.4.0-98. Under self._lock."""
        row = self._db.execute(
            "SELECT version FROM fw_reports WHERE hex_id=? ORDER BY at DESC LIMIT 1", (hex_id,)).fetchone()
        return row["version"] if row else None

    def record_poll(self, hex_id: str, *, hub_pane: str | None = None, radio: int | None = None,
                    rail_off: int | None = None, board: int | None = None, fw_info: dict | None = None,
                    voltage: tuple[int, float, dict] | None = None, rssi: int | None = None,
                    events: list[tuple[str, str | None, str | None]] = ()) -> int:
        """Everything one check-in said, in one transaction: all of it is kept or nothing.
        Returns how often the tag was seen. A new firmware adds an "installed" event."""
        when, events = time.time(), list(events)
        fields = {name: value for name, value in (("hub_pane", hub_pane), ("radio", radio),
                                                  ("rail_off", rail_off), ("board", board))
                  if value is not None}
        with self._lock:
            try:
                self._ensure_tag(hex_id, when)
                if fw_info is not None:
                    before, now = self._running_fw(hex_id), f"{fw_info['version']}-{fw_info['build']}"
                    self._db.execute(
                        "INSERT INTO fw_reports(hex_id, at, version, avg_ua, uptime_s) VALUES(?,?,?,?,?)",
                        (hex_id, fw_info["at"], now, fw_info["avg_ua"], fw_info.get("uptime_s")))
                    fields.update(fw_version=fw_info["version"], fw_build=fw_info["build"], avg_ua=fw_info["avg_ua"],
                                  life_days=fw_info["life_days"], fw_at=fw_info["at"])
                    if before != now:
                        events.append(("installed", hex_id, f"{before} -> {now}" if before else f"first report: {now}"))
                self._db.execute(
                    "UPDATE tags SET last_seen=?, seen_count=seen_count+1"
                    + "".join(f", {name}=?" for name in fields) + " WHERE hex_id=?",
                    (when, *fields.values(), hex_id))
                if voltage is not None:
                    raw, at, load = voltage
                    self._db.execute(
                        "INSERT INTO voltage(hex_id, at, raw, fw, sag, temp, esag) VALUES(?,?,?,?,?,?,?)",
                        (hex_id, at, int(raw), self._running_fw(hex_id),
                         load.get("sag"), load.get("temp"), load.get("esag")))
                if rssi is not None:
                    self._db.execute("INSERT INTO rssi(hex_id, at, dbm) VALUES(?,?,?)",
                                     (hex_id, when, int(rssi)))
                last = self._latest_event_id
                for name, about, detail in events:
                    last = int(self._db.execute("INSERT INTO events(at, hex_id, event, detail) VALUES(?,?,?,?)",
                                                (when, about, name, detail)).lastrowid)
                seen = self._db.execute("SELECT seen_count FROM tags WHERE hex_id=?", (hex_id,)).fetchone()
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
            self._latest_event_id = max(self._latest_event_id, last)
        return int(seen["seen_count"])

    def record_fw(self, hex_id: str, version: str, build: int, avg_ua: int,
                  life_days: int, at: float | None = None,
                  uptime_s: int | None = None) -> str | None:
        """Keep a firmware report: in the history, and as the tag's latest (newest wins).

        Returns the version the tag reported before this one ('1.1.0-47'), or None when
        this is its first report.
        """
        when = time.time() if at is None else at
        text = f"{version}-{build}"
        with self._lock:
            self._ensure_tag(hex_id, when)
            row = self._db.execute(
                "SELECT version FROM fw_reports WHERE hex_id=? ORDER BY at DESC LIMIT 1",
                (hex_id,)).fetchone()
            self._db.execute(
                "INSERT INTO fw_reports(hex_id, at, version, avg_ua, uptime_s) VALUES(?,?,?,?,?)",
                (hex_id, when, text, avg_ua, uptime_s))
            self._db.execute(
                "UPDATE tags SET fw_version=?, fw_build=?, avg_ua=?, life_days=?, fw_at=? "
                "WHERE hex_id=?", (version, build, avg_ua, life_days, when, hex_id))
            self._db.commit()
        return row["version"] if row else None

    def fw_reports(self, hex_id: str) -> list[list]:
        """[at, version, avg_ua, uptime_s] of every firmware report, oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT at, version, avg_ua, uptime_s FROM fw_reports WHERE hex_id=? ORDER BY at",
                (hex_id,)).fetchall()
        return [[row["at"], row["version"], row["avg_ua"], row["uptime_s"]] for row in rows]

    def fw_installs(self, hex_id: str) -> list[list]:
        """[at, version, previous] for each time the tag came back with other firmware.

        `at` is the first report of the new version: the first poll after the update or
        the flashing, within seconds of it.
        """
        out: list[list] = []
        previous = None
        for at, version, _avg, _up in self.fw_reports(hex_id):
            if version != previous:
                out.append([at, version, previous])
                previous = version
        return out

    def update_tag(self, hex_id: str, **fields) -> dict | None:
        """Set editable tag fields: alias, notes, grid_row, grid_col, battery, last_status, poll_s,
        nfc_url, nfc_at, rail_off, radio, board, hub_pane."""
        allowed = {"alias", "notes", "grid_row", "grid_col", "battery", "last_status", "poll_s",
                   "nfc_url", "nfc_at", "rail_off", "radio", "board", "hub_pane"}
        sets = {k: v for k, v in fields.items() if k in allowed}
        with self._lock:
            self._ensure_tag(hex_id, time.time())
            if sets:
                assignments = ", ".join(f"{k}=?" for k in sets)
                self._db.execute(
                    f"UPDATE tags SET {assignments} WHERE hex_id=?", (*sets.values(), hex_id)
                )
                self._db.commit()
            row = self._db.execute("SELECT * FROM tags WHERE hex_id=?", (hex_id,)).fetchone()
        return dict(row) if row else None

    def forget_hub(self, pane_key: str) -> None:
        """A hub was removed: no tag is routed to it any more."""
        with self._lock:
            self._db.execute("UPDATE tags SET hub_pane=NULL WHERE hub_pane=?", (pane_key,))
            self._db.commit()

    def rename_tag(self, old_hex: str, new_hex: str) -> bool:
        """Move a tag's row to another id (identity assignment).

        The tag keeps working through the change, but it polls with the new id
        afterwards, so everything the server knew about it - alias, notes, map
        position, counters, last pushed frame - has to move with it.
        """
        with self._lock:
            taken = self._db.execute(
                "SELECT 1 FROM tags WHERE hex_id=?", (new_hex,)
            ).fetchone()
            if taken:
                # the id already belongs to a tag: keep that row, drop the stale one
                self._db.execute("DELETE FROM tags WHERE hex_id=?", (old_hex,))
            else:
                self._db.execute(
                    "UPDATE tags SET hex_id=? WHERE hex_id=?", (new_hex, old_hex)
                )
            self._db.execute(
                "UPDATE voltage SET hex_id=? WHERE hex_id=?", (new_hex, old_hex)
            )
            self._db.execute(
                "UPDATE rssi SET hex_id=? WHERE hex_id=?", (new_hex, old_hex)
            )
            self._db.execute(
                "UPDATE power_runs SET hex_id=? WHERE hex_id=?", (new_hex, old_hex)
            )
            self._db.execute(
                "UPDATE fw_reports SET hex_id=? WHERE hex_id=?", (new_hex, old_hex)
            )
            self._db.execute("UPDATE jobs SET hex_id=? WHERE hex_id=? AND result='pending'",
                             (new_hex, old_hex))
            owned = self._db.execute(
                "SELECT 1 FROM app_bindings WHERE hex_id=:new UNION "
                "SELECT 1 FROM tag_templates WHERE hex_id=:new", {"new": new_hex}).fetchone()
            # the tag's app moves with it; where the new id already has one, that one
            # stays (as with the tag row above). The app's own data is moved by the
            # AppHost, in the app's database.
            self._db.execute(
                "UPDATE OR IGNORE app_bindings SET hex_id=? WHERE hex_id=?", (new_hex, old_hex)
            )
            self._db.execute("DELETE FROM app_bindings WHERE hex_id=?", (old_hex,))
            # the same for its template, unless the new id's screen already has an owner
            self._db.execute(
                "UPDATE OR IGNORE tag_templates SET hex_id=? WHERE hex_id=? "
                "AND NOT EXISTS (SELECT 1 FROM app_bindings WHERE hex_id=?)",
                (new_hex, old_hex, new_hex)
            )
            self._db.execute("DELETE FROM tag_templates WHERE hex_id=?", (old_hex,))
            # an app that moved onto an id with a template would give it two owners
            self._db.execute(
                "DELETE FROM app_bindings WHERE hex_id=? AND EXISTS "
                "(SELECT 1 FROM tag_templates WHERE hex_id=?)", (new_hex, new_hex)
            )
            for table in ("schedules", "tag_kept"):
                self._db.execute(f"UPDATE OR IGNORE {table} SET hex_id=? WHERE hex_id=?", (new_hex, old_hex))
                self._db.execute(f"DELETE FROM {table} WHERE hex_id=?", (old_hex,))
            if not owned:                       # else the new id keeps its own fields and links
                self._db.execute("UPDATE OR REPLACE links SET hex_id=? WHERE hex_id=?",
                                 (new_hex, old_hex))
            self._prune_links()
            self._db.commit()
            return not taken

    def forget_tags(self, hex_ids: list[str]) -> int:
        """Delete tag rows, and the events that only exist because of them.

        Removing a tag is a cleanup of the *server's* bookkeeping: nothing is sent
        to the tag, and a tag that keeps polling simply reappears as a new row.
        """
        removed = 0
        with self._lock:
            for hex_id in hex_ids:
                cursor = self._db.execute("DELETE FROM tags WHERE hex_id=?", (hex_id,))
                removed += cursor.rowcount or 0
                self._db.execute("DELETE FROM events WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM voltage WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM rssi WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM power_runs WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM fw_reports WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM app_bindings WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM tag_templates WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM schedules WHERE hex_id=?", (hex_id,))
                self._db.execute("DELETE FROM tag_kept WHERE hex_id=?", (hex_id,))
                self._db.execute("UPDATE jobs SET params=NULL WHERE hex_id=?", (hex_id,))   # not queued again
            self._prune_links()
            self._db.commit()
            self._latest_event_id = self._query_latest_event_id()
        return removed

    # ── templates: label layouts, and which tag shows which ───────────────
    def templates(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM templates ORDER BY name COLLATE NOCASE, id").fetchall()
        return [self._template_row(row) for row in rows]

    @staticmethod
    def _template_row(row) -> dict:
        return {**dict(row), **{k: json.loads(row[k]) for k in ("variables", "layouts", "pictures")}}

    def template(self, template_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM templates WHERE id=?", (template_id,)).fetchone()
        return self._template_row(row) if row else None

    def put_template(self, t: dict) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO templates(id, name, display, layout, variables, layouts, pictures, rev, created_at, "
                "updated_at) VALUES(:id, :name, :display, :layout, :variables, :layouts, :pictures, :rev, "
                ":created_at, :updated_at) ON CONFLICT(id) DO UPDATE SET name=excluded.name, "
                "display=excluded.display, layout=excluded.layout, variables=excluded.variables, "
                "layouts=excluded.layouts, pictures=excluded.pictures, "
                "rev=excluded.rev, updated_at=excluded.updated_at",
                {**t, "variables": json.dumps(t["variables"]), "layouts": json.dumps(t.get("layouts") or {}),
                 "pictures": json.dumps(t.get("pictures") or {})})
            self._db.commit()

    def delete_template(self, template_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM tag_templates WHERE template_id=?", (template_id,))
            self._db.execute("DELETE FROM templates WHERE id=?", (template_id,))
            self._db.execute("DELETE FROM tag_kept WHERE template_id=?", (template_id,))
            self._prune_links()
            self._db.commit()

    @staticmethod
    def _tag_template_row(row) -> dict:
        return {"hex_id": row["hex_id"], "template_id": row["template_id"],
                "values": json.loads(row["vals"]), "rev": row["rev"]}

    def tag_template(self, hex_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM tag_templates WHERE hex_id=?", (hex_id,)).fetchone()
        return self._tag_template_row(row) if row else None

    def tag_templates(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM tag_templates ORDER BY hex_id").fetchall()
        return [self._tag_template_row(row) for row in rows]

    def set_tag_template(self, hex_id: str, template_id: str, values: dict, rev: int) -> None:
        """Give a tag's screen to a template, replacing the app or template it had."""
        with self._lock:
            self._keep_values(hex_id)
            self._db.execute("DELETE FROM app_bindings WHERE hex_id=?", (hex_id,))
            self._db.execute(
                "INSERT OR REPLACE INTO tag_templates(hex_id, template_id, vals, rev) "
                "VALUES(?,?,?,?)", (hex_id, template_id, json.dumps(values), rev))
            self._prune_links()
            self._db.commit()

    def clear_tag_template(self, hex_id: str) -> None:
        with self._lock:
            self._keep_values(hex_id)
            self._db.execute("DELETE FROM tag_templates WHERE hex_id=?", (hex_id,))
            self._prune_links()
            self._db.commit()

    # ── schedules: another template or app by time ────────────────────────
    def _keep_values(self, hex_id: str) -> None:
        """Before a scheduled template leaves the tag: its values wait for the next time. Under the lock."""
        self._db.execute(
            "UPDATE tag_kept SET vals=(SELECT t.vals FROM tag_templates t WHERE t.hex_id=tag_kept.hex_id) "
            "WHERE hex_id=? AND template_id=(SELECT t.template_id FROM tag_templates t WHERE t.hex_id=?)",
            (hex_id, hex_id))

    def kept_values(self) -> dict[str, dict[str, dict]]:
        """{tag: {template: values}} of what is not shown now."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM tag_kept").fetchall()
        out: dict[str, dict] = {}
        for row in rows:
            out.setdefault(row["hex_id"], {})[row["template_id"]] = json.loads(row["vals"])
        return out

    def set_kept(self, hex_id: str, template_id: str, values: dict) -> None:
        with self._lock:
            self._db.execute("UPDATE tag_kept SET vals=? WHERE hex_id=? AND template_id=?",
                             (json.dumps(values), hex_id, template_id))
            self._db.commit()

    def schedules(self) -> dict[str, dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM schedules ORDER BY hex_id").fetchall()
        return {r["hex_id"]: {"steps": json.loads(r["steps"]), "applied": r["applied"]} for r in rows}

    def set_schedule(self, hex_id: str, steps: list[dict]) -> None:
        """No steps: no schedule. What it shows keeps its values and links from now on."""
        with self._lock:
            self._db.execute("DELETE FROM schedules WHERE hex_id=?", (hex_id,))
            if steps:
                self._db.execute("INSERT INTO schedules(hex_id, steps) VALUES(?,?)", (hex_id, json.dumps(steps)))
            shown = {s["show"] for s in steps}
            for row in self._db.execute("SELECT template_id FROM tag_kept WHERE hex_id=?", (hex_id,)).fetchall():
                if row["template_id"] not in shown:
                    self._db.execute("DELETE FROM tag_kept WHERE hex_id=? AND template_id=?", (hex_id, row["template_id"]))
            for show in shown:
                self._db.execute("INSERT OR IGNORE INTO tag_kept(hex_id, template_id, vals) VALUES(?,?,'{}')", (hex_id, show))
            self._prune_links()
            self._db.commit()

    def schedule_applied(self, hex_id: str, moment: str) -> None:
        with self._lock:
            self._db.execute("UPDATE schedules SET applied=? WHERE hex_id=?", (moment, hex_id))
            self._db.commit()

    # ── the tags' keys (tagkeys.py) ───────────────────────────────────────
    def house_keys(self) -> list[str]:
        with self._lock:
            return [r["secret"] for r in self._db.execute("SELECT secret FROM house_keys ORDER BY at DESC")]

    def put_house_key(self, secret: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO house_keys(secret, at) VALUES(?,?)", (secret, time.time()))
            self._db.commit()

    def tag_keys(self) -> dict[str, str]:
        with self._lock:
            return {r["hex_id"]: r["key"] for r in self._db.execute("SELECT hex_id, key FROM tag_keys")}

    def put_tag_key(self, hex_id: str, key: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO tag_keys(hex_id, key, at) VALUES(?,?,?)",
                             (hex_id, key, time.time()))
            self._db.commit()

    def drop_tag_key(self, hex_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM tag_keys WHERE hex_id=?", (hex_id,))
            self._db.commit()

    # ── links: fields and settings that follow a value elsewhere ──────────
    def _prune_links(self) -> None:
        """A link ends when its tag stops showing the template or running the app, unless that is in
        the tag's schedule. Called under the lock."""
        self._db.execute(
            "DELETE FROM links WHERE NOT EXISTS (SELECT 1 FROM tag_templates t WHERE "
            "t.hex_id=links.hex_id AND t.template_id=links.template_id) AND NOT EXISTS (SELECT 1 FROM "
            "app_bindings b WHERE b.hex_id=links.hex_id AND 'app:' || b.app_id=links.template_id) AND NOT EXISTS "
            "(SELECT 1 FROM tag_kept k WHERE k.hex_id=links.hex_id AND k.template_id=links.template_id)")

    def links(self) -> list[dict]:
        """`shown`: false while the tag's schedule shows something else."""
        with self._lock:
            rows = self._db.execute(
                "SELECT l.*, EXISTS (SELECT 1 FROM tag_templates t WHERE t.hex_id=l.hex_id AND t.template_id="
                "l.template_id) OR EXISTS (SELECT 1 FROM app_bindings b WHERE b.hex_id=l.hex_id AND "
                "'app:' || b.app_id=l.template_id) AS shown FROM links l ORDER BY l.hex_id, l.name").fetchall()
        return [{**dict(row), "source": json.loads(row["source"]), "shown": bool(row["shown"])} for row in rows]

    def put_link(self, hex_id: str, name: str, template_id: str, source: dict) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO links(hex_id, name, template_id, source) "
                             "VALUES(?,?,?,?)", (hex_id, name, template_id, json.dumps(source)))
            self._prune_links()
            self._db.commit()

    def drop_link(self, hex_id: str, name: str, template_id: str) -> bool:
        with self._lock:
            gone = self._db.execute("DELETE FROM links WHERE hex_id=? AND name=? AND template_id=?",
                                    (hex_id, name, template_id))
            self._db.commit()
        return bool(gone.rowcount)

    # ── InkServices: which app owns which tag's screen ────────────────────
    @staticmethod
    def _binding_row(row) -> dict:
        return {"hex_id": row["hex_id"], "app_id": row["app_id"],
                "last_hash": row["last_hash"], "last_push_at": row["last_push_at"]}

    def bind_app(self, hex_id: str, app_id: str) -> None:
        """Give a tag's screen to an app (replacing any app or template it had).

        last_hash is cleared: the new app's first screen must be pushed even if it
        happens to look like the old one's last.
        """
        with self._lock:
            self._keep_values(hex_id)
            self._db.execute("DELETE FROM tag_templates WHERE hex_id=?", (hex_id,))
            self._db.execute(
                "INSERT INTO app_bindings(hex_id, app_id, last_hash, last_push_at) "
                "VALUES(?,?,NULL,NULL) ON CONFLICT(hex_id) DO UPDATE SET "
                "app_id=excluded.app_id, last_hash=NULL, last_push_at=NULL",
                (hex_id, app_id),
            )
            self._prune_links()
            self._db.commit()

    def unbind_app(self, hex_id: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM app_bindings WHERE hex_id=?", (hex_id,))
            self._prune_links()
            self._db.commit()

    def app_binding(self, hex_id: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT * FROM app_bindings WHERE hex_id=?", (hex_id,)
            ).fetchone()
        return self._binding_row(row) if row else None

    def app_bindings(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM app_bindings ORDER BY hex_id").fetchall()
        return [self._binding_row(row) for row in rows]

    def set_app_pushed(self, hex_id: str, image_hash: str, at: float) -> None:
        """Remember what was last queued for the tag, so an identical screen is skipped."""
        with self._lock:
            self._db.execute(
                "UPDATE app_bindings SET last_hash=?, last_push_at=? WHERE hex_id=?",
                (image_hash, at, hex_id),
            )
            self._db.commit()

    # ── voltage history ────────────────────────────────────────────────────
    def add_voltage(self, hex_id: str, raw: int, at: float | None = None,
                    fw: str | None = None, sag: int | None = None, temp: int | None = None,
                    esag: int | None = None) -> None:
        """Keep one supply-voltage reading (raw = volts * 256) of a tag, with the firmware it
        runs ('1.1.0-49'; by default the version it last reported)."""
        when = time.time() if at is None else at
        with self._lock:
            if fw is None:
                fw = self._running_fw(hex_id)
            self._db.execute(
                "INSERT INTO voltage(hex_id, at, raw, fw, sag, temp, esag) VALUES(?,?,?,?,?,?,?)",
                (hex_id, when, int(raw), fw, sag, temp, esag)
            )
            self._db.commit()

    def voltage_between(self, hex_id: str, since: float, until: float) -> list[tuple[float, float]]:
        """(time, volts) of every reading in [since, until], oldest first."""
        return [(at, volts) for at, volts, _fw in self.voltage_fw_between(hex_id, since, until)]

    def voltage_fw_between(self, hex_id: str, since: float,
                           until: float) -> list[tuple[float, float, str | None]]:
        """(time, volts, firmware) of every reading in [since, until], oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT at, raw, fw FROM voltage WHERE hex_id=? AND at>=? AND at<=? ORDER BY at",
                (hex_id, since, until),
            ).fetchall()
        return [(row["at"], row["raw"] / 256.0, row["fw"]) for row in rows]

    def rssi_between(self, hex_id: str, since: float, until: float) -> list[tuple[float, int]]:
        """(time, dBm) of every signal reading in [since, until], oldest first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT at, dbm FROM rssi WHERE hex_id=? AND at>=? AND at<=? ORDER BY at",
                (hex_id, since, until),
            ).fetchall()
        return [(row["at"], row["dbm"]) for row in rows]

    # ── archived power measurements ────────────────────────────────────────
    def add_power_run(self, hex_id: str, started_at: float, ended_at: float, reason: str,
                      note: str | None, fw: str | None, stats: dict | None,
                      points: list, rssi_stats: dict | None = None,
                      rssi_points: list | None = None) -> int:
        with self._lock:
            cursor = self._db.execute(
                "INSERT INTO power_runs(hex_id, started_at, ended_at, reason, note, fw, stats, "
                "points, rssi_stats, rssi_points) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (hex_id, started_at, ended_at, reason, note, fw,
                 json.dumps(stats), json.dumps(points),
                 json.dumps(rssi_stats), json.dumps(rssi_points)))
            self._db.commit()
            return int(cursor.lastrowid)

    def last_power_run_end(self, hex_id: str) -> float:
        """Where the current measurement starts: the newest archive, else 0."""
        with self._lock:
            row = self._db.execute(
                "SELECT MAX(ended_at) AS t FROM power_runs WHERE hex_id=?", (hex_id,)).fetchone()
        return float(row["t"]) if row and row["t"] is not None else 0.0

    @staticmethod
    def _run_row(row, with_points: bool) -> dict:
        out = {key: row[key] for key in ("id", "hex_id", "started_at", "ended_at",
                                         "reason", "note", "fw")}
        try:
            out["stats"] = json.loads(row["stats"]) if row["stats"] else None
        except ValueError:
            out["stats"] = None
        try:
            out["rssi_stats"] = json.loads(row["rssi_stats"]) if row["rssi_stats"] else None
        except ValueError:
            out["rssi_stats"] = None
        if with_points:
            for field in ("points", "rssi_points"):
                try:
                    out[field] = json.loads(row[field]) if row[field] else []
                except ValueError:
                    out[field] = []
        return out

    def power_runs(self, hex_id: str) -> list[dict]:
        """A tag's archived measurements, newest first, without their readings."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM power_runs WHERE hex_id=? ORDER BY ended_at DESC",
                (hex_id,)).fetchall()
        return [self._run_row(row, False) for row in rows]

    def power_run(self, run_id: int) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM power_runs WHERE id=?", (run_id,)).fetchone()
        return self._run_row(row, True) if row else None

    def delete_power_run(self, run_id: int) -> bool:
        with self._lock:
            cursor = self._db.execute("DELETE FROM power_runs WHERE id=?", (run_id,))
            self._db.commit()
        return bool(cursor.rowcount)

    def record_push(self, hex_id: str, name: str, bitmap_key: str | None,
                    at: float | None = None) -> None:
        when = time.time() if at is None else at
        with self._lock:
            self._ensure_tag(hex_id, when)
            self._db.execute(
                "UPDATE tags SET push_name=?, push_key=?, push_at=? WHERE hex_id=?",
                (name, bitmap_key, when, hex_id),
            )
            self._db.commit()

    # ── queued commands, kept for Diagnostics ──────────────────────────────
    JOB_FIELDS = ("first_start_at", "last_start_at", "ended_at", "result", "tries", "error")

    def add_job(self, hex_id: str, kind: str, label: str, at: float | None = None,
                params: dict | None = None) -> int:
        when = time.time() if at is None else at
        with self._lock:
            cursor = self._db.execute(
                "INSERT INTO jobs(hex_id, kind, label, queued_at, result, params) VALUES(?,?,?,?,?,?)",
                (hex_id, kind, label, when, "pending", json.dumps(params or {})))
            self._db.commit()
            return int(cursor.lastrowid)

    def unfinished_jobs(self) -> list[dict]:
        """What was queued or running when the server stopped, oldest first. Jobs from before
        schema 17 have no params and stay history."""
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM jobs WHERE result IN ('pending', 'running') AND params IS NOT NULL "
                "ORDER BY id").fetchall()
        return [{**dict(row), "params": json.loads(row["params"])} for row in rows]

    def update_job(self, job_id: int, **fields) -> None:
        sets = {k: v for k, v in fields.items() if k in self.JOB_FIELDS}
        if not sets:
            return
        with self._lock:
            self._db.execute(
                f"UPDATE jobs SET {', '.join(f'{k}=?' for k in sets)} WHERE id=?",
                (*sets.values(), job_id))
            self._db.commit()

    def jobs_between(self, since: float, until: float, hex_id: str | None = None,
                     limit: int = 20000) -> list[dict]:
        """Queued commands in [since, until] (by when they were queued), oldest first."""
        sql = "SELECT * FROM jobs WHERE queued_at>=? AND queued_at<=?"
        args: list = [since, until]
        if hex_id:
            sql += " AND hex_id=?"
            args.append(hex_id)
        sql += " ORDER BY queued_at DESC LIMIT ?"
        args.append(limit)
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [dict(row) for row in reversed(rows)]

    def voltage_since(self, since: float, until: float) -> dict[str, list[tuple[float, float, str | None]]]:
        """Every tag's readings in [since, until] in one query: {hex: [(t, volts, fw)]}."""
        with self._lock:
            rows = self._db.execute(
                "SELECT hex_id, at, raw, fw FROM voltage WHERE at>=? AND at<=? ORDER BY hex_id, at",
                (since, until)).fetchall()
        out: dict[str, list] = {}
        for row in rows:
            out.setdefault(row["hex_id"], []).append((row["at"], row["raw"] / 256.0, row["fw"]))
        return out

    def first_reports(self) -> dict[str, float]:
        """When each firmware version was first reported by any tag."""
        with self._lock:
            rows = self._db.execute(
                "SELECT version, MIN(at) AS at FROM fw_reports GROUP BY version").fetchall()
        return {row["version"]: row["at"] for row in rows}

    # ── bitmaps ────────────────────────────────────────────────────────────
    def put_bitmap(self, render, name: str | None = None) -> None:
        """Store a preview.Render so its PNGs outlive the process."""
        with self._lock:
            self._db.execute(
                "INSERT INTO bitmaps(key, name, source, fit, dither, angle, width, height, midtone,"
                " bw, red, original_png, device_png, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(key) DO NOTHING",
                (
                    render.key, name, str(render.source), getattr(render, "fit", None),
                    getattr(render, "dither", None), render.angle,
                    render.size[0], render.size[1], render.midtone,
                    render.bw, render.red, render.original_png, render.device_png, time.time(),
                ),
            )
            self._db.execute(
                "DELETE FROM bitmaps WHERE key NOT IN "
                "(SELECT key FROM bitmaps ORDER BY created_at DESC LIMIT ?)",
                (MAX_BITMAPS,),
            )
            self._db.commit()

    def bitmap(self, key: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM bitmaps WHERE key=?", (key,)).fetchone()
        return dict(row) if row else None

    def bitmap_png(self, key: str, kind: str = "device") -> bytes | None:
        column = "original_png" if kind == "original" else "device_png"
        with self._lock:
            row = self._db.execute(
                f"SELECT {column} AS png FROM bitmaps WHERE key=?", (key,)
            ).fetchone()
        return bytes(row["png"]) if row and row["png"] is not None else None

    def recent_bitmaps(self, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT key, name, source, fit, dither, width, height, created_at"
                " FROM bitmaps ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    # ── events ─────────────────────────────────────────────────────────────
    def _query_latest_event_id(self) -> int:
        with self._lock:
            row = self._db.execute("SELECT MAX(id) AS id FROM events").fetchone()
        return int(row["id"] or 0)

    def add_event(self, event: str, hex_id: str | None = None, detail: str | None = None,
                  at: float | None = None) -> int:
        when = time.time() if at is None else at
        with self._lock:
            cursor = self._db.execute(
                "INSERT INTO events(at, hex_id, event, detail) VALUES(?,?,?,?)",
                (when, hex_id, event, detail),
            )
            self._db.commit()
            row_id = int(cursor.lastrowid)
            if row_id > self._latest_event_id:
                self._latest_event_id = row_id
            return row_id

    def events_since(self, since: int = 0, limit: int = 500) -> list[list]:
        """Newest-first window of events with id > since, returned oldest-first."""
        since_i = int(since)
        if since_i >= self._latest_event_id:
            return []
        with self._lock:
            rows = self._db.execute(
                "SELECT id, at, hex_id, event, detail FROM events WHERE id > ?"
                " ORDER BY id DESC LIMIT ?",
                (since_i, limit),
            ).fetchall()
        return [
            [row["id"], row["at"], row["hex_id"], row["event"], row["detail"]]
            for row in reversed(rows)
        ]

    def events_for(self, hex_id: str, limit: int = 2000) -> list[list]:
        """One tag's newest `limit` events, returned oldest-first (the Diagnostics log)."""
        with self._lock:
            rows = self._db.execute(
                "SELECT id, at, hex_id, event, detail FROM events WHERE hex_id = ?"
                " ORDER BY id DESC LIMIT ?",
                (hex_id, limit),
            ).fetchall()
        return [
            [row["id"], row["at"], row["hex_id"], row["event"], row["detail"]]
            for row in reversed(rows)
        ]

    def latest_event_id(self) -> int:
        return self._latest_event_id

    def _trim_events(self) -> None:
        with self._lock:
            self._db.execute(
                "DELETE FROM events WHERE id <= (SELECT MAX(id) - ? FROM events)", (MAX_EVENTS,)
            )
            self._db.commit()
            if hasattr(self, "_latest_event_id"):
                self._latest_event_id = self._query_latest_event_id()
