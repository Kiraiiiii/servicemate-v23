"""Structured output for one user turn (Task 2b). The LLM must return JSON matching TurnParse."""
from typing import Literal

from pydantic import BaseModel, Field

Intent = Literal["check_availability", "book_car", "cancel_booking", "list_bookings", "car_info",
                 "faq", "memory_query", "forget", "account_members", "smalltalk", "out_of_scope"]


class Slots(BaseModel):
    city: str | None = None
    car_type: Literal["hatchback", "sedan", "SUV"] | None = None
    transmission: Literal["manual", "automatic"] | None = None
    start_date: str | None = None          # YYYY-MM-DD, already resolved from "next Friday" etc.
    end_date: str | None = None
    car_id: str | None = None
    reservation_id: str | None = None
    preference: Literal["cheapest", "most_expensive"] | None = None
    question: str | None = None            # for faq / memory_query / forget (what to forget)


class Request(BaseModel):
    intent: Intent
    slots: Slots = Field(default_factory=Slots)


class MemoryCandidate(BaseModel):
    key: str                               # e.g. preferred_car_type, usual_city, address
    value: str
    scope_hint: Literal["member", "account"] = "member"


class TurnParse(BaseModel):
    requests: list[Request] = Field(min_length=1)
    missing_slots: list[str] = Field(default_factory=list)
    confirmation: Literal["yes", "no"] | None = None
    memory_candidates: list[MemoryCandidate] = Field(default_factory=list)
    out_of_scope: bool = False
