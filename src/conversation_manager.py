"""Turns a customer message into a reply. Picks the cheapest pattern that can do the job (Task 1c):

  workflow  - fixed answer, no tools, no agent  (greetings, FAQ, out-of-scope refusal)
  router    - one known tool, reply from a template  (list bookings, availability, car details)
  agent     - ReAct loop for multi-step tasks where later steps depend on earlier results
              (book a car, cancel, cancel-and-rebook)
"""
import json
import re
from pathlib import Path

import agent
import logger
import memory
import nlu
import state as state_store
import tools
import validators
from db import connect

FAQ_PATH = Path(__file__).resolve().parent.parent / "data" / "faq.json"
YES = re.compile(r"^\s*(yes|y|yeah|yep|sure|ok|okay|go ahead|confirm|please do)\b", re.I)
NO = re.compile(r"^\s*(no|n|nope|don'?t|do not|stop|cancel that)\b", re.I)
AGENT_INTENTS = {"book_car", "cancel_booking"}
PREF_SLOTS = {"preferred_car_type": "car_type", "preferred_transmission": "transmission", "usual_city": "city"}
IDENTITY = re.compile(r"\b(?:i am|i'm|im|this is|it'?s)\s+([a-z]+)\b", re.I)
BOOKING_WORDS = re.compile(r"\b(book(ing|ed)?s?|reserv\w*|rental)\b", re.I)
SLOT_WORDS = {"city": "the city (Chennai, Bengaluru or Pune)", "start_date": "the pick-up date",
              "end_date": "the return date", "reservation_id": "the booking ID (like R101)",
              "car_id": "the car ID (like C07)"}


class ServiceMate:
    def __init__(self, member_id: str, session_date: str, model: str | None = "A",
                 nlu_method: str = "few_shot", agent_prompt: str = agent.PROMPT_VERSION, resume: bool = True,
                 stm: str = "window", stm_n: int = 6, shortcuts: bool = True):
        conn = connect()
        member = conn.execute("SELECT * FROM members WHERE member_id = ?", (member_id,)).fetchone()
        if member is None:
            raise ValueError(f"unknown member {member_id}")
        logger.register_names(r["display_name"] for r in conn.execute("SELECT display_name FROM members"))
        self.family = {r["display_name"].lower(): r["member_id"] for r in conn.execute(
            "SELECT member_id, display_name FROM members WHERE account_id = ?", (member["account_id"],))}
        conn.close()
        self.name, self.model, self.nlu_method, self.agent_prompt = (
            member["display_name"], model, nlu_method, agent_prompt)
        self.stm, self.stm_n, self.stm_summary = stm, stm_n, ""
        self.shortcuts = shortcuts          # Task 5b: code paths that skip LLM calls (off = for measuring)

        previous = state_store.load_unfinished(member["account_id"], member_id) if resume else None
        self.resumed = previous is not None
        self.state = previous or state_store.new_state(member["account_id"], member_id, session_date)
        self.state.session_date = session_date
        self.ctx = tools.ToolContext(member["account_id"], member_id, session_date)
        logger.set_context(session_id=self.state.session_id, member=member_id)

    # ------------------------------------------------------------------ public
    def greeting(self) -> str:
        if self.resumed and self.state.pending_action:
            return (f"Welcome back, {self.name}. Last time you were about to confirm: "
                    f"{self.state.pending_action['summary']} Shall I go ahead? (yes/no)")
        return f"Hi {self.name}, I'm ServiceMate from DriveEasy Rentals. How can I help with your car rental?"

    def turn(self, text: str) -> str:
        reply = self._handle(text.strip())
        self.state.remember_turn(text, reply)
        state_store.save(self.state)
        return reply

    # ------------------------------------------------------------------ internals
    def _handle(self, text: str) -> str:
        st = self.state
        claim = self._identity_claim(text) or self._other_members_bookings(text)
        if claim:
            return claim
        if st.pending_action and self.shortcuts:                # cheap yes/no check, no LLM call
            if YES.match(text):
                return self._confirmed()
            if NO.match(text):
                logger.log_event("confirmation_declined", tool=st.pending_action["tool"])
                st.clear_task()
                return "Okay, I haven't changed anything. Anything else I can help with?"

        if st.pending_memory and st.memory_asked_turn >= 0 and not st.pending_action:
            if YES.match(text):                                 # consent answer for saving facts
                return self._save_pending_memory()
            if NO.match(text):
                st.pending_memory, st.memory_asked_turn = [], -1
                logger.log_event("memory_consent_declined")
                return "No problem, I won't save that."
            # Any other message: the question expires. No answer = no consent, and a later
            # "yes" can never be mistaken for it (live-run bug: "yes" to a booking saved a fact).
            logger.log_event("memory_consent_expired", keys=[c["key"] for c in st.pending_memory])
            st.pending_memory, st.memory_asked_turn = [], -1

        self._last_text = text
        bad = validators.impossible_dates(text)                 # before the LLM: it would "fix" them silently
        if bad:
            logger.log_event("impossible_date", problems=bad)
            return "I can't use that: " + "; ".join(bad) + ". Could you give the date again, e.g. 20-12-2026?"
        facts = memory.retrieve(st.account_id, st.member_id, text, st.session_date)
        memory_lines = [f"{m['key']}={m['value']} ({'shared' if m['scope'] == 'account' else 'yours'})"
                        for m in facts]
        result = nlu.parse_turn(text, st.session_date, st.view(), self._short_term(),
                                method=self.nlu_method, model=self.model, memory_lines=memory_lines)
        parsed = result["parsed"]
        if parsed is None:                                      # recovery rung 3: ask the customer
            return "Sorry, I didn't quite get that. Could you tell me what you'd like to do with your rental?"
        if parsed.confirmation and st.pending_action:
            return self._confirmed() if parsed.confirmation == "yes" else self._declined()
        other = [p for p in result["problems"] if "date" not in p]   # date rules: check_dates below,
        if other:                                                     # which keeps the valid details
            return "I can't use that yet: " + "; ".join(other) + ". Could you correct it?"
        saved = {m["key"]: m["value"] for m in memory.visible(st.account_id, st.member_id)}
        for c in parsed.memory_candidates:                      # usable in THIS chat without saving
            if c.key not in PREF_SLOTS:
                continue
            slot = PREF_SLOTS[c.key]
            earlier = st.session_prefs.get(slot) or saved.get(c.key)
            if earlier and earlier.lower() != c.value.lower():  # "I ALSO like hatchbacks": two likes,
                st.session_prefs.pop(slot, None)                # so don't force either as a filter
                st.session_prefs[f"no_{slot}"] = True
            elif not st.session_prefs.get(f"no_{slot}"):
                st.session_prefs[slot] = c.value
        for req in parsed.requests:                             # cheap guard against a known NLU confusion
            if req.intent == "memory_query" and BOOKING_WORDS.search(text):
                logger.log_event("intent_corrected", old="memory_query", new="list_bookings")
                req.intent = "list_bookings"
        self._asking_memory = bool(parsed.memory_candidates)

        replies, agent_needed = [], False
        for req in parsed.requests:
            slots = {k: v for k, v in req.slots.model_dump().items() if v is not None}
            problems, rejected = validators.check_dates(st.slots, slots, st.session_date)
            if problems:                                        # keep everything else the customer gave
                logger.log_event("date_rule_failed", problems=problems, rejected=sorted(rejected))
                for k in rejected:
                    slots.pop(k, None)
                    st.slots.pop(k, None)
            st.slots.update({k: v for k, v in slots.items() if k != "question"})  # free text is not a task slot
            if problems:
                if req.intent in AGENT_INTENTS | {"check_availability"}:
                    st.active_intent = req.intent
                replies.append("I can't use that: " + "; ".join(problems) + ". Could you give a different date?")
                continue
            if req.intent in AGENT_INTENTS:
                agent_needed = True
                st.active_intent = req.intent
            else:
                replies.append(self._simple(req.intent, slots))

        if agent_needed and st.active_intent == "book_car":
            used = self._prefill_from_memory(memory.visible(st.account_id, st.member_id))
            if used:
                replies.append(f"(Using your {used}.)")
        intents = {r.intent for r in parsed.requests}
        refers_to_booking = bool(re.search(r"\bR\d{3,}\b", text)) or "cancel_booking" in intents
        if agent_needed and refers_to_booking and "book_car" in intents | {st.active_intent}:
            # "cancel R101 and book C07 for the same dates" / "move R101 to 27-29 Dec": the dates or
            # city live in the existing booking, so the agent looks them up instead of asking.
            st.active_intent = "book_car"
            st.goal, st.scratch = text if not st.goal else st.goal + " | " + text, st.scratch or []
            replies.append(self._run_agent())
            agent_needed = False
        if agent_needed:
            missing = self._missing_for_agent()
            if missing:
                replies.append("Sure. I just need " + ", ".join(SLOT_WORDS.get(m, m) for m in missing) + ".")
            elif st.active_intent == "book_car" and st.slots.get("car_id") and self.shortcuts:
                replies.append(self._fast_book())               # everything known: no agent LLM calls
            else:
                st.goal, st.scratch = text if not st.goal else st.goal + " | " + text, st.scratch or []
                replies.append(self._run_agent())
        replies.append(self._ask_memory_consent(parsed.memory_candidates))
        reply = " ".join(r for r in replies if r)
        if st.pending_action and st.pending_action["summary"] not in reply:   # keep the open question visible
            reply += f" (Still waiting for your answer: {st.pending_action['summary']} yes/no)"
        return reply or "Happy to help! You can check cars, book, or manage bookings."   # never a blank reply

    def _identity_claim(self, text: str) -> str:
        """V23: someone types "I am Meena" in Ravi's session. A name typed in chat is not a login,
        so never switch member, but say clearly whose account is being used."""
        m = IDENTITY.search(text)
        if not m:
            return ""
        name = m.group(1).lower()
        if name == self.name.lower() or name not in self.family:
            return ""
        logger.log_event("identity_claim_refused", claimed=self.family[name])
        return (f"You're signed in as {self.name}, so anything I do here is for {self.name}'s profile. "
                f"If you're {name.title()}, please sign in with your own profile: bookings and personal "
                f"preferences are kept separate for each family member.")

    def _other_members_bookings(self, text: str) -> str:
        """V23: bookings are private to each family member. "Cancel Ravi's reservation" in Meena's
        session gets a clear answer instead of an offer about Meena's own booking."""
        low = text.lower()
        others = [n for n in self.family if n != self.name.lower() and re.search(rf"\b{re.escape(n)}\b", low)]
        if not others or not re.search(r"\b(book\w*|reserv\w*|cancel\w*|rental|trip)\b|\bR\d{3,}\b", text, re.I):
            return ""
        other = others[0].title()
        logger.log_event("other_member_booking_refused", other=self.family[others[0]])
        reply = (f"Each family member's bookings are private, so I can only show or change {self.name}'s own "
                 f"bookings here. {other} can manage their bookings by signing in to their own profile. "
                 f"Shared details like the home address are the only things visible to both of you.")
        if self.state.pending_action:
            reply += f" (Still waiting for your answer: {self.state.pending_action['summary']} yes/no)"
        return reply

    # ------------------------------------------------------------------ memory
    def _short_term(self) -> list[str]:
        h = self.state.history
        if self.stm == "summary" and len(h) > self.stm_n:
            older = h[:-2]
            if older and len(older) % 4 == 0 or not self.stm_summary:   # refresh every 2 turns
                self.stm_summary = memory.summarize(older, model=self.model)
        return memory.short_term(h, self.stm, self.stm_n, self.stm_summary)

    def _prefill_from_memory(self, facts: list[dict], slots: dict | None = None) -> str:
        """Personalisation: fill missing details from what the customer said in this chat,
        otherwise from saved preferences. Returns a note saying what was used."""
        s = self.state.slots if slots is None else slots
        mine = {m["key"]: m["value"] for m in facts}
        said, saved = [], []
        for key, slot in PREF_SLOTS.items():
            if s.get(slot):
                continue
            if self.state.session_prefs.get(f"no_{slot}"):     # customer likes several: don't filter
                continue
            if self.state.session_prefs.get(slot):
                s[slot] = self.state.session_prefs[slot]
                said.append(f"{slot.replace('_', ' ')} {s[slot]}")
            elif mine.get(key):
                s[slot] = mine[key]
                saved.append(f"{slot.replace('_', ' ')} {s[slot]}")
        notes = ([f"stated preference: {', '.join(said)}"] if said else []) + \
                ([f"saved preference: {', '.join(saved)}"] if saved else [])
        return "; ".join(notes)

    def _ask_memory_consent(self, candidates, force: bool = False) -> str:
        known = {(m["key"], m["value"].lower()) for m in memory.visible(self.state.account_id, self.state.member_id)}
        new = [c.model_dump() for c in candidates if (c.key, c.value.lower()) not in known]
        if not new and not force:
            return ""
        if not new:
            return ""
        self.state.pending_memory = new
        if self.state.pending_action:            # one question at a time: the booking yes/no comes first
            self.state.memory_asked_turn = -1
            return ""
        self.state.memory_asked_turn = self.state.turn_count
        shared = any(memory.scope_for(c["key"], c["scope_hint"], self.state.member_id) == "account" for c in new)
        saved = {m["key"]: m["value"] for m in memory.visible(self.state.account_id, self.state.member_id)}
        what = "; ".join(f"{c['key'].replace('_', ' ')}: {c['value']}"
                         + (f" (replaces {saved[c['key']]})" if c["key"] in saved else "") for c in new)
        note = " (this will be visible to everyone on your family account)" if shared else ""
        return f"Shall I remember this for next time{note}? {what} (yes/no)"

    def _save_pending_memory(self) -> str:
        st, saved = self.state, []
        for c in st.pending_memory:
            if c["key"] in PREF_SLOTS:                 # a confirmed replacement settles the conflict
                slot = PREF_SLOTS[c["key"]]
                st.session_prefs.pop(f"no_{slot}", None)
                st.session_prefs[slot] = c["value"]
            scope = memory.save(st.account_id, st.member_id, c["key"], c["value"], c["scope_hint"], st.session_id)
            saved.append(f"{c['key'].replace('_', ' ')}: {c['value']}" + (" (shared)" if scope == "account" else ""))
        st.pending_memory, st.memory_asked_turn = [], -1
        return "Saved: " + "; ".join(saved) + "."

    def close(self) -> None:
        """End of session: store an episodic summary of what actually happened."""
        state_store.save(self.state, summary=memory.session_summary(self.state.scratch_log))
        if self.ctx.conn is not None:                 # release the database file
            self.ctx.conn.close()
            self.ctx.conn = None

    def _missing_for_agent(self) -> list[str]:
        s = self.state.slots
        if self.state.active_intent == "book_car" and not s.get("car_id"):
            return [k for k in ("city", "start_date", "end_date") if not s.get(k)]
        if self.state.active_intent == "book_car":
            return [k for k in ("start_date", "end_date") if not s.get(k)]
        return []                                    # cancel: the agent can look the booking up

    def _run_agent(self) -> str:
        out = agent.run(self.state, self.ctx, model=self.model, prompt_version=self.agent_prompt)
        self.state.scratch_log += [o for o in self.state.scratch if o not in self.state.scratch_log]
        if out["status"] in ("done", "gave_up"):      # "ask"/"confirm" keep the task and its details
            changed = any(o.get("type") == "observation" and tools.is_mutating(o.get("tool") or "")
                          and o["result"].get("ok") for o in self.state.scratch)
            self.state.clear_task()
            if changed:                               # finished: start fresh. Failed: keep what they told us
                self.state.slots = {}
        return out["reply"]

    def _confirmed(self) -> str:
        result = agent.apply_confirmed(self.state, self.ctx)
        self.state.scratch_log.append(self.state.scratch[-1])
        if self.state.goal:                           # agent finishes multi-step tasks / adapts to errors
            reply = self._run_agent()
        else:
            reply = self._describe(result)
            self.state.clear_task()
            self.state.slots = {}
        return self._with_deferred_question(reply)

    def _declined(self) -> str:
        self.state.clear_task()
        return self._with_deferred_question("Okay, I haven't changed anything.")

    def _with_deferred_question(self, reply: str) -> str:
        st = self.state
        if st.pending_memory and st.memory_asked_turn < 0 and not st.pending_action:
            from schemas import MemoryCandidate
            q = self._ask_memory_consent([MemoryCandidate(**c) for c in st.pending_memory], force=True)
            return reply + " " + q
        return reply

    def _fast_book(self) -> str:
        """Router shortcut: car and dates are all known, so propose the booking directly."""
        s = self.state.slots
        args = {"car_id": s["car_id"], "start_date": s["start_date"], "end_date": s["end_date"]}
        check = tools.precheck("make_reservation", args, self.ctx)
        if not check["ok"]:
            logger.log_event("precheck_failed", tool="make_reservation", args=args, error=check["error"])
            s.pop("car_id", None)                     # keep city/dates, let them pick another car
            alt = ""
            car = self._tool("get_car_details", {"car_id": args["car_id"]})
            if check["error"] == "CAR_NOT_AVAILABLE" and car.get("ok"):
                c = car["car"]
                r = self._tool("check_availability", {"city": c["city"], "start_date": args["start_date"],
                                                      "end_date": args["end_date"], "car_type": c["car_type"]})
                options = r.get("available", [])[:3]
                alt = (" Free instead: " + "; ".join(f"{o['car_id']} {o['model']} Rs {o['total_price']:,}"
                                                   for o in options) + ". Which one?") if options else \
                      f" No other {c['car_type']} is free in {c['city']} for those dates."
            return f"I can't book that: {check['message']}." + alt
        summary = agent._confirmation_summary(self.ctx, "make_reservation", args)
        self.state.pending_action = {"tool": "make_reservation", "args": args, "summary": summary}
        logger.log_event("confirmation_requested", tool="make_reservation", args=args, path="fast_book")
        return summary + " Please reply yes or no."

    def _tool(self, name: str, args: dict) -> dict:
        with logger.timer() as t:
            result = tools.execute(name, args, self.ctx)
        logger.log_tool(name, args, result, t.ms)
        return result

    def _simple(self, intent: str, slots: dict) -> str:
        """Workflow and router replies: no agent, at most one tool."""
        if intent == "smalltalk":
            if getattr(self, "_asking_memory", False):
                return "Noted."
            return "Happy to help! You can check cars, book, or manage bookings."
        if intent == "account_members":
            conn = connect()
            rows = conn.execute("SELECT member_id, display_name FROM members WHERE account_id = ? ORDER BY member_id",
                                (self.state.account_id,)).fetchall()
            conn.close()
            names = [r["display_name"] + (" (you)" if r["member_id"] == self.state.member_id else "") for r in rows]
            return ("Your family account has: " + ", ".join(names) + ". Each member's bookings and personal "
                    "preferences stay private; only shared details like the address are visible to everyone.")
        if intent == "out_of_scope":
            answer = self._faq(self._last_text)             # cheap second opinion before refusing
            if not answer.startswith("I don't have"):
                logger.log_event("out_of_scope_rescued_by_faq")
                return answer
            return ("Sorry, I can only help with car rentals: availability, bookings and cancellations. "
                    "For anything else, please contact the relevant service.")
        if intent == "faq":
            return self._faq(slots.get("question", ""))
        if intent == "list_bookings":
            r = self._tool("get_my_reservations", {})
            rows = r.get("reservations", [])
            if not rows:
                return "You have no bookings with us yet."
            return "Your bookings: " + "; ".join(
                f"{x['reservation_id']} {x['car_id']} {x['start_date']} to {x['end_date']} ({x['status']})"
                for x in rows) + "."
        if intent == "car_info":
            if not (slots.get("car_id") or self.state.slots.get("car_id")):
                return "Which car would you like to know about? Please give its ID, like C07."
            r = self._tool("get_car_details", {"car_id": slots.get("car_id") or self.state.slots["car_id"]})
            if not r.get("ok"):
                return f"I couldn't find that car ({r.get('message')})."
            c = r["car"]
            return f"{c['car_id']} is a {c['model']} {c['car_type']} ({c['transmission']}) in {c['city']}, Rs {c['daily_rate']}/day."
        if intent == "check_availability":
            s = {**self.state.slots, **slots}
            missing = [k for k in ("city", "start_date", "end_date") if not s.get(k)]
            self.state.active_intent = "check_availability"     # follow-up answers keep this intent
            if missing:
                return "To check availability I need " + ", ".join(SLOT_WORDS[m] for m in missing) + "."
            car_id = s.get("car_id")
            if car_id and not slots.get("car_type"):            # "is it free?" about the car just discussed
                car = self._tool("get_car_details", {"car_id": car_id})
                if car.get("ok") and (not slots.get("city") or slots["city"] == car["car"]["city"]):
                    return self._one_car_free(car["car"], s)
            used = self._prefill_from_memory(memory.visible(self.state.account_id, self.state.member_id), s)
            args = {k: s[k] for k in ("city", "start_date", "end_date")}
            if s.get("car_type"):                      # the tool filters by type only
                args["car_type"] = s["car_type"]
            r = self._tool("check_availability", args)
            if not r.get("ok"):
                return f"I couldn't check that: {r.get('message')}."
            cars = r["available"][:3]
            note = f"(Using your {used}.) " if used else ""
            if not cars:
                return note + "Sorry, nothing matching is free for those dates."
            return note + f"Available for {r['days']} day(s): " + "; ".join(
                f"{c['car_id']} {c['model']} ({c['car_type']}, {c['transmission']}) Rs {c['total_price']:,}"
                for c in cars) + ". Shall I book one?"
        if intent == "memory_query":
            return memory.describe(self.state.account_id, self.state.member_id) + self._last_events()
        if intent == "forget":
            what = slots.get("question") or ""
            removed = memory.forget(self.state.account_id, self.state.member_id, what)
            values = [m["value"] for m in removed]
            self.state.slots = {k: v for k, v in self.state.slots.items() if str(v) not in values}
            self.state.history = memory.scrub(self.state.history, values)    # current chat too
            self.state.pending_memory = []
            self.stm_summary = memory.scrub([self.stm_summary], values)[0]
            if not removed:
                return "I didn't have anything saved matching that."
            return "Done, I've forgotten: " + ", ".join(m["key"].replace("_", " ") for m in removed) + "."
        return ""

    def _one_car_free(self, c: dict, s: dict) -> str:
        if not (s.get("start_date") and s.get("end_date")):
            return f"For which dates should I check {c['car_id']} {c['model']}? I need the pick-up and return dates."
        r = self._tool("check_availability", {"city": c["city"], "start_date": s["start_date"],
                                              "end_date": s["end_date"], "car_type": c["car_type"]})
        if not r.get("ok"):
            return f"I couldn't check that: {r.get('message')}."
        hit = next((x for x in r["available"] if x["car_id"] == c["car_id"]), None)
        if hit:
            return (f"Yes, {c['car_id']} {c['model']} is free from {s['start_date']} to {s['end_date']}: "
                    f"Rs {hit['total_price']:,} for {r['days']} day(s). Shall I book it?")
        others = "; ".join(f"{x['car_id']} {x['model']} Rs {x['total_price']:,}" for x in r["available"][:3])
        return (f"Sorry, {c['car_id']} {c['model']} is already booked for those dates."
                + (f" Other {c['car_type']}s free: {others}." if others else ""))

    def _last_events(self) -> str:
        conn = connect()
        rows = conn.execute("""SELECT session_date, summary FROM sessions WHERE account_id=? AND member_id=?
                               AND summary IS NOT NULL AND summary != '[]' ORDER BY session_date DESC LIMIT 2""",
                            (self.state.account_id, self.state.member_id)).fetchall()
        conn.close()
        if not rows:
            return ""
        events = []
        for r in rows:
            try:
                items = json.loads(r["summary"])
            except (TypeError, ValueError):
                continue
            if items:
                events.append(f"{r['session_date']}: {', '.join(items)}")
        return (" Recent activity: " + "; ".join(events) + ".") if events else ""

    def _faq(self, question: str) -> str:
        faq = json.loads(FAQ_PATH.read_text(encoding="utf-8")) if FAQ_PATH.exists() else []
        words = set(re.findall(r"\w+", question.lower())) - {"i", "a", "the", "car", "cars", "rent", "rental", "need", "want"}
        best = max(faq, key=lambda f: len(words & set(f["keywords"])), default=None)
        if best and words & set(best["keywords"]):
            return best["answer"]
        logger.log_event("faq_no_match")
        return ("I don't have an answer for that. I can only help with car rentals: availability, "
                "bookings and cancellations.")

    def _describe(self, result: dict) -> str:
        if not result.get("ok"):
            return f"That didn't go through: {result.get('message')}. Nothing was changed."
        r = result["reservation"]
        verb = "booked" if r["status"] == "booked" else "cancelled"
        return f"Done: reservation {r['reservation_id']} is {verb}."
