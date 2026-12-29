// 忽略规则管理。两个入口共用只读预览，应用时仅提交预览过的规则。
const ignoreTypes = {
  ignored_dir_paths: ["目录路径", "docs/archive/", "仅匹配指定目录及其所有子目录。"],
  ignored_files: ["文件路径", "资料/临时记录.md", "仅匹配指定的 Markdown 文件。"],
  ignored_dirs: ["目录名称", "archive", "匹配仓库内任意层级的同名目录。"],
};
const ignoreDialog = document.getElementById("ignore-dialog");
const ignoreEditor = document.getElementById("ignore-editor");
const ignoreImpact = document.getElementById("ignore-impact");
const ignoreError = document.getElementById("ignore-error");
const ignoreConfirm = document.getElementById("ignore-confirm");
let ignoreDraft = null;

function copyIgnoreRules(config) {
  return Object.fromEntries(Object.keys(ignoreTypes).map(key => [key, [...config[key]]]));
}

function renderScanScope(data) {
  const rows = [];
  const changedRepo = document.getElementById("cfg-repo-path").value.trim() !== data.config.repo_path;
  const enabled = data.repo_exists && !changedRepo;
  for (const [key, [label]] of Object.entries(ignoreTypes)) {
    data.config[key].forEach((path, index) => {
      const builtin = data.default_ignore_rules[key].includes(path);
      rows.push(`<tr>
        <td>${label}</td><td class="mono">${esc(path)}</td>
        <td><span class="pill ${builtin ? "muted" : "ok"}">${builtin ? "默认" : "自定义"}</span></td>
        <td><div class="scope-actions" data-key="${key}" data-index="${index}">
          <button class="btn secondary" data-action="edit">编辑</button>
          <button class="btn secondary" data-action="remove" title="预览移除此规则后将恢复的文档">移除</button>
        </div></td></tr>`);
    });
  }
  document.getElementById("ignore-count").textContent = `· ${rows.length} 条`;
  document.getElementById("ignore-hint").textContent = enabled
    ? "匹配任一规则的 Markdown 文件将跳过扫描和索引。规则随仓库同步，应用后立即生效。"
    : "请先保存有效的经验库路径，再管理该仓库的忽略规则。";
  document.getElementById("ignore-rules").innerHTML = rows.length
    ? `<table><thead><tr><th>类型</th><th>忽略对象</th><th>来源</th><th>操作</th></tr></thead><tbody>${rows.join("")}</tbody></table>`
    : '<div class="kpi-label">暂无忽略规则，当前扫描全部 Markdown 文件。</div>';
  document.querySelectorAll("#scan-scope button").forEach(btn => { btn.disabled = !enabled; });
}

async function requestScope(url, payload, signal) {
  const res = await fetch(url, payload ? {
    signal,
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  } : {});
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "操作失败，请重试。");
  return data;
}

function resetIgnorePreview() {
  ignoreDraft.preview = null;
  ignoreImpact.textContent = "";
  ignoreError.textContent = "";
  ignoreConfirm.disabled = false;
  ignoreConfirm.textContent = "预览影响";
}

function openIgnoreDialog(title, editor, buildRules, autoPreview = true, config = configState.config) {
  const base = { repo_path: config.repo_path, ...copyIgnoreRules(config) };
  ignoreDraft = { buildRules, base, preview: null, saving: false };
  document.getElementById("ignore-title").textContent = title;
  ignoreEditor.innerHTML = editor;
  resetIgnorePreview();
  ignoreDialog.showModal();
  if (autoPreview) previewIgnore();
}

function editIgnoreRule(key = "ignored_dir_paths", index = null) {
  const editing = index !== null;
  const previous = editing ? configState.config[key][index] : "";
  const options = Object.entries(ignoreTypes).map(([k, [name]]) =>
    `<option value="${k}" ${k === key ? "selected" : ""}>${name}</option>`).join("");
  openIgnoreDialog(editing ? "编辑忽略规则" : "添加忽略规则", `
    <div class="scope-fields">
      <label>规则类型<select id="ignore-kind">${options}</select></label>
      <label>忽略对象<input type="text" id="ignore-value" value="${esc(previous)}" autocomplete="off" /></label>
    </div>
    <div id="ignore-kind-help" class="kpi-label"></div>`, () => {
      const rules = copyIgnoreRules(configState.config);
      if (editing) rules[key].splice(index, 1);
      const kind = document.getElementById("ignore-kind").value;
      const value = document.getElementById("ignore-value").value.trim();
      if (!value) throw new Error("请填写要忽略的路径或目录名称。");
      rules[kind].push(value);
      return rules;
    }, false);
  const select = document.getElementById("ignore-kind");
  const input = document.getElementById("ignore-value");
  function updateHelp() {
    const [, example, help] = ignoreTypes[select.value];
    input.placeholder = example;
    document.getElementById("ignore-kind-help").textContent = help + "路径相对于仓库根目录。";
  }
  select.addEventListener("change", updateHelp);
  input.addEventListener("keydown", e => { if (e.key === "Enter" && !e.isComposing) ignoreConfirm.click(); });
  updateHelp();
  input.focus();
}

async function quickIgnore(paths) {
  if (!paths.length) return;
  let data;
  try {
    data = await requestScope("/api/config");
  } catch (error) {
    showToast("读取忽略规则失败，" + error.message, "err");
    return;
  }
  const single = paths.length === 1;
  const choices = [{ key: "ignored_files", value: paths[0], label: "忽略此文件" }];
  if (single) {
    const parts = paths[0].split("/");
    parts.pop();
    while (parts.length) {
      choices.push({
        key: "ignored_dir_paths",
        value: parts.join("/") + "/",
        label: choices.length === 1 ? "忽略所在目录" : "忽略上级目录",
      });
      parts.pop();
    }
  }
  const editor = single ? choices.map((c, i) => `
    <label class="scope-choice">
      <input type="radio" name="ignore-choice" value="${i}" ${i === 0 ? "checked" : ""} />
      <span>${c.label}</span><span class="mono">${esc(c.value)}</span>
    </label>`).join("") : `仅忽略选中的 ${paths.length} 个文件，同名文件保持原状。`;
  openIgnoreDialog(single ? "选择忽略范围" : "批量忽略文件", editor, () => {
    const rules = copyIgnoreRules(data.config);
    if (single) {
      const choice = choices[ignoreEditor.querySelector("input:checked").value];
      rules[choice.key].push(choice.value);
    } else {
      rules.ignored_files.push(...paths);
    }
    return rules;
  }, true, data.config);
}

function scopePaths(label, paths) {
  if (!paths.length) return "";
  const entries = paths.map(path => `<div class="mono">${esc(path)}</div>`);
  const more = entries.length > 5
    ? `<details><summary>展开其余 ${entries.length - 5} 篇</summary>${entries.slice(5).join("")}</details>` : "";
  return `<div class="scope-paths"><strong>${label} ${entries.length} 篇</strong>${entries.slice(0, 5).join("")}${more}</div>`;
}

async function previewIgnore() {
  const draft = ignoreDraft;
  // 切换目录或继续编辑后，较早返回的预览不再适用。
  const request = new AbortController();
  draft.request?.abort();
  draft.request = request;
  resetIgnorePreview();
  ignoreConfirm.disabled = true;
  ignoreImpact.textContent = "正在计算影响范围…";
  try {
    const rules = { ...draft.buildRules(), ignore_base: draft.base };
    const data = await requestScope("/api/ignore/preview", rules, request.signal);
    if (request.signal.aborted || draft !== ignoreDraft) return;
    draft.preview = data;
    ignoreImpact.innerHTML = `
      <div class="scope-stats">
        <span>索引文档 <strong>${data.document_count_before} → ${data.document_count_after}</strong></span>
        <span>待分类 <strong>${data.unclassified_count_before} → ${data.unclassified_count_after}</strong></span>
      </div>
      ${scopePaths("预计排除", data.excluded_paths)}
      ${scopePaths("预计恢复", data.restored_paths)}
      ${data.excluded_count || data.restored_count ? "" : "当前扫描到的文档没有变化。"}`;
    ignoreConfirm.textContent = "应用规则";
  } catch (error) {
    if (request.signal.aborted || draft !== ignoreDraft) return;
    ignoreImpact.textContent = "";
    ignoreError.textContent = error.message;
  } finally {
    if (draft === ignoreDraft && !request.signal.aborted) ignoreConfirm.disabled = false;
  }
}

async function applyIgnore() {
  const draft = ignoreDraft;
  draft.saving = true;
  ignoreError.textContent = "";
  ignoreDialog.querySelectorAll("input, select, button").forEach(el => { el.disabled = true; });
  ignoreConfirm.textContent = "正在应用…";
  try {
    const data = await requestScope("/api/config", { ...draft.preview.rules, ignore_base: draft.base });
    configState = data;
    // 保留设置抽屉内尚未保存的其他表单值。
    renderRepoStatus(data);
    renderScanScope(data);
    ignoreDialog.close();
    classifyCache = null;
    document.getElementById("search-meta").textContent = "";
    document.getElementById("search-results").replaceChildren();
    refreshCurrentView(false);
    showToast(`忽略规则已更新，当前索引 ${data.total_documents} 篇文档`, "ok");
  } catch (error) {
    ignoreError.textContent = "应用失败，" + error.message;
    ignoreConfirm.textContent = "重试应用";
  } finally {
    draft.saving = false;
    ignoreDialog.querySelectorAll("input, select, button").forEach(el => { el.disabled = false; });
  }
}

ignoreEditor.addEventListener("input", e => {
  if (e.target.type === "radio") previewIgnore();
  else {
    ignoreDraft.request?.abort();
    resetIgnorePreview();
  }
});
ignoreConfirm.addEventListener("click", () => ignoreDraft.preview ? applyIgnore() : previewIgnore());
ignoreDialog.addEventListener("cancel", event => { if (ignoreDraft.saving) event.preventDefault(); });
ignoreDialog.addEventListener("close", () => ignoreDraft.request?.abort());
document.getElementById("ignore-close").addEventListener("click", () => ignoreDialog.close());
document.getElementById("ignore-cancel").addEventListener("click", () => ignoreDialog.close());
document.getElementById("ignore-add").addEventListener("click", () => editIgnoreRule());
document.getElementById("ignore-defaults").addEventListener("click", () => {
  const defaults = configState.default_ignore_rules;
  const groups = Object.entries(ignoreTypes)
    .filter(([key]) => defaults[key].length)
    .map(([key, [label]]) => `<div>${label}　<span class="mono">${esc(defaults[key].join("、"))}</span></div>`);
  openIgnoreDialog("恢复默认忽略规则", `清空自定义规则，恢复以下忽略项。${groups.join("")}`,
    () => defaults);
});
document.getElementById("ignore-rules").addEventListener("click", e => {
  const button = e.target.closest("button");
  if (!button) return;
  const { key, index } = button.parentElement.dataset;
  if (button.dataset.action === "edit") return editIgnoreRule(key, Number(index));
  const rules = copyIgnoreRules(configState.config);
  const [value] = rules[key].splice(Number(index), 1);
  openIgnoreDialog("移除忽略规则", `${ignoreTypes[key][0]}　<span class="mono">${esc(value)}</span>
    <div class="kpi-label">仍匹配其他规则的文档会继续被忽略。</div>`, () => rules);
});
document.getElementById("cfg-repo-path").addEventListener("input", () => renderScanScope(configState));
document.getElementById("btn-scan-scope").addEventListener("click", async () => {
  await openSettingsDrawer();
  document.getElementById("scan-scope").scrollIntoView({ block: "start" });
});
document.getElementById("btn-batch-ignore").addEventListener("click", () => quickIgnore([...classifySelectedIds]));
document.getElementById("classify-table-wrap").addEventListener("click", e => {
  const button = e.target.closest("[data-ignore-path]");
  if (button) quickIgnore([button.dataset.ignorePath]);
});
