"""rooms, participants, draw_constraints, assignments tables.

ondelete map (documented, consistent):
- rooms.organizer_id -> users.id RESTRICT (spec mandate; never cascade-delete a user's rooms).
- participants, draw_constraints, assignments are room children -> room deletion
  cascades the whole game state (room_id and participant FKs CASCADE).
- orders keep room/user references RESTRICT: financial records must not vanish
  when a room or user is deleted (see billing.py).
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin, plan_code_check

room_draw_mode = Enum("honest", "cupid", "director", name="room_draw_mode")
room_status = Enum("lobby", "drawn", "finished", name="room_status")
participant_gift_status = Enum(
    "pending", "bought", "gifted", name="participant_gift_status"
)
draw_constraint_type = Enum("force", "exclude", name="draw_constraint_type")


class Room(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "rooms"
    __table_args__ = (
        CheckConstraint(plan_code_check("rooms"), name="ck_rooms_plan_code"),
    )

    code: Mapped[str] = mapped_column(String(12), unique=True)
    title: Mapped[str] = mapped_column(String(200))
    description: Mapped[str | None] = mapped_column(Text)
    organizer_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT"), index=True
    )
    budget_min: Mapped[int | None] = mapped_column(Integer)
    budget_max: Mapped[int | None] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(3), default="RUB", server_default="RUB")
    draw_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    exchange_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    draw_mode: Mapped[str] = mapped_column(room_draw_mode)
    status: Mapped[str] = mapped_column(room_status, default="lobby")
    plan_code: Mapped[str] = mapped_column(String(32), default="free", server_default="free")
    max_participants: Mapped[int] = mapped_column(Integer, default=10, server_default="10")
    theme_preset: Mapped[str] = mapped_column(
        String(64), default="midnight_velvet", server_default="midnight_velvet"
    )
    no_mutual_pairs: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )
    custom_logo_url: Mapped[str | None] = mapped_column(String(512))


class Participant(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "participants"
    __table_args__ = (
        UniqueConstraint("room_id", "user_id", name="uq_participants_room_user"),
    )

    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    display_name_override: Mapped[str | None] = mapped_column(String(120))
    wishlist_note: Mapped[str | None] = mapped_column(Text)
    gift_status: Mapped[str] = mapped_column(
        participant_gift_status, default="pending"
    )
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class DrawConstraint(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "draw_constraints"
    __table_args__ = (
        UniqueConstraint(
            "room_id",
            "giver_participant_id",
            "receiver_participant_id",
            name="uq_draw_constraints_room_giver_receiver",
        ),
    )

    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.id", ondelete="CASCADE"), index=True
    )
    giver_participant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("participants.id", ondelete="CASCADE")
    )
    receiver_participant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("participants.id", ondelete="CASCADE")
    )
    constraint_type: Mapped[str] = mapped_column(draw_constraint_type)


class Assignment(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "assignments"

    room_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("rooms.id", ondelete="CASCADE"), index=True
    )
    giver_participant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("participants.id", ondelete="CASCADE"), unique=True
    )
    receiver_participant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("participants.id", ondelete="CASCADE"), unique=True
    )
