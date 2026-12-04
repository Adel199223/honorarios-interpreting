/**
 * Pure presentation helpers for Gmail auth recovery, AI/OCR status + cost summaries,
 * and compact prepared draft previews. Safe to run in both browser and Node tests.
 */

export function deriveGmailRecoveryBanner(gmailStatus) {
  const data = gmailStatus && typeof gmailStatus === "object" ? gmailStatus : {};
  const authState = String(data.auth_state || "").trim().toLowerCase();
  const reconnectRecommended = Boolean(data.reconnect_recommended);
  const reauthorizationRequired = Boolean(data.reauthorization_required);
  const configured = Boolean(data.configured);
  const connected = Boolean(data.connected);
  const message = String(data.message || "").trim();

  if (connected && !reauthorizationRequired && !reconnectRecommended && (authState === "ready" || !authState)) {
    return { visible: false, severity: "ready", title: "", message: "", showReconnect: false, showVerify: false };
  }

  if (authState === "expired" || reauthorizationRequired || reconnectRecommended) {
    return {
      visible: true,
      severity: "warn",
      title: "Gmail authorization needs reconnection",
      message:
        message ||
        "Stored Gmail OAuth credentials expired or were revoked. Reconnect Gmail or continue in Manual Draft Handoff mode.",
      showReconnect: configured,
      showVerify: configured,
    };
  }

  if (authState === "degraded") {
    return {
      visible: true,
      severity: "info",
      title: "Gmail verification degraded",
      message:
        message ||
        "Gmail verification could not reach Google right now; existing credentials are preserved.",
      showReconnect: configured,
      showVerify: configured,
    };
  }

  return { visible: false, severity: "info", title: "", message: "", showReconnect: false, showVerify: false };
}

export function formatAiStatusPresentation(aiStatus) {
  const data = aiStatus && typeof aiStatus === "object" ? aiStatus : {};
  const configured = Boolean(data.configured);
  const keyConfigured = Boolean(data.key_configured);
  const packageAvailable = data.package_available !== false;
  const provider = String(data.provider || "gemini").trim().toLowerCase();
  const model = String(data.model || "").trim();
  const thinking = String(data.thinking_level || "").trim();
  const effort = String(data.reasoning_effort || "").trim();
  const keySource = String(data.key_source || "").trim();
  const decisionsEnabled = Boolean(data.decisions_enabled);
  const decisionsModel = String(data.decisions_model || "").trim();
  const localFallback = Boolean(data.local_ocr_fallback_enabled ?? true);
  const windowsOcr = Boolean(data.windows_ocr_available);
  const fallbackLabel = localFallback
    ? windowsOcr
      ? " + Windows OCR fallback ready"
      : " + local fallback enabled"
    : "";

  if (!configured && keyConfigured && !packageAvailable) {
    return {
      pillText: "install needed",
      pillTone: "blocked",
      summary: "An OpenAI key is configured, but the openai Python package is not installed in this environment.",
    };
  }

  if (!configured) {
    if (provider === "openai") {
      return {
        pillText: windowsOcr ? "local ocr" : "key missing",
        pillTone: windowsOcr ? "info" : "blocked",
        summary: windowsOcr
          ? "Set OPENAI_API_KEY or config/ai.local.json for OpenAI OCR, or rely on local Windows OCR fallback and manual entry."
          : "Set OPENAI_API_KEY or config/ai.local.json to enable OCR/autofill. The key is never shown here.",
      };
    }
    return {
      pillText: windowsOcr ? "local ocr" : "key missing",
      pillTone: windowsOcr ? "info" : "blocked",
      summary: windowsOcr
        ? "No cloud AI key configured. Local Windows OCR (pt-PT) fallback and manual entry remain ready; configure GEMINI_API_KEY for Gemini 3.8 Flash (low)."
        : "Set GEMINI_API_KEY (or config/ai.local.json) for Gemini 3.8 Flash (low) + Decisions API, or OPENAI_API_KEY for fallback. Keys are never shown here.",
    };
  }

  if (provider === "gemini") {
    const thinkingPart = thinking ? `, ${thinking} thinking` : "";
    const decisionsPart = decisionsEnabled && decisionsModel ? ` + ${decisionsModel}` : "";
    return {
      pillText: "ready",
      pillTone: "ready",
      summary: `Gemini recovery (${model || "gemini-3.8-flash"}${thinkingPart}${decisionsPart}${fallbackLabel}) is available through ${keySource || "configured key"}.`,
    };
  }

  const effortPart = effort ? `, ${effort} effort` : "";
  return {
    pillText: "ready",
    pillTone: "ready",
    summary: `OpenAI recovery (${model || "default model"}${effortPart}${fallbackLabel}) is available through ${keySource || "configured key"}.`,
  };
}

export function formatAiOcrHelperHint(aiStatus) {
  const data = aiStatus && typeof aiStatus === "object" ? aiStatus : {};
  const provider = String(data.provider || "gemini").trim().toLowerCase();
  const model = String(data.model || "").trim();
  const thinking = String(data.thinking_level || "").trim();
  const effort = String(data.reasoning_effort || "").trim();
  const decisionsEnabled = Boolean(data.decisions_enabled);
  const localFallback = Boolean(data.local_ocr_fallback_enabled ?? true);

  let engineLabel = "Gemini 3.8 Flash / Decisions API or OpenAI fallback";
  if (provider === "openai") {
    const detail = effort ? ` [${effort}]` : "";
    engineLabel = model ? `OpenAI ${model}${detail}` : "OpenAI";
    if (localFallback) {
      engineLabel += " + Windows OCR fallback";
    }
  } else if (model) {
    const detail = thinking ? ` [${thinking}]` : "";
    const decisionsPart = decisionsEnabled ? " / Decisions API" : "";
    const fallbackPart = localFallback ? " + Windows OCR fallback" : "";
    engineLabel = `${model}${detail}${decisionsPart}${fallbackPart}`;
  }
  return `When enabled, AI OCR (${engineLabel}) reads the source to suggest details. Check its suggestions before creating the PDF.`;
}

export function formatDecisionsTriageSummary(aiRecovery) {
  const data = aiRecovery && typeof aiRecovery === "object" ? aiRecovery : null;
  if (!data || !data.decisions || typeof data.decisions !== "object") return "";
  const decisions = data.decisions;
  const answers = decisions.answers && typeof decisions.answers === "object" ? decisions.answers : {};
  const flags = Array.isArray(decisions.flags) ? decisions.flags : [];
  const parts = [];
  if (answers.work_type?.choice) parts.push(`work=${answers.work_type.choice}`);
  if (answers.date_evidence_status?.choice) parts.push(`date=${answers.date_evidence_status.choice}`);
  if (answers.service_entity_type?.choice) parts.push(`entity=${answers.service_entity_type.choice}`);
  if (typeof answers.is_already_handled_police_fee_form?.noul === "number") {
    parts.push(`police_form=${answers.is_already_handled_police_fee_form.noul.toFixed(2)}`);
  }
  if (typeof answers.is_psp_pac_procedure?.noul === "number") {
    parts.push(`psp_pac=${answers.is_psp_pac_procedure.noul.toFixed(2)}`);
  }
  if (typeof answers.is_translation_payment_order?.noul === "number") {
    parts.push(`translation_order=${answers.is_translation_payment_order.noul.toFixed(2)}`);
  }
  if (typeof answers.has_multiple_distinct_cases?.noul === "number") {
    parts.push(`multi_case=${answers.has_multiple_distinct_cases.noul.toFixed(2)}`);
  }
  if (typeof answers.source_legibility?.score === "number") {
    parts.push(`legibility=${answers.source_legibility.score.toFixed(2)}/2`);
  }
  const status = String(decisions.status || "unknown").trim();
  const flagSummary = flags.length ? ` · flags: ${flags.map((flag) => flag.title || flag.code).join("; ")}` : "";
  return `${status}${parts.length ? ` · ${parts.join(", ")}` : ""}${flagSummary}`;
}

export function formatAiUsageCostLine(aiRecovery) {
  const data = aiRecovery && typeof aiRecovery === "object" ? aiRecovery : null;
  if (!data) return "";
  const usage =
    (data.usage && typeof data.usage === "object" && data.usage) ||
    (data.api_usage?.usage && typeof data.api_usage.usage === "object" && data.api_usage.usage) ||
    {};
  const parts = [];
  const attempt = String(usage.attempt_label || "").trim();
  const model = String(usage.model || data.model || "").trim();
  if (model) {
    parts.push(attempt ? `${model} (${attempt})` : model);
  }
  const tokens = Number(usage.total_tokens || 0);
  if (Number.isFinite(tokens) && tokens > 0) {
    parts.push(`${tokens.toLocaleString("en-US")} tokens`);
  }
  const estObj = data.estimated_cost && typeof data.estimated_cost === "object" ? data.estimated_cost : null;
  const cost = estObj ? Number(estObj.estimated_usd) : Number(usage.estimated_cost ?? data.estimated_cost);
  const priced = estObj ? estObj.pricing_status === "estimated" : Number.isFinite(cost) && cost >= 0;
  if (priced && Number.isFinite(cost) && cost >= 0) {
    parts.push(`est. $${cost.toFixed(4)}`);
  }
  if (Array.isArray(data.attempts) && data.attempts.length > 1) {
    parts.push(`${data.attempts.length} attempts`);
  }
  return parts.join(" · ");
}

function resolvePreparedTargets(prepared, targetsOverride = null) {
  if (Array.isArray(targetsOverride)) {
    return targetsOverride.filter((item) => item && typeof item === "object");
  }
  const data = prepared && typeof prepared === "object" ? prepared : {};
  if (data.packet && typeof data.packet === "object") {
    return [{ ...data.packet, packet_mode: true }];
  }
  if (Array.isArray(data.email_groups) && data.email_groups.length) {
    return data.email_groups.filter((item) => item && typeof item === "object");
  }
  if (Array.isArray(data.items) && data.items.length) {
    return data.items.filter((item) => item && typeof item === "object");
  }
  if (Array.isArray(data.draft_packets) && data.draft_packets.length) {
    return data.draft_packets.filter((item) => item && typeof item === "object");
  }
  if (data.primary_draft && typeof data.primary_draft === "object" && Object.keys(data.primary_draft).length) {
    return [data.primary_draft];
  }
  return [];
}

export function buildPreparedDraftPreview(prepared, targetsOverride = null) {
  const targets = resolvePreparedTargets(prepared, targetsOverride);
  if (!targets.length) {
    return { visible: false, count: 0, headerText: "", items: [] };
  }

  const items = targets.map((target, idx) => {
    const args = target.gmail_create_draft_args && typeof target.gmail_create_draft_args === "object"
      ? target.gmail_create_draft_args
      : {};
    const recipient = String(args.to || target.recipient || target.recipient_email || "Missing recipient").trim();
    const subject = String(args.subject || target.subject || "(No subject)").trim();
    const attachmentPaths = Array.isArray(args.attachment_files)
      ? args.attachment_files
      : Array.isArray(target.attachment_files)
        ? target.attachment_files
        : [target.pdf].filter(Boolean);
    const attachmentNames = attachmentPaths.map((p) => {
      const text = String(p || "").trim();
      const slash = Math.max(text.lastIndexOf("/"), text.lastIndexOf("\\"));
      return slash >= 0 ? text.slice(slash + 1) : text;
    }).filter(Boolean);
    const bodyText = String(args.body || target.body || "").trim();
    const bodySnippet = bodyText.length > 220 ? `${bodyText.slice(0, 217)}...` : bodyText;
    return {
      index: idx + 1,
      recipient,
      subject,
      attachmentCount: attachmentNames.length,
      attachmentNames,
      bodySnippet,
    };
  });

  return {
    visible: true,
    count: items.length,
    headerText: items.length === 1
      ? `Prepared Gmail draft ready for ${items[0].recipient}`
      : `${items.length} prepared Gmail drafts ready`,
    items,
  };
}

export function normalizeLegalPdfPrefillPayload(detail) {
  const src = detail && typeof detail === "object" ? detail : {};
  const caseNumber = String(src.case_number || "").trim();
  const paymentEntity = String(src.payment_entity || src.court_name || "").trim();
  const servicePlace = String(src.service_place || "").trim();
  const closingCity = String(src.closing_city || src.city || "").trim();
  const dateRole = String(src.date_role || "").trim();
  const rawServiceDate = String(src.service_date || "").trim();
  const translationDate = String(src.translation_date || "").trim();
  const documentLanguage = String(src.document_language || src.target_lang || "").trim();
  const sourceFilename = String(src.source_filename || "").trim();
  const sourceModule = String(src.source_module || "translate").trim();
  const recordId = src.record_id ?? null;

  const isServiceDate = dateRole === "service_date" && Boolean(rawServiceDate);
  const serviceDate = isServiceDate ? rawServiceDate : "";
  const isTranslationReference = dateRole === "translation_reference_only";
  const translationReferenceMetadata =
    isTranslationReference || translationDate || documentLanguage || src.court_name || src.city || recordId !== null
      ? {
          source_module: sourceModule,
          date_role: dateRole || (isServiceDate ? "service_date" : "reference_only"),
          translation_date: translationDate,
          document_language: documentLanguage,
          court_name: String(src.court_name || paymentEntity || "").trim(),
          city: String(src.city || closingCity || "").trim(),
          record_id: recordId,
        }
      : null;

  const alertMessage = isTranslationReference
    ? translationDate
      ? `Imported case reference from LegalPDF Translate (translation date ${translationDate} kept as reference only — confirm actual interpreting service date).`
      : "Imported case reference from LegalPDF Translate — confirm actual interpreting service date before preparing any PDF or draft."
    : "Imported candidate details from LegalPDF Translate — review required before preparing any PDF or draft.";

  return {
    caseNumber,
    paymentEntity,
    servicePlace,
    closingCity,
    dateRole,
    serviceDate,
    serviceDateSource: isServiceDate ? "legalpdf_translate_handoff_review" : "",
    isTranslationReference,
    sourceFilename,
    translationReferenceMetadata,
    alertMessage,
  };
}
