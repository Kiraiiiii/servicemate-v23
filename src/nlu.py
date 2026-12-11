"""Understand one user turn into a validated TurnParse (Tasks 2b, 2c, 2d)."""
import json
from datetime import date, timedelta
from pathlib import Path

import budget
import llm_client
import logger
from schemas import TurnParse
from validators import check_format, check_rules, missing_slots

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
NLU_TEMPERATURE = 0.0          # extraction must be deterministic (Task 2d)
NLU_MAX_TOKENS = 1000      # includes hidden reasoning tokens on reasoning models


def _calendar(session_date: str, days: int = 14) -> str:
    """The model is weak at weekday arithmetic ("next Friday"), so give it the next two weeks."""
    d0 = date.fromisoformat(session_date)
    return ", ".join(f"{(d0 + timedelta(i)):%a} {(d0 + timedelta(i)).isoformat()}" for i in range(days))


def build_prompt(method: str, user: str, session_date: str, state: dict, history: list[str],
                 memory_lines: list[str] | None = None, budget_strategy: str = "priority") -> str:
    template = (PROMPTS / f"nlu_{method}.md").read_text(encoding="utf-8")
    parts, _ = budget.fit({"instructions": template, "state": json.dumps(state, ensure_ascii=False),
                           "user": user, "memory": list(memory_lines or []), "history": list(history)},
                          strategy=budget_strategy)
    values = {
        "session_date": session_date,
        "weekday": date.fromisoformat(session_date).strftime("%A"),
        "calendar": _calendar(session_date),
        "state": parts["state"] if state else "{}",
        "memory": "; ".join(parts["memory"]) or "(none)",
        "history": "\n".join(parts["history"]) or "(none)",
        "user": user,
    }
    for key, value in values.items():
        template = template.replace("{{" + key + "}}", value)
    return template


def parse_turn(user: str, session_date: str, state: dict | None = None, history: list[str] | None = None,
               method: str = "few_shot", model: str | None = None, memory_lines: list[str] | None = None) -> dict:
    """Returns {"parsed": TurnParse|None, "problems": [...], "missing": [...], "recovery": "..."}."""
    prompt = build_prompt(method, user, session_date, state or {}, history or [], memory_lines)
    messages = [{"role": "user", "content": prompt}]
    result = llm_client.chat(messages, purpose="nlu", model=model, temperature=NLU_TEMPERATURE,
                             max_tokens=NLU_MAX_TOKENS, json_mode=True, prompt_version=f"nlu_{method}")
    parsed, error, repaired = check_format(result.text)
    recovery = "none" if parsed and not repaired else ("local_repair" if parsed else None)

    if parsed is None:                                   # rung 2: one re-ask with the exact error
        messages += [{"role": "assistant", "content": result.text},
                     {"role": "user", "content": f"That was not valid. Error: {error}\n"
                                                 "Return ONLY the corrected JSON object."}]
        retry = llm_client.chat(messages, purpose="nlu_retry", model=model, temperature=0.0,
                                max_tokens=NLU_MAX_TOKENS, json_mode=True, prompt_version=f"nlu_{method}")
        parsed, error, _ = check_format(retry.text)
        recovery = "reask" if parsed else "failed"       # rung 3 (ask the customer) happens upstream

    problems = check_rules(parsed, session_date) if parsed else [error]
    missing = missing_slots(parsed) if parsed else []
    logger.log_event("nlu_checked", method=method, recovery=recovery, problems=problems, missing=missing,
                     intents=[r.intent for r in parsed.requests] if parsed else None)
    return {"parsed": parsed, "problems": problems, "missing": missing, "recovery": recovery}
