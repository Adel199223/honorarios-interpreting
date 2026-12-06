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
_GMAIL_VALUE_FLAGS = frozenset(
    {
        "--legacy-mode",
        "--timezone",
        "--to",
        "--cc",
        "--bcc",
        "--subject",
        "--body",
        "--body-file",
        "--file",
        "--attach",
        "--name",
        "--query",
        "--max",
        "--page-token",
        "--page_token",
        "--add-labels",
        "--remove-labels",
        "--message",
        "--thread",
        "--emoji",
        "--id",
        "--bg-color",
        "--text-color",
        "--format",
        "--out",
    }
)
_NO_VALUE_FLAGS = frozenset({"--json", "--ignore-sharing-checks", "-h", "--help", "-v", "--version", "--md", "--html", "--all", "--include-history"})
_PS_ENV_PREFIX_RE = re.compile(
    r"^\$env:[A-Za-z0-9_]+\s*=\s*(?:'[^']*'|\"[^\"]*\"|\S+)\s*",
    re.IGNORECASE,
)
_POSIX_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_WRAPPER_BINARIES = frozenset({"env", "sudo", "nohup", "nice", "command", "time", "timeout"})
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "sudo": frozenset({"-u", "--user", "-g", "--group", "-C", "--close-from", "-h", "--host", "-p", "--prompt", "-r", "--role", "-t", "--type"}),
}
_SHELL_BINARIES = frozenset({"bash", "sh", "zsh", "dash", "pwsh", "pwsh.exe", "powershell", "powershell.exe"})
_SHELL_CMD_FLAGS = frozenset({"-c", "-lc", "-command"})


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


def _tokenize_segment(segment: str) -> list[tuple[str, str]]:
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
    tokens: list[tuple[str, str]] = []
    for raw in raw_tokens:
        if len(raw) >= 2 and ((raw[0] == raw[-1] == "'") or (raw[0] == raw[-1] == '"')):
            tokens.append((raw, raw[1:-1]))
        else:
            tokens.append((raw, raw))
    return tokens


def _binary_basename(token: str) -> str:
    cleaned = token.strip()
    base = ntpath.basename(posixpath.basename(cleaned))
    return base.lower()


def _skip_wrappers(tokens: list[tuple[str, str]]) -> int:
    idx = 0
    n = len(tokens)
    while idx < n:
        _, tok = tokens[idx]
        if _POSIX_ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = _binary_basename(tok)
        if base in _WRAPPER_BINARIES:
            idx += 1
            vflags = _WRAPPER_VALUE_FLAGS.get(base, frozenset())
            while idx < n:
                _, opt = tokens[idx]
                if base == "env" and _POSIX_ENV_ASSIGN_RE.match(opt):
                    idx += 1
                    continue
                if opt == "--":
                    idx += 1
                    break
                if any(opt.startswith(f + "=") for f in vflags):
                    idx += 1
                    continue
                if opt in vflags:
                    idx += 2
                    continue
                if opt.startswith("-"):
                    idx += 1
                    continue
                break
            if base == "timeout" and idx < n and _binary_basename(tokens[idx][1]) not in _GMAIL_BINARIES:
                # Skip the duration argument (e.g., `timeout 10 gmail ...`).
                idx += 1
            continue
        break
    return idx


def _extract_shell_indirection_scripts(tokens: list[tuple[str, str]]) -> list[str]:
    idx = _skip_wrappers(tokens)
    if idx >= len(tokens):
        return []
    base = _binary_basename(tokens[idx][1])
    if base not in _SHELL_BINARIES:
        return []
    scripts: list[str] = []
    j = idx + 1
    while j < len(tokens):
        _, tok = tokens[j]
        low = tok.lower()
        if low in _SHELL_CMD_FLAGS and j + 1 < len(tokens):
            scripts.append(tokens[j + 1][1])
            j += 2
            continue
        if low.startswith("-") and low.endswith("c") and len(low) <= 4 and "c" in low and j + 1 < len(tokens):
            scripts.append(tokens[j + 1][1])
            j += 2
            continue
        j += 1
    return scripts


def _extract_gmail_subcommand(tokens: list[tuple[str, str]]) -> tuple[str, str] | None:
    idx = _skip_wrappers(tokens)
    n = len(tokens)
    if idx >= n or _binary_basename(tokens[idx][1]) not in _GMAIL_BINARIES:
        return None
    idx += 1

    positionals: list[str] = []
    saw_help_flag = False
    while idx < n:
        raw_tok, tok = tokens[idx]
        is_quoted = raw_tok != tok
        if tok == "--" and not is_quoted:
            idx += 1
            positionals.extend(t.lower() for _, t in tokens[idx:])
            break
        if tok in {"-h", "--help"} and not is_quoted:
            saw_help_flag = True
            idx += 1
            continue
        if any(tok.startswith(flag + "=") for flag in _GMAIL_VALUE_FLAGS):
            idx += 1
            continue
        if tok in _GMAIL_VALUE_FLAGS and not is_quoted:
            idx += 2
            continue
        if tok in _NO_VALUE_FLAGS and not is_quoted:
            idx += 1
            continue
        if tok.startswith("-") and not is_quoted:
            idx += 1
            continue
        positionals.append(tok.lower())
        idx += 1

    if saw_help_flag:
        return None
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
        for nested in _extract_shell_indirection_scripts(tokens):
            nested_decision = inspect_command(nested)
            if nested_decision["decision"] == "deny":
                return nested_decision
            if nested_decision["decision"] == "ask" and not ask_reason:
                ask_reason = nested_decision["reason"]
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
