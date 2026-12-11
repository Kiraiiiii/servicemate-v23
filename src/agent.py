"""Hand-written ReAct loop (think -> act -> observe -> repeat) and a simpler baseline (Task 3b, 3c).

The LLM proposes one JSON step at a time. The code runs tools through tools.execute(), feeds the
result back as an observation, and enforces the stop rules. Data-changing calls are never run
here directly: they become a pending_action that the customer must confirm.
"""
import json
import re
from pathlib import Path

import llm_client
import logger
import tools
from state import ConversationState

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"
MAX_STEPS = 6                 # longest planned task (find booking -> check -> cancel -> book -> reply) + margin
MAX_SAME_ERROR = 2            # stop after the same error code twice in a row
AGENT_TEMPERATURE = 0.2
PROMPT_VERSION = "agent_system_v2"   # v2 = v1 + "never ask to confirm in prose" (fixes live-run failure)
# Phrases that CLAIM an action happened (listing an old cancelled booking is not a claim).
CLAIM_BOOK = r"\b(i'?ve|i have|has been|have been|is now|successfully)\s+(booked|reserved)\b|\bbooking (is )?confirmed\b"
CLAIM_CANCEL = r"\b(i'?ve|i have|has been|have been|is now|successfully)\s+cancell?ed\b"
# The model sometimes ASKS "shall I book C07?" in prose instead of calling make_reservation.
# A prose question can't be confirmed safely, so the code turns it into a real pending action.
OFFER_BOOK = r"(shall i|should i|would you like|do you want|want me to|like me to|can i)[^?]{0,80}(book|reserv|proceed|go ahead)"
OFFER_CANCEL = r"(shall i|should i|would you like|do you want|want me to)[^?]{0,60}cancel"


def _system_prompt(state: ConversationState, version: str = PROMPT_VERSION) -> str:
    text = (PROMPTS / f"{version}.md").read_text(encoding="utf-8")
    tool_lines = "\n".join(f"- {t['name']}: {t['description']} args={json.dumps(t['parameters']['properties'])}"
                           for t in tools.TOOL_SCHEMAS)
    return (text.replace("{{tools}}", tool_lines)
                .replace("{{session_date}}", state.session_date)
                .replace("{{member_id}}", state.member_id))


def _parse_step(text: str) -> dict | None:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    a, b = text.find("{"), text.rfind("}")
    try:
        step = json.loads(text[a:b + 1]) if a != -1 else None
    except json.JSONDecodeError:
        return None
    if not isinstance(step, dict) or not ("final" in step or isinstance(step.get("action"), dict)):
        return None
    return step


def _confirmation_summary(ctx: tools.ToolContext, tool: str, args: dict) -> str:
    """Built in code from the database, so the price the customer confirms is the real one."""
    if tool == "make_reservation":
        car = tools.execute("get_car_details", {"car_id": args.get("car_id")}, ctx)
        if car.get("ok"):
            from datetime import date
            try:
                days = (date.fromisoformat(args["end_date"]) - date.fromisoformat(args["start_date"])).days
                c = car["car"]
                return (f"Book {c['model']} ({c['car_id']}, {c['car_type']}, {c['transmission']}) in {c['city']} "
                        f"from {args['start_date']} to {args['end_date']} ({days} days) for "
                        f"Rs {c['daily_rate'] * days:,}?")
            except (KeyError, ValueError):
                pass
        return f"Book car {args.get('car_id')} from {args.get('start_date')} to {args.get('end_date')}?"
    if tool == "cancel_reservation":
        return f"Cancel reservation {args.get('reservation_id')}?"
    return f"Run {tool} with {args}?"


def honesty_guard(reply: str, scratch: list) -> str:
    """Never claim a booking/cancellation, or quote a booking ID, that no successful tool result shows."""
    seen_text = json.dumps([o for o in scratch if o.get("type") == "observation"])  # IDs seen in any step
    booked = any(o.get("tool") == "make_reservation" and o["result"].get("ok") for o in scratch
                 if o.get("type") == "observation")
    cancelled = any(o.get("tool") == "cancel_reservation" and o["result"].get("ok") for o in scratch
                    if o.get("type") == "observation")
    unknown_ids = [rid for rid in re.findall(r"\bR\d{3,}\b", reply) if rid not in seen_text]
    claims_booked = re.search(CLAIM_BOOK, reply, re.I) and not booked
    claims_cancel = re.search(CLAIM_CANCEL, reply, re.I) and not cancelled
    if unknown_ids or claims_booked or claims_cancel:
        logger.log_event("honesty_guard_blocked", reply=reply, unknown_ids=unknown_ids)
        return ("Sorry, I couldn't confirm that the change went through, so I haven't made any claim about it. "
                "Nothing was changed that I can verify. Would you like me to try again?")
    return reply


def _promote_offer(reply: str, state: ConversationState, ctx: tools.ToolContext) -> dict | None:
    """If the final reply asks for a yes/no on ONE booking or cancellation, make it a real pending
    action (same confirmation gate, price rebuilt from the DB). Returns None if it isn't such an offer."""
    question = next((q for q in re.split(r"\n+|(?<=[.!?])\s+", reply) if "?" in q), "")
    if re.search(OFFER_BOOK, question, re.I):
        cars = list(dict.fromkeys(re.findall(r"\bC\d{2}\b", question))) or \
            list(dict.fromkeys(re.findall(r"\bC\d{2}\b", reply)))
        s = state.slots
        car = cars[0] if len(cars) == 1 else (s.get("car_id") if not cars else None)
        if car and s.get("start_date") and s.get("end_date"):
            tool, args = "make_reservation", {"car_id": car, "start_date": s["start_date"], "end_date": s["end_date"]}
        else:
            return None
    elif re.search(OFFER_CANCEL, question, re.I):
        ids = list(dict.fromkeys(re.findall(r"\bR\d{3,}\b", reply)))
        if len(ids) != 1:
            return None
        tool, args = "cancel_reservation", {"reservation_id": ids[0]}
    else:
        return None
    if not tools.precheck(tool, args, ctx)["ok"]:
        return None
    summary = _confirmation_summary(ctx, tool, args)
    state.pending_action = {"tool": tool, "args": args, "summary": summary}
    logger.log_event("offer_promoted_to_confirmation", tool=tool, args=args, model_reply=reply)
    logger.log_event("confirmation_requested", tool=tool, args=args)
    intro = reply[:reply.find(question)].strip() if question and question in reply else ""
    return {"reply": (intro + "\n" if intro else "") + summary + " Please reply yes or no.",
            "status": "confirm", "steps": 0}


def run(state: ConversationState, ctx: tools.ToolContext, model: str | None = None,
        prompt_version: str = PROMPT_VERSION) -> dict:
    """Continue the agent task in state.goal. Returns {"reply": str, "status": "done|confirm|gave_up"}."""
    seen_calls, last_errors = set(), []
    for o in state.scratch:                                    # after a resume, keep history of calls
        if o.get("type") == "observation":
            seen_calls.add(json.dumps([o["tool"], o["args"]], sort_keys=True))

    for step_no in range(MAX_STEPS):
        messages = [{"role": "system", "content": _system_prompt(state, prompt_version)},
                    {"role": "user", "content": json.dumps({
                        "task": state.goal, "known_details": state.slots,
                        "steps_so_far": state.scratch[-8:]}, ensure_ascii=False)}]
        out = llm_client.chat(messages, purpose="agent_step", model=model, temperature=AGENT_TEMPERATURE,
                              max_tokens=1000, json_mode=True, prompt_version=prompt_version)
        step = _parse_step(out.text)
        if step is None:                                        # invalid step: tell the model, try again
            state.scratch.append({"type": "observation", "tool": None, "args": None,
                                  "result": {"ok": False, "error": "BAD_STEP",
                                             "message": "Return one JSON object with action or final."}})
            continue
        state.scratch.append({"type": "thought", "text": step.get("thought", "")})

        if "final" in step:                                     # STOP 1: task finished
            reply = honesty_guard(str(step["final"]), state.scratch)
            promoted = _promote_offer(reply, state, ctx)
            if promoted:
                return promoted
            status = "ask" if reply.rstrip().endswith("?") else "done"   # a question keeps the task open
            return {"reply": reply, "status": status, "steps": step_no + 1}

        tool, args = step["action"].get("tool"), step["action"].get("args") or {}
        key = json.dumps([tool, args], sort_keys=True)
        if key in seen_calls:                                   # adapt: never repeat an identical call
            state.scratch.append({"type": "observation", "tool": tool, "args": args,
                                  "result": {"ok": False, "error": "REPEAT_BLOCKED",
                                             "message": "You already made this exact call. Choose differently."}})
            continue
        seen_calls.add(key)

        if tools.is_mutating(tool):                             # STOP 2: needs the customer's yes
            check = tools.precheck(tool, args, ctx)             # ...but only if it can succeed
            if not check["ok"]:
                logger.log_event("precheck_failed", tool=tool, args=args, error=check["error"])
                state.scratch.append({"type": "observation", "tool": tool, "args": args, "result": check})
                last_errors = (last_errors + [check["error"]])[-MAX_SAME_ERROR:]
                if len(last_errors) == MAX_SAME_ERROR and len(set(last_errors)) == 1:
                    break
                continue
            summary = _confirmation_summary(ctx, tool, args)
            state.pending_action = {"tool": tool, "args": args, "summary": summary}
            logger.log_event("confirmation_requested", tool=tool, args=args)
            return {"reply": summary + " Please reply yes or no.", "status": "confirm", "steps": step_no + 1}

        with logger.timer() as t:
            result = tools.execute(tool, args, ctx)
        logger.log_tool(tool, args, result, t.ms)
        state.scratch.append({"type": "observation", "tool": tool, "args": args, "result": result})

        last_errors = (last_errors + [result.get("error")])[-MAX_SAME_ERROR:] if not result.get("ok") else []
        if len(last_errors) == MAX_SAME_ERROR and len(set(last_errors)) == 1:
            break                                               # STOP 3: same error repeating

    logger.log_event("agent_gave_up", goal=state.goal)            # STOP 4: step limit / repeated errors
    return {"reply": "I'm sorry, I couldn't complete that. No booking or cancellation was made. "
                     "Could you check the details, or try different dates or another car?",
            "status": "gave_up", "steps": MAX_STEPS}


def apply_confirmed(state: ConversationState, ctx: tools.ToolContext) -> dict:
    """The customer said yes: run exactly the pending action, then record the observation."""
    action = state.pending_action
    ctx.confirmed_action = {"tool": action["tool"], "args": action["args"]}
    with logger.timer() as t:
        result = tools.execute(action["tool"], action["args"], ctx)
    logger.log_tool(action["tool"], action["args"], result, t.ms)
    ctx.confirmed_action = None
    state.pending_action = None
    state.scratch.append({"type": "observation", "tool": action["tool"], "args": action["args"],
                          "result": result})
    return result


# ------------------------------------------------------------------ baseline (Task 3c)
def run_baseline(goal: str, state: ConversationState, ctx: tools.ToolContext, model: str | None = None,
                 auto_confirm: bool = True) -> dict:
    """Single-shot planner: ONE LLM call writes the whole tool plan up front; the code runs it
    without looking at results (no observe/adapt). auto_confirm is for offline comparison runs."""
    prompt = (_system_prompt(state) + "\n\nInstead of single steps, return ONE JSON object: "
              '{"plan": [{"tool": ..., "args": {...}}, ...], "final": "<reply assuming all steps succeed>"}')
    out = llm_client.chat([{"role": "system", "content": prompt},
                           {"role": "user", "content": json.dumps({"task": goal, "known_details": state.slots})}],
                          purpose="baseline_plan", model=model, temperature=AGENT_TEMPERATURE,
                          max_tokens=1500, json_mode=True, prompt_version="baseline")
    try:
        plan = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", out.text.strip()))
    except json.JSONDecodeError:
        return {"reply": "Sorry, I couldn't plan that.", "status": "gave_up", "results": []}
    results = []
    for call in plan.get("plan", []):
        tool, args = call.get("tool"), call.get("args") or {}
        if tools.is_mutating(tool) and auto_confirm:
            ctx.confirmed_action = {"tool": tool, "args": args}
        with logger.timer() as t:
            result = tools.execute(tool, args, ctx)
        logger.log_tool(tool, args, result, t.ms)
        ctx.confirmed_action = None
        results.append({"tool": tool, "args": args, "result": result})
    return {"reply": plan.get("final", ""), "status": "done", "results": results}
