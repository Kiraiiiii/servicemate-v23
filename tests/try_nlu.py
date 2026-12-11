"""Live smoke test: parse a few messages with the real model (costs a fraction of a cent).
Run: uv run python tests/try_nlu.py            (model A)
     uv run python tests/try_nlu.py B          (model B)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import logger  # noqa: E402
from nlu import parse_turn  # noqa: E402

model = sys.argv[1] if len(sys.argv) > 1 else "A"
logger.set_context(run_id="smoke")
for text in ["book me a car",
             "need an automatic SUV in Chennai this weekend, cheapest one",
             "cancel R101 and show my other bookings",
             "I prefer hatchbacks, remember that",
             "can you get me a home loan?"]:
    r = parse_turn(text, "2026-12-11", model=model)
    p = r["parsed"]
    print(f"\n> {text}")
    print("  intents :", [(q.intent, q.slots.model_dump(exclude_none=True)) for q in p.requests] if p else None)
    print("  missing :", r["missing"], "| problems:", r["problems"], "| recovery:", r["recovery"])
    if p and p.memory_candidates:
        print("  memory  :", [m.model_dump() for m in p.memory_candidates])
