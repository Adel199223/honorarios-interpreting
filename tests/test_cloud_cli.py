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

    def test_venue_change_via_patch_and_answers_refreshes_service_place_phrase(self) -> None:
        intake_path = self._write_intake(
            "venue_patch_case",
            {
                "case_number": "111/26.0TSTXX",
                "service_date": "2026-10-20",
                "service_date_source": "user_confirmed",
                "addressee": "Exmo. Sr. Procurador da República\nExample Court",
                "payment_entity": "Example Court",
                "service_entity": "Old Police Station",
                "service_entity_type": "police",
                "entities_differ": True,
                "service_place": "Old Police Station",
                "service_place_phrase": "em diligência realizada no Old Police Station",
                "claim_interpreting": True,
                "claim_transport": False,
                "closing_city": "Example City",
                "closing_date": "2026-10-21",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        patch_path = self.root / "venue_patch.json"
        patch_path.write_text(
            json.dumps({"service_place": "Esquadra da PSP de Beja"}, ensure_ascii=False),
            encoding="utf-8",
        )
        code_rev, reviewed = _run_cli(
            [
                "review",
                "--runtime-root",
                str(self.runtime_root),
                "--intake",
                str(intake_path),
                "--patch-json",
                str(patch_path),
            ]
        )
        self.assertEqual(code_rev, 0, reviewed)
        self.assertEqual(reviewed["service_place"], "Esquadra da PSP de Beja")
        code_prep, prepared = _run_cli(
            ["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_path)]
        )
        self.assertEqual(code_prep, 0, prepared)
        text = _pdf_text(Path(prepared["items"][0]["pdf_path"]))
        self.assertIn("na Esquadra da PSP de Beja", text)
        self.assertNotIn("Old Police Station", text)

        # Also check numbered answers flow updating service_place (PJ notice with stale phrase)
        intake_answers = self._write_intake(
            "venue_answers_case",
            {
                "case_number": "112/26.0TSTXX",
                "service_date": "2026-10-20",
                "service_date_source": "user_confirmed",
                "source_text": "Polícia Judiciária - Diretoria do Sul\nProcesso 112/26.0TSTXX",
                "addressee": "Exmo. Sr. Procurador da República\nExample Court",
                "payment_entity": "Example Court",
                "service_entity": "Polícia Judiciária",
                "service_entity_type": "police",
                "entities_differ": True,
                "service_place": "",
                "service_place_phrase": "em diligência realizada no Old Venue",
                "claim_interpreting": True,
                "claim_transport": False,
                "closing_city": "Example City",
                "closing_date": "2026-10-21",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        code_ans, ans_rev = _run_cli(
            [
                "review",
                "--runtime-root",
                str(self.runtime_root),
                "--intake",
                str(intake_answers),
                "--answers",
                "1. Posto da GNR de Serpa",
            ]
        )
        self.assertEqual(code_ans, 0, ans_rev)
        code_prep2, prepared2 = _run_cli(
            ["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_answers)]
        )
        self.assertEqual(code_prep2, 0, prepared2)
        self.assertEqual(prepared2["status"], "prepared", prepared2)
        text2 = _pdf_text(Path(prepared2["items"][0]["pdf_path"]))
        self.assertIn("no Posto da GNR de Serpa", text2)
        self.assertNotIn("Old Venue", text2)

    def test_portuguese_addressee_normalization_matches_directory_and_enriches_locality(self) -> None:
        # 1) Without matching directory record, "Ministério Público office" + "Cuba" composes "Ministério Público de Cuba"
        intake_no_dir = self._write_intake(
            "mp_no_dir",
            {
                "case_number": "113/26.0TSTXX",
                "service_date": "2026-01-01",
                "service_date_source": "user_confirmed",
                "payment_entity": "",
                "service_entity": "",
                "service_place": "Cuba",
                "claim_interpreting": True,
                "claim_transport": True,
                "transport": {
                    "origin": "Example City",
                    "destination": "Cuba",
                    "km_one_way": 26,
                    "round_trip_phrase": "ida_volta",
                },
                "closing_city": "Example City",
                "closing_date": "2026-01-02",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        code_rev, rev = _run_cli(
            [
                "review",
                "--runtime-root",
                str(self.runtime_root),
                "--intake",
                str(intake_no_dir),
                "--answers",
                "1. Ministério Público office",
            ]
        )
        self.assertEqual(code_rev, 0, rev)
        self.assertEqual(rev["payment_entity"], "Ministério Público de Cuba")
        code_prep, prep = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_no_dir)])
        self.assertEqual(code_prep, 0, prep)
        text = _pdf_text(Path(prep["items"][0]["pdf_path"]))
        self.assertIn("Ministério Público de Cuba", text)
        self.assertNotIn("office", text.lower())

        # 2) With directory record present, resolves official name & court email automatically
        court_file = self.runtime_root / "data" / "court-emails.json"
        courts = json.loads(court_file.read_text(encoding="utf-8"))
        courts.append(
            {
                "key": "cuba-mp",
                "name": "Ministério Público - Procuradoria de Cuba",
                "city": "Cuba",
                "email": "cuba.mp@tribunais.example.test",
                "payment_entity_aliases": ["Ministério Público de Cuba"],
            }
        )
        court_file.write_text(json.dumps(courts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        intake_with_dir = self._write_intake(
            "mp_with_dir",
            {
                "case_number": "114/26.0TSTXX",
                "service_date": "2026-01-01",
                "service_date_source": "user_confirmed",
                "payment_entity": "Ministério Público office",
                "service_place": "Cuba",
                "claim_interpreting": True,
                "claim_transport": False,
                "closing_city": "Example City",
                "closing_date": "2026-01-02",
            },
        )
        code_rev2, rev2 = _run_cli(
            ["review", "--runtime-root", str(self.runtime_root), "--intake", str(intake_with_dir)]
        )
        self.assertEqual(code_rev2, 0, rev2)
        self.assertEqual(rev2["payment_entity"], "Ministério Público - Procuradoria de Cuba")
        self.assertEqual(rev2["recipient_email"], "cuba.mp@tribunais.example.test")

    def test_english_addressee_leakage_blocked_while_synthetic_example_allowed(self) -> None:
        bad_intake = self._write_intake(
            "english_leak",
            {
                "case_number": "115/26.0TSTXX",
                "service_date": "2026-10-20",
                "service_date_source": "user_confirmed",
                "addressee": "Exmo. Sr. Juiz de Direito\nDistrict Court Office",
                "payment_entity": "District Court Office",
                "service_entity": "District Court Office",
                "service_entity_type": "court",
                "entities_differ": False,
                "service_place": "District Court Office",
                "claim_interpreting": True,
                "claim_transport": False,
                "closing_city": "Example City",
                "closing_date": "2026-10-21",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        code, blocked = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(bad_intake)])
        self.assertEqual(code, 0)
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("untranslated English text", blocked["message"])

    def test_mark_delivery_status_preserves_prepared_drafted_and_user_confirmed_sent(self) -> None:
        intake_path = self._write_intake(
            "manual_status_case",
            {
                "case_number": "116/26.0TSTXX",
                "service_date": "2026-10-24",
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
                "closing_date": "2026-10-25",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        code_p, prep = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_path)])
        self.assertEqual(code_p, 0, prep)
        code_r, rec = _run_cli(
            [
                "record-cloud-op",
                "--runtime-root",
                str(self.runtime_root),
                "--payload",
                prep["handoffs"][0]["payload_path"],
                "--delivery-stage",
                "generated",
            ]
        )
        self.assertEqual(code_r, 0, rec)
        self.assertEqual(rec["cloud_delivery_stage"], "generated")

        # 1) Transition prepared/generated -> drafted (stays unsent / active)
        code_d, drafted = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--case-number",
                "116/26.0TSTXX",
                "--stage",
                "drafted",
            ]
        )
        self.assertEqual(code_d, 0, drafted)
        self.assertEqual(drafted["cloud_delivery_stage"], "drafted")
        self.assertEqual(drafted["ledger_status"], "active")
        self.assertFalse(drafted["user_confirmed_sent"])

        # 2) Refuses manual_sent without explicit --user-confirmed-sent
        code_refused, refused = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--case-number",
                "116/26.0TSTXX",
                "--stage",
                "manual_sent",
            ]
        )
        self.assertEqual(code_refused, 2)
        self.assertIn("--user-confirmed-sent", refused["error"])

        # 3) Explicit user confirmation marks manual_sent + sent_date
        code_s, sent = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--case-number",
                "116/26.0TSTXX",
                "--stage",
                "manual_sent",
                "--user-confirmed-sent",
                "--sent-date",
                "2026-10-26",
            ]
        )
        self.assertEqual(code_s, 0, sent)
        self.assertEqual(sent["cloud_delivery_stage"], "manual_sent")
        self.assertEqual(sent["ledger_status"], "sent")
        self.assertEqual(sent["sent_date"], "2026-10-26")
        self.assertTrue(sent["user_confirmed_sent"])

        # 4) Cannot downgrade sent back to drafted
        code_down, down = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--case-number",
                "116/26.0TSTXX",
                "--stage",
                "drafted",
            ]
        )
        self.assertEqual(code_down, 2)
        self.assertIn("cannot be downgraded", down["error"])

    def test_mark_delivery_status_verified_sent_validation_upgrade_and_merge(self) -> None:
        from honorarios_app.backup import merge_history

        intake_path = self._write_intake(
            "verified_sent_case",
            {
                "case_number": "117/26.0TSTXX",
                "service_date": "2026-10-24",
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
                "closing_date": "2026-10-25",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
            },
        )
        code_p, prep = _run_cli(["prepare", "--runtime-root", str(self.runtime_root), "--intake", str(intake_path)])
        self.assertEqual(code_p, 0, prep)
        pdf_sha = prep["items"][0]["pdf_sha256"]
        code_r, rec = _run_cli(
            [
                "record-cloud-op",
                "--runtime-root",
                str(self.runtime_root),
                "--payload",
                prep["handoffs"][0]["payload_path"],
                "--delivery-stage",
                "drafted",
                "--draft-id",
                "r-synth-117",
                "--message-id",
                "m-synth-117",
            ]
        )
        self.assertEqual(code_r, 0, rec)

        # Reject missing exact attachment hash or wrong method
        code_bad, bad = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--draft-id",
                "r-synth-117",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-msg-1",
                "--sent-thread-id",
                "sent-thr-1",
                "--sent-at",
                "2026-10-26T10:15:00+00:00",
                "--verification-method",
                "guessed_missing_draft",
                "--sent-attachment-sha256",
                pdf_sha,
            ]
        )
        self.assertEqual(code_bad, 2)
        self.assertIn("gmail_sent_exact_attachments", bad["error"])

        # First mark manual_sent, then upgrade cleanly to verified_sent with exact proof
        code_m, man = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--draft-id",
                "r-synth-117",
                "--stage",
                "manual_sent",
                "--user-confirmed-sent",
                "--sent-date",
                "2026-10-26",
            ]
        )
        self.assertEqual(code_m, 0, man)
        self.assertEqual(man["cloud_delivery_stage"], "manual_sent")

        code_v, ver = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--draft-id",
                "r-synth-117",
                "--stage",
                "verified_sent",
                "--sent-message-id",
                "sent-msg-1",
                "--sent-thread-id",
                "sent-thr-1",
                "--sent-at",
                "2026-10-26T10:15:00+00:00",
                "--sent-date",
                "2026-10-26",
                "--verification-method",
                "gmail_sent_exact_attachments",
                "--sent-attachment-sha256",
                pdf_sha,
            ]
        )
        self.assertEqual(code_v, 0, ver)
        self.assertEqual(ver["cloud_delivery_stage"], "verified_sent")
        self.assertEqual(ver["ledger_status"], "sent")
        self.assertEqual(ver["verification_method"], "gmail_sent_exact_attachments")
        self.assertEqual(ver["sent_attachment_sha256"], [pdf_sha])
        self.assertFalse(ver["user_confirmed_sent"])

        # Confirm merge_history accepts manual_sent -> verified_sent cleanly
        merged_log = merge_history(man["draft_log_entries"], ver["draft_log_entries"], duplicate=False)
        self.assertEqual(len(merged_log), 1)
        self.assertEqual(merged_log[0]["verification_method"], "gmail_sent_exact_attachments")
        merged_dup = merge_history(man["duplicate_index_entries"], ver["duplicate_index_entries"], duplicate=True)
        self.assertEqual(len(merged_dup), 1)
        self.assertEqual(merged_dup[0]["verification_method"], "gmail_sent_exact_attachments")

        # verified_sent cannot be downgraded back to manual_sent
        code_v_down, v_down = _run_cli(
            [
                "mark-delivery-status",
                "--runtime-root",
                str(self.runtime_root),
                "--draft-id",
                "r-synth-117",
                "--stage",
                "manual_sent",
                "--user-confirmed-sent",
                "--sent-date",
                "2026-10-27",
            ]
        )
        self.assertEqual(code_v_down, 2)
        self.assertIn("independently verified", v_down["error"])

    def test_guard_command_hook_decisions_cross_platform(self) -> None:
        import importlib.util

        hook_path = Path(__file__).resolve().parents[1] / ".agents" / "hooks" / "guard_command.py"
        spec = importlib.util.spec_from_file_location("honorarios_guard_command", hook_path)
        assert spec is not None and spec.loader is not None
        hook_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(hook_mod)

        for denied in (
            "gmail mutate send --to a@example.test",
            "AGY_UNATTENDED=1 /opt/antigravity/bin/gmail --json mutate send-draft r-1",
            "$env:AGY_UNATTENDED='1'; gmail.exe mutate send-with-attachment --to a@example.test",
            "env VAR=1 gmail --legacy-mode=allowed reply m-1",
            "env -u AGY_UNATTENDED gmail mutate send --to a@example.test",
            "timeout 10 gmail mutate send --to a@example.test",
            'bash -c "gmail mutate send --to a@example.test"',
            'gmail mutate send --to a@example.test --subject "--help"',
            "gmail mutate send --to a@example.test --subject -h",
            "gmail mutate forward m-1 a@example.test",
            "gmail mutate react --message m-1 --emoji hi",
            "gmail mutate trash m-1",
            "gmail mutate delete-draft r-1",
            "gmail mutate delete-label l-1",
            "gmail mutate delete-reaction --message m-1",
            "echo ok && gmail mutate send --to a@example.test",
        ):
            with self.subTest(denied=denied):
                self.assertEqual(hook_mod.inspect_command(denied)["decision"], "deny")

        for asked in (
            "gmail mutate archive m-1",
            "gmail mutate update-draft r-1 --body hi",
            "gmail mutate batch-modify m-1 --add-labels X",
            "gmail mutate thread-modify t-1 --add STARRED",
            "gmail mutate filter-apply f-1",
        ):
            with self.subTest(asked=asked):
                self.assertEqual(hook_mod.inspect_command(asked)["decision"], "ask")

        for allowed in (
            "gmail mutate send --help",
            "gmail readonly search 'from:court' --json",
            "gmail readonly download-attachment m-1 a-1 out.pdf",
            "gmail mutate create-draft --to a@example.test --subject S --body-file b.txt",
            "gmail auth status",
            "python3 tooling/legalpdf_cloud_ops.py gmail-verify-sent --runtime-dir /tmp/rt",
        ):
            with self.subTest(allowed=allowed):
                self.assertEqual(hook_mod.inspect_command(allowed)["decision"], "allow")

    def test_prepare_intake_accepts_space_repeated_and_mixed_preserving_order(self) -> None:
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
            "order_1",
            {
                **common,
                "case_number": "201/26.0TSTXX",
                "claim_transport": True,
                "transport": {"origin": "Example City", "destination": "Example City", "km_one_way": 12, "round_trip_phrase": "ida_volta"},
            },
        )
        i2 = self._write_intake(
            "order_2",
            {
                **common,
                "case_number": "202/26.0TSTXX",
                "claim_transport": False,
                "transport": {"origin": "Example City", "destination": "Example City", "km_one_way": 12, "round_trip_phrase": "ida_volta"},
            },
        )
        i3 = self._write_intake(
            "order_3",
            {
                **common,
                "case_number": "203/26.0TSTXX",
                "claim_transport": False,
                "transport": {"origin": "Example City", "destination": "Example City", "km_one_way": 12, "round_trip_phrase": "ida_volta"},
            },
        )

        # 1. Repeated --intake flags on shared_visit preserve both requests & single transport claim.
        code_rep, prep_rep = _run_cli(
            [
                "prepare",
                "--runtime-root",
                str(self.runtime_root),
                "--intake",
                str(i1),
                "--intake",
                str(i2),
                "--email-grouping",
                "shared_visit",
            ]
        )
        self.assertEqual(code_rep, 0, prep_rep)
        self.assertEqual(prep_rep["status"], "prepared", prep_rep)
        self.assertEqual([item["case_number"] for item in prep_rep["items"]], ["201/26.0TSTXX", "202/26.0TSTXX"])
        self.assertEqual([item["claim_transport"] for item in prep_rep["items"]], [True, False])
        self.assertEqual(len(prep_rep["handoffs"]), 1)
        self.assertEqual(len(prep_rep["handoffs"][0]["attachment_files"]), 2)
        for item in prep_rep["items"]:
            self.assertTrue(Path(item["pdf_path"]).is_file())
            self.assertIn(item["case_number"], _pdf_text(Path(item["pdf_path"])))

        # 2. Mixed space-separated + repeated --intake in reverse order preserves exact CLI order.
        # Use fresh runtime so existing items aren't flagged as duplicates.
        rt2 = self.root / "runtime_mixed"
        create_synthetic_runtime(rt2)
        code_mix, prep_mix = _run_cli(
            [
                "prepare",
                "--runtime-root",
                str(rt2),
                "--intake",
                str(i3),
                str(i1),
                "--intake",
                str(i2),
                "--email-grouping",
                "individual",
            ]
        )
        self.assertEqual(code_mix, 0, prep_mix)
        self.assertEqual(prep_mix["status"], "prepared", prep_mix)
        self.assertEqual(
            [item["case_number"] for item in prep_mix["items"]],
            ["203/26.0TSTXX", "201/26.0TSTXX", "202/26.0TSTXX"],
        )
        self.assertEqual(len(prep_mix["handoffs"]), 3)

        # 3. Missing second intake fails cleanly.
        missing = self.runtime_root / "output" / "intakes" / "does_not_exist.json"
        code_miss, err_miss = _run_cli(
            [
                "prepare",
                "--runtime-root",
                str(rt2),
                "--intake",
                str(i1),
                "--intake",
                str(missing),
            ]
        )
        self.assertNotEqual(code_miss, 0)
        self.assertIn("error", err_miss)

        # 4. Duplicate identical intake path fails cleanly without double-claiming.
        code_dup, err_dup = _run_cli(
            [
                "prepare",
                "--runtime-root",
                str(rt2),
                "--intake",
                str(i1),
                "--intake",
                str(i1),
            ]
        )
        self.assertNotEqual(code_dup, 0)
        self.assertIn("Duplicate --intake path", err_dup.get("error", ""))

        # 5. Shared_visit with missing expected intake (single non-claiming? No, two claims -> blocked; single transport claim=False).
        # Verify missing expected intake file or omitted required flag cleanly errors via argparse / CLI.
        bad_json = self.runtime_root / "output" / "intakes" / "corrupt.json"
        bad_json.write_text("{not valid json", encoding="utf-8")
        code_bad, err_bad = _run_cli(
            [
                "prepare",
                "--runtime-root",
                str(rt2),
                "--intake",
                str(i1),
                "--intake",
                str(bad_json),
            ]
        )
        self.assertNotEqual(code_bad, 0)
        self.assertIn("error", err_bad)


if __name__ == "__main__":
    unittest.main()
