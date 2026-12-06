"""Manual smoke test for the headless `claude -p` call the clips pipeline makes.

Not run in CI. It makes one real API call, so it refuses to run unless you pass
--run or set SIB_SMOKE=1. It uses run_claude itself, so the flags, the environment
allowlist and the private work dir are the production ones. It asks the model to
name its tools. Exit 0 only when the answer is exactly NO TOOLS, which shows that
no tools are exposed and that auth works with the allowlisted environment.

    python3 scripts/smoke_claude_p.py --run
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.podcast_lib.clip_llm import LLMError, run_claude  # noqa: E402

PROMPT = (
    "Smoke test. Do not call any tool. List every tool you are able to call in this "
    "session, one per line, by exact name. If you have no tools, reply with exactly: NO TOOLS."
)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if "--run" not in args and os.environ.get("SIB_SMOKE") != "1":
        print("refusing: this makes one real API call. Pass --run, or set SIB_SMOKE=1.", file=sys.stderr)
        return 2
    try:
        answer = run_claude(PROMPT, timeout_s=120)
    except LLMError as e:
        print(f"claude -p failed: {e}", file=sys.stderr)
        return 1
    print("claude -p answered:")
    print(answer.rstrip())
    if answer.strip() != "NO TOOLS":
        print("FAIL: expected exactly 'NO TOOLS'", file=sys.stderr)
        return 1
    print("PASS: no tools exposed; auth works with the allowlisted environment")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
