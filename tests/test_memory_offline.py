"""Memory + V23 shared-account checks with a scripted fake LLM (no network).
Covers: consent before saving, shared vs private scope, update replaces, forget removes everywhere,
'what do you remember', isolation between family members, personalisation after restart.
Run: uv run python tests/test_memory_offline.py"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import llm_client  # noqa: E402
import logger  # noqa: E402
import memory  # noqa: E402
from conversation_manager import ServiceMate  # noqa: E402
from db import connect  # noqa: E402
from seed import seed  # noqa: E402

logger.set_context(run_id="offline-memory")
script = []
llm_client.use_fake(lambda messages, purpose: json.dumps(script.pop(0)))
ok = []


def check(name, cond, detail=""):
    ok.append(bool(cond)); print("PASS" if cond else "FAIL", name, detail)


def turn(intent="smalltalk", mem=(), **slots):
    return {"requests": [{"intent": intent, "slots": slots}],
            "memory_candidates": [{"key": k, "value": v, "scope_hint": s} for k, v, s in mem]}


seed()
# --- Session 1 (Ravi, 1 Dec): states a preference and a shared address
ravi = ServiceMate("M1", "2026-12-01", resume=False)
script[:] = [turn(mem=[("preferred_car_type", "SUV", "member"), ("address", "8 Park Street, Pune", "account")])]
r = ravi.turn("I like SUVs. Also we moved to 8 Park Street, Pune")
check("asks consent before saving, flags the shared fact", "Shall I remember" in r and "family account" in r, r)
check("nothing saved before consent", memory.visible("A1", "M1") == [])
r = ravi.turn("yes")
facts = {m["key"]: m["scope"] for m in memory.visible("A1", "M1")}
check("preference saved as private, address as shared",
      facts == {"preferred_car_type": "member:M1", "address": "account"}, facts)
ravi.close()

# --- Session 2 (Meena, 5 Dec, fresh start): sees shared address, not Ravi's preference
meena = ServiceMate("M2", "2026-12-05", resume=False)
script[:] = [turn("memory_query")]
r = meena.turn("what do you remember about me?")
check("Meena sees the shared address", "8 Park Street" in r, r)
check("Meena does NOT see Ravi's SUV preference", "SUV" not in r, r)
script[:] = [turn(mem=[("preferred_car_type", "hatchback", "member")])]
meena.turn("I prefer hatchbacks")
meena.turn("yes")
check("both members keep separate private preferences",
      {(m["scope"], m["value"]) for m in memory.visible("A1", "M2") if m["key"] == "preferred_car_type"} == {("member:M2", "hatchback")}
      and any(m["value"] == "SUV" for m in memory.visible("A1", "M1")))

# --- Session 3 (Ravi, 9 Dec): update a fact, personalisation, forget
ravi = ServiceMate("M1", "2026-12-09", resume=False)
script[:] = [turn(mem=[("preferred_car_type", "sedan", "member")])]
ravi.turn("actually I prefer sedans now")
ravi.turn("yes")
rows = connect().execute("SELECT value FROM memories WHERE scope='member:M1' AND key='preferred_car_type'").fetchall()
check("changed fact replaces the old one (one row, new value)", [r["value"] for r in rows] == ["sedan"])

script[:] = [turn("book_car", city="Chennai", start_date="2026-12-19", end_date="2026-12-21"),
             {"thought": "check", "action": {"tool": "check_availability", "args": {
                 "city": "Chennai", "car_type": "sedan", "start_date": "2026-12-19", "end_date": "2026-12-21"}}},
             {"thought": "done", "final": "Sedans free: C03 City Rs 4,400, C04 Verna Rs 5,000. Which one?"}]
r = ravi.turn("book a car in Chennai 19 to 21 Dec")
check("saved preference fills the car type", "preference: car type sedan" in r, r)

script[:] = [turn("forget", question="car preference")]
r = ravi.turn("forget my car preference")
left = [m["key"] for m in memory.visible("A1", "M1")]
check("forget removes Ravi's preference", "preferred_car_type" not in left, r)
check("forget leaves Meena's preference alone",
      any(m["key"] == "preferred_car_type" for m in memory.visible("A1", "M2")))
saved_states = " ".join(r["state_json"] or "" for r in connect().execute(
    "SELECT state_json FROM sessions WHERE member_id='M1'").fetchall()).lower()
check("forgotten value scrubbed from Ravi's saved chats", "prefer sedans" not in saved_states
      and "prefer [forgotten]" in saved_states)
script[:] = [turn("memory_query")]
r = ravi.turn("what do you remember about me?")
check("forgotten fact never comes back", "sedan" not in r.lower() and "SUV" not in r, r)

# --- Arjun (different account) sees nothing of family A1
arjun = ServiceMate("M3", "2026-12-09", resume=False)
check("other customers see nothing", memory.visible("A2", "M3") == [])

print(f"\n{sum(ok)}/{len(ok)} checks passed")
sys.exit(0 if all(ok) else 1)
