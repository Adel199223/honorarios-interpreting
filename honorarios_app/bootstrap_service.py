"""Unified single-request bootstrap payload builder for LegalPDF Honorários."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .build_identity import detect_build_identity
from .camera_folder import CameraFolderError, camera_folder_status
from .runtime import SYNTHETIC_RUNTIME_ATTESTATION
from .services import AppPaths, google_photos_status_payload, load_app_reference


def runtime_health_attestation(paths: AppPaths) -> dict[str, Any]:
    """Return secret-free runtime mode attestation without exposing filesystem paths."""
    marker: dict[str, Any] = {}
    try:
        if paths.synthetic_runtime_marker.is_file():
            loaded = json.loads(paths.synthetic_runtime_marker.read_text(encoding="utf-8"))
            marker = loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError, TypeError):
        marker = {}
    synthetic = (
        marker.get("attestation") == SYNTHETIC_RUNTIME_ATTESTATION
        and marker.get("isolated_runtime") is True
        and marker.get("synthetic_runtime") is True
    )
    return {
        "mode": "synthetic_isolated" if synthetic else "local",
        "attestation": SYNTHETIC_RUNTIME_ATTESTATION if synthetic else "",
        "isolated": synthetic,
        "synthetic": synthetic,
    }


def _safe_camera_status(paths: AppPaths) -> dict[str, Any]:
    try:
        return camera_folder_status(paths.ai_config.with_name("source-import.local.json"))
    except (CameraFolderError, OSError, ValueError) as exc:
        return {"configured": False, "label": "", "error": str(exc)}


def build_bootstrap_payload(
    paths: AppPaths,
    *,
    project_root: Path,
    static_dir: Path,
) -> dict[str, Any]:
    """Aggregate startup reference, status, capabilities, and build identity in one read."""
    runtime = runtime_health_attestation(paths)
    reference = load_app_reference(paths)
    ai_status = reference.get("ai") or {}
    gmail_status = (reference.get("gmail") or {}).get("api") or {}
    backup_status = reference.get("backup") or {}
    google_photos = google_photos_status_payload(paths.google_photos_config)
    camera = _safe_camera_status(paths)
    build_identity = detect_build_identity(project_root, static_dir)

    capabilities = {
        "ocr": {
            "provider": ai_status.get("provider", "gemini"),
            "model": ai_status.get("model", ""),
            "thinking_level": ai_status.get("thinking_level", ""),
            "configured": bool(ai_status.get("configured")),
            "decisions_enabled": bool(ai_status.get("decisions_enabled")),
            "local_ocr_fallback_enabled": bool(ai_status.get("local_ocr_fallback_enabled", True)),
            "windows_ocr_available": bool(ai_status.get("windows_ocr_available")),
        },
        "gmail": {
            "manual_handoff_ready": True,
            "configured": bool(gmail_status.get("configured")),
            "connected": bool(gmail_status.get("connected")),
            "auth_state": gmail_status.get("auth_state", "unconfigured"),
            "draft_only": True,
            "send_allowed": False,
        },
        "google_photos": {
            "configured": bool(google_photos.get("configured")),
            "connected": bool(google_photos.get("connected")),
        },
        "camera": {
            "configured": bool(camera.get("configured")),
        },
        "pdf_export": {
            "engine": "reportlab",
            "ready": True,
        },
    }

    return {
        "status": "ready",
        "app": "LegalPDF Honorários",
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "runtime": runtime,
        "isolated_runtime": bool(runtime["isolated"]),
        "synthetic_runtime": bool(runtime["synthetic"]),
        "build_identity": build_identity,
        "reference": reference,
        "ai": ai_status,
        "gmail": gmail_status,
        "backup": backup_status,
        "google_photos": google_photos,
        "camera": camera,
        "capabilities": capabilities,
        "draft_only": True,
        "send_allowed": False,
        "write_allowed": False,
        "managed_data_changed": False,
        "secret_exposed": False,
    }
