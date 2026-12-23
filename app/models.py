"""The shapes of data the AI must return. Pydantic rejects anything else."""
from typing import Literal

from pydantic import BaseModel, Field

from app.parse import FEATURES

Feature = Literal["near_school", "near_metro", "near_hospital", "near_park", "near_market", "parking", "lift",
                  "power_backup", "gated_society", "furnished", "ready_to_move", "balcony", "pet_friendly"]
assert set(Feature.__args__) == set(FEATURES)   # the two lists must stay the same


# ---------- what the buyer wants ----------

class MustHave(BaseModel):
    """A house that breaks any of these is dropped."""
    city: str | None = None
    localities: list[str] = Field(default=[], description="Any one of these is fine")
    bhk: list[float] = Field(default=[], description="Any one of these is fine")
    max_price_inr: int | None = Field(None, gt=0, description="In rupees. 90 lakh = 9000000")
    min_price_inr: int | None = Field(None, gt=0)
    min_area_sqft: float | None = Field(None, gt=0)
    not_ground_floor: bool = False
    min_floor: int | None = Field(None, ge=0)
    max_floor: int | None = Field(None, ge=0)
    features: list[Feature] = Field(default=[], description="Only features the buyer says are compulsory")


class NiceToHave(BaseModel):
    """These change the order of results, never what is allowed."""
    features: list[Feature] = []
    wishes: list[str] = Field(default=[], description="Vague wishes in the buyer's words, like 'peaceful area'")


class Intent(BaseModel):
    must_have: MustHave = MustHave()
    nice_to_have: NiceToHave = NiceToHave()
    any_budget: bool = Field(False, description="True only if the buyer says budget does not matter")
    missing_info: list[Literal["city", "budget"]] = []


# ---------- what the AI claims a text says ----------

class Claim(BaseModel):
    field: Literal["city", "locality", "building", "unit", "bhk", "area_sqft", "price_inr", "floor", "available",
                   "near_school", "near_metro", "near_hospital", "near_park", "near_market", "parking", "lift",
                   "power_backup", "gated_society", "furnished", "ready_to_move", "balcony", "pet_friendly"]
    value: str | float | bool
    quote: str = Field(description="Exact words copied from the text that prove the value")


class HouseClaim(BaseModel):
    document: int = Field(description="Number of the document this house is in")
    block: str = Field(description="The exact part of the document that is about this one house")
    claims: list[Claim]


class HouseClaims(BaseModel):
    houses: list[HouseClaim] = []


class AnswerClaim(BaseModel):
    question_no: int
    field: str
    value: str | float | bool
    quote: str = Field(description="Exact words copied from the broker's answer to that question")


class AnswerClaims(BaseModel):
    answers: list[AnswerClaim] = []
