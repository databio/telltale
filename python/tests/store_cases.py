"""The store tests that run on every database: SQLite (test_store.py), Postgres and MySQL
(integration/test_store_servers.py)."""

import threading
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa
from helpers import EPOCH, make_event, make_feedback

from telltale import images
from telltale.backfill import backfill_hours, done_key
from telltale.buffer import Buffer
from telltale.records import Rollup, ago_iso, hour_of, minute_of, now_iso
from telltale.stores.schema import MIGRATIONS, MYSQL_META, SENDER_INDEX
from telltale.stores.sql import RowError, SqlStore

P = {
    "dedupe_key": "k1",
    "title": "Dead end",
    "kind": "bug",
    "severity": "high",
    "summary": "s",
    "evidence": {"fingerprints": ["f" * 16], "feedback_ids": ["fb1"]},
    "issue_body": "b",
    "public_safe": True,
}


def rollup(app, ts=None):
    return Rollup.of(
        app,
        ts=ts,
        method="GET",
        route="/r",
        status=200,
        surface="api",
        client_type="script",
        ms=5,
        error=False,
    ).to_row()


def old_database(st, version):
    """Build the database of an older schema version by hand; the connection is yielded to add rows."""
    with st.engine.begin() as c:
        if st.dialect == "postgresql":
            c.execute(sa.text(f'CREATE SCHEMA IF NOT EXISTS "{st._schema}"'))
        if st.mysql:
            c.execute(sa.text(MYSQL_META))
        else:
            st.t["meta"].create(c)
        for step in MIGRATIONS[:version]:
            step(c, st)
        f = st.t["feedback"]
        name = st.engine.dialect.identifier_preparer.format_table(f)
        if version < 4 and not st.mysql:
            # v1 makes today's feedback table on Postgres and SQLite: take version 4's columns off again
            next(i for i in f.indexes if i.name.endswith(SENDER_INDEX)).drop(c)
            for col in ("sender_key", "reply", "updated"):
                c.execute(sa.text(f"ALTER TABLE {name} DROP COLUMN {col}"))
        if version < 3:  # before version 3 the feedback table also held the raw text
            c.execute(
                sa.text(f"ALTER TABLE {name} ADD COLUMN text TEXT{' NOT NULL' if st.mysql else ''}")
            )
        c.execute(
            st.t["meta"].insert().values(key="version", value=version if st.mysql else str(version))
        )
    return name


def test_migrations_are_idempotent_and_v1_upgrades(db_url):
    st = SqlStore(db_url, "a")
    old_database(st, 1)
    st.write_events([make_event(1)])  # init() runs the later steps first
    assert st.meta()["schema_version"] == 5
    SqlStore(db_url, "a").init()
    assert st.proposals.list() == [] and len(st.groups.list(EPOCH)) == 1  # old data survives


def test_v2_feedback_loses_its_raw_text_column(db_url):
    st = SqlStore(db_url, "a")
    f = st.t["feedback"]
    name = old_database(st, 2)
    with st.engine.begin() as c:  # a row in the old shape
        c.execute(
            sa.text(
                f"INSERT INTO {name} (id, app, env, ts, text, text_scrubbed, surface, client_type, status)"
                " VALUES ('fb1', 'a', 't', :ts, 'mail me@x.org', 'mail [email]', 'api', 'unknown', 'new')"
            ).bindparams(sa.bindparam("ts", now_iso(), type_=f.c.ts.type))
        )
    st.init()
    assert st.meta()["schema_version"] == 5
    with st.engine.connect() as c:
        columns = {col["name"] for col in sa.inspect(c).get_columns(f.name, schema=f.schema)}
        stored = [tuple(r) for r in c.execute(sa.text(f"SELECT * FROM {name}"))]
    assert "text" not in columns and "text_scrubbed" in columns
    assert len(stored) == 1 and "mail me@x.org" not in stored[0]
    assert st.feedback.get("fb1")["text_scrubbed"] == "mail [email]"
    st.write_feedback([make_feedback(2)])  # new rows go in
    assert len(st.feedback.list(EPOCH)) == 2


def test_v3_feedback_gains_the_sender_key_reply_and_updated(db_url):
    """Version 4 adds three feedback columns and the sender index. Old notes keep working, with none of them set."""
    st = SqlStore(db_url, "a")
    f = st.t["feedback"]
    name = old_database(st, 3)
    with st.engine.begin() as c:  # a row in the v3 shape
        c.execute(
            sa.text(
                f"INSERT INTO {name} (id, app, env, ts, text_scrubbed, surface, client_type, status)"
                " VALUES ('fb1', 'a', 't', :ts, 'old note', 'api', 'unknown', 'new')"
            ).bindparams(sa.bindparam("ts", now_iso(), type_=f.c.ts.type))
        )
    st.init()
    SqlStore(db_url, "a").init()  # a second worker: nothing left to do
    assert st.meta()["schema_version"] == 5
    with st.engine.connect() as c:
        insp = sa.inspect(c)
        columns = {col["name"] for col in insp.get_columns(f.name, schema=f.schema)}
        indexes = [i["column_names"] for i in insp.get_indexes(f.name, schema=f.schema)]
    assert {"sender_key", "reply", "updated"} <= columns
    assert ["app", "sender_key", "ts"] in indexes
    old = st.feedback.get("fb1")
    assert (old["reply"], old["updated"]) == (None, None) and "sender_key" not in old
    assert st.feedback.by_sender("k" * 16) == []  # an old note has no sender key
    st.write_feedback([make_feedback(2, sender_key="k" * 16)])
    assert [n["id"] for n in st.feedback.by_sender("k" * 16)] == ["fb2"]


def test_records_round_trip(store):
    e = make_event(
        1,
        method="GET",
        route="/r/{id}",
        status=404,
        duration_ms=7,
        actor="abc",
        authenticated=True,
        message="m",
        detail={"prefix": "x", "param_names": ["a"]},
        entity_type="item",
        entity_id="i1",
        release="1.0",
        request_id="rq",
        session="s1",
        fingerprint="f" * 16,
    )
    store.write_events([e])
    store.write_feedback(
        [make_feedback(1, page="/p", last_error="f" * 16, entity_type="item", entity_id="i1")]
    )
    g = store.groups.get("f" * 16)
    assert g["count"] == 1 and g["client_types"] == {"script": 1} and g["surfaces"] == {"api": 1}
    s = g["samples"][0]
    assert (
        s["client"] == {"type": "script", "name": "curl", "version": None}
        and s["authenticated"] is True
    )
    assert s["detail"] == {"prefix": "x", "param_names": ["a"]} and s["ts"] == e["ts"]
    assert (s["route"], s["status"], s["duration_ms"], s["entity_id"], s["session"]) == (
        "/r/{id}",
        404,
        7,
        "i1",
        "s1",
    )
    assert store.events(e["ts"], e["ts"], "dead_end") == [s]
    assert store.events(EPOCH, EPOCH) == store.events(EPOCH, kind="slow_request") == []
    f = store.feedback.get("fb1")
    assert f["text_scrubbed"] == "hello there" and "text" not in f and "contact" not in f
    assert store.feedback.get("fb1", contact=True)["contact"] == "me@x.org"
    assert f["client"]["type"] == "unknown" and f["last_error"] == "f" * 16 and f["status"] == "new"
    p, created = store.proposals.upsert(P)
    assert (
        created
        and p["evidence"] == P["evidence"]
        and p["public_safe"] is True
        and p["gate_reasons"] == []
    )
    d = store.proposals.get(p["id"])
    assert [x["fingerprint"] for x in d["groups"]] == ["f" * 16] and [
        x["id"] for x in d["feedback"]
    ] == ["fb1"]


def test_rollup_writes_add_to_the_counts(store):
    row = rollup("a")
    store.write_rollups([row, {**row, "status_class": "5xx", "error_count": 1, "max_ms": 9}])
    store.write_rollups([{**row, "count": 2, "total_ms": 30, "max_ms": 20}])
    s = store.summary(EPOCH)
    assert s["requests"] == 4 and s["by_client_type"] == {"script": {"requests": 4, "errors": 1}}


def test_concurrent_writers_keep_group_counts(store):
    store.write_events([make_event(0, fingerprint="same")])

    def write(k):
        for j in range(10):
            store.write_events(
                [make_event(k * 100 + j, fingerprint="same", ts=f"2026-01-01T00:00:{j:02d}Z")]
            )

    ts = [threading.Thread(target=write, args=(k,)) for k in range(1, 5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert store.groups.get("same")["count"] == 41


def test_proposal_repeat_is_folded_and_issuing_cascades(store):
    store.write_events([make_event(1, fingerprint="f" * 16)])
    store.write_feedback([make_feedback(1)])
    p, created = store.proposals.upsert(P)
    assert created and (p["status"], p["seen_count"], p["source"], p["issue_title"]) == (
        "new",
        1,
        "human",
        "Dead end",
    )
    p2, created = store.proposals.upsert({**P, "title": "Renamed", "run_id": "r2"})
    assert (
        not created
        and p2["id"] == p["id"]
        and (p2["title"], p2["seen_count"], p2["run_id"]) == ("Renamed", 2, "r2")
    )
    store.proposals.update(p["id"], {"status": "issued"})  # no ref: no cascade
    assert store.groups.get("f" * 16)["status"] == "new"
    store.proposals.update(p["id"], {"status": "issued", "external_ref": "https://gh/1"})
    g, f = store.groups.get("f" * 16), store.feedback.get("fb1")
    assert (g["status"], g["external_ref"], f["status"], f["external_ref"]) == (
        "issued",
        "https://gh/1",
    ) * 2
    p3, _ = store.proposals.upsert({**P, "title": "Again", "run_id": "r3"})  # decided: only counted
    assert (p3["title"], p3["seen_count"], p3["run_id"], p3["status"]) == (
        "Renamed",
        3,
        "r3",
        "issued",
    )


def test_queue_keeps_old_open_items_and_groups_use_the_window(store):
    store.write_events(
        [
            make_event(1, fingerprint="n" * 16),
            make_event(2, fingerprint="o" * 16, ts=ago_iso(days=30)),
        ]
    )
    store.write_feedback([make_feedback(1)])
    store.proposals.upsert(P)
    q = store.queue()
    assert {(i["type"], i["id"]) for i in q} >= {
        ("group", "n" * 16),
        ("group", "o" * 16),
        ("feedback", "fb1"),
    }
    assert {i["type"] for i in q} == {"proposal", "group", "feedback"}
    assert [i["ts"] for i in q] == sorted((i["ts"] for i in q), reverse=True)
    assert [g["fingerprint"] for g in store.groups.list(ago_iso(days=7))] == ["n" * 16]
    store.feedback.update("fb1", {"status": "dismissed"})
    assert "feedback" not in {i["type"] for i in store.queue()}
    assert [i["type"] for i in store.queue(status="dismissed")] == ["feedback"]


def test_reads_and_writes_stay_inside_the_app(store):
    store.write_events([make_event(1, app="b", fingerprint="b" * 16)])
    store.write_feedback([make_feedback(1, app="b", sender_key="k" * 16)])
    assert store.groups.get("b" * 16) is None and store.feedback.get("fb1") is None
    assert store.feedback.by_sender("k" * 16) == []
    assert (
        store.groups.update("b" * 16, {"note": "x"}) is None
        and store.feedback.update("fb1", {"note": "x"}) is None
    )
    assert store.groups.get("b" * 16, app="b")["note"] is None


def test_feedback_reply_sets_updated_and_reaches_the_sender(store):
    """A maintainer's reply is stored and shown to the sender; any change stamps `updated`; the internal
    note, the contact and the sender key never reach the sender view, and no read returns the key."""
    store.write_feedback([make_feedback(1, sender_key="k" * 16), make_feedback(2)])
    assert store.feedback.get("fb1")["updated"] is None
    assert store.feedback.update("fb1", {})["updated"] is None  # nothing changed, nothing stamped
    f = store.feedback.update("fb1", {"reply": "Fixed, thanks!", "note": "internal only"})
    assert f["reply"] == "Fixed, thanks!" and f["updated"] and "sender_key" not in f
    with pytest.raises(ValueError):
        store.feedback.update("fb1", {"reply": "x" * 1001})
    (mine,) = store.feedback.by_sender("k" * 16)
    assert mine["reply"] == "Fixed, thanks!" and mine["updated"] == f["updated"]
    assert set(mine) == {
        "id",
        "ts",
        "category",
        "page",
        "text_scrubbed",
        "entity_type",
        "entity_id",
        "status",
        "reply",
        "updated",
    }
    reads = [*store.feedback.list(EPOCH), store.feedback.get("fb1", contact=True)]
    assert all("sender_key" not in r for r in reads)


def test_prune(store):
    old = ago_iso(days=200)
    store.write_events(
        [
            make_event(1, ts=old, fingerprint="o" * 16),
            make_event(2, ts=old, fingerprint="i" * 16),
            make_event(3, fingerprint="n" * 16),
            make_event(4, app="b", ts=old, fingerprint="b" * 16),
        ]
    )
    store.groups.update("i" * 16, {"status": "issued"})
    store.write_rollups([rollup("a", old), rollup("b", old)])
    store.write_feedback(
        [
            make_feedback(1, ts=old),  # nobody looked at it: kept all the same
            make_feedback(2),  # recent: kept
            make_feedback(3, app="b", ts=old),  # another app's: kept
            make_feedback(4, ts=old),  # triaged below: kept
            make_feedback(5, ts=old),  # still new, but a maintainer replied: kept
        ]
    )
    store.feedback.update("fb4", {"status": "triaged"})
    store.feedback.update("fb5", {"reply": "thanks, looking"})
    pictures = images.table(store)
    with store.conn() as c:
        c.execute(
            pictures.insert(),
            [
                {
                    "feedback_id": f,
                    "app": a,
                    "ts": old,
                    "mime": "image/png",
                    "size": 1,
                    "data": b"x",
                }
                for f, a in (("fb1", "a"), ("fb3", "b"), ("fb4", "a"))
            ],
        )
    store.prune(days=90)
    with store.conn() as c:
        minutes = c.execute(sa.select(store.t["rollup"].c.app)).scalars().all()
    assert minutes == ["b"], "this app's old minute rows are deleted"
    assert store.groups.get("o" * 16) is None, "an old group nobody touched is deleted"
    assert store.groups.get("i" * 16)["samples"] == [], (
        "an issued group is kept, its old events are not"
    )
    assert len(store.groups.get("n" * 16)["samples"]) == 1
    assert len(store.groups.get("b" * 16, app="b")["samples"]) == 1, (
        "another app's rows are not touched"
    )
    kept = sorted(f["id"] for f in store.feedback.list(EPOCH))
    assert kept == ["fb1", "fb2", "fb4", "fb5"], "feedback is never pruned, read or not"
    assert len(store.feedback.list(EPOCH, app="b")) == 1
    with store.conn() as c:
        left = sorted(c.execute(sa.select(pictures.c.feedback_id)).scalars())
    assert left == ["fb1", "fb3", "fb4"], "nor are its pictures"


def minute_row(app, minute, count, errors=0, ms=10, route="/r"):
    """A minute rollup row: `count` requests, `ms` milliseconds each (the last one `ms + count`, the max)."""
    return {
        **rollup(app, minute),
        "route": route,
        "count": count,
        "error_count": errors,
        "total_ms": ms * count,
        "max_ms": ms + count,
    }


def counts(store, table, app):
    """{(hour, route): (count, error_count, total_ms, max_ms)} of one app's rows; minute rows summed per hour."""
    t = store.t[table]
    with store.conn() as c:
        rows = c.execute(sa.select(t).where(t.c.app == app)).all()
    out = {}
    for r in rows:
        m = r._mapping
        k = (hour_of(m["hour"] if table == "rollup_hour" else m["minute"]), m["route"])
        n, e, ms, mx = out.get(k, (0, 0, 0, 0))
        out[k] = (n + m["count"], e + m["error_count"], ms + m["total_ms"], max(mx, m["max_ms"]))
    return out


def test_hour_rows_are_the_sums_of_their_minutes(store):
    """Every rollup write adds the same counts to its hour, for that app only (SPEC 2)."""
    base = datetime.fromisoformat(hour_of(ago_iso(hours=5)))

    def at(h, m):
        return (base + timedelta(hours=h, minutes=m)).strftime("%Y-%m-%dT%H:%M:%SZ")

    store.write_rollups([minute_row("a", at(0, 5), 3, errors=1), minute_row("a", at(0, 59), 2)])
    store.write_rollups([minute_row("a", at(0, 5), 4), minute_row("a", at(1, 0), 1, ms=900)])
    store.write_rollups([minute_row("a", at(2, 30), 5, route="/s"), minute_row("b", at(0, 5), 7)])
    hours = counts(store, "rollup_hour", "a")
    assert hours == counts(store, "rollup", "a")
    assert hours[(at(0, 0), "/r")] == (9, 1, 90, 14)
    assert counts(store, "rollup_hour", "b") == {(at(0, 0), "/r"): (7, 0, 70, 17)}


def test_backfill_copies_minute_history_once_and_redoes_a_copy_that_did_not_finish(store):
    """The upgrade helper (backfill.py): a database from before schema 5 has minute rows only."""
    store.init()
    with store.conn() as c:
        c.execute(
            store.t["rollup"].insert(),
            [
                minute_row("a", minute_of(ago_iso(hours=h)), n, errors=n // 3, ms=10 * n)
                for h, n in ((100, 3), (99.5, 4), (10, 2), (9.9, 5))
            ]
            + [minute_row("b", minute_of(ago_iso(hours=10)), 6)],
        )
    # init's copy found no minutes and was recorded; forget it, as on a database from before schema 5. A live write
    # then adds an hour row, as after a copy that failed: the next copy must still run.
    meta = store.t["meta"]
    with store.conn() as c:
        c.execute(meta.delete().where(meta.c.key == done_key("a")))
    store.write_rollups([minute_row("a", minute_of(ago_iso(hours=1)), 1)])
    assert len(counts(store, "rollup_hour", "a")) == 1
    backfill_hours(store, "a")
    assert counts(store, "rollup_hour", "a") == counts(store, "rollup", "a")
    assert counts(store, "rollup_hour", "b") == {}, "another app's minutes are not copied"
    backfill_hours(store, "a")
    assert counts(store, "rollup_hour", "a") == counts(store, "rollup", "a"), (
        "a second run changes nothing"
    )


def test_prune_keeps_hour_rows_unless_archive_days_is_set(store):
    store.write_rollups([minute_row("a", minute_of(ago_iso(days=d)), 1) for d in (500, 200, 1)])
    store.write_rollups([minute_row("b", minute_of(ago_iso(days=500)), 1)])
    store.prune(days=90)
    assert len(counts(store, "rollup", "a")) == 1
    assert len(counts(store, "rollup_hour", "a")) == 3, "archive_days 0 keeps every hour"
    assert store.summary(EPOCH)["requests"] == 3, "the totals reach past the minute retention"
    store.prune(days=90, archive_days=365)
    assert sorted(counts(store, "rollup_hour", "a")) == sorted(
        (hour_of(minute_of(ago_iso(days=d))), "/r") for d in (200, 1)
    )
    assert len(counts(store, "rollup_hour", "b")) == 1, "another app's hours are not touched"


def test_prune_without_a_picture_table(store):
    """The picture table is made on first use: the prune neither needs nor makes it."""
    store.write_feedback([make_feedback(1, ts=ago_iso(days=200))])
    store.prune(days=90)
    assert len(store.feedback.list(EPOCH)) == 1, "an old note is kept"
    name = ("" if store.dialect == "postgresql" else "telltale_") + "feedback_image"
    with store.conn() as c:
        assert not sa.inspect(c).has_table(name, schema=store.md.schema)


def test_a_row_the_database_rejects_does_not_block_other_rows(store):
    bad = {**make_event(2), "fingerprint": None}
    with pytest.raises(RowError):
        store.write_events([bad])
    buf = Buffer(store, flush_seconds=3600)
    for row in (make_event(1), bad, make_event(3)):
        buf.add_event(row)
    buf.flush()
    assert (buf.dropped, buf.pending) == (1, 0) and len(store.groups.list(EPOCH)) == 2
    buf.add_event(make_event(4))
    buf.flush()
    assert (buf.dropped, buf.pending) == (1, 0) and len(store.groups.list(EPOCH)) == 3
    buf.stop()
