"""Optional feedback images (telltale/images.py, SPEC 11)."""

import base64

import pytest
import sqlalchemy as sa
from helpers import ADMIN_KEY, AK, READ_KEY, RK

from telltale import images

API = "/api/v1/_telltale"
ME = {"x-admin": "yes"}  # an admin signed in to the app (the authorize hook below)
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 100_000  # over the usual 32 KB body cap once encoded


def data_url(blob, mime="image/png"):
    return f"data:{mime};base64," + base64.b64encode(blob).decode()


@pytest.fixture
def make(small_app):
    def make(**kw):
        return small_app(
            read_key=READ_KEY,
            admin_key=ADMIN_KEY,
            hooks={"authorize": lambda r: "admin" if r.headers.get("x-admin") else None},
            **kw,
        )

    return make


def test_off_by_default(make):
    tt, c = make()
    assert tt.cfg.images is False
    small = data_url(PNG[:1000])
    r = c.post("/api/v1/feedback", json={"text": "hi", "image": small})
    assert r.status_code == 201  # the field is ignored
    assert c.get(f"{API}/feedback/{r.json()['id']}/image", headers=ME).status_code == 404
    assert (
        c.post("/api/v1/feedback", json={"text": "hi", "image": data_url(PNG)}).status_code == 413
    )
    with tt.store.engine.connect() as conn:
        assert not sa.inspect(conn).has_table("telltale_feedback_image")


def test_round_trip_and_only_person_admins_see_it(make):
    tt, c = make(images=True)
    r = c.post("/api/v1/feedback", json={"text": "see the picture", "image": data_url(PNG)})
    assert r.status_code == 201
    fid = r.json()["id"]
    url = f"{API}/feedback/{fid}/image"
    got = c.get(url, headers=ME)
    assert got.status_code == 200 and got.content == PNG
    assert got.headers["content-type"] == "image/png"
    assert got.headers["x-content-type-options"] == "nosniff"
    assert c.head(url, headers=ME).status_code == 200
    # key holders (the reviewer, the CLI) learn only that a picture exists
    assert c.get(url, headers=AK).status_code == 403
    assert c.get(url, headers=RK).status_code == 403
    assert c.get(f"{API}/feedback/nope/image", headers=ME).status_code == 404
    assert c.get(f"{API}/feedback/nope/image", headers=AK).status_code == 404
    # bare base64 works too, and the lists never carry the picture
    jpeg = b"\xff\xd8\xff\xe0" + b"\0" * 10
    r2 = c.post("/api/v1/feedback", json={"text": "b", "image": base64.b64encode(jpeg).decode()})
    got2 = c.get(f"{API}/feedback/{r2.json()['id']}/image", headers=ME)
    assert got2.content == jpeg and got2.headers["content-type"] == "image/jpeg"
    tt.flush()
    assert all("image" not in f for f in c.get(f"{API}/feedback", headers=AK).json())


@pytest.mark.parametrize(
    "image,status",
    [
        (data_url(b"GIF89a" + b"\0" * 10, "image/gif"), 422),
        (data_url(b"<script>alert(1)</script>"), 422),  # says PNG, is not
        ("data:image/png;base64,not base64!", 422),
        (12345, 422),
        (data_url(b"\x89PNG\r\n\x1a\n" + b"\0" * images.MAX_BYTES), 413),
    ],
)
def test_bad_pictures_are_refused_and_nothing_is_kept(make, image, status):
    tt, c = make(images=True)
    assert c.post("/api/v1/feedback", json={"text": "x", "image": image}).status_code == status
    tt.flush()
    assert c.get(f"{API}/feedback", headers=AK).json() == []


def test_sniff():
    assert images.sniff(b"RIFF\0\0\0\0WEBPVP8 ") == "image/webp"
    assert images.sniff(b"RIFF\0\0\0\0WAVEfmt ") is None


def test_oldest_pictures_go_past_the_cap(make):
    tt, c = make(images=True, images_max_mb=1)
    pic = b"\x89PNG\r\n\x1a\n" + b"\0" * 400_000
    ids = [
        c.post("/api/v1/feedback", json={"text": f"n{i}", "image": data_url(pic)}).json()["id"]
        for i in range(3)
    ]
    seen = [c.get(f"{API}/feedback/{i}/image", headers=ME).status_code for i in ids]
    assert seen == [404, 200, 200]  # 1.2 MB is over 1 MB: the oldest picture goes, its note stays
    tt.flush()
    assert len(c.get(f"{API}/feedback", headers=AK).json()) == 3
