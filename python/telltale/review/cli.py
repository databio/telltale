"""`telltale review`: collect | analyze | gate | publish | run. Dry run unless --post."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from ..cli import config_dir
from ..client import ApiError
from . import collect as collect_mod
from .analyze import analyze
from .config import ConfigError, ReviewConfig, load_config
from .gate import gate
from .llm import LLMError
from .publish import PublishError, publish
from .state import State


def _jload(p: Path) -> Any:
    return json.loads(p.read_text())


def _jdump(p: Path, obj: Any) -> None:
    p.write_text(json.dumps(obj, indent=2))


def _advance_cursors(state: State, digest: dict) -> None:
    for a in digest.get("apps", []):
        counts = {g["fingerprint"]: g["window_count"] for g in a.get("groups", [])}
        state.advance(a["app"], a["until"], counts)


def step_collect(cfg: ReviewConfig, state: State, since: str | None = None) -> tuple[Path, dict]:
    """Start a new run folder and write its digest.json.

    Returns:
        The run folder and the digest.
    """
    run = state.new_run()
    digest = collect_mod.collect(cfg, state, since)
    _jdump(run / "digest.json", digest)
    return run, digest


def step_analyze(cfg: ReviewConfig, run: Path) -> list[dict]:
    """Read the run's digest.json, write analysis.json and return the proposals."""
    props = analyze(_jload(run / "digest.json"), cfg)
    _jdump(run / "analysis.json", props)
    return props


def step_gate(cfg: ReviewConfig, run: Path) -> list[dict]:
    """Gate the run's analysis.json, write proposals.json and return the tagged proposals."""
    digest = _jload(run / "digest.json")
    tagged = gate(_jload(run / "analysis.json"), cfg, digest)
    _jdump(run / "proposals.json", tagged)
    return tagged


def step_publish(cfg: ReviewConfig, state: State, run: Path, post: bool) -> tuple[list[dict], dict]:
    """Publish the run's proposals.json (a dry run unless `post`).

    The cursors move only after a real post with no errors.

    Returns:
        The proposals and the publish result.
    """
    proposals = _jload(run / "proposals.json")
    res = publish(proposals, cfg, run, post=post)
    if post and not res["errors"]:
        _advance_cursors(state, _jload(run / "digest.json"))
    _jdump(run / "publish_result.json", res)
    return proposals, res


def summary(proposals: list[dict], res: dict, run: Path, cfg: ReviewConfig) -> dict:
    """Build the one-line JSON summary of a finished run (`run --json`)."""
    return {
        "ok": not res["errors"],
        "posted": res["post"],
        "proposals": len(proposals),
        "public_safe": sum(1 for p in proposals if p["public_safe"]),
        "queued": len(res["posted"]),
        "errors": res["errors"],
        "run": str(run),
        "consoles": [s.console() for s in cfg.sources if any(p["app"] == s.app for p in proposals)],
    }


def main(argv: list[str] | None = None) -> int:
    """Run `telltale review`.

    Args:
        argv: The arguments, without the program name (default: the process's).

    Returns:
        The exit code: 0 ok, 1 some step reported errors, 2 the run failed.
    """
    ap = argparse.ArgumentParser(prog="telltale review", description=__doc__)
    ap.add_argument(
        "--config",
        default=None,
        help="path to reviewer.toml (default: reviewer.toml in ~/.config/telltale/)",
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("collect", help="pull the read API into out/<run>/digest.json")
    c.add_argument("--since", help="override the cursor (ISO time)")
    for name in ("analyze", "gate"):
        s = sub.add_parser(name)
        s.add_argument("--run-id", default="latest")
    for name in ("publish", "run"):
        s = sub.add_parser(name)
        s.add_argument(
            "--post",
            action="store_true",
            help="send proposals to each app's API (default: dry run, write what would be sent)",
        )
        if name == "publish":
            s.add_argument("--run-id", default="latest")
        else:
            s.add_argument("--since")
            s.add_argument(
                "--json", action="store_true", help="print a final one-line JSON summary of the run"
            )
    # --config may also come after the subcommand
    for s in sub.choices.values():
        s.add_argument("--config", dest="config_sub", default=None, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    cfg_path = a.config_sub or a.config
    if cfg_path is None and (config_dir() / "reviewer.toml").is_file():
        cfg_path = config_dir() / "reviewer.toml"
    try:
        cfg = load_config(cfg_path)
        state = State(cfg.state_dir)
        if a.cmd == "collect":
            run, d = step_collect(cfg, state, a.since)
            print(
                f"digest: {run / 'digest.json'} ({len(d['apps'])} app(s), "
                f"{sum(len(x['groups']) for x in d['apps'])} groups, "
                f"{sum(len(x['feedback']) for x in d['apps'])} feedback, {len(d['errors'])} error(s))"
            )
            for e in d["errors"]:
                print("  error:", e, file=sys.stderr)
            return 1 if collect_mod.all_failed(d) else 0
        if a.cmd == "analyze":
            run = state.run_dir(a.run_id)
            props = step_analyze(cfg, run)
            print(f"analysis: {run / 'analysis.json'} ({len(props)} proposal(s))")
            return 0
        if a.cmd == "gate":
            run = state.run_dir(a.run_id)
            tagged = step_gate(cfg, run)
            for p in tagged:
                print(
                    f"{'public_safe' if p['public_safe'] else 'not safe':11} {p['app']}: {p['title']}"
                )
                for r in p["gate_reasons"]:
                    print(f"             - {r}")
            return 0
        if a.cmd == "publish":
            run = state.run_dir(a.run_id)
            proposals, res = step_publish(cfg, state, run, a.post)
        else:  # run
            run, d = step_collect(cfg, state, a.since)
            if collect_mod.all_failed(d):
                raise PublishError("collect failed for every source: " + "; ".join(d["errors"]))
            step_analyze(cfg, run)
            step_gate(cfg, run)
            proposals, res = step_publish(cfg, state, run, a.post)
        print(
            f"{'posted' if res['post'] else 'dry-run'}: {len(proposals)} proposal(s), {len(res['posted'])} queued, output in {run}"
        )
        for e in res["errors"]:
            print("  error:", e, file=sys.stderr)
        if getattr(a, "json", False):
            print(json.dumps(summary(proposals, res, run, cfg)))
        return 1 if res["errors"] else 0
    except (ConfigError, PublishError, LLMError, ApiError, FileNotFoundError) as e:
        print(f"telltale review: {e}", file=sys.stderr)
        if getattr(a, "json", False):
            print(json.dumps({"ok": False, "error": str(e)}))
        return 2
