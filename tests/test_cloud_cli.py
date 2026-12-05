"""Tests for the headless cloud operational CLI and POSIX/PyMuPDF portability."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from honorarios_app import cloud_cli
from honorarios_app.personal_profiles import _default_legalpdf_settings_path
from honorarios_app.runtime import SYNTHETIC_COURT_EMAIL, create_synthetic_runtime
from honorarios_app.services import render_pdf_pages_for_source
from scripts.generate_pdf import CANONICAL_TEMPLATE_VERSION
from scripts.prepare_honorarios import render_png


def _make_text_pdf(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = canvas.Canvas(str(path), pagesize=A4)
    y = 780
    for line in lines:
        pdf.drawString(50, y, line)
        y -= 18
    pdf.save()
    return path


def _run_cli(argv: list[str]) -> tuple[int, dict]:
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = cloud_cli.main(argv)
    payload = json.loads(stdout.getvalue())
    return code, payload


def _pdf_text(path: Path) -> str:
    return " ".join((" ".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)).split())


class CloudCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="honorarios-cloud-cli-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.runtime_root = self.root / "runtime"
        create_synthetic_runtime(self.runtime_root)

    def _write_intake(self, name: str, data: dict) -> Path:
        path = self.runtime_root / "output" / "intakes" / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return path

    def test_status_reports_canonical_template_and_draft_only(self) -> None:
        code, payload = _run_cli(["status", "--runtime-root", str(self.runtime_root)])
        self.assertEqual(code, 0)
        self.assertEqual(payload["canonical_template_version"], CANONICAL_TEMPLATE_VERSION)
        self.assertTrue(payload["draft_only"])
        self.assertFalse(payload["send_allowed"])

    def test_interpreting_only_and_with_transport_canonical_pdf(self) -> None:
        base_intake = {
            "case_number": "101/26.0TSTXX",
            "service_date": "2026-10-15",
            "service_date_source": "user_confirmed",
            "addressee": "Exmo. Sr. Procurador da República\nExample Court",
            "payment_entity": "Example Court",
            "service_entity": "Example Court",
            "service_entity_type": "court",
            "entities_differ": False,
            "service_place": "Example Court",
            "claim_interpreting": True,
            "claim_transport": False,
            "closing_city": "Example City",
            "closing_date": "2026-10-16",
            "recipient_email": SYNTHETIC_COURT_EMAIL,
        }
        intake_only = self._write_intake("interpreting_only", base_intake)
        code, prepared = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_only)])
        self.assertEqual(code, 0)
        self.assertEqual(prepared["status"], "prepared")
        self.assertTrue(prepared["draft_only"])
        self.assertFalse(prepared["send_allowed"])
        pdf_path = Path(prepared["items"][0]["pdf_path"])
        text = _pdf_text(pdf_path)
        self.assertIn("101/26.0TSTXX", text)
        self.assertIn("Este serviço inclui a taxa IVA de 23% e não tem retenção de IRS.", text)
        self.assertIn("O Pagamento deverá ser efetuado para o seguinte IBAN:", text)
        self.assertIn("Espera deferimento", text)
        self.assertIn("O requerente", text)
        self.assertNotIn("Assinatura", text)
        self.assertNotIn("deslocação", text.lower())

        transport_intake = {
            **base_intake,
            "case_number": "102/26.0TSTXX",
            "claim_transport": True,
            "transport": {
                "origin": "Example City",
                "destination": "Example City",
                "km_one_way": 25,
                "round_trip_phrase": "ida_volta",
            },
        }
        intake_tr = self._write_intake("interpreting_transport", transport_intake)
        code_tr, prepared_tr = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_tr)])
        self.assertEqual(code_tr, 0)
        text_tr = _pdf_text(Path(prepared_tr["items"][0]["pdf_path"]))
        self.assertIn("despesas de transporte", text_tr.lower())
        self.assertIn("25", text_tr)

    def test_travel_only_omits_vat_irs_clause(self) -> None:
        travel_intake = self._write_intake(
            "travel_only",
            {
                "case_number": "103/26.0TSTXX",
                "service_date": "2026-10-18",
                "service_date_source": "user_confirmed",
                "addressee": "Exmo. Sr. Procurador da República\nExample Court",
                "payment_entity": "Example Court",
                "service_entity": "Example Court",
                "service_entity_type": "court",
                "entities_differ": False,
                "service_place": "Example Court",
                "claim_interpreting": False,
                "claim_transport": True,
                "transport": {
                    "origin": "Example City",
                    "destination": "Example City",
                    "km_one_way": 18,
                    "round_trip_phrase": "ida_volta",
                },
                "closing_city": "Example City",
                "closing_date": "2026-10-19",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        code, prepared = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(travel_intake)])
        self.assertEqual(code, 0)
        text = _pdf_text(Path(prepared["items"][0]["pdf_path"]))
        self.assertIn("despesas de transporte", text.lower())
        self.assertNotIn("taxa IVA de 23%", text)

    def test_shared_visit_enforces_single_travel_owner(self) -> None:
        common = {
            "service_date": "2026-10-20",
            "service_date_source": "user_confirmed",
            "addressee": "Exmo. Sr. Procurador da República\nExample Court",
            "payment_entity": "Example Court",
            "service_entity": "Example Police Station",
            "service_entity_type": "police",
            "entities_differ": True,
            "service_place": "Example Police Station",
            "claim_interpreting": True,
            "closing_city": "Example City",
            "closing_date": "2026-10-20",
            "recipient_email": SYNTHETIC_COURT_EMAIL,
        }
        i1 = self._write_intake(
            "shared_1",
            {
                **common,
                "case_number": "104/26.0TSTXX",
                "claim_transport": True,
                "transport": {"origin": "Example City", "destination": "Example City", "km_one_way": 12, "round_trip_phrase": "ida_volta"},
            },
        )
        i2 = self._write_intake(
            "shared_2",
            {
                **common,
                "case_number": "105/26.0TSTXX",
                "claim_transport": False,
                "transport": {"origin": "Example City", "destination": "Example City", "km_one_way": 12, "round_trip_phrase": "ida_volta"},
            },
        )
        code, prepared = _run_cli(
            ["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(i1), str(i2), "--email-grouping", "shared_visit"]
        )
        self.assertEqual(code, 0)
        self.assertEqual(prepared["status"], "prepared", prepared)
        self.assertEqual(len(prepared["items"]), 2)
        self.assertEqual(len(prepared["handoffs"]), 1)
        self.assertEqual(len(prepared["handoffs"][0]["attachment_files"]), 2)

        # Reject claiming transport on both in the same shared visit.
        i2_bad = self._write_intake(
            "shared_2_bad",
            {
                **common,
                "case_number": "105/26.0TSTXX",
                "claim_transport": True,
                "transport": {"origin": "Example City", "destination": "Example City", "km_one_way": 12, "round_trip_phrase": "ida_volta"},
            },
        )
        code_bad, blocked = _run_cli(
            ["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(i1), str(i2_bad), "--email-grouping", "shared_visit"]
        )
        self.assertEqual(code_bad, 0)
        self.assertEqual(blocked["status"], "blocked")

    def test_uncertain_date_prompts_then_unblocks_and_duplicate_blocks_repeat(self) -> None:
        pdf = _make_text_pdf(
            self.root / "summons_missing_date.pdf",
            [
                "Tribunal Judicial de Example City",
                "Processo n.º 106/26.0TSTXX",
                "Notificacao de interprete",
                "Comparecer nas instalacoes de Example Court.",
            ],
        )
        code, uploaded = _run_cli(
            ["intake-upload", "--runtime-root", str(self.runtime_root), "--file", str(pdf), "--allow-ai", "false"]
        )
        self.assertEqual(code, 0)
        self.assertTrue(uploaded["needs_info"])
        self.assertTrue(uploaded["questions"])
        intake_path = uploaded["intake_path"]

        # Patch missing fields via review and verify ready
        patch_file = self.root / "patch.json"
        patch_file.write_text(
            json.dumps(
                {
                    "service_date": "2026-10-22",
                    "service_date_source": "user_confirmed",
                    "payment_entity": "Example Court",
                    "service_entity": "Example Court",
                    "service_entity_type": "court",
                    "service_place": "Example Court",
                    "addressee": "Exmo. Sr. Procurador da República\nExample Court",
                    "recipient_email": SYNTHETIC_COURT_EMAIL,
                    "closing_city": "Example City",
                    "closing_date": "2026-10-23",
                    "claim_interpreting": True,
                    "claim_transport": False,
                }
            ),
            encoding="utf-8",
        )
        code_rev, reviewed = _run_cli(
            ["review", "--runtime-root", str(self.runtime_root), "--intake", intake_path, "--patch-json", str(patch_file)]
        )
        self.assertEqual(code_rev, 0)
        self.assertTrue(reviewed["ready"], reviewed)

        code_prep, prepared = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", intake_path])
        self.assertEqual(code_prep, 0)
        self.assertEqual(prepared["status"], "prepared")
        payload_path = prepared["handoffs"][0]["payload_path"]

        code_rec, recorded = _run_cli(["record-cloud-op", "--runtime-root", str(self.runtime_root), "--payload", payload_path])
        self.assertEqual(code_rec, 0)
        self.assertEqual(recorded["status"], "recorded")
        self.assertEqual(recorded["cloud_delivery_stage"], "generated")
        self.assertTrue(recorded["draft_id"].startswith("cloud-prepared-"))

        with self.assertRaises(SystemExit):
            _run_cli(
                [
                    "record-cloud-op",
                    "--runtime-root",
                    str(self.runtime_root),
                    "--payload",
                    payload_path,
                    "--delivery-stage",
                    "sent",
                ]
            )

        code_stage, rec_stage = _run_cli(
            [
                "record-cloud-op",
                "--runtime-root",
                str(self.runtime_root),
                "--payload",
                payload_path,
                "--delivery-stage",
                "drafted",
            ]
        )
        self.assertEqual(code_stage, 0)
        self.assertEqual(rec_stage["cloud_delivery_stage"], "drafted")

        # Repeating prepare for the same case/date must now block as duplicate!
        code_dup, dup_res = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", intake_path])
        self.assertEqual(code_dup, 0)
        self.assertEqual(dup_res["status"], "blocked")

    def test_written_translation_notice_excluded_and_issued_fee_note_warned(self) -> None:
        tr_pdf = _make_text_pdf(
            self.root / "translation_notice.pdf",
            [
                "Processo n.º 107/26.0TSTXX",
                "Notificacao para pagamento de traducao escrita.",
                "O documento traduzido contem 1200 palavras.",
            ],
        )
        code, uploaded = _run_cli(
            ["intake-upload", "--runtime-root", str(self.runtime_root), "--file", str(tr_pdf), "--allow-ai", "false"]
        )
        self.assertEqual(code, 0)
        self.assertTrue(uploaded["set_aside"])

        issued_pdf = _make_text_pdf(
            self.root / "already_issued_fee_note.pdf",
            [
                "Processo n.º 108/26.0TSTXX",
                "Informa-se que foi emitida a nota de honorarios em 2026-10-10.",
                "Interprete compareceu em 2026-10-10.",
            ],
        )
        code2, uploaded2 = _run_cli(
            ["intake-upload", "--runtime-root", str(self.runtime_root), "--file", str(issued_pdf), "--allow-ai", "false"]
        )
        self.assertEqual(code2, 0)
        self.assertTrue(uploaded2["already_issued_fee_note"])

    def test_pymupdf_fallback_when_pdftoppm_missing_and_posix_settings_path(self) -> None:
        pdf = _make_text_pdf(self.root / "render_sample.pdf", ["Processo n.º 109/26.0TSTXX"])
        render_dir = self.root / "renders"

        class _FakePixmap:
            def save(self, path: str) -> None:
                Path(path).write_bytes(b"\x89PNG\r\n\x1a\nfake")

        class _FakePage:
            def get_pixmap(self, dpi: int = 200) -> _FakePixmap:
                return _FakePixmap()

        class _FakeDoc:
            def __enter__(self):
                return self

            def __exit__(self, *args) -> None:
                return None

            def __len__(self) -> int:
                return 1

            def __getitem__(self, idx: int) -> _FakePage:
                return _FakePage()

        class _FakeFitz:
            @staticmethod
            def open(_path: str) -> _FakeDoc:
                return _FakeDoc()

        import sys

        with patch("scripts.prepare_honorarios.shutil.which", return_value=None), patch(
            "honorarios_app.services.shutil.which", return_value=None
        ), patch.dict(sys.modules, {"fitz": _FakeFitz()}):
            pngs = render_png(pdf, render_dir)
            self.assertEqual(len(pngs), 1)
            self.assertTrue(Path(pngs[0]).is_file())
            pages, warnings = render_pdf_pages_for_source(pdf, max_pages=1)
            self.assertEqual(len(pages), 1)
            self.assertEqual(warnings, [])

        with patch.dict(os.environ, {"APPDATA": "/tmp/custom-appdata"}):
            self.assertEqual(
                _default_legalpdf_settings_path(platform_name="posix").as_posix().lstrip("C:"),
                "/tmp/custom-appdata/LegalPDFTranslate/settings.json",
            )

    def test_cross_process_subprocess_prepare_then_record(self) -> None:
        intake_path = self._write_intake(
            "cross_process_case",
            {
                "case_number": "110/26.0TSTXX",
                "service_date": "2026-10-20",
                "service_date_source": "user_confirmed",
                "addressee": "Exmo. Sr. Procurador da República\nExample Court",
                "payment_entity": "Example Court",
                "service_entity": "Example Court",
                "service_entity_type": "court",
                "entities_differ": False,
                "service_place": "Example Court",
                "claim_interpreting": True,
                "claim_transport": False,
                "closing_city": "Example City",
                "closing_date": "2026-10-21",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        repo_root = str(Path(__file__).resolve().parents[1])
        env = {**os.environ, "PYTHONPATH": repo_root}
        prep_proc = subprocess.run(
            [sys.executable, "-m", "honorarios_app.cloud_cli", "prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_path)],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(prep_proc.returncode, 0, prep_proc.stderr)
        prepared = json.loads(prep_proc.stdout)
        self.assertEqual(prepared["status"], "prepared")
        payload_path = prepared["handoffs"][0]["payload_path"]

        rec_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "honorarios_app.cloud_cli",
                "record-cloud-op",
                "--runtime-root",
                str(self.runtime_root),
                "--payload",
                payload_path,
                "--delivery-stage",
                "generated",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        self.assertEqual(rec_proc.returncode, 0, rec_proc.stderr or rec_proc.stdout)
        recorded = json.loads(rec_proc.stdout)
        self.assertEqual(recorded["status"], "recorded")
        self.assertEqual(recorded["cloud_delivery_stage"], "generated")


if __name__ == "__main__":
    unittest.main()
