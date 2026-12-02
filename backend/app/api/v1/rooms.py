"""Rooms, participants, Cupid constraints, draw and participant-status endpoints.

Status-code contract (Stage 05 brief):
- 402 for tariff gates: body {"detail": "plan_limit_reached"|"plan_upgrade_required",
  "required_plan": <plan>}.
- 409 for business-state conflicts (join twice, constraints after draw, second
  draw, my-assignment/my-status before draw, <3 participants at draw time).
- 422 with {"detail": {code, participant_id, detail}} for solver failures
  (validate-draw and draw), and for payload-level constraint validation that
  reuses DrawError codes (unknown_participant, self_assignment, duplicate_*).
- 404 for missing rooms; 404 (not 403) for my-assignment/my-status
  non-participants to avoid participant enumeration.
"""

import secrets
import uuid
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import COOKIE_NAME, decode_jwt, get_current_user
from app.models.chat import ChatThread
from app.models.room import Assignment, DrawConstraint, Participant, Room
from app.models.user import User
from app.models.wishlist import WishlistItem
from app.schemas.room import ConstraintCreate, GiftStatusUpdate, RoomCreate
from app.services.draw_engine import DrawError, solve_draw

router = APIRouter(tags=["rooms"])

CODE_LENGTH = 8
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
_CODE_ATTEMPTS = 5

# Tariff matrix (plan_code -> max participants). rooms.max_participants is
# authoritative for enforcement; this table only derives required_plan.
PLAN_LIMITS: dict[str, int] = {
    "free": 10,
    "cupid_plus": 10,
    "team_25": 25,
    "office_60": 60,
    "corp_unlimited": 500,
}
PLAN_ORDER: tuple[str, ...] = tuple(PLAN_LIMITS)


def _required_plan(room: Room) -> str:
    """Smallest upgrade plan for a capacity/feature gate on this room.

    Deviation from the brief's literal rule ("smallest plan whose limit >
    room.max_participants") for free rooms: that rule yields team_25, but the
    DoD gate mandates cupid_plus as the advertised upgrade for a free room
    (its value is the Cupid feature set, not capacity). For every other plan
    the literal smallest-limit rule applies.
    """
    if room.plan_code == "free":
        return "cupid_plus"
    for code in PLAN_ORDER:
        if PLAN_LIMITS[code] > room.max_participants:
            return code
    return PLAN_ORDER[-1]


def _plan_402(required_plan: str, detail: str) -> JSONResponse:
    return JSONResponse(
        status_code=402,
        content={"detail": detail, "required_plan": required_plan},
    )


def _draw_error_payload(err: DrawError) -> dict:
    return {
        "code": err.code,
        "participant_id": str(err.participant_id) if err.participant_id else None,
        "detail": err.detail,
    }


def _draw_error_422(err: DrawError) -> HTTPException:
    return HTTPException(status_code=422, detail=_draw_error_payload(err))


async def _get_room_or_404(db: AsyncSession, code: str) -> Room:
    room = (
        await db.execute(select(Room).where(Room.code == code))
    ).scalar_one_or_none()
    if room is None:
        raise HTTPException(status_code=404, detail="room_not_found")
    return room


async def _get_room_for_update_or_404(db: AsyncSession, code: str) -> Room:
    room = (
        await db.execute(select(Room).where(Room.code == code).with_for_update())
    ).scalar_one_or_none()
    if room is None:
        raise HTTPException(status_code=404, detail="room_not_found")
    return room


def _require_organizer(room: Room, user: User) -> None:
    if room.organizer_id != user.id:
        raise HTTPException(status_code=403, detail="not_organizer")


async def _participant_or_none(
    db: AsyncSession, room_id: uuid.UUID, user_id: uuid.UUID
) -> Participant | None:
    return (
        await db.execute(
            select(Participant).where(
                Participant.room_id == room_id, Participant.user_id == user_id
            )
        )
    ).scalar_one_or_none()


async def _participant_or_404(
    db: AsyncSession, room: Room, user: User
) -> Participant:
    participant = await _participant_or_none(db, room.id, user.id)
    if participant is None:
        raise HTTPException(status_code=404, detail="not_a_participant")
    return participant


async def _participants_with_users(db: AsyncSession, room_id: uuid.UUID):
    return (
        await db.execute(
            select(Participant, User)
            .join(User, Participant.user_id == User.id)
            .where(Participant.room_id == room_id)
            .order_by(Participant.joined_at, Participant.id)
        )
    ).all()


async def _constraints_sorted(db: AsyncSession, room_id: uuid.UUID):
    """Deterministic load order for the solver (DrawConstraint has no created_at)."""
    return (
        await db.execute(
            select(DrawConstraint)
            .where(DrawConstraint.room_id == room_id)
            .order_by(DrawConstraint.id)
        )
    ).scalars().all()


def _solver_lists(constraints: list[DrawConstraint]):
    forced: list[tuple[uuid.UUID, uuid.UUID]] = []
    excluded: list[tuple[uuid.UUID, uuid.UUID]] = []
    for c in constraints:
        pair = (c.giver_participant_id, c.receiver_participant_id)
        (forced if c.constraint_type == "force" else excluded).append(pair)
    return forced, excluded


async def get_optional_user(
    db: Annotated[AsyncSession, Depends(get_db)],
    token: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
    authorization: Annotated[str | None, Header()] = None,
) -> User | None:
    """Like get_current_user, but anonymous (no credentials at all) is None.

    Credentials that are present but invalid still 401 — a broken token must
    not silently downgrade to the anonymous card.
    """
    jwt_token: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        jwt_token = authorization[7:].strip() or None
    if not jwt_token and token:
        jwt_token = token
    if not jwt_token:
        return None
    sub = decode_jwt(jwt_token)
    if sub is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="not_authenticated"
        )
    try:
        user = await db.get(User, uuid.UUID(sub))
    except ValueError:
        user = None
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="not_authenticated"
        )
    return user


def _participant_card(participant: Participant, user: User, wishlist_filled: bool) -> dict:
    # Field-by-field, never an ORM dump: the participant list in honest mode
    # must not leak anything beyond these five keys.
    return {
        "participant_id": str(participant.id),
        "display_name": participant.display_name_override or user.display_name,
        "avatar_url": user.avatar_url,
        "wishlist_filled": wishlist_filled,
        "gift_status": participant.gift_status,
    }


async def _wishlist_user_ids(db: AsyncSession, room_id: uuid.UUID) -> set[uuid.UUID]:
    rows = await db.execute(
        select(WishlistItem.user_id).where(WishlistItem.room_id == room_id)
    )
    return set(rows.scalars().all())


@router.post("/rooms", status_code=201)
async def create_room(
    body: RoomCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    if body.plan_code != "free":
        if body.plan_code not in PLAN_LIMITS:
            raise HTTPException(status_code=422, detail="unknown_plan_code")
        # Paid tariffs arrive with billing (Stage 11).
        return _plan_402(body.plan_code, "plan_upgrade_required")
    for attempt in range(_CODE_ATTEMPTS):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))
        taken = (
            await db.execute(select(Room.id).where(Room.code == code))
        ).scalar_one_or_none()
        if taken is None:
            break
    else:
        raise HTTPException(status_code=500, detail="code_generation_failed")
    room = Room(
        code=code,
        title=body.title,
        description=body.description,
        organizer_id=user.id,
        budget_min=body.budget_min,
        budget_max=body.budget_max,
        draw_mode=body.draw_mode,
        no_mutual_pairs=body.no_mutual_pairs,
        theme_preset=body.theme_preset,
        plan_code="free",
        max_participants=PLAN_LIMITS["free"],
        status="lobby",
    )
    db.add(room)
    await db.flush()  # materializes room.id for the FK
    organizer_participant = Participant(room_id=room.id, user_id=user.id)
    db.add(organizer_participant)
    await db.commit()
    return {
        "code": room.code,
        "title": room.title,
        "description": room.description,
        "status": room.status,
        "plan_code": room.plan_code,
        "budget_min": room.budget_min,
        "budget_max": room.budget_max,
        "currency": room.currency,
        "theme_preset": room.theme_preset,
        "draw_mode": room.draw_mode,
        "my_participant_id": str(organizer_participant.id),
        "participants_count": 1,
    }


@router.get("/rooms/mine")
async def list_my_rooms(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Rooms the caller ORGANIZES (Stage 17 public checkout room picker).

    JWT-auth (401 anonymous); participation alone does NOT count. One query,
    newest first, exact five-key field set (zero-leak by construction).
    """
    rooms = (
        await db.execute(
            select(Room)
            .where(Room.organizer_id == user.id)
            .order_by(Room.created_at.desc())
        )
    ).scalars().all()
    return {
        "rooms": [
            {
                "code": room.code,
                "title": room.title,
                "plan_code": room.plan_code,
                "max_participants": room.max_participants,
                "created_at": room.created_at.isoformat(),
            }
            for room in rooms
        ]
    }


@router.get("/rooms/{code}")
async def get_room(
    code: str,
    user: User | None = Depends(get_optional_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_or_404(db, code)
    # Anonymous tier: public lobby card, no participant list.
    participants_count = (
        await db.execute(
            select(func.count()).select_from(Participant).where(
                Participant.room_id == room.id
            )
        )
    ).scalar_one()
    payload: dict = {
        "code": room.code,
        "title": room.title,
        "description": room.description,
        "status": room.status,
        "plan_code": room.plan_code,
        "budget_min": room.budget_min,
        "budget_max": room.budget_max,
        "currency": room.currency,
        "theme_preset": room.theme_preset,
        "participants_count": participants_count,
    }
    participant = (
        await _participant_or_none(db, room.id, user.id) if user is not None else None
    )
    if participant is None:
        return payload
    # Participant tier: extended state. Field-by-field, exact keys (zero-leak).
    rows = await _participants_with_users(db, room.id)
    wishlist_ids = await _wishlist_user_ids(db, room.id)
    payload["draw_mode"] = room.draw_mode
    payload["my_participant_id"] = str(participant.id)
    payload["participants"] = [
        _participant_card(p, u, u.id in wishlist_ids) for p, u in rows
    ]
    if room.status == "drawn":
        # Hint only: "you are someone's santa" — never the receiver, never the
        # giver. Receiver identity comes exclusively from my-assignment.
        payload["my_assignment_hint"] = {"role": "santa"}
    return payload


@router.post("/rooms/{code}/join", status_code=201)
async def join_room(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_for_update_or_404(db, code)
    if await _participant_or_none(db, room.id, user.id) is not None:
        raise HTTPException(status_code=409, detail="already_joined")
    if room.status != "lobby":
        raise HTTPException(status_code=409, detail="room_not_in_lobby")
    count = (
        await db.execute(
            select(func.count()).select_from(Participant).where(
                Participant.room_id == room.id
            )
        )
    ).scalar_one()
    if count >= room.max_participants:
        return _plan_402(_required_plan(room), "plan_limit_reached")
    participant = Participant(room_id=room.id, user_id=user.id)
    db.add(participant)
    await db.commit()
    return {
        "participant_id": str(participant.id),
        "gift_status": participant.gift_status,
        "participants_count": count + 1,
    }


@router.post("/rooms/{code}/constraints", status_code=201)
async def add_constraint(
    code: str,
    body: ConstraintCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_for_update_or_404(db, code)
    _require_organizer(room, user)
    if room.status != "lobby":
        raise HTTPException(status_code=409, detail="room_not_in_lobby")
    participant_ids = set(
        (
            await db.execute(
                select(Participant.id).where(Participant.room_id == room.id)
            )
        ).scalars().all()
    )
    for pid in (body.giver_participant_id, body.receiver_participant_id):
        if pid not in participant_ids:
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "unknown_participant",
                    "participant_id": str(pid),
                    "detail": "constraint endpoint is not a participant of this room",
                },
            )
    if body.constraint_type == "force" and (
        body.giver_participant_id == body.receiver_participant_id
    ):
        raise HTTPException(
            status_code=422,
            detail={
                "code": "self_assignment",
                "participant_id": str(body.giver_participant_id),
                "detail": "forced pair assigns a gift to oneself",
            },
        )
    existing = await _constraints_sorted(db, room.id)
    if body.constraint_type == "force":
        if room.plan_code == "free":
            return _plan_402("cupid_plus", "plan_upgrade_required")
        for c in existing:
            if c.constraint_type != "force":
                continue
            if c.giver_participant_id == body.giver_participant_id:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "duplicate_forced_outgoing",
                        "participant_id": str(body.giver_participant_id),
                        "detail": "giver forced more than once",
                    },
                )
            if c.receiver_participant_id == body.receiver_participant_id:
                raise HTTPException(
                    status_code=422,
                    detail={
                        "code": "duplicate_forced_incoming",
                        "participant_id": str(body.receiver_participant_id),
                        "detail": "receiver forced more than once",
                    },
                )
    pair_exists = any(
        c.giver_participant_id == body.giver_participant_id
        and c.receiver_participant_id == body.receiver_participant_id
        for c in existing
    )
    if pair_exists:
        if any(
            c.giver_participant_id == body.giver_participant_id
            and c.receiver_participant_id == body.receiver_participant_id
            and c.constraint_type != body.constraint_type
            for c in existing
        ):
            # Same pair as both force and exclude is unsolvable by preflight.
            raise HTTPException(
                status_code=422,
                detail={
                    "code": "forced_conflicts_excluded",
                    "participant_id": str(body.giver_participant_id),
                    "detail": "pair is both forced and excluded",
                },
            )
        raise HTTPException(status_code=409, detail="constraint_already_exists")
    if body.constraint_type == "exclude" and room.plan_code == "free":
        free_excludes = sum(
            1
            for c in existing
            if c.constraint_type == "exclude"
            and c.giver_participant_id == body.giver_participant_id
        )
        if free_excludes >= 1:
            return _plan_402("cupid_plus", "plan_upgrade_required")
    constraint = DrawConstraint(
        room_id=room.id,
        giver_participant_id=body.giver_participant_id,
        receiver_participant_id=body.receiver_participant_id,
        constraint_type=body.constraint_type,
    )
    db.add(constraint)
    await db.commit()
    return {
        "constraint_id": str(constraint.id),
        "constraint_type": constraint.constraint_type,
        "giver_participant_id": str(constraint.giver_participant_id),
        "receiver_participant_id": str(constraint.receiver_participant_id),
    }


@router.delete("/rooms/{code}/constraints")
async def delete_constraint(
    code: str,
    body: ConstraintCreate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_or_404(db, code)
    _require_organizer(room, user)
    if room.status != "lobby":
        raise HTTPException(status_code=409, detail="room_not_in_lobby")
    result = await db.execute(
        select(DrawConstraint).where(
            DrawConstraint.room_id == room.id,
            DrawConstraint.constraint_type == body.constraint_type,
            DrawConstraint.giver_participant_id == body.giver_participant_id,
            DrawConstraint.receiver_participant_id == body.receiver_participant_id,
        )
    )
    constraint = result.scalar_one_or_none()
    if constraint is None:
        raise HTTPException(status_code=404, detail="constraint_not_found")
    await db.delete(constraint)
    await db.commit()
    return {"deleted": True}


@router.get("/rooms/{code}/constraints")
async def list_constraints(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Organizer-only read of the room's Cupid rules (Stage 16A).

    Returns all rows for the room regardless of room status (lobby/drawn):
    after a draw the organizer must still see which constraints were applied.
    Single query, no state change.
    """
    room = await _get_room_or_404(db, code)
    _require_organizer(room, user)
    constraints = await _constraints_sorted(db, room.id)
    return {
        "constraints": [
            {
                "id": str(c.id),
                "giver_participant_id": str(c.giver_participant_id),
                "receiver_participant_id": str(c.receiver_participant_id),
                "constraint_type": c.constraint_type,
            }
            for c in constraints
        ]
    }


@router.post("/rooms/{code}/validate-draw")
async def validate_draw(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_or_404(db, code)
    _require_organizer(room, user)
    if room.status != "lobby":
        raise HTTPException(status_code=409, detail="room_not_in_lobby")
    ids = list(
        (
            await db.execute(
                select(Participant.id)
                .where(Participant.room_id == room.id)
                .order_by(Participant.joined_at, Participant.id)
            )
        ).scalars().all()
    )
    forced, excluded = _solver_lists(await _constraints_sorted(db, room.id))
    try:
        # Dry-run: pure solver, no writes, no state change.
        solve_draw(
            ids,
            forced=forced,
            excluded=excluded,
            no_mutual_pairs=room.no_mutual_pairs,
        )
    except DrawError as err:
        raise _draw_error_422(err) from err
    return {"valid": True}


@router.post("/rooms/{code}/draw")
async def run_draw(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    try:
        # Atomicity gate: the SELECT ... FOR UPDATE row lock on rooms is held
        # from here until commit/rollback (the session's transaction was
        # autobegun by get_current_user's user lookup and is reused).
        room = await _get_room_for_update_or_404(db, code)
        _require_organizer(room, user)
        if room.status != "lobby":
            # Second draw / finished room: business-state conflict.
            raise HTTPException(status_code=409, detail="room_not_in_lobby")
        ids = list(
            (
                await db.execute(
                    select(Participant.id)
                    .where(Participant.room_id == room.id)
                    .order_by(Participant.joined_at, Participant.id)
                )
            ).scalars().all()
        )
        if len(ids) < 3:
            # Business state, not a solver payload problem: 409 (the
            # structured code is kept in the detail for observability).
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "too_few_participants",
                    "participant_id": None,
                    "detail": f"got {len(ids)}, need at least 3",
                },
            )
        forced, excluded = _solver_lists(await _constraints_sorted(db, room.id))
        pairs = solve_draw(
            ids,
            forced=forced,
            excluded=excluded,
            no_mutual_pairs=room.no_mutual_pairs,
        )
        assignments = [
            Assignment(
                room_id=room.id,
                giver_participant_id=giver,
                receiver_participant_id=receiver,
            )
            for giver, receiver in pairs.items()
        ]
        db.add_all(assignments)
        await db.flush()  # PKs for chat_threads before commit
        db.add_all(
            [ChatThread(room_id=room.id, assignment_id=a.id) for a in assignments]
        )
        room.status = "drawn"
        await db.commit()
    except DrawError as err:
        # Rollback: no partial assignments/chat_threads, room stays lobby.
        await db.rollback()
        raise _draw_error_422(err) from err
    return {"status": "drawn", "pairs": len(assignments)}


@router.get("/rooms/{code}/my-assignment")
async def my_assignment(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_or_404(db, code)
    me = await _participant_or_404(db, room, user)
    if room.status != "drawn":
        raise HTTPException(status_code=409, detail="room_not_drawn")
    assignment = (
        await db.execute(
            select(Assignment).where(
                Assignment.room_id == room.id,
                Assignment.giver_participant_id == me.id,
            )
        )
    ).scalar_one_or_none()
    if assignment is None:
        raise HTTPException(status_code=409, detail="assignment_not_ready")
    rows = (
        await db.execute(
            select(Participant, User)
            .join(User, Participant.user_id == User.id)
            .where(Participant.id == assignment.receiver_participant_id)
        )
    ).first()
    receiver, receiver_user = rows
    wishlist = (
        await db.execute(
            select(WishlistItem)
            .where(
                WishlistItem.user_id == receiver.user_id,
                WishlistItem.room_id == room.id,
            )
            .order_by(WishlistItem.sort_order, WishlistItem.id)
        )
    ).scalars().all()
    # ZERO-LEAK: exact key set, built field-by-field. No santa identity ever
    # enters this payload — the caller is the santa, the card is the receiver.
    return {
        "role": "santa",
        "receiver": {
            "participant_id": str(receiver.id),
            "display_name": receiver.display_name_override or receiver_user.display_name,
            "avatar_url": receiver_user.avatar_url,
            "wishlist": [
                {
                    "title": item.title,
                    "url": item.url,
                    "price_rub": item.price_rub,
                    "comment": item.comment,
                }
                for item in wishlist
            ],
        },
    }


@router.patch("/rooms/{code}/my-status")
async def patch_my_status(
    code: str,
    body: GiftStatusUpdate,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_or_404(db, code)
    me = await _participant_or_404(db, room, user)
    if room.status != "drawn":
        raise HTTPException(status_code=409, detail="room_not_drawn")
    me.gift_status = body.gift_status
    await db.commit()
    return {"gift_status": me.gift_status}


@router.get("/rooms/{code}/director-matrix")
async def director_matrix(
    code: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    room = await _get_room_or_404(db, code)
    if room.draw_mode == "honest":
        # Spec mandate: honest mode leaks nothing to anyone, organizer included.
        raise HTTPException(status_code=403, detail="honest_mode")
    _require_organizer(room, user)
    if room.draw_mode == "cupid":
        raise HTTPException(status_code=403, detail="matrix_is_director_only")
    if room.status != "drawn":
        raise HTTPException(status_code=409, detail="room_not_drawn")
    rows = (
        await db.execute(
            select(Assignment, Participant, User)
            .join(Participant, Assignment.giver_participant_id == Participant.id)
            .join(User, Participant.user_id == User.id)
            .where(Assignment.room_id == room.id)
            .order_by(Assignment.id)
        )
    ).all()
    receiver_by_id = {
        p.id: (p, u)
        for p, u in await _participants_with_users(db, room.id)
    }
    pairs = []
    progress_bought = progress_gifted = 0
    for assignment, giver, giver_user in rows:
        receiver, receiver_user = receiver_by_id[assignment.receiver_participant_id]
        pairs.append(
            {
                "giver": {
                    "participant_id": str(giver.id),
                    "display_name": giver.display_name_override or giver_user.display_name,
                    "avatar_url": giver_user.avatar_url,
                },
                "receiver": {
                    "participant_id": str(receiver.id),
                    "display_name": receiver.display_name_override or receiver_user.display_name,
                    "avatar_url": receiver_user.avatar_url,
                },
                "gift_status": giver.gift_status,
            }
        )
        if giver.gift_status == "bought":
            progress_bought += 1
        elif giver.gift_status == "gifted":
            progress_gifted += 1
    return {
        "pairs": pairs,
        "progress": {
            "bought": progress_bought,
            "gifted": progress_gifted,
            "total": len(pairs),
        },
    }
