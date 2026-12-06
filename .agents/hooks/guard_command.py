"""Antigravity PreToolUse hook enforcing draft-only Gmail policy on run_command."""
from __future__ import annotations

import base64
import binascii
import json
import ntpath
import posixpath
import re
import shlex
import sys
from typing import Any

DENY_GMAIL_SUBCOMMANDS = frozenset(
    {
        "send",
        "send-draft",
        "send-with-attachment",
        "reply",
        "forward",
        "react",
        "create-reaction",
        "trash",
        "delete-draft",
        "delete-label",
        "delete-reaction",
        "unreact",
    }
)

ASK_GMAIL_SUBCOMMANDS = frozenset(
    {
        "archive",
        "update-draft",
        "batch-modify",
        "thread-modify",
        "filter-apply",
        "create-label",
        "update-label",
        "add-label",
        "remove-label",
        "mark-read",
        "mark-unread",
    }
)

ALLOW_MUTATE_SUBCOMMANDS = frozenset({"create-draft"})

_MAX_INSPECT_DEPTH = 6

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
        "--add",
        "--remove",
        "--message",
        "--message-id",
        "--thread",
        "--thread-id",
        "--draft-id",
        "--in-reply-to",
        "--references",
        "--account",
        "--emoji",
        "--id",
        "--bg-color",
        "--text-color",
        "--format",
        "--out",
    }
)
_NO_VALUE_FLAGS = frozenset(
    {
        "--json",
        "--ignore-sharing-checks",
        "-h",
        "--help",
        "-v",
        "--version",
        "--md",
        "--html",
        "--all",
        "--include-history",
    }
)
_POSIX_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
_PS_ENV_IDENT_RE = re.compile(r"\$env:[A-Za-z0-9_]+", re.IGNORECASE)
_WRAPPER_BINARIES = frozenset({"env", "sudo", "nohup", "nice", "command", "time", "timeout", "exec", "xargs"})
_WRAPPER_VALUE_FLAGS: dict[str, frozenset[str]] = {
    "env": frozenset({"-u", "--unset", "-C", "--chdir", "-S", "--split-string"}),
    "timeout": frozenset({"-k", "--kill-after", "-s", "--signal"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "sudo": frozenset({"-u", "--user", "-g", "--group", "-C", "--close-from", "-h", "--host", "-p", "--prompt", "-r", "--role", "-t", "--type"}),
    "xargs": frozenset({"-I", "-L", "-n", "-P", "-d", "-E", "-s", "-a", "--arg-file", "--delimiter", "--eof", "--max-args", "--max-procs", "--max-lines", "--replace"}),
}
_SHELL_BINARIES = frozenset({"bash", "sh", "zsh", "dash", "pwsh", "pwsh.exe", "powershell", "powershell.exe", "cmd", "cmd.exe"})
_PS_SHELL_BINARIES = frozenset({"pwsh", "pwsh.exe", "powershell", "powershell.exe"})
_SHELL_CMD_FLAGS = frozenset({"-c", "-lc", "-command", "/c", "/k", "/r"})
_PS_ENCODED_FLAGS = frozenset({"-encodedcommand", "-enc", "-ec", "-e"})
_EVAL_BUILTINS = frozenset({"eval", "iex", "invoke-expression", "invoke-command"})


def _strip_ps_env_prefixes(text: str) -> str:
    """Linear O(N) removal of PowerShell `$env:KEY=val` prefixes without ReDoS backtracking."""
    s = text.lstrip()
    n = len(s)
    i = 0
    while i < n:
        match = _PS_ENV_IDENT_RE.match(s, i)
        if not match:
            break
        j = match.end()
        while j < n and s[j] in " \t":
            j += 1
        if j >= n or s[j] != "=":
            break
        j += 1
        while j < n and s[j] in " \t":
            j += 1
        if j >= n:
            i = j
            break
        if s[j] in {"'", '"'}:
            q = s[j]
            j += 1
            while j < n:
                if s[j] == q:
                    j += 1
                    break
                if s[j] == "\\" and q == '"' and j + 1 < n:
                    j += 2
                    continue
                j += 1
        else:
            # Handle unseparated `$env:A=1$env:B=2` safely in linear time.
            while j < n and not s[j].isspace():
                if s.startswith("$env:", j) or s.startswith("$ENV:", j):
                    break
                j += 1
        while j < n and s[j] in " \t":
            j += 1
        i = j
    return s[i:].lstrip()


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
    text = _strip_ps_env_prefixes(segment.strip())
    while text.startswith("&"):
        text = text[1:].lstrip()
    if len(text) >= 2 and text.startswith("{") and text.endswith("}"):
        text = text[1:-1].strip()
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


def _extract_wrapper_indirection_scripts(tokens: list[tuple[str, str]]) -> list[str]:
    scripts: list[str] = []
    idx = 0
    n = len(tokens)
    while idx < n:
        _, tok = tokens[idx]
        if _POSIX_ENV_ASSIGN_RE.match(tok):
            idx += 1
            continue
        base = _binary_basename(tok)
        if base == "env":
            idx += 1
            while idx < n:
                _, opt = tokens[idx]
                if _POSIX_ENV_ASSIGN_RE.match(opt):
                    idx += 1
                    continue
                if opt == "--":
                    idx += 1
                    break
                if opt in {"-S", "--split-string"} and idx + 1 < n:
                    scripts.append(tokens[idx + 1][1])
                    idx += 2
                    continue
                if opt.startswith("--split-string="):
                    scripts.append(opt.split("=", 1)[1])
                    idx += 1
                    continue
                if opt.startswith("-S") and len(opt) > 2:
                    scripts.append(opt[2:])
                    idx += 1
                    continue
                if opt in _WRAPPER_VALUE_FLAGS["env"]:
                    idx += 2
                    continue
                if opt.startswith("-"):
                    idx += 1
                    continue
                break
            continue
        if base in _WRAPPER_BINARIES:
            idx += 1
            vflags = _WRAPPER_VALUE_FLAGS.get(base, frozenset())
            while idx < n:
                _, opt = tokens[idx]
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
                idx += 1
            continue
        break
    return scripts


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
                idx += 1
            continue
        break
    return idx


def _decode_ps_encoded_command(encoded: str) -> str | None:
    cleaned = "".join(str(encoded or "").split())
    if not cleaned:
        return None
    pad = (-len(cleaned)) % 4
    try:
        raw_bytes = base64.b64decode(cleaned + ("=" * pad), validate=True)
    except (ValueError, binascii.Error):
        return None
    if not raw_bytes or len(raw_bytes) % 2 != 0:
        return None
    try:
        decoded = raw_bytes.decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    if not decoded.strip() or "\x00" in decoded:
        return None
    return decoded


def _extract_shell_indirection_scripts(tokens: list[tuple[str, str]]) -> tuple[list[str], str]:
    """Return (nested_scripts, ask_reason_if_opaque)."""
    scripts: list[str] = list(_extract_wrapper_indirection_scripts(tokens))
    idx = _skip_wrappers(tokens)
    if idx >= len(tokens):
        return scripts, ""
    base = _binary_basename(tokens[idx][1])
    if base in _EVAL_BUILTINS:
        rest_tokens: list[str] = []
        j = idx + 1
        while j < len(tokens):
            _, tok = tokens[j]
            low = tok.lower()
            if base == "invoke-command" and low in {"-scriptblock", "-command"}:
                j += 1
                continue
            rest_tokens.append(tok)
            j += 1
        joined = " ".join(rest_tokens).strip()
        if len(joined) >= 2 and joined.startswith("{") and joined.endswith("}"):
            joined = joined[1:-1].strip()
        # Collapse static string concatenation fragments like `'gmai' + 'l mutate'` or `"gm"+"ail"`.
        collapsed = re.sub(r"(['\"])([^'\"]*)\1\s*\+\s*(['\"])([^'\"]*)\3", r"\1\2\4\1", joined)
        while collapsed != joined:
            joined = collapsed
            collapsed = re.sub(r"(['\"])([^'\"]*)\1\s*\+\s*(['\"])([^'\"]*)\3", r"\1\2\4\1", joined)
        unquoted = re.sub(r"['\"]", "", collapsed)
        if unquoted:
            scripts.append(unquoted)
        elif joined:
            scripts.append(joined)
        if "$" in collapsed or re.search(r"\bgmail\b", unquoted, re.IGNORECASE):
            return scripts, "Dynamic shell evaluation requires explicit confirmation under LegalPDF Gmail safety policy."
        return scripts, ""
    if base not in _SHELL_BINARIES:
        return scripts, ""
    j = idx + 1
    while j < len(tokens):
        _, tok = tokens[j]
        low = tok.lower()
        if base in _PS_SHELL_BINARIES and low in _PS_ENCODED_FLAGS and j + 1 < len(tokens):
            decoded = _decode_ps_encoded_command(tokens[j + 1][1])
            if decoded is None:
                return scripts, "Opaque PowerShell -EncodedCommand could not be decoded; explicit confirmation required."
            scripts.append(decoded)
            j += 2
            continue
        if low in _SHELL_CMD_FLAGS and j + 1 < len(tokens):
            nxt_idx = j + 1
            if tokens[nxt_idx][1] == "--" and nxt_idx + 1 < len(tokens):
                nxt_idx += 1
            if base in {"cmd", "cmd.exe"}:
                script = " ".join(t for _, t in tokens[nxt_idx:])
                scripts.append(script)
                break
            script = tokens[nxt_idx][1]
            if base in _PS_SHELL_BINARIES and nxt_idx + 1 < len(tokens):
                # PowerShell -Command also accepts unquoted multiple args joined by spaces (including `"&" gmail ...`).
                script = " ".join(t for _, t in tokens[nxt_idx:])
                scripts.append(script)
                break
            scripts.append(script)
            j = nxt_idx + 1
            continue
        if base in {"cmd", "cmd.exe"} and (low.startswith("/c") or low.startswith("/k")) and len(low) > 2:
            tail = " ".join([tok[2:], *(t for _, t in tokens[j + 1 :])])
            scripts.append(tail.strip())
            break
        if base not in {"cmd", "cmd.exe"} and re.fullmatch(r"-[a-zA-Z]{1,6}", low) and "c" in low[1:] and j + 1 < len(tokens):
            nxt_idx = j + 1
            if tokens[nxt_idx][1] == "--" and nxt_idx + 1 < len(tokens):
                nxt_idx += 1
            scripts.append(tokens[nxt_idx][1])
            j = nxt_idx + 1
            continue
        j += 1
    return scripts, ""


def _extract_gmail_subcommand(tokens: list[tuple[str, str]]) -> dict[str, Any] | None:
    idx = _skip_wrappers(tokens)
    n = len(tokens)
    if idx >= n or _binary_basename(tokens[idx][1]) not in _GMAIL_BINARIES:
        return None
    idx += 1
    rest_tokens = [tok for _, tok in tokens[idx:]]

    positionals: list[str] = []
    saw_help_flag = False
    saw_version_flag = False
    saw_unknown_flag = False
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
        if tok in {"-v", "--version"} and not is_quoted:
            saw_version_flag = True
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
            saw_unknown_flag = True
            idx += 1
            continue
        positionals.append(tok.lower())
        idx += 1

    if saw_help_flag and not saw_unknown_flag:
        return {"namespace": "help", "subcmd": "", "rest_tokens": rest_tokens, "saw_unknown_flag": False}
    if saw_version_flag and not positionals:
        return {"namespace": "help", "subcmd": "", "rest_tokens": rest_tokens, "saw_unknown_flag": saw_unknown_flag}
    if not positionals:
        return {"namespace": "", "subcmd": "", "rest_tokens": rest_tokens, "saw_unknown_flag": saw_unknown_flag}
    return {
        "namespace": positionals[0],
        "subcmd": positionals[1] if len(positionals) > 1 else "",
        "rest_tokens": rest_tokens,
        "saw_unknown_flag": saw_unknown_flag,
    }


def _evaluate_gmail_invocation(parsed: dict[str, Any]) -> dict[str, str] | None:
    namespace = str(parsed["namespace"])
    subcmd = str(parsed["subcmd"])
    rest_lower = [str(tok).lower() for tok in parsed["rest_tokens"]]
    saw_unknown_flag = bool(parsed["saw_unknown_flag"])

    if saw_unknown_flag:
        for tok in rest_lower:
            if tok in DENY_GMAIL_SUBCOMMANDS:
                return {
                    "decision": "deny",
                    "reason": (
                        f"Denied Gmail '{tok}' command under LegalPDF draft-only policy. "
                        "Sending, replying, forwarding, reacting, trashing, or deleting emails/drafts is prohibited."
                    ),
                }
        if "mutate" in rest_lower or any(tok in ASK_GMAIL_SUBCOMMANDS for tok in rest_lower):
            return {
                "decision": "ask",
                "reason": "Gmail command includes unrecognized flags alongside mutating arguments; explicit confirmation required.",
            }

    if not namespace:
        return None
    if namespace in {"readonly", "auth", "help", "completion"}:
        return None
    if namespace == "mutate":
        if subcmd in DENY_GMAIL_SUBCOMMANDS:
            return {
                "decision": "deny",
                "reason": (
                    f"Denied Gmail '{subcmd}' command under LegalPDF draft-only policy. "
                    "Sending, replying, forwarding, reacting, trashing, or deleting emails/drafts is prohibited."
                ),
            }
        if subcmd in ALLOW_MUTATE_SUBCOMMANDS:
            return None
        if subcmd in ASK_GMAIL_SUBCOMMANDS:
            return {
                "decision": "ask",
                "reason": f"Confirmation required before modifying or archiving Gmail items ('{subcmd}').",
            }
        label = subcmd or "mutate"
        return {
            "decision": "ask",
            "reason": f"Unrecognized or generic Gmail mutate command ('{label}') requires explicit confirmation.",
        }

    # Legacy or bare `gmail <action>` without namespace:
    if namespace in DENY_GMAIL_SUBCOMMANDS:
        return {
            "decision": "deny",
            "reason": (
                f"Denied Gmail '{namespace}' command under LegalPDF draft-only policy. "
                "Sending, replying, forwarding, reacting, trashing, or deleting emails/drafts is prohibited."
            ),
        }
    if namespace in ALLOW_MUTATE_SUBCOMMANDS:
        return None
    if namespace in ASK_GMAIL_SUBCOMMANDS:
        return {
            "decision": "ask",
            "reason": f"Confirmation required before modifying or archiving Gmail items ('{namespace}').",
        }
    return {
        "decision": "ask",
        "reason": f"Unrecognized Gmail subcommand ('{namespace}') requires explicit confirmation.",
    }


def _extract_command_substitutions(text: str) -> list[str]:
    """Extract inner `$(...)` and backtick command substitutions outside single-quoted literals."""
    subs: list[str] = []
    n = len(text)
    i = 0
    in_single = False
    in_double = False
    while i < n:
        ch = text[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single:
            if ch == "$" and i + 1 < n and text[i + 1] == "(":
                start = i + 2
                depth = 1
                j = start
                sub_s = False
                sub_d = False
                while j < n and depth > 0:
                    cj = text[j]
                    if cj == "\\" and not sub_s and j + 1 < n:
                        j += 2
                        continue
                    if cj == "'" and not sub_d:
                        sub_s = not sub_s
                    elif cj == '"' and not sub_s:
                        sub_d = not sub_d
                    elif not sub_s and not sub_d:
                        if cj == "(":
                            depth += 1
                        elif cj == ")":
                            depth -= 1
                            if depth == 0:
                                break
                    j += 1
                inner = text[start:j].strip()
                if inner:
                    subs.append(inner)
                i = j + 1
                continue
            if ch == "`" and (i == 0 or text[i - 1] != "\\"):
                j = i + 1
                while j < n and text[j] != "`":
                    if text[j] == "\\" and j + 1 < n:
                        j += 2
                        continue
                    j += 1
                if j < n:
                    inner = text[i + 1 : j].strip()
                    if inner and ("gmail" in inner.lower() or " " in inner):
                        subs.append(inner)
                    i = j + 1
                    continue
        i += 1
    return subs


def inspect_command(command_line: str, *, _depth: int = 0) -> dict[str, str]:
    if _depth > _MAX_INSPECT_DEPTH:
        return {
            "decision": "ask",
            "reason": "Command wrapper nesting exceeded safety inspection depth; explicit confirmation required.",
        }
    text = str(command_line or "")
    ask_reason = ""
    for sub_cmd in _extract_command_substitutions(text):
        sub_decision = inspect_command(sub_cmd, _depth=_depth + 1)
        if sub_decision["decision"] == "deny":
            return sub_decision
        if sub_decision["decision"] == "ask" and not ask_reason:
            ask_reason = sub_decision["reason"]
    for segment in _split_shell_segments(text):
        tokens = _tokenize_segment(segment)
        nested_scripts, opaque_reason = _extract_shell_indirection_scripts(tokens)
        if opaque_reason and not ask_reason:
            ask_reason = opaque_reason
        for nested in nested_scripts:
            nested_decision = inspect_command(nested, _depth=_depth + 1)
            if nested_decision["decision"] == "deny":
                return nested_decision
            if nested_decision["decision"] == "ask" and not ask_reason:
                ask_reason = nested_decision["reason"]
        parsed = _extract_gmail_subcommand(tokens)
        if parsed is None:
            continue
        decision = _evaluate_gmail_invocation(parsed)
        if decision is None:
            continue
        if decision["decision"] == "deny":
            return decision
        if decision["decision"] == "ask" and not ask_reason:
            ask_reason = decision["reason"]
    if ask_reason:
        return {"decision": "ask", "reason": ask_reason}
    return {"decision": "allow"}


def _extract_command_from_payload(payload: Any) -> tuple[bool, str, str]:
    """Return (is_valid_run_command, command_line, ask_reason)."""
    if not isinstance(payload, dict):
        return False, "", "LegalPDF Gmail safety guard received non-object hook payload; explicit confirmation required."
    tool_call = payload.get("toolCall") if isinstance(payload.get("toolCall"), dict) else payload.get("tool_call")
    if not isinstance(tool_call, dict):
        return False, "", "LegalPDF Gmail safety guard received unknown hook schema (missing toolCall); explicit confirmation required."
    tool_name = str(tool_call.get("name") or "").strip().lower()
    if tool_name and tool_name != "run_command":
        return True, "", ""
    args = tool_call.get("args")
    if not isinstance(args, dict):
        return False, "", "LegalPDF Gmail safety guard received unknown hook schema (missing args); explicit confirmation required."
    for key in ("CommandLine", "commandLine", "command"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return True, val, ""
    return False, "", "LegalPDF Gmail safety guard could not locate CommandLine in hook payload; explicit confirmation required."


def main() -> int:
    try:
        raw_stdin = sys.stdin.read()
        if not raw_stdin or not raw_stdin.strip():
            print(
                json.dumps(
                    {
                        "decision": "ask",
                        "reason": "LegalPDF Gmail safety guard received empty hook input; explicit confirmation required.",
                    }
                )
            )
            return 0
        payload = json.loads(raw_stdin)
    except Exception:
        print(
            json.dumps(
                {
                    "decision": "ask",
                    "reason": "LegalPDF Gmail safety guard received malformed JSON input; explicit confirmation required.",
                }
            )
        )
        return 0
    try:
        ok, command_line, schema_reason = _extract_command_from_payload(payload)
        if not ok:
            print(json.dumps({"decision": "ask", "reason": schema_reason}))
            return 0
        if not command_line:
            print(json.dumps({"decision": "allow"}))
            return 0
        print(json.dumps(inspect_command(command_line)))
        return 0
    except Exception:
        print(
            json.dumps(
                {
                    "decision": "ask",
                    "reason": "LegalPDF Gmail safety guard encountered an unexpected inspection error; explicit confirmation required.",
                }
            )
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
