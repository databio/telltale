"""analyze: digest -> proposals via an LLM, with schema validation and one retry."""

import json
from collections.abc import Callable
from typing import Any

from ..records import LIMITS, PROPOSAL_KINDS, PROPOSAL_SEVERITY
from .config import PROMPT_DIR, ReviewConfig
from .llm import LLMError, call_llm, extract_json


class SchemaError(Exception):
    """The model's answer does not have the shape the analyze prompt asks for."""


def digest_index(digest: dict) -> tuple[set[str], dict[str, set[str]], dict[str, set[str]]]:
    """Index what the digest holds.

    Returns:
        The app names, the fingerprints per app and the feedback ids per app.
    """
    apps, fps, fbs = set(), {}, {}
    for a in digest.get("apps", []):
        apps.add(a["app"])
        fps[a["app"]] = {g["fingerprint"] for g in a.get("groups", []) if "fingerprint" in g}
        fbs[a["app"]] = {f["id"] for f in a.get("feedback", []) if "id" in f}
    return apps, fps, fbs


def validate_proposals(obj: Any, digest: dict) -> list[dict]:
    """Check the model's answer and return clean proposals.

    Evidence ids that are not in the digest are dropped; a proposal left with none is dropped.

    Args:
        obj: The parsed answer: {"proposals": [...]} or a bare list.
        digest: The digest the answer was made from.

    Returns:
        The proposals, with text cut to the API's limits.

    Raises:
        SchemaError: If the answer has a structural problem.
    """
    apps, fps, fbs = digest_index(digest)
    if isinstance(obj, list):
        obj = {"proposals": obj}
    if not isinstance(obj, dict) or not isinstance(obj.get("proposals"), list):
        raise SchemaError('top level must be {"proposals": [...]}')
    out = []
    for i, p in enumerate(obj["proposals"]):
        where = f"proposals[{i}]"
        if not isinstance(p, dict):
            raise SchemaError(f"{where} is not an object")
        for k in ("app", "title", "summary", "suggested_fix"):
            if not isinstance(p.get(k), str) or not p[k].strip():
                raise SchemaError(f"{where}.{k} must be a non-empty string")
        if p["app"] not in apps:
            raise SchemaError(f"{where}.app {p['app']!r} not in digest")
        if p.get("kind") not in PROPOSAL_KINDS:
            raise SchemaError(f"{where}.kind must be one of {sorted(PROPOSAL_KINDS)}")
        if p.get("severity") not in PROPOSAL_SEVERITY:
            raise SchemaError(f"{where}.severity must be one of {sorted(PROPOSAL_SEVERITY)}")
        if not isinstance(p.get("security_sensitive"), bool):
            raise SchemaError(f"{where}.security_sensitive must be a boolean")
        ev = p.get("evidence")
        if not isinstance(ev, dict):
            raise SchemaError(f"{where}.evidence must be an object")
        ev_fp = [
            x for x in ev.get("fingerprints", []) or [] if isinstance(x, str) and x in fps[p["app"]]
        ]
        ev_fb = [
            x for x in ev.get("feedback_ids", []) or [] if isinstance(x, str) and x in fbs[p["app"]]
        ]
        if not ev_fp and not ev_fb:
            continue  # nothing real behind it
        pi = p.get("public_issue")
        if pi is not None:
            if not (
                isinstance(pi, dict)
                and isinstance(pi.get("title"), str)
                and isinstance(pi.get("body"), str)
            ):
                raise SchemaError(f"{where}.public_issue must be null or {{title, body}} strings")
            pi = {"title": pi["title"].strip(), "body": pi["body"].strip()}
        summary, fix = p["summary"].strip(), p["suggested_fix"].strip()
        # No draft from the model: fall back to the internal text (the gate flags it for public repos).
        title, body = (
            (pi["title"], pi["body"])
            if pi
            else (p["title"].strip(), f"{summary}\n\nSuggested fix: {fix}")
        )
        out.append(
            {
                "app": p["app"],
                "title": p["title"].strip()[: LIMITS["title"]],
                "kind": p["kind"],
                "severity": p["severity"],
                "evidence": {"fingerprints": ev_fp, "feedback_ids": ev_fb},
                "summary": summary[: LIMITS["summary"]],
                "suggested_fix": fix[: LIMITS["suggested_fix"]],
                "security_sensitive": p["security_sensitive"],
                "issue_title": title[: LIMITS["issue_title"]],
                "issue_body": body[: LIMITS["issue_body"]],
                "issue_drafted": bool(pi),
            }
        )
    return out


def build_prompt(digest: dict) -> str:
    """Build the analyze prompt: the template followed by the digest as JSON."""
    template = (PROMPT_DIR / "analyze.md").read_text()
    return (
        f"{template}\n\n## Digest\n\n```json\n{json.dumps(digest, indent=1, sort_keys=True)}\n```\n"
    )


def analyze(
    digest: dict, cfg: ReviewConfig, llm: Callable[[str, ReviewConfig], str] = call_llm
) -> list[dict]:
    """Turn a digest into proposals with one LLM call, retried once on a bad answer.

    Args:
        digest: What `collect` wrote.
        cfg: Reviewer config.
        llm: Takes the prompt and the config, returns the model's text.

    Returns:
        The validated proposals. Empty, with no LLM call, when the digest has nothing to review.

    Raises:
        LLMError: If the answer fails validation twice.
    """
    if not any(a.get("groups") or a.get("feedback") for a in digest.get("apps", [])):
        return []  # nothing to review; no LLM call
    prompt = build_prompt(digest)
    error = ""
    for attempt in range(2):
        text = (
            prompt
            if not error
            else (
                prompt
                + f"\n\nYour previous answer was rejected: {error}\nReply again with ONLY the corrected JSON object."
            )
        )
        raw = llm(text, cfg)
        try:
            return validate_proposals(extract_json(raw), digest)
        except (ValueError, SchemaError) as e:
            error = str(e)
    raise LLMError(f"analysis failed schema validation twice: {error}")
