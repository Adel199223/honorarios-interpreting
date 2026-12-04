# Future LegalPDF integration readiness

Developing Honorários separately keeps its interpreting fee-request rules and private runtime data isolated while the workflow matures. The future integration should use the existing adapter boundary so the main app can present the workflow without duplicating its business rules.

## Authoritative boundary

The existing [LegalPDF adapter contract](legalpdf-adapter-contract.md) describes the versioned machine-readable `/api/integration/adapter-contract` endpoint, endpoint sequence, review freshness binding and Gmail restrictions. The reusable caller is `scripts/legalpdf_adapter_caller.py`.

Honorários owns PDF generation, profiles, recipient/service rules, duplicate protection, prepared artifacts, draft payload validation and local draft records. LegalPDF Translate remains read-only from this app. The future caller must use the APIs and current review tokens, not edit either application's private JSON files directly or import a parallel implementation.

Manual Draft Handoff is the required draft-only boundary. Optional direct OAuth draft creation is separate; it must not become a prerequisite for the adapter sequence or add Gmail send/trash/delete/search behavior.

## Preparation and acceptance checklist

| Area | Required evidence | Current preparation scope |
| --- | --- | --- |
| Reproducible source environment | Locked setup, pinned tool checks and full validation in isolation. | Added by September preparation; actual results recorded in the handoff. |
| Packaged code/resources | Real wheel installation and synthetic flow outside the checkout with explicit runtime root. | Included in full validation; default installed private-runtime setup remains deferred. |
| Contract compatibility | Check accepted version, fields/endpoint sequence, nested draft-only boundary and stale-review rejection. | Isolated smoke covers the current `2026-05-10.optional-gmail-boundary.v4` fields and guards. Explicit version/method negotiation belongs in the future production caller. |
| Data ownership | Explicit runtime paths, private overlays, separate logs/profiles and reviewed mapping/import policies. | Existing ownership guards; no private imports during preparation. |
| Concurrent local use | Identify server ownership and use separate ports. | Development helper defaults to `8878`; historical direct-launch behavior is preserved. |
| Main-app user flow | A real LegalPDF caller plus UI, process lifecycle, errors and duplicate/correction explanations. | Mounted `/honorarios` & `/honorarios-shadow` sub-app via `honorarios_mount.py`, `#send-to-honorarios` `postMessage` prefill, and prefix-aware OAuth callback derivation implemented; unified workspace guide lives in LegalPDF Translate `docs/assistant/UNIFIED_LEGALPDF_WORKSPACE.md`. |
| Real document/Gmail acceptance | User-reviewed PDFs, current recipient checks and explicitly authorized draft-only operations. | Deferred; synthetic tests do not replace this acceptance. |
| Publication/deployment | Reviewed changes, required checks and explicit publication scope. | Separate operation; preparation does not publish. |

## Next integration work

After the standalone workflow is stable in daily use, implement the main app's caller against the documented APIs. Decide process ownership, startup/shutdown, selected runtime root, port discovery, profile/reference mapping, error handling and the user's review handoff before enabling production writes.

Keep a read-only readiness probe available. The full caller sequence must continue to refuse a normal private runtime during synthetic acceptance. Profile import/apply/restore features remain explicit, backup-first operations and are not part of ordinary environment setup.

Follow [development setup](development-environment.md), [validation](validation.md) and [current handoff](next-thread-handoff.md) for preparation results. The older roadmap documents implemented features and historical next-stage ideas; it does not authorize live operations or indicate that main-app integration has happened.

## Shared vs. isolated component boundaries (pre-integration architecture)

Verified via `tests/test_integration_mount.py` under both `mount_honorarios_subapp(host, prefix="/honorarios")` (`create_app(mount_prefix=...)`) and prefixed `build_honorarios_api_router` + `build_honorarios_ui_router` alongside a simulated host FastAPI server:

| Layer | Candidate to share / unify later | Must remain isolated to Honorários |
| --- | --- | --- |
| **Web host & transport** | Shared FastAPI host process, `mount_honorarios_subapp(..., prefix="/honorarios")`, unified `/api/bootstrap` pattern, `build_identity`, OAuth redirect shell | Honorários loopback/origin CSRF middleware (`require_local_browser_origin`), `/honorarios/api/*` route namespace |
| **OCR & local vision** | Gemini Interactions client pattern (`gemini-3.8-flash` `low`), Decisions API client, pixel-buffer `Windows.Media.Ocr` (`pt-PT`) fallback | `honorarios-source-foreground-scope-v7` prompt/schema, `digital_pdf_locally_corroborated`, literal email rejection, `DIAP`/`Tribunal` forensic rules |
| **Frontend shell** | Base design tokens (`style.css`), `busy_ui.js`, `gmail_auth_presentation.js`, prefix-aware `base_path` + `withBasePath` pattern | Honorários guided review drawer, Camera picker workspace, `workspaceDraftStorageKey`, preflight/handoff checklist |
| **Data & accounting** | Read-only personal-profile / directory import contract (`/api/integration/adapter-contract`) | `data/duplicate-index.json`, `data/gmail-draft-log.json`, `data/paper-submissions.local.json`, `config/photo-defaults.local.json`, PDF generator, travel/IVA/IRS fee rules |
| **Gmail & safety gates** | Shared read-only OAuth/auth presentation diagnostics | Draft-only `users.drafts.create` / `users.drafts.get` enforcement (`send_allowed=false`), Manual Draft Handoff payload binding |
