"""Ids of the fixture records (see ../fixtures.json), and a time helper. Records marked RESERVED are changed by write tests."""

from datetime import datetime, timedelta, timezone

G_SERVER = (
    "a000000000000001"  # server_error, new, 3 events, route /api/v1/things/{id} (3 of 100 requests)
)
G_404 = "a000000000000002"  # request_error, new
G_RESOLVED = "a000000000000003"  # dead_end, resolved
G_IGNORED = "a000000000000004"  # slow_request, ignored
G_OLD = "a000000000000005"  # last seen 30 days ago
G_PATCH = "a000000000000006"  # RESERVED for the group PATCH test
G_CASCADE = "a000000000000007"  # RESERVED for the issued-cascade test
F_NEW = "f0000000-0000-4000-8000-000000000001"
F_TRIAGED = "f0000000-0000-4000-8000-000000000002"
F_RESOLVED = "f0000000-0000-4000-8000-000000000003"
F_OLD = "f0000000-0000-4000-8000-000000000004"
F_PATCH = "f0000000-0000-4000-8000-000000000005"  # RESERVED
F_CASCADE = "f0000000-0000-4000-8000-000000000006"  # RESERVED
P_NEW = "b0000000-0000-4000-8000-000000000001"
P_ACCEPTED = "b0000000-0000-4000-8000-000000000002"  # its dedupe key is used by the upsert test
P_ISSUED = "b0000000-0000-4000-8000-000000000003"  # same
P_DISMISSED = "b0000000-0000-4000-8000-000000000004"  # same
P_DUPLICATE = "b0000000-0000-4000-8000-000000000005"
P_OLD = "b0000000-0000-4000-8000-000000000006"
CONTACTS = ["contact-one@example.com", "contact-five@example.com"]
SENDER_KEY = "5e4de55e4de55e4d"  # stored on F_NEW and F_PATCH; never returned


def iso(days_ago: float) -> str:
    """Return the UTC time `days_ago` days back, as the API takes it in `since`."""
    return (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
