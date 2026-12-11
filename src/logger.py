"""JSON-lines log of every LLM call and tool call. Report numbers are computed from this file.

Personal details are masked before writing (privacy, Task 4d): phone numbers, emails,
street addresses and customer names never reach the log; IDs (M1, R101) are kept.
"""
import json
import re
import time
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
_context = {"run_id": "dev", "test_id": None, "session_id": None, "member": None}
_names: set[str] = set()

PHONE = re.compile(r"(?<!\d)(\+?91[\s-]?)?[6-9]\d{9}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
ADDRESS = re.compile(r"\b\d{1,4}\s+[A-Z][a-z]+(\s+[A-Z][a-z]+)*\s+(Road|Street|St|Nagar|Lane|Avenue)\b[^,\n]*")


def set_context(**kwargs) -> None:
    """Tag every following record, e.g. set_context(run_id='final-1', test_id='T07')."""
    _context.update(kwargs)


def register_names(names) -> None:
    """Customer display names to mask (loaded from the members table at start-up)."""
    _names.update(n for n in names if n)


def mask(value):
    if isinstance(value, dict):
        return {k: mask(v) for k, v in value.items()}
    if isinstance(value, list):
        return [mask(v) for v in value]
    if not isinstance(value, str):
        return value
    text = PHONE.sub("[PHONE]", value)
    text = EMAIL.sub("[EMAIL]", text)
    text = ADDRESS.sub("[ADDRESS]", text)
    for name in _names:
        text = re.sub(rf"\b{re.escape(name)}\b", "[NAME]", text)
    return text


def _write(record: dict) -> None:
    LOG_DIR.mkdir(exist_ok=True)
    record = {"ts": datetime.now().isoformat(timespec="milliseconds"), **_context, **record}
    path = LOG_DIR / f"run_{_context['run_id']}.jsonl"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(mask(record), ensure_ascii=False) + "\n")


def log_llm(**fields) -> None:
    _write({"kind": "llm", **fields})


def log_tool(tool: str, args: dict, result: dict, latency_ms: float) -> None:
    _write({"kind": "tool", "tool": tool, "args": args, "ok": result.get("ok", False),
            "error": result.get("error"), "result": result, "latency_ms": round(latency_ms, 1)})


def log_event(event: str, **fields) -> None:
    """Non-call events: confirmation asked, memory saved/forgotten, budget cuts, recovery steps."""
    _write({"kind": "event", "event": event, **fields})


class timer:
    def __enter__(self):
        self.start = time.perf_counter()
        return self

    def __exit__(self, *exc):
        self.ms = (time.perf_counter() - self.start) * 1000
