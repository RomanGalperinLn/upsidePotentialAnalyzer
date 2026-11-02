#!/bin/bash
# PostToolUse hook: byte-compile an edited Python file so syntax errors surface immediately.
f=$(jq -r '.tool_input.file_path // empty')
[[ "$f" == *.py && -f "$f" ]] || exit 0
py="${CLAUDE_PROJECT_DIR:-.}/.venv/bin/python"; [ -x "$py" ] || py=python3
if ! out=$("$py" -m py_compile "$f" 2>&1); then
  echo "Syntax error in $f:" >&2; echo "$out" >&2
  exit 2   # exit 2 feeds stderr back to Claude so it fixes it
fi
