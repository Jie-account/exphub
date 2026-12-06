// 经验条目模板与写入指引管理（只读防误改 / 编辑态 / 内置对比 / 恢复默认）

let entryTemplateState = null;
let entryTemplateDiskValue = "";
let entryTemplateEditing = false;
let entryTemplateLastActionMsg = "";

let workflowHintDiskValue = "";
let workflowHintEditing = false;
let workflowHintLastActionMsg = "";

function normalizeTemplateText(text) {
  return String(text ?? "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
}

function isEntryTemplateDirty() {
  if (!entryTemplateState) return false;
  const editor = document.getElementById("tpl-editor");
  return normalizeTemplateText(editor.value) !== normalizeTemplateText(entryTemplateDiskValue);
}

function isWorkflowHintDirty() {
  if (!entryTemplateState) return false;
  const editor = document.getElementById("tpl-workflow-hint");
  return normalizeTemplateText(editor.value) !== normalizeTemplateText(workflowHintDiskValue);
}

function syncTemplateJsonStatusPill() {
  const tplDirty = entryTemplateEditing && isEntryTemplateDirty();
  const wfDirty = workflowHintEditing && isWorkflowHintDirty();
  const jsonPill = document.getElementById("tpl-json-sync-pill");
  if (tplDirty || wfDirty) {
    jsonPill.textContent = "磁盘已生效快照（编辑器有未保存修改）";
    jsonPill.className = "pill warn";
  } else {
    jsonPill.textContent = "已生效磁盘快照";
    jsonPill.className = "pill muted";
  }
}

function updateEntryTemplateEditorState() {
  const editor = document.getElementById("tpl-editor");
  const raw = normalizeTemplateText(editor.value);
  const lines = raw ? raw.split("\n").length : 0;
  document.getElementById("tpl-stats-label").textContent = `${lines} 行 · ${raw.length} 字`;

  const repoExists = Boolean(entryTemplateState && entryTemplateState.repo_exists);
  const customExists = Boolean(entryTemplateState && entryTemplateState.custom_file_exists);
  const editing = Boolean(repoExists && entryTemplateEditing);
  const dirty = editing && isEntryTemplateDirty();
  const nonEmpty = raw.trim().length > 0;

  // 显式区分只读态与编辑态，防止误触改动模板
  editor.readOnly = !editing;
  editor.classList.toggle("editing", editing);

  const modePill = document.getElementById("tpl-mode-pill");
  if (editing) {
    modePill.textContent = "编辑中";
    modePill.className = "pill";
  } else {
    modePill.textContent = "只读预览";
    modePill.className = "pill muted";
  }

  document.getElementById("tpl-dirty-pill").style.display = dirty ? "inline-flex" : "none";

  // 只读态按钮：修改模板 / 打开目录 / 恢复内置默认 / 重新加载
  const editBtn = document.getElementById("btn-tpl-edit");
  const openDirBtn = document.getElementById("btn-tpl-open-dir");
  const resetBtn = document.getElementById("btn-tpl-reset");
  const reloadBtn = document.getElementById("btn-tpl-reload");
  editBtn.style.display = editing ? "none" : "inline-flex";
  editBtn.disabled = !repoExists;
  openDirBtn.style.display = editing ? "none" : "inline-flex";
  openDirBtn.disabled = !repoExists;
  resetBtn.style.display = editing ? "none" : "inline-flex";
  resetBtn.disabled = !repoExists || !customExists;
  reloadBtn.style.display = editing ? "none" : "inline-flex";

  // 编辑态按钮：取消修改 / 保存到仓库 / 还原为原内容
  const cancelBtn = document.getElementById("btn-tpl-cancel-edit");
  const saveBtn = document.getElementById("btn-tpl-save");
  const discardBtn = document.getElementById("btn-tpl-discard");
  cancelBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.disabled = !editing || !nonEmpty || (customExists && !dirty);
  discardBtn.style.display = dirty ? "inline-flex" : "none";

  const statusEl = document.getElementById("tpl-status-msg");
  if (!repoExists) {
    statusEl.textContent = "当前未接入有效经验库，仅只读展示系统内置默认模板";
  } else if (editing) {
    statusEl.textContent = "编辑中 · 快捷键：Ctrl+S 保存到仓库（支持 Tab 缩进），完成后点击「保存到仓库」或「取消修改」";
  } else {
    statusEl.textContent = entryTemplateLastActionMsg || "当前为只读模式，点击右上角「修改模板」后开始编辑";
  }

  syncTemplateJsonStatusPill();
}

function updateWorkflowHintEditorState() {
  const editor = document.getElementById("tpl-workflow-hint");
  const raw = normalizeTemplateText(editor.value);
  const lines = raw ? raw.split("\n").length : 0;
  document.getElementById("wf-stats-label").textContent = `${lines} 行 · ${raw.length} 字`;

  const repoExists = Boolean(entryTemplateState && entryTemplateState.repo_exists);
  const customExists = Boolean(entryTemplateState && entryTemplateState.custom_workflow_hint_exists);
  const editing = Boolean(repoExists && workflowHintEditing);
  const dirty = editing && isWorkflowHintDirty();
  const nonEmpty = raw.trim().length > 0;

  // 与模板编辑器保持一致的只读/编辑状态隔离，避免误操作
  editor.readOnly = !editing;
  editor.classList.toggle("editing", editing);

  const modePill = document.getElementById("wf-mode-pill");
  if (editing) {
    modePill.textContent = "编辑中";
    modePill.className = "pill";
  } else {
    modePill.textContent = "只读预览";
    modePill.className = "pill muted";
  }

  document.getElementById("wf-dirty-pill").style.display = dirty ? "inline-flex" : "none";

  const editBtn = document.getElementById("btn-wf-edit");
  const openDirBtn = document.getElementById("btn-wf-open-dir");
  const resetBtn = document.getElementById("btn-wf-reset");
  const reloadBtn = document.getElementById("btn-wf-reload");
  editBtn.style.display = editing ? "none" : "inline-flex";
  editBtn.disabled = !repoExists;
  openDirBtn.style.display = editing ? "none" : "inline-flex";
  openDirBtn.disabled = !repoExists;
  resetBtn.style.display = editing ? "none" : "inline-flex";
  resetBtn.disabled = !repoExists || !customExists;
  reloadBtn.style.display = editing ? "none" : "inline-flex";

  const cancelBtn = document.getElementById("btn-wf-cancel-edit");
  const saveBtn = document.getElementById("btn-wf-save");
  const discardBtn = document.getElementById("btn-wf-discard");
  cancelBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.disabled = !editing || !nonEmpty || (customExists && !dirty);
  discardBtn.style.display = dirty ? "inline-flex" : "none";

  const statusEl = document.getElementById("wf-status-msg");
  if (!repoExists) {
    statusEl.textContent = "当前未接入有效经验库，仅只读展示系统内置默认写入指引";
  } else if (editing) {
    statusEl.textContent = "编辑中 · 快捷键：Ctrl+S 保存到仓库（支持 Tab 缩进），完成后点击「保存到仓库」或「取消修改」";
  } else {
    statusEl.textContent = workflowHintLastActionMsg || "当前为只读模式，点击「修改指引」后开始编辑";
  }

  syncTemplateJsonStatusPill();
}

function enterEntryTemplateEditMode() {
  if (!entryTemplateState || !entryTemplateState.repo_exists) return;
  const tplCard = document.getElementById("tpl-card-editor");
  if (tplCard && !tplCard.classList.contains("expanded")) {
    tplCard.classList.add("expanded");
  }
  entryTemplateEditing = true;
  entryTemplateLastActionMsg = "";
  document.getElementById("tpl-err-msg").textContent = "";
  updateEntryTemplateEditorState();
  const editor = document.getElementById("tpl-editor");
  editor.focus();
  showToast("已进入模板编辑模式，修改完成后请点击「保存到仓库」", "ok");
}

function cancelEntryTemplateEditMode() {
  const hadDirty = isEntryTemplateDirty();
  const editor = document.getElementById("tpl-editor");
  editor.value = entryTemplateDiskValue;
  entryTemplateEditing = false;
  document.getElementById("tpl-err-msg").textContent = "";
  updateEntryTemplateEditorState();
  showToast(hadDirty ? "已取消模板未保存更改并退出编辑模式" : "已退出模板编辑模式", "ok");
}

function enterWorkflowHintEditMode() {
  if (!entryTemplateState || !entryTemplateState.repo_exists) return;
  const wfCard = document.getElementById("tpl-card-workflow");
  if (wfCard && !wfCard.classList.contains("expanded")) {
    wfCard.classList.add("expanded");
  }
  workflowHintEditing = true;
  workflowHintLastActionMsg = "";
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
  const editor = document.getElementById("tpl-workflow-hint");
  editor.focus();
  showToast("已进入写入指引编辑模式，修改完成后请点击「保存到仓库」", "ok");
}

function cancelWorkflowHintEditMode() {
  const hadDirty = isWorkflowHintDirty();
  const editor = document.getElementById("tpl-workflow-hint");
  editor.value = workflowHintDiskValue;
  workflowHintEditing = false;
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
  showToast(hadDirty ? "已取消写入指引未保存更改并退出编辑模式" : "已退出写入指引编辑模式", "ok");
}

function renderEntryTemplate(
  data,
  { preserveDraft = false, preserveTemplateDraft = null, preserveWorkflowDraft = null } = {}
) {
  const keepTplDraft = preserveTemplateDraft === null ? preserveDraft : Boolean(preserveTemplateDraft);
  const keepWfDraft = preserveWorkflowDraft === null ? preserveDraft : Boolean(preserveWorkflowDraft);

  const keepTplEditing = Boolean(keepTplDraft && data.repo_exists && entryTemplateState !== null && entryTemplateEditing);
  const keepWfEditing = Boolean(keepWfDraft && data.repo_exists && entryTemplateState !== null && workflowHintEditing);

  entryTemplateState = data;
  entryTemplateDiskValue = normalizeTemplateText(data.template_markdown || "");
  workflowHintDiskValue = normalizeTemplateText(data.workflow_hint || "");

  const editor = document.getElementById("tpl-editor");
  if (!keepTplEditing) {
    entryTemplateEditing = false;
    editor.value = entryTemplateDiskValue;
  }

  const wfEditor = document.getElementById("tpl-workflow-hint");
  if (!keepWfEditing) {
    workflowHintEditing = false;
    wfEditor.value = workflowHintDiskValue;
  }

  const sourcePill = document.getElementById("tpl-source-pill");
  if (data.template_source === "repo-custom") {
    sourcePill.textContent = "仓库自定义";
    sourcePill.className = "pill ok";
    sourcePill.title = "当前使用仓库内 .exphub/entry-template.md 覆盖系统默认模板";
  } else {
    sourcePill.textContent = "内置默认";
    sourcePill.className = "pill muted";
    sourcePill.title = "当前使用 ExpHub 内置中英兼容默认模板";
  }

  const wfSourcePill = document.getElementById("wf-source-pill");
  if (data.workflow_hint_source === "repo-custom") {
    wfSourcePill.textContent = "仓库自定义";
    wfSourcePill.className = "pill ok";
    wfSourcePill.title = "当前使用仓库内 .exphub/workflow-hint.md 覆盖内置写入指引";
  } else {
    wfSourcePill.textContent = "内置默认";
    wfSourcePill.className = "pill muted";
    wfSourcePill.title = "当前使用按目录配置自动生成的系统内置写入指引";
  }

  document.getElementById("tpl-no-repo-callout").style.display = data.repo_exists ? "none" : "flex";

  const pathLabel = document.getElementById("tpl-path-label");
  if (data.custom_template_path) {
    const suffix = data.custom_file_exists ? "" : "（尚未创建，保存后按需生成）";
    pathLabel.textContent = `目标文件：${data.custom_template_path}${suffix}`;
    pathLabel.title = data.custom_template_path;
  } else {
    pathLabel.textContent = "目标文件：未配置经验库路径（仅只读预览内置默认模板）";
    pathLabel.title = "";
  }

  const wfPathLabel = document.getElementById("wf-path-label");
  if (data.custom_workflow_hint_path) {
    const suffix = data.custom_workflow_hint_exists ? "" : "（尚未创建，保存后按需生成）";
    wfPathLabel.textContent = `目标文件：${data.custom_workflow_hint_path}${suffix}`;
    wfPathLabel.title = data.custom_workflow_hint_path;
  } else {
    wfPathLabel.textContent = "目标文件：未配置经验库路径（仅只读预览系统默认写入指引）";
    wfPathLabel.title = "";
  }

  const activeRules = Array.isArray(data.active_rules) ? data.active_rules : [];
  const rulesCountPill = document.getElementById("tpl-rules-count");
  rulesCountPill.textContent = `已启用 ${activeRules.length} 项`;
  rulesCountPill.className = "pill " + (activeRules.length > 0 ? "ok" : "muted");

  const rulesBox = document.getElementById("tpl-active-rules");
  if (!activeRules.length) {
    rulesBox.innerHTML = `<div class="mono" style="color:var(--muted);padding:10px 0;">当前未启用质检检测项；前往「质量体检」按需启用后会自动随模板下发给 Agent。</div>`;
  } else {
    rulesBox.innerHTML = activeRules.map(r => {
      const sev = String(r.severity || "warning");
      const sevCls = sev === "error" ? "err" : (sev === "warning" ? "warn" : "");
      const sevText = sev === "error" ? "错误" : (sev === "warning" ? "警告" : "提示");
      return `
        <div class="template-rule-item" title="${esc(r.rule_id || "")}">
          <span class="pill ${sevCls}" style="font-size:11px;padding:1px 7px;flex-shrink:0;">${sevText}</span>
          <span>${esc(r.description || r.rule_id || "")}</span>
        </div>`;
    }).join("");
  }

  const expRoot = (data.experience_root || "").trim();
  const expDirs = Array.isArray(data.experience_dirs) ? data.experience_dirs.filter(Boolean) : [];
  const placementMeta = document.getElementById("tpl-placement-meta");
  const placementSummary = document.getElementById("tpl-placement-summary");
  if (expRoot) {
    placementMeta.textContent = `当前目录规则：唯一经验目录 ${expRoot}/（一级子目录分类：${data.experience_categories_enabled ? "开启" : "关闭"}）· 写入指引支持自定义并保存至 .exphub/workflow-hint.md`;
    placementSummary.textContent = `${expRoot}/（分类${data.experience_categories_enabled ? "开启" : "关闭"}）`;
  } else if (expDirs.length) {
    placementMeta.textContent = `当前目录规则：辅助经验目录 ${expDirs.join(", ")}（不启用子目录分类）· 写入指引支持自定义并保存至 .exphub/workflow-hint.md`;
    placementSummary.textContent = `辅助目录：${expDirs.join(", ")}`;
  } else {
    placementMeta.textContent = "当前目录规则：未限定固定经验目录（通过分类清单管理）· 写入指引支持自定义并保存至 .exphub/workflow-hint.md";
    placementSummary.textContent = "未限定固定经验目录";
  }
  placementSummary.title = placementMeta.textContent;
  document.getElementById("tpl-json-preview").textContent = JSON.stringify(data.mcp_payload || {}, null, 2);

  updateEntryTemplateEditorState();
  updateWorkflowHintEditorState();
}

async function loadEntryTemplate(notify = false, { preserveDraft = false } = {}) {
  document.getElementById("tpl-err-msg").textContent = "";
  document.getElementById("wf-err-msg").textContent = "";
  try {
    const res = await fetch("/api/entry-template");
    const data = await res.json();
    if (!res.ok) {
      document.getElementById("tpl-err-msg").textContent = data.error || "加载模板失败";
      return;
    }
    renderEntryTemplate(data, { preserveDraft });
    if (notify) {
      showToast("已重新加载磁盘经验条目模板与写入指引", "ok");
    }
  } catch (err) {
    document.getElementById("tpl-err-msg").textContent = "加载模板失败：" + (err && err.message ? err.message : "网络错误");
  }
}

async function saveEntryTemplate() {
  const errEl = document.getElementById("tpl-err-msg");
  errEl.textContent = "";
  if (!entryTemplateState || !entryTemplateState.repo_exists) {
    errEl.textContent = "尚未接入有效本地经验库，无法保存自定义模板。";
    return;
  }
  if (!entryTemplateEditing) {
    showToast("当前为只读模式，请先点击「修改模板」进入编辑态", "warn");
    return;
  }
  const editor = document.getElementById("tpl-editor");
  const content = normalizeTemplateText(editor.value);
  if (!content.trim()) {
    errEl.textContent = "模板正文不能为空；如需使用系统默认模板，请退出编辑后点击「恢复内置默认」。";
    return;
  }
  const btn = document.getElementById("btn-tpl-save");
  btn.disabled = true;
  btn.textContent = "正在保存...";
  try {
    const res = await fetch("/api/entry-template", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ template_markdown: content }),
    });
    const data = await res.json();
    if (!res.ok) {
      errEl.textContent = data.error || "保存失败";
      showToast("保存失败：" + (data.error || "unknown"), "err");
      return;
    }
    entryTemplateEditing = false;
    entryTemplateLastActionMsg = `已保存至 .exphub/entry-template.md（${nowTimeLabel()}），已返回只读模式 · 下一次 Agent 调用立即生效`;
    renderEntryTemplate(data, { preserveTemplateDraft: false, preserveWorkflowDraft: true });
    showToast("经验条目模板已保存并热生效", "ok");
  } finally {
    btn.textContent = "保存到仓库";
    updateEntryTemplateEditorState();
  }
}

async function saveWorkflowHint() {
  const errEl = document.getElementById("wf-err-msg");
  errEl.textContent = "";
  if (!entryTemplateState || !entryTemplateState.repo_exists) {
    errEl.textContent = "尚未接入有效本地经验库，无法保存自定义写入指引。";
    return;
  }
  if (!workflowHintEditing) {
    showToast("当前为只读模式，请先点击「修改指引」进入编辑态", "warn");
    return;
  }
  const editor = document.getElementById("tpl-workflow-hint");
  const content = normalizeTemplateText(editor.value);
  if (!content.trim()) {
    errEl.textContent = "写入指引内容不能为空；如需恢复系统默认指引，请退出编辑后点击「恢复默认指引」。";
    return;
  }
  const btn = document.getElementById("btn-wf-save");
  btn.disabled = true;
  btn.textContent = "正在保存...";
  try {
    const res = await fetch("/api/entry-template/workflow-hint", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workflow_hint: content }),
    });
    const data = await res.json();
    if (!res.ok) {
      errEl.textContent = data.error || "保存失败";
      showToast("保存失败：" + (data.error || "unknown"), "err");
      return;
    }
    workflowHintEditing = false;
    workflowHintLastActionMsg = `已保存至 .exphub/workflow-hint.md（${nowTimeLabel()}），已返回只读模式 · 下一次 Agent 调用立即生效`;
    renderEntryTemplate(data, { preserveTemplateDraft: true, preserveWorkflowDraft: false });
    showToast("写入指引已保存并热生效", "ok");
  } finally {
    btn.textContent = "保存到仓库";
    updateWorkflowHintEditorState();
  }
}

function openBuiltinTemplateModal() {
  if (!entryTemplateState) return;
  document.getElementById("tpl-builtin-content").textContent = entryTemplateState.builtin_template_markdown || "";
  const canApply = Boolean(entryTemplateState.repo_exists && entryTemplateEditing);
  const applyBtn = document.getElementById("btn-tpl-builtin-apply");
  applyBtn.disabled = !canApply;
  applyBtn.title = canApply ? "" : "请先点击「修改模板」进入编辑模式后再填入";
  document.getElementById("tpl-builtin-hint").textContent = canApply
    ? "当前处于编辑模式，可将内置模板填入编辑器（仅填充，点击「保存到仓库」后才会落盘）"
    : "当前为只读模式，仅供对照参考；如需填入编辑，请先关闭弹窗并点击「修改模板」";
  document.getElementById("tpl-builtin-modal").classList.add("open");
}

function closeBuiltinTemplateModal() {
  document.getElementById("tpl-builtin-modal").classList.remove("open");
}

function applyBuiltinTemplateToEditor() {
  if (!entryTemplateState || !entryTemplateState.repo_exists || !entryTemplateEditing) return;
  const editor = document.getElementById("tpl-editor");
  editor.value = normalizeTemplateText(entryTemplateState.builtin_template_markdown || "");
  closeBuiltinTemplateModal();
  document.getElementById("tpl-err-msg").textContent = "";
  updateEntryTemplateEditorState();
  showToast("已将内置默认模板填入编辑器（尚未写入磁盘）", "ok");
}

function openBuiltinWorkflowHintModal() {
  if (!entryTemplateState) return;
  document.getElementById("wf-builtin-content").textContent = entryTemplateState.builtin_workflow_hint || "";
  const canApply = Boolean(entryTemplateState.repo_exists && workflowHintEditing);
  const applyBtn = document.getElementById("btn-wf-builtin-apply");
  applyBtn.disabled = !canApply;
  applyBtn.title = canApply ? "" : "请先点击「修改指引」进入编辑模式后再填入";
  document.getElementById("wf-builtin-hint").textContent = canApply
    ? "当前处于编辑模式，可将系统默认指引填入编辑器（仅填充，点击「保存到仓库」后才会落盘）"
    : "当前为只读模式，仅供对照参考；如需填入编辑，请先关闭弹窗并点击「修改指引」";
  document.getElementById("wf-builtin-modal").classList.add("open");
}

function closeBuiltinWorkflowHintModal() {
  document.getElementById("wf-builtin-modal").classList.remove("open");
}

function applyBuiltinWorkflowHintToEditor() {
  if (!entryTemplateState || !entryTemplateState.repo_exists || !workflowHintEditing) return;
  const editor = document.getElementById("tpl-workflow-hint");
  editor.value = normalizeTemplateText(entryTemplateState.builtin_workflow_hint || "");
  closeBuiltinWorkflowHintModal();
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
  showToast("已将系统内置默认指引填入编辑器（尚未写入磁盘）", "ok");
}

function openResetEntryTemplateModal() {
  if (!entryTemplateState || !entryTemplateState.custom_file_exists || entryTemplateEditing) return;
  document.getElementById("tpl-reset-err").textContent = "";
  document.getElementById("tpl-reset-path-preview").textContent = entryTemplateState.custom_template_path || ".exphub/entry-template.md";
  document.getElementById("tpl-reset-modal").classList.add("open");
}

function closeResetEntryTemplateModal() {
  document.getElementById("tpl-reset-modal").classList.remove("open");
}

async function confirmResetEntryTemplate() {
  const errEl = document.getElementById("tpl-reset-err");
  const btn = document.getElementById("btn-tpl-reset-confirm");
  errEl.textContent = "";
  btn.disabled = true;
  btn.textContent = "正在恢复...";
  try {
    const res = await fetch("/api/entry-template/reset", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      errEl.textContent = data.error || "恢复失败";
      return;
    }
    closeResetEntryTemplateModal();
    entryTemplateEditing = false;
    entryTemplateLastActionMsg = `已恢复系统内置默认模板（${nowTimeLabel()}），当前为只读模式`;
    renderEntryTemplate(data, { preserveTemplateDraft: false, preserveWorkflowDraft: true });
    showToast("已删除自定义文件并恢复系统内置默认模板", "ok");
  } finally {
    btn.disabled = false;
    btn.textContent = "确认恢复默认";
  }
}

function openResetWorkflowHintModal() {
  if (!entryTemplateState || !entryTemplateState.custom_workflow_hint_exists || workflowHintEditing) return;
  document.getElementById("wf-reset-err").textContent = "";
  document.getElementById("wf-reset-path-preview").textContent = entryTemplateState.custom_workflow_hint_path || ".exphub/workflow-hint.md";
  document.getElementById("wf-reset-modal").classList.add("open");
}

function closeResetWorkflowHintModal() {
  document.getElementById("wf-reset-modal").classList.remove("open");
}

async function confirmResetWorkflowHint() {
  const errEl = document.getElementById("wf-reset-err");
  const btn = document.getElementById("btn-wf-reset-confirm");
  errEl.textContent = "";
  btn.disabled = true;
  btn.textContent = "正在恢复...";
  try {
    const res = await fetch("/api/entry-template/workflow-hint/reset", { method: "POST" });
    const data = await res.json();
    if (!res.ok) {
      errEl.textContent = data.error || "恢复失败";
      return;
    }
    closeResetWorkflowHintModal();
    workflowHintEditing = false;
    workflowHintLastActionMsg = `已恢复系统内置默认写入指引（${nowTimeLabel()}），当前为只读模式`;
    renderEntryTemplate(data, { preserveTemplateDraft: true, preserveWorkflowDraft: false });
    showToast("已删除自定义写入指引并恢复系统内置默认", "ok");
  } finally {
    btn.disabled = false;
    btn.textContent = "确认恢复默认";
  }
}

function discardEntryTemplateDraft() {
  if (!entryTemplateEditing) return;
  const editor = document.getElementById("tpl-editor");
  editor.value = entryTemplateDiskValue;
  document.getElementById("tpl-err-msg").textContent = "";
  updateEntryTemplateEditorState();
  showToast("已还原模板为当前磁盘内容（保持编辑模式）", "ok");
}

function discardWorkflowHintDraft() {
  if (!workflowHintEditing) return;
  const editor = document.getElementById("tpl-workflow-hint");
  editor.value = workflowHintDiskValue;
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
  showToast("已还原写入指引为当前磁盘内容（保持编辑模式）", "ok");
}

// 切换经验模板页下方的单张联动折叠卡片
function toggleTemplateCard(cardId) {
  const el = document.getElementById(cardId);
  if (el) el.classList.toggle("expanded");
}

async function copyEntryTemplateText() {
  const text = document.getElementById("tpl-editor").value;
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制当前经验条目模板", "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function copyBuiltinTemplateText() {
  const text = (entryTemplateState && entryTemplateState.builtin_template_markdown) || "";
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制系统内置默认模板", "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function copyWorkflowHintText() {
  const text = document.getElementById("tpl-workflow-hint").value;
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制当前写入指引内容", "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function copyBuiltinWorkflowHintText() {
  const text = (entryTemplateState && entryTemplateState.builtin_workflow_hint) || "";
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制系统内置默认写入指引", "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function copyEntryTemplateJson() {
  const text = JSON.stringify((entryTemplateState && entryTemplateState.mcp_payload) || {}, null, 2);
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制 get_entry_template 返回体 JSON", "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}
