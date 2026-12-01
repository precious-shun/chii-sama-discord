#!/usr/bin/env python3
"""PreToolUse guard for Chii-sama's artifact reader: the headless Claude Code run
may only READ claude.ai artifacts (action "read", or a "files" listing).
Anything else (publish, delete, pin, other tools) is blocked with exit code 2."""
import json, sys

try:
    ev = json.load(sys.stdin)
except Exception:
    print("guard: unreadable hook input", file=sys.stderr); sys.exit(2)
tool = ev.get("tool_name", "")
inp = ev.get("tool_input") or {}
action = inp.get("action") or "publish"
ok = tool == "Artifact" and (
    action == "read" or (action == "list" and inp.get("scope") == "files" and inp.get("url"))
)
if not ok:
    print(f"guard: blocked {tool} action={action!r}; this session may only read artifacts.", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
