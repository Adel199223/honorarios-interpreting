"""Targeted synthetic regression tests for shared Honorários hardening backported to Windows."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from honorarios_app.backup import merge_history
from honorarios_app.runtime import create_synthetic_runtime, runtime_path_overrides
from honorarios_app.services import AppPaths, recover_source_upload, review_intake
from scripts.generate_pdf import IntakeError, build_rendered_request, find_duplicate_record
from scripts.intake_questions import missing_questions
from scripts.request_identity import normalize_case_number
from scripts.source_parsing import service_date_evidence


def _write_json(path: Path, payload: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def _write_clean_pdf(path: Path, text: str) -> Path:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    path.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(path), pagesize=A4)
    y = 780
    for line in text.splitlines():
        c.drawString(50, y, line)
        y -= 16
    c.showPage()
    c.save()
    return path


def _make_runtime(root: Path) -> AppPaths:
    create_synthetic_runtime(root)
    _write_json(root / "data" / "court-emails.json", [{"name": "Tribunal Judicial de Beja", "email": "beja.synthetic@" + "tribunais.org.pt"}])
    _write_json(
        root / "data" / "service-profiles.json",
        {
            "tribunal_beja": {
                "label": "Tribunal de Beja",
                "keywords": ["Tribunal", "Beja"],
                "defaults": {
                    "payment_entity": "Tribunal Judicial de Beja",
                    "service_entity": "Tribunal Judicial de Beja",
                    "service_entity_type": "court",
                    "service_place": "Tribunal Judicial de Beja",
                    "recipient_email": "beja.synthetic@" + "tribunais.org.pt",
                    "claim_interpreting": True,
                    "claim_transport": False,
                    "closing_city": "Beja",
                },
            }
        },
    )
    _write_json(root / "config" / "ai.local.json", {"provider": "gemini", "enabled": False})
    return AppPaths(**runtime_path_overrides(root))


class SharedHonorariosHardeningTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.paths = _make_runtime(self.root)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_case_normalization_and_distinctions(self) -> None:
        variants = [
            "398/24.5SYNTH",
            "Proc. n.º 00398/24.5SYNTH",
            "Processo nº 398 / 24.5 SYNTH.",
            "NUIPC: 398/24,5SYNTH",
            "Autos de Proc. nº 0398/24.5SYNTH",
            "ｎ.º 398/24.5SYNTH",
        ]
        for raw in variants:
            self.assertEqual(normalize_case_number(raw), "398/24.5SYNTH", raw)

        # Legally distinct identifiers must remain distinct
        self.assertNotEqual(normalize_case_number("398/24.5SYNTH-A"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/24.5SYNTH.1"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/24.6SYNTH"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/25.5SYNTH"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/24.5TST"), normalize_case_number("398/24.5SYNTH"))

        _write_json(
            self.paths.duplicate_index,
            [{"case_number": "398/24.5SYNTH", "service_date": "2026-11-10", "status": "sent", "draft_id": "r-dup"}],
        )
        self.assertIsNotNone(
            find_duplicate_record(
                {"case_number": "Proc. n.º 00398/24,5SYNTH", "service_date": "2026-11-10"},
                self.paths.duplicate_index,
            )
        )
        self.assertIsNone(
            find_duplicate_record(
                {"case_number": "398/24.5SYNTH-A", "service_date": "2026-11-10"},
                self.paths.duplicate_index,
            )
        )

    def test_merge_history_anti_downgrade_and_pdf_preservation(self) -> None:
        verified_rec = {
            "draft_id": "r-merge",
            "case_number": "503/26.0SYNTH",
            "service_date": "2026-11-10",
            "status": "sent",
            "verification_method": "gmail_sent_exact_attachments",
            "sent_message_id": "msg-ver",
            "pdf": str(self.root / "Req.pdf"),
            "updated_at": "2026-11-11T10:00:00+00:00",
        }
        weaker_newer = {
            "draft_id": "r-merge",
            "case_number": "503/26.0SYNTH",
            "service_date": "2026-11-10",
            "status": "sent",
            "verification_method": "user_confirmed_manual_gmail_send",
            "updated_at": "2026-11-12T10:00:00+00:00",
        }
        with self.assertRaisesRegex(IntakeError, "downgrade independently verified"):
            merge_history([verified_rec], [weaker_newer], duplicate=False)

        active_with_pdf = {
            "draft_id": "r-ord",
            "case_number": "504/26.0SYNTH",
            "service_date": "2026-11-10",
            "status": "active",
            "pdf": str(self.root / "Req504.pdf"),
            "updated_at": "2026-11-11T10:00:00+00:00",
        }
        sent_without_pdf = {
            "draft_id": "r-ord",
            "case_number": "504/26.0SYNTH",
            "service_date": "2026-11-10",
            "status": "sent",
            "verification_method": "gmail_sent_exact_attachments",
            "sent_message_id": "msg-504",
            "updated_at": "2026-11-12T10:00:00+00:00",
        }
        merged_forward = merge_history([active_with_pdf], [sent_without_pdf], duplicate=False)
        merged_reverse = merge_history([sent_without_pdf], [active_with_pdf], duplicate=False)
        self.assertEqual(merged_forward[0]["pdf"], active_with_pdf["pdf"])
        self.assertEqual(merged_reverse[0]["pdf"], active_with_pdf["pdf"])

    def test_future_appointment_blocking_and_past_control(self) -> None:
        ref = "2026-12-06"
        ev_future = service_date_evidence(
            "Tribunal Judicial de Beja\nProcesso 601/26.0SYNTH\nEmitido em 2026-12-01.\n"
            "Fica notificado o intérprete para comparecer no dia 20 de dezembro de 2026.",
            source_kind="notification_pdf",
            reference_date=ref,
        )
        self.assertEqual(ev_future.value, "")
        self.assertEqual(ev_future.future_appointment_dates, ("2026-12-20",))
        self.assertTrue(ev_future.needs_confirmation)

        future_pdf = _write_clean_pdf(
            self.root / "future_summons.pdf",
            "Tribunal Judicial de Beja\nProcesso 602/26.0SYNTH\n"
            "NOTA DE NOTIFICAÇÃO\nData de emissão: 2026-12-01\n"
            "Fica notificado o intérprete para comparecer no dia 2026-12-22 às 10h00.",
        )
        past_pdf = _write_clean_pdf(
            self.root / "past_notice.pdf",
            "Tribunal Judicial de Beja\nProcesso 603/26.0SYNTH\n"
            "NOTA DE NOTIFICAÇÃO\nData de emissão: 2026-11-01\n"
            "Fica notificado o intérprete para comparecer no dia 2026-11-20 às 10h00.",
        )

        with patch("honorarios_app.services.app_current_date", return_value="2026-12-06"), patch(
            "scripts.generate_pdf.current_lisbon_date_obj",
            return_value=__import__("datetime").date(2026, 12, 6),
        ):
            up_future = recover_source_upload(
                filename="future_summons.pdf",
                content_type="application/pdf",
                content=future_pdf.read_bytes(),
                source_kind="notification_pdf",
                ai_recovery_mode="off",
                paths=self.paths,
            )
            self.assertEqual(up_future["candidate_intake"].get("service_date", ""), "")
            self.assertEqual(up_future["review"]["status"], "needs_info")

            up_past = recover_source_upload(
                filename="past_notice.pdf",
                content_type="application/pdf",
                content=past_pdf.read_bytes(),
                source_kind="notification_pdf",
                ai_recovery_mode="off",
                paths=self.paths,
            )
            self.assertEqual(up_past["candidate_intake"].get("service_date"), "2026-11-20")
            self.assertEqual(up_past["review"]["status"], "ready", up_past["review"])

            future_intake = {
                "case_number": "605/26.0SYNTH",
                "service_date": "2026-12-22",
                "service_date_source": "user_confirmed",
                "addressee": "Exmo. Sr. Juiz\nTribunal Judicial de Beja",
                "payment_entity": "Tribunal Judicial de Beja",
                "service_entity": "Tribunal Judicial de Beja",
                "service_entity_type": "court",
                "entities_differ": False,
                "service_place": "Tribunal Judicial de Beja",
                "claim_interpreting": True,
                "claim_transport": False,
                "closing_city": "Beja",
                "closing_date": "2026-12-06",
                "recipient_email": "beja.synthetic@" + "tribunais.org.pt",
            }
            self.assertEqual(review_intake(future_intake, self.paths)["status"], "needs_info")
            self.assertTrue(any(q["field"] == "service_date" for q in missing_questions(future_intake)))
            profile = json.loads((self.root / "config" / "profile.json").read_text(encoding="utf-8"))
            with self.assertRaisesRegex(IntakeError, "in the future"):
                build_rendered_request(future_intake, profile)
