"""PreToolUse hook for the browser tools. The rules live in scripts/gate.py.

Claude Code runs this before every call to the browser server (see .claude/settings.json)
and passes the tool call as JSON on standard input. Printing nothing leaves the call to the
normal permission flow; printing a decision denies it or makes Claude Code ask the user.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import gate  # noqa: E402

if __name__ == "__main__":
    sys.exit(gate.main())
