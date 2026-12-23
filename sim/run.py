#!/usr/bin/env python3
"""Run a telltale traffic scenario.

    python sim/run.py example --base http://127.0.0.1:8000 --rounds 5 [--seed 1] [--api-prefix /api/v1]
        [--read-base http://127.0.0.1:8000/api/v1/_telltale --read-key KEY]   # optional: print the summary after
    python sim/run.py --scenario path/to/myapp_scenario.py --base http://127.0.0.1:8000

The first form runs a built-in scenario (a file in sim/scenarios). The second runs a scenario file kept
anywhere, for example in an app's own repo.

Exit code 1 if any step's expectation failed or the server was unreachable.
"""

import argparse
import importlib.util
import json
import random
import sys
import time
from pathlib import Path
from types import ModuleType

HERE: Path = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lib  # noqa: E402


def load_scenario(scenario: str | Path) -> ModuleType:
    """Import a scenario file. Exits with a message when there is no such scenario.

    Args:
        scenario: The name of a built-in scenario (sim/scenarios/<name>.py), or the path of a scenario
            file kept elsewhere.
    """
    if isinstance(scenario, Path):
        path = scenario
        if not path.is_file():
            raise SystemExit(f"no scenario file at {path}")
    else:
        path = HERE / "scenarios" / f"{scenario}.py"
        if not path.is_file():
            avail = sorted(p.stem for p in (HERE / "scenarios").glob("*.py"))
            raise SystemExit(f"no scenario named {scenario!r} (have: {', '.join(avail)})")
    spec = importlib.util.spec_from_file_location(f"sim_scenario_{path.stem}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run(
    scenario: str | Path,
    base: str,
    rounds: int,
    seed: int = 0,
    api_prefix: str | None = None,
    delay: float = 0.0,
    verbose: bool = False,
    mcp_path: str | None = None,
) -> list[lib.Result]:
    """Run a scenario's rounds against an app. Stops early when the server cannot be reached.

    Args:
        scenario: The name of a built-in scenario, or the path of a scenario file.
        base: The app's base URL.
        rounds: How many rounds to run.
        seed: Seed for the scenario's random choices.
        api_prefix: Overrides the scenario's API prefix.
        delay: Seconds to wait between steps.
        verbose: Print every step, not only the failed ones.
        mcp_path: Overrides the scenario's MCP path.

    Returns:
        One result per step that ran.
    """
    mod = load_scenario(scenario)
    ctx = lib.Context(
        base=base,
        api_prefix=api_prefix if api_prefix is not None else getattr(mod, "API_PREFIX", ""),
        mcp_path=mcp_path or getattr(mod, "MCP_PATH", "/mcp"),
        rng=random.Random(seed),
    )
    actors = mod.actors(ctx)
    runner = lib.Runner(ctx, actors)
    results = []
    for n in range(rounds):
        ctx.round = n
        for step in mod.rounds(ctx):
            r = runner.run_step(step)
            results.append(r)
            if verbose or not r.ok:
                flag = "ok  " if r.ok else "FAIL"
                print(
                    f"{flag} r{n} {r.actor:14} {r.status!s:4} {r.desc} {r.error}", file=sys.stderr
                )
            if (
                r.status is None
                and len(results) >= 3
                and all(x.status is None for x in results[-3:])
            ):
                print("server unreachable; stopping", file=sys.stderr)
                return results
            if delay:
                time.sleep(delay)
    return results


def main(argv: list[str] | None = None) -> int:
    """Run the command.

    Args:
        argv: The arguments, without the program name (default: the process's).

    Returns:
        The exit code: 1 if an expectation failed or the server was unreachable, else 0.
    """
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("name", nargs="?", help="a built-in scenario, e.g. example")
    ap.add_argument("--scenario", type=Path, metavar="PATH", help="a scenario file kept elsewhere")
    ap.add_argument("--base", required=True, help="app base URL, e.g. http://127.0.0.1:8000")
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--api-prefix", default=None, help="override the scenario's API prefix")
    ap.add_argument("--mcp-path", default=None)
    ap.add_argument("--delay", type=float, default=0.0, help="seconds between steps")
    ap.add_argument("-v", "--verbose", action="store_true")
    ap.add_argument("--read-base", help="read API base; if set, print its /summary after the run")
    ap.add_argument("--read-key", default="")
    a = ap.parse_args(argv)
    if bool(a.name) == bool(a.scenario):
        ap.error("give a built-in scenario name or --scenario PATH (one of them)")
    results = run(
        a.scenario or a.name, a.base, a.rounds, a.seed, a.api_prefix, a.delay, a.verbose, a.mcp_path
    )
    s = lib.summarize(results)
    print(json.dumps(s, indent=2))
    if a.read_base:
        time.sleep(6)  # the core flushes its buffer every 5 s by default
        st, _, txt = lib.http(
            "GET",
            a.read_base.rstrip("/") + "/summary",
            {"Authorization": f"Bearer {a.read_key}", "Accept": "application/json"},
        )
        print(f"read API /summary -> {st}\n{txt[:1500]}")
    return 1 if s["failed_expectations"] or any(r.status is None for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
