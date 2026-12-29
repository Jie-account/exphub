// 经验条目模板与维护指引管理（只读防误改 / 编辑态 / 内置对比 / 恢复默认）

let entryTemplateState = null;
let entryTemplateDiskValue = "";
let entryTemplateEditing = false;
let entryTemplateLastActionMsg = "";

let workflowHintDiskValue = "";
let workflowHintEditing = false;
let workflowHintLastActionMsg = "";

// 草稿仅驻留当前窗口。冲突核对使用编辑起点的版本，刷新不会替换它。
const draftsByRepo = new Map();
const editorBase = { tpl: null, wf: null };
const savingEditor = { tpl: false, wf: false };
let templateLoadId = 0;

function currentTemplateDrafts() {
  const drafts = {};
  if (entryTemplateEditing && isEntryTemplateDirty()) {
    drafts.tpl = { text: document.getElementById("tpl-editor").value, base: editorBase.tpl };
  }
  if (workflowHintEditing && isWorkflowHintDirty()) {
    drafts.wf = {
      text: document.getElementById("tpl-workflow-hint").value,
      mode: document.getElementById("wf-composition").value,
      base: editorBase.wf,
    };
  }
  return drafts;
}

function updateEditorConflict(key, dirty, etag) {
  if (!dirty) editorBase[key] = etag;
  const conflict = dirty && editorBase[key] !== etag;
  const box = document.getElementById(key + "-conflict");
  box.hidden = !conflict;
  if (conflict) {
    const mode = { builtin: "内置默认", replace: "完整覆盖", extend: "组合模式" }[entryTemplateState.workflow_hint_mode];
    box.querySelector("pre").textContent = key === "tpl" ? entryTemplateDiskValue : mode + "\n" + workflowHintDiskValue;
  }
  return conflict;
}

function keepTemplateDraft(key) {
  if (key === "tpl") {
    editorBase.tpl = entryTemplateState.template_etag;
    updateEntryTemplateEditorState();
  } else {
    editorBase.wf = entryTemplateState.workflow_etag;
    updateWorkflowHintEditorState();
  }
  showToast("已保留草稿，点击「保存到仓库」后写入", "ok");
}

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
  return normalizeTemplateText(editor.value) !== workflowHintDiskValue ||
    document.getElementById("wf-composition").value !== savedWorkflowMode();
}

function savedWorkflowMode() {
  return entryTemplateState.workflow_hint_mode === "replace" ? "replace" : "extend";
}

function restoreWorkflowEditor() {
  document.getElementById("tpl-workflow-hint").value = workflowHintDiskValue;
  document.getElementById("wf-composition").value = savedWorkflowMode();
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
  const conflict = updateEditorConflict("tpl", dirty, entryTemplateState?.template_etag);
  cancelBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.disabled = savingEditor.tpl || conflict || !editing || !nonEmpty || (customExists && !dirty);
  discardBtn.style.display = dirty && !conflict ? "inline-flex" : "none";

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

  const composition = document.getElementById("wf-composition");
  composition.disabled = !editing;
  document.getElementById("wf-composition-hint").textContent = composition.value === "extend"
    ? "只填补充规则。通用流程随 ExpHub 更新，保存后在上方查看组合结果。"
    : "只使用下方正文。切换到组合模式前，请移除与通用流程重复的步骤。";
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
  const conflict = updateEditorConflict("wf", dirty, entryTemplateState?.workflow_etag);
  cancelBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.style.display = editing ? "inline-flex" : "none";
  saveBtn.disabled = savingEditor.wf || conflict || !editing || !nonEmpty || (customExists && !dirty);
  discardBtn.style.display = dirty && !conflict ? "inline-flex" : "none";

  const statusEl = document.getElementById("wf-status-msg");
  if (!repoExists) {
    statusEl.textContent = "当前未接入有效经验库，仅只读展示系统内置默认维护指引";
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
  showToast("已进入维护指引编辑模式，修改完成后请点击「保存到仓库」", "ok");
}

function cancelWorkflowHintEditMode() {
  const hadDirty = isWorkflowHintDirty();
  restoreWorkflowEditor();
  workflowHintEditing = false;
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
  showToast(hadDirty ? "已取消维护指引未保存更改并退出编辑模式" : "已退出维护指引编辑模式", "ok");
}

function renderEntryTemplate(data, continuedEdit = null) {
  const sameRepo = entryTemplateState?.repo_path === data.repo_path && entryTemplateState.repo_exists && data.repo_exists;
  let drafts = currentTemplateDrafts();
  // 保存过程中又有输入时，即使恰好改回旧值，也应相对新版本继续编辑。
  if (sameRepo && continuedEdit === "tpl") drafts.tpl = { base: data.template_etag };
  if (sameRepo && continuedEdit === "wf") drafts.wf = { base: data.workflow_etag };
  if (!sameRepo) {
    if (drafts.tpl || drafts.wf) {
      draftsByRepo.set(entryTemplateState.repo_path, drafts);
      showToast("草稿已暂存于当前窗口，切回原仓库即可继续编辑", "warn");
    }
    drafts = data.repo_exists ? draftsByRepo.get(data.repo_path) || {} : {};
    if (data.repo_exists) draftsByRepo.delete(data.repo_path);
    entryTemplateLastActionMsg = workflowHintLastActionMsg = "";
    closeResetEntryTemplateModal();
    closeResetWorkflowHintModal();
    closeBuiltinTemplateModal();
    closeBuiltinWorkflowHintModal();
  }
  entryTemplateEditing = Boolean(drafts.tpl || (sameRepo && entryTemplateEditing));
  workflowHintEditing = Boolean(drafts.wf || (sameRepo && workflowHintEditing));
  editorBase.tpl = drafts.tpl?.base ?? data.template_etag;
  editorBase.wf = drafts.wf?.base ?? data.workflow_etag;
  entryTemplateState = data;
  entryTemplateDiskValue = normalizeTemplateText(data.template_markdown || "");
  workflowHintDiskValue = normalizeTemplateText(data.custom_workflow_hint || "");
  document.getElementById("wf-effective").textContent = data.workflow_hint;

  const editor = document.getElementById("tpl-editor");
  if (!sameRepo || !drafts.tpl) {
    editor.value = drafts.tpl?.text ?? entryTemplateDiskValue;
  }

  if (!drafts.wf) {
    restoreWorkflowEditor();
  } else if (!sameRepo) {
    document.getElementById("tpl-workflow-hint").value = drafts.wf.text;
    document.getElementById("wf-composition").value = drafts.wf.mode;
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
    wfSourcePill.textContent = data.workflow_hint_mode === "extend" ? "组合模式" : "完整覆盖";
    wfSourcePill.className = "pill ok";
    wfSourcePill.title = "当前生效模式由仓库 .exphub/workflow-hint.md 决定";
  } else {
    wfSourcePill.textContent = "内置默认";
    wfSourcePill.className = "pill muted";
    wfSourcePill.title = "当前使用按目录配置自动生成的系统内置维护指引";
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
    wfPathLabel.textContent = "目标文件：未配置经验库路径（仅只读预览系统默认维护指引）";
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
    placementMeta.textContent = `当前目录规则：唯一经验目录 ${expRoot}/（一级子目录分类：${data.experience_categories_enabled ? "开启" : "关闭"}）`;
    placementSummary.textContent = `${expRoot}/（分类${data.experience_categories_enabled ? "开启" : "关闭"}）`;
  } else if (expDirs.length) {
    placementMeta.textContent = `当前目录规则：辅助经验目录 ${expDirs.join(", ")}（不启用子目录分类）`;
    placementSummary.textContent = `辅助目录：${expDirs.join(", ")}`;
  } else {
    placementMeta.textContent = "当前目录规则：未限定固定经验目录（通过分类清单管理）";
    placementSummary.textContent = "未限定固定经验目录";
  }
  placementSummary.title = placementMeta.textContent;
  document.getElementById("tpl-json-preview").textContent = JSON.stringify(data.mcp_payload || {}, null, 2);

  updateEntryTemplateEditorState();
  updateWorkflowHintEditorState();
}

async function loadEntryTemplate(notify = false) {
  const requestId = ++templateLoadId;
  document.getElementById("tpl-err-msg").textContent = "";
  document.getElementById("wf-err-msg").textContent = "";
  try {
    const res = await fetch("/api/entry-template");
    const data = await res.json();
    if (requestId !== templateLoadId) return;
    if (!res.ok) {
      document.getElementById("tpl-err-msg").textContent = data.error || "加载模板失败";
      return;
    }
    renderEntryTemplate(data);
    if (notify) {
      showToast("已重新加载磁盘经验条目模板与维护指引", "ok");
    }
  } catch (err) {
    document.getElementById("tpl-err-msg").textContent = "加载模板失败：" + (err && err.message ? err.message : "网络错误");
  }
}

// 迟到的写入响应不能把当前视图切回旧仓库，也不能覆盖后来取得的快照。
async function postEditorChange(url, etag, payload) {
  const original = entryTemplateState;
  const generation = ++templateLoadId;
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "If-Match": etag },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (original.repo_path !== entryTemplateState.repo_path) return null;
  if (generation !== templateLoadId || entryTemplateState !== original) {
    await loadEntryTemplate();
    return null;
  }
  if (res.status === 412) {
    closeResetEntryTemplateModal();
    closeResetWorkflowHintModal();
    renderEntryTemplate(data.current);
    showToast(data.error, "warn");
    return null;
  }
  return { res, data };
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
  if (btn.disabled) return;
  savingEditor.tpl = true;
  btn.disabled = true;
  btn.textContent = "正在保存...";
  try {
    const result = await postEditorChange("/api/entry-template", editorBase.tpl, { template_markdown: content });
    if (!result) return;
    const { res, data } = result;
    if (!res.ok) {
      errEl.textContent = data.error || "保存失败";
      showToast("保存失败：" + (data.error || "unknown"), "err");
      return;
    }
    if (entryTemplateEditing && normalizeTemplateText(editor.value) !== content) {
      renderEntryTemplate(data, "tpl");
      showToast("模板已保存，后续输入仍保留在草稿中", "ok");
      return;
    }
    entryTemplateEditing = false;
    entryTemplateLastActionMsg = `已保存至 .exphub/entry-template.md（${nowTimeLabel()}），已返回只读模式 · 下一次 Agent 调用立即生效`;
    renderEntryTemplate(data);
    showToast("经验条目模板已保存并热生效", "ok");
  } finally {
    savingEditor.tpl = false;
    btn.textContent = "保存到仓库";
    updateEntryTemplateEditorState();
  }
}

async function saveWorkflowHint() {
  const errEl = document.getElementById("wf-err-msg");
  errEl.textContent = "";
  if (!entryTemplateState || !entryTemplateState.repo_exists) {
    errEl.textContent = "尚未接入有效本地经验库，无法保存自定义维护指引。";
    return;
  }
  if (!workflowHintEditing) {
    showToast("当前为只读模式，请先点击「修改指引」进入编辑态", "warn");
    return;
  }
  const editor = document.getElementById("tpl-workflow-hint");
  const content = normalizeTemplateText(editor.value);
  if (!content.trim()) {
    errEl.textContent = "维护指引内容不能为空；如需恢复系统默认指引，请退出编辑后点击「恢复默认指引」。";
    return;
  }
  const btn = document.getElementById("btn-wf-save");
  if (btn.disabled) return;
  const mode = document.getElementById("wf-composition").value;
  savingEditor.wf = true;
  btn.disabled = true;
  btn.textContent = "正在保存...";
  try {
    const result = await postEditorChange("/api/entry-template/workflow-hint", editorBase.wf, {
      workflow_hint: content, workflow_hint_mode: mode,
    });
    if (!result) return;
    const { res, data } = result;
    if (!res.ok) {
      errEl.textContent = data.error || "保存失败";
      showToast("保存失败：" + (data.error || "unknown"), "err");
      return;
    }
    if (workflowHintEditing && (normalizeTemplateText(editor.value) !== content ||
        document.getElementById("wf-composition").value !== mode)) {
      renderEntryTemplate(data, "wf");
      showToast("维护指引已保存，后续输入仍保留在草稿中", "ok");
      return;
    }
    workflowHintEditing = false;
    workflowHintLastActionMsg = `已保存至 .exphub/workflow-hint.md（${nowTimeLabel()}），已返回只读模式 · 下一次 Agent 调用立即生效`;
    renderEntryTemplate(data);
    showToast("维护指引已保存并热生效", "ok");
  } finally {
    savingEditor.wf = false;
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
  const canApply = workflowHintEditing && document.getElementById("wf-composition").value === "replace";
  const applyBtn = document.getElementById("btn-wf-builtin-apply");
  applyBtn.disabled = !canApply;
  applyBtn.title = canApply ? "" : "仅在编辑完整覆盖模式时可填入通用流程";
  document.getElementById("wf-builtin-hint").textContent = canApply
    ? "填入后会替换编辑框中的内容，点击「保存到仓库」后生效。"
    : "组合模式会自动包含以下步骤，只需在编辑框中填写个性化规则。";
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
  document.getElementById("btn-tpl-reset-confirm").dataset.etag = entryTemplateState.template_etag;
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
    const result = await postEditorChange("/api/entry-template/reset", btn.dataset.etag);
    if (!result) return;
    const { res, data } = result;
    if (!res.ok) {
      errEl.textContent = data.error || "恢复失败";
      return;
    }
    closeResetEntryTemplateModal();
    entryTemplateEditing = false;
    entryTemplateLastActionMsg = `已恢复系统内置默认模板（${nowTimeLabel()}），当前为只读模式`;
    renderEntryTemplate(data);
    showToast("已删除自定义文件并恢复系统内置默认模板", "ok");
  } finally {
    btn.disabled = false;
    btn.textContent = "确认恢复默认";
  }
}

function openResetWorkflowHintModal() {
  if (!entryTemplateState || !entryTemplateState.custom_workflow_hint_exists || workflowHintEditing) return;
  document.getElementById("btn-wf-reset-confirm").dataset.etag = entryTemplateState.workflow_etag;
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
    const result = await postEditorChange("/api/entry-template/workflow-hint/reset", btn.dataset.etag);
    if (!result) return;
    const { res, data } = result;
    if (!res.ok) {
      errEl.textContent = data.error || "恢复失败";
      return;
    }
    closeResetWorkflowHintModal();
    workflowHintEditing = false;
    workflowHintLastActionMsg = `已恢复系统内置默认维护指引（${nowTimeLabel()}），当前为只读模式`;
    renderEntryTemplate(data);
    showToast("已删除自定义维护指引并恢复系统内置默认", "ok");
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
  restoreWorkflowEditor();
  document.getElementById("wf-err-msg").textContent = "";
  updateWorkflowHintEditorState();
  showToast("已还原维护指引为当前磁盘内容（保持编辑模式）", "ok");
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
  const text = entryTemplateState.workflow_hint;
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制当前生效指引", "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function copyBuiltinWorkflowHintText() {
  const text = (entryTemplateState && entryTemplateState.builtin_workflow_hint) || "";
  try {
    await navigator.clipboard.writeText(text);
    showToast("已复制系统内置默认维护指引", "ok");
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
