"""Headless operational CLI for LegalPDF Honorários in cloud/remote runtimes."""

from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import json
import mimetypes
import re
import secrets
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from scripts.generate_pdf import (
    CANONICAL_TEMPLATE_VERSION,
    IntakeError,
    build_rendered_request,
    find_duplicate_record,
    load_json,
)
from scripts.prepare_honorarios import normalized_pdf_text, verify_pdf_text
from scripts.request_identity import normalize_case_number
from scripts.state_store import atomic_write_json

from .ai_recovery import ai_status_payload
from .backup import runtime_lock
from .bootstrap_service import runtime_health_attestation
from .runtime import runtime_path_overrides
from .services import (
    LEGALPDF_ADAPTER_CONTRACT_VERSION,
    AppPaths,
    _pymupdf_available,
    _sync_venue_fields_on_edit,
    apply_numbered_answers,
    effective_intake_for_profile,
    fold_match_text,
    manual_handoff_packet,
    preflight_intakes,
    prepare_intakes,
    read_json_list,
    record_draft,
    recover_source_upload,
    review_intake_with_profile_evidence,
    stable_json_hash,
)


def build_runtime_paths(runtime_root: str | Path) -> AppPaths:
    """Build an isolated or hydrated AppPaths pointing strictly inside `runtime_root`."""
    overrides = runtime_path_overrides(runtime_root)
    return AppPaths(**overrides)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _infer_source_kind(file_path: Path, requested_kind: str) -> tuple[str, str]:
    cleaned = str(requested_kind or "auto").strip().lower()
    suffix = file_path.suffix.lower()
    guessed_mime, _ = mimetypes.guess_type(file_path.name)
    if cleaned == "auto":
        if suffix == ".pdf":
            return "notification_pdf", "application/pdf"
        return "photo", (guessed_mime or "image/jpeg")
    if cleaned not in {"notification_pdf", "photo"}:
        raise IntakeError(f"Unsupported --kind: {requested_kind}")
    mime = "application/pdf" if cleaned == "notification_pdf" else (guessed_mime or "image/jpeg")
    return cleaned, mime


def _summarize_review(review: dict[str, Any], intake: dict[str, Any]) -> dict[str, Any]:
    questions = review.get("questions") if isinstance(review.get("questions"), list) else []
    status = str(review.get("status") or "")
    duplicate = review.get("duplicate")
    warnings = list(review.get("warnings") or [])
    evidence = review.get("review_evidence") if isinstance(review.get("review_evidence"), dict) else {}
    attention_flags = (evidence.get("attention") or {}).get("flags") if isinstance(evidence.get("attention"), dict) else []
    flag_codes = {str(flag.get("code") or "") for flag in (attention_flags or []) if isinstance(flag, dict)}
    return {
        "review_status": status,
        "ready": status == "ready",
        "blocked": status in {"blocked", "duplicate", "excluded", "error"},
        "set_aside": status == "set_aside",
        "needs_info": status == "needs_info",
        "duplicate_found": bool(duplicate) or status == "duplicate",
        "duplicate": duplicate,
        "already_issued_fee_note": bool(
            "already_issued_fee_note" in flag_codes
            or evidence.get("already_issued_fee_note")
            or intake.get("already_issued_fee_note")
        ),
        "message": str(review.get("message") or ""),
        "case_number": str(intake.get("case_number") or ""),
        "service_date": str(intake.get("service_date") or ""),
        "service_date_source": str(intake.get("service_date_source") or ""),
        "payment_entity": str(intake.get("payment_entity") or ""),
        "service_entity": str(intake.get("service_entity") or ""),
        "service_place": str(intake.get("service_place") or ""),
        "recipient_email": str(intake.get("recipient_email") or ""),
        "claim_interpreting": bool(intake.get("claim_interpreting", True)),
        "claim_transport": bool(intake.get("claim_transport", False)),
        "questions": questions,
        "formatted_questions": str(review.get("question_text") or ""),
        "related_case_records": review.get("related_case_records") or [],
        "warnings": warnings,
        "next_safe_action": review.get("next_safe_action") or {},
        "draft_only": True,
        "send_allowed": False,
    }


def _find_manifest_for_payload(paths: AppPaths, payload_path: Path) -> dict[str, Any] | None:
    resolved_payload = str(payload_path.resolve())
    if not paths.manifest_dir.is_dir():
        return None
    for candidate in sorted(paths.manifest_dir.glob("web-prepared-*.json"), reverse=True):
        try:
            manifest = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(manifest, dict):
            continue
        for item in manifest.get("items") or []:
            if isinstance(item, dict) and str(Path(str(item.get("draft_payload") or "")).resolve()) == resolved_payload:
                return manifest
        for group in manifest.get("email_groups") or []:
            if isinstance(group, dict) and str(Path(str(group.get("draft_payload") or "")).resolve()) == resolved_payload:
                return manifest
        packet = manifest.get("packet")
        if isinstance(packet, dict) and str(Path(str(packet.get("draft_payload") or "")).resolve()) == resolved_payload:
            return manifest
    return None


def cmd_status(args: argparse.Namespace) -> dict[str, Any]:
    paths = build_runtime_paths(args.runtime_root)
    ai = ai_status_payload(paths.ai_config)
    duplicate_records = read_json_list(paths.duplicate_index)
    draft_log_records = read_json_list(paths.draft_log)
    return {
        "status": "ok",
        "app": "LegalPDF Honorários",
        "canonical_template_version": CANONICAL_TEMPLATE_VERSION,
        "adapter_contract_version": LEGALPDF_ADAPTER_CONTRACT_VERSION,
        "runtime": runtime_health_attestation(paths),
        "ai": {
            "provider": ai.get("provider", "gemini"),
            "model": ai.get("model", ""),
            "thinking_level": ai.get("thinking_level", ""),
            "configured": bool(ai.get("configured")),
            "decisions_enabled": bool(ai.get("decisions_enabled")),
            "decisions_model": ai.get("decisions_model", ""),
            "windows_ocr_available": bool(ai.get("windows_ocr_available")),
        },
        "renderers": {
            "pdftoppm_available": bool(shutil.which("pdftoppm")),
            "pymupdf_available": _pymupdf_available(),
        },
        "ledger_counts": {
            "duplicate_index": len(duplicate_records),
            "draft_log": len(draft_log_records),
            "court_emails": len(read_json_list(paths.court_emails)),
            "known_destinations": len(read_json_list(paths.known_destinations)),
        },
        "draft_only": True,
        "send_allowed": False,
    }


def cmd_intake_upload(args: argparse.Namespace) -> dict[str, Any]:
    paths = build_runtime_paths(args.runtime_root)
    source_path = Path(args.file).expanduser().resolve()
    if not source_path.is_file():
        raise IntakeError(f"Source file not found: {source_path}")
    source_kind, content_type = _infer_source_kind(source_path, args.kind)
    content = source_path.read_bytes()
    ai_mode = "auto" if str(args.allow_ai).strip().lower() in {"1", "true", "yes", "on"} else "off"

    result = recover_source_upload(
        filename=source_path.name,
        content_type=content_type,
        content=content,
        source_kind=source_kind,
        profile_name=str(args.profile or ""),
        personal_profile_id=str(args.personal_profile_id or ""),
        ai_recovery_mode=ai_mode,
        paths=paths,
    )

    paths.intake_output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    case_records = result.get("case_candidates") or [
        {"candidate_intake": result["candidate_intake"], "review": result["review"]}
    ]
    saved_cases: list[dict[str, Any]] = []
    for idx, entry in enumerate(case_records, start=1):
        intake = copy.deepcopy(entry["candidate_intake"])
        review = entry["review"]
        intake_file = paths.intake_output_dir / f"cloud_intake_{stamp}_{idx}_{secrets.token_hex(4)}.json"
        intake_file.write_text(json.dumps(intake, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        saved_cases.append(
            {
                "index": idx,
                "intake_path": str(intake_file.resolve()),
                **_summarize_review(review, intake),
            }
        )

    source_evidence = result.get("source_evidence") or {}
    payload: dict[str, Any] = {
        "status": "uploaded",
        "source_kind": source_kind,
        "source_filename": source_path.name,
        "source_sha256": (result.get("source") or {}).get("sha256", ""),
        "ai_status": source_evidence.get("ai_status", ""),
        "ai_attempted": bool(source_evidence.get("ai_attempted")),
        "case_count": len(saved_cases),
        "intake_paths": [item["intake_path"] for item in saved_cases],
        "cases": saved_cases,
        **saved_cases[0],
        "draft_only": True,
        "send_allowed": False,
    }
    if args.include_evidence:
        payload["source_evidence"] = source_evidence
    return payload


def cmd_review(args: argparse.Namespace) -> dict[str, Any]:
    paths = build_runtime_paths(args.runtime_root)
    intake_path = Path(args.intake).expanduser().resolve()
    intake = load_json(intake_path)

    if args.patch_json:
        patch = load_json(Path(args.patch_json).expanduser().resolve())
        if not isinstance(patch, dict):
            raise IntakeError("--patch-json must point to a JSON object.")
        old_place = str(intake.get("service_place") or "").strip()
        old_entity = str(intake.get("service_entity") or "").strip()
        old_payment = str(intake.get("payment_entity") or "").strip()
        for key, value in patch.items():
            if key == "transport" and isinstance(value, dict) and isinstance(intake.get("transport"), dict):
                intake["transport"].update(value)
            else:
                intake[key] = copy.deepcopy(value)
        if "service_place" in patch and "service_place_phrase" not in patch:
            _sync_venue_fields_on_edit(
                intake,
                field="service_place",
                old_place=old_place,
                old_entity=old_entity,
                new_value=str(patch.get("service_place") or ""),
            )
        elif "service_entity" in patch and "service_place_phrase" not in patch:
            _sync_venue_fields_on_edit(
                intake,
                field="service_entity",
                old_place=old_place,
                old_entity=old_entity,
                new_value=str(patch.get("service_entity") or ""),
            )
        if (
            "payment_entity" in patch
            and "addressee" not in patch
            and fold_match_text(str(patch.get("payment_entity") or "")) != fold_match_text(old_payment)
        ):
            intake["addressee"] = ""
            if "recipient_email" not in patch:
                intake["court_email"] = ""
                intake["court_email_key"] = ""

    if args.answers and str(args.answers).strip():
        reviewed = apply_numbered_answers({"intake": intake, "answers": str(args.answers)}, paths)
        updated_intake = copy.deepcopy(reviewed.get("effective_intake") or reviewed.get("intake") or intake)
    else:
        reviewed = review_intake_with_profile_evidence(intake, paths)
        updated_intake = copy.deepcopy(reviewed.get("effective_intake") or intake)

    intake_path.write_text(json.dumps(updated_intake, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "status": "reviewed",
        "intake_path": str(intake_path),
        **_summarize_review(reviewed, updated_intake),
    }


def _normalize_grouping_args(raw_grouping: str) -> tuple[str, bool]:
    cleaned = str(raw_grouping or "individual").strip().lower()
    if cleaned == "packet":
        return "individual", True
    if cleaned in {"shared_visit", "manual_visit"}:
        return "manual_visit", False
    if cleaned in {"individual", "source"}:
        return cleaned, False
    raise IntakeError(f"Unsupported --email-grouping: {raw_grouping}")


def cmd_prepare(args: argparse.Namespace) -> dict[str, Any]:
    paths = build_runtime_paths(args.runtime_root)
    raw_intake_paths = [Path(item).expanduser().resolve() for item in (args.intake or [])]
    if not raw_intake_paths:
        raise IntakeError("At least one --intake JSON path is required.")
    seen_intake_paths: set[Path] = set()
    duplicate_intake_paths: list[str] = []
    for path in raw_intake_paths:
        if path in seen_intake_paths:
            duplicate_intake_paths.append(str(path))
        seen_intake_paths.add(path)
    if duplicate_intake_paths:
        raise IntakeError(
            f"Duplicate --intake path provided in prepare arguments: {', '.join(duplicate_intake_paths)}"
        )
    intake_paths = raw_intake_paths
    intakes = [load_json(path) for path in intake_paths]
    email_grouping, packet_mode = _normalize_grouping_args(args.email_grouping)
    correction_reason = str(args.correction_reason or "").strip()
    duplicate_reason = str(getattr(args, "duplicate_reason", "") or "").strip() or correction_reason
    if bool(args.allow_duplicate) and not duplicate_reason:
        has_duplicate = any(find_duplicate_record(intake, paths.duplicate_index) is not None for intake in intakes)
        if has_duplicate:
            raise IntakeError(
                "Audit reason required when overriding duplicate protection with --allow-duplicate. "
                "Pass --duplicate-reason (or --correction-reason) with a short explanation."
            )

    preflight = preflight_intakes(
        intakes,
        paths,
        allow_duplicate=bool(args.allow_duplicate),
        allow_existing_draft=bool(args.allow_existing_draft),
        correction_reason=correction_reason,
        packet_mode=packet_mode,
        email_grouping=email_grouping,
    )
    if preflight.get("status") != "ready":
        return {
            "status": "blocked",
            "message": str(preflight.get("message") or "Preflight blocked."),
            "blockers": preflight.get("blockers") or [],
            "items": preflight.get("items") or [],
            "draft_only": True,
            "send_allowed": False,
        }

    manifest = prepare_intakes(
        intakes,
        paths,
        render_previews=bool(args.render_previews),
        allow_duplicate=bool(args.allow_duplicate),
        allow_existing_draft=bool(args.allow_existing_draft),
        correction_reason=correction_reason,
        packet_mode=packet_mode,
        email_grouping=email_grouping,
    )

    prepared_review = manifest["prepared_review"]
    verified_items: list[dict[str, Any]] = []
    for intake, item in zip(intakes, manifest["items"]):
        effective_intake, generator_profile, _ = effective_intake_for_profile(intake, paths)
        rendered = build_rendered_request(effective_intake, generator_profile)
        pdf_path = Path(item["pdf"])
        if not pdf_path.is_file():
            raise IntakeError(f"Prepared PDF missing on disk: {pdf_path}")
        pdf_text = normalized_pdf_text(pdf_path)
        if not pdf_text:
            raise IntakeError(f"Prepared PDF has empty extracted text: {pdf_path}")
        if rendered.case_number not in pdf_text:
            raise IntakeError(f"Prepared PDF missing case number {rendered.case_number}")
        if effective_intake.get("claim_interpreting", True):
            missing = verify_pdf_text(pdf_path, effective_intake, rendered)
            if missing:
                raise IntakeError(f"Prepared PDF verification failed: {'; '.join(missing)}")
        verified_items.append(
            {
                "case_number": item["case_number"],
                "service_date": item["service_date"],
                "pdf_path": str(pdf_path.resolve()),
                "pdf_sha256": _sha256_file(pdf_path),
                "draft_payload_path": str(Path(item["draft_payload"]).resolve()),
                "png_previews": item.get("png_previews") or [],
                "recipient": item["recipient"],
                "subject": item["subject"],
                "claim_interpreting": bool(item.get("claim_interpreting", True)),
                "claim_transport": bool(item.get("claim_transport", False)),
            }
        )

    handoff_targets: list[str] = []
    if manifest.get("packet"):
        handoff_targets = [str(manifest["packet"]["draft_payload"])]
    elif manifest.get("email_groups"):
        handoff_targets = [str(group["draft_payload"]) for group in manifest["email_groups"]]
    else:
        handoff_targets = [item["draft_payload_path"] for item in verified_items]

    handoffs: list[dict[str, Any]] = []
    for target_payload in handoff_targets:
        packet = manual_handoff_packet(
            {
                "payload": target_payload,
                "prepared_manifest": prepared_review["manifest"],
                "prepared_review_token": prepared_review["prepared_review_token"],
                "review_fingerprint": prepared_review["review_fingerprint"],
                "correction_reason": correction_reason,
            },
            paths,
        )
        handoffs.append(
            {
                "payload_path": packet["payload_path"],
                "to": packet["to"],
                "subject": packet["subject"],
                "body": packet["body"],
                "attachment_files": packet["attachment_files"],
                "attachment_basenames": packet["attachment_basenames"],
                "attachment_sha256": packet["attachment_sha256"],
                "draft_only": True,
                "send_allowed": False,
            }
        )

    return {
        "status": "prepared",
        "canonical_template_version": CANONICAL_TEMPLATE_VERSION,
        "manifest_path": manifest["manifest"],
        "prepared_review": prepared_review,
        "email_grouping": email_grouping,
        "packet_mode": packet_mode,
        "duplicate_override_reason": duplicate_reason if bool(args.allow_duplicate) else "",
        "items": verified_items,
        "handoffs": handoffs,
        "draft_only": True,
        "send_allowed": False,
    }


def cmd_record_cloud_op(args: argparse.Namespace) -> dict[str, Any]:
    paths = build_runtime_paths(args.runtime_root)
    payload_path = Path(args.payload).expanduser().resolve()
    if not payload_path.is_file():
        raise IntakeError(f"Prepared draft payload not found: {payload_path}")

    manifest: dict[str, Any] | None = None
    if args.manifest:
        manifest = load_json(Path(args.manifest).expanduser().resolve())
    else:
        manifest = _find_manifest_for_payload(paths, payload_path)
    if not isinstance(manifest, dict) or not isinstance(manifest.get("prepared_review"), dict):
        raise IntakeError("Matching prepared manifest with prepared_review tokens was not found.")
    prepared_review = manifest["prepared_review"]
    material = manifest.get("prepared_review_material")
    if not isinstance(material, dict) or not material:
        raise IntakeError("Prepared review manifest is missing prepared_review_material.")

    expected_fp = stable_json_hash(material)
    recorded_fp = str(prepared_review.get("review_fingerprint") or "").strip()
    if not recorded_fp or not hmac.compare_digest(recorded_fp, expected_fp):
        raise IntakeError("Prepared review manifest integrity check failed (review_fingerprint mismatch).")

    resolved_payload_str = str(payload_path)
    allowed_payloads = {
        str(Path(str(item)).expanduser().resolve())
        for item in (prepared_review.get("payload_paths") or [])
        if str(item or "").strip()
    }
    if resolved_payload_str not in allowed_payloads:
        raise IntakeError("Prepared draft payload is not listed in prepared_review payload_paths.")

    targets = [t for t in (material.get("targets") or []) if isinstance(t, dict)]
    matched_target = next(
        (
            t
            for t in targets
            if str(t.get("draft_payload") or "").strip()
            and str(Path(str(t["draft_payload"])).expanduser().resolve()) == resolved_payload_str
        ),
        None,
    )
    if matched_target is None:
        raise IntakeError("Prepared draft payload does not match any target in prepared_review_material.")
    pdf_raw = str(matched_target.get("pdf") or "").strip()
    if pdf_raw:
        pdf_file = Path(pdf_raw).expanduser().resolve()
        if not pdf_file.is_file():
            raise IntakeError(f"Prepared PDF missing for cross-process verification: {pdf_file}")
        expected_pdf_sha = str(matched_target.get("pdf_sha256") or "").strip()
        if expected_pdf_sha and _sha256_file(pdf_file) != expected_pdf_sha:
            raise IntakeError("Prepared PDF SHA-256 mismatch during cross-process verification.")

    payload_sha = _sha256_file(payload_path)
    stage = str(getattr(args, "delivery_stage", "generated") or "generated").strip().lower()
    if stage == "sent" or stage not in {"generated", "drafted", "submitted"}:
        raise IntakeError(f"Forbidden or invalid cloud delivery stage '{stage}'.")
    draft_id = str(args.draft_id or "").strip() or f"cloud-prepared-{payload_sha[:12]}"
    message_id = str(args.message_id or "").strip() or f"cloud-msg-{payload_sha[:12]}"
    notes = str(args.notes or "").strip() or f"Prepared and recorded via LegalPDF Honorários Cloud CLI. Cloud stage: {stage} (unsent)."

    record_result = record_draft(
        {
            "payload": str(payload_path),
            "draft_id": draft_id,
            "message_id": message_id,
            "thread_id": str(args.thread_id or "").strip(),
            "status": "active",
            "notes": notes,
            "gmail_handoff_reviewed": True,
            "prepared_manifest": prepared_review["manifest"],
            "prepared_review_token": prepared_review["prepared_review_token"],
            "review_fingerprint": prepared_review["review_fingerprint"],
        },
        paths,
        require_handoff_reviewed_for_prepared_payload=True,
        _trusted_prepared_recovery=prepared_review,
    )
    payload_obj: dict[str, Any] = {}
    try:
        loaded_p = json.loads(payload_path.read_text(encoding="utf-8"))
        if isinstance(loaded_p, dict):
            payload_obj = loaded_p
    except (OSError, json.JSONDecodeError):
        payload_obj = {}
    create_args_obj = payload_obj.get("gmail_create_draft_args") if isinstance(payload_obj.get("gmail_create_draft_args"), dict) else {}
    payload_subject = str(create_args_obj.get("subject") or payload_obj.get("subject") or "").strip()

    with runtime_lock(paths.draft_log):
        all_dup = read_json_list(paths.duplicate_index)
        all_log = read_json_list(paths.draft_log)
        dup_changed = False
        log_changed = False
        for row in all_dup:
            if isinstance(row, dict) and str(row.get("draft_id") or "").strip() == draft_id:
                if row.get("cloud_delivery_stage") != stage:
                    row["cloud_delivery_stage"] = stage
                    dup_changed = True
        for row in all_log:
            if isinstance(row, dict) and str(row.get("draft_id") or "").strip() == draft_id:
                if row.get("cloud_delivery_stage") != stage:
                    row["cloud_delivery_stage"] = stage
                    log_changed = True
                if payload_subject and not str(row.get("subject") or "").strip():
                    row["subject"] = payload_subject
                    log_changed = True
        if dup_changed:
            atomic_write_json(paths.duplicate_index, all_dup)
        if log_changed:
            atomic_write_json(paths.draft_log, all_log)
        new_dup_entries = [row for row in all_dup if isinstance(row, dict) and str(row.get("draft_id") or "").strip() == draft_id]
        new_log_entries = [row for row in all_log if isinstance(row, dict) and str(row.get("draft_id") or "").strip() == draft_id]
    return {
        "status": "recorded",
        "cloud_delivery_stage": stage,
        "draft_id": draft_id,
        "message_id": message_id,
        "record": record_result,
        "duplicate_index_entries": new_dup_entries,
        "draft_log_entries": new_log_entries,
        "draft_only": True,
        "send_allowed": False,
    }


def _next_strictly_newer_iso(*previous_stamps: Any) -> str:
    floor = datetime.now(timezone.utc)
    for raw in previous_stamps:
        text = str(raw or "").strip()
        if not text:
            continue
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt >= floor:
                floor = dt + timedelta(milliseconds=5)
        except ValueError:
            continue
    return floor.isoformat()


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def cmd_mark_delivery_status(args: argparse.Namespace) -> dict[str, Any]:
    paths = build_runtime_paths(args.runtime_root)
    stage = str(args.stage or "").strip().lower()
    if stage not in {"prepared", "drafted", "submitted", "manual_sent", "verified_sent"}:
        raise IntakeError(
            f"Unsupported delivery stage '{stage}'. Choose prepared, drafted, submitted, manual_sent, or verified_sent."
        )
    user_confirmed_sent = bool(getattr(args, "user_confirmed_sent", False))
    if stage == "manual_sent" and not user_confirmed_sent:
        raise IntakeError(
            "Refusing to mark a fee request as manually sent without explicit --user-confirmed-sent confirmation. "
            "Never infer that an email was sent."
        )
    sent_date = str(getattr(args, "sent_date", "") or "").strip()
    sent_message_id = str(getattr(args, "sent_message_id", "") or "").strip()
    sent_thread_id = str(getattr(args, "sent_thread_id", "") or "").strip()
    sent_at = str(getattr(args, "sent_at", "") or "").strip()
    verification_method = str(getattr(args, "verification_method", "") or "").strip()
    raw_hashes = getattr(args, "sent_attachment_sha256", None) or []
    parsed_hashes: list[str] = []
    for item in raw_hashes:
        for part in str(item or "").split(","):
            cleaned = part.strip().lower()
            if cleaned:
                parsed_hashes.append(cleaned)

    if stage == "manual_sent":
        if sent_date:
            try:
                datetime.strptime(sent_date, "%Y-%m-%d")
            except ValueError as exc:
                raise IntakeError("--sent-date must be in YYYY-MM-DD format.") from exc
        else:
            sent_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    elif stage == "verified_sent":
        if verification_method != "gmail_sent_exact_attachments":
            raise IntakeError(
                "verified_sent requires --verification-method gmail_sent_exact_attachments."
            )
        if not sent_message_id or not sent_thread_id:
            raise IntakeError("verified_sent requires both --sent-message-id and --sent-thread-id.")
        if not sent_at:
            raise IntakeError("verified_sent requires timezone-aware ISO-8601 --sent-at.")
        try:
            sent_at_dt = datetime.fromisoformat(sent_at.replace("Z", "+00:00"))
        except ValueError as exc:
            raise IntakeError("--sent-at must be a valid ISO-8601 timestamp.") from exc
        if sent_at_dt.tzinfo is None:
            raise IntakeError("--sent-at must include timezone information.")
        if sent_date:
            try:
                datetime.strptime(sent_date, "%Y-%m-%d")
            except ValueError as exc:
                raise IntakeError("--sent-date must be in YYYY-MM-DD format.") from exc
        else:
            sent_date = sent_at_dt.astimezone(ZoneInfo("Europe/Lisbon")).date().isoformat()
        if not parsed_hashes or any(not _SHA256_RE.fullmatch(h) for h in parsed_hashes):
            raise IntakeError(
                "verified_sent requires at least one valid 64-character lowercase hex --sent-attachment-sha256."
            )
        parsed_hashes = sorted(parsed_hashes)

    target_draft_id = str(getattr(args, "draft_id", "") or "").strip()
    target_case = normalize_case_number(str(getattr(args, "case_number", "") or "").strip()) if getattr(args, "case_number", "") else ""
    target_date = str(getattr(args, "service_date", "") or "").strip()
    if not target_draft_id and not target_case:
        raise IntakeError("Provide --draft-id or --case-number to identify the recorded fee request.")

    with runtime_lock(paths.draft_log):
        draft_log = read_json_list(paths.draft_log)
        duplicate_index = read_json_list(paths.duplicate_index)

        matches: list[dict[str, Any]] = []
        for row in draft_log:
            if not isinstance(row, dict):
                continue
            if target_draft_id:
                if str(row.get("draft_id") or "").strip() == target_draft_id:
                    matches.append(row)
                continue
            row_cases = {normalize_case_number(str(row.get("case_number") or ""))}
            for child in row.get("underlying_requests") or []:
                if isinstance(child, dict) and child.get("case_number"):
                    row_cases.add(normalize_case_number(str(child.get("case_number") or "")))
            if target_case not in row_cases:
                continue
            if target_date:
                row_dates = {str(row.get("service_date") or "").strip()}
                for child in row.get("underlying_requests") or []:
                    if isinstance(child, dict) and child.get("service_date"):
                        row_dates.add(str(child.get("service_date") or "").strip())
                if target_date not in row_dates:
                    continue
            matches.append(row)

        if not matches:
            raise IntakeError("No matching recorded fee request was found in hydrated history.")
        if len(matches) > 1:
            ids = ", ".join(str(m.get("draft_id") or "") for m in matches)
            raise IntakeError(
                f"Multiple recorded fee requests match ({ids}). Pass --draft-id or --service-date to disambiguate."
            )

        target_log = matches[0]
        draft_id = str(target_log.get("draft_id") or "").strip()
        linked_dups = [row for row in duplicate_index if isinstance(row, dict) and str(row.get("draft_id") or "").strip() == draft_id]
        if not linked_dups:
            raise IntakeError(f"No linked duplicate-index entries found for draft '{draft_id}'.")

        all_records: list[dict[str, Any]] = [target_log, *linked_dups]
        retired_statuses = {
            str(r.get("status") or "active").strip().lower()
            for r in all_records
            if str(r.get("status") or "active").strip().lower() in {"trashed", "superseded", "not_found", "archived"}
        }
        if retired_statuses:
            raise IntakeError(
                f"Cannot update delivery stage for retired draft '{draft_id}' (status={', '.join(sorted(retired_statuses))})."
            )

        any_verified_sent = any(
            str(r.get("verification_method") or "").strip() == "gmail_sent_exact_attachments"
            or str(r.get("cloud_delivery_stage") or "").strip().lower() == "verified_sent"
            for r in all_records
        )
        any_sent = any(str(r.get("status") or "active").strip().lower() == "sent" for r in all_records)
        if any_verified_sent:
            if stage in {"prepared", "drafted", "submitted"}:
                raise IntakeError(
                    f"Fee request '{draft_id}' is already marked sent and cannot be downgraded to '{stage}'."
                )
            if stage == "manual_sent":
                raise IntakeError(
                    f"Fee request '{draft_id}' is already independently verified as sent and cannot be downgraded to 'manual_sent'."
                )
            if stage == "verified_sent":
                existing_msgs = {str(r.get("sent_message_id") or "").strip() for r in all_records if str(r.get("sent_message_id") or "").strip()}
                existing_hashes_sets = {
                    tuple(sorted(str(h or "").strip().lower() for h in (r.get("sent_attachment_sha256") or []) if str(h or "").strip()))
                    for r in all_records
                    if isinstance(r.get("sent_attachment_sha256"), list) and r.get("sent_attachment_sha256")
                }
                if (existing_msgs and existing_msgs != {sent_message_id}) or (
                    existing_hashes_sets and existing_hashes_sets != {tuple(parsed_hashes)}
                ):
                    raise IntakeError(
                        f"Fee request '{draft_id}' already has conflicting verified sent evidence."
                    )
        elif any_sent:
            if stage in {"prepared", "drafted", "submitted"}:
                raise IntakeError(
                    f"Fee request '{draft_id}' is already marked sent and cannot be downgraded to '{stage}'."
                )

        if stage == "verified_sent":
            # Verify caller-supplied --sent-attachment-sha256 against trusted recorded artifact hashes on this draft
            trusted_hashes: set[str] = set()
            for r in all_records:
                direct_sha = str(r.get("pdf_sha256") or "").strip().lower()
                if _SHA256_RE.fullmatch(direct_sha):
                    trusted_hashes.add(direct_sha)
                att_map = r.get("attachment_sha256")
                if isinstance(att_map, dict):
                    for hv in att_map.values():
                        hs = str(hv or "").strip().lower()
                        if _SHA256_RE.fullmatch(hs):
                            trusted_hashes.add(hs)
                for sub_req in r.get("underlying_requests") or []:
                    if isinstance(sub_req, dict):
                        sub_sha = str(sub_req.get("pdf_sha256") or "").strip().lower()
                        if _SHA256_RE.fullmatch(sub_sha):
                            trusted_hashes.add(sub_sha)
            if not trusted_hashes:
                raise IntakeError(
                    f"Cannot mark '{draft_id}' as verified_sent without trusted recorded attachment SHA-256 hashes on the ledger record."
                )
            if not trusted_hashes.issubset(set(parsed_hashes)):
                raise IntakeError(
                    f"Provided --sent-attachment-sha256 does not match recorded PDF SHA-256 hash(es) for draft '{draft_id}'."
                )

        updated_at = _next_strictly_newer_iso(
            target_log.get("updated_at"),
            target_log.get("drafted_at"),
            *(row.get("updated_at") for row in linked_dups),
        )
        custom_notes = str(getattr(args, "notes", "") or "").strip()
        if stage == "manual_sent":
            stage_note = custom_notes or f"Manually sent via Gmail on {sent_date} — explicitly confirmed by user."
            target_log["status"] = "sent"
            target_log["sent_date"] = sent_date
            target_log["draft_lifecycle_status"] = "sent"
            target_log["cloud_delivery_stage"] = "manual_sent"
            target_log["manual_send_confirmed_by_user"] = True
            target_log["verification_method"] = "user_confirmed_manual_gmail_send"
            target_log["notes"] = stage_note
            target_log["updated_at"] = updated_at
            for dup in linked_dups:
                dup["status"] = "sent"
                dup["sent_date"] = sent_date
                dup["draft_lifecycle_status"] = "sent"
                dup["cloud_delivery_stage"] = "manual_sent"
                dup["manual_send_confirmed_by_user"] = True
                dup["verification_method"] = "user_confirmed_manual_gmail_send"
                dup["updated_at"] = updated_at
        elif stage == "verified_sent":
            stage_note = (
                custom_notes
                or f"Independently verified against Gmail Sent ({sent_message_id}) via exact PDF SHA-256 match on {sent_date}."
            )
            verified_fields = {
                "status": "sent",
                "draft_lifecycle_status": "sent",
                "cloud_delivery_stage": "verified_sent",
                "sent_message_id": sent_message_id,
                "sent_thread_id": sent_thread_id,
                "sent_at": sent_at,
                "sent_date": sent_date,
                "sent_verified_at": updated_at,
                "verification_method": "gmail_sent_exact_attachments",
                "sent_attachment_sha256": list(parsed_hashes),
                "manual_send_confirmed_by_user": False,
                "updated_at": updated_at,
            }
            target_log.update(verified_fields)
            target_log["notes"] = stage_note
            for dup in linked_dups:
                dup.update(copy.deepcopy(verified_fields))
        else:
            stage_note = custom_notes or f"Cloud delivery stage updated to '{stage}' (unsent — not yet sent via Gmail)."
            target_log["status"] = "active"
            target_log["cloud_delivery_stage"] = stage
            target_log["manual_send_confirmed_by_user"] = False
            target_log["notes"] = stage_note
            target_log["updated_at"] = updated_at
            for dup in linked_dups:
                dup["status"] = "drafted"
                dup["cloud_delivery_stage"] = stage
                dup["manual_send_confirmed_by_user"] = False
                dup["updated_at"] = updated_at

        atomic_write_json(paths.duplicate_index, duplicate_index)
        atomic_write_json(paths.draft_log, draft_log)

    return {
        "status": "updated",
        "cloud_delivery_stage": stage,
        "user_confirmed_sent": bool(stage == "manual_sent" and user_confirmed_sent),
        "draft_id": draft_id,
        "message_id": str(target_log.get("message_id") or ""),
        "case_number": str(target_log.get("case_number") or ""),
        "service_date": str(target_log.get("service_date") or ""),
        "sent_date": str(target_log.get("sent_date") or ""),
        "sent_message_id": str(target_log.get("sent_message_id") or ""),
        "sent_thread_id": str(target_log.get("sent_thread_id") or ""),
        "sent_at": str(target_log.get("sent_at") or ""),
        "verification_method": str(target_log.get("verification_method") or ""),
        "sent_attachment_sha256": list(target_log.get("sent_attachment_sha256") or []),
        "ledger_status": str(target_log.get("status") or ""),
        "duplicate_index_entries": [copy.deepcopy(row) for row in linked_dups],
        "draft_log_entries": [copy.deepcopy(target_log)],
        "draft_only": True,
        "send_allowed": False,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Headless cloud operational CLI for LegalPDF Honorários.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_status = subparsers.add_parser("status", help="Inspect Honorários runtime status.")
    p_status.add_argument("--runtime-root", required=True, help="Runtime root directory.")

    p_intake = subparsers.add_parser("intake-upload", help="Recover and review an uploaded PDF or photo.")
    p_intake.add_argument("--runtime-root", required=True)
    p_intake.add_argument("--file", required=True, help="Path to PDF or image file.")
    p_intake.add_argument("--kind", default="auto", choices=["auto", "notification_pdf", "photo"])
    p_intake.add_argument("--profile", default="", help="Optional service profile key.")
    p_intake.add_argument("--personal-profile-id", default="", help="Optional personal profile ID.")
    p_intake.add_argument("--allow-ai", default="true", help="true|false (default: true).")
    p_intake.add_argument("--include-evidence", action="store_true", help="Include source_evidence metadata.")

    p_review = subparsers.add_parser("review", help="Re-review an intake JSON with optional answers or field patch.")
    p_review.add_argument("--runtime-root", required=True)
    p_review.add_argument("--intake", required=True, help="Path to intake JSON.")
    p_review.add_argument("--answers", default="", help="Numbered answers text.")
    p_review.add_argument("--patch-json", default="", help="Optional JSON file of field overrides.")

    p_prepare = subparsers.add_parser("prepare", help="Preflight, generate canonical PDF(s), and build draft handoff.")
    p_prepare.add_argument("--runtime-root", required=True)
    p_prepare.add_argument(
        "--intake",
        action="extend",
        nargs="+",
        required=True,
        help="One or more intake JSON paths (space-separated or repeated).",
    )
    p_prepare.add_argument(
        "--email-grouping",
        default="individual",
        choices=["individual", "source", "manual_visit", "shared_visit", "packet"],
    )
    p_prepare.add_argument("--allow-duplicate", action="store_true")
    p_prepare.add_argument("--allow-existing-draft", action="store_true")
    p_prepare.add_argument("--correction-reason", default="")
    p_prepare.add_argument("--duplicate-reason", default="")
    p_prepare.add_argument("--render-previews", action="store_true")

    p_record = subparsers.add_parser("record-cloud-op", help="Record a cloud-prepared fee request in local ledgers.")
    p_record.add_argument("--runtime-root", required=True)
    p_record.add_argument("--payload", required=True, help="Prepared .draft.json path.")
    p_record.add_argument("--manifest", default="", help="Optional prepared manifest JSON path.")
    p_record.add_argument(
        "--delivery-stage",
        default="generated",
        choices=["generated", "drafted", "submitted"],
        help="Non-sent cloud delivery stage (sent is forbidden).",
    )
    p_record.add_argument("--draft-id", default="", help="Optional Gmail draft ID (defaults to cloud-prepared-<hash>).")
    p_record.add_argument("--message-id", default="", help="Optional Gmail message ID.")
    p_record.add_argument("--thread-id", default="", help="Optional Gmail thread ID.")
    p_record.add_argument("--notes", default="")

    p_mark = subparsers.add_parser(
        "mark-delivery-status",
        help="Update an existing recorded fee request between prepared/drafted/submitted, manual_sent, and verified_sent.",
    )
    p_mark.add_argument("--runtime-root", required=True)
    p_mark.add_argument("--draft-id", default="", help="Recorded draft_id to update.")
    p_mark.add_argument("--case-number", default="", help="Recorded case_number to update.")
    p_mark.add_argument("--service-date", default="", help="Optional YYYY-MM-DD service date to disambiguate.")
    p_mark.add_argument(
        "--stage",
        required=True,
        choices=["prepared", "drafted", "submitted", "manual_sent", "verified_sent"],
        help="Explicit delivery stage (manual_sent requires --user-confirmed-sent; verified_sent requires exact Gmail proof).",
    )
    p_mark.add_argument(
        "--user-confirmed-sent",
        action="store_true",
        help="Required ONLY when the user explicitly confirms they manually sent the email through Gmail.",
    )
    p_mark.add_argument("--sent-date", default="", help="Optional YYYY-MM-DD send date.")
    p_mark.add_argument("--sent-message-id", default="", help="Gmail sent message ID (required for verified_sent).")
    p_mark.add_argument("--sent-thread-id", default="", help="Gmail sent thread ID (required for verified_sent).")
    p_mark.add_argument("--sent-at", default="", help="Timezone-aware ISO-8601 send timestamp (required for verified_sent).")
    p_mark.add_argument("--verification-method", default="", help="Must be gmail_sent_exact_attachments for verified_sent.")
    p_mark.add_argument(
        "--sent-attachment-sha256",
        action="append",
        default=[],
        help="SHA-256 hex digest(s) of verified sent attachment(s) (repeatable or comma-separated).",
    )
    p_mark.add_argument("--notes", default="")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            result = cmd_status(args)
        elif args.command == "intake-upload":
            result = cmd_intake_upload(args)
        elif args.command == "review":
            result = cmd_review(args)
        elif args.command == "prepare":
            result = cmd_prepare(args)
        elif args.command == "record-cloud-op":
            result = cmd_record_cloud_op(args)
        elif args.command == "mark-delivery-status":
            result = cmd_mark_delivery_status(args)
        else:
            raise IntakeError(f"Unknown command: {args.command}")
    except (IntakeError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc), "draft_only": True, "send_allowed": False}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
