"""Unified notifier + hourly paid-room reminder job (Stage 09).

`notify_user` is the single dispatch point for user notifications: it sends
to Telegram (when the user has a bound `telegram_id` and the bot is enabled,
via the Stage 08 bot client — no second client) and to every active Browser
Web Push subscription via pywebpush. Best-effort by design: a failure in one
leg never raises out and never affects the other leg.

Web Push leg:
- Skipped entirely when VAPID keys are unset (`vapid_public_key`/`vapid_private_key`
  empty) — the app answers GET /push/vapid-key with "" and the frontend shows
  the push-disabled state.
- pywebpush's `webpush` is a blocking HTTPS POST, so each subscription is sent
  from a thread (`asyncio.to_thread`); a hung push service can therefore not
  stall the event loop (each thread is also bounded by the request timeout
  passed to pywebpush).
- An HTTP 410 Gone (`WebPushException` whose response status is 410) means the
  subscription is expired: the row is DELETED (`push_removed`). Any other
  error is logged and the subscription is kept.
- pywebpush 2.x API note: the brief's `vapid_public_key`/`vapid_subject`
  kwargs do not exist — the public key is derived internally from the private
  key, and the subject is passed as `vapid_claims={"sub": ...}`.

Reminder job (`send_paid_room_reminders`, hourly via APScheduler):
- Paid rooms (plan_code != 'free') only.
- Wishlist window: draw_date within the next 24h and the room still in
  'lobby' -> remind participants who have ZERO wishlist_items in that room.
- Gift window: exchange_date within the next 48h and the room already 'drawn'
  -> remind givers whose participant `gift_status` is still 'pending'.
- Dedup across hourly runs: Redis key `remind:<room_id>:<user_id>:<kind>`
  SET NX EX <seconds until the event> — at most one reminder per event per
  user. Redis unavailable -> the reminder is skipped (logged), never crashes.
- `notify_user` itself no-ops per leg, so the job is scheduled unconditionally
  (bot/push disabled just means the legs skip).
"""

import asyncio
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

from pywebpush import WebPushException, webpush
from sqlalchemy import delete, exists, select

from app.bot.dispatcher import bot_enabled, get_bot
from app.core.config import get_settings
from app.core.database import async_session_factory
from app.core.redis import get_redis
from app.models.room import Assignment, Participant, Room
from app.models.user import PushSubscription, User
from app.models.wishlist import WishlistItem

logger = logging.getLogger(__name__)

# Same cap as the Stage 08 chat-bridge notification: a hung Telegram call is
# capped so the reminder job / caller is never stalled.
NOTIFY_TIMEOUT_SECONDS = 10.0
MAX_NOTIFICATION_LEN = 3000  # Telegram message limit (matches chat_bridge)

PUSH_REQUEST_TIMEOUT = 10.0  # per-subscription push POST timeout (seconds)

WISHLIST_WINDOW = timedelta(hours=24)
GIFT_WINDOW = timedelta(hours=48)

REMINDER_WISHLIST_TITLE = "Заполни вишлист"
REMINDER_GIFT_TITLE = "Не забудь купить подарок"

_scheduler = None  # AsyncIOScheduler, started from the app lifespan


def push_configured() -> bool:
    settings = get_settings()
    return bool(
        settings.vapid_public_key and settings.vapid_private_key.get_secret_value()
    )


async def _send_telegram(user: User, title: str, body: str) -> bool | None:
    """Best-effort Telegram leg; None when not applicable, True/False after."""
    if user.telegram_id is None or not bot_enabled():
        return None
    text = f"{title}\n{body}"[:MAX_NOTIFICATION_LEN]
    try:
        await asyncio.wait_for(
            get_bot().send_message(chat_id=user.telegram_id, text=text),
            NOTIFY_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        logger.warning("telegram notify timed out for user %s", user.id)
        return False
    except Exception:
        logger.exception("telegram notify failed for user %s", user.id)
        return False
    return True


async def _send_push(
    db, user_id: uuid.UUID, payload: dict
) -> tuple[int, int]:
    """Send the payload to every active subscription; returns (sent, removed).

    Never raises: 410 rows are deleted here, other failures are logged and
    kept for the next attempt.
    """
    settings = get_settings()
    if not push_configured():
        return 0, 0
    data = json.dumps(payload, ensure_ascii=False)
    rows = (
        (
            await db.execute(
                select(PushSubscription).where(PushSubscription.user_id == user_id)
            )
        )
        .scalars()
        .all()
    )
    sent = 0
    removed = 0
    for row in rows:
        try:
            await asyncio.to_thread(
                webpush,
                subscription_info={
                    "endpoint": row.endpoint,
                    "keys": {"p256dh": row.p256dh, "auth": row.auth},
                },
                data=data,
                vapid_private_key=settings.vapid_private_key.get_secret_value(),
                vapid_claims={"sub": settings.vapid_subject},
                timeout=PUSH_REQUEST_TIMEOUT,
            )
            sent += 1
        except WebPushException as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 410:
                await db.execute(delete(PushSubscription).where(
                    PushSubscription.id == row.id
                ))
                removed += 1
            else:
                logger.warning(
                    "web push failed (%s) for subscription %s; kept", status, row.id
                )
        except Exception:
            # Network/encoding errors: keep the subscription for a retry later.
            logger.exception("web push failed for subscription %s; kept", row.id)
    if removed:
        await db.commit()
    return sent, removed


async def notify_user(
    db, user_id: uuid.UUID, title: str, body: str, url: str = "/"
) -> dict:
    """Unified notification dispatcher: Telegram + Browser Web Push.

    Returns `{"telegram": bool | None, "push_sent": n, "push_removed": n}`;
    `telegram` is None when the leg was not applicable (no bound telegram_id
    or bot disabled), bool otherwise. Never raises.
    """
    result: dict = {"telegram": None, "push_sent": 0, "push_removed": 0}
    try:
        user = await db.get(User, user_id)
        if user is None:
            return result
        result["telegram"] = await _send_telegram(user, title, body)
        result["push_sent"], result["push_removed"] = await _send_push(
            db, user_id, {"title": title, "body": body, "url": url}
        )
    except Exception:
        logger.exception("notify_user failed for user %s", user_id)
    return result


def _redis_claim_key(room_id: uuid.UUID, user_id: uuid.UUID, kind: str) -> str:
    return f"remind:{room_id}:{user_id}:{kind}"


async def _redis_claim(room_id: uuid.UUID, user_id: uuid.UUID, kind: str, ttl: int) -> bool:
    """One-shot dedup mark: True when claimed (first run), False otherwise.

    Redis unavailable -> False (the reminder is skipped; never crashes).
    """
    try:
        stored = await get_redis().set(
            _redis_claim_key(room_id, user_id, kind), 1, nx=True, ex=max(ttl, 1)
        )
        return bool(stored)
    except Exception:
        logger.warning(
            "reminder dedup unavailable; skipping %s/%s/%s", room_id, user_id, kind
        )
        return False


async def send_paid_room_reminders(now: datetime | None = None) -> None:
    """Hourly reminders for paid rooms (never raises).

    1. Wishlist: draw_date within 24h, room in lobby -> participants without
       any wishlist_items in that room ("Заполни вишлист", url /r/<code>).
    2. Gift: exchange_date within 48h, room drawn -> givers whose participant
       gift_status is 'pending' ("Не забудь купить подарок", url /r/<code>).
    Dedup: `remind:<room>:<user>:<kind>` SET NX EX <time left>, so each user
    gets at most one reminder per event.
    """
    now = now or datetime.now(UTC)
    try:
        async with async_session_factory() as db:
            await _wishlist_reminders(db, now)
            await _gift_reminders(db, now)
    except Exception:
        logger.exception("paid-room reminder job failed")


async def _wishlist_reminders(db, now: datetime) -> None:
    window_end = now + WISHLIST_WINDOW
    rooms = (
        (
            await db.execute(
                select(Room).where(
                    Room.plan_code != "free",
                    Room.draw_date.is_not(None),
                    Room.status == "lobby",
                    now < Room.draw_date,
                    Room.draw_date <= window_end,
                )
            )
        )
        .scalars()
        .all()
    )
    for room in rooms:
        no_wishlist = (
            await db.execute(
                select(Participant).where(
                    Participant.room_id == room.id,
                    ~exists(
                        select(WishlistItem.id).where(
                            WishlistItem.user_id == Participant.user_id,
                            WishlistItem.room_id == room.id,
                        )
                    ),
                )
            )
        ).scalars().all()
        ttl = int((room.draw_date - now).total_seconds())
        for participant in no_wishlist:
            if not await _redis_claim(room.id, participant.user_id, "wishlist", ttl):
                continue
            await notify_user(
                db,
                participant.user_id,
                REMINDER_WISHLIST_TITLE,
                f"Жеребьёвка в комнате «{room.title}» уже скоро, а твой вишлист "
                f"пуст. Успей заполнить его до жеребьёвки!",
                f"/r/{room.code}",
            )


async def _gift_reminders(db, now: datetime) -> None:
    window_end = now + GIFT_WINDOW
    rooms = (
        (
            await db.execute(
                select(Room).where(
                    Room.plan_code != "free",
                    Room.exchange_date.is_not(None),
                    Room.status == "drawn",
                    now < Room.exchange_date,
                    Room.exchange_date <= window_end,
                )
            )
        )
        .scalars()
        .all()
    )
    for room in rooms:
        givers = (
            await db.execute(
                select(Participant)
                .join(
                    Assignment,
                    Assignment.giver_participant_id == Participant.id,
                )
                .where(
                    Assignment.room_id == room.id,
                    Participant.gift_status == "pending",
                )
            )
        ).scalars().all()
        ttl = int((room.exchange_date - now).total_seconds())
        for giver in givers:
            if not await _redis_claim(room.id, giver.user_id, "gift", ttl):
                continue
            await notify_user(
                db,
                giver.user_id,
                REMINDER_GIFT_TITLE,
                f"Обмен подарками в комнате «{room.title}» на носу, а подарок "
                f"всё ещё не отмечен купленным. Не забудь!",
                f"/r/{room.code}",
            )


def start_scheduler() -> None:
    """Start the hourly reminder scheduler (called from the app lifespan).

    The job is scheduled unconditionally: when the bot/push/VAPID are not
    configured, notify_user simply no-ops per leg.
    """
    global _scheduler
    if _scheduler is not None:
        return
    from apscheduler.schedulers.asyncio import AsyncIOScheduler

    scheduler = AsyncIOScheduler(timezone="UTC")
    scheduler.add_job(
        send_paid_room_reminders,
        trigger="interval",
        hours=1,
        id="paid_room_reminders",
        replace_existing=True,
    )
    scheduler.start()
    _scheduler = scheduler
    logger.info("reminder scheduler started (hourly)")


async def stop_scheduler() -> None:
    """Clean shutdown of the scheduler (called from the app lifespan)."""
    global _scheduler
    if _scheduler is None:
        return
    scheduler, _scheduler = _scheduler, None
    try:
        scheduler.shutdown(wait=False)
    except Exception:
        logger.warning("scheduler shutdown failed", exc_info=True)
