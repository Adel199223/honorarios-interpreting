"""Pure source evidence for review; never validates, writes data or calls providers.

The service layer supplies recovered candidate values and its domain-review result.
These helpers explain provenance and attention without deciding whether generation
or draft creation is allowed. Runtime paths and optional providers stay outside
this module.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import re
from typing import Any
import unicodedata

from scripts.request_identity import normalize_case_number
from scripts.source_parsing import explicit_service_places, ministerio_publico_venue_evidence
from .gps_city import _geometry_metadata
from .source_cases import source_case_rows


FIELD_EVIDENCE_LABELS = {
    "profile_key": "Profile",
    "case_number": "Case number",
    "service_date": "Service date",
    "photo_metadata_date": "Metadata date",
    "photo_metadata_city": "Capture city",
    "photo_gps_city": "GPS area city candidate",
    "photo_capture_city": "Capture city used for defaults",
    "photo_gps": "Original photo GPS",
    "recipient_email": "Recipient email",
    "payment_entity": "Payment entity",
    "service_entity": "Service entity",
    "service_entity_type": "Service entity type",
    "source_agency_type": "Derived source agency",
    "confirmed_source_agency": "Source agency (separate from host)",
    "source_venue_header": "Own source heading",
    "service_place": "Service place",
    "service_place_phrase": "Service place phrase",
    "transport_destination": "Transport destination",
    "km_one_way": "Kilometers one way",
}
CONFIRMED_SERVICE_DATE_SOURCES = frozenset({
    "user_confirmed", "user_confirmed_exception", "document_text_user_confirmed", "photo_metadata_user_confirmed",
})


def _user_confirmed_point_reason(value: Any) -> str:
    if not isinstance(value, dict) or not _geometry_metadata(value):
        return ''
    if value.get('source_city_basis') == 'verified_gps':
        return (f" The reusable venue point was previously user-confirmed (radius {value['radius_m']:g} m; "
                f"confirmed {value['confirmation_date']}). Reference links provide location context, "
                'not a surveyed footprint or a confirmation of this new photo.')
    return (f" The area uses a user-confirmed photo-location point (radius {value['radius_m']:g} m; "
            f"confirmed {value['confirmation_date']}), not publicly verified building coordinates. "
            "Cited pages support the postal address separately.")


def _date_text_variants(value: Any) -> list[str]:
    text = str(value or "").strip()
    variants = [text] if text else []
    try:
        parsed = datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return variants
    variants.extend([
        parsed.strftime("%d/%m/%Y"),
        parsed.strftime("%d-%m-%Y"),
    ])
    return variants


def _text_contains_value(text: str, value: Any) -> bool:
    folded_text = fold_match_text(text)
    for variant in _date_text_variants(value):
        if variant and fold_match_text(variant) in folded_text:
            return True
    normalized_case = normalize_case_number(str(value or "")) if "/" in str(value or "") else ""
    if normalized_case and fold_match_text(normalized_case) in folded_text:
        return True
    return False


def _line_excerpt(text: str, value: Any) -> str:
    source = str(text or "")
    if not source.strip() or value in (None, ""):
        return ""
    variants = [str(value)]
    variants.extend(_date_text_variants(value))
    if "/" in str(value):
        variants.append(normalize_case_number(str(value)))
    for line in source.splitlines():
        folded_line = fold_match_text(line)
        if any(variant and fold_match_text(variant) in folded_line for variant in variants):
            return line.strip()[:220]
    return ""


def _field_evidence_entry(
    field: str,
    value: Any,
    *,
    source: str,
    confidence: str,
    status: str = "applied",
    reason: str = "",
    raw_value: Any = "",
    excerpt: str = "",
    conflicts_with: dict[str, Any] | None = None,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "field": field,
        "label": FIELD_EVIDENCE_LABELS.get(field, field.replace("_", " ").title()),
        "value": value,
        "source": source,
        "confidence": confidence,
        "status": status,
        "reason": reason,
    }
    if raw_value not in (None, ""):
        entry["raw_value"] = raw_value
    if excerpt:
        entry["excerpt"] = excerpt
    if conflicts_with:
        entry["conflicts_with"] = conflicts_with
    return entry


def _profile_default(profiles: dict[str, Any], profile_key: str, field: str) -> Any:
    profile = profiles.get(profile_key) if isinstance(profiles, dict) else {}
    defaults = profile.get("defaults") if isinstance(profile, dict) else {}
    if not isinstance(defaults, dict):
        return ""
    if field == "km_one_way":
        transport = defaults.get("transport") if isinstance(defaults.get("transport"), dict) else {}
        return transport.get("km_one_way", "")
    if field == "transport_destination":
        transport = defaults.get("transport") if isinstance(defaults.get("transport"), dict) else {}
        return transport.get("destination", "")
    return defaults.get(field, "")


def _field_from_candidate(candidate: dict[str, Any], field: str) -> Any:
    if field == "km_one_way":
        transport = candidate.get("transport") if isinstance(candidate.get("transport"), dict) else {}
        return transport.get("km_one_way", "")
    if field == "transport_destination":
        transport = candidate.get("transport") if isinstance(candidate.get("transport"), dict) else {}
        return transport.get("destination", "")
    return candidate.get(field, "")


def _ai_field_value(ai_recovery: dict[str, Any], field: str) -> str:
    ai_fields = ai_recovery.get("fields") if isinstance(ai_recovery, dict) else {}
    if not isinstance(ai_fields, dict):
        return ""
    aliases = {
        "case_number": ("raw_case_number", "source_case_number", "case_number"),
        "recipient_email": ("court_email", "recipient_email"),
        "km_one_way": ("km_one_way", "transport_km_one_way", "one_way_km"),
        "transport_destination": ("transport_destination", "destination", "locality", "city"),
        "service_place": ("service_place", "locality"),
        "source_document_timestamp": ("source_document_timestamp", "document_timestamp"),
    }.get(field, (field,))
    for alias in aliases:
        value = str(ai_fields.get(alias) or "").strip()
        if value:
            return value
    return ""


def _values_match(left: Any, right: Any) -> bool:
    if left in (None, "") or right in (None, ""):
        return False
    left_text = str(left).strip()
    right_text = str(right).strip()
    if "/" in left_text and "/" in right_text:
        return normalize_case_number(left_text).casefold() == normalize_case_number(right_text).casefold()
    return fold_match_text(left_text) == fold_match_text(right_text)


def _ai_ocr_source(ai_recovery: dict[str, Any] | None, *, with_photo_metadata: bool = False) -> str:
    provider = str(ai_recovery.get("provider") or "").strip().lower() if isinstance(ai_recovery, dict) else ""
    if provider == "windows_ocr":
        return "windows_ocr_and_photo_metadata" if with_photo_metadata else "windows_ocr"
    is_gemini = provider == "gemini"
    if with_photo_metadata:
        return "gemini_and_photo_metadata" if is_gemini else "openai_and_photo_metadata"
    return "gemini_ocr" if is_gemini else "openai_ocr"


def _ai_source_for_field(
    field: str,
    value: Any,
    raw_visible_text: str,
    metadata_date: str,
    ai_recovery: dict[str, Any] | None = None,
) -> tuple[str, str, str]:
    if field == "service_date" and metadata_date and str(value or "").strip() == metadata_date:
        return _ai_ocr_source(ai_recovery, with_photo_metadata=True), "medium", "AI suggested this service date and it matches the capture date. Agreement does not confirm when the service happened; check the source and confirm the date."
    ocr_source = _ai_ocr_source(ai_recovery)
    if _text_contains_value(raw_visible_text, value):
        return ocr_source, "medium", "AI read this value in its recovered text. That text is from the same AI response, not independent confirmation; check the original source."
    return ocr_source, "low", "AI suggested this value without a matching excerpt in its recovered text. It may be inferred; check and correct it against the original source."


def _independent_source_text(candidate: dict[str, Any], raw_visible_text: str) -> str:
    # Later reviews reparse source_text, which includes AI OCR. A repeated AI
    # claim must not become independent evidence merely by matching a pattern.
    text = str(candidate.get("source_text") or "")
    ai_text = str(raw_visible_text or "").strip()
    return text.replace(ai_text, "").strip() if ai_text else text


def build_field_evidence(
    *,
    candidate: dict[str, Any],
    deterministic_fields: dict[str, Any],
    metadata: dict[str, Any],
    ai_recovery: dict[str, Any],
    profile_decision: dict[str, Any],
    profiles: dict[str, Any],
) -> list[dict[str, Any]]:
    evidence: list[dict[str, Any]] = []
    seen_fields: set[str] = set()
    profile_key = str(profile_decision.get("profile_key") or "").strip()
    profile_mode = str(profile_decision.get("mode") or "").strip()
    profile_source = {
        "auto_applied": "auto_profile",
        "explicit_profile": "explicit_profile",
        "auto_fallback": "fallback_profile",
    }.get(profile_mode, "profile")
    if profile_key:
        evidence.append(_field_evidence_entry(
            "profile_key",
            profile_key,
            source=profile_source,
            confidence=str(profile_decision.get("confidence") or ("high" if profile_mode == "explicit_profile" else "medium")),
            reason=str(profile_decision.get("reason") or profile_decision.get("suggestion_reason") or "Service profile selected for this intake."),
        ))
        seen_fields.add("profile_key")

    raw_visible_text = str(ai_recovery.get("raw_visible_text") or "")
    independent_text = _independent_source_text(candidate, raw_visible_text)
    metadata_date = str(metadata.get("exif_date") or metadata.get("picker_capture_date") or metadata.get("visible_metadata_date") or candidate.get("photo_metadata_date") or "").strip()

    def add(field: str, value: Any, *, source: str, confidence: str, reason: str, raw_value: Any = "", excerpt: str = "") -> None:
        if field in seen_fields or value in (None, ""):
            return
        status = "applied"
        conflicts_with = None
        if field == "service_date" and metadata_date and str(value or "").strip() != metadata_date:
            status = "conflicts_with_metadata"
            conflicts_with = {
                "field": "photo_metadata_date",
                "value": metadata_date,
            }
        evidence.append(_field_evidence_entry(
            field,
            value,
            source=source,
            confidence=confidence,
            status=status,
            reason=reason,
            raw_value=raw_value,
            excerpt=excerpt,
            conflicts_with=conflicts_with,
        ))
        seen_fields.add(field)

    if metadata_date:
        metadata_source = _photo_metadata_date_source(candidate, metadata, ai_recovery)
        ai_metadata = metadata_source in {"openai_ocr", "gemini_ocr"}
        metadata_verified = bool(metadata.get("exif_date") or metadata.get("picker_capture_date") or metadata.get("visible_metadata_date")) and not ai_metadata
        add(
            "photo_metadata_date",
            metadata_date,
            source=metadata_source,
            confidence="high" if metadata_verified else "medium",
            reason=(
                "AI read a possible capture date. Check the original metadata; a capture date does not confirm the service date."
                if ai_metadata
                else "Google Photos creation time was converted using the saved capture timezone. This is an editable timezone assumption, not proof of where the photo was taken."
                if metadata_source == "google_photos_creation_time"
                else "Visible Google Photos metadata supplied a capture date, not confirmation of the service date."
                if metadata_source == "visible_google_photos_metadata"
                else "Image metadata supplied a capture date, not confirmation of the service date."
                if metadata_verified
                else "A capture-date candidate was supplied for review. Check its origin and confirm whether the service happened then."
            ),
        )

    if metadata.get('photo_metadata_city'):
        add('photo_metadata_city', metadata['photo_metadata_city'], source='embedded_location_created', confidence='high',
            reason='The original image explicitly names its creation city in embedded metadata. A shown location or legacy City field is not used as capture location.')
    if metadata.get('gps_coordinates'):
        gps = metadata['gps_coordinates']
        add('photo_gps', f"{gps['latitude']:.6f}, {gps['longitude']:.6f}", source='exif_gps', confidence='high',
            reason='Original camera GPS coordinates. A configured verified local area may supply city evidence, but these coordinates do not establish the service building.')
    gps_match = metadata.get('gps_city_match') or {}
    city_point_reason = ''
    if gps_match.get('status') == 'matched':
        city_point_reason = next((reason for area in gps_match.get('matches', [])
                                  if (reason := _user_confirmed_point_reason(area))), '')
        add('photo_gps_city', gps_match.get('city'), source='verified_gps_area', confidence='medium',
            reason='GPS matched a configured local area. This is derived city evidence, not an embedded city name or proof of the physical service venue. Conflicting city evidence still needs your answer.' + city_point_reason,
            excerpt='; '.join(str(area.get('source_url') or '') for area in gps_match.get('matches', [])))


    confirmation = candidate.get('confirmed_source_location_evidence') or {}
    confirmation_bound = (isinstance(confirmation, dict)
        and confirmation.get('source') == 'previously_confirmed_source_location'
        and confirmation.get('source_kind') == candidate.get('source_kind') == 'photo'
        and confirmation.get('source_sha256') == candidate.get('source_sha256')
        and confirmation.get('case_number') == normalize_case_number(candidate.get('case_number') or '')
        and confirmation.get('service_date') == str(candidate.get('service_date') or '')
        and confirmation.get('source_text_sha256') == hashlib.sha256(str(candidate.get('source_text') or '').encode()).hexdigest())
    if confirmation_bound:
        facts = confirmation.get('fact_groups') or {}
        if isinstance(facts, dict):
            reason = ('Previously confirmed for this exact photo, case and allowed service day. '
                      f"Saved for reuse on {confirmation.get('confirmation_date', '')}; this is not the original answer date. "
                      'These are editable saved answers, not printed or embedded evidence or proof of attendance.')
            remembered = {}
            if facts.get('capture_city') and _values_match(candidate.get('photo_capture_city'), facts['capture_city']):
                remembered['photo_capture_city'] = candidate['photo_capture_city']
            if facts.get('physical_host') and _values_match(candidate.get('service_place'), facts['physical_host']):
                remembered['service_place'] = candidate['service_place']
            route = facts.get('payment_route') or {}
            if isinstance(route, dict):
                for field in ('payment_entity', 'recipient_email'):
                    if route.get(field) and _values_match(candidate.get(field), route[field]):
                        remembered[field] = candidate[field]
            travel = facts.get('travel') or {}
            transport = candidate.get('transport') or {}
            if (isinstance(travel, dict) and travel
                    and candidate.get('personal_profile_id') == travel.get('personal_profile_id')
                    and _values_match(transport.get('origin'), travel.get('origin'))
                    and _values_match(transport.get('destination'), travel.get('destination'))
                    and transport.get('km_one_way') == travel.get('km_one_way')):
                remembered.update(transport_destination=transport['destination'], km_one_way=transport['km_one_way'])
            for field, value in remembered.items():
                add(field, value, source='previously_confirmed_source_location', confidence='high', reason=reason)
            context = confirmation.get('source_agency_context') or {}
            if isinstance(context, dict) and context.get('service_entity_type') == candidate.get('service_entity_type'):
                kind = context.get('service_entity_type')
                aliases = {'gnr': ('Guarda Nacional Republicana', 'GNR'),
                           'police': ('Polícia Judiciária',),
                           'psp': ('Polícia de Segurança Pública', 'PSP'),
                           'ministerio_publico': ('Ministério Público',)}
                names = (str(candidate.get('service_entity') or ''), *aliases.get(kind, ()))
                agency = next((name for name in names if name and _text_contains_value(str(candidate.get('source_text') or ''), name)), '')
                if agency:
                    source = 'document_text' if _text_contains_value(independent_text, agency) else _ai_ocr_source(ai_recovery)
                    add('confirmed_source_agency', agency, source=source, confidence='high' if source == 'document_text' else 'medium',
                        reason='The source identifies the agency. The separately saved host answer does not make this a user-provided agency or change its paying authority.',
                        excerpt=_line_excerpt(str(candidate.get('source_text') or ''), agency))

    if 'source_case_numbers' in candidate and candidate.get('case_number'):
        case = normalize_case_number(candidate['case_number'])
        for text, source, confidence in ((independent_text, 'deterministic_text', 'high'),
                                         (raw_visible_text, _ai_ocr_source(ai_recovery), 'medium')):
            matched = next((row for row in source_case_rows(text, {}) if row['case_number'] == case), None)
            if matched:
                add('case_number', case, source=source, confidence=confidence,
                    raw_value=matched['raw_case_number'], excerpt=_line_excerpt(text, matched['raw_case_number']),
                    reason='This separately reviewed case reference matched the visible source text. Check it against the original photo.' if source == 'deterministic_text' else
                           'AI read this separately reviewed case reference in the photo. Check it against the original image; a repeated pattern is not independent confirmation.')
                break
    station = candidate.get('source_station_place')
    if station and _values_match(candidate.get('service_place'), station):
        for text, source, confidence in ((independent_text, 'document_text', 'high'),
                                         (raw_visible_text, _ai_ocr_source(ai_recovery), 'medium')):
            if _text_contains_value(text, station):
                add('service_place', station, source=source, confidence=confidence,
                    excerpt=_line_excerpt(text, station), reason='The source names this specific police station. Check the venue for this appointment; the city-court fallback was not used.')
                break

    source_location = candidate.get('source_location_evidence') or {}
    location_source_text = str(candidate.get('source_text') or raw_visible_text or '')
    location_defaults = candidate.get('photo_defaults_applied') or {}
    current_capture_city = candidate.get('photo_capture_city') or (
        location_defaults.get('photo_city') if isinstance(location_defaults, dict) else '')
    bound_source_location = (isinstance(source_location, dict) and source_location.get('source') in {'verified_gps_source_venue', 'gnr_capture_city_default'}
            and source_location.get('source_sha256') == candidate.get('source_sha256')
            and source_location.get('source_text_sha256') == hashlib.sha256(location_source_text.encode('utf-8')).hexdigest()
            and _values_match(candidate.get('service_entity'), source_location.get('service_entity'))
            and _values_match(candidate.get('service_entity_type'), source_location.get('service_entity_type'))
            and (not current_capture_city or _values_match(current_capture_city, source_location.get('city')))
            and _values_match(candidate.get('service_place'), source_location.get('service_place')))
    if bound_source_location:
        recurring = source_location.get('source_city_basis') == 'verified_gps'
        heading = source_location.get('source_heading_evidence') or {}
        heading = heading if isinstance(heading, dict) else {}
        heading_excerpts = heading.get('raw_excerpts') if isinstance(heading, dict) else None
        valid_heading = (recurring and heading.get('basis') == 'own_agency_unit_heading'
                         and heading.get('city_basis') == 'verified_gps'
                         and isinstance(heading_excerpts, list) and len(heading_excerpts) == 2
                         and all(isinstance(value, str) and value.strip() and value in location_source_text
                                 for value in heading_excerpts))
        add('service_place', candidate.get('service_place'),
            source='reusable_verified_gps_source_venue' if recurring else source_location['source'], confidence='medium',
            reason=str(source_location.get('reason') or '')
                   + (f" Photo GPS is {source_location.get('distance_m')} m from the verified venue point."
                      if source_location['source'] == 'verified_gps_source_venue' else '')
                   + _user_confirmed_point_reason(source_location),
            excerpt='\n'.join(heading_excerpts) if valid_heading else
                    '; '.join(str(value) for value in source_location.get('matched_source_phrases') or []))
        if valid_heading:
            add('source_venue_header', '\n'.join(heading_excerpts),
                source='document_text' if all(value in independent_text for value in heading_excerpts) else _ai_ocr_source(ai_recovery),
                confidence='high' if all(value in independent_text for value in heading_excerpts) else 'medium',
                reason='These are the actual own agency/unit header excerpts. Current original GPS supplies the city; '
                       'the saved venue association supplies the editable physical host. Neither city nor host is invented as printed text.',
                excerpt='\n'.join(heading_excerpts))
        corroboration = source_location.get('source_agency_corroboration') or {}
        excerpts = corroboration.get('raw_excerpts') if isinstance(corroboration, dict) else None
        if (isinstance(corroboration, dict)
                and corroboration.get('basis') == 'corroborated_procuradoria_heading'
                and corroboration.get('derived_agency_type') == 'ministerio_publico'
                and source_location.get('service_entity_type') == 'ministerio_publico'
                and _values_match(corroboration.get('city'), source_location.get('city'))
                and isinstance(excerpts, list) and len(excerpts) == 2
                and all(isinstance(value, str) and value.strip() and value in location_source_text for value in excerpts)):
            add('source_agency_type', 'ministerio_publico', source='corroborated_source_heading', confidence='medium',
                reason='Ministério Público is a derived agency classification from two matching own-header lines. The full agency name is not claimed as literal source text; the quoted excerpts retain any cropping. This classification alone does not establish the service building or attendance.'
                       + (' The heading excerpts were recovered by AI; local corroboration is not independent confirmation.'
                          if ai_recovery.get('status') == 'ok' and not all(value in independent_text for value in excerpts) else ''),
                excerpt='\n'.join(excerpts))

    court_label = candidate.get('court_label_preference') or {}
    if isinstance(court_label, dict):
        for field, original in (court_label.get('original_fields') or {}).items():
            if field in {'payment_entity', 'service_entity', 'service_place'} and candidate.get(field) == court_label.get('label'):
                add(field, candidate[field], source='saved_court_label', confidence='medium', raw_value=original,
                    reason='Your saved short court label matches this ordinary court and its exact recipient. The original source wording is retained; you can edit this label.')
    photo_defaults = candidate.get("photo_defaults_applied") or {}
    if isinstance(photo_defaults, dict):
        city_source = photo_defaults.get('photo_city_source')
        if city_source in {'verified_gps_area', 'user_confirmed_capture_city'}:
            capture_point_reason = ''
            if city_source == 'verified_gps_area':
                if _values_match(photo_defaults.get('photo_city'), gps_match.get('city')):
                    capture_point_reason = city_point_reason
                if not capture_point_reason and bound_source_location:
                    capture_point_reason = _user_confirmed_point_reason(source_location)
            add('photo_capture_city', photo_defaults.get('photo_city'), source=city_source, confidence='medium' if city_source == 'verified_gps_area' else 'high',
                reason='GPS matched a configured local area; the resulting city is an editable inference, not an embedded city or physical venue.' + capture_point_reason
                if city_source == 'verified_gps_area' else 'You supplied the capture city for this original photo.')
        agency = photo_defaults.get('source_agency_evidence') or {}
        if isinstance(agency, dict):
            excerpt = str(agency.get('evidence_text') or '')
            for field in ('service_entity', 'service_entity_type'):
                if agency.get(field) and _values_match(candidate.get(field), agency[field]):
                    # A local pattern over AI-read text is still AI evidence.
                    source = 'document_text' if excerpt and _text_contains_value(independent_text, excerpt) else _ai_ocr_source(ai_recovery)
                    add(field, agency[field], source=source, confidence='medium', excerpt=excerpt,
                        reason='Recovered from corroborated source letterhead; does not establish physical venue. ' + str(agency.get('reason') or ''))
        for field in ("service_date", "payment_entity", "recipient_email", "service_place"):
            value = photo_defaults.get(field)
            if value and _values_match(candidate.get(field), value) and not (
                field == "service_date" and str(candidate.get("service_date_source") or "") in CONFIRMED_SERVICE_DATE_SOURCES
            ):
                reason = (
                    "Your saved photo-date default uses the capture day as the interpreting day. You can edit an exception."
                    if field == "service_date" else
                    "Your saved missing-venue default uses the capture-city court when the source supplies no service building. You can edit an exception. This is your default, not a venue printed on the document."
                    if field == "service_place" else
                    f"Your saved photo-city default selects the configured court/contact for {photo_defaults.get('photo_city', '')}. This is your default, not a payer stated on the document."
                )
                if field == "service_date" and photo_defaults.get("original_service_date"):
                    reason += f" The source also suggested {photo_defaults['original_service_date']}; the photo default takes priority."
                if field != 'service_date' and photo_defaults.get('photo_city_source') == 'user_confirmed_capture_city':
                    reason += ' You supplied the capture city for this photo; it was not inferred from GPS or printed text.'
                elif field != 'service_date' and photo_defaults.get('photo_city_source') == 'verified_gps_area':
                    reason += ' GPS matched a verified local area to supply the city; the city is derived, not an embedded metadata name.'
                add(field, value, source="photo_default", confidence="medium", reason=reason)

    if str(candidate.get("service_date_source") or "").strip().lower() in CONFIRMED_SERVICE_DATE_SOURCES:
        add("service_date", candidate.get("service_date"), source="user_confirmed", confidence="high", reason="You explicitly supplied or confirmed the service date. Source, conflict and duplicate checks still apply.")

    mp_place = str(candidate.get('source_mp_place') or '')
    if mp_place and _values_match(candidate.get('service_place'), mp_place):
        independent_mp = ministerio_publico_venue_evidence(independent_text).place
        source = 'document_text' if _values_match(independent_mp, mp_place) else _ai_ocr_source(ai_recovery)
        for field in ('service_place', 'service_entity'):
            if _values_match(candidate.get(field), mp_place):
                add(field, mp_place, source=source, confidence='high' if source == 'document_text' else 'medium',
                    reason='The explicit reference to these Ministério Público premises resolves to the same source’s local Procuradoria heading.',
                    excerpt=_line_excerpt(str(candidate.get('source_text') or ''), mp_place))

    deterministic_sources = {
        "case_number": "deterministic_text",
        "service_date": "document_text",
        "recipient_email": "visible_email",
        "service_place": "known_destination",
        "transport_destination": "known_destination",
        "km_one_way": "known_destination",
    }
    deterministic_reasons = {
        "case_number": "A local pattern matched the visible NUIPC/process number.",
        "service_date": "A local date pattern matched the uploaded source text.",
        "recipient_email": "A local email pattern matched the uploaded source text.",
        "service_place": "A known destination matched the uploaded source text.",
        "transport_destination": "A known destination matched the uploaded source text.",
        "km_one_way": "A known destination supplied the stored one-way distance.",
    }
    for field in ("case_number", "service_date", "recipient_email", "service_place", "transport_destination", "km_one_way"):
        value = _field_from_candidate(candidate, field)
        deterministic_value = deterministic_fields.get(field)
        if field in {"transport_destination", "km_one_way"}:
            deterministic_value = deterministic_fields.get(field)
        if deterministic_value not in (None, "") and _values_match(value, deterministic_value):
            ai_value = _ai_field_value(ai_recovery, field)
            if ai_recovery.get("status") == "ok" and not _text_contains_value(independent_text, deterministic_value):
                if _text_contains_value(raw_visible_text, deterministic_value):
                    source, confidence, reason = _ai_source_for_field(field, value, raw_visible_text, metadata_date, ai_recovery)
                    add(field, value, source=source, confidence=confidence, reason=reason, excerpt=_line_excerpt(raw_visible_text, deterministic_value))
                    continue
                if ai_value and _values_match(value, normalize_case_number(ai_value) if field == "case_number" else ai_value):
                    continue
            source = deterministic_sources[field]
            reason = deterministic_reasons[field]
            if field == "service_date" and metadata_date and str(value or "").strip() == metadata_date:
                source = "document_text_and_photo_metadata"
            if field == "service_place" and any(_values_match(value, place) for place in explicit_service_places(independent_text)):
                source = "document_text"
                reason = "A local pattern identified this physical service place in the source text. Check the building and city before preparing."
            add(
                field,
                value,
                source=source,
                confidence="medium" if source == "known_destination" else "high",
                reason=reason,
                raw_value=deterministic_fields.get("raw_case_number", "") if field == "case_number" else "",
                excerpt=_line_excerpt(str(candidate.get("source_text") or ""), deterministic_value),
            )

    ai_status = str(ai_recovery.get("status") or "")
    if ai_status == "ok":
        for field in (
            "case_number",
            "service_date",
            "recipient_email",
            "payment_entity",
            "service_entity",
            "service_entity_type",
            "service_place",
            "service_place_phrase",
            "transport_destination",
            "km_one_way",
        ):
            value = _field_from_candidate(candidate, field)
            ai_value = _ai_field_value(ai_recovery, field)
            if ai_value and _values_match(value, normalize_case_number(ai_value) if field == "case_number" else ai_value):
                source, confidence, reason = _ai_source_for_field(field, value, raw_visible_text, metadata_date, ai_recovery)
                add(
                    field,
                    value,
                    source=source,
                    confidence=confidence,
                    reason=reason,
                    raw_value=ai_value if field == "case_number" else "",
                    excerpt=_line_excerpt(raw_visible_text, ai_value),
                )

    for field in (
        "payment_entity",
        "recipient_email",
        "service_entity",
        "service_entity_type",
        "service_place",
        "service_place_phrase",
        "transport_destination",
        "km_one_way",
    ):
        value = _field_from_candidate(candidate, field)
        default_value = _profile_default(profiles, profile_key, field)
        if default_value not in (None, "") and _values_match(value, default_value):
            add(
                field,
                value,
                source="service_profile",
                confidence="low" if profile_source == "fallback_profile" else "medium",
                reason=f"Service profile {profile_key} supplied this default. A recurring profile does not confirm this source; check the value before preparing.",
            )

    return evidence


def build_profile_evidence(profile_decision: dict[str, Any]) -> dict[str, Any]:
    signals = [
        {
            "text": str(signal),
            "source": "source_text_or_openai_ocr",
        }
        for signal in profile_decision.get("signals", [])
        if str(signal).strip()
    ]
    return {
        "mode": profile_decision.get("mode", ""),
        "profile_key": profile_decision.get("profile_key", ""),
        "suggested_profile_key": profile_decision.get("suggested_profile_key", ""),
        "confidence": profile_decision.get("confidence", ""),
        "reason": profile_decision.get("reason", ""),
        "suggestion_reason": profile_decision.get("suggestion_reason", ""),
        "auto_applied": bool(profile_decision.get("auto_applied")),
        "signals": signals,
    }


def _attention_flag(code: str, severity: str, title: str, detail: str) -> dict[str, Any]:
    return {
        "code": code,
        "severity": severity,
        "title": title,
        "detail": detail,
    }


def _friendly_photo_metadata_detail(candidate: dict[str, Any], ai_recovery: dict[str, Any]) -> str:
    metadata_date = str(candidate.get("photo_metadata_date") or "").strip()
    if not metadata_date or str(candidate.get("service_date") or "").strip():
        return ""
    try:
        parsed = datetime.strptime(metadata_date, "%Y-%m-%d")
        date_label = f"{parsed.strftime('%B')} {parsed.day}"
    except ValueError:
        date_label = metadata_date
    fields = ai_recovery.get("fields") if isinstance(ai_recovery, dict) else {}
    locality = ""
    if isinstance(fields, dict):
        locality = str(fields.get("locality") or fields.get("service_place") or "").strip()
    if not locality:
        locality = str(candidate.get("service_place") or "").strip()
    place_text = f" in {locality}" if locality else ""
    return f"Photo metadata appears to be {date_label}{place_text}. Confirm whether this was the service date."


def build_source_attention(
    *,
    candidate: dict[str, Any],
    review: dict[str, Any],
    ai_recovery: dict[str, Any],
    profile_decision: dict[str, Any],
    profile_proposal: dict[str, Any],
    field_evidence: list[dict[str, Any]],
    warnings: list[str],
) -> dict[str, Any]:
    flags: list[dict[str, Any]] = []
    review_status = str(review.get("status") or "").strip()
    source_history = review.get('source_history_identity')
    if isinstance(source_history, dict):
        flags.append(_attention_flag(
            'source_history_identity', 'review' if review.get('source_history_separate_service_confirmed') else 'blocked', 'Source service identity — history check only',
            f"The completed fee source identifies {source_history.get('case_number', '')} on {source_history.get('service_date', '')}. " +
            ('You confirmed the edited identity is a separate service; normal review and history checks still apply.'
             if review.get('source_history_separate_service_confirmed') else
             'Matching saved history blocks another request; the intake date and work-scope choice are unchanged.'),
        ))

    if review_status == "set_aside":
        flags.append(_attention_flag(
            "translation_set_aside",
            "blocked",
            "Translation or word-count source",
            "This source was set aside before questions or PDF generation.",
        ))
    elif review_status == "needs_info":
        question_count = len(review.get("questions") or [])
        flags.append(_attention_flag(
            "missing_required_info",
            "blocked",
            "Missing required information",
            f"{question_count} numbered question{'s' if question_count != 1 else ''} must be answered before generation.",
        ))
    elif review_status == "excluded":
        flags.append(_attention_flag(
            "request_excluded", "blocked",
            "Already handled — confirmed by you" if review.get("exclusion", {}).get("kind") == "user_confirmed_done" else "Excluded by your saved decision",
            str(review.get("message") or "Your saved decision excludes this request from preparation."),
        ))
    elif review_status == "duplicate":
        flags.append(_attention_flag(
            "duplicate_request",
            "blocked",
            "Possible duplicate",
            "A drafted or sent request already matches this case/date/period.",
        ))
    elif review_status == "active_draft":
        flags.append(_attention_flag(
            "active_draft",
            "blocked",
            "Active draft exists",
            "Use correction mode only if this is an intentional replacement.",
        ))
    elif review_status == "error":
        flags.append(_attention_flag(
            "review_error",
            "blocked",
            "Review error",
            str(review.get("message") or "The intake could not be reviewed safely."),
        ))

    metadata_detail = _friendly_photo_metadata_detail(candidate, ai_recovery)
    if metadata_detail:
        flags.append(_attention_flag(
            "photo_metadata_needs_confirmation",
            "review",
            "Confirm photo date",
            metadata_detail,
        ))

    date_conflicts = [item for item in field_evidence if str(item.get("status") or "") == "conflicts_with_metadata"]
    if date_conflicts:
        service_date = str(candidate.get("service_date") or "").strip()
        confirmed = (
            service_date
            and str(candidate.get("service_date_source") or "").strip().lower() in CONFIRMED_SERVICE_DATE_SOURCES
            and all(str(item.get("value") or "").strip() == service_date for item in date_conflicts)
        )
        if confirmed:
            capture_date = str(candidate.get("photo_metadata_date") or date_conflicts[0].get("conflicts_with", {}).get("value") or "").strip()
            flags.append(_attention_flag(
                "date_conflict_resolved", "info", "Service date choice confirmed",
                f"You confirmed {service_date} as the service date. The photo date {capture_date} remains capture evidence; no further date answer is needed for this difference.",
            ))
        else:
            flags.append(_attention_flag(
                "date_conflict", "blocked", "Date conflict",
                "The recovered service date conflicts with image metadata and needs confirmation.",
            ))

    cleaned_warnings = [str(item).strip() for item in warnings if str(item).strip()]
    if cleaned_warnings:
        flags.append(_attention_flag(
            "source_warnings",
            "review",
            "Inspect source quality",
            "; ".join(cleaned_warnings[:3]),
        ))

    combined_notice_text = fold_match_text(
        f"{candidate.get('source_text') or ''}\n{ai_recovery.get('raw_visible_text') or ''}"
    )
    if combined_notice_text and re.search(
        r"\b(?:foi\s+emitida\s+a\s+nota\s+de\s+honorarios|nota\s+de\s+honorarios\b[^\n.]{0,60}\bemitida)\b",
        combined_notice_text,
    ):
        flags.append(_attention_flag(
            "already_issued_fee_note",
            "review",
            "Existing fee note notice",
            "This notice appears to report an already-issued fee note or reimbursement rather than a new claimable interpreting attendance. Confirm before creating a duplicate request.",
        ))

    ai_status = str(ai_recovery.get("status") or "").strip()
    if ai_status in {"failed", "unavailable"}:
        flags.append(_attention_flag(
            "ai_recovery_issue",
            "review",
            "AI recovery issue",
            str(ai_recovery.get("reason") or "AI recovery did not produce usable evidence."),
        ))
    elif ai_status == "ok":
        missing_ai_fields = {str(field) for field in ai_recovery.get("missing_fields", [])}
        critical_missing: list[str] = []
        critical_map = {
            "case_number": "case_number",
            "service_date": "service_date",
            "payment_entity": "payment_entity",
            "court_email": "recipient_email",
            "service_place": "service_place",
        }
        for ai_field, intake_field in critical_map.items():
            if intake_field == "service_date" and metadata_detail:
                continue
            if ai_field in missing_ai_fields and not str(candidate.get(intake_field) or "").strip():
                critical_missing.append(intake_field)
        if critical_missing:
            flags.append(_attention_flag(
                "ai_missing_critical_fields",
                "review",
                "AI missed critical fields",
                "Still missing from the candidate: " + ", ".join(critical_missing),
            ))
        if isinstance(ai_recovery, dict) and ai_recovery.get("fallback_used"):
            fb_provider = str(ai_recovery.get("provider") or "fallback")
            fb_model = str(ai_recovery.get("model") or fb_provider)
            flags.append(_attention_flag(
                "ocr_fallback_used",
                "review",
                "OCR fallback recovered text",
                f"Recovered via {fb_model} ({fb_provider}). Verify extracted case, date, and court details carefully.",
            ))

    decisions_info = ai_recovery.get("decisions") if isinstance(ai_recovery, dict) else None
    if isinstance(decisions_info, dict):
        for decision_flag in decisions_info.get("flags") or []:
            if isinstance(decision_flag, dict) and decision_flag.get("code") and decision_flag.get("title"):
                flags.append(_attention_flag(
                    f"gemini_decision_{decision_flag['code']}",
                    "review",
                    str(decision_flag["title"]),
                    str(decision_flag.get("detail") or ""),
                ))

    if str(profile_decision.get("mode") or "") == "auto_fallback":
        flags.append(_attention_flag(
            "profile_fallback",
            "review",
            "Review service profile fallback",
            str(profile_decision.get("reason") or "Auto-detect did not find a high-confidence service profile."),
        ))

    if str(profile_proposal.get("status") or "") not in {"", "not_needed"}:
        flags.append(_attention_flag(
            "profile_proposal",
            "review",
            "Reusable profile proposal",
            "A new recurring pattern can be previewed in the guarded profile editor.",
        ))

    status = "ready"
    if any(flag["severity"] == "blocked" for flag in flags):
        status = "blocked"
    elif any(flag["severity"] == "review" for flag in flags):
        status = "review"

    return {
        "status": status,
        "flag_count": len(flags),
        "flags": flags,
    }


def combine_text_parts(*parts: str) -> str:
    seen: set[str] = set()
    output: list[str] = []
    for part in parts:
        cleaned = str(part or "").strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        output.append(cleaned)
    return "\n\n".join(output)


def fold_match_text(value: Any) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(ch for ch in normalized if not unicodedata.combining(ch))


def _photo_metadata_date_source(candidate: dict[str, Any], metadata: dict[str, Any], ai_recovery: dict[str, Any]) -> str:
    metadata_date = str(metadata.get("exif_date") or metadata.get("picker_capture_date") or metadata.get("visible_metadata_date") or candidate.get("photo_metadata_date") or "").strip()
    if not metadata_date:
        return "image_metadata"
    if str(metadata.get("exif_date") or "").strip() == metadata_date:
        return "image_metadata"
    if str(metadata.get('picker_capture_date') or '').strip() == metadata_date:
        return 'google_photos_creation_time'
    if _ai_field_value(ai_recovery, "photo_metadata_date") == metadata_date:
        return _ai_ocr_source(ai_recovery)
    if str(metadata.get("visible_metadata_date") or "").strip() == metadata_date:
        return "visible_google_photos_metadata"
    return "image_metadata"
