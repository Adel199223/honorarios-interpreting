"""Headless operational CLI for LegalPDF Honorários in cloud/remote runtimes."""

from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
import json
import mimetypes
import secrets
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.generate_pdf import (
    CANONICAL_TEMPLATE_VERSION,
    IntakeError,
    build_rendered_request,
    load_json,
)
from scripts.prepare_honorarios import normalized_pdf_text, verify_pdf_text

from .ai_recovery import ai_status_payload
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
    intake_paths = [Path(item).expanduser().resolve() for item in args.intake]
    intakes = [load_json(path) for path in intake_paths]
    email_grouping, packet_mode = _normalize_grouping_args(args.email_grouping)
    correction_reason = str(args.correction_reason or "").strip()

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

    before_dup_len = len(read_json_list(paths.duplicate_index))
    before_log_len = len(read_json_list(paths.draft_log))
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
    after_dup = read_json_list(paths.duplicate_index)
    after_log = read_json_list(paths.draft_log)
    new_dup_entries = after_dup[before_dup_len:] if len(after_dup) >= before_dup_len else after_dup
    new_log_entries = after_log[before_log_len:] if len(after_log) >= before_log_len else after_log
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
    p_prepare.add_argument("--intake", nargs="+", required=True, help="One or more intake JSON paths.")
    p_prepare.add_argument(
        "--email-grouping",
        default="individual",
        choices=["individual", "source", "manual_visit", "shared_visit", "packet"],
    )
    p_prepare.add_argument("--allow-duplicate", action="store_true")
    p_prepare.add_argument("--allow-existing-draft", action="store_true")
    p_prepare.add_argument("--correction-reason", default="")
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
        else:
            raise IntakeError(f"Unknown command: {args.command}")
    except (IntakeError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "error": str(exc), "draft_only": True, "send_allowed": False}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
