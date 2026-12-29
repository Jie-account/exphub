// 全局事件绑定、外部文件变动心跳同步与初始化入口

window.addEventListener("beforeunload", (event) => {
  const drafts = currentTemplateDrafts();
  if (drafts.tpl || drafts.wf || draftsByRepo.size) {
    event.preventDefault();
    event.returnValue = true;
  }
});
document.getElementById("btn-tpl-keep").addEventListener("click", () => keepTemplateDraft("tpl"));
document.getElementById("btn-tpl-use-disk").addEventListener("click", discardEntryTemplateDraft);
document.getElementById("btn-wf-keep").addEventListener("click", () => keepTemplateDraft("wf"));
document.getElementById("btn-wf-use-disk").addEventListener("click", discardWorkflowHintDraft);

document.getElementById("tpl-editor").addEventListener("input", () => {
  document.getElementById("tpl-err-msg").textContent = "";
  updateEntryTemplateEditorState();
});
document.getElementById("tpl-editor").addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    e.preventDefault();
    if (entryTemplateEditing) {
      saveEntryTemplate();
    } else {
      showToast("当前为只读模式，请先点击「修改模板」进入编辑态", "warn");
    }
    return;
  }
  if (e.key === "Tab" && !e.shiftKey && entryTemplateEditing && !e.currentTarget.readOnly) {
    e.preventDefault();
    const el = e.currentTarget;
    const start = el.selectionStart;
    const end = el.selectionEnd;
    el.value = el.value.slice(0, start) + "  " + el.value.slice(end);
    el.selectionStart = el.selectionEnd = start + 2;
    updateEntryTemplateEditorState();
  }
});
document.getElementById("btn-tpl-edit").addEventListener("click", enterEntryTemplateEditMode);
document.getElementById("btn-tpl-cancel-edit").addEventListener("click", cancelEntryTemplateEditMode);
document.getElementById("btn-tpl-save").addEventListener("click", saveEntryTemplate);
document.getElementById("btn-tpl-copy").addEventListener("click", copyEntryTemplateText);
document.getElementById("btn-tpl-open-dir").addEventListener("click", () => openConfigFolder("entry_template"));
document.getElementById("btn-tpl-reset").addEventListener("click", openResetEntryTemplateModal);
document.getElementById("btn-tpl-view-builtin").addEventListener("click", openBuiltinTemplateModal);
document.getElementById("btn-tpl-discard").addEventListener("click", discardEntryTemplateDraft);
document.getElementById("btn-tpl-reload").addEventListener("click", () => loadEntryTemplate(true));
document.getElementById("btn-tpl-goto-lint").addEventListener("click", () => switchTab("lint"));
document.getElementById("btn-tpl-goto-settings").addEventListener("click", openSettingsDrawer);
document.getElementById("btn-tpl-open-settings-banner").addEventListener("click", openSettingsDrawer);
document.getElementById("btn-tpl-builtin-close").addEventListener("click", closeBuiltinTemplateModal);
document.getElementById("btn-tpl-builtin-cancel").addEventListener("click", closeBuiltinTemplateModal);
document.getElementById("btn-tpl-builtin-copy").addEventListener("click", copyBuiltinTemplateText);
document.getElementById("btn-tpl-builtin-apply").addEventListener("click", applyBuiltinTemplateToEditor);
document.getElementById("tpl-builtin-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeBuiltinTemplateModal();
});
document.getElementById("btn-tpl-reset-close").addEventListener("click", closeResetEntryTemplateModal);
document.getElementById("btn-tpl-reset-cancel").addEventListener("click", closeResetEntryTemplateModal);
document.getElementById("btn-tpl-reset-confirm").addEventListener("click", confirmResetEntryTemplate);
document.getElementById("tpl-reset-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeResetEntryTemplateModal();
});

// 维护指引编辑器与弹窗事件绑定
document.getElementById("wf-composition").addEventListener("change", updateWorkflowHintEditorState);
document.getElementById("tpl-workflow-hint").addEventListener("input", () => {
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
});
document.getElementById("tpl-workflow-hint").addEventListener("keydown", (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
    e.preventDefault();
    if (workflowHintEditing) {
      saveWorkflowHint();
    } else {
      showToast("当前为只读模式，请先点击「修改指引」进入编辑态", "warn");
    }
    return;
  }
  if (e.key === "Tab" && !e.shiftKey && workflowHintEditing && !e.currentTarget.readOnly) {
    e.preventDefault();
    const el = e.currentTarget;
    const start = el.selectionStart;
    const end = el.selectionEnd;
    el.value = el.value.slice(0, start) + "  " + el.value.slice(end);
    el.selectionStart = el.selectionEnd = start + 2;
    updateWorkflowHintEditorState();
  }
});
document.getElementById("btn-wf-edit").addEventListener("click", enterWorkflowHintEditMode);
document.getElementById("btn-wf-cancel-edit").addEventListener("click", cancelWorkflowHintEditMode);
document.getElementById("btn-wf-save").addEventListener("click", saveWorkflowHint);
document.getElementById("btn-wf-copy").addEventListener("click", copyWorkflowHintText);
document.getElementById("btn-wf-open-dir").addEventListener("click", () => openConfigFolder("workflow_hint"));
document.getElementById("btn-wf-reset").addEventListener("click", openResetWorkflowHintModal);
document.getElementById("btn-wf-view-builtin").addEventListener("click", openBuiltinWorkflowHintModal);
document.getElementById("btn-wf-discard").addEventListener("click", discardWorkflowHintDraft);
document.getElementById("btn-wf-reload").addEventListener("click", () => loadEntryTemplate(true));
document.getElementById("btn-wf-builtin-close").addEventListener("click", closeBuiltinWorkflowHintModal);
document.getElementById("btn-wf-builtin-cancel").addEventListener("click", closeBuiltinWorkflowHintModal);
document.getElementById("btn-wf-builtin-copy").addEventListener("click", copyBuiltinWorkflowHintText);
document.getElementById("btn-wf-builtin-apply").addEventListener("click", applyBuiltinWorkflowHintToEditor);
document.getElementById("wf-builtin-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeBuiltinWorkflowHintModal();
});
document.getElementById("btn-wf-reset-close").addEventListener("click", closeResetWorkflowHintModal);
document.getElementById("btn-wf-reset-cancel").addEventListener("click", closeResetWorkflowHintModal);
document.getElementById("btn-wf-reset-confirm").addEventListener("click", confirmResetWorkflowHint);
document.getElementById("wf-reset-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeResetWorkflowHintModal();
});

document.getElementById("btn-onboard-probe").addEventListener("click", probeOnboardingRepo);
document.getElementById("btn-onboard-submit").addEventListener("click", submitOnboarding);
document.getElementById("onboard-repo-input").addEventListener("keydown", e => { if (e.key === "Enter") submitOnboarding(); });
document.getElementById("onboard-repo-input").addEventListener("input", () => {
  if (onboardHasRepoConfig) {
    onboardHasRepoConfig = false;
    onboardEditingDirs = false;
    document.getElementById("onboard-repo-cfg-card").style.display = "none";
    document.getElementById("onboard-dir-section").style.display = "grid";
  }
});
document.getElementById("btn-onboard-edit-dirs").addEventListener("click", () => {
  onboardEditingDirs = !onboardEditingDirs;
  document.getElementById("onboard-dir-section").style.display = onboardEditingDirs ? "grid" : "none";
  document.getElementById("btn-onboard-edit-dirs").textContent = onboardEditingDirs ? "收起目录修改" : "仍要修改目录";
});
document.getElementById("onboard-exp-mode").addEventListener("change", () => syncDirModeWidgets("onboard"));
document.getElementById("onboard-tpl-mode").addEventListener("change", () => syncDirModeWidgets("onboard"));
document.getElementById("cfg-exp-mode").addEventListener("change", () => syncDirModeWidgets("cfg"));
document.getElementById("cfg-tpl-mode").addEventListener("change", () => syncDirModeWidgets("cfg"));
syncDirModeWidgets("onboard");
document.getElementById("btn-lint-add-rule").addEventListener("click", () => openLintRuleModal(null));
document.getElementById("lr-modal-close").addEventListener("click", closeLintRuleModal);
document.getElementById("lr-modal-cancel").addEventListener("click", closeLintRuleModal);
document.getElementById("lr-modal-save").addEventListener("click", saveLintRuleModal);
document.getElementById("lint-rule-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeLintRuleModal();
});
document.getElementById("btn-overview-goto-classify").addEventListener("click", () => switchTab("classify"));
document.getElementById("btn-overview-copy-classify").addEventListener("click", copyClassifyPromptForAgent);
document.getElementById("btn-overview-expand-all").addEventListener("click", () => setAllOverviewCards(true));
document.getElementById("btn-overview-collapse-all").addEventListener("click", () => setAllOverviewCards(false));
document.getElementById("prune-modal-close").addEventListener("click", closeTelemetryPruneModal);
document.getElementById("prune-modal-cancel").addEventListener("click", closeTelemetryPruneModal);
document.getElementById("prune-modal-confirm").addEventListener("click", confirmTelemetryPrune);
document.getElementById("prune-keep-input").addEventListener("input", updatePrunePreview);
document.getElementById("prune-keep-input").addEventListener("keydown", (e) => {
  if (e.key === "Enter") confirmTelemetryPrune();
});
document.getElementById("telemetry-prune-modal").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeTelemetryPruneModal();
});
document.getElementById("btn-classify-refresh").addEventListener("click", () => loadClassifications(true));
document.getElementById("btn-classify-copy-prompt").addEventListener("click", copyClassifyPromptForAgent);
document.getElementById("btn-classify-clean-stale").addEventListener("click", cleanStaleClassifications);
document.getElementById("btn-classify-clean-stale-2").addEventListener("click", cleanStaleClassifications);
document.getElementById("classify-source-filter").addEventListener("change", () => {
  classifySelectedIds.clear();
  renderClassifications();
});
document.getElementById("classify-search-input").addEventListener("input", () => {
  classifySelectedIds.clear();
  renderClassifications();
});
document.getElementById("btn-open-settings").addEventListener("click", openSettingsDrawer);
document.getElementById("settings-close").addEventListener("click", closeSettingsDrawer);
document.getElementById("settings-cancel").addEventListener("click", closeSettingsDrawer);
document.getElementById("settings-save").addEventListener("click", saveSettings);
document.getElementById("btn-unload-embedder").addEventListener("click", unloadEmbedderNow);
document.getElementById("btn-reindex-inc").addEventListener("click", () => triggerReindex(false));
document.getElementById("btn-reindex-force").addEventListener("click", () => triggerReindex(true));
document.getElementById("btn-settings-quick-embed").addEventListener("click", () => triggerReindex(true));
document.getElementById("settings-drawer").addEventListener("click", (e) => {
  if (e.target === e.currentTarget) closeSettingsDrawer();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (document.getElementById("ignore-dialog").open) return;
    closeSettingsDrawer();
    closeLintRuleModal();
    closeTelemetryPruneModal();
    closeBuiltinTemplateModal();
    closeResetEntryTemplateModal();
    closeBuiltinWorkflowHintModal();
    closeResetWorkflowHintModal();
    document.getElementById("guidance-modal").classList.remove("open");
    document.getElementById("doc-modal").classList.remove("open");
  }
});

let lastSeenSyncRevision = null;
let latestSyncRevision = 0;

function formatExternalChangeText(chg) {
  if (!chg) return "检测到经验库文件变动，索引已在后台完成同步。";
  const parts = [];
  if (chg.added > 0) parts.push(`新增 ${chg.added}`);
  if (chg.updated > 0) parts.push(`更新 ${chg.updated}`);
  if (chg.removed > 0) parts.push(`移除 ${chg.removed}`);
  if (chg.guidance_changed) parts.push("指令文件已变更");
  if (chg.repo_config_changed) parts.push("仓库配置已变更");
  if (chg.entry_template_changed) parts.push("经验模板已变更");
  if (chg.workflow_hint_changed) parts.push("维护指引已变更");
  const detail = parts.length ? `（${parts.join(" · ")}）` : "";
  const ts = chg.timestamp ? ` · ${chg.timestamp}` : "";
  return `检测到经验库外部文件变动${detail}${ts}，索引已在后台同步完成。`;
}

function refreshCurrentView(notify = true) {
  lastSeenSyncRevision = latestSyncRevision;
  document.getElementById("external-change-banner").style.display = "none";
  loadOverview();
  if (document.getElementById("tab-search").classList.contains("active")) {
    if (document.getElementById("search-input").value.trim()) doSearch();
  } else if (document.getElementById("tab-graph").classList.contains("active")) {
    loadGraph();
  } else if (document.getElementById("tab-classify").classList.contains("active")) {
    loadClassifications();
  } else if (document.getElementById("tab-lint").classList.contains("active")) {
    loadLintAndRules(false);
  } else if (document.getElementById("tab-template").classList.contains("active")) {
    loadEntryTemplate();
  } else if (document.getElementById("tab-guidance").classList.contains("active")) {
    loadGuidance();
  } else if (document.getElementById("tab-sync").classList.contains("active")) {
    loadSyncPreview();
  }
  if (notify) showToast("已刷新当前视图与顶栏状态", "ok");
}

document.getElementById("btn-external-refresh").addEventListener("click", refreshCurrentView);
document.getElementById("btn-external-dismiss").addEventListener("click", () => {
  lastSeenSyncRevision = latestSyncRevision;
  document.getElementById("external-change-banner").style.display = "none";
});

async function pollHeartbeat() {
  try {
    const res = await fetch("/api/heartbeat", { method: "POST" });
    if (!res.ok) return;
    const data = await res.json();
    if (typeof data.sync_revision !== "number") return;
    latestSyncRevision = data.sync_revision;
    if (lastSeenSyncRevision === null) {
      lastSeenSyncRevision = data.sync_revision;
      return;
    }
    if (data.sync_revision > lastSeenSyncRevision) {
      document.getElementById("external-change-text").textContent = formatExternalChangeText(data.last_external_change);
      document.getElementById("external-change-banner").style.display = "flex";
    }
  } catch (_) {}
}

// Keepalive heartbeat + piggybacked external-change detection (zero extra polling requests)
pollHeartbeat();
setInterval(pollHeartbeat, 3000);

loadOverview();
