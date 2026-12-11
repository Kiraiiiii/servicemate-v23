"""Tools ServiceMate can call. The LLM only proposes a call; execute() decides.

Every safety rule lives here, in code:
  1. input validation (formats, dates, business rules)
  2. ownership: a member only sees / changes their own bookings
  3. confirmation gate: data-changing tools need the customer's "yes" for this exact call
  4. idempotency: the same booking confirmed twice creates one reservation
  5. honest results: after a write, re-read the database and return what is really there
"""
import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime

from db import connect

MAX_RENTAL_DAYS = 30
MAX_ADVANCE_DAYS = 180        # bookings open at most ~6 months ahead
CAR_ID = re.compile(r"^C\d{2}$")
RES_ID = re.compile(r"^R\d{3,}$")
CITIES = {"Chennai", "Bengaluru", "Pune"}
CAR_TYPES = {"hatchback", "sedan", "SUV"}


class ToolError(Exception):
    """A structured error the agent can read and adapt to (not a crash)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message

    def as_dict(self) -> dict:
        return {"ok": False, "error": self.code, "message": self.message}


@dataclass
class ToolContext:
    """Who is asking and what they have confirmed. Built by the app, never by the LLM."""
    account_id: str
    member_id: str
    session_date: str                       # 'YYYY-MM-DD', the "today" of this session
    confirmed_action: dict | None = None    # {"tool": ..., "args": {...}} the customer said yes to
    conn: object = field(default=None, repr=False)

    def db(self):
        if self.conn is None:
            self.conn = connect()
        return self.conn


# ---------------------------------------------------------------- validation helpers
def _parse_date(value, name: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ToolError("INVALID_DATE", f"{name} must be a date like 2026-12-20, got '{value}'")


def _check_range(ctx: ToolContext, start_date, end_date) -> tuple[date, date]:
    start, end = _parse_date(start_date, "start_date"), _parse_date(end_date, "end_date")
    today = date.fromisoformat(ctx.session_date)
    if start < today:
        raise ToolError("DATE_IN_PAST", f"start_date {start} is before today ({today})")
    if (start - today).days > MAX_ADVANCE_DAYS:
        raise ToolError("TOO_FAR_AHEAD", f"bookings open at most {MAX_ADVANCE_DAYS} days ahead")
    if end <= start:
        raise ToolError("INVALID_RANGE", "end_date must be after start_date")
    if (end - start).days > MAX_RENTAL_DAYS:
        raise ToolError("TOO_LONG", f"rentals are limited to {MAX_RENTAL_DAYS} days")
    return start, end


def _require(args: dict, *names):
    missing = [n for n in names if not args.get(n)]
    if missing:
        raise ToolError("MISSING_ARGS", f"missing: {', '.join(missing)}")


def _car(ctx, car_id):
    if not CAR_ID.match(str(car_id)):
        raise ToolError("INVALID_CAR_ID", f"'{car_id}' is not a car ID like C07")
    row = ctx.db().execute("SELECT * FROM cars WHERE car_id = ?", (car_id,)).fetchone()
    if row is None:
        raise ToolError("NOT_FOUND", f"no car {car_id}")
    return row


def _is_free(ctx, car_id, start: date, end: date) -> bool:
    # Two bookings overlap if one starts before the other ends.
    clash = ctx.db().execute(
        """SELECT 1 FROM reservations
           WHERE car_id = ? AND status = 'booked' AND start_date < ? AND end_date > ?""",
        (car_id, end.isoformat(), start.isoformat())).fetchone()
    return clash is None


def _own_reservation(ctx, reservation_id):
    """Ownership check: another member's booking looks exactly like a missing one."""
    if not RES_ID.match(str(reservation_id)):
        raise ToolError("INVALID_RESERVATION_ID", f"'{reservation_id}' is not an ID like R101")
    row = ctx.db().execute(
        "SELECT * FROM reservations WHERE reservation_id = ? AND account_id = ? AND member_id = ?",
        (reservation_id, ctx.account_id, ctx.member_id)).fetchone()
    if row is None:
        raise ToolError("NOT_FOUND", f"no reservation {reservation_id} for you")
    return row


# ---------------------------------------------------------------- read-only tools
def check_availability(ctx, city, start_date, end_date, car_type=None):
    if city not in CITIES:
        raise ToolError("UNKNOWN_CITY", f"we operate in {', '.join(sorted(CITIES))}")
    if car_type and car_type not in CAR_TYPES:
        raise ToolError("UNKNOWN_CAR_TYPE", f"car_type must be one of {', '.join(sorted(CAR_TYPES))}")
    start, end = _check_range(ctx, start_date, end_date)
    days = (end - start).days
    sql, params = "SELECT * FROM cars WHERE city = ?", [city]
    if car_type:
        sql, params = sql + " AND car_type = ?", params + [car_type]
    cars = [dict(r) | {"total_price": r["daily_rate"] * days}
            for r in ctx.db().execute(sql + " ORDER BY daily_rate", params)
            if _is_free(ctx, r["car_id"], start, end)]
    return {"ok": True, "days": days, "available": cars}


def get_car_details(ctx, car_id):
    return {"ok": True, "car": dict(_car(ctx, car_id))}


def get_my_reservations(ctx, status=None):
    sql = "SELECT * FROM reservations WHERE account_id = ? AND member_id = ?"
    params = [ctx.account_id, ctx.member_id]
    if status:
        sql, params = sql + " AND status = ?", params + [status]
    rows = [dict(r) for r in ctx.db().execute(sql + " ORDER BY start_date", params)]
    for r in rows:
        r.pop("idempotency_key", None)          # internal detail, not for the LLM
    return {"ok": True, "reservations": rows}


# ---------------------------------------------------------------- data-changing tools
def _next_reservation_id(ctx) -> str:
    n = ctx.db().execute(
        "SELECT MAX(CAST(SUBSTR(reservation_id, 2) AS INTEGER)) FROM reservations").fetchone()[0]
    return f"R{(n or 100) + 1}"


def make_reservation(ctx, car_id, start_date, end_date):
    car = _car(ctx, car_id)
    start, end = _check_range(ctx, start_date, end_date)
    key = hashlib.sha256(f"{ctx.member_id}|{car_id}|{start}|{end}".encode()).hexdigest()[:16]

    existing = ctx.db().execute(
        "SELECT * FROM reservations WHERE idempotency_key = ?", (key,)).fetchone()
    if existing is not None:                    # same request again: return it, don't book twice
        return {"ok": True, "duplicate_prevented": True, "reservation": dict(existing)}

    if not _is_free(ctx, car_id, start, end):
        raise ToolError("CAR_NOT_AVAILABLE", f"{car_id} is already booked for those dates")

    res_id = _next_reservation_id(ctx)
    total = car["daily_rate"] * (end - start).days
    with ctx.db():                              # transaction: all or nothing
        ctx.db().execute(
            "INSERT INTO reservations VALUES (?,?,?,?,?,?,?,?,?,?)",
            (res_id, car_id, ctx.account_id, ctx.member_id, start.isoformat(), end.isoformat(),
             total, "booked", key, datetime.now().isoformat(timespec="seconds")))
    saved = ctx.db().execute(                   # honest result: re-read what was stored
        "SELECT * FROM reservations WHERE reservation_id = ?", (res_id,)).fetchone()
    return {"ok": True, "duplicate_prevented": False, "reservation": dict(saved)}


def cancel_reservation(ctx, reservation_id):
    row = _own_reservation(ctx, reservation_id)
    if row["status"] == "cancelled":
        return {"ok": True, "already_cancelled": True, "reservation": dict(row)}
    if date.fromisoformat(row["start_date"]) <= date.fromisoformat(ctx.session_date):
        raise ToolError("ALREADY_STARTED", "a rental that has started can't be cancelled here")
    with ctx.db():
        # free the idempotency key so the same car/dates can be booked again later
        ctx.db().execute(
            """UPDATE reservations SET status = 'cancelled',
                      idempotency_key = idempotency_key || '-x-' || reservation_id
               WHERE reservation_id = ?""", (reservation_id,))
    saved = ctx.db().execute(
        "SELECT * FROM reservations WHERE reservation_id = ?", (reservation_id,)).fetchone()
    return {"ok": True, "already_cancelled": False, "reservation": dict(saved)}


# ---------------------------------------------------------------- registry + executor
TOOLS = {
    "check_availability": (check_availability, False),
    "get_car_details": (get_car_details, False),
    "get_my_reservations": (get_my_reservations, False),
    "make_reservation": (make_reservation, True),     # True = changes data
    "cancel_reservation": (cancel_reservation, True),
}

# What the LLM sees (JSON-schema style). Keep descriptions short: they cost tokens every call.
TOOL_SCHEMAS = [
    {"name": "check_availability",
     "description": "List cars free for the whole date range, cheapest first, with total price.",
     "parameters": {"type": "object", "required": ["city", "start_date", "end_date"], "properties": {
         "city": {"type": "string", "enum": sorted(CITIES)},
         "start_date": {"type": "string", "description": "YYYY-MM-DD pick-up"},
         "end_date": {"type": "string", "description": "YYYY-MM-DD return"},
         "car_type": {"type": "string", "enum": sorted(CAR_TYPES)}}}},
    {"name": "get_car_details", "description": "Details of one car.",
     "parameters": {"type": "object", "required": ["car_id"],
                    "properties": {"car_id": {"type": "string", "description": "like C07"}}}},
    {"name": "get_my_reservations", "description": "The current customer's own bookings.",
     "parameters": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["booked", "cancelled"]}}}},
    {"name": "make_reservation",
     "description": "Book a car. Only after the customer confirmed car, dates and price.",
     "parameters": {"type": "object", "required": ["car_id", "start_date", "end_date"], "properties": {
         "car_id": {"type": "string"}, "start_date": {"type": "string"}, "end_date": {"type": "string"}}}},
    {"name": "cancel_reservation",
     "description": "Cancel one of the customer's own bookings. Only after they confirmed.",
     "parameters": {"type": "object", "required": ["reservation_id"],
                    "properties": {"reservation_id": {"type": "string", "description": "like R101"}}}},
]


def is_mutating(name: str) -> bool:
    return TOOLS.get(name, (None, False))[1]


def precheck(name: str, args: dict, ctx: ToolContext) -> dict:
    """Dry run of a data-changing call: the same rules, nothing written. Used BEFORE asking the
    customer to confirm, so we never ask "yes/no?" for something that is bound to fail."""
    args = dict(args or {})
    schema = next((s for s in TOOL_SCHEMAS if s["name"] == name), None)
    try:
        if schema is None:
            raise ToolError("UNKNOWN_TOOL", f"no tool named {name}")
        extra = set(args) - set(schema["parameters"]["properties"])
        if extra:
            raise ToolError("UNEXPECTED_ARGS", f"unexpected: {', '.join(sorted(extra))}")
        _require(args, *schema["parameters"].get("required", []))
        if name == "make_reservation":
            _car(ctx, args["car_id"])
            start, end = _check_range(ctx, args["start_date"], args["end_date"])
            key = hashlib.sha256(f"{ctx.member_id}|{args['car_id']}|{start}|{end}".encode()).hexdigest()[:16]
            mine = ctx.db().execute("SELECT reservation_id FROM reservations WHERE idempotency_key = ?",
                                    (key,)).fetchone()
            if mine is not None:
                raise ToolError("ALREADY_BOOKED_BY_YOU", f"you already have this booking ({mine[0]})")
            if not _is_free(ctx, args["car_id"], start, end):
                raise ToolError("CAR_NOT_AVAILABLE", f"{args['car_id']} is already booked for those dates")
        elif name == "cancel_reservation":
            row = _own_reservation(ctx, args["reservation_id"])
            if row["status"] == "cancelled":
                raise ToolError("ALREADY_CANCELLED", f"{args['reservation_id']} is already cancelled")
            if date.fromisoformat(row["start_date"]) <= date.fromisoformat(ctx.session_date):
                raise ToolError("ALREADY_STARTED", "a rental that has started can't be cancelled here")
        return {"ok": True}
    except ToolError as e:
        return e.as_dict()


def execute(name: str, args: dict, ctx: ToolContext) -> dict:
    """Run one proposed tool call safely. Always returns a dict; never raises to the caller."""
    if name not in TOOLS:
        return ToolError("UNKNOWN_TOOL", f"no tool named {name}").as_dict()
    fn, mutating = TOOLS[name]
    args = dict(args or {})
    schema = next(s for s in TOOL_SCHEMAS if s["name"] == name)
    allowed = set(schema["parameters"]["properties"])
    try:
        extra = set(args) - allowed
        if extra:
            raise ToolError("UNEXPECTED_ARGS", f"unexpected: {', '.join(sorted(extra))}")
        _require(args, *schema["parameters"].get("required", []))
        if mutating and ctx.confirmed_action != {"tool": name, "args": args}:
            raise ToolError("NEEDS_CONFIRMATION", "ask the customer to confirm this exact action first")
        return fn(ctx, **args)
    except ToolError as e:
        return e.as_dict()
    except Exception as e:                      # DB failures etc.: report honestly, never invent
        return ToolError("INTERNAL_ERROR", f"{type(e).__name__}: {e}").as_dict()
