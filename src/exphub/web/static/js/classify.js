// 文档分类管理、批量打标与失效清单清理

let classifyCache = null;
let classifyKindFilter = "";
let lastClassifyFiltered = [];
const classifySelectedIds = new Set();
const CLASSIFY_KIND_ORDER = ["unclassified", "experience", "template", "meta"];
const classifyExpandedKinds = {
  unclassified: false,
  experience: false,
  template: false,
  meta: false,
};
const classifyExpandedCategories = {};

function formatSourceBadge(source) {
  if (source === "canonical_root") return `<span class="pill" style="background:rgba(52,211,153,0.16);color:var(--green);border-color:rgba(52,211,153,0.35);">唯一目录锁定</span>`;
  if (source === "frontmatter") return `<span class="pill" style="background:rgba(56,189,248,0.16);color:var(--accent);border-color:rgba(56,189,248,0.35);">Frontmatter</span>`;
  if (source === "manifest") return `<span class="pill ok">清单覆盖</span>`;
  if (source === "convention") return `<span class="pill muted">辅助/根约定</span>`;
  return `<span class="pill" style="background:rgba(251,146,60,0.16);color:#fb923c;border-color:rgba(251,146,60,0.4);">待分类</span>`;
}

function isClassifyDocLocked(d) {
  return Boolean(d.locked_by_root) || Boolean(d.frontmatter_kind);
}

function isCategorySubgroupEnabled(kind) {
  if (!classifyCache) return false;
  if (kind === "experience") return Boolean(classifyCache.experience_categories_enabled);
  if (kind === "template") return Boolean(classifyCache.template_categories_enabled);
  return false;
}

function getClassifyKindGroups(docs) {
  const byKind = {};
  docs.forEach(d => {
    const k = d.doc_kind || "unclassified";
    if (!byKind[k]) byKind[k] = [];
    byKind[k].push(d);
  });
  const orderedKeys = [
    ...CLASSIFY_KIND_ORDER.filter(k => byKind[k] && byKind[k].length > 0),
    ...Object.keys(byKind).filter(k => !CLASSIFY_KIND_ORDER.includes(k) && byKind[k].length > 0),
  ];
  return orderedKeys.map(kind => ({ kind, items: byKind[kind] }));
}

function getClassifyCategorySubgroups(kind, items) {
  if (!isCategorySubgroupEnabled(kind)) return null;
  const byCat = {};
  items.forEach(d => {
    const cat = d.category || "root";
    if (!byCat[cat]) byCat[cat] = [];
    byCat[cat].push(d);
  });
  const catNames = Object.keys(byCat);
  // Only nest by category when there are at least 2 distinct categories
  if (catNames.length <= 1) return null;
  catNames.sort((a, b) => {
    if (a === "root" && b !== "root") return 1;
    if (b === "root" && a !== "root") return -1;
    return byCat[b].length - byCat[a].length || a.localeCompare(b, "zh-CN");
  });
  return catNames.map(category => ({
    category,
    key: `${kind}::${category}`,
    items: byCat[category],
  }));
}

function updateClassifyBatchBar() {
  const bar = document.getElementById("classify-batch-bar");
  const count = classifySelectedIds.size;
  if (count > 0) {
    document.getElementById("classify-batch-count").textContent = `已选择 ${count} 篇文档`;
    const hasExpRoot = Boolean(classifyCache && classifyCache.experience_root);
    const hasTplRoot = Boolean(classifyCache && classifyCache.template_root);
    const expBtn = document.getElementById("btn-batch-exp");
    const tplBtn = document.getElementById("btn-batch-tpl");
    const locked = classifyCache.documents.some(d => classifySelectedIds.has(d.doc_id) && isClassifyDocLocked(d));
    document.getElementById("btn-batch-meta").disabled = locked;
    document.getElementById("btn-batch-reset").disabled = locked;
    if (locked) document.getElementById("classify-batch-count").textContent += "（含类型锁定文档，仅可忽略）";
    expBtn.disabled = locked || hasExpRoot;
    expBtn.title = hasExpRoot ? `已配置唯一经验目录「${classifyCache.experience_root}」，请将经验文件移入该目录` : "";
    tplBtn.disabled = locked || hasTplRoot;
    tplBtn.title = hasTplRoot ? `已配置唯一模板目录「${classifyCache.template_root}」，请将模板文件移入该目录` : "";
    bar.style.display = "flex";
  } else {
    bar.style.display = "none";
  }
}

function toggleClassifySelect(docId, checked) {
  if (checked) classifySelectedIds.add(docId);
  else classifySelectedIds.delete(docId);
  renderClassifications();
}

function toggleClassifyKindSelect(kind, checked) {
  lastClassifyFiltered
    .filter(d => (d.doc_kind || "unclassified") === kind)
    .forEach(d => {
      if (checked) classifySelectedIds.add(d.doc_id);
      else classifySelectedIds.delete(d.doc_id);
    });
  renderClassifications();
}

function toggleClassifyCategorySelect(kind, category, checked) {
  lastClassifyFiltered
    .filter(d => (d.doc_kind || "unclassified") === kind && (d.category || "root") === category)
    .forEach(d => {
      if (checked) classifySelectedIds.add(d.doc_id);
      else classifySelectedIds.delete(d.doc_id);
    });
  renderClassifications();
}

function toggleClassifySelectAll(checked) {
  lastClassifyFiltered
    .forEach(d => {
      if (checked) classifySelectedIds.add(d.doc_id);
      else classifySelectedIds.delete(d.doc_id);
    });
  renderClassifications();
}

function toggleClassifyKindGroup(kind) {
  classifyExpandedKinds[kind] = !Boolean(classifyExpandedKinds[kind]);
  renderClassifications();
}

function toggleClassifyCategoryGroup(kind, category) {
  const key = `${kind}::${category}`;
  classifyExpandedCategories[key] = !Boolean(classifyExpandedCategories[key]);
  renderClassifications();
}

function toggleAllClassifyKindGroups(expand) {
  getClassifyKindGroups(lastClassifyFiltered).forEach(g => {
    classifyExpandedKinds[g.kind] = expand;
    const subgroups = getClassifyCategorySubgroups(g.kind, g.items);
    if (subgroups) {
      subgroups.forEach(sg => {
        classifyExpandedCategories[sg.key] = expand;
      });
    }
  });
  renderClassifications();
}

function setClassifyKindFilter(kind) {
  classifyKindFilter = kind;
  classifySelectedIds.clear();
  if (kind) classifyExpandedKinds[kind] = true;
  renderClassifications();
}

function renderClassifyDocRow(d, expRoot, tplRoot, isNested) {
  const lockedByRoot = Boolean(d.locked_by_root);
  const lockedByFm = !lockedByRoot && Boolean(d.frontmatter_kind);
  const checked = classifySelectedIds.has(d.doc_id) ? "checked" : "";
  const blockExp = Boolean(expRoot) && !lockedByRoot;
  const blockTpl = Boolean(tplRoot) && !lockedByRoot;

  let kindSelect = "";
  if (lockedByRoot) {
    kindSelect = `${formatDocKindBadge(d.doc_kind)}`;
  } else if (lockedByFm) {
    kindSelect = `${formatDocKindBadge(d.doc_kind)} <span class="mono" style="color:var(--muted);font-size:11px;" title="该文档顶部 YAML Frontmatter 已显式声明 kind，优先级高于清单">FM 锁定</span>`;
  } else {
    kindSelect = `<select class="inline-select" onchange="saveSingleClassification('${jsAttr(d.doc_id)}', this.value)">
         ${d.doc_kind === "unclassified" ? `<option value="unclassified" selected>待分类</option>` : ""}
         <option value="experience" ${d.doc_kind === "experience" ? "selected" : ""} ${blockExp ? "disabled" : ""}>${blockExp ? "经验正文（须放唯一目录内）" : "经验正文"}</option>
         <option value="template" ${d.doc_kind === "template" ? "selected" : ""} ${blockTpl ? "disabled" : ""}>${blockTpl ? "复用模板（须放唯一目录内）" : "复用模板"}</option>
         <option value="meta" ${d.doc_kind === "meta" ? "selected" : ""}>仓库元数据</option>
       </select>`;
  }
  const catCell = d.category
    ? `<span class="mono">${esc(d.category)}</span>`
    : `<span class="mono" style="color:var(--muted);">-</span>`;
  const resetBtn = d.has_manifest_override
    ? `<button class="btn secondary" style="padding:3px 8px;font-size:12px;" onclick="removeSingleClassification('${jsAttr(d.doc_id)}')">恢复自动</button>`
    : "";
  return `
    <tr class="group-child ${isNested ? "nested" : ""}">
      <td><input type="checkbox" class="cls-row-check" data-doc-id="${esc(d.doc_id)}" ${checked} onchange="toggleClassifySelect('${jsAttr(d.doc_id)}', this.checked)" /></td>
      <td>
        <a class="clickable mono" onclick="openDoc('${jsAttr(d.doc_id)}')">${esc(d.rel_path)}</a>
        ${d.manifest_note ? `<div class="mono" style="color:var(--muted);font-size:11px;margin-top:2px;">备注：${esc(d.manifest_note)}</div>` : ""}
      </td>
      <td>${kindSelect}</td>
      <td>${catCell}</td>
      <td>${formatSourceBadge(d.classification_source)}</td>
      <td><div class="scope-actions">
        ${resetBtn}
        <button class="btn secondary" style="padding:3px 8px;font-size:12px;" onclick="revealFile('${jsAttr(d.doc_id)}')">定位</button>
        <button class="btn secondary" data-ignore-path="${esc(d.doc_id)}">忽略 ▾</button>
      </div></td>
    </tr>`;
}

async function loadClassifications(notify = false) {
  const res = await fetch("/api/classifications");
  classifyCache = await res.json();
  classifySelectedIds.clear();
  renderClassifications();
  if (notify) {
    showToast(`分类清单已刷新 · 共 ${classifyCache.total_documents} 篇（待分类 ${classifyCache.counts_by_kind.unclassified || 0} 篇）`, "ok");
  }
}

function renderClassifications() {
  if (!classifyCache) return;
  const counts = classifyCache.counts_by_kind || {};
  const unclsCount = Number(counts.unclassified || 0);
  updateClassifyNavBadge(unclsCount);

  const chipDefs = [
    { k: "", label: "全部", count: classifyCache.total_documents || 0, color: "#94a3b8" },
    { k: "unclassified", label: "待分类", count: counts.unclassified || 0, color: "#fb923c" },
    { k: "experience", label: "经验正文", count: counts.experience || 0, color: "#34d399" },
    { k: "template", label: "复用模板", count: counts.template || 0, color: "#a78bfa" },
    { k: "meta", label: "仓库元数据", count: counts.meta || 0, color: "#fbbf24" },
  ];
  document.getElementById("classify-kind-chips").innerHTML = chipDefs.map(c => `
    <span class="legend-chip ${classifyKindFilter === c.k ? "" : "off"}" onclick="setClassifyKindFilter('${c.k}')">
      <span class="legend-dot" style="background:${c.color}"></span>
      <span>${esc(c.label)}</span>
      <span class="mono" style="color:var(--muted)">(${c.count})</span>
    </span>
  `).join("");

  const stale = classifyCache.stale_entries || [];
  const staleBtn = document.getElementById("btn-classify-clean-stale");
  const staleCard = document.getElementById("classify-stale-card");
  if (stale.length > 0) {
    staleBtn.textContent = `清理失效条目 (${stale.length})`;
    staleBtn.style.display = "inline-flex";
    staleCard.style.display = "block";
    document.getElementById("classify-stale-list").innerHTML =
      `<table><thead><tr><th>原路径</th><th>记录类型</th><th>备注</th><th>操作</th></tr></thead><tbody>` +
      stale.map(s => `
        <tr>
          <td class="mono">${esc(s.doc_id)}</td>
          <td>${formatDocKindBadge(s.kind)}</td>
          <td class="mono">${esc(s.note || "-")}</td>
          <td><button class="btn secondary" style="padding:3px 9px;font-size:12px;" onclick="removeSingleClassification('${jsAttr(s.doc_id)}')">移除</button></td>
        </tr>`).join("") + `</tbody></table>`;
  } else {
    staleBtn.style.display = "none";
    staleCard.style.display = "none";
  }

  const expRoot = classifyCache.experience_root || "";
  const tplRoot = classifyCache.template_root || "";
  const expSummary = expRoot
    ? `唯一经验目录：${expRoot}/（分类${classifyCache.experience_categories_enabled ? "开启" : "关闭"}）`
    : `经验辅助目录：[${(classifyCache.experience_dirs || []).join(", ") || "无"}]（分类关闭）`;
  const tplSummary = tplRoot
    ? `唯一模板目录：${tplRoot}/（分类${classifyCache.template_categories_enabled ? "开启" : "关闭"}）`
    : `模板辅助目录：[${(classifyCache.template_dirs || []).join(", ") || "无"}]（分类关闭）`;
  document.getElementById("classify-manifest-meta").textContent = `${expSummary} · ${tplSummary}`;

  const sourceFilter = document.getElementById("classify-source-filter").value;
  const q = document.getElementById("classify-search-input").value.trim().toLowerCase();
  const filtered = (classifyCache.documents || []).filter(d => {
    if (classifyKindFilter && d.doc_kind !== classifyKindFilter) return false;
    if (sourceFilter && d.classification_source !== sourceFilter) return false;
    if (q && !d.rel_path.toLowerCase().includes(q) && !d.title.toLowerCase().includes(q)) return false;
    return true;
  });
  lastClassifyFiltered = filtered;

  const wrap = document.getElementById("classify-table-wrap");
  if (!filtered.length) {
    wrap.innerHTML = `<div class="mono" style="color:var(--muted);padding:12px 0;">当前筛选条件下暂无文档。</div>`;
    updateClassifyBatchBar();
    return;
  }

  const groups = getClassifyKindGroups(filtered);
  const forceExpandForSearch = Boolean(q);
  const allExpanded = groups.every(g => {
    if (!forceExpandForSearch && !Boolean(classifyExpandedKinds[g.kind])) return false;
    const subgroups = getClassifyCategorySubgroups(g.kind, g.items);
    if (!subgroups) return true;
    return subgroups.every(sg => forceExpandForSearch || Boolean(classifyExpandedCategories[sg.key]));
  });
  const allSelectable = filtered;
  const allSelectedChecked = allSelectable.length > 0 && allSelectable.every(d => classifySelectedIds.has(d.doc_id));

  const rowsHtml = groups.map(g => {
    const expanded = forceExpandForSearch || Boolean(classifyExpandedKinds[g.kind]);
    const subgroups = getClassifyCategorySubgroups(g.kind, g.items);
    const selectableInGroup = g.items;
    const selectedInGroup = selectableInGroup.filter(d => classifySelectedIds.has(d.doc_id)).length;
    const groupAllChecked = selectableInGroup.length > 0 && selectedInGroup === selectableInGroup.length;

    const catCounts = {};
    g.items.forEach(d => {
      if (d.category) catCounts[d.category] = (catCounts[d.category] || 0) + 1;
    });
    const catEntries = Object.entries(catCounts).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-CN"));
    const catSummaryHtml = catEntries.length
      ? `<span class="mono" style="color:var(--muted);font-size:11px;font-weight:400;">${subgroups ? `含 ${subgroups.length} 个分类：` : "分类："}${esc(catEntries.slice(0, 5).map(([c, n]) => `${c}(${n})`).join(" · "))}${catEntries.length > 5 ? " …" : ""}</span>`
      : "";
    const selectedPillHtml = selectedInGroup > 0
      ? `<span class="pill" style="padding:1px 7px;font-size:11px;">已选 ${selectedInGroup}/${selectableInGroup.length}</span>`
      : "";
    const groupCheckCell = selectableInGroup.length > 0
      ? `<td onclick="event.stopPropagation()"><input type="checkbox" ${groupAllChecked ? "checked" : ""} title="全选/取消本组文档" onchange="toggleClassifyKindSelect('${jsAttr(g.kind)}', this.checked)" /></td>`
      : `<td></td>`;

    const headerRow = `
      <tr class="group-row ${expanded ? "expanded" : ""}" onclick="toggleClassifyKindGroup('${jsAttr(g.kind)}')">
        ${groupCheckCell}
        <td colspan="5">
          <div class="group-row-main">
            <div class="group-row-left">
              <span class="fold-caret">▸</span>
              ${formatDocKindBadge(g.kind)}
              <span class="mono" style="color:var(--text);">${g.items.length} 篇</span>
              ${catSummaryHtml}
              ${selectedPillHtml}
            </div>
            <div class="group-row-right">
              <span class="mono" style="color:var(--muted);font-size:11px;">${expanded ? "点击折叠" : "点击展开"}</span>
            </div>
          </div>
        </td>
      </tr>`;

    if (!expanded) return headerRow;

    if (!subgroups) {
      return headerRow + g.items.map(d => renderClassifyDocRow(d, expRoot, tplRoot, false)).join("");
    }

    const subHtml = subgroups.map(sg => {
      const subExpanded = forceExpandForSearch || Boolean(classifyExpandedCategories[sg.key]);
      const selectableInCat = sg.items;
      const selectedInCat = selectableInCat.filter(d => classifySelectedIds.has(d.doc_id)).length;
      const catAllChecked = selectableInCat.length > 0 && selectedInCat === selectableInCat.length;
      const subCheckCell = selectableInCat.length > 0
        ? `<td onclick="event.stopPropagation()"><input type="checkbox" ${catAllChecked ? "checked" : ""} title="全选/取消本分类文档" onchange="toggleClassifyCategorySelect('${jsAttr(g.kind)}', '${jsAttr(sg.category)}', this.checked)" /></td>`
        : `<td></td>`;
      const subSelectedPill = selectedInCat > 0
        ? `<span class="pill" style="padding:1px 7px;font-size:11px;">已选 ${selectedInCat}/${selectableInCat.length}</span>`
        : "";
      const catBadgeLabel = sg.category === "root" ? "root（目录直属）" : sg.category;

      const subHeaderRow = `
        <tr class="subgroup-row ${subExpanded ? "expanded" : ""}" onclick="toggleClassifyCategoryGroup('${jsAttr(g.kind)}', '${jsAttr(sg.category)}')">
          ${subCheckCell}
          <td colspan="5">
            <div class="group-row-main subgroup-indent">
              <div class="group-row-left">
                <span class="fold-caret">▸</span>
                <span class="pill muted" style="font-size:11px;padding:1px 8px;">分类</span>
                <span class="mono" style="color:var(--text);">${esc(catBadgeLabel)}</span>
                <span class="mono" style="color:var(--muted);font-size:12px;">${sg.items.length} 篇</span>
                ${subSelectedPill}
              </div>
              <div class="group-row-right">
                <span class="mono" style="color:var(--muted);font-size:11px;">${subExpanded ? "点击折叠" : "点击展开"}</span>
              </div>
            </div>
          </td>
        </tr>`;

      if (!subExpanded) return subHeaderRow;
      return subHeaderRow + sg.items.map(d => renderClassifyDocRow(d, expRoot, tplRoot, true)).join("");
    }).join("");

    return headerRow + subHtml;
  }).join("");

  const toggleAllBtn = forceExpandForSearch
    ? `<span class="mono" style="color:var(--muted);font-size:11px;">搜索过滤中（自动展开匹配分组）</span>`
    : `<button class="group-toggle-link" onclick="toggleAllClassifyKindGroups(${!allExpanded})">${allExpanded ? "全部折叠" : "全部展开"}</button>`;

  wrap.innerHTML =
    `<div class="group-meta-bar">` +
    `<span class="mono" style="color:var(--muted);font-size:11px;">按文档类型分组折叠展示（共 ${groups.length} 个类型、${filtered.length} 篇，点击行展开明细）</span>` +
    toggleAllBtn +
    `</div>` +
    `<table><thead><tr>` +
    `<th style="width:28px;"><input type="checkbox" ${allSelectedChecked ? "checked" : ""} title="全选/取消全部文档" onchange="toggleClassifySelectAll(this.checked)" /></th>` +
    `<th>文档路径</th>` +
    `<th style="width:160px;">文档类型</th>` +
    `<th style="width:130px;">分类 (只读)</th>` +
    `<th style="width:118px;">判定来源</th>` +
    `<th style="width:210px;">操作</th>` +
    `</tr></thead><tbody>` +
    rowsHtml +
    `</tbody></table>`;
  updateClassifyBatchBar();
}

async function sendClassificationUpdate(payload, successMsg) {
  const res = await fetch("/api/classifications/update", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast("更新分类失败：" + (data.error || "unknown"), "err");
    loadClassifications(false);
    return;
  }
  classifyCache = data.classifications;
  classifySelectedIds.clear();
  renderClassifications();
  loadOverview();
  if (data.warnings && data.warnings.length) {
    showToast(data.warnings[0], "warn");
  } else {
    showToast(successMsg, "ok");
  }
}

async function saveSingleClassification(docId, kind) {
  if (kind === "unclassified") return;
  await sendClassificationUpdate({ items: [{ doc_id: docId, kind }] }, `已保存「${docId}」为 ${kind} 并刷入 SQLite`);
}

async function removeSingleClassification(docId) {
  await sendClassificationUpdate({ remove_doc_ids: [docId] }, `已移除「${docId}」的清单覆盖并恢复自动规则`);
}

async function applyBatchClassification(kind) {
  const ids = [...classifySelectedIds];
  if (!ids.length) return;
  const items = ids.map(id => ({ doc_id: id, kind }));
  await sendClassificationUpdate({ items }, `已批量将 ${ids.length} 篇文档设为 ${kind} 并刷入 SQLite`);
}

async function resetBatchClassification() {
  const ids = [...classifySelectedIds];
  if (!ids.length) return;
  await sendClassificationUpdate({ remove_doc_ids: ids }, `已批量恢复 ${ids.length} 篇文档为自动规则`);
}

async function cleanStaleClassifications() {
  if (!classifyCache || !(classifyCache.stale_entries || []).length) return;
  const ids = classifyCache.stale_entries.map(s => s.doc_id);
  await sendClassificationUpdate({ remove_doc_ids: ids }, `已清理 ${ids.length} 条失效分类记录`);
}

async function copyClassifyPromptForAgent() {
  if (!classifyCache) {
    const res = await fetch("/api/classifications");
    classifyCache = await res.json();
  }
  const uncls = (classifyCache.documents || []).filter(d => d.doc_kind === "unclassified");
  const listPreview = uncls.length
    ? uncls.slice(0, 30).map((d, i) => `${i + 1}. \`${d.rel_path}\``).join("\n")
    : "（当前没有待分类文档，你也可以审阅全库分类是否正确。）";
  const rootNotes = [];
  if (classifyCache.experience_root) {
    rootNotes.push(`- 已配置唯一经验目录 \`${classifyCache.experience_root}/\`（目录外文档不能直接标为 experience，如需归入经验请移至 \`${classifyCache.experience_root}/<分类>/\` 或 \`${classifyCache.experience_root}/\`，最多嵌套 1 层文件夹）。`);
  }
  if (classifyCache.template_root) {
    rootNotes.push(`- 已配置唯一模板目录 \`${classifyCache.template_root}/\`（目录外文档不能直接标为 template，如需归入模板请移至该目录内，最多嵌套 1 层文件夹）。`);
  }
  const prompt = [
    "请协助整理当前 ExpHub 经验库的文档类型：",
    "1. 先调用 `list_documents(doc_kind='unclassified', include_outline=True)` 获取所有待分类文档的标题、摘要与 H1/H2 提纲（如有模糊文档再按需调 `get_document_detail` 查看全文）；",
    "2. 将每篇文档归类为 `experience`（可复用经验）、`template`（复用模板）或 `meta`（仓库元数据/规范说明）；",
    ...rootNotes,
    "3. 向我展示分类建议清单并确认后，调用 `classify_documents(items=[...])` 将结果持久化到 `.exphub/classification.toml` 并即时刷入 SQLite（无需改动原 Markdown 文件）；",
    "4. 完成后调用 `lint_experience_base` 复检确认通过。",
    "",
    `当前待分类文档（共 ${uncls.length} 篇）：`,
    listPreview,
  ].join("\n");
  try {
    await navigator.clipboard.writeText(prompt);
    showToast(`已复制 Agent 分类提示词（含 ${uncls.length} 篇待分类文档）`, "ok");
  } catch (_) {
    showToast("剪贴板写入失败，请检查权限", "warn");
  }
}
