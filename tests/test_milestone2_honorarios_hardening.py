"""Targeted synthetic regression tests for Milestone 2 Honorários hardening (Items #26, #27, #28)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.generate_pdf import IntakeError, build_rendered_request, find_duplicate_record
from scripts.intake_questions import missing_questions
from scripts.request_identity import normalize_case_number
from scripts.source_parsing import service_date_evidence
from honorarios_app.backup import merge_history
from honorarios_app.cloud_cli import main as cloud_cli_main
from honorarios_app.services import AppPaths, recover_source_upload, review_intake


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
    from honorarios_app.cloud_cli import build_runtime_paths
    from honorarios_app.runtime import create_synthetic_runtime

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
    return build_runtime_paths(root)


def _run_cloud_cli(argv: list[str]) -> tuple[int, dict]:
    import io

    buf = io.StringIO()
    prev = sys.stdout
    try:
        sys.stdout = buf
        code = cloud_cli_main(argv)
    finally:
        sys.stdout = prev
    return code, json.loads(buf.getvalue())


class DeliveryStateIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.paths = _make_runtime(self.root)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _prepare_and_record(self, case_no: str, date_str: str, draft_id: str) -> tuple[dict, str]:
        intake_path = _write_json(
            self.root / f"{case_no.replace('/', '_')}.json",
            {
                "case_number": case_no,
                "service_date": date_str,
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
                "closing_date": "2026-12-01",
                "recipient_email": "beja.synthetic@" + "tribunais.org.pt",
            },
        )
        c_p, prep = _run_cloud_cli(["prepare", "--runtime-root", str(self.root), "--intake", str(intake_path)])
        self.assertEqual(c_p, 0, prep)
        payload_path = prep["handoffs"][0]["payload_path"]
        pdf_sha = prep["items"][0]["pdf_sha256"]
        c_r, rec = _run_cloud_cli(
            [
                "record-cloud-op",
                "--runtime-root",
                str(self.root),
                "--payload",
                payload_path,
                "--delivery-stage",
                "drafted",
                "--draft-id",
                draft_id,
            ]
        )
        self.assertEqual(c_r, 0, rec)
        return rec, pdf_sha

    def test_stage_persistence_hash_verification_partial_desync_and_reconciliation(self) -> None:
        rec, pdf_sha = self._prepare_and_record("501/26.0SYNTH", "2026-11-15", "r-501")
        # 1) record-cloud-op persists cloud_delivery_stage in BOTH log and duplicate index (#26)
        self.assertEqual(rec["draft_log_entries"][0].get("cloud_delivery_stage"), "drafted")
        self.assertEqual(rec["duplicate_index_entries"][0].get("cloud_delivery_stage"), "drafted")

        # 2) Verified-sent with mismatched attachment SHA-256 MUST fail closed!
        bad_sha = "f" * 64
        code_bad_hash, res_bad_hash = _run_cloud_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.root),
                "--draft-id",
                "r-501",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-501",
                "--sent-thread-id",
                "thr-501",
                "--sent-at",
                "2026-11-16T10:00:00Z",
                "--verification-method",
                "gmail_sent_exact_attachments",
                "--sent-attachment-sha256",
                bad_sha,
            ]
        )
        self.assertEqual(code_bad_hash, 2)
        self.assertIn("does not match recorded PDF SHA-256", res_bad_hash["error"])

        # 3) Missing recorded hash on ledger refuses verified_sent upgrade!
        _rec2, _ = self._prepare_and_record("502/26.0SYNTH", "2026-11-16", "r-502")
        log_rows = json.loads(self.paths.draft_log.read_text(encoding="utf-8"))
        dup_rows = json.loads(self.paths.duplicate_index.read_text(encoding="utf-8"))
        for row in [*log_rows, *dup_rows]:
            if row.get("draft_id") == "r-502":
                row.pop("pdf_sha256", None)
                row.pop("attachment_sha256", None)
        _write_json(self.paths.draft_log, log_rows)
        _write_json(self.paths.duplicate_index, dup_rows)
        code_no_rec_sha, res_no_rec_sha = _run_cloud_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.root),
                "--draft-id",
                "r-502",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-502",
                "--sent-thread-id",
                "thr-502",
                "--sent-at",
                "2026-11-16T10:00:00Z",
                "--verification-method",
                "gmail_sent_exact_attachments",
                "--sent-attachment-sha256",
                pdf_sha,
            ]
        )
        self.assertEqual(code_no_rec_sha, 2)
        self.assertIn("without trusted recorded attachment SHA-256", res_no_rec_sha["error"])

        # 4) Valid verified_sent upgrade + idempotent repeat + conflicting repeat rejected
        code_ok, res_ok = _run_cloud_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.root),
                "--draft-id",
                "r-501",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-501",
                "--sent-thread-id",
                "thr-501",
                "--sent-at",
                "2026-11-16T10:00:00Z",
                "--verification-method",
                "gmail_sent_exact_attachments",
                "--sent-attachment-sha256",
                pdf_sha,
            ]
        )
        self.assertEqual(code_ok, 0, res_ok)
        code_repeat, _ = _run_cloud_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.root),
                "--draft-id",
                "r-501",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-501",
                "--sent-thread-id",
                "thr-501",
                "--sent-at",
                "2026-11-16T10:00:00Z",
                "--verification-method",
                "gmail_sent_exact_attachments",
                "--sent-attachment-sha256",
                pdf_sha,
            ]
        )
        self.assertEqual(code_repeat, 0)
        code_conflict, _ = _run_cloud_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.root),
                "--draft-id",
                "r-501",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-OTHER",
                "--sent-thread-id",
                "thr-501",
                "--sent-at",
                "2026-11-16T10:00:00Z",
                "--verification-method",
                "gmail_sent_exact_attachments",
                "--sent-attachment-sha256",
                pdf_sha,
            ]
        )
        self.assertEqual(code_conflict, 2)

        # 5) Partial-write desync: draft_log still says active, while duplicate_index already says verified_sent -> downgrade blocked!
        log_rows = json.loads(self.paths.draft_log.read_text(encoding="utf-8"))
        for row in log_rows:
            if row.get("draft_id") == "r-501":
                row["status"] = "active"
                row["verification_method"] = ""
                row["cloud_delivery_stage"] = "drafted"
        _write_json(self.paths.draft_log, log_rows)
        code_desync, res_desync = _run_cloud_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.root),
                "--draft-id",
                "r-501",
                "--stage",
                "manual_sent",
                "--user-confirmed-sent",
            ]
        )
        self.assertEqual(code_desync, 2)
        self.assertIn("independently verified as sent", res_desync["error"])

        # 6) backup.merge_history refuses newer manual_sent overwriting older verified_sent
        verified_rec = {
            "draft_id": "r-merge",
            "case_number": "503/26.0SYNTH",
            "service_date": "2026-11-10",
            "status": "sent",
            "verification_method": "gmail_sent_exact_attachments",
            "sent_message_id": "msg-ver",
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

        # 7) Re-recording existing active draft_id (upsert) still returns matching log & dup entries (#EGM-10)
        self._prepare_and_record("504/26.0SYNTH", "2026-11-18", "r-upsert")
        upsert_payload = next(
            p
            for p in (self.root / "output" / "email-drafts").glob("*.json")
            if "504/26.0SYNTH" in p.read_text(encoding="utf-8")
        )
        re_code, re_rec = _run_cloud_cli(
            [
                "record-cloud-op",
                "--runtime-root",
                str(self.root),
                "--payload",
                str(upsert_payload),
                "--delivery-stage",
                "drafted",
                "--draft-id",
                "r-upsert",
            ]
        )
        self.assertEqual(re_code, 0, re_rec)
        self.assertTrue(any(r.get("draft_id") == "r-upsert" for r in re_rec["draft_log_entries"]))
        self.assertTrue(any(r.get("draft_id") == "r-upsert" for r in re_rec["duplicate_index_entries"]))


class CaseNormalizationAndOverrideTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.paths = _make_runtime(self.root)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_case_number_normalization_and_distinctions(self) -> None:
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

        # Legally distinct case identifiers must NEVER merge
        self.assertNotEqual(normalize_case_number("398/24.5SYNTH-A"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/24.5SYNTH.1"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/24.6SYNTH"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/25.5SYNTH"), normalize_case_number("398/24.5SYNTH"))
        self.assertNotEqual(normalize_case_number("398/24.5TST"), normalize_case_number("398/24.5SYNTH"))

        # Duplicate detection catches prefixed/OCR variants while keeping distinct cases/dates separate
        _write_json(
            self.paths.duplicate_index,
            [{"case_number": "398/24.5SYNTH", "service_date": "2026-11-10", "status": "sent", "draft_id": "r-dup"}],
        )
        dup = find_duplicate_record(
            {"case_number": "Proc. n.º 00398/24,5SYNTH", "service_date": "2026-11-10"},
            self.paths.duplicate_index,
        )
        self.assertIsNotNone(dup)
        self.assertIsNone(
            find_duplicate_record({"case_number": "398/24.5SYNTH-A", "service_date": "2026-11-10"}, self.paths.duplicate_index)
        )
        self.assertIsNone(
            find_duplicate_record({"case_number": "398/24.5SYNTH", "service_date": "2026-11-11"}, self.paths.duplicate_index)
        )

        # cloud_cli prepare with --allow-duplicate requires an audit reason when overriding a duplicate
        dup_intake = _write_json(
            self.root / "dup.json",
            {
                "case_number": "Proc. n.º 0398/24.5SYNTH",
                "service_date": "2026-11-10",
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
                "closing_date": "2026-11-11",
                "recipient_email": "beja.synthetic@" + "tribunais.org.pt",
            },
        )
        code_no_reason, res_no_reason = _run_cloud_cli(
            ["prepare", "--runtime-root", str(self.root), "--intake", str(dup_intake), "--allow-duplicate"]
        )
        self.assertEqual(code_no_reason, 2)
        self.assertIn("Audit reason required", res_no_reason["error"])

        # Sent records remain strictly non-replaceable even with --allow-duplicate + --duplicate-reason
        code_sent_block, res_sent_block = _run_cloud_cli(
            [
                "prepare",
                "--runtime-root",
                str(self.root),
                "--intake",
                str(dup_intake),
                "--allow-duplicate",
                "--duplicate-reason",
                "Separate court fee confirmed",
            ]
        )
        self.assertEqual(code_sent_block, 2)
        self.assertIn("sent or non-replaceable", res_sent_block["error"])

        # Local pdf_only duplicate overrides cleanly when an audit reason is provided
        _write_json(
            self.paths.duplicate_index,
            [{"case_number": "398/24.5SYNTH", "service_date": "2026-11-10", "status": "pdf_only"}],
        )
        code_with_reason, res_with_reason = _run_cloud_cli(
            [
                "prepare",
                "--runtime-root",
                str(self.root),
                "--intake",
                str(dup_intake),
                "--allow-duplicate",
                "--duplicate-reason",
                "Separate court fee confirmed",
            ]
        )
        self.assertEqual(code_with_reason, 0, res_with_reason)
        self.assertEqual(res_with_reason["duplicate_override_reason"], "Separate court fee confirmed")


class FutureAppointmentDateGatingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.root = Path(self._td.name)
        self.paths = _make_runtime(self.root)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_source_parsing_scenarios_with_fixed_reference_date(self) -> None:
        ref = "2026-12-06"

        # 1) Future interpreting summons (ISO & Portuguese month names)
        ev_future = service_date_evidence(
            "Tribunal Judicial de Beja\nProcesso 601/26.0SYNTH\nEmitido em 2026-12-01.\n"
            "Fica notificado o intérprete para comparecer no dia 20 de dezembro de 2026.",
            source_kind="notification_pdf",
            reference_date=ref,
        )
        self.assertEqual(ev_future.value, "")
        self.assertEqual(ev_future.future_appointment_dates, ("2026-12-20",))
        self.assertTrue(ev_future.needs_confirmation)

        # 2) Past completed assignment passes cleanly
        ev_past_service = service_date_evidence(
            "Tribunal Judicial de Beja\nEmitido em 2026-12-01.\n"
            "Serviço de interpretação prestado em 15 de novembro de 2026.",
            source_kind="notification_pdf",
            reference_date=ref,
        )
        self.assertEqual(ev_past_service.value, "2026-11-15")
        self.assertFalse(ev_past_service.needs_confirmation)

        # 3) Notification with issue date + past appointment date selects appointment date
        ev_past_appt = service_date_evidence(
            "Tribunal Judicial de Beja\nData de emissão: 01/11/2026.\n"
            "Notifica-se o intérprete para comparecer no dia 15/11/2026.",
            source_kind="notification_pdf",
            reference_date=ref,
        )
        self.assertEqual(ev_past_appt.value, "2026-11-15")

        # 4) Past completed service + separate future hearing keeps past completed date
        ev_mixed_completed = service_date_evidence(
            "Tribunal Judicial de Beja\nO serviço de interpretação decorreu no dia 2026-11-18.\n"
            "Nova diligência agendada para 2026-12-22.",
            source_kind="notification_pdf",
            reference_date=ref,
        )
        self.assertEqual(ev_mixed_completed.value, "2026-11-18")

        # 5) Adjourned / cancelled hearing ignored
        ev_adjourned = service_date_evidence(
            "Tribunal Judicial de Beja\nIntérprete nomeado.\nA audiência marcada para 2026-11-20 foi adiada.",
            source_kind="notification_pdf",
            reference_date=ref,
        )
        self.assertEqual(ev_adjourned.value, "")

    def test_upload_review_and_pdf_generation_block_future_appointments(self) -> None:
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
        translation_pdf = _write_clean_pdf(
            self.root / "translation_payment.pdf",
            "Tribunal Judicial de Beja\nProcesso 604/26.0SYNTH\n"
            "Proceda-se ao pagamento de honorários pela tradução escrita de 5 páginas realizada em 2026-11-20.",
        )

        with patch("honorarios_app.services.app_current_date", return_value="2026-12-06"), patch(
            "scripts.generate_pdf.current_lisbon_date_obj",
            return_value=__import__("datetime").date(2026, 12, 6),
        ):
            # Future summons notification PDF must NOT be ready!
            up_future = recover_source_upload(
                filename="future_summons.pdf",
                content_type="application/pdf",
                content=future_pdf.read_bytes(),
                source_kind="notification_pdf",
                ai_recovery_mode="off",
                paths=self.paths,
            )
            self.assertEqual(up_future["candidate_intake"].get("service_date", ""), "")
            self.assertEqual(up_future["candidate_intake"].get("future_appointment_dates"), ["2026-12-22"])
            self.assertEqual(up_future["review"]["status"], "needs_info")
            self.assertTrue(any(q["field"] == "service_date" for q in up_future["review"]["questions"]))

            # Past completed notice works smoothly without extra friction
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

            # Translation payment order set aside, never prepares interpreting PDF
            up_trans = recover_source_upload(
                filename="translation_payment.pdf",
                content_type="application/pdf",
                content=translation_pdf.read_bytes(),
                source_kind="notification_pdf",
                ai_recovery_mode="off",
                paths=self.paths,
            )
            self.assertEqual(up_trans["review"]["status"], "set_aside")

            # Direct review & build_rendered_request reject an explicitly future service_date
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
            rev_future = review_intake(future_intake, self.paths)
            self.assertEqual(rev_future["status"], "needs_info")
            self.assertTrue(any(q["field"] == "service_date" for q in missing_questions(future_intake)))
            profile = json.loads((self.root / "config" / "profile.json").read_text(encoding="utf-8"))
            with self.assertRaisesRegex(IntakeError, "in the future"):
                build_rendered_request(future_intake, profile)
