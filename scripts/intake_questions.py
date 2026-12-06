from __future__ import annotations

import argparse
from datetime import date
import json
import re
import sys
from pathlib import Path
from typing import Any

try:
    from scripts.generate_pdf import ROOT, current_lisbon_date_obj, get_service_date_value, load_json, service_date_conflict, service_date_conflict_is_confirmed
    from scripts.entity_rules import has_pj_host_building, resolve_entities, source_mentions_non_court_service, source_mentions_pj_context
    from scripts.claim_options import ClaimError, validate_claims
    from scripts.source_classification import classify_source_work
except ModuleNotFoundError:
    from generate_pdf import ROOT, current_lisbon_date_obj, get_service_date_value, load_json, service_date_conflict, service_date_conflict_is_confirmed
    from entity_rules import has_pj_host_building, resolve_entities, source_mentions_non_court_service, source_mentions_pj_context
    from claim_options import ClaimError, validate_claims
    from source_classification import classify_source_work


QUESTION_RULES = [
    {
        "field": "case_number",
        "question": "What is the Número de processo exactly as it appears on the document?",
        "answer_hint": "Example: 398/24.5T8BJA",
    },
    {
        "field": "service_date",
        "question": "What date did you provide the in-person interpreting service?",
        "answer_hint": "Use YYYY-MM-DD. If the image metadata date is the service date, give that date.",
        "unless": "effective_service_date_available",
    },
    {
        "field": "service_date_source",
        "question": "The document date and image metadata date conflict. Which service date should I use?",
        "answer_hint": "Answer with the correct date in YYYY-MM-DD, or say metadata/document.",
        "when": "service_date_conflict",
    },
    {
        "field": "payment_entity",
        "question": "Which court, Ministério Público office, or other entity should this request be addressed to for payment?",
        "answer_hint": "Example: Tribunal de Beja.",
        "unless": "payment_entity_inferred",
    },
    {
        "field": "recipient_email",
        "question": "What is the email address for the court that should receive this request?",
        "answer_hint": "Use the verified tribunais.org.pt court address.",
        "when": "photo_recipient_missing",
    },
    {
        "field": "service_place",
        "question": "Which building and city did Polícia Judiciária use for this service?",
        "answer_hint": "Example: Posto da GNR de Ferreira do Alentejo.",
        "when": "pj_host_building_missing",
    },
    {
        "field": "service_entity",
        "question": "Where did you attend in person for this interpreting service?",
        "answer_hint": "Example: Tribunal de Beja, GNR de Cuba, PSP de Moura.",
        "unless": "service_entity_inferred",
    },
    {
        "field": "claim_transport",
        "question": "Should this request include transport expenses from Marmelar?",
        "answer_hint": "Answer yes or no.",
    },
    {
        "field": "transport.destination",
        "question": "What was the transport destination?",
        "answer_hint": "A city name is enough, for example Beja.",
        "when": "claim_transport",
    },
    {
        "field": "transport.km_one_way",
        "question": "How many kilometers is it one way from Marmelar?",
        "answer_hint": "A number is enough, for example 39.",
        "when": "claim_transport",
    },
    {
        "field": "closing_city",
        "question": "What city should appear in the closing line?",
        "answer_hint": "A city name is enough, for example Beja.",
    },
    {
        "field": "closing_date",
        "question": "What date should appear in the closing line of the request?",
        "answer_hint": "Use YYYY-MM-DD.",
    },
]


def _is_strictly_future_iso_date(value: Any) -> bool:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return False
    try:
        return date.fromisoformat(text) > current_lisbon_date_obj()
    except ValueError:
        return False


def get_nested(data: dict[str, Any], field_path: str) -> Any:
    value: Any = data
    for part in field_path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def has_value(data: dict[str, Any], field_path: str) -> bool:
    value = get_nested(data, field_path)
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    return True


def rule_applies(rule: dict[str, str], intake: dict[str, Any]) -> bool:
    if rule['field'] in (intake.get('review_cleared_fields') or []) and not has_value(intake, rule['field']):
        return rule.get('when') != 'claim_transport' or bool(intake.get('claim_transport'))
    unless = rule.get("unless")
    entities = resolve_entities(intake)
    if unless == "effective_service_date_available":
        try:
            eff_date = get_service_date_value(intake)
            if _is_strictly_future_iso_date(eff_date):
                return True
            return False
        except Exception:
            return True
    if unless == "payment_entity_inferred" and entities["payment_entity"]:
        return False
    if unless == "service_entity_inferred":
        photo_defaults = intake.get('photo_defaults_applied') or {}
        if isinstance(photo_defaults, dict) and (photo_defaults.get('service_place') or 'venue_status' in photo_defaults) and not any(
            has_value(intake, field) for field in ('service_place', 'service_entity', 'service_place_phrase')
        ):
            return True
        if source_mentions_pj_context(intake) and not has_pj_host_building(intake):
            return False
        has_explicit_service_entity = (
            has_value(intake, "service_entity")
            or has_value(intake, "service_place")
            or has_value(intake, "service_place_phrase")
        )
        if source_mentions_non_court_service(intake) and not has_explicit_service_entity:
            return True
        if entities["service_entity"]:
            return False
        return False

    condition = rule.get("when")
    if not condition:
        return True
    if condition == "claim_transport":
        return bool(intake.get("claim_transport"))
    if condition == "photo_recipient_missing":
        defaults = intake.get("photo_defaults_applied")
        return isinstance(defaults, dict) and "routing_status" in defaults and not (
            has_value(intake, "recipient_email") or has_value(intake, "court_email") or has_value(intake, "court_email_key")
        )
    if condition == "service_date_conflict":
        return bool(service_date_conflict(intake)) and not service_date_conflict_is_confirmed(intake)
    if condition == "pj_host_building_missing":
        photo_defaults = intake.get('photo_defaults_applied') or {}
        if (isinstance(photo_defaults, dict) and photo_defaults.get('venue_status') == 'missing_noncourt_venue'
                and not has_value(intake, 'service_place')):
            return True
        return source_mentions_pj_context(intake) and not has_pj_host_building(intake)
    return True


def missing_questions(intake: dict[str, Any]) -> list[dict[str, Any]]:
    questions: list[dict[str, Any]] = []
    if classify_source_work(intake) == 'ambiguous_mixed':
        questions.append({'field': 'mixed_notice_scope', 'number': 1,
            'question': 'Does this notice assign a separate in-person interpreting service, or only written translation?',
            'answer_hint': 'Answer interpreting-only to request only the separate in-person service, or translation-only to set this notice aside.'})
    travel_only = intake.get('claim_interpreting', True) is False and intake.get('claim_transport') is True
    try:
        validate_claims(intake)
    except ClaimError:
        questions.append({'field': 'claim_options', 'number': len(questions) + 1,
            'question': 'What should this request claim? It cannot claim neither interpreting nor travel.',
            'answer_hint': 'Choose both, interpreting-only, or travel-only.'})
    photo_defaults = intake.get('photo_defaults_applied') or {}
    city_answer = str(intake.get('photo_capture_city') or '').strip()
    city_binding = str(intake.get('photo_capture_city_source_sha256') or '')
    source_hash = str(intake.get('source_sha256') or '')
    stale_city = bool(city_answer and city_binding != source_hash)
    needs_city = (intake.get('source_kind') == 'photo' and bool(source_hash)
                  and isinstance(photo_defaults, dict)
                  and (stale_city or (photo_defaults.get('routing_status') in {'missing_city', 'ambiguous_city'}
                       and not city_answer
                       and not (has_value(intake, 'payment_entity') and has_value(intake, 'recipient_email')))))
    # One source-bound location answer can resolve the configured court, contact,
    # absent venue and saved distance. Identity/scope questions still come first;
    # sent duplicates are checked before this unrelated location question.
    city_dependents = {'payment_entity', 'recipient_email', 'service_entity',
                       'transport.destination', 'transport.km_one_way'}
    for rule in QUESTION_RULES:
        if needs_city and rule['field'] == 'payment_entity':
            questions.append({'field': 'photo_capture_city', 'number': len(questions) + 1,
                'question': 'In which city was this photo taken?',
                'answer_hint': 'Give the actual capture city, for example Beja. Your saved court/contact and missing-venue defaults will be checked; the available location evidence did not resolve one city.'})
        if needs_city and rule['field'] in city_dependents:
            # Deliberate field clears still require their own explicit answer.
            if rule['field'] not in (intake.get('review_cleared_fields') or []):
                continue
        if not rule_applies(rule, intake):
            continue
        if rule.get("when") == "service_date_conflict":
            date_label = 'document attendance date' if travel_only else 'document service date'
            action = 'attend in person as an interpreter' if travel_only else 'provide the interpreting service'
            questions.append({**rule, "number": len(questions) + 1,
                "question": (
                    f"The {date_label} is {intake.get('service_date')} and the photo capture date is "
                    f"{intake.get('photo_metadata_date')}. On which date did you actually {action}?"
                ),
                "answer_hint": "Give the actual date in YYYY-MM-DD, or answer document or metadata.",
            })
            continue
        if rule.get("when") == "pj_host_building_missing":
            question = {**rule, "number": len(questions) + 1}
            if not source_mentions_pj_context(intake):
                question.update(question='Which building and city did you attend for this service?',
                                answer_hint='Example: Tribunal de Beja or Esquadra da PSP de Moura.')
            questions.append(question)
            continue
        if not has_value(intake, rule["field"]) or (
            rule["field"] == "service_date"
            and _is_strictly_future_iso_date(intake.get("service_date"))
        ):
            question = {**rule, "number": len(questions) + 1}
            source_future_dates = intake.get("future_appointment_dates") or []
            if (
                rule["field"] == "service_date"
                and isinstance(photo_defaults, dict)
                and photo_defaults.get("date_status") == "future_appointment_in_source"
            ):
                future_dates = ", ".join(str(item) for item in (photo_defaults.get("future_appointment_dates") or []))
                capture_day = str(intake.get("photo_metadata_date") or "").strip()
                question.update(
                    question=(
                        f"This photo is a summons for a future appointment ({future_dates}) captured on "
                        f"{capture_day}. On which date did you actually complete the in-person interpreting service?"
                    ),
                    answer_hint=(
                        "Do not draft before the service happens. After it is completed, enter the actual service date in YYYY-MM-DD."
                    ),
                )
            elif (
                rule["field"] == "service_date"
                and (
                    (isinstance(source_future_dates, list) and source_future_dates)
                    or _is_strictly_future_iso_date(intake.get("service_date"))
                )
            ):
                future_dates = ", ".join(
                    str(item) for item in (source_future_dates or [intake.get("service_date")]) if item
                )
                question.update(
                    question=(
                        f"This notice refers to a future interpreting appointment ({future_dates}). "
                        "On which date did you actually complete the in-person interpreting service?"
                    ),
                    answer_hint=(
                        "Do not draft before the service happens. After it is completed, enter the actual completed date in YYYY-MM-DD."
                    ),
                )
            elif travel_only and rule['field'] == 'service_date':
                question.update(question='What date did you attend in person as an interpreter?',
                                answer_hint='Use YYYY-MM-DD. If the image metadata date is the actual attendance date, give that date.')
            questions.append(question)
    return questions


def format_numbered_questions(questions: list[dict[str, Any]]) -> str:
    if not questions:
        return "No missing information questions."
    lines = ["Please answer the missing items by number. Short answers are fine:"]
    for question in questions:
        lines.append(f"{question['number']}. {question['question']} ({question['answer_hint']})")
    return "\n".join(lines)


def parse_numbered_answers(answer_text: str, questions: list[dict[str, Any]]) -> dict[str, str]:
    question_by_number = {int(question["number"]): question for question in questions}
    answers: dict[str, str] = {}
    for line in answer_text.splitlines():
        match = re.match(r"^\s*(\d+)\s*[\).:\-]?\s*(.+?)\s*$", line)
        if not match:
            continue
        number = int(match.group(1))
        answer = match.group(2).strip()
        question = question_by_number.get(number)
        if question and answer:
            answers[question["field"]] = answer
    return answers


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Print numbered missing-information questions for an intake JSON.")
    parser.add_argument("intake", type=Path, help="Path to a partial or complete intake JSON.")
    parser.add_argument("--answers", type=Path, help="Optional text file with numbered answers to map back to fields.")
    args = parser.parse_args(argv)

    try:
        intake = load_json(args.intake)
        questions = missing_questions(intake)
        print(format_numbered_questions(questions))
        if args.answers:
            mapped = parse_numbered_answers(args.answers.read_text(encoding="utf-8"), questions)
            print(json.dumps(mapped, ensure_ascii=False, indent=2))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"Cannot inspect intake: {exc}", file=sys.stderr)
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
