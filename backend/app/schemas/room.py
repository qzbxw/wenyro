"""Request schemas for the rooms stage (Stage 05).

Responses are deliberately hand-built dicts in app/api/v1/rooms.py (field-by-field,
never ORM dumps) so the ZERO-LEAK rule for honest-mode santa identity is enforced
structurally, not by filtering.
"""

from uuid import UUID

from pydantic import BaseModel, Field, model_validator


class RoomCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = None
    budget_min: int | None = Field(default=None, ge=0)
    budget_max: int | None = Field(default=None, ge=0)
    draw_mode: str = Field(default="honest", pattern="^(honest|cupid|director)$")
    no_mutual_pairs: bool = True
    theme_preset: str = Field(default="midnight_velvet", max_length=64)
    plan_code: str = "free"  # validated in the endpoint: paid plans -> 402 (Stage 11)

    @model_validator(mode="after")
    def budget_range(self) -> "RoomCreate":
        if (
            self.budget_min is not None
            and self.budget_max is not None
            and self.budget_min > self.budget_max
        ):
            raise ValueError("budget_min must be <= budget_max")
        return self


class ConstraintCreate(BaseModel):
    constraint_type: str = Field(pattern="^(force|exclude)$")
    giver_participant_id: UUID
    receiver_participant_id: UUID


class GiftStatusUpdate(BaseModel):
    gift_status: str = Field(pattern="^(pending|bought|gifted)$")
