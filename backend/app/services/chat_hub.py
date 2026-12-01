"""Real-time chat transport: Redis Pub/Sub channel helpers.

Event flow: REST/WS handlers publish ONE event per chat thread to the channel
`chat:thread:<thread_id>`; every connected WS for that thread runs a
per-connection pump (subscribed to the channel on connect) that bridges
channel messages to its socket. The published `new_message` payload carries
both per-recipient serializations under `views: {"santa": ..., "giftee": ...}`,
computed at publish time with DB access; each pump forwards ONLY
`views[my_role]` to its socket, so a recipient never receives the other view.
Redis-side storage of the combined payload is server-internal state — it is
never forwarded verbatim.

The redis client comes exclusively from `app.core.redis.get_redis` (the same
injectable accessor the REST deps use), so tests can override it with
fakeredis and the WS endpoints share the overridden instance.
"""

import json
import uuid

from redis.asyncio import Redis

CHANNEL_PREFIX = "chat:thread:"


def channel(thread_id: uuid.UUID) -> str:
    return f"{CHANNEL_PREFIX}{thread_id}"


async def publish(redis: Redis, thread_id: uuid.UUID, payload: dict) -> None:
    await redis.publish(channel(thread_id), json.dumps(payload))


async def subscribe(redis: Redis, thread_id: uuid.UUID) -> object:
    """Return a subscribed PubSub object for the thread channel.

    The caller owns its lifecycle: pump from it, then `await pubsub.aclose()`.
    """
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel(thread_id))
    return pubsub
