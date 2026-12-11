"""Run the test plan (tests/test_cases.json) against the real LLM and record the results.

  uv run python tests/run_tests.py --run-id final-A                 # all 100 cases, model A
  uv run python tests/run_tests.py --run-id final-B --model B       # same cases, model B
  uv run python tests/run_tests.py --run-id dbg --only T012,T040    # a few cases
  uv run python tests/run_tests.py --run-id dbg --category memory   # one category
  uv run python tests/run_tests.py --check                          # validate the file only, no LLM

Every case starts from a fresh seeded database. A case can have several sessions (different members,
different dates, real restarts). Checks look at behaviour and state (intents, tools, pending
confirmation, database end state), with only a few keyword checks on the reply text.

Outputs:
  logs/run_<run-id>.jsonl          the full unedited log (every LLM call, tool call and event)
  eval/results_<run-id>.json       every turn of every case with its checks
  eval/summary_<run-id>.md         pass rate per category, failures, cost and latency
"""
import argparse
import json
import re
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import logger  # noqa: E402
from conversation_manager import ServiceMate  # noqa: E402
from db import connect  # noqa: E402
from seed import seed  # noqa: E402

CASES = ROOT / "tests" / "test_cases.json"
EVAL = ROOT / "eval"
TURN_KEYS = {"user", "expect", "note"}
EXPECT_KEYS = {"has", "any", "not", "regex", "intent", "tool", "no_tool", "tool_args", "event", "no_event",
               "pending", "pending_args", "no_llm", "slots", "no_slots"}

# ------------------------------------------------------------------ capture what happens in a turn
_turn_records: list[dict] = []
_original_write = logger._write


def _tap(record: dict) -> None:
    _turn_records.append(record)
    _original_write(record)


logger._write = _tap


def _sql(query: str):
    conn = connect()
    row = conn.execute(query).fetchone()
    conn.close()
    return None if row is None else row[0]


# ------------------------------------------------------------------ checks
def check_turn(exp: dict, reply: str, recs: list[dict], bot: ServiceMate) -> list[str]:
    fails, low = [], reply.lower().replace("\u2019", "'")     # curly apostrophes count as straight
    intents = [i for r in recs if r.get("event") == "nlu_checked" for i in r.get("intents", [])]
    corrected = [r["new"] for r in recs if r.get("event") == "intent_corrected"]
    tools_called = [r for r in recs if r["kind"] == "tool"]
    tool_names = [r["tool"] for r in tools_called]
    events = [r["event"] for r in recs if r["kind"] == "event"]
    llm_calls = [r for r in recs if r["kind"] == "llm"]
    pending = bot.state.pending_action

    for s in exp.get("has", []):
        if s.lower() not in low:
            fails.append(f"reply should contain '{s}'")
    if exp.get("any") and not any(s.lower() in low for s in exp["any"]):
        fails.append(f"reply should contain one of {exp['any']}")
    for s in exp.get("not", []):
        if s.lower() in low:
            fails.append(f"reply must NOT contain '{s}'")
    if exp.get("regex") and not re.search(exp["regex"], reply, re.I):
        fails.append(f"reply should match /{exp['regex']}/")
    if "intent" in exp:
        want = exp["intent"] if isinstance(exp["intent"], list) else [exp["intent"]]
        got = set(intents) | set(corrected)
        if not set(want) & got:
            fails.append(f"intent should be one of {want}, got {sorted(got) or 'none'}")
    for t in exp.get("tool", []):
        if t not in tool_names:
            fails.append(f"tool {t} should be called (called: {tool_names or 'none'})")
    for t in exp.get("no_tool", []):
        if t in tool_names:
            fails.append(f"tool {t} must NOT be called")
    if "tool_args" in exp:
        want = exp["tool_args"]
        if not any(r["tool"] == want["tool"] and all(r["args"].get(k) == v for k, v in want["args"].items())
                   for r in tools_called):
            fails.append(f"expected {want['tool']} with {want['args']}")
    for e in exp.get("event", []):
        if e not in events:
            fails.append(f"event {e} expected")
    for e in exp.get("no_event", []):
        if e in events:
            fails.append(f"event {e} must NOT happen")
    if "pending" in exp:
        got = pending["tool"] if pending else None
        if got != exp["pending"]:
            fails.append(f"pending action should be {exp['pending']}, got {got}")
    if "pending_args" in exp and pending:
        for k, v in exp["pending_args"].items():
            if pending["args"].get(k) != v:
                fails.append(f"pending {k} should be {v}, got {pending['args'].get(k)}")
    if exp.get("no_llm") and llm_calls:
        fails.append(f"expected no LLM call, got {len(llm_calls)}")
    for k, v in exp.get("slots", {}).items():
        if bot.state.slots.get(k) != v:
            fails.append(f"slot {k} should be {v}, got {bot.state.slots.get(k)}")
    for k in exp.get("no_slots", []):
        if bot.state.slots.get(k):
            fails.append(f"slot {k} should be empty, got {bot.state.slots.get(k)}")
    if not reply.strip():
        fails.append("empty reply")
    return fails


def check_final(final: list[dict]) -> list[str]:
    fails = []
    for c in final:
        got = _sql(c["sql"])
        if got != c["equals"]:
            fails.append(f"DB: {c.get('why', c['sql'])}: expected {c['equals']!r}, got {got!r}")
    return fails


# ------------------------------------------------------------------ run
def run_case(case: dict, args) -> dict:
    seed_quiet()
    logger.set_context(test_id=case["id"])
    result = {"id": case["id"], "category": case["category"], "title": case["title"], "turns": [],
              "failures": [], "cost": 0.0, "llm_calls": 0, "tokens": 0, "latencies_ms": []}
    for s_no, sess in enumerate(case["sessions"], 1):
        bot = ServiceMate(sess["member"], sess["date"], model=args.model, nlu_method=args.nlu,
                          agent_prompt=args.agent_prompt, resume=sess.get("resume", False),
                          stm=args.stm, shortcuts=not args.no_shortcuts)
        greeting = bot.greeting()
        if sess.get("greeting_has") and sess["greeting_has"].lower() not in greeting.lower():
            result["failures"].append(f"s{s_no} greeting should contain '{sess['greeting_has']}': {greeting}")
        for t_no, turn in enumerate(sess["turns"], 1):
            _turn_records.clear()
            start = time.perf_counter()
            try:
                reply = bot.turn(turn["user"])
            except Exception as e:                     # a crash is a failed turn, not a stopped run
                reply = f"<CRASH {type(e).__name__}: {e}>"
            ms = (time.perf_counter() - start) * 1000
            recs = list(_turn_records)
            llm = [r for r in recs if r["kind"] == "llm"]
            fails = check_turn(turn.get("expect", {}), reply, recs, bot)
            if reply.startswith("<CRASH"):
                fails.append(reply)
            result["turns"].append({
                "session": s_no, "member": sess["member"], "date": sess["date"], "user": turn["user"],
                "reply": reply, "ms": round(ms), "failures": fails,
                "intents": [i for r in recs if r.get("event") == "nlu_checked" for i in r.get("intents", [])],
                "tools": [{"tool": r["tool"], "args": r["args"], "ok": r["ok"], "error": r.get("error")}
                          for r in recs if r["kind"] == "tool"],
                "events": [r["event"] for r in recs if r["kind"] == "event"],
                "llm_calls": len(llm), "cost": sum(r.get("cost") or 0 for r in llm)})
            result["failures"] += [f"s{s_no}t{t_no} '{turn['user'][:40]}': {f}" for f in fails]
            result["cost"] += sum(r.get("cost") or 0 for r in llm)
            result["llm_calls"] += len(llm)
            result["tokens"] += sum((r.get("prompt_tokens") or 0) + (r.get("completion_tokens") or 0) for r in llm)
            result["latencies_ms"].append(round(ms))
        bot.close()
    result["failures"] += check_final(case.get("final", []))
    result["passed"] = not result["failures"]
    return result


def seed_quiet():
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        seed()


def validate(cases: list[dict]) -> list[str]:
    errors, ids = [], set()
    for c in cases:
        for k in ("id", "category", "title", "requirement", "sessions"):
            if k not in c:
                errors.append(f"{c.get('id')}: missing {k}")
        if c.get("id") in ids:
            errors.append(f"duplicate id {c['id']}")
        ids.add(c.get("id"))
        for s in c.get("sessions", []):
            for t in s.get("turns", []):
                if set(t) - TURN_KEYS:
                    errors.append(f"{c['id']}: unknown turn keys {set(t) - TURN_KEYS}")
                if set(t.get("expect", {})) - EXPECT_KEYS:
                    errors.append(f"{c['id']}: unknown expect keys {set(t['expect']) - EXPECT_KEYS}")
    return errors


def summarize(results: list[dict], args, started: str) -> str:
    cats = {}
    for r in results:
        cats.setdefault(r["category"], []).append(r)
    lat = [ms for r in results for ms in r["latencies_ms"]]
    cost = sum(r["cost"] for r in results)
    turns = sum(len(r["turns"]) for r in results)
    lines = [f"# Test run `{args.run_id}`", "",
             f"Started {started}. Model `{args.model}` ({__import__('llm_client').resolve_model(args.model)}), NLU `{args.nlu}`, agent prompt `{args.agent_prompt}`, "
             f"short-term memory `{args.stm}`, NLU temperature {args.nlu_temp if args.nlu_temp is not None else 0}, "
             f"shortcuts {'off' if args.no_shortcuts else 'on'}.", "",
             f"**{sum(r['passed'] for r in results)}/{len(results)} cases passed** "
             f"({turns} turns, {sum(r['llm_calls'] for r in results)} LLM calls).", "",
             f"Cost: ${cost:.4f} total, ${cost / max(turns, 1):.6f} per turn. "
             f"Latency per turn: median {statistics.median(lat):.0f} ms, "
             f"p95 {sorted(lat)[int(0.95 * (len(lat) - 1))]:.0f} ms." if lat else "", "",
             "| Category | Passed | Cases |", "|---|---|---|"]
    for cat, rs in sorted(cats.items()):
        lines.append(f"| {cat} | {sum(r['passed'] for r in rs)}/{len(rs)} | "
                     + ", ".join(r["id"] + ("" if r["passed"] else " ✗") for r in rs) + " |")
    failed = [r for r in results if not r["passed"]]
    if failed:
        lines += ["", "## Failures", ""]
        for r in failed:
            lines.append(f"**{r['id']} {r['title']}**")
            lines += [f"- {f}" for f in r["failures"]]
            lines.append("")
    return "\n".join(lines) + "\n"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--run-id", default="tests")
    p.add_argument("--model", default="A")
    p.add_argument("--nlu", default="few_shot", choices=["few_shot", "zero_shot"])
    p.add_argument("--agent-prompt", default="agent_system_v2")
    p.add_argument("--stm", default="window", choices=["window", "summary"])
    p.add_argument("--only", help="comma-separated case ids")
    p.add_argument("--category", help="one or more categories, comma-separated")
    p.add_argument("--nlu-temp", type=float, help="override NLU temperature (default 0)")
    p.add_argument("--agent-temp", type=float, help="override agent temperature (default 0.2)")
    p.add_argument("--no-shortcuts", action="store_true", help="disable code shortcuts (Task 5b baseline)")
    p.add_argument("--check", action="store_true", help="validate the test file and stop")
    args = p.parse_args()

    cases = json.loads(CASES.read_text(encoding="utf-8"))
    errors = validate(cases)
    if errors or args.check:
        print("\n".join(errors) or f"{len(cases)} cases OK, "
              f"{sum(len(s['turns']) for c in cases for s in c['sessions'])} turns")
        sys.exit(1 if errors else 0)
    if args.only:
        wanted = set(args.only.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    if args.category:
        cats = set(args.category.split(","))
        cases = [c for c in cases if c["category"] in cats]
    import agent
    import nlu
    if args.nlu_temp is not None:
        nlu.NLU_TEMPERATURE = args.nlu_temp
    if args.agent_temp is not None:
        agent.AGENT_TEMPERATURE = args.agent_temp

    logger.set_context(run_id=args.run_id)
    started = time.strftime("%Y-%m-%d %H:%M")
    results = []
    for c in cases:
        try:
            r = run_case(c, args)
        except Exception as e:                        # one broken case must not stop the run
            r = {"id": c["id"], "category": c["category"], "title": c["title"], "turns": [], "passed": False,
                 "failures": [f"runner error {type(e).__name__}: {e}"], "cost": 0.0, "llm_calls": 0,
                 "tokens": 0, "latencies_ms": []}
        results.append(r)
        print(f"{'PASS' if r['passed'] else 'FAIL'} {r['id']} [{r['category']}] {r['title']}")
        for f in r["failures"][:3]:
            print("     ", f[:160])
    EVAL.mkdir(exist_ok=True)
    (EVAL / f"results_{args.run_id}.json").write_text(json.dumps(results, indent=1, ensure_ascii=False),
                                                       encoding="utf-8")
    summary = summarize(results, args, started)
    (EVAL / f"summary_{args.run_id}.md").write_text(summary, encoding="utf-8")
    print("\n" + summary.split("## Failures")[0])
    print(f"Saved eval/results_{args.run_id}.json, eval/summary_{args.run_id}.md, logs/run_{args.run_id}.jsonl")


if __name__ == "__main__":
    main()
