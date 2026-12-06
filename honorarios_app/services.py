from __future__ import annotations

import copy
import contextlib
import base64
import hashlib
import hmac
import json
import mimetypes
import os
import re
import shutil
import secrets
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote, urlencode, urlparse

import httpx
from PIL import Image
from pypdf import PdfReader
from pypdf.generic import ContentStream

from scripts.build_email_draft import (
    DEFAULT_COURT_EMAILS,
    DEFAULT_EMAIL_CONFIG,
    build_email_payload,
    file_sha256,
    resolve_email_body,
    resolve_email_subject,
    require_individual_email_text,
    resolve_recipient,
    source_email_body,
    validate_draft_payload,
)
from scripts.build_packet_pdf import PacketError, build_packet_pdf
from scripts.create_intake import (
    DEFAULT_SERVICE_PROFILES,
    build_intake,
    current_lisbon_date,
    deep_merge,
    load_profiles,
    remove_empty_values,
)
from scripts.generate_pdf import (
    BLOCKING_DUPLICATE_STATUSES,
    DEFAULT_DUPLICATE_INDEX,
    DEFAULT_HTML_DIR,
    DEFAULT_OUTPUT_DIR,
    DEFAULT_PROFILE,
    DEFAULT_TEMPLATE,
    IntakeError,
    RenderedRequest,
    build_rendered_request,
    default_output_path,
    duplicate_record_blocks,
    duplicate_record_status,
    find_duplicate_record,
    format_duplicate_message,
    format_rendered_request_text,
    paper_submission_confirmed,
    get_service_date_value,
    load_json,
    resolve_json_path,
)
from scripts.intake_questions import format_numbered_questions, missing_questions, parse_numbered_answers
from scripts.prepare_honorarios import (
    DEFAULT_DRAFT_LOG,
    DEFAULT_DRAFT_OUTPUT_DIR,
    DEFAULT_MANIFEST_DIR,
    DEFAULT_RENDER_DIR,
    active_drafts_for,
    load_draft_log,
    prepare_one,
    render_png,
    validate_intake_before_generation,
)
from scripts.record_gmail_draft import main as record_gmail_draft_main, validate_superseded_request_coverage, validate_source_group_history, apply_verified_sent_unlocked
from scripts.request_identity import normalize_case_number, request_identity_key, request_identity_keys_overlap
from scripts.request_exclusions import (
    RequestExclusionError, exclusion_ledger_path, find_request_exclusion, load_request_exclusions,
    format_request_exclusion, require_requests_not_excluded,
    validate_request_exclusion_payload,
)
from scripts.claim_options import ClaimError, claim_metadata, recorded_travel_requests, travel_binding, validate_shared_travel_groups, validate_travel_payload_groups
from scripts.entity_rules import (
    build_service_place_clause,
    classify_entity_type,
    english_addressee_leakage_token,
    source_mentions_pj_context,
)
from scripts.source_parsing import explicit_service_places, ministerio_publico_venue_evidence, service_date_evidence
from scripts.source_classification import classify_source_work, detect_translation_source, format_translation_rejection, source_scope_fingerprint

from .ai_pricing import estimate_usage_cost
from .ai_recovery import (MAX_PDF_OCR_PAGES, ai_status_payload, pdf_text_layer_is_clean,
                          recover_source_with_openai, resolve_ai_config, resolve_openai_config,
                          safe_api_usage_metadata, safe_decisions_usage_metadata,
                          save_ai_local_config, should_attempt_ai_recovery, test_ai_connection,
                          text_is_weak_for_pdf_ocr)
from .source_cases import (source_case_rows, valid_source_case, documentary_case_references,
                           documentary_case_role_error)
from .source_history import (completed_fee_source_identity, source_history_exception_fingerprint,
                             completed_fee_history_match, require_completed_fee_history_clear, source_history_evidence)
from .photo_metadata import PhotoMetadataError, extract_photo_metadata, picker_capture_metadata
from .workspace_draft import workspace_runtime_id
from .photo_defaults import apply_capture_city_answer, apply_photo_defaults, apply_saved_court_label, clear_missing_venue_warning, load_photo_defaults, preserve_photo_routing, reconcile_photo_venue_edit
from .gps_city import match_verified_gps_city
from .source_location import propose_verified_source_venue
from .confirmed_locations import apply_confirmed_source_location
from .gmail_draft_api import (
    GmailDraftCreateError,
    GmailAuthorizationRequired,
    create_gmail_draft_from_payload,
    gmail_oauth_callback,
    gmail_oauth_start,
    gmail_status_payload,
    gmail_sent_read_ready,
    probe_gmail_live_auth,
    save_gmail_local_config,
    verify_gmail_draft_exists,
)
from .gmail_attempts import attempt_lock, load_attempts, save_attempts, new_attempt, pending_attempt, update_attempt
from .backup import (runtime_lock, validate_attempts, export_recovery_capsules, validate_capsules,
                     merge_attempts, merge_history, restore_capsules, rebase_value, artifact_bindings, validate_history_coverage, TERMINAL)
from scripts.state_store import atomic_write_json, state_file_lock
from .personal_profiles import (
    LEGALPDF_PROFILE_IMPORT_CONFIRMATION_PHRASE,
    apply_profile_defaults_to_intake,
    blank_profile,
    find_profile,
    load_legalpdf_profiles,
    load_profile_store,
    merge_profile_stores,
    missing_required_fields,
    personal_profile_import_report,
    profile_display_name,
    profile_from_mapping,
    profile_summary,
    profile_to_generator_profile,
    save_profile_store,
    validate_profile,
)


# Compatibility exports: browser routes and existing callers keep using services.
from .source_evidence import (
    FIELD_EVIDENCE_LABELS,
    _photo_metadata_date_source,
    build_field_evidence,
    build_profile_evidence,
    build_source_attention,
    combine_text_parts,
    fold_match_text,
)

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INTAKE_OUTPUT_DIR = ROOT / "output" / "intakes"
DEFAULT_SOURCE_UPLOAD_DIR = ROOT / "output" / "source-uploads"
DEFAULT_PACKET_OUTPUT_DIR = ROOT / "output" / "packets"
DEFAULT_BACKUP_OUTPUT_DIR = ROOT / "output" / "backups"
DEFAULT_INTEGRATION_REPORT_OUTPUT_DIR = ROOT / "output" / "integration-reports"
DEFAULT_KNOWN_DESTINATIONS = ROOT / "data" / "known-destinations.json"
DEFAULT_PROFILE_CHANGE_LOG = ROOT / "data" / "profile-change-log.json"
GOOGLE_PHOTOS_PICKER_SCOPE = "https://www.googleapis.com/auth/photospicker.mediaitems.readonly"
GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_PHOTOS_PICKER_SESSIONS_URL = "https://photospicker.googleapis.com/v1/sessions"
GOOGLE_PHOTOS_PICKER_MEDIA_URL = "https://photospicker.googleapis.com/v1/mediaItems"
MAX_SOURCE_UPLOAD_BYTES = 25 * 1024 * 1024
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".bmp"}
PDF_SUFFIXES = {".pdf"}
LIFECYCLE_STATUSES = {"active", "sent", "superseded", "trashed", "not_found", "archived"}
ALLOWED_SERVICE_DATE_SOURCES = {
    "document_text",
    "photo_metadata",
    "document_text_and_photo_metadata",
    "user_confirmed",
    "user_confirmed_exception",
    "document_text_user_confirmed",
    "photo_metadata_user_confirmed",
}
ALLOWED_SERVICE_ENTITY_TYPES = {"court", "ministerio_publico", "gnr", "psp", "police", "other"}
CASE_NUMBER_RE = re.compile(r"\b(?:NUIPC|PROCESSO|N[ÚU]MERO\s+DE\s+PROCESSO)?\s*-?\s*:?\s*(0*\d+/\d{2}\.[A-Z0-9.]+)", re.IGNORECASE)
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}\b", re.IGNORECASE)
ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
EU_DATE_RE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(20\d{2})\b")
COMPACT_DATE_RE = re.compile(r"\b(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?:[_-]?\d{6})?\b")
VISIBLE_MONTH_DATE_RE = re.compile(
    r"\b("
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|"
    r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|"
    r"jan(?:eiro)?|fev(?:ereiro)?|mar(?:co|ço)?|abr(?:il)?|mai(?:o)?|jun(?:ho)?|jul(?:ho)?|"
    r"ago(?:sto)?|set(?:embro)?|out(?:ubro)?|nov(?:embro)?|dez(?:embro)?"
    r")\s+(\d{1,2})(?:,?\s+(20\d{2}))?\b",
    re.IGNORECASE,
)
VISIBLE_MONTHS = {
    "jan": 1, "january": 1, "janeiro": 1,
    "feb": 2, "february": 2, "fev": 2, "fevereiro": 2,
    "mar": 3, "march": 3, "marco": 3, "março": 3,
    "apr": 4, "april": 4, "abr": 4, "abril": 4,
    "may": 5, "mai": 5, "maio": 5,
    "jun": 6, "june": 6, "junho": 6,
    "jul": 7, "july": 7, "julho": 7,
    "aug": 8, "august": 8, "ago": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "set": 9, "setembro": 9,
    "oct": 10, "october": 10, "out": 10, "outubro": 10,
    "nov": 11, "november": 11, "novembro": 11,
    "dec": 12, "december": 12, "dez": 12, "dezembro": 12,
}
LEGALPDF_APPLY_REPORT_ID_RE = re.compile(r"^legalpdf-import-apply-[A-Za-z0-9_.-]+$")
AUTO_PROFILE_VALUES = {"", "auto", "auto_detect", "auto-detect", "court_mp_generic"}
LEGALPDF_ADAPTER_CONTRACT_VERSION = "2026-05-10.optional-gmail-boundary.v4"
_GMAIL_CREATE_LOCKS_GUARD = threading.Lock()
_GMAIL_CREATE_LOCKS: dict[str, Any] = {}


@dataclass(slots=True)
class AppPaths:
    profile: Path = DEFAULT_PROFILE
    template: Path = DEFAULT_TEMPLATE
    service_profiles: Path = DEFAULT_SERVICE_PROFILES
    duplicate_index: Path = DEFAULT_DUPLICATE_INDEX
    email_config: Path = DEFAULT_EMAIL_CONFIG
    court_emails: Path = DEFAULT_COURT_EMAILS
    known_destinations: Path = DEFAULT_KNOWN_DESTINATIONS
    draft_log: Path = DEFAULT_DRAFT_LOG
    profile_change_log: Path = DEFAULT_PROFILE_CHANGE_LOG
    output_dir: Path = DEFAULT_OUTPUT_DIR
    html_dir: Path = DEFAULT_HTML_DIR
    draft_output_dir: Path = DEFAULT_DRAFT_OUTPUT_DIR
    manifest_dir: Path = DEFAULT_MANIFEST_DIR
    render_dir: Path = DEFAULT_RENDER_DIR
    intake_output_dir: Path = DEFAULT_INTAKE_OUTPUT_DIR
    source_upload_dir: Path = DEFAULT_SOURCE_UPLOAD_DIR
    packet_output_dir: Path = DEFAULT_PACKET_OUTPUT_DIR
    backup_output_dir: Path = DEFAULT_BACKUP_OUTPUT_DIR
    integration_report_output_dir: Path = DEFAULT_INTEGRATION_REPORT_OUTPUT_DIR
    ai_config: Path = ROOT / "config" / "ai.local.json"
    google_photos_config: Path = ROOT / "config" / "google-photos.local.json"
    gmail_config: Path = ROOT / "config" / "gmail.local.json"
    personal_profiles: Path = ROOT / "config" / "profiles.local.json"
    synthetic_runtime_marker: Path = ROOT / "config" / "synthetic-runtime.local.json"


def timestamp_slug() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def app_current_date() -> str:
    try:
        return current_lisbon_date()
    except Exception:
        return datetime.now().date().isoformat()


def safe_upload_filename(filename: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(filename or "source").name).strip(".-")
    return clean or "source"


def _read_json_object_if_exists(path: Path) -> dict[str, Any]:
    resolved_path = resolve_json_path(path)
    if not resolved_path.exists():
        return {}
    try:
        data = json.loads(resolved_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _safe_config_source_label(config_path: Path) -> str:
    try:
        return config_path.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return f"config/{config_path.name}" if config_path.parent.name == "config" else config_path.name


def _configured_value_and_source(
    config: dict[str, Any],
    env_name: str,
    config_name: str,
    config_path: Path,
) -> tuple[str, str]:
    env_value = str(os.environ.get(env_name) or "").strip()
    if env_value:
        return env_value, env_name
    config_value = str(config.get(config_name) or "").strip()
    if config_value:
        return config_value, _safe_config_source_label(config_path)
    return "", ""


def _google_photos_config(config_path: Path) -> dict[str, Any]:
    config = _read_json_object_if_exists(config_path)
    client_id, client_id_source = _configured_value_and_source(
        config,
        "GOOGLE_PHOTOS_CLIENT_ID",
        "client_id",
        config_path,
    )
    client_secret, client_secret_source = _configured_value_and_source(
        config,
        "GOOGLE_PHOTOS_CLIENT_SECRET",
        "client_secret",
        config_path,
    )
    token_path_text, token_path_source = _configured_value_and_source(
        config,
        "GOOGLE_PHOTOS_TOKEN_PATH",
        "token_path",
        config_path,
    )
    redirect_uri, redirect_uri_source = _configured_value_and_source(
        config,
        "GOOGLE_PHOTOS_REDIRECT_URI",
        "redirect_uri",
        config_path,
    )
    token_path = Path(token_path_text).expanduser() if token_path_text else config_path.with_name("google-photos-token.local.json")
    if token_path_text and not token_path.is_absolute():
        token_path = config_path.parent.parent / token_path
    return {
        "client_id": client_id,
        "client_id_source": client_id_source,
        "client_secret": client_secret,
        "client_secret_source": client_secret_source,
        "token_path": token_path,
        "token_path_source": token_path_source or "default_local",
        "redirect_uri": redirect_uri or "http://127.0.0.1:8765/api/google-photos/oauth/callback",
        "redirect_uri_source": redirect_uri_source or "default_local",
    }


def _read_google_photos_token(token_path: Path) -> dict[str, Any]:
    if not token_path.exists():
        return {}
    try:
        data = json.loads(token_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_google_photos_token(token_path: Path, token: dict[str, Any]) -> None:
    atomic_write_json(token_path, token)


def _photos_scope_granted(token: dict[str, Any]) -> bool:
    return GOOGLE_PHOTOS_PICKER_SCOPE in str(token.get("scope") or "").split()


def _photos_response(response: httpx.Response, action: str) -> dict[str, Any]:
    """Provider URLs and response bodies can contain bearer access material."""
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        code = response.status_code
        guidance = {
            400: "The Google Photos request was rejected. Start a new Picker session or reconnect OAuth.",
            401: "Google Photos authorization expired. Reconnect Google Photos OAuth.",
            403: "Google Photos permission or API access is unavailable. Enable Photos Picker API for the OAuth project and reconnect with the Picker permission.",
            404: "This Google Photos Picker session or photo is no longer available. Open a new Picker session.",
            429: "Google Photos is temporarily rate limited. Try again later.",
        }.get(code, "Google Photos is temporarily unavailable. Try again later.")
        raise IntakeError(f"{guidance} ({action}; HTTP {code})") from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise IntakeError(f"Google Photos returned an unreadable response during {action}. Try again later.") from exc
    if not isinstance(payload, dict):
        raise IntakeError(f"Google Photos returned an unexpected response during {action}.")
    return payload


def _photos_network_error(exc: httpx.RequestError) -> IntakeError:
    return IntakeError("Google Photos could not be reached. Check the connection and retry; no request was prepared.")


def _google_photos_access_token(paths: AppPaths) -> tuple[str, dict[str, Any]]:
    config = _google_photos_config(paths.google_photos_config)
    with state_file_lock(config["token_path"].with_suffix(".oauth.lock")):
        token = _read_google_photos_token(config["token_path"])
        if not _photos_scope_granted(token):
            raise IntakeError("Google Photos Picker permission is missing. Connect Google Photos OAuth first.")
        access_token = str(token.get("access_token") or "").strip()
        if access_token and not _token_expired(token):
            return access_token, token
        refresh_token = str(token.get("refresh_token") or "").strip()
        if refresh_token and config["client_id"] and config["client_secret"]:
            try:
                refreshed = _exchange_google_token({
                    "client_id": config["client_id"],
                    "client_secret": config["client_secret"],
                    "refresh_token": refresh_token,
                    "grant_type": "refresh_token",
                })
            except IntakeError:
                raise IntakeError("Google Photos authorization could not be refreshed. Reconnect Google Photos OAuth.") from None
            token.update(refreshed)
            if "refresh_token" not in token:
                token["refresh_token"] = refresh_token
            if not _photos_scope_granted(token):
                raise IntakeError("Google Photos Picker permission is missing. Reconnect Google Photos OAuth.")
            _write_google_photos_token(config["token_path"], token)
            access_token = str(token.get("access_token") or "").strip()
            if access_token:
                return access_token, token
    raise IntakeError("Google Photos Picker is not connected. Connect OAuth first or use selected-photo local import.")


def _token_expired(token: dict[str, Any]) -> bool:
    expires_at = str(token.get("expires_at") or "").strip()
    if not expires_at:
        return True
    try:
        expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc) + timedelta(seconds=60)


def _exchange_google_token(form: dict[str, Any]) -> dict[str, Any]:
    try:
        with httpx.Client(timeout=30) as client:
            response = client.post(GOOGLE_OAUTH_TOKEN_URL, data=form)
            payload = _photos_response(response, "authorization")
    except httpx.RequestError as exc:
        raise _photos_network_error(exc) from exc
    if not str(payload.get("access_token") or "").strip():
        raise IntakeError("Google Photos did not return an access token. Reconnect Google Photos OAuth.")
    output = dict(payload)
    expires_in = int(output.get("expires_in") or 0)
    if expires_in:
        output["expires_at"] = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    return output


def google_photos_status_payload(config_path: Path) -> dict[str, Any]:
    config = _google_photos_config(config_path)
    token_store_present = False
    access_token_present = False
    refresh_token_present = False
    token: dict[str, Any] = {}
    try:
        token_store_present = config["token_path"].exists()
        token = _read_google_photos_token(config["token_path"])
        access_token_present = bool(token.get("access_token"))
        refresh_token_present = bool(token.get("refresh_token"))
    except OSError:
        token_store_present = False
    configured = bool(config["client_id"] and config["client_secret"])
    scope_granted = _photos_scope_granted(token)
    access_token_valid = access_token_present and not _token_expired(token)
    connected = bool(configured and scope_granted and (access_token_valid or refresh_token_present))
    return {
        "provider": "google_photos",
        "scope": GOOGLE_PHOTOS_PICKER_SCOPE,
        "configured": configured,
        "connected": connected,
        "manual_import_ready": True,
        "oauth_picker_ready": connected,
        "connection_verified": False,
        "scope_granted": scope_granted,
        "refresh_needed": bool(connected and not access_token_valid),
        "metadata_capabilities": {
            "capture_timestamp": True,
            "location_from_picker": False,
            "original_file_exif": True,
        },
        "client_id_source": config["client_id_source"],
        "client_secret_configured": bool(config["client_secret"]),
        "client_secret_source": config["client_secret_source"],
        "redirect_uri_source": config["redirect_uri_source"],
        "token_store_configured": True,
        "token_store_present": token_store_present,
        "access_token_present": access_token_present,
        "refresh_token_present": refresh_token_present,
        "token_path_source": config["token_path_source"],
        "message": (
            "Google Photos authorization is saved. Open the Picker to verify access. Picker supplies a capture timestamp; it does not supply location."
            if connected
            else "OAuth Picker is not connected in this standalone app yet; use selected-photo import with local image metadata."
        ),
        "send_allowed": False,
    }


def google_photos_oauth_start(paths: AppPaths) -> dict[str, Any]:
    config = _google_photos_config(paths.google_photos_config)
    if not config["client_id"] or not config["client_secret"]:
        raise IntakeError("Google Photos OAuth needs GOOGLE_PHOTOS_CLIENT_ID and GOOGLE_PHOTOS_CLIENT_SECRET or config/google-photos.local.json.")
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    with state_file_lock(config["token_path"].with_suffix(".oauth.lock")):
        token = _read_google_photos_token(config["token_path"])
        token.update({
            "oauth_state": state,
            "oauth_started_at": datetime.now(timezone.utc).isoformat(),
            "oauth_code_verifier": verifier,
        })
        _write_google_photos_token(config["token_path"], token)
    query = urlencode({
        "client_id": config["client_id"],
        "redirect_uri": config["redirect_uri"],
        "response_type": "code",
        "scope": GOOGLE_PHOTOS_PICKER_SCOPE,
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    return {
        "status": "authorization_ready",
        "authorization_url": f"{GOOGLE_OAUTH_AUTH_URL}?{query}",
        "state": state,
        "scope": GOOGLE_PHOTOS_PICKER_SCOPE,
        "redirect_uri_source": config["redirect_uri_source"],
        "send_allowed": False,
    }


def google_photos_oauth_callback(*, code: str, state: str, paths: AppPaths, error: str = "") -> dict[str, Any]:
    config = _google_photos_config(paths.google_photos_config)
    with state_file_lock(config["token_path"].with_suffix(".oauth.lock")):
        token = _read_google_photos_token(config["token_path"])
        expected_state = str(token.get("oauth_state") or "").strip()
        if not expected_state or not secrets.compare_digest(state.encode("utf-8"), expected_state.encode("utf-8")):
            raise IntakeError("Google Photos OAuth state mismatch. Start the OAuth flow again.")
        try:
            started = datetime.fromisoformat(str(token.get("oauth_started_at") or ""))
            fresh = timedelta(0) <= datetime.now(timezone.utc) - started <= timedelta(minutes=10)
        except (ValueError, TypeError):
            fresh = False
        verifier = token.get("oauth_code_verifier")
        # A callback is single-use, including on denial or failed token exchange.
        # Existing authorization survives so a failed reconnect does not erase it.
        cleaned_token = {key: value for key, value in token.items() if not key.startswith("oauth_")}
        _write_google_photos_token(config["token_path"], cleaned_token)
        if error:
            raise IntakeError("Google Photos authorization was canceled or denied. Reconnect when ready.")
        if not fresh or not verifier:
            raise IntakeError("Google Photos OAuth authorization expired. Start the OAuth flow again.")
        if not code:
            raise IntakeError("Google Photos OAuth callback is missing an authorization code.")
        exchanged = _exchange_google_token({
            "client_id": config["client_id"],
            "client_secret": config["client_secret"],
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": config["redirect_uri"],
            "code_verifier": verifier,
        })
        stored = {
            **exchanged,
            "connected_at": datetime.now(timezone.utc).isoformat(),
            # OAuth permits omission when the granted scope is exactly the request.
            # An explicit empty/different grant still fails the check below.
            "scope": exchanged.get("scope", GOOGLE_PHOTOS_PICKER_SCOPE),
        }
        if not stored.get("refresh_token") and cleaned_token.get("refresh_token"):
            stored["refresh_token"] = cleaned_token["refresh_token"]
        if not _photos_scope_granted(stored):
            raise IntakeError("Google Photos Picker permission was not granted. Reconnect and allow selected-photo access.")
        _write_google_photos_token(config["token_path"], stored)
    return {
        "status": "connected",
        "provider": "google_photos",
        "connected": True,
        "scope": stored["scope"],
        "token_store_present": True,
        "send_allowed": False,
    }


def google_photos_create_picker_session(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    access_token, _token = _google_photos_access_token(paths)
    max_items = int(payload.get("max_items") or 1)
    request_body = {
        "pickingConfig": {
            "maxItemCount": str(max(1, min(max_items, 50))),
        }
    }
    try:
        with httpx.Client(timeout=30) as client:
            response = client.post(
                GOOGLE_PHOTOS_PICKER_SESSIONS_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                json=request_body,
            )
            data = _photos_response(response, "open Picker")
    except httpx.RequestError as exc:
        raise _photos_network_error(exc) from exc
    return {
        "status": "picker_session_created",
        "session_id": data.get("id") or data.get("sessionId") or "",
        "picker_uri": data.get("pickerUri") or data.get("picker_uri") or "",
        "polling_config": data.get("pollingConfig") or {},
        "send_allowed": False,
    }


def _extract_media_items(payload: dict[str, Any]) -> list[dict[str, Any]]:
    items = payload.get("mediaItems") or payload.get("media_items") or payload.get("pickedMediaItems") or []
    return items if isinstance(items, list) else []


def _media_file_info(item: dict[str, Any]) -> dict[str, str]:
    media_file = item.get("mediaFile") or item.get("media_file") or item
    if not isinstance(media_file, dict):
        raise IntakeError("Google Photos returned unreadable photo information. Open a new Picker session.")
    return {
        "id": str(item.get("id") or item.get("mediaItemId") or media_file.get("id") or "google-photo"),
        "filename": str(media_file.get("filename") or media_file.get("fileName") or item.get("filename") or "google-photo.jpg"),
        "mime_type": str(media_file.get("mimeType") or media_file.get("mime_type") or item.get("mimeType") or "image/jpeg"),
        "base_url": str(media_file.get("baseUrl") or media_file.get("base_url") or item.get("baseUrl") or ""),
        "create_time": str(item.get("createTime") or ""),
        "type": str(item.get("type") or ""),
    }


def _photos_session_media(client: httpx.Client, session_id: str, access_token: str) -> tuple[dict[str, Any], list[dict[str, str]]]:
    headers = {"Authorization": f"Bearer {access_token}"}
    # Google rejects mediaItems.list before the picker is complete.
    session = _photos_response(client.get(
        f"{GOOGLE_PHOTOS_PICKER_SESSIONS_URL}/{quote(session_id, safe='')}", headers=headers,
    ), "check selection")
    if session.get("mediaItemsSet") is not True:
        return session, []
    items: list[dict[str, str]] = []
    page_token = ""
    seen_tokens: set[str] = set()
    for _ in range(10):
        params = {"sessionId": session_id, "pageSize": 100}
        if page_token:
            params["pageToken"] = page_token
        payload = _photos_response(client.get(
            GOOGLE_PHOTOS_PICKER_MEDIA_URL, headers=headers, params=params,
        ), "read selection")
        items.extend(_media_file_info(item) for item in _extract_media_items(payload) if isinstance(item, dict))
        page_token = str(payload.get("nextPageToken") or "")
        if not page_token:
            return session, items
        if page_token in seen_tokens:
            break
        seen_tokens.add(page_token)
    raise IntakeError("Google Photos returned an incomplete selection. Open a new Picker session and choose one image.")


def _photos_download_url(base_url: str) -> str:
    parsed = urlparse(base_url)
    hostname = parsed.hostname or ""
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443)
            or not (hostname == "googleusercontent.com" or hostname.endswith(".googleusercontent.com"))):
        raise IntakeError("Google Photos returned an unexpected download address. Open a new Picker session.")
    return base_url if base_url.endswith("=d") else f"{base_url}=d"


def google_photos_list_session_media(session_id: str, paths: AppPaths) -> dict[str, Any]:
    access_token, _token = _google_photos_access_token(paths)
    safe_session_id = str(session_id or "").strip()
    if not safe_session_id:
        raise IntakeError("Google Photos Picker session ID is required.")
    try:
        with httpx.Client(timeout=30) as client:
            session, items = _photos_session_media(client, safe_session_id, access_token)
    except httpx.RequestError as exc:
        raise _photos_network_error(exc) from exc
    return {
        "status": "media_items_ready" if items else "waiting_for_selection",
        "session_id": safe_session_id,
        "media_items_set": session.get("mediaItemsSet") is True,
        "polling_config": session.get("pollingConfig") or {},
        "selected_count": len(items),
        "items": [
            {"id": item["id"], "filename": item["filename"], "mime_type": item["mime_type"], "create_time": item["create_time"]}
            for item in items
        ],
        "send_allowed": False,
    }


def google_photos_import_selected(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    access_token, _token = _google_photos_access_token(paths)
    session_id = str(payload.get("session_id") or "").strip()
    if not session_id:
        raise IntakeError("Google Photos Picker session ID is required.")
    try:
        with httpx.Client(timeout=30) as client:
            _session, items = _photos_session_media(client, session_id, access_token)
            if not items:
                raise IntakeError("No selected Google Photos image is available yet. Finish selection in the Picker, then check again.")
            if len(items) != 1:
                raise IntakeError("Choose exactly one Google Photos image per source import. Open a new Picker session; no image was imported.")
            selected = items[0]
            if selected["type"] == "VIDEO" or not selected["mime_type"].startswith("image/"):
                raise IntakeError("The selected Google Photos item is not an image. Choose a photo of the source document.")
            if not selected["base_url"]:
                raise IntakeError("Selected Google Photos image does not include a downloadable base URL.")
            download_url = _photos_download_url(selected["base_url"])
            # Bound the download before buffering it; photo uploads use the same limit.
            with client.stream("GET", download_url, headers={"Authorization": f"Bearer {access_token}"}) as response:
                if response.status_code >= 400:
                    _photos_response(response, "download photo")
                if response.is_redirect:
                    raise IntakeError("Google Photos redirected the download unexpectedly. Open a new Picker session.")
                content_type = response.headers.get("content-type") or selected["mime_type"]
                content_parts: list[bytes] = []
                total = 0
                for chunk in response.iter_bytes():
                    total += len(chunk)
                    if total > MAX_SOURCE_UPLOAD_BYTES:
                        raise IntakeError("The selected Google Photos image exceeds the 25 MiB upload limit.")
                    content_parts.append(chunk)
                content = b"".join(content_parts)
    except httpx.RequestError as exc:
        raise _photos_network_error(exc) from exc

    visible_text = "\n".join(
        part
        for part in [
            selected["filename"],
            str(payload.get("visible_metadata_text") or "").strip(),
        ]
        if part
    )
    result = recover_source_upload(
        filename=selected["filename"],
        content_type=content_type,
        content=content,
        source_kind="photo",
        profile_name=str(payload.get("profile") or ""),
        personal_profile_id=str(payload.get("personal_profile_id") or ""),
        visible_text=visible_text,
        ai_recovery_mode=str(payload.get("ai_recovery") or "auto"),
        provider_metadata={"google_photos_create_time": selected["create_time"], "google_photos_filename": selected["filename"]},
        paths=paths,
    )
    result["google_photos"] = {
        "session_id": session_id,
        "selected_count": len(items),
        "imported_filename": selected["filename"],
        "imported_mime_type": selected["mime_type"],
    }
    result["send_allowed"] = False
    return result


def sha256_hex(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def parse_exif_date(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    for pattern in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19], pattern).date().isoformat()
        except ValueError:
            continue
    return ""


def extract_first_date(text: str, *, source_kind: str = "") -> str:
    """Compatibility entry point for contextual, mixed-format date parsing."""
    return service_date_evidence(text, source_kind=source_kind, reference_date=app_current_date()).value


def extract_visible_metadata_date(text: str) -> str:
    compact = COMPACT_DATE_RE.search(text or "")
    if compact:
        year, month, day = compact.groups()
        try:
            return datetime(int(year), int(month), int(day)).date().isoformat()
        except ValueError:
            return ""
    month_match = VISIBLE_MONTH_DATE_RE.search(text or "")
    if not month_match:
        return ""
    month_name, day, year = month_match.groups()
    month = VISIBLE_MONTHS.get(fold_match_text(month_name))
    if not month:
        return ""
    try:
        today = datetime.strptime(app_current_date(), "%Y-%m-%d").date()
    except ValueError:
        today = datetime.now().date()
    inferred_year = int(year) if year else today.year
    try:
        candidate = datetime(inferred_year, int(month), int(day)).date()
    except ValueError:
        return ""
    if not year and (candidate - today).days > 14:
        try:
            candidate = datetime(inferred_year - 1, int(month), int(day)).date()
        except ValueError:
            return ""
    return candidate.isoformat()


def extract_candidate_fields(text: str, paths: AppPaths, *, source_kind: str = "") -> dict[str, Any]:
    fields: dict[str, Any] = {}
    source_text = text or ""
    case_match = CASE_NUMBER_RE.search(source_text)
    if case_match:
        raw_case = case_match.group(1).strip().rstrip(".").upper()
        fields["raw_case_number"] = raw_case
        fields["source_case_number"] = raw_case
        fields["case_number"] = normalize_case_number(raw_case)

    date_evidence = service_date_evidence(source_text, source_kind=source_kind, reference_date=app_current_date())
    if date_evidence.future_appointment_dates and not date_evidence.value:
        fields["future_appointment_dates"] = list(date_evidence.future_appointment_dates)
    service_date = date_evidence.value
    if service_date:
        fields["service_date"] = service_date
        fields["service_date_source"] = "document_text"

    source_emails = {email.lower() for email in EMAIL_RE.findall(source_text)}
    matched_court_record: dict[str, Any] | None = None
    if len(source_emails) == 1:
        single_email = next(iter(source_emails))
        fields["recipient_email"] = single_email
        if resolve_json_path(paths.court_emails).exists():
            try:
                court_records = read_json_list(paths.court_emails)
                email_matches = [
                    record for record in court_records
                    if isinstance(record, dict)
                    and str(record.get("email") or "").strip().lower() == single_email
                    and str(record.get("name") or "").strip()
                ]
                if len(email_matches) == 1:
                    matched_court_record = email_matches[0]
            except (IntakeError, OSError, ValueError):
                matched_court_record = None

    place_fields, _warning = _source_place_fields(source_text, paths)
    explicit_places = explicit_service_places(source_text)
    mp_place = ministerio_publico_venue_evidence(source_text).place if not explicit_places else ''
    # A bare city in a police district header must not replace a physical host
    # or its travel destination supplied by a profile or source.
    matched_place = str(place_fields.get('service_place') or '').strip()
    destination = str(place_fields.get('transport_destination') or '').strip()
    if (source_kind == 'photo' and not explicit_places and matched_place
            and fold_match_text(matched_place) == fold_match_text(destination)):
        place_fields.pop('service_place', None)
        place_fields.pop('transport_destination', None)
        place_fields.pop('km_one_way', None)
    if source_kind == 'photo' and not explicit_places:
        stations = re.findall(r'^\s*((?:Esquadra|Posto(?: Territorial)?)(?: da (?:PSP|GNR))? de [^\n]+)',
                              source_text, re.IGNORECASE | re.MULTILINE)
        stations = {fold_match_text(value.strip().rstrip('.')): value.strip().rstrip('.') for value in stations}
        if len(stations) == 1:
            host = next(iter(stations.values()))
            # Re-match travel against the actual station, never a district or
            # issuer elsewhere in the document. Unknown hosts need a distance.
            host_travel, _ = _source_place_fields(host, paths)
            place_fields.pop('transport_destination', None)
            place_fields.pop('km_one_way', None)
            for key in ('transport_destination', 'km_one_way'):
                if key in host_travel:
                    place_fields[key] = host_travel[key]
            entity = 'Polícia Judiciária' if source_mentions_pj_context({'source_text': source_text}) else host
            place_fields.update(service_place=host, service_entity=entity,
                                service_entity_type=classify_entity_type(entity), entities_differ=True,
                                source_station_place=host,
                                service_place_phrase=build_service_place_clause(
                                    {'service_place': host, 'source_text': source_text}, entity))
    if mp_place and not place_fields.get('source_station_place'):
        place_fields.update(service_place=mp_place, service_entity=mp_place,
                            service_entity_type='ministerio_publico', source_mp_place=mp_place,
                            service_place_phrase=build_service_place_clause({'service_place': mp_place}, mp_place))
        place_fields.pop('transport_destination', None)
        place_fields.pop('km_one_way', None)
    if matched_court_record:
        payer_name = str(matched_court_record["name"]).strip()
        payer_type = classify_entity_type(payer_name)
        folded_source = fold_match_text(source_text)
        aliases = [
            fold_match_text(str(alias or ""))
            for alias in (matched_court_record.get("payment_entity_aliases") or [])
            if str(alias or "").strip()
        ]
        city_hint = fold_match_text(str(matched_court_record.get("city") or matched_court_record.get("locality") or ""))
        if not city_hint:
            tail_city = re.search(r"\bde\s+([a-z0-9][a-z0-9 -]{2,})$", fold_match_text(payer_name))
            city_hint = tail_city.group(1).strip() if tail_city else ""
        city_words = [tok for tok in city_hint.split() if len(tok) >= 3 and tok not in {"sul", "norte"}]
        source_has_judicial_kw = bool(
            re.search(r"\b(?:tribunal|juizo|comarca|ministerio publico|procuradoria|diap)\b", folded_source)
        )
        source_corroborates_court = bool(
            fold_match_text(payer_name) in folded_source
            or any(alias and alias in folded_source for alias in aliases)
            or (
                source_has_judicial_kw
                and city_hint
                and (
                    re.search(r"(?<!\w)" + re.escape(city_hint) + r"(?!\w)", folded_source)
                    or (len(city_words) > 1 and any(re.search(r"(?<!\w)" + re.escape(w) + r"(?!\w)", folded_source) for w in city_words))
                )
            )
        )
        noncourt_place_found = str(place_fields.get("service_entity_type") or "").strip().casefold() in {"gnr", "psp", "police", "other"}
        if payer_type in {"court", "ministerio_publico"} and source_corroborates_court and not noncourt_place_found:
            fields["payment_entity"] = payer_name
            fields["addressee"] = _default_addressee(payer_name)
            fields["court_email"] = fields["recipient_email"]
            if str(matched_court_record.get("key") or "").strip():
                fields["court_email_key"] = str(matched_court_record["key"]).strip()
            bare_city_only = bool(
                place_fields.get("service_place")
                and fold_match_text(str(place_fields.get("service_place") or "")) == fold_match_text(str(place_fields.get("transport_destination") or ""))
            )
            if (source_kind != "photo" and not explicit_places and not mp_place
                    and (not place_fields.get("service_place") or bare_city_only)
                    and not place_fields.get("source_station_place")):
                court_dest_fields, _court_warn = _source_place_fields(payer_name, paths)
                place_fields.update(
                    service_place=payer_name,
                    service_entity=payer_name,
                    service_entity_type=payer_type,
                    source_directory_court_venue=True,
                    service_place_phrase=build_service_place_clause(
                        {"service_place": payer_name, "source_text": source_text}, payer_name),
                )
                if court_dest_fields.get("transport_destination"):
                    place_fields["transport_destination"] = court_dest_fields["transport_destination"]
                else:
                    place_fields.setdefault("transport_destination", payer_name)
                if court_dest_fields.get("km_one_way") not in (None, ""):
                    place_fields["km_one_way"] = court_dest_fields["km_one_way"]
    if explicit_places or place_fields.get('source_station_place') or mp_place:
        host = str(place_fields.get('service_place') or '').strip()
        if host:
            # A printed venue replaces the automatic profile's dependent
            # wording and route for PDFs too. Otherwise the review can display
            # the correct venue while its PDF still names the old building.
            entity = str(place_fields.get('service_entity') or host)
            place_fields['service_place_phrase'] = build_service_place_clause(
                {'service_place': host, 'source_text': source_text}, entity)
            place_fields.setdefault('transport_destination', host)
            place_fields['source_transport_host'] = host
    fields.update(place_fields)
    return fields


def _source_place_fields(text: str, paths: AppPaths) -> tuple[dict[str, Any], str]:
    explicit_places = explicit_service_places(text)
    if len(explicit_places) > 1:
        return {}, "Several physical service places appear in the source. Confirm the service building/city and travel destination before PDF creation."
    destinations: list[dict[str, Any]] = []
    if resolve_json_path(paths.known_destinations).exists():
        try:
            loaded = load_known_destinations(paths)
            destinations = loaded if isinstance(loaded, list) else []
        except (IntakeError, json.JSONDecodeError):
            pass
    location_text = explicit_places[0] if explicit_places else text
    normalized_text = fold_match_text(location_text)
    matches: list[tuple[dict[str, Any], str]] = []
    for destination in destinations:
        examples = [*(destination.get("institution_examples") or []), destination.get("destination", "")]
        matched = next((str(example) for example in examples if example and re.search(r"(?<!\w)" + re.escape(fold_match_text(str(example))) + r"(?!\w)", normalized_text)), "")
        if matched:
            matches.append((destination, matched))
    if len(matches) > 1:
        return {}, "Several destination cities appear without one clear service location. Confirm the service building/city and travel destination before PDF creation."
    fields: dict[str, Any] = {}
    if explicit_places:
        fields["service_place"] = explicit_places[0]
        if source_mentions_pj_context({"source_text": text}):
            fields.update(service_entity="Polícia Judiciária", service_entity_type="police", entities_differ=True)
        else:
            entity_type = classify_entity_type(explicit_places[0])
            fields.update(service_entity=explicit_places[0], service_entity_type=entity_type)
            if entity_type in {"gnr", "psp", "police", "other"}:
                fields["entities_differ"] = True
    if matches:
        destination, matched = matches[0]
        fields.setdefault("service_place", matched)
        fields["transport_destination"] = str(destination.get("destination") or matched)
        if destination.get("km_one_way") not in (None, ""):
            fields["km_one_way"] = destination["km_one_way"]
    return fields, ""


def _source_rule_warnings(text: str, paths: AppPaths, *, source_kind: str = "") -> list[str]:
    date_warning = service_date_evidence(text, source_kind=source_kind, reference_date=app_current_date()).warning
    _fields, place_warning = _source_place_fields(text, paths)
    return [warning for warning in (date_warning, place_warning) if warning]


def _ai_recovery_text(ai_recovery: dict[str, Any]) -> str:
    if not isinstance(ai_recovery, dict):
        return ""
    parts: list[str] = [str(ai_recovery.get("raw_visible_text") or "")]
    fields = ai_recovery.get("fields")
    if isinstance(fields, dict):
        parts.extend(str(value) for value in fields.values() if value not in (None, ""))
    # Diagnostics and translation warnings are not affirmative source facts.
    # For example, 'no service date in the document' must not create a physical
    # service place named 'documento'. They remain visible in source review.
    return combine_text_parts(*parts)


def _profile_signal_decision(evidence_text: str, *, source_text: str = '') -> dict[str, Any]:
    text = fold_match_text(evidence_text)
    actual_places = explicit_service_places(evidence_text)
    explicit_places_present = bool(actual_places)
    if not actual_places and source_text:
        # A named station heading is more specific than its command/district
        # cities. Read only visible source lines, not AI field suggestions.
        stations = re.findall(r'^\s*((?:Esquadra|Posto(?: Territorial)?)(?: da (?:PSP|GNR))? de [^\n]+)',
                              source_text, re.IGNORECASE | re.MULTILINE)
        actual_places = list({fold_match_text(place.strip().rstrip('.')): place.strip().rstrip('.')
                              for place in stations}.values())
    if len(actual_places) > 1:
        return {"profile_key": "", "confidence": "low", "reason": "Several physical service places need confirmation; no service-profile defaults were applied.", "signals": [], "allow_fallback": False}
    place_text = fold_match_text(actual_places[0]) if actual_places else text
    signals: list[str] = []

    def has_any(*needles: str) -> bool:
        matched = [needle for needle in needles if fold_match_text(needle) in text]
        signals.extend(matched)
        return bool(matched)

    has_pj = has_any("policia judiciaria", "diretoria do sul", "inspetor", "inspector")
    has_gnr = has_any("guarda nacional republicana", "gnr", "posto territorial", "posto da gnr", "destacamento")
    has_trabalho = has_any("tribunal do trabalho", "juizo do trabalho", "juízo do trabalho", "litigios laborais", "litígios laborais")
    has_medico = has_any("gabinete medico-legal", "gabinete médico-legal", "hospital", "medicina legal", "pericia medico", "perícia médico")
    has_ferreira = has_any("ferreira do alentejo", "gafal")
    def at_service_place(*needles: str) -> bool:
        return any(re.search(r"(?<!\w)" + re.escape(fold_match_text(needle)) + r"(?!\w)", place_text) for needle in needles)

    has_beja = at_service_place("beja", "jafar")
    has_serpa = at_service_place("serpa", "gdsrp")
    has_beringel = at_service_place("beringel", "berinjel", "gcbja")
    has_cuba = at_service_place("cuba", "gacub")
    has_ferreira = at_service_place("ferreira do alentejo", "gafal")
    if not actual_places and sum((has_beja, has_serpa, has_beringel, has_cuba, has_ferreira)) > 1:
        return {"profile_key": "", "confidence": "low", "reason": "Several cities appear without one clear service location. Confirm the service building/city before applying profile defaults.", "signals": signals, "allow_fallback": False}

    if has_pj and has_medico and has_beja:
        return {"profile_key": "pj_medico_legal_beja", "confidence": "high", "reason": "Polícia Judiciária evidence mentions a medical-legal/hospital service.", "signals": signals}
    if has_pj and has_gnr and has_ferreira:
        return {"profile_key": "pj_gnr_ferreira", "confidence": "high", "reason": "Polícia Judiciária evidence mentions the GNR host building in Ferreira do Alentejo.", "signals": signals}
    if has_pj and has_gnr and has_beja:
        return {"profile_key": "pj_gnr_beja", "confidence": "high", "reason": "Polícia Judiciária evidence mentions the GNR host building in Beja.", "signals": signals}
    if has_trabalho:
        beja_labour = re.search(r"\b(?:tribunal|juizo)\s+(?:do|de)\s+trabalho\s+(?:de|em)\s+beja\b", text)
        if beja_labour:
            return {"profile_key": "beja_trabalho", "confidence": "high", "reason": "Evidence names the Tribunal/Juízo do Trabalho de Beja.", "signals": signals}
        return {"profile_key": "", "confidence": "low", "reason": "The labour court is outside the known Beja pattern or its city is missing. Choose the correct payment/service profile; no locality-specific defaults were applied.", "signals": signals, "allow_fallback": False}
    if has_gnr and has_beringel:
        return {"profile_key": "gnr_beringel_beja_mp", "confidence": "high", "reason": "GNR evidence mentions Beringel, which uses Beja Ministério Público payment.", "signals": signals}
    if has_gnr and has_ferreira:
        return {"profile_key": "gnr_ferreira_falentejo", "confidence": "high", "reason": "GNR evidence mentions Ferreira do Alentejo without Polícia Judiciária context.", "signals": signals}
    if has_gnr and has_serpa:
        return {"profile_key": "gnr_serpa_judicial", "confidence": "high", "reason": "GNR evidence mentions Serpa.", "signals": signals}
    if has_gnr and has_cuba:
        return {"profile_key": "gnr_cuba", "confidence": "high", "reason": "GNR evidence mentions Cuba.", "signals": signals}
    if has_pj or explicit_places_present:
        return {"profile_key": "", "confidence": "low", "reason": "The physical service location does not match a known service/payment pattern. Confirm the payment entity and recipient; no profile defaults were applied.", "signals": signals, "allow_fallback": False}
    return {"profile_key": "", "confidence": "low", "reason": "No confident service-profile match was found.", "signals": signals}


def choose_service_profile(
    *,
    requested_profile: str,
    extracted_text: str,
    ai_recovery: dict[str, Any],
    profiles: dict[str, Any],
) -> dict[str, Any]:
    if not profiles:
        raise IntakeError("No service profiles are available. Add a service profile in References before uploading or reviewing a source.")
    requested = str(requested_profile or "").strip()
    evidence_text = combine_text_parts(extracted_text, _ai_recovery_text(ai_recovery))
    suggestion = _profile_signal_decision(evidence_text, source_text=combine_text_parts(
        extracted_text, str(ai_recovery.get('raw_visible_text') or '')))
    suggested_key = str(suggestion.get("profile_key") or "").strip()
    suggested_is_available = suggested_key in profiles
    requested_is_auto = requested.casefold() in AUTO_PROFILE_VALUES

    if requested and not requested_is_auto:
        return {
            "mode": "explicit_profile",
            "profile_key": requested,
            "requested_profile": requested,
            "suggested_profile_key": suggested_key if suggested_is_available else "",
            "confidence": suggestion.get("confidence", "low"),
            "reason": "User-selected profile kept; automatic profile selection did not override it.",
            "suggestion_reason": suggestion.get("reason", ""),
            "signals": suggestion.get("signals", []),
            "auto_applied": False,
        }

    if suggested_is_available and suggestion.get("confidence") == "high":
        return {
            "mode": "auto_applied",
            "profile_key": suggested_key,
            "requested_profile": requested,
            "suggested_profile_key": suggested_key,
            "confidence": "high",
            "reason": suggestion.get("reason", ""),
            "signals": suggestion.get("signals", []),
            "auto_applied": True,
        }

    allow_fallback = suggestion.get("allow_fallback", True)
    fallback_key = "court_mp_generic" if allow_fallback and "court_mp_generic" in profiles else ""
    fallback_reason = str(suggestion.get("reason") or "No confident service-profile match was found.")
    if allow_fallback and not fallback_key and len(profiles) == 1:
        fallback_key = next(iter(profiles))
        fallback_reason += f" Only available service profile {fallback_key!r} was used as a fallback; review its payment entity and recipient before preparing."
    elif allow_fallback and not fallback_key:
        fallback_reason += " Several service profiles are available; choose one explicitly or answer the missing payment and service questions. No profile defaults were applied."

    return {
        "mode": "auto_fallback",
        "profile_key": fallback_key,
        "requested_profile": requested,
        "suggested_profile_key": suggested_key if suggested_is_available else "",
        "confidence": "low",
        "reason": fallback_reason,
        "signals": suggestion.get("signals", []),
        "auto_applied": False,
    }


def _capture_city_gnr_profile(profile_decision: dict[str, Any], *, source_text: str,
                              digest: str, metadata: dict[str, Any], ai_recovery: dict[str, Any],
                              preferences: dict[str, Any], profiles: dict[str, Any],
                              directory: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Corroborate an existing city-specific GNR profile, never invent routing."""
    if profile_decision.get('mode') != 'auto_fallback':
        return profile_decision, {}
    fields = ai_recovery.get('fields') or {}
    probe = {'source_kind': 'photo', 'source_sha256': digest, 'source_text': source_text,
             'service_place': fields.get('service_place', ''),
             'service_place_phrase': fields.get('service_place_phrase', '')}
    apply_photo_defaults(probe, preferences={**preferences, 'capture_date_is_service_date': False,
        'missing_venue_is_city_court': False}, metadata=metadata,
        ai_recovery=copy.deepcopy(ai_recovery), directory=directory)
    proof = probe.get('source_location_evidence') or {}
    city = str(proof.get('city') or '')
    if preferences.get('photo_city_court') is True:
        routing = (probe.get('photo_defaults_applied') or {}).get('routing_status')
        mapping = preferences.get('city_courts') or {}
        configured_city = isinstance(mapping, dict) and any(
            fold_match_text(str(label)) == fold_match_text(city) for label in mapping)
        known_city_court = any(classify_entity_type(str(row.get('name') or '')) == 'court' and (
            fold_match_text(str(row.get('city') or row.get('locality') or '')) == fold_match_text(city)
            or fold_match_text(str(row.get('name') or '')).endswith(' de ' + fold_match_text(city)))
            for row in directory)
        if routing != 'missing_court' or configured_city or known_city_court:
            # Missing, malformed or conflicting details of a configured court
            # need review; only a genuinely absent city contact uses the saved
            # Beringel exception.
            return profile_decision, {}
    # A command/district city alone cannot choose another city's payer. Require
    # the own source's postal locality to agree with actual capture metadata.
    if (proof.get('source') != 'gnr_capture_city_default' or not city
            or not re.search(r'\b\d{4}-\d{3}\s+' + re.escape(fold_match_text(city)) + r'(?!\w)',
                             fold_match_text('\n'.join(proof.get('matched_source_phrases') or [])))):
        return profile_decision, {}
    suggestion = _profile_signal_decision('Guarda Nacional Republicana\nLocal da diligência: ' + probe['service_place'])
    key = str(suggestion.get('profile_key') or '')
    defaults = (profiles.get(key) or {}).get('defaults') or {}
    if (key != 'gnr_beringel_beja_mp' or suggestion.get('confidence') != 'high'
            or defaults.get('service_entity_type') != 'gnr'
            or fold_match_text(str((defaults.get('transport') or {}).get('destination') or '')) != fold_match_text(city)):
        return profile_decision, {}
    return {**profile_decision, 'mode': 'auto_applied', 'profile_key': key,
            'suggested_profile_key': key, 'confidence': 'high', 'auto_applied': True,
            'reason': 'Your GNR capture-city default and the source postal locality agree with this saved service/payment profile.',
            'signals': [city, 'GNR capture-city default', 'matching source postal locality'],
            'capture_city_default': True}, probe


def slug_token(value: Any) -> str:
    text = fold_match_text(value)
    text = re.sub(r"[^a-z0-9]+", "_", text).strip("_")
    return text


def _profile_locality(candidate: dict[str, Any]) -> str:
    ai_locality = _first_ai_field(candidate.get("ai_recovery") or {}, "locality", "city")
    if ai_locality:
        return ai_locality
    place = str(candidate.get("service_place") or "").strip()
    replacements = [
        r"^posto\s+territorial\s+(?:da\s+)?(?:gnr\s+)?(?:de|do|da)\s+",
        r"^posto\s+da\s+gnr\s+(?:de|do|da)\s+",
        r"^esquadra\s+(?:da\s+)?psp\s+(?:de|do|da)\s+",
        r"^tribunal\s+(?:judicial\s+)?(?:de|do|da)\s+",
    ]
    folded = fold_match_text(place)
    for pattern in replacements:
        cleaned = re.sub(pattern, "", folded).strip()
        if cleaned != folded and cleaned:
            return cleaned.title()
    return place


def _payment_suffix(payment_entity: str, recipient_email: str) -> str:
    payment = fold_match_text(payment_entity)
    recipient = fold_match_text(recipient_email)
    if "ministerio publico de beja" in payment or recipient.startswith("beja.ministeriopublico"):
        return "beja_mp"
    if "trabalho" in payment or "trabalho" in recipient:
        return "beja_trabalho"
    if "serpa" in payment or recipient.startswith("serpa."):
        return "serpa_judicial"
    if "ferreira do alentejo" in payment or recipient.startswith("falentejo."):
        return "falentejo_judicial"
    if "cuba" in payment or recipient.startswith("cuba."):
        return "cuba_judicial"
    token = slug_token(payment_entity or recipient_email)
    return token or "payment_pending"


def _default_addressee(payment_entity: str) -> str:
    entity = str(payment_entity or "").strip()
    if not entity:
        return ""
    if re.search(r'\b(?:procurador|procuradora|juiz|juiza)\b', fold_match_text(entity)):
        return entity
    if classify_entity_type(entity) == 'court':
        return f"Exmo. Sr. Juiz de Direito\n{entity}"
    return f"Exmo. Sr. Procurador da República\n{entity}"


_NON_CITY_TAIL_TOKENS = frozenset({
    "republica", "direito", "office", "court", "justica", "policia", "investigacao",
    "publico", "trabalho", "familia", "menores", "comercio", "instrucao",
})


def _clean_locality_candidate(raw: str) -> str:
    cleaned = " ".join(str(raw or "").strip(" .,:;-").split())
    if not cleaned:
        return ""
    folded = fold_match_text(cleaned)
    if re.search(r"\b(?:example|fictional)\b", folded):
        return ""
    if folded in _NON_CITY_TAIL_TOKENS:
        return ""
    if any(tok in _NON_CITY_TAIL_TOKENS for tok in folded.split()[-1:]):
        return ""
    return cleaned


def _extract_locality_hint(intake: Mapping[str, Any], raw_entity: str = "") -> str:
    """Extract the most specific non-synthetic locality hint from an entity or intake."""
    for candidate_source in (str(raw_entity or ""), str(intake.get("service_place") or "")):
        if not candidate_source.strip():
            continue
        match = re.search(r"\b(?:de|da|do|of|in)\s+([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ' -]{1,60})\s*$", candidate_source, re.IGNORECASE)
        if match:
            loc = _clean_locality_candidate(match.group(1))
            if loc:
                return loc
    transport = intake.get("transport") if isinstance(intake.get("transport"), Mapping) else {}
    for direct in (intake.get("photo_capture_city"), transport.get("destination")):
        loc = _clean_locality_candidate(str(direct or ""))
        if loc:
            return loc
    place = str(intake.get("service_place") or "").strip()
    if place and classify_entity_type(place) == "other":
        place_loc = _clean_locality_candidate(place)
        if place_loc and not re.search(r"\b(?:posto|esquadra|destacamento|hospital|gabinete|instituto|policia|gnr|psp)\b", fold_match_text(place_loc)):
            return place_loc
    return ""


def _normalize_portuguese_payment_entity(
    value: str,
    *,
    intake: Mapping[str, Any] | None = None,
    court_records: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Normalize English/conversational MP or court names and match official directory records."""
    raw = " ".join(str(value or "").split()).strip()
    if not raw:
        return "", None
    folded_raw = fold_match_text(raw)
    if re.search(r"\b(?:example|fictional)\b", folded_raw):
        return raw, None

    normalized = raw
    mp_english = re.match(
        r"^(?:the\s+)?(?:public\s+prosecutor(?:'s)?\s+office|prosecutor(?:'s)?\s+office|"
        r"public\s+prosecution\s+office|mp\s+office|minist[eé]rio\s+p[uú]blico\s+office)"
        r"(?:\s+(?:of|in|de|da|do)\s+(.+))?$",
        normalized,
        re.IGNORECASE,
    )
    if mp_english:
        city_tail = _clean_locality_candidate(mp_english.group(1) or "")
        normalized = f"Ministério Público de {city_tail}" if city_tail else "Ministério Público"
    else:
        if re.search(r"\b(?:minist[eé]rio\s+p[uú]blico|procuradoria|diap|tribunal|ju[ií]zo)\b", normalized, re.IGNORECASE):
            normalized = re.sub(r"\s+\boffice\b\.?$", "", normalized, flags=re.IGNORECASE).strip()
            normalized = re.sub(
                r"\b(?:of|in)\s+([A-Za-zÀ-ÿ][A-Za-zÀ-ÿ' -]{1,60})\s*$",
                lambda m: f"de {_clean_locality_candidate(m.group(1)) or m.group(1).strip()}",
                normalized,
                flags=re.IGNORECASE,
            )

    folded_norm = fold_match_text(normalized)
    records = [r for r in (court_records or []) if isinstance(r, dict)]
    for record in records:
        rec_name = str(record.get("name") or "").strip()
        if not rec_name:
            continue
        aliases = [fold_match_text(str(a or "")) for a in (record.get("payment_entity_aliases") or []) if str(a or "").strip()]
        if folded_norm == fold_match_text(rec_name) or folded_norm in aliases:
            return rec_name, record

    entity_type = classify_entity_type(normalized)
    locality = _extract_locality_hint(intake or {}, normalized)
    if records and entity_type in {"ministerio_publico", "court"} and locality:
        loc_fold = fold_match_text(locality)
        matches: list[dict[str, Any]] = []
        for record in records:
            rec_name = str(record.get("name") or "").strip()
            if not rec_name or classify_entity_type(rec_name) != entity_type:
                continue
            rec_city = fold_match_text(str(record.get("city") or record.get("locality") or ""))
            rec_name_fold = fold_match_text(rec_name)
            rec_email_prefix = fold_match_text(str(record.get("email") or "").split("@", 1)[0].split(".", 1)[0])
            if (
                (rec_city and loc_fold == rec_city)
                or re.search(rf"(?<!\w){re.escape(loc_fold)}(?!\w)", rec_name_fold)
                or (len(loc_fold) >= 3 and rec_email_prefix == loc_fold)
            ):
                matches.append(record)
        if len(matches) == 1:
            return str(matches[0].get("name") or normalized).strip(), matches[0]

    if entity_type == "ministerio_publico" and folded_norm in {
        "ministerio publico",
        "servicos do ministerio publico",
        "procuradoria da republica",
    } and locality:
        return f"Ministério Público de {locality}", None

    return normalized, None


def _sync_venue_fields_on_edit(
    intake: dict[str, Any],
    *,
    field: str,
    old_place: str,
    old_entity: str,
    new_value: str,
) -> None:
    """Keep dependent service venue and `service_place_phrase` coherent after edits."""
    cleaned = str(new_value or "").strip()
    if not cleaned:
        return
    old_place_clean = str(old_place or "").strip()
    old_entity_clean = str(old_entity or "").strip()
    old_place_fold = fold_match_text(old_place_clean)
    old_entity_fold = fold_match_text(old_entity_clean)
    new_fold = fold_match_text(cleaned)
    existing_phrase = str(intake.get("service_place_phrase") or "").strip()
    phrase_fold = fold_match_text(existing_phrase)
    stale_phrase = (
        not existing_phrase
        or (bool(old_place_fold) and old_place_fold in phrase_fold)
        or (bool(old_entity_fold) and old_entity_fold in phrase_fold)
        or phrase_fold.startswith("em diligencia realizada ")
    )

    if field == "service_place":
        intake["service_place"] = cleaned
        if source_mentions_pj_context(intake):
            entity = "Polícia Judiciária"
            intake["service_entity"] = entity
        elif not old_entity_clean or old_entity_fold == old_place_fold:
            entity = cleaned
            intake["service_entity"] = cleaned
        else:
            entity = str(intake.get("service_entity") or cleaned).strip()
        entity_type = classify_entity_type(entity)
        payment_type = classify_entity_type(str(intake.get("payment_entity") or ""))
        intake["service_entity_type"] = entity_type
        intake["entities_differ"] = (
            fold_match_text(entity) != fold_match_text(str(intake.get("payment_entity") or ""))
        ) and (
            entity_type not in {"court", "ministerio_publico"}
            or (entity_type == "ministerio_publico" and payment_type == "court")
        )
        if existing_phrase and stale_phrase:
            intake["service_place_phrase"] = ""
        return

    if field == "service_entity":
        intake["service_entity"] = cleaned
        if not old_place_clean or old_place_fold == old_entity_fold:
            intake["service_place"] = cleaned
        entity_type = classify_entity_type(cleaned)
        payment_type = classify_entity_type(str(intake.get("payment_entity") or ""))
        intake["service_entity_type"] = entity_type
        intake["entities_differ"] = (
            new_fold != fold_match_text(str(intake.get("payment_entity") or ""))
        ) and (
            entity_type not in {"court", "ministerio_publico"}
            or (entity_type == "ministerio_publico" and payment_type == "court")
        )
        if existing_phrase and stale_phrase:
            intake["service_place_phrase"] = ""


def build_profile_proposal(candidate: dict[str, Any], profile_decision: dict[str, Any], profiles: dict[str, Any]) -> dict[str, Any]:
    if profile_decision.get("auto_applied"):
        return {
            "status": "not_needed",
            "reason": "A known service profile was auto-applied.",
            "send_allowed": False,
        }
    if profile_decision.get("mode") == "explicit_profile":
        return {
            "status": "not_needed",
            "reason": "A user-selected service profile is already in use.",
            "send_allowed": False,
        }

    service_place = str(candidate.get("service_place") or "").strip()
    service_entity_type = str(candidate.get("service_entity_type") or "").strip() or "other"
    payment_entity = str(candidate.get("payment_entity") or "").strip()
    recipient_email = str(candidate.get("recipient_email") or "").strip().lower()
    service_entity = str(candidate.get("service_entity") or "").strip()
    locality = _profile_locality(candidate).strip()
    ai_recovery = candidate.get("ai_recovery") or {}
    ai_km = _first_ai_field(ai_recovery, "km_one_way", "transport_km_one_way", "one_way_km")
    existing_transport = candidate.get("transport") if isinstance(candidate.get("transport"), dict) else {}
    km_one_way = existing_transport.get("km_one_way") or ai_km

    missing = []
    if not service_place:
        missing.append("service_place")
    if not payment_entity:
        missing.append("payment_entity")
    if not recipient_email:
        missing.append("recipient_email")
    if not locality:
        missing.append("transport_destination")
    if km_one_way in (None, ""):
        missing.append("km_one_way")

    if not service_place and not service_entity and not payment_entity:
        return {
            "status": "insufficient",
            "reason": "Not enough recovered evidence to propose a reusable profile.",
            "missing": missing,
            "send_allowed": False,
        }

    has_pj = "policia judiciaria" in fold_match_text(combine_text_parts(service_entity, str(candidate.get("source_text") or "")))
    prefix = "pj" if has_pj else slug_token(service_entity_type or "service")
    place_slug = slug_token(locality or service_place or service_entity)
    payment_slug = _payment_suffix(payment_entity, recipient_email)
    key_parts = [part for part in [prefix, place_slug, payment_slug] if part]
    profile_key = "_".join(key_parts) or "new_interpreting_profile"
    if not re.match(r"^[a-z]", profile_key):
        profile_key = f"profile_{profile_key}"
    original_key = profile_key
    suffix = 2
    while profile_key in profiles:
        profile_key = f"{original_key}_{suffix}"
        suffix += 1

    phrase = str(candidate.get("service_place_phrase") or "").strip()
    if not phrase and service_place:
        if has_pj:
            phrase = f"em diligência da Polícia Judiciária realizada em {service_place}"
        elif service_entity_type == "gnr":
            phrase = f"em diligência da Guarda Nacional Republicana realizada em {service_place}"
        elif service_entity_type == "psp":
            phrase = f"em diligência da Polícia de Segurança Pública realizada em {service_place}"
        else:
            phrase = f"em diligência realizada em {service_place}"

    payload: dict[str, Any] = {
        "key": profile_key,
        "description": f"Proposed reusable profile for {service_place or service_entity or payment_entity}.",
        "service_date_source": str(candidate.get("service_date_source") or "user_confirmed"),
        "addressee": _default_addressee(payment_entity),
        "payment_entity": payment_entity,
        "recipient_email": recipient_email,
        "service_entity": service_entity,
        "service_entity_type": service_entity_type,
        "entities_differ": bool(candidate.get("entities_differ", service_entity_type in {"gnr", "psp", "police", "other"})),
        "service_place": service_place,
        "service_place_phrase": phrase,
        "claim_transport": bool(candidate.get("claim_transport", True)),
        "transport_destination": locality or service_place,
        "km_one_way": int(km_one_way) if str(km_one_way or "").isdigit() else km_one_way,
        "closing_city": str(candidate.get("closing_city") or locality or payment_entity or "").strip(),
        "source_text_template": f"Serviço de interpretação em {{service_date}}, no âmbito do NUIPC {{case_number}}, {phrase or 'no local de serviço indicado'}.",
        "notes_template": "Created from an app-proposed service profile. Review recipient, kilometers, and service-place wording before saving.",
        "change_reason": "Proposed from uploaded source evidence; review before saving.",
    }
    payload = {key: value for key, value in payload.items() if value not in (None, "")}
    return {
        "status": "proposed" if not missing else "needs_review",
        "reason": "No known profile matched, so the app proposed a guarded reusable profile from recovered evidence.",
        "missing": missing,
        "payload": payload,
        "preview_endpoint": "/api/reference/service-profiles/preview",
        "save_endpoint": "/api/reference/service-profiles",
        "send_allowed": False,
    }


def _requested_service_profile_from_intake(intake: dict[str, Any]) -> str:
    auto_profile = intake.get("auto_profile")
    requested_from_auto = ""
    if isinstance(auto_profile, dict):
        requested_from_auto = str(auto_profile.get("requested_profile") or "").strip()
    return str(
        intake.get("profile")
        or intake.get("profile_name")
        or intake.get("service_profile_key")
        or requested_from_auto
        or ""
    ).strip()


def _service_profile_defaults(profile_key: str, profiles: dict[str, Any]) -> dict[str, Any]:
    profile = profiles.get(profile_key)
    if not isinstance(profile, dict):
        return {}
    defaults = profile.get("defaults") or {}
    if not isinstance(defaults, dict):
        return {}
    defaults = copy.deepcopy(defaults)
    # A reusable profile's display label is not evidence of a request source.
    # Actual upload/caller filenames remain on the intake merged over defaults.
    defaults.pop("source_filename", None)
    return defaults


def preserve_review_field_clears(original: dict[str, Any], merged: dict[str, Any]) -> None:
    """Retain deliberate review removals while leaving initial defaults available."""
    allowed = {'case_number', 'service_date', 'photo_metadata_date', 'payment_entity',
               'service_place', 'recipient_email', 'service_period_label',
               'service_start_time', 'service_end_time', 'source_text', 'transport.km_one_way', 'closing_city',
               'email_subject', 'email_body', 'transport.origin'}
    supplied = original.get('review_cleared_fields')
    if not isinstance(supplied, list):
        return
    active = []
    for field in supplied:
        if not isinstance(field, str) or field not in allowed:
            continue
        transport = original.get('transport') if isinstance(original.get('transport'), dict) else {}
        value = transport.get(field.split('.', 1)[1]) if field.startswith('transport.') else original.get(field)
        if str(value if value is not None else '').strip():
            if field == 'service_place':
                entity = 'Polícia Judiciária' if source_mentions_pj_context(original) else value
                entity_type = classify_entity_type(str(entity))
                merged.update(service_entity=entity, service_entity_type=entity_type,
                              entities_differ=entity_type not in {'court', 'ministerio_publico'},
                              service_place_phrase=build_service_place_clause({'service_place': value, 'service_entity': entity}, str(entity)))
            elif field == 'payment_entity' and not str(original.get('addressee') or '').strip():
                merged['addressee'] = _default_addressee(str(value))
            continue  # A new field edit or numbered answer resolves the removal.
        active.append(field)
        if field.startswith('transport.'):
            if not isinstance(merged.get('transport'), dict):
                merged['transport'] = {}
            merged.setdefault('transport', {})[field.split('.', 1)[1]] = ''
        else:
            merged[field] = ''
        if field == 'service_date':
            merged['photo_metadata_date_requires_confirmation'] = True
        elif field == 'service_place':
            merged.update(service_entity='', service_place_phrase='', service_entity_type='', entities_differ=False)
        elif field == 'payment_entity':
            merged.update(addressee='', recipient_email='', court_email='', court_email_key='',
                          recipient_override_reason='', court_email_override_reason='')
        elif field == 'recipient_email':
            merged.update(court_email='', court_email_key='', recipient_override_reason='', court_email_override_reason='')
    if active:
        merged['review_cleared_fields'] = sorted(set(active))
    else:
        merged.pop('review_cleared_fields', None)


def review_intake_with_profile_evidence(intake: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    """Review an intake and include non-writing service-profile evidence.

    Upload recovery already shows profile decisions and guarded profile proposals.
    This wrapper gives manual/pasted review the same proactive help without
    saving reference data or skipping the normal duplicate/PDF/Gmail guards.
    """
    intake = copy.deepcopy(intake)
    preserve_review_field_clears(intake, intake)
    reconcile_photo_venue_edit(intake)
    _normalize_source_case_confirmation(intake)
    profiles = _load_available_service_profiles(paths)
    requested_profile = _requested_service_profile_from_intake(intake)
    existing_auto = intake.get("auto_profile")
    evidence_text = combine_text_parts(
        str(intake.get("source_text") or ""),
        str(intake.get("notes") or ""),
        str(intake.get("addressee") or ""),
        str(intake.get("payment_entity") or ""),
        str(intake.get("recipient_email") or ""),
        str(intake.get("service_entity") or ""),
        str(intake.get("service_place") or ""),
        str(intake.get("service_place_phrase") or ""),
    )
    ai_recovery = intake.get("ai_recovery") if isinstance(intake.get("ai_recovery"), dict) else {}

    if isinstance(existing_auto, dict) and existing_auto:
        profile_decision = copy.deepcopy(existing_auto)
    else:
        profile_decision = choose_service_profile(
            requested_profile=requested_profile,
            extracted_text=evidence_text,
            ai_recovery=ai_recovery,
            profiles=profiles,
        )

    reviewed_intake = copy.deepcopy(intake)
    if profile_decision.get("auto_applied"):
        profile_key = str(profile_decision.get("profile_key") or "").strip()
        defaults = _service_profile_defaults(profile_key, profiles)
        reviewed_intake = deep_merge(defaults, remove_empty_values(reviewed_intake))
        preserve_photo_routing(intake, reviewed_intake)
        reviewed_intake["service_profile_key"] = profile_key
        reviewed_intake.setdefault("closing_date", app_current_date())
    # An unresolved distance for a newly recovered host must not inherit a
    # service profile's previous destination distance during another review.
    # Personal-profile lookup still runs below against the actual destination.
    if (intake.get('source_transport_distance_pending')
            and (intake.get('transport') or {}).get('km_one_way') in (None, '')):
        reviewed_intake.setdefault('transport', {})['km_one_way'] = ''
    preserve_review_field_clears(intake, reviewed_intake)
    reviewed_intake["auto_profile"] = profile_decision

    review = review_intake(reviewed_intake, paths)
    candidate = copy.deepcopy(review.get("effective_intake") or reviewed_intake)
    candidate.setdefault("auto_profile", profile_decision)
    if (candidate.get('photo_capture_city') and candidate.get('photo_capture_city_source_sha256') == candidate.get('source_sha256')
            and 'transport.km_one_way' in (review.get('personal_profile') or {}).get('applied', [])):
        # The browser adopts effective_intake, including the automatically found
        # distance. Retain its provenance so a later source/city rebind clears
        # only that unchanged derived value, never a subsequent manual edit.
        derived = copy.deepcopy(candidate.get('photo_capture_city_applied_fields') or {})
        derived['transport.km_one_way'] = candidate['transport']['km_one_way']
        for target in (candidate, reviewed_intake, review.get('effective_intake') or {}):
            target['photo_capture_city_applied_fields'] = copy.deepcopy(derived)

    deterministic_fields = extract_candidate_fields(str(candidate.get("source_text") or evidence_text), paths,
                                                    source_kind=str(candidate.get("source_kind") or ""))
    metadata = {}
    if str(candidate.get("photo_metadata_date") or "").strip():
        metadata["visible_metadata_date"] = str(candidate.get("photo_metadata_date") or "").strip()
    source_warnings = _source_rule_warnings(str(candidate.get("source_text") or ""), paths,
                                          source_kind=str(candidate.get("source_kind") or ""))
    profile_proposal = build_profile_proposal(candidate, profile_decision, profiles)
    field_evidence = build_field_evidence(
        candidate=candidate,
        deterministic_fields=deterministic_fields,
        metadata=metadata,
        ai_recovery=ai_recovery,
        profile_decision=profile_decision,
        profiles=profiles,
    )
    review_evidence = {
        "documentary_case_references": documentary_case_references(str(candidate.get('source_text') or ''), ai_recovery),
        "filename": "Manual review",
        "kind": "manual_review",
        "case_number": candidate.get("case_number", ""),
        "raw_case_number": candidate.get("raw_case_number", candidate.get("source_case_number", "")),
        "service_date": candidate.get("service_date", ""),
        "photo_metadata_date": candidate.get("photo_metadata_date", ""),
        "recipient_email": candidate.get("recipient_email", ""),
        "service_place": candidate.get("service_place", ""),
        "question_count": len(review.get("questions") or []),
        "ai_status": ai_recovery.get("status", "not_attempted") if ai_recovery else "not_attempted",
        "ai_attempted": bool(ai_recovery.get("attempted")) if ai_recovery else False,
        "ai_schema_name": ai_recovery.get("schema_name", "") if ai_recovery else "",
        "ai_prompt_version": ai_recovery.get("prompt_version", "") if ai_recovery else "",
        "auto_profile": profile_decision,
        "profile_evidence": build_profile_evidence(profile_decision),
        "field_evidence": field_evidence,
        "attention": build_source_attention(
            candidate=candidate,
            review=review,
            ai_recovery=ai_recovery,
            profile_decision=profile_decision,
            profile_proposal=profile_proposal,
            field_evidence=field_evidence,
            warnings=source_warnings,
        ),
        "profile_proposal": profile_proposal,
        "warnings": source_warnings,
        "rendered_page_urls": [],
        "rendered_page_count": 0,
    }
    return {
        **review,
        "intake": candidate if (candidate.get('confirmed_source_location_evidence')
                                or intake.get('confirmed_source_location_evidence')) else reviewed_intake,
        "auto_profile": profile_decision,
        "profile_proposal": profile_proposal,
        "review_evidence": review_evidence,
        "send_allowed": False,
    }


def _first_ai_field(ai_recovery: dict[str, Any], *names: str) -> str:
    fields = ai_recovery.get("fields") if isinstance(ai_recovery, dict) else {}
    if not isinstance(fields, dict):
        return ""
    for name in names:
        value = str(fields.get(name) or "").strip()
        if value:
            return value
    return ""


def _looks_like_email(value: str) -> bool:
    return bool(EMAIL_RE.fullmatch(value.strip()))


def _looks_like_iso_date(value: str) -> bool:
    try:
        datetime.strptime(value.strip(), "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _service_date_source_for_ai(intake: dict[str, Any], date: str) -> str:
    metadata_date = str(intake.get("photo_metadata_date") or "").strip()
    if metadata_date and metadata_date == date:
        return "document_text_and_photo_metadata"
    return "document_text"


def _safe_ai_recovery_for_intake(ai_recovery: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "status",
        "attempted",
        "configured",
        "reason",
        "provider",
        "model",
        "thinking_level",
        "schema_name",
        "prompt_version",
        "raw_visible_text",
        "case_numbers",
        "source_scope",
        "incidental_background_text",
        "fields",
        "missing_fields",
        "translation_indicators",
        "warnings",
        "decisions",
        "decisions_usage",
        "api_usage",
        "api_usage_receipt",
    ]
    return {key: copy.deepcopy(ai_recovery.get(key)) for key in keys if key in ai_recovery}


def merge_ai_recovery_into_intake(intake: dict[str, Any], ai_recovery: dict[str, Any]) -> dict[str, Any]:
    if not ai_recovery:
        return intake
    intake["ai_recovery"] = _safe_ai_recovery_for_intake(ai_recovery)
    if ai_recovery.get("status") != "ok":
        return intake

    raw_visible_text = str(ai_recovery.get("raw_visible_text") or "").strip()
    if raw_visible_text:
        intake["source_text"] = combine_text_parts(str(intake.get("source_text") or ""), raw_visible_text)
    today_iso = app_current_date()
    date_evidence = service_date_evidence(
        str(intake.get("source_text") or ""),
        source_kind=str(intake.get("source_kind") or ""),
        reference_date=today_iso,
    )
    if date_evidence.future_appointment_dates and not date_evidence.value:
        intake["future_appointment_dates"] = list(date_evidence.future_appointment_dates)

    raw_case = _first_ai_field(ai_recovery, "raw_case_number", "source_case_number", "case_number").upper()
    if raw_case and not intake.get("case_number") and valid_source_case(raw_case):
        intake["raw_case_number"] = raw_case
        intake["source_case_number"] = raw_case
        intake["case_number"] = normalize_case_number(raw_case)

    photo_metadata_date = _first_ai_field(ai_recovery, "photo_metadata_date", "metadata_date")
    if (intake.get("source_kind") != "notification_pdf" and photo_metadata_date
            and _looks_like_iso_date(photo_metadata_date) and not intake.get("photo_metadata_date")):
        intake["photo_metadata_date"] = photo_metadata_date

    service_date = _first_ai_field(ai_recovery, "service_date")
    if date_evidence.value and not intake.get("service_date"):
        intake["service_date"] = date_evidence.value
        intake["service_date_source"] = _service_date_source_for_ai(intake, date_evidence.value)
    if service_date and service_date != date_evidence.value:
        warnings = intake["ai_recovery"].setdefault("warnings", [])
        if service_date > today_iso:
            warnings.append(
                f"The AI-suggested date ({service_date}) is in the future after {today_iso} and was not prefilled as a completed service."
            )
        else:
            warnings.append("The AI-suggested date was not supported by one clear service date in the visible text. Check or confirm the service date before PDF creation.")
    raw_sd = str(intake.get("service_date") or "").strip()
    is_future_sd = _looks_like_iso_date(raw_sd) and raw_sd > today_iso
    if (
        (date_evidence.needs_confirmation or is_future_sd)
        and "user_confirmed" not in str(intake.get("service_date_source") or "")
    ):
        intake.pop("service_date", None)
        intake.pop("service_date_source", None)

    source_timestamp = _first_ai_field(ai_recovery, "source_document_timestamp", "document_timestamp")
    if source_timestamp and not intake.get("source_document_timestamp"):
        intake["source_document_timestamp"] = source_timestamp

    court_email = _first_ai_field(ai_recovery, "court_email", "recipient_email")
    source_emails = {email.lower() for email in EMAIL_RE.findall(str(intake.get('source_text') or ''))}
    if court_email and _looks_like_email(court_email) and not str(intake.get("recipient_email") or "").strip():
        if len(source_emails) == 1 and court_email.lower() in source_emails:
            intake["recipient_email"] = court_email.lower()
        else:
            intake["ai_recovery"].setdefault("warnings", []).append(
                "The AI-suggested email was not the single visible source email and was not selected. Choose a verified court contact."
            )

    fill_if_missing = {
        "payment_entity": _first_ai_field(ai_recovery, "payment_entity"),
        "service_entity": _first_ai_field(ai_recovery, "service_entity"),
        "service_entity_type": _first_ai_field(ai_recovery, "service_entity_type"),
        "service_place": _first_ai_field(ai_recovery, "service_place", "locality"),
    }
    # A newly filled, grounded physical host needs a coherent service entity.
    # Existing places, including manual/profile city labels, stay authoritative.
    existing_place = str(intake.get('service_place') or '').strip()
    explicit_profile = (intake.get('auto_profile') or {}).get('mode') == 'explicit_profile'
    ai_place = _first_ai_field(ai_recovery, 'service_place')
    source_text = str(intake.get('source_text') or '')
    mp_place = ministerio_publico_venue_evidence(source_text).place if not explicit_service_places(source_text) else ''
    if mp_place and not existing_place:
        # Resolve the explicit 'these MP premises' clause from the same source
        # header even when the AI structured field paraphrases that building.
        ai_place = mp_place
    named_host = re.match(r'^(?:esquadra|posto(?: territorial)?|hospital|gabinete|instituto|edif[ií]cio|tribunal|procuradoria|minist[eé]rio p[uú]blico)\b',
                          ai_place, re.IGNORECASE)
    grounded_host = ai_place and re.search(r'(?<!\w)' + re.escape(fold_match_text(ai_place)) + r'(?!\w)',
                                          fold_match_text(str(intake.get('source_text') or '')))
    if (not existing_place and named_host and grounded_host
            and 'service_place' not in (intake.get('review_cleared_fields') or [])):
        intake['service_place'] = ai_place
        if mp_place == ai_place:
            intake['source_mp_place'] = mp_place
        transport = copy.deepcopy(intake.get('transport') or {})
        previous_destination = fold_match_text(str(transport.get('destination') or ''))
        actual_locality = fold_match_text(_first_ai_field(ai_recovery, 'locality'))
        host_label = fold_match_text(ai_place)
        same_destination = previous_destination == host_label or bool(
            actual_locality and previous_destination == actual_locality and host_label.endswith(' ' + actual_locality))
        if not same_destination:
            transport.update(destination=ai_place, km_one_way='')
            intake['source_transport_distance_pending'] = True
            intake['transport'] = transport
        existing_type = str(intake.get('service_entity_type') or '').strip().casefold()
        preserve_explicit_entity = explicit_profile and bool(intake.get('service_entity') or existing_type)
        if not preserve_explicit_entity and (
                not intake.get('service_entity') or existing_type in {'', 'court', 'ministerio_publico'}):
            entity = 'Polícia Judiciária' if source_mentions_pj_context(intake) else ai_place
            entity_type = 'police' if entity == 'Polícia Judiciária' else classify_entity_type(entity)
            intake.update(service_entity=entity, service_entity_type=entity_type,
                          entities_differ=entity_type not in {'court', 'ministerio_publico'})
        intake['service_place_phrase'] = build_service_place_clause(
            {'service_place': ai_place, 'source_text': intake.get('source_text', '')},
            str(intake.get('service_entity') or ai_place))
    # Source prose can be a future summons rather than a completed-service
    # clause. Keep that evidence under ai_recovery; render a location from the
    # resolved venue unless an existing profile/manual clause was supplied.
    for key, value in fill_if_missing.items():
        if key == 'service_place' and intake.get('source_kind') == 'photo':
            # On photos, ungrounded AI city/locality strings must not pre-fill
            # service_place before verified GPS venue or GNR capture-city defaults run.
            continue
        if key == 'service_place' and key in (intake.get('review_cleared_fields') or []):
            continue
        existing_value = str(intake.get(key) or "").strip()
        if (key == "service_entity_type" and not explicit_profile and not existing_place
                and value and existing_value == "court" and value in {"gnr", "psp", "police", "other", "ministerio_publico"}):
            intake[key] = value
        elif value and not existing_value:
            intake[key] = value

    entity_type = str(intake.get("service_entity_type") or "").strip().casefold()
    if entity_type in {"gnr", "psp", "police", "other"}:
        intake["entities_differ"] = True

    inspector = _first_ai_field(ai_recovery, "inspector_or_person", "inspector")
    if inspector:
        existing_notes = str(intake.get("notes") or "").strip()
        note = f"AI recovery saw inspector/person context: {inspector}."
        intake["notes"] = combine_text_parts(existing_notes, note)

    return intake


def image_metadata_from_bytes(content: bytes) -> dict[str, Any]:
    try:
        return extract_photo_metadata(content)
    except PhotoMetadataError as exc:
        raise IntakeError("Uploaded photo/screenshot is not a readable image.") from exc


MAX_PDF_TEXT_PAGES = 8


def _pdf_page_has_substantial_raster(page: Any) -> bool:
    """Require image reading for scanned bodies even beneath readable headers."""
    page_area = max(1.0, float(page.cropbox.width) * float(page.cropbox.height))

    def resolved(value: Any) -> Any:
        return value.get_object() if hasattr(value, "get_object") else value

    def area_scale(matrix: Any) -> float:
        return abs(float(matrix[0]) * float(matrix[3]) - float(matrix[1]) * float(matrix[2]))

    def raster_area(stream: Any, resources: Any, scale: float = 1.0, depth: int = 0) -> float:
        if stream is None:
            return 0.0
        if depth > 10:
            # Do not certify text coverage of a recursive/unreadable form tree.
            return page_area
        content = stream if isinstance(stream, ContentStream) else ContentStream(stream, page.pdf)
        resources = resolved(resources)
        stack: list[float] = []
        total = 0.0
        for operands, operator in content.operations:
            if operator == b"q":
                stack.append(scale)
            elif operator == b"Q" and stack:
                scale = stack.pop()
            elif operator == b"cm":
                scale *= area_scale(operands)
            elif operator == b"INLINE IMAGE":
                total += scale
            elif operator == b"Do":
                try:
                    objects = resolved(resources.get("/XObject", {}))
                    if not isinstance(objects, dict) or not operands:
                        return page_area
                    obj = resolved(objects[operands[0]])
                except (KeyError, IndexError, TypeError, AttributeError):
                    return page_area
                if not hasattr(obj, "get"):
                    return page_area
                if obj.get("/Subtype") == "/Image":
                    total += scale
                elif obj.get("/Subtype") == "/Form":
                    form_scale = area_scale(obj.get("/Matrix", [1, 0, 0, 1, 0, 0]))
                    total += raster_area(obj, obj.get("/Resources", resources), scale * form_scale, depth + 1)
        return total

    # Measure the image's drawn size, not its pixel resolution, so ordinary
    # small court logos do not turn a complete text notification into a scan.
    return raster_area(page.get_contents(), page.get("/Resources", {})) >= page_area * 0.20


def _pdf_text_and_page_count(content: bytes) -> tuple[str, int, list[int]]:
    try:
        reader = PdfReader(BytesIO(content))
        pages = []
        unread_pages = []
        for number, page in enumerate(reader.pages[:MAX_PDF_TEXT_PAGES], start=1):
            pages.append(page.extract_text() or "")
            # A readable header cannot establish that the raster body was read.
            if len(re.sub(r"\s+", "", pages[-1])) < 20 or _pdf_page_has_substantial_raster(page):
                unread_pages.append(number)
        return "\n".join(pages).strip(), len(reader.pages), unread_pages
    except Exception as exc:  # pypdf raises several parser-specific exceptions.
        raise IntakeError("Uploaded notification PDF could not be read.") from exc


def pdf_text_from_bytes(content: bytes) -> str:
    return _pdf_text_and_page_count(content)[0]


def _pymupdf_available() -> bool:
    try:
        import fitz  # type: ignore[import-not-found]
    except Exception:
        return False
    return hasattr(fitz, "open")


def _render_pdf_pages_with_pymupdf(pdf_path: Path, prefix: Path, *, max_pages: int, dpi: int = 200) -> list[Path]:
    """Render up to `max_pages` PDF pages to PNGs using optional PyMuPDF (`fitz`)."""
    import fitz  # type: ignore[import-not-found]

    paths: list[Path] = []
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with fitz.open(str(pdf_path)) as doc:
        limit = min(len(doc), max(1, int(max_pages)))
        for index in range(limit):
            pix = doc[index].get_pixmap(dpi=dpi)
            out_path = Path(f"{prefix}-{index + 1}.png")
            pix.save(str(out_path))
            paths.append(out_path.resolve())
    return paths


def render_pdf_pages_for_source(pdf_path: Path, *, max_pages: int = MAX_PDF_OCR_PAGES) -> tuple[list[Path], list[str]]:
    warnings: list[str] = []
    prefix = pdf_path.parent / f"{pdf_path.stem}_page"
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        if _pymupdf_available():
            try:
                paths = _render_pdf_pages_with_pymupdf(pdf_path, prefix, max_pages=max_pages, dpi=200)
                if not paths:
                    warnings.append("PyMuPDF rendered no page images for this weak/scanned PDF.")
                return paths, warnings
            except Exception as exc:
                return [], [f"PyMuPDF could not render weak/scanned PDF pages: {exc}"]
        return [], ["pdftoppm is not available; weak/scanned PDF page images could not be rendered for preview or AI recovery."]
    try:
        result = subprocess.run(
            [pdftoppm, "-png", "-r", "200", "-f", "1", "-l", str(max_pages), str(pdf_path), str(prefix)],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return [], [f"pdftoppm could not render weak/scanned PDF pages: {exc}"]
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "unknown renderer error"
        return [], [f"pdftoppm could not render weak/scanned PDF pages: {detail}"]
    paths = sorted(pdf_path.parent.glob(f"{prefix.name}-*.png"))
    if not paths:
        warnings.append("pdftoppm rendered no page images for this weak/scanned PDF.")
    return paths, warnings


def validate_upload(source_kind: str, filename: str, content_type: str, content: bytes) -> str:
    if source_kind not in {"notification_pdf", "photo"}:
        raise IntakeError("source_kind must be notification_pdf or photo.")
    if not content:
        raise IntakeError("Uploaded file is empty.")
    if len(content) > MAX_SOURCE_UPLOAD_BYTES:
        raise IntakeError("Uploaded file is too large.")
    suffix = Path(filename or "").suffix.lower()
    if source_kind == "notification_pdf":
        if suffix not in PDF_SUFFIXES and content_type != "application/pdf":
            raise IntakeError("Notification PDF upload must be a PDF file.")
        if not content.lstrip().startswith(b"%PDF"):
            raise IntakeError("Notification PDF upload is not a valid PDF file.")
        return suffix or ".pdf"
    if suffix not in IMAGE_SUFFIXES and not content_type.startswith("image/"):
        raise IntakeError("Photo/Screenshot upload must be an image file.")
    image_metadata_from_bytes(content)
    return suffix or mimetypes.guess_extension(content_type) or ".jpg"


def infer_supporting_attachment_kind(filename: str, content_type: str, content: bytes) -> str:
    suffix = Path(filename or "").suffix.lower()
    normalized_content_type = (content_type or "").lower()
    if suffix in PDF_SUFFIXES or normalized_content_type == "application/pdf" or content.lstrip().startswith(b"%PDF"):
        return "notification_pdf"
    if suffix in IMAGE_SUFFIXES or normalized_content_type.startswith("image/"):
        return "photo"
    raise IntakeError("Supporting attachment must be a PDF or image file.")


def store_supporting_attachment_upload(
    *,
    filename: str,
    content_type: str,
    content: bytes,
    paths: AppPaths,
) -> dict[str, Any]:
    attachment_kind = infer_supporting_attachment_kind(filename, content_type or "", content)
    suffix = validate_upload(attachment_kind, filename, content_type or "", content)
    digest = sha256_hex(content)
    safe_name = safe_upload_filename(filename or "supporting-attachment")
    stored_filename = f"{timestamp_slug()}_{digest[:12]}_{safe_name}"
    if not Path(stored_filename).suffix:
        stored_filename = f"{stored_filename}{suffix}"
    stored_path = paths.source_upload_dir / "attachments" / stored_filename
    stored_path.parent.mkdir(parents=True, exist_ok=True)
    stored_path.write_bytes(content)

    attachment = {
        "source_kind": "supporting_attachment",
        "attachment_kind": attachment_kind,
        "filename": filename or safe_name,
        "stored_path": str(stored_path.resolve()),
        "artifact_url": artifact_url_for_path(stored_path, paths),
        "sha256": digest,
        "size": len(content),
        "content_type": content_type or "",
    }
    return {
        "status": "uploaded",
        "attachment": attachment,
        "message": "Supporting attachment uploaded for review. No PDF, Gmail draft, or local draft record was created.",
        "send_allowed": False,
    }


def _review_source_cases(result: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    candidate = result['candidate_intake']
    result['source_evidence']['documentary_case_references'] = documentary_case_references(
        result['extracted_text'], result['ai_recovery'])
    rows = source_case_rows(result['extracted_text'], result['ai_recovery'])
    if not rows:
        existing_case = str(candidate.get('case_number') or '')
        rows = [{'case_number': existing_case, 'raw_case_number': str(candidate.get('raw_case_number') or existing_case)}]
    case_candidates = []
    for row in rows:
        child = copy.deepcopy(candidate)
        child.update(case_number=row['case_number'], raw_case_number=row['raw_case_number'],
                     source_case_number=row['raw_case_number'])
        child['source_case_numbers'] = [item['case_number'] for item in rows if item['case_number']]
        if not row['case_number']:
            child['case_number_requires_confirmation'] = True
        # Source rows must carry the selected effective profile before UI grouping.
        try:
            child, _, _ = effective_intake_for_profile(child, paths)
        except (IntakeError, OSError, json.JSONDecodeError) as exc:
            child_review = {'status': 'error', 'message': str(exc), 'questions': [],
                'next_safe_action': review_next_safe_action('error'), 'send_allowed': False}
        else:
            child_review = review_intake(child, paths)
        child = copy.deepcopy(child_review.get('effective_intake') or child)
        evidence = build_field_evidence(
            candidate=child, deterministic_fields=extract_candidate_fields(result['extracted_text'], paths,
                                                                           source_kind=result['source']['source_kind']),
            metadata=result['source']['metadata'], ai_recovery=result['ai_recovery'],
            profile_decision=child.get('auto_profile') or {}, profiles=_load_available_service_profiles(paths),
        )
        proposal = build_profile_proposal(child, child.get('auto_profile') or {}, _load_available_service_profiles(paths))
        attention = build_source_attention(candidate=child, review=child_review, ai_recovery=result['ai_recovery'],
            profile_decision=child.get('auto_profile') or {}, profile_proposal=proposal,
            field_evidence=evidence, warnings=result['source_evidence'].get('warnings') or [])
        child_review['review_evidence'] = {**copy.deepcopy(result['source_evidence']),
            'case_number': child.get('case_number', ''), 'raw_case_number': child.get('raw_case_number', ''),
            'question_count': len(child_review.get('questions') or []), 'field_evidence': evidence,
            'attention': attention, 'profile_proposal': proposal}
        child_review['profile_proposal'] = proposal
        case_candidates.append({'candidate_intake': child, 'review': child_review})
    result['case_count'] = len(case_candidates)
    result['case_candidates'] = case_candidates
    result['candidate_intake'] = case_candidates[0]['candidate_intake']
    result['review'] = case_candidates[0]['review']
    # Preserve source-upload evidence while making the selected case coherent.
    evidence = copy.deepcopy(case_candidates[0]['review']['review_evidence'])
    selected = result['candidate_intake']
    evidence.update(case_number=selected.get('case_number', ''), raw_case_number=selected.get('raw_case_number', ''),
                    case_count=len(case_candidates), case_numbers=selected.get('source_case_numbers', []),
                    question_count=len(result['review'].get('questions') or []),
                    field_evidence=case_candidates[0]['review']['review_evidence']['field_evidence'])
    result['source_evidence'] = evidence
    result['profile_proposal'] = case_candidates[0]['review']['profile_proposal']
    return result


def artifact_root(root_key: str, paths: AppPaths) -> Path:
    roots = {
        "sources": paths.source_upload_dir,
        "renders": paths.render_dir,
    }
    root = roots.get(root_key)
    if not root:
        raise IntakeError("Unknown artifact root.")
    return root.resolve()


def artifact_url_for_path(path: str | Path, paths: AppPaths) -> str:
    resolved = Path(path).resolve()
    for root_key in ("sources", "renders"):
        root = artifact_root(root_key, paths)
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        return f"/api/artifacts/{root_key}/{relative.as_posix()}"
    return ""


def resolve_artifact_path(root_key: str, relative_path: str, paths: AppPaths) -> Path:
    root = artifact_root(root_key, paths)
    target = (root / relative_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise IntakeError("Artifact path is outside the allowed output folder.") from exc
    if not target.exists() or not target.is_file():
        raise IntakeError("Artifact was not found.")
    return target


def _load_available_service_profiles(paths: AppPaths) -> dict[str, Any]:
    try:
        profiles = load_profiles(paths.service_profiles)
    except FileNotFoundError as exc:
        raise IntakeError("Service profiles are missing. Add a service profile in References or restore the configured service-profile file before uploading or reviewing a source.") from exc
    if not profiles:
        raise IntakeError("No service profiles are available. Add a service profile in References before uploading or reviewing a source.")
    return profiles


def build_partial_intake_from_profile(
    *,
    profile_name: str,
    source_kind: str,
    filename: str,
    stored_path: Path,
    digest: str,
    extracted_text: str,
    metadata: dict[str, Any],
    paths: AppPaths,
    contact_text: str | None = None,
    explicit_profile: bool = False,
) -> dict[str, Any]:
    profiles = _load_available_service_profiles(paths)
    selected_profile = str(profile_name or "").strip()
    if not selected_profile:
        selected_profile = str(choose_service_profile(requested_profile="", extracted_text=extracted_text, ai_recovery={}, profiles=profiles)["profile_key"])
    profile = profiles.get(selected_profile) if selected_profile else {}
    if selected_profile and not isinstance(profile, dict):
        available = ", ".join(sorted(profiles))
        raise IntakeError(f"Unknown service profile {selected_profile!r}. Available profiles: {available}")

    defaults = profile.get("defaults") or {}
    if not isinstance(defaults, dict):
        raise IntakeError(f"Profile defaults must be an object: {selected_profile}")
    intake = copy.deepcopy(defaults)
    intake["closing_date"] = app_current_date()
    intake["source_filename"] = filename
    intake["source_file"] = str(stored_path.resolve())
    intake["source_kind"] = source_kind
    intake["source_sha256"] = digest
    if source_kind == "notification_pdf" or (
        source_kind == "photo" and (not explicit_profile or not str(intake.get("service_date") or "").strip())
    ):
        # An uploaded notification or auto-matched photo (or profile without an
        # explicit default date) must not inherit a static recurring date or
        # user-confirmed label before this source is reviewed.
        intake.pop("service_date", None)
        intake.pop("service_date_source", None)
    if source_kind == "notification_pdf":
        # A notification's appointment must come from this document, never a
        # recurring profile's date or photo/capture metadata.
        for field in ("photo_metadata_date", "photo_metadata_date_requires_confirmation", "photo_defaults_applied"):
            intake.pop(field, None)
    if extracted_text.strip():
        intake["source_text"] = extracted_text.strip()

    fields = extract_candidate_fields(extracted_text, paths, source_kind=source_kind)
    source_directory_venue = fields.pop("source_directory_court_venue", False)
    if explicit_profile and source_directory_venue:
        if str(intake.get("payment_entity") or "").strip():
            for key in ("payment_entity", "addressee", "court_email", "court_email_key"):
                fields.pop(key, None)
        if str(intake.get("service_place") or "").strip():
            for key in ("service_place", "service_entity", "service_entity_type", "service_place_phrase",
                        "transport_destination", "km_one_way"):
                fields.pop(key, None)
    if explicit_profile and fields.get('source_mp_place'):
        # A selected profile's real venue and entity remain authoritative even
        # when independent text resolves the MP reference before AI merging.
        if str(intake.get('service_place') or '').strip():
            for key in ('service_place', 'service_entity', 'service_entity_type', 'service_place_phrase',
                        'source_mp_place', 'source_transport_host', 'transport_destination', 'km_one_way'):
                fields.pop(key, None)
        else:
            for key in ('service_entity', 'service_entity_type', 'entities_differ'):
                if intake.get(key) not in (None, ''):
                    fields.pop(key, None)
    # Consider both independent text and recovered visible text before choosing
    # a source contact. Saved profile contacts are retained when sources conflict.
    if contact_text is not None and len({email.lower() for email in EMAIL_RE.findall(contact_text)}) > 1:
        fields.pop('recipient_email', None)
    extracted_service_date = str(fields.get("service_date") or "").strip()
    transport_destination = fields.pop("transport_destination", "")
    km_one_way = fields.pop("km_one_way", "")
    for key, value in fields.items():
        if value not in (None, ""):
            intake[key] = value
    if extracted_service_date:
        intake["service_date_source"] = _service_date_source_for_ai(intake, extracted_service_date)
    if transport_destination or km_one_way not in (None, ""):
        transport = copy.deepcopy(intake.get("transport") or {})
        if transport_destination:
            transport["destination"] = transport_destination
        if km_one_way not in (None, ""):
            transport["km_one_way"] = km_one_way
        elif fields.get('source_transport_host'):
            transport['km_one_way'] = ''
            intake['source_transport_distance_pending'] = True
        intake["transport"] = transport

    photo_metadata_date = str(metadata.get("exif_date") or metadata.get("picker_capture_date") or metadata.get("visible_metadata_date") or "").strip()
    if source_kind == "photo" and photo_metadata_date:
        intake["photo_metadata_date"] = photo_metadata_date
        if intake.get("service_date") and intake.get("service_date") == photo_metadata_date:
            intake["service_date_source"] = "document_text_and_photo_metadata"
        elif not intake.get("service_date"):
            intake.setdefault("service_date_source", "photo_metadata")

    return intake


def record_source_api_usage(
    recovery: dict[str, Any], *, stored_path: Path, filename: str,
    source_kind: str, source_sha256: str, paths: AppPaths,
) -> dict[str, Any]:
    """Persist one safe receipt per attempted provider call, before later review.

    All cases recovered from this source share this receipt. Its random ID
    distinguishes repeated billed reads even when their source bytes are equal.
    Receipt failure must never make a successful reading appear to need a retry.
    """
    if recovery.get("attempted") is not True:
        return recovery
    result = copy.deepcopy(recovery)
    metadata = result.get("api_usage") if isinstance(result.get("api_usage"), dict) else {}
    metadata.setdefault("requested_model", result.get("model"))
    result["api_usage"] = safe_api_usage_metadata(metadata)
    receipt_id = secrets.token_hex(16)
    receipt_path = stored_path.with_name(f"{stored_path.name}.{receipt_id}.api-usage.json")
    status = result.get("status")
    provider = result.get("provider") if result.get("provider") in {"gemini", "openai", "windows_ocr"} else "openai"
    decisions_usage = (
        safe_decisions_usage_metadata(result["decisions_usage"])
        if isinstance(result.get("decisions_usage"), dict)
        else None
    )
    estimated_cost = result.get("estimated_cost") if isinstance(result.get("estimated_cost"), dict) else estimate_usage_cost(
        provider=provider,
        model=str(result.get("model") or result["api_usage"].get("model") or result["api_usage"].get("requested_model") or "") or None,
        usage=result["api_usage"],
        decisions_usage=decisions_usage,
    )
    receipt = {
        "schema_version": 1,
        "receipt_id": receipt_id,
        "provider": provider,
        "attempted": True,
        "recovery_status": status if isinstance(status, str) and status in {"ok", "failed"} else "unknown",
        "source": {"filename": safe_upload_filename(filename), "sha256": source_sha256, "kind": source_kind},
        "api_usage": result["api_usage"],
        **({"decisions_usage": decisions_usage} if decisions_usage is not None else {}),
        "estimated_cost": estimated_cost,
        "send_allowed": False,
    }
    try:
        artifact_url = artifact_url_for_path(receipt_path, paths)
        atomic_write_json(receipt_path, receipt)
        result["api_usage_receipt"] = {"status": "saved", "receipt_id": receipt_id,
            "stored_path": str(receipt_path.resolve()), "artifact_url": artifact_url}
    except Exception:  # noqa: BLE001 - accounting failure must not trigger another billed read.
        result["api_usage_receipt"] = {"status": "failed", "receipt_id": receipt_id}
        if not isinstance(result.get("warnings"), list):
            result["warnings"] = []
        result["warnings"].append(
            "The API usage receipt could not be saved. The reading result is retained; do not repeat it solely to record usage.")
    return result


def recover_source_upload(
    *,
    filename: str,
    content_type: str,
    content: bytes,
    source_kind: str,
    profile_name: str = "",
    personal_profile_id: str = "",
    visible_text: str = "",
    ai_recovery_mode: str = "auto",
    provider_metadata: dict[str, Any] | None = None,
    paths: AppPaths,
) -> dict[str, Any]:
    suffix = validate_upload(source_kind, filename, content_type or "", content)
    profiles = _load_available_service_profiles(paths)
    digest = sha256_hex(content)
    safe_name = safe_upload_filename(filename)
    stored_filename = f"{timestamp_slug()}_{digest[:12]}_{safe_name}"
    if not Path(stored_filename).suffix:
        stored_filename = f"{stored_filename}{suffix}"
    stored_path = paths.source_upload_dir / stored_filename
    stored_path.parent.mkdir(parents=True, exist_ok=True)
    stored_path.write_bytes(content)

    extracted_text = ""
    metadata: dict[str, Any] = {}
    photo_preferences: dict[str, Any] = {}
    if source_kind == "notification_pdf":
        extracted_text, page_count, unread_pages = _pdf_text_and_page_count(content)
        metadata["pdf_page_count"] = page_count
        metadata["pdf_pages_without_useful_text"] = unread_pages
        if page_count > MAX_PDF_TEXT_PAGES:
            raise IntakeError(
                f"This notification has {page_count} pages, but this upload can review only the first {MAX_PDF_TEXT_PAGES} text pages. "
                "Later pages may change the cases or appointment date. Upload a shorter PDF containing the relevant pages, "
                "or enter the complete reviewed source text using manual intake. No request was prepared.")
    else:
        metadata = image_metadata_from_bytes(content)
        photo_preferences = load_photo_defaults(paths.ai_config)
        # Provider metadata comes only from the server's selected-media response.
        # The ordinary upload endpoint does not accept these trusted fields.
        if provider_metadata is not None:
            picker_metadata = picker_capture_metadata(
                str(provider_metadata.get('google_photos_create_time') or ''),
                original_metadata=metadata,
                capture_timezone=str(photo_preferences.get('capture_timezone') or ''),
            )
            provider_warnings = picker_metadata.pop('warnings', [])
            metadata.update(picker_metadata)
            metadata.setdefault('warnings', []).extend(provider_warnings)
            metadata['location_availability'] = 'Google Photos Picker removes GPS location; use original-file metadata or enter the capture city.'
        capture_locations = [row for row in metadata.get('embedded_location_candidates', []) if row.get('scope') == 'capture']
        if capture_locations:
            metadata['photo_metadata_city_candidates'] = [row['city'] for row in capture_locations]
            unique_cities = {fold_match_text(row['city']): row['city'] for row in capture_locations}
            if len(unique_cities) == 1:
                metadata['photo_metadata_city'] = next(iter(unique_cities.values()))
                metadata['photo_metadata_city_source'] = 'embedded_location_created'
        if not capture_locations and metadata.get('gps_coordinates') and photo_preferences.get('verified_gps_areas', []) == []:
            metadata.setdefault('warnings', []).append('The original photo contains GPS coordinates. Check the capture city; coordinates are not automatically mapped to a court or venue.')
    if visible_text.strip():
        extracted_text = "\n".join(part for part in [extracted_text, visible_text.strip()] if part)
    # Renamed/exported filenames are only a fallback when original/provider
    # capture metadata is absent; they cannot manufacture a conflicting day.
    visible_metadata_context = visible_text.strip()
    if not metadata.get('exif_date') and not metadata.get('picker_create_time'):
        visible_metadata_context = "\n".join(part for part in [filename, visible_metadata_context] if part)
    elif provider_metadata is not None:
        visible_metadata_context = "\n".join(line for line in visible_metadata_context.splitlines() if line.strip() != filename.strip())
    visible_metadata_date = extract_visible_metadata_date(visible_metadata_context)
    if source_kind == "photo" and visible_metadata_date:
        metadata["visible_metadata_date"] = visible_metadata_date

    rendered_page_paths: list[Path] = []
    unread_pdf_pages = metadata.get("pdf_pages_without_useful_text") or []
    pdf_image_review_enabled = False
    clean_pdf_decisions_only = False
    if source_kind == "notification_pdf":
        config = resolve_ai_config(paths.ai_config)
        pdf_image_review_enabled = bool(config.configured and config.package_available and should_attempt_ai_recovery(
            source_kind, ai_recovery_mode, extracted_text, unread_pdf_pages=bool(unread_pdf_pages)))
        clean_pdf_decisions_only = bool(
            (ai_recovery_mode or "auto").strip().lower() == "auto"
            and pdf_image_review_enabled
            and config.provider == "gemini"
            and config.decisions_enabled
            and pdf_text_layer_is_clean(extracted_text, unread_pdf_pages=bool(unread_pdf_pages))
        )
    rendered_ocr_needed = bool(unread_pdf_pages) or (
        pdf_image_review_enabled and len(extracted_text.strip()) < 80
    )
    weak_short_pdf = bool(
        not unread_pdf_pages
        and len(extracted_text.strip()) >= 80
        and pdf_image_review_enabled
        and text_is_weak_for_pdf_ocr(extracted_text)
        and not clean_pdf_decisions_only
        and metadata["pdf_page_count"] <= MAX_PDF_OCR_PAGES
    )
    if source_kind == "notification_pdf" and (rendered_ocr_needed or weak_short_pdf):
        if metadata['pdf_page_count'] > MAX_PDF_OCR_PAGES:
            raise IntakeError(
                f"This notification has {metadata['pdf_page_count']} pages and needs image review, which covers only the first {MAX_PDF_OCR_PAGES} pages. "
                "Later pages may change the cases or appointment date. Upload a shorter PDF containing the relevant pages, "
                "or enter the complete reviewed source text using manual intake. No request was prepared.")
        if not pdf_image_review_enabled:
            raise IntakeError(
                "This PDF contains pages that need image reading, but AI reading is off or unavailable. "
                "Enable AI reading and retry, upload a readable PDF, or enter the complete reviewed source text using manual intake. "
                "No request was prepared.")
        rendered_page_paths, render_warnings = render_pdf_pages_for_source(stored_path)
        metadata["rendered_page_count"] = len(rendered_page_paths)
        if rendered_page_paths:
            metadata["rendered_pages"] = [
                {
                    "path": str(path.resolve()),
                    "artifact_url": artifact_url_for_path(path, paths),
                }
                for path in rendered_page_paths
            ]
            metadata.setdefault("warnings", []).append(
                f"Weak/scanned PDF text layer; using {len(rendered_page_paths)} rendered PDF page image(s) for AI recovery evidence."
            )
        if render_warnings:
            metadata.setdefault("warnings", []).extend(render_warnings)
        if unread_pdf_pages and len(rendered_page_paths) != metadata["pdf_page_count"]:
            raise IntakeError(
                "This PDF contains pages without readable text, and not every page could be rendered for image review. "
                "Upload a readable PDF, or enter the complete reviewed source text using manual intake. No request was prepared.")

    deterministic_fields = extract_candidate_fields(extracted_text, paths, source_kind=source_kind)
    ai_recovery = recover_source_with_openai(
        filename=filename,
        content_type=content_type,
        content=content,
        source_kind=source_kind,
        deterministic_text=extracted_text,
        mode=ai_recovery_mode,
        config_path=paths.ai_config,
        source_metadata=metadata,
        rendered_page_images=[str(path.resolve()) for path in rendered_page_paths],
    )
    ai_recovery = record_source_api_usage(ai_recovery, stored_path=stored_path, filename=filename,
        source_kind=source_kind, source_sha256=digest, paths=paths)
    if unread_pdf_pages and (ai_recovery.get("status") != "ok" or not str(ai_recovery.get("raw_visible_text") or "").strip()):
        raise IntakeError(
            "This PDF contains pages without readable text, and AI image reading did not complete. "
            "Enable AI reading and retry, upload a readable PDF, or enter the complete reviewed source text using manual intake. "
            "No request was prepared.")
    profile_decision = choose_service_profile(
        requested_profile=profile_name,
        extracted_text=extracted_text,
        ai_recovery=ai_recovery,
        profiles=profiles,
    )
    capture_city_profile_venue: dict[str, Any] = {}
    court_directory = read_json_list(paths.court_emails)
    gps_city_match: dict[str, Any] = {"status": "disabled"}
    if source_kind == 'photo':
        gps_city_match = match_verified_gps_city(metadata, photo_preferences)
        if gps_city_match['status'] != 'disabled':
            metadata['gps_city_match'] = gps_city_match
        profile_decision, capture_city_profile_venue = _capture_city_gnr_profile(
            profile_decision, source_text=combine_text_parts(extracted_text, str(ai_recovery.get('raw_visible_text') or '')),
            digest=digest, metadata=metadata, ai_recovery=ai_recovery, preferences=photo_preferences,
            profiles=profiles, directory=court_directory)
    candidate = build_partial_intake_from_profile(
        profile_name=str(profile_decision.get("profile_key") or ""),
        source_kind=source_kind,
        filename=filename,
        stored_path=stored_path,
        digest=digest,
        extracted_text=extracted_text,
        metadata=metadata,
        paths=paths,
        contact_text=combine_text_parts(extracted_text, str(ai_recovery.get('raw_visible_text') or '')),
        explicit_profile=profile_decision.get('mode') == 'explicit_profile',
    )
    # Recovery may complete an explicit profile, but must know that its existing
    # service entity/type were selected deliberately before filling a blank host.
    candidate["auto_profile"] = profile_decision
    if (source_kind == 'photo' and photo_preferences.get('missing_gnr_venue_is_capture_city') is True
            and profile_decision.get('mode') == 'auto_fallback'
            and (ai_recovery.get('fields') or {}).get('service_entity_type') == 'gnr'
            and not source_mentions_pj_context({'source_text': str(ai_recovery.get('raw_visible_text') or '')})):
        # An unrelated fallback profile is not physical source evidence. Clear
        # only its unchanged venue/travel fields on this initial upload; source
        # extraction and all later per-request edits remain authoritative.
        fallback = (profiles.get(str(profile_decision.get('profile_key') or '')) or {}).get('defaults') or {}
        for field in ('service_place', 'service_place_phrase'):
            if field in fallback and candidate.get(field) == fallback[field] and field not in deterministic_fields:
                candidate.pop(field, None)
        for field in ('destination', 'km_one_way'):
            default_value = (fallback.get('transport') or {}).get(field)
            recovered_field = 'transport_destination' if field == 'destination' else 'km_one_way'
            if (default_value is not None and (candidate.get('transport') or {}).get(field) == default_value
                    and recovered_field not in deterministic_fields):
                candidate['transport'].pop(field, None)
    candidate = merge_ai_recovery_into_intake(candidate, ai_recovery)
    if source_kind == 'photo':
        # Keep private verified areas and their citations local. This derived
        # evidence is added only after the existing source-recovery boundary.
        if gps_city_match['status'] != 'disabled':
            gps_warning = {
                'invalid_configuration': 'The saved GPS area list is invalid. Enter the capture city; no area from that list was used.',
                'invalid_gps': 'The original GPS coordinates are invalid. Enter the capture city; no GPS area was used.',
                'ambiguous': 'The original GPS matches verified areas for different cities. Enter the actual capture city.',
                'outside_verified_areas': 'The original GPS is outside the verified local areas. No nearest city was guessed.',
            }.get(gps_city_match['status'])
            if gps_warning:
                metadata.setdefault('warnings', []).append(gps_warning)
    venue_fallback_defaults = None
    if (profile_decision.get('mode') == 'auto_fallback'
            and not any(deterministic_fields.get(field) for field in ('service_entity', 'service_entity_type'))):
        venue_fallback_defaults = (profiles.get(str(profile_decision.get('profile_key') or '')) or {}).get('defaults')
    venue_proposal = (propose_verified_source_venue(candidate, metadata=metadata, preferences=photo_preferences,
                                                 fallback_defaults=venue_fallback_defaults)
                      if source_kind == 'photo' else {})
    agency_before_photo_defaults = (candidate.get('service_entity'), candidate.get('service_entity_type'))
    transport_before_photo_defaults = copy.deepcopy(candidate.get('transport') or {})
    if not photo_preferences:
        photo_preferences = load_photo_defaults(paths.ai_config)
    apply_photo_defaults(
        candidate, preferences=photo_preferences, metadata=metadata,
        ai_recovery=ai_recovery, directory=court_directory,
        explicit_profile=profile_decision.get('mode') == 'explicit_profile' or bool(capture_city_profile_venue),
    )
    if (source_kind == 'photo' and not venue_proposal
            and profile_decision.get('mode') != 'explicit_profile'
            and not str(candidate.get('service_place') or '').strip()
            and (candidate.get('photo_defaults_applied') or {}).get('venue_status') == 'missing_noncourt_venue'
            and (candidate.get('service_entity_type') == 'ministerio_publico'
                 or (candidate.get('service_entity_type') == 'police'
                     and any(isinstance(venue, dict) and venue.get('source_city_basis') == 'verified_gps'
                             and venue.get('service_entity_type') == 'police'
                             for venue in (photo_preferences.get('verified_gps_venues')
                                           if isinstance(photo_preferences.get('verified_gps_venues'), list) else []))))
            and agency_before_photo_defaults != (candidate.get('service_entity'), candidate.get('service_entity_type'))):
        # Photo policy can ground MP, or a configured reusable PJ source,
        # after an initially unknown agency. Retry the same bounded matcher;
        # a missing host still cannot come from the heading or city alone.
        venue_proposal = propose_verified_source_venue(candidate, metadata=metadata,
            preferences=photo_preferences, fallback_defaults=venue_fallback_defaults)
    if capture_city_profile_venue:
        # The existing profile supplies its established payer/contact/distance;
        # the physical city-level GNR label remains an editable user default.
        for field in ('service_place', 'service_entity', 'service_entity_type', 'service_place_phrase',
                      'entities_differ', 'source_location_evidence'):
            candidate[field] = copy.deepcopy(capture_city_profile_venue[field])
        candidate['photo_defaults_applied'].update(routing_status='known_capture_city_profile',
                                                   venue_status='gnr_capture_city_default')
        proof = candidate['source_location_evidence']
        proof['source_text_sha256'] = hashlib.sha256(str(candidate.get('source_text') or '').encode('utf-8')).hexdigest()
        transport = candidate.get('transport') or {}
        proof['applied_fields']['transport.destination'] = transport.get('destination', '')
        if transport.get('km_one_way') not in (None, ''):
            proof['applied_fields']['transport.km_one_way'] = transport['km_one_way']
    # Printed stations recovered by photo defaults still take priority. Only an
    # absent venue or the just-inserted generic city court may use this proposal.
    venue_defaults = candidate.get('photo_defaults_applied') or {}
    generic_court_venue = bool(venue_defaults.get('service_place')
                              and venue_defaults.get('service_place') == candidate.get('service_place')
                              and venue_defaults.get('venue_status') == 'applied')
    generic_venue_proof = candidate.get('source_location_evidence') or {}
    generic_gnr_venue = bool(venue_defaults.get('venue_status') == 'gnr_capture_city_default'
                             and generic_venue_proof.get('source') == 'gnr_capture_city_default'
                             and generic_venue_proof.get('service_place') == candidate.get('service_place'))
    if venue_proposal and (not candidate.get('service_place') or generic_court_venue or generic_gnr_venue):
        candidate.update(venue_proposal)
        host = candidate['service_place']
        candidate['entities_differ'] = candidate['service_entity_type'] not in {'court', 'ministerio_publico'} or bool(
            candidate['service_entity_type'] == 'ministerio_publico'
            and classify_entity_type(str(candidate.get('payment_entity') or '')) == 'court')
        candidate['service_place_phrase'] = build_service_place_clause(
            {'service_place': host, 'source_text': candidate.get('source_text', '')}, candidate['service_entity'])
        clear_missing_venue_warning(candidate)
        venue_defaults = candidate.setdefault('photo_defaults_applied', {})
        venue_defaults.pop('service_place', None)
        venue_defaults['venue_status'] = 'verified_gps_source_venue'
        if generic_court_venue or generic_gnr_venue:
            # Discard only travel assigned with the just-replaced court default.
            # Preserve already supplied travel, including an explicit zero.
            candidate['transport'] = transport_before_photo_defaults
        transport = candidate.setdefault('transport', {})
        if not str(transport.get('destination') or '').strip():
            transport['destination'] = host
        if transport.get('km_one_way') in (None, ''):
            candidate['source_transport_distance_pending'] = True
        derived_fields = {field: copy.deepcopy(candidate[field]) for field in (
            'service_entity', 'service_entity_type', 'entities_differ', 'service_place_phrase')}
        if transport.get('destination') == host and not transport_before_photo_defaults.get('destination'):
            derived_fields['transport.destination'] = host
        candidate['source_location_evidence']['applied_fields'] = derived_fields
    if metadata.get('picker_date_conflict'):
        # Two capture sources disagree even when the printed service date agrees
        # with one of them. Keep both in evidence and require an explicit date.
        candidate['service_date'] = ''
        candidate['photo_metadata_date_requires_confirmation'] = True
    apply_saved_court_label(candidate, photo_preferences,
                           explicit_profile=profile_decision.get('mode') == 'explicit_profile')
    if (
        str(candidate.get("photo_metadata_date") or "").strip()
        and not str(candidate.get("service_date") or "").strip()
    ):
        # EXIF and visible capture dates are source evidence. An uploaded photo
        # without a document service date still needs the user's date choice.
        candidate["photo_metadata_date_requires_confirmation"] = True
    if str(personal_profile_id or "").strip():
        candidate["personal_profile_id"] = str(personal_profile_id or "").strip()
    profile_proposal = build_profile_proposal(candidate, profile_decision, profiles)
    review = review_intake(candidate, paths)
    combined_text = str(candidate.get("source_text") or extracted_text or "").strip()
    field_evidence = build_field_evidence(
        candidate=candidate,
        deterministic_fields=deterministic_fields,
        metadata=metadata,
        ai_recovery=ai_recovery,
        profile_decision=profile_decision,
        profiles=profiles,
    )
    profile_evidence = build_profile_evidence(profile_decision)

    source_warnings = [
        *[str(item) for item in metadata.get("warnings", []) if str(item).strip()],
        *[str(item) for item in candidate.get("ai_recovery", {}).get("warnings", []) if str(item).strip()],
        *_source_rule_warnings(combined_text, paths, source_kind=source_kind),
    ]
    source_attention = build_source_attention(
        candidate=candidate,
        review=review,
        ai_recovery=ai_recovery,
        profile_decision=profile_decision,
        profile_proposal=profile_proposal,
        field_evidence=field_evidence,
        warnings=source_warnings,
    )

    result = {
        "status": "uploaded",
        "source": {
            "source_kind": source_kind,
            "filename": filename,
            "stored_path": str(stored_path.resolve()),
            "artifact_url": artifact_url_for_path(stored_path, paths),
            "sha256": digest,
            "size": len(content),
            "content_type": content_type,
            "metadata": metadata,
        },
        "extracted_text": combined_text,
        "ai_recovery": ai_recovery,
        "profile_proposal": profile_proposal,
        "candidate_intake": candidate,
        "review": review,
        "source_evidence": {
            "filename": filename,
            "kind": source_kind,
            "case_number": candidate.get("case_number", ""),
            "raw_case_number": candidate.get("raw_case_number", candidate.get("source_case_number", "")),
            "service_date": candidate.get("service_date", ""),
            "photo_metadata_date": candidate.get("photo_metadata_date", ""),
            "photo_metadata_city": metadata.get('photo_metadata_city', ''),
            "photo_metadata_origin": metadata.get('exif_date_source') or metadata.get('picker_date_source') or '',
            "photo_capture_timezone": metadata.get('picker_capture_timezone', ''),
            "recipient_email": candidate.get("recipient_email", ""),
            "service_place": candidate.get("service_place", ""),
            "question_count": len(review.get("questions") or []),
            "ai_status": ai_recovery.get("status", ""),
            "ai_attempted": bool(ai_recovery.get("attempted")),
            "ai_schema_name": ai_recovery.get("schema_name", ""),
            "ai_prompt_version": ai_recovery.get("prompt_version", ""),
            "auto_profile": profile_decision,
            "profile_evidence": profile_evidence,
            "field_evidence": field_evidence,
            "attention": source_attention,
            "profile_proposal": profile_proposal,
            "warnings": source_warnings,
            "rendered_page_urls": [item["artifact_url"] for item in metadata.get("rendered_pages", [])],
            "rendered_page_count": metadata.get("rendered_page_count", 0),
        },
        "send_allowed": False,
    }
    return _review_source_cases(result, paths)


def read_json_list(path: Path) -> list[dict[str, Any]]:
    resolved_path = resolve_json_path(path)
    if not resolved_path.exists():
        return []
    data = json.loads(resolved_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise IntakeError(f"Expected a JSON list at {resolved_path}")
    return data


def write_json_list(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_known_destinations(paths: AppPaths) -> list[dict[str, Any]]:
    return read_json_list(paths.known_destinations)


def _coerce_reference_lines(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        values = value
    else:
        values = re.split(r"[\n,]+", str(value))
    output: list[str] = []
    seen: set[str] = set()
    for item in values:
        text = str(item or "").strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        output.append(text)
    return output


def _coerce_positive_int(value: Any, *, field: str) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise IntakeError(f"{field} must be a positive whole number.") from exc
    if number <= 0:
        raise IntakeError(f"{field} must be greater than zero.")
    return number


def normalize_destination_record(payload: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    destination = str(payload.get("destination") or payload.get("name") or "").strip()
    if not destination:
        raise IntakeError("destination is required.")
    existing = existing or {}
    km_value = payload.get("km_one_way", payload.get("km", existing.get("km_one_way")))
    km_one_way = _coerce_positive_int(km_value, field="km_one_way")
    examples = _coerce_reference_lines(payload.get("institution_examples"))
    if not examples:
        examples = _coerce_reference_lines(existing.get("institution_examples"))
    notes = str(payload.get("notes", existing.get("notes", "")) or "").strip()
    return {
        "destination": destination,
        "institution_examples": examples,
        "km_one_way": km_one_way,
        "notes": notes,
    }


def _destination_upsert_context(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise IntakeError("Destination payload must be an object.")
    records = load_known_destinations(paths)
    destination_key = str(payload.get("destination") or payload.get("name") or "").strip().casefold()
    existing_index = next(
        (index for index, record in enumerate(records) if str(record.get("destination") or "").strip().casefold() == destination_key),
        None,
    )
    existing = records[existing_index] if existing_index is not None else None
    record = normalize_destination_record(payload, existing)
    change = reference_change_payload(
        reference_kind="destination",
        record_key=record["destination"],
        before=copy.deepcopy(existing) if existing is not None else None,
        after=record,
        reason=str(payload.get("change_reason") or ""),
    )
    return {
        "records": records,
        "existing_index": existing_index,
        "existing": existing,
        "record": record,
        "reference_change": change,
    }


def preview_known_destination_upsert(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    context = _destination_upsert_context(payload, paths)
    return {
        "status": "preview",
        "kind": "destination",
        "record": context["record"],
        "reference_change": context["reference_change"],
        "write_allowed": False,
        "send_allowed": False,
    }


def upsert_known_destination(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    context = _destination_upsert_context(payload, paths)
    records = context["records"]
    existing_index = context["existing_index"]
    record = context["record"]
    if existing_index is None:
        records.append(record)
    else:
        records[existing_index] = record
    write_json_list(paths.known_destinations, records)
    change = context["reference_change"]
    if change.get("changes"):
        append_profile_change_log(change, paths)
    return {
        "status": "saved",
        "kind": "destination",
        "record": record,
        "reference_change": change,
        "count": len(records),
        "send_allowed": False,
    }


def normalize_court_email_record(payload: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    key = str(payload.get("key") or "").strip()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", key):
        raise IntakeError("key is required and must use lowercase letters, numbers, and hyphens.")
    email = str(payload.get("email") or "").strip().lower()
    if not _looks_like_email(email):
        raise IntakeError("email must be a valid email address.")
    existing = existing or {}
    name = str(payload.get("name", existing.get("name", "")) or "").strip()
    if not name:
        raise IntakeError("name is required.")
    aliases = _coerce_reference_lines(payload.get("payment_entity_aliases"))
    if not aliases:
        aliases = _coerce_reference_lines(existing.get("payment_entity_aliases"))
    source = str(payload.get("source", existing.get("source", "")) or "").strip()
    return {
        "key": key,
        "name": name,
        "email": email,
        "payment_entity_aliases": aliases,
        "source": source,
    }


def _court_email_upsert_context(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise IntakeError("Court email payload must be an object.")
    records = read_json_list(paths.court_emails)
    key = str(payload.get("key") or "").strip()
    existing_index = next(
        (index for index, record in enumerate(records) if str(record.get("key") or "").strip() == key),
        None,
    )
    existing = records[existing_index] if existing_index is not None else None
    record = normalize_court_email_record(payload, existing)
    change = reference_change_payload(
        reference_kind="court_email",
        record_key=record["key"],
        before=copy.deepcopy(existing) if existing is not None else None,
        after=record,
        reason=str(payload.get("change_reason") or ""),
    )
    return {
        "records": records,
        "existing_index": existing_index,
        "existing": existing,
        "record": record,
        "reference_change": change,
    }


def preview_court_email_upsert(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    context = _court_email_upsert_context(payload, paths)
    return {
        "status": "preview",
        "kind": "court_email",
        "record": context["record"],
        "reference_change": context["reference_change"],
        "write_allowed": False,
        "send_allowed": False,
    }


def upsert_court_email(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    context = _court_email_upsert_context(payload, paths)
    records = context["records"]
    existing_index = context["existing_index"]
    record = context["record"]
    if existing_index is None:
        records.append(record)
    else:
        records[existing_index] = record
    write_json_list(paths.court_emails, records)
    change = context["reference_change"]
    if change.get("changes"):
        append_profile_change_log(change, paths)
    return {
        "status": "saved",
        "kind": "court_email",
        "record": record,
        "reference_change": change,
        "count": len(records),
        "send_allowed": False,
    }


def write_json_object(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


BACKUP_SCHEMA_VERSION = 1
BACKUP_KIND = "honorarios_local_backup"
BACKUP_RECENT_SECONDS = 24 * 60 * 60
LOCAL_BACKUP_RESTORE_PHRASE = "RESTORE LOCAL HONORARIOS BACKUP"


def backup_dataset_paths(paths: AppPaths) -> dict[str, tuple[Path, type]]:
    return {
        "personal_profiles": (paths.personal_profiles, dict),
        "service_profiles": (paths.service_profiles, dict),
        "court_emails": (paths.court_emails, list),
        "known_destinations": (paths.known_destinations, list),
        "duplicate_index": (paths.duplicate_index, list),
        "gmail_draft_log": (paths.draft_log, list),
        "request_exclusions": (exclusion_ledger_path(paths.duplicate_index), dict),
        "profile_change_log": (paths.profile_change_log, list),
    }


def read_backup_dataset(path: Path, expected_type: type) -> Any:
    if not path.exists():
        return {} if expected_type is dict else []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, expected_type):
        type_name = "object" if expected_type is dict else "list"
        raise IntakeError(f"Expected backup dataset source to be a JSON {type_name}: {path}")
    return data


def _read_backup_datasets(paths: AppPaths) -> dict[str, Any]:
    ledger = exclusion_ledger_path(paths.duplicate_index)
    try:
        # Preserve the same byte bound and duplicate-key validation as review.
        load_request_exclusions(ledger)
    except RequestExclusionError as exc:
        raise IntakeError(str(exc)) from exc
    datasets = {
        key: read_backup_dataset(path, expected_type)
        for key, (path, expected_type) in backup_dataset_paths(paths).items()
        if key != "request_exclusions" or path.exists()
    }
    if "request_exclusions" in datasets:
        try:
            validate_request_exclusion_payload(datasets["request_exclusions"])
        except RequestExclusionError as exc:
            raise IntakeError(str(exc)) from exc
    return datasets


def _merge_request_exclusion_backups(local: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    """An older backup cannot remove a later user decision or its source evidence."""
    validate_request_exclusion_payload(incoming)
    if local is None:
        return copy.deepcopy(incoming)
    validate_request_exclusion_payload(local)
    merged = {**copy.deepcopy(incoming), **copy.deepcopy(local)}
    for key in ("forms", "excluded_cases", "standing_exclusions"):
        rows, seen = [], set()
        for row in [*local.get(key, []), *incoming.get(key, [])]:
            identity = json.dumps(row, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
            if identity not in seen:
                rows.append(copy.deepcopy(row))
                seen.add(identity)
        if key in local or key in incoming:
            merged[key] = rows
    validate_request_exclusion_payload(merged)
    return merged


def backup_counts(datasets: dict[str, Any]) -> dict[str, int]:
    return {
        key: len(value) if isinstance(value, (dict, list)) else 0
        for key, value in datasets.items()
    }


def managed_backup_counts(paths: AppPaths) -> dict[str, int]:
    datasets = _read_backup_datasets(paths)
    datasets["gmail_attempts"] = load_attempts(paths.draft_log)
    return backup_counts(datasets)


def backup_file_records(paths: AppPaths) -> list[dict[str, Any]]:
    if not paths.backup_output_dir.exists():
        return []
    records: list[dict[str, Any]] = []
    for path in paths.backup_output_dir.glob("*backup-*.json"):
        if not path.is_file():
            continue
        stat = path.stat()
        created_at = datetime.fromtimestamp(stat.st_mtime, timezone.utc)
        prefix = path.name.split("-backup-", 1)[0]
        records.append({
            "path": path,
            "created_at": created_at,
            "size_bytes": stat.st_size,
            "prefix": prefix,
        })
    return sorted(records, key=lambda item: item["created_at"], reverse=True)


def backup_status_payload(paths: AppPaths) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    records = backup_file_records(paths)
    latest = records[0] if records else None
    age_seconds = int((now - latest["created_at"]).total_seconds()) if latest else None
    backup_recommended = latest is None or age_seconds is None or age_seconds > BACKUP_RECENT_SECONDS
    status = "recommended" if backup_recommended else "ready"
    if latest is None:
        message = "No local backup found. Export a backup before high-risk local edits."
    elif backup_recommended:
        message = "Latest local backup is older than 24 hours. Export a fresh backup before high-risk local edits."
    else:
        message = "Recent local backup found. Reference edits and restores have a current rollback point."
    return {
        "status": status,
        "message": message,
        "backup_recommended": backup_recommended,
        "latest_backup_file": str(latest["path"]) if latest else "",
        "latest_backup_created_at": latest["created_at"].isoformat() if latest else "",
        "latest_backup_age_seconds": age_seconds,
        "latest_backup_size_bytes": latest["size_bytes"] if latest else 0,
        "latest_backup_prefix": latest["prefix"] if latest else "",
        "backup_file_count": len(records),
        "managed_counts": managed_backup_counts(paths),
        "recent_threshold_seconds": BACKUP_RECENT_SECONDS,
        "send_allowed": False,
    }


def diagnostics_status_payload() -> dict[str, Any]:
    checks = [
        {
            "key": "default_live_smoke",
            "label": "Default live smoke",
            "description": "Checks the LegalPDF-style landmarks, draft-only API contract, AI/Google Photos status, public readiness, and diagnostics status.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --json",
            "effect": "read_only",
            "writes": "none",
        },
        {
            "key": "source_upload_smoke",
            "label": "Source upload smoke",
            "description": "Uploads disposable synthetic photo/PDF sources through the API and checks Source Evidence plus Review Attention without preparing artifacts.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --source-upload-checks --json",
            "effect": "synthetic_upload_only",
            "writes": "synthetic source-preview artifacts only",
        },
        {
            "key": "supporting_attachment_smoke",
            "label": "Supporting attachment smoke",
            "description": "Uploads a disposable synthetic declaration/proof PDF through the attachment API and checks it remains evidence-only.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --supporting-attachment-checks --json",
            "effect": "synthetic_upload_only",
            "writes": "synthetic supporting-attachment artifact only",
        },
        {
            "key": "runtime_doctor",
            "label": "Python runtime doctor",
            "description": "Read-only dependencies check for the active Python runtime before running browser, adapter, or Gmail smoke commands.",
            "command_template": "python scripts/runtime_doctor.py --json",
            "effect": "read_only_runtime_dependencies",
            "writes": "none",
        },
        {
            "key": "isolated_source_upload_smoke",
            "label": "Isolated source upload smoke",
            "description": "Runs the same upload evidence checks in a temporary synthetic runtime so private local data and output folders are untouched.",
            "command_template": "python scripts/isolated_app_smoke.py --source-upload-checks --json",
            "effect": "temporary_isolated_runtime",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "isolated_supporting_attachment_smoke",
            "label": "Isolated supporting attachment smoke",
            "description": "Runs declaration/proof attachment evidence checks in a temporary synthetic runtime so private source-upload folders stay untouched.",
            "command_template": "python scripts/isolated_app_smoke.py --supporting-attachment-checks --json",
            "effect": "temporary_isolated_runtime",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "legalpdf_adapter_readiness",
            "label": "LegalPDF adapter readiness",
            "description": "Read-only first check for future LegalPDF callers: validates /api/health and the adapter contract without uploading, preparing PDFs, recording drafts, or calling Gmail.",
            "command_template": "python scripts/legalpdf_adapter_caller.py --base-url {base_url} --readiness-only --json",
            "effect": "read_only_adapter_readiness",
            "writes": "none",
        },
        {
            "key": "isolated_adapter_contract_smoke",
            "label": "LegalPDF adapter contract smoke",
            "description": "Runs the future LegalPDF caller sequence in a temporary synthetic runtime: source upload, numbered-answer review recovery, packet preflight, prepare, stale prepared-review rejection, Manual Draft Handoff, and local draft recording with no Gmail network call.",
            "command_template": "python scripts/isolated_app_smoke.py --adapter-contract-checks --json",
            "effect": "temporary_isolated_runtime_adapter_contract",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "isolated_gmail_api_smoke",
            "label": "Advanced/future Gmail Draft API smoke",
            "description": "Advanced future OAuth path check: runs fake Gmail drafts.create against a temporary synthetic runtime, verifies local draft-log and duplicate-index updates, then checks a read-only reconciliation mismatch without contacting Google. The recommended daily path remains Manual Draft Handoff.",
            "command_template": "python scripts/isolated_app_smoke.py --gmail-api-checks --json",
            "effect": "temporary_isolated_runtime_fake_gmail",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_smoke",
            "label": "Browser/IAB review smoke",
            "description": "Uses the Codex in-app Browser runner for the review drawer and batch UI path without local file uploads.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --browser-click-through --browser-iab-click-through --json",
            "effect": "browser_ui_only",
            "writes": "none",
        },
        {
            "key": "browser_iab_upload_smoke",
            "label": "Browser/IAB upload smoke",
            "description": "Uses the Codex in-app Browser runner to try disposable local photo/PDF upload evidence; reports a clean tooling blocker when safe file-input support is unavailable.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --browser-click-through --browser-iab-click-through --browser-upload-photo --browser-upload-pdf --json",
            "effect": "browser_ui_only",
            "writes": "synthetic source-preview artifacts only",
        },
        {
            "key": "browser_iab_supporting_attachment_smoke",
            "label": "Browser/IAB attachment smoke",
            "description": "Uses the Codex in-app Browser runner to upload a disposable declaration through the Supporting proof UI and verify it remains evidence-only.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --browser-click-through --browser-iab-click-through --browser-upload-supporting-attachment --json",
            "effect": "browser_synthetic_upload_only",
            "writes": "synthetic supporting-attachment artifact only",
        },
        {
            "key": "browser_iab_answer_apply_smoke",
            "label": "Browser/IAB answers and apply history smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated runtime, applies compact numbered answers, and checks LegalPDF Apply History, Detail, and read-only Restore Plan surfaces without preparing PDFs or writing local records.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-answer-questions --browser-apply-history --json",
            "effect": "temporary_isolated_runtime_browser_ui",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_supporting_attachment_stale_smoke",
            "label": "Browser/IAB Supporting proof stale smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated runtime, prepares a synthetic replacement, builds the Manual Draft Handoff packet, then uploads a Supporting proof and verifies prepared Gmail surfaces go stale.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-correction-mode --browser-prepare-replacement --browser-supporting-attachment-stale --json",
            "effect": "temporary_isolated_runtime_browser_artifacts",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_record_helper_smoke",
            "label": "Browser/IAB record helper smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated runtime, prepares a synthetic replacement, parses fake Gmail _create_draft IDs, proves the handoff checklist gates one-click recording, and autofills local record fields without recording or calling Gmail.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-correction-mode --browser-prepare-replacement --browser-record-helper --json",
            "effect": "temporary_isolated_runtime_browser_artifacts",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "python_browser_record_helper_smoke",
            "label": "Python browser record helper smoke",
            "description": "Runs the optional Python Playwright browser runner against an isolated runtime, prepares a synthetic replacement, parses fake Gmail _create_draft IDs, proves the handoff checklist gates one-click recording, and autofills local record fields without recording or calling Gmail.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-click-through --browser-correction-mode --browser-prepare-replacement --browser-record-helper --json",
            "effect": "temporary_isolated_runtime_python_browser_artifacts",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_profile_proposal_smoke",
            "label": "Browser/IAB profile proposal smoke",
            "description": "Uses the Codex in-app Browser runner to recover an unknown recurring pattern, preview the proposed Service profile in the guarded editor, and verify LegalPDF import gates without saving.",
            "command_template": "python scripts/local_app_smoke.py --base-url {base_url} --browser-click-through --browser-iab-click-through --browser-profile-proposal --json",
            "effect": "browser_ui_only",
            "writes": "none",
        },
        {
            "key": "browser_iab_recent_work_lifecycle_smoke",
            "label": "Browser/IAB Recent Work lifecycle smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated seeded draft history and verifies Recent Work lifecycle controls without clicking Gmail verify or local status writes.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-recent-work-lifecycle --json",
            "effect": "temporary_isolated_runtime_browser_ui",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_recent_work_reconciliation_smoke",
            "label": "Browser/IAB Recent Work reconciliation smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated seeded draft history with fake Gmail mode, clicks the Recent Work read-only verify action, and checks users.drafts.get not_found reconciliation without local status writes.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-recent-work-reconciliation --json",
            "effect": "temporary_isolated_runtime_fake_gmail_browser",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_manual_handoff_stale_smoke",
            "label": "Browser/IAB Manual Draft Handoff stale smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated runtime, prepares a synthetic replacement, builds the Manual Draft Handoff packet, then verifies intake changes clear stale handoff and record-helper state.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-correction-mode --browser-prepare-replacement --browser-manual-handoff-stale --json",
            "effect": "temporary_isolated_runtime_browser_artifacts",
            "writes": "temporary synthetic runtime only",
        },
        {
            "key": "browser_iab_gmail_api_smoke",
            "label": "Browser/IAB fake Gmail Draft API smoke",
            "description": "Runs the Codex in-app Browser runner against an isolated runtime with fake Gmail mode, creates a synthetic draft through users.drafts.create, then verifies it read-only through users.drafts.get without contacting Google.",
            "command_template": "python scripts/isolated_app_smoke.py --browser-iab-click-through --browser-gmail-api-create --json",
            "effect": "temporary_isolated_runtime_fake_gmail_browser",
            "writes": "temporary synthetic runtime only",
        },
    ]
    return {
        "status": "ready",
        "message": "Local diagnostics are available. Start with the source upload smoke after changing upload, recovery, Source Evidence, or Review Attention behavior.",
        "recommended_next_check": "source_upload_smoke",
        "gmail_action": "_create_draft",
        "draft_only": True,
        "send_allowed": False,
        "write_allowed": False,
        "managed_data_changed": False,
        "checks": checks,
    }


def _backup_payload_unlocked(paths: AppPaths) -> dict[str, Any]:
    datasets = _read_backup_datasets(paths)
    # The first-run legacy profile is usable without a saved store; back it up
    # as a valid explicit store rather than installing an unreadable {} later.
    if not paths.personal_profiles.exists():
        datasets["personal_profiles"] = load_personal_profiles(paths)
    attempts = load_attempts(paths.draft_log)
    datasets["gmail_attempts"] = attempts
    capsules = export_recovery_capsules(attempts, paths)
    warnings = _backup_recovery_warnings(capsules, attempts)
    return {
        "kind": BACKUP_KIND,
        "schema_version": BACKUP_SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "datasets": datasets,
        "gmail_attempt_recovery": capsules,
        "warnings": warnings,
        "counts": backup_counts(datasets),
        "contains_private_local_data": True,
        "notes": "Local honorários backup for private app data. Do not publish this file.",
        "send_allowed": False,
    }


def backup_payload(paths: AppPaths) -> dict[str, Any]:
    with runtime_lock(paths.draft_log):
        return _backup_payload_unlocked(paths)


def _backup_recovery_warnings(capsules: dict[str, Any] | None, attempts: list[dict[str, Any]]) -> list[str]:
    entries = {row["attempt_id"]: row for row in (capsules or {}).get("entries", [])}
    incomplete = [row for row in attempts if row["state"] not in TERMINAL and (
        row["attempt_id"] not in entries or entries[row["attempt_id"]].get("omitted")
        or {item["path"] for item in entries[row["attempt_id"]].get("artifacts", [])} != set(artifact_bindings(row)))]
    warnings = ["This backup includes local records and pending Gmail recovery files, not a complete document archive or Gmail credentials."]
    if incomplete:
        warnings.append(f"{len(incomplete)} pending Gmail attempt(s) lack some original reviewed files. Duplicate protection is preserved; keep the original files or obtain a complete backup before finishing local recording on another computer.")
    return warnings


def write_backup_file(backup: dict[str, Any], paths: AppPaths, *, prefix: str = "honorarios-backup") -> Path:
    paths.backup_output_dir.mkdir(parents=True, exist_ok=True)
    path = paths.backup_output_dir / f"{prefix}-{timestamp_slug()}-{secrets.token_hex(4)}.json"
    atomic_write_json(path, backup)
    return path


def export_local_backup(paths: AppPaths) -> dict[str, Any]:
    with runtime_lock(paths.draft_log):
        backup = _backup_payload_unlocked(paths)
        backup_file = write_backup_file(backup, paths)
    return {
        "status": "exported",
        "message": "Local backup exported. Keep this file private. " + " ".join(backup["warnings"]),
        "warnings": backup["warnings"],
        "backup_file": str(backup_file),
        "backup": backup,
        "counts": backup["counts"],
        "backup_status": backup_status_payload(paths),
        "send_allowed": False,
    }


def parse_backup_input(payload: dict[str, Any]) -> dict[str, Any]:
    raw_backup = payload.get("backup")
    if raw_backup is None:
        backup_json = str(payload.get("backup_json") or "").strip()
        if not backup_json:
            raise IntakeError("Missing backup JSON.")
        try:
            raw_backup = json.loads(backup_json)
        except json.JSONDecodeError as exc:
            raise IntakeError(f"Backup JSON is invalid: {exc}") from exc
    if not isinstance(raw_backup, dict):
        raise IntakeError("Backup must be a JSON object.")
    return raw_backup


def validate_backup_payload(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    backup = parse_backup_input(payload)
    if backup.get("kind") != BACKUP_KIND:
        raise IntakeError("Backup kind is not supported.")
    if backup.get("schema_version") != BACKUP_SCHEMA_VERSION:
        raise IntakeError("Backup schema_version is not supported.")
    datasets = backup.get("datasets")
    if not isinstance(datasets, dict):
        raise IntakeError("Backup must include a datasets object.")

    allowed = backup_dataset_paths(paths)
    unknown = sorted(set(datasets) - set(allowed) - {"gmail_attempts"})
    if unknown:
        raise IntakeError(f"Backup contains unsupported dataset(s): {', '.join(unknown)}")
    if not datasets:
        raise IntakeError("Backup does not contain any restorable datasets.")

    validated: dict[str, Any] = {}
    for key, value in datasets.items():
        if key == "gmail_attempts":
            validated[key] = validate_attempts(value)
            continue
        expected_type = allowed[key][1]
        if not isinstance(value, expected_type):
            type_name = "object" if expected_type is dict else "list"
            raise IntakeError(f"Backup dataset {key} must be a JSON {type_name}.")
        if key == "personal_profiles":
            profiles = value.get("profiles")
            records = list(profiles.values()) if isinstance(profiles, dict) else profiles
            if not isinstance(records, list) or not records or not all(isinstance(row, dict) for row in records):
                raise IntakeError("Backup personal profiles have an invalid structure. Keep at least one editable profile before restoring.")
        if key == "request_exclusions":
            try:
                validate_request_exclusion_payload(value)
            except RequestExclusionError as exc:
                raise IntakeError(str(exc)) from exc
        validated[key] = value

    attempts = validated.get("gmail_attempts", [])
    capsules = validate_capsules(backup.get("gmail_attempt_recovery"), attempts)
    for key in ("gmail_draft_log", "duplicate_index"):
        if key in validated:
            merge_history([], validated[key], duplicate=key == "duplicate_index")
    validate_history_coverage(validated)
    for attempt in attempts:
        if attempt["state"] == "recorded":
            draft_id = attempt["gmail_result"]["draft_id"]
            log = next((row for row in validated.get("gmail_draft_log", []) if row.get("draft_id") == draft_id), None)
            if not log or log.get("message_id") != attempt["gmail_result"]["message_id"]:
                raise IntakeError("Backup recorded Gmail attempt is missing its draft history. Restore a complete backup.")
            if sorted(request_identity_key(row) for row in attempt["requests"]) != sorted(request_identity_key(row) for row in log.get("underlying_requests") or [log]):
                raise IntakeError("Backup recorded Gmail attempt does not match its draft history requests.")

    return {
        "backup": backup,
        "datasets": validated,
        "counts": backup_counts(validated),
        "dataset_names": list(validated.keys()),
        "capsules": capsules,
        "warnings": _backup_recovery_warnings(backup.get("gmail_attempt_recovery"), attempts),
    }


def preview_local_backup_import(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    validation = validate_backup_payload(payload, paths)
    return {
        "status": "ready",
        "message": "Backup import is valid. Preview only; no local files were changed. Existing Gmail attempts and newer draft history will be preserved. " + " ".join(validation["warnings"]),
        "warnings": validation["warnings"],
        "counts": validation["counts"],
        "dataset_names": validation["dataset_names"],
        "restore_requirements": {
            "confirmation_phrase": LOCAL_BACKUP_RESTORE_PHRASE,
            "required_fields": ["confirm_restore", "confirmation_phrase", "restore_reason"],
        },
        "write_allowed": False,
        "send_allowed": False,
    }


def _parse_profile_mapping_text(value: Any) -> dict[str, str]:
    if value in (None, ""):
        return {}
    if isinstance(value, dict):
        return {
            str(source or "").strip(): str(target or "").strip()
            for source, target in value.items()
            if str(source or "").strip() and str(target or "").strip()
        }
    mappings: dict[str, str] = {}
    for raw_line in str(value).splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "->" in line:
            source, target = line.split("->", 1)
        elif "=" in line:
            source, target = line.split("=", 1)
        elif ":" in line:
            source, target = line.split(":", 1)
        else:
            raise IntakeError(f"Profile mapping must use source=target or source -> target: {line}")
        source_key = source.strip()
        target_key = target.strip()
        if not source_key or not target_key:
            raise IntakeError(f"Profile mapping is incomplete: {line}")
        mappings[source_key] = target_key
    return mappings


def _action_for_record(current: Any, incoming: Any) -> str:
    if current is None:
        return "create"
    if stable_json_hash(current) == stable_json_hash(incoming):
        return "unchanged"
    return "update"


def _action_summary(rows: list[dict[str, Any]]) -> dict[str, int]:
    summary = {"create": 0, "update": 0, "unchanged": 0}
    for row in rows:
        action = str(row.get("action") or "")
        if action in summary:
            summary[action] += 1
    return summary


def _profile_import_preview_rows(
    *,
    current_profiles: dict[str, Any],
    incoming_profiles: dict[str, Any],
    mappings: dict[str, str],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source_key in sorted(incoming_profiles):
        incoming_record = incoming_profiles[source_key]
        if not isinstance(incoming_record, dict):
            raise IntakeError(f"Incoming service profile must be an object: {source_key}")
        target_key = mappings.get(source_key, source_key)
        if not re.fullmatch(r"[a-z][a-z0-9_]*", target_key):
            raise IntakeError(f"Target profile key is invalid: {target_key}")
        current_record = current_profiles.get(target_key)
        action = _action_for_record(current_record, incoming_record)
        changes = diff_json_values(current_record or {}, incoming_record) if action == "update" else []
        rows.append({
            "source_key": source_key,
            "target_key": target_key,
            "mapped": target_key != source_key,
            "action": action,
            "incoming_description": str(incoming_record.get("description") or ""),
            "current_description": str((current_record or {}).get("description") or ""),
            "change_count": len(changes),
            "changes": changes[:20],
            "incoming_hash": stable_json_hash(incoming_record),
            "current_hash": stable_json_hash(current_record) if current_record is not None else "",
        })
    return rows


def _court_email_import_preview_rows(
    *,
    current_court_emails: list[dict[str, Any]],
    incoming_court_emails: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    current_by_key = {
        str(record.get("key") or "").strip(): record
        for record in current_court_emails
        if str(record.get("key") or "").strip()
    }
    for incoming_raw in incoming_court_emails:
        if not isinstance(incoming_raw, dict):
            raise IntakeError("Incoming court email records must be objects.")
        source_key = str(incoming_raw.get("key") or "").strip()
        current_record = current_by_key.get(source_key)
        incoming_record = normalize_court_email_record(incoming_raw, current_record)
        action = _action_for_record(current_record, incoming_record)
        changes = diff_json_values(current_record or {}, incoming_record) if action == "update" else []
        rows.append({
            "key": incoming_record["key"],
            "action": action,
            "name": incoming_record.get("name", ""),
            "incoming_email": incoming_record.get("email", ""),
            "current_email": str((current_record or {}).get("email") or ""),
            "incoming_aliases": incoming_record.get("payment_entity_aliases", []),
            "current_aliases": (current_record or {}).get("payment_entity_aliases", []),
            "change_count": len(changes),
            "changes": changes[:20],
            "incoming_hash": stable_json_hash(incoming_record),
            "current_hash": stable_json_hash(current_record) if current_record is not None else "",
        })
    return rows


def preview_legalpdf_import(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    validation = validate_backup_payload(payload, paths)
    datasets = validation["datasets"]
    profile_mappings = _parse_profile_mapping_text(
        payload.get("profile_mappings", payload.get("profile_mapping_text", payload.get("profile_mappings_text")))
    )
    current_profiles = load_profiles(paths.service_profiles)
    current_court_emails = read_json_list(paths.court_emails)
    incoming_profiles = datasets.get("service_profiles", {})
    incoming_court_emails = datasets.get("court_emails", [])
    if not isinstance(incoming_profiles, dict):
        raise IntakeError("Incoming service_profiles dataset must be a JSON object.")
    if not isinstance(incoming_court_emails, list):
        raise IntakeError("Incoming court_emails dataset must be a JSON list.")

    profile_rows = _profile_import_preview_rows(
        current_profiles=current_profiles,
        incoming_profiles=incoming_profiles,
        mappings=profile_mappings,
    )
    court_rows = _court_email_import_preview_rows(
        current_court_emails=current_court_emails,
        incoming_court_emails=incoming_court_emails,
    )
    return {
        "status": "previewed",
        "message": "LegalPDF integration import preview is ready. No local files were changed.",
        "counts": validation["counts"],
        "dataset_names": validation["dataset_names"],
        "profile_mappings": profile_rows,
        "profile_action_summary": _action_summary(profile_rows),
        "court_email_differences": court_rows,
        "court_email_action_summary": _action_summary(court_rows),
        "mapping_count": len(profile_mappings),
        "write_allowed": False,
        "send_allowed": False,
    }


def legalpdf_adapter_contract(paths: AppPaths) -> dict[str, Any]:
    """Return the read-only integration boundary for a future LegalPDF adapter."""
    return {
        "status": "ready",
        "contract_version": LEGALPDF_ADAPTER_CONTRACT_VERSION,
        "generated_on": app_current_date(),
        "purpose": "Stable read-only contract for a future LegalPDF Translate caller to use this standalone honorários workflow without copying internals.",
        "documentation": "docs/legalpdf-adapter-contract.md",
        "standalone_app": "LegalPDF Honorários",
        "bootstrap_endpoint": "/api/bootstrap",
        "mountable_router": "honorarios_app.router:build_honorarios_api_router",
        "legalpdf_write_allowed": False,
        "write_allowed": False,
        "send_allowed": False,
        "draft_only": True,
        "managed_data_changed": False,
        "recommended_gmail_mode": "manual_handoff",
        "gmail_boundary": {
            "primary": "Build a Manual Draft Handoff packet from a prepared payload, create the Gmail draft outside this app, then record returned draft identifiers locally after the handoff checklist is reviewed.",
            "optional_later": "When OAuth is connected, this app may create drafts through its guarded Gmail Draft API path. This contract does not require that path.",
            "required_tool": "_create_draft",
            "attachment_files_shape": "array_of_absolute_existing_paths",
            "local_recording_requires_reviewed_handoff": True,
            "draft_only": True,
            "send_allowed": False,
        },
        "optional_gmail_draft_api_boundary": {
            "status": "optional",
            "purpose": "Describe the in-app OAuth path for callers that intentionally choose this app's guarded Gmail Draft API helper instead of Manual Draft Handoff.",
            "create_endpoint": "/api/gmail/drafts/create",
            "verify_endpoint": "/api/gmail/drafts/verify",
            "create_action": "users.drafts.create",
            "verify_action": "users.drafts.get",
            "required_fields_source": "prepared_review_binding.gmail_api_create_required_fields",
            "requires_current_prepared_review": True,
            "requires_gmail_handoff_reviewed": True,
            "records_local_draft_after_create": True,
            "blocks_duplicates_before_gmail_call": True,
            "verify_read_only": True,
            "verify_local_records_changed": False,
            "draft_only": True,
            "send_allowed": False,
            "forbidden_actions": [
                "users.messages.send",
                "users.drafts.send",
                "users.messages.trash",
                "users.messages.delete",
                "users.messages.list",
                "users.drafts.delete",
            ],
        },
        "prepared_review_binding": {
            "purpose": "Bind preflight, prepared artifacts, Manual Draft Handoff, Gmail Draft API creation, and fast local recording to the same reviewed payload/manifest fingerprint.",
            "preflight_response_field": "preflight_review",
            "prepare_request_field": "preflight_review",
            "prepare_response_field": "prepared_review",
            "handoff_required_fields": [
                "payload",
                "prepared_manifest",
                "prepared_review_token",
                "review_fingerprint",
            ],
            "record_required_fields": [
                "payload",
                "prepared_manifest",
                "prepared_review_token",
                "review_fingerprint",
                "gmail_handoff_reviewed",
                "draft_id",
                "message_id",
                "thread_id",
            ],
            "gmail_api_create_required_fields": [
                "payload",
                "prepared_manifest",
                "prepared_review_token",
                "review_fingerprint",
                "gmail_handoff_reviewed",
            ],
            "stale_after_payload_or_manifest_change": True,
            "local_workflow_guard_only": True,
            "send_allowed": False,
        },
        "sequence": [
            {
                "step": 1,
                "name": "recover_source_or_start_blank",
                "endpoint": "/api/sources/upload",
                "method": "POST",
                "required_request_fields": ["file", "source_kind"],
                "response_fields": ["status", "candidate_intake", "source_evidence"],
                "effect": "stores source evidence in this app only",
                "notes": "Use local PDF/photo upload evidence or manual entry. LegalPDF should not write its own honorários files directly.",
            },
            {
                "step": 2,
                "name": "review_intake",
                "endpoint": "/api/review",
                "method": "POST",
                "required_request_fields": ["intake"],
                "response_fields": ["status", "effective_intake", "questions", "question_text", "draft_text"],
                "effect": "read_only",
                "notes": "Classifies translation set-asides, applies profile/default evidence, returns Portuguese draft text and numbered questions.",
            },
            {
                "step": 3,
                "name": "apply_numbered_answers_when_needed",
                "endpoint": "/api/review/apply-answers",
                "method": "POST",
                "required_request_fields": ["intake", "answers"],
                "response_fields": ["status", "effective_intake", "applied_fields", "draft_text"],
                "effect": "read_only_intake_update_in_request_context",
                "notes": "Compact answers rerun normal review and do not bypass duplicates, date conflicts, recipient checks, or draft-only safeguards.",
            },
            {
                "step": 4,
                "name": "check_batch_preflight",
                "endpoint": "/api/prepare/preflight",
                "method": "POST",
                "required_request_fields": ["intakes", "packet_mode"],
                "response_fields": [
                    "preflight_review.review_fingerprint",
                    "preflight_review.preflight_review_token",
                ],
                "effect": "read_only",
                "notes": "Validate all queued requests before any PDF, payload, manifest, or draft record is written.",
            },
            {
                "step": 5,
                "name": "prepare_artifacts",
                "endpoint": "/api/prepare",
                "method": "POST",
                "required_request_fields": ["intakes", "packet_mode", "preflight_review"],
                "response_fields": [
                    "prepared_review.manifest",
                    "prepared_review.prepared_review_token",
                    "prepared_review.review_fingerprint",
                    "prepared_review.payload_paths",
                    "items[].draft_payload",
                    "packet.draft_payload",
                ],
                "effect": "writes_this_app_output_only",
                "notes": "Creates PDFs, PNG previews when available, manifests, and draft payloads after review/preflight succeeds.",
            },
            {
                "step": 6,
                "name": "build_manual_handoff_packet",
                "endpoint": "/api/gmail/manual-handoff",
                "method": "POST",
                "required_request_fields": [
                    "payload",
                    "prepared_manifest",
                    "prepared_review_token",
                    "review_fingerprint",
                ],
                "response_fields": ["status", "copyable_prompt", "attachment_files", "attachment_sha256"],
                "effect": "read_only",
                "notes": "Reloads and validates the prepared payload, then returns copy-ready draft-only handoff text with attachment names and hashes.",
            },
            {
                "step": 7,
                "name": "record_created_draft",
                "endpoint": "/api/drafts/record",
                "method": "POST",
                "required_request_fields": [
                    "payload",
                    "prepared_manifest",
                    "prepared_review_token",
                    "review_fingerprint",
                    "gmail_handoff_reviewed",
                    "draft_id",
                    "message_id",
                    "thread_id",
                ],
                "response_fields": ["status", "draft_id", "message_id", "thread_id", "recorded_duplicate_count"],
                "effect": "writes_this_app_duplicate_and_draft_logs",
                "notes": "Use only after the Gmail draft exists and the PDF preview plus exact draft args were reviewed.",
            },
        ],
        "caller_responsibilities": [
            "Treat prepared artifacts as stale after any source, review, profile, queue, packet-mode, or intake change.",
            "Show numbered missing questions to the user and rerun review after answers.",
            "Stop for translation or word-count sources instead of generating an interpreting request.",
            "Stop for metadata/document date conflicts unless the date is explicitly user-confirmed.",
            "Respect duplicate-index and active-draft blockers; use correction mode only with a short reason.",
            "Use packet underlying_requests when one Gmail draft covers multiple requerimentos.",
            "Never write to LegalPDF Translate from this app contract.",
        ],
        "authoritative_sources": [
            "this_project_pdf_generator",
            "this_project_duplicate_index",
            "this_project_service_profiles",
            "this_project_personal_profiles",
            "this_project_gmail_draft_payload_validator",
        ],
        "forbidden_capabilities": [
            "gmail_message_sending",
            "gmail_draft_sending",
            "gmail_trash_or_delete",
            "gmail_mailbox_search",
            "legalpdf_translate_writes",
            "direct_duplicate_index_bypass",
            "direct_pdf_generation_without_review",
        ],
        "safety_flags": {
            "translation_set_aside_before_questions": True,
            "numbered_questions_required": True,
            "metadata_conflicts_block_generation": True,
            "duplicates_block_generation": True,
            "active_drafts_block_generation_without_correction": True,
            "packet_underlying_requests_required": True,
            "manual_handoff_primary_when_gmail_oauth_disconnected": True,
            "secret_free": True,
        },
        "profiles": {
            "personal_profiles": "Selected personal profile supplies applicant, address, IBAN/payment wording, IVA/IRS, travel origin, and personal distances.",
            "service_profiles": "Auto-detected or explicitly selected service profile supplies payment/service-place pattern, recipient, and transport defaults.",
        },
        "paths_are_contractual": False,
        "private_runtime_files_exposed": False,
        "send_allowed": False,
    }


def _markdown_table(headers: list[str], rows: list[list[Any]]) -> str:
    def cell(value: Any) -> str:
        text = str(value if value is not None else "").replace("\n", " ").strip()
        return text.replace("|", "\\|")

    lines = [
        "| " + " | ".join(cell(header) for header in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    for row in rows:
        lines.append("| " + " | ".join(cell(value) for value in row) + " |")
    return "\n".join(lines)


def legalpdf_import_report_markdown(preview: dict[str, Any]) -> str:
    profile_rows = preview.get("profile_mappings") or []
    court_rows = preview.get("court_email_differences") or []
    lines = [
        "# LegalPDF Integration Preview Report",
        "",
        preview.get("message") or "Preview report.",
        "",
        "No local reference files were changed. This report is private runtime output.",
        "",
        "## Dataset Counts",
        "",
        _markdown_table(
            ["Dataset", "Records"],
            [[key, value] for key, value in sorted((preview.get("counts") or {}).items())],
        ),
        "",
        "## Profile Mappings",
        "",
        _markdown_table(
            ["Mapping", "Source", "Target", "Action", "Incoming description", "Changes"],
            [
                [
                    f"{row.get('source_key', '')} -> {row.get('target_key', '')}",
                    row.get("source_key", ""),
                    row.get("target_key", ""),
                    row.get("action", ""),
                    row.get("incoming_description", ""),
                    row.get("change_count", 0),
                ]
                for row in profile_rows
            ],
        ),
        "",
        "## Court Email Differences",
        "",
        _markdown_table(
            ["Key", "Action", "Incoming email", "Current email", "Name", "Changes"],
            [
                [
                    row.get("key", ""),
                    row.get("action", ""),
                    row.get("incoming_email", ""),
                    row.get("current_email", ""),
                    row.get("name", ""),
                    row.get("change_count", 0),
                ]
                for row in court_rows
            ],
        ),
        "",
        "## Safety",
        "",
        "- `write_allowed`: false",
        "- `send_allowed`: false",
        "- Reference files, duplicate indexes, Gmail draft logs, and Gmail itself are untouched.",
        "",
    ]
    return "\n".join(lines)


def _profile_checklist_task(row: dict[str, Any]) -> dict[str, Any]:
    source_key = str(row.get("source_key") or "").strip()
    target_key = str(row.get("target_key") or source_key).strip()
    action = str(row.get("action") or "").strip()
    mapping = f"{source_key} -> {target_key}" if source_key and target_key and source_key != target_key else target_key or source_key
    change_count = int(row.get("change_count") or 0)
    if action == "create":
        task_action = "create"
        title = f"Create service profile {target_key}."
        detail = f"Review the incoming LegalPDF profile {source_key} and add a sanitized honorários profile only when it matches this project's PDF-only rules."
    elif action == "update":
        task_action = "review_update"
        title = f"Review service profile mapping {mapping}."
        detail = f"Reconcile {change_count} proposed profile change{'' if change_count == 1 else 's'} before any future adapter import."
    elif action == "unchanged":
        task_action = "verify_unchanged"
        title = f"Verify unchanged service profile {mapping}."
        detail = "No data change is proposed; keep this as evidence that the LegalPDF and honorários profile already align."
    else:
        task_action = "review"
        title = f"Review service profile {mapping}."
        detail = "Unknown preview action; review this row manually before any future integration work."
    return {
        "category": "service_profile",
        "action": task_action,
        "title": title,
        "detail": detail,
        "source_key": source_key,
        "target_key": target_key,
        "change_count": change_count,
        "blocking": False,
    }


def _court_email_checklist_task(row: dict[str, Any]) -> dict[str, Any]:
    key = str(row.get("key") or "").strip()
    action = str(row.get("action") or "").strip()
    incoming_email = str(row.get("incoming_email") or "").strip()
    current_email = str(row.get("current_email") or "").strip()
    change_count = int(row.get("change_count") or 0)
    if action == "create":
        task_action = "create"
        title = f"Add court email alias {key}."
        detail = f"Review and add {incoming_email} only if it is the correct payment-entity recipient for this workflow."
    elif action == "update":
        task_action = "review_update"
        title = f"Review court email {key}."
        detail = f"Compare current {current_email or 'blank'} with incoming {incoming_email or 'blank'} across {change_count} proposed change{'' if change_count == 1 else 's'}."
    elif action == "unchanged":
        task_action = "verify_unchanged"
        title = f"Verify unchanged court email {key}."
        detail = "No court-email change is proposed; keep this as evidence for a later LegalPDF adapter."
    else:
        task_action = "review"
        title = f"Review court email {key}."
        detail = "Unknown preview action; review this row manually before any future integration work."
    return {
        "category": "court_email",
        "action": task_action,
        "title": title,
        "detail": detail,
        "source_key": key,
        "target_key": key,
        "incoming_email": incoming_email,
        "current_email": current_email,
        "change_count": change_count,
        "blocking": False,
    }


PROFILE_DEFAULT_REMOVAL_BLOCK_PREFIXES = (
    "defaults.addressee",
    "defaults.payment_entity",
    "defaults.recipient_email",
    "defaults.court_email_key",
    "defaults.service_entity",
    "defaults.service_entity_type",
    "defaults.entities_differ",
    "defaults.service_place",
    "defaults.service_place_phrase",
    "defaults.transport",
    "defaults.closing_city",
)


def _change_path_is_required_profile_default(path: str) -> bool:
    path = str(path or "").strip()
    return any(path == prefix or path.startswith(f"{prefix}.") for prefix in PROFILE_DEFAULT_REMOVAL_BLOCK_PREFIXES)


def _removed_required_profile_default_paths(row: dict[str, Any]) -> list[str]:
    def removed_leaf_paths(path: str, value: Any) -> list[str]:
        if isinstance(value, dict):
            leaves: list[str] = []
            for key, child in value.items():
                leaves.extend(removed_leaf_paths(f"{path}.{key}", child))
            return leaves or [path]
        return [path]

    paths: list[str] = []
    for change in row.get("changes") or []:
        if not isinstance(change, dict):
            continue
        path = str(change.get("path") or "")
        if change.get("change") == "removed" and _change_path_is_required_profile_default(path):
            paths.extend(removed_leaf_paths(path, change.get("before")))
    return sorted(dict.fromkeys(paths))


def _is_test_email(email: str) -> bool:
    value = str(email or "").strip().casefold()
    if not value or "@" not in value:
        return False
    domain = value.rsplit("@", 1)[-1]
    return domain.endswith(".test") or domain in {"example.com", "example.org", "example.net"}


def _profile_import_plan_task(row: dict[str, Any]) -> dict[str, Any]:
    task = _profile_checklist_task(row)
    action = str(row.get("action") or "").strip()
    blocked_paths = _removed_required_profile_default_paths(row) if action == "update" else []
    blockers: list[str] = []
    if blocked_paths:
        blockers.append("incoming update would remove local Honorários defaults")
    if action == "update":
        merge_policy = "preserve_local_required_fields"
    elif action == "create":
        merge_policy = "create_sanitized_profile_after_review"
    else:
        merge_policy = "no_data_change"
    task.update({
        "blocking": bool(blockers),
        "blockers": blockers,
        "blocked_paths": blocked_paths,
        "merge_policy": merge_policy,
        "apply_allowed": False,
    })
    return task


def _court_email_import_plan_task(row: dict[str, Any]) -> dict[str, Any]:
    task = _court_email_checklist_task(row)
    action = str(row.get("action") or "").strip()
    incoming_email = str(row.get("incoming_email") or "").strip()
    current_email = str(row.get("current_email") or "").strip()
    incoming_is_test_email = _is_test_email(incoming_email)
    would_change_existing_real_email = (
        action == "update"
        and bool(current_email)
        and bool(incoming_email)
        and current_email.casefold() != incoming_email.casefold()
        and not _is_test_email(current_email)
    )
    blockers: list[str] = []
    if incoming_is_test_email:
        blockers.append("incoming court email is a test/synthetic address")
    if would_change_existing_real_email:
        blockers.append("incoming court email would change an existing real recipient")
    if action == "update":
        merge_policy = "preserve_existing_recipient_unless_verified"
    elif action == "create":
        merge_policy = "add_alias_after_recipient_review"
    else:
        merge_policy = "no_data_change"
    task.update({
        "blocking": bool(blockers),
        "blockers": blockers,
        "requires_recipient_review": action in {"create", "update"} or bool(blockers),
        "incoming_is_test_email": incoming_is_test_email,
        "would_change_existing_real_email": would_change_existing_real_email,
        "merge_policy": merge_policy,
        "apply_allowed": False,
    })
    return task


def legalpdf_integration_checklist_markdown(checklist: list[dict[str, Any]], preview: dict[str, Any]) -> str:
    rows = [
        [
            task.get("number", ""),
            task.get("category", ""),
            task.get("action", ""),
            f"{task.get('source_key', '')} -> {task.get('target_key', '')}" if task.get("source_key") != task.get("target_key") else task.get("target_key", ""),
            task.get("title", ""),
        ]
        for task in checklist
    ]
    lines = [
        "# LegalPDF Integration Checklist",
        "",
        "Concrete future-adapter tasks derived from the read-only LegalPDF integration preview.",
        "",
        "No local reference files were changed. Gmail draft behavior is not involved.",
        "",
        "## Preview Summary",
        "",
        f"- Profiles: {json.dumps(preview.get('profile_action_summary') or {}, ensure_ascii=False, sort_keys=True)}",
        f"- Court emails: {json.dumps(preview.get('court_email_action_summary') or {}, ensure_ascii=False, sort_keys=True)}",
        "",
        "## Tasks",
        "",
        _markdown_table(["#", "Category", "Action", "Key", "Task"], rows),
        "",
        "## Safety",
        "",
        "- `write_allowed`: false",
        "- `send_allowed`: false",
        "- `managed_data_changed`: false",
        "",
    ]
    return "\n".join(lines)


def legalpdf_adapter_import_plan_markdown(plan: dict[str, Any]) -> str:
    tasks = plan.get("tasks") or []
    rows = [
        [
            task.get("number", ""),
            task.get("category", ""),
            task.get("action", ""),
            "yes" if task.get("blocking") else "no",
            task.get("merge_policy", ""),
            "; ".join(task.get("blockers") or []),
        ]
        for task in tasks
    ]
    lines = [
        "# LegalPDF Adapter Import Plan",
        "",
        "Read-only future-adapter plan derived from the LegalPDF integration checklist.",
        "",
        "No local reference files were changed. No LegalPDF files were touched. Gmail draft behavior is not involved.",
        "",
        "## Safety",
        "",
        "- `write_allowed`: false",
        "- `send_allowed`: false",
        "- `managed_data_changed`: false",
        "- `apply_endpoint_available`: true",
        f"- Blocking tasks: {plan.get('blocking_count', 0)}",
        "",
        "## Tasks",
        "",
        _markdown_table(["#", "Category", "Action", "Blocking", "Merge policy", "Blockers"], rows),
        "",
    ]
    return "\n".join(lines)


def build_legalpdf_integration_checklist(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    preview = preview_legalpdf_import(payload, paths)
    tasks: list[dict[str, Any]] = []
    for row in preview.get("profile_mappings") or []:
        if isinstance(row, dict):
            tasks.append(_profile_checklist_task(row))
    for row in preview.get("court_email_differences") or []:
        if isinstance(row, dict):
            tasks.append(_court_email_checklist_task(row))
    for index, task in enumerate(tasks, start=1):
        task["number"] = index
    return {
        "status": "checklist_ready",
        "message": "LegalPDF integration checklist is ready. No local files were changed.",
        "checklist": tasks,
        "checklist_markdown": legalpdf_integration_checklist_markdown(tasks, preview),
        "preview": preview,
        "write_allowed": False,
        "send_allowed": False,
        "managed_data_changed": False,
    }


def build_legalpdf_adapter_import_plan(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    preview = preview_legalpdf_import(payload, paths)
    tasks: list[dict[str, Any]] = []
    for row in preview.get("profile_mappings") or []:
        if isinstance(row, dict):
            tasks.append(_profile_import_plan_task(row))
    for row in preview.get("court_email_differences") or []:
        if isinstance(row, dict):
            tasks.append(_court_email_import_plan_task(row))
    for index, task in enumerate(tasks, start=1):
        task["number"] = index
    blocking_count = sum(1 for task in tasks if task.get("blocking"))
    plan = {
        "status": "plan_ready",
        "message": "LegalPDF adapter import plan is ready. No local files were changed. A guarded apply endpoint is available with explicit confirmation.",
        "tasks": tasks,
        "blocking_count": blocking_count,
        "preview": preview,
        "write_allowed": False,
        "send_allowed": False,
        "managed_data_changed": False,
        "apply_endpoint_available": True,
        "apply_endpoint": "/api/integration/apply-import-plan",
        "apply_confirmation_phrase": LEGALPDF_IMPORT_CONFIRMATION_PHRASE,
    }
    plan["plan_markdown"] = legalpdf_adapter_import_plan_markdown(plan)
    return plan


LEGALPDF_IMPORT_CONFIRMATION_PHRASE = "APPLY LEGALPDF IMPORT PLAN"
LEGALPDF_RESTORE_CONFIRMATION_PHRASE = "RESTORE LEGALPDF APPLY BACKUP"
PROFILE_REQUIRED_PRESERVE_PATHS = tuple(PROFILE_DEFAULT_REMOVAL_BLOCK_PREFIXES)


def _nested_exists(value: dict[str, Any], path: str) -> bool:
    current: Any = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


def _nested_get(value: dict[str, Any], path: str) -> Any:
    current: Any = value
    for part in path.split("."):
        current = current[part]
    return current


def _nested_set(value: dict[str, Any], path: str, replacement: Any) -> None:
    current: Any = value
    parts = path.split(".")
    for part in parts[:-1]:
        if not isinstance(current, dict):
            raise IntakeError(f"Cannot preserve nested import field through non-object path: {path}")
        current = current.setdefault(part, {})
    if not isinstance(current, dict):
        raise IntakeError(f"Cannot preserve nested import field through non-object path: {path}")
    current[parts[-1]] = copy.deepcopy(replacement)


def _preserve_local_profile_defaults(
    *,
    target_key: str,
    current_record: dict[str, Any],
    incoming_record: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    merged = copy.deepcopy(incoming_record)
    preserved: list[str] = []
    for path in PROFILE_REQUIRED_PRESERVE_PATHS:
        if _nested_exists(current_record, path):
            current_value = _nested_get(current_record, path)
            incoming_value = _nested_get(incoming_record, path) if _nested_exists(incoming_record, path) else None
            if stable_json_hash(current_value) != stable_json_hash(incoming_value):
                preserved.append(path)
            _nested_set(merged, path, current_value)
    if not isinstance(merged.get("defaults"), dict):
        raise IntakeError(f"Imported service profile {target_key} is missing defaults.")
    return merged, preserved


def _validate_import_profile_record(profile_key: str, record: dict[str, Any], paths: AppPaths) -> None:
    preview = preview_service_profile(profile_key, record, paths)
    if preview.get("status") != "ready":
        questions = preview.get("question_text") or "missing required profile defaults"
        raise IntakeError(f"Imported service profile {profile_key} is incomplete: {questions}")


def _incoming_profile_records_for_apply(
    payload: dict[str, Any],
    paths: AppPaths,
    plan: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    validation = validate_backup_payload(payload, paths)
    datasets = validation["datasets"]
    incoming_profiles = datasets.get("service_profiles", {})
    if not isinstance(incoming_profiles, dict):
        raise IntakeError("Incoming service_profiles dataset must be a JSON object.")
    current_profiles = load_profiles(paths.service_profiles)
    records: dict[str, dict[str, Any]] = {}
    applied: list[dict[str, Any]] = []

    for task in plan.get("tasks") or []:
        if not isinstance(task, dict) or task.get("category") != "service_profile":
            continue
        action = str(task.get("action") or "")
        if action not in {"create", "review_update"}:
            continue
        source_key = str(task.get("source_key") or "").strip()
        target_key = str(task.get("target_key") or source_key).strip()
        incoming = incoming_profiles.get(source_key)
        if not isinstance(incoming, dict):
            raise IntakeError(f"Incoming service profile is missing or invalid: {source_key}")
        if action == "review_update":
            current = current_profiles.get(target_key)
            if not isinstance(current, dict):
                raise IntakeError(f"Cannot update missing service profile: {target_key}")
            record, preserved_paths = _preserve_local_profile_defaults(
                target_key=target_key,
                current_record=current,
                incoming_record=incoming,
            )
        else:
            record = copy.deepcopy(incoming)
            preserved_paths = []
        _validate_import_profile_record(target_key, record, paths)
        records[target_key] = record
        applied.append({
            "source_key": source_key,
            "target_key": target_key,
            "action": "update" if action == "review_update" else "create",
            "preserved_required_default_paths": preserved_paths,
            "incoming_hash": stable_json_hash(incoming),
            "applied_hash": stable_json_hash(record),
        })
    return records, applied


def _incoming_court_email_records_for_apply(
    payload: dict[str, Any],
    paths: AppPaths,
    plan: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    validation = validate_backup_payload(payload, paths)
    datasets = validation["datasets"]
    incoming_records = datasets.get("court_emails", [])
    if not isinstance(incoming_records, list):
        raise IntakeError("Incoming court_emails dataset must be a JSON list.")
    current_records = read_json_list(paths.court_emails)
    current_by_key = {
        str(record.get("key") or "").strip(): record
        for record in current_records
        if str(record.get("key") or "").strip()
    }
    incoming_by_key = {
        str(record.get("key") or "").strip(): record
        for record in incoming_records
        if isinstance(record, dict) and str(record.get("key") or "").strip()
    }
    records: dict[str, dict[str, Any]] = {}
    applied: list[dict[str, Any]] = []
    for task in plan.get("tasks") or []:
        if not isinstance(task, dict) or task.get("category") != "court_email":
            continue
        action = str(task.get("action") or "")
        if action not in {"create", "review_update"}:
            continue
        key = str(task.get("target_key") or task.get("source_key") or "").strip()
        incoming = incoming_by_key.get(key)
        if not isinstance(incoming, dict):
            raise IntakeError(f"Incoming court email is missing or invalid: {key}")
        normalized = normalize_court_email_record(incoming, current_by_key.get(key))
        records[key] = normalized
        applied.append({
            "key": key,
            "action": "update" if action == "review_update" else "create",
            "incoming_hash": stable_json_hash(incoming),
            "applied_hash": stable_json_hash(normalized),
        })
    return records, applied


def _legalpdf_apply_report_markdown(report: dict[str, Any]) -> str:
    profile_rows = [
        [item.get("target_key", ""), item.get("action", ""), ", ".join(item.get("preserved_required_default_paths") or [])]
        for item in report.get("applied_profiles") or []
    ]
    court_rows = [
        [item.get("key", ""), item.get("action", "")]
        for item in report.get("applied_court_emails") or []
    ]
    lines = [
        "# LegalPDF Adapter Import Apply Report",
        "",
        report.get("message") or "Guarded import applied.",
        "",
        "This report is private runtime output. LegalPDF Translate was not modified. Gmail was not involved.",
        "",
        "## Applied Service Profiles",
        "",
        _markdown_table(["Profile", "Action", "Preserved local required defaults"], profile_rows),
        "",
        "## Applied Court Emails",
        "",
        _markdown_table(["Court email key", "Action"], court_rows),
        "",
        "## Safety",
        "",
        "- `send_allowed`: false",
        "- `legalpdf_write_allowed`: false",
        f"- Pre-apply backup: `{report.get('pre_apply_backup_file', '')}`",
        "",
    ]
    return "\n".join(lines)


def _legalpdf_restore_report_markdown(report: dict[str, Any]) -> str:
    profile_rows = [
        [item.get("target_key", ""), item.get("restore_action", ""), item.get("result", "")]
        for item in report.get("restored_profiles") or []
    ]
    court_rows = [
        [item.get("key", ""), item.get("restore_action", ""), item.get("result", "")]
        for item in report.get("restored_court_emails") or []
    ]
    lines = [
        "# LegalPDF Adapter Import Restore Report",
        "",
        report.get("message") or "Guarded restore applied.",
        "",
        "This report is private runtime output. LegalPDF Translate was not modified. Gmail was not involved.",
        "",
        "## Restored Service Profiles",
        "",
        _markdown_table(["Profile", "Restore action", "Result"], profile_rows),
        "",
        "## Restored Court Emails",
        "",
        _markdown_table(["Court email key", "Restore action", "Result"], court_rows),
        "",
        "## Safety",
        "",
        "- `send_allowed`: false",
        "- `legalpdf_write_allowed`: false",
        f"- Source apply report: `{report.get('source_apply_report_id', '')}`",
        f"- Pre-restore backup: `{report.get('pre_restore_backup_file', '')}`",
        "",
    ]
    return "\n".join(lines)


def apply_legalpdf_adapter_import_plan(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not bool(payload.get("confirm_apply")):
        raise IntakeError("LegalPDF import apply requires confirm_apply=true and the exact confirmation phrase.")
    phrase = str(payload.get("confirmation_phrase") or "").strip()
    if phrase != LEGALPDF_IMPORT_CONFIRMATION_PHRASE:
        raise IntakeError(f'LegalPDF import apply requires confirmation phrase "{LEGALPDF_IMPORT_CONFIRMATION_PHRASE}".')
    reason = str(payload.get("apply_reason") or payload.get("reason") or "").strip()
    if len(reason) < 8:
        raise IntakeError("LegalPDF import apply requires a short apply_reason explaining why this import is safe.")

    plan = build_legalpdf_adapter_import_plan(payload, paths)
    if int(plan.get("blocking_count") or 0) > 0:
        return {
            "status": "blocked",
            "message": "LegalPDF import apply is blocked because the adapter plan contains blocking tasks.",
            "blocking_count": plan.get("blocking_count", 0),
            "tasks": plan.get("tasks", []),
            "plan": plan,
            "write_allowed": False,
            "managed_data_changed": False,
            "legalpdf_write_allowed": False,
            "send_allowed": False,
        }

    profile_records, applied_profiles = _incoming_profile_records_for_apply(payload, paths, plan)
    court_records, applied_court_emails = _incoming_court_email_records_for_apply(payload, paths, plan)
    unchanged_tasks = [
        {
            "category": task.get("category", ""),
            "target_key": task.get("target_key", task.get("source_key", "")),
            "action": task.get("action", ""),
        }
        for task in plan.get("tasks") or []
        if isinstance(task, dict) and str(task.get("action") or "") in {"verify_unchanged"}
    ]

    if not profile_records and not court_records:
        return {
            "status": "no_changes",
            "message": "LegalPDF import apply found no create/update tasks to write.",
            "applied_profiles": [],
            "applied_court_emails": [],
            "skipped_tasks": unchanged_tasks,
            "write_allowed": False,
            "managed_data_changed": False,
            "legalpdf_write_allowed": False,
            "send_allowed": False,
        }

    pre_apply_backup = backup_payload(paths)
    pre_apply_backup["reason"] = f"Automatic backup before LegalPDF adapter import apply: {reason}"
    pre_apply_backup_file = write_backup_file(pre_apply_backup, paths, prefix="pre-legalpdf-import-backup")

    current_profiles = load_profiles(paths.service_profiles)
    updated_profiles = copy.deepcopy(current_profiles)
    profile_changes: list[dict[str, Any]] = []
    for item in applied_profiles:
        key = item["target_key"]
        before = copy.deepcopy(current_profiles.get(key)) if key in current_profiles else None
        after = profile_records[key]
        updated_profiles[key] = after
        change = profile_change_payload(
            profile_key=key,
            before=before,
            after=after,
            reason=f"LegalPDF adapter import apply: {reason}",
        )
        if change.get("changes"):
            change["import_source"] = "legalpdf_adapter_import_plan"
            profile_changes.append(change)
    write_json_object(paths.service_profiles, updated_profiles)
    for change in profile_changes:
        append_profile_change_log(change, paths)

    current_courts = read_json_list(paths.court_emails)
    court_by_key = {
        str(record.get("key") or "").strip(): copy.deepcopy(record)
        for record in current_courts
        if str(record.get("key") or "").strip()
    }
    for key, record in court_records.items():
        court_by_key[key] = record
    ordered_existing_keys = [str(record.get("key") or "").strip() for record in current_courts if str(record.get("key") or "").strip()]
    new_keys = sorted(key for key in court_records if key not in ordered_existing_keys)
    ordered_keys = ordered_existing_keys + new_keys
    write_json_list(paths.court_emails, [court_by_key[key] for key in ordered_keys])

    report = {
        "kind": "legalpdf_adapter_import_apply_report",
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "applied",
        "message": "LegalPDF adapter import applied to local Honorários reference data. LegalPDF Translate was not modified.",
        "apply_reason": reason,
        "applied_profiles": applied_profiles,
        "applied_court_emails": applied_court_emails,
        "skipped_tasks": unchanged_tasks,
        "profile_change_ids": [change.get("change_id") for change in profile_changes],
        "pre_apply_backup_file": str(pre_apply_backup_file),
        "plan": plan,
        "write_allowed": True,
        "managed_data_changed": True,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }
    paths.integration_report_output_dir.mkdir(parents=True, exist_ok=True)
    report_id = f"legalpdf-import-apply-{timestamp_slug()}-{secrets.token_hex(4)}"
    report_json_file = paths.integration_report_output_dir / f"{report_id}.json"
    report_md_file = paths.integration_report_output_dir / f"{report_id}.md"
    report_json_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report_md_file.write_text(_legalpdf_apply_report_markdown(report), encoding="utf-8")
    return {
        **report,
        "apply_report_json_file": str(report_json_file),
        "apply_report_markdown_file": str(report_md_file),
        "backup_status": backup_status_payload(paths),
    }


def _safe_apply_report_summary(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("kind") != "legalpdf_adapter_import_apply_report":
        return None

    applied_profiles = [
        {
            "source_key": str(item.get("source_key") or ""),
            "target_key": str(item.get("target_key") or ""),
            "action": str(item.get("action") or ""),
            "preserved_required_default_paths": [
                str(value)
                for value in (item.get("preserved_required_default_paths") or [])
                if str(value or "").strip()
            ],
        }
        for item in (data.get("applied_profiles") or [])
        if isinstance(item, dict)
    ]
    applied_court_emails = [
        {
            "key": str(item.get("key") or ""),
            "action": str(item.get("action") or ""),
        }
        for item in (data.get("applied_court_emails") or [])
        if isinstance(item, dict)
    ]
    markdown_path = path.with_suffix(".md")
    return {
        "report_id": path.stem,
        "status": str(data.get("status") or ""),
        "created_at": str(data.get("created_at") or ""),
        "message": str(data.get("message") or ""),
        "apply_reason": str(data.get("apply_reason") or ""),
        "report_json_file": str(path),
        "report_markdown_file": str(markdown_path) if markdown_path.exists() else "",
        "pre_apply_backup_file": str(data.get("pre_apply_backup_file") or ""),
        "profile_change_ids": [
            str(value)
            for value in (data.get("profile_change_ids") or [])
            if str(value or "").strip()
        ],
        "applied_profile_count": len(applied_profiles),
        "applied_court_email_count": len(applied_court_emails),
        "applied_profiles": applied_profiles,
        "applied_court_emails": applied_court_emails,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }


def _resolve_legalpdf_apply_report_path(paths: AppPaths, report_id: str) -> Path:
    value = str(report_id or "").strip()
    if value.endswith(".json"):
        value = value[:-5]
    if not LEGALPDF_APPLY_REPORT_ID_RE.fullmatch(value):
        raise IntakeError("LegalPDF apply report id is invalid.")
    root = paths.integration_report_output_dir.resolve()
    path = (root / f"{value}.json").resolve()
    if path.parent != root:
        raise IntakeError("LegalPDF apply report id is invalid.")
    if not path.exists() or not path.is_file():
        raise IntakeError("LegalPDF apply report was not found.")
    return path


def _safe_pre_apply_backup_datasets(report: dict[str, Any], paths: AppPaths) -> tuple[bool, dict[str, Any]]:
    raw_path = str(report.get("pre_apply_backup_file") or "").strip()
    if not raw_path:
        return False, {}
    backup_path = Path(raw_path)
    try:
        backup_root = paths.backup_output_dir.resolve()
        resolved = backup_path.resolve()
    except OSError:
        return False, {}
    if resolved.parent != backup_root or resolved.suffix.casefold() != ".json":
        return False, {}
    try:
        data = json.loads(resolved.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, {}
    if not isinstance(data, dict) or data.get("kind") != BACKUP_KIND:
        return False, {}
    datasets = data.get("datasets")
    if not isinstance(datasets, dict):
        return False, {}
    return True, datasets


def _current_hash_status(current_record: Any, applied_hash: str) -> dict[str, Any]:
    if current_record is None:
        return {
            "current_hash": "",
            "current_matches_applied": False,
            "changed_since_apply": bool(applied_hash),
            "current_status": "missing",
        }
    current_hash = stable_json_hash(current_record)
    matches = bool(applied_hash) and current_hash == applied_hash
    if matches:
        status = "matches_applied"
    elif applied_hash:
        status = "changed_after_apply"
    else:
        status = "present_without_applied_hash"
    return {
        "current_hash": current_hash,
        "current_matches_applied": matches,
        "changed_since_apply": bool(applied_hash) and not matches,
        "current_status": status,
    }


def _restore_hash_status(
    current_record: Any,
    *,
    backup_available: bool,
    backup_record: Any,
    applied_action: str,
) -> dict[str, Any]:
    current_hash = stable_json_hash(current_record) if current_record is not None else ""
    current_record_status = "present" if current_record is not None else "missing"
    if not backup_available:
        return {
            "restore_action": "blocked",
            "backup_record_status": "unavailable",
            "pre_apply_hash": "",
            "current_hash": current_hash,
            "current_record_status": current_record_status,
            "current_matches_pre_apply": False,
            "would_change_current": False,
            "blockers": ["Pre-apply backup is unavailable."],
        }

    normalized_action = str(applied_action or "").strip().casefold()
    if backup_record is None:
        if normalized_action == "create":
            current_matches_pre_apply = current_record is None
            return {
                "restore_action": "remove_created_record",
                "backup_record_status": "missing_before_apply",
                "pre_apply_hash": "",
                "current_hash": current_hash,
                "current_record_status": current_record_status,
                "current_matches_pre_apply": current_matches_pre_apply,
                "would_change_current": not current_matches_pre_apply,
                "blockers": [],
            }
        return {
            "restore_action": "blocked",
            "backup_record_status": "missing",
            "pre_apply_hash": "",
            "current_hash": current_hash,
            "current_record_status": current_record_status,
            "current_matches_pre_apply": False,
            "would_change_current": False,
            "blockers": ["Pre-apply backup does not contain this record."],
        }

    pre_apply_hash = stable_json_hash(backup_record)
    current_matches_pre_apply = bool(current_hash) and current_hash == pre_apply_hash
    return {
        "restore_action": "restore_pre_apply_record",
        "backup_record_status": "present",
        "pre_apply_hash": pre_apply_hash,
        "current_hash": current_hash,
        "current_record_status": current_record_status,
        "current_matches_pre_apply": current_matches_pre_apply,
        "would_change_current": not current_matches_pre_apply,
        "blockers": [],
    }


def legalpdf_apply_restore_plan(paths: AppPaths, *, report_id: str) -> dict[str, Any]:
    path = _resolve_legalpdf_apply_report_path(paths, report_id)
    try:
        report_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntakeError("LegalPDF apply report could not be read.") from exc
    summary = _safe_apply_report_summary(path)
    if summary is None:
        raise IntakeError("LegalPDF apply report is not an apply report.")

    backup_available, backup_datasets = _safe_pre_apply_backup_datasets(report_data, paths)
    backup_profiles = backup_datasets.get("service_profiles") if isinstance(backup_datasets.get("service_profiles"), dict) else {}
    backup_courts = backup_datasets.get("court_emails") if isinstance(backup_datasets.get("court_emails"), list) else []
    backup_courts_by_key = {
        str(record.get("key") or "").strip(): record
        for record in backup_courts
        if isinstance(record, dict) and str(record.get("key") or "").strip()
    }
    current_profiles = load_profiles(paths.service_profiles)
    current_courts = read_json_list(paths.court_emails)
    current_courts_by_key = {
        str(record.get("key") or "").strip(): record
        for record in current_courts
        if str(record.get("key") or "").strip()
    }

    profile_rows: list[dict[str, Any]] = []
    for item in report_data.get("applied_profiles") or []:
        if not isinstance(item, dict):
            continue
        target_key = str(item.get("target_key") or "").strip()
        if not target_key:
            continue
        backup_record = backup_profiles.get(target_key) if isinstance(backup_profiles, dict) else None
        applied_action = str(item.get("action") or "").strip()
        row = {
            "source_key": str(item.get("source_key") or "").strip(),
            "target_key": target_key,
            "applied_action": applied_action,
            "applied_hash": str(item.get("applied_hash") or "").strip(),
            "preserved_required_default_paths": [
                str(value)
                for value in (item.get("preserved_required_default_paths") or [])
                if str(value or "").strip()
            ],
        }
        row.update(
            _restore_hash_status(
                current_profiles.get(target_key),
                backup_available=backup_available,
                backup_record=backup_record,
                applied_action=applied_action,
            )
        )
        profile_rows.append(row)

    court_rows: list[dict[str, Any]] = []
    for item in report_data.get("applied_court_emails") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if not key:
            continue
        applied_action = str(item.get("action") or "").strip()
        row = {
            "key": key,
            "applied_action": applied_action,
            "applied_hash": str(item.get("applied_hash") or "").strip(),
        }
        row.update(
            _restore_hash_status(
                current_courts_by_key.get(key),
                backup_available=backup_available,
                backup_record=backup_courts_by_key.get(key),
                applied_action=applied_action,
            )
        )
        court_rows.append(row)

    blocking_count = sum(1 for row in [*profile_rows, *court_rows] if row.get("blockers"))
    status = "ready" if not blocking_count else "blocked"
    message = (
        "LegalPDF restore plan loaded. This is read-only; no restore was performed."
        if status == "ready"
        else "LegalPDF restore plan found blockers. This is read-only; no restore was performed."
    )
    return {
        "status": status,
        "message": message,
        "report": summary,
        "backup_available": backup_available,
        "restore_allowed": False,
        "blocking_count": blocking_count,
        "restore_plan": {
            "profile_count": len(profile_rows),
            "court_email_count": len(court_rows),
            "profiles": profile_rows,
            "court_emails": court_rows,
        },
        "write_allowed": False,
        "managed_data_changed": False,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }


def _legalpdf_restore_blocked(message: str, *, plan: dict[str, Any] | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {
        "status": "blocked",
        "message": message,
        "restore_allowed": False,
        "write_allowed": False,
        "managed_data_changed": False,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }
    if plan is not None:
        result["restore_plan"] = plan.get("restore_plan", {})
        result["blocking_count"] = plan.get("blocking_count", 0)
        result["report"] = plan.get("report", {})
    return result


def _backup_court_emails_by_key(datasets: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], list[str]]:
    records = datasets.get("court_emails") if isinstance(datasets.get("court_emails"), list) else []
    by_key: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for record in records:
        if not isinstance(record, dict):
            continue
        key = str(record.get("key") or "").strip()
        if not key:
            continue
        by_key[key] = copy.deepcopy(record)
        if key not in order:
            order.append(key)
    return by_key, order


def _restore_report_row(row: dict[str, Any], *, key_field: str) -> dict[str, Any]:
    key = str(row.get(key_field) or "").strip()
    return {
        key_field: key,
        "applied_action": str(row.get("applied_action") or ""),
        "restore_action": str(row.get("restore_action") or ""),
        "result": "changed" if row.get("would_change_current") else "unchanged",
        "pre_apply_hash": str(row.get("pre_apply_hash") or ""),
        "previous_current_hash": str(row.get("current_hash") or ""),
    }


def apply_legalpdf_restore(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not bool(payload.get("confirm_restore")):
        raise IntakeError("LegalPDF apply restore requires confirm_restore=true and the exact confirmation phrase.")
    phrase = str(payload.get("confirmation_phrase") or "").strip()
    if phrase != LEGALPDF_RESTORE_CONFIRMATION_PHRASE:
        raise IntakeError(f'LegalPDF apply restore requires confirmation phrase "{LEGALPDF_RESTORE_CONFIRMATION_PHRASE}".')
    reason = str(payload.get("restore_reason") or payload.get("reason") or "").strip()
    if len(reason) < 8:
        raise IntakeError("LegalPDF apply restore requires a short restore_reason explaining why this rollback is safe.")
    report_id = str(payload.get("report_id") or "").strip()
    if not report_id:
        raise IntakeError("LegalPDF apply restore requires report_id.")

    plan = legalpdf_apply_restore_plan(paths, report_id=report_id)
    if plan.get("status") != "ready" or int(plan.get("blocking_count") or 0) > 0:
        return _legalpdf_restore_blocked(
            "LegalPDF apply restore is blocked because the restore plan contains blockers.",
            plan=plan,
        )

    path = _resolve_legalpdf_apply_report_path(paths, report_id)
    try:
        report_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntakeError("LegalPDF apply report could not be read.") from exc
    backup_available, backup_datasets = _safe_pre_apply_backup_datasets(report_data, paths)
    if not backup_available:
        return _legalpdf_restore_blocked(
            "LegalPDF apply restore is blocked because the pre-apply backup is unavailable.",
            plan=plan,
        )

    backup_profiles = backup_datasets.get("service_profiles") if isinstance(backup_datasets.get("service_profiles"), dict) else {}
    backup_courts_by_key, backup_court_order = _backup_court_emails_by_key(backup_datasets)

    current_profiles = load_profiles(paths.service_profiles)
    updated_profiles = copy.deepcopy(current_profiles)
    profile_changes: list[dict[str, Any]] = []
    restored_profiles: list[dict[str, Any]] = []
    for row in plan.get("restore_plan", {}).get("profiles", []):
        if not isinstance(row, dict):
            continue
        target_key = str(row.get("target_key") or "").strip()
        restore_action = str(row.get("restore_action") or "").strip()
        if not target_key or restore_action not in {"restore_pre_apply_record", "remove_created_record"}:
            continue
        before = copy.deepcopy(current_profiles.get(target_key)) if target_key in current_profiles else None
        if restore_action == "restore_pre_apply_record":
            backup_record = backup_profiles.get(target_key) if isinstance(backup_profiles, dict) else None
            if not isinstance(backup_record, dict):
                return _legalpdf_restore_blocked(
                    f"LegalPDF apply restore is blocked because the pre-apply profile is missing: {target_key}",
                    plan=plan,
                )
            after = copy.deepcopy(backup_record)
            updated_profiles[target_key] = after
        else:
            after = None
            updated_profiles.pop(target_key, None)

        summary = _restore_report_row(row, key_field="target_key")
        if stable_json_hash(before) != stable_json_hash(after):
            change = profile_change_payload(
                profile_key=target_key,
                before=before,
                after=after,
                reason=f"LegalPDF apply restore: {reason}",
            )
            change["restore_source"] = "legalpdf_apply_restore"
            change["restore_of_report"] = path.stem
            change["restore_action"] = restore_action
            profile_changes.append(change)
            summary["profile_change_id"] = change.get("change_id", "")
        restored_profiles.append(summary)

    current_courts = read_json_list(paths.court_emails)
    current_court_by_key = {
        str(record.get("key") or "").strip(): copy.deepcopy(record)
        for record in current_courts
        if isinstance(record, dict) and str(record.get("key") or "").strip()
    }
    updated_court_by_key = copy.deepcopy(current_court_by_key)
    restored_court_emails: list[dict[str, Any]] = []
    changed_court_keys: set[str] = set()
    for row in plan.get("restore_plan", {}).get("court_emails", []):
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "").strip()
        restore_action = str(row.get("restore_action") or "").strip()
        if not key or restore_action not in {"restore_pre_apply_record", "remove_created_record"}:
            continue
        before = copy.deepcopy(current_court_by_key.get(key))
        if restore_action == "restore_pre_apply_record":
            backup_record = backup_courts_by_key.get(key)
            if not isinstance(backup_record, dict):
                return _legalpdf_restore_blocked(
                    f"LegalPDF apply restore is blocked because the pre-apply court email is missing: {key}",
                    plan=plan,
                )
            after = copy.deepcopy(backup_record)
            updated_court_by_key[key] = after
        else:
            after = None
            updated_court_by_key.pop(key, None)
        summary = _restore_report_row(row, key_field="key")
        if stable_json_hash(before) != stable_json_hash(after):
            changed_court_keys.add(key)
        restored_court_emails.append(summary)

    if not profile_changes and not changed_court_keys:
        return {
            "status": "no_changes",
            "message": "LegalPDF apply restore found no local reference changes to write.",
            "report": plan.get("report", {}),
            "restored_profiles": restored_profiles,
            "restored_court_emails": restored_court_emails,
            "restore_allowed": True,
            "write_allowed": False,
            "managed_data_changed": False,
            "legalpdf_write_allowed": False,
            "send_allowed": False,
        }

    pre_restore_backup = backup_payload(paths)
    pre_restore_backup["reason"] = f"Automatic backup before LegalPDF apply restore: {reason}"
    pre_restore_backup_file = write_backup_file(pre_restore_backup, paths, prefix="pre-legalpdf-restore-backup")

    write_json_object(paths.service_profiles, updated_profiles)
    for change in profile_changes:
        append_profile_change_log(change, paths)

    current_order = [str(record.get("key") or "").strip() for record in current_courts if isinstance(record, dict) and str(record.get("key") or "").strip()]
    ordered_keys: list[str] = []
    for key in [*current_order, *backup_court_order, *sorted(updated_court_by_key)]:
        if key in updated_court_by_key and key not in ordered_keys:
            ordered_keys.append(key)
    write_json_list(paths.court_emails, [updated_court_by_key[key] for key in ordered_keys])

    report = {
        "kind": "legalpdf_adapter_import_restore_report",
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "restored",
        "message": "LegalPDF apply restore was applied to local Honorários reference data. LegalPDF Translate was not modified.",
        "restore_reason": reason,
        "source_apply_report_id": path.stem,
        "restored_profiles": restored_profiles,
        "restored_court_emails": restored_court_emails,
        "pre_restore_backup_file": str(pre_restore_backup_file),
        "restore_allowed": True,
        "write_allowed": True,
        "managed_data_changed": True,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }
    paths.integration_report_output_dir.mkdir(parents=True, exist_ok=True)
    restore_report_id = f"legalpdf-import-restore-{timestamp_slug()}-{secrets.token_hex(4)}"
    restore_report_json_file = paths.integration_report_output_dir / f"{restore_report_id}.json"
    restore_report_md_file = paths.integration_report_output_dir / f"{restore_report_id}.md"
    restore_report_json_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    restore_report_md_file.write_text(_legalpdf_restore_report_markdown(report), encoding="utf-8")
    return {
        **report,
        "restore_report_json_file": str(restore_report_json_file),
        "restore_report_markdown_file": str(restore_report_md_file),
        "backup_status": backup_status_payload(paths),
    }


def legalpdf_apply_report_detail(paths: AppPaths, *, report_id: str) -> dict[str, Any]:
    path = _resolve_legalpdf_apply_report_path(paths, report_id)
    try:
        report_data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntakeError("LegalPDF apply report could not be read.") from exc
    summary = _safe_apply_report_summary(path)
    if summary is None:
        raise IntakeError("LegalPDF apply report is not an apply report.")

    backup_available, backup_datasets = _safe_pre_apply_backup_datasets(report_data, paths)
    backup_profiles = backup_datasets.get("service_profiles") if isinstance(backup_datasets.get("service_profiles"), dict) else {}
    backup_courts = backup_datasets.get("court_emails") if isinstance(backup_datasets.get("court_emails"), list) else []
    backup_courts_by_key = {
        str(record.get("key") or "").strip(): record
        for record in backup_courts
        if isinstance(record, dict) and str(record.get("key") or "").strip()
    }
    current_profiles = load_profiles(paths.service_profiles)
    current_courts = read_json_list(paths.court_emails)
    current_courts_by_key = {
        str(record.get("key") or "").strip(): record
        for record in current_courts
        if str(record.get("key") or "").strip()
    }

    profile_rows: list[dict[str, Any]] = []
    for item in report_data.get("applied_profiles") or []:
        if not isinstance(item, dict):
            continue
        target_key = str(item.get("target_key") or "").strip()
        applied_hash = str(item.get("applied_hash") or "").strip()
        row = {
            "source_key": str(item.get("source_key") or "").strip(),
            "target_key": target_key,
            "action": str(item.get("action") or "").strip(),
            "incoming_hash": str(item.get("incoming_hash") or "").strip(),
            "applied_hash": applied_hash,
            "preserved_required_default_paths": [
                str(value)
                for value in (item.get("preserved_required_default_paths") or [])
                if str(value or "").strip()
            ],
            "pre_apply_hash": stable_json_hash(backup_profiles[target_key])
            if backup_available and isinstance(backup_profiles, dict) and target_key in backup_profiles
            else "",
            "pre_apply_status": "present"
            if backup_available and isinstance(backup_profiles, dict) and target_key in backup_profiles
            else ("missing" if backup_available else "unavailable"),
        }
        row.update(_current_hash_status(current_profiles.get(target_key), applied_hash))
        profile_rows.append(row)

    court_rows: list[dict[str, Any]] = []
    for item in report_data.get("applied_court_emails") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        applied_hash = str(item.get("applied_hash") or "").strip()
        row = {
            "key": key,
            "action": str(item.get("action") or "").strip(),
            "incoming_hash": str(item.get("incoming_hash") or "").strip(),
            "applied_hash": applied_hash,
            "pre_apply_hash": stable_json_hash(backup_courts_by_key[key])
            if backup_available and key in backup_courts_by_key
            else "",
            "pre_apply_status": "present" if backup_available and key in backup_courts_by_key else ("missing" if backup_available else "unavailable"),
        }
        row.update(_current_hash_status(current_courts_by_key.get(key), applied_hash))
        court_rows.append(row)

    return {
        "status": "ready",
        "message": "LegalPDF apply report detail loaded. This is a read-only redacted comparison.",
        "report": summary,
        "backup_available": backup_available,
        "comparison": {
            "profile_count": len(profile_rows),
            "court_email_count": len(court_rows),
            "profiles": profile_rows,
            "court_emails": court_rows,
        },
        "write_allowed": False,
        "managed_data_changed": False,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }


def legalpdf_apply_history(paths: AppPaths, *, limit: int = 20) -> dict[str, Any]:
    reports: list[dict[str, Any]] = []
    if paths.integration_report_output_dir.exists():
        for path in paths.integration_report_output_dir.glob("legalpdf-import-apply-*.json"):
            if not path.is_file():
                continue
            summary = _safe_apply_report_summary(path)
            if summary is not None:
                reports.append(summary)
    reports.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("report_json_file") or "")), reverse=True)
    limited = reports[: max(1, int(limit))]
    return {
        "status": "ready",
        "message": "LegalPDF apply history loaded. This endpoint is read-only and returns summaries only.",
        "reports": limited,
        "report_count": len(reports),
        "returned_count": len(limited),
        "write_allowed": False,
        "managed_data_changed": False,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }


def export_legalpdf_import_report(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    preview = preview_legalpdf_import(payload, paths)
    report_id = f"legalpdf-import-preview-{timestamp_slug()}-{secrets.token_hex(4)}"
    paths.integration_report_output_dir.mkdir(parents=True, exist_ok=True)
    markdown_path = paths.integration_report_output_dir / f"{report_id}.md"
    json_path = paths.integration_report_output_dir / f"{report_id}.json"
    report = {
        "kind": "legalpdf_integration_preview_report",
        "schema_version": 1,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "preview": preview,
        "managed_data_changed": False,
        "reference_write_allowed": False,
        "send_allowed": False,
    }
    markdown_path.write_text(legalpdf_import_report_markdown(preview), encoding="utf-8")
    json_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "status": "report_exported",
        "message": "LegalPDF integration preview report exported. No local reference files were changed.",
        "preview": preview,
        "preview_report_markdown_file": str(markdown_path),
        "preview_report_json_file": str(json_path),
        "managed_data_changed": False,
        "reference_write_allowed": False,
        "send_allowed": False,
    }


def restore_local_backup(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not bool(payload.get("confirm_restore")):
        raise IntakeError("Backup restore requires confirm_restore=true.")
    phrase = str(payload.get("confirmation_phrase") or "").strip()
    if phrase != LOCAL_BACKUP_RESTORE_PHRASE:
        raise IntakeError(f"Backup restore requires the exact confirmation phrase: {LOCAL_BACKUP_RESTORE_PHRASE}")
    restore_reason = str(payload.get("restore_reason") or "").strip()
    if not restore_reason:
        raise IntakeError("Backup restore requires a short restore_reason explaining why this rollback is safe.")
    with runtime_lock(paths.draft_log):
        validation = validate_backup_payload(payload, paths)
        datasets = copy.deepcopy(validation["datasets"])
        local_attempts = load_attempts(paths.draft_log)
        attempts = merge_attempts(local_attempts, datasets.get("gmail_attempts", []))
        incoming_by_id = {row["attempt_id"]: row for row in datasets.get("gmail_attempts", [])}
        for attempt in attempts:
            incoming = incoming_by_id.get(attempt["attempt_id"], {})
            if attempt.get("backup_restore_recorded_pending") and incoming.get("state") == "recorded":
                # A prior interrupted restore reserved this identity. The final
                # journal may close it only after this restore writes history.
                attempt["state"] = "recorded"
                attempt.pop("backup_restore_recorded_pending", None)
        dataset_paths = backup_dataset_paths(paths)
        # Validate every history merge before writing artifacts or any local data.
        for key in ("gmail_draft_log", "duplicate_index"):
            if key in datasets:
                datasets[key] = merge_history(read_backup_dataset(dataset_paths[key][0], list), datasets[key], duplicate=key == "duplicate_index")
        if "request_exclusions" in datasets:
            ledger_path = exclusion_ledger_path(paths.duplicate_index)
            try:
                load_request_exclusions(ledger_path)
                local = read_backup_dataset(ledger_path, dict) if ledger_path.exists() else None
                datasets["request_exclusions"] = _merge_request_exclusion_backups(local, datasets["request_exclusions"])
            except RequestExclusionError as exc:
                raise IntakeError(str(exc)) from exc
        pre_restore_backup = _backup_payload_unlocked(paths)
        pre_restore_backup["reason"] = f"Automatic backup before local restore. Restore reason: {restore_reason}"
        pre_restore_file = write_backup_file(pre_restore_backup, paths, prefix="pre-restore-backup")
        # Rebase incoming snapshots only. A newer local attempt keeps its original
        # files and cannot silently acquire an older backup's artifact binding.
        imported_ids = {row["attempt_id"] for row in attempts if row not in local_attempts or row.get("backup_capsule_pending")}
        for row in attempts:
            if row["attempt_id"] in imported_ids and row["state"] not in TERMINAL:
                row["backup_capsule_pending"] = True
        local_recorded_ids = {row["attempt_id"] for row in local_attempts if row["state"] == "recorded"}
        def save_reservations():
            reservations = copy.deepcopy(attempts)
            for row in reservations:
                if row["state"] == "recorded" and row["attempt_id"] not in local_recorded_ids:
                    row["state"] = "created_unrecorded"
                    row["backup_restore_recorded_pending"] = True
                    row["backup_recovery_warning"] = "A backup restore was interrupted before all history was saved. Restore that same backup again to finish safely."
            if "gmail_attempts" in datasets or reservations:
                save_attempts(paths.draft_log, reservations)
        # Reserve before even copying recovery files: a disk interruption during
        # materialization must still leave the imported request protected.
        save_reservations()
        imported = [row for row in attempts if row["attempt_id"] in imported_ids]
        restored, mapping, hashes = restore_capsules(imported, validation["capsules"], paths)
        restored_by_id = {row["attempt_id"]: row for row in restored}
        attempts = [restored_by_id.get(row["attempt_id"], row) for row in attempts]
        for key in ("gmail_draft_log", "duplicate_index"):
            if key in datasets:
                datasets[key] = rebase_value(datasets[key], mapping, hashes)
        # Commit the validated rebased paths before history. Recorded imports
        # remain pending until all datasets below have been written.
        save_reservations()
        # Archived manual drafts may have no creation-attempt reservation and
        # their retired log alone does not block duplication. Install every
        # child warning before its lifecycle log, as normal recording does.
        for key in ("duplicate_index", "gmail_draft_log"):
            if key in datasets:
                atomic_write_json(dataset_paths[key][0], datasets[key])
        for key, data in datasets.items():
            if key not in {"gmail_attempts", "gmail_draft_log", "duplicate_index"}:
                atomic_write_json(dataset_paths[key][0], data)
        if "gmail_attempts" in datasets or attempts:
            save_attempts(paths.draft_log, attempts)
        if "gmail_attempts" in datasets:
            datasets["gmail_attempts"] = attempts

    return {
        "status": "restored",
        "message": "Backup restored locally. A pre-restore backup was written first. Existing Gmail attempts and newer draft history were preserved. " + " ".join(validation["warnings"]),
        "warnings": validation["warnings"],
        "restored_datasets": validation["dataset_names"],
        "counts": backup_counts(datasets),
        "pre_restore_backup_file": str(pre_restore_file),
        "restore_reason": restore_reason,
        "backup_status": backup_status_payload(paths),
        "send_allowed": False,
    }


def stable_json_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


PREPARED_REVIEW_VERSION = "2026-05-09.prepared-review.v1"
_PREPARED_REVIEW_SECRET = secrets.token_bytes(32)


def _signed_review_token(kind: str, fingerprint: str, manifest: str = "") -> str:
    message = f"{PREPARED_REVIEW_VERSION}|{kind}|{fingerprint}|{manifest}".encode("utf-8")
    return hmac.new(_PREPARED_REVIEW_SECRET, message, hashlib.sha256).hexdigest()


def _resolve_optional_path(raw_path: Any) -> Path:
    raw_text = str(raw_path or "").strip()
    if not raw_text:
        raise IntakeError("Current prepared review is required before using this prepared payload.")
    path = Path(raw_text)
    resolved = path if path.is_absolute() else ROOT / path
    return resolved.resolve()


def _intake_identity_payload(intake: dict[str, Any]) -> dict[str, str]:
    case_number, service_date, period = request_identity_key({
        "case_number": str(intake.get("case_number") or ""),
        "service_date": get_service_date_value(intake),
        "service_period_label": str(intake.get("service_period_label") or "").strip(),
    })
    return {
        "case_number": case_number,
        "service_date": service_date,
        "service_period_label": period,
        "service_start_time": str(intake.get("service_start_time") or "").strip(),
        "service_end_time": str(intake.get("service_end_time") or "").strip(),
    }


def _prepared_file_sha256(path: Path, label: str) -> str:
    if not path.exists() or not path.is_file():
        raise IntakeError(f"Prepared review {label} file is missing: {path}")
    return file_sha256(path)


def _target_payload_summary(target: dict[str, Any]) -> dict[str, Any]:
    args = target.get("gmail_create_draft_args") if isinstance(target.get("gmail_create_draft_args"), dict) else {}
    attachment_files = args.get("attachment_files") if isinstance(args.get("attachment_files"), list) else target.get("attachment_files", [])
    draft_payload = _resolve_optional_path(target.get("draft_payload"))
    pdf_path = _resolve_optional_path(target.get("pdf"))
    resolved_attachments = [_resolve_optional_path(item) for item in attachment_files]
    return {
        "draft_payload": str(draft_payload),
        "draft_payload_sha256": _prepared_file_sha256(draft_payload, "draft payload"),
        "pdf": str(pdf_path),
        "pdf_sha256": _prepared_file_sha256(pdf_path, "PDF"),
        "attachment_files": [str(item) for item in resolved_attachments],
        "attachment_sha256": {str(item): _prepared_file_sha256(item, "attachment") for item in resolved_attachments},
        "recipient": str(target.get("recipient") or target.get("to") or args.get("to") or "").strip(),
        "subject": str(target.get("subject") or args.get("subject") or "").strip(),
        "request_identity": {
            "case_number": str(target.get("case_number") or "").strip(),
            "service_date": str(target.get("service_date") or "").strip(),
            "service_period_label": str(target.get("service_period_label") or "").strip(),
        },
        "packet_mode": bool(target.get("packet_mode")),
        "underlying_requests": list(target.get("underlying_requests") or []),
        "email_grouping": str(target.get("email_grouping") or "individual"),
        "group_id": str(target.get("group_id") or ""),
        "source_sha256": str(target.get("source_sha256") or ""),
        "personal_profile_id": str(target.get("personal_profile_id") or ""),
        "member_indices": list(target.get("member_indices") or []),
        "child_payload_sha256": {str(_resolve_optional_path(item)): _prepared_file_sha256(_resolve_optional_path(item), "child draft payload")
                                 for item in target.get("child_payload_paths") or []},
    }


def _preflight_review_material(
    *,
    effective_intakes: list[dict[str, Any]],
    recipients: list[dict[str, str]],
    packet_mode: bool,
    correction_mode: bool,
    correction_reason: str,
    email_grouping: str = "individual",
) -> dict[str, Any]:
    if email_grouping == 'manual_visit':
        if packet_mode:
            raise IntakeError('A manual visit email keeps separate PDFs. Turn off packet mode.')
        effective_intakes = bind_manual_visit(effective_intakes, recipients)
    return {
        "version": PREPARED_REVIEW_VERSION,
        "kind": "preflight",
        "effective_intakes": effective_intakes,
        "request_identities": [_intake_identity_payload(intake) for intake in effective_intakes],
        "recipients": recipients,
        "packet_mode": bool(packet_mode),
        "correction_mode": bool(correction_mode),
        "correction_reason": str(correction_reason or "").strip(),
        "email_grouping": normalize_email_grouping(email_grouping),
        "email_groups": source_email_group_plan(effective_intakes, recipients, email_grouping=email_grouping)
                        if email_grouping in {'source', 'manual_visit'} and not packet_mode else [],
    }


def _preflight_review_from_material(material: dict[str, Any]) -> dict[str, Any]:
    fingerprint = stable_json_hash(material)
    return {
        "version": PREPARED_REVIEW_VERSION,
        "kind": "preflight",
        "review_fingerprint": fingerprint,
        "preflight_review_token": _signed_review_token("preflight", fingerprint),
        "request_count": len(material.get("effective_intakes") or []),
        "packet_mode": bool(material.get("packet_mode")),
        "email_grouping": str(material.get("email_grouping") or "individual"),
        "correction_mode": bool(material.get("correction_mode")),
        "send_allowed": False,
        "write_allowed": False,
    }


def _build_preflight_review(
    *,
    effective_intakes: list[dict[str, Any]],
    recipients: list[dict[str, str]],
    packet_mode: bool,
    correction_mode: bool,
    correction_reason: str,
    email_grouping: str = "individual",
) -> dict[str, Any]:
    material = _preflight_review_material(
        effective_intakes=effective_intakes,
        recipients=recipients,
        packet_mode=packet_mode,
        correction_mode=correction_mode,
        correction_reason=correction_reason,
        email_grouping=email_grouping,
    )
    return _preflight_review_from_material(material)


def _extract_preflight_review_request(payload: dict[str, Any]) -> dict[str, str]:
    nested = payload.get("preflight_review") if isinstance(payload.get("preflight_review"), dict) else {}
    return {
        "review_fingerprint": str(
            payload.get("preflight_fingerprint")
            or payload.get("review_fingerprint")
            or nested.get("review_fingerprint")
            or ""
        ).strip(),
        "preflight_review_token": str(
            payload.get("preflight_review_token")
            or nested.get("preflight_review_token")
            or ""
        ).strip(),
    }


def require_current_preflight_review(
    request_payload: dict[str, Any],
    intakes: list[dict[str, Any]],
    paths: AppPaths,
    *,
    packet_mode: bool,
    correction_reason: str = "",
    email_grouping: str = "individual",
) -> dict[str, Any]:
    requested = _extract_preflight_review_request(request_payload)
    if not requested["review_fingerprint"] or not requested["preflight_review_token"]:
        raise IntakeError("Run a current ready preflight before preparing artifacts.")

    effective_records = [effective_intake_for_profile(intake, paths) for intake in intakes]
    effective_intakes = [record[0] for record in effective_records]
    email_config = load_json(paths.email_config)
    court_directory = read_json_list(paths.court_emails)
    recipients = []
    for intake in effective_intakes:
        recipient, recipient_source = resolve_recipient(intake, email_config, court_directory)
        recipients.append({"recipient": recipient, "recipient_source": recipient_source})
    current = _build_preflight_review(
        effective_intakes=effective_intakes,
        recipients=recipients,
        packet_mode=packet_mode,
        correction_mode=bool(str(correction_reason or "").strip()),
        correction_reason=correction_reason,
        email_grouping=email_grouping,
    )
    if not hmac.compare_digest(requested["review_fingerprint"], current["review_fingerprint"]):
        raise IntakeError("Preflight is stale for the current request snapshot. Run preflight again before preparing artifacts.")
    if not hmac.compare_digest(requested["preflight_review_token"], current["preflight_review_token"]):
        raise IntakeError("Preflight token is stale. Run preflight again before preparing artifacts.")
    return current


def _prepared_review_material(
    *,
    effective_intakes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    packet: dict[str, Any] | None,
    manifest_path: Path,
    packet_mode: bool,
    correction_mode: bool,
    correction_reason: str,
    email_grouping: str = "individual",
    email_groups: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    targets = [packet] if packet else (email_groups if email_grouping in {'source', 'manual_visit'} else items)
    target_summaries = [_target_payload_summary(target) for target in targets if isinstance(target, dict)]
    return {
        "version": PREPARED_REVIEW_VERSION,
        "kind": "prepared",
        "manifest": str(manifest_path.resolve()),
        "effective_intakes": effective_intakes,
        "request_identities": [_intake_identity_payload(intake) for intake in effective_intakes],
        "packet_mode": bool(packet_mode),
        "email_grouping": normalize_email_grouping(email_grouping),
        "correction_mode": bool(correction_mode),
        "correction_reason": str(correction_reason or "").strip(),
        "targets": target_summaries,
        "item_payloads": [_target_payload_summary(item) for item in items],
    }


def _prepared_review_from_material(material: dict[str, Any]) -> dict[str, Any]:
    manifest = str(material.get("manifest") or "")
    targets = material.get("targets") if isinstance(material.get("targets"), list) else []
    fingerprint = stable_json_hash(material)
    return {
        "version": PREPARED_REVIEW_VERSION,
        "kind": "prepared",
        "manifest": manifest,
        "review_fingerprint": fingerprint,
        "prepared_review_token": _signed_review_token("prepared", fingerprint, manifest),
        "payload_paths": [str(target.get("draft_payload") or "") for target in targets],
        "pdf_paths": [str(target.get("pdf") or "") for target in targets],
        "request_count": len(material.get("effective_intakes") or []),
        "packet_mode": bool(material.get("packet_mode")),
        "email_grouping": str(material.get("email_grouping") or "individual"),
        "correction_mode": bool(material.get("correction_mode")),
        "correction_reason": str(material.get("correction_reason") or "").strip(),
        "send_allowed": False,
    }


def _extract_prepared_review_request(payload: dict[str, Any]) -> dict[str, str]:
    nested = payload.get("prepared_review") if isinstance(payload.get("prepared_review"), dict) else {}
    return {
        "manifest": str(payload.get("prepared_manifest") or nested.get("manifest") or "").strip(),
        "review_fingerprint": str(payload.get("review_fingerprint") or nested.get("review_fingerprint") or "").strip(),
        "prepared_review_token": str(payload.get("prepared_review_token") or nested.get("prepared_review_token") or "").strip(),
    }


def require_current_prepared_review(payload: dict[str, Any], payload_path: str | Path, paths: AppPaths) -> dict[str, Any]:
    requested = _extract_prepared_review_request(payload)
    if not requested["manifest"] or not requested["review_fingerprint"] or not requested["prepared_review_token"]:
        raise IntakeError("Current prepared review is required before using this prepared payload. Prepare the PDF again from the reviewed request.")

    manifest_path = _resolve_optional_path(requested["manifest"])
    if not manifest_path.exists() or not manifest_path.is_file():
        raise IntakeError("Prepared review manifest is stale or missing. Prepare the PDF again from the reviewed request.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise IntakeError("Prepared review manifest is invalid. Prepare the PDF again from the reviewed request.") from exc
    if not isinstance(manifest, dict):
        raise IntakeError("Prepared review manifest is invalid. Prepare the PDF again from the reviewed request.")

    review = manifest.get("prepared_review") if isinstance(manifest.get("prepared_review"), dict) else {}
    material = manifest.get("prepared_review_material") if isinstance(manifest.get("prepared_review_material"), dict) else {}
    if not review or not material:
        raise IntakeError("Prepared review manifest does not include prepared review data. Prepare the PDF again from the reviewed request.")

    current_fingerprint = stable_json_hash(material)
    current_token = _signed_review_token("prepared", current_fingerprint, str(manifest_path.resolve()))
    if not hmac.compare_digest(str(review.get("review_fingerprint") or ""), current_fingerprint):
        raise IntakeError("Prepared review manifest is stale. Prepare the PDF again from the reviewed request.")
    if not hmac.compare_digest(requested["review_fingerprint"], current_fingerprint):
        raise IntakeError("Prepared review is stale for this payload. Prepare the PDF again from the reviewed request.")
    if not hmac.compare_digest(str(review.get("prepared_review_token") or ""), current_token):
        raise IntakeError("Prepared review token is stale. Prepare the PDF again from the reviewed request.")
    if not hmac.compare_digest(requested["prepared_review_token"], current_token):
        raise IntakeError("Prepared review token is stale. Prepare the PDF again from the reviewed request.")

    payload_absolute = str(_resolve_optional_path(payload_path))
    payload_paths = [str(item) for item in review.get("payload_paths") or []]
    if payload_absolute not in payload_paths:
        raise IntakeError("Prepared review does not match this draft payload. Prepare the PDF again from the reviewed request.")

    expected_targets = [target for target in material.get("targets") or [] if isinstance(target, dict)]
    target_summary = next((target for target in expected_targets if str(target.get("draft_payload") or "") == payload_absolute), None)
    if not target_summary:
        raise IntakeError("Prepared review does not include this draft payload. Prepare the PDF again from the reviewed request.")
    expected_payload_hash = str(target_summary.get("draft_payload_sha256") or "")
    if not expected_payload_hash:
        raise IntakeError("Prepared review is missing draft payload content evidence. Prepare the PDF again from the reviewed request.")
    if not hmac.compare_digest(_prepared_file_sha256(Path(payload_absolute), "draft payload"), expected_payload_hash):
        raise IntakeError("Prepared draft payload changed after review. Prepare the PDF again from the reviewed request.")

    for raw_child, expected_hash in (target_summary.get("child_payload_sha256") or {}).items():
        if not hmac.compare_digest(_prepared_file_sha256(Path(raw_child), "child draft payload"), str(expected_hash)):
            raise IntakeError("Prepared child draft payload changed after review. Prepare the group again from the reviewed requests.")

    expected_attachment_hashes = target_summary.get("attachment_sha256") if isinstance(target_summary.get("attachment_sha256"), dict) else {}
    for raw_attachment in target_summary.get("attachment_files") or []:
        attachment_path = _resolve_optional_path(raw_attachment)
        expected_hash = str(expected_attachment_hashes.get(str(attachment_path)) or "")
        if not expected_hash:
            raise IntakeError("Prepared review is missing attachment content evidence. Prepare the PDF again from the reviewed request.")
        if not hmac.compare_digest(_prepared_file_sha256(attachment_path, "attachment"), expected_hash):
            raise IntakeError("Prepared attachment changed after review. Prepare the PDF again from the reviewed request.")
    # The signed material retains the reviewed foreground evidence even though
    # the compact Gmail payload does not. Recheck only this email's children,
    # so late history blocks stale handoff/create/record without hiding siblings.
    frozen = material.get('effective_intakes') or []
    indices = list(target_summary.get('member_indices') or [])
    if not indices:
        indices = [index for index, item in enumerate(material.get('item_payloads') or [])
                   if item.get('draft_payload') == payload_absolute]
    if material.get('packet_mode'):
        indices = list(range(len(frozen)))
    for index in indices:
        if type(index) is not int or not 0 <= index < len(frozen):
            raise IntakeError('Prepared source review is stale. Prepare the PDF again from the reviewed request.')
        _require_source_history_clear(frozen[index], paths)
    return dict(review)


def diff_json_values(before: Any, after: Any, prefix: str = "") -> list[dict[str, Any]]:
    if isinstance(before, dict) and isinstance(after, dict):
        changes: list[dict[str, Any]] = []
        for key in sorted(set(before) | set(after)):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in before:
                changes.append({"path": path, "change": "added", "before": None, "after": after[key]})
            elif key not in after:
                changes.append({"path": path, "change": "removed", "before": before[key], "after": None})
            else:
                changes.extend(diff_json_values(before[key], after[key], path))
        return changes
    if before != after:
        return [{"path": prefix, "change": "updated", "before": before, "after": after}]
    return []


def profile_change_payload(
    *,
    profile_key: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    reason: str = "",
) -> dict[str, Any]:
    changed_at = datetime.now(timezone.utc).isoformat()
    changes = diff_json_values(before or {}, after or {})
    if before is None and after is not None:
        action = "created"
    elif before is not None and after is None:
        action = "deleted"
    else:
        action = "updated" if changes else "unchanged"
    after_hash = stable_json_hash(after) if after is not None else ""
    return {
        "change_id": f"{timestamp_slug()}_{(after_hash or stable_json_hash(before or {}))[:12]}",
        "changed_at": changed_at,
        "profile_key": profile_key,
        "action": action,
        "reason": str(reason or "").strip(),
        "before_hash": stable_json_hash(before) if before is not None else "",
        "after_hash": after_hash,
        "before_profile": copy.deepcopy(before) if before is not None else None,
        "after_profile": copy.deepcopy(after) if after is not None else None,
        "changes": changes,
        "send_allowed": False,
    }


def reference_change_payload(
    *,
    reference_kind: str,
    record_key: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    reason: str = "",
) -> dict[str, Any]:
    changed_at = datetime.now(timezone.utc).isoformat()
    changes = diff_json_values(before or {}, after or {})
    if before is None and after is not None:
        action = "created"
    elif before is not None and after is None:
        action = "deleted"
    else:
        action = "updated" if changes else "unchanged"
    after_hash = stable_json_hash(after) if after is not None else ""
    return {
        "change_id": f"{timestamp_slug()}_{(after_hash or stable_json_hash(before or {}))[:12]}",
        "changed_at": changed_at,
        "reference_kind": reference_kind,
        "record_key": record_key,
        "profile_key": f"{reference_kind}:{record_key}",
        "action": action,
        "reason": str(reason or "").strip(),
        "before_hash": stable_json_hash(before) if before is not None else "",
        "after_hash": after_hash,
        "before_record": copy.deepcopy(before) if before is not None else None,
        "after_record": copy.deepcopy(after) if after is not None else None,
        "changes": changes,
        "send_allowed": False,
    }


def append_profile_change_log(change: dict[str, Any], paths: AppPaths) -> None:
    records = read_json_list(paths.profile_change_log)
    records.append(change)
    write_json_list(paths.profile_change_log, records)


def _coerce_reference_bool(value: Any, *, default: bool = False) -> bool:
    if value in (None, ""):
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().casefold()
    if text in {"1", "true", "yes", "sim", "on"}:
        return True
    if text in {"0", "false", "no", "não", "nao", "off"}:
        return False
    raise IntakeError(f"Boolean value expected, got: {value}")


def normalize_service_profile_record(payload: dict[str, Any], existing: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
    key = str(payload.get("key") or payload.get("profile") or "").strip()
    if not re.fullmatch(r"[a-z][a-z0-9_]*", key):
        raise IntakeError("key is required and must use lowercase letters, numbers, and underscores.")
    existing = existing or {}
    description = str(payload.get("description", existing.get("description", "")) or "").strip()
    if not description:
        raise IntakeError("description is required.")

    defaults = copy.deepcopy(existing.get("defaults") or {})
    simple_fields = [
        "service_date_source",
        "addressee",
        "payment_entity",
        "service_entity",
        "service_entity_type",
        "service_place",
        "service_place_phrase",
        "closing_city",
        "recipient_email",
        "court_email_key",
        "recipient_override_reason",
    ]
    for field in simple_fields:
        if field in payload:
            value = payload.get(field)
            if value in (None, ""):
                defaults.pop(field, None)
            else:
                defaults[field] = str(value).strip()

    if defaults.get("recipient_email"):
        defaults["recipient_email"] = str(defaults["recipient_email"]).strip().lower()
        if not _looks_like_email(defaults["recipient_email"]):
            raise IntakeError("recipient_email must be a valid email address.")

    source = str(defaults.get("service_date_source") or "").strip()
    if source and source not in ALLOWED_SERVICE_DATE_SOURCES:
        allowed = ", ".join(sorted(ALLOWED_SERVICE_DATE_SOURCES))
        raise IntakeError(f"service_date_source must be one of: {allowed}")

    entity_type = str(defaults.get("service_entity_type") or "").strip()
    if entity_type and entity_type not in ALLOWED_SERVICE_ENTITY_TYPES:
        allowed = ", ".join(sorted(ALLOWED_SERVICE_ENTITY_TYPES))
        raise IntakeError(f"service_entity_type must be one of: {allowed}")

    if "entities_differ" in payload:
        defaults["entities_differ"] = _coerce_reference_bool(payload.get("entities_differ"), default=bool(defaults.get("entities_differ")))
    if "claim_transport" in payload:
        defaults["claim_transport"] = _coerce_reference_bool(payload.get("claim_transport"), default=bool(defaults.get("claim_transport")))

    transport = copy.deepcopy(defaults.get("transport") or {})
    if "transport_origin" in payload and payload.get("transport_origin") not in (None, ""):
        transport["origin"] = str(payload.get("transport_origin")).strip()
    if "transport_destination" in payload and payload.get("transport_destination") not in (None, ""):
        transport["destination"] = str(payload.get("transport_destination")).strip()
    if "km_one_way" in payload and payload.get("km_one_way") not in (None, ""):
        transport["km_one_way"] = _coerce_positive_int(payload.get("km_one_way"), field="km_one_way")
    if transport:
        transport.setdefault("origin", "Marmelar")
        transport.setdefault("round_trip_phrase", "ida_volta")
        defaults["transport"] = transport

    defaults.setdefault("source_filename", "user-provided-service-details")

    record = {
        "description": description,
        "defaults": defaults,
        "source_text_template": str(payload.get("source_text_template", existing.get("source_text_template", "")) or "").strip(),
        "notes_template": str(payload.get("notes_template", existing.get("notes_template", "")) or "").strip(),
    }
    return key, record


def preview_service_profile(profile_key: str, record: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    profiles = {profile_key: record}
    sample_intake = build_intake(
        profile_name=profile_key,
        case_number="999/26.0TEST",
        service_date="2026-05-03",
        profiles=profiles,
        today="2026-05-03",
    )
    questions = missing_questions(sample_intake)
    preview: dict[str, Any] = {
        "status": "needs_info" if questions else "ready",
        "sample_intake": sample_intake,
        "questions": question_payload(questions),
        "send_allowed": False,
    }
    if questions:
        preview["question_text"] = format_numbered_questions(questions)
        return preview

    profile = load_json(paths.profile)
    email_config = load_json(paths.email_config)
    court_directory = read_json_list(paths.court_emails)
    rendered = build_rendered_request(sample_intake, profile)
    recipient, recipient_source = resolve_recipient(sample_intake, email_config, court_directory)
    preview.update({
        "case_number": rendered.case_number,
        "service_date": sample_intake.get("service_date", ""),
        "recipient": recipient,
        "recipient_source": recipient_source,
        "draft_text": rendered_request_text(rendered),
    })
    return preview


def preview_service_profile_upsert(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise IntakeError("Service profile payload must be an object.")
    profiles = load_profiles(paths.service_profiles)
    key_value = str(payload.get("key") or payload.get("profile") or "").strip()
    existing = profiles.get(key_value)
    if existing is not None and not isinstance(existing, dict):
        raise IntakeError(f"Existing profile is invalid: {key_value}")
    key, record = normalize_service_profile_record(payload, existing)
    preview = preview_service_profile(key, record, paths)
    change = profile_change_payload(
        profile_key=key,
        before=copy.deepcopy(existing) if existing is not None else None,
        after=record,
        reason=str(payload.get("change_reason") or ""),
    )
    return {
        "status": "preview",
        "kind": "service_profile",
        "key": key,
        "record": record,
        "preview": preview,
        "profile_change": change,
        "send_allowed": False,
    }


def upsert_service_profile(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    result = preview_service_profile_upsert(payload, paths)
    key = result["key"]
    record = result["record"]
    change = result["profile_change"]
    profiles = load_profiles(paths.service_profiles)
    updated_profiles = copy.deepcopy(profiles)
    updated_profiles[key] = record
    write_json_object(paths.service_profiles, updated_profiles)
    if change.get("changes"):
        append_profile_change_log(change, paths)
    return {
        "status": "saved",
        "kind": "service_profile",
        "key": key,
        "record": record,
        "preview": result["preview"],
        "profile_change": change,
        "count": len(updated_profiles),
        "send_allowed": False,
    }


def _find_profile_change(payload: dict[str, Any], records: list[dict[str, Any]]) -> dict[str, Any]:
    change_id = str(payload.get("change_id") or "").strip()
    if change_id:
        for record in records:
            if str(record.get("change_id") or "").strip() == change_id:
                return record
        raise IntakeError(f"Unknown profile change ID: {change_id}")
    if payload.get("change_index") not in (None, ""):
        try:
            index = int(str(payload.get("change_index")).strip())
        except ValueError as exc:
            raise IntakeError("change_index must be a number.") from exc
        if index < 0 or index >= len(records):
            raise IntakeError(f"Profile change index is out of range: {index}")
        return records[index]
    raise IntakeError("Missing change_id or change_index for profile rollback.")


def preview_profile_rollback(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    records = read_json_list(paths.profile_change_log)
    record = _find_profile_change(payload, records)
    profile_key = str(record.get("profile_key") or "").strip()
    if not profile_key:
        raise IntakeError("Profile change log entry is missing profile_key.")
    if "before_profile" not in record or "after_profile" not in record:
        raise IntakeError("This profile change log entry cannot be rolled back because it has no profile snapshots.")

    profiles = load_profiles(paths.service_profiles)
    current_profile = profiles.get(profile_key)
    after_profile = record.get("after_profile")
    if current_profile is None:
        raise IntakeError(f"Current profile does not exist: {profile_key}")
    if stable_json_hash(current_profile) != stable_json_hash(after_profile):
        raise IntakeError(
            "This profile has changed since this log entry. Refresh the profile history and roll back the latest matching change first."
        )

    target_profile = record.get("before_profile")
    reason = str(payload.get("reason") or payload.get("change_reason") or "").strip()
    rollback_change = profile_change_payload(
        profile_key=profile_key,
        before=current_profile,
        after=target_profile or {},
        reason=reason,
    )
    rollback_change["action"] = "rolled_back"
    rollback_change["rollback_of"] = str(record.get("change_id") or "")

    if target_profile is None:
        preview = {
            "status": "will_remove",
            "message": f"Rollback will remove profile {profile_key}.",
            "questions": [],
            "send_allowed": False,
        }
    else:
        preview = preview_service_profile(profile_key, target_profile, paths)
    return {
        "status": "preview",
        "kind": "service_profile_rollback",
        "key": profile_key,
        "rollback_target": target_profile,
        "preview": preview,
        "profile_change": rollback_change,
        "send_allowed": False,
    }


def rollback_service_profile(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    preview_result = preview_profile_rollback(payload, paths)
    profile_key = preview_result["key"]
    target_profile = preview_result.get("rollback_target")
    profiles = load_profiles(paths.service_profiles)
    updated_profiles = copy.deepcopy(profiles)
    if target_profile is None:
        updated_profiles.pop(profile_key, None)
    else:
        updated_profiles[profile_key] = target_profile
    write_json_object(paths.service_profiles, updated_profiles)
    append_profile_change_log(preview_result["profile_change"], paths)
    return {
        **preview_result,
        "status": "rolled_back",
        "count": len(updated_profiles),
        "send_allowed": False,
    }


def rendered_request_text(rendered: RenderedRequest) -> str:
    return format_rendered_request_text(rendered)


def question_payload(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "number": question["number"],
            "field": question["field"],
            "question": question["question"],
            "answer_hint": question["answer_hint"],
        }
        for question in questions
    ]


def set_nested_value(data: dict[str, Any], field_path: str, value: Any) -> None:
    target = data
    parts = field_path.split(".")
    for part in parts[:-1]:
        child = target.get(part)
        if not isinstance(child, dict):
            child = {}
            target[part] = child
        target = child
    target[parts[-1]] = value


def coerce_answer_bool(value: str) -> bool:
    text = fold_match_text(value)
    if text in {"yes", "y", "sim", "true", "1", "on"}:
        return True
    if text in {"no", "n", "nao", "não", "false", "0", "off"}:
        return False
    raise IntakeError(f"Expected yes/no answer, got: {value}")


def coerce_answer_int(value: str) -> int | str:
    digits = re.sub(r"[^\d]", "", str(value or ""))
    if digits:
        return int(digits)
    return str(value or "").strip()


def answer_to_iso_date(value: str) -> str:
    text = str(value or "").strip()
    if _looks_like_iso_date(text):
        return text
    extracted = extract_first_date(text)
    return extracted


def apply_answer_to_intake(
    intake: dict[str, Any],
    field: str,
    answer: str,
    *,
    court_records: list[dict[str, Any]] | None = None,
) -> None:
    value = str(answer or "").strip()
    if not value:
        return

    if field == 'source_history_separate_service':
        identity = completed_fee_source_identity(intake)
        if value.lower() != 'separate-service' or identity is None:
            raise IntakeError('Answer separate-service only after confirming that the edited identity is a separate service from the completed fee source.')
        if not valid_source_case(intake.get('case_number')) or not _looks_like_iso_date(str(intake.get('service_date') or '')):
            raise IntakeError('Enter the separate service case number and date before confirming it.')
        intake['service_date_source'] = 'user_confirmed_exception'
        intake['source_history_exception_fingerprint'] = source_history_exception_fingerprint(intake, identity)
        return

    if field == 'mixed_notice_scope':
        if value.lower() not in {'interpreting-only', 'translation-only'}:
            raise IntakeError('Choose interpreting-only for the separate in-person service, or translation-only to set this notice aside.')
        intake[field] = value.lower()
        intake['mixed_notice_scope_fingerprint'] = source_scope_fingerprint(intake)
        return

    if field == "service_date_source":
        folded = fold_match_text(value)
        if folded in {"metadata", "photo", "foto", "image", "imagem"}:
            metadata_date = str(intake.get("photo_metadata_date") or "").strip()
            if not metadata_date:
                raise IntakeError("Cannot use metadata date because photo_metadata_date is missing.")
            intake["service_date"] = metadata_date
            intake["service_date_source"] = "photo_metadata_user_confirmed"
            return
        if folded in {"document", "documento", "paper", "source", "texto"}:
            intake["service_date_source"] = "document_text_user_confirmed"
            return
        explicit_date = answer_to_iso_date(value)
        if explicit_date:
            intake["service_date"] = explicit_date
            intake["service_date_source"] = "user_confirmed_exception"
            identity = completed_fee_source_identity(intake)
            if identity is not None:
                intake['source_history_exception_fingerprint'] = source_history_exception_fingerprint(intake, identity)
            return
        intake["service_date_source"] = value
        return

    if field == "service_date":
        explicit_date = answer_to_iso_date(value)
        if not explicit_date:
            raise IntakeError("Service date answer must include a valid date.")
        intake["service_date"] = explicit_date
        intake["service_date_source"] = "user_confirmed"
        return

    if field == "claim_transport":
        claim = coerce_answer_bool(value)
        intake["claim_transport"] = claim
        if not claim and not intake.get('travel_group_id'):
            intake.pop("transport", None)
        return

    if field == 'claim_interpreting':
        intake[field] = coerce_answer_bool(value)
        return

    if field == 'claim_options':
        choices = {'both': (True, True), 'interpreting-only': (True, False), 'travel-only': (False, True)}
        flags = choices.get(value.lower())
        if flags is None:
            raise IntakeError('Choose both, interpreting-only, or travel-only.')
        intake['claim_interpreting'], intake['claim_transport'] = flags
        return

    if field == "transport.km_one_way":
        set_nested_value(intake, field, coerce_answer_int(value))
        return

    if field == "payment_entity":
        normalized_payer, matched_record = _normalize_portuguese_payment_entity(
            value,
            intake=intake,
            court_records=court_records,
        )
        if intake.get("photo_defaults_applied") and normalized_payer != intake.get("payment_entity"):
            for routing_field in ("addressee", "recipient_email", "court_email", "court_email_key", "recipient_override_reason", "court_email_override_reason"):
                intake[routing_field] = ""
        intake["payment_entity"] = normalized_payer
        if matched_record is not None:
            intake["addressee"] = str(matched_record.get("addressee") or "").strip() or _default_addressee(normalized_payer)
            rec_email = str(matched_record.get("email") or "").strip()
            if rec_email and not str(intake.get("recipient_email") or "").strip():
                intake["recipient_email"] = rec_email
                intake["court_email"] = rec_email
            if str(matched_record.get("key") or "").strip() and not str(intake.get("court_email_key") or "").strip():
                intake["court_email_key"] = str(matched_record["key"]).strip()
        elif not str(intake.get("addressee") or "").strip() or english_addressee_leakage_token(str(intake.get("addressee") or "")):
            intake["addressee"] = _default_addressee(normalized_payer)
        return

    if field == "recipient_email" and intake.get("photo_defaults_applied"):
        for routing_field in ("court_email", "court_email_key", "recipient_override_reason", "court_email_override_reason"):
            intake[routing_field] = ""
        intake["recipient_email"] = value
        return

    if field in {'service_place', 'service_entity'} and (intake.get('photo_defaults_applied') or {}).get('service_place'):
        old_place = str(intake.get('service_place') or '').strip()
        old_entity = str(intake.get('service_entity') or '').strip()
        intake[field] = value
        other = 'service_entity' if field == 'service_place' else 'service_place'
        if not str(intake.get(other) or '').strip():
            intake[other] = value
        reconcile_photo_venue_edit(intake)
        _sync_venue_fields_on_edit(
            intake,
            field=field,
            old_place=old_place,
            old_entity=old_entity,
            new_value=value,
        )
        return

    if field == "service_place":
        old_place = str(intake.get("service_place") or "").strip()
        old_entity = str(intake.get("service_entity") or "").strip()
        _sync_venue_fields_on_edit(
            intake,
            field="service_place",
            old_place=old_place,
            old_entity=old_entity,
            new_value=value,
        )
        return

    if field == "service_entity":
        old_place = str(intake.get("service_place") or "").strip()
        old_entity = str(intake.get("service_entity") or "").strip()
        _sync_venue_fields_on_edit(
            intake,
            field="service_entity",
            old_place=old_place,
            old_entity=old_entity,
            new_value=value,
        )
        return

    set_nested_value(intake, field, value)


def apply_numbered_answers(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise IntakeError("Request must be a JSON object.")
    intake = copy.deepcopy(payload.get("intake") or {})
    if not isinstance(intake, dict):
        raise IntakeError("Request must include an intake object.")
    answer_text = str(payload.get("answers") or payload.get("answer_text") or "").strip()
    if not answer_text:
        raise IntakeError("Paste numbered answers before applying them.")

    source_check = source_history_blocker(intake, paths)
    questions = (source_check['questions'] if source_check and source_check['status'] == 'needs_info'
                 else missing_questions(intake))
    mapped = parse_numbered_answers(answer_text, questions)
    applied_fields: list[str] = []
    court_directory = read_json_list(paths.court_emails)
    for question in questions:
        field = str(question.get("field") or "")
        if field not in mapped:
            continue
        if field == 'photo_capture_city':
            apply_capture_city_answer(intake, mapped[field], preferences=load_photo_defaults(paths.ai_config),
                                      directory=court_directory)
        else:
            apply_answer_to_intake(intake, field, mapped[field], court_records=court_directory)
        applied_fields.append(field)

    review = review_intake_with_profile_evidence(intake, paths)
    return {
        **review,
        "intake": review.get("intake", intake),
        "applied_fields": applied_fields,
        "mapped_answers": mapped,
        "send_allowed": False,
    }


def duplicate_payload(record: dict[str, Any] | None) -> dict[str, Any] | None:
    if not record:
        return None
    keys = [
        "case_number",
        "service_date",
        "service_period_label",
        "status",
        "draft_id",
        "message_id",
        "thread_id",
        "recipient",
        "recipient_email",
        "pdf",
        "source_filename",
        "sent_date",
        "draft_lifecycle_status",
    ]
    payload = {key: record.get(key, "") for key in keys if record.get(key, "")}
    payload.setdefault("status", duplicate_record_status(record))
    if paper_submission_confirmed(record):
        payload.update(submission_channel='paper', submission_evidence='user_confirmed')
    elif record.get('submission_channel') == 'email':
        payload['submission_channel'] = 'email'
    return payload


def draft_payload(record: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "case_number",
        "service_date",
        "service_period_label",
        "service_start_time",
        "service_end_time",
        "status",
        "draft_id",
        "message_id",
        "thread_id",
        "recipient",
        "pdf",
        "draft_payload",
        "superseded_by",
        "supersedes",
        "notes",
        "updated_at",
    ]
    return {key: copy.deepcopy(record.get(key, "")) for key in keys if record.get(key, "") not in (None, "")}


def _identity_matches(intake: dict[str, Any], record: dict[str, Any]) -> bool:
    try:
        intake_service_date = get_service_date_value(intake)
    except IntakeError:
        return False
    intake_key = request_identity_key({
        "case_number": str(intake.get("case_number") or ""),
        "service_date": intake_service_date,
        "service_period_label": str(intake.get("service_period_label") or ""),
    })
    record_key = request_identity_key(record)
    if record_key[0] != intake_key[0] or record_key[1] != intake_key[1]:
        return False
    if intake_key[2] or record_key[2]:
        if intake_key[2] and record_key[2] and intake_key[2] != record_key[2]:
            return False
    return True


def matching_duplicate_records(intake: dict[str, Any], paths: AppPaths) -> list[dict[str, Any]]:
    return [
        record
        for record in read_json_list(paths.duplicate_index)
        if duplicate_record_blocks(record) and _identity_matches(intake, record)
    ]


def _require_request_exclusion_clear(payload: dict[str, Any], paths: AppPaths) -> None:
    for request in payload.get('underlying_requests') or [payload]:
        _require_source_history_clear(request, paths)
    try:
        require_requests_not_excluded(payload, paths.duplicate_index)
    except RequestExclusionError as exc:
        raise IntakeError(str(exc)) from exc


def source_history_blocker(intake: dict[str, Any], paths: AppPaths) -> dict[str, Any] | None:
    """Only positive history changes review; source dates never become intake dates."""
    match = completed_fee_history_match(intake, paths.duplicate_index, paths.draft_log)
    if match is None:
        return None
    identity, exclusion, duplicate, active = (match[key] for key in ('identity', 'exclusion', 'duplicate', 'active'))
    prefix = (f"Source service identity — history check only: {identity['case_number']} "
              f"on {identity['service_date']}. The intake date has not been changed. ")
    result: dict[str, Any] = {'source_history_identity': identity, 'source_history_binding': {
        'source_sha256': intake.get('source_sha256'), 'source_text': intake.get('source_text'),
        'case_number': intake.get('case_number', ''), 'service_date': intake.get('service_date', ''),
        'service_period_label': intake.get('service_period_label', '')}, 'questions': [], 'send_allowed': False}
    if exclusion:
        result.update(status='excluded', exclusion=exclusion, message=prefix + format_request_exclusion(exclusion),
                      next_safe_action=review_next_safe_action('excluded', exclusion=exclusion))
    elif duplicate:
        result.update(status='duplicate', duplicate=duplicate_payload(duplicate),
                      message=prefix + format_duplicate_message(duplicate),
                      next_safe_action=review_next_safe_action('duplicate', duplicate=duplicate))
    else:
        result.update(status='active_draft', active_gmail_drafts=[draft_payload(row) for row in active],
                      message=prefix + 'An active Gmail draft is already recorded for this source service.',
                      next_safe_action=review_next_safe_action('active_draft'))
    if match['conflict']:
        result['source_history_match'] = {key: result[key] for key in ('duplicate', 'exclusion', 'active_gmail_drafts') if key in result}
        confirmed = match['confirmed']
        if confirmed:
            result.update(status='confirmed_separate_service',
                          message=prefix + 'You confirmed the edited identity describes a separate service. Its normal review and history checks still apply.')
        else:
            questions = [{'number': 1, 'field': 'source_history_separate_service',
                          'question': (f"The edited request identity conflicts with this completed fee source ({identity['case_number']} on {identity['service_date']}). "
                                       'Does your edited case/date/service period describe a separate service?'),
                          'answer_hint': 'Confirm the separate case/date/service period first, then answer 1. separate-service; otherwise keep this completed request stopped.'}]
            result.update(status='needs_info', questions=questions, question_text=format_numbered_questions(questions),
                          message=prefix + 'The edited request identity conflicts with this completed fee source. Confirm a separate service before preparation.',
                          next_safe_action=review_next_safe_action('needs_info', questions=questions))
    return result


def _require_source_history_clear(intake: dict[str, Any], paths: AppPaths) -> None:
    try:
        require_completed_fee_history_clear(intake, paths.duplicate_index, paths.draft_log)
    except (RequestExclusionError, ValueError) as exc:
        raise IntakeError(str(exc)) from exc


def draft_lifecycle_for_intake(intake: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    exclusion = None
    try:
        service_date = get_service_date_value(intake)
    except IntakeError:
        service_date = ""
    try:
        exclusion = find_request_exclusion({**intake, "service_date": service_date}, paths.duplicate_index)
    except RequestExclusionError as exc:
        raise IntakeError(str(exc)) from exc
    duplicate_records = matching_duplicate_records(intake, paths)
    draft_log = load_draft_log(paths.draft_log)
    active_drafts = [draft_payload(record) for record in active_drafts_for(intake, draft_log)]
    duplicate_records_payload = [duplicate_payload(record) for record in duplicate_records]
    has_sent_duplicate = any(duplicate_record_status(record) == "sent" for record in duplicate_records)
    has_drafted_duplicate = any(duplicate_record_status(record) == "drafted" for record in duplicate_records)
    replacement_allowed = (bool(active_drafts) or has_drafted_duplicate) and not has_sent_duplicate
    status = "blocked" if duplicate_records or active_drafts else "clear"
    message = "No active Gmail draft or duplicate blocker found."
    if replacement_allowed:
        message = ("A previously drafted request was removed from Drafted; its duplicate warning is retained. Only use correction mode for an intentional replacement with a reason."
                   if any(record.get('draft_lifecycle_status') in {'archived', 'trashed', 'not_found', 'superseded'} for record in duplicate_records)
                   else "Active/drafted request found. Correction mode can prepare a replacement draft after a reason is provided.")
    elif has_sent_duplicate:
        message = ("This case/date was already submitted on paper. Correction mode is not available."
                   if any(paper_submission_confirmed(record) for record in duplicate_records)
                   else "A sent request already exists for this case/date. Correction mode is not available.")
    elif duplicate_records or active_drafts:
        message = "A blocking draft lifecycle record exists for this request."
    if exclusion:
        status, replacement_allowed = "blocked", False
        message = format_request_exclusion(exclusion)
    return {
        "status": status,
        "message": message,
        "active_gmail_drafts": active_drafts,
        "duplicate": duplicate_records_payload[0] if duplicate_records_payload else None,
        "duplicate_records": duplicate_records_payload,
        "exclusion": exclusion,
        "replacement_allowed": replacement_allowed,
        "blocking_statuses": sorted(BLOCKING_DUPLICATE_STATUSES),
        "send_allowed": False,
    }


def draft_lifecycle_for_email_group(underlying_requests: Any, paths: AppPaths) -> dict[str, Any]:
    if not isinstance(underlying_requests, list) or not underlying_requests or any(not isinstance(row, dict) for row in underlying_requests):
        raise IntakeError("Email group active check requires a nonempty underlying_requests array of objects.")
    checks = []
    identities = set()
    for row in underlying_requests:
        identity = _intake_identity_payload(row)
        key = request_identity_key(identity)
        if not identity['case_number'] or not identity['service_date'] or key in identities:
            raise IntakeError("Email group active check has missing or repeated request identities.")
        identities.add(key)
        checks.append({**identity, **draft_lifecycle_for_intake(identity, paths)})
    active = {}
    duplicates = []
    for check in checks:
        for draft in check['active_gmail_drafts']:
            active[str(draft.get('draft_id') or '')] = draft
        duplicates.extend(check['duplicate_records'])
    blocked = any(check['status'] != 'clear' for check in checks)
    replacement = blocked and all(check['status'] == 'clear' or check['replacement_allowed'] for check in checks)
    exclusions = [check["exclusion"] for check in checks if check.get("exclusion")]
    return {"status": "blocked" if blocked else "clear", "message": format_request_exclusion(exclusions[0]) if exclusions else "One or more group requests have an existing draft or duplicate blocker." if blocked else "All email group requests are clear.",
            "member_checks": checks, "active_gmail_drafts": list(active.values()),
            "exclusions": exclusions,
            "duplicate": duplicates[0] if duplicates else None, "duplicate_records": duplicates,
            "replacement_allowed": replacement, "can_prepare": not blocked, "can_create_new_draft": not blocked,
            "needs_correction": blocked and replacement, "blocking_statuses": sorted(BLOCKING_DUPLICATE_STATUSES), "send_allowed": False}


def next_safe_action(
    *,
    state: str,
    title: str,
    detail: str,
    button_id: str = "",
    blocked: bool = False,
) -> dict[str, Any]:
    return {
        "state": state,
        "title": title,
        "detail": detail,
        "button_id": button_id,
        "blocked": bool(blocked),
        "send_allowed": False,
    }


def review_next_safe_action(status: str, *, questions: list[dict[str, Any]] | None = None, duplicate: dict[str, Any] | None = None, exclusion: dict[str, Any] | None = None) -> dict[str, Any]:
    if status == "excluded":
        return next_safe_action(
            state="stop_excluded_request",
            title="Already handled — confirmed by you" if (exclusion or {}).get("kind") == "user_confirmed_done" else "Excluded by your saved decision",
            detail="Your saved decision excludes this request. No new PDF or Gmail draft should be created.",
            blocked=True,
        )
    if status == "set_aside":
        return next_safe_action(
            state="set_aside_translation",
            title="Set this source aside",
            detail="This looks like a translation or word-count request. Do not generate an interpreting honorários PDF from it.",
            blocked=True,
        )
    if status == "needs_info":
        count = len(questions or [])
        question_word = "question" if count == 1 else "questions"
        return next_safe_action(
            state="answer_questions",
            title=f"Answer {count} {question_word} before PDF creation",
            detail=f"{count} numbered {question_word} need an answer. Provide short numbered replies, then apply the answers and review again.",
            button_id="apply-numbered-answers",
            blocked=True,
        )
    if status == "duplicate":
        duplicate_status = duplicate_record_status(duplicate or {})
        if duplicate_status == "drafted":
            retained = (duplicate or {}).get('draft_lifecycle_status') in {'archived', 'trashed', 'not_found', 'superseded'}
            return next_safe_action(
                state="choose_correction_mode",
                title="Previously drafted — warning retained" if retained else "Review the existing draft first",
                detail=("This request was removed from Drafted, but this case/date is still protected. Stop to avoid repeating it; only use correction mode for an intentional replacement with a reason."
                        if retained else "A drafted request already protects this case/date. Only prepare a replacement if this is an intentional correction and you add a correction reason."),
                button_id="prepare-replacement-draft",
                blocked=True,
            )
        return next_safe_action(
            state="stop_duplicate_sent",
            title="Stop before generating",
            detail=("This case/date was already submitted on paper. Treat this as a likely duplicate unless you confirm a separate service period."
                    if paper_submission_confirmed(duplicate or {})
                    else "A sent request already exists for this case/date. Treat this as a likely duplicate unless you confirm a separate service period."),
            blocked=True,
        )
    if status == "active_draft":
        return next_safe_action(
            state="choose_correction_mode",
            title="Use correction mode only if replacing",
            detail="An active Gmail draft already exists. Add a correction reason before preparing any replacement PDF or payload.",
            button_id="prepare-replacement-draft",
            blocked=True,
        )
    if status == "error":
        return next_safe_action(
            state="fix_blocker",
            title="Fix the intake blocker",
            detail="Resolve the validation error shown above, then review the request again before generating anything.",
            button_id="review-intake",
            blocked=True,
        )
    return next_safe_action(
        state="prepare_pdf",
        title="Review the draft text, then prepare",
        detail="Confirm the Portuguese text, recipient, service date, place, and kilometers. Then create the fee-request PDF and draft payload.",
        button_id="drawer-prepare-intake",
        blocked=False,
    )


def prepared_next_safe_action(packet_mode: bool = False, gmail_status: dict[str, Any] | None = None) -> dict[str, Any]:
    attachment_label = "packet PDF" if packet_mode else "generated PDF"
    if (
        isinstance(gmail_status, dict)
        and gmail_status.get("recommended_mode") == "gmail_api"
        and bool(gmail_status.get("draft_create_ready"))
    ):
        return next_safe_action(
            state="review_gmail_draft_args",
            title="Create Gmail Draft in-app",
            detail=(
                f"Inspect the {attachment_label}, recipient, body, and attachment array. Then tick the Gmail handoff checklist and use the guarded Create Gmail Draft action. Manual Draft Handoff remains available as a fallback."
            ),
            button_id="create-gmail-api-draft",
            blocked=False,
        )
    return next_safe_action(
        state="review_gmail_draft_args",
        title="Use Manual Draft Handoff",
        detail=(
            f"Inspect the {attachment_label}, recipient, body, and attachment array. Then use the exact _create_draft args in Manual Draft Handoff and record the returned Gmail IDs locally."
        ),
        button_id="record-parsed-prepared-draft",
        blocked=False,
    )


def _legacy_profile_defaults(paths: AppPaths) -> dict[str, Any]:
    return _read_json_object_if_exists(paths.profile)


def load_personal_profiles(paths: AppPaths) -> dict[str, Any]:
    return load_profile_store(paths.personal_profiles, paths.profile, paths.known_destinations)


def personal_profiles_summary(paths: AppPaths) -> dict[str, Any]:
    return profile_summary(load_personal_profiles(paths))


def selected_personal_profile(paths: AppPaths, intake: dict[str, Any] | None = None) -> dict[str, Any]:
    store = load_personal_profiles(paths)
    profile_id = str((intake or {}).get("personal_profile_id") or "").strip()
    return find_profile(store, profile_id)


def generator_profile_for_intake(paths: AppPaths, intake: dict[str, Any] | None = None) -> dict[str, Any]:
    profile = selected_personal_profile(paths, intake)
    return profile_to_generator_profile(profile, _legacy_profile_defaults(paths))


def _normalize_source_case_confirmation(intake: dict[str, Any]) -> None:
    if intake.get('case_number_requires_confirmation') or 'source_case_numbers' in intake:
        value = valid_source_case(intake.get('case_number'))
        intake['case_number'] = value
        intake['case_number_requires_confirmation'] = not bool(value)


def effective_intake_for_profile(intake: dict[str, Any], paths: AppPaths) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    intake = copy.deepcopy(intake)
    preserve_review_field_clears(intake, intake)
    reconcile_photo_venue_edit(intake)
    # Older numbered venue answers used a generic "em" clause even before
    # GNR/PSP/Tribunal names. Normalize only that exact generated form on re-review.
    place = str(intake.get('service_place') or '').strip()
    if place and intake.get('service_place_phrase') == f'em diligência realizada em {place}':
        entity = 'Polícia Judiciária' if source_mentions_pj_context(intake) else str(intake.get('service_entity') or place)
        intake['service_place_phrase'] = build_service_place_clause({**intake, 'service_place_phrase': ''}, entity)
    _normalize_source_case_confirmation(intake)
    profile = selected_personal_profile(paths, intake)
    if intake.get('source_kind') == 'photo' or intake.get('confirmed_source_location_evidence'):
        confirmation = apply_confirmed_source_location(
            intake, preferences=load_photo_defaults(paths.ai_config), directory=read_json_list(paths.court_emails),
            personal_profile_id=str(profile.get('id') or ''),
            personal_profile_origin=str(profile.get('travel_origin_label') or ''))
        if confirmation['status'] in {'source_conflict', 'invalid_configuration'}:
            raise IntakeError('Saved source-location confirmation needs review: ' + '; '.join(confirmation['conflicts']))
        intake = confirmation['intake']
        memory = intake.get('confirmed_source_location_evidence') or {}
        if ((memory.get('fact_groups') or {}).get('physical_host') == intake.get('service_place')
                and intake.get('service_place')):
            clear_missing_venue_warning(intake)
    effective, provenance = apply_profile_defaults_to_intake(intake, profile)
    memory = effective.get('confirmed_source_location_evidence') or {}
    memory_fields = memory.get('applied_fields') or {}
    if (memory_fields.get('service_place') == effective.get('service_place')
            and effective.get('service_place')):
        # Personal travel inferred from a remembered host belongs to that host
        # for freshness cleanup; it is not a user-confirmed distance fact.
        for field in ('transport.destination', 'transport.km_one_way'):
            if field in provenance.get('applied', []):
                memory_fields[field] = (effective.get('transport') or {}).get(field.split('.')[1])
        transport = effective.get('transport') or {}
        if (memory_fields.get('transport.destination') == transport.get('destination')
                and transport.get('destination')):
            memory.update(travel_personal_profile_id=str(profile.get('id') or ''),
                          travel_origin=str(transport.get('origin') or ''),
                          travel_destination=str(transport['destination']))
        memory['applied_fields'] = memory_fields
    source_location = effective.get('source_location_evidence') or {}
    if (isinstance(source_location, dict) and source_location.get('source_sha256') == effective.get('source_sha256')
            and 'transport.km_one_way' in provenance.get('applied', [])
            and (source_location.get('applied_fields') or {}).get('transport.destination')
                == (effective.get('transport') or {}).get('destination')):
        source_location.setdefault('applied_fields', {})['transport.km_one_way'] = effective['transport']['km_one_way']
    preserve_review_field_clears(intake, effective)
    payer = str(effective.get('payment_entity') or '').strip()
    if payer:
        court_records = read_json_list(paths.court_emails)
        normalized_payer, matched_record = _normalize_portuguese_payment_entity(
            payer,
            intake=effective,
            court_records=court_records,
        )
        current_addressee = str(effective.get('addressee') or '').strip()
        if normalized_payer != payer or matched_record is not None:
            was_default_raw = (not current_addressee) or (current_addressee == _default_addressee(payer))
            effective['payment_entity'] = normalized_payer
            if was_default_raw or english_addressee_leakage_token(current_addressee):
                matched_addr = str((matched_record or {}).get('addressee') or '').strip()
                effective['addressee'] = matched_addr or _default_addressee(normalized_payer)
            if matched_record is not None:
                cleared = set(effective.get('review_cleared_fields') or [])
                rec_email = str(matched_record.get('email') or '').strip()
                if rec_email and not str(effective.get('recipient_email') or '').strip() and 'recipient_email' not in cleared:
                    effective['recipient_email'] = rec_email
                    effective['court_email'] = rec_email
                if str(matched_record.get('key') or '').strip() and not str(effective.get('court_email_key') or '').strip():
                    effective['court_email_key'] = str(matched_record['key']).strip()
        elif (not current_addressee and classify_entity_type(normalized_payer) in {'court', 'ministerio_publico'}):
            effective['addressee'] = _default_addressee(normalized_payer)
    if 'transport.km_one_way' in effective.get('review_cleared_fields', []):
        provenance['applied'] = [field for field in provenance['applied'] if field != 'transport.km_one_way']
        provenance['distance_source'] = ''
    generator_profile = profile_to_generator_profile(profile, _legacy_profile_defaults(paths))
    saved_closing_city = str(_legacy_profile_defaults(paths).get("default_closing_city") or "").strip()
    photo_defaults = effective.get("photo_defaults_applied") if isinstance(effective.get("photo_defaults_applied"), dict) else {}
    closing_location_uncertain = (
        str(photo_defaults.get("routing_status") or "").strip() in {"missing_city", "ambiguous_city"}
        and not str(effective.get("photo_capture_city") or "").strip()
    )
    if (
        not str(effective.get("closing_city") or "").strip()
        and saved_closing_city
        and not closing_location_uncertain
        and 'closing_city' not in effective.get('review_cleared_fields', [])
    ):
        effective["closing_city"] = saved_closing_city
        provenance["applied"].append("closing_city")
    return effective, generator_profile, provenance


def personal_profile_payload(profile: dict[str, Any], *, is_main: bool = False) -> dict[str, Any]:
    return {
        **profile,
        "display_name": profile_display_name(profile),
        "is_main": is_main,
        "missing_required_fields": missing_required_fields(profile),
    }


def new_personal_profile(paths: AppPaths) -> dict[str, Any]:
    profile = blank_profile()
    return {
        "status": "created",
        "profile": personal_profile_payload(profile),
        "write_allowed": False,
        "send_allowed": False,
    }


def save_personal_profile(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    incoming = profile_from_mapping(payload.get("profile") if isinstance(payload.get("profile"), dict) else payload)
    validate_profile(incoming)
    store = load_personal_profiles(paths)
    profiles = [
        copy.deepcopy(incoming) if str(profile.get("id") or "") == incoming["id"] else profile
        for profile in store.get("profiles", [])
        if isinstance(profile, dict)
    ]
    if incoming["id"] not in {str(profile.get("id") or "") for profile in profiles}:
        profiles.append(copy.deepcopy(incoming))
    primary_id = incoming["id"] if bool(payload.get("make_main") or payload.get("is_main")) else store.get("primary_profile_id")
    saved = save_profile_store(
        paths.personal_profiles,
        paths.profile,
        {"schema_version": 1, "primary_profile_id": primary_id, "profiles": profiles},
        legacy_defaults=_legacy_profile_defaults(paths),
    )
    return {
        "status": "saved",
        "message": f"Saved personal profile {profile_display_name(incoming)}.",
        "profile": personal_profile_payload(incoming, is_main=saved.get("primary_profile_id") == incoming["id"]),
        "profiles": profile_summary(saved),
        "write_allowed": True,
        "send_allowed": False,
    }


def set_main_personal_profile(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    profile_id = str(payload.get("profile_id") or payload.get("id") or "").strip()
    if not profile_id:
        raise IntakeError("Missing personal profile id.")
    store = load_personal_profiles(paths)
    profile = find_profile(store, profile_id)
    saved = save_profile_store(
        paths.personal_profiles,
        paths.profile,
        {"schema_version": 1, "primary_profile_id": profile_id, "profiles": store.get("profiles", [])},
        legacy_defaults=_legacy_profile_defaults(paths),
    )
    return {
        "status": "saved",
        "message": f"{profile_display_name(profile)} is now the main personal profile.",
        "profiles": profile_summary(saved),
        "write_allowed": True,
        "send_allowed": False,
    }


def delete_personal_profile(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    profile_id = str(payload.get("profile_id") or payload.get("id") or "").strip()
    if not profile_id:
        raise IntakeError("Missing personal profile id.")
    store = load_personal_profiles(paths)
    profiles = [profile for profile in store.get("profiles", []) if isinstance(profile, dict)]
    if len(profiles) <= 1:
        raise IntakeError("Cannot delete the only personal profile.")
    remaining = [profile for profile in profiles if str(profile.get("id") or "") != profile_id]
    if len(remaining) == len(profiles):
        raise IntakeError(f"Unknown personal profile: {profile_id}")
    primary_id = str(store.get("primary_profile_id") or "")
    if primary_id == profile_id:
        primary_id = str(remaining[0].get("id") or "")
    saved = save_profile_store(
        paths.personal_profiles,
        paths.profile,
        {"schema_version": 1, "primary_profile_id": primary_id, "profiles": remaining},
        legacy_defaults=_legacy_profile_defaults(paths),
    )
    return {
        "status": "deleted",
        "message": "Personal profile deleted locally. LegalPDF Translate was not modified.",
        "profiles": profile_summary(saved),
        "write_allowed": True,
        "send_allowed": False,
    }


def preview_legalpdf_personal_profile_import(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    incoming = load_legalpdf_profiles(payload)
    current = load_personal_profiles(paths)
    _merged, changes = merge_profile_stores(current, incoming)
    return {
        "status": "previewed",
        "message": "LegalPDF personal profile import preview is ready. No local files were changed and LegalPDF was not modified.",
        "incoming_profile_count": len(incoming.get("profiles") or []),
        "current_profile_count": len(current.get("profiles") or []),
        "primary_profile_id": incoming.get("primary_profile_id"),
        "changes": changes,
        "confirmation_phrase": LEGALPDF_PROFILE_IMPORT_CONFIRMATION_PHRASE,
        "write_allowed": False,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }


def apply_legalpdf_personal_profile_import(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not bool(payload.get("confirm_import")):
        raise IntakeError("LegalPDF profile import requires confirm_import=true and the exact confirmation phrase.")
    phrase = str(payload.get("confirmation_phrase") or "").strip()
    if phrase != LEGALPDF_PROFILE_IMPORT_CONFIRMATION_PHRASE:
        raise IntakeError(f'LegalPDF profile import requires confirmation phrase "{LEGALPDF_PROFILE_IMPORT_CONFIRMATION_PHRASE}".')
    reason = str(payload.get("import_reason") or payload.get("reason") or "").strip()
    if len(reason) < 8:
        raise IntakeError("LegalPDF profile import requires a short import_reason.")
    incoming = load_legalpdf_profiles(payload)
    current = load_personal_profiles(paths)
    merged, changes = merge_profile_stores(current, incoming)
    pre_import_backup = backup_payload(paths)
    pre_import_backup["reason"] = f"Automatic backup before LegalPDF personal profile import: {reason}"
    backup_file = write_backup_file(pre_import_backup, paths, prefix="pre-legalpdf-profiles-import-backup")
    saved = save_profile_store(
        paths.personal_profiles,
        paths.profile,
        merged,
        legacy_defaults=_legacy_profile_defaults(paths),
    )
    report = personal_profile_import_report(changes, reason, str(backup_file))
    paths.integration_report_output_dir.mkdir(parents=True, exist_ok=True)
    report_id = f"legalpdf-personal-profiles-import-{timestamp_slug()}-{secrets.token_hex(4)}"
    report_file = paths.integration_report_output_dir / f"{report_id}.json"
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "status": "imported",
        "message": "LegalPDF personal profiles were copied into this Honorários app. LegalPDF Translate was not modified.",
        "profiles": profile_summary(saved),
        "changes": changes,
        "pre_import_backup_file": str(backup_file),
        "import_report_file": str(report_file),
        "backup_status": backup_status_payload(paths),
        "write_allowed": True,
        "legalpdf_write_allowed": False,
        "send_allowed": False,
    }


def gmail_api_status(paths: AppPaths) -> dict[str, Any]:
    return gmail_status_payload(paths.gmail_config)


def gmail_api_auth_status(paths: AppPaths, *, force_refresh: bool = False) -> dict[str, Any]:
    return probe_gmail_live_auth(paths.gmail_config, force_refresh=force_refresh)


def ai_config_save(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    return save_ai_local_config(payload, paths.ai_config)


def ai_connection_test(paths: AppPaths) -> dict[str, Any]:
    return test_ai_connection(paths.ai_config)


def gmail_api_config_save(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    return save_gmail_local_config(payload, paths.gmail_config)


def gmail_api_oauth_start(
    paths: AppPaths,
    *,
    purpose: str = "drafts",
    redirect_uri_override: str | None = None,
) -> dict[str, Any]:
    return gmail_oauth_start(
        paths.gmail_config,
        purpose=purpose,
        redirect_uri_override=redirect_uri_override,
    )


def gmail_api_oauth_callback(*, code: str, state: str, paths: AppPaths, error: str = "") -> dict[str, Any]:
    return gmail_oauth_callback(code=code, state=state, config_path=paths.gmail_config, error=error)


def gmail_sent_sync_status(paths: AppPaths) -> dict[str, Any]:
    from .gmail_sent_sync import fake_gmail_sent_sync_enabled, sent_sync_last_result
    gmail = gmail_api_status(paths)
    fake = fake_gmail_sent_sync_enabled(paths)
    ready = fake or gmail_sent_read_ready(paths.gmail_config)
    return {"status": "ready" if ready else "authorization_required" if gmail.get("configured") else "disconnected",
            "configured": fake or bool(gmail.get("configured")), "connected": fake or bool(gmail.get("connected")),
            "read_ready": ready, "workspace_id": workspace_runtime_id(paths), "last_result": sent_sync_last_result(paths),
            "send_allowed": False, "gmail_write_allowed": False}


def gmail_sent_sync(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    from .gmail_sent_sync import sync_gmail_sent_status
    workspace_id = workspace_runtime_id(paths)
    if payload.get("workspace_id") != workspace_id:
        raise IntakeError("The app workspace changed. Reload before checking Gmail.")
    if not isinstance(payload.get("force", False), bool):
        raise IntakeError("Sync force must be true or false.")
    result = sync_gmail_sent_status(paths, force=payload.get("force", False),
        apply_confirmed=lambda record, evidence: apply_verified_sent_unlocked(paths.draft_log, paths.duplicate_index, record, evidence))
    return {**result, "workspace_id": workspace_id, "send_allowed": False, "gmail_write_allowed": False}


def gmail_api_draft_verify(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    return verify_gmail_draft_exists(payload, paths.gmail_config)


def archive_draft(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    """Remove a recorded email from Drafted without retiring its requests."""
    if payload.get('workspace_id') != workspace_runtime_id(paths):
        raise IntakeError('The app workspace changed. Reload before removing a draft.')
    if payload.get('confirm_archive') is not True:
        raise IntakeError('Confirm removing this draft while keeping its duplicate warning.')
    draft_id = str(payload.get('draft_id') or '').strip()
    message_id = str(payload.get('message_id') or '').strip()
    with attempt_lock(paths.draft_log):
        matches = [row for row in load_draft_log(paths.draft_log) if row.get('draft_id') == draft_id]
        if not draft_id or not message_id or len(matches) != 1 or matches[0].get('message_id') != message_id:
            raise IntakeError('This draft history changed. Refresh Recent Work before removing it.')
        record = matches[0]
        if record.get('status') not in {'active', 'archived'}:
            raise IntakeError('This request is no longer an active draft. Refresh Recent Work.')
        # Membership and paths come from the recorded email, never client-supplied fields.
        request = _payload_from_existing_draft(record, status='archived',
                    notes='Removed from Drafted at user request. Duplicate warning retained; Gmail was not changed.')
        result = record_draft(request, paths, _attempt_lock_held=True)
    return {**result, 'lifecycle_status': 'archived', 'duplicate_protection_retained': True,
            'message': 'Removed from Drafted. Duplicate warnings are retained for every request in this email.',
            'send_allowed': False, 'gmail_write_allowed': False, 'gmail_contacted': False}


def reconcile_gmail_draft_not_found(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not bool(payload.get("confirm_not_found")):
        raise IntakeError("Confirm the missing Gmail draft before marking the local lifecycle record as not_found.")
    reason = str(payload.get("reconciliation_reason") or payload.get("reason") or "").strip()
    if len(reason) < 8:
        raise IntakeError("Add a short reconciliation reason before marking the local lifecycle record as not_found.")

    verification = gmail_api_draft_verify(payload, paths)
    if verification.get("status") != "not_found":
        raise IntakeError("Gmail still reports this draft as existing. Local records were not changed.")

    record_payload = dict(payload)
    record_payload["status"] = "not_found"
    record_payload["notes"] = (
        "Marked not_found from Recent Work after Gmail draft verification returned not_found. "
        f"Reason: {reason}"
    )
    record_payload.pop("confirm_not_found", None)
    record_payload.pop("reconciliation_reason", None)
    record = record_draft(record_payload, paths)
    retained = any(row.get('draft_id') == record_payload.get('draft_id') and row.get('duplicate_warning_retained') is True
                   for row in load_draft_log(paths.draft_log))
    return {
        **record,
        "lifecycle_status": "not_found",
        "duplicate_protection_retained": retained,
        "verification": verification,
        "gmail_api_action": "users.drafts.get",
        "draft_only": True,
        "send_allowed": False,
        "write_allowed": True,
        "managed_data_changed": True,
        "local_records_changed": True,
    }


def _load_prepared_draft_payload(payload_path: str | Path) -> tuple[Path, dict[str, Any]]:
    raw_text = str(payload_path or "").strip()
    if not raw_text:
        raise IntakeError("Gmail draft creation requires a prepared draft payload path.")
    raw_path = Path(raw_text)
    path = raw_path if raw_path.is_absolute() else ROOT / raw_path
    absolute = path.resolve()
    if not absolute.exists() or not absolute.is_file():
        raise IntakeError(f"Prepared draft payload does not exist: {absolute}")
    try:
        payload = json.loads(absolute.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise IntakeError(f"Prepared draft payload is invalid JSON: {absolute}") from exc
    if not isinstance(payload, dict):
        raise IntakeError(f"Prepared draft payload must be a JSON object: {absolute}")
    errors = validate_draft_payload(payload)
    if errors:
        raise IntakeError("Prepared draft payload is not Gmail-ready: " + "; ".join(errors))
    return absolute, payload


def _prepared_payload_request_identities(draft_payload: dict[str, Any]) -> list[dict[str, Any]]:
    source_requests = draft_payload.get("underlying_requests")
    if not isinstance(source_requests, list) or not source_requests:
        source_requests = [draft_payload]

    identities: list[dict[str, Any]] = []
    for source in source_requests:
        if not isinstance(source, dict):
            continue
        case_number = str(source.get("case_number") or "").strip()
        service_date = str(source.get("service_date") or "").strip()
        if not case_number or not service_date:
            continue
        identity: dict[str, Any] = {
            "case_number": case_number,
            "service_date": service_date,
            "service_period_label": str(source.get("service_period_label") or "").strip(),
            "service_start_time": str(source.get("service_start_time") or "").strip(),
            "service_end_time": str(source.get("service_end_time") or "").strip(),
        }
        identity.update({key: source[key] for key in ('claim_interpreting', 'claim_transport', 'travel_group_id', 'travel_group_binding') if key in source})
        identities.append(identity)

    if not identities:
        raise IntakeError("Prepared Gmail payload is missing case/date identity for duplicate checks.")
    return identities


def _gmail_correction_reason(payload: dict[str, Any]) -> str:
    for key in ("correction_reason", "reason", "notes"):
        value = str(payload.get(key) or "").strip()
        if value:
            return value
    return ""


def _lifecycle_blocking_draft_ids(lifecycle: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    active = lifecycle.get("active_gmail_drafts") if isinstance(lifecycle.get("active_gmail_drafts"), list) else []
    duplicates = lifecycle.get("duplicate_records") if isinstance(lifecycle.get("duplicate_records"), list) else []
    for record in [*active, *duplicates]:
        if not isinstance(record, dict):
            continue
        draft_id = str(record.get("draft_id") or "").strip()
        status = str(record.get("status") or "").strip()
        if draft_id and status in {"active", "drafted"}:
            ids.append(draft_id)
    return sorted(set(ids))


def _assert_gmail_create_duplicate_clear(
    *,
    request_payload: dict[str, Any],
    draft_payload: dict[str, Any],
    paths: AppPaths,
) -> dict[str, Any]:
    _require_request_exclusion_clear(draft_payload, paths)
    identities = _prepared_payload_request_identities(draft_payload)
    try:
        validate_superseded_request_coverage(identities, load_draft_log(paths.draft_log), _coerce_supersedes(request_payload.get('supersedes')))
    except ValueError as exc:
        raise IntakeError('Draft replacement blocked before contacting Gmail: ' + str(exc)) from exc
    try:
        validate_travel_payload_groups(identities, prior_requests=recorded_claims(paths))
    except ClaimError as exc:
        raise IntakeError('Gmail draft creation blocked before contacting Gmail: ' + str(exc)) from exc
    lifecycles: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    for identity in identities:
        lifecycle = draft_lifecycle_for_intake(identity, paths)
        lifecycle["request_identity"] = duplicate_key_payload(identity)
        lifecycles.append(lifecycle)
        if lifecycle.get("status") != "clear":
            blockers.append(lifecycle)

    if not blockers:
        return {
            "requests": [duplicate_key_payload(identity) for identity in identities],
            "lifecycles": lifecycles,
            "blockers": [],
            "correction_mode": False,
        }

    sent_blockers = [
        blocker for blocker in blockers
        if not bool(blocker.get("replacement_allowed"))
    ]
    if sent_blockers:
        descriptions = [
            " · ".join(str(item) for item in blocker.get("request_identity", {}).values() if item)
            for blocker in sent_blockers
        ]
        if any(paper_submission_confirmed(row) for blocker in sent_blockers for row in blocker.get('duplicate_records', [])):
            raise IntakeError(
                "Gmail draft creation blocked before contacting Gmail because a request was already submitted on paper: "
                + '; '.join(descriptions) + '.'
            )
        raise IntakeError(
            "Gmail draft creation blocked before contacting Gmail because a sent or non-replaceable "
            f"request already exists: {'; '.join(descriptions)}."
        )

    supersedes = _coerce_supersedes(request_payload.get("supersedes"))
    correction_reason = _gmail_correction_reason(request_payload)
    if not supersedes or len(correction_reason) < 8:
        raise IntakeError(
            "Gmail draft creation blocked before contacting Gmail because an active/drafted request already exists. "
            "Use correction mode with supersedes plus a short correction reason before creating a replacement draft."
        )

    required_supersedes = sorted(set().union(*[_lifecycle_blocking_draft_ids(blocker) for blocker in blockers]))
    if required_supersedes:
        missing = [draft_id for draft_id in required_supersedes if draft_id not in supersedes]
        if missing:
            raise IntakeError(
                "Correction mode must supersede the blocking draft ID(s) before Gmail is contacted: "
                + ", ".join(missing)
            )
        draft_log_ids = {
            str(record.get("draft_id") or "").strip()
            for record in load_draft_log(paths.draft_log)
            if str(record.get("draft_id") or "").strip()
        }
        unknown = [draft_id for draft_id in supersedes if draft_id not in draft_log_ids]
        if unknown:
            raise IntakeError(
                "Correction mode references draft ID(s) that are not in the local draft log, so Gmail was not contacted: "
                + ", ".join(unknown)
            )
    elif any(blocker.get("duplicate_records") for blocker in blockers):
        raise IntakeError(
            "Gmail draft creation blocked before contacting Gmail because a drafted duplicate has no draft ID to supersede. "
            "Mark the old record as superseded/trashed first, then create the replacement."
        )

    return {
        "requests": [duplicate_key_payload(identity) for identity in identities],
        "lifecycles": lifecycles,
        "blockers": blockers,
        "correction_mode": True,
        "correction_reason": correction_reason,
        "supersedes": supersedes,
    }


def _gmail_create_confirmation(
    *,
    gmail_result: dict[str, Any],
    record_result: dict[str, Any],
    payload_path: Path,
    duplicate_check: dict[str, Any],
    paths: AppPaths,
) -> dict[str, Any]:
    attachment_files = [str(item) for item in gmail_result.get("attachment_files") or []]
    attachment_hashes = dict(gmail_result.get("attachment_sha256") or {})
    return {
        "status": "created",
        "provider": "gmail_api",
        "gmail_api_action": gmail_result.get("gmail_api_action", "users.drafts.create"),
        "fake_mode": bool(gmail_result.get("fake_mode")),
        "draft_id": gmail_result.get("draft_id", ""),
        "message_id": gmail_result.get("message_id", ""),
        "thread_id": gmail_result.get("thread_id", ""),
        "to": gmail_result.get("to", ""),
        "subject": gmail_result.get("subject", ""),
        "attachment_files": attachment_files,
        "attachment_basenames": list(gmail_result.get("attachment_basenames") or [Path(item).name for item in attachment_files]),
        "attachment_sha256": attachment_hashes,
        "attachment_count": len(attachment_files),
        "duplicate_records_created": list(record_result.get("duplicate_keys") or []),
        "recorded_duplicate_count": int(record_result.get("recorded_duplicate_count") or 0),
        "superseded_drafts": list(record_result.get("superseded_drafts") or []),
        "duplicate_check_requests": list(duplicate_check.get("requests") or []),
        "correction_mode": bool(duplicate_check.get("correction_mode")),
        "draft_payload": str(payload_path),
        "draft_log_path": str(paths.draft_log.resolve()),
        "duplicate_index_path": str(paths.duplicate_index.resolve()),
        "draft_only": True,
        "send_allowed": False,
    }


@contextlib.contextmanager
def _gmail_create_lock_for_payload(draft_payload: dict[str, Any]):
    identities = [
        duplicate_key_payload(identity)
        for identity in _prepared_payload_request_identities(draft_payload)
    ]
    keys = sorted({json.dumps(identity, ensure_ascii=True, sort_keys=True) for identity in identities})
    with _GMAIL_CREATE_LOCKS_GUARD:
        locks = [_GMAIL_CREATE_LOCKS.setdefault(key, threading.Lock()) for key in keys]
    # Overlapping grouped and individual requests must serialize on the same child identity.
    with contextlib.ExitStack() as stack:
        for lock in locks:
            stack.enter_context(lock)
        yield


def create_and_record_gmail_api_draft(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    if not bool(payload.get("gmail_handoff_reviewed")):
        raise IntakeError("Review the PDF preview and exact Gmail draft args before creating a Gmail draft.")
    if payload.get("recover_attempt_id") or payload.get("resolve_attempt_id"):
        return reconcile_gmail_create_attempt(payload, paths)
    raw_payload_path = payload.get("payload") or payload.get("draft_payload")
    prepared_review = require_current_prepared_review(payload, raw_payload_path, paths)
    supersedes = _coerce_supersedes(payload.get("supersedes"))
    explicit_correction_reason = str(payload.get("correction_reason") or payload.get("reason") or "").strip()
    if (supersedes or explicit_correction_reason) and not bool(prepared_review.get("correction_mode")):
        raise IntakeError("Gmail draft correction mode requires a prepared review created in correction mode.")
    prepared_correction_reason = str(prepared_review.get("correction_reason") or "").strip()
    if explicit_correction_reason and prepared_correction_reason and explicit_correction_reason != prepared_correction_reason:
        raise IntakeError("Gmail draft correction reason does not match the prepared review. Prepare the replacement again.")
    payload_path, draft_payload = _load_prepared_draft_payload(raw_payload_path)
    with attempt_lock(paths.draft_log), _gmail_create_lock_for_payload(draft_payload):
        attempts = load_attempts(paths.draft_log)
        prior = pending_attempt(attempts, _prepared_payload_request_identities(draft_payload))
        if prior:
            return gmail_attempt_response(prior)
        duplicate_check = _assert_gmail_create_duplicate_clear(
            request_payload=payload,
            draft_payload=draft_payload,
            paths=paths,
        )
        if gmail_status_payload(paths.gmail_config).get('reauthorization_required'):
            previous = next((row for row in reversed(attempts) if row.get('state') == 'not_created'
                             and row.get('payload') == str(payload_path)
                             and row.get('failure_stage') == 'oauth_refresh' and row.get('error_code') == 'invalid_grant'
                             and row.get('gmail_draft_create_called') is False), {})
            return gmail_authorization_not_created_response(paths, attempt_id=previous.get('attempt_id', ''))
        manifest = load_json(Path(prepared_review["manifest"]))
        target = next(item for item in manifest["prepared_review_material"]["targets"]
                      if item["draft_payload"] == str(payload_path))
        attempt = new_attempt(_prepared_payload_request_identities(draft_payload),
                              payload=str(payload_path), target=target, prepared_review=prepared_review,
                              gmail_create_draft_args=draft_payload["gmail_create_draft_args"],
                              request_payload={key: payload[key] for key in ("notes", "supersedes", "correction_reason") if key in payload})
        attempts.append(attempt)
        # A durable reservation precedes the external side effect. A crash or lost
        # response therefore cannot silently make a second create safe to retry.
        save_attempts(paths.draft_log, attempts)
        try:
            _require_request_exclusion_clear(draft_payload, paths)
            result = create_gmail_draft_from_payload(draft_payload, paths.gmail_config)
        except GmailAuthorizationRequired:
            update_attempt(attempt, state='not_created', error='Gmail authorization needs reconnecting.',
                           failure_stage='oauth_refresh', error_code='invalid_grant', gmail_draft_create_called=False)
            save_attempts(paths.draft_log, attempts)
            return gmail_authorization_not_created_response(paths, attempt_id=attempt['attempt_id'])
        except GmailDraftCreateError as exc:
            update_attempt(attempt, state="uncertain" if exc.may_have_created else "not_created", error=str(exc))
            save_attempts(paths.draft_log, attempts)
            if exc.may_have_created:
                return gmail_attempt_response(attempt)
            raise
        except IntakeError as exc:
            # MIME validation and OAuth fail before users.drafts.create is called.
            update_attempt(attempt, state="not_created", error=str(exc))
            save_attempts(paths.draft_log, attempts)
            raise
        except Exception as exc:
            update_attempt(attempt, state="uncertain", error="The creation outcome could not be confirmed.")
            save_attempts(paths.draft_log, attempts)
            return gmail_attempt_response(attempt)
        update_attempt(attempt, state="created_unrecorded", gmail_result=result)
        try:
            save_attempts(paths.draft_log, attempts)
        except OSError:
            # The earlier reservation still blocks another create. Return known
            # IDs even when the disk cannot persist this second checkpoint.
            return gmail_attempt_response(attempt, error="Gmail created the draft, but its returned IDs could not be saved. Copy these IDs and recover local recording after fixing local storage.")
        record_payload = {
            "payload": str(payload_path),
            "draft_id": result["draft_id"],
            "message_id": result["message_id"],
            "thread_id": result.get("thread_id", ""),
            "status": "active",
            "notes": str(payload.get("notes") or payload.get("correction_reason") or "Created through the local Gmail Draft API.").strip(),
            "supersedes": _coerce_supersedes(payload.get("supersedes")),
            "prepared_manifest": prepared_review["manifest"],
            "prepared_review_token": prepared_review["prepared_review_token"],
            "review_fingerprint": prepared_review["review_fingerprint"],
        }
        try:
            record_result = record_draft(record_payload, paths, _attempt_lock_held=True)
        except (IntakeError, OSError, ValueError) as exc:
            update_attempt(attempt, error=str(exc))
            with contextlib.suppress(OSError):
                save_attempts(paths.draft_log, attempts)
            return gmail_attempt_response(attempt)
        update_attempt(attempt, state="recorded")
        with contextlib.suppress(OSError):
            save_attempts(paths.draft_log, attempts)
        confirmation = _gmail_create_confirmation(
            gmail_result=result,
            record_result=record_result,
            payload_path=payload_path,
            duplicate_check=duplicate_check,
            paths=paths,
        )
        return {
            "status": "created",
            "message": "Gmail draft created and recorded locally. Review and send it manually in Gmail.",
            "gmail_api_action": result["gmail_api_action"],
            "draft_id": result["draft_id"],
            "message_id": result["message_id"],
            "thread_id": result.get("thread_id", ""),
            "to": result["to"],
            "subject": result["subject"],
            "attachment_basenames": result["attachment_basenames"],
            "attachment_files": result["attachment_files"],
            "attachment_sha256": result["attachment_sha256"],
            "draft_payload": str(payload_path),
            "record": record_result,
            "confirmation": confirmation,
            "duplicate_check": duplicate_check,
            "prepared_review": prepared_review,
            "duplicate_keys": record_result.get("duplicate_keys", []),
            "recorded_duplicate_count": record_result.get("recorded_duplicate_count", 0),
            "fake_mode": bool(result.get("fake_mode")),
            "draft_only": True,
            "send_allowed": False,
        }


def gmail_authorization_not_created_response(paths: AppPaths, *, attempt_id: str = '') -> dict[str, Any]:
    status = gmail_status_payload(paths.gmail_config)
    status.update(connected=False, draft_create_ready=False, reauthorization_required=True,
                  recommended_mode='manual_handoff', manual_handoff_ready=True,
                  message='Gmail authorization needs reconnecting. Manual Draft Handoff remains ready.')
    status['setup'] = {**(status.get('setup') or {}), 'status': 'reconnect_required',
                       'next_step': status['message'], 'recommended_mode': 'manual_handoff', 'manual_handoff_ready': True}
    return {'status': 'not_created', 'message': 'No Gmail draft was created by this attempt. Gmail authorization needs reconnecting. Your reviewed PDF is preserved; use Manual Draft Handoff or reconnect Gmail.',
            'attempt_id': attempt_id, 'failure_stage': 'oauth_refresh', 'gmail_draft_create_called': False,
            'reauthorization_required': True, 'create_retry_allowed': False,
            'manual_handoff_ready': True, 'gmail_status': status,
            'local_records_changed': False, 'draft_only': True, 'send_allowed': False}


def gmail_attempt_response(attempt: dict[str, Any], *, error: str = "") -> dict[str, Any]:
    result = attempt.get("gmail_result") or {}
    confirmed = bool(result.get("draft_id") and result.get("message_id"))
    status = "created_unrecorded" if confirmed else "creation_uncertain"
    message = ("Gmail created this draft, but local recording is incomplete. Finish local recording; do not create another draft."
               if confirmed else "Gmail may already have created this email. Check Gmail, then record the existing draft or explicitly confirm that no draft exists. Another create is blocked until then.")
    if attempt.get("backup_recovery_warning"):
        message += " " + attempt["backup_recovery_warning"]
    return {**result, "status": status, "message": error or message,
            "recording_error": str(attempt.get("error") or ""), "attempt_id": attempt["attempt_id"],
            "draft_payload": attempt["payload"], "create_retry_allowed": False,
            "local_recording_recovery_allowed": confirmed, "uncertain_resolution_required": not confirmed,
            "gmail_create_draft_args": dict(attempt.get("gmail_create_draft_args") or {}),
            "draft_only": True, "send_allowed": False}


def _validate_attempt_artifacts(attempt: dict[str, Any]) -> dict[str, Any]:
    target = attempt["target"]
    payload_path = Path(attempt["payload"])
    expected_paths = [payload_path, *(Path(raw) for raw in {**target.get("attachment_sha256", {}), **target.get("child_payload_sha256", {})})]
    if any(not path.is_file() for path in expected_paths):
        raise IntakeError("Original reviewed recovery files are missing. This attempt remains blocked to prevent a duplicate. Restore a complete backup made on the original computer, or restore the original reviewed files at their recorded paths, then finish local recording.")
    if file_sha256(payload_path) != target["draft_payload_sha256"]:
        raise IntakeError("The original attempted email payload changed. Recover its saved original files before recording this draft.")
    for raw_path, expected in {**target.get("attachment_sha256", {}), **target.get("child_payload_sha256", {})}.items():
        if file_sha256(Path(raw_path)) != expected:
            raise IntakeError("An original attempted attachment or child payload changed. Recover the reviewed original before recording.")
    loaded = load_json(payload_path)
    errors = validate_draft_payload(loaded)
    if errors:
        raise IntakeError("The original attempted email is invalid: " + "; ".join(errors))
    return loaded


def reconcile_gmail_create_attempt(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    attempt_id = str(payload.get("recover_attempt_id") or payload.get("resolve_attempt_id") or "")
    with attempt_lock(paths.draft_log):
        attempts = load_attempts(paths.draft_log)
        attempt = next((item for item in attempts if item["attempt_id"] == attempt_id), None)
        if not attempt or attempt.get("state") in {"not_created", "confirmed_not_created"}:
            raise IntakeError("This Gmail attempt is not pending recovery.")
        if payload.get("resolve_attempt_id"):
            if attempt.get("gmail_result") or attempt.get("state") == "recorded":
                raise IntakeError("This attempt has confirmed Gmail IDs. Finish local recording instead.")
            if payload.get("confirmation_phrase") != "I CHECKED GMAIL: NO DRAFT" or not str(payload.get("resolution_reason") or "").strip():
                raise IntakeError("Check Gmail first, then confirm I CHECKED GMAIL: NO DRAFT and give a short reason before retrying creation.")
            allowed_old_ids = set(_coerce_supersedes(attempt.get("request_payload", {}).get("supersedes")))
            for request in attempt["requests"]:
                lifecycle = draft_lifecycle_for_intake(request, paths)
                existing_ids = set(_lifecycle_blocking_draft_ids(lifecycle))
                if lifecycle["status"] != "clear" and (not existing_ids or not existing_ids.issubset(allowed_old_ids)):
                    raise IntakeError("Local history already records one of these requests. Reconcile that draft before confirming no draft exists.")
            update_attempt(attempt, state="confirmed_not_created", resolution_reason=str(payload["resolution_reason"]).strip())
            save_attempts(paths.draft_log, attempts)
            return {"status": "not_created", "message": "Your no-draft check was recorded. You can now create the reviewed email.",
                    "attempt_id": attempt_id, "create_retry_allowed": True,
                    "gmail_api_action": "local_attempt_resolution", "local_records_changed": True, "send_allowed": False}
        draft_payload = _validate_attempt_artifacts(attempt)
        result = attempt.get("gmail_result") or {}
        if not result:
            if payload.get("confirmation_phrase") != "I CHECKED THE EXISTING GMAIL DRAFT":
                raise IntakeError("Check the existing Gmail draft's recipient, text and every attachment against the original attempted email before recording its IDs.")
            draft_id = str(payload.get("draft_id") or "").strip()
            message_id = str(payload.get("message_id") or "").strip()
            if not draft_id or not message_id:
                raise IntakeError("Enter both returned Gmail draft and message IDs for the existing draft.")
            args = draft_payload["gmail_create_draft_args"]
            result = {"draft_id": draft_id, "message_id": message_id, "thread_id": str(payload.get("thread_id") or ""),
                      "gmail_api_action": "manual_existing_draft_record", "to": args["to"], "subject": args["subject"],
                      "attachment_files": draft_payload["attachment_files"], "attachment_sha256": draft_payload.get("attachment_sha256", {}),
                      "attachment_basenames": draft_payload.get("attachment_basenames", []), "draft_only": True, "send_allowed": False}
            update_attempt(attempt, state="created_unrecorded", gmail_result=result)
            save_attempts(paths.draft_log, attempts)
        record_payload = {**attempt.get("request_payload", {}), "payload": attempt["payload"], "status": "active",
                          "draft_id": result["draft_id"], "message_id": result["message_id"], "thread_id": result.get("thread_id", "")}
        previous = next((row for row in load_draft_log(paths.draft_log) if row.get("draft_id") == result["draft_id"]), None)
        if previous and previous.get("status") not in {"active", "drafted"}:
            raise IntakeError("This Gmail draft was already sent or retired locally. Recovery cannot restore it to active.")
        try:
            recorded = record_draft(record_payload, paths, _trusted_prepared_recovery=attempt["prepared_review"], _attempt_lock_held=True)
        except (IntakeError, OSError, ValueError) as exc:
            update_attempt(attempt, error=str(exc))
            with contextlib.suppress(OSError):
                save_attempts(paths.draft_log, attempts)
            return gmail_attempt_response(attempt)
        update_attempt(attempt, state="recorded")
        with contextlib.suppress(OSError):
            save_attempts(paths.draft_log, attempts)
        recovery_result = {**result, "gmail_api_action": "local_record_recovery"}
        confirmation = _gmail_create_confirmation(gmail_result=recovery_result, record_result=recorded, payload_path=Path(attempt["payload"]),
                                                  duplicate_check={"requests": attempt["requests"]}, paths=paths)
        return {**recovery_result, "status": "created", "message": "The existing Gmail draft is now recorded locally. No new Gmail draft was created.",
                "attempt_id": attempt_id, "recovered_existing_draft": True, "draft_payload": attempt["payload"],
                "record": recorded, "confirmation": confirmation, "duplicate_keys": recorded["duplicate_keys"],
                "recorded_duplicate_count": recorded["recorded_duplicate_count"], "local_records_changed": True, "send_allowed": False}


def manual_handoff_packet(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    raw_payload_path = payload.get("payload") or payload.get("draft_payload")
    prepared_review = require_current_prepared_review(payload, raw_payload_path, paths)
    payload_path, draft_payload = _load_prepared_draft_payload(raw_payload_path)
    with attempt_lock(paths.draft_log):
        if pending_attempt(load_attempts(paths.draft_log), _prepared_payload_request_identities(draft_payload)):
            raise IntakeError("Recover the pending Gmail attempt for these requests before building another manual handoff.")
        if _coerce_supersedes(payload.get('supersedes')) and not prepared_review.get('correction_mode'):
            raise IntakeError('Draft replacement requires a prepared review created in correction mode.')
        if prepared_review.get('correction_reason') and _gmail_correction_reason(payload) != prepared_review['correction_reason']:
            raise IntakeError('Correction reason does not match the prepared review.')
        _assert_gmail_create_duplicate_clear(request_payload=payload, draft_payload=draft_payload, paths=paths)
    args = draft_payload.get("gmail_create_draft_args")
    if not isinstance(args, dict):
        raise IntakeError("Prepared draft payload is missing gmail_create_draft_args.")

    attachment_files = [str(item) for item in args.get("attachment_files") or []]
    attachment_basenames = [Path(item).name for item in attachment_files]
    attachment_hashes: dict[str, str] = {}
    for item in attachment_files:
        path = Path(item)
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        attachment_hashes[str(path)] = digest.hexdigest()

    args_json = json.dumps(args, ensure_ascii=False, indent=2)
    prompt = "\n".join([
        "Create a Gmail draft only using `_create_draft` with these exact arguments.",
        "Leave it as a draft for manual review.",
        "Return draft_id, message_id, and thread_id so I can record the draft locally.",
        "",
        args_json,
    ])
    return {
        "status": "ready",
        "mode": "manual_handoff",
        "message": "Manual handoff packet ready. Copy the prompt into the draft-only Gmail connector, then paste the returned IDs back here.",
        "gmail_tool": "_create_draft",
        "payload_path": str(payload_path),
        "to": str(args.get("to") or ""),
        "subject": str(args.get("subject") or ""),
        "body": str(args.get("body") or ""),
        "attachment_files": attachment_files,
        "attachment_basenames": attachment_basenames,
        "attachment_sha256": attachment_hashes,
        "attachment_count": len(attachment_files),
        "gmail_create_draft_args": args,
        "copyable_args_json": args_json,
        "copyable_prompt": prompt,
        "prepared_review": prepared_review,
        "record_next_step": "After `_create_draft` returns IDs, paste the response into Manual Draft Handoff and record locally.",
        "draft_only": True,
        "send_allowed": False,
        "write_allowed": False,
        "managed_data_changed": False,
    }


def load_app_reference(paths: AppPaths) -> dict[str, Any]:
    duplicate_records = read_json_list(paths.duplicate_index)
    draft_records = read_json_list(paths.draft_log)
    return {
        "workspace_id": workspace_runtime_id(paths),
        "personal_profiles": personal_profiles_summary(paths),
        "service_profiles": load_profiles(paths.service_profiles),
        "court_emails": read_json_list(paths.court_emails),
        "known_destinations": load_known_destinations(paths),
        "duplicates": duplicate_records,
        "draft_log": draft_records,
        "pending_gmail_attempts": [gmail_attempt_response(attempt) for attempt in load_attempts(paths.draft_log)
                                   if attempt.get("state") not in {"recorded", "not_created", "confirmed_not_created"}],
        "profile_change_log": read_json_list(paths.profile_change_log),
        "gmail": {
            "tool": "_create_draft",
            "send_allowed": False,
            "draft_only": True,
            "api": gmail_status_payload(paths.gmail_config),
        },
        "ai": ai_status_payload(paths.ai_config),
        "backup": backup_status_payload(paths),
    }


def build_profile_intake(payload: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    profiles = load_profiles(paths.service_profiles)
    intake = build_intake(
        profile_name=str(payload.get("profile") or payload.get("profile_name") or ""),
        case_number=str(payload.get("case_number") or ""),
        service_date=str(payload.get("service_date") or ""),
        profiles=profiles,
        closing_date=payload.get("closing_date"),
        service_date_source=payload.get("service_date_source"),
        service_period_label=payload.get("service_period_label"),
        service_start_time=payload.get("service_start_time"),
        service_end_time=payload.get("service_end_time"),
        raw_case_number=payload.get("raw_case_number"),
        source_case_number=payload.get("source_case_number"),
        photo_metadata_date=payload.get("photo_metadata_date"),
        source_document_timestamp=payload.get("source_document_timestamp"),
        addressee=payload.get("addressee"),
        payment_entity=payload.get("payment_entity"),
        service_entity=payload.get("service_entity"),
        service_entity_type=payload.get("service_entity_type"),
        service_place=payload.get("service_place"),
        service_place_phrase=payload.get("service_place_phrase"),
        recipient_email=payload.get("recipient_email"),
        court_email_key=payload.get("court_email_key"),
        transport_destination=payload.get("transport_destination"),
        km_one_way=payload.get("km_one_way"),
        additional_attachment_files=payload.get("additional_attachment_files"),
        email_body=payload.get("email_body"),
        email_subject=payload.get("email_subject"),
        source_filename=payload.get("source_filename"),
        source_text=payload.get("source_text"),
        notes=payload.get("notes"),
    )
    if not str(payload.get("source_filename") or "").strip():
        # Manual entry inherits service details, not the profile's source label.
        intake.pop("source_filename", None)
    personal_profile_id = str(payload.get("personal_profile_id") or "").strip()
    if personal_profile_id:
        intake["personal_profile_id"] = personal_profile_id
    profile_name = str(payload.get("profile") or payload.get("profile_name") or "").strip()
    if profile_name:
        intake["service_profile_key"] = profile_name
    effective, _profile, _provenance = effective_intake_for_profile(intake, paths)
    return effective


def related_case_records_for_intake(intake: dict[str, Any], paths: AppPaths, *, limit: int = 10) -> list[dict[str, Any]]:
    """Return read-only, non-blocking related Honorários records matching normalized case_number."""
    raw_case = str(intake.get("case_number") or "").strip()
    target_norm = normalize_case_number(raw_case) if raw_case else ""
    if not target_norm:
        return []
    related: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str, str]] = set()

    def _collect(records: Any, ledger_name: str) -> None:
        if not isinstance(records, list):
            return
        for rec in records:
            if not isinstance(rec, dict):
                continue
            rec_case = str(rec.get("case_number") or "").strip()
            rec_norm = normalize_case_number(rec_case) if rec_case else ""
            if rec_norm != target_norm:
                continue
            svc_date = str(rec.get("service_date") or "").strip()
            status = str(rec.get("status") or rec.get("draft_lifecycle_status") or ledger_name).strip()
            has_draft_id = bool(str(rec.get("draft_id") or "").strip())
            key = (rec_norm, svc_date, status, ledger_name)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            related.append({
                "case_number": rec_case or target_norm,
                "service_date": svc_date,
                "status": status,
                "ledger": ledger_name,
                "has_draft_id": has_draft_id,
                "payment_entity": str(rec.get("payment_entity") or "").strip(),
            })
            if len(related) >= limit:
                return

    try:
        if resolve_json_path(paths.duplicate_index).exists():
            _collect(read_json_list(paths.duplicate_index), "duplicate_index")
    except (IntakeError, OSError, ValueError):
        pass
    if len(related) < limit:
        try:
            if paths.draft_log.exists():
                _collect(load_draft_log(paths.draft_log), "gmail_draft_log")
        except (IntakeError, OSError, ValueError):
            pass
    return related


_HISTORY_RESOLVED_STATUSES = {"ready", "duplicate", "active_draft", "excluded", "confirmed_separate_service"}


def review_intake(intake: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    role_error = documentary_case_role_error(intake)
    if role_error:
        questions = question_payload([question for question in missing_questions({**intake, 'case_number': ''})
                                      if question['field'] == 'case_number'])
        return {'status': 'needs_info', 'message': role_error, 'questions': questions,
                'question_text': format_numbered_questions(questions),
                'related_case_records': [],
                'next_safe_action': review_next_safe_action('needs_info', questions=questions), 'send_allowed': False}
    if not detect_translation_source(intake):
        try:
            source_check = source_history_blocker(intake, paths)
        except (RequestExclusionError, IntakeError, OSError, json.JSONDecodeError) as exc:
            return {'status': 'error', 'message': str(exc), 'questions': [],
                    'related_case_records': [],
                    'next_safe_action': review_next_safe_action('error'), 'send_allowed': False}
        if source_check and source_check['status'] != 'confirmed_separate_service':
            source_check.setdefault(
                'related_case_records',
                related_case_records_for_intake(intake, paths) if source_check.get('status') in _HISTORY_RESOLVED_STATUSES else [],
            )
            return source_check
        result = _review_intake_standard(intake, paths)
        if source_check:
            result.update(source_history_identity=source_check['source_history_identity'],
                          source_history_match=source_check.get('source_history_match', {}),
                          source_history_separate_service_confirmed=True)
        result.setdefault(
            'related_case_records',
            related_case_records_for_intake(intake, paths) if result.get('status') in _HISTORY_RESOLVED_STATUSES else [],
        )
        return result
    result = _review_intake_standard(intake, paths)
    result.setdefault(
        'related_case_records',
        related_case_records_for_intake(intake, paths) if result.get('status') in _HISTORY_RESOLVED_STATUSES else [],
    )
    return result


def _review_intake_standard(intake: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    translation_matches = detect_translation_source(intake)
    if translation_matches:
        return {
            "status": "set_aside",
            "message": format_translation_rejection(translation_matches),
            "questions": [],
            "next_safe_action": review_next_safe_action("set_aside"),
            "send_allowed": False,
        }

    try:
        effective_intake, profile, profile_provenance = effective_intake_for_profile(intake, paths)
    except (IntakeError, OSError, json.JSONDecodeError) as exc:
        return {
            "status": "error",
            "message": str(exc),
            "questions": [],
            "next_safe_action": review_next_safe_action("error"),
            "send_allowed": False,
        }

    result = _review_effective_intake_standard(effective_intake, profile, profile_provenance, paths)
    # Duplicate/history outcomes still need the correctly bound location facts
    # for review evidence. Zero questions alone is not a complete source review.
    result.setdefault('effective_intake', effective_intake)
    return result


def _review_effective_intake_standard(effective_intake: dict[str, Any], profile: dict[str, Any],
                                    profile_provenance: dict[str, Any], paths: AppPaths) -> dict[str, Any]:
    intake = effective_intake
    questions = missing_questions(effective_intake)
    source_case_valid = bool(valid_source_case(effective_intake.get("case_number")))
    # Verified older history can contain a reference without the digit after
    # the year. A single such reference may warn on an exact history match,
    # but its missing-case question still prevents creating a new request.
    history_only_case = bool(re.fullmatch(
        r'\s*\d+\s*/\s*\d{2}\s*\.\s*[A-Z][A-Z0-9]*(?:\.[A-Z0-9]+)*\s*',
        str(effective_intake.get("case_number") or ""), re.IGNORECASE,
    )) and not bool(intake.get("case_number_requires_confirmation"))
    if effective_intake.get("case_number") and not source_case_valid:
        # A manually pasted alternative is still unresolved, even without an upload flag.
        questions = missing_questions({**effective_intake, "case_number": ""})
    missing_response = None
    if questions:
        missing_response = {
            "status": "needs_info",
            "message": "Missing information before PDF generation.",
            "questions": question_payload(questions),
            "question_text": format_numbered_questions(questions),
            "next_safe_action": review_next_safe_action("needs_info", questions=question_payload(questions)),
            "send_allowed": False,
        }
        # Establish the request identity and scope before consulting its history.
        # Payer, venue and travel details cannot change an already-recorded case/day.
        identity_fields = {"case_number", "service_date", "service_date_source", "mixed_notice_scope"}
        if history_only_case:
            identity_fields.remove("case_number")
        if (any(question["field"] in identity_fields for question in questions)
                or not (source_case_valid or history_only_case)):
            return missing_response

    try:
        # Match the shared generator's calendar validation before either history read.
        resolved_service_date = datetime.strptime(get_service_date_value(effective_intake), "%Y-%m-%d").date().isoformat()
    except (IntakeError, ValueError) as exc:
        return {
            "status": "error",
            "message": f"A valid service date in YYYY-MM-DD is required before checking duplicates: {exc}",
            "questions": [],
            "next_safe_action": review_next_safe_action("error"),
            "send_allowed": False,
        }
    today_iso = app_current_date()
    if resolved_service_date > today_iso:
        future_questions = question_payload([q for q in missing_questions(effective_intake) if q.get("field") == "service_date"])
        if not future_questions:
            future_questions = question_payload([q for q in missing_questions({**effective_intake, "service_date": ""}) if q.get("field") == "service_date"])
        return {
            "status": "needs_info",
            "message": (
                f"Service date {resolved_service_date} is in the future (after {today_iso}). "
                "Do not prepare a fee request before the interpreting service takes place."
            ),
            "questions": future_questions,
            "question_text": format_numbered_questions(future_questions),
            "next_safe_action": review_next_safe_action("needs_info", questions=future_questions),
            "send_allowed": False,
        }

    try:
        exclusion = find_request_exclusion(
            {**effective_intake, "service_date": get_service_date_value(effective_intake)}, paths.duplicate_index)
    except RequestExclusionError as exc:
        return {
            "status": "error", "message": str(exc), "questions": [],
            "next_safe_action": review_next_safe_action("error"), "send_allowed": False,
        }
    if exclusion:
        return {
            "status": "excluded", "message": format_request_exclusion(exclusion),
            "exclusion": exclusion, "questions": [],
            "next_safe_action": review_next_safe_action("excluded", exclusion=exclusion), "send_allowed": False,
        }

    duplicate = find_duplicate_record(effective_intake, paths.duplicate_index)
    if duplicate:
        return {
            "status": "duplicate",
            "message": format_duplicate_message(duplicate),
            "duplicate": duplicate_payload(duplicate),
            "questions": [],
            "next_safe_action": review_next_safe_action("duplicate", duplicate=duplicate),
            "send_allowed": False,
        }

    draft_log = load_draft_log(paths.draft_log)
    active_drafts = active_drafts_for(effective_intake, draft_log)
    if active_drafts:
        draft_ids = ", ".join(str(record.get("draft_id") or "") for record in active_drafts)
        return {
            "status": "active_draft",
            "message": f"Active Gmail draft already recorded for this case/date. Draft ID(s): {draft_ids}.",
            "active_gmail_drafts": active_drafts,
            "questions": [],
            "next_safe_action": review_next_safe_action("active_draft"),
            "send_allowed": False,
        }

    if missing_response:
        return missing_response

    try:
        email_config = load_json(paths.email_config)
        court_directory = read_json_list(paths.court_emails)
        rendered = build_rendered_request(effective_intake, profile)
        resolve_email_body(effective_intake, email_config, signature_name=rendered.signature_name)
        resolve_email_subject(effective_intake, email_config)
        validate_shared_travel_groups([effective_intake], prior_requests=recorded_claims(paths))
        recipient, recipient_source = resolve_recipient(effective_intake, email_config, court_directory)
    except (IntakeError, ClaimError, OSError, json.JSONDecodeError) as exc:
        return {
            "status": "error",
            "message": str(exc),
            "questions": [],
            "next_safe_action": review_next_safe_action("error"),
            "send_allowed": False,
        }

    return {
        "status": "ready",
        "message": ("Ready for the in-person interpreting request only. Written translation in this notice is excluded."
                    if classify_source_work(effective_intake) == 'mixed_interpreting'
                    else "Ready for PDF generation and Gmail draft payload preparation."),
        "case_number": rendered.case_number,
        "service_date": str(effective_intake.get("service_date") or effective_intake.get("photo_metadata_date") or ""),
        "payment_entity": str(effective_intake.get("payment_entity") or ""),
        "service_entity": str(effective_intake.get("service_entity") or effective_intake.get("service_place") or ""),
        "recipient": recipient,
        "recipient_source": recipient_source,
        "effective_intake": effective_intake,
        "personal_profile": profile_provenance,
        "draft_text": rendered_request_text(rendered),
        "questions": [],
        "next_safe_action": review_next_safe_action("ready"),
        "send_allowed": False,
    }


def planned_intake_paths(intakes: list[dict[str, Any]], paths: AppPaths) -> list[Path]:
    stamp = f'{timestamp_slug()}-{secrets.token_hex(8)}'
    planned: list[Path] = []
    for index, intake in enumerate(intakes, start=1):
        stem = default_output_path(intake).stem
        path = paths.intake_output_dir / f"{stem}_{stamp}_{index}.json"
        planned.append(path)
    return planned


def write_intake_files(intakes: list[dict[str, Any]], intake_paths: list[Path]) -> None:
    for intake, path in zip(intakes, intake_paths):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(intake, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def underlying_requests_for_packet(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    requests: list[dict[str, Any]] = []
    for item in items:
        request = {
            "case_number": item.get("case_number", ""),
            "service_date": item.get("service_date", ""),
        }
        for key in ("service_period_label", "service_start_time", "service_end_time", 'claim_interpreting', 'claim_transport', 'travel_group_id', 'travel_group_binding'):
            if key in item:
                request[key] = item[key]
        requests.append(request)
    return requests


def normalize_email_grouping(value: Any = "individual") -> str:
    if value not in ("individual", "source", "manual_visit"):
        raise IntakeError("email_grouping must be individual, source, or manual_visit.")
    return value


def bind_manual_visit(intakes: list[dict[str, Any]], recipients: list[dict[str, str]]) -> list[dict[str, Any]]:
    """Bind an explicitly selected manual visit without inventing a source file."""
    if len(intakes) < 2 or len(intakes) != len(recipients):
        raise IntakeError('One manual visit email needs at least two reviewed manual requests.')
    bindings = []
    owners = 0
    for intake, contact in zip(intakes, recipients):
        if (str(intake.get('source_kind') or '') not in {'', 'manual', 'manual_review'}
                or any(intake.get(key) for key in ('source_sha256', 'source_file', 'source_filename', 'photo_metadata_date'))
                or (intake.get('ai_recovery') or {}).get('attempted')):
            raise IntakeError('Manual visit grouping accepts manually entered requests only. Keep uploaded sources in their source email groups.')
        try:
            claims = claim_metadata(intake)
            visit = travel_binding(intake)
        except ClaimError as exc:
            raise IntakeError(str(exc)) from exc
        payer = fold_match_text(str(intake.get('payment_entity') or ''))
        recipient = str(contact.get('recipient') or '').strip().lower()
        if not payer or not recipient:
            raise IntakeError('A manual visit needs a clear paying authority and validated recipient for every request.')
        bindings.append((*visit, payer, recipient))
        owners += int(claims['claim_transport'])
    if len(set(bindings)) != 1:
        raise IntakeError('One manual visit requires the same date, physical venue, destination, origin, payer, recipient and personal profile. Review each request or choose separate emails.')
    if owners != 1:
        raise IntakeError('Choose exactly one request to claim travel for this manual visit; set the others to interpreting only.')
    identities = sorted(request_identity_key(row) for row in intakes)
    visit_id = 'manual-visit-' + stable_json_hash({'binding': bindings[0], 'requests': identities})
    result = copy.deepcopy(intakes)
    for intake in result:
        intake.update(source_kind='manual_review', manual_visit_id=visit_id,
                      manual_visit_provenance='user_declared_manual_visit', travel_group_id=visit_id)
    return result


def source_email_group_plan(intakes: list[dict[str, Any]], recipients: list[dict[str, str]], *, email_grouping: str = 'source') -> list[dict[str, Any]]:
    """Group by source hash, or by an explicitly selected, validated manual visit."""
    if len(intakes) != len(recipients):
        raise IntakeError("Source email group recipient count does not match the requests.")
    if email_grouping == 'manual_visit':
        members = bind_manual_visit(intakes, recipients)
        source_email_body(members, signature_name='')
        visit_id = members[0]['manual_visit_id']
        return [{'source_sha256': '', 'recipient': str(recipients[0]['recipient']).strip().lower(),
                 'personal_profile_id': members[0]['personal_profile_id'], 'member_indices': list(range(len(members))),
                 'email_grouping': 'manual_visit', 'group_id': 'manual-email-' + visit_id.removeprefix('manual-visit-'),
                 'manual_visit_id': visit_id, 'manual_visit_provenance': 'user_declared_manual_visit'}]
    if email_grouping != 'source':
        raise IntakeError('This email grouping does not create grouped child PDFs.')
    groups: list[dict[str, Any]] = []
    by_source: dict[str, dict[str, Any]] = {}
    for index, (intake, contact) in enumerate(zip(intakes, recipients)):
        source = str(intake.get("source_sha256") or "").strip()
        recipient = str(contact.get("recipient") or "").strip().lower()
        profile = str(intake.get("personal_profile_id") or "").strip()
        if not recipient:
            raise IntakeError("Every source email group member needs a validated recipient.")
        group = by_source.get(source) if source else None
        if group and (group["recipient"] != recipient or group["personal_profile_id"] != profile):
            raise IntakeError("Requests from the same source have different recipients or personal profiles. Align the selections or choose individual emails.")
        if group is None:
            group = {"source_sha256": source, "recipient": recipient, "personal_profile_id": profile,
                     "member_indices": []}
            groups.append(group)
            if source:
                by_source[source] = group
        group["member_indices"].append(index)
    for group in groups:
        members = [intakes[index] for index in group["member_indices"]]
        if len(members) > 1:
            source_email_body(members, signature_name="")  # Validate custom-body handling before any writes.
        group["group_id"] = "source-email-" + stable_json_hash({**group, "requests": [_intake_identity_payload(row) for row in members]})[:24]
    return groups


def build_source_email_groups(*, plans: list[dict[str, Any]], intakes: list[dict[str, Any]],
                             items: list[dict[str, Any]], profiles: list[dict[str, Any]], paths: AppPaths) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for plan in plans:
        indices = plan["member_indices"]
        selected_items = [items[index] for index in indices]
        child_payloads = [load_json(Path(item["draft_payload"])) for item in selected_items]
        children: list[dict[str, Any]] = []
        attachments: list[str] = []
        for index, item, child_payload in zip(indices, selected_items, child_payloads):
            errors = validate_draft_payload(child_payload)
            if errors:
                raise IntakeError("A source email group child is blocked: " + "; ".join(errors))
            child = {key: child_payload.get(key, '') for key in ('case_number', 'service_date', 'service_period_label', 'service_start_time', 'service_end_time')}
            child.update({key: child_payload[key] for key in ('claim_interpreting', 'claim_transport', 'travel_group_id', 'travel_group_binding') if key in child_payload})
            if child_payload.get('source_history_evidence'):
                child['source_history_evidence'] = copy.deepcopy(child_payload['source_history_evidence'])
            child.update(source_sha256=plan["source_sha256"], personal_profile_id=plan["personal_profile_id"],
                         recipient=plan["recipient"], pdf=str(Path(item["pdf"]).resolve()),
                         pdf_sha256=file_sha256(Path(item["pdf"])), draft_payload=str(Path(item["draft_payload"]).resolve()),
                         draft_payload_sha256=file_sha256(Path(item["draft_payload"])))
            if plan.get('email_grouping') == 'manual_visit':
                child.update({key: child_payload[key] for key in
                    ('manual_visit_id', 'manual_visit_provenance', 'source_kind', 'service_place', 'payment_entity')})
            children.append(child)
            for attachment in child_payload["attachment_files"]:
                if attachment not in attachments:
                    attachments.append(attachment)
        payload = copy.deepcopy(child_payloads[0])
        # Claims live on each request; a group must never masquerade as one shared-trip owner.
        for key in ('claim_interpreting', 'claim_transport', 'travel_group_id', 'travel_group_binding'):
            payload.pop(key, None)
        if len(indices) > 1:
            signature = build_rendered_request(intakes[indices[0]], profiles[indices[0]]).signature_name
            payload['body'] = source_email_body([intakes[index] for index in indices], signature_name=signature)
            payload['subject'] = ('Requerimentos de honorários' if any(intakes[index].get('claim_interpreting', True) for index in indices)
                                  else 'Requerimentos de despesas de transporte')
        group_kind = str(plan.get('email_grouping') or 'source')
        payload.update(email_grouping=group_kind, email_group_id=plan['group_id'], source_sha256=plan['source_sha256'],
                       personal_profile_id=plan['personal_profile_id'], member_indices=indices,
                       underlying_requests=children, child_payload_paths=[child['draft_payload'] for child in children],
                       attachment_files=attachments, attachment_file_list=attachments,
                       attachment_basenames=[Path(path).name for path in attachments],
                       attachment_sha256={path: file_sha256(Path(path)) for path in attachments},
                       additional_attachment_files=[path for path in attachments if path not in {child['pdf'] for child in children}])
        payload['gmail_create_draft_args'] = {"to": payload['to'], "subject": payload['subject'], "body": payload['body'], "attachment_files": attachments}
        errors = validate_draft_payload(payload)
        if errors:
            raise IntakeError("Source email group is blocked: " + "; ".join(errors))
        payload_path = paths.draft_output_dir / f"{plan['group_id']}-{secrets.token_hex(4)}.draft.json"
        payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        groups.append({**copy.deepcopy(plan), 'email_grouping': group_kind, 'case_number': payload['case_number'],
                       'service_date': payload['service_date'], 'service_period_label': payload['service_period_label'],
                       'underlying_requests': children, 'child_payload_paths': payload['child_payload_paths'],
                       'attachment_files': attachments, 'attachment_count': len(attachments),
                       'attachment_sha256': payload['attachment_sha256'], 'pdf': children[0]['pdf'],
                       'draft_payload': str(payload_path.resolve()), 'payload_path': str(payload_path.resolve()),
                       'gmail_tool': '_create_draft', 'gmail_create_draft_args': payload['gmail_create_draft_args'],
                       'subject': payload['subject'], 'body': payload['body'], 'draft_only': True, 'send_allowed': False,
                       'gmail_create_draft_ready': True, 'gmail_create_draft_blocker': ''})
    return groups


def default_packet_email_body(items: list[dict[str, Any]], email_config: dict[str, Any], *, signature_name: str = "") -> str:
    default_body = resolve_email_body({}, email_config, signature_name=signature_name)
    signature = "Example Interpreter"
    if "Melhores cumprimentos," in default_body:
        signature = default_body.split("Melhores cumprimentos,", 1)[1].strip() or signature
    count = len(items)
    request_word = "requerimento" if count == 1 else "requerimentos"
    fee_claim = any(item.get('claim_interpreting', True) for item in items)
    travel_claim = any(item.get('claim_transport', False) for item in items)
    scope = ('honorários e despesas de transporte' if travel_claim else 'honorários') if fee_claim else 'despesas de transporte'
    return (
        "Bom dia,\n\n"
        f"Venho por este meio requerer o pagamento de {scope}, conforme os pedidos individuais anexos.\n\n"
        f"Poderão encontrar em anexo um pacote PDF com {count} {request_word}.\n\n"
        "Melhores cumprimentos,\n\n"
        f"{signature}"
    )


def validate_packet_recipients(intakes: list[dict[str, Any]], email_config: dict[str, Any], court_directory: list[dict[str, Any]]) -> str:
    require_individual_email_text(intakes, mode='Packet mode')
    custom_body = str(intakes[0].get('packet_email_body') or '')
    if custom_body.strip():
        resolve_email_body({'claim_interpreting': any(intake.get('claim_interpreting', True) for intake in intakes),
                            'claim_transport': any(intake.get('claim_transport', False) for intake in intakes),
                            'email_body': custom_body}, email_config)
    recipients: list[str] = []
    for intake in intakes:
        recipient, _source = resolve_recipient(intake, email_config, court_directory)
        recipients.append(recipient)
    unique = sorted(set(recipients))
    if len(unique) != 1:
        raise IntakeError(
            "Packet mode requires all queued requests to use the same recipient. "
            f"Found: {', '.join(unique)}"
        )
    return unique[0]


def build_packet_result(
    *,
    intakes: list[dict[str, Any]],
    items: list[dict[str, Any]],
    paths: AppPaths,
    email_config: dict[str, Any],
    court_directory: list[dict[str, Any]],
    render_previews: bool,
    preview_warning: str,
    signature_name: str = "",
) -> dict[str, Any]:
    packet_sources: list[Path] = []
    for item in items:
        for attachment in item.get("attachment_files") or []:
            path = Path(attachment).resolve()
            if path not in packet_sources:
                packet_sources.append(path)

    packet_pdf = paths.packet_output_dir / f"honorarios_packet_{timestamp_slug()}_{secrets.token_hex(4)}.pdf"
    try:
        page_count = build_packet_pdf(packet_sources, packet_pdf)
    except PacketError as exc:
        raise IntakeError(str(exc)) from exc

    packet_intake = copy.deepcopy(intakes[0])
    packet_intake['claim_interpreting'] = any(item.get('claim_interpreting', True) for item in items)
    packet_intake['claim_transport'] = any(item.get('claim_transport', False) for item in items)
    packet_intake.pop('travel_group_id', None)
    packet_intake.pop('travel_group_binding', None)
    packet_intake["service_period_label"] = "packet"
    packet_intake.pop("additional_attachment_files", None)
    packet_intake["underlying_requests"] = underlying_requests_for_packet(items)
    for child, intake in zip(packet_intake['underlying_requests'], intakes):
        evidence = source_history_evidence(intake)
        if evidence is not None:
            child['source_history_evidence'] = evidence
    custom_packet_body = str(packet_intake.get("packet_email_body") or "")
    packet_intake["email_body"] = custom_packet_body if custom_packet_body.strip() else default_packet_email_body(items, email_config, signature_name=signature_name)

    payload = build_email_payload(packet_intake, packet_pdf, email_config, court_directory, signature_name=signature_name)
    payload_errors = validate_draft_payload(payload)
    if payload_errors:
        raise IntakeError(f"Packet draft payload is not Gmail-ready: {'; '.join(payload_errors)}")

    payload_path = paths.draft_output_dir / f"{packet_pdf.stem}.draft.json"
    payload_path.parent.mkdir(parents=True, exist_ok=True)
    payload_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    png_previews = render_png(packet_pdf, paths.render_dir) if render_previews else []
    return {
        "packet_mode": True,
        "case_number": payload["case_number"],
        "service_date": payload["service_date"],
        "service_period_label": payload["service_period_label"],
        "recipient": payload["to"],
        "subject": payload["subject"],
        "pdf": str(packet_pdf.resolve()),
        "page_count": page_count,
        "attachment_files": payload["attachment_files"],
        "attachment_count": len(payload["attachment_files"]),
        "attachment_sha256": payload.get("attachment_sha256", {}),
        "draft_payload": str(payload_path.resolve()),
        "gmail_tool": "_create_draft",
        "gmail_create_draft_args": payload["gmail_create_draft_args"],
        "underlying_requests": payload.get("underlying_requests", []),
        "png_previews": png_previews,
        "png_preview_path": png_previews[0] if png_previews else "",
        "png_preview_urls": [
            artifact_url_for_path(preview, paths)
            for preview in png_previews
            if artifact_url_for_path(preview, paths)
        ],
        "preview_warning": preview_warning,
        "draft_only": True,
        "send_allowed": False,
        "gmail_create_draft_ready": bool(payload.get("gmail_create_draft_ready", True)),
        "gmail_create_draft_blocker": str(payload.get("gmail_create_draft_blocker") or ""),
    }


def preflight_next_safe_action(status: str, *, packet_mode: bool = False) -> dict[str, Any]:
    if status == "ready":
        mode = "packet PDF" if packet_mode else "batch package"
        return next_safe_action(
            state="prepare_batch",
            title="Batch preflight clear",
            detail=f"No files were created. Review the queued requests, then prepare the {mode} when ready.",
            button_id="prepare-batch-intakes",
            blocked=False,
        )
    return next_safe_action(
        state="fix_batch_blockers",
        title="Fix batch blockers before preparing",
        detail="The batch has duplicate, recipient, active-draft, or intake blockers. No PDF or draft payload was created.",
        button_id="",
        blocked=True,
    )


def preflight_item_summary(
    *,
    index: int,
    intake: dict[str, Any],
    status: str,
    message: str,
    key: tuple[str, str, str] | None = None,
    recipient: str = "",
    recipient_source: str = "",
    lifecycle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    case_number = key[0] if key else normalize_case_number(str(intake.get("case_number") or ""))
    service_date = key[1] if key else str(intake.get("service_date") or intake.get("photo_metadata_date") or "")
    period = key[2] if key else str(intake.get("service_period_label") or "").strip()
    transport = intake.get("transport") if isinstance(intake.get("transport"), dict) else {}
    attachments = intake.get("additional_attachment_files") if isinstance(intake.get("additional_attachment_files"), list) else []
    summary = {
        "index": index,
        "status": status,
        "message": message,
        "case_number": case_number,
        "raw_case_number": str(intake.get("raw_case_number") or intake.get("source_case_number") or ""),
        "service_date": service_date,
        "service_date_source": str(intake.get("service_date_source") or ""),
        "photo_metadata_date": str(intake.get("photo_metadata_date") or ""),
        "source_document_timestamp": str(intake.get("source_document_timestamp") or ""),
        "service_period_label": period,
        "service_start_time": str(intake.get("service_start_time") or ""),
        "service_end_time": str(intake.get("service_end_time") or ""),
        "payment_entity": str(intake.get("payment_entity") or ""),
        "service_entity": str(intake.get("service_entity") or ""),
        "service_place": str(intake.get("service_place") or ""),
        "recipient": recipient,
        "recipient_source": recipient_source,
        "transport_destination": str(transport.get("destination") or intake.get("transport_destination") or ""),
        "km_one_way": str(transport.get("km_one_way") or intake.get("km_one_way") or ""),
        "source_filename": str(intake.get("source_filename") or ""),
        "additional_attachment_count": len(attachments),
        "draft_lifecycle": lifecycle or {},
        "send_allowed": False,
        "write_allowed": False,
    }
    summary.update({key: intake.get(key, default) for key, default in (('claim_interpreting', True), ('claim_transport', False))})
    if 'travel_group_id' in intake:
        summary['travel_group_id'] = intake['travel_group_id']
    if key:
        summary.update(claim_metadata(intake))
        summary["duplicate_key"] = {
            "case_number": key[0],
            "service_date": key[1],
            "service_period_label": key[2],
        }
    return summary


def recorded_claims(paths: AppPaths) -> list[dict[str, Any]]:
    return recorded_travel_requests(load_draft_log(paths.draft_log), read_json_list(paths.duplicate_index))


def preflight_intakes(
    intakes: list[dict[str, Any]],
    paths: AppPaths,
    *,
    allow_duplicate: bool = False,
    allow_existing_draft: bool = False,
    correction_reason: str = "",
    packet_mode: bool = False,
    email_grouping: str = "individual",
) -> dict[str, Any]:
    if not intakes:
        raise IntakeError("At least one intake is required.")
    email_grouping = normalize_email_grouping(email_grouping)

    normalized_correction_reason = str(correction_reason or "").strip()
    correction_mode = bool(normalized_correction_reason)
    effective_records = [effective_intake_for_profile(intake, paths) for intake in intakes]
    effective_intakes = [record[0] for record in effective_records]
    generator_profiles = [record[1] for record in effective_records]
    email_config = load_json(paths.email_config)
    court_directory = read_json_list(paths.court_emails)
    draft_log = load_draft_log(paths.draft_log)
    intake_paths = planned_intake_paths(effective_intakes, paths)
    effective_allow_duplicate = bool(allow_duplicate or correction_mode)
    effective_allow_existing_draft = bool(allow_existing_draft or correction_mode)

    items: list[dict[str, Any]] = []
    blockers: list[dict[str, Any]] = []
    seen_keys: dict[tuple[str, str, str], str] = {}
    group_error = ''
    try:
        for intake in effective_intakes:
            _require_request_exclusion_clear(intake, paths)
        if email_grouping == 'manual_visit':
            if packet_mode:
                raise IntakeError('A manual visit email keeps separate PDFs. Turn off packet mode.')
            contacts = [{'recipient': resolve_recipient(intake, email_config, court_directory)[0]} for intake in effective_intakes]
            effective_intakes = bind_manual_visit(effective_intakes, contacts)
        validate_shared_travel_groups(effective_intakes, prior_requests=recorded_claims(paths))
        if correction_mode:
            lifecycles = [draft_lifecycle_for_intake(intake, paths) for intake in effective_intakes]
            if any(check['status'] != 'clear' and not check['replacement_allowed'] for check in lifecycles):
                raise IntakeError('Correction mode cannot replace sent or non-replaceable requests.')
            if not any(check['replacement_allowed'] for check in lifecycles):
                raise IntakeError('Correction mode requires an existing active/drafted request in the reviewed batch.')
            ids = sorted({draft_id for check in lifecycles for draft_id in _lifecycle_blocking_draft_ids(check)})
            validate_superseded_request_coverage(effective_intakes, draft_log, ids)
    except (ClaimError, IntakeError, ValueError) as exc:
        group_error = str(exc)

    for index, (intake_path, intake, generator_profile) in enumerate(zip(intake_paths, effective_intakes, generator_profiles), start=1):
        lifecycle = draft_lifecycle_for_intake(intake, paths)
        try:
            if group_error:
                raise IntakeError(group_error)
            key = validate_intake_before_generation(
                intake_path,
                intake,
                profile=generator_profile,
                email_config=email_config,
                court_directory=court_directory,
                duplicate_index=paths.duplicate_index,
                draft_log=draft_log,
                allow_duplicate=effective_allow_duplicate,
                allow_existing_draft=effective_allow_existing_draft,
                correction_reason=normalized_correction_reason,
            )
            overlapping_key = next((previous for previous in seen_keys if request_identity_keys_overlap(key, previous)), None)
            if overlapping_key is not None:
                raise IntakeError(f"Duplicate request or overlapping service in this batch: item {index} overlaps {seen_keys[overlapping_key]}. Remove the duplicate or specify distinct service periods for both requests.")
            seen_keys[key] = f"item {index}"
            recipient, recipient_source = resolve_recipient(intake, email_config, court_directory)
            items.append(preflight_item_summary(
                index=index,
                intake=intake,
                status="ready",
                message="Ready for artifact preparation.",
                key=key,
                recipient=recipient,
                recipient_source=recipient_source,
                lifecycle=lifecycle,
            ))
        except (IntakeError, OSError, ValueError) as exc:
            message = str(exc)
            blocker = {
                "index": index,
                "message": message,
                "send_allowed": False,
                "write_allowed": False,
            }
            blockers.append(blocker)
            items.append(preflight_item_summary(
                index=index,
                intake=intake,
                status="blocked",
                message=message,
                lifecycle=lifecycle,
            ))

    packet: dict[str, Any] | None = None
    email_groups: list[dict[str, Any]] = []
    if email_grouping in {'source', 'manual_visit'} and not packet_mode and not blockers:
        try:
            email_groups = source_email_group_plan(effective_intakes, [{"recipient": item["recipient"]} for item in items], email_grouping=email_grouping)
        except IntakeError as exc:
            blockers.append({"index": None, "message": str(exc), "send_allowed": False, "write_allowed": False})
    if packet_mode and not blockers:
        try:
            recipient = validate_packet_recipients(effective_intakes, email_config, court_directory)
            packet = {
                "status": "ready",
                "recipient": recipient,
                "request_count": len(intakes),
                "message": "Packet mode is valid. All queued requests resolve to the same recipient.",
                "send_allowed": False,
                "write_allowed": False,
            }
        except IntakeError as exc:
            message = str(exc)
            blockers.append({
                "index": None,
                "message": message,
                "send_allowed": False,
                "write_allowed": False,
            })
            packet = {
                "status": "blocked",
                "message": message,
                "send_allowed": False,
                "write_allowed": False,
            }

    status = "blocked" if blockers else "ready"
    if blockers:
        message = "Batch preflight blocked: " + " | ".join(blocker["message"] for blocker in blockers)
    else:
        mode = "packet PDF" if packet_mode else "separate PDF/draft payloads"
        message = f"Batch preflight clear for {len(intakes)} request(s). No files were created. Next step: prepare {mode}."

    result = {
        "status": status,
        "message": message,
        "artifact_effect": "none",
        "write_allowed": False,
        "send_allowed": False,
        "packet_mode": bool(packet_mode),
        "email_grouping": email_grouping,
        "email_groups": email_groups,
        "correction_mode": correction_mode,
        "correction_reason": normalized_correction_reason,
        "items": items,
        "blockers": blockers,
        "packet": packet,
        "next_safe_action": preflight_next_safe_action(status, packet_mode=bool(packet_mode)),
    }
    if status == "ready":
        recipients = [
            {
                "recipient": str(item.get("recipient") or ""),
                "recipient_source": str(item.get("recipient_source") or ""),
            }
            for item in items
        ]
        result["preflight_review"] = _build_preflight_review(
            effective_intakes=effective_intakes,
            recipients=recipients,
            packet_mode=bool(packet_mode),
            correction_mode=correction_mode,
            correction_reason=normalized_correction_reason,
            email_grouping=email_grouping,
        )
    return result


def prepare_intakes(
    intakes: list[dict[str, Any]],
    paths: AppPaths,
    *,
    render_previews: bool = False,
    allow_duplicate: bool = False,
    allow_existing_draft: bool = False,
    correction_reason: str = "",
    packet_mode: bool = False,
    email_grouping: str = "individual",
) -> dict[str, Any]:
    if not intakes:
        raise IntakeError("At least one intake is required.")
    email_grouping = normalize_email_grouping(email_grouping)

    normalized_correction_reason = str(correction_reason or "").strip()
    correction_mode = bool(normalized_correction_reason)
    effective_records = [effective_intake_for_profile(intake, paths) for intake in intakes]
    effective_intakes = [record[0] for record in effective_records]
    generator_profiles = [record[1] for record in effective_records]
    email_config = load_json(paths.email_config)
    court_directory = read_json_list(paths.court_emails)
    draft_log = load_draft_log(paths.draft_log)
    intake_paths = planned_intake_paths(effective_intakes, paths)
    seen_keys: dict[tuple[str, str, str], Path] = {}
    lifecycle_checks: list[dict[str, Any]] = []
    try:
        for intake in effective_intakes:
            _require_request_exclusion_clear(intake, paths)
        if email_grouping == 'manual_visit':
            if packet_mode:
                raise IntakeError('A manual visit email keeps separate PDFs. Turn off packet mode.')
            contacts = [{'recipient': resolve_recipient(intake, email_config, court_directory)[0]} for intake in effective_intakes]
            effective_intakes = bind_manual_visit(effective_intakes, contacts)
        validate_shared_travel_groups(effective_intakes, prior_requests=recorded_claims(paths))
    except ClaimError as exc:
        raise IntakeError(str(exc)) from exc

    if correction_mode:
        for intake in effective_intakes:
            lifecycle = draft_lifecycle_for_intake(intake, paths)
            lifecycle_checks.append(lifecycle)
            if not lifecycle["replacement_allowed"] and lifecycle['status'] != 'clear':
                raise IntakeError(
                    "Correction mode requires an existing active/drafted request for the same case/date/period, "
                    f"and cannot replace sent requests. {lifecycle['message']}"
                )
        if not any(lifecycle['replacement_allowed'] for lifecycle in lifecycle_checks):
            raise IntakeError('Correction mode requires an existing active/drafted request in the reviewed batch.')
        blocking_ids = sorted({draft_id for lifecycle in lifecycle_checks for draft_id in _lifecycle_blocking_draft_ids(lifecycle)})
        try:
            validate_superseded_request_coverage(effective_intakes, draft_log, blocking_ids)
        except ValueError as exc:
            raise IntakeError(str(exc)) from exc

    effective_allow_duplicate = bool(allow_duplicate or correction_mode)
    effective_allow_existing_draft = bool(allow_existing_draft or correction_mode)

    for intake_path, intake, generator_profile in zip(intake_paths, effective_intakes, generator_profiles):
        key = validate_intake_before_generation(
            intake_path,
            intake,
            profile=generator_profile,
            email_config=email_config,
            court_directory=court_directory,
            duplicate_index=paths.duplicate_index,
            draft_log=draft_log,
            allow_duplicate=effective_allow_duplicate,
            allow_existing_draft=effective_allow_existing_draft,
            correction_reason=normalized_correction_reason,
        )
        overlapping_key = next((previous for previous in seen_keys if request_identity_keys_overlap(key, previous)), None)
        if overlapping_key is not None:
            raise IntakeError(f"Duplicate request or overlapping service in this batch: {intake_path} overlaps {seen_keys[overlapping_key]}. Remove the duplicate or specify distinct service periods for both requests.")
        seen_keys[key] = intake_path

    if packet_mode:
        validate_packet_recipients(effective_intakes, email_config, court_directory)

    email_group_plans = []
    if email_grouping in {'source', 'manual_visit'} and not packet_mode:
        contacts = [{"recipient": resolve_recipient(intake, email_config, court_directory)[0]} for intake in effective_intakes]
        email_group_plans = source_email_group_plan(effective_intakes, contacts, email_grouping=email_grouping)

    write_intake_files(effective_intakes, intake_paths)

    effective_render_previews = render_previews
    preview_warning = ""
    if render_previews and not shutil.which("pdftoppm") and not _pymupdf_available():
        effective_render_previews = False
        preview_warning = "pdftoppm is not available; PDF generated without PNG preview."

    items = []
    for intake_path, generator_profile in zip(intake_paths, generator_profiles):
        items.append(
            prepare_one(
                intake_path,
                profile=generator_profile,
                email_config=email_config,
                court_directory=court_directory,
                template_path=paths.template,
                duplicate_index=paths.duplicate_index,
                output_dir=paths.output_dir,
                html_dir=paths.html_dir,
                draft_output_dir=paths.draft_output_dir,
                render_dir=paths.render_dir,
                draft_log=draft_log,
                allow_duplicate=effective_allow_duplicate,
                allow_existing_draft=effective_allow_existing_draft,
                render_previews=effective_render_previews,
                correction_reason=normalized_correction_reason,
            )
        )
    if correction_mode:
        for item, lifecycle in zip(items, lifecycle_checks):
            item["correction_mode"] = True
            item["correction_reason"] = normalized_correction_reason
            item["draft_lifecycle"] = lifecycle
    for item in items:
        previews = item.get("png_previews") or []
        item["png_preview_urls"] = [
            artifact_url_for_path(preview, paths)
            for preview in previews
            if artifact_url_for_path(preview, paths)
        ]
        item["preview_warning"] = preview_warning
    packet = None
    if packet_mode:
        packet = build_packet_result(
            intakes=effective_intakes,
            items=items,
            paths=paths,
            email_config=email_config,
            court_directory=court_directory,
            render_previews=effective_render_previews,
            preview_warning=preview_warning,
            signature_name=build_rendered_request(effective_intakes[0], generator_profiles[0]).signature_name,
        )
    email_groups = build_source_email_groups(plans=email_group_plans, intakes=effective_intakes, items=items,
                                            profiles=generator_profiles, paths=paths) if email_group_plans else []
    paths.manifest_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = paths.manifest_dir / f"web-prepared-{timestamp_slug()}-{secrets.token_hex(8)}.json"
    gmail_status = gmail_api_status(paths)
    prepared_review_material = _prepared_review_material(
        effective_intakes=effective_intakes,
        items=items,
        packet=packet,
        manifest_path=manifest_path,
        packet_mode=bool(packet_mode),
        correction_mode=correction_mode,
        correction_reason=normalized_correction_reason,
        email_grouping=email_grouping,
        email_groups=email_groups,
    )
    prepared_review = _prepared_review_from_material(prepared_review_material)
    manifest = {
        "status": "prepared",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "draft_creation_tool": "_create_draft",
        "send_allowed": False,
        "correction_mode": correction_mode,
        "correction_reason": normalized_correction_reason,
        "packet_mode": bool(packet_mode),
        "email_grouping": email_grouping,
        "email_groups": email_groups,
        "next_safe_action": prepared_next_safe_action(packet_mode=bool(packet_mode), gmail_status=gmail_status),
        "prepared_review": prepared_review,
        "prepared_review_material": prepared_review_material,
        "items": items,
        "manifest": str(manifest_path.resolve()),
    }
    if packet:
        manifest["packet"] = packet
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def _coerce_supersedes(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    return [str(value).strip()] if str(value).strip() else []


def _record_draft_once(payload: dict[str, Any], paths: AppPaths) -> None:
    status = str(payload.get("status") or "active").strip()
    if status not in LIFECYCLE_STATUSES:
        raise IntakeError(f"Unsupported draft lifecycle status: {status}")
    draft_id = str(payload.get("draft_id") or "").strip()
    message_id = str(payload.get("message_id") or "").strip()
    if not draft_id:
        raise IntakeError("Missing required field: draft_id")
    if not message_id:
        raise IntakeError("Missing required field: message_id")

    args = [
        "--draft-id", draft_id,
        "--message-id", message_id,
        "--log", str(paths.draft_log),
        "--duplicate-index", str(paths.duplicate_index),
        "--status", status,
    ]
    payload_path = str(payload.get("payload") or "").strip()
    if payload_path:
        args.extend(["--payload", str(Path(payload_path).resolve())])
    else:
        direct_fields = {
            "--case-number": payload.get("case_number"),
            "--service-date": payload.get("service_date"),
            "--service-period-label": payload.get("service_period_label"),
            "--service-start-time": payload.get("service_start_time"),
            "--service-end-time": payload.get("service_end_time"),
            "--recipient": payload.get("recipient") or payload.get("recipient_email"),
            "--pdf": payload.get("pdf"),
        }
        for flag, value in direct_fields.items():
            if value not in (None, ""):
                args.extend([flag, str(value)])
        draft_payload = str(payload.get("draft_payload") or "").strip()
        if draft_payload and Path(draft_payload).exists():
            args.extend(["--draft-payload", draft_payload])
    thread_id = str(payload.get("thread_id") or "").strip()
    if thread_id:
        args.extend(["--thread-id", thread_id])
    sent_date = str(payload.get("sent_date") or "").strip()
    if sent_date:
        args.extend(["--sent-date", sent_date])
    superseded_by = str(payload.get("superseded_by") or "").strip()
    if superseded_by:
        args.extend(["--superseded-by", superseded_by])
    for draft_id in _coerce_supersedes(payload.get("supersedes")):
        args.extend(["--supersedes", draft_id])
    notes = str(payload.get("correction_reason") or payload.get("reason") or payload.get("notes") or "").strip()
    if notes:
        args.extend(["--notes", notes])

    stdout = StringIO()
    stderr = StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = record_gmail_draft_main(args, _attempt_lock_held=True)
    if code != 0:
        detail = stderr.getvalue().strip()
        message = "Could not record Gmail draft. Check payload path and draft/message IDs."
        if detail:
            message = f"{message} {detail}"
        raise IntakeError(message)


def _payload_from_existing_draft(record: dict[str, Any], *, status: str, superseded_by: str = "", notes: str = "") -> dict[str, Any]:
    payload: dict[str, Any] = {
        "case_number": record.get("case_number", ""),
        "service_date": record.get("service_date", ""),
        "service_period_label": record.get("service_period_label", ""),
        "service_start_time": record.get("service_start_time", ""),
        "service_end_time": record.get("service_end_time", ""),
        "recipient": record.get("recipient", ""),
        "pdf": record.get("pdf", ""),
        "draft_payload": record.get("draft_payload", ""),
        "draft_id": record.get("draft_id", ""),
        "message_id": record.get("message_id", ""),
        "thread_id": record.get("thread_id", ""),
        "status": status,
        "superseded_by": superseded_by,
        "notes": notes,
    }
    draft_payload_path = str(payload.get("draft_payload") or "").strip()
    if draft_payload_path and Path(draft_payload_path).exists():
        payload["payload"] = draft_payload_path
    return payload


def duplicate_key_payload(record: dict[str, Any]) -> dict[str, str]:
    case_number, service_date, period = request_identity_key(record)
    return {
        "case_number": case_number,
        "service_date": service_date,
        "service_period_label": period,
    }


def _load_draft_payload_for_response(payload: dict[str, Any]) -> dict[str, Any]:
    payload_path = str(payload.get("payload") or "").strip()
    if not payload_path:
        return {}
    try:
        loaded = json.loads(Path(payload_path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def recorded_duplicate_keys(payload: dict[str, Any], loaded_payload: dict[str, Any]) -> list[dict[str, str]]:
    underlying = payload.get("underlying_requests") or loaded_payload.get("underlying_requests") or []
    if isinstance(underlying, list) and underlying:
        return [
            duplicate_key_payload(request)
            for request in underlying
            if isinstance(request, dict) and request.get("case_number") and request.get("service_date")
        ]
    request = {
        "case_number": payload.get("case_number") or loaded_payload.get("case_number") or "",
        "service_date": payload.get("service_date") or loaded_payload.get("service_date") or "",
        "service_period_label": payload.get("service_period_label") or loaded_payload.get("service_period_label") or "",
    }
    if request["case_number"] and request["service_date"]:
        return [duplicate_key_payload(request)]
    return []


def record_draft(
    payload: dict[str, Any],
    paths: AppPaths,
    *,
    require_handoff_reviewed_for_prepared_payload: bool = False,
    _trusted_prepared_recovery: dict[str, Any] | None = None,
    _attempt_lock_held: bool = False,
) -> dict[str, Any]:
    # Serialize manual recording with durable direct-create reservations. This
    # internal keyword avoids reacquiring a nonreentrant lock during recovery;
    # HTTP request fields cannot supply it.
    outer = contextlib.nullcontext() if _attempt_lock_held else attempt_lock(paths.draft_log)
    with outer:
        return _record_draft_unlocked(payload, paths,
                                      require_handoff_reviewed_for_prepared_payload=require_handoff_reviewed_for_prepared_payload,
                                      _trusted_prepared_recovery=_trusted_prepared_recovery)


def _record_draft_unlocked(
    payload: dict[str, Any],
    paths: AppPaths,
    *,
    require_handoff_reviewed_for_prepared_payload: bool = False,
    _trusted_prepared_recovery: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload_path = str(payload.get("payload") or "").strip()
    status = str(payload.get("status") or "active").strip()
    existing_sent_transition = status == 'sent' and any(row.get('draft_id') == payload.get('draft_id') for row in load_draft_log(paths.draft_log))
    if not payload_path and status in {'active', 'drafted', 'sent'} and payload.get('draft_payload'):
        alias = _resolve_optional_path(payload['draft_payload'])
        if alias.is_file():
            alias_data = load_json(alias)
            if alias_data.get('email_grouping') in {'source', 'manual_visit'}:
                # The compatibility alias must not bypass source-group review signing.
                payload = {**payload, 'payload': str(alias)}
                payload_path = str(alias)
    if payload_path and (status in {"active", "drafted"} or (status == 'sent' and not existing_sent_transition and _load_draft_payload_for_response(payload).get('email_grouping') in {'source', 'manual_visit'})):
        review = (_trusted_prepared_recovery if _trusted_prepared_recovery is not None
                  else require_current_prepared_review(payload, payload_path, paths))
        if require_handoff_reviewed_for_prepared_payload and not bool(payload.get("gmail_handoff_reviewed")):
            raise IntakeError("Review the PDF preview and exact Gmail draft args before local recording.")
        _, draft_data = _load_prepared_draft_payload(payload_path)
        superseded = _coerce_supersedes(payload.get('supersedes'))
        try:
            validate_superseded_request_coverage(_prepared_payload_request_identities(draft_data), load_draft_log(paths.draft_log), superseded)
        except ValueError as exc:
            raise IntakeError(str(exc)) from exc
        if superseded and not review.get('correction_mode'):
            raise IntakeError('Draft replacement requires a prepared review created in correction mode.')
        reason = _gmail_correction_reason(payload) or str(review.get('correction_reason') or '')
        if review.get('correction_reason') and reason != review['correction_reason']:
            raise IntakeError('Correction reason does not match the prepared review.')
        if draft_data.get('email_grouping') in {'source', 'manual_visit'}:
            try:
                validate_source_group_history(draft_data, load_draft_log(paths.draft_log), read_json_list(paths.duplicate_index),
                                              draft_id=str(payload.get('draft_id') or ''), supersedes=superseded, reason=reason, status=status)
            except ValueError as exc:
                raise IntakeError(str(exc)) from exc

    if status in {"active", "drafted"} or (status == "sent" and not existing_sent_transition):
        raw = payload.get("payload") or payload.get("draft_payload")
        loaded_path = _resolve_optional_path(raw) if str(raw or "").strip() else None
        loaded = load_json(loaded_path) if loaded_path and loaded_path.is_file() else {}
        _require_request_exclusion_clear(loaded or payload, paths)
    supersedes = _coerce_supersedes(payload.get("supersedes"))
    supersede_records: list[tuple[str, dict[str, Any]]] = []
    if supersedes:
        draft_log = load_draft_log(paths.draft_log)
        existing_by_id = {str(record.get("draft_id") or "").strip(): record for record in draft_log}
        for old_draft_id in supersedes:
            old_record = existing_by_id.get(old_draft_id)
            if not old_record:
                raise IntakeError(f"Cannot supersede unknown draft ID: {old_draft_id}")
            supersede_records.append((old_draft_id, old_record))

        loaded_for_coverage = _load_draft_payload_for_response(payload)
        try:
            validate_superseded_request_coverage(_prepared_payload_request_identities(loaded_for_coverage or payload), draft_log, supersedes)
        except ValueError as exc:
            raise IntakeError(str(exc)) from exc

    _record_draft_once(payload, paths)
    superseded_drafts: list[str] = []
    for old_draft_id, old_record in supersede_records:
        _record_draft_once(
            _payload_from_existing_draft(
                old_record,
                status="superseded",
                superseded_by=str(payload.get("draft_id") or "").strip(),
                notes=str(payload.get("notes") or "Superseded by corrected draft.").strip(),
            ),
            paths,
        )
        superseded_drafts.append(old_draft_id)

    loaded_payload = _load_draft_payload_for_response(payload)
    service_date = str(payload.get("service_date") or "").strip()
    case_number = str(payload.get("case_number") or "").strip()
    if not service_date or not case_number:
        case_number = case_number or str(loaded_payload.get("case_number") or "")
        service_date = service_date or str(loaded_payload.get("service_date") or "")
    duplicate_keys = recorded_duplicate_keys(payload, loaded_payload)
    thread_id = str(payload.get("thread_id") or "").strip()
    return {
        "status": "recorded",
        "draft_id": str(payload.get("draft_id") or ""),
        "message_id": str(payload.get("message_id") or ""),
        "thread_id": thread_id,
        "superseded_drafts": superseded_drafts,
        "duplicate_key": request_identity_key({
            "case_number": case_number,
            "service_date": service_date,
            "service_period_label": payload.get("service_period_label") or "",
        }) if case_number and service_date else None,
        "duplicate_keys": duplicate_keys,
        "recorded_duplicate_count": len(duplicate_keys),
    }
