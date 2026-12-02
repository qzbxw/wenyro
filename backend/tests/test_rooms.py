"""Stage 05 tests: rooms, participants, Cupid constraints, draw, zero-leak."""

import itertools
import json
import uuid

import pytest
from sqlalchemy import func, insert, select, update

from app.models.chat import ChatThread
from app.models.room import Assignment, Participant, Room
from app.models.user import User
from app.models.wishlist import WishlistItem

_seq = itertools.count()


@pytest.fixture(scope="module", autouse=True)
async def _rooms_schema(_app) -> None:
    """create_all is idempotent; needed when this module runs standalone."""
    import app.models  # noqa: F401
    from app.core.database import async_session_factory
    from app.models.base import Base

    async with async_session_factory() as session, session.begin():
        conn = await session.connection()
        await conn.run_sync(Base.metadata.create_all)


def _h(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def _guest(client, name: str | None = None) -> str:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/auth/web-guest",
            json={"display_name": name or f"Guest {next(_seq):04d}"},
        )
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


async def _make_room(client, organizer_token: str, **fields) -> dict:
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/rooms",
            json={"title": f"Room {next(_seq):04d}", **fields},
            headers=_h(organizer_token),
        )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _join(client, token: str, code: str):
    async with client() as ac:
        return await ac.post(f"/api/v1/rooms/{code}/join", headers=_h(token))


async def _add_constraint(client, organizer_token: str, code: str, **fields):
    async with client() as ac:
        return await ac.post(
            f"/api/v1/rooms/{code}/constraints",
            json=fields,
            headers=_h(organizer_token),
        )


async def _draw(client, token: str, code: str):
    async with client() as ac:
        return await ac.post(f"/api/v1/rooms/{code}/draw", headers=_h(token))


async def _participants(client, token: str, code: str) -> list[dict]:
    async with client() as ac:
        resp = await ac.get(f"/api/v1/rooms/{code}", headers=_h(token))
    assert resp.status_code == 200, resp.text
    return resp.json()["participants"]


async def _populate_room(client, n: int, *, draw_mode: str = "honest") -> tuple[dict, list[str]]:
    """Organizer + (n-1) joiners -> room with exactly n participants."""
    organizer = await _guest(client)
    room = await _make_room(client, organizer, draw_mode=draw_mode)
    joiners = []
    for _ in range(n - 1):
        token = await _guest(client)
        resp = await _join(client, token, room["code"])
        assert resp.status_code == 201, resp.text
        joiners.append(token)
    return room, [organizer, *joiners]


async def _set_plan(db_session, code: str, plan: str) -> None:
    await db_session.execute(update(Room).where(Room.code == code).values(plan_code=plan))
    await db_session.commit()


ANON_KEYS = {
    "code",
    "title",
    "description",
    "status",
    "plan_code",
    "budget_min",
    "budget_max",
    "currency",
    "theme_preset",
    "participants_count",
}
PARTICIPANT_CARD_KEYS = {
    "participant_id",
    "display_name",
    "avatar_url",
    "wishlist_filled",
    "gift_status",
}


# --- 1. create room, code rules, card tiers ---------------------------------


async def test_create_room_code_and_card_tiers(client) -> None:
    organizer = await _guest(client)
    room = await _make_room(client, organizer, title="Dup Title")
    code = room["code"]
    assert len(code) == 8
    assert set(code) <= set("ABCDEFGHJKMNPQRSTUVWXYZ23456789")

    async with client() as ac:
        anon = await ac.get(f"/api/v1/rooms/{code}")
    assert anon.status_code == 200
    anon_body = anon.json()
    assert set(anon_body) == ANON_KEYS  # exact key set, no participant list
    assert anon_body["participants_count"] == 1  # organizer auto-joined
    assert anon_body["status"] == "lobby" and anon_body["plan_code"] == "free"

    async with client() as ac:
        part = await ac.get(f"/api/v1/rooms/{code}", headers=_h(organizer))
    assert part.status_code == 200
    part_body = part.json()
    assert set(part_body) == ANON_KEYS | {"draw_mode", "my_participant_id", "participants"}
    assert part_body["draw_mode"] == "honest"
    assert len(part_body["participants"]) == 1
    card = part_body["participants"][0]
    assert set(card) == PARTICIPANT_CARD_KEYS  # exact key set
    assert card["display_name"] and card["gift_status"] == "pending"
    assert part_body["my_participant_id"] == card["participant_id"]

    # duplicate title is fine, codes are unique
    room2 = await _make_room(client, organizer, title="Dup Title")
    assert room2["code"] != code


async def test_create_room_budget_validation_422(client) -> None:
    organizer = await _guest(client)
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/rooms",
            json={"title": "Bad Budget", "budget_min": 500, "budget_max": 100},
            headers=_h(organizer),
        )
    assert resp.status_code == 422


async def test_create_room_rejects_paid_plan_402(client) -> None:
    organizer = await _guest(client)
    async with client() as ac:
        paid = await ac.post(
            "/api/v1/rooms",
            json={"title": "Paid", "plan_code": "cupid_plus"},
            headers=_h(organizer),
        )
        assert paid.status_code == 402
        assert paid.json()["required_plan"] == "cupid_plus"
        unknown = await ac.post(
            "/api/v1/rooms",
            json={"title": "Nope", "plan_code": "not_a_plan"},
            headers=_h(organizer),
        )
    assert unknown.status_code == 422


async def test_create_room_requires_auth(client) -> None:
    async with client() as ac:
        assert (
            await ac.post("/api/v1/rooms", json={"title": "Anon"})
        ).status_code == 401


# --- 2. join, tariff limit ---------------------------------------------------


async def test_join_free_limit_11th_402(client) -> None:
    organizer = await _guest(client)
    room = await _make_room(client, organizer)
    tokens = []
    for _ in range(9):  # organizer + 9 -> 10 participants (free limit)
        token = await _guest(client)
        resp = await _join(client, token, room["code"])
        assert resp.status_code == 201, resp.text
        tokens.append(token)
    async with client() as ac:
        card = await ac.get(
            f"/api/v1/rooms/{room['code']}", headers=_h(organizer)
        )
    assert card.json()["participants_count"] == 10
    overflow = await _guest(client)
    resp = await _join(client, overflow, room["code"])
    assert resp.status_code == 402
    assert resp.json() == {"detail": "plan_limit_reached", "required_plan": "cupid_plus"}


async def test_join_twice_409_join_unknown_404(client) -> None:
    organizer = await _guest(client)
    room = await _make_room(client, organizer)
    token = await _guest(client)
    assert (await _join(client, token, room["code"])).status_code == 201
    assert (await _join(client, token, room["code"])).status_code == 409
    assert (await _join(client, token, "ZZZZZZ99")).status_code == 404


# --- 3. constraints ----------------------------------------------------------


async def _room_with_ids(client, n: int = 3, *, draw_mode: str = "honest"):
    room, tokens = await _populate_room(client, n, draw_mode=draw_mode)
    parts = await _participants(client, tokens[0], room["code"])
    ids = [p["participant_id"] for p in parts]
    return room, tokens, ids


async def test_constraints_free_plan_gates(client) -> None:
    room, tokens, ids = await _room_with_ids(client, 3)
    code = room["code"]
    # force on free -> 402 cupid_plus
    resp = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="force",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert resp.status_code == 402
    assert resp.json()["required_plan"] == "cupid_plus"
    # 1st exclude -> 201; 2nd exclude for the same giver -> 402
    first = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert first.status_code == 201
    second = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[2],
    )
    assert second.status_code == 402
    assert second.json()["required_plan"] == "cupid_plus"
    # a different giver still gets its one free exclude
    other = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[1],
        receiver_participant_id=ids[0],
    )
    assert other.status_code == 201


async def test_constraints_cupid_plus_201(client, db_session) -> None:
    room, tokens, ids = await _room_with_ids(client, 4)
    await _set_plan(db_session, room["code"], "cupid_plus")
    code = room["code"]
    forced = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="force",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert forced.status_code == 201
    for giver, receiver in ((ids[0], ids[2]), (ids[2], ids[0])):
        resp = await _add_constraint(
            client,
            tokens[0],
            code,
            constraint_type="exclude",
            giver_participant_id=giver,
            receiver_participant_id=receiver,
        )
        assert resp.status_code == 201, resp.text
    # same giver forced twice -> duplicate_forced_outgoing
    dup = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="force",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[3],
    )
    assert dup.status_code == 422
    assert dup.json()["detail"]["code"] == "duplicate_forced_outgoing"
    # force A->B then exclude A->B -> forced_conflicts_excluded
    conflict = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert conflict.status_code == 422
    assert conflict.json()["detail"]["code"] == "forced_conflicts_excluded"
    # duplicate exclude of the same pair -> 409
    dup_excl = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[2],
        receiver_participant_id=ids[0],
    )
    assert dup_excl.status_code == 409


async def test_constraints_non_organizer_403(client) -> None:
    room, tokens, ids = await _room_with_ids(client, 3)
    code = room["code"]
    resp = await _add_constraint(
        client,
        tokens[1],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[1],
        receiver_participant_id=ids[0],
    )
    assert resp.status_code == 403
    async with client() as ac:
        deleted = await ac.request(
            "DELETE",
            f"/api/v1/rooms/{code}/constraints",
            json={
                "constraint_type": "exclude",
                "giver_participant_id": ids[1],
                "receiver_participant_id": ids[0],
            },
            headers=_h(tokens[1]),
        )
    assert deleted.status_code == 403


async def test_constraint_unknown_participant_422(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    stranger = str(uuid.uuid4())
    resp = await _add_constraint(
        client,
        tokens[0],
        room["code"],
        constraint_type="exclude",
        giver_participant_id=stranger,
        receiver_participant_id=str(uuid.uuid4()),
    )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "unknown_participant"
    assert detail["participant_id"] == stranger


async def test_constraint_force_self_assignment_422(client, db_session) -> None:
    room, tokens, ids = await _room_with_ids(client, 3)
    await _set_plan(db_session, room["code"], "cupid_plus")
    resp = await _add_constraint(
        client,
        tokens[0],
        room["code"],
        constraint_type="force",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[0],
    )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "self_assignment"


async def test_delete_constraint_roundtrip_and_404(client) -> None:
    room, tokens, ids = await _room_with_ids(client, 3)
    code = room["code"]
    created = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert created.status_code == 201
    body = {
        "constraint_type": "exclude",
        "giver_participant_id": ids[0],
        "receiver_participant_id": ids[1],
    }
    async with client() as ac:
        ok = await ac.request(
            "DELETE", f"/api/v1/rooms/{code}/constraints", json=body, headers=_h(tokens[0])
        )
        missing = await ac.request(
            "DELETE", f"/api/v1/rooms/{code}/constraints", json=body, headers=_h(tokens[0])
        )
    assert ok.status_code == 200
    assert missing.status_code == 404


# --- 3b. constraints GET (Stage 16A): organizer-only persistence read --------


async def test_get_constraints_organizer_sees_created_rows(client, db_session) -> None:
    room, tokens, ids = await _room_with_ids(client, 3)
    await _set_plan(db_session, room["code"], "cupid_plus")
    code = room["code"]
    force = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="force",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert force.status_code == 201, force.text
    exclude = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[2],
        receiver_participant_id=ids[0],
    )
    assert exclude.status_code == 201, exclude.text
    async with client() as ac:
        resp = await ac.get(
            f"/api/v1/rooms/{code}/constraints", headers=_h(tokens[0])
        )
    assert resp.status_code == 200, resp.text
    rows = resp.json()["constraints"]
    assert len(rows) == 2
    for row in rows:
        assert set(row) == {
            "id",
            "giver_participant_id",
            "receiver_participant_id",
            "constraint_type",
        }
        assert row["id"] in {force.json()["constraint_id"], exclude.json()["constraint_id"]}
    by_type = {row["constraint_type"]: row for row in rows}
    assert by_type["force"]["giver_participant_id"] == ids[0]
    assert by_type["force"]["receiver_participant_id"] == ids[1]
    assert by_type["exclude"]["giver_participant_id"] == ids[2]
    assert by_type["exclude"]["receiver_participant_id"] == ids[0]


async def test_get_constraints_visible_after_draw(client, db_session) -> None:
    # Documented choice: rows are readable in any room status, drawn included —
    # the organizer must see which rules were applied to the finished draw.
    room, tokens, ids = await _room_with_ids(client, 3)
    await _set_plan(db_session, room["code"], "cupid_plus")
    code = room["code"]
    resp = await _add_constraint(
        client,
        tokens[0],
        code,
        constraint_type="exclude",
        giver_participant_id=ids[0],
        receiver_participant_id=ids[1],
    )
    assert resp.status_code == 201, resp.text
    assert (await _draw(client, tokens[0], code)).status_code == 200
    async with client() as ac:
        listed = await ac.get(
            f"/api/v1/rooms/{code}/constraints", headers=_h(tokens[0])
        )
    assert listed.status_code == 200, listed.text
    assert len(listed.json()["constraints"]) == 1


async def test_get_constraints_access_rules(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    code = room["code"]
    stranger = await _guest(client)
    async with client() as ac:
        # Participant is 403 too (spec: organizer-only, 403 for everyone else).
        assert (
            await ac.get(f"/api/v1/rooms/{code}/constraints", headers=_h(tokens[1]))
        ).status_code == 403
        assert (
            await ac.get(f"/api/v1/rooms/{code}/constraints", headers=_h(stranger))
        ).status_code == 403
        assert (await ac.get(f"/api/v1/rooms/{code}/constraints")).status_code == 401
        assert (
            await ac.get(
                "/api/v1/rooms/ZZZZZZZZ/constraints", headers=_h(tokens[0])
            )
        ).status_code == 404
        empty = await ac.get(
            f"/api/v1/rooms/{code}/constraints", headers=_h(tokens[0])
        )
    assert empty.status_code == 200
    assert empty.json() == {"constraints": []}


# --- 4. validate-draw (dry run) ----------------------------------------------


async def test_validate_draw_ok_no_state_change(client, db_session) -> None:
    room, tokens, _ = await _room_with_ids(client, 4)
    async with client() as ac:
        resp = await ac.post(
            f"/api/v1/rooms/{room['code']}/validate-draw", headers=_h(tokens[0])
        )
    assert resp.status_code == 200
    assert resp.json() == {"valid": True}
    room_id = (
        await db_session.execute(select(Room.id).where(Room.code == room["code"]))
    ).scalar_one()
    assert (
        await db_session.execute(
            select(func.count()).select_from(Assignment).where(
                Assignment.room_id == room_id
            )
        )
    ).scalar_one() == 0
    async with client() as ac:
        card = await ac.get(f"/api/v1/rooms/{room['code']}", headers=_h(tokens[0]))
    assert card.json()["status"] == "lobby"


async def test_validate_draw_unsolvable_422(client, db_session) -> None:
    # P0 excluded from giving to everyone else (2 excludes -> paid room):
    # the only remaining receiver is P0 itself -> no_solution.
    room, tokens, ids = await _room_with_ids(client, 3)
    await _set_plan(db_session, room["code"], "cupid_plus")
    for receiver in ids[1:]:
        resp = await _add_constraint(
            client,
            tokens[0],
            room["code"],
            constraint_type="exclude",
            giver_participant_id=ids[0],
            receiver_participant_id=receiver,
        )
        assert resp.status_code == 201, resp.text
    async with client() as ac:
        resp = await ac.post(
            f"/api/v1/rooms/{room['code']}/validate-draw", headers=_h(tokens[0])
        )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "no_solution"
    assert detail["participant_id"] == ids[0]
    room_id = (
        await db_session.execute(select(Room.id).where(Room.code == room["code"]))
    ).scalar_one()
    count = (
        await db_session.execute(
            select(func.count()).select_from(Assignment).where(
                Assignment.room_id == room_id
            )
        )
    ).scalar_one()
    assert count == 0  # dry run: no rows, room still lobby


async def test_validate_draw_too_few_participants_422(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 2)
    async with client() as ac:
        resp = await ac.post(
            f"/api/v1/rooms/{room['code']}/validate-draw", headers=_h(tokens[0])
        )
    assert resp.status_code == 422
    assert resp.json()["detail"]["code"] == "too_few_participants"


# --- 5. draw -----------------------------------------------------------------


async def test_draw_success_atomic(client, db_session) -> None:
    room, tokens, _ = await _room_with_ids(client, 4)
    code = room["code"]
    async with client() as ac:
        resp = await ac.post(f"/api/v1/rooms/{code}/draw", headers=_h(tokens[0]))
    assert resp.status_code == 200, resp.text
    room_id = (await db_session.execute(select(Room.id).where(Room.code == code))).scalar_one()
    assignments = (
        await db_session.execute(select(Assignment).where(Assignment.room_id == room_id))
    ).scalars().all()
    assert len(assignments) == 4
    threads = (
        await db_session.execute(
            select(func.count()).select_from(ChatThread).where(ChatThread.room_id == room_id)
        )
    ).scalar_one()
    assert threads == 4
    givers = {a.giver_participant_id for a in assignments}
    receivers = {a.receiver_participant_id for a in assignments}
    assert len(givers) == 4 and len(receivers) == 4
    assert givers == receivers  # every participant exactly once on each side
    assert all(a.giver_participant_id != a.receiver_participant_id for a in assignments)
    pairs = {(a.giver_participant_id, a.receiver_participant_id) for a in assignments}
    assert all((r, g) not in pairs for g, r in pairs)  # no mutual pairs
    status = (
        await db_session.execute(select(Room.status).where(Room.id == room_id))
    ).scalar_one()
    assert status == "drawn"


async def test_second_draw_409(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    assert (await _draw(client, tokens[0], room["code"])).status_code == 200
    assert (await _draw(client, tokens[0], room["code"])).status_code == 409


async def test_draw_with_two_participants_409(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 2)
    # Business state (not a solver payload problem): 409, structured code inside.
    resp = await _draw(client, tokens[0], room["code"])
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "too_few_participants"


async def test_draw_non_organizer_403_and_unauthenticated_401(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    assert (await _draw(client, tokens[1], room["code"])).status_code == 403
    async with client() as ac:
        assert (
            await ac.post(f"/api/v1/rooms/{room['code']}/draw")
        ).status_code == 401


async def test_join_after_draw_409(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    assert (await _draw(client, tokens[0], room["code"])).status_code == 200
    late = await _guest(client)
    assert (await _join(client, late, room["code"])).status_code == 409


# --- 6. ZERO-LEAK (honest mode) ----------------------------------------------


async def test_zero_leak_honest_mode(client, db_session) -> None:
    names = [f"Santa Candidate {i}" for i in range(4)]
    tokens = []
    for name in names:
        tokens.append(await _guest(client, name=name))
    organizer_token = tokens[0]
    async with client() as ac:
        resp = await ac.post(
            "/api/v1/rooms", json={"title": "Honest Zero Leak"}, headers=_h(organizer_token)
        )
    code = resp.json()["code"]
    for token in tokens[1:]:
        assert (await _join(client, token, code)).status_code == 201

    # wishlist for one user so the receiver card has a non-empty wishlist
    wishlist_user_id = (
        await db_session.execute(select(User).where(User.display_name == names[1]))
    ).scalar_one().id
    room_id = (
        await db_session.execute(select(Room.id).where(Room.code == code))
    ).scalar_one()
    await db_session.execute(
        insert(WishlistItem).values(
            user_id=wishlist_user_id, room_id=room_id, title="Socks", price_rub=300
        )
    )
    await db_session.commit()

    assert (await _draw(client, organizer_token, code)).status_code == 200

    # santa mapping straight from the DB
    rows = (
        await db_session.execute(
            select(Assignment, Participant, User)
            .join(Participant, Assignment.giver_participant_id == Participant.id)
            .join(User, Participant.user_id == User.id)
            .where(Assignment.room_id == room_id)
        )
    ).all()
    santa_of_receiver = {}
    for assignment, _giver_participant, giver_user in rows:
        santa_of_receiver[str(assignment.receiver_participant_id)] = giver_user.display_name

    for token in tokens:
        async with client() as ac:
            mine = await ac.get(f"/api/v1/rooms/{code}/my-assignment", headers=_h(token))
            card = await ac.get(f"/api/v1/rooms/{code}", headers=_h(token))
        assert mine.status_code == 200
        body = mine.json()
        assert set(body) == {"role", "receiver"}  # exact key set, no santa object
        assert body["role"] == "santa"
        receiver = body["receiver"]
        assert set(receiver) == {"participant_id", "display_name", "avatar_url", "wishlist"}
        for item in receiver["wishlist"]:
            assert set(item) == {"title", "url", "price_rub", "comment"}
        # The payload must not carry the santa's display name anywhere at all.
        santa_name = santa_of_receiver[receiver["participant_id"]]
        assert santa_name not in json.dumps(body, ensure_ascii=False)
        assert "santa" not in receiver  # only "role": "santa" at the top level

        # room card after draw: exact keys, hint is role-only
        assert set(card.json()) == ANON_KEYS | {
            "draw_mode",
            "my_participant_id",
            "participants",
            "my_assignment_hint",
        }
        assert card.json()["my_assignment_hint"] == {"role": "santa"}
        for p in card.json()["participants"]:
            assert set(p) == PARTICIPANT_CARD_KEYS


async def test_my_assignment_before_draw_409_non_participant_404(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    outsider = await _guest(client)
    async with client() as ac:
        before = await ac.get(
            f"/api/v1/rooms/{room['code']}/my-assignment", headers=_h(tokens[0])
        )
        foreign = await ac.get(
            f"/api/v1/rooms/{room['code']}/my-assignment", headers=_h(outsider)
        )
        anon = await ac.get(f"/api/v1/rooms/{room['code']}/my-assignment")
    assert before.status_code == 409
    assert foreign.status_code == 404  # 404, not 403: avoid participant enumeration
    assert anon.status_code == 401


# --- 7. my-status ------------------------------------------------------------


async def test_my_status_flow(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3)
    code = room["code"]
    async with client() as ac:
        assert (
            await ac.patch(
                f"/api/v1/rooms/{code}/my-status",
                json={"gift_status": "bought"},
                headers=_h(tokens[1]),
            )
        ).status_code == 409  # before draw
    assert (await _draw(client, tokens[0], code)).status_code == 200
    async with client() as ac:
        for value in ("bought", "gifted"):
            patched = await ac.patch(
                f"/api/v1/rooms/{code}/my-status",
                json={"gift_status": value},
                headers=_h(tokens[1]),
            )
            assert patched.status_code == 200, patched.text
            assert patched.json() == {"gift_status": value}
            card = await ac.get(f"/api/v1/rooms/{code}", headers=_h(tokens[1]))
            mine = next(
                p
                for p in card.json()["participants"]
                if p["participant_id"] == card.json()["my_participant_id"]
            )
            assert mine["gift_status"] == value
        invalid = await ac.patch(
            f"/api/v1/rooms/{code}/my-status",
            json={"gift_status": "shipped"},
            headers=_h(tokens[1]),
        )
    assert invalid.status_code == 422


# --- 8. director-matrix --------------------------------------------------------


async def test_director_matrix_access_rules(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 4, draw_mode="director")
    code = room["code"]
    async with client() as ac:
        before = await ac.get(
            f"/api/v1/rooms/{code}/director-matrix", headers=_h(tokens[0])
        )
    assert before.status_code == 409  # nothing to show before the draw
    assert (await _draw(client, tokens[0], code)).status_code == 200
    async with client() as ac:
        matrix = await ac.get(
            f"/api/v1/rooms/{code}/director-matrix", headers=_h(tokens[0])
        )
        other = await ac.get(
            f"/api/v1/rooms/{code}/director-matrix", headers=_h(tokens[1])
        )
    assert matrix.status_code == 200
    body = matrix.json()
    assert set(body) == {"pairs", "progress"}
    assert len(body["pairs"]) == 4
    for pair in body["pairs"]:
        assert set(pair) == {"giver", "receiver", "gift_status"}
        assert set(pair["giver"]) == {"participant_id", "display_name", "avatar_url"}
        assert set(pair["receiver"]) == {"participant_id", "display_name", "avatar_url"}
    assert body["progress"]["total"] == 4
    assert other.status_code == 403  # non-organizer on a director room


async def test_director_matrix_honest_403_even_organizer(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3, draw_mode="honest")
    async with client() as ac:
        resp = await ac.get(
            f"/api/v1/rooms/{room['code']}/director-matrix", headers=_h(tokens[0])
        )
    assert resp.status_code == 403


async def test_director_matrix_cupid_403(client) -> None:
    room, tokens, _ = await _room_with_ids(client, 3, draw_mode="cupid")
    assert (await _draw(client, tokens[0], room["code"])).status_code == 200
    async with client() as ac:
        resp = await ac.get(
            f"/api/v1/rooms/{room['code']}/director-matrix", headers=_h(tokens[0])
        )
    assert resp.status_code == 403


# --- Stage 17: GET /rooms/mine -----------------------------------------------


async def test_rooms_mine_requires_auth(client) -> None:
    async with client() as ac:
        resp = await ac.get("/api/v1/rooms/mine")
    assert resp.status_code == 401


async def test_rooms_mine_organized_only_newest_first(client, db_session) -> None:
    organizer = await _guest(client)
    joiner = await _guest(client)
    room1 = await _make_room(client, organizer)
    room2 = await _make_room(client, organizer)
    # The organizer joins nothing; the joiner organizes nothing but joins both.
    assert (await _join(client, joiner, room1["code"])).status_code == 201
    assert (await _join(client, joiner, room2["code"])).status_code == 201
    await _set_plan(db_session, room1["code"], "cupid_plus")

    async with client() as ac:
        resp = await ac.get("/api/v1/rooms/mine", headers=_h(organizer))
    assert resp.status_code == 200, resp.text
    rooms = resp.json()["rooms"]
    assert [r["code"] for r in rooms] == [room2["code"], room1["code"]]
    for entry in rooms:
        assert set(entry) == {
            "code",
            "title",
            "plan_code",
            "max_participants",
            "created_at",
        }
    assert rooms[0]["plan_code"] == "free"
    assert rooms[1]["plan_code"] == "cupid_plus"
    assert rooms[1]["max_participants"] == 10

    # Participation alone does not list rooms.
    async with client() as ac:
        resp = await ac.get("/api/v1/rooms/mine", headers=_h(joiner))
    assert resp.json() == {"rooms": []}
