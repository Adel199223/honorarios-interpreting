"""Integration readiness tests: prefixed sub-app mount, router inclusion, isolation, and Gmail reconnect."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.responses import PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient

from honorarios_app import gmail_draft_api
from honorarios_app.router import build_honorarios_api_router
from honorarios_app.runtime import create_synthetic_runtime, runtime_path_overrides
from honorarios_app.services import AppPaths
from honorarios_app.web import build_honorarios_ui_router, create_app, mount_honorarios_subapp

ROOT = Path(__file__).resolve().parents[1]


def _seed_gmail_config_and_expired_rejection(cfg_path: Path) -> None:
    cfg = {
        "client_id": "123456-synthetic.apps.googleusercontent.com",
        "client_secret": "synthetic-client-secret",
        "redirect_uri": "http://127.0.0.1:8895/honorarios/api/gmail/oauth/callback",
        "token_path": str((cfg_path.parent / "gmail-token.local.json").resolve()),
    }
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    token_payload = {
        "access_token": "expired-synthetic-access",
        "refresh_token": "expired-synthetic-refresh",
        "token_uri": "https://oauth2.googleapis.com/token",
        "scope": "https://www.googleapis.com/auth/gmail.compose",
    }
    Path(cfg["token_path"]).write_text(json.dumps(token_payload), encoding="utf-8")
    loaded_cfg = {**cfg, "token_path": Path(cfg["token_path"])}
    gmail_draft_api._write_authorization_rejection(
        loaded_cfg, gmail_draft_api._credential_revision(loaded_cfg, token_payload)
    )


class IntegrationMountReadinessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="honorarios-mount-test-")
        self.addCleanup(self.tmp.cleanup)
        self.tmp_root = Path(self.tmp.name)
        self.honorarios_root = self.tmp_root / "honorarios-runtime"
        self.host_storage = self.tmp_root / "legalpdf-host-storage"
        self.host_static = self.tmp_root / "host-static"
        self.host_static.mkdir(parents=True)
        (self.host_static / "host.css").write_text("/* host css */", encoding="utf-8")
        self.host_storage.mkdir(parents=True)
        (self.host_storage / "host-marker.txt").write_text("host-owned", encoding="utf-8")

        create_synthetic_runtime(self.honorarios_root)
        self.overrides = runtime_path_overrides(self.honorarios_root)
        self.paths = AppPaths(**{k: Path(v) for k, v in self.overrides.items()})
        gmail_draft_api.invalidate_gmail_auth_cache()
        self.addCleanup(gmail_draft_api.invalidate_gmail_auth_cache)

    def _build_shared_host_subapp(self) -> FastAPI:
        host = FastAPI(title="Simulated LegalPDF Translate Host")
        host_storage = self.host_storage

        @host.get("/api/health")
        async def host_health():
            return {"status": "ok", "app": "LegalPDF Translate", "storage_marker": (host_storage / "host-marker.txt").read_text(encoding="utf-8")}

        @host.get("/api/bootstrap")
        async def host_bootstrap():
            return {"app": "LegalPDF Translate", "mounted_modules": ["honorarios"]}

        host.mount("/static", StaticFiles(directory=str(self.host_static)), name="host-static")
        mount_honorarios_subapp(host, prefix="/honorarios", **{k: Path(v) for k, v in self.overrides.items()})
        return host

    def test_mounted_subapp_route_static_auth_storage_and_gmail_reconnect_isolation(self):
        _seed_gmail_config_and_expired_rejection(self.paths.gmail_config)
        host = self._build_shared_host_subapp()
        client = TestClient(host, base_url="http://127.0.0.1:8895")

        # 1) Route & static asset isolation
        self.assertEqual(client.get("/api/health").json()["app"], "LegalPDF Translate")
        self.assertEqual(client.get("/api/bootstrap").json()["app"], "LegalPDF Translate")
        self.assertEqual(client.get("/static/host.css").text, "/* host css */")

        h_health = client.get("/honorarios/api/health")
        self.assertEqual(h_health.status_code, 200)
        self.assertEqual(h_health.json()["app"], "LegalPDF Honorários")
        self.assertFalse(h_health.json()["send_allowed"])

        h_boot = client.get("/honorarios/api/bootstrap")
        self.assertEqual(h_boot.status_code, 200)
        self.assertEqual(h_boot.json()["app"], "LegalPDF Honorários")
        self.assertTrue(h_boot.json()["capabilities"]["gmail"]["manual_handoff_ready"])

        # HTML page renders prefixed static URLs, API reference link, and data-base-path
        html_page = client.get("/honorarios/")
        self.assertEqual(html_page.status_code, 200)
        self.assertIn('data-base-path="/honorarios"', html_page.text)
        self.assertIn('href="/honorarios/static/style.css?v=', html_page.text)
        self.assertIn('src="/honorarios/static/app.js?v=', html_page.text)
        self.assertIn('href="/honorarios/api/reference"', html_page.text)
        self.assertEqual(client.get("/honorarios/static/style.css").status_code, 200)
        self.assertEqual(client.get("/honorarios/static/busy_ui.js").status_code, 200)

        # 2) Loopback host and cross-origin protections inside mounted sub-app
        bad_host = TestClient(host, base_url="http://evil.example:8895")
        self.assertEqual(bad_host.get("/honorarios/api/health").status_code, 400)
        cross_post = client.post(
            "/honorarios/api/prepare/preflight",
            json={"intakes": []},
            headers={"Origin": "https://evil.example"},
        )
        self.assertEqual(cross_post.status_code, 403)

        # 3) Clean error containment: malformed sub-app request does not break host
        bad_prepare = client.post("/honorarios/api/prepare", json={"intakes": "invalid"})
        self.assertEqual(bad_prepare.status_code, 400)
        self.assertEqual(client.get("/api/health").status_code, 200)

        # 4) Prefixed OAuth reconnect flow + rejection clearance only upon verified replacement
        auth_exp = client.get("/honorarios/api/gmail/auth-status")
        self.assertEqual(auth_exp.status_code, 200)
        self.assertEqual(auth_exp.json()["auth_state"], "expired")
        self.assertTrue(auth_exp.json()["manual_handoff_ready"])

        oauth_start = client.post("/honorarios/api/gmail/oauth/start", json={"purpose": "drafts"})
        self.assertEqual(oauth_start.status_code, 200)
        self.assertIn("gmail.compose", oauth_start.json()["authorization_url"])

        # Denied callback redirects cleanly under /honorarios/gmail/connection-error and keeps expired state
        err_cb = client.get(
            "/honorarios/api/gmail/oauth/callback?state=bad&error=access_denied",
            headers={"Accept": "text/html,application/xhtml+xml"},
            follow_redirects=False,
        )
        self.assertEqual(err_cb.status_code, 303)
        self.assertEqual(err_cb.headers["location"], "/honorarios/gmail/connection-error")
        err_page = client.get("/honorarios/gmail/connection-error")
        self.assertEqual(err_page.status_code, 200)
        self.assertIn('href="/honorarios/"', err_page.text)
        self.assertEqual(client.get("/honorarios/api/gmail/auth-status").json()["auth_state"], "expired")

        # Verified callback replacement clears rejection and transitions to ready
        def fake_oauth_callback(*, code="", state="", paths=None, error=""):
            cfg_obj = json.loads(paths.gmail_config.read_text(encoding="utf-8"))
            new_tok = {
                "access_token": "fresh-synthetic-access",
                "refresh_token": "fresh-synthetic-refresh",
                "scope": "https://www.googleapis.com/auth/gmail.compose",
            }
            loaded_cfg_obj = {**cfg_obj, "token_path": Path(cfg_obj["token_path"])}
            loaded_cfg_obj["token_path"].write_text(json.dumps(new_tok), encoding="utf-8")
            gmail_draft_api._auth_rejection_path(loaded_cfg_obj).unlink(missing_ok=True)
            gmail_draft_api.invalidate_gmail_auth_cache()
            return {"status": "connected", "send_allowed": False}

        orig_client = gmail_draft_api.httpx.Client
        with patch("honorarios_app.web.gmail_api_oauth_callback", side_effect=fake_oauth_callback):
            ok_cb = client.get(
                "/honorarios/api/gmail/oauth/callback?code=ok-code&state=ok-state",
                headers={"Accept": "text/html,application/xhtml+xml"},
                follow_redirects=False,
            )
        self.assertEqual(ok_cb.status_code, 303)
        self.assertEqual(ok_cb.headers["location"], "/honorarios/gmail/connected")
        ok_page = client.get("/honorarios/gmail/connected")
        self.assertEqual(ok_page.status_code, 200)
        self.assertIn('href="/honorarios/"', ok_page.text)

        with patch.object(
            gmail_draft_api,
            "gmail_access_token",
            return_value=("fresh-synthetic-access", {"refresh_token": "fresh-synthetic-refresh"}),
        ), patch.object(
            gmail_draft_api.httpx,
            "Client",
            side_effect=lambda **kw: orig_client(
                transport=gmail_draft_api.httpx.MockTransport(
                    lambda req: gmail_draft_api.httpx.Response(200, json={"emailAddress": "interpreter@example.invalid"})
                ),
                **kw,
            ),
        ):
            refreshed = client.get("/honorarios/api/gmail/auth-status?refresh=1")
        self.assertEqual(refreshed.status_code, 200)
        self.assertEqual(refreshed.json()["auth_state"], "ready")

        # 5) Prefixed artifact URL rewriting on upload
        fake_pdf = b"%PDF-1.4\n%%EOF\n"
        with patch(
            "honorarios_app.web.recover_source_upload",
            return_value={
                "status": "uploaded",
                "source_metadata": {"artifact_url": "/api/artifacts/sources/test.pdf"},
                "candidate_intake": {"case_number": "999/26.0TSTXX"},
                "ai_recovery": {"status": "skipped"},
            },
        ):
            up = client.post(
                "/honorarios/api/sources/upload",
                files={"file": ("notice.pdf", fake_pdf, "application/pdf")},
                data={"source_kind": "notification_pdf"},
            )
        self.assertEqual(up.status_code, 200)
        self.assertEqual(up.json()["source_metadata"]["artifact_url"], "/honorarios/api/artifacts/sources/test.pdf")

        # 6) Storage isolation: host storage untouched
        host_files = sorted(p.name for p in self.host_storage.iterdir())
        self.assertEqual(host_files, ["host-marker.txt"])
        self.assertEqual((self.host_storage / "host-marker.txt").read_text(encoding="utf-8"), "host-owned")

    def test_include_router_with_prefix_works_on_shared_host(self):
        host = FastAPI()

        @host.get("/api/health")
        async def host_health():
            return {"app": "LegalPDF Translate"}

        host.include_router(
            build_honorarios_ui_router(mount_prefix="/h2"),
            prefix="/h2",
        )
        host.include_router(
            build_honorarios_api_router(
                self.paths,
                project_root=ROOT,
                static_dir=ROOT / "honorarios_app/static",
                mount_prefix="/h2",
            ),
            prefix="/h2",
        )
        client = TestClient(host, base_url="http://127.0.0.1:8896")
        self.assertEqual(client.get("/api/health").json()["app"], "LegalPDF Translate")
        self.assertEqual(client.get("/h2/api/health").json()["app"], "LegalPDF Honorários")
        self.assertIn('data-base-path="/h2"', client.get("/h2/").text)
        contract = client.get("/h2/api/integration/adapter-contract")
        self.assertEqual(contract.status_code, 200)
        self.assertFalse(contract.json()["send_allowed"])

    def test_mounted_oauth_start_derives_host_callback_and_callback_uses_it(self):
        cfg = {
            "client_id": "123456-synthetic.apps.googleusercontent.com",
            "client_secret": "synthetic-client-secret",
            "redirect_uri": "http://127.0.0.1:8878/api/gmail/oauth/callback",
            "token_path": str((self.paths.gmail_config.parent / "gmail-token.local.json").resolve()),
        }
        self.paths.gmail_config.write_text(json.dumps(cfg), encoding="utf-8")

        host = FastAPI()
        mount_honorarios_subapp(host, prefix="/honorarios", **{k: Path(v) for k, v in self.overrides.items()})
        client = TestClient(host, base_url="http://127.0.0.1:8877")

        res = client.post("/honorarios/api/gmail/oauth/start", json={"purpose": "drafts"})
        self.assertEqual(res.status_code, 200)
        payload = res.json()
        self.assertEqual(payload["redirect_uri_source"], "mounted_host_request")
        self.assertIn(
            "redirect_uri=http%3A%2F%2F127.0.0.1%3A8877%2Fhonorarios%2Fapi%2Fgmail%2Foauth%2Fcallback",
            payload["authorization_url"],
        )
        token_after_start = json.loads(Path(cfg["token_path"]).read_text(encoding="utf-8"))
        self.assertEqual(
            token_after_start["oauth_redirect_uri"],
            "http://127.0.0.1:8877/honorarios/api/gmail/oauth/callback",
        )

        captured_form: dict[str, str] = {}

        def fake_exchange(form):
            captured_form.update(form)
            return {
                "access_token": "fresh-access",
                "refresh_token": "fresh-refresh",
                "scope": "https://www.googleapis.com/auth/gmail.compose",
            }

        with patch.object(gmail_draft_api, "exchange_google_token", side_effect=fake_exchange):
            cb_res = client.get(
                f"/honorarios/api/gmail/oauth/callback?code=ok-code&state={payload['state']}",
                follow_redirects=False,
            )
        self.assertEqual(cb_res.status_code, 200)
        self.assertEqual(
            captured_form.get("redirect_uri"),
            "http://127.0.0.1:8877/honorarios/api/gmail/oauth/callback",
        )
        token_after_cb = json.loads(Path(cfg["token_path"]).read_text(encoding="utf-8"))
        self.assertNotIn("oauth_redirect_uri", token_after_cb)

    def test_validate_gmail_redirect_uri_and_helper_hint_copy(self):
        from urllib.parse import parse_qs, urlsplit
        from scripts.generate_pdf import IntakeError

        self.assertEqual(
            gmail_draft_api._validate_gmail_redirect_uri("http://127.0.0.1:8877/honorarios/api/gmail/oauth/callback"),
            "http://127.0.0.1:8877/honorarios/api/gmail/oauth/callback",
        )
        for bad in (
            "https://127.0.0.1:8877/honorarios/api/gmail/oauth/callback",
            "http://evil.example:8877/honorarios/api/gmail/oauth/callback",
            "http://127.0.0.1:8877/honorarios/../api/gmail/oauth/callback",
            "http://127.0.0.1:8877/honorarios//api/gmail/oauth/callback",
            "http://127.0.0.1:8877/honorarios/api/gmail/oauth/callback?x=1",
        ):
            with self.assertRaises(IntakeError):
                gmail_draft_api._validate_gmail_redirect_uri(bad)

        host = self._build_shared_host_subapp()
        client = TestClient(host, base_url="http://127.0.0.1:8877")
        html_text = client.get("/honorarios/").text
        self.assertIn('id="ai-ocr-helper-hint"', html_text)
        self.assertNotIn("AI OCR (Gemini 4 Neon", html_text)
        self.assertIn("Gemini 3.8 Flash", html_text)

    def test_cross_module_translation_reference_keeps_service_date_empty_and_surfaces_related_records(self):
        import subprocess
        from honorarios_app import services
        from honorarios_app.runtime import SYNTHETIC_COURT_EMAIL

        # 1) Pure JS helper keeps service_date strictly blank for translation_reference_only handoffs.
        js_path = (ROOT / "honorarios_app" / "static" / "gmail_auth_presentation.js").resolve().as_uri()
        probe = subprocess.run(
            [
                "node",
                "--input-type=module",
                "-e",
                f"""
                import {{ normalizeLegalPdfPrefillPayload }} from {json.dumps(js_path)};
                const ref = normalizeLegalPdfPrefillPayload({{
                  case_number: "601/26.0TSTXX",
                  payment_entity: "Tribunal de Teste",
                  date_role: "translation_reference_only",
                  service_date: "2026-12-01",
                  translation_date: "2026-12-01",
                  document_language: "AR",
                }});
                const svc = normalizeLegalPdfPrefillPayload({{
                  case_number: "601/26.0TSTXX",
                  payment_entity: "Tribunal de Teste",
                  date_role: "service_date",
                  service_date: "2026-11-28",
                }});
                console.log(JSON.stringify({{ ref, svc }}));
                """,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        parsed = json.loads(probe.stdout)
        self.assertEqual(parsed["ref"]["serviceDate"], "")
        self.assertTrue(parsed["ref"]["isTranslationReference"])
        self.assertEqual(parsed["ref"]["translationReferenceMetadata"]["translation_date"], "2026-12-01")
        self.assertEqual(parsed["svc"]["serviceDate"], "2026-11-28")

        # 2) Read-only related_case_records matches local Honorários history without changing review status.
        existing = json.loads(self.paths.duplicate_index.read_text(encoding="utf-8"))
        existing.append({
            "case_number": "602/26.0TSTXX",
            "service_date": "2026-10-05",
            "status": "sent",
            "payment_entity": "Tribunal Judicial de Teste",
        })
        self.paths.duplicate_index.write_text(json.dumps(existing), encoding="utf-8")
        review = services.review_intake(
            {
                "case_number": "602/26.0TSTXX",
                "service_date": "2026-11-15",
                "payment_entity": "Tribunal Judicial de Teste",
                "service_place": "Tribunal Judicial de Teste",
                "service_place_phrase": "no Tribunal Judicial de Teste",
                "claim_transport": False,
                "addressee": "Exmo. Sr. Juiz de Direito\nTribunal Judicial de Teste",
                "recipient_email": SYNTHETIC_COURT_EMAIL,
                "closing_city": "Example City",
                "closing_date": "2026-12-04",
            },
            self.paths,
        )
        self.assertEqual(review["status"], "ready")
        self.assertEqual(len(review["related_case_records"]), 1)
        self.assertEqual(review["related_case_records"][0]["service_date"], "2026-10-05")


if __name__ == "__main__":
    unittest.main()
