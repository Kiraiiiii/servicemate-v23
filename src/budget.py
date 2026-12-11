"""Token budget for each prompt (Task 4e).

Token counts use ~4 characters per token, which is close enough for budgeting English text;
exact counts for the report come from the API's usage numbers in the log.
"""
import logger

BUDGET = 3000              # prompt tokens per NLU call (reply room is set separately by max_tokens)
SHARES = {"instructions": 1400, "memory": 300, "state": 200, "history": 900, "user": 200}
CUT_ORDER = ["history", "memory"]          # what we drop first when over budget; never the rules or state


def tokens(text: str) -> int:
    return max(1, len(text) // 4)


def fit(parts: dict, budget: int = BUDGET, strategy: str = "priority") -> tuple[dict, list[str]]:
    """parts: name -> list[str] (history lines, memory lines) or str. Returns (parts, what_was_cut).

    priority: drop oldest history lines first, then lowest-ranked memories (lists are in rank order).
    oldest_first (the alternative to compare): drop from the start of everything, rules included.
    """
    def size(p):
        return sum(tokens(v) if isinstance(v, str) else sum(tokens(x) for x in v) for v in p.values())

    parts = {k: (list(v) if isinstance(v, list) else v) for k, v in parts.items()}
    cut = []
    if strategy == "oldest_first":
        for name in list(parts):
            while size(parts) > budget and isinstance(parts[name], list) and parts[name]:
                cut.append(f"{name}: {parts[name].pop(0)[:60]}")
    else:
        for name in CUT_ORDER:
            while size(parts) > budget and parts.get(name):
                item = parts[name].pop(0) if name == "history" else parts[name].pop()
                cut.append(f"{name}: {item[:60]}")
    if cut:
        logger.log_event("budget_cut", strategy=strategy, cut=cut, final_tokens=size(parts))
    return parts, cut
