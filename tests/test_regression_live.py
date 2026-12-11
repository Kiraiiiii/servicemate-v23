"""Regression test for the failures found in the first live chat (11 Dec, logs/run_dev.jsonl).

The fake LLM replays what gpt-oss-20b ACTUALLY returned in that run, so this proves the code now
handles those outputs safely. Run: uv run python tests/test_regression_live.py
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import llm_client  # noqa: E402
import logger  # noqa: E402
from conversation_manager import ServiceMate  # noqa: E402
from db import connect  # noqa: E402
from seed import seed  # noqa: E402

logger.set_context(run_id="offline-regression")
script = []


def fake(messages, purpose):
    want, reply = script.pop(0)
    assert purpose.startswith(want), f"expected {want}, got {purpose}"
    return reply if isinstance(reply, str) else json.dumps(reply)


llm_client.use_fake(fake)
ok = []


def check(name, cond, detail=""):
    ok.append(bool(cond)); print("PASS" if cond else "FAIL", name, "|", detail)


def nlu(intent, memory=None, **slots):
    return ("nlu", {"requests": [{"intent": intent, "slots": slots}], "memory_candidates": memory or []})


SUV = [{"key": "preferred_car_type", "value": "SUV", "scope_hint": "member"}]
DATES = {"city": "Chennai", "start_date": "2026-12-20", "end_date": "2026-12-23"}
seed()
bot = ServiceMate("M1", "2026-12-11", resume=False)


def say(text, *steps):
    script[:] = list(steps)
    reply = bot.turn(text)
    assert not script, f"unused fake replies: {script}"
    return reply


# --- 1. The live run, replayed -----------------------------------------------------------
r = say("I like SUV's", nlu("smalltalk", memory=SUV))
check("asks consent for the stated preference", "remember" in r and "SUV" in r, r)

r = say("Which states is service available", nlu("faq", question="Which states is service available"))
check("consent question expires when not answered", bot.state.pending_memory == [], r)

r = say("I want to go with my family members", nlu("smalltalk"))
check("never a blank reply (was empty before)", r.strip() != "", r)

r = say("can you list my family", nlu("account_members"))
check("V23: lists family members (was refused as out of scope)", "Meena" in r and "Ravi (you)" in r, r)

r = say("I live in tamilnadu and looking for rental on dec 20", nlu("check_availability", start_date="2026-12-20"))
check("asks for the missing city and return date", "city" in r and "return date" in r, r)

r = say("chennai and return will be on 23rd", nlu("check_availability", **DATES))
check("uses the preference stated in this chat (SUVs only)", "C07" in r and "C01" not in r and "SUV" in r, r)

r = say("I preffered SUV tho", nlu("book_car", car_type="SUV"),
        ("agent_step", {"thought": "check", "action": {"tool": "check_availability",
                        "args": {**DATES, "car_type": "SUV"}}}),
        ("agent_step", {"thought": "offer", "final": "Here are the SUVs available in Chennai from 20 Dec to 23 Dec:\n"
                        "1. C07 - Seltos, Rs 2400/day, total Rs 7200\n2. C06 - XUV700, Rs 3500/day, total Rs 10,500\n"
                        "Would you like to book the Seltos (C07) for Rs 7200?"}))
check("model's prose 'would you like to book?' becomes a real confirmation",
      bot.state.pending_action and bot.state.pending_action["args"]["car_id"] == "C07" and "Rs 7,200" in r, r)

r = say("can i get a discount?", nlu("faq", question="can i get a discount?"))
check("side question answered, booking still waiting and shown", "discount" in r.lower()
      and bot.state.pending_action and "Still waiting" in r, r)

r = say("seltos is fine", nlu("book_car", car_id="C07", **DATES))
check("choosing the car needs no agent LLM call (fast path)", "Book Seltos" in r and "yes or no" in r, r)

before = connect().execute("SELECT COUNT(*) FROM reservations WHERE status='booked'").fetchone()[0]
r = say("yes", ("agent_step", {"thought": "done", "final": "Your Seltos (C07) is booked for 20-23 Dec."}))
after = connect().execute("SELECT COUNT(*) FROM reservations WHERE status='booked'").fetchone()[0]
check("'yes' books the car (was: saved a memory instead)", after == before + 1, r)
saved = connect().execute("SELECT COUNT(*) FROM memories WHERE scope='member:M1'").fetchone()[0]
check("nothing saved to memory without an answer to the consent question", saved == 0)

r = say("when is my reservation?", nlu("memory_query", question="when is my reservation?"))
check("'when is my reservation' lists bookings (was: memory answer)", re.search(r"R1\d\d C07 2026-12-20", r), r)

# --- 2. Booking and memory question in the same turn: one question at a time ---------------
r = say("I like SUVs, book C06 from 27 to 29 Dec in Chennai",
        nlu("book_car", memory=SUV, car_id="C06", city="Chennai", start_date="2026-12-27", end_date="2026-12-29"))
check("asks only the booking question first", "yes or no" in r and "remember" not in r, r)
r = say("yes")
check("after the booking, asks the memory question", "booked" in r and "remember" in r, r)
r = say("yes")
check("second 'yes' saves the preference", "Saved" in r, r)

# --- 3. Second live run (13:35): identity claim + company question refused -----------------
r = say("I am meena")
check("V23: 'I am Meena' in Ravi's session does not switch member", "signed in as Ravi" in r
      and bot.ctx.member_id == "M1", r)
r = say("I'm Ravi, hi", nlu("smalltalk"))
check("own name is just a greeting", "signed in" not in r, r)
r = say("which states are you guys operating?", nlu("out_of_scope"))
check("company question refused by NLU is rescued by the FAQ", "Chennai, Bengaluru and Pune" in r, r)
r = say("can you help me with a home loan?", nlu("out_of_scope"))
check("real out-of-scope is still refused", "only help with car rentals" in r, r)

# --- 4. Third live run (13:41): preference conflict + bad dates ---------------------------
seed()
bot = ServiceMate("M1", "2026-12-11", resume=False)
HATCH = [{"key": "preferred_car_type", "value": "hatchback", "scope_hint": "member"}]
say("I like red cars which are SUV's", nlu("smalltalk", memory=SUV))
say("yes")
r = say("i also like hatchbacks in case its small travel", nlu("smalltalk", memory=HATCH))
check("consent question says it would replace the saved SUV", "replaces SUV" in r, r)
check("two different likes: no car type forced as a filter", "car_type" not in bot.state.session_prefs,
      bot.state.session_prefs)
say("ah", nlu("smalltalk"))
r = say("looking for car rental near tamilnadu", nlu("faq", question="looking for car rental near tamilnadu"))
check("'near tamilnadu' answered with our cities", "Chennai, Bengaluru and Pune" in r, r)
r = say("chennai car", nlu("check_availability", city="Chennai"))
check("follow-ups keep the availability intent", bot.state.active_intent == "check_availability", r)
r = say("12 dec 2011 and return on 15 dec 2015",
        nlu("check_availability", city="Chennai", start_date="2011-12-12", end_date="2015-12-15"))
check("past dates refused, city kept", "in the past" in r and bot.state.slots.get("city") == "Chennai", r)
r = say("20-12-2035", nlu("book_car", city="Chennai", start_date="2035-12-20"))
check("2035 refused: more than 180 days ahead", "180 days" in r and "start_date" not in bot.state.slots, r)
n_llm = len(script)
r = say("return on 17-15-2011")                    # no fake LLM reply given: must not call the LLM
check("impossible date '17-15-2011' caught in code, no LLM call", "not a real date" in r, r)
say("20-12-2026", nlu("check_availability", start_date="2026-12-20"))
r = say("12-12-3045", nlu("check_availability", end_date="3045-12-12"))
check("3045 refused: over 30 days, pick-up date kept",
      "30 days" in r and bot.state.slots.get("start_date") == "2026-12-20", r)
r = say("return on 23-12-2026", nlu("check_availability", end_date="2026-12-23"))
check("then the search works, showing both hatchbacks and SUVs", "C01" in r and "stated preference" not in r, r)

# --- 5. Live run 19:51: Meena asks to cancel Ravi's reservation -------------------------------
seed()
bot = ServiceMate("M2", "2026-12-11", resume=False)
r = say("Can i cancel my reservation", nlu("cancel_booking"),
        ("agent_step", {"thought": "find", "action": {"tool": "get_my_reservations", "args": {}}}),
        ("agent_step", {"thought": "cancel", "action": {"tool": "cancel_reservation", "args": {"reservation_id": "R102"}}}))
check("Meena's own booking R102 is offered", bot.state.pending_action["args"]["reservation_id"] == "R102", r)
r = say("cancel the ravi's reservation")                 # no fake LLM reply: must be answered in code
check("V23: asking for Ravi's booking gets a clear privacy answer, no LLM call",
      "private" in r and "Ravi" in r and "R101" not in r, r)
check("...and her own pending question is still shown", "Still waiting" in r and "R102" in r, r)
r = say("no")
check("declining cancels nothing", [x[0] for x in connect().execute("SELECT status FROM reservations WHERE "
      "reservation_id IN ('R101','R102') ORDER BY reservation_id").fetchall()] == ["booked", "booked"], r)

print(f"\n{sum(ok)}/{len(ok)} checks passed")
