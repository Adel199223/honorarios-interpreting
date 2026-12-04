"""Golden-text, HTML, PDF visual-layout, and accounting invariants for the approved fee template."""
from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader

from honorarios_app.personal_profiles import profile_to_generator_profile, vat_irs_phrase
from honorarios_app.runtime import SYNTHETIC_COURT_EMAIL, create_synthetic_runtime, runtime_path_overrides
from honorarios_app.services import (
    AppPaths,
    effective_intake_for_profile,
    prepare_intakes,
    rendered_request_text,
    review_intake,
)
from scripts.generate_pdf import (
    CANONICAL_CLOSING_DEFERIMENTO,
    CANONICAL_CLOSING_GREETING,
    CANONICAL_PAYMENT_PHRASE,
    CANONICAL_SIGNATURE_LABEL,
    CANONICAL_VAT_IRS_DEFAULT,
    DEFAULT_TEMPLATE,
    IntakeError,
    PACKAGED_DEFAULT_TEMPLATE,
    build_rendered_request,
    format_rendered_request_text,
    generate_pdf,
    render_html,
)

ROOT = Path(__file__).resolve().parents[1]


def _fictional_profile(**overrides: object) -> dict[str, object]:
    profile: dict[str, object] = {
        "applicant_name": "Example Interpreter",
        "address": "Example Street 1, 1000-000 Example Origin",
        "default_origin": "Example Origin",
        "iban": "EXAMPLE0000000000000000000",
        "vat_irs_phrase": CANONICAL_VAT_IRS_DEFAULT,
        "payment_phrase": CANONICAL_PAYMENT_PHRASE,
        "default_closing_city": "Fictional City",
        "default_closing_phrase": CANONICAL_CLOSING_DEFERIMENTO,
        "signature_label": CANONICAL_SIGNATURE_LABEL,
        "signature_name": "Example Interpreter",
    }
    profile.update(overrides)
    return profile


def _fictional_intake(**overrides: object) -> dict[str, object]:
    intake: dict[str, object] = {
        "case_number": "4/23.5TSTXX",
        "addressee": "Exmo. Sr. Procurador da República\nTribunal de Fictional City",
        "payment_entity": "Tribunal de Fictional City",
        "service_entity": "Tribunal de Fictional City",
        "service_entity_type": "ministerio_publico",
        "entities_differ": False,
        "service_place": "Tribunal de Fictional City",
        "service_date": "2023-01-25",
        "service_date_source": "user_confirmed",
        "claim_interpreting": True,
        "claim_transport": True,
        "transport": {
            "origin": "Example Origin",
            "destination": "Fictional City",
            "km_one_way": 26,
            "round_trip_phrase": "ida_volta",
        },
        "closing_city": "Fictional City",
        "closing_date": "2023-01-25",
    }
    intake.update(overrides)
    return intake


class CanonicalTemplateRegressionTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="honorarios-canonical-tpl-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_source_and_packaged_html_templates_are_identical_and_clean(self) -> None:
        source_html = (ROOT / "templates" / "interprete_requerimento.html").read_text(encoding="utf-8")
        packaged_html = PACKAGED_DEFAULT_TEMPLATE.read_text(encoding="utf-8")
        self.assertEqual(source_html, packaged_html)
        self.assertNotIn("___", source_html)
        self.assertNotIn("<hr", source_html.lower())
        self.assertNotIn("<img", source_html.lower())

    def test_canonical_interpreting_plus_travel_exact_golden_text_and_pdf(self) -> None:
        profile = _fictional_profile()
        intake = _fictional_intake(
            service_start_time="14:45",
            service_end_time="15:45",
            service_period_label="tarde",
        )
        rendered = build_rendered_request(intake, profile)
        actual_text = format_rendered_request_text(rendered)
        expected_text = (
            "Número de processo: 4/23.5TSTXX\n\n"
            "Exmo. Sr. Procurador da República\n"
            "Tribunal de Fictional City\n\n"
            "Nome: Example Interpreter\n"
            "Morada: Example Street 1, 1000-000 Example Origin\n\n"
            "Venho por este meio requerer o pagamento dos honorários devidos, "
            "em virtude de ter sido nomeado intérprete no âmbito do processo acima "
            "identificado, no dia 25/01/2023, bem como o pagamento das despesas de "
            "transporte entre Example Origin e Fictional City, tendo dispensado "
            "26 Km para a ida e 26 Km para a volta.\n\n"
            "Este serviço inclui a taxa IVA de 23% e não tem retenção de IRS.\n\n"
            "O Pagamento deverá ser efetuado para o seguinte IBAN: EXAMPLE0000000000000000000\n\n"
            "Melhores cumprimentos,\n\n"
            "Espera deferimento\n"
            "Fictional City 25 de janeiro de 2023\n\n"
            "O requerente\n"
            "Example Interpreter"
        )
        self.assertEqual(actual_text, expected_text)
        self.assertEqual(rendered_request_text(rendered), expected_text)

        html_path = self.root / "canonical.html"
        pdf_path = self.root / "canonical.pdf"
        render_html(DEFAULT_TEMPLATE, rendered, html_path)
        generate_pdf(rendered, pdf_path)

        html_out = html_path.read_text(encoding="utf-8")
        self.assertNotIn("{{", html_out)
        self.assertNotIn("[PROCESS_NUMBER]", html_out)
        self.assertNotIn("14:45", html_out)
        self.assertNotIn("15:45", html_out)
        self.assertNotIn("Pede deferimento", html_out)
        self.assertNotIn("O Requerente,", html_out)
        self.assertIn("Fictional City 25 de janeiro de 2023", html_out)

        reader = PdfReader(pdf_path)
        self.assertEqual(len(reader.pages), 1)
        pdf_text = reader.pages[0].extract_text()
        self.assertIn("Melhores cumprimentos,", pdf_text)
        self.assertIn("Espera deferimento", pdf_text)
        self.assertIn("O requerente", pdf_text)
        self.assertIn("Example Interpreter", pdf_text)
        self.assertIn("26 Km para a ida e 26 Km para a volta.", pdf_text)
        self.assertNotIn("14:45", pdf_text)
        self.assertNotIn("15:45", pdf_text)
        self.assertNotIn("Fictional City,", pdf_text)
        self.assertNotIn("___", pdf_text)

    def test_canonical_interpreting_only_omits_travel_clause_without_punctuation_glitches(self) -> None:
        rendered = build_rendered_request(
            _fictional_intake(claim_transport=False),
            _fictional_profile(),
        )
        self.assertIsNone(rendered.transport_paragraph)
        self.assertEqual(
            rendered.service_paragraph,
            "Venho por este meio requerer o pagamento dos honorários devidos, "
            "em virtude de ter sido nomeado intérprete no âmbito do processo acima "
            "identificado, no dia 25/01/2023.",
        )
        self.assertNotIn("..", rendered.service_paragraph)
        self.assertIn("IVA de 23% e não tem retenção de IRS.", rendered.vat_irs_phrase)

    def test_canonical_distinct_police_and_pj_venues_remain_explicit(self) -> None:
        rendered = build_rendered_request(
            _fictional_intake(
                service_entity="Polícia Judiciária",
                service_entity_type="police",
                entities_differ=True,
                service_place="Posto da GNR de Fictional City",
                claim_transport=False,
            ),
            _fictional_profile(),
        )
        self.assertEqual(
            rendered.service_paragraph,
            "Venho por este meio requerer o pagamento dos honorários devidos, "
            "em virtude de ter sido nomeado intérprete no âmbito do processo acima "
            "identificado, no dia 25/01/2023, em diligência da Polícia Judiciária "
            "realizada no Posto da GNR de Fictional City.",
        )

    def test_canonical_travel_only_preserves_attendance_and_omits_vat_irs(self) -> None:
        rendered = build_rendered_request(
            _fictional_intake(
                claim_interpreting=False,
                claim_transport=True,
                service_start_time="09:00",
                service_end_time="10:30",
            ),
            _fictional_profile(),
        )
        self.assertEqual(
            rendered.service_paragraph,
            "No dia 25/01/2023, compareci na qualidade de intérprete no Tribunal de Fictional City, "
            "no âmbito do processo acima identificado.",
        )
        self.assertEqual(
            rendered.transport_paragraph,
            "Requer o pagamento das despesas de transporte entre Example Origin e Fictional City, "
            "tendo dispensado 26 Km para a ida e 26 Km para a volta.",
        )
        self.assertEqual(rendered.vat_irs_phrase, "")
        text = format_rendered_request_text(rendered)
        self.assertNotIn("IVA", text)
        self.assertNotIn("09:00", text)
        self.assertIn(CANONICAL_CLOSING_GREETING, text)
        self.assertIn(CANONICAL_CLOSING_DEFERIMENTO, text)
        self.assertIn(CANONICAL_SIGNATURE_LABEL, text)

    def test_canonical_asymmetric_or_custom_tax_and_legacy_drifted_profile_normalization(self) -> None:
        legacy_profile = _fictional_profile(
            vat_irs_phrase="Este serviço inclui a taxa de IVA de 23% e não está sujeito a retenção de IRS.",
            payment_phrase="O pagamento deverá ser efetuado para o seguinte IBAN:",
            default_closing_phrase="Pede deferimento,",
            signature_label="O Requerente,",
        )
        intake = _fictional_intake()
        intake["transport"] = {
            "origin": "Example Origin",
            "destination": "Fictional City",
            "km_one_way": 18,
            "km_return": 20,
            "round_trip_phrase": "ida_volta",
        }
        rendered = build_rendered_request(intake, legacy_profile)
        self.assertEqual(rendered.vat_irs_phrase, CANONICAL_VAT_IRS_DEFAULT)
        self.assertEqual(rendered.payment_phrase, CANONICAL_PAYMENT_PHRASE)
        self.assertEqual(rendered.closing_phrase, CANONICAL_CLOSING_DEFERIMENTO)
        self.assertEqual(rendered.signature_label, CANONICAL_SIGNATURE_LABEL)
        self.assertIn("18 Km para a ida e 20 Km para a volta", rendered.service_paragraph)

        # Custom IRS / VAT rate stays intact without hardcoded overwrite.
        custom_tax = vat_irs_phrase({"iva_text": "13%", "irs_text": "Retenção de 25%"})
        self.assertEqual(custom_tax, "Este serviço inclui a taxa IVA de 13% e Retenção de 25%.")
        rendered_custom = build_rendered_request(_fictional_intake(), _fictional_profile(vat_irs_phrase=custom_tax))
        self.assertEqual(rendered_custom.vat_irs_phrase, custom_tax)

    def test_profile_conversion_and_uncertain_closing_city_never_invent_beja(self) -> None:
        gen_profile = profile_to_generator_profile(
            {
                "first_name": "Example",
                "last_name": "Interpreter",
                "postal_address": "Example Street 1",
                "iban": "EXAMPLE0000000000000000000",
                "travel_origin_label": "Example Origin",
            },
            {},
        )
        self.assertEqual(gen_profile["default_closing_city"], "")
        self.assertEqual(gen_profile["default_closing_phrase"], CANONICAL_CLOSING_DEFERIMENTO)
        self.assertEqual(gen_profile["signature_label"], CANONICAL_SIGNATURE_LABEL)
        self.assertEqual(gen_profile["payment_phrase"], CANONICAL_PAYMENT_PHRASE)

        with self.assertRaisesRegex(IntakeError, "closing_city"):
            build_rendered_request(_fictional_intake(closing_city=""), gen_profile)

        create_synthetic_runtime(self.root / "runtime")
        paths = AppPaths(**runtime_path_overrides(self.root / "runtime"))
        uncertain_intake = {
            "source_kind": "photo",
            "case_number": "4/23.5TSTXX",
            "service_date": "2026-10-01",
            "photo_defaults_applied": {"routing_status": "missing_city"},
            "claim_interpreting": True,
            "claim_transport": False,
            "closing_date": "2026-10-02",
        }
        effective, _, provenance = effective_intake_for_profile(uncertain_intake, paths)
        self.assertEqual(effective.get("closing_city", ""), "")
        self.assertNotIn("closing_city", provenance["applied"])
        reviewed = review_intake(uncertain_intake, paths)
        self.assertEqual(reviewed["status"], "needs_info")
        self.assertIn("closing_city", {q["field"] for q in reviewed["questions"]})

    def test_shared_courthouse_visit_only_puts_travel_in_selected_owner_pdf(self) -> None:
        create_synthetic_runtime(self.root / "shared-visit")
        paths = AppPaths(**runtime_path_overrides(self.root / "shared-visit"))
        base = json.loads((ROOT / "examples/intake.synthetic.example.json").read_text(encoding="utf-8"))
        base.update(
            addressee="Exmo. Sr. Procurador da República\nExample Court",
            payment_entity="Example Court",
            service_entity="Example Court",
            service_entity_type="court",
            entities_differ=False,
            service_place="Example Court",
            service_date="2026-05-04",
            closing_city="Example City",
            closing_date="2026-05-04",
            travel_group_id="shared-visit-1",
            recipient_email=SYNTHETIC_COURT_EMAIL,
        )
        owner = {**copy.deepcopy(base), "case_number": "501/26.0TSTXX", "claim_interpreting": True, "claim_transport": True}
        sibling = {**copy.deepcopy(base), "case_number": "502/26.0TSTXX", "claim_interpreting": True, "claim_transport": False}
        prepared = prepare_intakes([owner, sibling], paths)
        self.assertEqual(prepared["status"], "prepared")
        texts = [
            " ".join(" ".join(page.extract_text() or "" for page in PdfReader(item["pdf"]).pages).split())
            for item in prepared["items"]
        ]
        self.assertIn("despesas de transporte entre Example City e Example City, tendo dispensado 12 Km para a ida e 12 Km para a volta.", texts[0])
        self.assertNotIn("despesas de transporte", texts[1])
        self.assertNotIn("Km para a ida", texts[1])
        for text in texts:
            self.assertIn(CANONICAL_CLOSING_GREETING, text)
            self.assertIn(CANONICAL_CLOSING_DEFERIMENTO, text)
            self.assertIn(CANONICAL_SIGNATURE_LABEL, text)


if __name__ == "__main__":
    unittest.main()
