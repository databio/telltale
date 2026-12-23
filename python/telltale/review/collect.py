"""collect: read each app's telltale API into one bounded digest JSON."""

import datetime as dt
from collections.abc import Callable
from typing import Any

from ..client import ApiError, Client
from ..scrub import scrub
from .config import AppFacts, ReviewConfig, Source
from .state import State, iso, utcnow

# Fields that must never reach an LLM, even if a server returns them by mistake. A
# maintainer's `reply` is meant for the sender and often greets them by name.
FORBIDDEN_FEEDBACK_KEYS = {"text", "contact", "sender_key", "reply"}
TEXT_FIELDS = ("message", "text_scrubbed", "note", "entity_id")
DICT_FIELDS = ("detail", "client")  # their string values are scrubbed and cut


def _scrub_obj(obj: Any) -> Any:
    """Defensively scrub free-text fields in an event / feedback record."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in TEXT_FIELDS and isinstance(v, str):
                out[k] = scrub(v)
            elif k in DICT_FIELDS and isinstance(v, dict):
                out[k] = {
                    dk: scrub(dv)[:200] if isinstance(dv, str) else dv for dk, dv in v.items()
                }
            else:
                out[k] = _scrub_obj(v)
        return out
    if isinstance(obj, list):
        return [_scrub_obj(x) for x in obj]
    return obj


def _compact_event(e: Any) -> dict:
    if not isinstance(e, dict):
        return {"id": e}
    keep = (
        "id",
        "ts",
        "kind",
        "code",
        "surface",
        "method",
        "route",
        "status",
        "duration_ms",
        "client",
        "authenticated",
        "message",
        "detail",
        "entity_type",
        "entity_id",
        "release",
    )
    return _scrub_obj({k: e[k] for k in keep if k in e})


def select_groups(groups: list[dict], seen: dict[str, int], limit: int) -> list[dict]:
    """Pick the groups worth a look, busiest first.

    A group is picked when its status is new, or it is proposed/issued and its count grew since
    the last run. Resolved and ignored groups are skipped (a resolved group that gets a new event
    flips to new on the server).

    Args:
        groups: The groups the API listed.
        seen: Each fingerprint's count at the last run.
        limit: The most groups to return.

    Returns:
        The picked groups.
    """
    picked = []
    for g in groups:
        status = g.get("status", "new")
        if status == "new":
            picked.append(g)
        elif status in ("proposed", "issued") and g["window_count"] > seen.get(
            g.get("fingerprint", ""), 0
        ):
            picked.append(g)
    picked.sort(key=lambda g: g["window_count"], reverse=True)
    return picked[:limit]


def collect(
    cfg: ReviewConfig,
    state: State,
    since_override: str | None = None,
    client_for: Callable[[Source], Client] = Source.read_client,
) -> dict:
    """Read every source's API into one bounded digest. Free text is scrubbed again on the way.

    Args:
        cfg: Reviewer config.
        state: Where each app's cursor is kept.
        since_override: ISO time to read from, instead of each app's cursor.
        client_for: Makes the API client for a source.

    Returns:
        The digest: one entry per app, plus the errors met while reading.
    """
    now = utcnow()
    until = iso(now)
    digest = {"generated_at": until, "apps": [], "errors": []}
    for src in cfg.sources:
        entry = state.app(src.app)
        since = (
            since_override
            or entry.get("last_run")
            or iso(now - dt.timedelta(days=cfg.lookback_days))
        )
        # the repo facts start at the strictest reading; they are filled in once the app's /meta is read
        app_d = {
            "app": src.app,
            "since": since,
            "until": until,
            "console_url": src.console(),
            **AppFacts(src.app).resolved().facts(),
            "summary": None,
            "groups": [],
            "feedback": [],
            "existing_proposals": [],
        }
        try:
            api = client_for(src)
            app_d.update(cfg.app(src.app).resolved(api.meta()).facts())
            app_d["summary"] = _scrub_obj(api.summary(app=src.app, since=since))
            raw_groups = api.groups.list(app=src.app, since=since, limit=500)
            groups = select_groups(raw_groups, entry.get("seen", {}), cfg.top_groups)
            for i, g in enumerate(groups):
                g = {**g, "samples": []}
                if i < cfg.detail_groups:
                    try:
                        det = api.groups.get(g["fingerprint"], app=src.app)
                        g["samples"] = [
                            _compact_event(e)
                            for e in det.get("samples", [])[: cfg.samples_per_group]
                        ]
                        if det.get("entities"):
                            g["entities"] = _scrub_obj(det["entities"])[: cfg.samples_per_group]
                    except ApiError as e:
                        digest["errors"].append(f"{src.app}: group {g.get('fingerprint')}: {e}")
                groups[i] = g
            app_d["groups"] = groups
            fb = api.feedback.list(app=src.app, since=since, status="new", limit=cfg.max_feedback)
            fb = [{k: v for k, v in f.items() if k not in FORBIDDEN_FEEDBACK_KEYS} for f in fb][
                : cfg.max_feedback
            ]
            app_d["feedback"] = _scrub_obj(fb)
            queue = api.queue(status="open", app=src.app, limit=100)
            app_d["existing_proposals"] = [
                {"title": q.get("title"), "status": q.get("status")}
                for q in queue
                if q.get("type") == "proposal"
            ]
        except ApiError as e:
            digest["errors"].append(f"{src.app}: {e}")
            app_d["groups"], app_d["feedback"] = [], []
        digest["apps"].append(app_d)
    return digest


def all_failed(digest: dict) -> bool:
    """True when no source could be read at all."""
    return bool(digest["errors"]) and not any(a["summary"] for a in digest["apps"])
