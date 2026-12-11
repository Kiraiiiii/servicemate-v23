"""ServiceMate command-line chat.

  uv run python src/app.py --member M1 --date 2026-12-11
  uv run python src/app.py --member M2 --date 2026-12-14 --model B --show-state
Each run is a fresh program start; long-term memory and unfinished tasks come from the database.
"""
import argparse
import json

import logger
from conversation_manager import ServiceMate


def main():
    p = argparse.ArgumentParser(description="ServiceMate car rental assistant")
    p.add_argument("--member", required=True, help="M1 (Ravi), M2 (Meena) or M3 (Arjun)")
    p.add_argument("--date", required=True, help="session date, YYYY-MM-DD")
    p.add_argument("--model", default="A", help="A, B or an OpenRouter model id")
    p.add_argument("--nlu", default="few_shot", choices=["few_shot", "zero_shot"])
    p.add_argument("--run-id", default="dev")
    p.add_argument("--stm", default="window", choices=["window", "summary"], help="short-term memory strategy")
    p.add_argument("--show-state", action="store_true", help="print the conversation state after each turn")
    a = p.parse_args()

    logger.set_context(run_id=a.run_id)
    bot = ServiceMate(a.member, a.date, model=a.model, nlu_method=a.nlu, stm=a.stm)
    print(f"ServiceMate: {bot.greeting()}")
    try:
        _loop(bot, a)
    finally:
        bot.close()                       # episodic summary of this session


def _loop(bot, a):
    while True:
        try:
            text = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if text.lower() in {"quit", "exit", "bye"}:
            print("ServiceMate: Goodbye!")
            break
        if not text:
            continue
        print(f"ServiceMate: {bot.turn(text)}")
        if a.show_state:
            print("  [state]", json.dumps(bot.state.view(), ensure_ascii=False))


if __name__ == "__main__":
    main()
