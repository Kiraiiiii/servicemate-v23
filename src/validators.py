"""Check model output in code before it is used (Task 2c): format first, then business rules.

Recovery ladder when a check fails:
  1. local repair (strip code fences, pull the JSON object out of extra text)
  2. one re-ask to the LLM with the exact error (done by nlu.parse_turn)
  3. ask the customer a clarifying question (done by the conversation manager)
"""
import json
import re
from datetime import date

from pydantic import ValidationError

from schemas import TurnParse
from tools import MAX_ADVANCE_DAYS, MAX_RENTAL_DAYS

REQUIRED_SLOTS = {
    "check_availability": ["city", "start_date", "end_date"],
    "book_car": ["city", "start_date", "end_date"],
    "cancel_booking": ["reservation_id"],
    "car_info": ["car_id"],
}
CITIES = {"Chennai", "Bengaluru", "Pune"}


def local_repair(text: str) -> str:
    """Rung 1: cheap fixes that need no extra LLM call."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)          # markdown fences
    first, last = text.find("{"), text.rfind("}")
    if first != -1 and last > first:
        text = text[first:last + 1]                               # drop chatter around the JSON
    return text


def check_format(text: str) -> tuple[TurnParse | None, str | None, bool]:
    """Returns (parsed, error, repaired_locally)."""
    for attempt, candidate in enumerate((text, local_repair(text))):
        try:
            return TurnParse.model_validate(json.loads(candidate)), None, attempt == 1
        except (json.JSONDecodeError, ValidationError) as e:
            error = f"{type(e).__name__}: {str(e)[:300]}"
    return None, error, False


def check_rules(parsed: TurnParse, session_date: str) -> list[str]:
    """Business-rule checks. Problems become clarifying questions, never tool calls."""
    problems = []
    today = date.fromisoformat(session_date)
    for req in parsed.requests:
        s = req.slots
        if s.city and s.city not in CITIES:
            problems.append(f"city '{s.city}' is not served (Chennai, Bengaluru, Pune)")
        dates = {}
        for name in ("start_date", "end_date"):
            value = getattr(s, name)
            if value:
                try:
                    dates[name] = date.fromisoformat(value)
                except ValueError:
                    problems.append(f"{name} '{value}' is not a valid date")
        if "start_date" in dates and dates["start_date"] < today:
            problems.append(f"start_date {dates['start_date']} is in the past")
        if len(dates) == 2 and dates["end_date"] <= dates["start_date"]:
            problems.append("end_date must be after start_date")
        if s.car_id and not re.fullmatch(r"C\d{2}", s.car_id):
            problems.append(f"car_id '{s.car_id}' looks wrong (expected like C07)")
        if s.reservation_id and not re.fullmatch(r"R\d{3,}", s.reservation_id):
            problems.append(f"reservation_id '{s.reservation_id}' looks wrong (expected like R101)")
    return problems


def missing_slots(parsed: TurnParse) -> list[str]:
    """Recomputed in code: we don't trust the model's own missing_slots list."""
    missing = []
    for req in parsed.requests:
        for slot in REQUIRED_SLOTS.get(req.intent, []):
            if not getattr(req.slots, slot):
                missing.append(f"{req.intent}.{slot}")
    return missing


NUMERIC_DATE = re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b")
LABEL = {"start_date": "pick-up date", "end_date": "return date"}


def _real(y: int, m: int, d: int) -> bool:
    try:
        date(y, m, d)
        return True
    except ValueError:
        return False


def impossible_dates(text: str) -> list[str]:
    """Dates typed like 17-15-2011 that exist neither as day-month nor month-day. Checked in code
    BEFORE the LLM, because the model silently 'repairs' them into a different real date."""
    return [f"'{m.group(0)}' is not a real date (day-month-year)" for m in NUMERIC_DATE.finditer(text)
            if not _real(int(m.group(3)), int(m.group(2)), int(m.group(1)))
            and not _real(int(m.group(3)), int(m.group(1)), int(m.group(2)))]


def check_dates(known: dict, new: dict, session_date: str) -> tuple[list[str], set[str]]:
    """Rules on the dates as they WILL be after this turn (earlier details + new ones).
    Returns (problems, slots to reject). Only newly given slots are rejected, so earlier
    details the customer already gave are kept."""
    merged = {**known, **new}
    today = date.fromisoformat(session_date)
    d = {}
    for k in ("start_date", "end_date"):
        try:
            if merged.get(k):
                d[k] = date.fromisoformat(merged[k])
        except ValueError:
            pass
    problems, blame = [], set()

    def flag(msg, *slots):
        problems.append(msg)
        blame.update([s for s in slots if s in new] or list(slots))

    for k, v in d.items():
        if v < today:
            flag(f"the {LABEL[k]} {v:%d %b %Y} is in the past", k)
    if "start_date" in d and (d["start_date"] - today).days > MAX_ADVANCE_DAYS:
        last = date.fromordinal(today.toordinal() + MAX_ADVANCE_DAYS)
        flag(f"bookings open at most {MAX_ADVANCE_DAYS} days ahead (until {last:%d %b %Y})", "start_date")
    if len(d) == 2 and not problems:
        days = (d["end_date"] - d["start_date"]).days
        culprit = "end_date" if "end_date" in new else "start_date"     # keep the pick-up date if we can
        if days <= 0:
            flag("the return date must be after the pick-up date", culprit)
        elif days > MAX_RENTAL_DAYS:
            flag(f"rentals are limited to {MAX_RENTAL_DAYS} days (that's {days} days)", culprit)
    return problems, blame
