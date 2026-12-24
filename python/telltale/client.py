"""Typed client for the telltale API v1. Every method returns decoded JSON (dict or list)."""

from collections.abc import Callable
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

JsonObject = dict[str, Any]
JsonList = list[dict[str, Any]]


class ApiError(Exception):
    """Any failure talking to the API. `status` is the HTTP status, or None if no answer came."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ForbiddenError(ApiError):
    """403: the key is valid but may only read."""


class NotFoundError(ApiError):
    """404: no such item. A missing or wrong key gets 404 too, as does a URL that is not a telltale API."""


class ValidationError(ApiError):
    """422 (or 400): the request was refused as invalid."""


_ERRORS: dict[int, type[ApiError]] = {
    403: ForbiddenError,
    404: NotFoundError,
    422: ValidationError,
    400: ValidationError,
}


def _clean(params: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in params.items() if v is not None}


class ResourceClient:
    """One resource of the API (`groups`, `feedback` or `proposals`): list, get, patch."""

    def __init__(self, call: Callable[..., Any], path: str) -> None:
        self._call, self._path = call, path

    def _item(self, id: str) -> str:
        return f"{self._path}/{quote(id, safe='')}"

    def list(self, **filters: Any) -> JsonList:
        """List the records.

        Args:
            **filters: app, since, status, limit, offset (and kind for groups and proposals).

        Returns:
            The matching records.
        """
        return self._call("GET", self._path, filters)

    def get(self, id: str, app: str | None = None) -> JsonObject:
        """Read one record.

        Args:
            id: The record's id (a group's fingerprint).
            app: App name, when the API serves several.

        Returns:
            The record.
        """
        return self._call("GET", self._item(id), {"app": app})

    def patch(self, id: str, app: str | None = None, **fields: Any) -> JsonObject:
        """Change one record. Needs the admin key.

        Args:
            id: The record's id (a group's fingerprint).
            app: App name, when the API serves several.
            **fields: status, external_ref, note (proposals also issue_title, issue_body).

        Returns:
            The changed record.
        """
        return self._call("PATCH", self._item(id), {"app": app}, _clean(fields))


class ProposalClient(ResourceClient):
    """The `proposals` resource: list, get, patch and create."""

    def create(self, proposal: JsonObject, app: str | None = None) -> JsonObject:
        """Create a proposal, or update the one with the same (app, dedupe_key). Needs the admin key.

        Args:
            proposal: The proposal fields.
            app: App name, when the API serves several.

        Returns:
            The stored proposal.
        """
        return self._call("POST", self._path, {"app": app}, proposal)


class Client:
    """Client for one telltale API.

    `key` is sent as a Bearer token, so with a key the URL must be https (or this computer:
    localhost, 127.0.0.1, ::1).
    """

    def __init__(
        self,
        base_url: str,
        key: str | None = None,
        timeout: float = 10,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Open the client. No request is made yet.

        Args:
            base_url: The API base URL.
            key: Read or admin key.
            timeout: Seconds to wait for each answer.
            transport: An httpx transport, for tests.

        Raises:
            ApiError: If a key would be sent over plain http to another computer.
        """
        u = urlsplit(base_url)
        if key and u.scheme != "https" and u.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ApiError(
                f"refusing to send a key to {base_url}: the URL must be https (or localhost)"
            )
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._http = httpx.Client(
            base_url=base_url.rstrip("/") + "/",
            headers=headers,
            timeout=timeout,
            transport=transport,
        )
        self.groups = ResourceClient(self._call, "groups")
        self.feedback = ResourceClient(self._call, "feedback")
        self.proposals = ProposalClient(self._call, "proposals")

    def close(self) -> None:
        """Close the HTTP connection."""
        self._http.close()

    def _call(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        try:
            r = self._http.request(method, path, params=_clean(params or {}), json=json)
        except httpx.HTTPError as e:
            raise ApiError(f"cannot reach the API: {e}") from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except Exception:
                detail = r.text
            if not isinstance(detail, str):
                detail = str(detail)
            raise _ERRORS.get(r.status_code, ApiError)(f"{r.status_code}: {detail}", r.status_code)
        try:
            return r.json()
        except ValueError as e:
            raise ApiError("the API did not return JSON", r.status_code) from e

    def meta(self) -> JsonObject:
        """Read the API's versions and the apps it serves."""
        return self._call("GET", "meta")

    def health(self, app: str | None = None) -> JsonObject:
        """Read the health of the capture store."""
        return self._call("GET", "health", {"app": app})

    def summary(self, app: str | None = None, since: str | None = None) -> JsonObject:
        """Read the counts for one app since an ISO time (default: 7 days ago)."""
        return self._call("GET", "summary", {"app": app, "since": since})

    def usage(self, app: str | None = None, **params: str | None) -> JsonObject:
        """Read requests over time (GET /usage): since, until, bucket, by, tz, background."""
        return self._call("GET", "usage", {"app": app, **params})

    def events(self, app: str | None = None, **params: Any) -> JsonList:
        """List stored events by time, newest first (GET /events): since, until, kind, limit, offset."""
        return self._call("GET", "events", {"app": app, **params})

    def queue(
        self,
        status: str = "open",
        app: str | None = None,
        since: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> JsonList:
        """List what needs a person: proposals, groups and feedback with this status."""
        return self._call(
            "GET",
            "queue",
            {"status": status, "app": app, "since": since, "limit": limit, "offset": offset},
        )


MAX_URL: int = 8000
TRIM_NOTE: str = "\n\n[Text trimmed to fit the link. See the telltale console for the full draft.]"


def github_issue_url(
    repo: str, title: str, body: str, proposal_id: str, max_len: int = MAX_URL
) -> str:
    """Build a prefilled new-issue URL. The body ends with a marker that names the proposal.

    Args:
        repo: The GitHub repo, as owner/name.
        title: Issue title.
        body: Issue text. It is cut, with a note, when the URL would be too long.
        proposal_id: Id of the proposal the issue comes from.
        max_len: Longest URL to return.

    Returns:
        The URL.
    """
    marker = f"\n\n<!-- telltale:id={proposal_id} -->"

    def build(b: str) -> str:
        q = urlencode({"title": title, "body": b + marker, "labels": "telltale"}, quote_via=quote)
        return f"https://github.com/{repo}/issues/new?{q}"

    url = build(body or "")
    if len(url) <= max_len:
        return url
    lo, hi = 0, len(body)  # longest prefix that fits with the note
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if len(build(body[:mid] + TRIM_NOTE)) <= max_len:
            lo = mid
        else:
            hi = mid - 1
    return build(body[:lo] + TRIM_NOTE)
