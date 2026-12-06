// 质量体检结果分组、统一检查方式规则管理与文件定位

const LINT_SEVERITY_ORDER = ["error", "warning", "info"];
const LINT_SEVERITY_META = {
  error:   { label: "错误", badge: "ERROR",   pillClass: "err" },
  warning: { label: "警告", badge: "WARNING", pillClass: "warn" },
  info:    { label: "提示", badge: "INFO",    pillClass: "" },
};
const lintExpandedLevels = {};

function getLintSeverityGroups() {
  const bySev = {};
  lastLintFindings.forEach((f, idx) => {
    const sev = String(f.severity || "info").toLowerCase();
    if (!bySev[sev]) bySev[sev] = [];
    bySev[sev].push({ finding: f, idx });
  });
  const orderedKeys = [
    ...LINT_SEVERITY_ORDER.filter(k => bySev[k] && bySev[k].length > 0),
    ...Object.keys(bySev).filter(k => !LINT_SEVERITY_ORDER.includes(k) && bySev[k].length > 0),
  ];
  return orderedKeys.map(sev => ({
    severity: sev,
    meta: LINT_SEVERITY_META[sev] || { label: sev, badge: sev.toUpperCase(), pillClass: "muted" },
    items: bySev[sev],
  }));
}

function toggleLintSeverityGroup(severity) {
  lintExpandedLevels[severity] = !Boolean(lintExpandedLevels[severity]);
  renderLintFindingsTable();
}

function toggleAllLintSeverityGroups(expand) {
  getLintSeverityGroups().forEach(g => {
    lintExpandedLevels[g.severity] = expand;
  });
  renderLintFindingsTable();
}

async function copySeverityFindingsForAgent(severity) {
  const subset = lastLintFindings.filter(f => String(f.severity || "info").toLowerCase() === severity);
  if (!subset.length) return;
  const meta = LINT_SEVERITY_META[severity] || { label: severity };
  const text = buildAgentPromptForFindings(subset);
  try {
    await navigator.clipboard.writeText(text);
    showToast(`已复制「${meta.label}」级别共 ${subset.length} 项问题的修复提示词`, "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

function renderLintFindingsTable() {
  const container = document.getElementById("lint-findings");
  if (!lastLintFindings.length) {
    if (lastLintActiveRuleCount === 0) {
      container.innerHTML = `<div class="mono" style="color:var(--muted)">当前未启用任何检测项，请在下方「检测项管理」中按需开启所需规则。</div>`;
    } else {
      container.innerHTML = `<div class="mono" style="color:var(--green)">全部已启用的检测项均已通过，当前无问题！</div>`;
    }
    return;
  }

  const groups = getLintSeverityGroups();
  const allExpanded = groups.every(g => Boolean(lintExpandedLevels[g.severity]));

  const rowsHtml = groups.map(g => {
    const expanded = Boolean(lintExpandedLevels[g.severity]);
    const ruleCounts = {};
    g.items.forEach(({ finding }) => {
      ruleCounts[finding.rule_id] = (ruleCounts[finding.rule_id] || 0) + 1;
    });
    const ruleSummary = Object.entries(ruleCounts)
      .map(([rid, cnt]) => `${rid}(${cnt})`)
      .join(" · ");

    const headerRow = `
      <tr class="group-row ${expanded ? "expanded" : ""}" onclick="toggleLintSeverityGroup('${jsAttr(g.severity)}')">
        <td colspan="5">
          <div class="group-row-main">
            <div class="group-row-left">
              <span class="fold-caret">▸</span>
              <span class="pill ${g.meta.pillClass}">${esc(g.meta.badge)}</span>
              <span>${esc(g.meta.label)}</span>
              <span class="mono" style="color:var(--muted);">${g.items.length} 项</span>
              <span class="mono" style="color:var(--muted);font-size:11px;font-weight:400;">检测项：${esc(ruleSummary)}</span>
            </div>
            <div class="group-row-right">
              <button class="btn secondary" style="padding:3px 9px;font-size:12px;"
                      onclick="event.stopPropagation(); copySeverityFindingsForAgent('${jsAttr(g.severity)}')">复制本级修复提示词</button>
              <span class="mono" style="color:var(--muted);font-size:11px;">${expanded ? "点击折叠" : "点击展开"}</span>
            </div>
          </div>
        </td>
      </tr>`;

    if (!expanded) return headerRow;

    const childRows = g.items.map(({ finding: f, idx }) => `
      <tr class="group-child">
        <td><span class="pill ${g.meta.pillClass}">${esc(g.meta.badge)}</span></td>
        <td class="mono" style="font-size:11px;">${esc(f.rule_id)}</td>
        <td><a class="clickable mono" onclick="openDoc('${jsAttr(f.doc_id)}')">${esc(f.doc_id)}</a></td>
        <td>
          <div>${esc(f.message)}</div>
          ${f.detail ? `<div class="mono" style="color:var(--muted);margin-top:2px;">${esc(f.detail)}</div>` : ""}
          ${f.suggestion ? `<div style="color:var(--accent);font-size:12px;margin-top:4px;">建议：${esc(f.suggestion)}</div>` : ""}
        </td>
        <td style="white-space:nowrap;">
          <button class="btn secondary" style="padding:4px 9px;font-size:12px;" onclick="revealFile('${jsAttr(f.doc_id)}')">定位文件</button>
          <button class="btn secondary" style="padding:4px 9px;font-size:12px;margin-left:4px;" onclick="copyFindingForAgent(${idx})">复制修复提示词</button>
        </td>
      </tr>`).join("");

    return headerRow + childRows;
  }).join("");

  container.innerHTML =
    `<div class="group-meta-bar">` +
    `<span class="mono" style="color:var(--muted);font-size:11px;">按严重级别分组折叠展示（共 ${groups.length} 个级别，点击行展开明细）</span>` +
    `<button class="group-toggle-link" onclick="toggleAllLintSeverityGroups(${!allExpanded})">${allExpanded ? "全部折叠" : "全部展开"}</button>` +
    `</div>` +
    `<table><thead><tr><th style="width:92px;">级别</th><th style="width:185px;">检测项</th><th>文档</th><th>当前问题与修复建议</th><th style="width:190px;">操作</th></tr></thead><tbody>` +
    rowsHtml +
    `</tbody></table>`;
}

function renderLintAndRules(lint, rules) {
  lastLintFindings = lint.findings || [];
  const activeCnt = Number(lint.active_rule_count ?? rules.active_rule_count ?? 0);
  const totalCnt = Number(lint.total_rule_count ?? rules.total_rule_count ?? (rules.rules || []).length);
  lastLintActiveRuleCount = activeCnt;
  const ts = nowTimeLabel();
  let pillClass = "ok";
  let pillText = "体检通过";
  if (activeCnt === 0) {
    pillClass = "muted";
    pillText = "质检未启用";
  } else if (lint.error_count > 0) {
    pillClass = "err";
    pillText = "存在错误";
  } else if (lint.warning_count > 0) {
    pillClass = "warn";
    pillText = "存在警告";
  } else if (lint.info_count > 0) {
    pillClass = "";
    pillText = "存在提示";
  }
  const summaryDetail = activeCnt === 0
    ? `共扫描 ${lint.total_documents_checked} 篇文档 · 当前 0 / ${totalCnt} 条检测项生效 · ${lint.latency_ms} ms`
    : `共检查 ${lint.total_documents_checked} 篇文档 · 已启用 ${activeCnt} / ${totalCnt} 项 · ${lint.error_count} 错误 · ${lint.warning_count} 警告 · ${lint.info_count} 提示 · ${lint.latency_ms} ms · 上次体检 ${ts}`;
  document.getElementById("lint-summary").innerHTML =
    `<span class="pill ${pillClass}">${pillText}</span> ` +
    `<span class="mono" style="color:var(--muted);margin-left:6px;">${summaryDetail}</span>`;

  document.getElementById("copy-all-lint-btn").style.display = lastLintFindings.length > 0 ? "inline-block" : "none";

  renderLintFindingsTable();

  const activePill = document.getElementById("lint-active-count-pill");
  activePill.textContent = `已启用 ${activeCnt} / ${totalCnt} 项`;
  activePill.className = "pill " + (activeCnt > 0 ? "ok" : "muted");

  const DECLARATIVE_LINT_KINDS = new Set([
    "forbidden_regex",
    "required_regex",
    "required_section",
    "required_field",
  ]);
  const LINT_KIND_LABELS = {
    forbidden_regex: "禁止匹配正则",
    required_regex: "必须匹配正则",
    required_section: "必须包含章节标题",
    required_field: "必须有解析字段",
    broken_internal_link: "仓库内断链检查",
    canonical_root_structure: "唯一目录结构检查",
    stale_classification_entries: "失效分类清单检查",
    lexical_duplicate: "词法查重",
    semantic_duplicate: "语义查重",
    broken_external_path: "外部本机路径检查",
    orphan_experience: "索引覆盖检查",
    missing_verification_status: "验证状态标注检查",
    unclassified_documents: "待分类文档检查",
  };

  lastLintRulesData = rules;
  document.getElementById("lint-storage-hint").textContent =
    "所有检测项默认关闭，支持启停、编辑、删除与新建；改动直接保存至项目级配置 .exphub/repo.toml 并自动热同步至 MCP。";

  const ruleList = rules.rules || [];
  document.getElementById("rules-table").innerHTML = ruleList.length
    ? `<table><thead><tr><th style="width:62px;">状态</th><th style="width:225px;">检测项 ID</th><th style="width:105px;">级别</th><th>说明</th><th style="width:128px;">操作</th></tr></thead><tbody>` +
      ruleList.map(r => {
        const rKind = r.kind || r.custom_kind || "";
        const kindLabel = LINT_KIND_LABELS[rKind] || rKind;
        const metaParts = [];
        if (kindLabel) metaParts.push(`检查方式：${kindLabel}`);
        if (DECLARATIVE_LINT_KINDS.has(rKind)) {
          const pat = r.pattern || r.custom_pattern || "";
          const app = (r.applies_to && r.applies_to.length ? r.applies_to : (r.custom_applies_to || [])).join(", ");
          if (pat) metaParts.push(`模式/字段：${pat}`);
          if (app) metaParts.push(`范围：${app}`);
        } else if (r.has_threshold && r.threshold !== null && r.threshold !== undefined) {
          metaParts.push(`相似度阈值：${r.threshold}`);
        }
        const extraHint = metaParts.length
          ? `<div class="mono" style="color:var(--muted);font-size:11px;margin-top:2px;">${esc(metaParts.join(" · "))}</div>`
          : "";
        return `
          <tr>
            <td>
              <span class="pill ${r.enabled ? 'ok' : 'muted'}" style="cursor:pointer;"
                    title="点击切换启停并保存至 .exphub/repo.toml"
                    onclick="updateLintRule('${jsAttr(r.rule_id)}', ${!r.enabled}, null)">
                ${r.enabled ? 'ON' : 'OFF'}
              </span>
            </td>
            <td>
              <span class="mono">${esc(r.rule_id)}</span>
            </td>
            <td>
              <select class="inline-select" onchange="updateLintRule('${jsAttr(r.rule_id)}', null, this.value)">
                <option value="error" ${r.severity === 'error' ? 'selected' : ''}>error</option>
                <option value="warning" ${r.severity === 'warning' ? 'selected' : ''}>warning</option>
                <option value="info" ${r.severity === 'info' ? 'selected' : ''}>info</option>
              </select>
            </td>
            <td>
              <div>${esc(r.description || r.custom_message || "")}</div>
              ${extraHint}
            </td>
            <td style="white-space:nowrap;">
              <button class="btn secondary" style="padding:3px 9px;font-size:12px;" onclick="openLintRuleModal('${jsAttr(r.rule_id)}')">编辑</button>
              <button class="btn secondary" style="padding:3px 9px;font-size:12px;margin-left:4px;color:var(--red);" onclick="deleteLintRule('${jsAttr(r.rule_id)}')">删除</button>
            </td>
          </tr>`;
      }).join("") + `</tbody></table>`
    : `<div class="mono" style="color:var(--muted);padding:10px 0;">当前列表暂无检测项，可点击右上角「+ 新建检测项」添加。</div>`;
}

const UNIFIED_DECLARATIVE_KINDS = [
  { kind: "forbidden_regex", label: "禁止匹配正则 (forbidden_regex)" },
  { kind: "required_regex", label: "必须匹配正则 (required_regex)" },
  { kind: "required_section", label: "必须包含章节标题 (required_section)" },
  { kind: "required_field", label: "必须有解析字段 (required_field)" },
];
const UNIFIED_ENGINE_LABELS = {
  broken_internal_link: "仓库内断链检查",
  canonical_root_structure: "唯一目录结构检查",
  stale_classification_entries: "失效分类清单检查",
  lexical_duplicate: "词法查重",
  semantic_duplicate: "语义查重",
  broken_external_path: "外部本机路径检查",
  orphan_experience: "索引覆盖检查",
  missing_verification_status: "验证状态标注检查",
  unclassified_documents: "待分类文档检查",
};

let lastLintRulesData = null;
let editingLintRule = null;
let lastAutoFilledEngineId = "";

function isDeclarativeRuleKind(kind) {
  return UNIFIED_DECLARATIVE_KINDS.some(k => k.kind === kind);
}

function findEngineKindMeta(kind) {
  const list = (lastLintRulesData && lastLintRulesData.engine_kinds) || [];
  return list.find(item => item.kind === kind) || null;
}

function syncLintRuleKindFields(autoFillDefaults) {
  const kind = document.getElementById("lr-input-kind").value;
  const isCreate = !editingLintRule;
  const idInput = document.getElementById("lr-input-id");
  const declFields = document.getElementById("lr-declarative-fields");
  const thresholdRow = document.getElementById("lr-threshold-row");
  const engineNote = document.getElementById("lr-engine-note");

  if (isDeclarativeRuleKind(kind)) {
    declFields.style.display = "flex";
    thresholdRow.style.display = "none";
    engineNote.style.display = "none";
    if (isCreate) {
      idInput.readOnly = false;
      if (lastAutoFilledEngineId && idInput.value === lastAutoFilledEngineId) {
        idInput.value = "";
        document.getElementById("lr-input-desc").value = "";
      }
      lastAutoFilledEngineId = "";
    }
    return;
  }

  declFields.style.display = "none";
  const meta = findEngineKindMeta(kind);
  const hasThresh = meta ? Boolean(meta.has_threshold) : Boolean(editingLintRule && editingLintRule.has_threshold);
  thresholdRow.style.display = hasThresh ? "flex" : "none";
  engineNote.style.display = hasThresh ? "none" : "block";

  if (isCreate && meta && autoFillDefaults) {
    idInput.value = meta.rule_id;
    idInput.readOnly = true;
    lastAutoFilledEngineId = meta.rule_id;
    document.getElementById("lr-input-severity").value = meta.default_severity || "warning";
    document.getElementById("lr-input-desc").value = meta.description || "";
    if (hasThresh && meta.default_threshold != null) {
      document.getElementById("lr-input-threshold").value = String(meta.default_threshold);
    }
  }
}

function openLintRuleModal(ruleId) {
  const rules = (lastLintRulesData && lastLintRulesData.rules) || [];
  const existing = ruleId ? rules.find(r => r.rule_id === ruleId) : null;
  editingLintRule = existing || null;
  lastAutoFilledEngineId = "";
  const isCreate = !existing;

  document.getElementById("lr-modal-title").textContent = isCreate
    ? "新建检测项"
    : `编辑检测项 · ${existing.rule_id}`;
  document.getElementById("lr-input-id").value = existing ? existing.rule_id : "";
  document.getElementById("lr-input-id").readOnly = !isCreate;
  document.getElementById("lr-input-severity").value = existing ? existing.severity : "warning";
  document.getElementById("lr-modal-err").textContent = "";

  const kindSelect = document.getElementById("lr-input-kind");
  const engineKinds = (lastLintRulesData && lastLintRulesData.engine_kinds) || [];

  if (isCreate) {
    const declOpts = UNIFIED_DECLARATIVE_KINDS.map(
      k => `<option value="${esc(k.kind)}">${esc(k.label)}</option>`
    ).join("");
    const engOpts = engineKinds.map(ek => {
      const lbl = UNIFIED_ENGINE_LABELS[ek.kind] || ek.kind;
      const suffix = ek.already_present ? "（已在列表中）" : "";
      return `<option value="${esc(ek.kind)}" ${ek.already_present ? "disabled" : ""}>${esc(lbl + suffix)}</option>`;
    }).join("");
    kindSelect.innerHTML =
      `<optgroup label="单文档规则">${declOpts}</optgroup>` +
      (engOpts ? `<optgroup label="跨文档与结构分析">${engOpts}</optgroup>` : "");
    kindSelect.disabled = false;
    kindSelect.value = "forbidden_regex";
    document.getElementById("lr-input-applies").value = "experience";
    document.getElementById("lr-input-pattern").value = "";
    document.getElementById("lr-input-desc").value = "";
    document.getElementById("lr-input-threshold").value = "0.65";
  } else {
    const currentKind = existing.kind || existing.custom_kind || "forbidden_regex";
    if (isDeclarativeRuleKind(currentKind)) {
      kindSelect.innerHTML = UNIFIED_DECLARATIVE_KINDS.map(
        k => `<option value="${esc(k.kind)}">${esc(k.label)}</option>`
      ).join("");
      kindSelect.disabled = false;
      kindSelect.value = currentKind;
    } else {
      const lbl = UNIFIED_ENGINE_LABELS[currentKind] || currentKind;
      kindSelect.innerHTML = `<option value="${esc(currentKind)}">${esc(lbl)}</option>`;
      kindSelect.disabled = true;
      kindSelect.value = currentKind;
    }
    const appliesArr = existing.applies_to && existing.applies_to.length
      ? existing.applies_to
      : (existing.custom_applies_to || ["experience"]);
    document.getElementById("lr-input-applies").value = appliesArr.join(", ");
    document.getElementById("lr-input-pattern").value = existing.pattern || existing.custom_pattern || "";
    document.getElementById("lr-input-desc").value = existing.description || existing.custom_message || "";
    if (existing.has_threshold && existing.threshold != null) {
      document.getElementById("lr-input-threshold").value = String(existing.threshold);
    }
  }

  syncLintRuleKindFields(false);
  document.getElementById("lint-rule-modal").classList.add("open");
}

document.getElementById("lr-input-kind").addEventListener("change", () => syncLintRuleKindFields(true));

function closeLintRuleModal() {
  document.getElementById("lint-rule-modal").classList.remove("open");
}

async function saveLintRuleModal() {
  const errEl = document.getElementById("lr-modal-err");
  errEl.textContent = "";
  const kind = document.getElementById("lr-input-kind").value;
  const payload = {
    id: document.getElementById("lr-input-id").value.trim(),
    kind,
    severity: document.getElementById("lr-input-severity").value,
    enabled: editingLintRule ? Boolean(editingLintRule.enabled) : true,
    description: document.getElementById("lr-input-desc").value.trim(),
  };
  if (isDeclarativeRuleKind(kind)) {
    payload.applies_to = document.getElementById("lr-input-applies").value.trim();
    payload.pattern = document.getElementById("lr-input-pattern").value.trim();
  } else {
    const meta = findEngineKindMeta(kind);
    const hasThresh = meta ? Boolean(meta.has_threshold) : Boolean(editingLintRule && editingLintRule.has_threshold);
    if (hasThresh) {
      const rawT = parseFloat(document.getElementById("lr-input-threshold").value);
      if (!Number.isNaN(rawT)) payload.threshold = rawT;
    }
  }

  const res = await fetch("/api/rules/save", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    errEl.textContent = data.error || "保存失败";
    return;
  }
  closeLintRuleModal();
  renderLintAndRules(data.lint, data.rules);
  document.getElementById("lint-toast").textContent = `已保存检测项 ${data.rule_id || payload.id} 至 .exphub/repo.toml`;
  loadOverview();
}

async function deleteLintRule(ruleId) {
  if (!confirm(`确认删除检测项 "${ruleId}" 吗？\n（删除后可随时通过「+ 新建检测项」重新添加）`)) return;
  const res = await fetch("/api/rules?id=" + encodeURIComponent(ruleId), { method: "DELETE" });
  const data = await res.json();
  if (!res.ok) {
    showToast("删除失败：" + (data.error || "unknown"), "err");
    return;
  }
  renderLintAndRules(data.lint, data.rules);
  document.getElementById("lint-toast").textContent = `已删除检测项 ${ruleId} 并更新 .exphub/repo.toml`;
  loadOverview();
}

async function loadLintAndRules(reindexFirst, notifyToast = false) {
  const [lintRes, rulesRes] = await Promise.all([
    fetch("/api/lint?reindex=" + (reindexFirst ? "true" : "false")),
    fetch("/api/rules"),
  ]);
  const lint = await lintRes.json();
  const rules = await rulesRes.json();
  renderLintAndRules(lint, rules);
  if (notifyToast) {
    const activeCnt = Number(lint.active_rule_count ?? 0);
    if (activeCnt === 0) {
      showToast(`索引已刷新（${nowTimeLabel()}）· 当前未启用任何检测项（0/${lint.total_rule_count || 8}），可在下方按需开启`, "warn");
    } else {
      const parts = [];
      if (lint.error_count > 0) parts.push(`${lint.error_count} 项错误`);
      if (lint.warning_count > 0) parts.push(`${lint.warning_count} 项警告`);
      if (lint.info_count > 0) parts.push(`${lint.info_count} 项提示`);
      const statusText = parts.length
        ? `当前存在 ${parts.join("、")}`
        : "当前无问题（0 错误 · 0 警告）";
      const toastKind = lint.error_count > 0 ? "err" : (lint.warning_count > 0 ? "warn" : "ok");
      showToast(`体检完成（${nowTimeLabel()}）· 共检查 ${lint.total_documents_checked} 篇，${statusText} · ${lint.latency_ms} ms`, toastKind);
    }
    loadOverview();
  }
}

async function revealFile(docId) {
  const res = await fetch("/api/reveal-file", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ doc_id: docId }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast("无法定位文件：" + (data.error || "unknown"), "err");
    return;
  }
  const name = docId.split("/").pop() || docId;
  showToast(`已在文件资源管理器中定位：${name}`, "ok");
}

function buildAgentPromptForFindings(findings) {
  const items = findings.map((f, i) => [
    `${i + 1}. [${f.severity.toUpperCase()} / ${f.rule_id}] 文档：\`${f.doc_id}\``,
    `   - 问题：${f.message}${f.detail ? `（${f.detail}）` : ""}`,
    f.suggestion ? `   - 建议：${f.suggestion}` : "",
  ].filter(Boolean).join("\n")).join("\n");
  return `请协助修复 ExpHub 经验库体检当前存在的以下问题，修改完成后调用 \`lint_experience_base\` 复检确认通过：\n\n${items}`;
}

async function copyFindingForAgent(idx) {
  const finding = lastLintFindings[idx];
  if (!finding) return;
  const text = buildAgentPromptForFindings([finding]);
  try {
    await navigator.clipboard.writeText(text);
    showToast(`已复制「${finding.doc_id}」的修复提示词`, "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function copyAllFindingsForAgent() {
  if (!lastLintFindings.length) return;
  const text = buildAgentPromptForFindings(lastLintFindings);
  try {
    await navigator.clipboard.writeText(text);
    showToast(`已复制全部 ${lastLintFindings.length} 项问题的修复提示词`, "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}

async function updateLintRule(ruleId, enabled, severity) {
  const body = { rule_id: ruleId };
  if (enabled !== null) body.enabled = enabled;
  if (severity !== null) body.severity = severity;
  const res = await fetch("/api/rules/update", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("lint-toast").textContent = "更新失败：" + (data.error || "unknown");
    return;
  }
  renderLintAndRules(data.lint, data.rules);
  const targetName = data.rules && data.rules.repo_config_active ? ".exphub/repo.toml" : "config.toml";
  document.getElementById("lint-toast").textContent = `已更新检测项 ${ruleId} 并保存至 ${targetName}（MCP 自动热生效）`;
  loadOverview();
}

document.getElementById("relint-btn").addEventListener("click", () => loadLintAndRules(true, true));
document.getElementById("copy-all-lint-btn").addEventListener("click", copyAllFindingsForAgent);

// Knowledge Graph
