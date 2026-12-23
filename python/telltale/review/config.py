"""Reviewer config (reviewer.toml) and the state directory."""

import os
import tomllib
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from ..client import ApiError, Client

DEFAULT_STATE_DIR: Path = Path("~/.local/state/telltale").expanduser()
PROMPT_DIR: Path = Path(__file__).resolve().parent / "prompts"


class ConfigError(Exception):
    """The config file is missing or has a bad entry."""


@dataclass
class Source:
    """One app's telltale API: `[[sources]]` in reviewer.toml."""

    app: str
    base_url: str  # the app's telltale API base, e.g. https://app.example.org/api/v1/_telltale
    read_key_env: str = ""  # env var holding the read key (reading)
    admin_key_env: str = ""  # env var holding the admin key (posting proposals)
    console_url: str = ""  # where a person reviews the queue; default {base_url}/admin/

    def read_key(self) -> str:
        """Return the read key from its env var, or "" when there is none."""
        return os.environ.get(self.read_key_env, "") if self.read_key_env else ""

    def admin_key(self) -> str:
        """Return the admin key from its env var, or "" when there is none."""
        return os.environ.get(self.admin_key_env, "") if self.admin_key_env else ""

    def read_client(self) -> Client:
        """Return a client that reads with the read key (or no key)."""
        return Client(self.base_url, self.read_key() or None)

    def admin_client(self) -> Client:
        """Return a client that can post proposals.

        Raises:
            ApiError: If the admin key is not set.
        """
        key = self.admin_key()
        if not key:
            raise ApiError(f"{self.app}: no admin key (set the env var named by admin_key_env)")
        return Client(self.base_url, key)

    def console(self) -> str:
        """Return the URL where a person reviews this app's queue."""
        return self.console_url or self.base_url.rstrip("/") + "/admin/"


@dataclass
class AppFacts:
    """What the reviewer knows about an app: `[apps.<name>]` in reviewer.toml, then the app's /meta.

    The flags use /meta's names. None means "not said"; the gate reads that the strictest way.
    """

    app: str
    repo: str = ""  # owner/name
    repo_private: bool | None = None  # None counts as a public repo (the strict gate)
    private_data: bool | None = None  # None counts as private data
    repo_map: str = ""  # short text: where things live, for the analyzer
    public_hosts: list[str] = field(default_factory=list)  # hosts allowed in public issues

    def resolved(self, api_meta: dict | None = None) -> "AppFacts":
        """Return a copy with every flag decided.

        This entry wins, then the app's entry in its /meta answer, then the strictest reading
        (public repo, private data).

        Args:
            api_meta: The app's /meta answer, when it could be read.
        """
        apps = (api_meta or {}).get("apps") or []
        entry = next(
            (a for a in apps if a.get("app") == self.app), apps[0] if len(apps) == 1 else {}
        )

        def flag(name: str, unknown: bool) -> bool:
            own = getattr(self, name)
            return bool(entry.get(name, unknown) if own is None else own)

        return replace(
            self,
            repo=self.repo or entry.get("repo") or "",
            repo_private=flag("repo_private", False),
            private_data=flag("private_data", True),
        )

    def facts(self) -> dict:
        """Return the fields as `collect` writes them into an app's digest entry."""
        d = asdict(self)
        del d["app"]
        return d

    @classmethod
    def from_digest(cls, app: str, digest: dict) -> "AppFacts":
        """Read back the facts `collect` wrote for this app.

        An app that is not in the digest gets the strictest reading.
        """
        a = next((a for a in digest.get("apps", []) if a.get("app") == app), {})
        return cls(
            app=app, **{f.name: a[f.name] for f in fields(cls) if f.name != "app" and f.name in a}
        ).resolved()


@dataclass
class ReviewConfig:
    """Everything in reviewer.toml, with defaults."""

    sources: list[Source] = field(default_factory=list)
    apps: dict[str, AppFacts] = field(default_factory=dict)
    model: str = "sonnet"
    claude_bin: str = "claude"
    api_model: str = "claude-sonnet-4-5"  # only for the SDK fallback
    state_dir: Path = DEFAULT_STATE_DIR
    lookback_days: int = 7
    top_groups: int = 30
    detail_groups: int = 10
    samples_per_group: int = 5
    max_feedback: int = 50
    llm_timeout: int = 300
    llm_gate: bool = True
    internal_hosts: list[str] = field(default_factory=list)  # never named in public issues
    key_prefixes: list[str] = field(
        default_factory=list
    )  # the apps' own API key prefixes, e.g. "myk_"

    def app(self, name: str) -> AppFacts:
        """Return what the config says about an app (nothing said = an empty entry)."""
        return self.apps.get(name) or AppFacts(app=name)


def _fields(cls: type, raw: dict, skip: tuple[str, ...] = ()) -> dict[str, Any]:
    """Return the entries of a TOML table that are fields of `cls`, each cast to the field's type."""
    out = {}
    for f in fields(cls):
        if f.name in skip or f.name not in raw:
            continue
        v = raw[f.name]
        if f.type in (str, int):
            v = f.type(v)
        elif f.type is Path:
            v = Path(v).expanduser()
        elif f.type == list[str]:
            v = [str(x) for x in v]
        out[f.name] = v
    return out


def load_config(path: str | os.PathLike | None) -> ReviewConfig:
    """Load reviewer.toml.

    Args:
        path: The config file. None gives the defaults.

    Returns:
        The config.

    Raises:
        ConfigError: If the file is missing or a source lacks `app` or `base_url`.
    """
    if path is None:
        return ReviewConfig()
    p = Path(path).expanduser()
    if not p.is_file():
        raise ConfigError(f"config file not found: {p}")
    raw = tomllib.loads(p.read_text())
    cfg = ReviewConfig(**_fields(ReviewConfig, raw, skip=("sources", "apps")))
    for s in raw.get("sources", []):
        if not s.get("app") or not s.get("base_url"):
            raise ConfigError(f"bad source entry: {s}")
        cfg.sources.append(Source(**_fields(Source, s)))
    for name, m in (raw.get("apps") or {}).items():
        cfg.apps[name] = AppFacts(app=name, **_fields(AppFacts, m, skip=("app",)))
    return cfg
