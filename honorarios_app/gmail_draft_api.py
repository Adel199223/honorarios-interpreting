from __future__ import annotations

import base64
import hashlib
import json
import mimetypes
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlparse, urlsplit

import httpx

from scripts.build_email_draft import validate_draft_payload, validate_email_subject
from scripts.generate_pdf import IntakeError
from scripts.state_store import atomic_write_json, state_file_lock


GMAIL_COMPOSE_SCOPE = "https://www.googleapis.com/auth/gmail.compose"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GMAIL_MODIFY_SCOPE = "https://www.googleapis.com/auth/gmail.modify"
GOOGLE_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_DRAFTS_CREATE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/drafts"
GMAIL_DRAFT_GET_URL_TEMPLATE = "https://gmail.googleapis.com/gmail/v1/users/me/drafts/{draft_id}"
FAKE_GMAIL_DRAFT_API_ENV = "HONORARIOS_FAKE_GMAIL_DRAFT_API_FOR_SMOKE"
DEFAULT_GMAIL_REDIRECT_URI = "http://127.0.0.1:8765/api/gmail/oauth/callback"
DEFAULT_GMAIL_TOKEN_PATH = "config/gmail-token.local.json"
SAFE_GMAIL_CONFIG_LABEL = "config/gmail.local.json"
SAFE_GMAIL_EXAMPLE_LABEL = "config/gmail.example.json"
GMAIL_REAUTHORIZE_MESSAGE = "Gmail authorization needs reconnecting. Use Manual Draft Handoff or reconnect Gmail."
GMAIL_AUTH_READY_TTL_SECONDS = 60.0
GMAIL_AUTH_FAILED_TTL_SECONDS = 15.0
_GMAIL_AUTH_LOCK = threading.Lock()
_GMAIL_AUTH_CACHE: dict[tuple[str, str], dict[str, Any]] = {}

_ALLOWED_GMAIL_GET_PATTERNS = (
    "/gmail/v1/users/me/profile",
    "/gmail/v1/users/me/drafts",
    "/gmail/v1/users/me/messages",
)


def assert_allowed_gmail_api_request(method: str, url: str) -> None:
    """Enforce a strict allowlist of draft/read/oauth endpoints; never allow send/delete."""
    upper_method = str(method or "").strip().upper()
    parsed = urlsplit(str(url or "").strip())
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    raw_path = parsed.path or ""
    decoded_path = unquote(raw_path)

    if scheme != "https" or not host:
        raise PermissionError(f"Blocked non-HTTPS Gmail transport URL: {method} {url}")
    if upper_method not in {"GET", "POST"}:
        raise PermissionError(f"Blocked prohibited HTTP method {upper_method} for Gmail transport.")
    if "/send" in decoded_path.lower() or decoded_path.lower().endswith(":send"):
        raise PermissionError(f"Blocked prohibited Gmail send endpoint: {upper_method} {decoded_path}")
    if ".." in raw_path or ".." in decoded_path or "\\" in raw_path or "\\" in decoded_path:
        raise PermissionError(f"Blocked unsafe Gmail transport path: {raw_path}")

    if host == "oauth2.googleapis.com":
        if upper_method == "POST" and decoded_path == "/token":
            return
        raise PermissionError(f"Blocked disallowed OAuth endpoint: {upper_method} {host}{decoded_path}")

    if host == "www.googleapis.com":
        if upper_method == "GET" and decoded_path == "/oauth2/v2/userinfo":
            return
        raise PermissionError(f"Blocked disallowed Google userinfo endpoint: {upper_method} {host}{decoded_path}")

    if host != "gmail.googleapis.com":
        raise PermissionError(f"Blocked disallowed Gmail host: {host}")

    if upper_method == "POST":
        if decoded_path == "/gmail/v1/users/me/drafts":
            return
        raise PermissionError(f"Blocked prohibited Gmail POST endpoint: {decoded_path}")

    # GET allowlist only: profile, drafts list/get, messages list/get/attachment get.
    if decoded_path in _ALLOWED_GMAIL_GET_PATTERNS:
        return
    if raw_path.startswith("/gmail/v1/users/me/drafts/"):
        remainder = raw_path[len("/gmail/v1/users/me/drafts/"):]
        if remainder and "/" not in remainder and not unquote(remainder).lower().endswith("send"):
            return
    if raw_path.startswith("/gmail/v1/users/me/messages/"):
        remainder = raw_path[len("/gmail/v1/users/me/messages/"):]
        parts = remainder.split("/")
        if len(parts) == 1 and parts[0]:
            return
        if len(parts) == 3 and parts[0] and parts[1] == "attachments" and parts[2]:
            return
    raise PermissionError(f"Blocked non-allowlisted Gmail endpoint: {upper_method} {decoded_path}")


def _gmail_api_request(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    assert_allowed_gmail_api_request(method, url)
    return client.request(method, url, **kwargs)


class GmailAuthorizationRequired(IntakeError):
    """Definitive refresh rejection or its revision-bound retained evidence."""

    def __init__(self):
        super().__init__(GMAIL_REAUTHORIZE_MESSAGE)


def _credential_revision(config: dict[str, Any], token: dict[str, Any]) -> str:
    # Never persist credentials or include transient authorization state. Starting
    # or denying an OAuth flow cannot make the rejected connection ready again.
    material = {'client_id': config['client_id'], 'client_secret': config['client_secret'],
                'token_path': str(config['token_path'].resolve()),
                'credentials': {key: token.get(key) for key in
                    ('access_token', 'refresh_token', 'expires_at', 'scope', 'gmail_account_hash')}}
    return hashlib.sha256(json.dumps(material, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()


def _auth_rejection_path(config: dict[str, Any]) -> Path:
    return config['token_path'].with_name(config['token_path'].name + '.authorization.local.json')


def _authorization_rejected(config: dict[str, Any], token: dict[str, Any]) -> bool:
    path = _auth_rejection_path(config)
    try:
        with path.open('rb') as handle:
            raw = handle.read(4097)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # A present unreadable state cannot enable a network write.
    try:
        value = json.loads(raw)
        if (len(raw) > 4096 or not isinstance(value, dict) or value.get('schema_version') != 1
                or value.get('reason') not in {'invalid_grant', 'authorized'}
                or not isinstance(value.get('credential_revision'), str) or len(value['credential_revision']) != 64
                or any(char not in '0123456789abcdef' for char in value['credential_revision'])):
            return True
        return value.get('reason') == 'invalid_grant' and value.get('credential_revision') == _credential_revision(config, token)
    except (ValueError, TypeError):
        return True


def _write_authorization_rejection(config: dict[str, Any], revision: str) -> None:
    atomic_write_json(_auth_rejection_path(config), {'schema_version': 1, 'reason': 'invalid_grant',
        'credential_revision': revision, 'failure_stage': 'oauth_refresh',
        'detected_at': datetime.now(timezone.utc).isoformat()})


def gmail_credential_revision(config_path: Path) -> str:
    """Local-only revision for a reviewed known-failure recovery checkpoint."""
    config = gmail_config(config_path)
    return _credential_revision(config, read_gmail_token(config['token_path']))


def remember_rejected_gmail_authorization(config_path: Path, *, expected_revision: str) -> None:
    """Retain an already verified refresh rejection without retrying a provider.

    The caller must have actual invalid_grant evidence for this exact revision;
    normal live refresh failures call the same private writer automatically.
    """
    config = gmail_config(config_path)
    with state_file_lock(config['token_path'].with_suffix('.oauth.lock')):
        revision = _credential_revision(config, read_gmail_token(config['token_path']))
        if not secrets.compare_digest(str(expected_revision), revision):
            raise IntakeError('Gmail credentials changed. Review the current authorization before recording its status.')
        _write_authorization_rejection(config, revision)


def fake_gmail_draft_api_enabled() -> bool:
    return str(os.environ.get(FAKE_GMAIL_DRAFT_API_ENV) or "").strip().lower() in {"1", "true", "yes", "on"}


def gmail_draft_get_url(draft_id: str) -> str:
    return GMAIL_DRAFT_GET_URL_TEMPLATE.format(draft_id=quote(str(draft_id), safe=""))


def _read_json_object_if_exists(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json_object(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _safe_relative_label(path: Path, *, root: Path | None = None) -> str:
    base = root or path.parent.parent
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.name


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
        return config_value, "config/gmail.local.json"
    return "", ""


def gmail_config(config_path: Path) -> dict[str, Any]:
    config = _read_json_object_if_exists(config_path)
    client_id, client_id_source = _configured_value_and_source(
        config,
        "GMAIL_CLIENT_ID",
        "client_id",
        config_path,
    )
    client_secret, client_secret_source = _configured_value_and_source(
        config,
        "GMAIL_CLIENT_SECRET",
        "client_secret",
        config_path,
    )
    token_path_text, token_path_source = _configured_value_and_source(
        config,
        "GMAIL_TOKEN_PATH",
        "token_path",
        config_path,
    )
    redirect_uri, redirect_uri_source = _configured_value_and_source(
        config,
        "GMAIL_REDIRECT_URI",
        "redirect_uri",
        config_path,
    )
    if token_path_text:
        token_path = Path(token_path_text).expanduser()
        if not token_path.is_absolute():
            token_path = config_path.parent.parent / token_path
    else:
        token_path = config_path.with_name("gmail-token.local.json")
    return {
        "client_id": client_id,
        "client_id_source": client_id_source,
        "client_secret": client_secret,
        "client_secret_source": client_secret_source,
        "token_path": token_path,
        "token_path_source": token_path_source or "default_local",
        "redirect_uri": redirect_uri or DEFAULT_GMAIL_REDIRECT_URI,
        "redirect_uri_source": redirect_uri_source or "default_local",
    }


def gmail_setup_payload(
    *,
    config_path: Path,
    config: dict[str, Any],
    configured: bool,
    connected: bool,
    token_store_present: bool,
) -> dict[str, Any]:
    if connected:
        next_step = "Gmail is connected. Review a PDF preview and exact draft args before optional in-app draft creation; Manual Draft Handoff remains available as a safe fallback."
        checklist_status = "ready"
    elif configured:
        next_step = "Manual Draft Handoff is ready now. Connect Gmail API only if you want optional in-app draft creation."
        checklist_status = "manual_handoff"
    else:
        next_step = "Manual Draft Handoff is ready now. OAuth setup can be added from the optional Gmail Draft API panel."
        checklist_status = "manual_handoff"
    return {
        "status": checklist_status,
        "next_step": next_step,
        "config_path": SAFE_GMAIL_CONFIG_LABEL,
        "example_config_path": SAFE_GMAIL_EXAMPLE_LABEL,
        "redirect_uri": config["redirect_uri"],
        "redirect_uri_source": config["redirect_uri_source"],
        "token_path": _safe_relative_label(config["token_path"], root=config_path.parent.parent),
        "token_path_source": config["token_path_source"],
        "config_file_present": config_path.exists(),
        "token_store_present": token_store_present,
        "client_id_configured": bool(config["client_id"]),
        "client_secret_configured": bool(config["client_secret"]),
        "manual_handoff_ready": True,
        "recommended_mode": "gmail_api" if connected else "manual_handoff",
        "draft_only": True,
        "send_allowed": False,
        "steps": [
            {
                "label": "Manual Draft Handoff",
                "done": True,
                "description": "Prepare the PDF and exact draft args, create the draft through the manual connector handoff, then record returned IDs locally.",
            },
            {
                "label": "Save OAuth client",
                "done": configured,
                "description": "Use a Google OAuth desktop client. The secret is written only to ignored local config.",
            },
            {
                "label": "Connect Gmail",
                "done": connected,
                "description": "Authorize the narrow Gmail compose scope, then return to this app.",
            },
            {
                "label": "Create reviewed draft",
                "done": False,
                "description": "Available only after PDF preview, exact draft args, and duplicate checks pass.",
            },
        ],
    }


_MOUNTED_GMAIL_CALLBACK_PATH_RE = re.compile(
    r"^/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/api/gmail/oauth/callback$"
)


def _validate_gmail_redirect_uri(redirect_uri: str) -> str:
    value = redirect_uri.strip() or DEFAULT_GMAIL_REDIRECT_URI
    parsed = urlparse(value)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise IntakeError("Gmail redirect URI must be a local loopback URL such as http://127.0.0.1:8765/api/gmail/oauth/callback.")
    if parsed.query or parsed.fragment or ".." in parsed.path or "//" in parsed.path:
        raise IntakeError("Gmail redirect URI must end with /api/gmail/oauth/callback.")
    if parsed.path != "/api/gmail/oauth/callback" and not _MOUNTED_GMAIL_CALLBACK_PATH_RE.fullmatch(parsed.path):
        raise IntakeError("Gmail redirect URI must end with /api/gmail/oauth/callback.")
    return value


def save_gmail_local_config(payload: dict[str, Any], config_path: Path) -> dict[str, Any]:
    client_id = str(payload.get("client_id") or "").strip()
    client_secret = str(payload.get("client_secret") or "").strip()
    redirect_uri = _validate_gmail_redirect_uri(str(payload.get("redirect_uri") or DEFAULT_GMAIL_REDIRECT_URI))
    token_path = str(payload.get("token_path") or DEFAULT_GMAIL_TOKEN_PATH).strip() or DEFAULT_GMAIL_TOKEN_PATH

    if not client_id:
        raise IntakeError("Gmail OAuth client ID is required.")
    if ".apps.googleusercontent.com" not in client_id:
        raise IntakeError("Gmail OAuth client ID should look like a Google desktop OAuth client ending in .apps.googleusercontent.com.")
    if not client_secret:
        raise IntakeError("Gmail OAuth client secret is required.")
    if Path(token_path).is_absolute():
        raise IntakeError("Gmail token path must stay relative to this project, for example config/gmail-token.local.json.")
    token_parts = Path(token_path.replace("\\", "/")).parts
    if ".." in token_parts or ":" in token_path or len(token_parts) < 2 or token_parts[0] != "config" or Path(token_path).suffix.lower() != ".json":
        raise IntakeError("Gmail token path must be a JSON file inside config/, for example config/gmail-token.local.json.")

    existing = _read_json_object_if_exists(config_path)
    backup_label = ""
    if existing:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = config_path.with_name(f"gmail.backup-{timestamp}.local.json")
        atomic_write_json(backup_path, existing)
        backup_label = _safe_relative_label(backup_path, root=config_path.parent.parent)

    atomic_write_json(config_path, {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "token_path": token_path,
    })
    invalidate_gmail_auth_cache(config_path)
    status = gmail_status_payload(config_path)
    return {
        "status": "saved",
        "message": "Gmail OAuth config saved locally. Client secret was not returned; Manual Draft Handoff remains ready while you choose whether to use optional Gmail API drafting.",
        "gmail": status,
        "setup": status.get("setup", {}),
        "config_path": SAFE_GMAIL_CONFIG_LABEL,
        "backup_path": backup_label,
        "draft_only": True,
        "send_allowed": False,
    }


def read_gmail_token(token_path: Path) -> dict[str, Any]:
    return _read_json_object_if_exists(token_path)


def write_gmail_token(token_path: Path, token: dict[str, Any]) -> None:
    atomic_write_json(token_path, token)


def _granted_scopes(token: dict[str, Any]) -> set[str]:
    return set(str(token.get("scope") or "").split())


def gmail_sent_read_ready(config_path: Path) -> bool:
    config = gmail_config(config_path)
    token = read_gmail_token(config["token_path"])
    return bool(config["client_id"] and config["client_secret"]
                and not _authorization_rejected(config, token)
                and (token.get("access_token") or token.get("refresh_token"))
                and _granted_scopes(token) & {GMAIL_READONLY_SCOPE, GMAIL_MODIFY_SCOPE, "https://mail.google.com/"})


def _google_error_message(response: httpx.Response | None, fallback: str) -> str:
    if response is None:
        return fallback
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            error = " - ".join(
                str(error.get(k) or "").strip()
                for k in ("status", "message", "code")
                if str(error.get(k) or "").strip()
            )
        description = payload.get("error_description")
        message = payload.get("message")
        parts = [str(item).strip() for item in (error, description, message) if str(item or "").strip()]
        if parts:
            return " - ".join(parts)
    text = str(response.text or "").strip()
    return text[:240] if text else fallback


def token_expired(token: dict[str, Any]) -> bool:
    expires_at = str(token.get("expires_at") or "").strip()
    if not expires_at:
        return False
    try:
        expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires <= datetime.now(timezone.utc) + timedelta(seconds=60)


def exchange_google_token(form: dict[str, Any]) -> dict[str, Any]:
    with httpx.Client(timeout=30) as client:
        try:
            response = _gmail_api_request(client, "POST", GOOGLE_OAUTH_TOKEN_URL, data=form)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            try:
                rejected = exc.response.json()
            except ValueError:
                rejected = {}
            if (form.get('grant_type') == 'refresh_token' and exc.response.status_code == 400
                    and isinstance(rejected, dict) and rejected.get('error') == 'invalid_grant'):
                raise GmailAuthorizationRequired() from None
            raise IntakeError("Google rejected the OAuth token exchange. Check the Gmail connection or use Manual Draft Handoff.") from None
        except httpx.RequestError as exc:
            raise IntakeError("Google OAuth token exchange failed because the network request did not complete.") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise IntakeError("Google OAuth token exchange returned an unreadable response.") from exc
    if not isinstance(payload, dict):
        raise IntakeError("Google OAuth token exchange returned an unexpected response.")
    output = dict(payload)
    expires_in = int(output.get("expires_in") or 0)
    if expires_in:
        output["expires_at"] = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    return output


def gmail_status_payload(config_path: Path) -> dict[str, Any]:
    if fake_gmail_draft_api_enabled():
        return {
            "provider": "gmail_api",
            "scope": GMAIL_COMPOSE_SCOPE,
            "configured": True,
            "connected": True,
            "auth_state": "ready",
            "reconnect_recommended": False,
            "draft_create_ready": True,
            "manual_handoff_ready": True,
            "recommended_mode": "gmail_api",
            "fake_mode": True,
            "client_id_source": "synthetic_smoke_env",
            "client_secret_configured": False,
            "client_secret_source": "",
            "redirect_uri_source": "synthetic_smoke_env",
            "token_store_configured": False,
            "token_store_present": False,
            "access_token_present": False,
            "refresh_token_present": False,
            "token_path_source": "",
            "gmail_api_action": "users.drafts.create",
            "gmail_readonly_verify_action": "users.drafts.get",
            "draft_only": True,
            "send_allowed": False,
            "setup": {
                "status": "ready",
                "next_step": "Synthetic smoke mode is ready. No Google network call will be made. Manual Draft Handoff remains available as a safe fallback.",
                "config_path": SAFE_GMAIL_CONFIG_LABEL,
                "example_config_path": SAFE_GMAIL_EXAMPLE_LABEL,
                "redirect_uri": DEFAULT_GMAIL_REDIRECT_URI,
                "token_path": DEFAULT_GMAIL_TOKEN_PATH,
                "manual_handoff_ready": True,
                "recommended_mode": "gmail_api",
                "draft_only": True,
                "send_allowed": False,
            },
            "message": "Synthetic Gmail Draft API smoke mode is enabled. No Google network call will be made. Manual Draft Handoff remains available as a safe fallback.",
        }
    config = gmail_config(config_path)
    token_store_present = False
    access_token_present = False
    refresh_token_present = False
    token: dict[str, Any] = {}
    try:
        token_store_present = config["token_path"].exists()
        token = read_gmail_token(config["token_path"])
        access_token_present = bool(token.get("access_token"))
        refresh_token_present = bool(token.get("refresh_token"))
    except OSError:
        token_store_present = False
    configured = bool(config["client_id"] and config["client_secret"])
    reauthorization_required = bool(token_store_present and _authorization_rejected(config, token))
    connected = bool(configured and token_store_present and (access_token_present or refresh_token_present) and not reauthorization_required)
    compose_ready = connected and bool(_granted_scopes(token) & {GMAIL_COMPOSE_SCOPE, GMAIL_MODIFY_SCOPE, "https://mail.google.com/"})
    auth_state = (
        "expired" if reauthorization_required
        else "ready" if compose_ready
        else "unconfigured"
    )
    recommended_mode = "gmail_api" if compose_ready else "manual_handoff"
    setup = gmail_setup_payload(
        config_path=config_path,
        config=config,
        configured=configured,
        connected=compose_ready,
        token_store_present=token_store_present,
    )
    if reauthorization_required:
        setup.update(status='reconnect_required', next_step=GMAIL_REAUTHORIZE_MESSAGE,
                     recommended_mode='manual_handoff', manual_handoff_ready=True)
    return {
        "provider": "gmail_api",
        "scope": GMAIL_COMPOSE_SCOPE,
        "configured": configured,
        "connected": connected,
        "reauthorization_required": reauthorization_required,
        "auth_state": auth_state,
        "reconnect_recommended": reauthorization_required,
        "draft_create_ready": compose_ready,
        "manual_handoff_ready": True,
        "recommended_mode": recommended_mode,
        "client_id_source": config["client_id_source"],
        "client_secret_configured": bool(config["client_secret"]),
        "client_secret_source": config["client_secret_source"],
        "redirect_uri_source": config["redirect_uri_source"],
        "token_store_configured": True,
        "token_store_present": token_store_present,
        "access_token_present": access_token_present,
        "refresh_token_present": refresh_token_present,
        "token_path_source": config["token_path_source"],
        "gmail_api_action": "users.drafts.create",
        "gmail_readonly_verify_action": "users.drafts.get",
        "draft_only": True,
        "send_allowed": False,
        "setup": setup,
        "message": (
            "Gmail Draft API is connected. The app can create reviewed drafts only; Manual Draft Handoff remains available as a safe fallback."
            if connected
            else GMAIL_REAUTHORIZE_MESSAGE if reauthorization_required
            else "Manual Draft Handoff is ready. Gmail API OAuth is disconnected and optional direct draft creation can be connected later."
        ),
    }


def gmail_oauth_start(
    config_path: Path,
    *,
    purpose: str = "drafts",
    redirect_uri_override: str | None = None,
) -> dict[str, Any]:
    if purpose not in {"drafts", "sent_sync"}:
        raise IntakeError("Unknown Gmail authorization purpose.")
    config = gmail_config(config_path)
    if not config["client_id"] or not config["client_secret"]:
        raise IntakeError("Gmail OAuth needs GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET or config/gmail.local.json.")
    effective_redirect_uri = (
        _validate_gmail_redirect_uri(redirect_uri_override)
        if redirect_uri_override and str(redirect_uri_override).strip()
        else config["redirect_uri"]
    )
    redirect_uri_source = "mounted_host_request" if redirect_uri_override and str(redirect_uri_override).strip() else config["redirect_uri_source"]
    state = secrets.token_urlsafe(24)
    scopes = GMAIL_COMPOSE_SCOPE + (" " + GMAIL_READONLY_SCOPE if purpose == "sent_sync" else "")
    with state_file_lock(config["token_path"].with_suffix(".oauth.lock")):
        token = read_gmail_token(config["token_path"])
        token.update({"oauth_state": state, "oauth_started_at": datetime.now(timezone.utc).isoformat(),
                      "oauth_requested_scope": scopes, "oauth_purpose": purpose,
                      "oauth_redirect_uri": effective_redirect_uri})
        write_gmail_token(config["token_path"], token)
    query = urlencode({
        "client_id": config["client_id"],
        "redirect_uri": effective_redirect_uri,
        "response_type": "code",
        "scope": scopes,
        "include_granted_scopes": "true",
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
    })
    return {
        "status": "authorization_ready",
        "authorization_url": f"{GOOGLE_OAUTH_AUTH_URL}?{query}",
        "state": state,
        "scope": scopes,
        "redirect_uri_source": redirect_uri_source,
        "gmail_api_action": "users.drafts.create",
        "draft_only": True,
        "send_allowed": False,
    }


def _gmail_account_hash(access_token: str) -> str:
    # Used only with a granted read scope; the address is never exposed or retained.
    with httpx.Client(timeout=20) as client:
        response = _gmail_api_request(
            client,
            "GET",
            "https://gmail.googleapis.com/gmail/v1/users/me/profile",
            headers={"Authorization": f"Bearer {access_token}"},
        )
        response.raise_for_status()
        address = str(response.json().get("emailAddress") or "").strip().casefold()
    if not address or "@" not in address:
        raise IntakeError("Google did not confirm the Gmail account. Reconnect Gmail.")
    return hashlib.sha256(address.encode("utf-8")).hexdigest()


def _oauth_exchange_checked(form: dict[str, Any]) -> dict[str, Any]:
    try:
        return dict(exchange_google_token(form))
    except (IntakeError, httpx.HTTPError, ValueError, TypeError):
        raise IntakeError("Google authorization could not be verified. Your existing connection is unchanged.") from None


def gmail_oauth_callback(*, code: str, state: str, config_path: Path, error: str = "") -> dict[str, Any]:
    config = gmail_config(config_path)
    with state_file_lock(config["token_path"].with_suffix(".oauth.lock")):
        token = read_gmail_token(config["token_path"])
        expected_state = str(token.get("oauth_state") or "").strip()
        if not expected_state or not secrets.compare_digest(state, expected_state):
            raise IntakeError("Gmail OAuth state mismatch. Start the OAuth flow again.")
        try:
            started = datetime.fromisoformat(str(token.get("oauth_started_at") or ""))
            fresh = timedelta(0) <= datetime.now(timezone.utc) - started <= timedelta(minutes=15)
        except (ValueError, TypeError):
            fresh = False
        # Consume this callback even on denial or partial grant, preserving working credentials.
        retained = {key: value for key, value in token.items() if not key.startswith("oauth_")}
        write_gmail_token(config["token_path"], retained)
        if not fresh:
            raise IntakeError("Gmail authorization expired. Start the connection again.")
        if error:
            raise IntakeError("Google authorization was not completed. Your existing Gmail connection is unchanged.")
        if not code:
            raise IntakeError("Gmail OAuth callback is missing an authorization code.")
        try:
            effective_redirect_uri = str(token.get("oauth_redirect_uri") or config["redirect_uri"]).strip()
            exchanged = _oauth_exchange_checked({"client_id": config["client_id"], "client_secret": config["client_secret"],
                "code": code, "grant_type": "authorization_code", "redirect_uri": effective_redirect_uri})
            requested = set(str(token.get("oauth_requested_scope") or GMAIL_COMPOSE_SCOPE).split())
            granted = _granted_scopes(exchanged)
            if not requested.issubset(granted) or not exchanged.get("access_token"):
                raise IntakeError("Required Gmail permissions were not granted. Your existing connection is unchanged.")
            account_hash = ""
            if granted & {GMAIL_READONLY_SCOPE, GMAIL_MODIFY_SCOPE, "https://mail.google.com/"}:
                account_hash = _gmail_account_hash(exchanged["access_token"])
            if not exchanged.get("refresh_token") and token.get("refresh_token"):
                previous_account = str(token.get("gmail_account_hash") or "")
                if not previous_account and account_hash:
                    refreshed = _oauth_exchange_checked({"client_id": config["client_id"], "client_secret": config["client_secret"],
                        "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
                    if _granted_scopes(refreshed) & {GMAIL_READONLY_SCOPE, GMAIL_MODIFY_SCOPE, "https://mail.google.com/"}:
                        previous_account = _gmail_account_hash(str(refreshed.get("access_token") or ""))
                if not account_hash or previous_account != account_hash:
                    raise IntakeError("Reconnect Gmail with consent to save a lasting connection. Your existing connection is unchanged.")
                exchanged["refresh_token"] = token["refresh_token"]
            stored = {**exchanged, "connected_at": datetime.now(timezone.utc).isoformat()}
            if account_hash:
                stored["gmail_account_hash"] = account_hash
        except IntakeError:
            raise
        except (httpx.HTTPError, ValueError, TypeError):
            raise IntakeError("Google authorization could not be verified. Your existing connection is unchanged.") from None
        write_gmail_token(config["token_path"], stored)
        # A verified replacement authorization also repairs a malformed prior
        # rejection marker. Denied/failed callbacks never reach this reset.
        if _auth_rejection_path(config).exists():
            try:
                atomic_write_json(_auth_rejection_path(config), {'schema_version': 1, 'reason': 'authorized',
                    'credential_revision': _credential_revision(config, stored),
                    'detected_at': datetime.now(timezone.utc).isoformat()})
            except OSError:
                raise IntakeError('Gmail authorization succeeded, but its saved authorization status could not be updated. Preserve your PDF and use Manual Draft Handoff while local storage is repaired.') from None
    invalidate_gmail_auth_cache(config_path)
    return {
        "status": "connected",
        "provider": "gmail_api",
        "connected": True,
        "scope": stored["scope"],
        "token_store_present": True,
        "gmail_api_action": "users.drafts.create",
        "draft_only": True,
        "send_allowed": False,
    }


def gmail_access_token(config_path: Path) -> tuple[str, dict[str, Any]]:
    config = gmail_config(config_path)
    with state_file_lock(config["token_path"].with_suffix(".oauth.lock")):
        return _gmail_access_token_unlocked(config_path)


def invalidate_gmail_auth_cache(config_path: Path | None = None) -> None:
    """Clear TTL-cached live Gmail authentication probe entries."""
    with _GMAIL_AUTH_LOCK:
        if config_path is None:
            _GMAIL_AUTH_CACHE.clear()
            return
        token_key = str(gmail_config(config_path)["token_path"].resolve()).lower()
        for key in list(_GMAIL_AUTH_CACHE):
            if key[0] == token_key:
                _GMAIL_AUTH_CACHE.pop(key, None)


def probe_gmail_live_auth(config_path: Path, *, force_refresh: bool = False) -> dict[str, Any]:
    """Run a TTL-cached, read-only Gmail auth probe without ever sending or modifying Gmail."""
    checked_at = datetime.now(timezone.utc).isoformat()
    if fake_gmail_draft_api_enabled():
        status = gmail_status_payload(config_path)
        return {
            **status,
            "auth_state": "ready",
            "reconnect_recommended": False,
            "cached": False,
            "checked_at": checked_at,
            "read_only": True,
            "draft_only": True,
            "send_allowed": False,
        }

    status = gmail_status_payload(config_path)
    if not status.get("configured") or not status.get("token_store_present") or not (
        status.get("access_token_present") or status.get("refresh_token_present")
    ):
        return {
            **status,
            "auth_state": "unconfigured",
            "reconnect_recommended": False,
            "cached": False,
            "checked_at": checked_at,
            "read_only": True,
            "draft_only": True,
            "send_allowed": False,
        }
    if status.get("reauthorization_required"):
        return {
            **status,
            "auth_state": "expired",
            "reconnect_recommended": True,
            "cached": False,
            "checked_at": checked_at,
            "read_only": True,
            "draft_only": True,
            "send_allowed": False,
        }

    config = gmail_config(config_path)
    token = read_gmail_token(config["token_path"])
    revision = _credential_revision(config, token)
    cache_key = (str(config["token_path"].resolve()).lower(), revision)
    now_mono = time.monotonic()
    if not force_refresh:
        with _GMAIL_AUTH_LOCK:
            cached_entry = _GMAIL_AUTH_CACHE.get(cache_key)
            if cached_entry and cached_entry["expires_at"] > now_mono:
                return {**status, **cached_entry["payload"], "cached": True}

    auth_state = "ready"
    reconnect_recommended = False
    message = "Gmail authentication is active and ready for draft-only operations."
    try:
        access_token, latest_token = gmail_access_token(config_path)
        granted = _granted_scopes(latest_token)
        if granted & {GMAIL_READONLY_SCOPE, GMAIL_MODIFY_SCOPE, "https://mail.google.com/"}:
            with httpx.Client(timeout=8) as client:
                resp = _gmail_api_request(
                    client,
                    "GET",
                    "https://gmail.googleapis.com/gmail/v1/users/me/profile",
                    headers={"Authorization": f"Bearer {access_token}"},
                )
                if resp.status_code == 401:
                    try:
                        _write_authorization_rejection(config, _credential_revision(config, latest_token))
                    except OSError:
                        pass
                    auth_state = "expired"
                    reconnect_recommended = True
                    message = GMAIL_REAUTHORIZE_MESSAGE
                elif resp.status_code >= 500:
                    auth_state = "degraded"
                    message = "Gmail verification could not reach Google right now; existing credentials are preserved."
                else:
                    resp.raise_for_status()
    except GmailAuthorizationRequired:
        auth_state = "expired"
        reconnect_recommended = True
        message = GMAIL_REAUTHORIZE_MESSAGE
    except IntakeError as exc:
        auth_state = "unconfigured"
        message = str(exc)
    except (httpx.HTTPError, ValueError, TypeError):
        auth_state = "degraded"
        message = "Gmail verification could not complete; existing credentials are preserved."

    refreshed_status = gmail_status_payload(config_path)
    ttl = GMAIL_AUTH_READY_TTL_SECONDS if auth_state == "ready" else GMAIL_AUTH_FAILED_TTL_SECONDS
    probe_fields = {
        "auth_state": auth_state,
        "reconnect_recommended": reconnect_recommended,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "message": message,
        "read_only": True,
        "draft_only": True,
        "send_allowed": False,
    }
    latest_revision = _credential_revision(config, read_gmail_token(config["token_path"]))
    with _GMAIL_AUTH_LOCK:
        _GMAIL_AUTH_CACHE[(str(config["token_path"].resolve()).lower(), latest_revision)] = {
            "expires_at": time.monotonic() + ttl,
            "payload": probe_fields,
        }
    return {**refreshed_status, **probe_fields, "cached": False}


def _gmail_access_token_unlocked(config_path: Path) -> tuple[str, dict[str, Any]]:
    config = gmail_config(config_path)
    token = read_gmail_token(config["token_path"])
    if _authorization_rejected(config, token):
        raise GmailAuthorizationRequired()
    access_token = str(token.get("access_token") or "").strip()
    if access_token and not token_expired(token):
        return access_token, token
    refresh_token = str(token.get("refresh_token") or "").strip()
    if refresh_token and config["client_id"] and config["client_secret"]:
        try:
            refreshed = exchange_google_token({
                "client_id": config["client_id"],
                "client_secret": config["client_secret"],
                "refresh_token": refresh_token,
                "grant_type": "refresh_token",
            })
        except GmailAuthorizationRequired:
            # Even a local status-write failure cannot turn a rejected refresh
            # into an uncertain Gmail draft-create outcome: POST was not reached.
            try:
                _write_authorization_rejection(config, _credential_revision(config, token))
            except OSError:
                pass
            raise
        token.update(refreshed)
        if "refresh_token" not in token:
            token["refresh_token"] = refresh_token
        write_gmail_token(config["token_path"], token)
        access_token = str(token.get("access_token") or "").strip()
        if access_token:
            return access_token, token
    raise IntakeError("Gmail Draft API is not connected. Use Manual Draft Handoff now, or connect Gmail OAuth later.")


def _attachment_bytes(path: Path) -> tuple[bytes, str, str]:
    content_type, _encoding = mimetypes.guess_type(path.name)
    if not content_type:
        content_type = "application/octet-stream"
    maintype, subtype = content_type.split("/", 1)
    return path.read_bytes(), maintype, subtype


def build_mime_message(gmail_create_draft_args: dict[str, Any]) -> EmailMessage:
    to = str(gmail_create_draft_args.get("to") or "").strip()
    subject = validate_email_subject(gmail_create_draft_args.get("subject"))
    body = str(gmail_create_draft_args.get("body") or "")
    attachment_values = gmail_create_draft_args.get("attachment_files")
    if not to:
        raise IntakeError("Gmail draft args are missing recipient.")
    if not subject:
        raise IntakeError("Gmail draft args are missing subject.")
    if not isinstance(attachment_values, list) or not attachment_values:
        raise IntakeError("Gmail draft args must include attachment_files as a non-empty array.")

    message = EmailMessage()
    try:
        message["To"] = to
        message["Subject"] = subject
        message.set_content(body)
    except ValueError as exc:
        raise IntakeError(f"Gmail draft headers or body are invalid: {exc}") from exc
    for value in attachment_values:
        raw_path = Path(str(value or "").strip())
        if not raw_path.is_absolute():
            raise IntakeError(f"Gmail attachment path is not an absolute existing file: {value}")
        path = raw_path.resolve()
        if not path.exists() or not path.is_file():
            raise IntakeError(f"Gmail attachment path is not an absolute existing file: {value}")
        data, maintype, subtype = _attachment_bytes(path)
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)
    return message


def base64url_message(message: EmailMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def gmail_draft_resource_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    errors = validate_draft_payload(payload)
    if errors:
        raise IntakeError("Draft payload is not Gmail-ready: " + "; ".join(errors))
    args = payload.get("gmail_create_draft_args")
    if not isinstance(args, dict):
        raise IntakeError("Draft payload is missing gmail_create_draft_args.")
    message = build_mime_message(args)
    return {"message": {"raw": base64url_message(message)}}


class GmailDraftCreateError(IntakeError):
    def __init__(self, message: str, *, may_have_created: bool):
        super().__init__(message)
        self.may_have_created = may_have_created


def create_gmail_draft_from_payload(payload: dict[str, Any], config_path: Path) -> dict[str, Any]:
    request_body = gmail_draft_resource_from_payload(payload)
    if fake_gmail_draft_api_enabled():
        digest = hashlib.sha256(str(request_body.get("message", {}).get("raw") or "").encode("utf-8")).hexdigest()[:16]
        args = payload.get("gmail_create_draft_args") if isinstance(payload.get("gmail_create_draft_args"), dict) else {}
        return {
            "status": "created",
            "provider": "gmail_api",
            "gmail_api_action": "users.drafts.create",
            "fake_mode": True,
            "draft_id": f"draft-smoke-{digest}",
            "message_id": f"message-smoke-{digest}",
            "thread_id": f"thread-smoke-{digest}",
            "to": str(args.get("to") or payload.get("to") or ""),
            "subject": str(args.get("subject") or payload.get("subject") or ""),
            "attachment_files": list(args.get("attachment_files") or payload.get("attachment_files") or []),
            "attachment_basenames": list(payload.get("attachment_basenames") or []),
            "attachment_sha256": dict(payload.get("attachment_sha256") or {}),
            "draft_only": True,
            "send_allowed": False,
        }
    access_token, _token = gmail_access_token(config_path)
    with httpx.Client(timeout=60) as client:
        try:
            response = _gmail_api_request(
                client,
                "POST",
                GMAIL_DRAFTS_CREATE_URL,
                headers={"Authorization": f"Bearer {access_token}"},
                json=request_body,
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            detail = _google_error_message(exc.response, "Google rejected the draft creation request.")
            raise GmailDraftCreateError(f"Gmail Draft API create failed: {detail}.",
                                        may_have_created=exc.response.status_code >= 500) from exc
        except httpx.RequestError as exc:
            raise GmailDraftCreateError("The Gmail response was not received. A draft may already exist; check Gmail before creating another.",
                                        may_have_created=True) from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise GmailDraftCreateError("Gmail returned an unreadable creation response. A draft may already exist; check Gmail before creating another.",
                                        may_have_created=True) from exc
    if not isinstance(data, dict):
        raise GmailDraftCreateError("Gmail returned an unexpected creation response. A draft may already exist; check Gmail before creating another.",
                                    may_have_created=True)
    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    draft_id = str(data.get("id") or "").strip()
    message_id = str(message.get("id") or "").strip()
    thread_id = str(message.get("threadId") or message.get("thread_id") or "").strip()
    if not draft_id or not message_id:
        raise GmailDraftCreateError("Gmail returned an incomplete creation response. A draft may already exist; check Gmail before creating another.",
                                    may_have_created=True)
    args = payload.get("gmail_create_draft_args") if isinstance(payload.get("gmail_create_draft_args"), dict) else {}
    return {
        "status": "created",
        "provider": "gmail_api",
        "gmail_api_action": "users.drafts.create",
        "draft_id": draft_id,
        "message_id": message_id,
        "thread_id": thread_id,
        "to": str(args.get("to") or payload.get("to") or ""),
        "subject": str(args.get("subject") or payload.get("subject") or ""),
        "attachment_files": list(args.get("attachment_files") or payload.get("attachment_files") or []),
        "attachment_basenames": list(payload.get("attachment_basenames") or []),
        "attachment_sha256": dict(payload.get("attachment_sha256") or {}),
        "draft_only": True,
        "send_allowed": False,
    }


def _gmail_message_header(message: dict[str, Any], name: str) -> str:
    payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}
    headers = payload.get("headers") if isinstance(payload.get("headers"), list) else []
    wanted = name.lower()
    for item in headers:
        if not isinstance(item, dict):
            continue
        if str(item.get("name") or "").lower() == wanted:
            return str(item.get("value") or "")
    return ""


def _safe_draft_id(value: str) -> str:
    draft_id = str(value or "").strip()
    if not draft_id:
        raise IntakeError("Gmail draft verification requires a draft ID.")
    if any(separator in draft_id for separator in ("/", "\\")):
        raise IntakeError("Gmail draft ID must not contain path separators.")
    return draft_id


def _verification_base(
    *,
    draft_id: str,
    expected_message_id: str = "",
    expected_thread_id: str = "",
) -> dict[str, Any]:
    return {
        "provider": "gmail_api",
        "gmail_api_action": "users.drafts.get",
        "draft_id": draft_id,
        "expected_message_id": str(expected_message_id or "").strip(),
        "expected_thread_id": str(expected_thread_id or "").strip(),
        "verified_at": datetime.now(timezone.utc).isoformat(),
        "read_only": True,
        "draft_only": True,
        "send_allowed": False,
        "write_allowed": False,
        "managed_data_changed": False,
        "local_records_changed": False,
    }


def _not_found_verification(
    *,
    draft_id: str,
    expected_message_id: str = "",
    expected_thread_id: str = "",
    fake_mode: bool = False,
) -> dict[str, Any]:
    return {
        **_verification_base(
            draft_id=draft_id,
            expected_message_id=expected_message_id,
            expected_thread_id=expected_thread_id,
        ),
        "status": "not_found",
        "exists": False,
        "verified": True,
        "fake_mode": fake_mode,
        "message": "Gmail did not find this draft. Local records were not changed.",
    }


def _found_verification(
    *,
    draft_id: str,
    message_id: str,
    thread_id: str = "",
    expected_message_id: str = "",
    expected_thread_id: str = "",
    to: str = "",
    subject: str = "",
    fake_mode: bool = False,
) -> dict[str, Any]:
    expected_message = str(expected_message_id or "").strip()
    expected_thread = str(expected_thread_id or "").strip()
    found_message = str(message_id or "").strip()
    found_thread = str(thread_id or "").strip()
    message_matches = not expected_message or expected_message == found_message
    thread_matches = not expected_thread or expected_thread == found_thread
    reconciliation_mismatch = not message_matches or not thread_matches
    return {
        **_verification_base(
            draft_id=draft_id,
            expected_message_id=expected_message,
            expected_thread_id=expected_thread,
        ),
        "status": "reconciliation_mismatch" if reconciliation_mismatch else "verified",
        "exists": True,
        "verified": True,
        "fake_mode": fake_mode,
        "message_id": found_message,
        "thread_id": found_thread,
        "message_id_matches": message_matches,
        "thread_id_matches": thread_matches,
        "to": str(to or ""),
        "subject": str(subject or ""),
        "message": (
            "Gmail draft exists, but its Gmail IDs differ from the local record. "
            "This was a read-only check; local records were not changed."
            if reconciliation_mismatch
            else "Gmail draft exists. This was a read-only check; local records were not changed."
        ),
    }


def verify_gmail_draft_exists(payload: dict[str, Any], config_path: Path) -> dict[str, Any]:
    draft_id = _safe_draft_id(str(payload.get("draft_id") or payload.get("id") or ""))
    expected_message_id = str(payload.get("expected_message_id") or payload.get("message_id") or "").strip()
    expected_thread_id = str(payload.get("expected_thread_id") or payload.get("thread_id") or "").strip()

    if fake_gmail_draft_api_enabled():
        lowered = draft_id.lower()
        if "missing" in lowered or "not-found" in lowered or "not_found" in lowered:
            return _not_found_verification(
                draft_id=draft_id,
                expected_message_id=expected_message_id,
                expected_thread_id=expected_thread_id,
                fake_mode=True,
            )
        digest = hashlib.sha256(draft_id.encode("utf-8")).hexdigest()[:16]
        force_mismatch = "mismatch" in lowered or "drift" in lowered
        message_id = f"message-smoke-{digest}" if force_mismatch else expected_message_id or f"message-smoke-{digest}"
        thread_id = f"thread-smoke-{digest}" if force_mismatch else expected_thread_id or f"thread-smoke-{digest}"
        return _found_verification(
            draft_id=draft_id,
            message_id=message_id,
            thread_id=thread_id,
            expected_message_id=expected_message_id,
            expected_thread_id=expected_thread_id,
            fake_mode=True,
        )

    access_token, _token = gmail_access_token(config_path)
    with httpx.Client(timeout=30) as client:
        try:
            response = _gmail_api_request(
                client,
                "GET",
                gmail_draft_get_url(draft_id),
                headers={"Authorization": f"Bearer {access_token}"},
                params=[
                    ("format", "metadata"),
                    ("metadataHeaders", "To"),
                    ("metadataHeaders", "Subject"),
                ],
            )
        except httpx.RequestError as exc:
            raise IntakeError("Gmail draft verification failed because the network request did not complete. Local records were not changed.") from exc
        if response.status_code == 404:
            return _not_found_verification(
                draft_id=draft_id,
                expected_message_id=expected_message_id,
                expected_thread_id=expected_thread_id,
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            detail = _google_error_message(exc.response, "Google rejected the draft verification request.")
            raise IntakeError(f"Gmail draft verification failed: {detail}. Local records were not changed.") from exc
        try:
            data = response.json()
        except ValueError as exc:
            raise IntakeError("Gmail draft verification returned an unreadable response. Local records were not changed.") from exc
    if not isinstance(data, dict):
        raise IntakeError("Gmail draft verification returned an unexpected response. Local records were not changed.")

    message = data.get("message") if isinstance(data.get("message"), dict) else {}
    found_draft_id = str(data.get("id") or draft_id).strip()
    message_id = str(message.get("id") or "").strip()
    thread_id = str(message.get("threadId") or message.get("thread_id") or "").strip()
    if not found_draft_id:
        found_draft_id = draft_id
    return _found_verification(
        draft_id=found_draft_id,
        message_id=message_id,
        thread_id=thread_id,
        expected_message_id=expected_message_id,
        expected_thread_id=expected_thread_id,
        to=_gmail_message_header(message, "To"),
        subject=_gmail_message_header(message, "Subject"),
    )
