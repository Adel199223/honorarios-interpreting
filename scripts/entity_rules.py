from __future__ import annotations

import re
from typing import Any


ENTITY_TYPES = {"court", "ministerio_publico", "gnr", "psp", "police", "other"}
PJ_CONTEXT_RE = re.compile(r"policia judiciaria|\bpj\b|\bdiretoria\b|\binspetor(?:a)?\b")
HOST_BUILDING_RE = re.compile(
    r"\bposto\b|\bgnr\b|guarda nacional republicana|\besquadra\b|\btribunal\b|"
    r"\bministerio publico\b|\bedificio\b|\binstalac(?:ao|oes)\b|\bunidade\b|"
    r"\bhospital\b|\bgabinete\b|\binstituto\b|medico legal|medico-legal"
)
HOST_LOCALITY_RE = re.compile(
    r"(?:\bde\b|\bem\b|\bno\b|\bna\b|[,\s]-|,)\s+"
    r"(?P<locality>[a-z][a-z' -]{1,70})\s*$"
)
NON_COURT_PLACE_CLUE_RE = re.compile(
    r"\bposto\b|\besquadra\b|\bdestacamento\b|\bhospital\b|\bgabinete\b|"
    r"\binstituto\b|\bgnr\b|\bpsp\b|guarda nacional republicana|\bpolicia\b"
)


def normalize_text(value: str) -> str:
    replacements = str.maketrans(
        {
            "á": "a",
            "à": "a",
            "â": "a",
            "ã": "a",
            "é": "e",
            "ê": "e",
            "í": "i",
            "ó": "o",
            "ô": "o",
            "õ": "o",
            "ú": "u",
            "ç": "c",
            "Á": "a",
            "À": "a",
            "Â": "a",
            "Ã": "a",
            "É": "e",
            "Ê": "e",
            "Í": "i",
            "Ó": "o",
            "Ô": "o",
            "Õ": "o",
            "Ú": "u",
            "Ç": "c",
        }
    )
    return value.translate(replacements).lower()


def classify_entity_type(value: str) -> str:
    normalized = normalize_text(value)
    if re.search(r"\bgnr\b|guarda nacional republicana|posto territorial", normalized):
        return "gnr"
    if re.search(r"\bpsp\b|policia de seguranca publica|esquadra", normalized):
        return "psp"
    if re.search(r"\bpolicia\b|police", normalized):
        return "police"
    if re.search(
        r"ministerio publico|\bdiap\b|departamento de investigacao e acao penal|"
        r"servicos do ministerio publico|procurador(?:ia)?",
        normalized,
    ):
        return "ministerio_publico"
    if re.search(r"\btribunal\b|comarca|juizo", normalized):
        return "court"
    return "other"


def classify_foreground_judicial_entity(
    raw_text: str,
    *,
    service_entity: str = "",
    service_place: str = "",
    ai_type: str = "",
) -> str:
    """Resolve MP/DIAP vs Tribunal Judicial/Juízo using foreground header context without overriding police."""
    cleaned_ai = str(ai_type or "").strip().lower()
    entity_norm = normalize_text(service_entity or "")
    place_norm = normalize_text(service_place or "")
    if cleaned_ai in {"gnr", "psp", "police"} or classify_entity_type(service_entity or "") in {"gnr", "psp", "police"}:
        return cleaned_ai if cleaned_ai in ENTITY_TYPES else classify_entity_type(service_entity or "")

    header_lines: list[str] = []
    for line in str(raw_text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        low_line = normalize_text(stripped)
        if header_lines and re.match(
            r"^(?:assunto|objeto|exmo\.?\s+senhor|auto\s+de\b|despacho\b|notificacao\b|mensagem original|original message)\b",
            low_line,
        ):
            break
        header_lines.append(stripped)
        if len(header_lines) >= 15:
            break
    header_norm = normalize_text("\n".join(header_lines))

    mp_re = re.compile(
        r"ministerio publico|\bdiap\b|departamento de investigacao e acao penal|"
        r"procuradoria(?: da republica| do juizo)?|servicos do ministerio publico"
    )
    judge_court_re = re.compile(
        r"\bjuiz(?:a)? de direito\b|\bjuizo (?:local|central|de competencia generica|"
        r"de instrucao criminal|do trabalho|de familia|civel|criminal)\b|\btribunal do trabalho\b"
    )

    if mp_re.search(entity_norm) or (mp_re.search(place_norm) and not judge_court_re.search(place_norm)):
        return "ministerio_publico"
    if mp_re.search(header_norm) and not judge_court_re.search(entity_norm):
        return "ministerio_publico"
    if judge_court_re.search(entity_norm) or judge_court_re.search(header_norm) or re.search(r"\btribunal\b|\bjuizo\b", header_norm):
        if cleaned_ai in {"", "court", "ministerio_publico", "other"}:
            return "court"
    if cleaned_ai in ENTITY_TYPES:
        return cleaned_ai
    return classify_entity_type(service_entity or raw_text or "")


def is_non_court_service_type(entity_type: str) -> bool:
    return entity_type in {"gnr", "psp", "police", "other"}


def source_mentions_non_court_service(intake: dict[str, Any]) -> bool:
    text = "\n".join(
        str(intake.get(key) or "")
        for key in ("source_text", "notes", "service_entity", "service_place", "service_place_phrase")
    )
    normalized = normalize_text(text)
    return classify_entity_type(normalized) in {"gnr", "psp", "police"} or bool(NON_COURT_PLACE_CLUE_RE.search(normalized))


def source_mentions_pj_context(intake: dict[str, Any]) -> bool:
    text = "\n".join(
        str(intake.get(key) or "")
        for key in ("source_text", "notes", "service_entity", "service_place", "service_place_phrase")
    )
    return bool(PJ_CONTEXT_RE.search(normalize_text(text)))


def has_pj_host_building(intake: dict[str, Any]) -> bool:
    if not source_mentions_pj_context(intake):
        return True

    candidates = [
        str(intake.get("service_place") or ""),
        str(intake.get("service_place_phrase") or ""),
    ]
    for candidate in candidates:
        normalized = normalize_text(candidate).strip(" .,:;")
        if not normalized:
            continue
        if not HOST_BUILDING_RE.search(normalized):
            continue
        locality_match = HOST_LOCALITY_RE.search(normalized)
        if not locality_match:
            continue
        locality = locality_match.group("locality").strip()
        # A saint/building name alone is not a city. Prefer the last explicit
        # locality connector in names such as Hospital do Espírito Santo de Évora.
        locality = re.split(r"\b(?:de|em|no|na)\s+", locality)[-1].strip()
        if locality.startswith(("sao ", "santa ", "santo ")) or locality in {"gnr", "psp", "policia judiciaria", "servico", "interpretacao"}:
            continue
        # Rendering 'Hospital' as 'no Hospital' adds a preposition, not a city.
        # A building-only label in a generated/manual clause must still ask for
        # the physical host locality instead of certifying a complete PJ venue.
        if re.match(r'^(?:hospital|posto|esquadra|gabinete|instituto|edificio|instalacoes?|unidade|diretoria|servicos?)\b', locality):
            continue
        if re.search(r"\b(?:ilegivel|desconhecid[oa]|indefinid[oa])\b|nao (?:legivel|indicado|informado)", locality):
            continue
        if re.fullmatch(r"(policia judiciaria|pj|diretoria(?: do sul)?)", normalized):
            continue
        return True
    return False


def infer_payment_entity(intake: dict[str, Any]) -> str:
    explicit = str(intake.get("payment_entity") or "").strip()
    if explicit:
        return explicit
    addressee = str(intake.get("addressee") or "").strip()
    if addressee:
        return addressee
    return ""


def infer_service_entity(intake: dict[str, Any], payment_entity: str) -> str:
    explicit = str(intake.get("service_entity") or "").strip()
    if explicit:
        return explicit
    legacy_place = str(intake.get("service_place") or "").strip()
    if legacy_place:
        return legacy_place
    if payment_entity and classify_entity_type(payment_entity) in {"court", "ministerio_publico"}:
        return payment_entity
    return ""


def infer_service_entity_type(intake: dict[str, Any], service_entity: str) -> str:
    explicit = str(intake.get("service_entity_type") or "").strip().lower()
    if explicit:
        if explicit not in ENTITY_TYPES:
            return "other"
        return explicit
    return classify_entity_type(service_entity)


def infer_entities_differ(intake: dict[str, Any], payment_entity: str, service_entity: str, service_entity_type: str) -> bool:
    if "entities_differ" in intake:
        return bool(intake["entities_differ"])
    payment_key = normalize_text(payment_entity).strip()
    service_key = normalize_text(service_entity).strip()
    if not payment_key or not service_key:
        return False
    if payment_key == service_key:
        return False
    return is_non_court_service_type(service_entity_type)


def resolve_entities(intake: dict[str, Any]) -> dict[str, Any]:
    payment_entity = infer_payment_entity(intake)
    service_entity = infer_service_entity(intake, payment_entity)
    service_entity_type = infer_service_entity_type(intake, service_entity)
    entities_differ = infer_entities_differ(intake, payment_entity, service_entity, service_entity_type)
    return {
        "payment_entity": payment_entity,
        "service_entity": service_entity,
        "service_entity_type": service_entity_type,
        "entities_differ": entities_differ,
    }


def build_service_place_clause(intake: dict[str, Any], service_entity: str) -> str:
    explicit_phrase = str(intake.get("service_place_phrase") or "").strip()
    if explicit_phrase:
        # OCR sometimes returns only the venue name as a phrase. Complete that
        # location while preserving deliberately written clauses verbatim.
        locations = (str(intake.get('service_place') or '').strip(), service_entity)
        if any(normalize_text(explicit_phrase) == normalize_text(location) for location in locations if location):
            return _location_clause(explicit_phrase)
        return explicit_phrase

    physical_place = str(intake.get("service_place") or "").strip()
    location = physical_place or service_entity
    clause = _location_clause(location)
    if physical_place and normalize_text(physical_place) != normalize_text(service_entity) and source_mentions_pj_context(intake):
        return f"em diligência da Polícia Judiciária realizada {clause}"
    return clause


def _location_clause(location: str) -> str:
    normalized = normalize_text(location).strip()
    if normalized.startswith(("em ", "no ", "na ", "nos ", "nas ")):
        return location
    if normalized.startswith(("esquadra", "procuradoria")):
        return f"na {location}"
    if normalized.startswith(("posto", "tribunal", "ministerio publico", "hospital", "gabinete", "instituto", "edificio")):
        return f"no {location}"
    if normalized.startswith(("gnr", "psp")):
        return f"na {location}"
    return f"em {location}"


_ENGLISH_ADDRESSEE_LEAKAGE_RE = re.compile(
    r"\b(?:office|prosecutor(?:'s)?|courthouse|ministry|police station|district court|magistrate)\b"
)


def english_addressee_leakage_token(text: str) -> str | None:
    """Return an untranslated English institutional noun in `text`, exempting synthetic fixtures."""
    for raw_line in str(text or "").splitlines():
        normalized = normalize_text(raw_line).strip()
        if not normalized:
            continue
        if re.search(r"\b(?:example|fictional)\b", normalized):
            continue
        match = _ENGLISH_ADDRESSEE_LEAKAGE_RE.search(normalized)
        if match:
            return match.group(0)
    return None
