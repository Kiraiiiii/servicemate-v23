"""Conversation state, kept OUTSIDE the LLM (Task 4a) and saved after every turn.

Saving it to the sessions table is what lets an interrupted task continue after a restart (Task 3d).
"""
import json
import uuid
from dataclasses import asdict, dataclass, field

from db import connect


@dataclass
class ConversationState:
    session_id: str
    account_id: str
    member_id: str
    session_date: str
    active_intent: str | None = None
    slots: dict = field(default_factory=dict)            # details collected so far
    goal: str | None = None                              # the multi-step task the agent is working on
    scratch: list = field(default_factory=list)          # agent thoughts + observations for that task
    pending_action: dict | None = None                   # {"tool", "args", "summary"} waiting for yes/no
    pending_memory: list = field(default_factory=list)   # facts waiting for consent to be saved
    history: list = field(default_factory=list)          # "Customer: ..." / "ServiceMate: ..." lines
    scratch_log: list = field(default_factory=list)      # every observation this session (episodic summary)
    session_prefs: dict = field(default_factory=dict)    # preferences said in THIS chat (used even without consent)
    memory_asked_turn: int = -1                          # turn the consent question was asked (expires next turn)
    turn_count: int = 0

    def remember_turn(self, user: str, reply: str) -> None:
        self.history += [f"Customer: {user}", f"ServiceMate: {reply}"]
        self.turn_count += 1

    def clear_task(self) -> None:
        self.active_intent, self.goal, self.scratch, self.pending_action = None, None, [], None

    def view(self) -> dict:
        """Compact view for printing / the prompt (no history, which is handled separately)."""
        return {"intent": self.active_intent, "slots": self.slots, "goal": self.goal,
                "pending_action": self.pending_action, "pending_memory": self.pending_memory,
                "session_prefs": self.session_prefs,
                "turn": self.turn_count}


def new_state(account_id: str, member_id: str, session_date: str) -> ConversationState:
    return ConversationState(f"S-{uuid.uuid4().hex[:8]}", account_id, member_id, session_date)


def save(state: ConversationState, summary: str | None = None) -> None:
    conn = connect()
    with conn:
        conn.execute(
            """INSERT INTO sessions (session_id, account_id, member_id, session_date, state_json, summary)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(session_id) DO UPDATE SET state_json = excluded.state_json,
                   summary = COALESCE(excluded.summary, sessions.summary)""",
            (state.session_id, state.account_id, state.member_id, state.session_date,
             json.dumps(asdict(state)), summary))
    conn.close()


def load_unfinished(account_id: str, member_id: str) -> ConversationState | None:
    """The member's most recent session that still has a pending action or an open task."""
    conn = connect()
    rows = conn.execute(
        "SELECT state_json FROM sessions WHERE account_id = ? AND member_id = ? ORDER BY rowid DESC LIMIT 5",
        (account_id, member_id)).fetchall()
    conn.close()
    for row in rows:
        data = json.loads(row["state_json"] or "{}")
        if data.get("pending_action") or data.get("goal"):
            return ConversationState(**data)
    return None
