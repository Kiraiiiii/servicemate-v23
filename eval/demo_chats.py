"""Evidence demo: real chats with the real LLM for the report's evidence appendix (Task 7c, 1d).

  uv run python eval/demo_chats.py              # all scenarios, pauses between them
  uv run python eval/demo_chats.py restart      # one scenario
  uv run python eval/demo_chats.py --no-pause   # no pauses

Each scenario starts from a fresh seeded database and prints the chat exactly as the assistant
produced it. Lines starting with "  ·" are the system trace from the log (LLM calls with tokens,
tool calls, events). Everything is also logged to logs/run_evidence.jsonl and saved to
eval/demo_<scenario>.txt. Between scenarios it waits until eval/.next exists (or Enter on a TTY).
"""
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
import logger  # noqa: E402
from conversation_manager import ServiceMate  # noqa: E402
from seed import seed  # noqa: E402

TRACE = []
_write = logger._write


def _tap(r):
    _write(r)
    if r["kind"] == "llm":
        extra = ""
        if r.get("purpose") == "agent_step":
            try:
                step = json.loads(r.get("output") or "{}")
                act = step.get("action")
                extra = (f" think: {step.get('thought', '')[:70]!r}" +
                         (f" -> act: {act.get('tool')}({json.dumps(act.get('args'))})" if act else " -> respond"))
            except ValueError:
                pass
        TRACE.append(f"  · LLM {r['purpose']}: {r.get('prompt_tokens')} in + {r.get('completion_tokens')} out tokens, "
                     f"{r.get('latency_ms', 0):.0f} ms{extra}")
    elif r["kind"] == "tool":
        TRACE.append(f"  · TOOL {r['tool']}({json.dumps(r['args'])}) -> {'ok' if r['ok'] else r.get('error')}")
    elif r["kind"] == "event" and r["event"] not in ("nlu_checked",):
        TRACE.append(f"  · EVENT {r['event']}")
    elif r["kind"] == "event":
        TRACE.append(f"  · NLU intents={r.get('intents')} recovery={r.get('recovery')}")


logger._write = _tap
OUT = []


def say(line=""):
    print(line)
    OUT.append(line)


def session(member, date, turns, resume=False, trace=True, label=""):
    bot = ServiceMate(member, date, resume=resume)
    say(f"$ python src/app.py --member {member} --date {date}   {label}")
    say(f"ServiceMate: {bot.greeting()}")
    for text in turns:
        TRACE.clear()
        reply = bot.turn(text)
        say(f"You: {text}")
        if trace:
            for t in TRACE:
                say(t)
        say(f"ServiceMate: {reply}")
    bot.close()
    say("[program exits]")
    say()


def fresh():
    import contextlib
    import io
    with contextlib.redirect_stdout(io.StringIO()):
        seed()


SCENARIOS = {
    "confirm": ("Confirmation before a change (and no duplicate on a repeated 'yes')", lambda: [
        session("M1", "2026-12-11", ["book C07 from 20 to 23 Dec", "yes", "yes", "show my bookings"])]),
    "recovery": ("Recovery from failures: taken car, impossible date, someone else's booking", lambda: [
        session("M1", "2026-12-11", ["book C05 from 20 to 22 Dec", "return on 17-15-2011", "cancel R102"])]),
    "restart": ("Memory after a restart: consent, resume an unfinished booking, recall on a later date", lambda: [
        session("M1", "2026-12-11", ["I prefer SUVs", "yes", "book a car in Chennai from 15 to 17 Dec", "C07 please"],
                trace=False, label="(session 1)"),
        session("M1", "2026-12-12", ["yes"], resume=True, trace=False, label="(session 2: fresh start, next day)"),
        session("M1", "2026-12-14", ["what do you remember about me?"], trace=False,
                label="(session 3: fresh start)")]),
    "family": ("V23 shared family account: shared vs private facts, identity claim, ownership", lambda: [
        session("M1", "2026-12-11", ["our home address is 8 Park Street, Pune", "yes", "I like SUVs", "yes",
                                     "I am Meena"], trace=False, label="(Ravi)"),
        session("M2", "2026-12-12", ["what do you remember about me?", "cancel R101"], trace=False,
                label="(Meena, fresh start)")]),
    "react": ("Agent lifecycle (Task 1d): understand -> plan -> act -> observe -> respond, tokens per step", lambda: [
        session("M1", "2026-12-11", ["cancel R101 and book C07 for the same dates instead", "yes", "yes"])]),
}


def wait_next(name):
    """Pause so a screenshot can be taken: continue on Enter, or when eval/.next appears."""
    flag = ROOT / "eval" / ".next"
    if "--no-pause" in sys.argv:
        return
    print(f"\n[scenario '{name}' done - press Enter for the next one]")
    kb = None
    if os.name == "nt":
        import msvcrt as kb
    while not flag.exists():
        if kb and kb.kbhit():
            kb.getch()
            break
        time.sleep(0.5)
    flag.unlink(missing_ok=True)


def main():
    names = [a for a in sys.argv[1:] if not a.startswith("--")] or list(SCENARIOS)
    import llm_client
    llm_client._load_env()
    logger.set_context(run_id="evidence")
    (ROOT / "eval" / ".next").unlink(missing_ok=True)
    for i, name in enumerate(names):
        os.system("cls" if os.name == "nt" else "clear")
        OUT.clear()
        title, run = SCENARIOS[name]
        logger.set_context(test_id=f"demo-{name}")
        say(f"=== ServiceMate demo: {title} ===   [model: {os.environ.get('MODEL_A', 'A')}]")
        say()
        fresh()
        run()
        (ROOT / "eval" / f"demo_{name}.txt").write_text("\n".join(OUT) + "\n", encoding="utf-8")
        if i < len(names) - 1:
            wait_next(name)
    print("All demo scenarios done. Transcripts: eval/demo_*.txt, log: logs/run_evidence.jsonl")


if __name__ == "__main__":
    main()
