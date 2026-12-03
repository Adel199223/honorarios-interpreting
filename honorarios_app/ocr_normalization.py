"""Deterministic Portuguese OCR cleanup helpers ported from LegalPDF Translate."""

from __future__ import annotations

import re

_NON_BREAKING_HYPHEN = "\u2011"
_BIDI_CONTROL_RE = re.compile(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]")

_OCR_ART_MARKER_ZERO_RE = re.compile(r"\b([Aa]rts?)\.0(?!(?:\d|[.,]\d|[A-Za-z]))")
_OCR_NUM_MARKER_ZERO_RE = re.compile(r"\b([Nn])\.0(s)?(?=\s|$|[,.;:)\]])")
_OCR_WS = r"(?:[ \t]+|[ \t]*\r?\n[ \t]*)"
_OCR_OPT_WS = r"(?:[ \t]*|[ \t]*\r?\n[ \t]*)"
_OCR_CONNECTOR = rf"(?:(?:,|;)(?:{_OCR_OPT_WS}(?:e|ou)\b)?|/|e\b|ou\b|a\b)"
_OCR_STATUTORY_CHAIN_RE = re.compile(
    rf"\b(?:artigos?|arts?\.?(?:[ \t]*[º°])?){_OCR_WS}"
    rf"\d{{1,4}}(?:\.0|\.?[º°])?(?:-[A-Za-z])?"
    rf"(?:{_OCR_OPT_WS}{_OCR_CONNECTOR}{_OCR_OPT_WS}"
    rf"(?:(?:dos?{_OCR_WS}|das?{_OCR_WS})?(?:artigos?|arts?\.?(?:[ \t]*[º°])?){_OCR_WS})?"
    rf"(?:"
    rf"n\.?\s*[º°0]s?{_OCR_OPT_WS}\d{{1,4}}(?:[ \t]*(?:,|e|ou|a)[ \t]*\d{{1,4}})*"
    rf"|al[íi]neas?{_OCR_WS}[a-z]\)(?:[ \t]*(?:,|e|ou)[ \t]*[a-z]\))*"
    rf"|§{_OCR_OPT_WS}\d{{1,4}}(?:\.0|\.?[º°])?"
    rf"|par[áa]grafo{_OCR_WS}(?:\d{{1,4}}(?:\.0|\.?[º°])?|único)"
    rf"|\d{{1,4}}(?:\.0|\.?[º°])?(?:-[A-Za-z])?"
    rf"))*",
    re.IGNORECASE,
)
_OCR_CHAIN_NUM_DOT_ZERO_RE = re.compile(
    r"(?<![\d/])(\d{1,4})\.0(?!(?:\d|[.,]\d|[A-Za-z]|\s*(?:€|EUR|g/[lL]|mg|kg|km|cm|mm|ml|%|horas?\b|litros?\b|euros?\b|metros?\b|gramas?\b)))"
)
_OCR_JUDICIAL_ORDINAL_NOUN_RE = re.compile(
    r"\b([1-9]\d?)\.0(?=[ \t]+(?:interrogat[óo]rio|ju[íi]zo|juiz|grau|inst[âa]ncia|arguido|arguida|outorgante|dia[ \t]+[úu]til|volume|apenso|par[áa]grafo|suplemento|aditamento)\b)",
    re.IGNORECASE,
)
_CASE_NUMBER_PARTS_RE = re.compile(r"^(\d{1,6}/\d{2}\.\d)([A-Za-z0-9]{2,})$")


def normalize_ocr_portuguese_ordinals(text: str) -> str:
    """Repair Windows/local OCR `º -> 0` corruption strictly in Portuguese legal-ordinal contexts."""
    if not text:
        return text
    cleaned = _OCR_ART_MARKER_ZERO_RE.sub(r"\1.º", text)
    cleaned = _OCR_NUM_MARKER_ZERO_RE.sub(r"\1.º\2", cleaned)
    cleaned = _OCR_STATUTORY_CHAIN_RE.sub(
        lambda m: _OCR_CHAIN_NUM_DOT_ZERO_RE.sub(r"\1.º", m.group(0)),
        cleaned,
    )
    cleaned = _OCR_JUDICIAL_ORDINAL_NOUN_RE.sub(r"\1.º", cleaned)
    return cleaned


def ocr_case_number_key(token: str) -> tuple[str, str] | None:
    """Fold only OCR visual confusions in a case-number court suffix while keeping the numeric prefix exact."""
    clean = _BIDI_CONTROL_RE.sub("", str(token or "")).replace(_NON_BREAKING_HYPHEN, "-")
    clean = " ".join(clean.split())
    match = _CASE_NUMBER_PARTS_RE.fullmatch(clean)
    if not match:
        return None
    prefix, suffix = match.groups()
    folded = suffix.upper()
    # Apply multi-character splits before single-character folding so CL->D is reachable and IJ->U is preserved.
    folded = folded.replace("IJ", "U").replace("RN", "M").replace("VV", "W").replace("CL", "D")
    folded = folded.replace("1", "I").replace("L", "I").replace("|", "I").replace("0", "O")
    return prefix, folded
