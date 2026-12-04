"""Negative security tests proving Gmail send/delete operations are blocked at every boundary."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from honorarios_app.gmail_draft_api import assert_allowed_gmail_api_request, create_gmail_draft_from_payload
from honorarios_app.gmail_sent_sync import GmailSentReader, Unconfirmed
from honorarios_app.runtime import SYNTHETIC_COURT_EMAIL, create_synthetic_runtime, runtime_path_overrides
from honorarios_app.services import AppPaths, prepare_intakes
from honorarios_app.web import create_app
from scripts.antigravity_gmail_handoff import assert_draft_only_gmail_cli_command, build_antigravity_gmail_handoff

ROOT = Path(__file__).resolve().parents[1]


class GmailDraftOnlySecurityTests(unittest.TestCase):
    def test_backend_transport_allowlist_blocks_all_send_and_delete_endpoints_before_network(self) -> None:
        allowed = [
            ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts"),
            ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/r-123"),
            ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/profile"),
            ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages"),
            ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages/msg-1/attachments/att-1"),
            ("POST", "https://oauth2.googleapis.com/token"),
        ]
        for method, url in allowed:
            with self.subTest(method=method, url=url):
                assert_allowed_gmail_api_request(method, url)

        blocked = [
            ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"),
            ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/send"),
            ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/r-123/send"),
            ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/r-123%2fsend"),
            ("GET", "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"),
            ("DELETE", "https://gmail.googleapis.com/gmail/v1/users/me/drafts/r-123"),
            ("DELETE", "https://gmail.googleapis.com/gmail/v1/users/me/messages/m-123"),
            ("POST", "https://gmail.googleapis.com/gmail/v1/users/me/messages/batchModify"),
            ("POST", "https://gmail.googleapis.com/upload/gmail/v1/users/me/messages/send"),
            ("POST", "http://gmail.googleapis.com/gmail/v1/users/me/drafts"),
        ]
        for method, url in blocked:
            with self.subTest(method=method, url=url):
                with self.assertRaises(PermissionError):
                    assert_allowed_gmail_api_request(method, url)

    def test_sent_reader_rejects_prohibited_gmail_paths_before_httpx(self) -> None:
        with patch("socket.socket.connect", side_effect=AssertionError("Network forbidden in negative security tests")):
            reader = GmailSentReader("synthetic-access-token")
            try:
                with self.assertRaises(PermissionError):
                    reader.get("/send")
                with self.assertRaises(PermissionError):
                    reader._get("https://gmail.googleapis.com/gmail/v1/users/me/drafts/r-123/send")
                with self.assertRaises((PermissionError, Unconfirmed)):
                    reader.draft_exists("abc/send")
            finally:
                reader.close()

    def test_antigravity_cli_handoff_allows_create_draft_only_and_rejects_send_commands(self) -> None:
        assert_draft_only_gmail_cli_command("gmail mutate create-draft --to 'a@example.test' --subject 'Hi' --body-file 'b.txt'")
        for forbidden in (
            "gmail mutate send --to a@example.test",
            "gmail mutate send-draft --draft-id 123",
            "gmail mutate send-with-attachment --to a@example.test",
            "gmail mutate reply --message-id 123",
            "gmail mutate forward --message-id 123",
            "gmail mutate trash --message-id 123",
            "gmail mutate delete-draft --draft-id 123",
        ):
            with self.subTest(forbidden=forbidden):
                with self.assertRaises(PermissionError):
                    assert_draft_only_gmail_cli_command(forbidden)

        with tempfile.TemporaryDirectory(prefix="honorarios-handoff-guard-") as tmp:
            root = Path(tmp)
            create_synthetic_runtime(root)
            paths = AppPaths(**runtime_path_overrides(root))
            intake = json.loads((ROOT / "examples/intake.synthetic.example.json").read_text(encoding="utf-8"))
            intake["recipient_email"] = SYNTHETIC_COURT_EMAIL
            prepared = prepare_intakes([intake], paths)
            handoff = build_antigravity_gmail_handoff(prepared["items"][0]["draft_payload"], body_dir=root / "bodies")
            self.assertFalse(handoff["send_allowed"])
            self.assertTrue(handoff["draft_only"])
            self.assertIn("gmail mutate create-draft", handoff["cli_command"])

    def test_fastapi_app_exposes_zero_gmail_send_routes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="honorarios-router-guard-") as tmp:
            create_synthetic_runtime(tmp)
            app = create_app(**runtime_path_overrides(tmp))
            route_paths = [str(getattr(route, "path", "")) for route in app.routes]
            gmail_paths = [path for path in route_paths if "gmail" in path.lower()]
            self.assertTrue(gmail_paths)
            for path in gmail_paths:
                self.assertNotIn("send", path.lower(), path)
                self.assertNotIn("delete", path.lower(), path)
                self.assertNotIn("trash", path.lower(), path)


if __name__ == "__main__":
    unittest.main()
