"""Offline experiments (no LLM, deterministic): Task 4c retrieval alternative, Task 4e budget strategies.

  uv run python eval/offline_experiments.py      -> eval/offline_experiments.md
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import budget  # noqa: E402
import memory  # noqa: E402
import nlu  # noqa: E402
from db import connect  # noqa: E402
from seed import seed  # noqa: E402

OUT = []


def p(line=""):
    print(line)
    OUT.append(line)


# ------------------------------------------------------------------ 4c: ranking long-term memories
FACTS = [  # key, value, scope, importance, last updated (days before the session)
    ("preferred_car_type", "SUV", "member", 2, 30),
    ("preferred_transmission", "automatic", "member", 2, 25),
    ("usual_city", "Chennai", "member", 2, 20),
    ("address", "8 Park Street, Pune", "account", 3, 15),
    ("plan", "Gold", "account", 3, 40),
    ("child_seat", "needed for trips with kids", "member", 1, 1),
    ("fuel_preference", "diesel", "member", 1, 2),
    ("preferred_pickup_time", "morning", "member", 1, 3),
    ("payment_preference", "UPI", "member", 1, 4),
    ("last_trip_purpose", "family wedding", "member", 1, 5),
]
QUERIES = [
    ("book me an automatic car", "preferred_transmission"),
    ("what type of car should I get", "preferred_car_type"),
    ("cars in my usual city this weekend", "usual_city"),
    ("deliver the car to my address", "address"),
    ("what does my plan include", "plan"),
    ("will there be a seat for my kids", "child_seat"),
    ("diesel or petrol?", "fuel_preference"),
    ("what pick up time works", "preferred_pickup_time"),
    ("can I pay by UPI", "payment_preference"),
    ("we're going to a wedding again", "last_trip_purpose"),
    ("I hate driving with a clutch", "preferred_transmission"),        # paraphrase: no shared words
    ("something big for the whole family", "preferred_car_type"),      # paraphrase: no shared words
]


def experiment_retrieval(k=3, date="2026-12-11"):
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        seed()
    conn = connect()
    for key, value, scope, imp, age in FACTS:
        conn.execute("""INSERT INTO memories (account_id, scope, key, value, importance, consent, updated_at,
                        source_session) VALUES ('A1', ?, ?, ?, ?, 1, date(?, ?), 'exp')""",
                     ("account" if scope == "account" else "member:M1", key, value, imp, date, f"-{age} days"))
    conn.commit()
    conn.close()
    p(f"## 4c Long-term memory retrieval: keyword+importance+recency vs importance+recency only (top-{k})")
    p("")
    p(f"{len(FACTS)} saved facts for Ravi (5 core preferences, 5 recent minor ones), {len(QUERIES)} requests that need one fact.")
    p("")
    p("| Request | Needed fact | Keyword rank | Recency-only rank |")
    p("|---|---|---|---|")
    hits = {"keyword": [0, 0], "recency": [0, 0]}
    for q, want in QUERIES:
        ranks = {}
        for method in ("keyword", "recency"):
            ranked = [m["key"] for m in memory.retrieve("A1", "M1", q, date, k=len(FACTS), method=method)]
            r = ranked.index(want) + 1
            ranks[method] = r
            hits[method][0] += r == 1
            hits[method][1] += r <= k
        p(f"| {q} | {want} | {ranks['keyword']} | {ranks['recency']} |")
    p("")
    for m, (h1, hk) in hits.items():
        p(f"- **{m}**: needed fact ranked first {h1}/{len(QUERIES)}, inside top-{k} {hk}/{len(QUERIES)}")
    p("")
    return hits


# ------------------------------------------------------------------ 4e: what to cut when over budget
def experiment_budget():
    results = json.loads((ROOT / "eval" / "results_round2.json").read_text(encoding="utf-8"))
    long_chat = next(r for r in results if r["id"] == "T100")
    history = []
    for t in long_chat["turns"]:
        history += [f"Customer: {t['user']}", f"ServiceMate: {t['reply']}"]
    template = (ROOT / "prompts" / "nlu_few_shot.md").read_text(encoding="utf-8")
    state = json.dumps({"intent": "check_availability", "slots": {"city": "Chennai", "car_id": "C07"}})
    mem = ["preferred_car_type=SUV (yours)", "address=[address] (shared)", "usual_city=Chennai (yours)",
           "payment_preference=UPI (yours)", "fuel_preference=diesel (yours)"]
    user = "is it free from 20 to 23 Dec?"
    parts = {"instructions": template, "state": state, "user": user, "memory": mem, "history": history}
    size = {k: budget.tokens(v) if isinstance(v, str) else sum(budget.tokens(x) for x in v) for k, v in parts.items()}
    p("## 4e Token budget: how the NLU prompt is shared, and what each strategy cuts")
    p("")
    p(f"Prompt parts for the last turn of the 9-turn chat T100 (estimated tokens, 4 chars/token): "
      + ", ".join(f"{k} {v}" for k, v in size.items()) + f"; total {sum(size.values())}. "
      "History is passed in full here (no window) to stress the budget; 1400 and 1250 force cuts.")
    p("")
    p("| Budget | Strategy | Kept tokens | History lines kept | Memories kept | Most relevant memory kept | Last exchange kept |")
    p("|---|---|---|---|---|---|---|")
    for b in (3000, 1400, 1250):
        for strat in ("priority", "oldest_first"):
            kept, cut = budget.fit(parts, budget=b, strategy=strat)
            tok = sum(budget.tokens(v) if isinstance(v, str) else sum(budget.tokens(x) for x in v)
                      for v in kept.values())
            p(f"| {b} | {strat} | {tok} | {len(kept['history'])}/{len(history)} | {len(kept['memory'])}/{len(mem)} | "
              f"{'yes' if mem[0] in kept['memory'] else 'no'} | {'yes' if history[-1] in kept['history'] else 'no'} |")
    p("")


if __name__ == "__main__":
    hits = experiment_retrieval()
    experiment_budget()
    (ROOT / "eval" / "offline_experiments.md").write_text("\n".join(OUT) + "\n", encoding="utf-8")
