"""Mountable FastAPI APIRouter for LegalPDF Honorários API routes."""

from __future__ import annotations

import copy
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from scripts.build_public_candidate import build_public_candidate
from scripts.generate_pdf import ROOT as PROJECT_ROOT, IntakeError
from scripts.public_release_gate import analyze_public_readiness
from scripts.public_repo_gate import analyze_tracked

from .bootstrap_service import build_bootstrap_payload, runtime_health_attestation
from .build_identity import detect_build_identity
from .camera_folder import CameraFolderError, camera_folder_status, list_camera_files, read_camera_file, read_camera_thumbnail
from .services import (
    AppPaths,
    MAX_SOURCE_UPLOAD_BYTES,
    ai_config_save,
    ai_connection_test,
    ai_status_payload,
    apply_legalpdf_adapter_import_plan,
    apply_legalpdf_personal_profile_import,
    apply_legalpdf_restore,
    apply_numbered_answers,
    archive_draft,
    backup_status_payload,
    build_legalpdf_adapter_import_plan,
    build_legalpdf_integration_checklist,
    build_profile_intake,
    create_and_record_gmail_api_draft,
    delete_personal_profile,
    diagnostics_status_payload,
    draft_lifecycle_for_email_group,
    draft_lifecycle_for_intake,
    export_legalpdf_import_report,
    export_local_backup,
    gmail_api_auth_status,
    gmail_api_config_save,
    gmail_api_draft_verify,
    gmail_api_oauth_callback,
    gmail_api_oauth_start,
    gmail_api_status,
    gmail_sent_sync,
    gmail_sent_sync_status,
    google_photos_create_picker_session,
    google_photos_import_selected,
    google_photos_list_session_media,
    google_photos_oauth_callback,
    google_photos_oauth_start,
    google_photos_status_payload,
    legalpdf_adapter_contract,
    legalpdf_apply_history,
    legalpdf_apply_report_detail,
    legalpdf_apply_restore_plan,
    load_app_reference,
    manual_handoff_packet,
    new_personal_profile,
    personal_profiles_summary,
    preflight_intakes,
    prepare_intakes,
    preview_court_email_upsert,
    preview_known_destination_upsert,
    preview_legalpdf_import,
    preview_legalpdf_personal_profile_import,
    preview_local_backup_import,
    preview_profile_rollback,
    preview_service_profile_upsert,
    reconcile_gmail_draft_not_found,
    record_draft,
    recover_source_upload,
    require_current_preflight_review,
    resolve_artifact_path,
    restore_local_backup,
    review_intake_with_profile_evidence,
    rollback_service_profile,
    save_personal_profile,
    set_main_personal_profile,
    store_supporting_attachment_upload,
    upsert_court_email,
    upsert_known_destination,
    upsert_service_profile,
)
from .workspace_draft import validate_workspace_resume

PACKAGE_DIR = Path(__file__).resolve().parent


def _resolve_web_dep(name: str, default: Any) -> Any:
    """Resolve callable dynamically so tests patching honorarios_app.web.<fn> work transparently."""
    web_mod = sys.modules.get("honorarios_app.web")
    if web_mod is not None:
        candidate = getattr(web_mod, name, None)
        if candidate is not None:
            return candidate
    return default


def redacted_public_gate(report: dict[str, Any]) -> dict[str, Any]:
    safe = copy.deepcopy(report)
    if "root" in safe:
        safe["root"] = "project-root"
    for finding in safe.get("content_findings", []):
        if isinstance(finding, dict) and "match_preview" in finding:
            finding["match_preview"] = "[redacted]"
    return safe


def _prefers_html_navigation(request: Request) -> bool:
    accepted: dict[str, float] = {}
    for part in request.headers.get("accept", "").split(","):
        media, *parameters = part.strip().lower().split(";")
        quality = 1.0
        for parameter in parameters:
            if parameter.strip().startswith("q="):
                try:
                    quality = float(parameter.strip()[2:])
                except ValueError:
                    quality = 0
        accepted[media] = quality
    return accepted.get("text/html", 0) > 0 and accepted.get("text/html", 0) >= accepted.get("application/json", 0)


def _normalize_mount_prefix(value: Any) -> str:
    cleaned = str(value or "").strip().strip("/")
    return f"/{cleaned}" if cleaned else ""


def _effective_prefix(request: Request | None, configured_prefix: str = "") -> str:
    if configured_prefix:
        return configured_prefix
    if request is not None:
        return _normalize_mount_prefix(request.scope.get("root_path", ""))
    return ""


def _prefix_url(prefix: str, path: str) -> str:
    clean_path = "/" + str(path or "").lstrip("/")
    return f"{prefix}{clean_path}" if prefix else clean_path


def _prefix_artifact_urls(value: Any, prefix: str) -> Any:
    if not prefix:
        return value
    if isinstance(value, str):
        if value.startswith("/api/artifacts/"):
            return f"{prefix}{value}"
        return value
    if isinstance(value, list):
        return [_prefix_artifact_urls(item, prefix) for item in value]
    if isinstance(value, dict):
        return {k: _prefix_artifact_urls(v, prefix) for k, v in value.items()}
    return value


def build_honorarios_api_router(
    paths: AppPaths,
    *,
    project_root: Path = PROJECT_ROOT,
    static_dir: Path | None = None,
    mount_prefix: str = "",
) -> APIRouter:
    """Build a mountable FastAPI router for all Honorários /api endpoints."""
    resolved_static_dir = static_dir or (PACKAGE_DIR / "static")
    configured_prefix = _normalize_mount_prefix(mount_prefix)
    router = APIRouter()

    @router.get("/api/health")
    async def api_health() -> dict[str, Any]:
        runtime = runtime_health_attestation(paths)
        return {
            "status": "ready",
            "app": "LegalPDF Honorários",
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "runtime": runtime,
            "isolated_runtime": bool(runtime["isolated"]),
            "synthetic_runtime": bool(runtime["synthetic"]),
            "build_identity": detect_build_identity(project_root, resolved_static_dir),
            "send_allowed": False,
            "write_allowed": False,
            "managed_data_changed": False,
        }

    @router.get("/api/bootstrap")
    async def api_bootstrap() -> JSONResponse:
        try:
            payload = await run_in_threadpool(
                build_bootstrap_payload,
                paths,
                project_root=project_root,
                static_dir=resolved_static_dir,
            )
            return JSONResponse(payload, headers={"Cache-Control": "no-store"})
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/workspace/resume")
    async def api_workspace_resume(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await run_in_threadpool(validate_workspace_resume, payload, paths, personal_profiles_summary(paths))
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/reference")
    async def api_reference() -> dict[str, Any]:
        try:
            return await run_in_threadpool(load_app_reference, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/api/reference/destinations")
    async def api_reference_destination(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return upsert_known_destination(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/destinations/preview")
    async def api_reference_destination_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return preview_known_destination_upsert(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/court-emails")
    async def api_reference_court_email(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return upsert_court_email(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/court-emails/preview")
    async def api_reference_court_email_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return preview_court_email_upsert(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/service-profiles")
    async def api_reference_service_profile(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return upsert_service_profile(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/service-profiles/preview")
    async def api_reference_service_profile_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return preview_service_profile_upsert(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/service-profiles/rollback-preview")
    async def api_reference_service_profile_rollback_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return preview_profile_rollback(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/reference/service-profiles/rollback")
    async def api_reference_service_profile_rollback(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return rollback_service_profile(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/ai/status")
    async def api_ai_status() -> dict[str, Any]:
        return ai_status_payload(paths.ai_config)

    @router.post("/api/ai/config")
    async def api_ai_config_save(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await run_in_threadpool(ai_config_save, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/ai/test")
    async def api_ai_test() -> dict[str, Any]:
        try:
            return await run_in_threadpool(ai_connection_test, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/profiles/summary")
    async def api_profiles_summary() -> dict[str, Any]:
        try:
            return personal_profiles_summary(paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/profiles/new")
    async def api_profiles_new() -> dict[str, Any]:
        try:
            return new_personal_profile(paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/profiles/save")
    async def api_profiles_save(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return save_personal_profile(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/profiles/set-main")
    async def api_profiles_set_main(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return set_main_personal_profile(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/profiles/delete")
    async def api_profiles_delete(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return delete_personal_profile(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/profiles/import-legalpdf-preview")
    async def api_profiles_import_legalpdf_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return preview_legalpdf_personal_profile_import(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/profiles/import-legalpdf")
    async def api_profiles_import_legalpdf(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return apply_legalpdf_personal_profile_import(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/diagnostics/status")
    async def api_diagnostics_status() -> dict[str, Any]:
        return diagnostics_status_payload()

    @router.get("/api/google-photos/status")
    async def api_google_photos_status() -> dict[str, Any]:
        return google_photos_status_payload(paths.google_photos_config)

    @router.post("/api/google-photos/oauth/start")
    async def api_google_photos_oauth_start() -> dict[str, Any]:
        try:
            return google_photos_oauth_start(paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/google-photos/oauth/callback")
    async def api_google_photos_oauth_callback(request: Request, code: str = "", state: str = "", error: str = ""):
        browser = _prefers_html_navigation(request)
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        prefix = _effective_prefix(request, configured_prefix)
        try:
            callback_kwargs: dict[str, Any] = {"code": code, "state": state, "paths": paths}
            if error:
                callback_kwargs["error"] = error
            result = await run_in_threadpool(
                _resolve_web_dep("google_photos_oauth_callback", google_photos_oauth_callback),
                **callback_kwargs,
            )
        except (IntakeError, OSError, ValueError) as exc:
            if browser:
                return RedirectResponse(_prefix_url(prefix, "/google-photos/connection-error"), status_code=303, headers=headers)
            raise HTTPException(status_code=400, detail=str(exc), headers=headers) from exc
        if browser:
            return RedirectResponse(_prefix_url(prefix, "/google-photos/connected"), status_code=303, headers=headers)
        return JSONResponse(result, headers=headers)

    @router.post("/api/google-photos/picker/session")
    async def api_google_photos_picker_session(payload: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            return await run_in_threadpool(google_photos_create_picker_session, payload or {}, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/google-photos/picker/session/{session_id}")
    async def api_google_photos_picker_session_media(session_id: str) -> dict[str, Any]:
        try:
            return await run_in_threadpool(google_photos_list_session_media, session_id, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/google-photos/picker/import")
    async def api_google_photos_picker_import(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            res = await run_in_threadpool(google_photos_import_selected, payload, paths)
            return _prefix_artifact_urls(res, _effective_prefix(request, configured_prefix))
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/gmail/status")
    async def api_gmail_status() -> dict[str, Any]:
        return gmail_api_status(paths)

    @router.get("/api/gmail/auth-status")
    async def api_gmail_auth_status(refresh: bool = False) -> JSONResponse:
        try:
            result = await run_in_threadpool(gmail_api_auth_status, paths, force_refresh=bool(refresh))
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/gmail/config")
    async def api_gmail_config_save(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return gmail_api_config_save(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/gmail/oauth/start")
    def api_gmail_oauth_start(request: Request, payload: dict[str, Any] = Body(default={})) -> dict[str, Any]:
        try:
            prefix = _effective_prefix(request, configured_prefix)
            redirect_uri_override: str | None = None
            if prefix and request.url.hostname in {"127.0.0.1", "localhost"}:
                redirect_uri_override = f"http://{request.url.netloc}{prefix}/api/gmail/oauth/callback"
            fn = _resolve_web_dep("gmail_api_oauth_start", gmail_api_oauth_start)
            kwargs: dict[str, Any] = {"purpose": str(payload.get("purpose") or "drafts")}
            if redirect_uri_override is not None:
                kwargs["redirect_uri_override"] = redirect_uri_override
            return fn(paths, **kwargs)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/gmail/oauth/callback")
    async def api_gmail_oauth_callback(request: Request, code: str = "", state: str = "", error: str = "") -> Response:
        browser = _prefers_html_navigation(request)
        headers = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
        prefix = _effective_prefix(request, configured_prefix)
        try:
            result = await run_in_threadpool(
                _resolve_web_dep("gmail_api_oauth_callback", gmail_api_oauth_callback),
                code=code,
                state=state,
                paths=paths,
                error=error,
            )
        except (IntakeError, OSError, ValueError) as exc:
            if browser:
                return RedirectResponse(_prefix_url(prefix, "/gmail/connection-error"), status_code=303, headers=headers)
            raise HTTPException(status_code=400, detail=str(exc), headers=headers) from exc
        if browser:
            return RedirectResponse(_prefix_url(prefix, "/gmail/connected"), status_code=303, headers=headers)
        return JSONResponse(result, headers=headers)

    @router.get("/api/gmail/sent-sync/status")
    def api_gmail_sent_sync_status() -> dict[str, Any]:
        return gmail_sent_sync_status(paths)

    @router.post("/api/gmail/sent-sync")
    def api_gmail_sent_sync(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return gmail_sent_sync(payload, paths)
        except (IntakeError, OSError, ValueError):
            return JSONResponse(status_code=400, content={
                "status": "error",
                "message": "Gmail could not be checked safely. Reload and try again; existing duplicate protection remains active.",
                "send_allowed": False,
                "gmail_write_allowed": False,
            })

    @router.post("/api/gmail/drafts/create")
    async def api_gmail_drafts_create(payload: dict[str, Any]) -> Any:
        try:
            return await run_in_threadpool(create_and_record_gmail_api_draft, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "draft_only": True,
                "send_allowed": False,
            })

    @router.post("/api/gmail/drafts/verify")
    async def api_gmail_drafts_verify(payload: dict[str, Any]) -> Any:
        try:
            return await run_in_threadpool(gmail_api_draft_verify, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "gmail_api_action": "users.drafts.get",
                "read_only": True,
                "draft_only": True,
                "send_allowed": False,
                "write_allowed": False,
                "managed_data_changed": False,
                "local_records_changed": False,
            })

    @router.post("/api/drafts/archive")
    async def api_drafts_archive(payload: dict[str, Any]) -> Any:
        try:
            return archive_draft(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "send_allowed": False,
                "gmail_write_allowed": False,
                "gmail_contacted": False,
            })

    @router.post("/api/gmail/drafts/reconcile-not-found")
    async def api_gmail_drafts_reconcile_not_found(payload: dict[str, Any]) -> Any:
        try:
            return await run_in_threadpool(reconcile_gmail_draft_not_found, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "gmail_api_action": "users.drafts.get",
                "draft_only": True,
                "send_allowed": False,
                "write_allowed": False,
                "managed_data_changed": False,
                "local_records_changed": False,
            })

    @router.post("/api/gmail/manual-handoff")
    async def api_gmail_manual_handoff(payload: dict[str, Any]) -> Any:
        try:
            return manual_handoff_packet(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "mode": "manual_handoff",
                "draft_only": True,
                "send_allowed": False,
                "write_allowed": False,
                "managed_data_changed": False,
            })

    @router.get("/api/public-readiness")
    async def api_public_readiness() -> dict[str, Any]:
        root = project_root
        tracked_gate = redacted_public_gate(await run_in_threadpool(analyze_tracked, root))
        workspace_gate = redacted_public_gate(await run_in_threadpool(analyze_public_readiness, root))
        ready = bool(tracked_gate.get("public_repo_ready"))
        workspace_ready = bool(workspace_gate.get("public_ready"))
        return {
            "status": "ready" if ready else "blocked",
            "public_ready": ready,
            "public_repo_ready": ready,
            "mode": "tracked_git_public_repo",
            "message": (
                "Tracked Git content is ready for the public repo."
                if ready
                else "Tracked Git content is blocked by the public repo gate."
            ),
            "blocker_count": tracked_gate.get("blocker_count", 0),
            "tracked_gate": tracked_gate,
            "workspace_gate": workspace_gate,
            "workspace_privacy_ready": workspace_ready,
            "workspace_privacy_note": (
                "Full-workspace privacy gate passed."
                if workspace_ready
                else "Full-workspace privacy gate is expected to stay blocked in this live local checkout because ignored private overlays remain on disk."
            ),
            "send_allowed": False,
        }

    @router.post("/api/public-candidate/build")
    async def api_public_candidate_build() -> dict[str, Any]:
        try:
            target_root = paths.output_dir.parent / "public-candidate"
            return await run_in_threadpool(build_public_candidate, project_root, target_root)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/backup/export")
    async def api_backup_export() -> dict[str, Any]:
        try:
            return await run_in_threadpool(export_local_backup, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/backup/status")
    async def api_backup_status() -> dict[str, Any]:
        try:
            return backup_status_payload(paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/backup/import-preview")
    async def api_backup_import_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await run_in_threadpool(preview_local_backup_import, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/backup/import")
    async def api_backup_import(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await run_in_threadpool(restore_local_backup, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/integration/import-preview")
    async def api_integration_import_preview(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return preview_legalpdf_import(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/integration/adapter-contract")
    async def api_integration_adapter_contract() -> dict[str, Any]:
        return legalpdf_adapter_contract(paths)

    @router.post("/api/integration/import-report")
    async def api_integration_import_report(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return export_legalpdf_import_report(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/integration/checklist")
    async def api_integration_checklist(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return build_legalpdf_integration_checklist(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/integration/import-plan")
    async def api_integration_import_plan(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return build_legalpdf_adapter_import_plan(payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/integration/apply-import-plan")
    async def api_integration_apply_import_plan(payload: dict[str, Any]) -> Any:
        try:
            result = apply_legalpdf_adapter_import_plan(payload, paths)
            if result.get("status") == "blocked":
                return JSONResponse(status_code=400, content=result)
            return result
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "write_allowed": False,
                "managed_data_changed": False,
                "legalpdf_write_allowed": False,
                "send_allowed": False,
            })

    @router.get("/api/integration/apply-history")
    async def api_integration_apply_history(limit: int = 20) -> dict[str, Any]:
        try:
            return legalpdf_apply_history(paths, limit=limit)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/integration/apply-detail")
    async def api_integration_apply_detail(report_id: str) -> Any:
        try:
            return legalpdf_apply_report_detail(paths, report_id=report_id)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "write_allowed": False,
                "managed_data_changed": False,
                "legalpdf_write_allowed": False,
                "send_allowed": False,
            })

    @router.get("/api/integration/apply-restore-plan")
    async def api_integration_apply_restore_plan(report_id: str) -> Any:
        try:
            return legalpdf_apply_restore_plan(paths, report_id=report_id)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "restore_allowed": False,
                "write_allowed": False,
                "managed_data_changed": False,
                "legalpdf_write_allowed": False,
                "send_allowed": False,
            })

    @router.post("/api/integration/apply-restore")
    async def api_integration_apply_restore(payload: dict[str, Any]) -> Any:
        try:
            result = apply_legalpdf_restore(payload, paths)
            if result.get("status") == "blocked":
                return JSONResponse(status_code=400, content=result)
            return result
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "restore_allowed": False,
                "write_allowed": False,
                "managed_data_changed": False,
                "legalpdf_write_allowed": False,
                "send_allowed": False,
            })

    @router.post("/api/intake/from-profile")
    async def api_intake_from_profile(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            intake = await run_in_threadpool(build_profile_intake, payload, paths)
            return {"status": "created", "intake": intake, "review": await run_in_threadpool(review_intake_with_profile_evidence, intake, paths)}
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/review")
    async def api_review(payload: dict[str, Any]) -> dict[str, Any]:
        intake = payload.get("intake", payload)
        if not isinstance(intake, dict):
            raise HTTPException(status_code=400, detail="Request must include an intake object.")
        try:
            return await run_in_threadpool(review_intake_with_profile_evidence, intake, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/review/apply-answers")
    async def api_review_apply_answers(payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return await run_in_threadpool(apply_numbered_answers, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/drafts/active-check")
    async def api_drafts_active_check(payload: dict[str, Any]) -> dict[str, Any]:
        intake = payload.get("intake", payload)
        if "underlying_requests" not in payload and not isinstance(intake, dict):
            raise HTTPException(status_code=400, detail="Request must include an intake object.")
        try:
            if "underlying_requests" in payload:
                return draft_lifecycle_for_email_group(payload["underlying_requests"], paths)
            return draft_lifecycle_for_intake(intake, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "send_allowed": False,
            })

    @router.get("/api/camera/status")
    def api_camera_status() -> JSONResponse:
        try:
            fn = _resolve_web_dep("camera_folder_status", camera_folder_status)
            result = fn(paths.ai_config.with_name("source-import.local.json"))
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except CameraFolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (OSError, ValueError):
            raise HTTPException(status_code=400, detail="Camera could not be accessed. Keep your phone connected, refresh Camera or choose another file.")

    @router.get("/api/camera/files")
    def api_camera_files(query: str = "", offset: int = 0, limit: int = 50) -> JSONResponse:
        try:
            fn = _resolve_web_dep("list_camera_files", list_camera_files)
            result = fn(paths.ai_config.with_name("source-import.local.json"), query=query, offset=offset, limit=limit)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except CameraFolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (OSError, ValueError):
            raise HTTPException(status_code=400, detail="Camera could not be accessed. Keep your phone connected, refresh Camera or choose another file.")

    @router.post("/api/camera/file")
    def api_camera_file(payload: dict[str, Any]) -> Response:
        try:
            fn = _resolve_web_dep("read_camera_file", read_camera_file)
            content, media_type, _ = fn(paths.ai_config.with_name("source-import.local.json"), payload.get("name"), payload.get("fingerprint"))
            return Response(content, media_type=media_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        except CameraFolderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except (OSError, ValueError):
            raise HTTPException(status_code=400, detail="Camera could not be accessed. Keep your phone connected, refresh Camera or choose another file.")

    @router.get("/api/camera/thumbnail")
    def api_camera_thumbnail(name: str, fingerprint: str) -> Response:
        headers = {
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Cross-Origin-Resource-Policy": "same-origin",
        }
        try:
            fn = _resolve_web_dep("read_camera_thumbnail", read_camera_thumbnail)
            content = fn(paths.ai_config.with_name("source-import.local.json"), name, fingerprint)
            return Response(content, media_type="image/jpeg", headers=headers)
        except CameraFolderError as exc:
            return JSONResponse(status_code=400, content={"detail": str(exc)}, headers=headers)
        except (OSError, ValueError):
            return JSONResponse(status_code=400, content={"detail": "This photo preview is unavailable. You can still select the original photo."}, headers=headers)

    async def _read_bounded_upload(upload: UploadFile) -> bytes:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_SOURCE_UPLOAD_BYTES:
                raise IntakeError("Uploaded file is too large.")
            chunks.append(chunk)
        return b"".join(chunks)

    @router.post("/api/sources/upload")
    async def api_source_upload(
        request: Request,
        file: UploadFile = File(...),
        source_kind: str = Form(...),
        profile: str = Form(""),
        personal_profile_id: str = Form(""),
        visible_text: str = Form(""),
        visible_metadata_text: str = Form(""),
        ai_recovery: str = Form("auto"),
    ) -> dict[str, Any]:
        try:
            content = await _read_bounded_upload(file)
            res = await run_in_threadpool(
                _resolve_web_dep("recover_source_upload", recover_source_upload),
                filename=file.filename or "source",
                content_type=file.content_type or "",
                content=content,
                source_kind=source_kind,
                profile_name=profile,
                personal_profile_id=personal_profile_id,
                visible_text=visible_text or visible_metadata_text,
                ai_recovery_mode=ai_recovery,
                paths=paths,
            )
            return _prefix_artifact_urls(res, _effective_prefix(request, configured_prefix))
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/api/attachments/upload")
    async def api_attachment_upload(
        request: Request,
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        try:
            content = await _read_bounded_upload(file)
            res = await run_in_threadpool(
                store_supporting_attachment_upload,
                filename=file.filename or "supporting-attachment",
                content_type=file.content_type or "",
                content=content,
                paths=paths,
            )
            return _prefix_artifact_urls(res, _effective_prefix(request, configured_prefix))
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/api/artifacts/{root_key}/{relative_path:path}")
    async def api_artifact(root_key: str, relative_path: str) -> FileResponse:
        try:
            path = resolve_artifact_path(root_key, relative_path, paths)
            return FileResponse(path, headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
            })
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/api/prepare")
    async def api_prepare(request: Request, payload: dict[str, Any]) -> Any:
        intakes = payload.get("intakes")
        if intakes is None and isinstance(payload.get("intake"), dict):
            intakes = [payload["intake"]]
        if not isinstance(intakes, list) or not all(isinstance(item, dict) for item in intakes):
            raise HTTPException(status_code=400, detail="Request must include intakes as a list of objects.")
        if "allow_duplicate" in payload:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": "allow_duplicate is not accepted by the browser app. Use correction mode only for intentional draft replacements.",
                "send_allowed": False,
            })
        if "allow_existing_draft" in payload:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": "allow_existing_draft is not accepted by the browser app. Use correction_mode=true with a short correction_reason.",
                "send_allowed": False,
            })
        correction_mode = bool(payload.get("correction_mode", False))
        correction_reason = str(payload.get("correction_reason") or "").strip()
        if correction_mode and not correction_reason:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": "Correction mode requires a reason before preparing a replacement draft.",
                "send_allowed": False,
            })
        try:
            packet_mode = bool(payload.get("packet_mode", False))
            await run_in_threadpool(
                require_current_preflight_review,
                payload,
                intakes,
                paths,
                packet_mode=packet_mode,
                correction_reason=correction_reason if correction_mode else "",
                email_grouping=payload.get("email_grouping", "individual"),
            )
            res = await run_in_threadpool(
                prepare_intakes,
                intakes,
                paths,
                render_previews=bool(payload.get("render_previews", False)),
                allow_duplicate=False,
                allow_existing_draft=False,
                correction_reason=correction_reason if correction_mode else "",
                packet_mode=packet_mode,
                email_grouping=payload.get("email_grouping", "individual"),
            )
            return _prefix_artifact_urls(res, _effective_prefix(request, configured_prefix))
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "send_allowed": False,
            })

    @router.post("/api/prepare/preflight")
    async def api_prepare_preflight(payload: dict[str, Any]) -> Any:
        intakes = payload.get("intakes")
        if intakes is None and isinstance(payload.get("intake"), dict):
            intakes = [payload["intake"]]
        if not isinstance(intakes, list) or not all(isinstance(item, dict) for item in intakes):
            raise HTTPException(status_code=400, detail="Request must include intakes as a list of objects.")
        if "allow_duplicate" in payload:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": "allow_duplicate is not accepted by the browser app. Use correction mode only for intentional draft replacements.",
                "send_allowed": False,
                "write_allowed": False,
            })
        if "allow_existing_draft" in payload:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": "allow_existing_draft is not accepted by the browser app. Use correction_mode=true with a short correction_reason.",
                "send_allowed": False,
                "write_allowed": False,
            })
        correction_mode = bool(payload.get("correction_mode", False))
        correction_reason = str(payload.get("correction_reason") or "").strip()
        try:
            return await run_in_threadpool(
                preflight_intakes,
                intakes,
                paths,
                allow_duplicate=False,
                allow_existing_draft=False,
                correction_reason=correction_reason if correction_mode else "",
                packet_mode=bool(payload.get("packet_mode", False)),
                email_grouping=payload.get("email_grouping", "individual"),
            )
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "send_allowed": False,
                "write_allowed": False,
            })

    @router.post("/api/drafts/record")
    async def api_record_draft(payload: dict[str, Any]) -> Any:
        try:
            return await run_in_threadpool(
                record_draft,
                payload,
                paths,
                require_handoff_reviewed_for_prepared_payload=True,
            )
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "send_allowed": False,
            })

    @router.post("/api/drafts/status")
    async def api_draft_status(payload: dict[str, Any]) -> Any:
        try:
            return await run_in_threadpool(record_draft, payload, paths)
        except (IntakeError, OSError, ValueError) as exc:
            return JSONResponse(status_code=400, content={
                "status": "blocked",
                "message": str(exc),
                "send_allowed": False,
            })

    @router.get("/api/history")
    async def api_history() -> dict[str, Any]:
        try:
            reference = await run_in_threadpool(load_app_reference, paths)
        except (IntakeError, OSError, ValueError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        return {
            "duplicates": reference["duplicates"],
            "draft_log": reference["draft_log"],
            "send_allowed": False,
        }

    return router
