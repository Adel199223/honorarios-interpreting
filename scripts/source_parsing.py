"""Conservative source-role parsing shared by recovery and review helpers."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    from scripts.entity_rules import normalize_text
except ModuleNotFoundError:
    from entity_rules import normalize_text


PORTUGUESE_MONTHS = {name: number for number, name in enumerate(
    ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto",
     "setembro", "outubro", "novembro", "dezembro"), start=1)}
DATE_RE = re.compile(
    r"\b(?:(20\d{2})-(\d{2})-(\d{2})|(\d{1,2})[/-](\d{1,2})[/-](20\d{2})|"
    r"(\d{1,2})\s+de\s+(" + "|".join(PORTUGUESE_MONTHS) + r")\s+de\s+(20\d{2}))\b")
SERVICE_DATE_RE = re.compile(
    r"\b(?:servico(?: de interpretacao)?|interpretacao|diligencia|audiencia|"
    r"service date|interpreting service|provided|prestou|compareceu|"
    r"prestad[oa]|realizad[oa]|efetuad[oa]|decorreu|ocorreu)\b"
)
OTHER_DATE_RE = re.compile(
    r"\b(?:emitid[oa]|emissao|expedid[oa]|assinad[oa]|enviad[oa]|"
    r"data (?:do documento|da notificacao|de fecho)|assinatura|pede deferimento|closing date|issued|"
    r"agendad[oa]|marcad[oa]|designad[oa]|convocad[oa]|comparecer|"
    r"scheduled|appointment|captura|metadados|metadata|fotografia|photo)\b"
)
APPOINTMENT_DATE_RE = re.compile(
    r"\b(?:agendad[oa]|marcad[oa]|designad[oa]|convocad[oa]|comparecer|compareca|"
    r"tera lugar|(?:no\s+)?proximo\s+dia|para\s+o\s+dia|"
    r"realizar(?:\s+(?:a|o|um|uma))?\s+entrevista|entrevista|scheduled|appointment)\b"
)
DOCUMENT_DATE_RE = re.compile(
    r"\b(?:emitid[oa]|emissao|expedid[oa]|assinad[oa]|enviad[oa]|"
    r"data (?:do documento|da notificacao|de fecho)|assinatura|pede deferimento|closing date|issued|"
    r"certificacao|citius|captura|metadados|metadata|fotografia|photo)\b|\bdata\s*:"
)
INTERPRETING_CONTEXT_RE = re.compile(r"\b(?:interprete|interpretacao|interpreting)\b")
CANCELLED_DATE_RE = re.compile(
    r"\b(?:cancelad[oa]|anulad[oa]|adiad[oa]|suspens[oa]|sem efeito|"
    r"nao\s+(?:(?:se|foi|sera)\s+)?(?:realizou|realizad[oa]|ocorreu|decorreu|compareceu)|"
    r"nao\s+(?:deve|devem|devera|deverao)\s+comparecer|dispensad[oa]s?\s+de\s+comparecer)\b"
)
OTHER_ATTENDEE_RE = re.compile(
    r"\b(?:arguid[oa]s?|testemunhas?|ofendid[oa]s?|assistentes?|demandad[oa]s?)\s+"
    r"(?:(?:foi|fica|ficam|foram)\s+(?:notificad[oa]s?|convocad[oa]s?)|"
    r"(?:deve|devem|devera|deverao)\s+comparecer|comparec(?:eu|era|em))\b|"
    r"\bnotifica-se\s+(?:o|a|os|as)\s+(?:arguid[oa]s?|testemunhas?|ofendid[oa]s?)\b"
)
WRAPPED_DATE_LINK_RE = re.compile(r"(?:\b(?:em|no dia|na data|data de|proximo dia|para o dia)\s*|:)\s*$")
PLACE_ANCHOR_RE = re.compile(
    r"\b(?:local(?: da diligencia| do servico| de realizacao)?\s*:|"
    r"servico(?: de interpretacao)?|interpretacao|diligencia|audiencia|"
    r"prestad[oa]|realizad[oa]|efetuad[oa]|decorreu|ocorreu|compareceu\b)"
)
PLACE_PREPOSITION_RE = re.compile(r"\b(?:no|na|nos|nas|em)\s+(?=[a-z])")
PLACE_END_RE = re.compile(
    r",|\b(?:(?:no|na|nos|nas|em)\s+(?:dia|data|ambito|periodo|prazo|processo)\b|"
    r"em\s+(?:20\d{2}-|\d{1,2}/)|as\s+\d|"
    r"processo|nuipc|para\s+|e\s+(?:no|na|em)\s+)"
)
NON_PLACE_START_RE = re.compile(
    r"^(?:(?:no|na|nos|nas|em|o|a|os|as|proprio|propria|mesmo|mesma|presente|presentes|citad[oa]s?|referid[oa]s?|indicad[oa]s?|supramencionad[oa]s?)\s+)*"
    r"(?:dia|dias|data|ambito|periodo|prazo|termos?|autos|processo|procedimento|inquerito|instrucao|julgamento|debate|"
    r"interrogatorio|depoimento|declaracoes|inquiricao|buscas?|exame|pericia|translacao|traducao|"
    r"diligencia|audiencia|pagamento|interpretacao|servico|lingua|portugues|ingles|arabe|"
    r"fls\.?|folhas?|artigo|art\.?|numero|tabela|anex[oa]|norma|lei|decreto|portaria|regulamento|codigo|"
    r"despacho|sentenca|acordao|mandado|notificacao|oficio|cumprimento|sequencia|conformidade|exercicio|"
    r"qualidade|efeito|favor|nome|parte|virtude|consequencia|resposta|execucao|recurso|"
    r"(?:um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove|dez|\d+)\s+(?:dias?|meses?|anos?|horas?|minutos?|palavras?|folhas?|fls\.?))\b"
)
WRAPPED_PLACE_LINK_RE = re.compile(r"\b(?:no|na|nos|nas|em)\s*$")
INSTITUTION_START_RE = re.compile(
    r"^(?:posto|esquadra|hospital|gabinete|instituto|tribunal|juizo|"
    r"ministerio publico|edificio|instalacoes|unidade|centro|gnr|psp)\b"
)


@dataclass(frozen=True)
class ServiceDateEvidence:
    value: str = ""
    candidates: tuple[str, ...] = ()
    warning: str = ""
    future_appointment_dates: tuple[str, ...] = ()

    @property
    def needs_confirmation(self) -> bool:
        return bool((self.candidates or self.future_appointment_dates) and not self.value)


def _current_lisbon_date_iso() -> str:
    try:
        return datetime.now(ZoneInfo("Europe/Lisbon")).date().isoformat()
    except ZoneInfoNotFoundError:
        return date.today().isoformat()


def _date_role(text: str, start: int, end: int, *, notification: bool = False) -> str:
    # Limit labels to this clause, so a document header cannot label a later
    # service date and a service paragraph cannot relabel an issue date.
    left_boundary = max((text.rfind(char, 0, start) for char in "\n;.!?"), default=-1) + 1
    if left_boundary and text[left_boundary - 1] == "\n" and not text[left_boundary:start].strip():
        previous_line_start = text.rfind("\n", 0, left_boundary - 1) + 1
        previous_clause_start = max(
            previous_line_start,
            max((text.rfind(char, previous_line_start, left_boundary - 1) for char in ";.!?"), default=-1) + 1,
        )
        previous_clause = text[previous_clause_start:left_boundary - 1]
        # OCR may wrap "realizado em" or "Data de emissão:" directly before
        # its value. Bridge that unfinished labelled clause, never a blank line,
        # completed sentence, or unrelated header that has no date connector.
        if WRAPPED_DATE_LINK_RE.search(previous_clause) and (
            SERVICE_DATE_RE.search(previous_clause) or OTHER_DATE_RE.search(previous_clause)
            or DOCUMENT_DATE_RE.search(previous_clause) or APPOINTMENT_DATE_RE.search(previous_clause)
        ):
            left_boundary = previous_clause_start
    right_positions = [position for char in "\n;.!?" if (position := text.find(char, end)) >= 0]
    right_boundary = min(right_positions, default=len(text))
    clause = text[left_boundary:right_boundary]
    if CANCELLED_DATE_RE.search(clause):
        return "other"
    if notification:
        # An interpreter mentioned in an unrelated part of the file does not
        # establish whose hearing/attendance a later date describes.
        paragraph_break = text.rfind("\n\n", 0, start)
        paragraph_start = max(paragraph_break + 2 if paragraph_break >= 0 else 0, start - 500)
        context = text[paragraph_start:right_boundary]
        if not INTERPRETING_CONTEXT_RE.search(context) or OTHER_ATTENDEE_RE.search(clause):
            return "other"
    relative_start = start - left_boundary
    relative_end = end - left_boundary
    labels: list[tuple[int, str]] = []
    expressions = ((SERVICE_DATE_RE, "service"), (DOCUMENT_DATE_RE, "other"),
                   (APPOINTMENT_DATE_RE, "appointment" if notification else "other"))
    for expression, role in expressions:
        for match in expression.finditer(clause):
            if match.end() <= relative_start:
                distance = relative_start - match.end()
            elif match.start() >= relative_end:
                distance = match.start() - relative_end + 25
            else:
                continue
            if distance <= 140:
                labels.append((distance, role))
    if not labels:
        return "unknown"
    return min(labels, key=lambda item: (item[0], item[1] != "other"))[1]


def service_date_evidence(
    text: str,
    *,
    source_kind: str = "",
    reference_date: str | None = None,
) -> ServiceDateEvidence:
    normalized = re.sub(
        r"(\b\d{1,2}[/-]\d{1,2}[/-])\s*\n\s*(20\d{2}\b)",
        r"\1\2",
        normalize_text(text or ""),
    )
    notification = source_kind == "notification_pdf"
    ref_date = str(reference_date or "").strip() or _current_lisbon_date_iso()
    found: list[tuple[str, str]] = []
    for match in DATE_RE.finditer(normalized):
        iso_year, iso_month, iso_day, eu_day, eu_month, eu_year, named_day, named_month, named_year = match.groups()
        try:
            value = datetime(int(iso_year or eu_year or named_year),
                             int(iso_month or eu_month or PORTUGUESE_MONTHS.get(named_month, 0)),
                             int(iso_day or eu_day or named_day)).date().isoformat()
        except ValueError:
            continue
        found.append((value, _date_role(normalized, match.start(), match.end(), notification=notification)))
    candidates = tuple(dict.fromkeys(value for value, _role in found))
    past_service = tuple(dict.fromkeys(value for value, role in found if role == "service" and value <= ref_date))
    past_appt = tuple(dict.fromkeys(value for value, role in found if role == "appointment" and value <= ref_date))
    future_dates = tuple(dict.fromkeys(value for value, role in found if role in {"service", "appointment"} and value > ref_date))

    if future_dates and not past_service and not past_appt:
        return ServiceDateEvidence(
            candidates=candidates,
            future_appointment_dates=future_dates,
            warning=(
                f"This document schedules a future interpreting appointment ({', '.join(future_dates)}) after {ref_date}. "
                "Do not prepare a fee request before the service takes place; confirm the actual completed interpreting date afterward."
            ),
        )
    if len(past_service) == 1 and not past_appt:
        return ServiceDateEvidence(value=past_service[0], candidates=candidates, future_appointment_dates=future_dates)
    if not past_service and len(past_appt) == 1 and not future_dates:
        return ServiceDateEvidence(value=past_appt[0], candidates=candidates)
    if len(past_service) + len(past_appt) > 1 or (past_appt and future_dates):
        return ServiceDateEvidence(
            candidates=candidates,
            future_appointment_dates=future_dates,
            warning="Several service or appointment dates appear in the source. Confirm the actual completed interpreting date before PDF creation.",
        )
    if not notification and len(candidates) == 1 and any(role == "unknown" for _value, role in found):
        if candidates[0] > ref_date:
            return ServiceDateEvidence(
                candidates=candidates,
                future_appointment_dates=(candidates[0],),
                warning=(
                    f"The source date ({candidates[0]}) is in the future (after {ref_date}). "
                    "Confirm the actual completed interpreting date once the service takes place."
                ),
            )
        # Preserve the single unlabelled-date case; explicit issue, appointment
        # and capture labels never supply the service date by themselves.
        return ServiceDateEvidence(value=candidates[0], candidates=candidates)
    if candidates:
        if notification:
            return ServiceDateEvidence(candidates=candidates, future_appointment_dates=future_dates, warning=(
                "The notification needs one explicit interpreting appointment or performed-service date. "
                "The document's issue, certification or capture date cannot supply it. Confirm the service date before PDF creation."))
        warning = (
            "The source contains several dates without one clear service date. Confirm the date of the interpreting service before PDF creation."
            if len(candidates) > 1 else
            "The source date is labelled as document, appointment or capture metadata. Confirm the date of the interpreting service before PDF creation."
        )
        return ServiceDateEvidence(candidates=candidates, future_appointment_dates=future_dates, warning=warning)
    return ServiceDateEvidence()


def interpreting_appointment_dates(text: str) -> tuple[str, ...]:
    """Return appointment/summons dates bound to an interpreting context."""
    normalized = re.sub(
        r"(\b\d{1,2}[/-]\d{1,2}[/-])\s*\n\s*(20\d{2}\b)",
        r"\1\2",
        normalize_text(text or ""),
    )
    appointments: list[str] = []
    for match in DATE_RE.finditer(normalized):
        iso_year, iso_month, iso_day, eu_day, eu_month, eu_year, named_day, named_month, named_year = match.groups()
        try:
            value = datetime(
                int(iso_year or eu_year or named_year),
                int(iso_month or eu_month or PORTUGUESE_MONTHS.get(named_month, 0)),
                int(iso_day or eu_day or named_day),
            ).date().isoformat()
        except ValueError:
            continue
        if _date_role(normalized, match.start(), match.end(), notification=True) == "appointment":
            appointments.append(value)
    return tuple(dict.fromkeys(appointments))


def _place_tail(raw_text: str) -> str:
    normalized = normalize_text(raw_text)
    if NON_PLACE_START_RE.search(normalized.strip()):
        return ""
    boundary = PLACE_END_RE.search(normalized)
    candidate = raw_text[:boundary.start() if boundary else len(raw_text)].strip(" :,-")
    normalized_candidate = normalize_text(candidate).strip()
    if (not normalized_candidate
            or NON_PLACE_START_RE.search(normalized_candidate)
            or re.search(r"(?:^|\s)(?:a|ao|de|do|da|dos|das|em|no|na|para|por)$", normalized_candidate)
            or re.search(r"\b(?:fls\.?|folhas?|acima referenciad|tabela\s+[ivx0-9]+|dias?\s+imediatos)\b", normalized_candidate)):
        return ""
    return candidate


def _place_continuation(line: str) -> bool:
    candidate = line.strip()
    date = DATE_RE.match(normalize_text(candidate))
    if date:
        candidate = candidate[date.end():].strip()
        # A wrapped date can itself end with the location preposition; retain
        # the service label so a following named host can complete the clause.
        if not candidate or WRAPPED_PLACE_LINK_RE.fullmatch(normalize_text(candidate)):
            return True
        preposition = PLACE_PREPOSITION_RE.match(normalize_text(candidate))
        if not preposition:
            return False
        candidate = candidate[preposition.end():]
    place = _place_tail(candidate)
    normalized = normalize_text(place)
    if not place or OTHER_DATE_RE.search(normalized) or re.match(r"^(?:documento|oficio|notificacao|destinatario|pagamento|processo)\b", normalized):
        return False
    if INSTITUTION_START_RE.match(normalized):
        return True
    # A short capitalized city/name can complete "em\nSerpa". Sentence/header
    # text with ordinary lower-case words does not become a physical location.
    words = place.rstrip(".").split()
    return 0 < len(words) <= 6 and all(
        word in {"de", "do", "da", "dos", "das", "e"} or word[0].isupper()
        for word in words
    )


def _join_service_place_lines(text: str) -> str:
    lines: list[str] = []
    for line in (text or "").splitlines():
        if lines and line.strip():
            unfinished_clause = re.split(r"[;.!?]", lines[-1])[-1]
            normalized_clause = normalize_text(unfinished_clause)
            if PLACE_ANCHOR_RE.search(normalized_clause) and WRAPPED_PLACE_LINK_RE.search(normalized_clause) and _place_continuation(line):
                lines[-1] += " " + line.strip()
                continue
        lines.append(line)
    return "\n".join(lines)


def explicit_service_places(text: str) -> tuple[str, ...]:
    """Return only locations connected to a service/local label, not headers."""
    places: list[str] = []
    for clause in re.split(r"[\n;.!?]", _join_service_place_lines(text)):
        normalized = normalize_text(clause)
        anchors = list(PLACE_ANCHOR_RE.finditer(normalized))
        if not anchors:
            continue
        for anchor in anchors:
            if anchor.group().rstrip().endswith(":"):
                place = _place_tail(clause[anchor.end():])
                if place:
                    places.append(place)
                continue
            for match in PLACE_PREPOSITION_RE.finditer(normalized, anchor.end()):
                # An issuer's office mentioned before this anchor is excluded.
                place = _place_tail(clause[match.end():])
                if place and len(place) >= 3:
                    places.append(place)
    unique: dict[str, str] = {}
    for place in places:
        unique.setdefault(normalize_text(place).strip(), place)
    return tuple(unique.values())


@dataclass(frozen=True)
class MinisterioPublicoVenueEvidence:
    physical_reference: bool = False
    place: str = ""


def ministerio_publico_venue_evidence(text: str) -> MinisterioPublicoVenueEvidence:
    """Resolve 'these MP premises' only against this source's local heading.

    A comarca issuer alone is not a physical venue. Keep an unresolved premises
    reference so callers cannot replace it with an unrelated court default.
    """
    normalized = normalize_text(text or '')
    premises = re.search(
        r'\b(?:nas\s+instalacoes\s+d(?:estes|esses|os)|(?:compareceu|presente)\s+n(?:estes|esses))\s+servicos\s+do\s+ministerio\s+publico\b',
        normalized,
    )
    if not premises:
        return MinisterioPublicoVenueEvidence()
    header = (text or '')[:premises.start()]
    # Read only the issuer header, before any case/body/forwarding material.
    boundary = re.search(r'\b(?:auto\s+de|processo|referencia|despacho|certidao|notificacao)\b', normalize_text(header))
    if boundary:
        header = header[:boundary.start()]
    header = '\n'.join(header.splitlines()[:24])[:1800]
    if re.search(r'\b(?:tribunal|forwarded|encaminhad[ao]|mensagem original|original message)\b|'
                 r'(?:^|\n)\s*(?:(?:de|from|para|to|assunto|subject|fwd|fw)\s*:|>)', normalize_text(header)):
        return MinisterioPublicoVenueEvidence(physical_reference=True)
    headings = re.findall(r'^\s*(Procuradoria do Ju[ií]zo [^\n]+)', header, re.IGNORECASE | re.MULTILINE)
    # A local court/unit heading needs its own named locality. Do not invent a
    # city from GPS or the general Procuradoria da República da Comarca label.
    places = {normalize_text(value.strip().rstrip('.')): value.strip().rstrip('.') for value in headings
              if re.search(r'\bde\s+[\wÀ-ÿ][\wÀ-ÿ -]*$', value.strip().rstrip('.'), re.IGNORECASE)}
    return MinisterioPublicoVenueEvidence(physical_reference=True,
        place=next(iter(places.values())) if len(places) == 1 else '')
