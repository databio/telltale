"""Cursor state ("last run") and per-run output directories. Never inside the repo."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path


def utcnow() -> datetime:
    """Return the current time in UTC."""
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    """Format a time the way the API takes it in `since`."""
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def private_dir(path: Path) -> Path:
    """Make `path` a folder only this user can open (mode 0700): digests hold scrubbed feedback."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


class State:
    """The reviewer's state folder: one cursor per app and one output folder per run."""

    def __init__(self, state_dir: Path) -> None:
        self.dir = Path(state_dir)
        self.path = self.dir / "state.json"

    def load(self) -> dict:
        """Read state.json. A missing or broken file reads as no apps."""
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {"apps": {}}

    def save(self, data: dict) -> None:
        """Write state.json in one step, in a folder only this user can open."""
        private_dir(self.dir)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True))
        os.replace(tmp, self.path)

    def app(self, name: str) -> dict:
        """Return one app's entry: `last_run` and the `seen` counts. Empty before its first run."""
        return self.load().get("apps", {}).get(name, {})

    def advance(self, app: str, until: str, counts: dict[str, int]) -> None:
        """Move the cursor for `app` to `until` and remember each group's count."""
        data = self.load()
        entry = data.setdefault("apps", {}).setdefault(app, {})
        entry["last_run"] = until
        seen = entry.setdefault("seen", {})
        seen.update(counts)
        self.save(data)

    # -- run directories -------------------------------------------------
    def out_root(self) -> Path:
        """Return the folder that holds the run folders."""
        return self.dir / "out"

    def new_run(self) -> Path:
        """Create a run folder named by the current time, mark it latest and return it."""
        private_dir(self.dir)
        private_dir(self.out_root())
        base = utcnow().strftime("%Y%m%dT%H%M%SZ")
        run_id, n = base, 1
        while (self.out_root() / run_id).exists():
            n += 1
            run_id = f"{base}-{n}"
        d = self.out_root() / run_id
        d.mkdir(mode=0o700)
        (self.out_root() / "latest").write_text(run_id)
        return d

    def run_dir(self, run_id: str | None) -> Path:
        """Return the folder of a run.

        Args:
            run_id: The run's name. None or "latest" means the newest run.

        Raises:
            FileNotFoundError: If there is no such run.
        """
        if not run_id or run_id == "latest":
            try:
                run_id = (self.out_root() / "latest").read_text().strip()
            except OSError:
                raise FileNotFoundError("no runs yet; run `collect` first")
        d = self.out_root() / run_id
        if not d.is_dir():
            raise FileNotFoundError(f"no such run: {d}")
        return d
