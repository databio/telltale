"""The `telltale` command: read and triage an app's telltale data, serve the API (`telltale serve`) and run
the reviewer (`telltale review`). Exit codes: 0 ok, 1 API error, 2 usage error."""

import argparse
import json
import os
import sys
import tomllib
import webbrowser
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from .client import ApiError, Client, github_issue_url
from .records import now_iso

Remotes = dict[str, dict[str, str]]
PAGE = 500  # the most records the API returns in one answer


class UsageError(Exception):
    """The command line cannot be carried out as given (exit code 2)."""


def config_dir() -> Path:
    """Return the folder of the command's settings: the saved remotes and the reviewer's config."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")) / "telltale"


def config_path() -> Path:
    """Return the path of the file that holds the saved remotes."""
    return config_dir() / "config.toml"


def load_remotes() -> Remotes:
    """Read the saved remotes: name -> {url, key_env}. Empty when there is no config file."""
    p = config_path()
    if not p.exists():
        return {}
    return tomllib.loads(p.read_text()).get("remotes", {})


def save_remotes(remotes: Remotes) -> None:
    """Write the remotes to the config file. Only the name of the key's env var is stored."""
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    lines = []
    for name in sorted(remotes):
        r = remotes[name]
        lines += [
            f"[remotes.{json.dumps(name)}]",
            f"url = {json.dumps(r['url'])}",
            f"key_env = {json.dumps(r['key_env'])}",
            "",
        ]
    p.write_text("\n".join(lines))


def make_client(args: argparse.Namespace) -> Client:
    """Build the client from --url or a saved remote.

    Args:
        args: The parsed command line.

    Returns:
        A client for the chosen API.

    Raises:
        UsageError: If no remote can be chosen or the key's env var is not set.
    """
    if args.url:
        url, key_env = args.url, args.key_env
    else:
        remotes = load_remotes()
        name = args.remote or os.environ.get("TELLTALE_REMOTE")
        if not name:
            if len(remotes) == 1:
                name = next(iter(remotes))
            else:
                raise UsageError(
                    "choose a remote with -r NAME (or --url); see `telltale remote list`"
                )
        if name not in remotes:
            raise UsageError(f"no remote named {name!r}; see `telltale remote list`")
        url = remotes[name]["url"]
        key_env = args.key_env or remotes[name].get("key_env")
    key = None
    if key_env:
        key = os.environ.get(key_env)
        if not key:
            raise UsageError(f"environment variable {key_env} is not set")
    return Client(url, key)


# ---- output ----
def table(rows: Iterable[dict[str, Any]], cols: list[str]) -> str:
    """Lay out the named columns of `rows` as aligned text with a header line."""
    cells = [
        [("" if r.get(c) is None else str(r.get(c))).replace("\n", " ") for c in cols] for r in rows
    ]
    widths = [max([len(c)] + [len(row[i]) for row in cells]) for i, c in enumerate(cols)]
    out = ["  ".join(c.upper().ljust(w) for c, w in zip(cols, widths)).rstrip()]
    out += ["  ".join(v.ljust(w) for v, w in zip(row, widths)).rstrip() for row in cells]
    return "\n".join(out)


def short(text: str | None, n: int = 60) -> str:
    """Put `text` on one line and cut it to `n` characters."""
    text = (text or "").replace("\n", " ")
    return text if len(text) <= n else text[: n - 1] + "..."


def fields(d: dict[str, Any], skip: Iterable[str] = ()) -> str:
    """Render a record as `key: value` lines, leaving out the keys in `skip`."""
    lines = []
    for k, v in d.items():
        if k in skip:
            continue
        if isinstance(v, (dict, list)):
            v = json.dumps(v, separators=(",", ":"))
        lines.append(f"{k}: {v}")
    return "\n".join(lines)


def show(args: argparse.Namespace, data: Any, render: Callable[[Any], str]) -> None:
    """Print `data` as raw JSON with --json, otherwise through `render`."""
    print(json.dumps(data, indent=2) if args.json else render(data))


def r_meta(d: dict[str, Any]) -> str:
    """Render the /meta answer: versions, then a table of apps."""
    head = (
        f"api_version: {d['api_version']}\nschema_version: {d['schema_version']}\n"
        f"telltale_version: {d.get('telltale_version')}\nconsole: {d.get('console')}\n\n"
    )
    return head + table(d.get("apps", []), ["app", "repo", "repo_private", "private_data", "env"])


def r_summary(d: dict[str, Any]) -> str:
    """Render the /summary answer: counts, then client types and top groups as tables."""
    out = [
        fields(d, skip=("top_groups", "by_client_type", "errors_by_kind", "feedback", "proposals"))
    ]
    for k in ("errors_by_kind", "feedback", "proposals"):
        if k in d:
            out.append(f"{k}: " + json.dumps(d[k]))
    ct = d.get("by_client_type") or {}
    if ct:
        out.append(
            "\n"
            + table(
                [{"client_type": k, **v} for k, v in ct.items()],
                ["client_type", "requests", "errors"],
            )
        )
    if d.get("top_groups"):
        out.append(
            "\n"
            + table(d["top_groups"], ["fingerprint", "kind", "code", "route", "status", "count"])
        )
    return "\n".join(out)


def r_proposal(d: dict[str, Any]) -> str:
    """Render one proposal with its evidence groups and feedback as tables."""
    out = fields(d, skip=("groups", "feedback"))
    if d.get("groups"):
        out += "\n\ngroups:\n" + table(
            d["groups"], ["fingerprint", "kind", "code", "route", "status", "count"]
        )
    if d.get("feedback"):
        out += "\n\nfeedback:\n" + table(
            d["feedback"], ["id", "category", "status", "text_scrubbed"]
        )
    return out


# ---- events: one by one, or added up ----
def client_label(e: dict[str, Any]) -> str:
    """Name an event's client as `type name/version`, without the parts that are not known."""
    c = e.get("client") or {}
    kind, name, version = c.get("type") or "unknown", c.get("name"), c.get("version")
    out = f"{kind} {name}" if name and name != kind else kind
    return f"{out}/{version}" if version else out


def address_label(e: dict[str, Any]) -> str:
    """Name an event's caller by its `actor` hash; `-` for an event made outside a request."""
    return e.get("actor") or "-"


def route_label(e: dict[str, Any]) -> str:
    """Name an event's route as `METHOD route`."""
    return " ".join(x for x in (e.get("method"), e.get("route")) if x) or "-"


LABELS: dict[str, Callable[[dict[str, Any]], str]] = {
    "client": client_label,
    "address": address_label,
    "route": route_label,
}


def totals(
    events: Iterable[dict[str, Any]], by: str, kind: str | None = None
) -> list[dict[str, Any]]:
    """Add events up by client, address or route.

    One request can be several events: slow and failed, or an MCP tool call inside a POST to the MCP path. So
    that no time counts twice, `seconds` and `longest` cover the slow requests only, or the events of `kind`
    when that is what `events` holds, and events on surface `mcp` that are not tool calls are left out, as
    /usage does.

    Args:
        events: Events as the API returns them.
        by: What to add up by, a key of LABELS.
        kind: The one kind `events` was filtered to, when it was.

    Returns:
        One row per key, most seconds first: the key, events, addresses, seconds, longest, first, last, and
        the busiest client and route (most seconds, then most events), leaving out what the key itself says.
    """
    groups: dict[str, list[tuple[dict[str, Any], int]]] = {}
    for e in events:
        if e.get("surface") == "mcp" and e.get("method") != "TOOL":
            continue
        ms = (e.get("duration_ms") or 0) if e["kind"] == (kind or "slow_request") else 0
        groups.setdefault(LABELS[by](e), []).append((e, ms))

    def busiest(group: list[tuple[dict[str, Any], int]], label: Callable[..., str]) -> str:
        spent: dict[str, tuple[int, int]] = {}
        for e, ms in group:
            t, n = spent.get(label(e), (0, 0))
            spent[label(e)] = (t + ms, n + 1)
        return max(spent, key=lambda k: spent[k])

    rows = []
    for key, group in groups.items():
        times, stamps = [ms for _, ms in group], [e["ts"] for e, _ in group]
        row = {
            by: key,
            "events": len(group),
            "addresses": len({address_label(e) for e, _ in group}),
            "seconds": round(sum(times) / 1000, 1),
            "longest": round(max(times) / 1000, 1),
            "first": min(stamps),
            "last": max(stamps),
            "busiest_client": busiest(group, client_label),
            "busiest_route": busiest(group, route_label),
        }
        row.pop("addresses" if by == "address" else f"busiest_{by}")
        rows.append(row)
    return sorted(rows, key=lambda r: (-r["seconds"], -r["events"], r[by]))


def gaps(health: dict[str, Any]) -> list[str]:
    """Say which events are missing, so a missing row does not look like a quiet client."""
    out = []
    if n := health.get("suppressed"):
        out.append(f"{n} events were not stored since the app's last restart (volume caps).")
    if n := health.get("dropped"):
        out.append(
            f"{n} records were lost since the app's last restart (the database did not take them)."
        )
    return out + ["The web server's log has every request."] if out else out


def cmd_events(args: argparse.Namespace, c: Client) -> None:
    """Run `telltale events`: list the events of a time window, or add them up with --by."""
    window = dict(app=args.app, since=args.since, until=args.until, kind=args.kind)
    notes = []
    if args.by:
        window["until"] = args.until or now_iso()  # the same window for every page
        # by id: a row written late pushes others onto the next page, and they would count twice
        events: dict[str, dict[str, Any]] = {}
        for offset in range(0, sys.maxsize, PAGE):
            page = c.events(limit=PAGE, offset=offset, **window)
            events |= {e["id"]: e for e in page}
            if len(page) < PAGE:
                break
        start = args.offset or 0
        rows = totals(events.values(), args.by, args.kind)
        data = rows[start : start + args.limit if args.limit else None]
        cols = list(data[0]) if data else [args.by, "events", "seconds"]
        shown = data
    else:
        limit = args.limit or 50
        data = c.events(limit=limit, offset=args.offset, **window)
        cols = "ts kind code status duration_ms route client address params".split()
        shown = [
            {
                **e,
                "route": route_label(e),
                "client": client_label(e),
                "address": address_label(e),
                "params": ",".join((e.get("detail") or {}).get("param_names") or []),
            }
            for e in data
        ]
        if len(data) == limit:
            notes.append(f"{limit} events are shown and there may be more: --limit, --offset.")
    show(args, data, lambda _: table(shown, cols))
    notes += gaps(c.health(app=args.app))
    if notes:  # with --json, not on stdout: that is one JSON document
        print("\n" + " ".join(notes), file=sys.stderr if args.json else sys.stdout)


def cmd_remote(args: argparse.Namespace) -> None:
    """Run `telltale remote add|list|remove`.

    Args:
        args: The parsed command line.

    Raises:
        UsageError: If `add` lacks an argument or `remove` names an unknown remote.
    """
    remotes = load_remotes()
    if args.action == "list":
        print(
            table(
                [{"name": n, **r} for n, r in sorted(remotes.items())], ["name", "url", "key_env"]
            )
        )
    elif args.action == "add":
        if not (args.name and args.url_arg and args.key_env_arg):
            raise UsageError("usage: telltale remote add NAME URL KEY_ENV")
        remotes[args.name] = {"url": args.url_arg, "key_env": args.key_env_arg}
        save_remotes(remotes)
        print(f"added {args.name}")
    else:
        if not args.name or args.name not in remotes:
            raise UsageError(f"no remote named {args.name!r}")
        del remotes[args.name]
        save_remotes(remotes)
        print(f"removed {args.name}")


def listing(args: argparse.Namespace, c: Client) -> None:
    """Run a read command and print its answer."""
    p = dict(app=args.app)
    since = dict(since=args.since, limit=args.limit, offset=args.offset)
    cmd = args.cmd
    if cmd == "meta":
        show(args, c.meta(), r_meta)
    elif cmd == "health":
        show(args, c.health(**p), fields)
    elif cmd == "summary":
        show(args, c.summary(since=args.since, **p), r_summary)
    elif cmd == "queue":
        show(
            args,
            c.queue(status=args.status, **p, **since),
            lambda d: table(d, ["type", "id", "app", "status", "severity", "count", "ts", "title"]),
        )
    elif cmd == "groups":
        show(
            args,
            c.groups.list(status=args.status, kind=args.kind, **p, **since),
            lambda d: table(
                d,
                [
                    "fingerprint",
                    "app",
                    "kind",
                    "code",
                    "route",
                    "status",
                    "window_count",
                    "error_rate",
                ],
            ),
        )
    elif cmd == "events":
        cmd_events(args, c)
    elif cmd == "group":
        show(args, c.groups.get(args.id, **p), fields)
    elif cmd == "feedback":
        show(
            args,
            c.feedback.list(status=args.status, **p, **since),
            lambda d: table(
                [{**f, "text_scrubbed": short(f.get("text_scrubbed"))} for f in d],
                ["id", "app", "ts", "category", "status", "page", "text_scrubbed"],
            ),
        )
    elif cmd == "proposals":
        show(
            args,
            c.proposals.list(status=args.status, kind=args.kind, **p, **since),
            lambda d: table(d, ["id", "app", "kind", "severity", "status", "seen_count", "title"]),
        )
    elif cmd == "proposal":
        show(args, c.proposals.get(args.id, **p), r_proposal)


def acting(args: argparse.Namespace, c: Client) -> None:
    """Run a command that changes a record's status (needs the admin key)."""
    p = dict(app=args.app)
    cmd = args.cmd
    if cmd == "resolve":
        r = c.groups.patch(args.id, status="resolved", **p)
    elif cmd == "ignore":
        r = c.groups.patch(args.id, status="ignored", **p)
    elif cmd == "accept":
        r = c.proposals.patch(args.id, status="accepted", **p)
    elif cmd == "link":
        r = c.proposals.patch(args.id, status="issued", external_ref=args.url_arg, **p)
    else:  # dismiss
        res = c.feedback if args.what == "feedback" else c.proposals
        r = res.patch(args.id, status="dismissed", **p)
    print(f"ok: {cmd} {args.id} -> status {r.get('status')}")


def issue(args: argparse.Namespace, c: Client) -> None:
    """Print the prefilled GitHub new-issue link for a proposal. Nothing is created.

    Args:
        args: The parsed command line.
        c: Client for the API that holds the proposal.

    Raises:
        UsageError: If no repo is known, or the repo is public and the draft is not marked safe.
    """
    prop = c.proposals.get(args.id, app=args.app)
    app_meta = next((a for a in c.meta().get("apps", []) if a["app"] == prop["app"]), {})
    repo = args.repo or app_meta.get("repo")
    if not repo:
        raise UsageError(f"no repo known for app {prop['app']!r}; pass --repo owner/name")
    if not app_meta.get("repo_private", True) and not prop.get("public_safe") and not args.yes:
        reasons = "\n".join(f"  - {r}" for r in prop.get("gate_reasons") or []) or "  (none given)"
        raise UsageError(
            "this repo is public and the draft is not marked safe:\n"
            + reasons
            + "\nread the draft, then repeat with --yes to get the link"
        )
    url = github_issue_url(
        repo, prop.get("issue_title") or prop["title"], prop.get("issue_body") or "", prop["id"]
    )
    print(url)
    if args.open:
        webbrowser.open(url)


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser for the `telltale` command."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "-r", "--remote", default=argparse.SUPPRESS, help="remote name from the config file"
    )
    common.add_argument(
        "--url", default=argparse.SUPPRESS, help="API base URL (instead of a remote)"
    )
    common.add_argument("--key-env", default=argparse.SUPPRESS, help="env var holding the key")
    common.add_argument(
        "--app", default=argparse.SUPPRESS, help="app name (when the API serves several)"
    )
    reads = argparse.ArgumentParser(add_help=False)
    reads.add_argument(
        "--json", action="store_true", default=argparse.SUPPRESS, help="print raw JSON"
    )
    window = argparse.ArgumentParser(add_help=False)
    window.add_argument("--since", default=argparse.SUPPRESS, help="ISO time (default: 7 days ago)")
    window.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    window.add_argument("--offset", type=int, default=argparse.SUPPRESS)

    ap = argparse.ArgumentParser(
        prog="telltale", parents=[common], description="Read and triage telltale data."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    # main() hands these two to their own parsers; listed here so --help shows them
    sub.add_parser("serve", help="serve the telltale API from a database (telltale serve --help)")
    sub.add_parser("review", help="run the reviewer (telltale review --help)")

    def add(name: str, *parents: argparse.ArgumentParser, **kw: Any) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common, *parents], **kw)

    rp = add("remote", help="manage saved remotes")
    rp.add_argument("action", choices=["add", "list", "remove"])
    rp.add_argument("name", nargs="?")
    rp.add_argument("url_arg", nargs="?", metavar="URL")
    rp.add_argument("key_env_arg", nargs="?", metavar="KEY_ENV")
    for n in ("meta", "health"):
        add(n, reads)
    add("summary", reads).add_argument("--since", default=argparse.SUPPRESS)
    q = add("queue", reads, window)
    q.add_argument("--status", default="open")
    g = add("groups", reads, window)
    g.add_argument("--status")
    g.add_argument("--kind")
    e = add("events", reads, window, help="list stored events by time, or add them up with --by")
    e.add_argument("--kind", help="one kind, such as slow_request or server_error")
    e.add_argument("--until", help="ISO time (default: now)")
    e.add_argument(
        "--by",
        choices=list(LABELS),
        help="one line per client, address or route, most seconds first",
    )
    f = add("feedback", reads, window)
    f.add_argument("--status")
    p = add("proposals", reads, window)
    p.add_argument("--status")
    p.add_argument("--kind")
    for n in ("group", "proposal"):
        add(n, reads).add_argument("id")
    for n in ("resolve", "ignore", "accept"):
        add(n).add_argument("id")
    d = add("dismiss")
    d.add_argument("what", choices=["feedback", "proposal"])
    d.add_argument("id")
    i = add("issue")
    i.add_argument("id")
    i.add_argument("--open", action="store_true", help="open the link in a browser")
    i.add_argument("--repo", help="owner/name (default: from the API)")
    i.add_argument("--yes", action="store_true", help="allow a public repo draft not marked safe")
    lk = add("link")
    lk.add_argument("id")
    lk.add_argument("url_arg", metavar="URL")
    return ap


READ: set[str] = {
    "meta",
    "health",
    "summary",
    "queue",
    "groups",
    "events",
    "group",
    "feedback",
    "proposals",
    "proposal",
}
DEFAULTS: dict[str, Any] = dict(
    remote=None,
    url=None,
    key_env=None,
    app=None,
    json=False,
    since=None,
    limit=None,
    offset=None,
    status=None,
    kind=None,
    until=None,
    by=None,
)


def main(argv: list[str] | None = None) -> int:
    """Run the `telltale` command.

    Args:
        argv: The arguments, without the program name (default: the process's).

    Returns:
        The exit code: 0 ok, 1 API error, 2 usage error.
    """
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["serve"]:
        try:
            from .api.app import main as serve
        except ModuleNotFoundError as e:
            print(f"telltale serve needs the server extra, telltale[server] ({e})", file=sys.stderr)
            return 2
        serve(argv[1:])
        return 0
    if argv[:1] == ["review"]:
        from .review.cli import main as review

        return review(argv[1:])
    args = build_parser().parse_args(argv)
    for k, v in DEFAULTS.items():
        if not hasattr(args, k):
            setattr(args, k, v)
    try:
        if args.cmd == "remote":
            cmd_remote(args)
            return 0
        c = make_client(args)
        try:
            if args.cmd in READ:
                listing(args, c)
            elif args.cmd == "issue":
                issue(args, c)
            else:
                acting(args, c)
        finally:
            c.close()
    except UsageError as e:
        print(f"telltale: {e}", file=sys.stderr)
        return 2
    except ApiError as e:
        print(f"telltale: {e}", file=sys.stderr)
        if e.status == 404:  # the API answers a caller without access as it answers no such path
            print(
                "telltale: a wrong or missing key, or a wrong URL, also gets 404", file=sys.stderr
            )
            if args.cmd == "events":
                print(
                    "telltale: `events` also needs the Python telltale 0.2.0 or newer in the app",
                    file=sys.stderr,
                )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
