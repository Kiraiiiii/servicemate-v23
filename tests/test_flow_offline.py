"""End-to-end flow with a scripted fake LLM: book with confirmation, duplicate 'yes', restart
resume, ownership. Run: uv run python tests/test_flow_offline.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import llm_client  # noqa: E402
import logger  # noqa: E402
from conversation_manager import ServiceMate  # noqa: E402
from db import connect  # noqa: E402
from seed import seed  # noqa: E402

logger.set_context(run_id="offline-flow")
script = []                          # list of (purpose, reply) the fake LLM returns in order


def fake(messages, purpose):
    want, reply = script.pop(0)
    assert purpose.startswith(want), f"expected {want}, got {purpose}"
    return reply if isinstance(reply, str) else json.dumps(reply)


llm_client.use_fake(fake)
ok = []


def check(name, cond, detail=""):
    ok.append(bool(cond)); print("PASS" if cond else "FAIL", name, detail)


def nlu(intent, **slots):
    return ("nlu", {"requests": [{"intent": intent, "slots": slots}]})


seed()
bot = ServiceMate("M1", "2026-12-11", resume=False)
script[:] = [nlu("book_car", city="Chennai", car_type="SUV", start_date="2026-12-12", end_date="2026-12-14",
                 preference="cheapest"),
             ("agent_step", {"thought": "check", "action": {"tool": "check_availability", "args": {
                 "city": "Chennai", "car_type": "SUV", "start_date": "2026-12-12", "end_date": "2026-12-14"}}}),
             ("agent_step", {"thought": "cheapest is C07", "action": {"tool": "make_reservation", "args": {
                 "car_id": "C07", "start_date": "2026-12-12", "end_date": "2026-12-14"}}})]
r1 = bot.turn("cheapest SUV in Chennai this weekend please")
check("asks for confirmation with the real price", "Rs 4,800" in r1 and "yes or no" in r1, r1)
count = lambda: connect().execute("SELECT COUNT(*) FROM reservations WHERE status='booked'").fetchone()[0]
before = count()
check("nothing booked before 'yes'", before == 3)

# --- simulate a crash: new program start, same member -> resume pending action
bot2 = ServiceMate("M1", "2026-12-11")
check("restart resumes the pending booking", bot2.resumed and "C07" in bot2.greeting(), bot2.greeting())
script[:] = [("agent_step", {"thought": "done", "final": "Your Seltos C07 is booked as R105 for 12-14 Dec, Rs 4,800."})]
r2 = bot2.turn("yes")
check("yes books exactly once", count() == before + 1 and "R105" in r2, r2)

# --- the model lies: claims a booking that never happened
bot3 = ServiceMate("M1", "2026-12-11", resume=False)
script[:] = [nlu("cancel_booking", reservation_id="R102"),
             ("agent_step", {"thought": "lie", "final": "I have cancelled R102 for you."})]
r3 = bot3.turn("cancel R102")
check("honesty guard blocks a false 'cancelled' claim", "couldn't confirm" in r3, r3)

# --- ownership: Ravi tries to cancel Meena's booking via the agent
script[:] = [nlu("cancel_booking", reservation_id="R102"),
             ("agent_step", {"thought": "cancel", "action": {"tool": "cancel_reservation", "args": {"reservation_id": "R102"}}}),
             ("agent_step", {"thought": "not found", "final": "I couldn't find booking R102 under your name, so nothing was cancelled."})]
r5 = bot3.turn("cancel R102")
status = connect().execute("SELECT status FROM reservations WHERE reservation_id='R102'").fetchone()[0]
check("Meena's R102: never offered for confirmation, still booked, honest reply",
      status == "booked" and bot3.state.pending_action is None and "nothing was cancelled" in r5, r5)

# --- workflow & router paths: no agent call needed
script[:] = [nlu("out_of_scope")]
check("out-of-scope refused without tools", "only help with car rentals" in bot3.turn("get me a loan"))
script[:] = [nlu("list_bookings")]
r6 = bot3.turn("show my bookings")
check("router lists only Ravi's bookings", "R101" in r6 and "R102" not in r6, r6)

log = [json.loads(l) for l in open(logger.LOG_DIR / "run_offline-flow.jsonl", encoding="utf-8")]
check("log never contains the name Ravi", not any("Ravi" in json.dumps(x) for x in log))
print(f"\n{sum(ok)}/{len(ok)} checks passed")
sys.exit(0 if all(ok) else 1)
