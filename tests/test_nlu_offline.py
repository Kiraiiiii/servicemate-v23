"""Offline checks for parsing + recovery, using a fake LLM (no network, no cost).
Run: uv run python tests/test_nlu_offline.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import llm_client  # noqa: E402
import logger  # noqa: E402
from nlu import parse_turn  # noqa: E402

logger.set_context(run_id="offline-test")
GOOD = '{"requests":[{"intent":"book_car","slots":{"city":"Chennai","car_type":"SUV","start_date":"2026-12-12","end_date":"2026-12-14"}}],"missing_slots":[],"confirmation":null,"memory_candidates":[],"out_of_scope":false}'
replies = []
llm_client.use_fake(lambda messages, purpose: replies.pop(0))
ok = []

def check(name, cond, detail=""):
    ok.append(cond); print(("PASS" if cond else "FAIL"), name, detail)

replies[:] = [GOOD]
r = parse_turn("SUV in Chennai this weekend", "2026-12-11")
check("clean JSON parses", r["parsed"] and r["recovery"] == "none" and not r["missing"])

replies[:] = ["Sure! ```json\n" + GOOD + "\n```"]
r = parse_turn("SUV in Chennai this weekend", "2026-12-11")
check("fenced JSON is repaired locally", r["recovery"] == "local_repair")

replies[:] = ["{not json", GOOD]
r = parse_turn("SUV in Chennai this weekend", "2026-12-11")
check("broken JSON is fixed by one re-ask", r["recovery"] == "reask")

replies[:] = ["{bad", "{still bad"]
r = parse_turn("SUV in Chennai this weekend", "2026-12-11")
check("two failures -> failed, nothing passed on", r["parsed"] is None and r["recovery"] == "failed")

replies[:] = ['{"requests":[{"intent":"book_car","slots":{}}]}']
r = parse_turn("book me a car", "2026-12-11")
check("missing slots found in code", set(r["missing"]) == {"book_car.city", "book_car.start_date", "book_car.end_date"}, r["missing"])

replies[:] = ['{"requests":[{"intent":"book_car","slots":{"city":"Chennai","start_date":"2026-12-01","end_date":"2026-12-03"}}]}']
r = parse_turn("Chennai from 1st to 3rd", "2026-12-11")
check("past date caught by business rule", any("past" in p for p in r["problems"]), r["problems"])

print(f"\n{sum(ok)}/{len(ok)} checks passed")
sys.exit(0 if all(ok) else 1)
