"""Synthetic data-only regression tests for .agents/hooks/guard_command.py & hooks.json."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_HOOK_PATH = _REPO_ROOT / ".agents" / "hooks" / "guard_command.py"
_HOOKS_JSON_PATH = _REPO_ROOT / ".agents" / "hooks.json"

_SPEC = importlib.util.spec_from_file_location("honorarios_guard_command", _HOOK_PATH)
assert _SPEC is not None and _SPEC.loader is not None
guard = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard)


def _run_hook_stdin(raw_stdin: str) -> tuple[int, dict]:
    proc = subprocess.run(
        [sys.executable, str(_HOOK_PATH)],
        input=raw_stdin,
        text=True,
        capture_output=True,
        check=False,
    )
    return proc.returncode, json.loads(proc.stdout.strip())


class GuardCommandTests(unittest.TestCase):
    def test_allowed_commands(self) -> None:
        for cmd in (
            'gmail readonly search "is:unread" --max 5',
            "gmail readonly drafts --json",
            'gmail mutate create-draft --to "user@example.com" --subject "S" --body "B"',
            "gmail --version",
            "gmail --help",
            "gmail mutate send --help",
            "pytest -q tests/test_cloud_cli.py",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(guard.inspect_command(cmd)["decision"], "allow")

    def test_denied_gmail_commands_and_wrappers(self) -> None:
        b64_send = base64.b64encode('gmail mutate send --to "a@b"'.encode("utf-16-le")).decode("ascii")
        for cmd in (
            'gmail mutate send --to "a@example.com" --subject "s" --body "b"',
            "gmail mutate send-draft r-123",
            "gmail mutate reply --message m-1 --body ok",
            "gmail mutate forward m-1 a@example.com",
            "gmail mutate react --message m-1 --emoji 👍",
            "gmail mutate create-reaction --message m-1 --emoji 👍",
            "gmail mutate trash m-1",
            "gmail mutate delete-draft r-1",
            "gmail mutate delete-label L1",
            "gmail mutate delete-reaction --id r-1",
            "gmail mutate unreact --id r-1",
            "gmail create-reaction --message m-1",
            "gmail unreact --id r-1",
            'cmd /c "gmail mutate send --to a@b"',
            'bash -c -- "gmail mutate send --to a@b"',
            'env -S "gmail mutate reply --message m-1 --body hi"',
            "exec gmail mutate delete-draft r-9",
            "echo m-1 | xargs -n 1 gmail mutate trash",
            'eval "gmail mutate forward m-1 a@b"',
            "& { gmail mutate delete-draft r-1 }",
            "gmail --unknown-flag val mutate send",
            "echo $(gmail mutate send --to a@b)",
            "echo `gmail mutate trash m-1`",
            'bash -ce "gmail mutate send --to a@b"',
            'powershell -Command "&" gmail mutate send --to a@b',
            f"powershell.exe -EncodedCommand {b64_send}",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(guard.inspect_command(cmd)["decision"], "deny")

    def test_ask_gmail_and_ambiguous_commands(self) -> None:
        for cmd in (
            "gmail mutate archive m-1",
            "gmail mutate update-draft r-1 --body updated",
            "gmail mutate batch-modify m-1 --add-labels L1",
            "gmail mutate mark-read m-1",
            "gmail mutate brand-new-future-action m-1",
            "gmail unknown-top-action arg1",
            "powershell.exe -EncodedCommand NOT_VALID_BASE64!!!",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(guard.inspect_command(cmd)["decision"], "ask")

    def test_no_redos_and_fail_closed_stdin(self) -> None:
        t0 = time.monotonic()
        res = guard.inspect_command(("$env:X=1" * 4000) + " gmail mutate send")
        self.assertEqual(res["decision"], "deny")
        self.assertLess(time.monotonic() - t0, 0.5)

        for raw in ("", "{invalid", "{}", json.dumps({"toolCall": {"name": "run_command", "args": {}}})):
            rc, out = _run_hook_stdin(raw)
            self.assertEqual(rc, 0)
            self.assertEqual(out["decision"], "ask")

    def test_hooks_json_cross_platform_command_runs(self) -> None:
        cfg = json.loads(_HOOKS_JSON_PATH.read_text(encoding="utf-8"))
        hook_cmd = cfg["honorarios-gmail-send-guard"]["PreToolUse"][0]["hooks"][0]["command"]
        self.assertIn("python3", hook_cmd)
        self.assertIn("py -3", hook_cmd)
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", hook_cmd],
                cwd=_REPO_ROOT / ".agents",
                input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "gmail mutate send"}}}),
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout.strip())["decision"], "deny")
