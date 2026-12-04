"""Unit, API, mountable-router, and ESM helper tests for OCR hardening and /api/bootstrap."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from honorarios_app import ai_pricing, build_identity, gmail_draft_api, ocr_normalization, windows_ocr
from honorarios_app.router import build_honorarios_api_router
from honorarios_app.runtime import create_synthetic_runtime, runtime_path_overrides
from honorarios_app.services import AppPaths
from honorarios_app.web import create_app

ROOT = Path(__file__).resolve().parents[1]


class OcrNormalizationAndPricingTests(unittest.TestCase):
    def test_portuguese_ordinal_ocr_normalization(self):
        self.assertEqual(
            ocr_normalization.normalize_ocr_portuguese_ordinals("Artigo 64.0 e N.0s 1 e 2 e 1.0 Juízo"),
            "Artigo 64.º e N.ºs 1 e 2 e 1.º Juízo",
        )
        # Preserve currency decimals and case numbers!
        self.assertEqual(
            ocr_normalization.normalize_ocr_portuguese_ordinals("Valor 36.00 euros proc 120/26.0TSTXX"),
            "Valor 36.00 euros proc 120/26.0TSTXX",
        )
        self.assertEqual(
            ocr_normalization.ocr_case_number_key("120/26.0tstxx"),
            ("120/26.0", "TSTXX"),
        )
        self.assertEqual(
            ocr_normalization.ocr_case_number_key("120/26.0cl10"),
            ("120/26.0", "DIO"),
        )

    def test_ai_pricing_snapshot_and_zero_cost_windows_ocr(self):
        self.assertEqual(ai_pricing.PRICING_SNAPSHOT_ID, "gemini_public_standard_2026_11_28")
        flash_cost = ai_pricing.estimate_usage_cost(
            provider="gemini",
            model="gemini-3.8-flash",
            usage={"total_input_tokens": 1_000_000, "total_cached_tokens": 0, "total_output_tokens": 100_000},
        )
        self.assertEqual(flash_cost["pricing_status"], "estimated")
        self.assertAlmostEqual(flash_cost["estimated_usd"], 1.125, places=6)

        local_cost = ai_pricing.estimate_usage_cost(
            provider="windows_ocr",
            model="Windows.Media.Ocr (pt-PT)",
            usage={},
        )
        self.assertEqual(local_cost["pricing_status"], "estimated")
        self.assertEqual(local_cost["estimated_usd"], 0.0)

        unknown = ai_pricing.estimate_usage_cost(provider="gemini", model="unknown-model-x", usage=None)
        self.assertEqual(unknown["pricing_status"], "unknown_model")
        self.assertIsNone(unknown["estimated_usd"])


class WindowsOcrAndBuildIdentityTests(unittest.TestCase):
    def test_windows_ocr_script_sha_verification_and_crlf_resilience(self):
        script_path = windows_ocr._worker_script_path()
        raw = script_path.read_bytes()
        expected = hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()
        self.assertEqual(expected, windows_ocr._SCRIPT_SHA256)

        with tempfile.TemporaryDirectory(prefix="honorarios-wocr-") as tmp:
            tampered = Path(tmp) / "tampered.ps1"
            tampered.write_text("# tampered\n", encoding="utf-8")
            with patch.object(windows_ocr, "_worker_script_path", return_value=tampered):
                self.assertIsNone(windows_ocr._command())
                self.assertFalse(windows_ocr.windows_ocr_available())

    def test_windows_ocr_mocked_recognition(self):
        buf = BytesIO()
        Image.new("RGB", (32, 32), "white").save(buf, format="PNG")
        png_bytes = buf.getvalue()
        with patch.object(windows_ocr, "windows_ocr_available", return_value=True), \
             patch.object(windows_ocr, "recognize_png", return_value=({"text": "Artigo 64.0 e N.0 2", "words": []},)):
            res = windows_ocr.recognize_image_bytes_with_windows_ocr(png_bytes)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["engine"], "windows_ocr")
        self.assertEqual(res["text"], "Artigo 64.º e N.º 2")

    def test_build_identity_is_deterministic_and_path_free(self):
        static_dir = ROOT / "honorarios_app/static"
        v1 = build_identity.compute_static_asset_version(static_dir)
        v2 = build_identity.compute_static_asset_version(static_dir)
        self.assertEqual(v1, v2)
        self.assertEqual(len(v1), 12)
        identity = build_identity.detect_build_identity(ROOT, static_dir)
        self.assertEqual(identity["asset_version"], v1)
        serialized = json.dumps(identity)
        self.assertNotIn(str(ROOT), serialized)


class BootstrapRouterAndAuthEndpointsTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)
        temporary = tempfile.TemporaryDirectory(prefix="honorarios-bootstrap-")
        self.addCleanup(temporary.cleanup)
        self.runtime_root = Path(temporary.name) / "runtime"
        create_synthetic_runtime(self.runtime_root)
        self.overrides = runtime_path_overrides(self.runtime_root)
        self.app = create_app(**self.overrides)
        self.client = TestClient(self.app, base_url="http://127.0.0.1:8878")
        gmail_draft_api.invalidate_gmail_auth_cache()

    def test_bootstrap_and_ai_config_and_test_endpoints(self):
        res = self.client.get("/api/bootstrap")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers.get("cache-control"), "no-store")
        body = res.json()
        self.assertEqual(body["status"], "ready")
        self.assertTrue(body["isolated_runtime"])
        self.assertTrue(body["synthetic_runtime"])
        self.assertFalse(body["send_allowed"])
        self.assertFalse(body["secret_exposed"])
        self.assertIn("build_identity", body)
        self.assertIn("capabilities", body)
        self.assertEqual(body["capabilities"]["ocr"]["model"], "gemini-3.8-flash")
        serialized = json.dumps(body)
        self.assertNotIn(str(self.runtime_root), serialized)

        # Configure Gemini via /api/ai/config using generic api_key fallback
        fake_key = "AIza" + ("9" * 35)
        saved = self.client.post(
            "/api/ai/config",
            json={
                "provider": "gemini",
                "model": "gemini-3.5-flash-lite",
                "thinking_level": "minimal",
                "local_ocr_fallback_enabled": True,
                "api_key": fake_key,
            },
        )
        self.assertEqual(saved.status_code, 200)
        saved_body = saved.json()
        self.assertEqual(saved_body["status"], "saved")
        self.assertEqual(saved_body["ai"]["model"], "gemini-3.5-flash-lite")
        self.assertEqual(saved_body["ai"]["thinking_level"], "minimal")
        self.assertNotIn(fake_key, json.dumps(saved_body))

        # Test connection endpoint with mocked httpx client
        def test_handler(request):
            return gmail_draft_api.httpx.Response(
                200,
                json={"id": "v1_test", "steps": [{"type": "model_output", "content": [{"type": "text", "text": "OK"}]}]},
            )

        orig_client = gmail_draft_api.httpx.Client
        with patch.object(
            gmail_draft_api.httpx,
            "Client",
            side_effect=lambda **kw: orig_client(transport=gmail_draft_api.httpx.MockTransport(test_handler), **kw),
        ):
            checked = self.client.post("/api/ai/test")
        self.assertEqual(checked.status_code, 200)
        checked_body = checked.json()
        self.assertEqual(checked_body["status"], "ok")
        self.assertEqual(checked_body["model"], "gemini-3.5-flash-lite")
        self.assertNotIn(fake_key, json.dumps(checked_body))

    def test_gmail_auth_status_cache_and_oauth_html_callback(self):
        # 1) Unconfigured state
        r1 = self.client.get("/api/gmail/auth-status")
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()["auth_state"], "unconfigured")
        self.assertFalse(r1.json()["send_allowed"])

        # 2) Fake Gmail mode ready
        with patch.dict(os.environ, {gmail_draft_api.FAKE_GMAIL_DRAFT_API_ENV: "1"}, clear=False):
            r_fake = self.client.get("/api/gmail/auth-status")
        self.assertEqual(r_fake.status_code, 200)
        self.assertEqual(r_fake.json()["auth_state"], "ready")
        self.assertTrue(r_fake.json()["read_only"])

        # 3) Expired / invalid-grant token reports expired + reconnect_recommended=True
        gmail_cfg_path = Path(self.overrides["gmail_config"])
        token_path = gmail_cfg_path.with_name("gmail-token.local.json")
        gmail_cfg_path.write_text(
            json.dumps({
                "client_id": "12345.apps.googleusercontent.com",
                "client_secret": "fictional-secret",
                "redirect_uri": "http://127.0.0.1:8765/api/gmail/oauth/callback",
            }),
            encoding="utf-8",
        )
        token_payload = {
            "access_token": "expired-token",
            "refresh_token": "refresh-tok",
            "scope": gmail_draft_api.GMAIL_COMPOSE_SCOPE + " " + gmail_draft_api.GMAIL_READONLY_SCOPE,
            "expires_at": "2020-01-01T00:00:00+00:00",
        }
        token_path.write_text(json.dumps(token_payload), encoding="utf-8")
        gmail_draft_api.invalidate_gmail_auth_cache()
        cfg = gmail_draft_api.gmail_config(gmail_cfg_path)
        gmail_draft_api._write_authorization_rejection(
            cfg, gmail_draft_api._credential_revision(cfg, token_payload)
        )
        r_exp = self.client.get("/api/gmail/auth-status")
        self.assertEqual(r_exp.status_code, 200)
        self.assertEqual(r_exp.json()["auth_state"], "expired")
        self.assertTrue(r_exp.json()["reconnect_recommended"])

        # 4) TTL cache hit on repeated probe vs forced ?refresh=1 bust
        gmail_draft_api._auth_rejection_path(cfg).unlink(missing_ok=True)
        gmail_draft_api.invalidate_gmail_auth_cache()
        profile_calls: list[str] = []

        def ok_profile_handler(request):
            profile_calls.append(str(request.url))
            return gmail_draft_api.httpx.Response(200, json={"emailAddress": "interpreter@example.invalid"})

        orig_client = gmail_draft_api.httpx.Client
        with patch.object(
            gmail_draft_api,
            "gmail_access_token",
            return_value=("fresh-access-tok", token_payload),
        ), patch.object(
            gmail_draft_api.httpx,
            "Client",
            side_effect=lambda **kw: orig_client(transport=gmail_draft_api.httpx.MockTransport(ok_profile_handler), **kw),
        ):
            r_live_1 = self.client.get("/api/gmail/auth-status")
            r_live_cached = self.client.get("/api/gmail/auth-status")
            r_live_refreshed = self.client.get("/api/gmail/auth-status?refresh=1")
        self.assertEqual(r_live_1.json()["auth_state"], "ready")
        self.assertFalse(r_live_1.json()["cached"])
        self.assertTrue(r_live_cached.json()["cached"])
        self.assertFalse(r_live_refreshed.json()["cached"])
        self.assertEqual(len(profile_calls), 2)

        # 5) HTML OAuth callback redirects cleanly on browser Accept header
        r_err = self.client.get(
            "/api/gmail/oauth/callback?state=invalid&error=access_denied",
            headers={"Accept": "text/html,application/xhtml+xml"},
            follow_redirects=False,
        )
        self.assertEqual(r_err.status_code, 303)
        self.assertEqual(r_err.headers.get("location"), "/gmail/connection-error")
        page = self.client.get("/gmail/connected")
        self.assertEqual(page.status_code, 200)
        self.assertIn("content-security-policy", page.headers)

    def test_mountable_router_works_under_embedded_prefix(self):
        host = FastAPI()
        paths = AppPaths(**{k: Path(v) for k, v in self.overrides.items()})
        host.include_router(
            build_honorarios_api_router(paths, project_root=ROOT, static_dir=ROOT / "honorarios_app/static"),
            prefix="/embedded",
        )
        client = TestClient(host, base_url="http://127.0.0.1:8878")
        self.assertEqual(client.get("/embedded/api/health").status_code, 200)
        boot = client.get("/embedded/api/bootstrap")
        self.assertEqual(boot.status_code, 200)
        self.assertEqual(boot.json()["app"], "LegalPDF Honorários")


class FrontendModuleHelpersNodeTests(unittest.TestCase):
    def test_busy_ui_and_gmail_auth_presentation_modules(self):
        script = f"""
import assert from "node:assert/strict";
import {{ setBusy, runWithBusy, createActiveProgressController }} from {json.dumps((ROOT / 'honorarios_app/static/busy_ui.js').as_uri())};
import {{
  deriveGmailRecoveryBanner,
  formatAiStatusPresentation,
  formatAiOcrHelperHint,
  formatAiUsageCostLine,
  buildPreparedDraftPreview,
}} from {json.dumps((ROOT / 'honorarios_app/static/gmail_auth_presentation.js').as_uri())};

// busy_ui checks
const btn = {{ textContent: "Save", disabled: false, dataset: {{}}, attrs: {{}}, setAttribute(k, v) {{ this.attrs[k] = v; }} }};
setBusy(btn, true, "Saving...");
assert.equal(btn.disabled, true);
assert.equal(btn.textContent, "Saving...");
assert.equal(btn.attrs["aria-busy"], "true");
setBusy(btn, false);
assert.equal(btn.disabled, false);
assert.equal(btn.textContent, "Save");

const res = await runWithBusy(btn, "Working...", async () => 42);
assert.equal(res, 42);
assert.equal(btn.disabled, false);

const classes = new Set(["hidden"]);
const rootEl = {{ classList: {{ toggle(name, force) {{ if (force) classes.add(name); else classes.delete(name); }} }}, attrs: {{}}, setAttribute(k, v) {{ this.attrs[k] = v; }} }};
const labelEl = {{ textContent: "" }};
const detailEl = {{ textContent: "" }};
const pillEl = {{ textContent: "", className: "" }};
const ctrl = createActiveProgressController({{ rootEl, labelEl, detailEl, pillEl }});
assert.equal(ctrl.isActive(), false);
await ctrl.run("OCR running", "photo.jpg", async () => {{
  assert.equal(ctrl.isActive(), true);
  assert.equal(classes.has("hidden"), false);
  assert.equal(labelEl.textContent, "OCR running");
  assert.equal(pillEl.textContent, "running");
}});
assert.equal(ctrl.isActive(), false);
assert.equal(classes.has("hidden"), true);

// gmail_auth_presentation checks
assert.equal(deriveGmailRecoveryBanner({{ auth_state: "unconfigured", configured: false }}).visible, false);
assert.equal(deriveGmailRecoveryBanner({{ auth_state: "ready", connected: true }}).visible, false);
const expired = deriveGmailRecoveryBanner({{ auth_state: "expired", configured: true, reconnect_recommended: true }});
assert.equal(expired.visible, true);
assert.equal(expired.showReconnect, true);

const aiPres = formatAiStatusPresentation({{ configured: true, provider: "gemini", model: "gemini-3.8-flash", thinking_level: "low", key_source: "GEMINI_API_KEY", windows_ocr_available: true }});
assert.equal(aiPres.pillTone, "ready");
assert.match(aiPres.summary, /gemini-3\.8-flash/);
const helperHint = formatAiOcrHelperHint({{ provider: "gemini", model: "gemini-3.8-flash", thinking_level: "low", decisions_enabled: true, local_ocr_fallback_enabled: true }});
assert.match(helperHint, /gemini-3\.8-flash \[low\]/);
assert.doesNotMatch(helperHint, /Gemini 4 Neon/);
const openaiHint = formatAiOcrHelperHint({{ provider: "openai", model: "gpt-4.1-mini", reasoning_effort: "low", local_ocr_fallback_enabled: false }});
assert.match(openaiHint, /OpenAI gpt-4\.1-mini/);

const costLine = formatAiUsageCostLine({{
  model: "gemini-3.8-flash",
  api_usage: {{ usage: {{ total_tokens: 1500 }} }},
  estimated_cost: {{ pricing_status: "estimated", estimated_usd: 0.0025 }},
}});
assert.match(costLine, /gemini-3\.8-flash/);
assert.match(costLine, /1,500 tokens/);
assert.match(costLine, /\$0\.0025/);

const preview = buildPreparedDraftPreview({{
  items: [{{
    gmail_create_draft_args: {{
      to: "court@example.invalid",
      subject: "Honorários · 901/26",
      attachment_files: ["C:/tmp/req.pdf"],
      body: "Exmo. Senhor...",
    }},
  }}],
}});
assert.equal(preview.visible, true);
assert.equal(preview.count, 1);
assert.equal(preview.items[0].recipient, "court@example.invalid");
assert.deepEqual(preview.items[0].attachmentNames, ["req.pdf"]);
console.log("OK");
"""
        proc = subprocess.run(
            ["node", "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=ROOT,
            timeout=20,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "OK")


class WireImageAndWindowsOcrResilienceTests(unittest.TestCase):
    def test_windows_ocr_strips_jpeg_icc_and_supports_multi_orientation_fallback(self):
        from PIL import ImageCms

        img = Image.new("RGB", (120, 60), "white")
        exif = img.getexif()
        exif[274] = 6  # Rotate 90 CW when EXIF-transposed -> (60, 120)
        srgb_profile = ImageCms.createProfile("sRGB")
        icc_bytes = ImageCms.ImageCmsProfile(srgb_profile).tobytes()
        buf = BytesIO()
        img.save(buf, format="JPEG", exif=exif, icc_profile=icc_bytes)
        jpeg_bytes = buf.getvalue()

        png_bytes = windows_ocr._to_bounded_png_bytes(jpeg_bytes)
        self.assertIsNotNone(png_bytes)
        dims = windows_ocr._png_size(png_bytes)
        self.assertEqual(dims, (60, 120))

        variants = windows_ocr._png_variants_for_fallback(jpeg_bytes)
        self.assertGreaterEqual(len(variants), 1)
        self.assertEqual(windows_ocr._png_size(variants[0]), (120, 60))

        def fake_recognize_png(png: bytes, *, language: str = "pt-PT"):
            w, h = windows_ocr._png_size(png) or (0, 0)
            if w < h:
                return ({"text": "a", "words": [{"text": "a", "box": [0, 0, 5, 5]}]},)
            return (
                {
                    "text": "Tribunal Judicial da Comarca de Example City Processo 810/26.0TSTXX",
                    "words": [{"text": "TribunalJudicialdaComarcadeExampleCityProcesso810/26.0TSTXX", "box": [0, 0, 50, 10]}],
                },
            )

        with patch.object(windows_ocr, "recognize_png", side_effect=fake_recognize_png):
            result = windows_ocr.recognize_image_bytes_with_windows_ocr(jpeg_bytes)
        self.assertEqual(result["status"], "ok")
        self.assertIn("810/26.0TSTXX", result["text"])

    def test_prepare_wire_image_bytes_normalizes_orientation_and_size(self):
        from honorarios_app import ai_recovery

        large = Image.new("RGB", (3200, 1600), "white")
        exif = large.getexif()
        exif[274] = 6
        buf = BytesIO()
        large.save(buf, format="JPEG", exif=exif)
        wire_bytes, wire_mime = ai_recovery._prepare_wire_image_bytes(buf.getvalue(), "image/jpeg")
        self.assertEqual(wire_mime, "image/jpeg")
        with Image.open(BytesIO(wire_bytes)) as normalized:
            self.assertLessEqual(max(normalized.size), ai_recovery._WIRE_IMAGE_MAX_EDGE)
            # After EXIF orient=6 transpose, height becomes the longer edge (1200x2400).
            self.assertEqual(normalized.size, (1200, 2400))

        raw_pdf = b"%PDF-1.4\n%%EOF\n"
        out_bytes, out_mime = ai_recovery._prepare_wire_image_bytes(raw_pdf, "application/pdf")
        self.assertEqual(out_bytes, raw_pdf)
        self.assertEqual(out_mime, "application/pdf")

    def test_date_role_separation_and_entity_hierarchy(self):
        from scripts.entity_rules import classify_foreground_judicial_entity
        from scripts.source_parsing import service_date_evidence

        ev_summons = service_date_evidence(
            "Emitido em 2026-09-01. Certificação Citius em 2026-09-02.\n"
            "Fica notificado na qualidade de intérprete para que compareça para o dia 2026-09-18.\n"
            "Assinado em 2026-09-03.",
            source_kind="notification_pdf",
        )
        self.assertEqual(ev_summons.value, "2026-09-18")
        self.assertFalse(ev_summons.needs_confirmation)

        ev_issue_only = service_date_evidence(
            "Emitido em 2026-09-01. Assinado em 2026-09-03.",
            source_kind="notification_pdf",
        )
        self.assertEqual(ev_issue_only.value, "")
        self.assertTrue(ev_issue_only.needs_confirmation)

        self.assertEqual(
            classify_foreground_judicial_entity(
                "MINISTÉRIO PÚBLICO\nComarca de Teste\nDIAP - 1ª Secção",
                service_entity="DIAP de Teste",
                ai_type="court",
            ),
            "ministerio_publico",
        )


if __name__ == "__main__":
    unittest.main()
