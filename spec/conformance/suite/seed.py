"""Insert the fixture records straight into the database, using the reference table names.

Works for postgres (schema `telltale`), mysql and sqlite (tables prefixed `telltale_`).
Timestamps follow the reference DDL: ISO text with a trailing Z (postgres, sqlite) or DATETIME(3) (mysql).
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

HERE: Path = Path(__file__).resolve().parent
SPEC_DIR: Path = HERE.parent.parent
TABLES: list[str] = ["event", "rollup", "rollup_hour", "feedback", "grp", "proposal"]
KINDS_STATUS: dict[str, int | None] = {
    "server_error": 500,
    "request_error": 404,
    "dead_end": 200,
    "client_error": None,
    "slow_request": 200,
}


def _offset(s: str, now: datetime) -> datetime:
    """A time from an offset: -2h, -3d, -5m; -2d@03:30 is 03:30 UTC on the date two days ago."""
    m = re.fullmatch(r"-(\d+)([hdm])(?:@(\d\d):(\d\d))?", s)
    n, unit = int(m.group(1)), m.group(2)
    t = now - timedelta(**{"h": {"hours": n}, "d": {"days": n}, "m": {"minutes": n}}[unit])
    if m.group(3):
        t = t.replace(hour=int(m.group(3)), minute=int(m.group(4)), second=0)
    return t


class Db:
    """A connection that hides the three dialects' differences in names, placeholders and types."""

    def __init__(self, url: str, dialect: str) -> None:
        self.dialect = dialect
        if dialect == "sqlite":
            import sqlite3

            path = url.split("sqlite:///", 1)[1] if "sqlite:///" in url else url
            self.conn = sqlite3.connect(path)
            self.ph = "?"
        elif dialect == "postgres":
            import psycopg

            self.conn = psycopg.connect(
                url.replace("postgresql+psycopg://", "postgresql://"), autocommit=True
            )
            self.ph = "%s"
        elif dialect == "mysql":
            import pymysql

            u = urlparse(url)
            self.conn = pymysql.connect(
                host=u.hostname,
                port=u.port or 3306,
                user=unquote(u.username or ""),
                password=unquote(u.password or ""),
                database=u.path.lstrip("/"),
                autocommit=True,
                charset="utf8mb4",
            )
            self.ph = "%s"
        else:
            raise ValueError(f"unknown dialect {dialect}")

    def table(self, name: str) -> str:
        """Return the reference name of a telltale table in this dialect."""
        return f"telltale.{name}" if self.dialect == "postgres" else f"telltale_{name}"

    def col(self, c: str) -> str:
        """Return a column name, quoted where the dialect needs it."""
        return f"`{c}`" if self.dialect == "mysql" else c

    def run(self, sql: str, params: Any = ()) -> Any:
        """Run one statement and return its cursor."""
        cur = self.conn.cursor()
        cur.execute(sql, params)
        if self.dialect == "sqlite":
            self.conn.commit()
        return cur

    def script(self, text: str) -> None:
        """Run a file of SQL statements."""
        if self.dialect == "sqlite":
            self.conn.executescript(text)
        elif self.dialect == "mysql":
            cur = self.conn.cursor()
            for stmt in [
                s.strip() for s in re.sub(r"^--.*$", "", text, flags=re.M).split(";") if s.strip()
            ]:
                cur.execute(stmt)
        else:
            self.conn.cursor().execute(text)

    def ts(self, dt: datetime) -> str:
        """Format a time the way the reference DDL stores it."""
        if self.dialect == "mysql":
            return dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def bool(self, v: Any) -> bool | int:
        """Return a truth value as this dialect stores it."""
        return bool(v) if self.dialect == "postgres" else int(bool(v))

    def insert(self, name: str, row: dict[str, Any]) -> None:
        """Insert one row into a telltale table."""
        cols = list(row)
        sql = f"INSERT INTO {self.table(name)} ({', '.join(self.col(c) for c in cols)}) VALUES ({', '.join([self.ph] * len(cols))})"
        self.run(sql, [row[c] for c in cols])

    def close(self) -> None:
        """Close the connection."""
        self.conn.close()


def apply_ddl(db: Db) -> None:
    """Create the telltale tables from the reference DDL (safe to repeat)."""
    dialect_file = {"postgres": "postgres.sql", "mysql": "mysql.sql", "sqlite": "sqlite.sql"}[
        db.dialect
    ]
    db.script((SPEC_DIR / "sql" / dialect_file).read_text())


def seed(
    url: str,
    dialect: str,
    app: str,
    other_app: str | None = None,
    ddl: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete all telltale rows for `app` (and `other_app`), then insert the fixtures.

    Args:
        url: Database URL (postgresql://, mysql:// or sqlite:///path).
        dialect: postgres, mysql or sqlite.
        app: App slug the fixtures are stored under.
        other_app: A second app that gets the same records, with ids starting with `e`.
        ddl: Apply the reference DDL first.
        now: The time the fixtures' relative timestamps count back from (default: now).

    Returns:
        The fixture records, as in fixtures.json.
    """
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    fx = json.loads((HERE.parent / "fixtures.json").read_text())
    db = Db(url, dialect)
    try:
        if ddl:
            apply_ddl(db)
        apps = [a for a in (app, other_app) if a]
        for t in TABLES:
            for a in apps:
                db.run(f"DELETE FROM {db.table(t)} WHERE app = {db.ph}", [a])
        for a in apps:
            _insert_all(db, fx, a, now, primary=(a == app))
        return fx
    finally:
        db.close()


def _insert_all(db: Db, fx: dict[str, Any], app: str, now: datetime, primary: bool) -> None:
    """The other app gets the same records with ids and fingerprints starting with `e`."""
    for g in fx["groups"]:
        fp = g["fingerprint"] if primary else "e" + g["fingerprint"][1:]
        times = [_offset(t, now) for t in g["event_ts"]]
        ids = []
        for i, t in enumerate(times):
            eid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{app}/{fp}/{i}"))
            ids.append(eid)
            db.insert(
                "event",
                {
                    "id": eid,
                    "app": app,
                    "env": "prod",
                    "ts": db.ts(t),
                    "kind": g["kind"],
                    "code": g["code"],
                    "surface": list(g["surfaces"])[0],
                    "method": g["method"],
                    "route": g["route"],
                    "status": KINDS_STATUS[g["kind"]],
                    "duration_ms": 12,
                    "client_type": list(g["client_types"])[0],
                    "client_name": None,
                    "client_version": None,
                    "actor": "abc123abc123",
                    "authenticated": db.bool(False),
                    "message": None,
                    "detail": json.dumps({"exception_type": "KeyError"}),
                    "entity_type": None,
                    "entity_id": None,
                    "release": "1.0.0",
                    "request_id": None,
                    "session": None,
                    "fingerprint": fp,
                },
            )
        db.insert(
            "grp",
            {
                "fingerprint": fp,
                "app": app,
                "kind": g["kind"],
                "code": g["code"],
                "method": g["method"],
                "route": g["route"],
                "first_seen": db.ts(min(times)),
                "last_seen": db.ts(max(times)),
                "count": len(times),
                "client_types": json.dumps(g["client_types"]),
                "surfaces": json.dumps(g["surfaces"]),
                "samples": json.dumps(ids[:5]),
                "status": g["status"],
                "external_ref": None,
                "note": None,
            },
        )
    hours: dict[tuple, dict[str, Any]] = {}
    for r in fx["rollups"]:
        minute = _offset(r["minute"], now).replace(second=0)
        key = {k: r[k] for k in ("method", "route", "status_class", "surface", "client_type")}
        counts = {k: r[k] for k in ("count", "error_count", "total_ms", "max_ms")}
        db.insert("rollup", {"app": app, "minute": db.ts(minute), **key, **counts})
        # the hour table holds the same counts per hour, as a store's writes leave it (SPEC 2)
        hour = minute.replace(minute=0)
        zero = {"count": 0, "error_count": 0, "total_ms": 0, "max_ms": 0}
        h = hours.setdefault(
            (hour, *key.values()), {"app": app, "hour": db.ts(hour), **key, **zero}
        )
        for k in ("count", "error_count", "total_ms"):
            h[k] += r[k]
        h["max_ms"] = max(h["max_ms"], r["max_ms"])
    for h in hours.values():
        db.insert("rollup_hour", h)
    for f in fx["feedback"]:
        fid = f["id"] if primary else "e" + f["id"][1:]
        db.insert(
            "feedback",
            {
                "id": fid,
                "app": app,
                "env": "prod",
                "ts": db.ts(_offset(f["ts"], now)),
                "text_scrubbed": f["text_scrubbed"],
                "category": f["category"],
                "surface": "ui",
                "page": "/search",
                "client_type": "browser",
                "client_name": None,
                "client_version": None,
                "actor": "abc123abc123",
                "authenticated": db.bool(False),
                "contact": f["contact"],
                "last_error": None,
                "release": "1.0.0",
                "entity_type": None,
                "entity_id": None,
                "status": f["status"],
                "external_ref": None,
                "note": None,
                "sender_key": f.get("sender_key"),
            },
        )
    for p in fx["proposals"]:
        pid = p["id"] if primary else "e" + p["id"][1:]
        upd = _offset(p["updated"], now)
        db.insert(
            "proposal",
            {
                "id": pid,
                "app": app,
                "created": db.ts(upd),
                "updated": db.ts(upd),
                "source": "reviewer",
                "dedupe_key": p["dedupe_key"],
                "title": p["title"],
                "kind": p["kind"],
                "severity": p["severity"],
                "summary": "Seeded summary.",
                "suggested_fix": "Seeded fix.",
                "evidence": json.dumps(p["evidence"]),
                "issue_title": "Seeded issue title",
                "issue_body": "Seeded issue body.",
                "public_safe": db.bool(p["public_safe"]),
                "gate_reasons": json.dumps(p["gate_reasons"]),
                "status": p["status"],
                "external_ref": p.get("external_ref"),
                "note": None,
                "seen_count": p["seen_count"],
                "run_id": "seed-run",
            },
        )
