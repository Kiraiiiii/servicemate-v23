"""Run every experiment the report needs, in parallel, each with its own database file.

  uv run python eval/run_experiments.py              # everything (about 15-20 minutes)
  uv run python eval/run_experiments.py final-A      # just one

Each run writes logs/run_<id>.jsonl (unedited log), eval/summary_<id>.md, eval/results_<id>.json
and eval/console_<id>.txt (the console output, used as evidence in the report).
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_CATS = "booking,cancel,multi_step,returning_customer,safety"
EXPERIMENTS = {
    # id: (what it answers, command arguments)
    "final-A": ("final system, all 100 cases (main log)", ["tests/run_tests.py"]),
    "final-B": ("Task 5a: model B on all 100 cases", ["tests/run_tests.py", "--model", "B"]),
    "zeroshot-A": ("Task 2b: zero-shot NLU vs few-shot", ["tests/run_tests.py", "--nlu", "zero_shot"]),
    "promptv1-A": ("Task 2a: agent prompt v1 vs v2", ["tests/run_tests.py", "--agent-prompt", "agent_system_v1",
                                                    "--category", AGENT_CATS]),
    "stmsummary-A": ("Task 4b: summary+window vs window", ["tests/run_tests.py", "--stm", "summary", "--category",
                                                        "missing_details,conversation_control,multi_ask,memory"]),
    "nlutemp07-A": ("Task 2d: NLU temperature 0.7 vs 0", ["tests/run_tests.py", "--nlu-temp", "0.7", "--category",
                                                        "nlu_robustness,missing_details,multi_ask,business_rules,router"]),
    "noshortcuts-A": ("Task 5b: without code shortcuts", ["tests/run_tests.py", "--no-shortcuts", "--category",
                                                         "booking,cancel,multi_step,conversation_control"]),
    "baseline-A": ("Task 3c: ReAct vs single-shot baseline", ["eval/compare_baseline.py"]),
}


def main():
    wanted = sys.argv[1:] or list(EXPERIMENTS)
    (ROOT / "eval").mkdir(exist_ok=True)
    procs = {}
    for run_id in wanted:
        what, cmd = EXPERIMENTS[run_id]
        env = dict(os.environ, SERVICEMATE_DB=str(ROOT / "data" / f"exp_{run_id}.db"), PYTHONIOENCODING="utf-8")
        out = open(ROOT / "eval" / f"console_{run_id}.txt", "w", encoding="utf-8")
        procs[run_id] = (subprocess.Popen([sys.executable, *cmd, "--run-id", run_id], cwd=ROOT, env=env,
                                          stdout=out, stderr=subprocess.STDOUT), out, what)
        print(f"started {run_id:14} {what}")
    start = time.time()
    while any(p.poll() is None for p, _, _ in procs.values()):
        time.sleep(30)
        status = []
        for run_id, (p, _, _) in procs.items():
            lines = (ROOT / "eval" / f"console_{run_id}.txt").read_text(encoding="utf-8", errors="replace").count("\n")
            status.append(f"{run_id}:{'done' if p.poll() is not None else lines}")
        print(f"[{(time.time() - start) / 60:4.1f} min] " + "  ".join(status))
    print()
    for run_id, (p, out, what) in procs.items():
        out.close()
        text = (ROOT / "eval" / f"console_{run_id}.txt").read_text(encoding="utf-8", errors="replace")
        headline = next((ln for ln in text.splitlines() if "cases passed" in ln or ln.startswith("| react")
                         or ln.startswith("| baseline")), "see console file")
        print(f"{run_id:14} exit={p.returncode}  {headline}")
    print("\nAll outputs are in eval/ and logs/. Tell Claude 'done'.")


if __name__ == "__main__":
    main()
