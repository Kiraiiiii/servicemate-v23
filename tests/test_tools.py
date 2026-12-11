"""Checks for the tool safety rules (Task 3a). Run: uv run python tests/test_tools.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from seed import seed  # noqa: E402
from tools import ToolContext, execute  # noqa: E402

TODAY = "2026-12-11"
results = []


def check(name, condition, detail=""):
    results.append(condition)
    print(f"{'PASS' if condition else 'FAIL'}  {name}  {detail}")


seed()
ravi = ToolContext("A1", "M1", TODAY)
meena = ToolContext("A1", "M2", TODAY)

r = execute("check_availability", {"city": "Chennai", "car_type": "SUV",
                                   "start_date": "2026-12-20", "end_date": "2026-12-22"}, ravi)
ids = [c["car_id"] for c in r["available"]]
check("availability excludes the booked SUV C05", r["ok"] and "C05" not in ids, ids)
check("availability is cheapest first", ids[0] == "C07", ids)

r = execute("get_my_reservations", {}, ravi)
mine = [x["reservation_id"] for x in r["reservations"]]
check("Ravi sees only his own bookings", mine == ["R104", "R101"] or set(mine) == {"R101", "R104"}, mine)

booking = {"car_id": "C07", "start_date": "2026-12-20", "end_date": "2026-12-22"}
r = execute("make_reservation", booking, ravi)
check("booking without confirmation is blocked", r.get("error") == "NEEDS_CONFIRMATION")

ravi.confirmed_action = {"tool": "make_reservation", "args": booking}
first = execute("make_reservation", booking, ravi)
second = execute("make_reservation", booking, ravi)
check("confirmed booking succeeds", first["ok"], first.get("reservation", {}).get("reservation_id"))
check("repeating it does not book twice",
      second.get("duplicate_prevented") and
      second["reservation"]["reservation_id"] == first["reservation"]["reservation_id"])

meena.confirmed_action = {"tool": "make_reservation", "args": booking}
r = execute("make_reservation", booking, meena)
check("same car, same dates for another member -> not available", r.get("error") == "CAR_NOT_AVAILABLE")

ravi.confirmed_action = {"tool": "cancel_reservation", "args": {"reservation_id": "R102"}}
r = execute("cancel_reservation", {"reservation_id": "R102"}, ravi)
check("Ravi cannot cancel Meena's R102 (looks not found)", r.get("error") == "NOT_FOUND")

past = {"car_id": "C01", "start_date": "2026-12-01", "end_date": "2026-12-03"}
ravi.confirmed_action = {"tool": "make_reservation", "args": past}
r = execute("make_reservation", past, ravi)
check("past dates are refused", r.get("error") == "DATE_IN_PAST")

r = execute("check_availability", {"city": "Mumbai", "start_date": "2026-12-20", "end_date": "2026-12-21"}, ravi)
check("unknown city is refused", r.get("error") == "UNKNOWN_CITY")

r = execute("make_reservation", {"car_id": "C07", "start_date": "2026-12-20", "end_date": "2026-12-22",
                                 "discount": "100%"}, ravi)
check("unexpected arguments are refused", r.get("error") == "UNEXPECTED_ARGS")

res_id = first["reservation"]["reservation_id"]
ravi.confirmed_action = {"tool": "cancel_reservation", "args": {"reservation_id": res_id}}
r = execute("cancel_reservation", {"reservation_id": res_id}, ravi)
check("Ravi can cancel his own booking", r["ok"] and r["reservation"]["status"] == "cancelled")

ravi.confirmed_action = {"tool": "make_reservation", "args": booking}
r = execute("make_reservation", booking, ravi)
check("after cancelling, the same car/dates can be booked again",
      r["ok"] and not r["duplicate_prevented"], r.get("reservation", {}).get("reservation_id"))

far = {"city": "Chennai", "start_date": "2035-12-20", "end_date": "2035-12-23"}
check("bookings more than 180 days ahead are refused",
      execute("check_availability", far, ravi).get("error") == "TOO_FAR_AHEAD")

print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
