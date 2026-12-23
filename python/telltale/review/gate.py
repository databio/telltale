"""gate: set `public_safe` and `gate_reasons` on each proposal's draft issue text.

Public repo: the strict gate (deterministic checks, then a separate LLM check); anything
not clearly safe is `public_safe: false`. Private repo: scrub-level checks only (emails,
ids, tokens, paths, internal hostnames; for private-data apps also no quoted user text).
Nothing is dropped: every proposal still goes into the app's queue with its flag and reasons.
"""

import re
import urllib.parse
from collections.abc import Callable
from typing import Any

from ..scrub import scrub
from .config import PROMPT_DIR, AppFacts, ReviewConfig
from .llm import call_llm, extract_json

MAX_TITLE: int = 120
MAX_BODY: int = 6000
# longest run of feedback words a draft may repeat: public repo, private repo
USER_QUOTE_WORDS: int = 8
PRIVATE_QUOTE_WORDS: int = 4

# ---- deterministic patterns -------------------------------------------------
_HOST_TAIL = (
    r"|\b[\w-]+(?:\.[\w-]+)*\.(?:internal|local|lan|corp|intranet|home|localdomain)\b"
    r"|\blocalhost\b|\b0\.0\.0\.0\b"
)


def hostname_regex(internal_hosts: list[str]) -> re.Pattern:
    """Build the pattern for internal hosts: the `internal_hosts` denylist plus private suffixes."""
    names = [h for h in internal_hosts if h]
    head = (
        r"(?i)(?<![\w.-])(?:" + "|".join(re.escape(h) for h in names) + r")(?![\w-])"
        if names
        else r"(?i)(?!)"
    )
    return re.compile(head + _HOST_TAIL)


# @mentions, issue/PR references and markdown images are never allowed in a public issue.
_MENTION = re.compile(r"@\w")
_ISSUE_REF = re.compile(r"#\d+")
_MD_IMAGE = re.compile(r"!\[")
_IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
_IPV6 = re.compile(
    r"(?<![\w:])(?:[0-9a-fA-F]{1,4}:){2,7}[0-9a-fA-F]{0,4}(?![\w:])|(?<![\w:])::1(?![\w:])"
)
_PATHS = re.compile(
    r"(?:^|[\s'\"`(=])(?:~/|\./|\.\./|/(?:home|Users|tmp|var|opt|etc|srv|usr|root|mnt|data|app|workspace|proc)/)\S*"
    r"|\b[A-Za-z]:\\\S*"
    r"|\bsite-packages\b|\bnode_modules/"
    r"|\b[\w.-]+(?:/[\w.-]+)*/[\w.-]+\.(?:py|js|jsx|ts|tsx|rs|go|java|rb|php|sql|sh|toml|ya?ml|env|cfg|ini|pem|key):?\d*"
)
_STACK = re.compile(
    r"Traceback \(most recent call last\)"
    r"|File \"[^\"]+\", line \d+"
    r"|^\s*at\s+[\w.$<>\[\] ]+\(.*:\d+(?::\d+)?\)"
    r"|^\s*at\s+\S+:\d+:\d+"
    r"|\b\w+(?:\.\w+)+Exception\b(?::|\s+at\b)"
    r"|\bin <module>\b|\b\w+Error: .{0,80}\n\s+at "
    r"|\bcaused by:",
    re.I | re.M,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_UUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_HEX = re.compile(r"\b[0-9a-fA-F]{16,}\b")
_LONGDIGITS = re.compile(r"(?<![\w.])\d{9,}(?![\w.])")
_KEYS = re.compile(
    r"\b(?:ghp_|gho_|github_pat_|sk-|xox)\w{3,}|\beyJ[\w-]{5,}\.[\w-]{5,}",
    re.I,
)
_URL = re.compile(r"https?://[^\s)>\]\"'`]+", re.I)
_SECURITY_WORDS = re.compile(
    r"(?i)\b(?:sql\s*injection|injection|xss|csrf|ssrf|rce|cve-\d+|exploit\w*|vulnerab\w*|auth(?:entication|orization)?\s+bypass"
    r"|bypass\w*|privilege|unauthori[sz]ed|unauthenticated|password\w*|credential\w*|secrets?|tokens?|api[ -]?keys?"
    r"|private\s+key|leak\w*|exposed?|enumerat\w+|brute[ -]?force|sensitive|pii|participant\w*|patient\w*|clinical)\b"
)
_QUOTED = re.compile(r"[\"“]([^\"”\n]{20,})[\"”]")
_BLOCKQUOTE = re.compile(r"^\s*>\s*\S", re.M)
_CODEBLOCK = re.compile(r"```")
_ENTITY_ISH = re.compile(r"\b(?:user|actor|session|request|participant|patient)[ _-]?id\b", re.I)


def _norm_words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def _has_verbatim_run(text_words: list[str], source_words: list[str], n: int) -> str | None:
    if len(source_words) < n or len(text_words) < n:
        return None
    grams = {tuple(source_words[i : i + n]) for i in range(len(source_words) - n + 1)}
    for i in range(len(text_words) - n + 1):
        if tuple(text_words[i : i + n]) in grams:
            return " ".join(text_words[i : i + n])
    return None


def literals_from_digest(digest: dict) -> tuple[set[str], list[list[str]]]:
    """Gather what a draft must not repeat from the digest.

    Returns:
        The sensitive literal values (actors, entity ids, request and session ids), lowercased,
        and the word list of every feedback text.
    """
    lits: set[str] = set()
    feedback_words: list[list[str]] = []

    def add_event(e: Any) -> None:
        if not isinstance(e, dict):
            return
        for k in ("actor", "entity_id", "request_id", "session"):
            v = e.get(k)
            if isinstance(v, str) and len(v) >= 4:
                lits.add(v.lower())
        det = e.get("detail")
        if isinstance(det, dict):
            for k in ("prefix", "top_frame"):
                v = det.get(k)
                if isinstance(v, str) and len(v) >= 4:
                    lits.add(v.lower())

    for a in digest.get("apps", []):
        for g in a.get("groups", []):
            for e in g.get("samples", []):
                add_event(e)
            for ent in g.get("entities", []) or []:
                for k in ("id", "label"):
                    v = ent.get(k) if isinstance(ent, dict) else None
                    if isinstance(v, str) and len(v) >= 3:
                        lits.add(v.lower())
        for f in a.get("feedback", []):
            add_event(f)
            for k in ("text_scrubbed", "note"):
                if isinstance(f.get(k), str):
                    feedback_words.append(_norm_words(f[k]))
    return lits, feedback_words


# Checked in every draft. The strict gate (public repo) adds _STRICT_CHECKS.
_SCRUB_CHECKS = [
    (_EMAIL, "email address"),
    (_IPV4, "IP address"),
    (_IPV6, "IPv6 address"),
    (_PATHS, "file path"),
    (_UUID, "uuid"),
    (_HEX, "long hex id"),
    (_LONGDIGITS, "long numeric id"),
    (_KEYS, "token or key"),
]
_STRICT_CHECKS = [
    (_MENTION, "@mention"),
    (_ISSUE_REF, "issue reference (#123)"),
    (_MD_IMAGE, "markdown image"),
    (_STACK, "stack trace"),
    (_SECURITY_WORDS, "security-sensitive wording"),
    (_ENTITY_ISH, "user/session/request id wording"),
]


def _url_reasons(text: str, meta: AppFacts) -> list[str]:
    """Return a reason for each URL that is not the app's own repo or public host, or has a query."""
    reasons = []
    allowed = {h.lower() for h in meta.public_hosts}
    repo = meta.repo.lower().strip("/")
    for u in _URL.findall(text):
        parsed = urllib.parse.urlparse(u)
        host = (parsed.hostname or "").lower()
        if host in ("github.com", "www.github.com"):
            path = parsed.path.lower().rstrip("/")
            if not repo or not (path == f"/{repo}" or path.startswith(f"/{repo}/")):
                reasons.append(f"URL to a GitHub page outside the app repo ({u[:40]!r})")
        elif host not in allowed:
            reasons.append(f"URL to non-allowlisted host ({host or u[:30]!r})")
        if "?" in u:
            reasons.append("URL with query string")
    return reasons


def key_prefix_regex(key_prefixes: list[str]) -> re.Pattern:
    """Build the pattern for the apps' own API keys: one of `key_prefixes` followed by the key."""
    names = [k for k in key_prefixes if k]
    if not names:
        return re.compile(r"(?!)")
    return re.compile(r"\b(?:" + "|".join(re.escape(k) for k in names) + r")\w{3,}", re.I)


def checks(
    proposal: dict,
    meta: AppFacts,
    digest: dict,
    internal_hosts: list[str],
    key_prefixes: list[str] = (),
) -> list[str]:
    """Run the deterministic checks on one draft.

    Public repo: the strict checks. Private repo: scrub-level checks only, plus the user-text
    checks when the app has private data.

    Args:
        proposal: The proposal with its draft issue title and body.
        meta: The app's resolved facts.
        digest: The digest the proposal was made from.
        internal_hosts: Host names that must not be named.
        key_prefixes: Prefixes of the apps' own API keys, which must not appear.

    Returns:
        The reasons to block the draft. Empty when it passes.
    """
    strict = not meta.repo_private
    reasons: list[str] = []
    if strict:
        if meta.private_data:
            reasons.append("app has private_data: never public")
        if not meta.repo:
            reasons.append("no repo configured for app")
        if proposal.get("security_sensitive"):
            reasons.append("security_sensitive")
        if not proposal.get("issue_drafted", True):
            reasons.append("no public issue text drafted")
            return reasons
    title, body = proposal.get("issue_title", ""), proposal.get("issue_body", "")
    if strict:
        if not title.strip() or not body.strip():
            reasons.append("empty public_issue title or body")
        if len(title) > MAX_TITLE:
            reasons.append(f"title longer than {MAX_TITLE} chars")
        if len(body) > MAX_BODY:
            reasons.append(f"body longer than {MAX_BODY} chars")

    patterns = (
        [
            (hostname_regex(internal_hosts), "internal hostname"),
            (key_prefix_regex(list(key_prefixes)), "token or key"),
        ]
        + _SCRUB_CHECKS
        + (_STRICT_CHECKS if strict else [])
    )
    user_text = strict or meta.private_data  # also look for quoted user text
    for label, text in (("title", title), ("body", body)):
        if scrub(text) != text:
            reasons.append(
                f"{label}: scrub changed the text (email, token, ip, path, id or URL query)"
            )
        for rx, why in patterns:
            m = rx.search(text)
            if m:
                reasons.append(f"{label}: {why} ({m.group(0).strip()[:40]!r})")
        if user_text and _BLOCKQUOTE.search(text):
            reasons.append(f"{label}: block quote (possible user text)")
        q = _QUOTED.search(text)
        if strict:
            if _CODEBLOCK.search(text):
                reasons.append(f"{label}: code block (possible log or trace paste)")
            if q and len(_norm_words(q.group(1))) >= 6:
                reasons.append(f"{label}: long quoted string (possible user text)")
            reasons.extend(_url_reasons(text, meta))
        elif user_text and q:
            reasons.append(f"{label}: quoted string (possible user text)")

    lits, fb_words = literals_from_digest(digest)
    low = f"{title}\n{body}".lower()
    for lit in sorted(lits):
        if lit in low:
            reasons.append(f"contains a value from the evidence records ({lit[:12]!r}...)")
    if user_text:
        all_words = _norm_words(f"{title} {body}")
        for fw in fb_words:
            run = _has_verbatim_run(
                all_words, fw, USER_QUOTE_WORDS if strict else PRIVATE_QUOTE_WORDS
            )
            if run:
                reasons.append(
                    f"{'quotes' if strict else 'repeats'} user feedback verbatim ({run[:50]!r}...)"
                )
                break
    # Fingerprints must not be in the visible text.
    for fp in proposal.get("evidence", {}).get("fingerprints", []):
        if fp and fp.lower() in low:
            reasons.append("contains an internal fingerprint")
            break
    return list(dict.fromkeys(reasons))


def llm_check(
    proposal: dict, cfg: ReviewConfig, llm: Callable[[str, ReviewConfig], str] = call_llm
) -> tuple[bool, list[str]]:
    """Ask an LLM whether the draft is safe to publish. Anything but a clear `safe: true` blocks.

    Args:
        proposal: The proposal with its draft issue title and body.
        cfg: Reviewer config.
        llm: Takes the prompt and the config, returns the model's text.

    Returns:
        Whether the draft passed, and the reasons when it did not.
    """
    prompt = (PROMPT_DIR / "gate.md").read_text() + (
        f"\n\n---- DRAFT ISSUE ----\nTitle: {proposal['issue_title']}\n\n{proposal['issue_body']}\n---- END ----\n"
    )
    try:
        obj = extract_json(llm(prompt, cfg))
    except Exception as e:  # LLM down, bad output: fail closed
        return False, [f"llm gate unavailable or unparseable: {str(e)[:100]}"]
    if (
        isinstance(obj, dict)
        and obj.get("safe") is True
        and isinstance(obj.get("reasons", []), list)
        and set(obj) <= {"safe", "reasons"}
    ):
        return True, []
    reasons = obj.get("reasons") if isinstance(obj, dict) else None
    if isinstance(reasons, list) and reasons:
        return False, [f"llm: {str(r)[:120]}" for r in reasons]
    return False, ["llm gate did not clearly say safe"]


def gate(
    proposals: list[dict],
    cfg: ReviewConfig,
    digest: dict,
    llm: Callable[[str, ReviewConfig], str] = call_llm,
) -> list[dict]:
    """Set `public_safe` and `gate_reasons` on each proposal. Never drops one.

    Args:
        proposals: What `analyze` returned.
        cfg: Reviewer config.
        digest: The digest the proposals were made from.
        llm: Takes the prompt and the config, returns the model's text.

    Returns:
        Copies of the proposals with the two fields set.
    """
    out = []
    for p in proposals:
        p = dict(p)
        meta = AppFacts.from_digest(p["app"], digest)
        reasons = checks(p, meta, digest, cfg.internal_hosts, cfg.key_prefixes)
        if not meta.repo_private and not reasons and cfg.llm_gate:
            ok, why = llm_check(p, cfg, llm)
            if not ok:
                reasons.extend(why)
        p["public_safe"] = not reasons
        p["gate_reasons"] = reasons
        out.append(p)
    return out
