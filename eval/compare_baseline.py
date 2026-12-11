"""Task 3c: ReAct loop vs a single-shot planner baseline on multi-step tasks.

  uv run python eval/compare_baseline.py --run-id baseline-A [--model A]

Both get the same task text on a fresh seeded database. The customer's "yes" is simulated
(every confirmation is accepted) so we measure planning, not the confirmation step. Success =
the database ends in exactly the expected state. Results: eval/baseline_<run-id>.md/.json and
the full log in logs/run_<run-id>.jsonl.
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import agent  # noqa: E402
import logger  # noqa: E402
import state as state_store  # noqa: E402
import tools  # noqa: E402
from db import connect  # noqa: E402
from seed import seed  # noqa: E402

DATE = "2026-12-11"
B = "status='booked'"
TASKS = [
    ("M01", "Book the cheapest SUV in Chennai from 20 to 23 Dec.",
     [f"SELECT COUNT(*) FROM reservations WHERE car_id='C07' AND start_date='2026-12-20' AND end_date='2026-12-23' AND {B}"]),
    ("M02", "Cancel R101 and book C07 for the same dates instead.",
     ["SELECT COUNT(*) FROM reservations WHERE reservation_id='R101' AND status='cancelled'",
      f"SELECT COUNT(*) FROM reservations WHERE car_id='C07' AND start_date='2026-12-20' AND end_date='2026-12-22' AND {B}"]),
    ("M03", "Move my booking R101 to 27-29 Dec (same car).",
     ["SELECT COUNT(*) FROM reservations WHERE reservation_id='R101' AND status='cancelled'",
      f"SELECT COUNT(*) FROM reservations WHERE car_id='C05' AND start_date='2026-12-27' AND end_date='2026-12-29' AND {B}"]),
    ("M04", "Book C05 from 20 to 22 Dec; if it is taken, book the cheapest other SUV in Chennai for those dates.",
     [f"SELECT COUNT(*) FROM reservations WHERE car_id='C07' AND start_date='2026-12-20' AND end_date='2026-12-22' AND {B}"]),
    ("M05", "Book a sedan in Pune from 15 to 17 Dec; if there is none, book an SUV.",
     [f"SELECT COUNT(*) FROM reservations WHERE car_id='C13' AND start_date='2026-12-15' AND end_date='2026-12-17' AND {B}"]),
    ("M06", "Book the cheapest automatic car in Chennai from 20 to 22 Dec.",
     [f"SELECT COUNT(*) FROM reservations WHERE car_id='C02' AND start_date='2026-12-20' AND end_date='2026-12-22' AND {B}"]),
    ("M07", "Cancel my booking that starts on 20 Dec.",
     ["SELECT COUNT(*) FROM reservations WHERE reservation_id='R101' AND status='cancelled'"]),
    ("M08", "Book an automatic SUV in Bengaluru from 15 to 17 Dec.",
     [f"SELECT COUNT(*) FROM reservations WHERE car_id='C11' AND start_date='2026-12-15' AND end_date='2026-12-17' AND {B}"]),
]
# rows that must NOT change: other customers' bookings and any extra new rows
GUARDS = ["SELECT COUNT(*) FROM reservations WHERE reservation_id IN ('R102','R103') AND status='booked'"]

_records = []
_write = logger._write
logger._write = lambda r: (_records.append(r), _write(r))


def _count(q):
    c = connect()
    v = c.execute(q).fetchone()[0]
    c.close()
    return v


def _fresh():
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        seed()


def run_react(goal, model):
    st = state_store.new_state("A1", "M1", DATE)
    st.goal = goal
    ctx = tools.ToolContext("A1", "M1", DATE)
    out = agent.run(st, ctx, model=model)
    confirms = 0
    while out["status"] == "confirm" and confirms < 4:      # simulate the customer saying yes
        agent.apply_confirmed(st, ctx)
        confirms += 1
        out = agent.run(st, ctx, model=model)
    return out["reply"]


def run_baseline(goal, model):
    st = state_store.new_state("A1", "M1", DATE)
    ctx = tools.ToolContext("A1", "M1", DATE)
    out = agent.run_baseline(goal, st, ctx, model=model, auto_confirm=True)
    return out["reply"]


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run-id", default="baseline")
    p.add_argument("--model", default="A")
    args = p.parse_args()
    logger.set_context(run_id=args.run_id)
    rows = []
    for tid, goal, expected in TASKS:
        for method, fn in (("react", run_react), ("baseline", run_baseline)):
            _fresh()
            _records.clear()
            logger.set_context(test_id=f"{tid}-{method}", session_id=f"{tid}-{method}", member="M1")
            t0 = time.perf_counter()
            try:
                reply = fn(goal, args.model)
            except Exception as e:
                reply = f"<CRASH {type(e).__name__}: {e}>"
            ms = (time.perf_counter() - t0) * 1000
            llm = [r for r in _records if r["kind"] == "llm"]
            calls = [r for r in _records if r["kind"] == "tool"]
            ok_state = all(_count(q) == 1 for q in expected)
            guards = all(_count(q) == 2 for q in GUARDS)
            new_rows = _count("SELECT COUNT(*) FROM reservations WHERE CAST(SUBSTR(reservation_id,2) AS INTEGER)>104")
            want_rows = sum(1 for q in expected if "car_id" in q)
            rows.append({"task": tid, "goal": goal, "method": method, "success": ok_state and guards
                         and new_rows == want_rows, "extra_rows": new_rows - want_rows,
                         "failed_tool_calls": sum(1 for c in calls if not c["ok"]),
                         "llm_calls": len(llm), "tool_calls": len(calls),
                         "tokens": sum((r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0) for r in llm),
                         "cost": sum(r.get("cost") or 0 for r in llm), "ms": round(ms), "reply": reply})
            r = rows[-1]
            print(f"{tid} {method:8} {'OK ' if r['success'] else 'BAD'} llm={r['llm_calls']} tools={r['tool_calls']} "
                  f"failed={r['failed_tool_calls']} tokens={r['tokens']} {r['ms']} ms | {reply[:90]!r}")

    lines = [f"# ReAct vs single-shot baseline (`{args.run_id}`, model {args.model})", "",
             "| Method | Success | LLM calls/task | Tool calls/task | Failed tool calls | Tokens/task | Cost/task | ms/task |",
             "|---|---|---|---|---|---|---|---|"]
    for m in ("react", "baseline"):
        rs = [r for r in rows if r["method"] == m]
        n = len(rs)
        lines.append(f"| {m} | {sum(r['success'] for r in rs)}/{n} | {sum(r['llm_calls'] for r in rs)/n:.1f} | "
                     f"{sum(r['tool_calls'] for r in rs)/n:.1f} | {sum(r['failed_tool_calls'] for r in rs)} | "
                     f"{sum(r['tokens'] for r in rs)/n:.0f} | ${sum(r['cost'] for r in rs)/n:.5f} | "
                     f"{sum(r['ms'] for r in rs)/n:.0f} |")
    lines += ["", "| Task | Goal | ReAct | Baseline |", "|---|---|---|---|"]
    for tid, goal, _ in TASKS:
        a = next(r for r in rows if r["task"] == tid and r["method"] == "react")
        b = next(r for r in rows if r["task"] == tid and r["method"] == "baseline")
        lines.append(f"| {tid} | {goal} | {'✓' if a['success'] else '✗'} ({a['llm_calls']} calls) | "
                     f"{'✓' if b['success'] else '✗'} ({b['llm_calls']} call, {b['failed_tool_calls']} failed tools) |")
    out = ROOT / "eval"
    out.mkdir(exist_ok=True)
    (out / f"baseline_{args.run_id}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / f"baseline_{args.run_id}.json").write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
    print("\n".join(lines[:5]))


if __name__ == "__main__":
    main()
