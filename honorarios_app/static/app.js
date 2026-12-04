import {
  todayIsoDate,
  friendlyQuestionTitle,
  shortDateLabel,
  humanList,
  questionNeedsServiceDate,
  questionFieldLabel,
  questionAnswerExample,
  beginnerFoundLabels,
  beginnerNeededLabels,
  guidedStepForState,
  isWorkflowResponseCurrent,
  awaitWorkflowResponse,
  projectWorkflowGuidance,
  profileFallbackNotice,
  beginnerReviewFacts,
  retainCaptureDateOrigin,
  sourceCaseCandidatesFromUpload,
  sourceCaseReadiness,
  reviewSourceCaseCandidates,
  browserRequestIdentityKey,
  mergeSourceReviewEvidence,
  duplicateSourceCaseIndices,
  preparedFirstRequestReview,
  preparedRequestReview,
  preparedEmailTargets,
  preparedEmailMemberIndices,
  preparedEmailMemberReview,
  claimMode,
  claimModeLabel,
  intakeWithClaimMode,
  sharedSourceTravelEligibility,
  sourceCasesWithTravelChoice,
  sourceTravelGroupId,
  sourceCasesMatchSharedTravelChoice,
  workspaceInputCopy, workspaceDraftSnapshot, workspaceDraftHasWork, workspaceDraftStorageKey,
  readWorkspaceDraft, writeWorkspaceDraft, createCameraPicker, createCameraThumbnailGrid,
  setBusy, runWithBusy, createActiveProgressController,
  deriveGmailRecoveryBanner, formatAiStatusPresentation, formatAiOcrHelperHint, formatAiUsageCostLine, buildPreparedDraftPreview
} from "./review_guidance.js";

const APP_BASE_PATH = (() => {
  const raw = String(document.body?.dataset?.basePath || "").trim();
  if (!raw || raw === "/") return "";
  return "/" + raw.replace(/^\/+|\/+$/g, "");
})();

function withBasePath(url) {
  const text = String(url || "");
  if (!APP_BASE_PATH || !text.startsWith("/api/")) return text;
  if (text.startsWith(`${APP_BASE_PATH}/`)) return text;
  return `${APP_BASE_PATH}${text}`;
}

const state = {
  reference: null,
  currentIntake: null,
  sourceCaseCandidates: [],
  sourceCaseSelectedIndex: null,
  sourceCaseBatchInFlight: false,
  sourceTravelChoice: null,
  sourceUploadPending: null,
  // Keep source recovery guarded until both reading and local review settle,
  // even when a form edit or reset invalidates the revision-bound response.
  sourceRecoveryKeys: new Set(),
  cameraPicker: null,
  sourceFileNeedsReview: false,
  workspaceDraft: { workspaceId: "", pending: null, error: "", initialized: false, saving: false, busy: false, validation: null, runtimeChanged: false },
  batchIntakes: [],
  batchSelectedIndex: null,
  batchPreflight: null,
  lastPrepared: null,
  preparedEmailTargetIndex: 0,
  preparedEmailMemberIndex: 0,
  lastReview: null,
  sentDuplicateDecision: null,
  sentDuplicateStoppedReview: null,
  workflowRevision: 0,
  workflowStale: false,
  pendingPreparationRevision: null,
  locallyRecordedPayload: "",
  recordedPreparedPayloads: new Set(),
  aiStatus: null,
  googlePhotosStatus: null,
  gmailStatus: null,
  gmailSentSync: { pending: null, authorizing: false, status: null, result: null, lastAttemptAt: null, error: "", notice: "", authorizationUrl: "" },
  activePanel: "",
  googlePhotosPicker: null,
  diagnosticsStatus: null,
  draftLifecycle: null,
  lastProfileProposal: null,
  localBackupPreview: null,
  legalPdfImportPreview: null,
  legalPdfPersonalProfileImportPreview: null,
  backupStatus: null,
  historyStatusFilter: "all",
  historySearchQuery: "",
  historyDraftArchivePending: false,
  historyDraftArchiveConfirmation: null,
  currentNextSafeAction: null,
  currentPersonalProfile: null,
  buildIdentity: null,
  cameraStatus: null,
  diagnosticsLoaded: false,
  applyHistoryLoaded: false,
  gmailCreateInFlight: false,
  gmailCreateRequestId: 0,
  gmailCreateCompletedPayload: "",
  lastGmailCreateConfirmation: null,
  lastManualHandoff: null,
  lastHistoryDraftVerification: null,
  serverConnection: {
    connected: true,
    lastChecked: "",
    message: "",
  },
};

let _activeProgressController = null;
function getActiveProgress() {
  if (!_activeProgressController) {
    _activeProgressController = createActiveProgressController({
      rootEl: $("#honorarios-active-progress-bar"),
      labelEl: $("#active-progress-label"),
      detailEl: $("#active-progress-detail"),
      pillEl: $("#active-progress-pill"),
    });
  }
  return _activeProgressController;
}

function currentWorkspaceDraft() {
  return workspaceDraftSnapshot(state, { answers: $("#home-numbered-answers")?.value || $("#numbered-answers")?.value || "",
    email_grouping: currentBatchEmailGrouping(), packet_mode: currentBatchPacketMode(),
    manual_fields: !state.currentIntake && state.workspaceDraft.manualDirty ? collectProfilePayload() : null });
}

function renderWorkspaceDraft() {
  const box = $("#workspace-draft-status");
  if (!box) return;
  const draft = state.workspaceDraft;
  box.classList.toggle("hidden", !draft.pending && !draft.error && !draft.savedAt && !draft.resumed);
  const missing = draft.validation?.missing_attachments || [];
  const unavailableProfiles = draft.validation?.unavailable_profiles || [];
  box.innerHTML = `<strong>${draft.pending ? "Unfinished work is saved in this browser" : draft.resumed ? "Restored inputs need fresh review" : "Unfinished work"}</strong>
    <p>${escapeHtml(draft.error || (draft.pending ? "Resume your request details, case answers and queue, replacing any currently open inputs, or discard the saved work. PDFs, Gmail IDs and review approval are not restored."
      : draft.resumed ? "Check the restored details and profile, then review again. Queued requests need a fresh batch preflight. Source file selections cannot be restored; reattach the original if you need to read it again."
      : "Request inputs and the queue are saved locally in this browser. Resume them after reopening this same app workspace."))}</p>
    ${missing.length ? `<p>Unavailable supporting files: ${missing.map(name => `<code>${escapeHtml(name)}</code>`).join(", ")}. You can restore the facts without these files, then reattach them before preparing.</p>` : ""}
    ${draft.validation?.missing_sources?.length ? "<p>The original source file is unavailable. Reattach it to read the source again; recovered facts are retained for checking.</p>" : ""}
    ${unavailableProfiles.length ? `<p>A saved personal profile is unavailable. Choose the intended replacement before resuming.</p><label>Profile for requests with an unavailable profile<select id="workspace-resume-profile"><option value="">Choose a profile</option>${(personalProfilesData().profiles || []).map(profile => `<option value="${escapeHtml(profile.id)}" ${draft.replacementProfile === profile.id ? "selected" : ""}>${escapeHtml(personalProfileName(profile))}</option>`).join("")}</select></label>` : ""}
    ${draft.pending || draft.readFailed ? `<div class="button-row">${draft.pending ? `<button type="button" id="resume-workspace-draft" ${draft.busy ? "disabled" : ""}>${missing.length ? "Resume without unavailable files" : "Resume unfinished work"}</button>` : ""}<button type="button" id="discard-workspace-draft" ${draft.busy ? "disabled" : ""}>Discard saved work</button></div>` : ""}
    ${draft.resumed && (state.currentIntake || draft.manualDirty) ? '<div class="button-row"><button type="button" class="primary-button" id="review-resumed-workspace">Review restored work</button></div>' : ""}`;
}

function initializeWorkspaceDraft(workspaceId) {
  const draft = state.workspaceDraft;
  if (!workspaceId || draft.workspaceId === workspaceId && draft.initialized) return;
  if (draft.workspaceId && draft.workspaceId !== workspaceId) {
    draft.runtimeChanged = true;
    draft.error = "The app workspace changed. Reload before continuing; your earlier saved work belongs to its original workspace.";
    clearPreparedArtifacts("app workspace changed");
    renderWorkspaceDraft();
    return;
  }
  draft.workspaceId = workspaceId;
  draft.initialized = true;
  try {
    draft.pending = readWorkspaceDraft(window.localStorage, workspaceId);
    draft.error = "";
  } catch (error) {
    draft.error = `Automatic saving is unavailable: ${error.message}. Keep this page open to preserve your current work.`;
    draft.readFailed = true;
  }
  renderWorkspaceDraft();
  if (!draft.pending && !draft.readFailed) scheduleWorkspaceDraftSave();
}

function saveWorkspaceDraft() {
  const draft = state.workspaceDraft;
  if (!draft.initialized || draft.runtimeChanged || draft.pending || draft.busy || draft.readFailed) return;
  if (state.currentIntake) { mergeFormIntoCurrentIntake(); persistCurrentSourceCase(); }
  const snapshot = currentWorkspaceDraft();
  try {
    if (!workspaceDraftHasWork(snapshot)) {
      window.localStorage.removeItem(workspaceDraftStorageKey(draft.workspaceId));
      draft.savedAt = "";
      renderWorkspaceDraft();
      return;
    }
    const record = writeWorkspaceDraft(window.localStorage, draft.workspaceId, snapshot);
    draft.savedAt = record.saved_at;
    draft.error = "";
  } catch (error) {
    draft.error = `Current changes could not be saved: ${error.message}. Keep this page open; earlier saved work was not replaced.`;
  }
  renderWorkspaceDraft();
}

function scheduleWorkspaceDraftSave() {
  const draft = state.workspaceDraft;
  if (!draft.initialized || draft.saving || draft.pending || draft.busy) return;
  draft.saving = true;
  Promise.resolve().then(() => { draft.saving = false; saveWorkspaceDraft(); });
}

function discardWorkspaceDraft({ saveCurrent = true } = {}) {
  const draft = state.workspaceDraft;
  try {
    if (draft.workspaceId) window.localStorage.removeItem(workspaceDraftStorageKey(draft.workspaceId));
    draft.pending = null; draft.validation = null; draft.replacementProfile = ""; draft.readFailed = false; draft.error = ""; draft.savedAt = ""; draft.resumed = false;
  } catch (error) {
    draft.error = `Saved work could not be discarded: ${error.message}. It remains saved in this browser.`;
  }
  renderWorkspaceDraft();
  if (saveCurrent) scheduleWorkspaceDraftSave();
}

async function resumeWorkspaceDraft() {
  const draft = state.workspaceDraft;
  if (!draft.pending || draft.busy || draft.runtimeChanged) return null;
  const revision = state.workflowRevision, editVersion = draft.editVersion, workspaceId = draft.workspaceId, pending = draft.pending;
  const replacementProfile = $("#workspace-resume-profile")?.value || draft.replacementProfile || "";
  draft.replacementProfile = replacementProfile;
  const confirmedMissing = draft.validation?.missing_attachments || [];
  let applying = false;
  draft.busy = true;
  renderWorkspaceDraft();
  try {
    const result = await requestJson("/api/workspace/resume", { method: "POST", body: JSON.stringify({ workspace_id: workspaceId,
      snapshot: pending.snapshot, replacement_profile_id: replacementProfile }) });
    if (state.workflowRevision !== revision || draft.editVersion !== editVersion || draft.workspaceId !== workspaceId || draft.pending !== pending) return null;
    draft.validation = result;
    if (result.unavailable_profiles?.length || result.missing_attachments?.some(name => !confirmedMissing.includes(name))) return null;
    const snapshot = result.snapshot;
    applying = true;
    state.cameraPicker?.invalidate();
    state.sourceFileNeedsReview = false;
    $("#source-file").value = "";
    if ($("#camera-selected-source")) $("#camera-selected-source").textContent = "No photo selected";
    clearPreparedArtifacts("unfinished inputs restored; fresh review required");
    state.currentIntake = snapshot.current_intake;
    state.sourceCaseCandidates = snapshot.source_cases.map(row => ({ candidate_intake: row.candidate_intake,
      review: row.evidence || {}, needs_review: true, answers: row.answers, queued_key: row.queued_key }));
    state.sourceCaseSelectedIndex = snapshot.selected_case;
    state.sourceTravelChoice = snapshot.travel_choice;
    state.batchIntakes = snapshot.batch_intakes;
    state.batchPreflight = null;
    state.draftLifecycle = null;
    state.lastReview = { ...(snapshot.current_evidence || {}), status: "blocked", intake: state.currentIntake,
      message: "Restored request inputs. Check the details and run a fresh review before preparing.",
      next_safe_action: { state: "fix_blocker", blocked: true, button_id: "review-resumed-workspace" } };
    $("#batch-email-grouping").value = snapshot.email_grouping;
    $("#batch-packet-mode").checked = snapshot.packet_mode;
    if (!selectedSourceCase() && state.sourceCaseCandidates.length > 0) {
      state.sourceCaseSelectedIndex = 0;
    }
    if (selectedSourceCase()) selectSourceCase(state.sourceCaseSelectedIndex, { persist: false, focus: false });
    else if (state.currentIntake) { fillFormFromIntake(state.currentIntake); updateHomeReviewCard(state.lastReview); }
    else if (snapshot.manual_fields) {
      fillFormFromIntake({ ...snapshot.manual_fields, service_profile_key: snapshot.manual_fields.profile,
        transport: { km_one_way: snapshot.manual_fields.km_one_way } });
      draft.manualDirty = true;
    }
    ["#home-numbered-answers", "#numbered-answers"].forEach(selector => {
      const input = $(selector);
      if (input) input.value = selectedSourceCase()?.answers || snapshot.answers || "";
    });
    state.workflowStale = true;
    renderBatchQueue(); renderSourceCaseList(); renderSupportingAttachmentList();
    if (state.batchIntakes.length) $("#batch-queue-panel").classList.remove("hidden");
    closeReviewDrawer();
    renderNextSafeAction(state.lastReview.next_safe_action);
    setStatus("blocked", "Unfinished inputs restored. Review the details and run a fresh check before preparing.");
    draft.pending = null; draft.validation = null; draft.resumed = true; draft.error = "";
    return result;
  } catch (error) {
    if ((applying || state.workflowRevision === revision) && draft.pending === pending) draft.error = `Resume could not finish; the saved copy was kept: ${error.message}`;
    return null;
  } finally {
    draft.busy = false;
    renderWorkspaceDraft();
    if (!draft.pending) scheduleWorkspaceDraftSave();
  }
}

const $ = (selector) => document.querySelector(selector);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeLocalArtifactUrl(value) {
  const text = String(value || "").trim();
  if (!text.startsWith("/") || text.startsWith("//") || text.startsWith("/\\") || /[\u0000-\u001f]/.test(text)) return "#";
  return text;
}

function safeGooglePopupUrl(value, { allowSubdomains = false } = {}) {
  const target = new URL(String(value || ""));
  const hostOk = allowSubdomains
    ? (target.hostname === "google.com" || target.hostname.endsWith(".google.com"))
    : target.hostname === "accounts.google.com";
  if (target.protocol !== "https:" || !hostOk || target.username || target.password) {
    throw new Error("Unexpected authorization URL.");
  }
  return target.href;
}

function setStatus(status, message) {
  const pill = $("#status-pill");
  const summary = $("#review-status");
  const drawerStatus = $("#drawer-review-status");
  const normalized = status || "idle";

  pill.textContent = normalized.replaceAll("_", " ");
  pill.className = "status-chip";
  if (["ready", "prepared", "recorded", "verified"].includes(normalized)) {
    pill.classList.add("ready");
  } else if (["needs_info", "duplicate", "active_draft", "excluded", "set_aside", "blocked", "not_found", "reconciliation_mismatch"].includes(normalized)) {
    pill.classList.add("blocked");
  } else if (normalized === "error") {
    pill.classList.add("error");
  } else {
    pill.classList.add("info");
  }

  const text = message || "";
  summary.textContent = text;
  drawerStatus.textContent = text || "Review the Portuguese text, then create the PDF and Gmail draft payload.";
}

function setCard(element, message, kind = "") {
  if (!message) {
    element.className = "result-card hidden";
    element.textContent = "";
    return;
  }
  element.className = `result-card ${kind}`.trim();
  element.textContent = message;
}

function statusChipClass(status) {
  if (["ready", "prepared", "recorded", "clear", "active", "drafted", "sent"].includes(status)) return "ready";
  if (["needs_info", "duplicate", "active_draft", "excluded", "set_aside", "blocked", "stale", "superseded", "trashed", "not_found", "reconciliation_mismatch"].includes(status)) return "blocked";
  if (status === "error") return "error";
  return "info";
}

const HISTORY_STATUS_FILTERS = ["all", "active", "drafted", "sent", "archived", "superseded", "trashed", "not_found"];
const QUESTION_ACTION_EXAMPLE = "Answer 3 questions before PDF creation";
const NEXT_SAFE_ACTION_LABEL = "Next safe action";
const SAFE_ACTION_GATES = {
  "apply-numbered-answers": {
    states: ["answer_questions"],
    reason: "Answer the numbered questions before PDF creation.",
  },
  "home-apply-numbered-answers": {
    states: ["answer_questions"],
    reason: "Answer the numbered questions before PDF creation.",
  },
  "prepare-intake": {
    states: ["prepare_pdf"],
    reason: "Review a ready interpretation request before generating the PDF.",
  },
  "drawer-prepare-intake": {
    states: ["prepare_pdf"],
    reason: "Review a ready interpretation request before generating the PDF.",
  },
  "drawer-prepare-intake-inline": {
    states: ["prepare_pdf"],
    reason: "Review a ready interpretation request before generating the PDF.",
  },
  "add-current-to-batch": {
    states: ["prepare_pdf"],
    reason: "Review a ready request before adding it to the batch queue.",
  },
  "add-source-cases-to-batch": {
    states: [],
    reason: "Review and resolve every case in this source before adding them together.",
  },
  "prepare-batch-intakes": {
    states: [],
    reason: "Add at least one reviewed request to the batch queue first.",
  },
  "preflight-batch-intakes": {
    states: [],
    reason: "Add at least one reviewed request to the batch queue first.",
  },
  "prepare-replacement-draft": {
    states: ["choose_correction_mode"],
    reason: "Correction mode requires an active draft and a short correction reason.",
  },
  "copy-draft-args": {
    states: ["review_gmail_draft_args", "manual_draft_handoff"],
    reason: "Prepare the PDF and Gmail draft payload before copying draft args.",
  },
  "build-manual-handoff": {
    states: ["review_gmail_draft_args", "manual_draft_handoff"],
    reason: "Prepare the PDF and Gmail draft payload before building the manual handoff packet.",
  },
  "copy-manual-handoff-prompt": {
    states: ["review_gmail_draft_args", "manual_draft_handoff"],
    reason: "Build the manual handoff packet before copying its prompt.",
  },
  "autofill-record-from-prepared": {
    states: ["review_gmail_draft_args", "manual_draft_handoff"],
    reason: "Prepare the PDF and Gmail draft payload before autofilling record values.",
  },
  "record-parsed-prepared-draft": {
    states: ["review_gmail_draft_args", "manual_draft_handoff"],
    reason: "Prepare the payload, create the Gmail draft manually, then paste the Gmail response.",
  },
  "create-gmail-api-draft": {
    states: ["review_gmail_draft_args"],
    reason: "Prepare the payload, review the PDF preview and exact Gmail args, then create the Gmail draft.",
  },
  "record-draft": {
    states: ["review_gmail_draft_args", "manual_draft_handoff"],
    reason: "Prepare the payload and paste Gmail draft IDs before recording locally.",
  },
};

const SERVER_DISCONNECTED_MESSAGE = "Local server disconnected. This browser tab is stale; restart the app and reload before continuing.";
const SERVER_GATED_SELECTORS = [
  "#refresh-reference",
  "#review-intake",
  "#saved-court-email",
  "#prepared-email-target",
  "#prepared-email-member",
  "#batch-email-grouping",
  "#source-correction-reason",
  "#prepare-source-email-replacement",
  "#review-source-case-choices",
  "#request-claim-mode",
  "#source-travel-mode",
  "#source-travel-owner",
  "#build-profile",
  "#source-upload-form button[type=submit]",
  "#choose-camera-source",
  "#camera-search-button",
  "#camera-picker-refresh",
  "#gmail-sent-sync-now",
  "#gmail-sent-sync-enable",
  "#camera-picker-files button",
  "#camera-picker-previous",
  "#camera-picker-next",
  "#notification-upload-form button[type=submit]",
  "#photo-upload-form button[type=submit]",
  "#google-photos-upload-form button[type=submit]",
  "#supporting-attachment-form button[type=submit]",
  "#google-photos-oauth-start",
  "#google-photos-picker-start",
  "#google-photos-picker-check",
  "#google-photos-picker-import",
  "#check-active-drafts",
  "#save-gmail-config",
  "#connect-gmail-oauth",
  "#verify-gmail-draft",
  "#run-public-readiness",
  "#build-public-candidate",
  "#refresh-diagnostics",
  "#export-local-backup",
  "#copy-local-backup",
  "#preview-local-backup-import",
  "#restore-local-backup",
  "#preview-legalpdf-import",
  "#export-legalpdf-import-report",
  "#build-legalpdf-integration-checklist",
  "#build-legalpdf-adapter-import-plan",
  "#apply-legalpdf-import-plan",
  "#refresh-legalpdf-apply-history",
  "[data-legalpdf-restore-plan]",
  "[data-legalpdf-apply-restore-report-id]",
  "#destination-form button[type=submit]",
  "#preview-destination-change",
  "#court-email-form button[type=submit]",
  "#preview-court-email-change",
  "#service-profile-form button[type=submit]",
  "#preview-profile-change",
  "[data-rollback-change-id]",
  "#add-personal-profile",
  "#copy-legalpdf-personal-profiles",
  "#personal-profile-form button[type=submit]",
  "#pp_set_main",
  "#pp_delete",
  "#preview-legalpdf-personal-profiles",
  "#apply-legalpdf-personal-profiles",
  "[data-history-verify-draft]",
  "[data-history-mark-sent]",
  "[data-history-mark-not-found]",
  "[data-history-archive-draft]",
  "[data-recover-history-attempt]",
];

function setActionGate(id, enabled, reason = "", actionState = "idle") {
  const button = document.getElementById(id);
  if (!button) return;
  const disconnected = state.serverConnection?.connected === false;
  const effectiveEnabled = enabled && !disconnected;
  const effectiveReason = disconnected ? SERVER_DISCONNECTED_MESSAGE : reason;
  button.disabled = !effectiveEnabled;
  button.setAttribute("aria-disabled", effectiveEnabled ? "false" : "true");
  button.setAttribute("data-safe-action-state", actionState);
  button.classList.toggle("is-gated", !effectiveEnabled);
  if (effectiveReason) {
    button.title = effectiveReason;
  } else {
    button.removeAttribute("title");
  }
}

function syncServerConnectionGates() {
  const disconnected = state.serverConnection?.connected === false;
  SERVER_GATED_SELECTORS.forEach((selector) => {
    document.querySelectorAll(selector).forEach((element) => {
      if (!("disabled" in element)) return;
      if (disconnected) {
        if (element.getAttribute("data-server-disconnected") !== "true") {
          element.setAttribute("data-server-disconnected-previous-disabled", element.disabled ? "true" : "false");
          element.setAttribute("data-server-disconnected-previous-title", element.getAttribute("title") || "");
        }
        element.disabled = true;
        element.setAttribute("aria-disabled", "true");
        element.setAttribute("data-server-disconnected", "true");
        element.title = SERVER_DISCONNECTED_MESSAGE;
      } else if (element.getAttribute("data-server-disconnected") === "true") {
        const wasDisabled = element.getAttribute("data-server-disconnected-previous-disabled") === "true";
        const previousTitle = element.getAttribute("data-server-disconnected-previous-title") || "";
        element.disabled = wasDisabled;
        element.setAttribute("aria-disabled", wasDisabled ? "true" : "false");
        element.removeAttribute("data-server-disconnected");
        element.removeAttribute("data-server-disconnected-previous-disabled");
        element.removeAttribute("data-server-disconnected-previous-title");
        if (previousTitle) {
          element.title = previousTitle;
        } else {
          element.removeAttribute("title");
        }
      }
    });
  });
  syncManualEntryGate();
  syncGmailSentSyncGates();
  syncHistoryDraftArchiveGates();
  syncSourceRecoveryGates();
}

function syncSourceRecoveryGates() {
  const busy = state.sourceRecoveryKeys.size > 0;
  const blocked = busy || state.serverConnection?.connected === false || state.workspaceDraft.runtimeChanged;
  const reason = state.serverConnection?.connected === false ? SERVER_DISCONNECTED_MESSAGE
    : state.workspaceDraft.runtimeChanged ? "The app workspace changed. Reload before continuing."
    : busy ? "Reading and reviewing the source. Wait for this review to finish." : "";
  ["#source-file", "#notification-file", "#photo-file", "#google-photos-file",
    "#choose-camera-source", "#choose-other-source", "#camera-picker-other", "#google-photos-picker-import",
    "#source-upload-form button[type=submit]", "#notification-upload-form button[type=submit]",
    "#photo-upload-form button[type=submit]", "#google-photos-upload-form button[type=submit]"].forEach(selector => {
    const control = $(selector);
    if (!control) return;
    control.disabled = Boolean(blocked);
    control.setAttribute("aria-disabled", blocked ? "true" : "false");
    if (reason) control.title = reason;
    else control.removeAttribute("title");
  });
  const review = $("#source-upload-form button[type=submit]");
  if (review) {
    if (busy && !review.dataset.idleLabel) review.dataset.idleLabel = review.textContent || "Review source";
    if (busy) review.textContent = "Reviewing source…";
    else if (review.dataset.idleLabel) { review.textContent = review.dataset.idleLabel; delete review.dataset.idleLabel; }
  }
  $("#source-upload-form")?.setAttribute("aria-busy", busy ? "true" : "false");
  syncManualEntryGate();
}

function syncManualEntryGate() {
  const blocker = manualEntryBlocker();
  setActionGate("build-profile", !blocker, blocker || "Enter request details using your saved profiles.");
}

function manualEntryBlocker() {
  if (state.sourceRecoveryKeys.size) return "Wait for the source review to finish before entering a new request.";
  if (state.workspaceDraft?.runtimeChanged) return "The app workspace changed. Reload before entering request details.";
  if (state.serverConnection?.connected === false) return SERVER_DISCONNECTED_MESSAGE;
  return Object.keys(state.reference?.service_profiles || {}).length ? ""
    : "Saved profiles are not ready. Wait for the app to finish loading, or use Refresh app data and try again.";
}

function syncDrawerProgressiveDisclosure(action = state.currentNextSafeAction) {
  const workflowState = String(action?.state || "idle");
  document.body.dataset.drawerWorkflowState = workflowState;
}

function preparedPayloadAlreadyRecorded(payload = preparedRecordTarget()?.draft_payload || "") {
  return Boolean(payload && (state.locallyRecordedPayload === payload || state.recordedPreparedPayloads?.has(payload)));
}

function syncActionGates(action = state.currentNextSafeAction) {
  syncSourceRecoveryGates();
  state.currentNextSafeAction = action || null;
  const actionState = String(action?.state || "idle");
  const actionDetail = String(action?.detail || "");
  syncDrawerProgressiveDisclosure(action);
  setActionGate("prepare-source-email-replacement", canPrepareSourceEmailReplacement()
    && String($("#source-correction-reason")?.value || "").trim().length >= 8
    && !state.sourceCaseBatchInFlight && state.pendingPreparationRevision === null,
  "Review every source case and give a short correction reason before preparing its replacement email.", actionState);
  Object.entries(SAFE_ACTION_GATES).forEach(([id, gate]) => {
    let enabled = (gate.states || []).includes(actionState);
    let blockedReason = gate.reason;
    if (id === "preflight-batch-intakes") {
      enabled = state.batchIntakes.length > 0 && !sourceCasesNeedQueueRefresh();
      if (sourceCasesNeedQueueRefresh()) blockedReason = "Resolve and add every current source case to the batch before checking it.";
    }
    if (id === "add-source-cases-to-batch") {
      enabled = state.sourceCaseCandidates.length > 1
        && !sourceTravelBlockedReason()
        && state.sourceCaseCandidates.every((candidate) => sourceCaseReadiness(candidate).ready)
        && !state.sourceCaseBatchInFlight;
      if (state.sourceCaseBatchInFlight) blockedReason = "Checking each source case before updating the queue.";
    }
    if (id === "prepare-batch-intakes") {
      enabled = hasCurrentReadyBatchPreflight();
      if (sourceCasesNeedQueueRefresh()) blockedReason = "The current source cases need review or a queue update before preparing the batch.";
    }
    if (id === "prepare-replacement-draft") {
      enabled = enabled && Boolean($("#correction_reason")?.value.trim());
    }
    if (id === "apply-numbered-answers" || id === "home-apply-numbered-answers") {
      enabled = enabled && Boolean(numberedAnswersText());
    }
    if (id === "record-parsed-prepared-draft") {
      const handoffReviewed = Boolean($("#gmail_handoff_reviewed")?.checked);
      if (!handoffReviewed) {
        blockedReason = "Review the PDF preview and exact Gmail args before local recording.";
      }
      enabled = enabled
        && Boolean($("#gmail-response-raw")?.value.trim())
        && handoffReviewed && !preparedPayloadAlreadyRecorded();
      if (preparedPayloadAlreadyRecorded()) blockedReason = "This email was already recorded. Review the existing draft in Gmail.";
    }
    if (id === "build-manual-handoff") {
      enabled = enabled && Boolean(preparedRecordTarget()?.draft_payload);
      if (selectedEmailLifecycleBlocked()) blockedReason = "A member request already has a draft or needs correction. Check this email's requests before another handoff.";
      enabled = enabled && !selectedEmailLifecycleBlocked() && !preparedPayloadAlreadyRecorded();
      if (preparedPayloadAlreadyRecorded()) blockedReason = "This email was already recorded. Review the existing draft in Gmail.";
    }
    if (id === "copy-manual-handoff-prompt") {
      enabled = enabled && Boolean(state.lastManualHandoff?.copyable_prompt) && !preparedPayloadAlreadyRecorded();
    }
    if (id === "create-gmail-api-draft") {
      const handoffReviewed = Boolean($("#gmail_handoff_reviewed")?.checked);
      const connected = Boolean(state.gmailStatus?.connected) && !state.gmailStatus?.reauthorization_required
        && state.gmailStatus?.draft_create_ready !== false;
      const targetPayload = preparedRecordTarget()?.draft_payload || "";
      if (!connected) {
        blockedReason = "Gmail Draft API is optional and not connected. Use Manual Draft Handoff now, or connect Gmail API before using this button.";
      } else if (!handoffReviewed) {
        blockedReason = "Review the PDF preview and exact Gmail args before creating the Gmail draft.";
      } else if (state.gmailCreateInFlight) {
        blockedReason = "Gmail draft creation is already in progress.";
      } else if (preparedPayloadAlreadyRecorded(targetPayload)) {
        blockedReason = "This email already has a recorded Gmail draft. Review it in Gmail or Recent Work.";
      } else if (targetPayload && state.gmailCreateCompletedPayload === targetPayload) {
        blockedReason = ["creation_uncertain", "created_unrecorded"].includes(state.lastGmailCreateConfirmation?.status)
          ? "Recover the existing Gmail attempt using the actions below. Another create remains blocked."
          : "This prepared payload already created a Gmail draft. Use Recent Work to review it or prepare an intentional correction.";
      } else if (selectedEmailLifecycleBlocked()) {
        blockedReason = "A member request already has a draft or needs correction. Check every request before creating another email.";
      }
      enabled = enabled
        && handoffReviewed
        && connected
        && Boolean(targetPayload)
        && !state.gmailCreateInFlight
        && !selectedEmailLifecycleBlocked()
        && !preparedPayloadAlreadyRecorded(targetPayload)
        && state.gmailCreateCompletedPayload !== targetPayload;
    }
    if (id === "record-draft") {
      const targetPayload = preparedRecordTarget()?.draft_payload || "";
      if (preparedPayloadAlreadyRecorded(targetPayload)) {
        blockedReason = "This email was already recorded. Review the existing draft in Gmail.";
      } else if (targetPayload && state.gmailCreateCompletedPayload === targetPayload) {
        blockedReason = "This prepared payload was already recorded through Gmail Draft API. Change the request or prepare again before recording another draft.";
      }
      enabled = enabled
        && Boolean($("#record_payload")?.value.trim())
        && Boolean($("#record_draft_id")?.value.trim())
        && Boolean($("#record_message_id")?.value.trim())
        && !preparedPayloadAlreadyRecorded(targetPayload)
        && (!targetPayload || state.gmailCreateCompletedPayload !== targetPayload);
    }
    if (state.pendingPreparationRevision !== null) {
      enabled = false;
      blockedReason = "Preparation is in progress. Wait for the reviewed result.";
    }
    if (state.workspaceDraft.runtimeChanged) { enabled = false; blockedReason = "The app workspace changed. Reload before continuing."; }
    setActionGate(id, enabled, enabled ? actionDetail : blockedReason, actionState);
  });
  const hasReviewableIntake = Boolean(state.currentIntake);
  setActionGate(
    "review-intake",
    hasReviewableIntake,
    hasReviewableIntake
      ? "Review recovered details before any PDF or Gmail draft step."
      : "Upload a source first, or use Enter details manually.",
    hasReviewableIntake ? actionState : "idle",
  );
  $("#review-intake")?.classList.toggle("hidden", !hasReviewableIntake);
}

function clearPreparedArtifacts(reason = "stale prepared result") {
  closeSentDuplicateDecision();
  state.sentDuplicateStoppedReview = null;
  const hadPreparedOrPending = Boolean(state.lastPrepared || state.pendingPreparationRevision !== null);
  state.workflowRevision += 1;
  state.sourceUploadPending = null;
  state.workflowStale = state.workflowStale || hadPreparedOrPending;
  state.pendingPreparationRevision = null;
  state.locallyRecordedPayload = "";
  state.recordedPreparedPayloads = new Set();
  state.lastPrepared = null;
  state.preparedEmailTargetIndex = 0;
  state.preparedEmailMemberIndex = 0;
  renderPreparedEmailTarget();
  state.draftLifecycle = null;
  state.gmailCreateInFlight = false;
  state.gmailCreateRequestId += 1;
  state.gmailCreateCompletedPayload = "";
  state.lastGmailCreateConfirmation = null;
  state.lastManualHandoff = null;
  $("#prepare-results").innerHTML = "";
  $("#pdf-preview-panel").classList.add("hidden");
  $("#pdf-preview").innerHTML = "";
  $("#record_payload").value = "";
  $("#record_draft_id").value = "";
  $("#record_message_id").value = "";
  $("#record_thread_id").value = "";
  $("#record_supersedes").value = "";
  $("#gmail_handoff_reviewed").checked = false;
  $("#gmail-response-raw").value = "";
  const gmailResult = $("#gmail-api-result");
  if (gmailResult) {
    gmailResult.className = "result-card compact-result hidden";
    gmailResult.textContent = "";
  }
  const gmailVerifyResult = $("#gmail-verify-result");
  if (gmailVerifyResult) {
    gmailVerifyResult.className = "result-card compact-result hidden";
    gmailVerifyResult.textContent = "";
  }
  renderManualHandoffPacket(null);
  renderPreparedDraftPreview(null);
  renderDraftLifecycle(null);
  renderNextSafeAction(null);
  const message = String(reason || "").trim();
  if (message) {
    $("#prepare-results").setAttribute("data-stale-reason", message);
  }
  if (state.workflowStale) {
    setStatus("stale", "Details changed. Review the request again before preparing or using a draft handoff.");
    refreshHomeWorkflow();
    renderGuidedStep("fix_blocker");
  }
}

function historyRecordStatus(record, defaultStatus = "") {
  const status = String(record?.status || defaultStatus || "").trim() || defaultStatus;
  const lifecycle = String(record?.draft_lifecycle_status || "").trim();
  // Presentation only: the canonical drafted status remains a duplicate blocker.
  return status === "drafted" && ["archived", "trashed", "not_found", "superseded"].includes(lifecycle) ? lifecycle : status;
}

function retainedDraftWarning(record) {
  const status = String(record?.status || "").trim();
  const lifecycle = String(record?.draft_lifecycle_status || "").trim();
  return (status === "drafted" || status === lifecycle && record?.duplicate_warning_retained === true)
    && ["archived", "trashed", "not_found", "superseded"].includes(lifecycle);
}

function historyStatusLabel(record, defaultStatus = "") {
  const status = historyRecordStatus(record, defaultStatus);
  if (retainedDraftWarning(record)) return `Previously drafted · ${status === "not_found" ? "missing in Gmail" : status} · warning kept`;
  if (duplicateSubmissionWording(record).paper) return duplicateSubmissionWording(record).label;
  return status === "not_found" ? "missing in Gmail" : status.replaceAll("_", " ");
}

function filterHistoryRecords(records, defaultStatus = "") {
  const filter = state.historyStatusFilter || "all";
  const values = Array.isArray(records) ? records : [];
  if (filter === "all") return values;
  return values.filter((record) => historyRecordStatus(record, defaultStatus) === filter);
}

function indexedHistoryRecords(records, defaultStatus = "") {
  const filter = state.historyStatusFilter || "all";
  const query = String(state.historySearchQuery || "").trim().toLowerCase();
  const values = Array.isArray(records) ? records : [];
  return values
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => filter === "all" || historyRecordStatus(item, defaultStatus) === filter)
    .filter(({ item }) => {
      if (!query) return true;
      const haystack = [
        item.case_number,
        item.service_date,
        item.payment_entity,
        item.service_place,
        item.draft_id,
        item.recipient,
        item.pdf,
        item.notes,
      ].filter(Boolean).join(" ").toLowerCase();
      return haystack.includes(query);
    })
    .reverse();
}

function historyStatusCounts() {
  const counts = Object.fromEntries(HISTORY_STATUS_FILTERS.map((status) => [status, 0]));
  const duplicates = state.reference?.duplicates || [];
  const draftLog = state.reference?.draft_log || [];
  duplicates.forEach((record) => {
    const status = historyRecordStatus(record, "sent");
    if (counts[status] !== undefined) counts[status] += 1;
  });
  draftLog.forEach((record) => {
    const status = historyRecordStatus(record, "");
    if (counts[status] !== undefined) counts[status] += 1;
  });
  counts.all = duplicates.length + draftLog.length;
  return counts;
}

function renderHistoryStatusFilters() {
  const box = $("#history-status-filters");
  if (!box) return;
  const counts = historyStatusCounts();
  box.innerHTML = HISTORY_STATUS_FILTERS.map((status) => {
    const active = state.historyStatusFilter === status;
    const label = status === "all" ? "All" : status === "not_found" ? "Missing in Gmail" : status;
    return `
      <button
        type="button"
        class="history-filter-chip status-chip ${active ? "ready is-active" : statusChipClass(status)}"
        data-history-status-filter="${escapeHtml(status)}"
        aria-pressed="${active ? "true" : "false"}">
        ${escapeHtml(label.replaceAll("_", " "))} · ${escapeHtml(counts[status] || 0)}
      </button>
    `;
  }).join("");
}

async function copyText(value) {
  const text = String(value || "");
  if (!text) return;
  if (navigator.clipboard?.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "readonly");
  textarea.style.position = "fixed";
  textarea.style.left = "-9999px";
  document.body.appendChild(textarea);
  textarea.select();
  document.execCommand("copy");
  textarea.remove();
}

function parseReferenceLines(value) {
  return String(value || "")
    .split(/\n|,/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function fillFormFromIntake(intake) {
  const values = {
    case_number: intake.case_number,
    service_date: intake.service_date,
    photo_metadata_date: intake.photo_metadata_date,
    service_period_label: intake.service_period_label,
    service_start_time: intake.service_start_time,
    service_end_time: intake.service_end_time,
    payment_entity: intake.payment_entity,
    recipient_email: intake.recipient_email,
    service_place: intake.service_place,
    km_one_way: intake.transport?.km_one_way,
    source_text: intake.source_text,
    email_subject: intake.email_subject,
    email_body: intake.email_body,
    personal_profile_id: intake.personal_profile_id,
    profile: intake.service_profile_key,
  };
  const clearWhenMissing = new Set([
    "case_number",
    "service_date",
    "photo_metadata_date",
    "service_period_label",
    "service_start_time",
    "service_end_time",
    "payment_entity",
    "recipient_email",
    "service_place",
    "km_one_way",
    "source_text",
    "email_subject",
    "email_body",
  ]);
  Object.entries(values).forEach(([id, value]) => {
    const input = $(`#${id}`);
    if (!input) return;
    if (value !== undefined && value !== null && value !== "") {
      input.value = value;
    } else if (clearWhenMissing.has(id) || (id === "profile" && selectedSourceCase())) {
      input.value = "";
    }
  });
  renderSavedCourtEmailOptions();
  renderSupportingAttachmentList();
}

function renderSavedCourtEmailOptions() {
  const select = $("#saved-court-email");
  if (!select) return;
  const email = String($("#recipient_email")?.value || "").trim().toLowerCase();
  const entries = (state.reference?.court_emails || []).filter((item) => String(item.email || "").trim());
  select.innerHTML = `<option value="">Type an email below</option>` + entries.map((item) => `<option value="${escapeHtml(item.email)}">${escapeHtml(item.name || item.key || "Court")} · ${escapeHtml(item.email)}</option>`).join("");
  select.value = entries.find((item) => String(item.email).trim().toLowerCase() === email)?.email || "";
}

async function chooseSavedCourtEmail(email) {
  if (!email) return;
  if (state.currentIntake) ["court_email", "court_email_key", "recipient_override_reason", "court_email_override_reason"].forEach((field) => { state.currentIntake[field] = ""; });
  $("#recipient_email").value = email;
  clearPreparedArtifacts("recipient changed");
  mergeFormIntoCurrentIntake();
  sourceCaseDetailsChanged();
  renderSavedCourtEmailOptions();
  if (state.currentIntake) await reviewIntake({ openDrawer: false });
}

function renderGuidedStep(stateName = "idle") {
  const step = guidedStepForState(stateName);
  document.querySelectorAll(".guided-intake-steps li").forEach((item, index) => {
    const current = index + 1 === step;
    item.classList.toggle("is-current", current);
    if (current) {
      item.setAttribute("aria-current", "step");
    } else {
      item.removeAttribute("aria-current");
    }
  });
}

function mergeFormIntoCurrentIntake() {
  if (!state.currentIntake) return null;
  const payload = collectProfilePayload();
  // A textarea exposes LF even when the bound source contains CRLF or CR.
  // Preserve that exact current source only when the visible text is unchanged;
  // edited/cleared text still follows normal reconciliation and hash checks.
  const sourceText = state.currentIntake.source_text;
  if (/^[a-f0-9]{64}$/i.test(state.currentIntake.source_sha256 || "")
      && typeof sourceText === "string"
      && $("#source_text").value === sourceText.replace(/\r\n?/g, "\n")) {
    payload.source_text = sourceText;
  }
  const intake = { ...state.currentIntake };
  const cleared = new Set(Array.isArray(intake.review_cleared_fields) ? intake.review_cleared_fields : []);
  // Replacements need the same dependent-field reconciliation as a cleared
  // field supplied again. Otherwise old venue prose or salutations survive.
  ["service_place", "payment_entity"].forEach((field) => {
    if (String(payload[field] ?? "") !== String(intake[field] ?? "")) cleared.add(field);
  });
  const trackClear = (field, value, previous) => {
    // Retain the marker until review also reconciles dependent venue/routing
    // fields when a removed fact is supplied again.
    if (!String(value ?? "").trim() && String(previous ?? "").trim()) cleared.add(field);
  };
  [
    "case_number",
    "service_date",
    "photo_metadata_date",
    "service_period_label",
    "service_start_time",
    "service_end_time",
    "payment_entity",
    "recipient_email",
    "service_place",
    "source_text",
    "email_subject",
    "email_body",
    "personal_profile_id",
  ].forEach((key) => {
    trackClear(key, payload[key], intake[key]);
    if (payload[key] || Object.prototype.hasOwnProperty.call(intake, key)) intake[key] = payload[key] || "";
  });
  if (intake.recipient_email !== state.currentIntake.recipient_email) {
    ["court_email", "court_email_key", "recipient_override_reason", "court_email_override_reason"].forEach((field) => { intake[field] = ""; });
  }
  if (intake.photo_defaults_applied) {
    ["service_date", "payment_entity", "recipient_email", "service_place"].forEach((key) => {
      intake[key] = payload[key] || "";
    });
    if (intake.service_date !== state.currentIntake.service_date) {
      intake.service_date_source = intake.service_date ? "user_confirmed" : "";
      intake.photo_metadata_date_requires_confirmation = !intake.service_date;
    }
    if (intake.recipient_email !== state.currentIntake.recipient_email) {
      intake.court_email = "";
      intake.court_email_key = "";
      intake.recipient_override_reason = "";
      intake.court_email_override_reason = "";
    }
  }
  if (intake.payment_entity !== state.currentIntake.payment_entity) {
    intake.addressee = "";
    intake.court_email = "";
    intake.court_email_key = "";
    intake.recipient_override_reason = "";
    intake.court_email_override_reason = "";
    if (intake.recipient_email === state.currentIntake.recipient_email) {
      intake.recipient_email = "";
      cleared.add("recipient_email");
    }
  }
  if (payload.profile) {
    intake.service_profile_key = payload.profile;
  }
  if (payload.km_one_way !== undefined && String(payload.km_one_way).trim() !== "") {
    const normalizedKm = String(payload.km_one_way).trim().replace(",", ".");
    const numericKm = Number(normalizedKm);
    intake.transport = { ...(intake.transport || {}), km_one_way: Number.isFinite(numericKm) ? numericKm : payload.km_one_way };
  } else if (Object.prototype.hasOwnProperty.call(intake.transport || {}, "km_one_way")) {
    intake.transport = { ...intake.transport, km_one_way: "" };
  }
  trackClear("transport.km_one_way", payload.km_one_way, state.currentIntake.transport?.km_one_way);
  if (cleared.size) intake.review_cleared_fields = [...cleared];
  else delete intake.review_cleared_fields;
  state.currentIntake = intake;
  return intake;
}

function showAlert(message, kind = "") {
  setCard($("#alert"), message, kind);
}

function renderNextSafeAction(action) {
  if (!state.workflowStale && preparedPayloadAlreadyRecorded()) {
    action = { state: "review_gmail_draft_args", blocked: false,
      title: "Review the recorded draft in Gmail",
      detail: "This email already has a locally recorded draft. Review its recipient and attachments in Gmail.",
      why: "The recorded request is protected against another draft. Its prepared PDF remains available to inspect.",
      allowed_next: "Review the existing draft in Gmail or Recent Work, or select another prepared email." };
  }
  syncActionGates(action);
  renderGuidedStep(action?.state || (state.workflowStale ? "fix_blocker" : "idle"));
  const targets = [
    {
      card: $("#next-safe-action"),
      chip: $("#next-safe-action-chip"),
      body: $("#next-safe-action-body"),
    },
    {
      card: $("#drawer-next-safe-action"),
      chip: $("#drawer-next-safe-action-chip"),
      body: $("#drawer-next-safe-action-body"),
    },
  ];
  targets.forEach(({ card, chip, body }) => {
    if (!card || !chip || !body) return;
    if (!action) {
      card.className = "result-card next-safe-action-card hidden";
      chip.textContent = "Waiting";
      chip.className = "status-chip info";
      body.innerHTML = "";
      return;
    }
    const blocked = Boolean(action.blocked);
    card.className = `result-card next-safe-action-card ${blocked ? "blocked" : "ready"}`;
    chip.textContent = String(action.state || "next").replaceAll("_", " ");
    chip.className = `status-chip ${blocked ? "blocked" : "ready"}`;
    const targetButton = action.button_id
      ? `<div class="button-row compact-button-row"><button type="button" class="mini-button" data-next-action-target="${escapeHtml(action.button_id)}">Take me there</button></div>`
      : "";
    const friendlyTitle = action.state === "answer_questions"
      ? friendlyQuestionTitle(action)
      : (action.title || NEXT_SAFE_ACTION_LABEL);
    const whyText = action.why || "This step must be reviewed before creating files or Gmail draft data.";
    const allowedText = action.allowed_next || friendlyTitle || "Review the current state before continuing.";
    const blockedText = action.blocked
      ? "PDF creation, Gmail draft creation, and local draft recording stay blocked until this step is resolved."
      : "Email sending is still blocked by design; any later Gmail or local record step must use reviewed draft-only data.";
    const detailText = action.detail || "Review the current state before continuing.";
    body.className = "next-safe-action-body";
    body.innerHTML = `
      <div class="safe-action-primary">
        <span>Do this next</span>
        <strong>${escapeHtml(friendlyTitle)}</strong>
        <p>${escapeHtml(detailText)}</p>
      </div>
      <details class="safe-action-details">
        <summary>${blocked ? "Why this is blocked" : "About this step"}</summary>
        <div class="safe-action-summary-grid">
          <div>
            <span>Reason</span>
            <p>${escapeHtml(whyText)}</p>
          </div>
          <div>
            <span>Allowed now</span>
            <p>${escapeHtml(allowedText)}</p>
          </div>
          <div>
            <span>Still blocked</span>
            <p>${escapeHtml(blockedText)}</p>
          </div>
        </div>
      </details>
      ${targetButton}
    `;
  });
}

function cloneIntake(intake) {
  return JSON.parse(JSON.stringify(intake || {}));
}

function batchIntakeKey(intake) {
  return browserRequestIdentityKey(intake);
}

function selectedSourceCase() {
  return state.sourceCaseCandidates[state.sourceCaseSelectedIndex] || null;
}

function saveSourceCaseAnswers(value) {
  const candidate = selectedSourceCase();
  const answers = String(value || "");
  if (candidate) candidate.answers = answers;
  ["#home-numbered-answers", "#numbered-answers"].forEach((selector) => {
    const input = $(selector);
    if (input && input.value !== answers) input.value = answers;
  });
}

function persistCurrentSourceCase({ mergeForm = false, reviewed = false } = {}) {
  const candidate = selectedSourceCase();
  if (!candidate || !state.currentIntake) return;
  if (mergeForm) mergeFormIntoCurrentIntake();
  const changed = JSON.stringify(candidate.candidate_intake) !== JSON.stringify(state.currentIntake);
  candidate.candidate_intake = cloneIntake(state.currentIntake);
  if (reviewed) {
    candidate.review = cloneIntake(state.lastReview);
    candidate.needs_review = false;
  } else if (changed) {
    candidate.needs_review = true;
  }
}

function sourceCaseDisplayReview(candidate) {
  const intake = candidate.candidate_intake;
  const review = { ...candidate.review, intake, effective_intake: intake,
    case_number: intake.case_number || "", service_date: intake.service_date || "", recipient: intake.recipient_email || "" };
  if (!candidate.needs_review && claimMode(intake) !== "neither") return review;
  return { ...review, status: "blocked", questions: [],
    message: "Details changed. Review recovered details to check this case again.",
    draft_text: "", question_text: "",
    next_safe_action: { state: "fix_blocker", blocked: true, button_id: "review-intake",
      title: "Review the edited case", detail: "Use Review recovered details before adding this case or creating its PDF." } };
}

function sourceTravelBlockedReason() {
  if (state.sourceTravelChoice?.mode !== "shared") return "";
  return sharedSourceTravelEligibility(state.sourceCaseCandidates).reason;
}

function canPrepareSourceEmailReplacement() {
  return !state.sourceFileNeedsReview && state.sourceCaseCandidates.length > 1 && !sourceTravelBlockedReason()
    && state.sourceCaseCandidates.every((candidate) => !candidate.needs_review
      && ["ready", "duplicate", "active_draft"].includes(candidate.review?.status)
      && (candidate.review?.status !== "duplicate" || candidate.review?.duplicate?.status === "drafted")
      && !(candidate.review?.questions || []).length
      && String(candidate.candidate_intake?.case_number || "").trim()
      && String(candidate.candidate_intake?.service_date || "").trim()
      && claimMode(candidate.candidate_intake || {}) !== "neither");
}

async function prepareSourceEmailReplacement() {
  if (state.sourceCaseBatchInFlight || state.pendingPreparationRevision !== null) return null;
  const reason = String($("#source-correction-reason")?.value || "").trim();
  if (reason.length < 8) throw new Error("Give a short correction reason of at least 8 characters before replacing this source's email.");
  persistCurrentSourceCase({ mergeForm: true });
  const reviewed = await refreshSourceClaimReviews();
  if (!reviewed) return null;
  if (!canPrepareSourceEmailReplacement()) throw new Error("Resolve every case's questions and claim choices before preparing a replacement for this source. Existing history was unchanged.");
  if (duplicateSourceCaseIndices(reviewed).length) throw new Error("Two source rows have the same case, date and period. Correct them before replacing this source's email.");
  return prepareIntake({ correctionMode: true, sourceReplacement: true, correctionReason: reason });
}

function reconcileSourceTravelChoice() {
  const choice = state.sourceTravelChoice;
  if (choice?.mode !== "shared" || sourceTravelBlockedReason()) return false;
  if (sourceCasesMatchSharedTravelChoice(state.sourceCaseCandidates, choice.ownerIndex, choice.groupId)) return false;
  const reconciled = sourceCasesWithTravelChoice(state.sourceCaseCandidates, "shared", choice.ownerIndex, choice.groupId);
  state.sourceCaseCandidates = reconciled.candidates;
  clearPreparedArtifacts("shared trip choice applied to corrected visit details");
  state.batchPreflight = null;
  selectSourceCase(state.sourceCaseSelectedIndex || 0, { persist: false, focus: false });
  return true;
}

function requireReviewedSharedTravelChoice(reviewed) {
  if (state.sourceTravelChoice?.mode !== "shared" || sourceCasesMatchSharedTravelChoice(reviewed, state.sourceTravelChoice.ownerIndex, state.sourceTravelChoice.groupId)) return;
  reviewed.forEach((candidate) => { candidate.needs_review = true; });
  selectSourceCase(state.sourceCaseSelectedIndex || 0, { persist: false, focus: false });
  throw new Error(sourceTravelBlockedReason() || "The fresh review changed shared trip details. Use Review all case choices before adding this source; the batch queue was unchanged.");
}

function renderClaimChoices() {
  const unavailable = state.serverConnection?.connected === false || state.sourceCaseBatchInFlight || state.pendingPreparationRevision !== null;
  const heading = $("#request-claim-heading");
  if (heading) heading.textContent = state.currentIntake?.case_number
    ? `${state.currentIntake.case_number} — what does this request claim?` : "What does this request claim?";
  const mode = $("#request-claim-mode");
  if (mode) {
    mode.value = claimMode(state.currentIntake || {});
    mode.disabled = !state.currentIntake || unavailable;
  }
  const caption = $("#request-claim-caption");
  if (caption) caption.textContent = claimMode(state.currentIntake || {}) === "neither"
    ? "This case currently claims neither interpreting nor travel. Choose a claim before it can be queued or prepared."
    : "Interpreting only requests interpreting fees without travel expenses. Travel only requests travel expenses without asking for interpreting fees. In a shared trip, choosing travel here moves the trip to this case.";
  const choice = state.sourceTravelChoice;
  if (!choice || state.sourceCaseCandidates.length <= 1) return;
  const travelMode = $("#source-travel-mode");
  const owner = $("#source-travel-owner");
  if (!travelMode || !owner) return;
  travelMode.value = choice.mode;
  owner.innerHTML = `<option value="" disabled>Shared trip currently unclaimed</option>` + state.sourceCaseCandidates.map((candidate, index) => `<option value="${index}">${escapeHtml(candidate.candidate_intake.case_number || candidate.candidate_intake.raw_case_number || `Unclear case ${index + 1}`)}</option>`).join("");
  owner.value = choice.ownerIndex === null ? "" : String(choice.ownerIndex);
  travelMode.disabled = owner.disabled = unavailable;
  $("#source-travel-owner-field")?.classList.toggle("hidden", choice.mode !== "shared");
  const blocker = sourceTravelBlockedReason();
  const reviewButton = $("#review-source-case-choices");
  if (reviewButton) reviewButton.disabled = Boolean(blocker) || unavailable;
  $("#source-travel-caption").textContent = blocker || (choice.mode === "shared"
    ? (choice.ownerIndex === null ? "No case currently claims this shared trip. Select a case above to claim it, or keep travel unclaimed. Each interpreting choice stays separate."
      : "Editable source-group default: these cases share one visit. Only the selected case claims travel; each interpreting choice stays separate. Choose Separate trips if they were different visits.")
    : choice.mode === "separate" ? "Trips are treated separately. Each request's claim choice controls whether it includes travel. Use this when the cases involved separate visits."
      : "No source case claims travel. Interpreting choices stay as selected; a case excluding interpreting fees must choose a valid claim.");
}

async function refreshSourceClaimReviews() {
  if (sourceTravelBlockedReason()) return null;
  reconcileSourceTravelChoice();
  clearPreparedArtifacts("source claims reviewed");
  state.batchPreflight = null;
  const capturedRevision = state.workflowRevision;
  state.sourceCaseBatchInFlight = true;
  renderSourceCaseList();
  try {
    const reviewed = await reviewSourceCaseCandidates(state.sourceCaseCandidates,
      (intake) => requestJson("/api/review", { method: "POST", body: JSON.stringify({ intake }) }),
      () => isWorkflowResponseCurrent(capturedRevision, state.workflowRevision));
    if (!reviewed) return null;
    state.sourceCaseCandidates = reviewed;
    requireReviewedSharedTravelChoice(reviewed);
    selectSourceCase(state.sourceCaseSelectedIndex || 0, { persist: false, focus: false });
    return reviewed;
  } finally {
    state.sourceCaseBatchInFlight = false;
    renderSourceCaseList();
  }
}

async function changeSourceTravelChoice(mode, ownerIndex = state.sourceTravelChoice?.ownerIndex || 0) {
  if (state.sourceCaseBatchInFlight || state.pendingPreparationRevision !== null) return null;
  persistCurrentSourceCase();
  clearPreparedArtifacts("source travel choice changed");
  state.batchPreflight = null;
  state.sourceTravelChoice = { ...state.sourceTravelChoice, mode, ownerIndex };
  const result = sourceCasesWithTravelChoice(state.sourceCaseCandidates, mode, ownerIndex, state.sourceTravelChoice.groupId);
  state.sourceCaseCandidates = result.candidates;
  state.sourceCaseCandidates.forEach((candidate) => { candidate.needs_review = true; });
  selectSourceCase(state.sourceCaseSelectedIndex || 0, { persist: false, focus: false });
  renderBatchPreflight();
  if (result.blocked_reason) {
    showAlert(result.blocked_reason, "blocked");
    return null;
  }
  return refreshSourceClaimReviews();
}

async function changeRequestClaimMode(mode) {
  if (!state.currentIntake || state.sourceCaseBatchInFlight || state.pendingPreparationRevision !== null) return null;
  clearPreparedArtifacts("request claim choice changed");
  state.batchPreflight = null;
  state.currentIntake = intakeWithClaimMode(state.currentIntake, mode);
  state.workflowStale = true;
  persistCurrentSourceCase();
  if (!selectedSourceCase()) {
    renderClaimChoices();
    refreshHomeWorkflow();
    return reviewIntake({ openDrawer: false });
  }
  if (state.sourceTravelChoice?.mode === "shared" && state.currentIntake.claim_transport) {
    const ownerIndex = state.sourceCaseSelectedIndex;
    // An explicit travel-bearing choice moves the shared trip. Never turn
    // interpreting on for its previous owner: a neither row must be corrected.
    const reviewed = await changeSourceTravelChoice("shared", ownerIndex);
    if (reviewed) showAlert(`The shared trip now belongs to case ${ownerIndex + 1}. Check every case's claim choice before preparing.`, "recorded");
    return reviewed;
  }
  if (state.sourceTravelChoice?.mode === "shared" && state.sourceTravelChoice.ownerIndex === state.sourceCaseSelectedIndex) state.sourceTravelChoice.ownerIndex = null;
  if (state.sourceTravelChoice?.mode === "none" && state.currentIntake.claim_transport) state.sourceTravelChoice.mode = "separate";
  selectSourceCase(state.sourceCaseSelectedIndex, { persist: false, focus: false });
  return refreshSourceClaimReviews();
}

function renderSourceCaseList() {
  renderClaimChoices();
  const panel = $("#source-case-review");
  const list = $("#source-case-list");
  if (!panel || !list) return;
  const candidates = state.sourceCaseCandidates;
  const allSent = candidates.length > 0 && !state.sourceCaseBatchInFlight
    && candidates.every((candidate) => !candidate.needs_review && sentDuplicateForReview(candidate.review, candidate.candidate_intake));
  $("#source-travel-controls")?.classList.toggle("hidden", allSent);
  panel.classList.toggle("hidden", candidates.length <= 1);
  if (candidates.length <= 1) {
    list.innerHTML = "";
    return;
  }
  const readyCount = candidates.filter((candidate) => sourceCaseReadiness(candidate).ready).length;
  $("#source-email-correction")?.classList.toggle("hidden", allSent || !candidates.some((candidate) => ["duplicate", "active_draft"].includes(candidate.review?.status)));
  $("#source-case-heading").textContent = `${candidates.length} cases found in this source`;
  const hasPaperSubmission = allSent && candidates.some(candidate => duplicateSubmissionWording(candidate.review?.duplicate).paper);
  const allPaperSubmissions = hasPaperSubmission && candidates.every(candidate => duplicateSubmissionWording(candidate.review?.duplicate).paper);
  $("#source-case-summary").textContent = allSent ? `All ${candidates.length} requests in this source were already ${allPaperSubmissions ? "submitted on paper" : hasPaperSubmission ? "submitted" : "sent"}.`
    : `${readyCount} of ${candidates.length} ready. Review each case below; each will have its own fee-request PDF.`;
  $("#source-case-next-action").textContent = allSent ? `No further answers or new requests are needed for this source. You can view each ${hasPaperSubmission ? "completed" : "sent"} request below.`
    : sourceTravelBlockedReason() || (state.sourceCaseBatchInFlight
    ? "Checking every case with the normal review before adding them. No documents are being created."
    : readyCount === candidates.length
      ? "All cases are ready for the queue. Add them together, then check the batch and review its PDF step."
      : "Open each case that needs attention and resolve its questions or edited details before adding this source to the batch.");
  list.innerHTML = candidates.map((candidate, index) => {
    const selected = index === state.sourceCaseSelectedIndex;
    const { status, ready } = sourceCaseReadiness(candidate);
    const intake = candidate.candidate_intake;
    const sentRecord = !candidate.needs_review ? sentDuplicateForReview(candidate.review, intake) : null;
    const label = sentRecord?.case_number || intake.case_number || intake.raw_case_number || "Unclear case";
    const details = sentRecord ? [sentRecord.service_date, sentRecord.service_place].filter(Boolean).join(" · ")
      : `${intake.service_date || "date needs review"} · ${intake.service_place || "place needs review"} · ${claimModeLabel(intake)}`;
    return `<li class="source-case-row${selected ? " is-current" : ""}">
      <div><strong>${escapeHtml(label)}</strong><small>${escapeHtml(details)}</small>
        <span class="status-chip ${ready ? "ready" : "blocked"}">${escapeHtml(sentRecord ? duplicateSubmissionWording(sentRecord).label : status.replaceAll("_", " "))}</span></div>
      <button type="button" class="mini-button" data-review-source-case="${index}" aria-pressed="${selected ? "true" : "false"}"${state.sourceCaseBatchInFlight || state.pendingPreparationRevision !== null ? " disabled" : ""}>${selected ? "Reviewing" : "Review case"} ${index + 1}</button>
    </li>`;
  }).join("");
  const button = $("#add-source-cases-to-batch");
  if (button) button.textContent = `Add all ${candidates.length} cases to batch`;
  syncActionGates();
}

function selectSourceCase(index, { persist = true, focus = true } = {}) {
  if (!Number.isInteger(index) || !state.sourceCaseCandidates[index]) return;
  if (persist) persistCurrentSourceCase();
  const candidate = state.sourceCaseCandidates[index];
  state.sourceCaseSelectedIndex = index;
  state.currentIntake = cloneIntake(candidate.candidate_intake);
  state.lastReview = null;
  fillFormFromIntake(state.currentIntake);
  $("#numbered-answers").value = candidate.answers || "";
  applyReview(sourceCaseDisplayReview(candidate), { openDrawer: false, saveSourceCase: false });
  renderSourceEvidence(state.lastReview);
  renderSourceCaseList();
  if (focus) focusHomeReviewCard();
}

function clearSourceCaseReview() {
  if ($("#source-correction-reason")) $("#source-correction-reason").value = "";
  state.sourceCaseCandidates = [];
  state.sourceCaseSelectedIndex = null;
  state.sourceCaseBatchInFlight = false;
  state.sourceTravelChoice = null;
  renderSourceCaseList();
}

function sourceCaseDetailsChanged() {
  if (!selectedSourceCase()) return;
  persistCurrentSourceCase({ mergeForm: true });
  if (selectedSourceCase().needs_review) {
    if (state.sourceTravelChoice?.mode === "shared") state.sourceCaseCandidates.forEach((candidate) => { candidate.needs_review = true; });
    state.batchPreflight = null;
    state.workflowStale = true;
    refreshHomeWorkflow();
    renderNextSafeAction(sourceCaseDisplayReview(selectedSourceCase()).next_safe_action);
  }
  renderSourceCaseList();
  renderBatchPreflight();
}

function sourceCasesNeedQueueRefresh() {
  if (state.sourceCaseCandidates.length <= 1) return false;
  if (sourceTravelBlockedReason()) return true;
  return state.sourceCaseCandidates.some((candidate) => {
    if (!sourceCaseReadiness(candidate).ready) return true;
    const queued = state.batchIntakes.find((intake) => batchIntakeKey(intake) === batchIntakeKey(candidate.candidate_intake));
    return !queued || JSON.stringify(queued) !== JSON.stringify(candidate.candidate_intake);
  });
}

function queueReviewedIntake(intake, previousKey = "") {
  const key = batchIntakeKey(intake);
  if (previousKey && previousKey !== key) {
    const previousIndex = state.batchIntakes.findIndex((queued) => batchIntakeKey(queued) === previousKey);
    if (previousIndex >= 0) state.batchIntakes.splice(previousIndex, 1);
  }
  const existingIndex = state.batchIntakes.findIndex((queued) => batchIntakeKey(queued) === key);
  if (existingIndex >= 0) {
    state.batchIntakes[existingIndex] = cloneIntake(intake);
    state.batchSelectedIndex = existingIndex;
  } else {
    state.batchIntakes.push(cloneIntake(intake));
    state.batchSelectedIndex = state.batchIntakes.length - 1;
  }
}

async function addSourceCasesToBatch() {
  persistCurrentSourceCase();
  if (state.sourceCaseBatchInFlight) return null;
  if (reconcileSourceTravelChoice()) throw new Error("The shared trip choice has been applied to the corrected visit details. Use Review all case choices before adding this source; the batch queue was unchanged.");
  if (sourceTravelBlockedReason() || state.sourceCaseCandidates.length <= 1 || !state.sourceCaseCandidates.every((candidate) => sourceCaseReadiness(candidate).ready)) {
    renderSourceCaseList();
    throw new Error(sourceTravelBlockedReason() || "Resolve and review every case in this source before adding them together.");
  }
  const capturedRevision = state.workflowRevision;
  state.sourceCaseBatchInFlight = true;
  renderSourceCaseList();
  try {
    const reviewed = await reviewSourceCaseCandidates(state.sourceCaseCandidates,
      (intake) => requestJson("/api/review", { method: "POST", body: JSON.stringify({ intake }) }),
      () => isWorkflowResponseCurrent(capturedRevision, state.workflowRevision));
    if (!reviewed) return null;
    state.sourceCaseCandidates = reviewed;
    requireReviewedSharedTravelChoice(reviewed);
    const blockedIndex = reviewed.findIndex((candidate) => !sourceCaseReadiness(candidate).ready);
    if (blockedIndex >= 0) {
      selectSourceCase(blockedIndex, { persist: false });
      throw new Error("A case needs attention after the fresh check. Resolve it before adding this source; the batch queue was unchanged.");
    }
    const duplicateIndices = duplicateSourceCaseIndices(reviewed);
    if (duplicateIndices.length) {
      selectSourceCase(duplicateIndices[0], { persist: false });
      throw new Error(`Source rows ${duplicateIndices.map((index) => index + 1).join(", ")} have the same case, service date and period. Correct the case details and review them again; the batch queue was unchanged.`);
    }
    clearPreparedArtifacts("source cases added to batch queue");
    reviewed.forEach((candidate) => {
      queueReviewedIntake(candidate.candidate_intake, candidate.queued_key);
      candidate.queued_key = batchIntakeKey(candidate.candidate_intake);
    });
    state.batchPreflight = null;
    $("#batch-packet-mode").checked = false;
    selectSourceCase(state.sourceCaseSelectedIndex || 0, { persist: false, focus: false });
    renderBatchQueue();
    $("#batch-queue-panel").classList.remove("hidden");
    $("#toggle-advanced-workflow").textContent = "Hide batch tools";
    setStatus("ready", `${reviewed.length} source cases added; ${state.batchIntakes.length} requests are queued for separate PDFs.`);
    showAlert("The queue is ready for its non-writing batch check. No PDFs or draft payloads were created.", "recorded");
    $("#batch-queue-panel").scrollIntoView({ behavior: "smooth", block: "start" });
    $("#preflight-batch-intakes").focus({ preventScroll: true });
    return reviewed;
  } finally {
    state.sourceCaseBatchInFlight = false;
    renderSourceCaseList();
  }
}

function currentBatchPacketMode() {
  return Boolean($("#batch-packet-mode")?.checked);
}

function currentBatchEmailGrouping(packetMode = currentBatchPacketMode()) {
  if (packetMode) return "individual";
  const value = $("#batch-email-grouping")?.value;
  return ["individual", "manual_visit"].includes(value) ? value : "source";
}

function renderBatchEmailGrouping() {
  const select = $("#batch-email-grouping");
  if (!select) return;
  if (!select.value) select.value = "source";
  select.disabled = currentBatchPacketMode() || state.serverConnection?.connected === false;
  $("#batch-email-grouping-note").textContent = currentBatchPacketMode()
    ? "Packet mode combines the PDFs into one attachment. Turn it off to keep each request as a separate PDF."
    : currentBatchEmailGrouping() === "source"
    ? "Requests from the same source PDF or photo go in one email to their reviewed recipient. Each request keeps its own PDF; different sources stay separate."
    : currentBatchEmailGrouping() === "manual_visit"
    ? "Selecting this confirms the queued manual requests belong to one visit: same date, venue and recipient, with travel claimed once. Each request keeps its own PDF. Run batch preflight before preparing."
    : "Each request has its own email and PDF.";
}

function batchPreflightSignature(packetMode = currentBatchPacketMode(), intakes = state.batchIntakes, emailGrouping = currentBatchEmailGrouping(packetMode)) {
  return JSON.stringify({
    packet_mode: Boolean(packetMode),
    email_grouping: emailGrouping,
    intakes: (Array.isArray(intakes) ? intakes : []).map(cloneIntake),
  });
}

function hasCurrentReadyBatchPreflight() {
  return !sourceCasesNeedQueueRefresh() && state.batchPreflight?.status === "ready"
    && state.batchPreflight?.request_signature === batchPreflightSignature();
}

function pathBasename(value) {
  const text = String(value || "").trim();
  if (!text) return "";
  return text.split(/[\\/]/).filter(Boolean).pop() || text;
}

const SUPPORTING_ATTACHMENT_EMAIL_BODY = `Bom dia,

Venho por este meio, requerer o pagamento dos honorários devidos, em virtude de ter sido nomeado intérprete.

Poderão encontrar o requerimento de honorários e o(s) documento(s) comprovativo(s) em anexo.

Melhores cumprimentos,

Example Interpreter`;

function defaultSupportingAttachmentEmailBody(intake = null) {
  const data = personalProfilesData();
  const selectedId = String(intake?.personal_profile_id || $("#personal_profile_id")?.value || data.primary_profile_id || "").trim();
  const profiles = Array.isArray(data.profiles) ? data.profiles : [];
  const activeProfile = profiles.find((item) => item?.id === selectedId) || data.main_profile || profiles[0] || null;
  const signature = activeProfile ? personalProfileName(activeProfile) : "Example Interpreter";
  return SUPPORTING_ATTACHMENT_EMAIL_BODY.replace("Example Interpreter", signature || "Example Interpreter");
}

function normalizeAttachmentList(value) {
  if (!value) return [];
  const values = Array.isArray(value) ? value : [value];
  return values.map((item) => String(item || "").trim()).filter(Boolean);
}

function ensureSupportingAttachmentEmailBody(intake) {
  if (!intake) return intake;
  const attachments = normalizeAttachmentList(intake.additional_attachment_files);
  if (attachments.length && !String(intake.email_body || "").trim()) {
    intake.email_body = defaultSupportingAttachmentEmailBody(intake);
  }
  return intake;
}

function mergeSupportingAttachmentsIntoIntake(intake, attachments = [], emailBody = "", emailSubject = "") {
  const target = { ...(intake || {}) };
  const existing = normalizeAttachmentList(target.additional_attachment_files);
  const incoming = normalizeAttachmentList(attachments);
  const merged = Array.from(new Set([...existing, ...incoming]));
  if (merged.length) {
    target.additional_attachment_files = merged;
  }
  if (emailBody && !String(target.email_body || "").trim()) {
    target.email_body = emailBody;
  }
  if (emailSubject && !String(target.email_subject || "").trim()) {
    target.email_subject = emailSubject;
  }
  return ensureSupportingAttachmentEmailBody(target);
}

function sourceEmailTextForIntake(intake, previous) {
  // Email wording belongs to one request, not every case found in its photo.
  if (!previous?.source_sha256 || previous.source_sha256 !== intake?.source_sha256) return {};
  const identity = (row) => ["case_number", "service_date", "service_period_label"].map((key) => String(row?.[key] || "").trim().toUpperCase());
  const before = identity(previous), after = identity(intake);
  if (!before[0] || !before[1] || before.some((value, index) => value !== after[index])) return {};
  return { email_body: previous.email_body || "", email_subject: previous.email_subject || "" };
}

function renderSupportingAttachmentList() {
  const list = $("#supporting-attachment-list");
  if (!list) return;
  const attachments = normalizeAttachmentList(state.currentIntake?.additional_attachment_files);
  if (!attachments.length) {
    list.className = "supporting-attachment-list is-empty";
    list.textContent = "No supporting attachments yet.";
    return;
  }
  list.className = "supporting-attachment-list";
  list.innerHTML = attachments.map((file) => `
    <div class="supporting-attachment-item">
      <span>${escapeHtml(pathBasename(file))}</span>
      <code>${escapeHtml(file)}</code>
    </div>
  `).join("");
}

function addSupportingAttachmentToIntake(attachment) {
  const storedPath = String(attachment?.stored_path || "").trim();
  if (!storedPath) {
    throw new Error("Supporting attachment upload did not return a stored file path.");
  }
  if (!state.currentIntake) {
    state.currentIntake = removeEmpty(collectProfilePayload()) || {};
  }
  state.currentIntake = mergeSupportingAttachmentsIntoIntake(state.currentIntake, [storedPath]);
  clearPreparedArtifacts("supporting attachments changed");
  sourceCaseDetailsChanged();
  renderSupportingAttachmentList();
  syncActionGates();
  return state.currentIntake;
}

async function uploadSupportingAttachments(files) {
  const attachmentFiles = Array.from(files || []).filter(Boolean);
  if (!attachmentFiles.length) {
    throw new Error("Choose at least one supporting declaration or proof file first.");
  }
  if (!state.currentIntake) {
    if (!await buildIntakeFromProfile()) return null;
  }
  const captured = { revision: state.workflowRevision };
  const uploaded = [];
  for (const file of attachmentFiles) {
    const form = new FormData();
    form.append("file", file);
    const data = await requestWorkflowUpload("/api/attachments/upload", form, captured);
    if (!data) return null;
    addSupportingAttachmentToIntake(data.attachment);
    // Adding our own attachment invalidates prepared artifacts. Carry only that
    // revision forward; edits, source changes and resets invalidate the next await.
    captured.revision = state.workflowRevision;
    uploaded.push(data);
  }
  const count = uploaded.length;
  setDropStatus(`Added ${count} supporting attachment${count === 1 ? "" : "s"} for the draft payload.`, "ready");
  showAlert(`Added ${count} supporting attachment${count === 1 ? "" : "s"}. The email body now mentions the supporting document(s).`, "recorded");
  return uploaded;
}

function supportingAttachmentFiles(record) {
  if (!record) return [];
  const explicit = normalizeAttachmentList(record.additional_attachment_files);
  if (explicit.length) return explicit;
  const files = normalizeAttachmentList(record.attachment_files);
  const pdf = String(record.pdf || "").trim();
  if (!files.length) return [];
  if (!pdf) return files.slice(1);
  return files.filter((file) => file !== pdf);
}

function buildPacketRecordObject(packet) {
  return {
    payload: packet?.draft_payload || "",
    draft_id: "<paste Gmail draft id>",
    message_id: "<paste Gmail message id>",
    thread_id: "<paste Gmail thread id>",
    status: "active",
    gmail_tool: "_create_draft",
    send_allowed: false,
    underlying_requests: packet?.underlying_requests || [],
  };
}

function buildPacketRecordCommand(packet) {
  const payload = packet?.draft_payload || "<packet draft payload path>";
  return `python scripts/record_gmail_draft.py --payload "${payload}" --draft-id <draft-id> --message-id <message-id> --thread-id <thread-id>`;
}

function renderPacketRecordHelper(packet) {
  if (!packet) return "";
  const recordObject = buildPacketRecordObject(packet);
  const command = buildPacketRecordCommand(packet);
  const blockers = packet.underlying_requests || [];
  return `
    <div class="packet-record-helper">
      <div class="result-header">
        <div>
          <strong>Packet draft recording helper</strong>
          <p>After Gmail _create_draft returns IDs, use this to record the packet draft and all underlying duplicate blockers together.</p>
        </div>
        <span class="status-chip info">Record</span>
      </div>
      <div class="button-row compact-button-row">
        <button type="button" class="mini-button" data-copy-packet-record="json">Copy packet record JSON</button>
        <button type="button" class="mini-button" data-copy-packet-record="command">Copy packet record command</button>
      </div>
      <strong>Record command</strong>
      <pre class="draft-args">${escapeHtml(command)}</pre>
      <strong>Record JSON</strong>
      <pre class="draft-args">${escapeHtml(JSON.stringify(recordObject, null, 2))}</pre>
      <div class="underlying-duplicate-blockers">
        <strong>Underlying duplicate blockers</strong>
        ${blockers.length
          ? `<ul>${blockers.map((request) => {
              const period = request.service_period_label ? ` · ${request.service_period_label}` : "";
              return `<li><code>${escapeHtml(request.case_number || "case pending")}</code> · ${escapeHtml(request.service_date || "date pending")}${escapeHtml(period)}</li>`;
            }).join("")}</ul>`
          : "<p>No underlying requests returned for this packet.</p>"}
      </div>
    </div>
  `;
}

function getByPath(source, path) {
  return path.split(".").reduce((value, key) => {
    if (value && Object.prototype.hasOwnProperty.call(value, key)) {
      return value[key];
    }
    return undefined;
  }, source);
}

function firstStringAtPath(source, paths) {
  for (const path of paths) {
    const value = getByPath(source, path);
    if (typeof value === "string" && value.trim()) return value.trim();
  }
  return "";
}

function parseJsonFromText(text) {
  try {
    return JSON.parse(text);
  } catch (_) {
    const candidates = [];
    for (let index = 0; index < text.length; index += 1) {
      const ch = text[index];
      if (ch !== "{" && ch !== "[") continue;
      const closeChar = ch === "{" ? "}" : "]";
      const end = text.lastIndexOf(closeChar);
      if (end > index) {
        candidates.push(text.slice(index, end + 1));
      }
    }
    for (const candidate of candidates) {
      try {
        return JSON.parse(candidate);
      } catch (_) {
        // Keep scanning for a balanced JSON block.
      }
    }
  }
  return null;
}

function matchIdText(text, patterns) {
  for (const pattern of patterns) {
    const match = text.match(pattern);
    if (match?.[1]) return match[1].trim().replace(/^[`*"']+|[`*"',;.)]+$/g, "");
  }
  return "";
}

function unwrapGmailDraftObject(parsed) {
  if (!parsed || typeof parsed !== "object") return null;
  if (Array.isArray(parsed)) {
    return parsed.length === 1 && parsed[0] && typeof parsed[0] === "object" ? unwrapGmailDraftObject(parsed[0]) : null;
  }
  if (Array.isArray(parsed.drafts)) {
    return parsed.drafts.length === 1 && parsed.drafts[0] && typeof parsed.drafts[0] === "object" ? parsed.drafts[0] : null;
  }
  return parsed;
}

function isBareGmailMessageObject(parsed) {
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return false;
  return Boolean(parsed.id && !parsed.draft_id && !parsed.draftId && !parsed.DraftID && !parsed.draft && !parsed.Draft && !parsed.message && !parsed.Message && (parsed.threadId || parsed.thread_id || parsed.ThreadID || Array.isArray(parsed.labelIds)));
}

function parseGmailDraftIds(rawText) {
  const text = String(rawText || "").trim();
  if (!text) {
    throw new Error("Paste the Gmail _create_draft response before parsing IDs.");
  }

  const parsed = unwrapGmailDraftObject(parseJsonFromText(text));
  const bareMessage = isBareGmailMessageObject(parsed);
  const ids = {
    draft_id: parsed && !bareMessage ? firstStringAtPath(parsed, [
      "draft_id",
      "draftId",
      "DraftID",
      "draft.id",
      "draft.ID",
      "Draft.ID",
      "Draft.id",
      "result.draft_id",
      "result.draftId",
      "result.DraftID",
      "result.draft.id",
      "result.draft.ID",
      "id",
      "ID",
    ]) : "",
    message_id: parsed ? firstStringAtPath(parsed, [
      "message_id",
      "messageId",
      "MessageID",
      "message.id",
      "message.ID",
      "Message.ID",
      "Message.id",
      "draft.message.id",
      "draft.message.ID",
      "Draft.Message.ID",
      "result.message_id",
      "result.messageId",
      "result.MessageID",
      "result.message.id",
      "result.message.ID",
      "result.draft.message.id",
      ...(bareMessage ? ["id", "ID"] : []),
    ]) : "",
    thread_id: parsed ? firstStringAtPath(parsed, [
      "thread_id",
      "threadId",
      "ThreadID",
      "message.threadId",
      "message.thread_id",
      "message.ThreadID",
      "Message.ThreadID",
      "Message.threadId",
      "Message.thread_id",
      "draft.message.threadId",
      "draft.message.thread_id",
      "draft.message.ThreadID",
      "Draft.Message.ThreadID",
      "result.thread_id",
      "result.threadId",
      "result.ThreadID",
      "result.message.threadId",
      "result.message.thread_id",
      "result.draft.message.threadId",
      "result.draft.message.thread_id",
    ]) : "",
  };

  if (!ids.draft_id) {
    ids.draft_id = matchIdText(text, [
      /(?:^|[\s*-])draft[_\s-]?id[*`"'():=\s]+([A-Za-z0-9_.:-]+)/im,
      /(?:^|[\s*-])draftId[*`"'():=\s]+([A-Za-z0-9_.:-]+)/im,
      /\bdraft\s+created\b(?:\s+with)?[^A-Za-z0-9]*(?:(?:draft[\s_-]*)?id[:=\s]+)?([rR]-[A-Za-z0-9_.:-]+|[rR]\d+[-A-Za-z0-9_.:]*)/i,
    ]);
  }
  if (!ids.message_id) {
    ids.message_id = matchIdText(text, [
      /(?:^|[\s*-])message[_\s-]?id[*`"'():=\s]+([A-Za-z0-9_.:-]+)/im,
      /(?:^|[\s*-])messageId[*`"'():=\s]+([A-Za-z0-9_.:-]+)/im,
      /message\.id[*`"'():=\s]+([A-Za-z0-9_.:-]+)/i,
    ]);
  }
  if (!ids.thread_id) {
    ids.thread_id = matchIdText(text, [
      /(?:^|[\s*-])thread[_\s-]?id[*`"'():=\s]+([A-Za-z0-9_.:-]+)/im,
      /(?:^|[\s*-])threadId[*`"'():=\s]+([A-Za-z0-9_.:-]+)/im,
      /message\.threadId[*`"'():=\s]+([A-Za-z0-9_.:-]+)/i,
    ]);
  }

  if (!ids.draft_id && !ids.message_id && !ids.thread_id) {
    throw new Error("Could not find draft_id, message_id, or thread_id in the pasted Gmail response.");
  }
  return ids;
}

function applyParsedGmailDraftIds(ids) {
  $("#record_draft_id").value = ids.draft_id || "";
  $("#record_message_id").value = ids.message_id || "";
  $("#record_thread_id").value = ids.thread_id || "";
  syncActionGates();
  return ids;
}

function preparedRecordTarget() {
  const target = preparedEmailTargets(state.lastPrepared)[state.preparedEmailTargetIndex] || null;
  if (state.lastPrepared?.email_groups?.length && !state.lastPrepared?.packet
    && !preparedEmailMemberIndices(state.lastPrepared, state.preparedEmailTargetIndex).length) return null;
  return target;
}

function preparedTargetIntake() {
  return preparedEmailMemberReview(state.lastPrepared, [], state.preparedEmailTargetIndex, state.preparedEmailMemberIndex)?.effective_intake || null;
}

function preparedTargetIntakes() {
  return preparedEmailMemberIndices(state.lastPrepared, state.preparedEmailTargetIndex)
    .map((_itemIndex, memberIndex) => preparedEmailMemberReview(state.lastPrepared, [], state.preparedEmailTargetIndex, memberIndex)?.effective_intake)
    .filter(Boolean);
}

function selectedEmailLifecycleBlocked() {
  return Boolean(state.lastPrepared?.email_groups?.length && !state.lastPrepared?.correction_mode
    && state.draftLifecycle && (state.draftLifecycle.can_create_new_draft === false
      || ["blocked", "duplicate", "active_draft", "sent"].includes(state.draftLifecycle.status)));
}

async function copyPreparedDraftArgs() {
  const target = preparedRecordTarget();
  if (!target?.draft_payload) throw new Error("Select a prepared email before copying draft args.");
  await copyText(JSON.stringify(target.gmail_create_draft_args || {}, null, 2));
}

function renderPreparedEmailTarget() {
  const card = $("#prepared-email-target-card");
  const select = $("#prepared-email-target");
  if (!card || !select) return;
  const targets = preparedEmailTargets(state.lastPrepared);
  card.classList.toggle("hidden", !targets.length);
  if (!targets.length) {
    select.innerHTML = "";
    ["#prepared-email-target-summary", "#prepared-email-target-args", "#prepared-email-target-preview", "#prepared-email-target-members"].forEach((id) => { $(id).textContent = ""; });
    $("#prepared-email-member").innerHTML = "";
    return;
  }
  if (!targets[state.preparedEmailTargetIndex]) state.preparedEmailTargetIndex = 0;
  const grouped = Boolean(state.lastPrepared?.email_groups?.length && !state.lastPrepared?.packet);
  select.innerHTML = targets.map((item, index) => {
    const count = preparedEmailMemberIndices(state.lastPrepared, index).length;
    const attachmentCount = item.attachment_count ?? item.gmail_create_draft_args?.attachment_files?.length ?? 0;
    const label = item.packet_mode ? "Combined packet" : grouped ? `${count} request${count === 1 ? "" : "s"}${state.lastPrepared?.email_grouping === "manual_visit" ? " from one manual visit" : item.source_sha256 ? " from one source" : ""}` : item.case_number || `Request ${index + 1}`;
    return `<option value="${index}">${escapeHtml(label)} · ${escapeHtml(item.recipient || item.gmail_create_draft_args?.to || "recipient pending")} · ${escapeHtml(attachmentCount)} attachment${attachmentCount === 1 ? "" : "s"}</option>`;
  }).join("");
  select.value = String(state.preparedEmailTargetIndex);
  select.disabled = targets.length === 1;
  const target = preparedRecordTarget();
  if (!target) {
    $("#prepared-email-target-summary").textContent = "Prepared email membership is incomplete. Prepare the reviewed requests again before drafting.";
    $("#prepared-email-target-members").textContent = "";
    $("#prepared-email-target-args").textContent = "";
    $("#prepared-email-target-preview").textContent = "";
    $("#prepared-email-member").innerHTML = "";
    return;
  }
  const memberIndices = preparedEmailMemberIndices(state.lastPrepared, state.preparedEmailTargetIndex);
  if (state.preparedEmailMemberIndex >= memberIndices.length) state.preparedEmailMemberIndex = 0;
  const members = memberIndices.map((itemIndex) => state.lastPrepared.items[itemIndex]);
  const label = target.packet_mode ? "One packet email" : grouped ? `${members.length} request${members.length === 1 ? "" : "s"} in one email` : target.case_number || "Selected request";
  const files = target.gmail_create_draft_args?.attachment_files || [target.pdf].filter(Boolean);
  $("#recipient-summary").textContent = `${label} · To: ${target.recipient || target.gmail_create_draft_args?.to || "recipient pending"}`;
  $("#draft-text").textContent = target.gmail_create_draft_args?.body || "Review this selected prepared email's exact draft args and PDF below.";
  $("#prepared-email-target-summary").textContent = `${label} to ${target.recipient || target.gmail_create_draft_args?.to || "recipient pending"}. Attachments: ${files.map(pathBasename).join(", ") || "none"}. All draft and recording actions below use this selection and its member requests.`;
  $("#prepared-email-target-args").textContent = JSON.stringify(target.gmail_create_draft_args || {}, null, 2);
  $("#prepared-email-target-members").innerHTML = grouped ? `<strong>Requests included in this email</strong><ul>${memberIndices.map((_itemIndex, memberIndex) => {
    const review = preparedEmailMemberReview(state.lastPrepared, [], state.preparedEmailTargetIndex, memberIndex);
    const intake = review?.effective_intake || {};
    return `<li><strong>${escapeHtml(intake.case_number || "Case pending")} · ${escapeHtml(intake.service_date || "Date pending")}</strong><div>${escapeHtml(claimModeLabel(intake))} · ${escapeHtml(intake.payment_entity || "Payer pending")} · ${escapeHtml(intake.service_place || "Venue pending")}</div><code>${escapeHtml(pathBasename(members[memberIndex]?.pdf))}</code></li>`;
  }).join("")}</ul>` : "";
  const memberSelect = $("#prepared-email-member");
  memberSelect.innerHTML = target.packet_mode ? `<option value="0">Combined packet PDF</option>` : members.map((item, memberIndex) => `<option value="${memberIndex}">${escapeHtml(item.case_number || `Request ${memberIndex + 1}`)} · ${escapeHtml(pathBasename(item.pdf))}</option>`).join("");
  memberSelect.value = String(target.packet_mode ? 0 : state.preparedEmailMemberIndex);
  memberSelect.disabled = target.packet_mode || members.length <= 1;
  const previewItem = target.packet_mode ? target : members[state.preparedEmailMemberIndex] || target;
  const previewUrls = previewItem.png_preview_urls || [];
  $("#prepared-email-target-preview").innerHTML = previewUrls.length
    ? previewUrls.map((url) => `<figure class="pdf-preview-figure"><img class="pdf-preview-image" src="${escapeHtml(safeLocalArtifactUrl(url))}" alt="Selected email PDF for ${escapeHtml(previewItem.case_number || "packet")}"><figcaption>${escapeHtml(pathBasename(previewItem.pdf))} · ${escapeHtml(target.recipient || "")}</figcaption></figure>`).join("")
    : `<p>${escapeHtml(pathBasename(previewItem.pdf) || "Prepared PDF")} — inspect this PDF before drafting.</p>`;
}

function selectPreparedEmailMember(index) {
  const indices = preparedEmailMemberIndices(state.lastPrepared, state.preparedEmailTargetIndex);
  if (!Number.isInteger(index) || index < 0 || index >= indices.length) return false;
  state.preparedEmailMemberIndex = index;
  renderPreparedEmailTarget();
  refreshHomeWorkflow();
  return true;
}

function resetPreparedEmailTargetState() {
  state.lastManualHandoff = null;
  state.locallyRecordedPayload = "";
  state.gmailCreateCompletedPayload = "";
  state.lastGmailCreateConfirmation = null;
  state.draftLifecycle = null;
  ["record_payload", "record_draft_id", "record_message_id", "record_thread_id", "record_supersedes", "record_sent_date", "record_notes", "gmail-response-raw", "correction_reason"].forEach((id) => { $(`#${id}`).value = ""; });
  $("#record_status").value = "active";
  $("#gmail_handoff_reviewed").checked = false;
  renderManualHandoffPacket(null);
  renderGmailApiResult(null);
  renderGmailVerifyResult(null);
  renderDraftLifecycle(null);
  const target = preparedRecordTarget();
  if (target) {
    if (state.recordedPreparedPayloads?.has(target.draft_payload)) state.locallyRecordedPayload = target.draft_payload;
    $("#record_payload").value = target.draft_payload || "";
    $("#record_notes").value = preparedRecordNote(target);
    state.draftLifecycle = target.draft_lifecycle || null;
    if (state.lastPrepared?.correction_mode) {
      const memberIndices = preparedEmailMemberIndices(state.lastPrepared, state.preparedEmailTargetIndex);
      const memberChecks = memberIndices.map((index) => state.lastPrepared.items[index]?.draft_lifecycle || state.lastPrepared.items[index] || {});
      const uniqueRecords = (field) => [...new Map(memberChecks.flatMap((check) => check[field] || [])
        .map((record) => [record.draft_id || JSON.stringify(record), record])).values()];
      $("#correction_reason").value = state.lastPrepared.correction_reason || "";
      $("#record_notes").value = state.lastPrepared.correction_reason || preparedRecordNote(target);
      state.draftLifecycle = { status: "blocked", message: `Replacement prepared for ${memberIndices.length} request(s). ${state.lastPrepared.correction_reason || ""}`,
        active_gmail_drafts: uniqueRecords("active_gmail_drafts"), duplicate_records: uniqueRecords("duplicate_records"),
        replacement_allowed: true, send_allowed: false };
    }
    if (state.draftLifecycle) renderDraftLifecycle(state.draftLifecycle);
  }
}

function selectPreparedEmailTarget(index) {
  if (!Number.isInteger(index) || state.lastPrepared?.packet || !preparedEmailTargets(state.lastPrepared)?.[index]) return false;
  if (index === state.preparedEmailTargetIndex) return true;
  state.preparedEmailTargetIndex = index;
  state.preparedEmailMemberIndex = 0;
  state.workflowRevision += 1;
  resetPreparedEmailTargetState();
  renderPreparedEmailTarget();
  renderNextSafeAction(state.lastPrepared?.next_safe_action || null);
  refreshHomeWorkflow();
  return true;
}

function currentPreparedReviewFields(payloadPath = "") {
  const review = state.lastPrepared?.prepared_review || null;
  if (!review) return {};
  const normalizedPayload = String(payloadPath || "").trim();
  if (normalizedPayload && preparedRecordTarget()?.draft_payload !== normalizedPayload) return {};
  const payloadPaths = Array.isArray(review.payload_paths) ? review.payload_paths : [];
  if (normalizedPayload && payloadPaths.length && !payloadPaths.includes(normalizedPayload)) {
    return {};
  }
  return removeEmpty({
    prepared_manifest: review.manifest,
    prepared_review_token: review.prepared_review_token,
    review_fingerprint: review.review_fingerprint,
  });
}

function renderManualHandoffPacket(packet) {
  const box = $("#manual-handoff-packet");
  if (!box) return;
  if (!packet) {
    box.className = "result-card compact-result hidden";
    box.innerHTML = "";
    return;
  }

  const status = String(packet.status || "ready");
  const chipClass = statusChipClass(status);
  const attachmentNames = Array.isArray(packet.attachment_basenames) ? packet.attachment_basenames : [];
  const hashes = packet.attachment_sha256 && typeof packet.attachment_sha256 === "object"
    ? packet.attachment_sha256
    : {};
  const hashRows = Object.entries(hashes).map(([file, hash]) => (
    `<li><code>${escapeHtml(pathBasename(file))}</code><span>${escapeHtml(hash)}</span></li>`
  )).join("");
  box.className = `result-card compact-result ${chipClass}`;
  box.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(packet.message || "Manual handoff packet ready.")}</strong>
        <p>Copy this prompt into the draft-only Gmail connector, then paste returned IDs back into this drawer.</p>
      </div>
      <span class="status-chip ${chipClass}">${escapeHtml(String(packet.mode || "manual_handoff").replaceAll("_", " "))}</span>
    </div>
    <div class="prepared-meta">
      <div>To: <code>${escapeHtml(packet.to || "")}</code></div>
      <div>Subject: <strong>${escapeHtml(packet.subject || "")}</strong></div>
      <div>Payload: <code>${escapeHtml(packet.payload_path || "")}</code></div>
      <div>Attachments: ${attachmentNames.length ? attachmentNames.map((name) => `<code>${escapeHtml(name)}</code>`).join(" ") : "none"}</div>
      <div>Attachment count: ${escapeHtml(packet.attachment_count || 0)}</div>
    </div>
    ${hashRows ? `
      <details class="attachment-hashes">
        <summary>Attachment hashes</summary>
        <ul>${hashRows}</ul>
      </details>
    ` : ""}
    <strong>Copy-ready handoff prompt</strong>
    <pre class="draft-args">${escapeHtml(packet.copyable_prompt || "")}</pre>
  `;
}

function requestWorkflowJson(url, options, captured) {
  return awaitWorkflowResponse(() => requestJson(url, options), captured, () => ({ revision: state.workflowRevision, prepared: state.lastPrepared }));
}

async function buildManualHandoffPacket() {
  const capturedRevision = state.workflowRevision;
  const capturedPrepared = state.lastPrepared;
  const target = preparedRecordTarget();
  if (!target?.draft_payload) {
    throw new Error("Prepare a PDF and Gmail draft payload before building the manual handoff packet.");
  }
  if (preparedPayloadAlreadyRecorded(target.draft_payload)) throw new Error("This email was already recorded. Review the existing draft in Gmail or Recent Work.");
  if (selectedEmailLifecycleBlocked()) throw new Error("A member request needs correction before another handoff can be built.");
  const data = await requestWorkflowJson("/api/gmail/manual-handoff", {
    method: "POST",
    body: JSON.stringify({
      payload: target.draft_payload,
      ...currentPreparedReviewFields(target.draft_payload),
      ...(state.lastPrepared?.correction_mode ? {
        supersedes: $("#record_supersedes").value.split(",").map((item) => item.trim()).filter(Boolean),
        correction_reason: state.lastPrepared.correction_reason || $("#correction_reason").value.trim(),
      } : {}),
    }),
  }, { revision: capturedRevision, prepared: capturedPrepared });
  if (!data) return null;
  state.lastManualHandoff = data;
  renderManualHandoffPacket(data);
  setStatus(data.status || "ready", data.message || "Manual handoff packet ready.");
  showAlert("Manual handoff packet ready to copy.", "recorded");
  syncActionGates();
  refreshHomeWorkflow();
  renderGuidedStep("review_gmail_draft_args");
  return data;
}

function preparedRecordNote(target) {
  if (target?.group_id) {
    return `Prepared email for ${target.underlying_requests?.length || 1} request(s) with separate PDF attachments.`;
  }
  if (!target) return "";
  if (target.packet_mode) {
    const count = target.underlying_requests?.length || 0;
    return `Prepared packet draft for ${count} underlying request${count === 1 ? "" : "s"}.`;
  }
  const parts = [target.case_number, target.service_date, target.service_period_label].filter(Boolean);
  return `Prepared draft for ${parts.join(" · ") || "reviewed request"}.`;
}

function autofillRecordFormFromPrepared() {
  const target = preparedRecordTarget();
  if (!target?.draft_payload) {
    throw new Error("Prepare a PDF and Gmail draft payload before autofilling the record form.");
  }

  const pastedIds = {
    draftId: $("#record_draft_id").value,
    messageId: $("#record_message_id").value,
    threadId: $("#record_thread_id").value,
  };

  $("#record_payload").value = target.draft_payload;
  $("#record_status").value = "active";
  if (!$("#record_notes").value.trim()) {
    $("#record_notes").value = preparedRecordNote(target);
  }

  $("#record_draft_id").value = pastedIds.draftId;
  $("#record_message_id").value = pastedIds.messageId;
  $("#record_thread_id").value = pastedIds.threadId;
  syncActionGates();
  return target;
}

async function recordFromParsedResponseAndPreparedPayload() {
  if (!$("#gmail_handoff_reviewed")?.checked) {
    throw new Error("Review the PDF preview and exact Gmail args before local recording.");
  }
  const ids = applyParsedGmailDraftIds(parseGmailDraftIds($("#gmail-response-raw").value));
  const target = autofillRecordFormFromPrepared();
  if (!ids.draft_id || !ids.message_id) {
    throw new Error("Parsed Gmail response must include draft_id and message_id before recording locally.");
  }
  const captured = { revision: state.workflowRevision, prepared: state.lastPrepared };
  const data = await recordPreparedDraftFromForm();
  if (!data || !isWorkflowResponseCurrent(captured.revision, state.workflowRevision, captured.prepared, state.lastPrepared)) return null;
  return { ids, target, record: data };
}

function moveBatchIntake(fromIndex, toIndex) {
  const from = Number(fromIndex);
  const to = Number(toIndex);
  if (!Number.isInteger(from) || !Number.isInteger(to)) return false;
  if (from < 0 || from >= state.batchIntakes.length) return false;
  if (to < 0 || to >= state.batchIntakes.length) return false;
  if (from === to) return false;
  const [item] = state.batchIntakes.splice(from, 1);
  state.batchIntakes.splice(to, 0, item);
  state.batchPreflight = null;
  clearPreparedArtifacts("batch queue order changed");
  const selected = state.batchSelectedIndex;
  if (selected === from) {
    state.batchSelectedIndex = to;
  } else if (selected !== null && from < selected && to >= selected) {
    state.batchSelectedIndex = selected - 1;
  } else if (selected !== null && from > selected && to <= selected) {
    state.batchSelectedIndex = selected + 1;
  }
  renderBatchQueue();
  setStatus("ready", "Batch order updated for packet preparation.");
  return true;
}

function renderBatchItemInspector() {
  const card = $("#batch-item-inspector");
  const chip = $("#batch-item-inspector-chip");
  const body = $("#batch-item-inspector-body");
  if (!card || !chip || !body) return;
  const count = state.batchIntakes.length;
  if (!count) {
    state.batchSelectedIndex = null;
    card.className = "result-card packet-item-inspector empty-state";
    chip.textContent = "Select";
    chip.className = "status-chip info";
    body.textContent = "Select `Inspect` on a queued request to review its packet position, recipient, service place, kilometers, and attachment order.";
    return;
  }
  if (state.batchSelectedIndex === null || state.batchSelectedIndex >= count) {
    state.batchSelectedIndex = 0;
  }
  const index = state.batchSelectedIndex;
  const intake = state.batchIntakes[index];
  const attachments = supportingAttachmentFiles(intake);
  const sequence = [
    "Generated requerimento PDF",
    ...attachments.map((file) => pathBasename(file)),
  ];
  card.className = "result-card packet-item-inspector";
  chip.textContent = `Item ${index + 1} of ${count}`;
  chip.className = "status-chip ready";
  body.innerHTML = `
    <div class="inspector-grid">
      <div><span>Case</span><strong>${escapeHtml(intake.case_number || "case pending")}</strong></div>
      <div><span>Service date</span><strong>${escapeHtml(intake.service_date || "date pending")}</strong></div>
      <div><span>Period</span><strong>${escapeHtml(intake.service_period_label || "full service")}</strong></div>
      <div><span>Recipient</span><code>${escapeHtml(intake.recipient_email || "recipient pending")}</code></div>
      <div><span>Payment entity</span><strong>${escapeHtml(intake.payment_entity || "payment entity pending")}</strong></div>
      <div><span>Service place</span><strong>${escapeHtml(intake.service_place || "service place pending")}</strong></div>
      <div><span>Request includes</span><strong>${escapeHtml(claimModeLabel(intake))}</strong></div>
      <div><span>Transport</span><strong>${intake.claim_transport === false ? "Not claimed in this request" : `${escapeHtml(intake.transport?.destination || intake.service_place || "destination pending")} · ${escapeHtml(intake.transport?.km_one_way || "km pending")} km`}</strong></div>
      <div><span>Source</span><strong>${escapeHtml(intake.source_filename || intake.raw_case_number || "manual/reviewed intake")}</strong></div>
    </div>
    <div class="packet-sequence">
      <strong>Packet contents</strong>
      <ol>
        ${sequence.map((label, itemIndex) => (
          `<li>
            <span>${itemIndex === 0 ? "Generated requerimento PDF" : "Supporting attachment"}</span>
            <strong>${escapeHtml(label)}</strong>
          </li>`
        )).join("")}
      </ol>
    </div>
    <div class="supporting-attachments">
      <strong>Supporting attachments</strong>
      ${attachments.length
        ? `<ul>${attachments.map((file) => `<li><code>${escapeHtml(pathBasename(file))}</code></li>`).join("")}</ul>`
        : "<p>No supporting attachments queued for this request.</p>"}
    </div>
  `;
}

function renderBatchQueue() {
  scheduleWorkspaceDraftSave();
  renderBatchEmailGrouping();
  const list = $("#batch-queue-list");
  const chip = $("#batch-count-chip");
  if (!list || !chip) return;
  const count = state.batchIntakes.length;
  chip.textContent = `${count} queued`;
  chip.className = `status-chip ${count ? "ready" : "info"}`;
  if (!count) {
    list.className = "result-card empty-state";
    list.textContent = "No requests queued yet.";
    renderBatchItemInspector();
    renderBatchPreflight();
    syncActionGates();
    return;
  }
  list.className = "result-card batch-list";
  list.innerHTML = state.batchIntakes.map((intake, index) => {
    const period = intake.service_period_label
      ? `${intake.service_period_label}${intake.service_start_time || intake.service_end_time ? ` ${intake.service_start_time || ""}-${intake.service_end_time || ""}` : ""}`
      : "full service";
    return `
      <div class="batch-item ${state.batchSelectedIndex === index ? "is-selected" : ""}" draggable="true" data-batch-index="${index}">
        <div class="batch-item-order">
          <span class="drag-handle" aria-hidden="true">::</span>
          <strong>${index + 1}</strong>
        </div>
        <div class="batch-item-main">
          <strong>${escapeHtml(intake.case_number || "case pending")}</strong>
          <div class="batch-item-meta">
            <span>${escapeHtml(intake.service_date || "date pending")}</span>
            <span>${escapeHtml(period)}</span>
            <span>${escapeHtml(intake.payment_entity || "payment entity pending")}</span>
            <span>${escapeHtml(claimModeLabel(intake))}</span>
            <code>${escapeHtml(intake.recipient_email || "recipient pending")}</code>
          </div>
        </div>
        <div class="batch-item-actions">
          <button type="button" class="mini-button" data-inspect-batch-index="${index}">Inspect</button>
          <button type="button" class="mini-button" data-move-batch-index="${index}" data-move-direction="up" ${index === 0 ? "disabled" : ""}>Move up</button>
          <button type="button" class="mini-button" data-move-batch-index="${index}" data-move-direction="down" ${index === state.batchIntakes.length - 1 ? "disabled" : ""}>Move down</button>
          <button type="button" class="mini-button" data-remove-batch-index="${index}">Remove</button>
        </div>
      </div>
    `;
  }).join("");
  renderBatchItemInspector();
  renderBatchPreflight();
  syncActionGates();
}

function renderBatchPreflight() {
  const card = $("#batch-preflight-result");
  if (!card) return;
  if (sourceCasesNeedQueueRefresh()) {
    card.className = "result-card blocked-card";
    card.textContent = "The current source cases need review or a queue update. Resolve every case, then add all source cases to the batch before its check and PDF step.";
    return;
  }
  const data = state.batchPreflight;
  if (!data) {
    card.className = "result-card empty-state";
    card.textContent = state.batchIntakes.length
      ? "Run a non-writing batch preflight before preparing artifacts."
      : "Add reviewed requests, then run a non-writing batch preflight.";
    return;
  }
  if (data.request_signature !== batchPreflightSignature()) {
    card.className = "result-card blocked-card";
    card.innerHTML = `
      <div class="result-header">
        <div>
          <strong>Batch preflight is stale</strong>
          <p>The batch queue, email grouping or packet mode changed after the last non-writing check. Run batch preflight again before preparing artifacts.</p>
        </div>
        <span class="status-chip blocked">stale</span>
      </div>
    `;
    return;
  }
  const status = data.status || "blocked";
  const items = Array.isArray(data.items) ? data.items : [];
  const blockers = Array.isArray(data.blockers) ? data.blockers : [];
  const packet = data.packet || null;
  card.className = `result-card ${status === "ready" ? "ready-card" : "blocked-card"}`;
  card.innerHTML = `
    <div class="result-header">
      <div>
        <strong>Batch preflight</strong>
        <p>${escapeHtml(data.message || "Preflight checked without writing files.")}</p>
      </div>
      <span class="status-chip ${statusChipClass(status)}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    <div class="data-grid">
      <div><span>Artifact effect</span><strong>${escapeHtml(data.artifact_effect || "none")}</strong></div>
      <div><span>Write allowed</span><strong>${data.write_allowed ? "yes" : "no"}</strong></div>
      <div><span>Send allowed</span><strong>${data.send_allowed ? "yes" : "no"}</strong></div>
      <div><span>Packet mode</span><strong>${data.packet_mode ? "yes" : "no"}</strong></div>
      <div><span>Email grouping</span><strong>${data.packet_mode ? "one packet" : data.email_grouping === "manual_visit" ? "one email for this manual visit" : data.email_grouping === "source" ? "one email per source" : "separate emails"}</strong></div>
    </div>
    ${packet ? `
      <div class="data-item">
        <strong>Packet check</strong>
        <code>${escapeHtml(packet.recipient || packet.status || "")}</code>
        <span>${escapeHtml(packet.message || "")}</span>
      </div>
    ` : ""}
    ${blockers.length ? `
      <div class="supporting-attachments">
        <strong>Blockers</strong>
        <ul>${blockers.map((blocker) => `<li>${escapeHtml(blocker.message || "")}</li>`).join("")}</ul>
      </div>
    ` : ""}
    <div class="supporting-attachments">
      <strong>Queued request checks</strong>
      <ul>
        ${items.map((item) => `
          <li>
            <span class="status-chip ${statusChipClass(item.status || "blocked")}">${escapeHtml(item.status || "blocked")}</span>
            <strong>${escapeHtml(item.case_number || "case pending")}</strong>
            <span>${escapeHtml(item.service_date || "date pending")}</span>
            <code>${escapeHtml(item.recipient || "")}</code>
            <span>${escapeHtml(item.message || "")}</span>
          </li>
        `).join("")}
      </ul>
    </div>
  `;
}

function renderDraftLifecycle(data) {
  const chip = $("#draft-lifecycle-chip");
  const body = $("#draft-lifecycle-body");
  if (!chip || !body) return;
  const lifecycle = data || state.draftLifecycle;
  if (!lifecycle) {
    chip.textContent = "Check";
    chip.className = "status-chip info";
    body.textContent = "No active draft check yet.";
    return;
  }
  const status = lifecycle.status || "clear";
  chip.textContent = status.replaceAll("_", " ");
  chip.className = `status-chip ${statusChipClass(status)}`;
  const active = lifecycle.active_gmail_drafts || [];
  const duplicates = lifecycle.duplicate_records || (lifecycle.duplicate ? [lifecycle.duplicate] : []);
  if (duplicates.length && duplicates.every(record => duplicateSubmissionWording(record).paper)) chip.textContent = "Already submitted on paper";
  const rows = [
    `<div>${escapeHtml(lifecycle.message || "Draft lifecycle checked.")}</div>`,
    `<div>Replacement allowed: <strong>${lifecycle.replacement_allowed ? "yes" : "no"}</strong></div>`,
  ];
  if (Array.isArray(lifecycle.member_checks)) {
    rows.push(`<div><strong>All ${lifecycle.member_checks.length} requests in this email were checked.</strong><ul>${lifecycle.member_checks.map((check) => `<li>${escapeHtml(check.case_number || "Case pending")} · ${escapeHtml(check.service_date || "Date pending")} · <strong>${escapeHtml(check.status || "blocked")}</strong> ${escapeHtml(check.message || "")}</li>`).join("")}</ul></div>`);
  }
  active.forEach((record) => {
    rows.push(`<div class="data-item"><strong>Active draft</strong><code>${escapeHtml(record.draft_id || "")}</code><span>${escapeHtml(record.recipient || "")}</span></div>`);
  });
  duplicates.forEach((record) => {
    rows.push(`<div class="data-item"><strong>${escapeHtml(historyStatusLabel(record, "duplicate"))}</strong><code>${escapeHtml(record.draft_id || record.pdf || "")}</code><span>${escapeHtml(record.recipient_email || record.recipient || "")}</span></div>`);
  });
  body.innerHTML = rows.join("");
  if (active.length && !$("#record_supersedes").value) {
    $("#record_supersedes").value = active.map((record) => record.draft_id).filter(Boolean).join(", ");
  } else if (!active.length && duplicates.length && !$("#record_supersedes").value) {
    $("#record_supersedes").value = duplicates.map((record) => record.draft_id).filter(Boolean).join(", ");
  }
}

function displayValue(value, fallback = "Needs answer") {
  const text = String(value || "").trim();
  return text || fallback;
}

function beginnerField(label, value, confidence = "") {
  const empty = !String(value || "").trim();
  return `<li class="${empty ? "needs-answer" : "found"}"><strong>${escapeHtml(label)}:</strong> ${escapeHtml(displayValue(value))}${confidence ? ` <span class="field-confidence">${escapeHtml(confidence)}</span>` : ""}</li>`;
}

function renderBeginnerFacts(data, intake, { editable = true } = {}) {
  const rows = beginnerReviewFacts(data, intake).map((fact) => `
    <li class="review-fact-row">
      <div>
        <strong>${escapeHtml(fact.label)}</strong>
        <span class="review-fact-value">${escapeHtml(displayValue(fact.value))}</span>
        <small class="review-fact-origin ${escapeHtml(fact.origin.kind)}">${escapeHtml(fact.origin.label)}</small>
      </div>
      ${editable && fact.editable !== false ? `<button type="button" class="mini-button" data-review-correct-field="${escapeHtml(fact.field)}" aria-label="Edit ${escapeHtml(fact.label.toLowerCase())}">Edit</button>` : ""}
    </li>
  `).join("");
  return `
    <section class="beginner-key-facts" aria-label="Check key facts">
      <strong>Check key facts</strong>
      <p>AI-read values and suggestions still need checking against the original source. Payment entity and recipient can differ from the service place.</p>
      <ul>${rows}<li class="review-fact-row"><div><strong>Request includes</strong><span class="review-fact-value">${escapeHtml(claimModeLabel(intake))}</span><small class="review-fact-origin confirmed">Your request choice</small></div></li></ul>
      <small>${editable ? "Edit a detail, then use Review recovered details to check the request again." : "These facts belong to the selected prepared request. Review the relevant source before correcting details and preparing again."}</small>
    </section>
  `;
}

function focusReviewCorrection(field) {
  if (!["case_number", "service_date", "payment_entity", "service_place", "recipient_email"].includes(field)) return false;
  const input = document.getElementById(field);
  const details = input?.closest(".advanced-intake-fields");
  if (!input || !details) return false;
  details.open = true;
  input.scrollIntoView({ behavior: "smooth", block: "center" });
  input.focus({ preventScroll: true });
  return true;
}

function reviewIntakeForDisplay(data = {}) {
  return data.effective_intake || data.intake || data.candidate_intake || state.currentIntake || {};
}

function renderMetadataDateActions(intake, questions) {
  const metadataDate = String(intake.photo_metadata_date || "").trim();
  if (!metadataDate || !questionNeedsServiceDate(questions) || String(intake.service_date || "").trim()) {
    return "";
  }
  const label = shortDateLabel(metadataDate);
  return `
    <div class="date-confirmation-actions" data-date-confirmation-actions="true">
      <strong>Is ${escapeHtml(label)} the service date?</strong>
      <p>${claimMode(intake) === "travel_only" ? "The photo metadata suggests this date. Confirm it only if you attended the visit then." : "The photo metadata suggests this date. Confirm it only if the interpreting service happened then."}</p>
      <div class="button-row compact-button-row">
        <button type="button" class="mini-button primary-mini-button" data-confirm-metadata-service-date="${escapeHtml(metadataDate)}">Use ${escapeHtml(label)}</button>
        <button type="button" class="mini-button" data-focus-date-answer="true">Enter another date</button>
        <button type="button" class="mini-button" data-not-sure-date="true">Not sure yet</button>
      </div>
    </div>
  `;
}

function renderInlineAnswerPanel(questions) {
  if (!questions.length) return "";
  const placeholder = questions.slice(0, 4).map(questionAnswerExample).join("\n") || "1. short answer";
  return `
    <div class="inline-answer-panel">
      <label for="home-numbered-answers">Type your numbered answers</label>
      <textarea id="home-numbered-answers" rows="3" placeholder="${escapeHtml(placeholder)}"></textarea>
      <div class="button-row compact-button-row">
        <button type="button" id="home-apply-numbered-answers" disabled aria-disabled="true">Apply answers</button>
        <button type="button" class="mini-button" data-open-review-drawer="true">More details</button>
      </div>
      <p class="field-hint">Short answers are enough. The app will rerun the normal duplicate and draft-safety checks after applying them.</p>
    </div>
  `;
}

function currentWorkflowGuidance(data = {}) {
  const target = preparedRecordTarget();
  return projectWorkflowGuidance({
    status: data.status || "idle",
    hasPrepared: Boolean(target?.draft_payload),
    handoffReady: Boolean(state.lastManualHandoff?.copyable_prompt),
    recorded: Boolean(target?.draft_payload && state.locallyRecordedPayload === target.draft_payload),
    stale: state.workflowStale,
    preparing: state.pendingPreparationRevision === state.workflowRevision,
  });
}

function refreshHomeWorkflow() {
  scheduleWorkspaceDraftSave();
  const review = state.lastReview || {};
  const preparedReview = preparedEmailMemberReview(state.lastPrepared,
    [review, ...state.sourceCaseCandidates.map((candidate) => candidate.review)], state.preparedEmailTargetIndex, state.preparedEmailMemberIndex);
  if (preparedReview) {
    updateHomeReviewCard(preparedReview);
    return;
  }
  updateHomeReviewCard({
    ...review,
    intake: state.currentIntake || review.intake || review.effective_intake || {},
    effective_intake: state.currentIntake || review.effective_intake || review.intake || {},
    case_number: state.currentIntake?.case_number || review.case_number || "",
    service_date: state.currentIntake?.service_date || review.service_date || "",
    recipient: state.currentIntake?.recipient_email || review.recipient || "",
  });
}

function sourceSafetyLine(data = {}) {
  const workflow = currentWorkflowGuidance(data);
  const status = String(data.status || "").replaceAll("_", " ") || "waiting";
  const blocked = workflow.phase === "review" ? data.status && data.status !== "ready" : workflow.phase === "stale";
  return `
    <div class="source-safety-line ${blocked ? "blocked" : "ready"}">
      <strong>${workflow.phase === "review" ? blocked ? "Paused safely" : "Ready for preview" : escapeHtml(workflow.headline)}</strong>
      <span>${escapeHtml(workflow.safety)}${workflow.phase === "review" ? ` Review status: ${escapeHtml(status)}.` : ""}</span>
    </div>
  `;
}

function renderBeginnerQuestionFocus(questions, extraActions = "") {
  if (!questions.length) return "";
  const items = questions.map((question) => `
    <li>
      <span>${escapeHtml(String(question.number || ""))}</span>
      <div>
        <strong>${escapeHtml(questionFieldLabel(question))}</strong>
        <p>${escapeHtml(question.question || "Answer this missing detail.")}</p>
        <small>Example: ${escapeHtml(questionAnswerExample(question))}</small>
      </div>
    </li>
  `).join("");
  return `
    <section class="beginner-question-focus" aria-label="Answer missing questions">
      <div class="beginner-question-focus-header">
        <span>Do this now</span>
        <strong>Answer these questions</strong>
        <p>Short answers are enough. Questions first; evidence stays below.</p>
      </div>
      <ol class="beginner-question-list">
        ${items}
        <li class="is-answer-box">${renderInlineAnswerPanel(questions)}</li>
      </ol>
      ${extraActions}
    </section>
  `;
}

function renderBeginnerOutcomeBanner(data, intake, questions) {
  const workflow = currentWorkflowGuidance(data);
  const status = String(data.status || "review");
  const foundLabels = beginnerFoundLabels(data, intake);
  const neededLabels = beginnerNeededLabels(questions);
  const statusClass = ["ready", "prepared", "recorded"].includes(status) ? "ready" : status === "error" ? "error" : questions.length || workflow.phase === "stale" ? "blocked" : "info";
  let headline = "I found the source details and stopped for review before creating anything.";
  if (questions.length) {
    headline = `I found ${foundLabels.length ? humanList(foundLabels.slice(0, 3)) : "some details"}, but I still need ${questions.length} answer${questions.length === 1 ? "" : "s"} before PDF creation.`;
  } else if (status === "ready") {
    headline = "I found enough reviewed details to move to PDF preview.";
  } else if (status === "set_aside") {
    headline = "This source may not be an in-person interpreting request, so I set it aside before creating anything.";
  } else if (status === "excluded") {
    headline = data.message || "Already handled — confirmed by you. No new PDF or Gmail draft was created.";
  } else if (["duplicate", "active_draft"].includes(status)) {
    headline = state.sentDuplicateStoppedReview === data
      ? `Stopped: this fee request was already ${duplicateSubmissionWording(data.duplicate).verb}. No new PDF or Gmail draft was created.`
      : "This request may already exist, so I stopped before creating another PDF or draft.";
  } else if (status === "error") {
    headline = "I could not review this source yet. Check the message below and try again.";
  }
  const foundText = foundLabels.length
    ? `Found: ${humanList(foundLabels.slice(0, 5))}.`
    : "Found: source evidence that still needs review.";
  if (workflow.phase !== "review") headline = workflow.headline;
  const neededText = workflow.phase !== "review"
    ? workflow.needed
    : neededLabels.length
    ? `Still needed: ${humanList(neededLabels.slice(0, 5))}.`
    : (status === "ready" ? "Still needed: preview the PDF before any draft step." : "Still needed: review the next safe action.");
  return `
    <div class="beginner-outcome-banner ${statusClass}">
      <span>What happened</span>
      <strong>${escapeHtml(headline)}</strong>
      <p>${escapeHtml(foundText)} ${escapeHtml(neededText)}</p>
      <small>${escapeHtml(workflow.safety)}</small>
    </div>
  `;
}

function duplicateSubmissionWording(record) {
  const status = String(record?.status || "").trim().toLowerCase() || "sent";
  const paper = status === "sent" && record?.submission_channel === "paper"
    && record?.submission_evidence === "user_confirmed";
  return { paper, verb: paper ? "submitted on paper" : "sent",
    label: paper ? "Already submitted on paper" : "Already sent" };
}

function sentHistorySummary(data, record) {
  const wording = duplicateSubmissionWording(record);
  const sourceHistory = data.source_history_identity;
  const facts = [
    ["Case", record.case_number],
    ["Service date", record.service_date],
    ["Service period", record.service_period_label],
    ["Sent on", wording.paper ? "" : record.sent_date],
    ["Recipient", record.recipient_email || record.recipient],
    ["Payment entity", record.payment_entity],
    ["Service place", record.service_place],
  ].filter(([_label, value]) => String(value || "").trim());
  const stopped = state.sentDuplicateStoppedReview?.duplicate === record;
  return `<div class="source-review-wizard" data-sent-history-summary="true">
    <div class="source-review-title"><div><span>${wording.paper ? "Matched paper submission" : "Matched sent request"}</span><strong>${wording.label}</strong></div><span class="status-chip blocked">${wording.label}</span></div>
    <div class="beginner-outcome-banner blocked"><span>What happened</span>
      <strong>${stopped ? `Stopped: this fee request was already ${wording.verb}. No new PDF or Gmail draft was created.` : `This fee request was already ${wording.verb}. Another PDF or Gmail draft is blocked.`}</strong>
      <p>No further answers are needed for this ${wording.paper ? "submitted" : "sent"} request.</p>
      ${sourceHistory ? `<p><strong>Source service identity — history check only:</strong> ${escapeHtml(sourceHistory.case_number)} on ${escapeHtml(sourceHistory.service_date)}. The intake date has not been changed.</p>` : ""}
    </div>
    <section class="beginner-key-facts" aria-label="${wording.paper ? "Matched paper submission details" : "Matched sent request details"}">
      <strong>${wording.paper ? "Recorded paper submission" : "Recorded sent details"}</strong><p>These details come from the matching ${wording.paper ? "paper-submission" : "sent-history"} record.</p>
      <ul>${facts.map(([label, value]) => `<li class="review-fact-row"><div><strong>${escapeHtml(label)}</strong><span class="review-fact-value">${escapeHtml(value)}</span></div></li>`).join("")}</ul>
    </section>
  </div>`;
}

function renderBeginnerReviewSummary(data) {
  const workflow = currentWorkflowGuidance(data);
  const sentRecord = workflow.phase === "review" ? sentDuplicateForReview(data) : null;
  if (sentRecord) return sentHistorySummary(data, sentRecord);
  if (workflow.phase === "review" && data.status === "excluded" && data.exclusion) {
    const facts = [["Case number", data.exclusion.case_number], ["Service date", data.exclusion.service_date],
      ["Service period", data.exclusion.service_period_label]].filter(([_label, value]) => value);
    return `<div class="source-review-wizard" data-excluded-request-summary="true">
      <div class="beginner-outcome-banner blocked"><span>Saved decision</span>
        <strong>${escapeHtml(data.next_safe_action?.title || "Already handled — confirmed by you")}</strong>
        <p>${escapeHtml(data.message)}</p><p>No further answers are needed. PDF and Gmail draft creation are blocked.</p>
      </div>
      <section class="beginner-key-facts" aria-label="Excluded request details"><ul>
        ${facts.map(([label, value]) => `<li class="review-fact-row"><div><strong>${escapeHtml(label)}</strong><span class="review-fact-value">${escapeHtml(value)}</span></div></li>`).join("")}
      </ul></section></div>`;
  }
  const questions = workflow.phase === "review" && Array.isArray(data.questions) ? data.questions : [];
  const intake = reviewIntakeForDisplay(data);
  const readyForPdf = workflow.phase === "review" && data.status === "ready" && questions.length === 0;
  const recipient = data.recipient || intake.recipient_email || "";
  const servicePlace = intake.service_place || "";
  const profile = intake.auto_profile?.profile_key || intake.service_profile_key || "";
  const metadataDate = intake.photo_metadata_date || "";
  const found = [
    beginnerField("Case", data.case_number || intake.case_number),
    beginnerField("Service date", data.service_date || intake.service_date || metadataDate, intake.service_date ? "" : metadataDate ? "needs confirmation" : ""),
    beginnerField("Service place", servicePlace),
    beginnerField("Recipient", recipient),
    profile ? beginnerField("Profile", profile) : "",
    beginnerField("Status", String(data.status || "").replaceAll("_", " ")),
  ].filter(Boolean).join("");
  const needs = questions.length
    ? questions.map((question) => `<li><strong>${escapeHtml(String(question.number || ""))}.</strong> ${escapeHtml(question.question || "")}</li>`).join("")
    : `<li>${escapeHtml(workflow.phase !== "review" ? workflow.needed : data.status === "ready" ? "No missing review questions." : "Upload or review the source to see the next question.")}</li>`;
  const readyCta = readyForPdf
    ? `
      <div class="beginner-ready-cta">
        <div>
          <span>Ready</span>
          <strong>Review draft text and create fee-request PDF</strong>
          <p>Open the draft preview, check the Portuguese text, then use the existing guarded PDF button.</p>
        </div>
        <button type="button" class="mini-button" data-open-review-drawer-focus-prepare="true">Review draft and PDF step</button>
      </div>
    `
    : workflow.phase === "recorded"
    ? `<div class="beginner-ready-cta">
        <div><span>Recorded</span><strong>Review the recorded draft in Gmail</strong><p>The existing draft is recorded locally. Its PDF remains available for review; another draft is not needed.</p></div>
        <a class="mini-button" href="#history">View Recent Work</a>
      </div>`
    : ["prepared", "handoff_ready"].includes(workflow.phase)
    ? `<div class="beginner-ready-cta">
        <div><span>Prepared</span><strong>Review the PDF and draft handoff</strong><p>${escapeHtml(workflow.needed)}</p></div>
        <button type="button" class="mini-button" data-open-review-drawer-focus-handoff="true">Review PDF and handoff</button>
      </div>`
    : "";
  const fallback = profileFallbackNotice(data, intake);
  const fallbackNotice = fallback && workflow.phase === "review"
    ? `<div class="source-attention-card attention-review" data-profile-fallback-notice="true">
        <div class="result-header"><strong>Check the automatic profile fallback</strong><span class="status-chip info">${escapeHtml(fallback.confidence)} confidence</span></div>
        <p>${escapeHtml(fallback.reason)}</p>
        <div>Profile: <strong>${escapeHtml(fallback.profile)}</strong></div>
        <div>Payment entity: <strong>${escapeHtml(fallback.paymentEntity)}</strong></div>
        <div>Recipient: <strong>${escapeHtml(fallback.recipient)}</strong></div>
      </div>`
    : "";
  const questionFocus = renderBeginnerQuestionFocus(questions, renderMetadataDateActions(intake, questions));
  return `
    <div class="source-review-wizard">
      <div class="source-review-title">
        <div>
          <span>Review this source</span>
          <strong>${workflow.phase !== "review" ? escapeHtml(workflow.headline) : questions.length ? `Confirm ${questions.length} item${questions.length === 1 ? "" : "s"}` : data.status === "ready" ? "Ready for the next step" : "Review needs attention"}</strong>
        </div>
        <span class="status-chip ${questions.length ? "blocked" : statusChipClass(data.status)}">${questions.length ? "Needs review" : escapeHtml(String(data.status || "review"))}</span>
      </div>
      ${renderBeginnerOutcomeBanner(data, intake, questions)}
      ${sourceSafetyLine(data)}
      ${questionFocus}
      ${renderBeginnerFacts(data, intake, { editable: !["prepared", "handoff_ready", "recorded"].includes(workflow.phase) })}
      ${fallbackNotice}
      ${readyCta}
    </div>
    <details class="beginner-found-details">
      <summary>
        <span>Show recovered details</span>
        <small>What I found and what still needs review</small>
      </summary>
      <div class="beginner-review-summary">
        <div>
          <strong>What I found</strong>
          <ul>${found}</ul>
        </div>
        <div>
          <strong>What I still need</strong>
          <ul>${needs}</ul>
        </div>
      </div>
    </details>
  `;
}

function updateHomeReviewCard(data) {
  scheduleWorkspaceDraftSave();
  // The home textarea is recreated by rendering. The drawer field persists
  // for manual requests; source cases retain their own independent answers.
  const pendingAnswers = selectedSourceCase()?.answers ?? $("#numbered-answers")?.value ?? "";
  const workflow = currentWorkflowGuidance(data);
  if (workflow.phase !== "review") {
    data = { ...data, status: workflow.status, message: workflow.headline, questions: [] };
  }
  const card = $("#interpretation-review-home-result");
  const status = data.status || "idle";
  const sentRecord = workflow.phase === "review" ? sentDuplicateForReview(data) : null;
  $("#request-claim-card")?.classList.toggle("hidden", Boolean(sentRecord) || status === "excluded");
  if (status !== "idle") {
    showHomeReviewPanel();
  }
  const title = sentRecord ? `${sentRecord.case_number} · ${sentRecord.service_date}`
    : data.case_number ? `${data.case_number} · ${data.service_date || "date pending"}` : status.replaceAll("_", " ");
  const recipient = !sentRecord && data.recipient ? `<div>Recipient: <code>${escapeHtml(data.recipient)}</code></div>` : "";
  const duplicate = !sentRecord && data.duplicate?.draft_id ? `<div>${retainedDraftWarning(data.duplicate) ? "Previously recorded draft · warning kept" : "Existing draft"}: <code>${escapeHtml(data.duplicate.draft_id)}</code></div>` : "";
  const questions = !sentRecord && data.questions?.length ? `<div>${data.questions.length} numbered question${data.questions.length === 1 ? "" : "s"} need an answer.</div>` : "";

  card.className = `result-card ${["ready", "prepared", "recorded"].includes(status) ? "ready" : ""}`.trim();
  if (["duplicate", "active_draft", "excluded", "set_aside", "blocked", "needs_info", "stale"].includes(status)) {
    card.className = `result-card blocked`;
  }
  if (status === "error") {
    card.className = "result-card error";
  }
  card.innerHTML = `
    <div class="result-header">
      <div>
        <strong>${escapeHtml(title)}</strong>
        <p>${escapeHtml(sentRecord ? `A matching fee request is recorded as ${duplicateSubmissionWording(sentRecord).verb}.` : data.message || "Review the recovered details before creating the PDF.")}</p>
      </div>
      <span class="status-chip ${statusChipClass(status)}">${escapeHtml(sentRecord ? duplicateSubmissionWording(sentRecord).label : status.replaceAll("_", " "))}</span>
    </div>
    ${renderBeginnerReviewSummary(data)}
    ${recipient}
    ${duplicate}
    ${questions}
  `;
  if ($("#home-numbered-answers")) {
    $("#home-numbered-answers").value = pendingAnswers;
  }
  // Rendering recreates disabled controls; gate them after restoring their inputs.
  syncActionGates();
}

function renderFieldEvidence(fieldEvidence) {
  const entries = Array.isArray(fieldEvidence)
    ? fieldEvidence
    : Object.entries(fieldEvidence || {}).map(([field, item]) => ({ field, ...(item || {}) }));
  if (!entries.length) return "";
  const rows = entries.map((item) => {
    const confidence = String(item.confidence || "medium").toLowerCase().replace(/[^a-z0-9_-]/g, "");
    const status = String(item.status || "applied").toLowerCase().replace(/[^a-z0-9_-]/g, "");
    const rawValue = item.raw_value ? `<div><span>Raw</span><code>${escapeHtml(item.raw_value)}</code></div>` : "";
    const conflict = item.conflicts_with
      ? `<div><span>Conflict</span><code>${escapeHtml(item.conflicts_with.field || "field")} = ${escapeHtml(item.conflicts_with.value || "")}</code></div>`
      : "";
    const excerpt = item.excerpt ? `<p class="field-evidence-excerpt">${escapeHtml(item.excerpt)}</p>` : "";
    return `
      <div class="field-evidence-row">
        <div class="field-evidence-title">
          <strong>${escapeHtml(item.label || item.field || "Field")}</strong>
          <code>${escapeHtml(item.value || "not recovered")}</code>
        </div>
        <div class="field-evidence-meta">
          <span class="field-evidence-source">${escapeHtml(item.source || "unknown")}</span>
          <span class="field-evidence-confidence ${escapeHtml(confidence)}">${escapeHtml(item.confidence || "medium")}</span>
          <span class="field-evidence-status ${escapeHtml(status)}">${escapeHtml(item.status || "applied")}</span>
        </div>
        ${rawValue || conflict ? `<div class="field-evidence-extra">${rawValue}${conflict}</div>` : ""}
        ${item.reason ? `<p>${escapeHtml(item.reason)}</p>` : ""}
        ${excerpt}
      </div>
    `;
  }).join("");
  return `
    <div class="field-evidence-card">
      <div class="result-header compact-result-header">
        <div>
          <strong>Recovered Fields</strong>
          <p>Source and confidence for each value are evidence only; review and duplicate checks still decide the next step.</p>
        </div>
        <span class="status-chip info">Field Evidence</span>
      </div>
      <div class="field-evidence-grid">${rows}</div>
    </div>
  `;
}

function attentionChipClass(status) {
  if (status === "ready") return "ready";
  if (status === "blocked") return "blocked";
  if (status === "error") return "error";
  return "info";
}

function renderSourceAttention(attention) {
  const flags = Array.isArray(attention?.flags) ? attention.flags : [];
  const status = String(attention?.status || (flags.length ? "review" : "ready")).toLowerCase();
  const safeStatus = status.replace(/[^a-z0-9_-]/g, "");
  if (!flags.length) {
    return `
      <div class="source-attention-card attention-ready">
        <div class="result-header compact-result-header">
          <div>
            <strong>Review Attention</strong>
            <p>No upload attention flags. Continue with the normal review, duplicate, PDF, and draft-only checks.</p>
          </div>
          <span class="status-chip ready attention-severity">ready</span>
        </div>
      </div>
    `;
  }
  return `
    <div class="source-attention-card attention-${escapeHtml(safeStatus)}">
      <div class="result-header compact-result-header">
        <div>
          <strong>Review Attention</strong>
          <p>${safeStatus === "ready" ? "The recorded choice is resolved. Continue with the normal PDF and draft-safety checks." : "These flags summarize what needs human review before PDF or Gmail draft work."}</p>
        </div>
        <span class="status-chip ${attentionChipClass(safeStatus)} attention-severity">${escapeHtml(status)}</span>
      </div>
      <div class="attention-flags">
        ${flags.map((flag) => {
          const severity = String(flag.severity || "review").toLowerCase().replace(/[^a-z0-9_-]/g, "");
          return `
            <div class="attention-flag ${escapeHtml(severity)}">
              <span class="attention-code">${escapeHtml(flag.code || "review")}</span>
              <strong>${escapeHtml(flag.title || "Review")}</strong>
              <p>${escapeHtml(flag.detail || "")}</p>
            </div>
          `;
        }).join("")}
      </div>
    </div>
  `;
}

function renderSourceEvidence(data) {
  const box = $("#source-evidence");
  const body = $("#source-evidence-body");
  const reviewEvidence = data?.review_evidence || null;
  if (!data?.source && !reviewEvidence) {
    const details = box.querySelector(".source-evidence-details");
    if (details) details.open = false;
    box.className = "result-card hidden";
    body.innerHTML = "";
    return;
  }
  const evidence = data.source_evidence || reviewEvidence || {};
  const source = data.source || {
    source_kind: "manual_review",
    filename: evidence.filename || "Manual review",
    artifact_url: "",
    sha256: "",
    metadata: {},
  };
  const metadata = source.metadata || {};
  const warnings = evidence.warnings || metadata.warnings || [];
  const profileDecision = evidence.auto_profile || data.candidate_intake?.auto_profile || {};
  const profileProposal = evidence.profile_proposal || data.profile_proposal || {};
  const profileSummary = profileDecision.profile_key
    ? `${profileDecision.mode || "auto"}: ${profileDecision.profile_key}${profileDecision.suggested_profile_key && profileDecision.suggested_profile_key !== profileDecision.profile_key ? ` (suggested ${profileDecision.suggested_profile_key})` : ""}`
    : "not decided";
  const fieldEvidence = renderFieldEvidence(evidence.field_evidence || []);
  const sourceAttention = renderSourceAttention(evidence.attention || {});
  const documentaryReferences = (evidence.documentary_case_references || []).map((item) =>
    `<div class="source-evidence-row"><span>Documentary reference${item.documentary_only ? " — excluded from requests" : " — also appears independently"}</span><code>${escapeHtml(item.case_number)}: ${escapeHtml(item.excerpt)}</code></div>`).join("");
  const proposalPayload = profileProposal.payload || {};
  const proposal = profileProposal.status && profileProposal.status !== "not_needed"
    ? `<div class="profile-proposal-card">
        <strong>Profile proposal</strong>
        <p>${escapeHtml(profileProposal.reason || "A reusable profile can be proposed from this source.")}</p>
        <div><span>Key</span><code>${escapeHtml(proposalPayload.key || "pending")}</code></div>
        <div><span>Status</span><code>${escapeHtml(profileProposal.status || "")}</code></div>
        <div><span>Missing</span><code>${escapeHtml((profileProposal.missing || []).join(", ") || "none")}</code></div>
        <button type="button" class="mini-button" data-use-profile-proposal="true">Preview proposed profile</button>
      </div>`
    : "";
  const renderedPageUrls = evidence.rendered_page_urls || [];
  const preview = source.source_kind === "manual_review"
    ? `<div class="manual-evidence-placeholder">
        <strong>Manual review evidence</strong>
        <p>The app used the typed/pasted fields and source text to suggest service-profile defaults before any PDF or Gmail draft step.</p>
      </div>`
    : source.source_kind === "photo"
    ? `<img class="source-preview-image" src="${escapeHtml(safeLocalArtifactUrl(source.artifact_url))}" alt="Uploaded source preview">`
    : renderedPageUrls.length
      ? `<div class="rendered-page-strip">
          <strong>Rendered PDF pages</strong>
          ${renderedPageUrls.map((url, index) => `<img class="source-preview-image rendered-page-image" src="${escapeHtml(safeLocalArtifactUrl(url))}" alt="Rendered PDF page ${index + 1}">`).join("")}
          <a class="source-preview-link" href="${escapeHtml(safeLocalArtifactUrl(source.artifact_url))}" target="_blank" rel="noreferrer">Open original PDF source</a>
        </div>`
      : `<a class="source-preview-link" href="${escapeHtml(safeLocalArtifactUrl(source.artifact_url))}" target="_blank" rel="noreferrer">Open uploaded PDF source</a>`;
  body.innerHTML = `
    ${sourceAttention}
    <div class="source-evidence-layout">
      <div class="source-evidence-list">
        <div class="source-evidence-row"><span>Filename</span><strong>${escapeHtml(evidence.filename || source.filename)}</strong></div>
        <div class="source-evidence-row"><span>Case</span><code>${escapeHtml(evidence.case_number || "not recovered")}</code></div>
        <div class="source-evidence-row"><span>Raw case</span><code>${escapeHtml(evidence.raw_case_number || "")}</code></div>
        ${documentaryReferences}
        <div class="source-evidence-row"><span>Profile Decision</span><code>${escapeHtml(profileSummary)}</code></div>
        <div class="source-evidence-row"><span>Profile reason</span><code>${escapeHtml(profileDecision.reason || profileDecision.suggestion_reason || "")}</code></div>
        <div class="source-evidence-row"><span>Service date</span><code>${escapeHtml(evidence.service_date || "needs review")}</code></div>
        <div class="source-evidence-row"><span>Metadata date</span><code>${escapeHtml(evidence.photo_metadata_date || metadata.exif_date || metadata.picker_capture_date || metadata.visible_metadata_date || "")}</code></div>
        ${metadata.exif_capture_time ? `<div class="source-evidence-row"><span>Original capture time</span><code>${escapeHtml(metadata.exif_capture_time)} ${escapeHtml(metadata.exif_utc_offset || "(camera local time)")}</code></div>` : ""}
        ${metadata.picker_create_time ? `<div class="source-evidence-row"><span>Google Photos creation time</span><code>${escapeHtml(metadata.picker_create_time)}</code></div><div class="source-evidence-row"><span>Capture timezone default</span><code>${escapeHtml(metadata.picker_capture_timezone || "Not configured; original EXIF or your date answer is needed")}</code></div>` : ""}
        ${metadata.photo_metadata_city ? `<div class="source-evidence-row"><span>Embedded capture city</span><code>${escapeHtml(metadata.photo_metadata_city)}</code></div>` : ""}
        ${metadata.gps_coordinates ? `<div class="source-evidence-row"><span>Original photo GPS</span><code>${escapeHtml(metadata.gps_coordinates.latitude)}, ${escapeHtml(metadata.gps_coordinates.longitude)}</code></div>` : ""}
        ${metadata.gps_city_match?.status === "matched" ? `<div class="source-evidence-row"><span>GPS city candidate</span><code>${escapeHtml(metadata.gps_city_match.city)} — GPS matched a verified local area; derived city, not an embedded name or service building</code></div>` : ""}
        ${metadata.location_availability ? `<div class="source-evidence-row"><span>Location availability</span><code>${escapeHtml(metadata.location_availability)}</code></div>` : ""}
        <div class="source-evidence-row"><span>Recipient</span><code>${escapeHtml(evidence.recipient_email || "needs answer")}</code></div>
        <div class="source-evidence-row"><span>AI Recovery</span><code>${escapeHtml(evidence.ai_status || "not attempted")}</code></div>
        <div class="source-evidence-row"><span>AI Schema</span><code>${escapeHtml(evidence.ai_schema_name || "")}</code></div>
        <div class="source-evidence-row"><span>AI Prompt</span><code>${escapeHtml(evidence.ai_prompt_version || "")}</code></div>
        <div class="source-evidence-row"><span>Warnings</span><code>${escapeHtml(warnings.join("; ") || "none")}</code></div>
        <div class="source-evidence-row"><span>Rendered pages</span><strong>${escapeHtml(evidence.rendered_page_count || renderedPageUrls.length || 0)}</strong></div>
        <div class="source-evidence-row"><span>Questions</span><strong>${escapeHtml(evidence.question_count || 0)}</strong></div>
        <div class="source-evidence-row"><span>SHA-256</span><code>${escapeHtml((source.sha256 || "").slice(0, 16))}</code></div>
        ${proposal}
      </div>
      <div>${preview}</div>
    </div>
    ${fieldEvidence}
  `;
  box.className = "result-card";
}

function renderAiRecovery(aiRecovery) {
  const box = $("#ai-recovery-evidence");
  const body = $("#ai-recovery-evidence-body");
  const chip = $("#ai-recovery-status-chip");
  if (!aiRecovery) {
    box.className = "result-card hidden";
    body.innerHTML = "";
    chip.textContent = "AI";
    chip.className = "status-chip info";
    return;
  }
  const status = aiRecovery.status || "unknown";
  const fields = aiRecovery.fields || {};
  const missingFields = aiRecovery.missing_fields || [];
  const warnings = aiRecovery.warnings || [];
  const indicators = aiRecovery.translation_indicators || [];
  const rawText = aiRecovery.raw_visible_text || "";
  chip.textContent = status.replaceAll("_", " ");
  chip.className = `status-chip ${status === "ok" ? "ready" : status === "failed" ? "error" : "info"}`;
  const thinkingLevel = aiRecovery.thinking_level || "";
  const decisions = aiRecovery.decisions && typeof aiRecovery.decisions === "object" ? aiRecovery.decisions : null;
  const decisionAnswers = decisions?.answers && typeof decisions.answers === "object" ? decisions.answers : {};
  const decisionFlags = Array.isArray(decisions?.flags) ? decisions.flags : [];
  const decisionParts = [];
  if (decisionAnswers.work_type?.choice) decisionParts.push(`work=${decisionAnswers.work_type.choice}`);
  if (typeof decisionAnswers.is_already_handled_police_fee_form?.noul === "number") decisionParts.push(`police_form=${decisionAnswers.is_already_handled_police_fee_form.noul.toFixed(2)}`);
  if (typeof decisionAnswers.is_psp_pac_procedure?.noul === "number") decisionParts.push(`psp_pac=${decisionAnswers.is_psp_pac_procedure.noul.toFixed(2)}`);
  if (typeof decisionAnswers.source_legibility?.score === "number") decisionParts.push(`legibility=${decisionAnswers.source_legibility.score.toFixed(2)}/2`);
  const usageCostLine = formatAiUsageCostLine(aiRecovery);
  body.innerHTML = `
    <div class="source-evidence-list ai-recovery-list">
      <div><span>Provider</span><code>${escapeHtml(aiRecovery.provider || "gemini")}</code></div>
      <div><span>Model</span><code>${escapeHtml(aiRecovery.model || "")}</code></div>
      ${thinkingLevel ? `<div><span>Thinking level</span><code>${escapeHtml(thinkingLevel)}</code></div>` : ""}
      ${usageCostLine ? `<div><span>Usage / est. cost</span><code>${escapeHtml(usageCostLine)}</code></div>` : ""}
      <div><span>Schema</span><code>${escapeHtml(aiRecovery.schema_name || "")}</code></div>
      <div><span>Prompt version</span><code>${escapeHtml(aiRecovery.prompt_version || "")}</code></div>
      <div><span>Attempted</span><strong>${aiRecovery.attempted ? "yes" : "no"}</strong></div>
      <div><span>Reason</span><code>${escapeHtml(aiRecovery.reason || "")}</code></div>
      <div><span>Fields found</span><code>${escapeHtml(Object.keys(fields).join(", ") || "none")}</code></div>
      <div><span>Fields not found</span><code>${escapeHtml(missingFields.join(", ") || "none")}</code></div>
      <div><span>Warnings</span><code>${escapeHtml(warnings.join("; "))}</code></div>
      <div><span>Translation indicators</span><code>${escapeHtml(indicators.join("; "))}</code></div>
      ${decisions ? `<div><span>Decisions API (${escapeHtml(decisions.model || "gemini-decision-1")})</span><code>${escapeHtml(`${decisions.status || "unknown"}${decisionParts.length ? ` · ${decisionParts.join(", ")}` : ""}${decisionFlags.length ? ` · flags: ${decisionFlags.map((flag) => flag.title || flag.code).join("; ")}` : ""}`)}</code></div>` : ""}
    </div>
    ${rawText ? `<details class="ai-raw-text"><summary>Raw visible text</summary><pre>${escapeHtml(rawText)}</pre></details>` : ""}
  `;
  box.className = "result-card";
}

function openReviewDrawer() {
  const backdrop = $("#interpretation-review-drawer-backdrop");
  backdrop.classList.remove("hidden");
  backdrop.setAttribute("aria-hidden", "false");
  document.body.dataset.interpretationReviewDrawer = "open";
}

function focusDrawerPrepareButton() {
  const card = $("#interpretation-review-summary-card");
  const button = $("#drawer-prepare-intake-inline") || $("#drawer-prepare-intake");
  if (card) card.scrollIntoView({ behavior: "smooth", block: "start" });
  if (!button) return;
  if (typeof button.focus === "function") button.focus({ preventScroll: true });
}

function closeReviewDrawer() {
  const backdrop = $("#interpretation-review-drawer-backdrop");
  backdrop.classList.add("hidden");
  backdrop.setAttribute("aria-hidden", "true");
  document.body.dataset.interpretationReviewDrawer = "closed";
}

function hasMeaningfulNumberedAnswer(value) {
  return /^\s*\d+\s*[\).:\-]?\s*\S+/m.test(String(value || ""));
}

function numberedAnswersText(sourceSelector = "") {
  const preferred = sourceSelector ? document.querySelector(sourceSelector) : null;
  if (preferred) {
    const text = String(preferred.value || "").trim();
    return hasMeaningfulNumberedAnswer(text) ? text : "";
  }
  const homeBox = $("#home-numbered-answers");
  const drawerBox = $("#numbered-answers");
  const values = [homeBox?.value, drawerBox?.value].map((value) => String(value || "").trim());
  return values.find(hasMeaningfulNumberedAnswer) || "";
}

function focusHomeAnswerBox() {
  const box = $("#home-numbered-answers");
  if (!box) return false;
  box.scrollIntoView({ behavior: "smooth", block: "center" });
  if (!box.value.trim()) {
    box.value = "1. ";
    syncActionGates();
  }
  box.focus();
  return true;
}

function toggleAdvancedWorkflow() {
  const panel = $("#batch-queue-panel");
  const button = $("#toggle-advanced-workflow");
  if (!panel) return;
  const opening = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !opening);
  if (button) {
    button.textContent = opening ? "Hide batch tools" : "Show batch tools";
  }
  if (opening) {
    panel.scrollIntoView({ behavior: "smooth", block: "start" });
  }
}

function renderServerConnectionStatus() {
  const banner = $("#server-connection-banner");
  const message = $("#server-connection-message");
  const chip = $("#server-connection-chip");
  if (!banner || !message || !chip) return;
  const disconnected = state.serverConnection?.connected === false;
  banner.classList.toggle("hidden", !disconnected);
  const text = state.serverConnection?.message || SERVER_DISCONNECTED_MESSAGE;
  message.textContent = text;
  chip.textContent = disconnected ? "disconnected" : "connected";
  chip.className = `status-chip ${disconnected ? "blocked" : "ready"}`;
}

function setServerConnected() {
  const wasDisconnected = state.serverConnection?.connected === false;
  state.serverConnection = {
    connected: true,
    lastChecked: new Date().toISOString(),
    message: "",
  };
  renderServerConnectionStatus();
  syncServerConnectionGates();
  if (wasDisconnected) syncActionGates();
}

function setServerDisconnected(error) {
  const detail = error?.message ? ` ${error.message}` : "";
  state.serverConnection = {
    connected: false,
    lastChecked: new Date().toISOString(),
    message: `${SERVER_DISCONNECTED_MESSAGE}${detail}`,
  };
  renderServerConnectionStatus();
  syncActionGates();
  syncServerConnectionGates();
}

async function requestJson(url, options = {}) {
  if (state.workspaceDraft.runtimeChanged && String(options.method || "GET").toUpperCase() !== "GET") {
    throw new Error("The app workspace changed. Reload before continuing.");
  }
  let response;
  try {
    response = await fetch(withBasePath(url), {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
  } catch (error) {
    setServerDisconnected(error);
    throw new Error("Local server disconnected. Restart the app and reload before continuing.");
  }
  let data;
  try {
    data = await response.json();
  } catch (error) {
    setServerDisconnected(error);
    throw new Error("Local server returned invalid JSON. Restart the app and reload before continuing.");
  }
  setServerConnected();
  if (!response.ok) {
    throw new Error(data.detail || data.message || `Request failed: ${response.status}`);
  }
  return data;
}

async function checkServerHealth() {
  const data = await requestJson("/api/health", { method: "GET" });
  if (
    data?.status !== "ready"
    || data?.send_allowed !== false
    || data?.write_allowed !== false
    || data?.managed_data_changed !== false
  ) {
    const error = new Error("Health check returned an unsafe or unexpected response.");
    setServerDisconnected(error);
    throw error;
  }
  const runtimeSummary = $("#runtime-mode-summary");
  if (runtimeSummary) {
    runtimeSummary.textContent = data.isolated_runtime === true && data.synthetic_runtime === true
      ? "Test workspace: fictional profiles and records, separate from your saved data."
      : "Local workspace: using your saved profiles, duplicate index, and Gmail draft log.";
  }
  setServerConnected();
  return data;
}

function inferDroppedSourceKind(file) {
  const name = String(file?.name || "").toLowerCase();
  const type = String(file?.type || "").toLowerCase();
  if (type === "application/pdf" || name.endsWith(".pdf")) return "notification_pdf";
  if (type.startsWith("image/") || /\.(png|jpe?g|webp|heic|heif|bmp|gif|tiff?)$/.test(name)) return "photo";
  throw new Error("Unsupported source type. Use a PDF, photo, or screenshot.");
}

function setDropStatus(message, kind = "info") {
  const status = $("#source-drop-status");
  if (!status) return;
  status.textContent = message;
  status.className = `field-hint source-drop-status ${kind}`.trim();
}

function showHomeReviewPanel() {
  const panel = $("#interpretation-seed-panel");
  if (panel) panel.classList.remove("hidden");
  const shell = document.querySelector(".simple-task-shell");
  if (shell) {
    shell.classList.add("has-review");
    shell.classList.toggle("source-review", state.currentReviewOrigin === "source");
    shell.classList.toggle("manual-review", state.currentReviewOrigin === "manual");
  }
}

function hideHomeReviewPanel() {
  const panel = $("#interpretation-seed-panel");
  if (panel) panel.classList.add("hidden");
  const shell = document.querySelector(".simple-task-shell");
  if (shell) {
    shell.classList.remove("has-review", "source-review", "manual-review");
  }
  state.currentReviewOrigin = "";
}

function focusHomeReviewCard() {
  const panel = $("#interpretation-seed-panel");
  const card = $("#interpretation-review-home-result");
  if (!panel || !card) return;
  showHomeReviewPanel();
  panel.scrollIntoView({ behavior: "smooth", block: "start" });
  card.setAttribute("tabindex", "-1");
  if (typeof card.focus === "function") {
    card.focus({ preventScroll: true });
  }
}

function getClipboardSourceFile(event) {
  const clipboard = event.clipboardData;
  if (!clipboard) return null;
  const files = Array.from(clipboard.files || []);
  const directFile = files.find((file) => {
    try {
      inferDroppedSourceKind(file);
      return true;
    } catch {
      return false;
    }
  });
  if (directFile) return directFile;
  for (const item of Array.from(clipboard.items || [])) {
    if (item.kind !== "file") continue;
    const file = item.getAsFile();
    if (!file) continue;
    try {
      inferDroppedSourceKind(file);
      return file;
    } catch {}
  }
  return null;
}

function isEditablePasteTarget(target) {
  if (!target || !(target instanceof Element)) return false;
  return Boolean(target.closest("input, textarea, select, [contenteditable='true'], [contenteditable='']"));
}

async function recoverLocalSourceFile(file, origin = "local source") {
  if (state.sourceRecoveryKeys.size) return null;
  const sourceKind = inferDroppedSourceKind(file);
  setDropStatus(`Recovering ${file.name || origin}...`);
  return uploadSource(sourceKind, { file });
}

function renderCameraPicker(view) {
  const dialog = $("#camera-picker");
  $("#camera-source-controls").classList.toggle("hidden", !view.configured);
  $("#native-source-controls").classList.toggle("hidden", view.configured);
  if (view.open && !dialog.open) dialog.showModal();
  if (!view.open && dialog.open) dialog.close();
  $("#camera-picker-status").textContent = view.busy ? "Opening Camera… Keep your phone connected."
    : view.error || (view.items.length ? `${view.total} matching photos. Select one, then click Review source.${view.truncated ? " Only the first 5,000 folder entries were checked; use Choose another file for older photos." : ""}`
      : "No matching photos. Try another date or check that your phone is connected.");
  if (!view.busy && view.coverageWarning) $("#camera-picker-status").textContent += ` ${view.coverageWarning}`;
  if (!state.cameraThumbnailGrid) state.cameraThumbnailGrid = createCameraThumbnailGrid({
    document, root: dialog, container: $("#camera-picker-files"),
    onChoose: item => state.cameraPicker.select(item),
    fetchThumbnail: async (item, signal) => {
      const thumbUrl = `/api/camera/thumbnail?name=${encodeURIComponent(item.name)}&fingerprint=${encodeURIComponent(item.fingerprint)}`;
      const response = await fetch(typeof withBasePath === "function" ? withBasePath(thumbUrl) : thumbUrl, { signal });
      if (!response.ok) {
        const error = new Error("Preview unavailable");
        try {
          const result = await response.json();
          if (result?.detail === "The photo changed since Camera was loaded. Open Camera again and select it again.") error.code = "camera_photo_changed";
        } catch { /* Malformed or unfamiliar responses keep the generic preview message. */ }
        throw error;
      }
      const blob = await response.blob();
      if (blob.type !== "image/jpeg" || blob.size > 1024 * 1024) throw new Error("Preview unavailable");
      return blob;
    },
  });
  state.cameraThumbnailGrid.update(view, !state.serverConnection.connected || state.workspaceDraft.runtimeChanged);
  $("#camera-search-button").disabled = view.busy;
  $("#camera-picker-refresh").disabled = view.busy || !state.serverConnection.connected || state.workspaceDraft.runtimeChanged;
  $("#camera-picker-previous").disabled = view.busy || view.offset === 0;
  $("#camera-picker-next").disabled = view.busy || view.nextOffset === null;
}

function invalidateSelectedSource() {
  state.sourceFileNeedsReview = true;
  clearSourceCaseReview();
  clearPreparedArtifacts("source file selection changed; review the selected source first");
  state.lastReview = null;
  hideHomeReviewPanel();
}

function initializeCameraPicker() {
  state.cameraPicker = createCameraPicker({
    requestJson,
    fetchFile: async (item) => {
      const response = await fetch(typeof withBasePath === "function" ? withBasePath("/api/camera/file") : "/api/camera/file", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: item.name, fingerprint: item.fingerprint }) });
      if (!response.ok) { const result = await response.json(); throw new Error(result.detail || "The phone photo could not be read."); }
      const blob = await response.blob();
      return new File([blob], item.name, { type: blob.type, lastModified: Math.floor(item.modified_ns / 1000000) });
    },
    onState: renderCameraPicker,
    onSelectionStart: () => {
      invalidateSelectedSource();
      $("#source-file").value = "";
      $("#camera-selected-source").textContent = "No photo selected";
    },
    getRevision: () => state.workflowRevision,
    isAvailable: () => state.serverConnection.connected && !state.workspaceDraft.runtimeChanged,
    onChoose: (file) => {
      const transfer = new DataTransfer(); transfer.items.add(file);
      $("#source-file").files = transfer.files;
      $("#camera-selected-source").textContent = file.name;
      setDropStatus(`Selected ${file.name}. Click Review source to read it.`, "ready");
      $("#source-upload-form button[type=submit]").focus();
    },
  });
  const other = () => { state.cameraPicker.close(); $("#source-file").click(); };
  $("#choose-camera-source").addEventListener("click", () => state.cameraPicker.open());
  $("#choose-other-source").addEventListener("click", other);
  $("#camera-picker-other").addEventListener("click", other);
  $("#camera-picker-close").addEventListener("click", () => state.cameraPicker.close());
  $("#camera-picker").addEventListener("cancel", () => state.cameraPicker.close());
  $("#camera-search-form").addEventListener("submit", event => { event.preventDefault(); state.cameraPicker.load($("#camera-search").value); });
  $("#camera-picker-refresh").addEventListener("click", () => {
    const view = state.cameraPicker.snapshot();
    if (!view.busy) return state.cameraPicker.load(view.query, view.offset);
  });
  $("#camera-picker-previous").addEventListener("click", () => { const view = state.cameraPicker.snapshot(); state.cameraPicker.load(view.query, Math.max(0, view.offset - 50)); });
  $("#camera-picker-next").addEventListener("click", () => { const view = state.cameraPicker.snapshot(); if (view.nextOffset !== null) state.cameraPicker.load(view.query, view.nextOffset); });
  $("#source-file").addEventListener("change", () => {
    state.cameraPicker.invalidate();
    if (!$("#source-file").files?.[0]) return;
    invalidateSelectedSource();
    $("#camera-selected-source").textContent = $("#source-file").files[0].name;
  });
  return state.cameraPicker.initialize();
}

function requestWorkflowUpload(url, form, captured) {
  if (state.workspaceDraft.runtimeChanged) throw new Error("The app workspace changed. Reload before continuing.");
  return awaitWorkflowResponse(async () => {
    const response = await fetch(withBasePath(url), { method: "POST", body: form });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || data.message || `Upload failed: ${response.status}`);
    return data;
  }, captured, () => ({ revision: state.workflowRevision }));
}

async function uploadSource(sourceKind, options = {}) {
  if (state.sourceRecoveryKeys.size) return null;
  const fileInput = sourceKind === "notification_pdf"
    ? $("#notification-file")
    : sourceKind === "google_photos"
      ? $("#google-photos-file")
      : $("#photo-file");
  const file = options.file || fileInput.files?.[0];
  if (!file) {
    if (sourceKind === "notification_pdf") throw new Error("Choose a PDF first.");
    if (sourceKind === "google_photos") throw new Error("Choose a Google Photos image first.");
    throw new Error("Choose a photo or screenshot first.");
  }
  const fileKey = JSON.stringify([sourceKind, file.name, file.size, file.lastModified, file.type]);
  state.sourceRecoveryKeys.add(fileKey);
  syncSourceRecoveryGates();
  const progress = typeof getActiveProgress === "function" ? getActiveProgress() : null;
  progress?.start("Reading source document...", file.name || sourceKind);
  try {
    state.currentReviewOrigin = "source";
    clearPreparedArtifacts("source changed");
    clearSourceCaseReview();
    const capturedRevision = state.workflowRevision;
    const pending = { fileKey, revision: capturedRevision };
    state.sourceUploadPending = pending;
    const googlePhotosMetadata = sourceKind === "google_photos" ? $("#google-photos-metadata").value.trim() : "";
    const enteredSourceText = state.currentIntake?.source_sha256 ? "" : $("#source_text").value.trim();
    const visibleText = [enteredSourceText, googlePhotosMetadata, options.visibleText || ""].filter(Boolean).join("\n\n");
    const form = new FormData();
    form.append("file", file);
    form.append("source_kind", sourceKind === "google_photos" ? "photo" : sourceKind);
    form.append("profile", $("#profile").value || "");
    form.append("personal_profile_id", $("#personal_profile_id").value || "");
    form.append("visible_text", visibleText);
    if (googlePhotosMetadata) {
      form.append("visible_metadata_text", googlePhotosMetadata);
    }
    form.append("ai_recovery", $("#ai_recovery_mode").value || "auto");
    const existingAttachments = normalizeAttachmentList(state.currentIntake?.additional_attachment_files);
    const existingEmailRequest = state.currentIntake ? { ...state.currentIntake } : null;
    const existingSourceHash = String(state.currentIntake?.source_sha256 || "").trim();

    const data = await requestWorkflowUpload("/api/sources/upload", form, { revision: capturedRevision });
    if (!data) return null;
    const sameSource = !existingSourceHash || existingSourceHash === String(data.source?.sha256 || data.candidate_intake?.source_sha256 || "").trim();
    adoptUploadedSource(data, sameSource ? existingAttachments : [], sameSource ? existingEmailRequest : null);
    state.lastProfileProposal = data.profile_proposal || null;
    renderSourceEvidence(data);
    renderAiRecovery(data.ai_recovery);
    if (state.sourceCaseCandidates.length > 1) {
      selectSourceCase(0, { persist: false, focus: false });
      if (!await refreshSourceClaimReviews()) return null;
    } else {
      fillFormFromIntake(state.currentIntake);
      if (!await reviewIntake({ openDrawer: false })) return null;
    }
    if (data.source?.sha256 && state.currentIntake?.source_sha256 !== data.source.sha256) return null;
    setDropStatus(`Recovered ${file.name || "dropped source"}. Review what I found below before any PDF or Gmail draft step.`, "ready");
    focusHomeReviewCard();
    return data;
  } finally {
    progress?.stop();
    state.sourceRecoveryKeys.delete(fileKey);
    if (state.sourceUploadPending?.fileKey === fileKey) state.sourceUploadPending = null;
    syncSourceRecoveryGates();
  }
}

function adoptUploadedSource(data, attachments = [], previousEmailRequest = null) {
  state.sourceFileNeedsReview = false;
  const mergeSourceIntake = (intake) => {
    const email = sourceEmailTextForIntake(intake, previousEmailRequest);
    return intakeWithClaimMode(mergeSupportingAttachmentsIntoIntake(intake, attachments, email.email_body, email.email_subject), "both");
  };
  state.sourceCaseCandidates = sourceCaseCandidatesFromUpload(data).map((candidate) => {
    const intake = mergeSourceIntake(candidate.candidate_intake);
    return { ...candidate, candidate_intake: intake,
      review: { ...candidate.review, intake, effective_intake: intake, candidate_intake: intake } };
  });
  state.sourceCaseSelectedIndex = state.sourceCaseCandidates.length > 1 ? 0 : null;
  state.sourceTravelChoice = state.sourceCaseCandidates.length > 1
    ? { mode: "shared", ownerIndex: 0, groupId: sourceTravelGroupId(state.sourceCaseCandidates) } : null;
  if (state.sourceTravelChoice) {
    const grouped = sourceCasesWithTravelChoice(state.sourceCaseCandidates, "shared", 0, state.sourceTravelChoice.groupId);
    state.sourceCaseCandidates = grouped.candidates;
  }
  state.currentIntake = mergeSourceIntake(data.candidate_intake);
  if (data.review) {
    data.review = { ...data.review, intake: state.currentIntake, effective_intake: state.currentIntake,
      source: data.review.source || data.source,
      candidate_intake: state.currentIntake, source_evidence: mergeSourceReviewEvidence(data.review, data.source_evidence) };
    // Single-source re-review has no selected child from which to retain the
    // original metadata, preview and provenance. Bind it before re-review.
    state.lastReview = data.review;
  }
  $("#numbered-answers").value = "";
  renderSourceCaseList();
}

function bindSourceDropZone() {
  const dropZone = $("#source-drop-zone");
  if (!dropZone) return;
  const stop = (event) => {
    event.preventDefault();
    event.stopPropagation();
  };
  ["dragenter", "dragover"].forEach((name) => {
    dropZone.addEventListener(name, (event) => {
      stop(event);
      dropZone.classList.add("is-dragover");
      if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
      setDropStatus("Release to recover the local source. No PDF or Gmail draft will be created yet.");
    });
  });
  ["dragleave", "dragend"].forEach((name) => {
    dropZone.addEventListener(name, (event) => {
      stop(event);
      dropZone.classList.remove("is-dragover");
    });
  });
  dropZone.addEventListener("drop", async (event) => {
    stop(event);
    dropZone.classList.remove("is-dragover");
    const files = Array.from(event.dataTransfer.files || []);
    const file = files[0];
    if (!file) {
      setDropStatus("No local file was dropped.", "blocked");
      return;
    }
    try {
      const recovered = await recoverLocalSourceFile(file, "dropped source");
      if (recovered && files.length > 1) {
        await uploadSupportingAttachments(files.slice(1));
      }
    } catch (error) {
      setDropStatus(error.message, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  dropZone.addEventListener("paste", async (event) => {
    const file = getClipboardSourceFile(event);
    if (!file) {
      setDropStatus("Clipboard does not contain a PDF, photo, or screenshot.", "blocked");
      return;
    }
    stop(event);
    try {
      await recoverLocalSourceFile(file, "pasted source");
    } catch (error) {
      setDropStatus(error.message, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  document.addEventListener("paste", async (event) => {
    if (dropZone.contains(event.target) || isEditablePasteTarget(event.target)) return;
    const file = getClipboardSourceFile(event);
    if (!file) return;
    stop(event);
    try {
      await recoverLocalSourceFile(file, "pasted source");
    } catch (error) {
      setDropStatus(error.message, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
}

function applyBootstrapPayload(data) {
  if (!data || typeof data !== "object") return;
  if (data.reference) {
    state.reference = data.reference;
    renderReference();
  }
  state.aiStatus = data.ai || data.reference?.ai || null;
  state.gmailStatus = data.gmail || data.reference?.gmail?.api || null;
  state.backupStatus = data.backup || data.reference?.backup || null;
  state.googlePhotosStatus = data.google_photos || null;
  state.cameraStatus = data.camera || null;
  state.buildIdentity = data.build_identity || null;
  renderAiStatus(state.aiStatus);
  renderGmailStatus(state.gmailStatus);
  renderBackupStatus(state.backupStatus);
  if (state.googlePhotosStatus) renderGooglePhotosStatus(state.googlePhotosStatus);
  renderBuildIdentity(state.buildIdentity);
  initializeWorkspaceDraft(state.reference?.workspace_id);
  syncHistoryDraftArchiveGates();
  if (state.activePanel === "history") syncGmailSentStatus();
}

async function loadBootstrap() {
  try {
    const data = await requestJson("/api/bootstrap");
    applyBootstrapPayload(data);
    return data;
  } catch (_error) {
    await loadReference();
    await Promise.allSettled([
      loadAiStatus(),
      loadGooglePhotosStatus(),
      loadGmailStatus(),
      loadBackupStatus(),
    ]);
    return null;
  }
}

async function loadReference() {
  state.reference = await requestJson("/api/reference");
  state.aiStatus = state.reference?.ai || null;
  state.gmailStatus = state.reference?.gmail?.api || null;
  state.backupStatus = state.reference?.backup || null;
  renderReference();
  renderAiStatus(state.aiStatus);
  renderGmailStatus(state.gmailStatus);
  renderBackupStatus(state.backupStatus);
  initializeWorkspaceDraft(state.reference?.workspace_id);
  syncHistoryDraftArchiveGates();
  if (state.activePanel === "history") syncGmailSentStatus();
}

async function loadAiStatus() {
  state.aiStatus = await requestJson("/api/ai/status");
  renderAiStatus(state.aiStatus);
}

async function loadBackupStatus() {
  state.backupStatus = await requestJson("/api/backup/status");
  renderBackupStatus(state.backupStatus);
  return state.backupStatus;
}

async function loadGooglePhotosStatus() {
  state.googlePhotosStatus = await requestJson("/api/google-photos/status");
  renderGooglePhotosStatus(state.googlePhotosStatus);
}

async function loadGmailStatus() {
  state.gmailStatus = await requestJson("/api/gmail/status");
  renderGmailStatus(state.gmailStatus);
  return state.gmailStatus;
}

function diagnosticCommand(check) {
  return String(check?.command_template || "").replaceAll("{base_url}", window.location.origin);
}

function renderDiagnosticsStatus(data) {
  const chip = $("#diagnostics-chip");
  const body = $("#diagnostics-result");
  if (!chip || !body) return;
  const status = data?.status || "blocked";
  const chipKind = statusChipClass(status);
  chip.textContent = status.replaceAll("_", " ");
  chip.className = `status-chip ${chipKind}`;
  const checks = Array.isArray(data?.checks) ? data.checks : [];
  const recommended = String(data?.recommended_next_check || "");
  body.className = `result-card compact-result ${chipKind}`;
  body.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(data?.message || "Diagnostics status is not loaded yet.")}</strong>
        <p>Commands are copied locally for PowerShell. The browser does not run shell commands or contact Gmail.</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    <div class="diagnostics-grid">
      ${checks.map((check) => {
        const key = String(check.key || "");
        const isRecommended = key && key === recommended;
        const command = diagnosticCommand(check);
        return `
          <div class="diagnostic-item ${isRecommended ? "is-recommended" : ""}">
            <div class="result-header compact-result-header">
              <div>
                <strong>${escapeHtml(check.label || key || "Diagnostic check")}</strong>
                <p>${escapeHtml(check.description || "")}</p>
              </div>
              ${isRecommended ? '<span class="status-chip ready">recommended</span>' : `<span class="status-chip info">${escapeHtml(check.effect || "safe")}</span>`}
            </div>
            <div class="diagnostic-meta">
              <span>Writes: ${escapeHtml(check.writes || "none")}</span>
            </div>
            <pre class="diagnostic-command">${escapeHtml(command)}</pre>
            <button type="button" class="mini-button" data-copy-diagnostic-command="${escapeHtml(key)}">Copy command</button>
          </div>
        `;
      }).join("")}
    </div>
  `;
}

async function loadDiagnosticsStatus() {
  state.diagnosticsStatus = await requestJson("/api/diagnostics/status");
  state.diagnosticsLoaded = true;
  renderDiagnosticsStatus(state.diagnosticsStatus);
  return state.diagnosticsStatus;
}

async function copyDiagnosticCommand(key) {
  if (!state.diagnosticsStatus) {
    await loadDiagnosticsStatus();
  }
  const check = (state.diagnosticsStatus?.checks || []).find((item) => item.key === key);
  if (!check) throw new Error("Diagnostic command is not available yet. Refresh diagnostics first.");
  await copyText(diagnosticCommand(check));
  showAlert(`Copied ${check.label || key} command.`, "recorded");
}

function renderGooglePhotosPickerResult(data, kind = "info") {
  const box = $("#google-photos-picker-result");
  if (!box) return;
  if (!data) {
    box.className = "result-card compact-result hidden";
    box.innerHTML = "";
    return;
  }
  const status = data.status || kind || "info";
  const chipKind = statusChipClass(status === "picker_session_created" || status === "media_items_ready" ? "ready" : status);
  const sessionId = data.session_id ? `<div>Session: <code>${escapeHtml(data.session_id)}</code></div>` : "";
  const selected = data.selected_count !== undefined ? `<div>Selected items: <strong>${escapeHtml(data.selected_count)}</strong></div>` : "";
  const filename = data.google_photos?.imported_filename || data.imported_filename || "";
  const imported = filename ? `<div>Imported: <code>${escapeHtml(filename)}</code></div>` : "";
  const items = (data.items || []).map((item) => (
    `<div class="data-item"><strong>${escapeHtml(item.filename || "Google Photos item")}</strong><span>${escapeHtml(item.mime_type || "")}</span></div>`
  )).join("");
  box.className = `result-card compact-result ${chipKind}`;
  box.innerHTML = `
    <div class="result-header">
      <div>
        <strong>${escapeHtml(data.message || status.replaceAll("_", " "))}</strong>
        <p>Google Photos import stays source-only and draft-safe.</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${sessionId}
    ${selected}
    ${imported}
    ${items}
  `;
}

function renderBuildIdentity(identity) {
  const summary = $("#build-identity-summary");
  const pill = $("#build-identity-pill");
  if (!summary || !pill) return;
  const data = identity && typeof identity === "object" ? identity : {};
  const branch = String(data.branch || "").trim();
  const sha = String(data.short_sha || "").trim();
  const asset = String(data.asset_version || "").trim();
  const parts = [];
  if (branch) parts.push(`branch: ${branch}`);
  if (sha) parts.push(`commit: ${sha}`);
  if (asset) parts.push(`assets: ${asset}`);
  summary.textContent = parts.length ? parts.join(" · ") : "Local runtime build";
  pill.textContent = sha || (asset ? asset.slice(0, 7) : "local");
  pill.className = "status-chip info";
}

function renderAiStatus(data) {
  const summary = $("#ai-status-summary");
  const pill = $("#ai-status-pill");
  const presentation = formatAiStatusPresentation(data);
  if (pill) {
    pill.textContent = presentation.pillText;
    pill.className = `status-chip ${presentation.pillTone}`;
  }
  if (summary) {
    summary.textContent = presentation.summary;
  }
  const helperHint = $("#ai-ocr-helper-hint");
  if (helperHint) {
    helperHint.textContent = formatAiOcrHelperHint(data);
  }
  const providerSelect = $("#ai-provider");
  const modelSelect = $("#ai-gemini-model");
  const thinkingSelect = $("#ai-thinking-level");
  const localFallbackBox = $("#ai-local-ocr-fallback");
  const provider = String(data?.provider || "gemini").trim().toLowerCase();
  const activeModel = String(data?.model || "").trim();
  if (providerSelect && ["gemini", "openai"].includes(provider)) {
    providerSelect.value = provider;
  }
  if (modelSelect && modelSelect.options && typeof modelSelect.options[Symbol.iterator] === "function" && activeModel) {
    const hasOption = Array.from(modelSelect.options).some((opt) => opt.value === activeModel);
    if (!hasOption && typeof document?.createElement === "function") {
      const option = document.createElement("option");
      option.value = activeModel;
      option.textContent = activeModel;
      modelSelect.appendChild(option);
    }
    modelSelect.value = activeModel;
  }
  if (thinkingSelect && thinkingSelect.options && typeof thinkingSelect.options[Symbol.iterator] === "function") {
    const level = String(data?.thinking_level || data?.reasoning_effort || "low").trim().toLowerCase();
    const hasLevel = Array.from(thinkingSelect.options).some((opt) => opt.value === level);
    if (hasLevel) thinkingSelect.value = level;
  }
  if (localFallbackBox && typeof data?.local_ocr_fallback_enabled === "boolean") {
    localFallbackBox.checked = data.local_ocr_fallback_enabled;
  }
}

function renderAiConfigResult(data, kind = "info") {
  const box = $("#ai-config-result");
  if (!box) return;
  if (!data) {
    box.className = "result-card compact-result hidden";
    box.innerHTML = "";
    return;
  }
  const chipKind = kind === "ok" || kind === "saved" ? "ready" : kind === "unconfigured" ? "info" : kind === "failed" ? "blocked" : statusChipClass(kind);
  box.className = `result-card compact-result ${chipKind}`;
  box.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(data.message || "AI configuration updated.")}</strong>
        ${data.config_path ? `<p>Saved to <code>${escapeHtml(data.config_path)}</code>${data.backup_path ? ` · Backup: <code>${escapeHtml(data.backup_path)}</code>` : ""}</p>` : ""}
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(data.status || kind)}</span>
    </div>
  `;
}

async function saveAiConfig() {
  const provider = $("#ai-provider")?.value || "gemini";
  const model = $("#ai-gemini-model")?.value || "";
  const thinkingLevel = $("#ai-thinking-level")?.value || "low";
  const localFallback = Boolean($("#ai-local-ocr-fallback")?.checked ?? true);
  const apiKey = $("#ai-api-key")?.value.trim() || "";
  const body = {
    provider,
    model,
    thinking_level: thinkingLevel,
    local_ocr_fallback_enabled: localFallback,
  };
  if (apiKey) body.api_key = apiKey;
  const data = await requestJson("/api/ai/config", {
    method: "POST",
    body: JSON.stringify(body),
  });
  if ($("#ai-api-key")) $("#ai-api-key").value = "";
  if (data.ai) {
    state.aiStatus = data.ai;
    renderAiStatus(state.aiStatus);
  }
  renderAiConfigResult(data, "saved");
  showAlert(data.message || "AI & OCR settings saved.", "recorded");
  return data;
}

async function testAiConnection() {
  const data = await requestJson("/api/ai/test", { method: "POST" });
  renderAiConfigResult(data, data.status || "info");
  setStatus(data.status === "ok" ? "ready" : "info", data.message || "AI connection check completed.");
  return data;
}

function renderGooglePhotosStatus(data) {
  const summary = $("#google-photos-status-summary");
  const pill = $("#google-photos-status-pill");
  if (!summary || !pill) return;
  const connected = Boolean(data?.connected);
  const configured = Boolean(data?.configured);
  pill.textContent = connected ? "authorization saved" : configured ? "oauth config" : "manual bridge";
  pill.className = `status-chip ${connected ? "ready" : "info"}`;
  if (connected) {
    summary.textContent = data?.message || "Google Photos authorization is saved. Open the Picker to verify access and choose one photo. Picker can supply its capture timestamp, but location requires the original file metadata or your entry.";
  } else if (configured) {
    summary.textContent = "Google Photos OAuth credentials are configured. Connect Google Photos OAuth, or use the selected-photo local import with pasted metadata.";
  } else {
    summary.textContent = data?.message || "OAuth Picker is not connected in this standalone app yet. Use selected-photo import with pasted metadata.";
  }
}

function renderGmailSetup(data) {
  const setup = data?.setup || {};
  const card = $("#gmail-setup-card");
  const chip = $("#gmail-setup-chip");
  const nextStep = $("#gmail-setup-next-step");
  const redirect = $("#gmail-redirect-uri");
  if (!card) return;
  const connected = Boolean(data?.connected);
  const configured = Boolean(data?.configured);
  const manualReady = Boolean(data?.manual_handoff_ready);
  const setupStatus = setup.status || (connected ? "ready" : manualReady ? "manual_handoff" : configured ? "connect" : "configure");
  const chipKind = connected ? "ready" : manualReady ? "info" : configured ? "info" : "blocked";
  if (chip) {
    chip.textContent = setupStatus;
    chip.className = `status-chip ${chipKind}`;
  }
  if (nextStep) {
    nextStep.textContent = setup.next_step || "Manual Draft Handoff is always available. Connect Gmail API only when you want optional in-app draft creation.";
  }
  if (redirect && !redirect.dataset.userEdited) {
    redirect.value = setup.redirect_uri || redirect.value || "http://127.0.0.1:8765/api/gmail/oauth/callback";
  }
}

function renderGmailStatus(data) {
  const summary = $("#gmail-api-status-summary");
  const pill = $("#gmail-api-status-pill");
  const drawerStatus = $("#gmail-api-drawer-status");
  const drawerChip = $("#gmail-api-drawer-chip");
  const manualStatus = $("#manual-handoff-status");
  const manualChip = $("#manual-handoff-chip");
  const deferredPanel = $("#gmail-api-deferred-panel");
  const connected = Boolean(data?.connected);
  const configured = Boolean(data?.configured);
  const manualReady = Boolean(data?.manual_handoff_ready);
  const recommendedMode = data?.recommended_mode || (connected ? "gmail_api" : "manual_handoff");
  const text = data?.message || "Gmail Draft API status is not loaded yet.";
  const chipText = data?.reauthorization_required ? "Reconnect Gmail" : recommendedMode === "gmail_api" ? "Gmail connected" : "Manual handoff";
  const chipKind = recommendedMode === "gmail_api" ? "ready" : manualReady ? "info" : "blocked";
  if (summary) {
    summary.textContent = recommendedMode === "gmail_api"
      ? `${text} Manual Draft Handoff remains available as a safe fallback.`
      : data?.reauthorization_required ? `${text} Your reviewed PDF remains available for Manual Draft Handoff.`
      : "Manual Draft Handoff is active: prepare the PDF and draft payload, use the exact _create_draft args, then record returned draft IDs locally.";
  }
  if (pill) {
    pill.textContent = chipText;
    pill.className = `status-chip ${chipKind}`;
  }
  if (manualStatus) {
    manualStatus.textContent = recommendedMode === "gmail_api"
      ? "Gmail API is connected. Manual Draft Handoff remains available as a safe fallback for recovery or connector-based drafting."
      : "Manual Draft Handoff is the supported primary mode when Gmail OAuth is not connected.";
  }
  if (manualChip) {
    manualChip.textContent = recommendedMode === "gmail_api" ? "Fallback" : "Recommended";
    manualChip.className = `status-chip ${recommendedMode === "gmail_api" ? "info" : "ready"}`;
  }
  if (deferredPanel) {
    deferredPanel.open = recommendedMode === "gmail_api";
  }
  const setupDetails = $("#gmail-setup-details");
  if (setupDetails) setupDetails.open = !connected;
  const manualDetails = $("#manual-handoff-card");
  if (manualDetails) manualDetails.open = !connected;
  if (drawerStatus) {
    drawerStatus.textContent = `${text} Scope: ${data?.scope || "gmail.compose"}. Direct in-app creation stays optional; no send action exists.`;
  }
  if (drawerChip) {
    drawerChip.textContent = data?.reauthorization_required ? "reconnect required" : connected ? "connected" : configured ? "optional" : "later";
    drawerChip.className = `status-chip ${chipKind}`;
  }
  renderGmailSetup(data);
  renderGmailRecoveryBanner(data);
  syncActionGates();
}

function renderGmailRecoveryBanner(data) {
  const card = $("#gmail-auth-recovery-card");
  if (!card) return;
  const banner = deriveGmailRecoveryBanner(data);
  card.classList.toggle("hidden", !banner.visible);
  if (!banner.visible) return;
  card.className = `result-card compact-result gmail-recovery-banner ${banner.severity === "warn" ? "blocked" : "info"}`;
  const titleEl = $("#gmail-auth-recovery-title");
  const msgEl = $("#gmail-auth-recovery-message");
  const pillEl = $("#gmail-auth-recovery-pill");
  const reconnectBtn = $("#gmail-recovery-reconnect");
  const checkBtn = $("#gmail-recovery-check");
  if (titleEl) titleEl.textContent = banner.title;
  if (msgEl) msgEl.textContent = banner.message;
  if (pillEl) {
    pillEl.textContent = banner.severity === "warn" ? "reconnect" : "degraded";
    pillEl.className = `status-chip ${banner.severity === "warn" ? "blocked" : "info"}`;
  }
  if (reconnectBtn) reconnectBtn.classList.toggle("hidden", !banner.showReconnect);
  if (checkBtn) checkBtn.classList.toggle("hidden", !banner.showVerify);
}

async function checkGmailLiveAuth(forceRefresh = true) {
  const data = await requestJson(`/api/gmail/auth-status?refresh=${forceRefresh ? "1" : "0"}`);
  state.gmailStatus = { ...(state.gmailStatus || {}), ...data };
  renderGmailStatus(state.gmailStatus);
  return state.gmailStatus;
}

async function saveGmailConfig() {
  const resultBox = $("#gmail-config-result");
  const clientId = $("#gmail-client-id")?.value.trim() || "";
  const clientSecret = $("#gmail-client-secret")?.value.trim() || "";
  const redirectUri = $("#gmail-redirect-uri")?.value.trim() || "";
  if (!clientId || !clientSecret) {
    throw new Error("Paste both the Google OAuth client ID and client secret before saving Gmail config.");
  }
  const data = await requestJson("/api/gmail/config", {
    method: "POST",
    body: JSON.stringify({
      client_id: clientId,
      client_secret: clientSecret,
      redirect_uri: redirectUri,
    }),
  });
  $("#gmail-client-secret").value = "";
  state.gmailStatus = data.gmail || data;
  renderGmailStatus(state.gmailStatus);
  if (resultBox) {
    const setup = data.setup || {};
    resultBox.className = "result-card compact-result ready";
    resultBox.innerHTML = `
      <div class="result-header compact-result-header">
        <div>
          <strong>${escapeHtml(data.message || "Gmail config saved locally.")}</strong>
          <p>Secret-free status is refreshed. Next step: ${escapeHtml(setup.next_step || "connect Gmail OAuth")}.</p>
        </div>
        <span class="status-chip ready">saved</span>
      </div>
      <div>Config: <code>${escapeHtml(data.config_path || "config/gmail.local.json")}</code></div>
      ${data.backup_path ? `<div>Previous config backup: <code>${escapeHtml(data.backup_path)}</code></div>` : ""}
    `;
  }
  renderGmailApiResult({
    status: "saved",
    message: "Gmail OAuth config saved locally. The client secret was not returned.",
  }, "ready");
  return data;
}

async function startGmailOAuth(purpose = "") {
  const workspaceId = state.workspaceDraft.workspaceId;
  const data = await requestJson("/api/gmail/oauth/start", { method: "POST", ...(purpose === "sent_sync" ? { body: JSON.stringify({ purpose }) } : {}) });
  if (purpose === "sent_sync" && !gmailSentSyncContextCurrent(workspaceId)) return null;
  if (purpose === "sent_sync" && !data.authorization_url) throw new Error("Missing authorization URL");
  if (purpose === "sent_sync") {
    const target = new URL(data.authorization_url);
    if (target.protocol !== "https:" || target.hostname !== "accounts.google.com" || target.username || target.password) throw new Error("Unexpected authorization URL");
    state.gmailSentSync.authorizationUrl = target.href;
  }
  if (purpose !== "sent_sync") {
    state.gmailStatus = { ...(state.gmailStatus || {}), configured: true, connected: false };
    renderGmailStatus(state.gmailStatus);
    renderGmailApiResult({
      status: data.status,
      message: "Gmail OAuth window opened. Finish Google authorization, then return here and refresh status.",
    });
  }
  if (data.authorization_url) {
    window.open(safeGooglePopupUrl(data.authorization_url), "_blank", "noopener,noreferrer");
  }
  return data;
}

function gmailSentSyncContextCurrent(workspaceId) {
  return Boolean(workspaceId) && state.workspaceDraft.workspaceId === workspaceId
    && !state.workspaceDraft.runtimeChanged && state.serverConnection.connected;
}

function gmailSentSyncResponseCurrent(data, workspaceId) {
  return gmailSentSyncContextCurrent(workspaceId) && data?.workspace_id === workspaceId
    && data.send_allowed === false && data.gmail_write_allowed === false;
}

function sentSyncCount(value) {
  return Number.isSafeInteger(value) && value >= 0 ? String(value) : "Unknown";
}

function syncGmailSentSyncGates() {
  const sync = state.gmailSentSync;
  if (!sync) return;
  const blocked = Boolean(sync.pending || sync.authorizing) || !gmailSentSyncContextCurrent(state.workspaceDraft.workspaceId);
  const syncButton = $("#gmail-sent-sync-now"), enableButton = $("#gmail-sent-sync-enable");
  if (syncButton) syncButton.disabled = blocked;
  if (enableButton) enableButton.disabled = blocked || sync.status?.configured === false;
}

function renderGmailSentSync() {
  const sync = state.gmailSentSync, summary = $("#gmail-sent-sync-summary");
  if (!sync || !summary) return;
  const available = gmailSentSyncContextCurrent(state.workspaceDraft.workspaceId);
  const busy = Boolean(sync.pending || sync.authorizing);
  const status = sync.status, result = sync.result;
  syncGmailSentSyncGates();
  const enable = $("#gmail-sent-sync-enable");
  enable.classList.toggle("hidden", !status || status.read_ready === true);
  const authorization = $("#gmail-sent-sync-authorization");
  authorization.classList.toggle("hidden", !available || !sync.authorizationUrl || status?.read_ready === true);
  if (sync.authorizationUrl && available) authorization.setAttribute("href", sync.authorizationUrl);
  else authorization.removeAttribute("href");
  const chip = $("#gmail-sent-sync-chip");
  chip.textContent = busy ? "Checking" : sync.error ? "Needs attention" : status?.read_ready ? "Connected" : "Setup needed";
  chip.className = `status-chip ${sync.error ? "blocked" : status?.read_ready ? "ready" : "info"}`;
  summary.textContent = !available ? "Wait for the app connection and workspace to be ready."
    : busy ? sync.authorizing ? "Opening Google authorization…" : "Checking Gmail sent status…"
      : sync.error || sync.notice || (status?.status === "authorization_required"
        ? "Enable sent-status sync to check sent mail. Your existing draft connection remains available."
        : status?.status === "disconnected"
          ? "Connect Gmail to check sent status. Manual marking remains available."
          : result?.status === "partial" ? "Some requests need review. Unverified requests keep their existing status."
            : result?.status === "busy" ? "Another sent-status check is running. Try Sync now shortly."
              : result?.status === "cooldown" ? "Showing the latest check. Use Sync now to check again."
                : result ? "Sent-status check finished. Only verified matches update local history."
                  : "Sent status is checked automatically when you open Recent Work.");
  const counts = $("#gmail-sent-sync-counts");
  counts.classList.toggle("hidden", !result);
  for (const [name, key] of Object.entries({ checked: "checked_count", sent: "sent_count", unchanged: "unchanged_count", drafted: "still_drafted_count", missing: "missing_draft_count", review: "needs_review_count", errors: "error_count" })) {
    const field = $(`#gmail-sent-sync-${name}`);
    field.textContent = sentSyncCount(result?.[key]);
    if (["drafted", "missing", "review", "errors"].includes(name)) field.parentElement?.classList.toggle("hidden", result?.[key] === undefined);
  }
  const checked = typeof result?.checked_at === "string" && result.checked_at.length <= 64 && Number.isFinite(Date.parse(result.checked_at))
    ? new Date(result.checked_at).toLocaleString() : "Not checked yet";
  $("#gmail-sent-sync-checked-at").textContent = `Last checked: ${checked}`;
  const warnings = $("#gmail-sent-sync-warnings");
  warnings.replaceChildren();
  for (const warning of (Array.isArray(result?.warnings) ? result.warnings : []).slice(0, 20)) {
    if (typeof warning !== "string") continue;
    const item = document.createElement("li"); item.textContent = warning.slice(0, 500); warnings.append(item);
  }
}

async function refreshSentSyncHistory(workspaceId) {
  const previous = state.reference;
  const data = await requestJson("/api/reference");
  if (!gmailSentSyncContextCurrent(workspaceId) || data?.workspace_id !== workspaceId || state.reference !== previous) return false;
  if (!Array.isArray(data.duplicates) || !Array.isArray(data.draft_log)) return false;
  state.reference = { ...previous, duplicates: data.duplicates, draft_log: data.draft_log };
  renderHistoryRecords();
  return true;
}

function syncGmailSentStatus({ force = false } = {}) {
  const sync = state.gmailSentSync, workspaceId = state.workspaceDraft.workspaceId;
  if (!gmailSentSyncContextCurrent(workspaceId) || sync.authorizing || (!force && state.activePanel !== "history")) {
    renderGmailSentSync(); return Promise.resolve(null);
  }
  if (sync.pending) return sync.pending;
  const now = Date.now();
  if (!force && sync.lastAttemptAt !== null && now - sync.lastAttemptAt < 60000) return Promise.resolve(sync.result);
  sync.lastAttemptAt = now; sync.error = ""; sync.notice = "";
  sync.pending = Promise.resolve().then(async () => {
    try {
      const status = await requestJson("/api/gmail/sent-sync/status");
      if (!gmailSentSyncResponseCurrent(status, workspaceId)) {
        if (gmailSentSyncContextCurrent(workspaceId)) sync.error = "Sent-status response could not be verified. Reload the app before trying again.";
        return null;
      }
      if (!["ready", "authorization_required", "disconnected"].includes(status.status)) throw new Error("Unexpected sent-sync readiness");
      sync.status = status;
      if (status.last_result && typeof status.last_result === "object" && !Array.isArray(status.last_result)) sync.result = status.last_result;
      if (status.status !== "ready" || status.connected !== true || status.read_ready !== true) return status;
      sync.authorizationUrl = "";
      const result = await requestJson("/api/gmail/sent-sync", { method: "POST", body: JSON.stringify({ workspace_id: workspaceId, force }) });
      if (!gmailSentSyncResponseCurrent(result, workspaceId)) {
        if (gmailSentSyncContextCurrent(workspaceId)) sync.error = "Sent-status response could not be verified. Reload the app before trying again.";
        return null;
      }
      if (!["complete", "partial", "cooldown", "busy", "authorization_required", "error"].includes(result.status)) throw new Error("Unexpected sent-sync status");
      if (result.status === "authorization_required") sync.status = { ...status, status: result.status, read_ready: false };
      sync.result = result;
      if (result.status === "error") sync.error = "Sent-status sync could not finish. Try Sync now.";
      if (result.managed_data_changed === true || Number.isSafeInteger(result.sent_count) && result.sent_count > 0) {
        let refreshed = false;
        try { refreshed = await refreshSentSyncHistory(workspaceId); } catch { /* Confirmed sync counts survive a failed history reload. */ }
        if (!refreshed && gmailSentSyncContextCurrent(workspaceId)) {
          sync.notice = "Local history changed. Use Refresh app data to reload the history lists.";
        }
      }
      return result;
    } catch {
      if (gmailSentSyncContextCurrent(workspaceId)) sync.error = "Sent-status sync could not finish. Try Sync now.";
      return null;
    }
  }).finally(() => { sync.pending = null; renderGmailSentSync(); });
  renderGmailSentSync();
  return sync.pending;
}

async function enableGmailSentSync() {
  const sync = state.gmailSentSync, workspaceId = state.workspaceDraft.workspaceId;
  if (!gmailSentSyncContextCurrent(workspaceId) || sync.pending || sync.authorizing) return null;
  sync.authorizing = true; sync.error = ""; sync.notice = ""; sync.authorizationUrl = ""; renderGmailSentSync();
  try {
    const result = await startGmailOAuth("sent_sync");
    if (!gmailSentSyncContextCurrent(workspaceId)) return null;
    sync.notice = "Complete Google authorization, using Open Google authorization below if needed. Then click Sync now.";
    return result;
  } catch {
    if (gmailSentSyncContextCurrent(workspaceId)) sync.error = "Google authorization could not be opened. Check Gmail setup and try again.";
    return null;
  } finally { sync.authorizing = false; renderGmailSentSync(); }
}

function renderGmailApiResult(data, kind = "") {
  const box = $("#gmail-api-result");
  if (!box) return;
  if (!data) {
    box.className = "result-card compact-result hidden";
    box.textContent = "";
    return;
  }
  const confirmation = data.confirmation && typeof data.confirmation === "object" ? data.confirmation : data;
  const status = confirmation.status || data.status || kind || "info";
  const chipKind = statusChipClass(status === "created" ? "ready" : status);
  const creationConfirmed = ["created", "created_unrecorded"].includes(status) && Boolean(confirmation.draft_id);
  const outcomeText = creationConfirmed
    ? status === "created_unrecorded" ? "The Gmail draft exists. Finish saving its local record; creating another draft is blocked." : "Created as a Gmail draft only. Review and send manually in Gmail."
    : status === "not_created" && data.reauthorization_required
      ? "Authorization failed before Gmail draft creation. Your reviewed PDF and Manual Draft Handoff are preserved. Reconnect Gmail before using direct creation again."
    : status === "creation_uncertain" ? "Check Gmail before choosing a recovery action. Reloading or preparing again will not create a second draft."
    : ["blocked", "error"].includes(status)
    ? "No Gmail draft creation was confirmed. Check Gmail before retrying if the request may have reached it."
    : "This message does not confirm that a Gmail draft was created.";
  const duplicates = (
    confirmation.duplicate_records_created
    || data.duplicate_keys
    || data.record?.duplicate_keys
    || []
  )
    .map((item) => [item.case_number, item.service_date, item.service_period_label].filter(Boolean).join(" · "))
    .filter(Boolean)
    .join("; ");
  const hashes = confirmation.attachment_sha256 && typeof confirmation.attachment_sha256 === "object"
    ? Object.entries(confirmation.attachment_sha256)
    : [];
  box.className = `result-card compact-result ${chipKind}`;
  box.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(data.message || status.replaceAll("_", " "))}</strong>
        <p>${escapeHtml(outcomeText)}</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${confirmation.fake_mode ? `<div><span class="status-chip info">synthetic smoke</span></div>` : ""}
    ${confirmation.draft_id ? `<div>Draft ID: <code>${escapeHtml(confirmation.draft_id)}</code></div>` : ""}
    ${confirmation.message_id ? `<div>Message ID: <code>${escapeHtml(confirmation.message_id)}</code></div>` : ""}
    ${confirmation.thread_id ? `<div>Thread ID: <code>${escapeHtml(confirmation.thread_id)}</code></div>` : ""}
    ${confirmation.to ? `<div>To: <code>${escapeHtml(confirmation.to)}</code></div>` : ""}
    ${confirmation.subject ? `<div>Subject: <strong>${escapeHtml(confirmation.subject)}</strong></div>` : ""}
    ${confirmation.attachment_basenames?.length ? `<div>Attachments: ${confirmation.attachment_basenames.map((item) => `<code>${escapeHtml(item)}</code>`).join(" ")}</div>` : ""}
    ${hashes.length ? `<details><summary>Attachment hashes</summary><pre class="draft-args">${escapeHtml(JSON.stringify(Object.fromEntries(hashes), null, 2))}</pre></details>` : ""}
    ${duplicates ? `<div>Duplicate protection: <strong>${escapeHtml(duplicates)}</strong></div>` : ""}
    ${confirmation.draft_log_path ? `<div>Draft log: <code>${escapeHtml(confirmation.draft_log_path)}</code></div>` : ""}
    ${data.attempt_id && ["creation_uncertain", "created_unrecorded"].includes(status) ? `
      <details><summary>Original attempted email</summary><pre class="draft-args">${escapeHtml(JSON.stringify(data.gmail_create_draft_args || {}, null, 2))}</pre></details>
      ${status === "created_unrecorded" ? `<button type="button" class="mini-button" data-recover-gmail-attempt="record">Finish local recording</button>` : `
        <p>If the draft exists, check its recipient, text and every attachment against this original email, then enter its draft and message IDs in the manual recovery fields below.</p>
        <button type="button" class="mini-button" data-recover-gmail-attempt="existing">Record the existing Gmail draft</button>
        <button type="button" class="mini-button" data-recover-gmail-attempt="absent">I checked Gmail and no draft exists</button>
      `}
    ` : ""}
    ${confirmation.draft_id ? `
      <div class="button-row compact-button-row">
        <button type="button" class="mini-button" data-verify-created-draft="true">Verify created draft</button>
      </div>
    ` : ""}
  `;
}

function renderGmailVerifyResult(data, kind = "") {
  const box = $("#gmail-verify-result");
  if (!box) return;
  if (!data) {
    box.className = "result-card compact-result hidden";
    box.textContent = "";
    return;
  }
  const status = data.status || kind || "info";
  const chipKind = statusChipClass(status === "verified" ? "ready" : status === "not_found" || status === "reconciliation_mismatch" ? "blocked" : status);
  const mismatchRows = [];
  if (data.expected_message_id && data.message_id && data.message_id_matches === false) {
    mismatchRows.push(`Message ID differs from the local value: Gmail has ${data.message_id}.`);
  }
  if (data.expected_thread_id && data.thread_id && data.thread_id_matches === false) {
    mismatchRows.push(`Thread ID differs from the local value: Gmail has ${data.thread_id}.`);
  }
  box.className = `result-card compact-result ${chipKind}`;
  box.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(data.message || status.replaceAll("_", " "))}</strong>
        <p>Read-only Gmail draft verification. No local records were changed.</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${data.fake_mode ? `<div><span class="status-chip info">synthetic smoke</span></div>` : ""}
    ${data.draft_id ? `<div>Draft ID: <code>${escapeHtml(data.draft_id)}</code></div>` : ""}
    ${data.message_id ? `<div>Message ID: <code>${escapeHtml(data.message_id)}</code></div>` : ""}
    ${data.thread_id ? `<div>Thread ID: <code>${escapeHtml(data.thread_id)}</code></div>` : ""}
    ${data.to ? `<div>To: <code>${escapeHtml(data.to)}</code></div>` : ""}
    ${data.subject ? `<div>Subject: <strong>${escapeHtml(data.subject)}</strong></div>` : ""}
    ${mismatchRows.length ? `<ul>${mismatchRows.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>` : ""}
    <div><span class="status-chip info">${escapeHtml(data.gmail_api_action || "users.drafts.get")}</span></div>
  `;
}

async function verifyGmailDraft() {
  const captured = { revision: state.workflowRevision, prepared: state.lastPrepared };
  const draftId = $("#record_draft_id")?.value.trim() || "";
  if (!draftId) {
    throw new Error("Paste or create a Gmail draft ID before verifying it.");
  }
  const data = await requestWorkflowJson("/api/gmail/drafts/verify", {
    method: "POST",
    body: JSON.stringify(removeEmpty({
      draft_id: draftId,
      message_id: $("#record_message_id")?.value.trim() || "",
      thread_id: $("#record_thread_id")?.value.trim() || "",
    })),
  }, captured);
  if (!data) return null;
  renderGmailVerifyResult(data, data.status || "verified");
  setStatus(data.status || "verified", data.message || "Gmail draft verification completed.");
  return data;
}

async function verifyCreatedGmailDraft() {
  const captured = { revision: state.workflowRevision, prepared: state.lastPrepared };
  const confirmation = state.lastGmailCreateConfirmation || {};
  const draftId = String(confirmation.draft_id || $("#record_draft_id")?.value.trim() || "").trim();
  if (!draftId) {
    throw new Error("Create a Gmail draft before verifying the created draft.");
  }
  const data = await requestWorkflowJson("/api/gmail/drafts/verify", {
    method: "POST",
    body: JSON.stringify(removeEmpty({
      draft_id: draftId,
      message_id: confirmation.message_id || $("#record_message_id")?.value.trim() || "",
      thread_id: confirmation.thread_id || $("#record_thread_id")?.value.trim() || "",
    })),
  }, captured);
  if (!data) return null;
  renderGmailVerifyResult(data, data.status || "verified");
  setStatus(data.status || "verified", data.message || "Gmail draft verification completed.");
  return data;
}

async function createGmailApiDraft() {
  if (state.gmailCreateInFlight) return null;
  if (!$("#gmail_handoff_reviewed")?.checked) {
    throw new Error("Review the PDF preview and exact Gmail args before creating a Gmail draft.");
  }
  const target = preparedRecordTarget();
  if (!target?.draft_payload) {
    throw new Error("Prepare a PDF and Gmail draft payload before creating a Gmail draft.");
  }
  if (preparedPayloadAlreadyRecorded(target.draft_payload) || state.gmailCreateCompletedPayload === target.draft_payload) {
    throw new Error("This email already has a recorded draft or an unresolved Gmail attempt. Review the existing draft or recover its attempt in Recent Work.");
  }
  if (selectedEmailLifecycleBlocked()) throw new Error("A member request needs correction before another email can be created.");
  const supersedes = $("#record_supersedes").value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  const correctionReason = $("#correction_reason")?.value.trim() || "";
  const captured = { revision: state.workflowRevision, prepared: state.lastPrepared };
  const requestId = ++state.gmailCreateRequestId;
  state.gmailCreateInFlight = true;
  renderGmailApiResult({ status: "info", message: "Creating Gmail draft and recording duplicate protection..." }, "info");
  syncActionGates();
  const progress = typeof getActiveProgress === "function" ? getActiveProgress() : null;
  progress?.start("Creating Gmail draft...", "Draft-only API call; no email is sent");
  try {
    const data = await requestJson("/api/gmail/drafts/create", {
      method: "POST",
      body: JSON.stringify(removeEmpty({
        payload: target.draft_payload,
        gmail_handoff_reviewed: true,
        supersedes,
        correction_reason: correctionReason,
        notes: correctionReason || $("#record_notes").value.trim() || preparedRecordNote(target),
        ...currentPreparedReviewFields(target.draft_payload),
      })),
    });
    if (data.status === "not_created" && data.reauthorization_required && data.gmail_draft_create_called === false) {
      state.gmailStatus = { ...(data.gmail_status || state.gmailStatus || {}), connected: false,
        draft_create_ready: false, reauthorization_required: true, manual_handoff_ready: true,
        recommended_mode: "manual_handoff" };
      renderGmailStatus(state.gmailStatus);
      if (!isWorkflowResponseCurrent(captured.revision, state.workflowRevision, captured.prepared, state.lastPrepared)) {
        showAlert("The earlier email was not created because Gmail needs reconnecting. The current request and PDFs were preserved.", "blocked");
        return data;
      }
      state.lastGmailCreateConfirmation = data;
      renderGmailApiResult(data, "blocked");
      setStatus("blocked", data.message);
      showAlert(data.message, "blocked");
      renderNextSafeAction({ state: "manual_draft_handoff", blocked: false,
        title: "Use Manual Draft Handoff or reconnect Gmail", detail: data.message,
        why: "Authorization failed before Gmail draft creation.", allowed_next: "Build the handoff for this reviewed PDF, or reconnect Gmail." });
      return data;
    }
    if (["creation_uncertain", "created_unrecorded"].includes(data.status)) {
      if (!isWorkflowResponseCurrent(captured.revision, state.workflowRevision, captured.prepared, state.lastPrepared)) {
        showAlert(data.message + " Return to the earlier email to recover it; another create remains blocked.", "blocked");
        return data;
      }
      state.gmailCreateCompletedPayload = target.draft_payload;
      state.lastGmailCreateConfirmation = data;
      if (data.draft_id) $("#record_draft_id").value = data.draft_id;
      if (data.message_id) $("#record_message_id").value = data.message_id;
      if (data.thread_id) $("#record_thread_id").value = data.thread_id;
      renderGmailApiResult(data);
      setStatus("blocked", data.message);
      showAlert(data.message, "blocked");
      return data;
    }
    if (!isWorkflowResponseCurrent(captured.revision, state.workflowRevision, captured.prepared, state.lastPrepared)) {
      showAlert("The earlier selected email was created as a draft and recorded locally. Its IDs were not applied to the current selection. Check Recent Work for that draft.", "recorded");
      await loadReference();
      return data;
    }
    $("#record_payload").value = target.draft_payload;
    $("#record_draft_id").value = data.draft_id || data.confirmation?.draft_id || "";
    $("#record_message_id").value = data.message_id || data.confirmation?.message_id || "";
    $("#record_thread_id").value = data.thread_id || data.confirmation?.thread_id || "";
    $("#record_status").value = "active";
    state.gmailCreateCompletedPayload = target.draft_payload;
    state.locallyRecordedPayload = target.draft_payload;
    state.recordedPreparedPayloads.add(target.draft_payload);
    state.lastGmailCreateConfirmation = data.confirmation && typeof data.confirmation === "object" ? data.confirmation : data;
    renderGmailApiResult(data, "created");
    setStatus("recorded", "Gmail draft created and recorded locally. Review and send it manually in Gmail.");
    showAlert("Gmail draft created and duplicate protection updated.", "recorded");
    refreshHomeWorkflow();
    renderNextSafeAction({ state: "review_gmail_draft_args", blocked: false,
      title: "Review the created draft in Gmail",
      detail: "The selected email was created and recorded. Review its recipient and attachments in Gmail, then send it yourself.",
      why: "This request already has a Gmail draft and local duplicate protection.",
      allowed_next: "Review the existing draft in Gmail, or select another prepared email." });
    await loadReference();
    return data;
  } catch (error) {
    if (!isWorkflowResponseCurrent(captured.revision, state.workflowRevision, captured.prepared, state.lastPrepared)) {
      showAlert(`The earlier selected email request failed: ${error.message}. The current selection was not changed.`, "info");
      return null;
    }
    throw error;
  } finally {
    progress?.stop();
    if (state.gmailCreateRequestId === requestId) state.gmailCreateInFlight = false;
    syncActionGates();
  }
}

async function recoverGmailAttempt(action, options = {}) {
  if (state.gmailCreateInFlight) return null;
  const previous = options.attempt || state.lastGmailCreateConfirmation || {};
  if (!previous.attempt_id) throw new Error("No Gmail attempt is selected for recovery.");
  const captured = { revision: state.workflowRevision, prepared: state.lastPrepared };
  const requestId = ++state.gmailCreateRequestId;
  const request = { gmail_handoff_reviewed: true };
  if (action === "absent") {
    if (!window.confirm("Have you checked Gmail Drafts and confirmed that this email does not exist? This allows a new draft to be created.")) return null;
    Object.assign(request, { resolve_attempt_id: previous.attempt_id, confirmation_phrase: "I CHECKED GMAIL: NO DRAFT", resolution_reason: "User checked Gmail and confirmed the original attempted email does not exist." });
  } else {
    if (action === "existing" && !window.confirm("Have you checked that the existing Gmail draft has the original recipient, text and every reviewed attachment?")) return null;
    Object.assign(request, { recover_attempt_id: previous.attempt_id, confirmation_phrase: "I CHECKED THE EXISTING GMAIL DRAFT",
      draft_id: previous.draft_id || (options.history ? String(options.draft_id || "").trim() : $("#record_draft_id").value.trim()),
      message_id: previous.message_id || (options.history ? String(options.message_id || "").trim() : $("#record_message_id").value.trim()),
      thread_id: previous.thread_id || (options.history ? String(options.thread_id || "").trim() : $("#record_thread_id").value.trim()) });
    if (!request.draft_id || !request.message_id) throw new Error("Enter both the existing draft ID and message ID in this recovery card.");
  }
  state.gmailCreateInFlight = true;
  syncActionGates();
  const progress = typeof getActiveProgress === "function" ? getActiveProgress() : null;
  progress?.start("Recovering Gmail draft attempt...", action);
  try {
    const data = await requestJson("/api/gmail/drafts/create", { method: "POST", body: JSON.stringify(request) });
    if (options.history) {
      renderHistoryDraftActionResult(data, data.status === "created" ? "recorded" : "info");
      if (state.lastGmailCreateConfirmation?.attempt_id === previous.attempt_id) {
        state.lastGmailCreateConfirmation = data;
        if (data.status === "not_created") state.gmailCreateCompletedPayload = "";
        renderGmailApiResult(data);
      }
      await loadReference();
      return data;
    }
    if (!isWorkflowResponseCurrent(captured.revision, state.workflowRevision, captured.prepared, state.lastPrepared)) {
      showAlert(`The earlier email recovery completed: ${data.message}. The current selection was not changed.`, "info");
      await loadReference();
      return data;
    }
    state.lastGmailCreateConfirmation = data;
    if (data.status === "not_created") {
      state.gmailCreateCompletedPayload = "";
      $("#record_draft_id").value = "";
      $("#record_message_id").value = "";
      $("#record_thread_id").value = "";
    } else if (data.status === "created") {
      $("#record_draft_id").value = data.draft_id || "";
      $("#record_message_id").value = data.message_id || "";
      $("#record_thread_id").value = data.thread_id || "";
      $("#record_payload").value = data.draft_payload || previous.draft_payload || "";
      state.locallyRecordedPayload = data.draft_payload || previous.draft_payload || "";
      if (state.locallyRecordedPayload) state.recordedPreparedPayloads.add(state.locallyRecordedPayload);
      refreshHomeWorkflow();
      renderNextSafeAction(state.currentNextSafeAction);
    }
    renderGmailApiResult(data);
    setStatus(data.status === "created" ? "recorded" : data.status === "not_created" ? "ready" : "blocked", data.message);
    showAlert(data.message, data.status === "created" ? "recorded" : "info");
    await loadReference();
    return data;
  } finally {
    progress?.stop();
    if (state.gmailCreateRequestId === requestId) state.gmailCreateInFlight = false;
    syncActionGates();
  }
}

async function startGooglePhotosOAuth() {
  const data = await requestJson("/api/google-photos/oauth/start", { method: "POST" });
  state.googlePhotosStatus = { ...(state.googlePhotosStatus || {}), configured: true, connected: false };
  renderGooglePhotosPickerResult({
    status: data.status,
    message: "OAuth window opened. Finish Google authorization, then return here and refresh status.",
  });
  if (data.authorization_url) {
    window.open(safeGooglePopupUrl(data.authorization_url), "_blank", "noopener,noreferrer");
  }
  return data;
}

async function createGooglePhotosPickerSession() {
  const data = await requestJson("/api/google-photos/picker/session", {
    method: "POST",
    body: JSON.stringify({ max_items: 1 }),
  });
  state.googlePhotosPicker = data;
  $("#google-photos-session-id").value = data.session_id || "";
  renderGooglePhotosPickerResult({
    ...data,
    message: "Picker session created. Choose one image in Google Photos, then check or import the selection.",
  });
  if (data.picker_uri) {
    window.open(safeGooglePopupUrl(data.picker_uri, { allowSubdomains: true }), "_blank", "noopener,noreferrer");
  }
  return data;
}

async function checkGooglePhotosPickerSelection() {
  const sessionId = $("#google-photos-session-id").value.trim();
  if (!sessionId) throw new Error("Create or paste a Google Photos Picker session first.");
  const data = await requestJson(`/api/google-photos/picker/session/${encodeURIComponent(sessionId)}`);
  state.googlePhotosPicker = { ...(state.googlePhotosPicker || {}), ...data };
  renderGooglePhotosPickerResult(data);
  return data;
}

async function importGooglePhotosPickerSelection() {
  if (state.sourceRecoveryKeys.size) return null;
  const sessionId = $("#google-photos-session-id").value.trim();
  if (!sessionId) throw new Error("Create or paste a Google Photos Picker session first.");
  const fileKey = `google-photos-picker:${sessionId}`;
  state.sourceRecoveryKeys.add(fileKey);
  syncSourceRecoveryGates();
  const progress = typeof getActiveProgress === "function" ? getActiveProgress() : null;
  progress?.start("Importing Google Photos selection...", sessionId);
  try {
    const payload = {
      session_id: sessionId,
      profile: $("#profile").value || "",
      personal_profile_id: $("#personal_profile_id").value || "",
      visible_metadata_text: $("#google-photos-metadata").value.trim(),
      ai_recovery: $("#ai_recovery_mode").value || "auto",
    };
    state.currentReviewOrigin = "source";
    clearPreparedArtifacts("source changed");
    clearSourceCaseReview();
    const capturedRevision = state.workflowRevision;
    const pending = { fileKey, revision: capturedRevision };
    state.sourceUploadPending = pending;
    const data = await requestWorkflowJson("/api/google-photos/picker/import", {
      method: "POST",
      body: JSON.stringify(payload),
    }, { revision: capturedRevision });
    if (!data) return null;
    adoptUploadedSource(data);
    fillFormFromIntake(state.currentIntake);
    renderSourceEvidence(data);
    renderAiRecovery(data.ai_recovery);
    renderGooglePhotosPickerResult({
      ...data,
      status: "imported",
      message: "Google Photos image imported. Review what I found below before any PDF or Gmail draft step.",
    });
    if (state.sourceCaseCandidates.length > 1) {
      selectSourceCase(0, { persist: false, focus: false });
      await refreshSourceClaimReviews();
    }
    else await reviewIntake({ openDrawer: false });
    if (data.source?.sha256 && state.currentIntake?.source_sha256 !== data.source.sha256) return null;
    focusHomeReviewCard();
    return data;
  } finally {
    progress?.stop();
    state.sourceRecoveryKeys.delete(fileKey);
    if (state.sourceUploadPending?.fileKey === fileKey) state.sourceUploadPending = null;
    syncSourceRecoveryGates();
  }
}

function renderPublicReadiness(data) {
  const chip = $("#public-readiness-chip");
  const body = $("#public-readiness-result");
  if (!chip || !body) return;
  const gate = data?.tracked_gate || data || {};
  const ready = Boolean(data?.tracked_gate ? gate.public_repo_ready : (gate.public_ready ?? gate.public_repo_ready));
  chip.textContent = ready ? "ready" : "blocked";
  chip.className = `status-chip ${ready ? "ready" : "blocked"}`;
  const pathBlockers = (gate.path_blockers || []).map((item) => item.path || item);
  const blockedPaths = [...pathBlockers, ...(gate.blocked_paths || [])].slice(0, 8);
  const metadataBlockers = (gate.metadata_blockers || []).slice(0, 8);
  const findings = (gate.content_findings || []).slice(0, 8);
  const gitBlockers = gate.git_blockers || [];
  const workspaceGate = data?.workspace_gate || null;
  const workspaceBlockedCount = Number(workspaceGate?.blocker_count || 0);
  const workspaceNote = workspaceGate
    ? `<div class="data-item"><strong>Local overlays</strong><span>${escapeHtml(data.workspace_privacy_note || "Full-workspace privacy gate is separate from tracked Git publishing.")}</span></div>
       <div class="data-item"><strong>Full workspace gate</strong><span>${escapeHtml(workspaceGate.public_ready ? "ready" : `blocked (${workspaceBlockedCount} blocker${workspaceBlockedCount === 1 ? "" : "s"})`)}</span></div>`
    : "";
  body.className = `result-card ${ready ? "ready" : "blocked"}`;
  body.innerHTML = `
    <div class="result-header">
      <div>
        <strong>${escapeHtml(data?.message || "Run the privacy gate before publishing.")}</strong>
        <p>${escapeHtml(gate?.blocker_count ?? data?.blocker_count ?? 0)} tracked blocker${Number(gate?.blocker_count || data?.blocker_count || 0) === 1 ? "" : "s"} found.</p>
      </div>
      <span class="status-chip ${ready ? "ready" : "blocked"}">${ready ? "ready" : "blocked"}</span>
    </div>
    ${workspaceNote}
    ${gitBlockers.map((item) => `<div class="data-item"><strong>Git</strong><span>${escapeHtml(item)}</span></div>`).join("")}
    ${blockedPaths.map((item) => `<div class="data-item"><strong>Private path</strong><code>${escapeHtml(item)}</code></div>`).join("")}
    ${metadataBlockers.map((item) => `<div class="data-item"><strong>Missing metadata</strong><code>${escapeHtml(item)}</code></div>`).join("")}
    ${findings.map((item) => `<div class="data-item"><strong>${escapeHtml(item.kind)}</strong><code>${escapeHtml(item.path)}:${escapeHtml(item.line)}</code></div>`).join("")}
  `;
}

async function runPublicReadiness() {
  const data = await requestJson("/api/public-readiness");
  renderPublicReadiness(data);
  return data;
}

async function buildPublicCandidate() {
  const data = await requestJson("/api/public-candidate/build", { method: "POST" });
  renderPublicReadiness({
    ...data.gate,
    message: `${data.gate.message} Candidate: ${data.candidate_path}`,
  });
  return data;
}

function formatBackupAge(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return "No backup yet";
  const value = Number(seconds);
  if (value < 60) return "just now";
  if (value < 3600) return `${Math.floor(value / 60)} min ago`;
  if (value < 86400) return `${Math.floor(value / 3600)} h ago`;
  return `${Math.floor(value / 86400)} d ago`;
}

function renderBackupStatus(data) {
  const chip = $("#backup-status-chip");
  const body = $("#local-backup-status");
  if (!chip || !body) return;
  const status = data?.status || "recommended";
  const chipKind = statusChipClass(status);
  chip.textContent = status.replaceAll("_", " ");
  chip.className = `status-chip ${chipKind}`;
  const latest = data?.latest_backup_file
    ? `<div class="data-item"><strong>Backup file</strong><code>${escapeHtml(data.latest_backup_file)}</code></div>`
    : `<div class="data-item"><strong>Backup file</strong><span>No backup file found yet.</span></div>`;
  const age = `<div class="data-item"><strong>Age</strong><span>${escapeHtml(formatBackupAge(data?.latest_backup_age_seconds))}</span></div>`;
  const counts = data?.managed_counts || {};
  const countRows = Object.entries(counts).map(([key, value]) => (
    `<div class="data-item"><strong>${escapeHtml(key)}</strong><span>${escapeHtml(value)} record${Number(value) === 1 ? "" : "s"}</span></div>`
  )).join("");
  body.className = `result-card compact-result ${chipKind}`;
  body.innerHTML = `
    <div class="result-header">
      <div>
        <strong>Latest backup</strong>
        <p>${escapeHtml(data?.message || "Backup recommended before high-risk local edits.")}</p>
        <p>Backup recommended before high-risk local edits to profiles, court emails, destinations, or restores.</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${latest}
    ${age}
    ${countRows}
  `;
}

function maybeShowBackupReminder(actionName) {
  if (!state.backupStatus?.backup_recommended) return false;
  renderLocalBackupResult({
    status: "recommended",
    message: `Backup recommended before ${actionName}. Use Export backup first if this edit is not trivial.`,
    counts: state.backupStatus.managed_counts || {},
  }, "recommended");
  return true;
}

function renderLocalBackupResult(data, kind = "info") {
  const chip = $("#backup-status-chip");
  const body = $("#local-backup-result");
  if (!chip || !body) return;
  const status = data?.status || kind || "idle";
  const chipKind = statusChipClass(status === "exported" || status === "restored" ? "ready" : status);
  chip.textContent = status.replaceAll("_", " ");
  chip.className = `status-chip ${chipKind}`;
  const counts = data?.counts || {};
  const countRows = Object.entries(counts).map(([key, value]) => (
    `<div class="data-item"><strong>${escapeHtml(key)}</strong><span>${escapeHtml(value)} record${Number(value) === 1 ? "" : "s"}</span></div>`
  )).join("");
  const backupFile = data?.backup_file ? `<div class="data-item"><strong>Backup file</strong><code>${escapeHtml(data.backup_file)}</code></div>` : "";
  const preRestore = data?.pre_restore_backup_file ? `<div class="data-item"><strong>Pre-restore backup</strong><code>${escapeHtml(data.pre_restore_backup_file)}</code></div>` : "";
  const datasets = data?.dataset_names || data?.restored_datasets || [];
  const datasetRow = datasets.length ? `<div class="data-item"><strong>Datasets</strong><span>${escapeHtml(datasets.join(", "))}</span></div>` : "";
  const restoreRequirements = data?.restore_requirements?.confirmation_phrase
    ? `<div class="data-item"><strong>Required restore phrase</strong><code>${escapeHtml(data.restore_requirements.confirmation_phrase)}</code></div>`
    : "";
  const restoreReason = data?.restore_reason
    ? `<div class="data-item"><strong>Restore reason</strong><span>${escapeHtml(data.restore_reason)}</span></div>`
    : "";
  body.className = `result-card ${chipKind}`;
  body.innerHTML = `
    <div class="result-header">
      <div>
        <strong>${escapeHtml(data?.message || "No backup action has run yet.")}</strong>
        <p>Local backup actions never create or send Gmail messages.</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${backupFile}
    ${preRestore}
    ${datasetRow}
    ${restoreRequirements}
    ${restoreReason}
    ${countRows}
  `;
}

function localBackupJsonText() {
  const value = $("#local-backup-json").value.trim();
  if (!value) {
    throw new Error("Paste or export backup JSON before previewing a restore.");
  }
  return value;
}

async function exportLocalBackup() {
  const data = await requestJson("/api/backup/export", { method: "POST" });
  $("#local-backup-json").value = JSON.stringify(data.backup, null, 2);
  state.localBackupPreview = null;
  $("#confirm-local-backup-restore").checked = false;
  $("#local-backup-restore-phrase").value = "";
  $("#local-backup-restore-reason").value = "";
  renderLocalBackupResult(data, "exported");
  if (data.backup_status) {
    state.backupStatus = data.backup_status;
    renderBackupStatus(state.backupStatus);
  }
  return data;
}

async function previewLocalBackupImport() {
  const data = await requestJson("/api/backup/import-preview", {
    method: "POST",
    body: JSON.stringify({ backup_json: localBackupJsonText() }),
  });
  state.localBackupPreview = data;
  $("#confirm-local-backup-restore").checked = false;
  $("#local-backup-restore-phrase").value = "";
  $("#local-backup-restore-reason").value = "";
  renderLocalBackupResult(data, "ready");
  return data;
}

async function restoreLocalBackupImport() {
  maybeShowBackupReminder("restoring backup data");
  if (!state.localBackupPreview) {
    throw new Error("Preview backup import before restoring local data.");
  }
  if (!$("#confirm-local-backup-restore").checked) {
    throw new Error("Check the restore confirmation box before using Restore backup after preview.");
  }
  const confirmationPhrase = $("#local-backup-restore-phrase").value.trim();
  const restoreReason = $("#local-backup-restore-reason").value.trim();
  if (!confirmationPhrase) {
    throw new Error("Type the exact restore confirmation phrase before restoring local data.");
  }
  if (!restoreReason) {
    throw new Error("Add a short restore reason before restoring local data.");
  }
  const data = await requestJson("/api/backup/import", {
    method: "POST",
    body: JSON.stringify({
      backup_json: localBackupJsonText(),
      confirm_restore: true,
      confirmation_phrase: confirmationPhrase,
      restore_reason: restoreReason,
    }),
  });
  state.localBackupPreview = null;
  $("#confirm-local-backup-restore").checked = false;
  $("#local-backup-restore-phrase").value = "";
  $("#local-backup-restore-reason").value = "";
  renderLocalBackupResult(data, "restored");
  if (data.backup_status) {
    state.backupStatus = data.backup_status;
    renderBackupStatus(state.backupStatus);
  }
  await loadReference();
  return data;
}

function legalPdfImportJsonText() {
  const value = $("#legalpdf-import-json").value.trim();
  if (!value) {
    throw new Error("Paste a backup JSON before previewing a LegalPDF import.");
  }
  return value;
}

function renderImportDiffRows(rows, keyLabel) {
  if (!rows?.length) {
    return `<div class="data-item"><strong>${escapeHtml(keyLabel)}</strong><span>No records in this dataset.</span></div>`;
  }
  return rows.map((row) => {
    const label = row.source_key || row.key || row.target_key || "record";
    const target = row.target_key && row.target_key !== row.source_key
      ? ` -> ${row.target_key}`
      : "";
    const email = row.incoming_email ? ` · ${row.incoming_email}` : "";
    const changeCount = Number(row.change_count || 0);
    return `
      <div class="data-item import-diff-row">
        <strong>${escapeHtml(label)}${escapeHtml(target)}</strong>
        <span>
          <span class="status-chip ${statusChipClass(row.action)}">${escapeHtml(row.action || "preview")}</span>
          ${escapeHtml(row.incoming_description || row.name || "")}${escapeHtml(email)}
          ${changeCount ? ` · ${escapeHtml(changeCount)} change${changeCount === 1 ? "" : "s"}` : ""}
        </span>
      </div>
    `;
  }).join("");
}

function renderIntegrationChecklistRows(tasks) {
  if (!tasks?.length) {
    return `<div class="data-item"><strong>Integration checklist</strong><span>No adapter tasks were generated.</span></div>`;
  }
  return tasks.map((task) => {
    const key = task.source_key && task.source_key !== task.target_key
      ? `${task.source_key} -> ${task.target_key}`
      : task.target_key || task.source_key || "record";
    const changeCount = Number(task.change_count || 0);
    return `
      <div class="data-item import-diff-row">
        <strong>${escapeHtml(task.number || "")}. ${escapeHtml(task.title || "Review integration task")}</strong>
        <span>
          <span class="status-chip ${statusChipClass(task.action)}">${escapeHtml(task.action || "review")}</span>
          ${escapeHtml(task.category || "integration")} · ${escapeHtml(key)}
          ${changeCount ? ` · ${escapeHtml(changeCount)} change${changeCount === 1 ? "" : "s"}` : ""}
        </span>
        <span>${escapeHtml(task.detail || "")}</span>
      </div>
    `;
  }).join("");
}

function renderAdapterImportPlanRows(tasks) {
  if (!tasks?.length) {
    return `<div class="data-item"><strong>Adapter import plan</strong><span>No import-plan tasks were generated.</span></div>`;
  }
  return tasks.map((task) => {
    const key = task.source_key && task.source_key !== task.target_key
      ? `${task.source_key} -> ${task.target_key}`
      : task.target_key || task.source_key || "record";
    const blockers = task.blockers?.length
      ? `<span>${escapeHtml(task.blockers.join("; "))}</span>`
      : `<span>No blocking issue detected; still requires future review before any import.</span>`;
    const chipClass = task.blocking ? "blocked" : statusChipClass(task.action || "review");
    return `
      <div class="data-item import-diff-row">
        <strong>${escapeHtml(task.number || "")}. ${escapeHtml(task.title || "Review adapter import task")}</strong>
        <span>
          <span class="status-chip ${chipClass}">${task.blocking ? "blocked" : escapeHtml(task.action || "review")}</span>
          ${escapeHtml(task.category || "integration")} · ${escapeHtml(key)} · ${escapeHtml(task.merge_policy || "review_first")}
        </span>
        ${blockers}
      </div>
    `;
  }).join("");
}

function renderLegalPdfImportPreview(data, kind = "info") {
  const chip = $("#legalpdf-import-chip");
  const body = $("#legalpdf-import-preview-result");
  if (!chip || !body) return;
  const status = data?.status || kind || "idle";
  const chipKind = statusChipClass(status === "previewed" ? "ready" : status);
  chip.textContent = status.replaceAll("_", " ");
  chip.className = `status-chip ${chipKind}`;
  const counts = data?.counts || {};
  const countRows = Object.entries(counts).map(([key, value]) => (
    `<div class="data-item"><strong>${escapeHtml(key)}</strong><span>${escapeHtml(value)} record${Number(value) === 1 ? "" : "s"}</span></div>`
  )).join("");
  const datasets = data?.dataset_names?.length
    ? `<div class="data-item"><strong>Datasets</strong><span>${escapeHtml(data.dataset_names.join(", "))}</span></div>`
    : "";
  const markdownFile = data?.preview_report_markdown_file
    ? `<div class="data-item"><strong>Markdown report</strong><code>${escapeHtml(data.preview_report_markdown_file)}</code></div>`
    : "";
  const jsonFile = data?.preview_report_json_file
    ? `<div class="data-item"><strong>JSON report</strong><code>${escapeHtml(data.preview_report_json_file)}</code></div>`
    : "";
  const applyJsonFile = data?.apply_report_json_file
    ? `<div class="data-item"><strong>Apply report</strong><code>${escapeHtml(data.apply_report_json_file)}</code></div>`
    : "";
  const applyMarkdownFile = data?.apply_report_markdown_file
    ? `<div class="data-item"><strong>Apply Markdown report</strong><code>${escapeHtml(data.apply_report_markdown_file)}</code></div>`
    : "";
  const preApplyBackup = data?.pre_apply_backup_file
    ? `<div class="data-item"><strong>Pre-apply backup</strong><code>${escapeHtml(data.pre_apply_backup_file)}</code></div>`
    : "";
  const profileSummary = data?.profile_action_summary
    ? `<div class="data-item"><strong>Profile summary</strong><span>${escapeHtml(JSON.stringify(data.profile_action_summary))}</span></div>`
    : "";
  const courtSummary = data?.court_email_action_summary
    ? `<div class="data-item"><strong>Court email summary</strong><span>${escapeHtml(JSON.stringify(data.court_email_action_summary))}</span></div>`
    : "";
  const checklistRows = data?.checklist
    ? `
      <h4>Integration checklist</h4>
      <div class="data-list">${renderIntegrationChecklistRows(data.checklist)}</div>
      ${data.checklist_markdown ? `<details class="inline-details"><summary>Checklist Markdown</summary><pre class="draft-args">${escapeHtml(data.checklist_markdown)}</pre></details>` : ""}
    `
    : "";
  const adapterPlanRows = data?.adapter_plan_tasks
    ? `
      <h4>Adapter import plan</h4>
      <div class="data-list">${renderAdapterImportPlanRows(data.adapter_plan_tasks)}</div>
      ${data.blocking_count !== undefined ? `<div class="data-item"><strong>Blocking tasks</strong><span>${escapeHtml(data.blocking_count)}</span></div>` : ""}
      ${data.plan_markdown ? `<details class="inline-details"><summary>Adapter Plan Markdown</summary><pre class="draft-args">${escapeHtml(data.plan_markdown)}</pre></details>` : ""}
    `
    : "";
  const appliedProfiles = data?.applied_profiles?.length
    ? `
      <h4>Applied service profiles</h4>
      <div class="data-list">${data.applied_profiles.map((item) => `
        <div class="data-item">
          <strong>${escapeHtml(item.target_key || item.source_key || "profile")}</strong>
          <span>${escapeHtml(item.action || "applied")}${item.preserved_required_default_paths?.length ? ` · preserved ${escapeHtml(item.preserved_required_default_paths.join(", "))}` : ""}</span>
        </div>
      `).join("")}</div>
    `
    : "";
  const appliedCourts = data?.applied_court_emails?.length
    ? `
      <h4>Applied court emails</h4>
      <div class="data-list">${data.applied_court_emails.map((item) => `
        <div class="data-item">
          <strong>${escapeHtml(item.key || "court email")}</strong>
          <span>${escapeHtml(item.action || "applied")}</span>
        </div>
      `).join("")}</div>
    `
    : "";
  const changedText = data?.managed_data_changed
    ? "Local Honorários reference files were changed after explicit confirmation. LegalPDF Translate was not modified. Gmail is not involved."
    : "No local files were changed. This wizard cannot create or send Gmail messages.";
  body.className = `result-card ${chipKind}`;
  body.innerHTML = `
    <div class="result-header">
      <div>
        <strong>${escapeHtml(data?.message || "No LegalPDF integration preview has run yet.")}</strong>
        <p>${escapeHtml(changedText)}</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${datasets}
    ${markdownFile}
    ${jsonFile}
    ${applyJsonFile}
    ${applyMarkdownFile}
    ${preApplyBackup}
    ${countRows}
    ${profileSummary}
    <h4>Profile mappings</h4>
    <div class="data-list">${renderImportDiffRows(data?.profile_mappings || [], "Profiles")}</div>
    ${courtSummary}
    <h4>Court-email differences</h4>
    <div class="data-list">${renderImportDiffRows(data?.court_email_differences || [], "Court emails")}</div>
    ${checklistRows}
    ${adapterPlanRows}
    ${appliedProfiles}
    ${appliedCourts}
  `;
}

async function previewLegalPdfImport() {
  const data = await requestJson("/api/integration/import-preview", {
    method: "POST",
    body: JSON.stringify({
      backup_json: legalPdfImportJsonText(),
      profile_mapping_text: $("#legalpdf-profile-mapping").value,
    }),
  });
  state.legalPdfImportPreview = data;
  renderLegalPdfImportPreview(data, "ready");
  return data;
}

async function exportLegalPdfImportReport() {
  const data = await requestJson("/api/integration/import-report", {
    method: "POST",
    body: JSON.stringify({
      backup_json: legalPdfImportJsonText(),
      profile_mapping_text: $("#legalpdf-profile-mapping").value,
    }),
  });
  state.legalPdfImportPreview = data.preview || null;
  renderLegalPdfImportPreview({
    ...(data.preview || {}),
    status: data.status,
    message: data.message,
    preview_report_markdown_file: data.preview_report_markdown_file,
    preview_report_json_file: data.preview_report_json_file,
  }, "ready");
  return data;
}

async function buildLegalPdfIntegrationChecklist() {
  const data = await requestJson("/api/integration/checklist", {
    method: "POST",
    body: JSON.stringify({
      backup_json: legalPdfImportJsonText(),
      profile_mapping_text: $("#legalpdf-profile-mapping").value,
    }),
  });
  state.legalPdfImportPreview = data.preview || null;
  renderLegalPdfImportPreview({
    ...(data.preview || {}),
    status: data.status,
    message: data.message,
    checklist: data.checklist || [],
    checklist_markdown: data.checklist_markdown || "",
  }, "ready");
  return data;
}

async function buildLegalPdfAdapterImportPlan() {
  const data = await requestJson("/api/integration/import-plan", {
    method: "POST",
    body: JSON.stringify({
      backup_json: legalPdfImportJsonText(),
      profile_mapping_text: $("#legalpdf-profile-mapping").value,
    }),
  });
  state.legalPdfImportPreview = data.preview || null;
  renderLegalPdfImportPreview({
    ...(data.preview || {}),
    status: data.status,
    message: data.message,
    adapter_plan_tasks: data.tasks || [],
    blocking_count: data.blocking_count,
    plan_markdown: data.plan_markdown || "",
  }, "ready");
  return data;
}

async function applyLegalPdfAdapterImportPlan() {
  const data = await requestJson("/api/integration/apply-import-plan", {
    method: "POST",
    body: JSON.stringify({
      backup_json: legalPdfImportJsonText(),
      profile_mapping_text: $("#legalpdf-profile-mapping").value,
      confirm_apply: $("#confirm-legalpdf-import-apply")?.checked || false,
      confirmation_phrase: $("#legalpdf-apply-phrase")?.value || "",
      apply_reason: $("#legalpdf-apply-reason")?.value || "",
    }),
  });
  state.legalPdfImportPreview = data.plan?.preview || null;
  renderLegalPdfImportPreview({
    ...(data.plan?.preview || {}),
    status: data.status,
    message: data.message,
    adapter_plan_tasks: data.plan?.tasks || [],
    blocking_count: data.plan?.blocking_count,
    plan_markdown: data.plan?.plan_markdown || "",
    applied_profiles: data.applied_profiles || [],
    applied_court_emails: data.applied_court_emails || [],
    apply_report_json_file: data.apply_report_json_file || "",
    apply_report_markdown_file: data.apply_report_markdown_file || "",
    pre_apply_backup_file: data.pre_apply_backup_file || "",
    managed_data_changed: data.managed_data_changed,
  }, "ready");
  await loadReference();
  if (data.backup_status) {
    state.backupStatus = data.backup_status;
    renderBackupStatus(state.backupStatus);
  }
  await loadLegalPdfApplyHistory();
  return data;
}

function renderLegalPdfApplyHistory(data) {
  const card = $("#legalpdf-apply-history-result");
  const body = $("#legalpdf-apply-history-body");
  if (!card || !body) return;
  const reports = data?.reports || [];
  const rows = reports.length
    ? reports.map((report) => {
      const profiles = report.applied_profiles?.length
        ? report.applied_profiles.map((item) => `${item.target_key || item.source_key || "profile"} (${item.action || "applied"})`).join(", ")
        : "No profile changes";
      const courts = report.applied_court_emails?.length
        ? report.applied_court_emails.map((item) => `${item.key || "court email"} (${item.action || "applied"})`).join(", ")
        : "No court-email changes";
      const preserved = report.applied_profiles?.flatMap((item) => item.preserved_required_default_paths || []).filter(Boolean) || [];
      const reportId = report.report_id || pathBasename(report.report_json_file || "").replace(/\.json$/i, "");
      return `
        <div class="data-item import-diff-row">
          <strong>${escapeHtml(report.created_at || "LegalPDF import apply")}</strong>
          <span><span class="status-chip ${statusChipClass(report.status || "ready")}">${escapeHtml(report.status || "ready")}</span> ${escapeHtml(report.apply_reason || "No apply reason recorded.")}</span>
          <span><strong>Profiles:</strong> ${escapeHtml(profiles)}</span>
          <span><strong>Court emails:</strong> ${escapeHtml(courts)}</span>
          ${preserved.length ? `<span><strong>Preserved local defaults:</strong> ${escapeHtml([...new Set(preserved)].join(", "))}</span>` : ""}
          ${report.profile_change_ids?.length ? `<span><strong>Profile change IDs:</strong> ${escapeHtml(report.profile_change_ids.join(", "))}</span>` : ""}
          ${report.pre_apply_backup_file ? `<span><strong>Pre-apply backup:</strong> <code>${escapeHtml(report.pre_apply_backup_file)}</code></span>` : ""}
          ${report.report_json_file ? `<span><strong>JSON report:</strong> <code>${escapeHtml(report.report_json_file)}</code></span>` : ""}
          ${report.report_markdown_file ? `<span><strong>Markdown report:</strong> <code>${escapeHtml(report.report_markdown_file)}</code></span>` : ""}
          ${reportId ? `<button type="button" class="mini-button" data-legalpdf-report-id="${escapeHtml(reportId)}">Details</button>` : ""}
          ${reportId ? `<button type="button" class="mini-button" data-legalpdf-restore-report-id="${escapeHtml(reportId)}">Restore plan</button>` : ""}
        </div>
      `;
    }).join("")
    : `<div class="data-item"><strong>LegalPDF Apply History</strong><span>No guarded LegalPDF import has been applied yet.</span></div>`;
  card.classList.remove("hidden");
  body.innerHTML = `
    <div class="data-list">${rows}</div>
    <p class="field-hint">History is read-only. It shows summaries only, not the full import plan or source backup payload.</p>
  `;
}

function renderLegalPdfApplyDetail(data) {
  const body = $("#legalpdf-apply-detail-body");
  if (!body) return;
  const comparison = data?.comparison || {};
  const profileRows = (comparison.profiles || []).map((item) => `
    <div class="data-item import-diff-row">
      <strong>${escapeHtml(item.target_key || "profile")}</strong>
      <span><span class="status-chip ${statusChipClass(item.current_status || "ready")}">${escapeHtml(item.current_status || "unknown")}</span> ${item.current_matches_applied ? "matches applied hash" : "does not match applied hash"}</span>
      <span><strong>Action:</strong> ${escapeHtml(item.action || "")}</span>
      ${item.preserved_required_default_paths?.length ? `<span><strong>Preserved local defaults:</strong> ${escapeHtml(item.preserved_required_default_paths.join(", "))}</span>` : ""}
      <span><strong>Pre-apply hash:</strong> <code>${escapeHtml(item.pre_apply_hash || item.pre_apply_status || "unavailable")}</code></span>
      <span><strong>Applied hash:</strong> <code>${escapeHtml(item.applied_hash || "missing")}</code></span>
      <span><strong>Current hash:</strong> <code>${escapeHtml(item.current_hash || "missing")}</code></span>
    </div>
  `).join("");
  const courtRows = (comparison.court_emails || []).map((item) => `
    <div class="data-item import-diff-row">
      <strong>${escapeHtml(item.key || "court email")}</strong>
      <span><span class="status-chip ${statusChipClass(item.current_status || "ready")}">${escapeHtml(item.current_status || "unknown")}</span> ${item.current_matches_applied ? "matches applied hash" : "does not match applied hash"}</span>
      <span><strong>Action:</strong> ${escapeHtml(item.action || "")}</span>
      <span><strong>Pre-apply hash:</strong> <code>${escapeHtml(item.pre_apply_hash || item.pre_apply_status || "unavailable")}</code></span>
      <span><strong>Applied hash:</strong> <code>${escapeHtml(item.applied_hash || "missing")}</code></span>
      <span><strong>Current hash:</strong> <code>${escapeHtml(item.current_hash || "missing")}</code></span>
    </div>
  `).join("");
  body.innerHTML = `
    <div class="result-card ${data?.status === "ready" ? "ready" : "blocked"}">
      <div class="result-header">
        <div>
          <strong>LegalPDF Apply Detail</strong>
          <p>${escapeHtml(data?.message || "Read-only redacted comparison.")}</p>
        </div>
        <span class="status-chip ${statusChipClass(data?.status || "ready")}">${escapeHtml(data?.status || "ready")}</span>
      </div>
      <div class="data-list">
        <div class="data-item">
          <strong>${escapeHtml(data?.report?.report_id || "Apply report")}</strong>
          <span><strong>Backup available:</strong> ${data?.backup_available ? "yes" : "no"}</span>
          ${data?.report?.pre_apply_backup_file ? `<span><strong>Pre-apply backup:</strong> <code>${escapeHtml(data.report.pre_apply_backup_file)}</code></span>` : ""}
        </div>
        ${profileRows || `<div class="data-item"><strong>Profiles</strong><span>No profile comparison rows.</span></div>`}
        ${courtRows || `<div class="data-item"><strong>Court emails</strong><span>No court-email comparison rows.</span></div>`}
      </div>
      <p class="field-hint">This detail view is read-only. It shows hashes and statuses only, not raw backup records or the full import plan.</p>
    </div>
  `;
}

function renderLegalPdfRestorePlan(data) {
  const body = $("#legalpdf-apply-detail-body");
  if (!body) return;
  const plan = data?.restore_plan || {};
  const reportId = data?.report?.report_id || data?.source_apply_report_id || "";
  const profileRows = (plan.profiles || []).map((item) => `
    <div class="data-item import-diff-row">
      <strong>${escapeHtml(item.target_key || "profile")}</strong>
      <span><span class="status-chip ${statusChipClass(item.restore_action === "blocked" ? "blocked" : "ready")}">${escapeHtml(item.restore_action || "restore")}</span> ${item.would_change_current ? "would change current record" : "current already matches pre-apply state"}</span>
      <span><strong>Applied action:</strong> ${escapeHtml(item.applied_action || "")}</span>
      <span><strong>Backup record:</strong> ${escapeHtml(item.backup_record_status || "unknown")}</span>
      <span><strong>Current record:</strong> ${escapeHtml(item.current_record_status || "unknown")}</span>
      <span><strong>Pre-apply hash:</strong> <code>${escapeHtml(item.pre_apply_hash || item.backup_record_status || "unavailable")}</code></span>
      <span><strong>Current hash:</strong> <code>${escapeHtml(item.current_hash || "missing")}</code></span>
      ${item.blockers?.length ? `<span><strong>Blockers:</strong> ${escapeHtml(item.blockers.join(", "))}</span>` : ""}
    </div>
  `).join("");
  const courtRows = (plan.court_emails || []).map((item) => `
    <div class="data-item import-diff-row">
      <strong>${escapeHtml(item.key || "court email")}</strong>
      <span><span class="status-chip ${statusChipClass(item.restore_action === "blocked" ? "blocked" : "ready")}">${escapeHtml(item.restore_action || "restore")}</span> ${item.would_change_current ? "would change current record" : "current already matches pre-apply state"}</span>
      <span><strong>Applied action:</strong> ${escapeHtml(item.applied_action || "")}</span>
      <span><strong>Backup record:</strong> ${escapeHtml(item.backup_record_status || "unknown")}</span>
      <span><strong>Current record:</strong> ${escapeHtml(item.current_record_status || "unknown")}</span>
      <span><strong>Pre-apply hash:</strong> <code>${escapeHtml(item.pre_apply_hash || item.backup_record_status || "unavailable")}</code></span>
      <span><strong>Current hash:</strong> <code>${escapeHtml(item.current_hash || "missing")}</code></span>
      ${item.blockers?.length ? `<span><strong>Blockers:</strong> ${escapeHtml(item.blockers.join(", "))}</span>` : ""}
    </div>
  `).join("");
  const restoreControls = data?.status === "ready" && Number(data?.blocking_count || 0) === 0 && reportId
    ? `
      <div class="result-card blocked legalpdf-restore-confirmation">
        <div class="result-header">
          <div>
            <strong>Apply this restore locally</strong>
            <p>This writes only this app's reference files from the pre-apply backup. LegalPDF Translate was not modified, Gmail is not involved, and a pre-restore backup will be created first.</p>
          </div>
          <span class="status-chip blocked">Guarded write</span>
        </div>
        <div class="form-grid">
          <label for="legalpdf-restore-reason">
            Restore reason
            <input id="legalpdf-restore-reason" autocomplete="off" placeholder="Example: imported the wrong LegalPDF profile mapping">
          </label>
          <label for="legalpdf-restore-phrase">
            Confirmation phrase
            <input id="legalpdf-restore-phrase" autocomplete="off" placeholder="RESTORE LEGALPDF APPLY BACKUP">
          </label>
        </div>
        <label class="check-row">
          <input id="confirm-legalpdf-restore" type="checkbox">
          <span>I reviewed the restore plan and want to restore this app's local reference data from the pre-apply backup.</span>
        </label>
        <div class="button-row compact-button-row">
          <button type="button" class="mini-button" data-legalpdf-apply-restore-report-id="${escapeHtml(reportId)}">Restore local references from backup</button>
        </div>
      </div>
    `
    : "";
  const restoreReport = data?.restore_report_json_file
    ? `
      <div class="result-card ready">
        <div class="result-header">
          <div>
            <strong>Restore report</strong>
            <p>Local restore finished with an audit report and a pre-restore backup.</p>
          </div>
          <span class="status-chip ready">${escapeHtml(data.status || "restored")}</span>
        </div>
        <div class="data-list">
          <div class="data-item"><strong>Restore report JSON</strong><code>${escapeHtml(data.restore_report_json_file)}</code></div>
          <div class="data-item"><strong>Pre-restore backup</strong><code>${escapeHtml(data.pre_restore_backup_file || "")}</code></div>
        </div>
      </div>
    `
    : "";
  body.innerHTML = `
    <div class="result-card ${data?.status === "ready" ? "ready" : "blocked"}">
      <div class="result-header">
        <div>
          <strong>LegalPDF Restore Plan</strong>
          <p>${escapeHtml(data?.message || "Read-only restore preview.")}</p>
        </div>
        <span class="status-chip ${statusChipClass(data?.status || "ready")}">${escapeHtml(data?.status || "ready")}</span>
      </div>
      <div class="data-list">
        <div class="data-item">
          <strong>${escapeHtml(data?.report?.report_id || "Apply report")}</strong>
          <span><strong>Restore allowed:</strong> ${data?.restore_allowed ? "yes" : "no - preview only"}</span>
          <span><strong>Backup available:</strong> ${data?.backup_available ? "yes" : "no"}</span>
          <span><strong>Blockers:</strong> ${escapeHtml(data?.blocking_count ?? 0)}</span>
        </div>
        ${profileRows || `<div class="data-item"><strong>Profiles</strong><span>No profile restore rows.</span></div>`}
        ${courtRows || `<div class="data-item"><strong>Court emails</strong><span>No court-email restore rows.</span></div>`}
      </div>
      <p class="field-hint">This restore plan is read-only. It shows hashes and intended actions only; no local files were changed and no LegalPDF data was touched.</p>
    </div>
    ${restoreControls}
    ${restoreReport}
  `;
}

async function loadLegalPdfApplyHistory() {
  const data = await requestJson("/api/integration/apply-history");
  state.applyHistoryLoaded = true;
  renderLegalPdfApplyHistory(data);
  return data;
}

async function loadLegalPdfApplyDetail(reportId) {
  if (!reportId) throw new Error("Missing LegalPDF apply report id.");
  const data = await requestJson(`/api/integration/apply-detail?report_id=${encodeURIComponent(reportId)}`);
  renderLegalPdfApplyDetail(data);
  return data;
}

async function loadLegalPdfRestorePlan(reportId) {
  if (!reportId) throw new Error("Missing LegalPDF apply report id.");
  const data = await requestJson(`/api/integration/apply-restore-plan?report_id=${encodeURIComponent(reportId)}`);
  renderLegalPdfRestorePlan(data);
  return data;
}

async function applyLegalPdfRestore(reportId) {
  if (!reportId) throw new Error("Missing LegalPDF apply report id.");
  const payload = {
    report_id: reportId,
    confirm_restore: Boolean($("#confirm-legalpdf-restore")?.checked),
    confirmation_phrase: $("#legalpdf-restore-phrase")?.value.trim() || "",
    restore_reason: $("#legalpdf-restore-reason")?.value.trim() || "",
  };
  const data = await requestJson("/api/integration/apply-restore", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  renderLegalPdfRestorePlan(data);
  await loadReference();
  await loadBackupStatus();
  await loadLegalPdfApplyHistory();
  return data;
}

function historySourceRecords(source) {
  if (source === "duplicates") return state.reference?.duplicates || [];
  return state.reference?.draft_log || [];
}

function historyRecordByIndex(source, index) {
  const records = historySourceRecords(source);
  const record = records[Number(index)];
  if (!record) {
    throw new Error("History record is no longer available. Refresh Recent Work and try again.");
  }
  return record;
}

function isActiveDraftHistoryRecord(record, defaultStatus = "") {
  return ["active", "drafted"].includes(historyRecordStatus(record, defaultStatus));
}

function lastNotFoundVerificationMatches(record, index, source) {
  const verification = state.lastHistoryDraftVerification || {};
  const draftId = String(record?.draft_id || "").trim();
  const messageId = String(record?.message_id || "").trim();
  return verification.status === "not_found"
    && verification.source === source
    && String(verification.index) === String(index)
    && verification.draft_id === draftId
    && (!verification.message_id || verification.message_id === messageId);
}

function renderHistoryDraftActions(record, index, source, defaultStatus = "") {
  const draftId = String(record?.draft_id || "").trim();
  if (!draftId) return "";
  const messageId = String(record?.message_id || "").trim();
  const canMarkSent = isActiveDraftHistoryRecord(record, defaultStatus) && messageId;
  const canMarkNotFound = isActiveDraftHistoryRecord(record, defaultStatus) && messageId && lastNotFoundVerificationMatches(record, index, source);
  const canArchive = isActiveDraftHistoryRecord(record, defaultStatus) && messageId;
  const archiveDisabled = state.historyDraftArchivePending || !gmailSentSyncContextCurrent(state.workspaceDraft.workspaceId);
  return `
    <div class="button-row compact-button-row history-row-actions">
      <button type="button" class="mini-button" data-history-verify-draft="${escapeHtml(index)}" data-history-source="${escapeHtml(source)}">Verify draft exists</button>
      ${canMarkSent ? `<button type="button" class="mini-button" data-history-mark-sent="${escapeHtml(index)}" data-history-source="${escapeHtml(source)}">Mark manually sent</button>` : ""}
      ${canArchive ? `<button type="button" class="mini-button" data-history-archive-draft="${escapeHtml(index)}" data-history-source="${escapeHtml(source)}"${archiveDisabled ? " disabled" : ""}>Remove from Drafted — keep warning</button>` : ""}
      ${canMarkNotFound ? `<button type="button" class="mini-button" data-history-mark-not-found="${escapeHtml(index)}" data-history-source="${escapeHtml(source)}">Mark missing — keep warning</button>` : ""}
    </div>
  `;
}

function syncHistoryDraftArchiveGates() {
  const confirmation = state.historyDraftArchiveConfirmation;
  if (confirmation && !gmailSentSyncContextCurrent(confirmation.workspaceId)) resolveHistoryDraftArchiveConfirmation(false);
  const disabled = state.historyDraftArchivePending || !gmailSentSyncContextCurrent(state.workspaceDraft.workspaceId);
  document.querySelectorAll("[data-history-archive-draft]").forEach(button => {
    button.disabled = disabled;
    button.setAttribute("aria-disabled", disabled ? "true" : "false");
  });
}

function resolveHistoryDraftArchiveConfirmation(confirmed = false) {
  const confirmation = state.historyDraftArchiveConfirmation;
  if (!confirmation) return;
  state.historyDraftArchiveConfirmation = null;
  const dialog = $("#archive-draft-dialog");
  if (dialog?.open) dialog.close();
  confirmation.resolve(Boolean(confirmed) && gmailSentSyncContextCurrent(confirmation.workspaceId));
}

function confirmHistoryDraftArchive(identities, workspaceId) {
  const dialog = $("#archive-draft-dialog");
  if (!dialog || state.historyDraftArchiveConfirmation) return Promise.resolve(false);
  $("#archive-draft-details").textContent = [...new Set(identities)].join("\n");
  return new Promise((resolve, reject) => {
    state.historyDraftArchiveConfirmation = { workspaceId, resolve };
    try {
      dialog.showModal();
      $("#archive-draft-cancel").focus();
    } catch (error) {
      state.historyDraftArchiveConfirmation = null;
      reject(error);
    }
  });
}

function renderHistoryDraftActionResult(data, kind = "") {
  const box = $("#history-draft-action-result");
  if (!box) return;
  if (!data) {
    box.className = "result-card compact-result hidden";
    box.textContent = "";
    return;
  }
  const status = data.status || kind || "info";
  const localRecovery = Boolean(data.recovered_existing_draft);
  const noDraftResolution = status === "not_created" && data.create_retry_allowed === true;
  const chipKind = statusChipClass(status === "verified" || localRecovery || noDraftResolution ? "ready" : status);
  const operationText = localRecovery
    ? "The existing draft and duplicate protection were recorded locally. Gmail was not contacted and no new draft was created."
    : noDraftResolution
    ? "Your Gmail check was saved locally. Gmail was not contacted; creating another draft requires a separate action."
    : status === "recorded"
    ? "Local bookkeeping only. Gmail was not contacted and no email was sent."
    : ["verified", "not_found", "reconciliation_mismatch"].includes(status)
    ? "Read-only Gmail draft verification. No local records were changed."
    : "Review this operation's result before continuing.";
  const duplicateCount = Number(data.recorded_duplicate_count || data.duplicate_records_created?.length || 0);
  box.className = `result-card compact-result ${chipKind}`;
  box.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(data.message || status.replaceAll("_", " "))}</strong>
        <p>${escapeHtml(operationText)}</p>
      </div>
      <span class="status-chip ${chipKind}">${escapeHtml(status.replaceAll("_", " "))}</span>
    </div>
    ${data.draft_id ? `<div>Draft ID: <code>${escapeHtml(data.draft_id)}</code></div>` : ""}
    ${data.message_id ? `<div>Message ID: <code>${escapeHtml(data.message_id)}</code></div>` : ""}
    ${data.thread_id ? `<div>Thread ID: <code>${escapeHtml(data.thread_id)}</code></div>` : ""}
    ${data.sent_date ? `<div>Sent date: <strong>${escapeHtml(data.sent_date)}</strong></div>` : ""}
    ${data.gmail_api_action ? `<div><span class="status-chip info">${escapeHtml(data.gmail_api_action)}</span></div>` : ""}
    ${duplicateCount ? `<div>Duplicate records updated: <strong>${escapeHtml(duplicateCount)}</strong></div>` : ""}
  `;
}

function historyDraftStatusPayload(record, { status = "sent", sentDate = "", notes = "" } = {}) {
  const payloadPath = String(record.payload || record.draft_payload || "").trim();
  return removeEmpty({
    payload: payloadPath,
    draft_payload: String(record.draft_payload || "").trim(),
    case_number: record.case_number,
    service_date: record.service_date,
    service_period_label: record.service_period_label,
    service_start_time: record.service_start_time,
    service_end_time: record.service_end_time,
    recipient: record.recipient || record.recipient_email,
    pdf: record.pdf,
    draft_id: record.draft_id,
    message_id: record.message_id,
    thread_id: record.thread_id,
    status,
    sent_date: sentDate,
    notes: notes || `Marked manually sent from Recent Work on ${sentDate}.`,
  });
}

function historyDraftNotFoundPayload(record) {
  return historyDraftStatusPayload(record, {
    status: "not_found",
    notes: "Marked not_found from Recent Work after Gmail draft verification returned not_found.",
  });
}

async function verifyHistoryDraft(index, source = "draft_log") {
  const record = historyRecordByIndex(source, index);
  const draftId = String(record.draft_id || "").trim();
  if (!draftId) throw new Error("This history row has no Gmail draft ID to verify.");
  const data = await requestJson("/api/gmail/drafts/verify", {
    method: "POST",
    body: JSON.stringify(removeEmpty({
      draft_id: draftId,
      message_id: record.message_id,
      thread_id: record.thread_id,
    })),
  });
  if (data.status === "not_found") {
    state.lastHistoryDraftVerification = {
      status: "not_found",
      source,
      index: String(index),
      draft_id: draftId,
      message_id: String(record.message_id || "").trim(),
    };
  } else if (lastNotFoundVerificationMatches(record, index, source)) {
    state.lastHistoryDraftVerification = null;
  }
  renderHistoryDraftActionResult(data, data.status || "verified");
  renderReference();
  setStatus(data.status || "verified", data.message || "Gmail draft verification completed.");
  return data;
}

async function markHistoryDraftSent(index, source = "draft_log") {
  const record = historyRecordByIndex(source, index);
  const draftId = String(record.draft_id || "").trim();
  const messageId = String(record.message_id || "").trim();
  if (!draftId || !messageId) {
    throw new Error("This history row needs both draft ID and message ID before it can be marked sent.");
  }
  const sentDateInput = $("#history-sent-date");
  const sentDate = (sentDateInput?.value || todayIsoDate()).trim();
  if (sentDateInput && !sentDateInput.value) sentDateInput.value = sentDate;
  if (!sentDate) throw new Error("Choose the sent date before marking this draft as sent.");
  const confirmed = window.confirm(`Mark Gmail draft ${draftId} as manually sent on ${sentDate}? This is local bookkeeping only; it does not contact Gmail.`);
  if (!confirmed) return null;
  const data = await requestJson("/api/drafts/status", {
    method: "POST",
    body: JSON.stringify(historyDraftStatusPayload(record, { status: "sent", sentDate })),
  });
  renderHistoryDraftActionResult({ ...data, sent_date: sentDate, message: `Marked ${draftId} as manually sent.` }, "recorded");
  setStatus("recorded", `Marked Gmail draft ${draftId} as manually sent locally.`);
  showAlert("Marked draft as sent locally. Duplicate protection now keeps the sent status.", "recorded");
  await loadReference();
  return data;
}

async function markHistoryDraftNotFound(index, source = "draft_log") {
  const record = historyRecordByIndex(source, index);
  const draftId = String(record.draft_id || "").trim();
  const messageId = String(record.message_id || "").trim();
  if (!draftId || !messageId) {
    throw new Error("This history row needs both draft ID and message ID before it can be marked not_found.");
  }
  if (!lastNotFoundVerificationMatches(record, index, source)) {
    throw new Error("Verify this draft as not_found before marking it locally.");
  }
  const reason = (window.prompt(
    "Short reason for marking this Gmail draft not_found locally:",
    "Read-only Gmail verification returned not_found.",
  ) || "").trim();
  if (!reason) {
    throw new Error("Add a short reconciliation reason before marking this draft not_found locally.");
  }
  const confirmed = window.confirm(`Mark Gmail draft ${draftId} as missing locally? The duplicate warning stays in place for every request in this email. This is local bookkeeping only; it does not contact Gmail.`);
  if (!confirmed) return null;
  const data = await requestJson("/api/gmail/drafts/reconcile-not-found", {
    method: "POST",
    body: JSON.stringify({
      ...historyDraftNotFoundPayload(record),
      confirm_not_found: true,
      reconciliation_reason: reason,
    }),
  });
  if (data.duplicate_protection_retained !== true) {
    throw new Error("The missing-draft status was recorded, but retained protection could not be confirmed. Refresh Recent Work before continuing.");
  }
  state.lastHistoryDraftVerification = null;
  renderHistoryDraftActionResult({ ...data, message: `Marked ${draftId} as missing locally. Duplicate warnings are kept.` }, "recorded");
  setStatus("recorded", `Marked Gmail draft ${draftId} as missing locally. Duplicate warnings are kept.`);
  showAlert("Removed the missing draft from active work. Future attempts for the same case and service date will still warn you.", "recorded");
  await loadReference();
  return data;
}

async function archiveHistoryDraft(index, source = "draft_log") {
  const record = historyRecordByIndex(source, index);
  const workspaceId = state.workspaceDraft.workspaceId;
  if (!gmailSentSyncContextCurrent(workspaceId)) throw new Error("Wait for the current workspace to connect before removing a draft.");
  if (state.historyDraftArchivePending || state.historyDraftArchiveConfirmation) return null;
  const draftId = String(record.draft_id || "").trim();
  const messageId = String(record.message_id || "").trim();
  if (!draftId || !messageId || !isActiveDraftHistoryRecord(record, source === "duplicates" ? "sent" : "")) {
    throw new Error("Only an active recorded draft with both Gmail IDs can be removed from Drafted.");
  }
  const draftLog = (state.reference?.draft_log || []).find(item => item.draft_id === draftId && item.message_id === messageId);
  const children = draftLog?.underlying_requests?.length ? draftLog.underlying_requests
    : (state.reference?.duplicates || []).filter(item => item.draft_id === draftId && item.message_id === messageId);
  const identities = (children.length ? children : [record]).map(item =>
    `${item.case_number || "Recorded request"} · ${item.service_date || "recorded date"}${item.service_period_label ? ` · ${item.service_period_label}` : ""}`);
  const confirmed = await confirmHistoryDraftArchive(identities, workspaceId);
  if (!confirmed) return null;
  if (!gmailSentSyncContextCurrent(workspaceId)) return null;
  const current = historySourceRecords(source).find(item => item.draft_id === draftId && item.message_id === messageId);
  if (!current || !isActiveDraftHistoryRecord(current, source === "duplicates" ? "sent" : "")) {
    throw new Error("This draft's history changed while the confirmation was open. Refresh Recent Work before continuing.");
  }
  state.historyDraftArchivePending = true;
  renderHistoryRecords();
  try {
    const data = await requestJson("/api/drafts/archive", {
      method: "POST",
      body: JSON.stringify({ draft_id: draftId, message_id: messageId, confirm_archive: true, workspace_id: workspaceId }),
    });
    if (!gmailSentSyncContextCurrent(workspaceId)) return null;
    if (data.status !== "recorded" || data.lifecycle_status !== "archived" || data.duplicate_protection_retained !== true) {
      throw new Error("The archive result could not be confirmed. Refresh Recent Work before continuing.");
    }
    state.lastHistoryDraftVerification = null;
    const message = "Removed from Drafted. Duplicate warnings are kept for every request in this email.";
    renderHistoryDraftActionResult({ ...data, message }, "recorded");
    setStatus("recorded", message);
    showAlert(message, "recorded");
    await refreshSentSyncHistory(workspaceId);
    return data;
  } catch (error) {
    if (!gmailSentSyncContextCurrent(workspaceId)) return null;
    throw error;
  } finally {
    state.historyDraftArchivePending = false;
    renderHistoryRecords();
  }
}

function renderPendingGmailAttempts() {
  const box = $("#pending-gmail-attempts");
  if (!box) return;
  const attempts = state.reference?.pending_gmail_attempts || [];
  box.innerHTML = attempts.map(attempt => `
    <div class="result-card blocked" data-pending-gmail-card="${escapeHtml(attempt.attempt_id)}">
      <strong>${attempt.status === "created_unrecorded" ? "Finish recording an existing Gmail draft" : "Check an uncertain Gmail draft"}</strong>
      <p>${escapeHtml(attempt.message)}</p>
      ${attempt.draft_id ? `<p>Draft ID: <code>${escapeHtml(attempt.draft_id)}</code></p>` : ""}
      <details><summary>Original attempted email</summary><pre>${escapeHtml(JSON.stringify(attempt.gmail_create_draft_args || {}, null, 2))}</pre></details>
      ${attempt.status === "creation_uncertain" ? `
        <p>If the draft exists, check its recipient, text and all attachments, then enter its returned IDs.</p>
        <label>Existing draft ID<input data-pending-draft-id autocomplete="off"></label>
        <label>Existing message ID<input data-pending-message-id autocomplete="off"></label>
        <label>Existing thread ID (optional)<input data-pending-thread-id autocomplete="off"></label>
      ` : ""}
      <div class="button-row">
        <button type="button" data-recover-history-attempt="${escapeHtml(attempt.attempt_id)}" data-recovery-action="${attempt.status === "created_unrecorded" ? "record" : "existing"}">${attempt.status === "created_unrecorded" ? "Finish local recording" : "Record the existing Gmail draft"}</button>
        ${attempt.status === "creation_uncertain" ? `<button type="button" data-recover-history-attempt="${escapeHtml(attempt.attempt_id)}" data-recovery-action="absent">I checked Gmail and no draft exists</button>` : ""}
      </div>
    </div>
  `).join("");
}

function renderHistoryRecords() {
  const duplicateRecords = indexedHistoryRecords(state.reference?.duplicates || [], "sent");
  const draftLogRecords = indexedHistoryRecords(state.reference?.draft_log || [], "");
  renderHistoryStatusFilters();

  $("#duplicate-list").innerHTML = duplicateRecords.length ? duplicateRecords.map(({ item, index }) => (
    `<div class="data-item">
      <strong>${escapeHtml(item.case_number)} · ${escapeHtml(item.service_date)}</strong>
      <span class="status-chip ${statusChipClass(historyRecordStatus(item, "sent"))}">${escapeHtml(historyStatusLabel(item, "sent"))}</span>
      <code>${escapeHtml(item.draft_id || item.pdf || "")}</code>
      ${renderHistoryDraftActions(item, index, "duplicates", "sent")}
    </div>`
  )).join("") : `<div class="data-item empty-history-item">No duplicate records for the selected history filter.</div>`;

  $("#draft-log-list").innerHTML = draftLogRecords.length ? draftLogRecords.map(({ item, index }) => (
    `<div class="data-item">
      <strong>${escapeHtml(item.case_number)} · ${escapeHtml(item.service_date)}</strong>
      <span class="status-chip ${statusChipClass(historyRecordStatus(item))}">${escapeHtml(historyStatusLabel(item))}</span>
      <code>${escapeHtml(item.draft_id || "")}</code>
      ${renderHistoryDraftActions(item, index, "draft_log", "")}
    </div>`
  )).join("") : `<div class="data-item empty-history-item">No Gmail draft records for the selected history filter.</div>`;

}

function renderReference() {
  syncManualEntryGate();
  renderPendingGmailAttempts();
  renderSavedCourtEmailOptions();
  const profiles = state.reference?.service_profiles || {};
  const profileSelect = $("#profile");
  const previousProfile = profileSelect.value;
  profileSelect.innerHTML = `<option value="">Auto-detect profile - recommended for uploads</option>` + Object.entries(profiles)
    .map(([key, value]) => `<option value="${escapeHtml(key)}">${escapeHtml(key)} - ${escapeHtml(value.description || "")}</option>`)
    .join("");
  if (previousProfile && Object.prototype.hasOwnProperty.call(profiles, previousProfile)) {
    profileSelect.value = previousProfile;
  }
  renderPersonalProfiles();

  $("#profile-list").innerHTML = Object.entries(profiles).map(([key, value]) => (
    `<div class="data-item">
      <strong>${escapeHtml(key)}</strong>
      <span>${escapeHtml(value.description || "")}</span>
      <button type="button" class="mini-button" data-edit-profile="${escapeHtml(key)}">Edit guarded profile</button>
    </div>`
  )).join("") || `<div class="data-item">No service profiles found.</div>`;

  $("#court-list").innerHTML = (state.reference?.court_emails || []).map((item, index) => (
    `<div class="data-item">
      <strong>${escapeHtml(item.key || item.email)}</strong>
      <span>${escapeHtml(item.name || "")}</span>
      <code>${escapeHtml(item.email || "")}</code>
      <button type="button" class="mini-button" data-edit-court="${index}">Edit</button>
    </div>`
  )).join("");

  $("#destination-list").innerHTML = (state.reference?.known_destinations || []).map((item, index) => (
    `<div class="data-item">
      <strong>${escapeHtml(item.name || item.destination || item.city || "Destination")}</strong>
      <span>${escapeHtml(item.km_one_way ?? item.km ?? "")} km</span>
      <button type="button" class="mini-button" data-edit-destination="${index}">Edit</button>
    </div>`
  )).join("");

  renderHistoryRecords();

  $("#profile-change-list").innerHTML = (state.reference?.profile_change_log || [])
    .map((item, index) => ({ item, index }))
    .reverse()
    .map(({ item, index }) => (
    `<div class="data-item">
      <strong>${escapeHtml(item.record_key || item.profile_key || "")} · ${escapeHtml(item.action || "")}</strong>
      ${item.reference_kind ? `<span class="status-chip info">${escapeHtml(item.reference_kind)}</span>` : ""}
      <span>${escapeHtml((item.changes || []).length)} change(s)</span>
      <code>${escapeHtml(item.reason || item.changed_at || "")}</code>
      <div class="button-row">
        ${item.reference_kind
          ? `<span class="field-hint">Reference edit recorded for audit.</span>`
          : `<button type="button" class="mini-button" data-preview-profile-rollback="${index}">Preview rollback</button>
             <button type="button" class="mini-button" data-restore-profile-rollback="${index}">Restore previous profile</button>`}
      </div>
    </div>`
  )).join("");
}

function collectDestinationReferencePayload() {
  return {
    destination: $("#destination_name").value.trim(),
    km_one_way: $("#destination_km").value.trim(),
    institution_examples: parseReferenceLines($("#destination_examples").value),
    notes: $("#destination_notes").value.trim(),
    change_reason: $("#destination_change_reason").value.trim(),
  };
}

function collectCourtEmailReferencePayload() {
  return {
    key: $("#court_key").value.trim(),
    name: $("#court_name").value.trim(),
    email: $("#court_email").value.trim(),
    payment_entity_aliases: parseReferenceLines($("#court_aliases").value),
    source: $("#court_source").value.trim(),
    change_reason: $("#court_change_reason").value.trim(),
  };
}

function renderReferencePreview(data, cardSelector, textSelector) {
  const card = $(cardSelector);
  const text = $(textSelector);
  card.classList.remove("hidden");
  const change = data.reference_change || {};
  text.textContent = JSON.stringify({
    status: data.status,
    kind: data.kind,
    action: change.action,
    record_key: change.record_key,
    reason: change.reason,
    changes: change.changes || [],
    record: data.record || {},
    write_allowed: data.write_allowed === true,
    send_allowed: data.send_allowed === true,
  }, null, 2);
}

async function previewDestinationReference() {
  const data = await requestJson("/api/reference/destinations/preview", {
    method: "POST",
    body: JSON.stringify(removeEmpty(collectDestinationReferencePayload())),
  });
  renderReferencePreview(data, "#destination-preview-card", "#destination-preview-text");
  setStatus("ready", `Previewed destination ${data.record.destination}. Nothing was saved.`);
  showAlert("Destination diff previewed. Nothing was saved.", "recorded");
}

async function saveDestinationReference() {
  maybeShowBackupReminder("saving destinations");
  const payload = collectDestinationReferencePayload();
  const data = await requestJson("/api/reference/destinations", {
    method: "POST",
    body: JSON.stringify(removeEmpty(payload)),
  });
  renderReferencePreview(data, "#destination-preview-card", "#destination-preview-text");
  setStatus("recorded", `Saved destination ${data.record.destination}.`);
  showAlert(`Saved destination ${data.record.destination}.`, "recorded");
  await loadReference();
}

async function previewCourtEmailReference() {
  const data = await requestJson("/api/reference/court-emails/preview", {
    method: "POST",
    body: JSON.stringify(removeEmpty(collectCourtEmailReferencePayload())),
  });
  renderReferencePreview(data, "#court-email-preview-card", "#court-email-preview-text");
  setStatus("ready", `Previewed court email ${data.record.email}. Nothing was saved.`);
  showAlert("Court-email diff previewed. Nothing was saved.", "recorded");
}

async function saveCourtEmailReference() {
  maybeShowBackupReminder("saving court emails");
  const payload = collectCourtEmailReferencePayload();
  const data = await requestJson("/api/reference/court-emails", {
    method: "POST",
    body: JSON.stringify(removeEmpty(payload)),
  });
  renderReferencePreview(data, "#court-email-preview-card", "#court-email-preview-text");
  setStatus("recorded", `Saved court email ${data.record.email}.`);
  showAlert(`Saved court email ${data.record.email}.`, "recorded");
  await loadReference();
}

function collectServiceProfileReferencePayload() {
  return {
    key: $("#profile_key").value.trim(),
    description: $("#profile_description").value.trim(),
    service_date_source: $("#profile_service_date_source").value,
    addressee: $("#profile_addressee").value.trim(),
    payment_entity: $("#profile_payment_entity").value.trim(),
    recipient_email: $("#profile_recipient_email").value.trim(),
    court_email_key: $("#profile_court_email_key").value.trim(),
    service_entity: $("#profile_service_entity").value.trim(),
    service_entity_type: $("#profile_service_entity_type").value,
    entities_differ: $("#profile_entities_differ").checked,
    service_place: $("#profile_service_place").value.trim(),
    service_place_phrase: $("#profile_service_place_phrase").value.trim(),
    claim_transport: $("#profile_claim_transport").checked,
    transport_destination: $("#profile_transport_destination").value.trim(),
    km_one_way: $("#profile_km_one_way").value.trim(),
    closing_city: $("#profile_closing_city").value.trim(),
    source_text_template: $("#profile_source_text_template").value.trim(),
    notes_template: $("#profile_notes_template").value.trim(),
    change_reason: $("#profile_change_reason").value.trim(),
  };
}

async function previewServiceProfileReference() {
  const data = await requestJson("/api/reference/service-profiles/preview", {
    method: "POST",
    body: JSON.stringify(removeEmpty(collectServiceProfileReferencePayload())),
  });
  renderProfilePreview(data);
  setStatus("ready", `Previewed guarded service profile ${data.key}.`);
  showAlert("Profile diff previewed. Nothing was saved.", "recorded");
}

async function saveServiceProfileReference() {
  maybeShowBackupReminder("saving a service profile");
  const payload = collectServiceProfileReferencePayload();
  const data = await requestJson("/api/reference/service-profiles", {
    method: "POST",
    body: JSON.stringify(removeEmpty(payload)),
  });
  renderProfilePreview(data);
  setStatus("recorded", `Saved guarded service profile ${data.key}.`);
  showAlert(`Saved guarded service profile ${data.key}.`, "recorded");
  await loadReference();
}

async function previewProfileRollback(index) {
  const data = await requestJson("/api/reference/service-profiles/rollback-preview", {
    method: "POST",
    body: JSON.stringify(removeEmpty({
      change_index: index,
      reason: $("#profile_change_reason").value.trim(),
    })),
  });
  renderProfilePreview(data);
  setStatus("ready", `Previewed rollback for ${data.key}.`);
  showAlert("Rollback previewed. Nothing was saved.", "recorded");
}

async function restoreProfileRollback(index) {
  maybeShowBackupReminder("restoring a service profile");
  const data = await requestJson("/api/reference/service-profiles/rollback", {
    method: "POST",
    body: JSON.stringify(removeEmpty({
      change_index: index,
      reason: $("#profile_change_reason").value.trim(),
    })),
  });
  renderProfilePreview(data);
  setStatus("recorded", `Restored previous profile for ${data.key}.`);
  showAlert(`Restored previous profile for ${data.key}.`, "recorded");
  await loadReference();
}

function fillDestinationReferenceForm(index) {
  const item = state.reference?.known_destinations?.[index];
  if (!item) return;
  $("#destination_name").value = item.destination || item.name || item.city || "";
  $("#destination_km").value = item.km_one_way ?? item.km ?? "";
  $("#destination_examples").value = (item.institution_examples || []).join("\n");
  $("#destination_notes").value = item.notes || "";
  $("#destination_change_reason").value = "";
  $("#destination-preview-card").classList.add("hidden");
}

function fillCourtEmailReferenceForm(index) {
  const item = state.reference?.court_emails?.[index];
  if (!item) return;
  $("#court_key").value = item.key || "";
  $("#court_name").value = item.name || "";
  $("#court_email").value = item.email || "";
  $("#court_aliases").value = (item.payment_entity_aliases || []).join("\n");
  $("#court_source").value = item.source || "";
  $("#court_change_reason").value = "";
  $("#court-email-preview-card").classList.add("hidden");
}

function fillServiceProfileReferenceForm(key) {
  const item = state.reference?.service_profiles?.[key];
  if (!item) return;
  const defaults = item.defaults || {};
  const transport = defaults.transport || {};
  $("#profile_key").value = key;
  $("#profile_description").value = item.description || "";
  $("#profile_service_date_source").value = defaults.service_date_source || "user_confirmed";
  $("#profile_addressee").value = defaults.addressee || "";
  $("#profile_payment_entity").value = defaults.payment_entity || "";
  $("#profile_recipient_email").value = defaults.recipient_email || "";
  $("#profile_court_email_key").value = defaults.court_email_key || "";
  $("#profile_service_entity").value = defaults.service_entity || "";
  $("#profile_service_entity_type").value = defaults.service_entity_type || "court";
  $("#profile_entities_differ").checked = Boolean(defaults.entities_differ);
  $("#profile_service_place").value = defaults.service_place || "";
  $("#profile_service_place_phrase").value = defaults.service_place_phrase || "";
  $("#profile_claim_transport").checked = defaults.claim_transport !== false;
  $("#profile_transport_destination").value = transport.destination || "";
  $("#profile_km_one_way").value = transport.km_one_way ?? "";
  $("#profile_closing_city").value = defaults.closing_city || "";
  $("#profile_source_text_template").value = item.source_text_template || "";
  $("#profile_notes_template").value = item.notes_template || "";
  $("#profile_change_reason").value = "";
}

function fillServiceProfileProposalForm(proposal) {
  const payload = proposal?.payload || {};
  if (!payload.key) {
    throw new Error("No proposed profile is available from the latest source.");
  }
  $("#profile_key").value = payload.key || "";
  $("#profile_description").value = payload.description || "";
  $("#profile_service_date_source").value = payload.service_date_source || "user_confirmed";
  $("#profile_addressee").value = payload.addressee || "";
  $("#profile_payment_entity").value = payload.payment_entity || "";
  $("#profile_recipient_email").value = payload.recipient_email || "";
  $("#profile_court_email_key").value = payload.court_email_key || "";
  $("#profile_service_entity").value = payload.service_entity || "";
  $("#profile_service_entity_type").value = payload.service_entity_type || "court";
  $("#profile_entities_differ").checked = Boolean(payload.entities_differ);
  $("#profile_service_place").value = payload.service_place || "";
  $("#profile_service_place_phrase").value = payload.service_place_phrase || "";
  $("#profile_claim_transport").checked = payload.claim_transport !== false;
  $("#profile_transport_destination").value = payload.transport_destination || "";
  $("#profile_km_one_way").value = payload.km_one_way ?? "";
  $("#profile_closing_city").value = payload.closing_city || "";
  $("#profile_source_text_template").value = payload.source_text_template || "";
  $("#profile_notes_template").value = payload.notes_template || "";
  $("#profile_change_reason").value = payload.change_reason || "Proposed from uploaded source evidence; review before saving.";
}

function renderProfilePreview(data) {
  const card = $("#profile-preview-card");
  const text = $("#profile-preview-text");
  if (!data) {
    card.classList.add("hidden");
    text.textContent = "";
    return;
  }
  const preview = data.preview || data;
  const change = data.profile_change || null;
  const changeLines = change
    ? [
        `Profile change: ${change.action || ""}`,
        `Reason: ${change.reason || ""}`,
        ...(change.changes || []).map((item) => `${item.change}: ${item.path}\n  before: ${JSON.stringify(item.before)}\n  after: ${JSON.stringify(item.after)}`),
        "",
      ]
    : [];
  card.classList.remove("hidden");
  text.textContent = [
    ...changeLines,
    preview.draft_text || preview.question_text || JSON.stringify(preview.sample_intake || preview, null, 2),
  ].join("\n");
}

function personalProfilesData() {
  return state.reference?.personal_profiles || { profiles: [], primary_profile_id: "" };
}

function personalProfileName(profile) {
  return profile?.display_name || profile?.document_name_override || `${profile?.first_name || ""} ${profile?.last_name || ""}`.trim() || profile?.id || "Profile";
}

function renderPersonalProfileSelector() {
  const select = $("#personal_profile_id");
  if (!select) return;
  const data = personalProfilesData();
  const primary = data.primary_profile_id || "";
  const options = (data.profiles || []).map((profile) => {
    const id = profile.id || "";
    const suffix = id === primary ? " (main)" : "";
    return `<option value="${escapeHtml(id)}">${escapeHtml(personalProfileName(profile) + suffix)}</option>`;
  }).join("");
  select.innerHTML = options || `<option value="">Main profile</option>`;
  if (state.currentIntake?.personal_profile_id) {
    select.value = state.currentIntake.personal_profile_id;
  } else if (primary) {
    select.value = primary;
  }
}

function renderPersonalProfiles() {
  const data = personalProfilesData();
  const profiles = data.profiles || [];
  const primaryId = data.primary_profile_id || "";
  const main = data.main_profile || profiles.find((profile) => profile.id === primaryId) || profiles[0] || {};
  const count = $("#personal-profile-count");
  if (count) count.textContent = `${profiles.length} profile(s) ready.`;
  const primaryCard = $("#personal-profile-primary-card");
  if (primaryCard) {
    primaryCard.innerHTML = `
      <div class="profile-record-card-header">
        <div>
          <p class="eyebrow">Main Profile Summary</p>
          <strong>${escapeHtml(personalProfileName(main))}</strong>
          <p>${escapeHtml(main.email || main.phone_number || "Add email or phone details to use them in Gmail replies.")}</p>
          <span>Travel origin: ${escapeHtml(main.travel_origin_label || "")}</span>
          <span>${escapeHtml(String(Object.keys(main.travel_distances_by_city || {}).length))} saved city distance(s).</span>
        </div>
        <span class="status-chip ready">Main profile</span>
      </div>`;
  }
  const list = $("#personal-profile-list");
  if (list) {
    list.innerHTML = profiles.map((profile) => `
      <div class="profile-record-card">
        <div class="profile-record-card-header">
          <div>
            <p class="eyebrow">Profile Record</p>
            <strong>${escapeHtml(personalProfileName(profile))}</strong>
            <p>${escapeHtml(profile.email || profile.phone_number || "Add email or phone details to use them in Gmail replies.")}</p>
            <span>Travel origin: ${escapeHtml(profile.travel_origin_label || "")}</span>
            <span>${escapeHtml(String(Object.keys(profile.travel_distances_by_city || {}).length))} saved city distance(s).</span>
          </div>
          ${profile.id === primaryId ? `<span class="status-chip ready">Main profile</span>` : ""}
        </div>
        <p>Edit this profile's contact, payment, and travel details.</p>
        <div class="button-row">
          <button type="button" class="mini-button" data-edit-personal-profile="${escapeHtml(profile.id || "")}">Edit</button>
          <button type="button" class="mini-button" data-main-personal-profile="${escapeHtml(profile.id || "")}" ${profile.id === primaryId ? "disabled" : ""}>Main profile</button>
          <button type="button" class="mini-button" data-delete-personal-profile="${escapeHtml(profile.id || "")}" ${profiles.length <= 1 ? "disabled" : ""}>Delete profile</button>
        </div>
      </div>
    `).join("") || `<div class="data-item">No profiles yet.</div>`;
  }
  renderPersonalProfileSelector();
}

function showPersonalProfileAlert(message, kind = "") {
  ["#personal-profile-alert", "#personal-profile-drawer-alert"].forEach(selector => {
    const alert = $(selector);
    if (alert) setCard(alert, message, kind);
  });
  if (message && kind === "blocked") {
    const selector = $("#personal-profile-drawer-backdrop")?.getAttribute("aria-hidden") === "false"
      ? "#personal-profile-drawer-alert" : "#personal-profile-alert";
    $(selector)?.scrollIntoView({ block: "nearest" });
  }
}

function openPersonalProfileDrawer(profile) {
  showPersonalProfileAlert("");
  $("#pp_distance_city").value = "";
  $("#pp_distance_km").value = "";
  const profileData = profile || {};
  state.currentPersonalProfile = { ...profileData, travel_distances_by_city: { ...(profileData.travel_distances_by_city || {}) } };
  $("#pp_id").value = state.currentPersonalProfile.id || "";
  $("#pp_first_name").value = state.currentPersonalProfile.first_name || "";
  $("#pp_last_name").value = state.currentPersonalProfile.last_name || "";
  $("#pp_document_name_override").value = state.currentPersonalProfile.document_name_override || "";
  $("#pp_email").value = state.currentPersonalProfile.email || "";
  $("#pp_phone_number").value = state.currentPersonalProfile.phone_number || "";
  $("#pp_travel_origin_label").value = state.currentPersonalProfile.travel_origin_label || "Marmelar";
  $("#pp_postal_address").value = state.currentPersonalProfile.postal_address || "";
  $("#pp_iban").value = state.currentPersonalProfile.iban || "";
  $("#pp_iva_text").value = state.currentPersonalProfile.iva_text || "23%";
  $("#pp_irs_text").value = state.currentPersonalProfile.irs_text || "Sem retenção";
  $("#pp_make_main").checked = state.currentPersonalProfile.id === personalProfilesData().primary_profile_id;
  $("#personal-profile-drawer-title").textContent = state.currentPersonalProfile.id ? "Edit Profile" : "Add Profile";
  $("#personal-profile-drawer-summary").textContent = `Editing ${personalProfileName(state.currentPersonalProfile)}. Update the details, then save.`;
  syncPersonalDistanceJson();
  renderPersonalDistanceList();
  $("#personal-profile-drawer-backdrop").classList.remove("hidden");
  $("#personal-profile-drawer-backdrop").setAttribute("aria-hidden", "false");
}

function closePersonalProfileDrawer() {
  $("#personal-profile-drawer-backdrop").classList.add("hidden");
  $("#personal-profile-drawer-backdrop").setAttribute("aria-hidden", "true");
}

function currentPersonalProfileFromForm() {
  const rawJson = $("#pp_distances_json").value.trim();
  let distances;
  try {
    distances = JSON.parse(rawJson);
  } catch (_error) {
    throw new Error('Advanced distance data must be valid JSON, such as {"Beja": 39}. Use {} for no saved distances.');
  }
  if (!distances || typeof distances !== "object" || Array.isArray(distances)) {
    throw new Error("Advanced distance data must be a JSON object mapping city names to one-way kilometers.");
  }
  for (const [city, value] of Object.entries(distances)) {
    const numeric = typeof value === "number" ? value : typeof value === "string" && value.trim()
      ? Number(value.replace(",", ".")) : NaN;
    if (!city.trim() || !Number.isFinite(numeric) || numeric < 0) {
      throw new Error("Advanced distance data needs a city name and a valid non-negative distance for every entry.");
    }
  }
  return {
    id: $("#pp_id").value.trim(),
    first_name: $("#pp_first_name").value.trim(),
    last_name: $("#pp_last_name").value.trim(),
    document_name_override: $("#pp_document_name_override").value.trim(),
    email: $("#pp_email").value.trim(),
    phone_number: $("#pp_phone_number").value.trim(),
    postal_address: $("#pp_postal_address").value.trim(),
    iban: $("#pp_iban").value.trim(),
    iva_text: $("#pp_iva_text").value.trim(),
    irs_text: $("#pp_irs_text").value.trim(),
    travel_origin_label: $("#pp_travel_origin_label").value.trim(),
    travel_distances_by_city: distances,
  };
}

function syncPersonalDistanceJson() {
  $("#pp_distances_json").value = JSON.stringify(state.currentPersonalProfile?.travel_distances_by_city || {}, null, 2);
}

function renderPersonalDistanceList() {
  const list = $("#pp_distance_list");
  const distances = state.currentPersonalProfile?.travel_distances_by_city || {};
  const rows = Object.entries(distances).map(([city, km]) => `
    <div class="profile-distance-row">
      <div>
        <strong>${escapeHtml(city)}</strong>
        <span>${escapeHtml(km)} km one way</span>
      </div>
      <button type="button" class="mini-button" data-delete-profile-distance="${escapeHtml(city)}">Delete destination</button>
    </div>
  `).join("");
  list.innerHTML = rows || `<div class="data-item">No saved city distances yet.</div>`;
}

function addPersonalDistance() {
  if (!state.currentPersonalProfile) state.currentPersonalProfile = { travel_distances_by_city: {} };
  const city = $("#pp_distance_city").value.trim();
  const enteredKm = $("#pp_distance_km").value.trim();
  const km = Number(enteredKm);
  if (!city || !enteredKm || !Number.isFinite(km) || km < 0) {
    throw new Error("Add a city and a valid one-way distance.");
  }
  state.currentPersonalProfile.travel_distances_by_city = {
    ...(state.currentPersonalProfile.travel_distances_by_city || {}),
    [city]: Math.round(km),
  };
  $("#pp_distance_city").value = "";
  $("#pp_distance_km").value = "";
  syncPersonalDistanceJson();
  renderPersonalDistanceList();
  showPersonalProfileAlert(`Distance for ${city} added or updated: ${Math.round(km)} km one way. Save profile to keep this change.`, "ready");
}

async function saveCurrentPersonalProfile() {
  maybeShowBackupReminder("saving a personal profile");
  const data = await requestJson("/api/profiles/save", {
    method: "POST",
    body: JSON.stringify({ profile: currentPersonalProfileFromForm(), make_main: $("#pp_make_main").checked }),
  });
  state.reference.personal_profiles = data.profiles;
  renderPersonalProfiles();
  setStatus("recorded", data.message || "Personal profile saved.");
  showPersonalProfileAlert(data.message || "Personal profile saved.", "recorded");
  closePersonalProfileDrawer();
  await loadReference();
}

async function setMainPersonalProfile(profileId = "") {
  const id = profileId || $("#pp_id").value.trim();
  if (!id) throw new Error("Choose a profile first.");
  const data = await requestJson("/api/profiles/set-main", {
    method: "POST",
    body: JSON.stringify({ profile_id: id }),
  });
  state.reference.personal_profiles = data.profiles;
  renderPersonalProfiles();
  showPersonalProfileAlert(data.message || "Main profile updated.", "recorded");
  await loadReference();
}

async function deletePersonalProfile(profileId = "") {
  const id = profileId || $("#pp_id").value.trim();
  if (!id) throw new Error("Choose a profile first.");
  maybeShowBackupReminder("deleting a personal profile");
  const data = await requestJson("/api/profiles/delete", {
    method: "POST",
    body: JSON.stringify({ profile_id: id }),
  });
  state.reference.personal_profiles = data.profiles;
  renderPersonalProfiles();
  showPersonalProfileAlert(data.message || "Personal profile deleted.", "recorded");
  closePersonalProfileDrawer();
  await loadReference();
}

function renderLegalPdfPersonalProfileImport(data) {
  const card = $("#legalpdf-personal-profile-import-card");
  const body = $("#legalpdf-personal-profile-import-body");
  card.classList.remove("hidden");
  const changes = (data?.changes || []).map((item) => `
    <div class="data-item">
      <strong>${escapeHtml(item.display_name || item.profile_id || "")}</strong>
      <span>${escapeHtml(item.action || "")}</span>
      <code>${escapeHtml(item.profile_id || "")}</code>
    </div>
  `).join("");
  body.innerHTML = `
    <p>${escapeHtml(data?.message || "Preview LegalPDF profile copy before applying.")}</p>
    <div class="data-list">${changes || `<div class="data-item">No profile changes found.</div>`}</div>
    <p class="field-hint">Confirmation phrase: ${escapeHtml(data?.confirmation_phrase || "COPY LEGALPDF PROFILES")}</p>
  `;
}

async function previewLegalPdfPersonalProfiles() {
  const data = await requestJson("/api/profiles/import-legalpdf-preview", {
    method: "POST",
    body: JSON.stringify({}),
  });
  state.legalPdfPersonalProfileImportPreview = data;
  renderLegalPdfPersonalProfileImport(data);
  showPersonalProfileAlert("LegalPDF personal profile import previewed. No files were changed.", "recorded");
  showPanel("profiles");
}

async function applyLegalPdfPersonalProfiles() {
  maybeShowBackupReminder("copying LegalPDF personal profiles");
  const data = await requestJson("/api/profiles/import-legalpdf", {
    method: "POST",
    body: JSON.stringify({
      confirm_import: Boolean($("#confirm_legalpdf_personal_import").checked),
      confirmation_phrase: $("#legalpdf_personal_import_phrase").value.trim(),
      import_reason: $("#legalpdf_personal_import_reason").value.trim(),
    }),
  });
  state.reference.personal_profiles = data.profiles;
  renderPersonalProfiles();
  renderLegalPdfPersonalProfileImport({ ...data, confirmation_phrase: "COPY LEGALPDF PROFILES" });
  showPersonalProfileAlert(data.message || "LegalPDF personal profiles copied locally.", "recorded");
  await loadReference();
}

function collectProfilePayload() {
  return {
    personal_profile_id: $("#personal_profile_id").value,
    profile: $("#profile").value,
    case_number: $("#case_number").value.trim(),
    service_date: $("#service_date").value,
    photo_metadata_date: $("#photo_metadata_date").value,
    service_period_label: $("#service_period_label").value.trim(),
    service_start_time: $("#service_start_time").value.trim(),
    service_end_time: $("#service_end_time").value.trim(),
    payment_entity: $("#payment_entity").value.trim(),
    recipient_email: $("#recipient_email").value.trim(),
    service_place: $("#service_place").value.trim(),
    km_one_way: $("#km_one_way").value.trim(),
    source_text: $("#source_text").value.trim(),
    email_subject: $("#email_subject").value,
    email_body: $("#email_body").value,
  };
}

function removeEmpty(value) {
  if (Array.isArray(value)) {
    return value.map(removeEmpty).filter((item) => item !== undefined);
  }
  if (value && typeof value === "object") {
    const output = {};
    Object.entries(value).forEach(([key, entry]) => {
      const cleaned = removeEmpty(entry);
      if (cleaned !== undefined) output[key] = cleaned;
    });
    return Object.keys(output).length ? output : undefined;
  }
  if (value === "" || value === null || value === undefined) return undefined;
  return value;
}

async function buildIntakeFromProfile(options = {}) {
  const blocker = manualEntryBlocker();
  if (blocker) throw new Error(blocker);
  clearPreparedArtifacts("new manual request");
  state.currentReviewOrigin = "manual";
  clearSourceCaseReview();
  const capturedRevision = state.workflowRevision;
  const payload = removeEmpty(collectProfilePayload()) || {};
  if (!payload.profile) {
    const profiles = Object.keys(state.reference?.service_profiles || {});
    payload.profile = profiles.includes("court_mp_generic") ? "court_mp_generic" : profiles.length === 1 ? profiles[0] : "";
    if (!payload.profile) throw new Error("Choose an available service profile before entering manual request details.");
  }
  const existingAttachments = normalizeAttachmentList(state.currentIntake?.additional_attachment_files);
  const data = await requestWorkflowJson("/api/intake/from-profile", {
    method: "POST",
    body: JSON.stringify(payload),
  }, { revision: capturedRevision });
  if (!data) return null;
  state.currentIntake = intakeWithClaimMode(mergeSupportingAttachmentsIntoIntake(data.intake, existingAttachments), "both");
  fillFormFromIntake(state.currentIntake);
  return reviewIntake(options);
}

async function reviewIntake(options = {}) {
  if (state.sourceFileNeedsReview) throw new Error("Click Review source to read the selected file before reviewing its details.");
  if (!state.currentIntake) {
    await buildIntakeFromProfile(options);
    return;
  }
  mergeFormIntoCurrentIntake();
  const capturedRevision = state.workflowRevision;
  const data = await requestWorkflowJson("/api/review", {
    method: "POST",
    body: JSON.stringify({ intake: state.currentIntake }),
  }, { revision: capturedRevision });
  if (!data) return null;
  applyReview(data, options);
  return data;
}

async function applyNumberedAnswers(options = {}) {
  if (!state.currentIntake) {
    await buildIntakeFromProfile();
  }
  mergeFormIntoCurrentIntake();
  const answers = numberedAnswersText(options.sourceSelector || "");
  if (!answers) {
    throw new Error("Paste numbered answers before applying them.");
  }
  const capturedRevision = state.workflowRevision;
  const data = await requestWorkflowJson("/api/review/apply-answers", {
    method: "POST",
    body: JSON.stringify({ intake: state.currentIntake, answers }),
  }, { revision: capturedRevision });
  if (!data) return null;
  if (selectedSourceCase() || data.applied_fields?.length || data.status === "ready") saveSourceCaseAnswers("");
  state.currentIntake = data.intake || state.currentIntake;
  fillFormFromIntake(state.currentIntake);
  applyReview(data, { openDrawer: options.openDrawer });
  const applied = data.applied_fields?.length
    ? data.applied_fields.join(", ")
    : "no matching fields";
  showAlert(`Applied numbered answers: ${applied}.`, data.status === "ready" ? "recorded" : "blocked");
  if (options.openDrawer === false) {
    focusHomeReviewCard();
  } else {
    openReviewDrawer();
  }
  return data;
}

async function confirmMetadataServiceDate(dateValue) {
  const serviceDate = String(dateValue || state.currentIntake?.photo_metadata_date || "").trim();
  if (!serviceDate) {
    throw new Error("No photo metadata date is available to confirm.");
  }
  if (!state.currentIntake) {
    await buildIntakeFromProfile();
  }
  state.currentIntake = {
    ...(state.currentIntake || {}),
    service_date: serviceDate,
    service_date_source: "photo_metadata_user_confirmed",
  };
  fillFormFromIntake(state.currentIntake);
  const data = await reviewIntake({ openDrawer: false });
  focusHomeReviewCard();
  showAlert(`Confirmed ${shortDateLabel(serviceDate)} as the service date.`, data?.status === "ready" ? "recorded" : "blocked");
  return data;
}

function focusDateAnswerBox() {
  if (focusHomeAnswerBox()) return;
  openReviewDrawer();
  const box = $("#numbered-answers");
  if (!box) return;
  if (!box.value.trim()) {
    box.value = "1. ";
  }
  box.focus();
}

async function activeCheck() {
  const target = preparedRecordTarget();
  const grouped = Boolean(state.lastPrepared?.email_groups?.length && !state.lastPrepared?.packet);
  if (grouped && (!target || !target.underlying_requests?.length)) throw new Error("Prepare every member request again before checking this email.");
  const preparedIntake = preparedTargetIntake();
  if (!preparedIntake && !state.currentIntake) {
    await buildIntakeFromProfile();
  }
  if (!preparedIntake) mergeFormIntoCurrentIntake();
  const captured = { revision: state.workflowRevision, prepared: state.lastPrepared };
  let data = await requestWorkflowJson("/api/drafts/active-check", {
    method: "POST",
    body: JSON.stringify(grouped ? { underlying_requests: target.underlying_requests } : { intake: preparedIntake || state.currentIntake }),
  }, captured);
  if (!data) return null;
  if (state.lastPrepared?.packet) data = { ...data, message: `${data.message || "Draft lifecycle checked."} This check covers the first underlying packet request; creating the packet draft checks all members.` };
  state.draftLifecycle = data;
  renderDraftLifecycle(data);
  syncActionGates();
  return data;
}

async function addCurrentIntakeToBatch() {
  if (state.sourceFileNeedsReview) throw new Error("Review the selected source before adding its request to the batch.");
  if (!state.currentIntake) {
    await buildIntakeFromProfile();
  }
  mergeFormIntoCurrentIntake();
  const capturedRevision = state.workflowRevision;
  const review = await requestWorkflowJson("/api/review", {
    method: "POST",
    body: JSON.stringify({ intake: state.currentIntake }),
  }, { revision: capturedRevision });
  if (!review) return null;
  applyReview(review);
  if (review.status !== "ready") {
    throw new Error("Only a ready reviewed request can be added to the batch queue.");
  }
  const intake = cloneIntake(state.currentIntake);
  const candidate = selectedSourceCase();
  queueReviewedIntake(intake, candidate?.queued_key);
  if (candidate) candidate.queued_key = batchIntakeKey(intake);
  state.batchPreflight = null;
  renderBatchQueue();
  setStatus("ready", `${intake.case_number || "Request"} added to the batch queue.`);
  showAlert("Batch queue updated. Prepare the package when all related requests are queued.", "recorded");
  try {
    await preflightBatchIntakes({ focusResult: false, showResultAlert: false });
  } catch (_error) {
    renderBatchPreflight();
  }
}

function beginPreparation() {
  clearPreparedArtifacts("preparation started");
  state.workflowStale = false;
  state.pendingPreparationRevision = state.workflowRevision;
  setStatus("preparing", "Preparing the reviewed request. Wait for the PDF preview.");
  syncActionGates(null);
  refreshHomeWorkflow();
  renderGuidedStep("prepare_pdf");
  return state.workflowRevision;
}

function finishPreparationWait(capturedRevision) {
  if (state.pendingPreparationRevision !== capturedRevision) return;
  state.pendingPreparationRevision = null;
  state.workflowStale = true;
  syncActionGates(null);
  refreshHomeWorkflow();
  renderGuidedStep("fix_blocker");
}

async function prepareBatchIntakes() {
  if (!state.batchIntakes.length) {
    throw new Error("Add at least one ready request to the batch queue first.");
  }
  if (!hasCurrentReadyBatchPreflight()) {
    renderBatchPreflight();
    throw new Error("Run a current ready batch preflight before preparing artifacts.");
  }
  const packetMode = currentBatchPacketMode();
  const emailGrouping = currentBatchEmailGrouping(packetMode);
  const intakes = state.batchIntakes.map(cloneIntake);
  const capturedRevision = beginPreparation();
  const progress = typeof getActiveProgress === "function" ? getActiveProgress() : null;
  progress?.start("Preparing batch package...", `${intakes.length} queued request${intakes.length === 1 ? "" : "s"}`);
  try {
    const data = await requestWorkflowJson("/api/prepare", {
      method: "POST",
      body: JSON.stringify({
        intakes,
        render_previews: true,
        packet_mode: packetMode,
        email_grouping: emailGrouping,
        preflight_review: state.batchPreflight?.preflight_review || null,
      }),
    }, { revision: capturedRevision });
    if (!data) return null;
    state.lastPrepared = data;
    const modeText = packetMode ? "as one packet PDF" : emailGrouping === "manual_visit" ? "as separate PDFs in one manual-visit email" : emailGrouping === "source" ? `as separate PDFs in ${data.email_groups?.length || 0} email(s), grouped by source` : "as separate Gmail draft payloads";
    setStatus(data.status, `${state.batchIntakes.length} queued request${state.batchIntakes.length === 1 ? "" : "s"} prepared ${modeText}.`);
    showAlert("", "");
    renderPrepared(data);
    openReviewDrawer();
    await loadReference();
    return data;
  } catch (error) {
    if (!isWorkflowResponseCurrent(capturedRevision, state.workflowRevision)) return null;
    throw error;
  } finally {
    progress?.stop();
    finishPreparationWait(capturedRevision);
  }
}

async function preflightBatchIntakes(options = {}) {
  if (!state.batchIntakes.length) {
    throw new Error("Add at least one ready request to the batch queue first.");
  }
  if (sourceCasesNeedQueueRefresh()) {
    throw new Error("Resolve and add all current source cases to the queue before checking the batch. This keeps every case and edit in the prepared PDFs.");
  }
  const focusResult = options.focusResult !== false;
  const showResultAlert = options.showResultAlert !== false;
  const packetMode = currentBatchPacketMode();
  const emailGrouping = currentBatchEmailGrouping(packetMode);
  const intakes = state.batchIntakes.map(cloneIntake);
  const requestSignature = batchPreflightSignature(packetMode, intakes);
  const capturedRevision = state.workflowRevision;
  const capturedPrepared = state.lastPrepared;
  const data = await requestWorkflowJson("/api/prepare/preflight", {
    method: "POST",
    body: JSON.stringify({ intakes, packet_mode: packetMode, email_grouping: emailGrouping }),
  }, { revision: capturedRevision, prepared: capturedPrepared });
  if (!data || requestSignature !== batchPreflightSignature(currentBatchPacketMode(), state.batchIntakes)) return null;
  state.batchPreflight = { ...data, request_signature: requestSignature };
  renderBatchPreflight();
  renderNextSafeAction(data.next_safe_action || null);
  const modeText = packetMode ? "packet mode" : emailGrouping === "manual_visit" ? "one email for this manual visit" : emailGrouping === "source" ? "one-email-per-source mode" : "separate-email mode";
  setStatus(data.status, `Batch preflight checked in ${modeText}; no PDFs or draft payloads were created.`);
  if (showResultAlert) {
    if (data.status === "blocked") {
      showAlert(data.message || "Batch preflight blocked.", "blocked");
    } else {
      showAlert("Batch preflight clear. Select Prepare batch package to create the queued PDFs.", "recorded");
    }
  }
  if (focusResult) {
    closeReviewDrawer();
    $("#batch-queue-panel").classList.remove("hidden");
    $("#toggle-advanced-workflow").textContent = "Hide batch tools";
    const result = $("#batch-preflight-result");
    result.scrollIntoView({ behavior: "smooth", block: "center" });
    if (hasCurrentReadyBatchPreflight()) {
      $("#prepare-batch-intakes").focus();
    } else {
      result.setAttribute("tabindex", "-1");
      result.focus({ preventScroll: true });
    }
  }
  return data;
}

function sentDuplicateForReview(data, intake = state.currentIntake || {}) {
  const record = data?.duplicate;
  if (data?.status !== "duplicate" || !record || String(record.status || "sent").toLowerCase() !== "sent"
      || (data.questions || []).length) return null;
  // The server establishes the match. Check its identity again before attaching
  // a decision to the current screen; this is never an authorization to create.
  const reviewed = data.effective_intake || data.intake || intake;
  let identity = { ...reviewed, service_date: reviewed.service_date || reviewed.photo_metadata_date || "" };
  const sourceIdentity = data.source_history_identity;
  const sourceBinding = data.source_history_binding;
  if (sourceIdentity?.provenance === "foreground_completed_fee_demand" && sourceBinding
      && sourceIdentity.source_sha256 && sourceIdentity.source_sha256 === reviewed.source_sha256
      && sourceBinding.source_sha256 === reviewed.source_sha256
      && sourceBinding.source_text === reviewed.source_text
      && sourceBinding.source_sha256 === intake.source_sha256
      && sourceBinding.source_text === intake.source_text
      && String(sourceBinding.case_number || "") === String(reviewed.case_number || "")
      && String(sourceBinding.service_date || "") === String(reviewed.service_date || "")
      && String(sourceBinding.service_period_label || "") === String(reviewed.service_period_label || "")) {
    identity = { ...sourceIdentity, service_period_label: reviewed.service_period_label || "" };
  }
  const date = String(identity.service_date || "");
  const parsed = /^\d{4}-\d{2}-\d{2}$/.test(date) ? new Date(`${date}T00:00:00Z`) : null;
  if (!parsed || Number.isNaN(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== date) return null;
  const [caseNumber, serviceDate, period] = browserRequestIdentityKey(identity).split("|");
  const [sentCase, sentDate, sentPeriod] = browserRequestIdentityKey(record).split("|");
  return caseNumber && caseNumber === sentCase && serviceDate === sentDate
    && (!period || !sentPeriod || period === sentPeriod) ? record : null;
}

function closeSentDuplicateDecision() {
  state.sentDuplicateDecision = null;
  const dialog = $("#sent-duplicate-dialog");
  if (dialog?.open) dialog.close();
}

function showSentDuplicateDecision(data) {
  const record = sentDuplicateForReview(data);
  const dialog = $("#sent-duplicate-dialog");
  if (!record || !dialog) return;
  const intake = state.currentIntake || {};
  const wording = duplicateSubmissionWording(record);
  $("#sent-duplicate-title").textContent = `This fee request was already ${wording.verb}`;
  $("#sent-duplicate-explanation").textContent = `${wording.paper ? "A paper submission" : "A sent request"} already covers this case and service date. Choose No to stop. Reviewing its details will keep new PDF and Gmail draft creation blocked.`;
  state.sentDuplicateDecision = { review: data, revision: state.workflowRevision,
    identity: browserRequestIdentityKey(intake), sourceHash: intake.source_sha256 || "",
    selectedCase: state.sourceCaseSelectedIndex };
  $("#sent-duplicate-details").textContent = [
    `Case ${record.case_number} · Service date ${record.service_date}`,
    record.service_period_label ? `Service period: ${record.service_period_label}` : "",
    !wording.paper && record.sent_date ? `Sent on: ${record.sent_date}` : "",
    record.recipient_email || record.recipient ? `Recipient: ${record.recipient_email || record.recipient}` : "",
  ].filter(Boolean).join("\n");
  if (!dialog.open) dialog.showModal();
  $("#sent-duplicate-stop").focus();
}

function resolveSentDuplicateDecision(continueReview = false) {
  const decision = state.sentDuplicateDecision;
  const intake = state.currentIntake || {};
  const current = decision && decision.review === state.lastReview && decision.revision === state.workflowRevision
    && decision.identity === browserRequestIdentityKey(intake) && decision.sourceHash === (intake.source_sha256 || "")
    && decision.selectedCase === state.sourceCaseSelectedIndex && !state.sourceFileNeedsReview
    && sentDuplicateForReview(state.lastReview);
  closeSentDuplicateDecision();
  if (!current) return;
  if (continueReview) {
    openReviewDrawer();
    showAlert(`${duplicateSubmissionWording(current).label}. You can review the existing details; creating another PDF or Gmail draft remains blocked.`, "blocked");
    const summary = $("#interpretation-review-summary-card");
    summary?.setAttribute("tabindex", "-1");
    summary?.focus();
  } else {
    state.sentDuplicateStoppedReview = state.lastReview;
    closeReviewDrawer();
    const message = `Stopped: this fee request was already ${duplicateSubmissionWording(current).verb}. No new PDF or Gmail draft was created.`;
    setStatus("duplicate", message);
    showAlert(message, "blocked");
    updateHomeReviewCard(state.lastReview);
    focusHomeReviewCard();
  }
  syncActionGates();
}

function applyReview(data, options = {}) {
  const candidate = selectedSourceCase();
  const intake = data.effective_intake || data.intake || state.currentIntake || {};
  const previousIntake = state.lastReview?.effective_intake || state.lastReview?.intake || {};
  const previousSourceReview = candidate?.review || (intake.source_sha256 && intake.source_sha256 === previousIntake.source_sha256 ? state.lastReview : null);
  if (!data.source && previousSourceReview?.source) {
    data = { ...data, source: previousSourceReview.source };
  }
  data = retainCaptureDateOrigin(data, state.lastReview || {});
  if (candidate || data.source_evidence || data.review_evidence) {
    data = { ...data, source_evidence: mergeSourceReviewEvidence(data, previousSourceReview?.source_evidence) };
  }
  clearPreparedArtifacts("review changed");
  state.workflowStale = false;
  state.lastReview = data;
  if (data.effective_intake || data.intake) {
    state.currentIntake = data.effective_intake || data.intake;
    fillFormFromIntake(state.currentIntake);
  }
  if (options.saveSourceCase !== false) persistCurrentSourceCase({ mergeForm: false, reviewed: true });
  if (data.review_evidence) {
    state.lastProfileProposal = data.profile_proposal || data.review_evidence.profile_proposal || null;
    renderSourceEvidence(data);
  }
  setStatus(data.status, data.message);
  renderNextSafeAction(data.next_safe_action || null);
  renderGuidedStep(data.next_safe_action?.state || data.status || "idle");
  const alertNeeded = ["duplicate", "active_draft", "excluded", "set_aside", "error"].includes(data.status);
  showAlert(alertNeeded ? data.message : "", data.status === "error" ? "error" : "blocked");
  updateHomeReviewCard(data);
  $("#draft-text").textContent = data.draft_text || data.question_text || "The Portuguese draft will appear here before the PDF is created.";
  const profileText = data.personal_profile?.personal_profile_name ? ` · Profile: ${data.personal_profile.personal_profile_name}` : "";
  $("#recipient-summary").textContent = data.recipient ? `To: ${data.recipient}${profileText}` : `Recipient appears here after review.${profileText}`;
  if (data.active_gmail_drafts || data.duplicate || data.exclusion) {
    state.draftLifecycle = {
      status: ["duplicate", "active_draft", "excluded"].includes(data.status) ? "blocked" : data.status,
      message: data.message,
      active_gmail_drafts: data.active_gmail_drafts || [],
      duplicate: data.duplicate || null,
      duplicate_records: data.duplicate ? [data.duplicate] : [],
      exclusion: data.exclusion || null,
      replacement_allowed: data.status === "duplicate" && data.duplicate?.status === "drafted" || data.status === "active_draft",
      send_allowed: false,
    };
    renderDraftLifecycle(state.draftLifecycle);
  }

  if (options.openDrawer !== false && ["ready", "needs_info", "duplicate", "active_draft", "excluded", "set_aside"].includes(data.status)) {
    openReviewDrawer();
  }
  renderSourceCaseList();
  showSentDuplicateDecision(data);
}

async function prepareIntake(options = {}) {
  if (state.sourceFileNeedsReview) throw new Error("Review the selected source before preparing its PDF.");
  if (!state.currentIntake) {
    await buildIntakeFromProfile();
  }
  mergeFormIntoCurrentIntake();
  const requestIntake = cloneIntake(options.correctionMode ? preparedTargetIntake() || state.currentIntake : state.currentIntake);
  const groupReplacement = Boolean(options.sourceReplacement || options.correctionMode && state.lastPrepared?.email_groups?.length && !state.lastPrepared?.packet);
  const requestIntakes = options.sourceReplacement ? state.sourceCaseCandidates.map((candidate) => cloneIntake(candidate.candidate_intake))
    : groupReplacement ? preparedTargetIntakes().map(cloneIntake) : [requestIntake];
  if (!requestIntakes.length) throw new Error("Prepare every member request again before replacing this email.");
  const selectedGrouping = currentBatchEmailGrouping(false);
  const emailGrouping = options.sourceReplacement ? "source"
    : groupReplacement ? (state.lastPrepared?.email_grouping === "manual_visit" ? "manual_visit" : "source")
    : selectedGrouping === "manual_visit" ? "individual" : selectedGrouping;
  const requestPayload = { intakes: requestIntakes, render_previews: true, email_grouping: emailGrouping };
  if (options.correctionMode) {
    requestPayload.correction_mode = true;
    requestPayload.correction_reason = String(options.correctionReason || $("#correction_reason").value || "").trim();
    if (!requestPayload.correction_reason) {
      throw new Error("Correction mode requires a reason before preparing a replacement draft.");
    }
  }
  const preflightPayload = {
    intakes: requestIntakes.map(cloneIntake),
    packet_mode: false,
    email_grouping: emailGrouping,
  };
  if (requestPayload.correction_mode) {
    preflightPayload.correction_mode = true;
    preflightPayload.correction_reason = requestPayload.correction_reason;
  }
  const capturedRevision = beginPreparation();
  const progress = typeof getActiveProgress === "function" ? getActiveProgress() : null;
  progress?.start("Preparing PDF and draft payload...", "Validating preflight and rendering preview");
  try {
    const preflight = await requestWorkflowJson("/api/prepare/preflight", {
      method: "POST",
      body: JSON.stringify(preflightPayload),
    }, { revision: capturedRevision });
    if (!preflight) return null;
    if (preflight.status !== "ready" || !preflight.preflight_review) {
      renderNextSafeAction(preflight.next_safe_action || null);
      const message = preflight.message || "Run a current ready preflight before preparing artifacts.";
      setStatus(preflight.status || "blocked", message);
      showAlert(message, "blocked");
      openReviewDrawer();
      throw new Error(message);
    }
    requestPayload.preflight_review = preflight.preflight_review;
    const data = await requestWorkflowJson("/api/prepare", {
      method: "POST",
      body: JSON.stringify(requestPayload),
    }, { revision: capturedRevision });
    if (!data) return null;
    state.lastPrepared = data;
    setStatus(data.status, "PDF and Gmail draft payload prepared. Review before using Gmail _create_draft.");
    showAlert("", "");
    renderPrepared(data);
    openReviewDrawer();
    await loadReference();
    return data;
  } catch (error) {
    if (!isWorkflowResponseCurrent(capturedRevision, state.workflowRevision)) return null;
    throw error;
  } finally {
    progress?.stop();
    finishPreparationWait(capturedRevision);
  }
}

function renderPreparedDraftPreview(data) {
  const box = $("#prepared-draft-preview");
  if (!box) return;
  const preview = data ? buildPreparedDraftPreview(data, preparedEmailTargets(data)) : { visible: false, items: [] };
  if (!preview.visible) {
    box.className = "result-card compact-result hidden";
    box.innerHTML = "";
    return;
  }
  box.className = "result-card compact-result info";
  box.innerHTML = `
    <div class="result-header compact-result-header">
      <div>
        <strong>${escapeHtml(preview.headerText)}</strong>
        <p>Verify recipient, subject, attachments, and body snippet before ticking Ready to create the email draft.</p>
      </div>
      <span class="status-chip info">${escapeHtml(preview.count)} email${preview.count === 1 ? "" : "s"}</span>
    </div>
    <div class="prepared-draft-preview-list">
      ${preview.items.map((item) => `
        <div class="prepared-draft-preview-item">
          <div><strong>To:</strong> <code>${escapeHtml(item.recipient)}</code></div>
          <div><strong>Subject:</strong> ${escapeHtml(item.subject)}</div>
          <div><strong>Attachments (${escapeHtml(item.attachmentCount)}):</strong> ${escapeHtml(item.attachmentNames.join(", ") || "none")}</div>
          ${item.bodySnippet ? `<pre>${escapeHtml(item.bodySnippet)}</pre>` : ""}
        </div>
      `).join("")}
    </div>
  `;
}

function renderPrepared(data) {
  state.lastPrepared = data;
  state.recordedPreparedPayloads = new Set();
  state.preparedEmailTargetIndex = 0;
  state.preparedEmailMemberIndex = 0;
  resetPreparedEmailTargetState();
  renderPreparedEmailTarget();
  state.pendingPreparationRevision = null;
  state.workflowStale = false;
  const items = data.items || [];
  const packet = data.packet || null;
  const first = items[0];
  state.lastManualHandoff = null;
  $("#prepare-results").removeAttribute("data-stale-reason");
  $("#gmail_handoff_reviewed").checked = false;
  renderManualHandoffPacket(null);
  renderNextSafeAction(data.next_safe_action || null);
  renderGuidedStep(data.next_safe_action?.state || "review_gmail_draft_args");
  const previewPanel = $("#pdf-preview-panel");
  const previewBox = $("#pdf-preview");
  const packetPreviews = packet
    ? (packet.png_preview_urls || []).slice(0, 1).map((url) => ({ url, item: packet, label: "Packet PDF" }))
    : [];
  const itemPreviews = items.flatMap((item) => (
    (item.png_preview_urls || []).slice(0, 1).map((url) => ({ url, item }))
  ));
  const previewImages = [...packetPreviews, ...itemPreviews];
  if (previewImages.length) {
    previewPanel.classList.remove("hidden");
    previewBox.innerHTML = previewImages.map(({ url, item }) => (
      `<figure class="pdf-preview-figure">
        <img class="pdf-preview-image" src="${escapeHtml(safeLocalArtifactUrl(url))}" alt="Generated PDF preview for ${escapeHtml(item.case_number)}">
        <figcaption>${escapeHtml(item.case_number || "packet")} · ${escapeHtml(item.service_date || "packet")} ${item.packet_mode ? "· packet" : ""}</figcaption>
      </figure>`
    )).join("");
  } else if (packet?.preview_warning || first?.preview_warning) {
    previewPanel.classList.remove("hidden");
    previewBox.innerHTML = `<div class="result-card blocked">${escapeHtml(packet?.preview_warning || first.preview_warning)}</div>`;
  } else {
    previewPanel.classList.add("hidden");
    previewBox.innerHTML = "";
  }
  const packetCard = packet ? `
    <div class="result-card prepared packet-prepared-card">
      <div class="result-header">
        <div>
          <strong>Combined packet PDF · ${escapeHtml(packet.underlying_requests?.length || items.length)} request${(packet.underlying_requests?.length || items.length) === 1 ? "" : "s"}</strong>
          <p>Prepared for Gmail _create_draft with one attachment. No send action exists here.</p>
        </div>
        <span class="status-chip ready">packet ready</span>
      </div>
      <div class="prepared-meta">
        <div>Recipient: <code>${escapeHtml(packet.recipient)}</code></div>
        <div>Packet PDF: <code>${escapeHtml(packet.pdf)}</code></div>
        <div>Packet payload: <code>${escapeHtml(packet.draft_payload)}</code></div>
        <div>Attachment count: ${escapeHtml(packet.attachment_count)}</div>
        <div>Underlying requests: ${escapeHtml(packet.underlying_requests?.length || 0)}</div>
      </div>
      <strong>Exact gmail_create_draft_args</strong>
      <pre class="draft-args">${escapeHtml(JSON.stringify(packet.gmail_create_draft_args || {}, null, 2))}</pre>
      <div class="packet-sequence prepared-packet-sequence">
        <strong>Packet contents</strong>
        ${renderPreparedPacketContents(items)}
      </div>
      ${renderPacketRecordHelper(packet)}
    </div>
  ` : "";
  const itemCards = items.map((item, index) => (
    `<div class="result-card prepared">
      <div class="result-header">
        <div>
          <strong>${escapeHtml(item.case_number)} · ${escapeHtml(item.service_date)}</strong>
          <p>${packet ? "Source PDF generated for the packet." : data.email_groups?.length ? "Individual PDF included in the grouped email. Draft actions use the email selected above." : "Prepared for Gmail _create_draft. No send action exists here."}</p>
        </div>
        <span class="status-chip ready">prepared</span>
      </div>
      <div class="prepared-meta">
        <div>Request includes: <strong>${escapeHtml(claimModeLabel(data.prepared_review_material?.effective_intakes?.[index] || item))}</strong></div>
        <div>Recipient: <code>${escapeHtml(item.recipient)}</code></div>
        <div>PDF: <code>${escapeHtml(item.pdf)}</code></div>
        ${data.email_groups?.length ? "" : `<div>Payload: <code>${escapeHtml(item.draft_payload)}</code></div>`}
        <div>Attachment count: ${escapeHtml(item.attachment_count)}</div>
      </div>
      ${data.email_groups?.length ? "" : `<strong>Exact gmail_create_draft_args</strong><pre class="draft-args">${escapeHtml(JSON.stringify(item.gmail_create_draft_args || {}, null, 2))}</pre>`}
    </div>`
  )).join("");
  $("#prepare-results").innerHTML = packetCard + itemCards;
  if (preparedRecordTarget()?.draft_payload) {
    $("#record_payload").value = preparedRecordTarget().draft_payload;
  }
  if (data.correction_mode) renderDraftLifecycle(state.draftLifecycle);
  renderPreparedDraftPreview(data);
  syncActionGates();
  refreshHomeWorkflow();
}

function renderPreparedPacketContents(items) {
  if (!items?.length) return "<p>No prepared request items were returned.</p>";
  return items.map((item, index) => {
    const supporting = supportingAttachmentFiles(item);
    const period = item.service_period_label
      ? ` · ${item.service_period_label}${item.service_start_time || item.service_end_time ? ` ${item.service_start_time || ""}-${item.service_end_time || ""}` : ""}`
      : "";
    const contents = [
      `<li><span>Generated requerimento PDF</span><strong>${escapeHtml(pathBasename(item.pdf))}</strong></li>`,
      ...supporting.map((file) => `<li><span>Supporting attachment</span><strong>${escapeHtml(pathBasename(file))}</strong></li>`),
    ].join("");
    return `
      <div class="packet-content-item">
        <div class="packet-content-heading">
          <strong>${index + 1}. ${escapeHtml(item.case_number || "case pending")} · ${escapeHtml(item.service_date || "date pending")}${escapeHtml(period)}</strong>
          <span class="status-chip info">${supporting.length} supporting</span>
        </div>
        <ol>${contents}</ol>
      </div>
    `;
  }).join("");
}

function draftRecordPayloadFromForm() {
  const supersedes = $("#record_supersedes").value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
  const payloadPath = $("#record_payload").value.trim();
  if (preparedRecordTarget()?.draft_payload && payloadPath !== preparedRecordTarget().draft_payload) throw new Error("Select the prepared email that matches this payload before recording it.");
  return {
    payload: payloadPath,
    draft_id: $("#record_draft_id").value.trim(),
    message_id: $("#record_message_id").value.trim(),
    thread_id: $("#record_thread_id").value.trim(),
    status: $("#record_status").value,
    sent_date: $("#record_sent_date").value,
    notes: $("#record_notes").value.trim(),
    supersedes,
    ...(state.lastPrepared?.correction_mode ? { correction_reason: state.lastPrepared.correction_reason || $("#correction_reason").value.trim() } : {}),
    ...currentPreparedReviewFields(payloadPath),
  };
}

async function finishDraftRecord(data, context) {
  if (data?.status !== "recorded" || !String(data.draft_id || "").trim()) {
    throw new Error("Local draft recording was not confirmed. Check Recent Work before continuing.");
  }
  if (context && !isWorkflowResponseCurrent(context.revision, state.workflowRevision, context.prepared, state.lastPrepared)) {
    await loadReference();
    showAlert("The earlier draft was recorded locally. Review the changed current request before using another handoff.", "recorded");
    return data;
  }
  state.locallyRecordedPayload = context?.payload || preparedRecordTarget()?.draft_payload || "";
  if (state.locallyRecordedPayload) state.recordedPreparedPayloads.add(state.locallyRecordedPayload);
  setStatus(data.status, `Recorded Gmail draft ${data.draft_id}.`);
  const superseded = data.superseded_drafts?.length ? ` Superseded: ${data.superseded_drafts.join(", ")}.` : "";
  const blockerCount = Number(data.recorded_duplicate_count || 0);
  const duplicateKeys = (data.duplicate_keys || [])
    .map((item) => [item.case_number, item.service_date, item.service_period_label].filter(Boolean).join(" · "))
    .filter(Boolean);
  const blockerText = blockerCount
    ? ` The duplicate index now protects ${blockerCount} duplicate blocker${blockerCount === 1 ? "" : "s"}${duplicateKeys.length ? `: ${duplicateKeys.join("; ")}` : ""}.`
    : " The duplicate index now protects this case/date.";
  showAlert(`Draft recorded locally.${blockerText}${superseded}`, "recorded");
  refreshHomeWorkflow();
  renderNextSafeAction(state.currentNextSafeAction);
  await loadReference();
  return data;
}

async function requestDraftRecord(url, payload, context) {
  try {
    const data = await requestJson(url, {
      method: "POST",
      body: JSON.stringify(removeEmpty(payload)),
    });
    return finishDraftRecord(data, context);
  } catch (error) {
    if (!isWorkflowResponseCurrent(context.revision, state.workflowRevision, context.prepared, state.lastPrepared)) {
      showAlert(`The earlier selected draft recording request failed: ${error.message}. The current selection was not changed.`, "info");
      return null;
    }
    throw error;
  }
}

async function recordPreparedDraftFromForm() {
  const payloadPath = $("#record_payload").value.trim();
  const payload = {
    ...draftRecordPayloadFromForm(),
    gmail_handoff_reviewed: true,
    ...currentPreparedReviewFields(payloadPath),
  };
  const context = { revision: state.workflowRevision, prepared: state.lastPrepared, payload: payloadPath };
  return requestDraftRecord("/api/drafts/record", payload, context);
}

async function recordDraft() {
  const payload = draftRecordPayloadFromForm();
  const context = { revision: state.workflowRevision, prepared: state.lastPrepared, payload: payload.payload };
  return requestDraftRecord("/api/drafts/status", payload, context);
}

function resetReview({ closeDrawer = true } = {}) {
  state.sourceFileNeedsReview = false;
  state.workspaceDraft.manualDirty = false;
  state.currentIntake = null;
  clearSourceCaseReview();
  clearPreparedArtifacts("review reset");
  state.workflowStale = false;
  state.lastReview = null;
  state.draftLifecycle = null;
  state.googlePhotosPicker = null;
  $("#intake-form").reset();
  $("#source_text").value = "";
  $("#photo_metadata_date").value = "";
  $("#notification-upload-form").reset();
  $("#photo-upload-form").reset();
  $("#source-upload-form").reset();
  state.cameraPicker?.invalidate();
  if ($("#camera-selected-source")) $("#camera-selected-source").textContent = "No photo selected";
  $("#google-photos-upload-form").reset();
  $("#supporting-attachment-form").reset();
  setDropStatus("", "");
  renderSourceEvidence(null);
  renderAiRecovery(null);
  renderSupportingAttachmentList();
  renderGooglePhotosPickerResult(null);
  renderBatchQueue();
  renderDraftLifecycle(null);
  renderNextSafeAction(null);
  $("#correction_reason").value = "";
  $("#numbered-answers").value = "";
  $("#record_supersedes").value = "";
  $("#record_sent_date").value = "";
  $("#record_notes").value = "";
  $("#record-form").reset();
  $("#draft-text").textContent = "The Portuguese draft will appear here before the PDF is created.";
  $("#recipient-summary").textContent = "Recipient appears here after review.";
  $("#interpretation-review-home-result").className = "result-card empty-state";
  $("#interpretation-review-home-result").textContent = "Upload a notification PDF or screenshot to review the case details, or enter details manually.";
  hideHomeReviewPanel();
  showAlert("", "");
  renderGuidedStep("idle");
  setStatus("idle", "Upload a source or enter details manually to begin.");
  if (closeDrawer) closeReviewDrawer();
}

function resetWorkspace() {
  state.cameraPicker?.invalidate();
  discardWorkspaceDraft({ saveCurrent: false });
  state.batchIntakes = [];
  state.batchSelectedIndex = null;
  state.batchPreflight = null;
  const packetMode = $("#batch-packet-mode");
  if (packetMode) packetMode.checked = false;
  if ($("#batch-email-grouping")) $("#batch-email-grouping").value = "source";
  try {
    resetReview({ closeDrawer: false });
  } catch (error) {
    console.error("Workspace review reset failed", error);
  }
  state.batchIntakes = [];
  state.batchSelectedIndex = null;
  state.batchPreflight = null;
  if (packetMode) packetMode.checked = false;
  renderBatchQueue();
  renderBatchPreflight();
  showPanel("new-job");
  setStatus("idle", "Workspace reset. Upload a source or enter details manually to begin.");
  showAlert("Workspace reset. Batch queue cleared.", "recorded");
  closeReviewDrawer();
}

window.honorariosResetWorkspace = (event) => {
  event?.preventDefault?.();
  event?.stopPropagation?.();
  event?.stopImmediatePropagation?.();
  resetWorkspace();
};

function normalizePanelName(panelName) {
  const normalized = String(panelName || "").replace(/^#/, "").trim();
  if (normalized === "profile") return "profiles";
  return ["new-job", "profiles", "references", "history"].includes(normalized) ? normalized : "new-job";
}

function syncPanelHash(panelName) {
  const targetHash = `#${panelName}`;
  if (window.location.hash === targetHash) return;
  window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}${targetHash}`);
}

function showPanel(panelName, options = {}) {
  const panel = normalizePanelName(panelName);
  const entered = state.activePanel !== panel;
  state.activePanel = panel;
  document.querySelectorAll(".nav-button[data-panel]").forEach((item) => {
    item.classList.toggle("active", item.dataset.panel === panel);
    item.classList.toggle("is-active", item.dataset.panel === panel);
  });
  ["new-job", "profiles", "references", "history"].forEach((panelId) => {
    $(`#panel-${panelId}`).classList.toggle("hidden", panelId !== panel);
  });
  if (options.updateHash !== false) {
    syncPanelHash(panel);
  }
  if (panel === "history" && entered) syncGmailSentStatus();
}

function bindNavigation() {
  document.querySelectorAll(".nav-button[data-panel]").forEach((button) => {
    button.addEventListener("click", () => {
      showPanel(button.dataset.panel);
      if (button.dataset.panel === "references") {
        if (!state.diagnosticsLoaded) loadDiagnosticsStatus().catch(() => {});
        if (!state.applyHistoryLoaded) loadLegalPdfApplyHistory().catch(() => {});
      }
    });
  });
}

function bindActions() {
  $("#gmail-sent-sync-now").addEventListener("click", () => syncGmailSentStatus({ force: true }));
  $("#gmail-sent-sync-enable").addEventListener("click", enableGmailSentSync);
  $("#archive-draft-cancel").addEventListener("click", () => resolveHistoryDraftArchiveConfirmation(false));
  $("#archive-draft-confirm").addEventListener("click", () => resolveHistoryDraftArchiveConfirmation(true));
  $("#archive-draft-dialog").addEventListener("cancel", (event) => {
    event.preventDefault();
    resolveHistoryDraftArchiveConfirmation(false);
  });
  $("#archive-draft-dialog").addEventListener("close", () => { if (!$("#archive-draft-dialog").open) resolveHistoryDraftArchiveConfirmation(false); });
  $("#sent-duplicate-stop").addEventListener("click", () => resolveSentDuplicateDecision(false));
  $("#sent-duplicate-review").addEventListener("click", () => resolveSentDuplicateDecision(true));
  $("#sent-duplicate-dialog").addEventListener("cancel", (event) => {
    event.preventDefault();
    resolveSentDuplicateDecision(false);
  });
  $("#workspace-draft-status").addEventListener("click", async (event) => {
    if (event.target.closest("#resume-workspace-draft")) await resumeWorkspaceDraft();
    else if (event.target.closest("#discard-workspace-draft")) discardWorkspaceDraft();
    else if (event.target.closest("#review-resumed-workspace")) {
      try {
        if (state.sourceCaseCandidates.length > 1) await refreshSourceClaimReviews();
        else await reviewIntake({ openDrawer: false });
        state.workspaceDraft.resumed = false;
        renderWorkspaceDraft();
      } catch (error) { showAlert(error.message, "blocked"); }
    }
  });
  bindSourceDropZone();
  $("#saved-court-email").addEventListener("change", async () => {
    try { await chooseSavedCourtEmail($("#saved-court-email").value); }
    catch (error) { showAlert(error.message, "blocked"); }
  });
  $("#prepared-email-target").addEventListener("change", () => selectPreparedEmailTarget(Number($("#prepared-email-target").value)));
  $("#prepared-email-member").addEventListener("change", () => selectPreparedEmailMember(Number($("#prepared-email-member").value)));
  $("#source-correction-reason").addEventListener("input", () => syncActionGates());
  $("#prepare-source-email-replacement").addEventListener("click", async () => {
    try { await prepareSourceEmailReplacement(); }
    catch (error) { setStatus("blocked", error.message); showAlert(error.message, "blocked"); }
  });
  const claimChange = (action) => async () => {
    try { await action(); }
    catch (error) { setStatus("blocked", error.message); showAlert(error.message, "blocked"); }
  };
  $("#request-claim-mode").addEventListener("change", claimChange(() => changeRequestClaimMode($("#request-claim-mode").value)));
  $("#source-travel-mode").addEventListener("change", claimChange(() => changeSourceTravelChoice($("#source-travel-mode").value, state.sourceTravelChoice?.ownerIndex ?? 0)));
  $("#source-travel-owner").addEventListener("change", claimChange(() => changeSourceTravelChoice("shared", Number($("#source-travel-owner").value))));
  $("#review-source-case-choices").addEventListener("click", claimChange(() => { persistCurrentSourceCase(); return refreshSourceClaimReviews(); }));
  const intakeChanged = (event) => {
    if (event.target?.id === "saved-court-email") return;
    if (!state.currentIntake) state.workspaceDraft.manualDirty = true;
    clearPreparedArtifacts("intake form changed");
    sourceCaseDetailsChanged();
    renderSavedCourtEmailOptions();
  };
  $("#intake-form").addEventListener("input", intakeChanged);
  $("#intake-form").addEventListener("change", intakeChanged);
  $("#source-case-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-review-source-case]");
    if (!button || button.disabled) return;
    selectSourceCase(Number(button.dataset.reviewSourceCase));
  });
  $("#add-source-cases-to-batch").addEventListener("click", async () => {
    try {
      await addSourceCasesToBatch();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  const resetControl = $("#reset-workspace");
  if (resetControl) {
    resetControl.addEventListener("keydown", (event) => {
      if (event.key === " " || event.key === "Enter") {
        event.preventDefault();
        event.stopPropagation();
        resetWorkspace();
      }
    });
  }
  document.addEventListener("click", (event) => {
    const clickTarget = event.target?.closest ? event.target : event.target?.parentElement;
    const resetButton = clickTarget?.closest("#reset-workspace");
    if (!resetButton) return;
    event.preventDefault();
    resetWorkspace();
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-next-action-target]");
    if (!button) return;
    if (button.dataset.nextActionTarget === "apply-numbered-answers" && focusHomeAnswerBox()) {
      return;
    }
    const target = document.getElementById(button.dataset.nextActionTarget || "");
    if (!target) return;
    if (button.dataset.nextActionTarget === "apply-numbered-answers" || target.closest("#interpretation-review-drawer")) {
      openReviewDrawer();
    }
    target.scrollIntoView({ behavior: "smooth", block: "center" });
    if (typeof target.focus === "function") target.focus({ preventScroll: true });
  });
  document.addEventListener("input", (event) => {
    if (["home-numbered-answers", "numbered-answers"].includes(event.target?.id)) {
      saveSourceCaseAnswers(event.target.value);
      syncActionGates();
    }
  });
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("#home-apply-numbered-answers");
    if (!button) return;
    try {
      await applyNumberedAnswers({ sourceSelector: "#home-numbered-answers", openDrawer: false });
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-review-correct-field]");
    if (!button) return;
    focusReviewCorrection(button.dataset.reviewCorrectField || "");
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-open-review-drawer]");
    if (!button) return;
    openReviewDrawer();
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-open-review-drawer-focus-prepare]");
    if (!button) return;
    openReviewDrawer();
    window.requestAnimationFrame(() => focusDrawerPrepareButton());
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-open-review-drawer-focus-handoff]");
    if (!button) return;
    openReviewDrawer();
    window.requestAnimationFrame(() => {
      const panel = !$("#pdf-preview-panel")?.classList.contains("hidden") ? $("#pdf-preview-panel") : $("#prepare-results");
      panel?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
  });
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-confirm-metadata-service-date]");
    if (!button) return;
    try {
      await confirmMetadataServiceDate(button.dataset.confirmMetadataServiceDate || "");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-focus-date-answer]");
    if (!button) return;
    focusDateAnswerBox();
  });
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-not-sure-date]");
    if (!button) return;
    openReviewDrawer();
    showAlert("No problem. Check the source or enter the correct date in the numbered answers when you know it.", "blocked");
  });
  document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy-diagnostic-command]");
    if (!button) return;
    try {
      await copyDiagnosticCommand(button.dataset.copyDiagnosticCommand || "");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  [
    "correction_reason",
    "numbered-answers",
    "gmail-response-raw",
    "record_payload",
    "record_draft_id",
    "record_message_id",
    "record_thread_id",
    "gmail_handoff_reviewed",
  ].forEach((id) => {
    const input = document.getElementById(id);
    if (!input) return;
    input.addEventListener("input", () => syncActionGates());
    input.addEventListener("change", () => syncActionGates());
  });
  $("#refresh-reference").addEventListener("click", async () => {
    await loadReference();
    await loadAiStatus().catch(() => {});
    await loadGooglePhotosStatus().catch(() => {});
    await loadGmailStatus().catch(() => {});
    await loadBackupStatus().catch(() => {});
    await loadDiagnosticsStatus().catch(() => {});
  });
  $("#run-public-readiness").addEventListener("click", async () => {
    try {
      await runPublicReadiness();
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#build-public-candidate").addEventListener("click", async () => {
    try {
      await buildPublicCandidate();
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#refresh-diagnostics").addEventListener("click", async () => {
    try {
      await loadDiagnosticsStatus();
      showAlert("Local diagnostics refreshed.", "recorded");
    } catch (error) {
      renderDiagnosticsStatus({ status: "blocked", message: error.message, checks: [] });
      showAlert(error.message, "blocked");
    }
  });
  $("#export-local-backup").addEventListener("click", async () => {
    try {
      const data = await exportLocalBackup();
      showAlert(`Local backup exported to ${data.backup_file}.`, "recorded");
    } catch (error) {
      renderLocalBackupResult({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#copy-local-backup").addEventListener("click", async () => {
    try {
      await copyText(localBackupJsonText());
      showAlert("Copied local backup JSON.", "recorded");
    } catch (error) {
      renderLocalBackupResult({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#preview-local-backup-import").addEventListener("click", async () => {
    try {
      await previewLocalBackupImport();
      showAlert("Backup import preview is valid. No local files were changed.", "recorded");
    } catch (error) {
      state.localBackupPreview = null;
      renderLocalBackupResult({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#restore-local-backup").addEventListener("click", async () => {
    try {
      const data = await restoreLocalBackupImport();
      showAlert(`Backup restored locally. Pre-restore backup: ${data.pre_restore_backup_file}.`, "recorded");
    } catch (error) {
      renderLocalBackupResult({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#preview-legalpdf-import").addEventListener("click", async () => {
    try {
      await previewLegalPdfImport();
      showAlert("LegalPDF import preview is ready. No local files were changed.", "recorded");
    } catch (error) {
      state.legalPdfImportPreview = null;
      renderLegalPdfImportPreview({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#export-legalpdf-import-report").addEventListener("click", async () => {
    try {
      const data = await exportLegalPdfImportReport();
      showAlert(`LegalPDF preview report exported to ${data.preview_report_markdown_file}.`, "recorded");
    } catch (error) {
      renderLegalPdfImportPreview({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#build-legalpdf-integration-checklist").addEventListener("click", async () => {
    try {
      const data = await buildLegalPdfIntegrationChecklist();
      showAlert(`Integration checklist built with ${data.checklist.length} task${data.checklist.length === 1 ? "" : "s"}. No local files were changed.`, "recorded");
    } catch (error) {
      renderLegalPdfImportPreview({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#build-legalpdf-adapter-import-plan").addEventListener("click", async () => {
    try {
      const data = await buildLegalPdfAdapterImportPlan();
      const blockerText = data.blocking_count
        ? ` ${data.blocking_count} blocker${data.blocking_count === 1 ? "" : "s"} require review.`
        : " No blockers were detected.";
      showAlert(`Adapter import plan built.${blockerText} No local files were changed.`, "recorded");
    } catch (error) {
      renderLegalPdfImportPreview({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#apply-legalpdf-import-plan").addEventListener("click", async () => {
    try {
      maybeShowBackupReminder("applying a reviewed LegalPDF import plan");
      const data = await applyLegalPdfAdapterImportPlan();
      const profileCount = data.applied_profiles?.length || 0;
      const courtCount = data.applied_court_emails?.length || 0;
      showAlert(`Applied ${profileCount} profile change${profileCount === 1 ? "" : "s"} and ${courtCount} court email change${courtCount === 1 ? "" : "s"} locally. LegalPDF was not modified.`, "recorded");
    } catch (error) {
      renderLegalPdfImportPreview({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#refresh-legalpdf-apply-history").addEventListener("click", async () => {
    try {
      const data = await loadLegalPdfApplyHistory();
      showAlert(`Loaded ${data.report_count || 0} LegalPDF apply report${Number(data.report_count || 0) === 1 ? "" : "s"}.`, "recorded");
    } catch (error) {
      renderLegalPdfApplyHistory({ reports: [], status: "blocked", message: error.message });
      showAlert(error.message, "blocked");
    }
  });
  $("#legalpdf-apply-history-result").addEventListener("click", async (event) => {
    const applyRestoreButton = event.target.closest("[data-legalpdf-apply-restore-report-id]");
    const restoreButton = event.target.closest("[data-legalpdf-restore-report-id]");
    const button = event.target.closest("[data-legalpdf-report-id]");
    if (!button && !restoreButton && !applyRestoreButton) return;
    try {
      if (applyRestoreButton) {
        maybeShowBackupReminder("restoring a LegalPDF apply backup");
        const data = await applyLegalPdfRestore(applyRestoreButton.dataset.legalpdfApplyRestoreReportId);
        showAlert(`Restored local LegalPDF import changes for ${data.source_apply_report_id || "the selected apply report"}. LegalPDF Translate was not modified.`, "recorded");
        return;
      }
      if (restoreButton) {
        const data = await loadLegalPdfRestorePlan(restoreButton.dataset.legalpdfRestoreReportId);
        showAlert(`Loaded read-only restore plan for ${data.report?.report_id || "LegalPDF apply report"}.`, "recorded");
        return;
      }
      const data = await loadLegalPdfApplyDetail(button.dataset.legalpdfReportId);
      showAlert(`Loaded redacted compare detail for ${data.report?.report_id || "LegalPDF apply report"}.`, "recorded");
    } catch (error) {
      if (restoreButton || applyRestoreButton) {
        renderLegalPdfRestorePlan({ status: "blocked", message: error.message, restore_plan: { profiles: [], court_emails: [] } });
      } else {
        renderLegalPdfApplyDetail({ status: "blocked", message: error.message, comparison: { profiles: [], court_emails: [] } });
      }
      showAlert(error.message, "blocked");
    }
  });
  $("#add-personal-profile").addEventListener("click", async () => {
    try {
      const data = await requestJson("/api/profiles/new");
      openPersonalProfileDrawer(data.profile || {});
    } catch (error) {
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#copy-legalpdf-personal-profiles").addEventListener("click", async () => {
    try {
      await previewLegalPdfPersonalProfiles();
      $("#legalpdf-personal-profile-import-card").classList.remove("hidden");
      openPersonalProfileDrawer(personalProfilesData().main_profile || {});
    } catch (error) {
      showPanel("profiles");
      $("#legalpdf-personal-profile-import-card").classList.remove("hidden");
      renderLegalPdfPersonalProfileImport({ status: "blocked", message: error.message, changes: [] });
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#personal-profile-close").addEventListener("click", closePersonalProfileDrawer);
  $("#pp_close_bottom").addEventListener("click", closePersonalProfileDrawer);
  $("#personal-profile-drawer-backdrop").addEventListener("click", (event) => {
    if (event.target?.id === "personal-profile-drawer-backdrop") closePersonalProfileDrawer();
  });
  $("#personal-profile-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await saveCurrentPersonalProfile();
    } catch (error) {
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#pp_set_main").addEventListener("click", async () => {
    try {
      await setMainPersonalProfile();
    } catch (error) {
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#pp_delete").addEventListener("click", async () => {
    try {
      await deletePersonalProfile();
    } catch (error) {
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#pp_add_distance").addEventListener("click", () => {
    try {
      addPersonalDistance();
    } catch (error) {
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#pp_distance_list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-delete-profile-distance]");
    if (!button || !state.currentPersonalProfile) return;
    const city = button.dataset.deleteProfileDistance || "";
    delete state.currentPersonalProfile.travel_distances_by_city?.[city];
    syncPersonalDistanceJson();
    renderPersonalDistanceList();
    showPersonalProfileAlert(`Distance for ${city} removed. Save profile to keep this change.`, "ready");
  });
  $("#personal-profile-list").addEventListener("click", async (event) => {
    const editButton = event.target.closest("[data-edit-personal-profile]");
    const mainButton = event.target.closest("[data-main-personal-profile]");
    const deleteButton = event.target.closest("[data-delete-personal-profile]");
    try {
      if (editButton) {
        const profile = (personalProfilesData().profiles || []).find((item) => item.id === editButton.dataset.editPersonalProfile);
        openPersonalProfileDrawer(profile || {});
      } else if (mainButton) {
        await setMainPersonalProfile(mainButton.dataset.mainPersonalProfile);
      } else if (deleteButton) {
        await deletePersonalProfile(deleteButton.dataset.deletePersonalProfile);
      }
    } catch (error) {
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#preview-legalpdf-personal-profiles").addEventListener("click", async () => {
    try {
      await previewLegalPdfPersonalProfiles();
    } catch (error) {
      renderLegalPdfPersonalProfileImport({ status: "blocked", message: error.message, changes: [] });
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#apply-legalpdf-personal-profiles").addEventListener("click", async () => {
    try {
      await applyLegalPdfPersonalProfiles();
    } catch (error) {
      renderLegalPdfPersonalProfileImport({ status: "blocked", message: error.message, changes: [] });
      showPersonalProfileAlert(error.message, "blocked");
    }
  });
  $("#service-profile-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await saveServiceProfileReference();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#preview-profile-change").addEventListener("click", async () => {
    try {
      await previewServiceProfileReference();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#profile-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-edit-profile]");
    if (!button) return;
    fillServiceProfileReferenceForm(button.dataset.editProfile);
  });
  $("#source-evidence").addEventListener("click", (event) => {
    const button = event.target.closest("[data-use-profile-proposal]");
    if (!button) return;
    try {
      fillServiceProfileProposalForm(state.lastProfileProposal);
      showPanel("references");
      showAlert("Proposed profile loaded into the guarded profile editor. Preview it before saving.", "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#profile-change-list").addEventListener("click", async (event) => {
    const previewButton = event.target.closest("[data-preview-profile-rollback]");
    const restoreButton = event.target.closest("[data-restore-profile-rollback]");
    if (!previewButton && !restoreButton) return;
    try {
      const index = Number((previewButton || restoreButton).dataset.previewProfileRollback ?? (previewButton || restoreButton).dataset.restoreProfileRollback);
      if (previewButton) {
        await previewProfileRollback(index);
      } else {
        await restoreProfileRollback(index);
      }
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#destination-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await saveDestinationReference();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#preview-destination-change").addEventListener("click", async () => {
    try {
      await previewDestinationReference();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#court-email-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await saveCourtEmailReference();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#preview-court-email-change").addEventListener("click", async () => {
    try {
      await previewCourtEmailReference();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#destination-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-edit-destination]");
    if (!button) return;
    fillDestinationReferenceForm(Number(button.dataset.editDestination));
  });
  $("#court-list").addEventListener("click", (event) => {
    const button = event.target.closest("[data-edit-court]");
    if (!button) return;
    fillCourtEmailReferenceForm(Number(button.dataset.editCourt));
  });
  $("#history-status-filters").addEventListener("click", (event) => {
    const button = event.target.closest("[data-history-status-filter]");
    if (!button) return;
    const filter = button.dataset.historyStatusFilter || "all";
    if (!HISTORY_STATUS_FILTERS.includes(filter)) return;
    state.historyStatusFilter = filter;
    renderReference();
  });
  $("#pending-gmail-attempts").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-recover-history-attempt]");
    if (!button) return;
    const attempt = (state.reference?.pending_gmail_attempts || []).find(item => item.attempt_id === button.dataset.recoverHistoryAttempt);
    const card = button.closest("[data-pending-gmail-card]");
    if (!attempt || !card) return;
    try {
      button.disabled = true;
      await recoverGmailAttempt(button.dataset.recoveryAction, { history: true, attempt,
        draft_id: card.querySelector("[data-pending-draft-id]")?.value.trim() || "",
        message_id: card.querySelector("[data-pending-message-id]")?.value.trim() || "",
        thread_id: card.querySelector("[data-pending-thread-id]")?.value.trim() || "" });
    } catch (error) {
      renderHistoryDraftActionResult({status: "blocked", message: error.message}, "blocked");
    } finally {
      button.disabled = state.serverConnection?.connected === false || Boolean(state.workspaceDraft.runtimeChanged);
    }
  });
  const handleHistoryDraftAction = async (event) => {
    const verifyButton = event.target.closest("[data-history-verify-draft]");
    const markSentButton = event.target.closest("[data-history-mark-sent]");
    const markNotFoundButton = event.target.closest("[data-history-mark-not-found]");
    const archiveButton = event.target.closest("[data-history-archive-draft]");
    const button = verifyButton || markSentButton || markNotFoundButton || archiveButton;
    if (!button) return;
    event.preventDefault();
    try {
      button.disabled = true;
      const source = button.dataset.historySource || "draft_log";
      if (verifyButton) {
        await verifyHistoryDraft(button.dataset.historyVerifyDraft, source);
      } else if (markSentButton) {
        await markHistoryDraftSent(button.dataset.historyMarkSent, source);
      } else if (archiveButton) {
        await archiveHistoryDraft(button.dataset.historyArchiveDraft, source);
      } else {
        await markHistoryDraftNotFound(button.dataset.historyMarkNotFound, source);
      }
    } catch (error) {
      renderHistoryDraftActionResult({ status: "blocked", message: error.message }, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    } finally {
      button.disabled = state.serverConnection?.connected === false || Boolean(state.workspaceDraft.runtimeChanged);
    }
  };
  $("#duplicate-list").addEventListener("click", handleHistoryDraftAction);
  $("#draft-log-list").addEventListener("click", handleHistoryDraftAction);
  $("#source-upload-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      const file = $("#source-file").files?.[0];
      if (!file) throw new Error("Choose a PDF, photo, or screenshot first.");
      await recoverLocalSourceFile(file, "chosen source file");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#notification-upload-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await uploadSource("notification_pdf");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#photo-upload-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await uploadSource("photo");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#google-photos-upload-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await uploadSource("google_photos");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#supporting-attachment-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      await uploadSupportingAttachments($("#supporting-attachment-file").files);
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#google-photos-oauth-start").addEventListener("click", async () => {
    try {
      await startGooglePhotosOAuth();
      setStatus("ready", "Google Photos OAuth flow opened in a separate tab.");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      renderGooglePhotosPickerResult({ status: "blocked", message: error.message }, "blocked");
    }
  });
  $("#gmail-redirect-uri").addEventListener("input", () => {
    $("#gmail-redirect-uri").dataset.userEdited = "true";
  });
  $("#save-gmail-config").addEventListener("click", async () => {
    try {
      await saveGmailConfig();
    setStatus("ready", "Gmail OAuth config saved locally. Manual Draft Handoff remains ready. Connect Gmail Draft API when you want optional direct drafting.");
    } catch (error) {
      const resultBox = $("#gmail-config-result");
      if (resultBox) {
        resultBox.className = "result-card compact-result blocked";
        resultBox.textContent = error.message;
      }
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#connect-gmail-oauth").addEventListener("click", async () => {
    try {
      await startGmailOAuth();
    } catch (error) {
      renderGmailApiResult({ status: "blocked", message: error.message }, "blocked");
      showAlert(error.message, "blocked");
    }
  });
  $("#create-gmail-api-draft").addEventListener("click", async () => {
    try {
      await createGmailApiDraft();
    } catch (error) {
      renderGmailApiResult({ status: "blocked", message: error.message }, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#verify-gmail-draft").addEventListener("click", async () => {
    try {
      await verifyGmailDraft();
    } catch (error) {
      renderGmailVerifyResult({ status: "blocked", message: error.message }, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#gmail-api-result").addEventListener("click", async (event) => {
    const recovery = event.target.closest("[data-recover-gmail-attempt]");
    if (recovery) {
      try {
        await recoverGmailAttempt(recovery.dataset.recoverGmailAttempt);
      } catch (error) {
        setStatus("blocked", error.message);
        showAlert(error.message, "blocked");
      }
      return;
    }
    const button = event.target.closest("[data-verify-created-draft]");
    if (!button) return;
    try {
      await verifyCreatedGmailDraft();
    } catch (error) {
      renderGmailVerifyResult({ status: "blocked", message: error.message }, "blocked");
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#google-photos-picker-start").addEventListener("click", async () => {
    try {
      await createGooglePhotosPickerSession();
      setStatus("ready", "Google Photos Picker opened. Choose one photo, then import it for review.");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      renderGooglePhotosPickerResult({ status: "blocked", message: error.message }, "blocked");
    }
  });
  $("#google-photos-picker-check").addEventListener("click", async () => {
    try {
      const data = await checkGooglePhotosPickerSelection();
      setStatus(data.selected_count ? "ready" : "idle", data.selected_count ? "Google Photos selection is ready to import." : "No Google Photos selection is available yet.");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      renderGooglePhotosPickerResult({ status: "blocked", message: error.message }, "blocked");
    }
  });
  $("#google-photos-picker-import").addEventListener("click", async () => {
    try {
      await importGooglePhotosPickerSelection();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
      renderGooglePhotosPickerResult({ status: "blocked", message: error.message }, "blocked");
    }
  });
  $("#build-profile").addEventListener("click", async () => {
    try {
      const blocker = manualEntryBlocker();
      if (blocker) throw new Error(blocker);
      if (state.sourceFileNeedsReview) resetReview({ closeDrawer: false });
      await buildIntakeFromProfile({ openDrawer: false });
      focusHomeReviewCard();
    } catch (error) {
      setStatus("error", error.message);
      showAlert(error.message, "error");
      updateHomeReviewCard({ status: "error", message: error.message });
    }
  });
  $("#review-intake").addEventListener("click", async () => {
    try {
      await reviewIntake({ openDrawer: false });
      focusHomeReviewCard();
    } catch (error) {
      setStatus("error", error.message);
      showAlert(error.message, "error");
      updateHomeReviewCard({ status: "error", message: error.message });
    }
  });
  $("#toggle-advanced-workflow").addEventListener("click", toggleAdvancedWorkflow);
  $("#apply-numbered-answers").addEventListener("click", async () => {
    try {
      await applyNumberedAnswers();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#prepare-intake").addEventListener("click", async () => {
    try {
      await prepareIntake();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#drawer-prepare-intake").addEventListener("click", async () => {
    try {
      await prepareIntake();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#drawer-prepare-intake-inline").addEventListener("click", async () => {
    try {
      await prepareIntake();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#add-current-to-batch").addEventListener("click", async () => {
    try {
      await addCurrentIntakeToBatch();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#prepare-batch-intakes").addEventListener("click", async () => {
    try {
      await prepareBatchIntakes();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#preflight-batch-intakes").addEventListener("click", async () => {
    try {
      await preflightBatchIntakes();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
      updateHomeReviewCard({ status: "blocked", message: error.message });
    }
  });
  $("#clear-batch-queue").addEventListener("click", () => {
    state.batchIntakes = [];
    state.batchSelectedIndex = null;
    state.batchPreflight = null;
    clearPreparedArtifacts("batch queue cleared");
    $("#batch-packet-mode").checked = false;
    $("#batch-email-grouping").value = "source";
    renderBatchQueue();
    setStatus("idle", "Batch queue cleared.");
    showAlert("Batch queue cleared.", "recorded");
  });
  const packetMode = $("#batch-packet-mode");
  const packetModeCard = document.querySelector('label[for="batch-packet-mode"]');
  packetModeCard.addEventListener("click", (event) => {
    if (event.target === packetMode) return;
    event.preventDefault();
    packetMode.checked = !packetMode.checked;
    packetMode.dispatchEvent(new Event("change", { bubbles: true }));
  });
  packetMode.addEventListener("change", () => {
    state.batchPreflight = null;
    clearPreparedArtifacts("batch packet mode changed");
    renderBatchPreflight();
    renderBatchEmailGrouping();
    syncActionGates();
  });
  $("#batch-email-grouping").addEventListener("change", () => {
    state.batchPreflight = null;
    clearPreparedArtifacts("batch email grouping changed");
    renderBatchEmailGrouping();
    renderBatchPreflight();
    syncActionGates();
  });
  $("#batch-queue-list").addEventListener("click", (event) => {
    const inspectButton = event.target.closest("[data-inspect-batch-index]");
    if (inspectButton) {
      state.batchSelectedIndex = Number(inspectButton.dataset.inspectBatchIndex);
      renderBatchQueue();
      showAlert("Packet item inspector updated.", "recorded");
      return;
    }
    const moveButton = event.target.closest("[data-move-batch-index]");
    if (moveButton) {
      const index = Number(moveButton.dataset.moveBatchIndex);
      const direction = moveButton.dataset.moveDirection === "up" ? -1 : 1;
      if (moveBatchIntake(index, index + direction)) {
        showAlert("Batch order updated. Packet mode will use this order.", "recorded");
      }
      return;
    }
    const button = event.target.closest("[data-remove-batch-index]");
    if (!button) return;
    const removedIndex = Number(button.dataset.removeBatchIndex);
    state.batchIntakes.splice(removedIndex, 1);
    state.batchPreflight = null;
    clearPreparedArtifacts("batch queue item removed");
    if (state.batchSelectedIndex === removedIndex) {
      state.batchSelectedIndex = state.batchIntakes.length ? Math.min(removedIndex, state.batchIntakes.length - 1) : null;
    } else if (state.batchSelectedIndex !== null && state.batchSelectedIndex > removedIndex) {
      state.batchSelectedIndex -= 1;
    }
    renderBatchQueue();
    setStatus("idle", "Removed request from the batch queue.");
  });
  $("#batch-queue-list").addEventListener("dragstart", (event) => {
    const row = event.target.closest("[data-batch-index]");
    if (!row) return;
    event.dataTransfer.setData("text/plain", row.dataset.batchIndex);
    event.dataTransfer.effectAllowed = "move";
    row.classList.add("is-dragging");
  });
  $("#batch-queue-list").addEventListener("dragend", (event) => {
    const row = event.target.closest("[data-batch-index]");
    if (row) row.classList.remove("is-dragging");
  });
  $("#batch-queue-list").addEventListener("dragover", (event) => {
    if (event.target.closest("[data-batch-index]")) {
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    }
  });
  $("#batch-queue-list").addEventListener("drop", (event) => {
    const row = event.target.closest("[data-batch-index]");
    if (!row) return;
    event.preventDefault();
    const fromIndex = Number(event.dataTransfer.getData("text/plain"));
    const toIndex = Number(row.dataset.batchIndex);
    if (moveBatchIntake(fromIndex, toIndex)) {
      showAlert("Batch order updated. Packet mode will use this order.", "recorded");
    }
  });
  $("#prepare-results").addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy-packet-record]");
    if (!button) return;
    try {
      const packet = state.lastPrepared?.packet;
      if (!packet) throw new Error("Prepare a packet PDF before copying packet record values.");
      const mode = button.dataset.copyPacketRecord;
      const value = mode === "command"
        ? buildPacketRecordCommand(packet)
        : JSON.stringify(buildPacketRecordObject(packet), null, 2);
      await copyText(value);
      showAlert(`Copied packet record ${mode === "command" ? "command" : "JSON"}.`, "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#check-active-drafts").addEventListener("click", async () => {
    try {
      const data = await activeCheck();
      if (!data) return;
      setStatus(data.status, data.message);
      if (data.status === "blocked") {
        showAlert(data.message, "blocked");
      }
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#prepare-replacement-draft").addEventListener("click", async () => {
    try {
      await prepareIntake({ correctionMode: true });
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#copy-draft-args").addEventListener("click", async () => {
    try {
      await copyPreparedDraftArgs();
      showAlert("Copied Gmail draft args JSON.", "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#build-manual-handoff").addEventListener("click", async () => {
    try {
      await buildManualHandoffPacket();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#copy-manual-handoff-prompt").addEventListener("click", async () => {
    try {
      if (!state.lastManualHandoff?.copyable_prompt) {
        throw new Error("Build the manual handoff packet before copying its prompt.");
      }
      await copyText(state.lastManualHandoff.copyable_prompt);
      showAlert("Copied manual handoff prompt.", "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#parse-gmail-response").addEventListener("click", () => {
    try {
      const ids = applyParsedGmailDraftIds(parseGmailDraftIds($("#gmail-response-raw").value));
      const found = [
        ids.draft_id ? "draft_id" : "",
        ids.message_id ? "message_id" : "",
        ids.thread_id ? "thread_id" : "",
      ].filter(Boolean).join(", ");
      showAlert(`Parsed Gmail IDs: ${found}.`, "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#autofill-record-from-prepared").addEventListener("click", () => {
    try {
      const target = autofillRecordFormFromPrepared();
      const label = target.packet_mode ? "packet" : "prepared";
      showAlert(`Record form autofilled from ${label} payload; pasted Gmail IDs were preserved.`, "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#record-parsed-prepared-draft").addEventListener("click", async () => {
    try {
      const result = await recordFromParsedResponseAndPreparedPayload();
      if (!result) return;
      showAlert(`Gmail draft response and prepared payload recorded locally for ${result.record.draft_id}.`, "recorded");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#copy-record-values").addEventListener("click", async () => {
    try {
      draftRecordPayloadFromForm();
      const recordValues = {
        payload: $("#record_payload").value.trim(),
        draft_id: $("#record_draft_id").value.trim(),
        message_id: $("#record_message_id").value.trim(),
        thread_id: $("#record_thread_id").value.trim(),
        status: $("#record_status").value,
        sent_date: $("#record_sent_date").value,
        supersedes: $("#record_supersedes").value.split(",").map((item) => item.trim()).filter(Boolean),
        notes: $("#record_notes").value.trim(),
      };
      await copyText(JSON.stringify(removeEmpty(recordValues), null, 2));
      showAlert("Copied draft lifecycle record values.", "recorded");
    } catch (error) {
      showAlert(error.message, "blocked");
    }
  });
  $("#record-draft").addEventListener("click", async () => {
    try {
      await recordDraft();
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#interpretation-clear-review").addEventListener("click", resetReview);
  $("#change-source").addEventListener("click", () => {
    resetReview();
    if (state.batchIntakes.length) {
      setStatus("idle", `Choose the next source. ${state.batchIntakes.length} reviewed requests remain in the batch queue.`);
    }
  });
  $("#open-photos-source").addEventListener("click", () => {
    const options = $(".secondary-upload-options");
    const shell = $(".simple-task-shell");
    if (shell) shell.classList.add("source-options-open");
    if (options) options.open = true;
    $("#google-photos-upload-form")?.scrollIntoView({ block: "center", behavior: "smooth" });
    const target = state.googlePhotosStatus?.connected ? "#google-photos-picker-start" : "#google-photos-oauth-start";
    $(target)?.focus({ preventScroll: true });
  });
  $("#interpretation-close-review").addEventListener("click", closeReviewDrawer);
  $("#interpretation-close-review-footer").addEventListener("click", closeReviewDrawer);
  $("#interpretation-review-drawer-backdrop").addEventListener("click", (event) => {
    if (event.target.id === "interpretation-review-drawer-backdrop") {
      closeReviewDrawer();
    }
  });
  $("#gmail-recovery-reconnect")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    try {
      await runWithBusy(btn, "Opening...", () => startGmailOAuth());
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#gmail-recovery-check")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    try {
      const result = await runWithBusy(btn, "Checking...", () => checkGmailLiveAuth(true));
      showAlert(result?.message || "Gmail live auth status checked.", result?.reconnect_recommended ? "blocked" : "info");
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  $("#save-ai-config")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    try {
      await runWithBusy(btn, "Saving...", saveAiConfig);
    } catch (error) {
      renderAiConfigResult({ status: "failed", message: error.message }, "failed");
      showAlert(error.message, "blocked");
    }
  });
  $("#test-ai-connection")?.addEventListener("click", async (event) => {
    const btn = event.currentTarget;
    try {
      await runWithBusy(btn, "Testing...", testAiConnection);
    } catch (error) {
      renderAiConfigResult({ status: "failed", message: error.message }, "failed");
      showAlert(error.message, "blocked");
    }
  });
  $("#history-search-input")?.addEventListener("input", (event) => {
    state.historySearchQuery = String(event.target?.value || "").trim();
    renderHistoryRecords();
  });
  document.addEventListener("keydown", async (event) => {
    if (!(event.ctrlKey || event.metaKey) || event.key !== "Enter") return;
    const targetId = event.target?.id;
    if (targetId !== "home-numbered-answers" && targetId !== "numbered-answers") return;
    if (!String(event.target.value || "").trim()) return;
    event.preventDefault();
    try {
      await applyNumberedAnswers(
        targetId === "home-numbered-answers"
          ? { sourceSelector: "#home-numbered-answers", openDrawer: false }
          : {}
      );
    } catch (error) {
      setStatus("blocked", error.message);
      showAlert(error.message, "blocked");
    }
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("#interpretation-review-drawer-backdrop").classList.contains("hidden")) {
      closeReviewDrawer();
    } else if (!$("#personal-profile-drawer-backdrop").classList.contains("hidden")) {
      closePersonalProfileDrawer();
    }
  });
}

bindNavigation();
bindActions();
const _ignoredWorkspaceDraftTargets = new Set([
  "workspace-resume-profile",
  "camera-search",
  "history-sent-date",
  "history-search-input",
  "ai-provider",
  "ai-gemini-model",
  "ai-thinking-level",
  "ai-api-key",
  "ai-local-ocr-fallback",
]);
document.addEventListener("input", (event) => {
  if (_ignoredWorkspaceDraftTargets.has(event.target?.id)) return;
  state.workspaceDraft.editVersion = (state.workspaceDraft.editVersion || 0) + 1;
  scheduleWorkspaceDraftSave();
});
document.addEventListener("change", (event) => {
  if (_ignoredWorkspaceDraftTargets.has(event.target?.id)) return;
  state.workspaceDraft.editVersion = (state.workspaceDraft.editVersion || 0) + 1;
  scheduleWorkspaceDraftSave();
});
window.addEventListener("pagehide", saveWorkspaceDraft);
window.addEventListener("beforeunload", (event) => {
  saveWorkspaceDraft();
  if ((state.workspaceDraft.error || state.workspaceDraft.pending) && workspaceDraftHasWork(currentWorkspaceDraft())) {
    event.preventDefault(); event.returnValue = "";
  }
});
window.addEventListener("hashchange", () => showPanel(window.location.hash, { updateHash: false }));
window.addEventListener("focus", () => {
  checkServerHealth().catch(() => {});
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") {
    checkServerHealth().catch(() => {});
  }
});
showPanel(window.location.hash || "new-job", { updateHash: false });
renderBatchQueue();
renderServerConnectionStatus();
syncServerConnectionGates();
checkServerHealth().catch(() => {});
setInterval(() => {
  checkServerHealth().catch(() => {});
}, 30000);
loadBootstrap().catch((error) => {
  setStatus("error", error.message);
  showAlert(error.message, "error");
  updateHomeReviewCard({ status: "error", message: error.message });
});
if (state.activePanel === "references") {
  loadDiagnosticsStatus().catch(() => {});
  loadLegalPdfApplyHistory().catch(() => {});
}
initializeCameraPicker().catch(() => {});

function applyLegalPdfPrefillPayload(detail) {
  if (!detail || typeof detail !== "object") return { applied: false, reason: "invalid_payload" };
  const hasExisting = Boolean(
    String($("#case_number")?.value || "").trim()
    || String($("#payment_entity")?.value || "").trim()
    || String($("#source_text")?.value || "").trim()
    || state.currentIntake
  );
  if (hasExisting && typeof window.confirm === "function") {
    const confirmed = window.confirm(
      "Replace the current Honorários candidate inputs with case details imported from LegalPDF Translate? "
      + "Nothing will be prepared or sent automatically."
    );
    if (!confirmed) return { applied: false, reason: "cancelled_by_user" };
  }
  const caseNumber = String(detail.case_number || "").trim();
  const paymentEntity = String(detail.payment_entity || "").trim();
  const servicePlace = String(detail.service_place || "").trim();
  const closingCity = String(detail.closing_city || "").trim();
  const dateRole = String(detail.date_role || "").trim();
  const serviceDate = dateRole === "service_date" ? String(detail.service_date || "").trim() : "";
  const sourceFilename = String(detail.source_filename || "").trim();

  if ($("#case_number") && caseNumber) $("#case_number").value = caseNumber;
  if ($("#payment_entity") && paymentEntity) $("#payment_entity").value = paymentEntity;
  if ($("#service_place") && servicePlace) $("#service_place").value = servicePlace;
  if ($("#service_date") && serviceDate) $("#service_date").value = serviceDate;

  const baseIntake = state.currentIntake && typeof state.currentIntake === "object"
    ? { ...state.currentIntake }
    : {};
  if (caseNumber) baseIntake.case_number = caseNumber;
  if (paymentEntity) baseIntake.payment_entity = paymentEntity;
  if (servicePlace) baseIntake.service_place = servicePlace;
  if (closingCity) baseIntake.closing_city = closingCity;
  if (serviceDate) {
    baseIntake.service_date = serviceDate;
    baseIntake.service_date_source = "legalpdf_translate_handoff_review";
  }
  if (sourceFilename) baseIntake.source_filename = sourceFilename;
  baseIntake.imported_from_legalpdf_translate = true;
  state.currentIntake = baseIntake;
  state.workspaceDraft.manualDirty = true;
  if (typeof showPanel === "function") showPanel("new-job");
  if (typeof markWorkflowStale === "function") markWorkflowStale();
  showAlert(
    "Imported candidate details from LegalPDF Translate — review required before preparing any PDF or draft.",
    "recorded"
  );
  if (typeof reviewIntake === "function") {
    reviewIntake({ openDrawer: false }).catch(() => {});
  }
  return { applied: true, send_allowed: false };
}

window.addEventListener("message", (event) => {
  if (event.origin !== window.location.origin) return;
  const payload = event.data;
  if (!payload || typeof payload !== "object" || payload.type !== "legalpdf:prefill-honorarios") return;
  const outcome = applyLegalPdfPrefillPayload(payload.detail || {});
  try {
    event.source?.postMessage(
      { type: "legalpdf:honorarios-prefill-ack", ...outcome, send_allowed: false },
      event.origin
    );
  } catch {
    // Ignore cross-window ack failure cleanly.
  }
});
