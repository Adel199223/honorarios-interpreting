from __future__ import annotations

import re
import unicodedata
from typing import Any

_CASE_PREFIX_RE = re.compile(
    r"^(?:(?:autos\s+de\s+)?(?:processo|proc\.?|nuipc|autos)\s*(?:n\.?\s*[º°o]?\s*)?|(?:n\.\s*[º°o]?[:.\-\s]*|n[º°o][:.\-\s]+)(?=\d+\s*/))[:.\-\s]*",
    re.IGNORECASE,
)
_UNICODE_DASHES_RE = re.compile(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]")
_OCR_CHECKDIGIT_COMMA_RE = re.compile(r"^(\d+/\d{2}),(\d[A-Z0-9].*)$")


def normalize_case_number(value: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = _UNICODE_DASHES_RE.sub("-", text).strip()
    while True:
        stripped = _CASE_PREFIX_RE.sub("", text, count=1).strip()
        if stripped == text:
            break
        text = stripped
    text = text.rstrip(".,;:").strip()
    compact = re.sub(r"\s+", "", text).upper()
    compact = _OCR_CHECKDIGIT_COMMA_RE.sub(r"\1.\2", compact)
    match = re.match(r"^0*(\d+)(/.*)$", compact)
    if match:
        return f"{int(match.group(1))}{match.group(2)}"
    return compact


def normalize_period_label(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip()).lower()


def request_identity_key(record: dict[str, Any]) -> tuple[str, str, str]:
    return (
        normalize_case_number(str(record.get("case_number") or "")),
        str(record.get("service_date") or "").strip(),
        normalize_period_label(str(record.get("service_period_label") or "")),
    )


def request_identity_keys_overlap(left: tuple[str, str, str], right: tuple[str, str, str]) -> bool:
    """An unspecified period cannot establish a separate same-day service."""
    return bool(left[0] and left[1] and left[:2] == right[:2]
                and (not left[2] or not right[2] or left[2] == right[2]))


def validate_distinct_request_members(requests: list[dict[str, Any]]) -> None:
    """Reject duplicate or ambiguously overlapping members before side effects."""
    seen: list[tuple[str, str, str]] = []
    for index, row in enumerate(requests, start=1):
        if not isinstance(row, dict) or not all(request_identity_key(row)[:2]):
            raise ValueError('Every grouped request needs a case number and service date.')
        key = request_identity_key(row)
        if any(request_identity_keys_overlap(key, previous) for previous in seen):
            raise ValueError(f'Request {index} overlaps an earlier request for the same case/date. Remove the duplicate or specify distinct service periods for both requests.')
        seen.append(key)
