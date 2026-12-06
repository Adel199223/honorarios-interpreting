"""Antigravity PreToolUse hook enforcing draft-only Gmail policy on run_command."""
from __future__ import annotations

import json
import ntpath
import posixpath
import re
import shlex
import sys

DENY_GMAIL_SUBCOMMANDS = frozenset(
    {
        "send",
        "send-draft",
        "send-with-attachment",
        "reply",
        "forward",
        "react",
        "trash",
        "delete-draft",
        "delete-label",
        "delete-reaction",
    }
)

ASK_GMAIL_SUBCOMMANDS = frozenset(
    {
        "archive",
        "update-draft",
        "batch-modify",
        "thread-modify",
        "filter-apply",
    }
)

_GMAIL_BINARIES = frozenset({"gmail", "gmail.exe", "gmail.cmd", "gmail_go", "gmail_go.exe"})
_VALUE_FLAGS = frozenset({"--legacy-mode", "--timezone"})
_NO_VALUE_FLAGS = frozenset({"--json", "--ignore-sharing-checks", "-h", "--help", "-v", "--version"})
_PS_ENV_PREFIX_RE = re.compile(
    r"^\$env:[A-Za-z0-9_]+\s*=\s*(?:'[^']*'|\"[^\"]*\"|\S+)\s*",
    re.IGNORECASE,
)
_POSIX_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_WRAPPER_BINARIES = frozenset({"env", "sudo", "nohup", "nice", "command", "time"})


def _split_shell_segments(text: str) -> list[str]:
    segments: list[str] = []
    buf: list[str] = []
    quote: str | None = None
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
            elif ch == "\\" and quote == '"' and i + 1 < n:
                i += 1
                buf.append(text[i])
            i += 1
            continue
        if ch in {"'", '"'}:
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch in {";", "\r", "\n", "|", "&"}:
            if ch in {"|", "&"} and i + 1 < n and text[i + 1] == ch:
                i += 1
            seg = "".join(buf).strip()
            if seg:
                segments.append(seg)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _tokenize_segment(segment: str) -> list[str]:
    text = segment.strip()
    while True:
        match = _PS_ENV_PREFIX_RE.match(text)
        if not match:
            break
        text = text[match.end() :].lstrip()
    if not text:
        return []
    try:
        raw_tokens = shlex.split(text, posix=False)
    except ValueError:
        raw_tokens = text.split()
    tokens: list[str] = []
    for tok in raw_tokens:
        if len(tok) >= 2 and ((tok[0] == tok[-1] == "'") or (tok[0] == tok[-1] == '"')):
            tokens.append(tok[1:-1])
        else:
            tokens.append(tok)
    return tokens


def _binary_basename(token: str) -> str:
    cleaned = token.strip()
    base = ntpath.basename(posixpath.basename(cleaned))
    return base.lower()


def _extract_gmail_subcommand(tokens: list[str]) -> tuple[str, str] | None:
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if _POSIX_ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = _binary_basename(tok)
        if base in _WRAPPER_BINARIES:
            idx += 1
            if base == "timeout" and idx < n:
                idx += 1
            continue
        break
    if idx >= n or _binary_basename(tokens[idx]) not in _GMAIL_BINARIES:
        return None
    idx += 1

    before_dash = tokens[idx : tokens.index("--")] if "--" in tokens[idx:] else tokens[idx:]
    if any(tok in {"-h", "--help"} for tok in before_dash):
        return None

    positionals: list[str] = []
    while idx < n:
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            positionals.extend(tokens[idx:])
            break
        if tok in {"-h", "--help"}:
            return None
        if any(tok.startswith(flag + "=") for flag in _VALUE_FLAGS):
            idx += 1
            continue
        if tok in _VALUE_FLAGS:
            idx += 2
            continue
        if tok in _NO_VALUE_FLAGS:
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        positionals.append(tok.lower())
        if len(positionals) >= 2:
            break
        idx += 1

    if not positionals:
        return None
    first = positionals[0]
    second = positionals[1] if len(positionals) > 1 else ""
    return first, second


def inspect_command(command_line: str) -> dict[str, str]:
    text = str(command_line or "")
    ask_reason = ""
    for segment in _split_shell_segments(text):
        tokens = _tokenize_segment(segment)
        parsed = _extract_gmail_subcommand(tokens)
        if parsed is None:
            continue
        namespace, subcmd = parsed
        action = subcmd if namespace == "mutate" else namespace
        if namespace in {"readonly", "auth", "help", "completion"}:
            continue
        if action in DENY_GMAIL_SUBCOMMANDS:
            return {
                "decision": "deny",
                "reason": (
                    f"Denied Gmail '{action}' command under LegalPDF draft-only policy. "
                    "Sending, replying, forwarding, reacting, trashing, or deleting emails/drafts is prohibited."
                ),
            }
        if action in ASK_GMAIL_SUBCOMMANDS and not ask_reason:
            ask_reason = (
                f"Confirmation required before modifying or archiving Gmail items ('{action}')."
            )
    if ask_reason:
        return {"decision": "ask", "reason": ask_reason}
    return {"decision": "allow"}


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return 0
    tool_call = payload.get("toolCall") if isinstance(payload, dict) else None
    args = tool_call.get("args") if isinstance(tool_call, dict) else None
    command_line = args.get("CommandLine", "") if isinstance(args, dict) else ""
    print(json.dumps(inspect_command(str(command_line or ""))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
