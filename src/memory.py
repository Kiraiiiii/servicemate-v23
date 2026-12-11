"""Memory (Task 4b, 4c, 4d) with V23 scoping (shared family account vs each member's private facts).

Long-term facts live in the `memories` table:
  scope = 'account'        shared by everyone on the account (address, plan)
  scope = 'member:<id>'    private to one member (car preference, usual city)
A member only ever reads 'account' + their own 'member:<id>' rows. Saving needs consent.
"""
import json
import re
from datetime import date, datetime

import logger
from db import connect

SHARED_KEYS = {"address", "plan", "billing_address", "home_address"}   # always account-level
TOP_K = 5


def scope_for(key: str, scope_hint: str, member_id: str) -> str:
    """V23 decision: shared keys go to the account no matter what the model guessed."""
    if key in SHARED_KEYS or scope_hint == "account":
        return "account"
    return f"member:{member_id}"


def save(account_id: str, member_id: str, key: str, value: str, scope_hint: str,
         session_id: str, importance: int = 2) -> str:
    """Upsert: a changed fact replaces the old one (UNIQUE(account_id, scope, key))."""
    scope = scope_for(key, scope_hint, member_id)
    conn = connect()
    old = conn.execute("SELECT value FROM memories WHERE account_id=? AND scope=? AND key=?",
                       (account_id, scope, key)).fetchone()
    with conn:
        conn.execute(
            """INSERT INTO memories (account_id, scope, key, value, importance, consent, updated_at, source_session)
               VALUES (?,?,?,?,?,1,?,?)
               ON CONFLICT(account_id, scope, key) DO UPDATE SET value = excluded.value,
                   updated_at = excluded.updated_at, source_session = excluded.source_session""",
            (account_id, scope, key, value, importance, datetime.now().isoformat(timespec="seconds"), session_id))
    conn.close()
    logger.log_event("memory_saved", key=key, scope=scope, replaced=old is not None)
    return scope


def visible(account_id: str, member_id: str) -> list[dict]:
    """Everything this member is allowed to see: shared facts + their own private facts."""
    conn = connect()
    rows = conn.execute(
        "SELECT * FROM memories WHERE account_id = ? AND scope IN ('account', ?) ORDER BY scope, key",
        (account_id, f"member:{member_id}")).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def retrieve(account_id: str, member_id: str, query: str, session_date: str, k: int = TOP_K,
             method: str = "keyword") -> list[dict]:
    """Rank visible facts: keyword overlap with the request + importance + recency."""
    words = set(re.findall(r"[a-z]+", query.lower()))
    today = date.fromisoformat(session_date)

    def score(m):
        text_words = set(re.findall(r"[a-z]+", f"{m['key']} {m['value']}".lower().replace("_", " ")))
        overlap = len(words & text_words) if method == "keyword" else 0
        age_days = max((today - date.fromisoformat(m["updated_at"][:10])).days, 0)
        return 2 * overlap + m["importance"] + 1 / (1 + age_days)

    return sorted(visible(account_id, member_id), key=score, reverse=True)[:k]


def as_prompt(facts: list[dict], member_id: str) -> dict:
    """Compact form for prompts: {'shared': {...}, 'yours': {...}}."""
    return {"shared": {m["key"]: m["value"] for m in facts if m["scope"] == "account"},
            "yours": {m["key"]: m["value"] for m in facts if m["scope"] == f"member:{member_id}"}}


def describe(account_id: str, member_id: str) -> str:
    """Truthful answer to 'what do you remember about me?' read straight from the store."""
    facts = visible(account_id, member_id)
    if not facts:
        return "I don't have anything saved about you."
    nice = lambda m: f"{m['key'].replace('_', ' ')}: {m['value']}"
    shared = [nice(m) for m in facts if m["scope"] == "account"]
    private = [nice(m) for m in facts if m["scope"] != "account"]
    parts = []
    if private:
        parts.append("About you: " + "; ".join(private))
    if shared:
        parts.append("Shared on your family account: " + "; ".join(shared))
    return ". ".join(parts) + ". You can ask me to forget any of these."


def forget(account_id: str, member_id: str, what: str) -> list[dict]:
    """Delete matching facts this member can see, and scrub them from saved sessions too."""
    what_words = set(re.findall(r"[a-z]+", what.lower().replace("_", " ")))
    targets = [m for m in visible(account_id, member_id)
               if what_words & set(re.findall(r"[a-z]+", f"{m['key']} {m['value']}".lower().replace("_", " ")))]
    conn = connect()
    with conn:
        for m in targets:
            conn.execute("DELETE FROM memories WHERE memory_id = ?", (m["memory_id"],))
            # remove the value from this member's saved session states and summaries
            for row in conn.execute("SELECT session_id, state_json, summary FROM sessions WHERE account_id=? AND member_id=?",
                                    (account_id, member_id)).fetchall():
                pattern = re.compile(re.escape(m["value"]), re.I)
                new_state = pattern.sub("[forgotten]", row["state_json"]) if row["state_json"] else None
                new_summary = pattern.sub("[forgotten]", row["summary"]) if row["summary"] else row["summary"]
                conn.execute("UPDATE sessions SET state_json=?, summary=? WHERE session_id=?",
                             (new_state, new_summary, row["session_id"]))
    conn.close()
    logger.log_event("memory_forgotten", keys=[m["key"] for m in targets], scopes=[m["scope"] for m in targets])
    return targets


def scrub(lines: list[str], values: list[str]) -> list[str]:
    """Remove forgotten values from in-memory text (current chat history)."""
    for v in values:
        lines = [re.sub(re.escape(v), "[forgotten]", line, flags=re.I) for line in lines]
    return lines


# ------------------------------------------------------------------ short-term memory (Task 4b)
def short_term(history: list[str], strategy: str = "window", n: int = 6, summary: str = "") -> list[str]:
    """window: last n lines verbatim. summary: a running summary of older turns + last 2 lines."""
    if strategy == "window" or len(history) <= n:
        return history[-n:]
    return ([f"Summary of earlier turns: {summary}"] if summary else []) + history[-2:]


def summarize(lines: list[str], model=None) -> str:
    """LLM summary of older turns (used only by the 'summary' strategy)."""
    import llm_client
    if not lines:
        return ""
    out = llm_client.chat([{"role": "user", "content":
                            "Summarise this car-rental chat in at most 2 sentences. Keep cities, dates, car "
                            "types, booking IDs and prices exactly.\n\n" + "\n".join(lines)}],
                          purpose="stm_summary", model=model, temperature=0, max_tokens=600)
    return out.text.strip()


def session_summary(scratch: list) -> str:
    """Episodic memory: what actually happened in this session, from successful tool results only."""
    events = []
    for o in scratch:
        if o.get("type") == "observation" and o["result"].get("ok") and o["tool"] in (
                "make_reservation", "cancel_reservation"):
            r = o["result"]["reservation"]
            verb = "booked" if o["tool"] == "make_reservation" else "cancelled"
            events.append(f"{verb} {r['reservation_id']} ({r['car_id']}, {r['start_date']} to {r['end_date']})")
    return json.dumps(events)
