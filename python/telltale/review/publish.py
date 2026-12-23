"""publish: put each proposal into its app's review queue (POST /proposals with the admin key).

Default is a dry run: the bodies that would be posted are written under the run folder and
nothing is sent. `post=True` sends them. This module never touches GitHub; a person turns a
queue item into an issue by hand from the app's console.
"""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

from ..client import ApiError, Client
from ..records import Proposal
from .config import ReviewConfig, Source


class PublishError(Exception):
    """A run could not be published (or, in the CLI, could not get that far)."""


def dedupe_key(p: dict) -> str:
    """Hash the app and its evidence, so a re-run updates the same queue item."""
    ev = p.get("evidence", {})
    parts = [p["app"], *sorted(ev.get("fingerprints", [])), *sorted(ev.get("feedback_ids", []))]
    return hashlib.sha1("\n".join(parts).encode()).hexdigest()


def proposal_body(p: dict, run_id: str) -> dict:
    """Build the POST /proposals body. `analyze` already cut the text fields to their limits."""
    body = {
        k: p[k] for k in Proposal.POSTED if k in p
    }  # the fields the API takes; the rest stay local
    return {
        "app": p["app"],
        **body,
        "source": "reviewer",
        "dedupe_key": dedupe_key(p),
        "run_id": run_id,
        "public_safe": bool(p.get("public_safe", False)),
        "gate_reasons": [str(r)[:300] for r in p.get("gate_reasons", [])],
    }


def safe_name(s: str) -> str:
    """Make `s` safe to use in a file name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


def publish(
    proposals: list[dict],
    cfg: ReviewConfig,
    run_dir: Path,
    post: bool = False,
    client_for: Callable[[Source], Client] = Source.admin_client,
) -> dict:
    """Write each proposal's POST body under the run folder and, with `post`, send it.

    Args:
        proposals: The gated proposals.
        cfg: Reviewer config.
        run_dir: The run folder.
        post: Send the proposals. False is a dry run.
        client_for: Makes the admin API client for a source.

    Returns:
        {post, posted, errors, files}.
    """
    run_id = run_dir.name
    out = run_dir / "post"
    out.mkdir(parents=True, exist_ok=True)
    sources = {s.app: s for s in cfg.sources}
    res = {"post": post, "posted": [], "errors": [], "files": []}
    clients: dict[str, Client] = {}
    for i, p in enumerate(proposals, 1):
        body = proposal_body(p, run_id)
        f = out / f"{i:02d}-{safe_name(p['app'])}-{body['dedupe_key'][:8]}.json"
        f.write_text(json.dumps(body, indent=2))
        res["files"].append(str(f))
        if not post:
            continue
        try:
            src = sources.get(p["app"])
            if src is None:
                raise ApiError(f"{p['app']}: no source in config")
            if p["app"] not in clients:
                clients[p["app"]] = client_for(src)
            r = clients[p["app"]].proposals.create(body, app=p["app"])
            res["posted"].append(
                {"app": p["app"], "id": (r or {}).get("id"), "dedupe_key": body["dedupe_key"]}
            )
        except ApiError as e:
            res["errors"].append(f"{p['app']}: {p['title'][:60]}: {e}")
    return res
