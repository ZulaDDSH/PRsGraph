"""Caps a Read of a whole file in the reviewer's Claude Code run: a Read call without a limit gets `LINES` lines.

Whole-file reads were the largest single source of context (about 25 k tokens each, written to the prompt cache and read again on every later turn)."""

LINES = 200
CODE = ("import json,sys;d=json.load(sys.stdin);i=d.get('tool_input') or {};"
        "i.get('limit') is None and d.get('tool_name')=='Read' and print(json.dumps({'hookSpecificOutput':{'hookEventName':'PreToolUse',"
        f"'permissionDecision':'allow','updatedInput':dict(i,limit={LINES})}}}}))")
NOTE = (f"\n\nRead returns at most {LINES} lines when you give no limit, and says nothing when a file is longer. For a longer file pass offset (and limit) to read "
        "the part you need, or use Grep to find it. Open only the files and line ranges you need; avoid extra turns.")


def hooks():
    return {"PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": f'python3 -I -c "{CODE}"'}]}]}
