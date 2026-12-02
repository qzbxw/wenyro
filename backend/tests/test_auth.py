"""Auth stage tests: Telegram initData validation, web-guest, /me, link tokens.

The tests compute the HMAC themselves with the known test BOT_TOKEN set in
conftest before app import.
"""

import hashlib
import hmac
import json
import time
import urllib.parse
import uuid

import pytest

BOT_TOKEN = "123456:TESTBOT-TOKEN"
TG_USER_ID = 777000


@pytest.fixture(scope="session", autouse=True)
async def _schema(_app) -> None:
    """Stage 02 tests never needed tables; auth tests do.

    Applies the full Stage 02 model metadata to the pgserver database once.
    (Alembic parity is already covered by tests/test_migrations.py.)
    """
    import app.models  # noqa: F401  (registers every table on Base.metadata)
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


def _sign_init_data(params: dict[str, str]) -> str:
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    computed = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256)
    return urllib.parse.urlencode({**params, "hash": computed.hexdigest()})


def _init_data(
    user: dict,
    auth_date: int | None = None,
    omit_hash: bool = False,
    extra: dict[str, str] | None = None,
) -> str:
    params = {
        "auth_date": str(auth_date if auth_date is not None else int(time.time())),
        "user": json.dumps(user),
        **(extra or {}),
    }
    if omit_hash:
        return urllib.parse.urlencode(params)
    return _sign_init_data(params)


def _cookie_is_httponly(resp) -> bool:
    header = resp.headers["set-cookie"]
    return "wenyro_token=" in header and "httponly" in header.lower()


async def test_telegram_valid_init_data(client, db_session) -> None:
    from sqlalchemy import text

    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/telegram",
            json={
                "init_data": _init_data(
                    {
                        "id": TG_USER_ID,
                        "username": "ann_lee",
                        "first_name": "Ann",
                        "last_name": "Lee",
                        "photo_url": "https://t.me/a.png",
                    }
                )
            },
        )
    assert resp.status_code == 200
    assert resp.json()["token"]
    assert _cookie_is_httponly(resp)
    row = (
        await db_session.execute(
            text(
                "SELECT telegram_username, display_name, avatar_url FROM users"
                " WHERE telegram_id = :tid"
            ),
            {"tid": TG_USER_ID},
        )
    ).one()
    assert row.telegram_username == "ann_lee"
    assert row.display_name == "Ann Lee"
    assert row.avatar_url == "https://t.me/a.png"


async def test_telegram_reauth_updates_same_user(client, db_session) -> None:
    init_data = _init_data(
        {"id": TG_USER_ID, "username": "ann_lee", "first_name": "Ann"}
    )
    init_data_v2 = _init_data(
        {"id": TG_USER_ID, "username": "ann_new", "first_name": "Anna"}
    )
    async with client() as ac:
        assert (await ac.post(
            "/api/v1/auth/telegram", json={"init_data": init_data}
        )).status_code == 200
        assert (await ac.post(
            "/api/v1/auth/telegram", json={"init_data": init_data_v2}
        )).status_code == 200
    from sqlalchemy import func, select

    from app.models.user import User

    count = (
        await db_session.execute(
            select(func.count()).select_from(User).where(User.telegram_id == TG_USER_ID)
        )
    ).scalar_one()
    assert count == 1
    user = (
        await db_session.execute(select(User).where(User.telegram_id == TG_USER_ID))
    ).scalar_one()
    assert user.telegram_username == "ann_new"
    assert user.display_name == "Anna"


async def test_telegram_tampered_payload_401(client) -> None:
    signed = _init_data({"id": TG_USER_ID, "username": "ann", "first_name": "Ann"})
    # Keep the original hash but alter the signed user payload.
    fields = dict(urllib.parse.parse_qsl(signed, keep_blank_values=True))
    original_hash = fields.pop("hash")
    user = json.loads(fields["user"])
    user["first_name"] = "Eve"
    tampered = urllib.parse.urlencode(
        {**fields, "user": json.dumps(user), "hash": original_hash}
    )
    async with client() as ac:
        resp = await ac.post("/api/v1/auth/telegram", json={"init_data": tampered})
    assert resp.status_code == 401


async def test_telegram_expired_auth_date_401(client) -> None:
    init_data = _init_data(
        {"id": TG_USER_ID, "username": "ann", "first_name": "Ann"},
        auth_date=int(time.time()) - 26 * 3600,
    )
    async with client() as ac:
        resp = await ac.post("/api/v1/auth/telegram", json={"init_data": init_data})
    assert resp.status_code == 401


async def test_telegram_missing_hash_401(client) -> None:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/telegram",
            json={
                "init_data": _init_data(
                    {"id": TG_USER_ID, "username": "ann", "first_name": "Ann"},
                    omit_hash=True,
                )
            },
        )
    assert resp.status_code == 401


async def test_telegram_non_ascii_hash_401(client) -> None:
    init_data = _init_data({"id": TG_USER_ID, "username": "ann", "first_name": "Ann"})
    tampered = init_data.rsplit("=", 1)[0] + "=" + "hash-с-кириллицей"
    async with client() as ac:
        resp = await ac.post("/api/v1/auth/telegram", json={"init_data": tampered})
    assert resp.status_code == 401


async def test_web_guest_creates_user(client, db_session) -> None:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Guest Greta"}
        )
    assert resp.status_code == 200
    assert resp.json()["token"]
    assert _cookie_is_httponly(resp)
    from sqlalchemy import select

    from app.models.user import User

    user = (
        await db_session.execute(select(User).where(User.display_name == "Guest Greta"))
    ).scalar_one()
    assert user.telegram_id is None


async def test_web_guest_empty_display_name_422(client) -> None:
    async with client() as ac:
        resp = await ac.post("/api/v1/auth/web-guest", json={"display_name": ""})
    assert resp.status_code == 422


async def test_me_get_and_patch(client) -> None:
    async with client() as ac:
        created = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Patch Pete"}
        )
        assert created.status_code == 200
        me = await ac.get("/api/v1/auth/me")
        assert me.status_code == 200
        body = me.json()
        assert body["display_name"] == "Patch Pete"
        assert body["telegram_id"] is None and body["email"] is None
        assert body["id"] and body["created_at"]

        patched = await ac.patch(
            "/api/v1/auth/me",
            json={"display_name": "Patched Pete", "birthday": "1990-05-01"},
        )
        assert patched.status_code == 200
        assert patched.json()["display_name"] == "Patched Pete"
        assert patched.json()["birthday"] == "1990-05-01"

        me2 = await ac.get("/api/v1/auth/me")
        assert me2.json()["birthday"] == "1990-05-01"
        assert me2.json()["display_name"] == "Patched Pete"

        email_patched = await ac.patch(
            "/api/v1/auth/me", json={"email": "pete@example.com"}
        )
        assert email_patched.status_code == 200
        assert email_patched.json()["email"] == "pete@example.com"


async def test_me_patch_explicit_null_not_null_fields_422(client) -> None:
    async with client() as ac:
        created = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Null Nate"}
        )
        assert created.status_code == 200
        assert (await ac.patch(
            "/api/v1/auth/me", json={"display_name": None}
        )).status_code == 422
        assert (await ac.patch(
            "/api/v1/auth/me", json={"avatar_url": None}
        )).status_code == 422


async def test_me_patch_null_birthday_and_email_ok(client) -> None:
    async with client() as ac:
        created = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Nullable Nia"}
        )
        assert created.status_code == 200
        assert (await ac.patch(
            "/api/v1/auth/me", json={"birthday": "1990-01-01", "email": "nia@x.io"}
        )).status_code == 200
        nulled = await ac.patch(
            "/api/v1/auth/me", json={"birthday": None, "email": None}
        )
        assert nulled.status_code == 200
        assert nulled.json()["birthday"] is None
        assert nulled.json()["email"] is None
        me = await ac.get("/api/v1/auth/me")
        assert me.json()["birthday"] is None
        assert me.json()["email"] is None


async def test_me_patch_absent_keys_unchanged(client) -> None:
    async with client() as ac:
        created = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Absent Amy"}
        )
        assert created.status_code == 200
        patched = await ac.patch("/api/v1/auth/me", json={})
        assert patched.status_code == 200
        me = await ac.get("/api/v1/auth/me")
        assert me.json()["display_name"] == "Absent Amy"
        assert me.json()["birthday"] is None
        assert me.json()["email"] is None


async def test_me_requires_auth(client) -> None:
    async with client() as ac:
        assert (await ac.get("/api/v1/auth/me")).status_code == 401
        assert (await ac.patch("/api/v1/auth/me", json={"display_name": "x"})).status_code == 401


async def test_me_accepts_bearer_header(client) -> None:
    async with client() as ac:
        created = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Bearer Bob"}
        )
        token = created.json()["token"]
    # Fresh client with an empty cookie jar: only the header authenticates.
    async with client() as ac:
        me = await ac.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
        )
    assert me.status_code == 200
    assert me.json()["display_name"] == "Bearer Bob"


async def test_link_token_roundtrip(client, fake_redis) -> None:
    from app.core.security import consume_link_token

    async with client() as ac:
        assert (await ac.post("/api/v1/auth/link-token")).status_code == 401
        created = await ac.post(
            "/api/v1/auth/web-guest", json={"display_name": "Link Liza"}
        )
        token = created.json()["token"]
        resp = await ac.post(
            "/api/v1/auth/link-token",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert resp.status_code == 200
    body = resp.json()
    assert body["expires_in"] == 900
    ttl = await fake_redis.ttl(f"auth:link:{body['link_token']}")
    assert 0 < ttl <= 900
    user_id = await consume_link_token(fake_redis, body["link_token"])
    assert isinstance(user_id, uuid.UUID)
    assert await consume_link_token(fake_redis, body["link_token"]) is None


# --- Stage 17: recovery-link / recovery/redeem -------------------------------


async def _mk_recovery_room(client):
    """Organizer + one participant; returns (room_code, organizer_token,
    participant_token, outsider_token)."""
    from sqlalchemy import select

    from app.models.room import Room

    async def guest(name):
        async with client() as ac:
            resp = await ac.post(
                "/api/v1/auth/web-guest", json={"display_name": name}
            )
        return resp.json()["token"]

    async def make(token, title):
        async with client() as ac:
            resp = await ac.post(
                "/api/v1/rooms",
                json={"title": title, "draw_mode": "honest"},
                headers={"Authorization": f"Bearer {token}"},
            )
        assert resp.status_code == 201, resp.text
        return resp.json()["code"]

    async def join(token, code):
        async with client() as ac:
            resp = await ac.post(
                f"/api/v1/rooms/{code}/join",
                headers={"Authorization": f"Bearer {token}"},
            )
        assert resp.status_code == 201, resp.text

    organizer = await guest(f"Org {uuid.uuid4()}")
    participant = await guest(f"Part {uuid.uuid4()}")
    outsider = await guest(f"Out {uuid.uuid4()}")
    code = await make(organizer, "Recovery room")
    await join(participant, code)
    from app.core.database import async_session_factory

    async with async_session_factory() as db:
        room = (await db.execute(select(Room).where(Room.code == code))).scalar_one()
    return room, organizer, participant, outsider


async def test_recovery_link_requires_participant(client, fake_redis) -> None:
    room, organizer, participant, outsider = await _mk_recovery_room(client)
    async with client() as ac:
        # Anonymous -> 401.
        resp = await ac.post("/api/v1/auth/recovery-link", json={"room_code": room.code})
        assert resp.status_code == 401
        # Non-participant -> 403.
        resp = await ac.post(
            "/api/v1/auth/recovery-link",
            json={"room_code": room.code},
            headers={"Authorization": f"Bearer {outsider}"},
        )
        assert resp.status_code == 403
        # Unknown room -> 404.
        resp = await ac.post(
            "/api/v1/auth/recovery-link",
            json={"room_code": "XXXXXXXX"},
            headers={"Authorization": f"Bearer {organizer}"},
        )
        assert resp.status_code == 404
        assert resp.json() == {"detail": "room_not_found"}
        # Organizer -> 200 with a URL containing rk and the room code.
        resp = await ac.post(
            "/api/v1/auth/recovery-link",
            json={"room_code": room.code},
            headers={"Authorization": f"Bearer {organizer}"},
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["expires_in"] == 90 * 86400
    assert f"/r/{room.code}?rk=" in body["url"]
    assert body["url"].startswith("https://wenyro.com/")
    # Participant qualifies too.
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/recovery-link",
            json={"room_code": room.code},
            headers={"Authorization": f"Bearer {participant}"},
        )
    assert resp.status_code == 200


async def test_recovery_redeem_happy_path_and_single_use(client, fake_redis) -> None:
    room, organizer, _participant, _outsider = await _mk_recovery_room(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/recovery-link",
            json={"room_code": room.code},
            headers={"Authorization": f"Bearer {organizer}"},
        )
    rk = resp.json()["url"].split("rk=")[1]
    # Redeem on a FRESH client (no cookie, no header): session is restored.
    async with client() as ac:
        resp = await ac.get(f"/api/v1/auth/recovery/redeem?rk={rk}")
        assert resp.status_code == 200, resp.text
        assert resp.json()["token"]
        assert "wenyro_token=" in resp.headers["set-cookie"]
        me = await ac.get("/api/v1/auth/me")
        assert me.status_code == 200
        assert me.json()["display_name"].startswith("Org ")
    # The token is one-shot: a second redeem -> 404.
    async with client() as ac:
        resp = await ac.get(f"/api/v1/auth/recovery/redeem?rk={rk}")
        assert resp.status_code == 404
        assert resp.json() == {"detail": "invalid_recovery_token"}


async def test_recovery_redeem_invalid_token_404(client, fake_redis) -> None:
    async with client() as ac:
        resp = await ac.get("/api/v1/auth/recovery/redeem?rk=no-such-token")
        assert resp.status_code == 404
        assert resp.json() == {"detail": "invalid_recovery_token"}
        resp = await ac.get("/api/v1/auth/recovery/redeem")
        assert resp.status_code in (404, 422)  # missing rk -> FastAPI validation
