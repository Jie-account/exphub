// 运行总览、调用记录手动清理与经验检索

let currentTelemetryTotal = 0;

// 将 UTC 时间戳格式化为北京时间，保持近期记录的紧凑显示格式。
function formatBeijingTimestamp(timestamp) {
  if (!timestamp) return "-";
  const raw = String(timestamp).trim();
  const normalized = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? raw : `${raw}Z`;
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) return raw.replace("T", " ").slice(5, 19);

  const parts = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date);
  const values = Object.fromEntries(parts.map(({ type, value }) => [type, value]));
  return `${values.month}-${values.day} ${values.hour}:${values.minute}:${values.second}`;
}

// 切换运行总览单张折叠卡片
function toggleOverviewCard(cardKey) {
  const el = document.getElementById(`ov-card-${cardKey}`);
  if (el) el.classList.toggle("expanded");
}

// 一键全部展开或全部折叠运行总览 4 张卡片
function setAllOverviewCards(expanded) {
  document.querySelectorAll("#tab-overview .overview-card").forEach(el => {
    el.classList.toggle("expanded", !!expanded);
  });
}

// 渲染运行总览面板（保留用户当前已展开/折叠的卡片状态）
function renderOverview(data) {
  const tel = data.telemetry;
  const lint = data.lint_summary;
  const unclassifiedCount = Number(data.unclassified_count || 0);
  currentTelemetryTotal = Number(tel.total_events || 0);

  updateClassifyNavBadge(unclassifiedCount);
  const unclsCallout = document.getElementById("overview-unclassified-callout");
  if (data.repo_exists && unclassifiedCount > 0) {
    document.getElementById("overview-unclassified-text").textContent =
      `当前有 ${unclassifiedCount} 篇文档尚未分类（已暂以低权重纳入默认检索，跳过经验正文质检）。可前往「文档分类」页手动归类，或复制提示词交由 Agent 批量打标。`;
    unclsCallout.style.display = "flex";
  } else {
    unclsCallout.style.display = "none";
  }

  const onboardBanner = document.getElementById("onboarding-banner");
  onboardBanner.style.display = data.repo_exists ? "none" : "block";
  if (!data.repo_exists && data.repo_path) {
    document.getElementById("onboard-repo-input").value = data.repo_path;
  }

  const modePill = document.getElementById("hdr-mode");
  modePill.textContent = formatModePill(data.embedder_mode, data.embedder_loaded);
  modePill.className = "pill " + (data.embedder_mode === "none" ? "muted" : (data.embedder_loaded ? "ok" : ""));
  modePill.title = `mode=${data.embedder_mode} | model_loaded=${data.embedder_loaded}`;

  const activeRuleCount = Number(lint.active_rule_count ?? 0);
  const totalRuleCount = Number(lint.total_rule_count ?? 0);
  const lintPill = document.getElementById("hdr-lint");
  if (activeRuleCount === 0) {
    lintPill.textContent = "质检未启用";
    lintPill.className = "pill muted";
    lintPill.title = `当前 0 / ${totalRuleCount} 条检测项生效，可在「质量体检」按需开启`;
  } else if (!lint.passed) {
    lintPill.textContent = `质检 ${lint.error_count} 项错误`;
    lintPill.className = "pill err";
    lintPill.title = `已启用 ${activeRuleCount} / ${totalRuleCount} 条检测项`;
  } else if (lint.warning_count > 0) {
    lintPill.textContent = `质检 ${lint.warning_count} 项警告`;
    lintPill.className = "pill warn";
    lintPill.title = `已启用 ${activeRuleCount} / ${totalRuleCount} 条检测项`;
  } else {
    lintPill.textContent = "库质检通过";
    lintPill.className = "pill ok";
    lintPill.title = `已启用 ${activeRuleCount} / ${totalRuleCount} 条检测项`;
  }
  const repoLabel = document.getElementById("repo-path-label");
  repoLabel.textContent = data.repo_path || "";
  repoLabel.title = data.repo_path || "";

  const adoptionText = tel.adoption_rate === null ? "暂无反馈" : `${Math.round(tel.adoption_rate * 100)}%`;
  const avgLat = tel.avg_search_latency_ms === null ? "-" : `${tel.avg_search_latency_ms} ms`;
  const tplCount = Number((data.stats.by_kind || {}).template || 0);
  const healthVal = activeRuleCount === 0
    ? "未启用"
    : (lint.error_count > 0 ? "存在错误" : (lint.warning_count > 0 ? "存在警告" : "健康"));
  const healthSub = activeRuleCount === 0
    ? `当前 0 / ${totalRuleCount} 条检测项生效，可在「质量体检」按需开启`
    : `已启用 ${activeRuleCount} 项 · ${lint.error_count} 错误 · ${lint.warning_count} 警告 · ${lint.info_count} 提示`;

  document.getElementById("kpi-grid").innerHTML = [
    { l: "经验库规模", v: `${data.stats.total_documents} / ${tel.total_experience_count}`, s: `总文档 / 经验条目 · 模板 ${tplCount} 篇` },
    { l: "经验活跃覆盖率", v: `${Math.round(tel.coverage_rate * 100)}%`, s: `已命中 ${tel.active_experience_count} / ${tel.total_experience_count} 条` },
    { l: "累计调用次数", v: tel.total_events, s: `检索 ${tel.by_event_type.search || 0} · 展开 ${tel.by_event_type.detail_read || 0}` },
    { l: "平均检索耗时", v: avgLat, s: `P95：${tel.p95_search_latency_ms ?? "-"} ms` },
    { l: "采纳反馈率", v: adoptionText, s: `累计反馈 ${tel.by_event_type.feedback || 0} 条` },
    { l: "知识库健康度", v: healthVal, s: healthSub },
  ].map(k => `<div class="card"><div class="kpi-label">${esc(k.l)}</div><div class="kpi-value">${esc(k.v)}</div><div class="kpi-sub">${esc(k.s)}</div></div>`).join("");

  const harnessEntries = Object.entries(tel.by_harness);
  const maxH = Math.max(1, ...harnessEntries.map(([, v]) => v));
  document.getElementById("harness-bars").innerHTML = harnessEntries.length
    ? harnessEntries.map(([name, cnt]) => `
        <div class="bar-row">
          <div class="bar-meta"><span>${esc(name)}</span><span class="mono">${cnt} 次调用</span></div>
          <div class="bar-track"><div class="bar-fill" style="width:${Math.round((cnt / maxH) * 100)}%"></div></div>
        </div>`).join("")
    : `<div class="mono" style="color:var(--muted)">暂无调用记录</div>`;

  document.getElementById("coverage-pill").textContent = `已命中 ${tel.active_experience_count} 条`;
  document.getElementById("top-entries").innerHTML = tel.top_entries.length
    ? `<table><thead><tr><th>经验标题</th><th>检索</th><th>展开</th><th>采纳</th></tr></thead><tbody>` +
      tel.top_entries.map(e => `
        <tr>
          <td><a class="clickable" onclick="openDoc('${esc(e.doc_id)}')">${esc(e.title)}</a></td>
          <td class="mono">${e.search_hits}</td>
          <td class="mono">${e.detail_reads}</td>
          <td class="mono">${e.feedback_positive}</td>
        </tr>`).join("") + `</tbody></table>`
    : `<div class="mono" style="color:var(--muted)">暂无命中记录</div>`;

  document.getElementById("zombie-count").textContent = `${tel.zombie_entries.length} 条`;
  document.getElementById("zombie-entries").innerHTML = tel.zombie_entries.length
    ? `<table><thead><tr><th>条目</th><th>分类</th><th>验证状态</th></tr></thead><tbody>` +
      tel.zombie_entries.slice(0, 12).map(z => `
        <tr>
          <td><a class="clickable" onclick="openDoc('${jsAttr(z.doc_id)}')">${esc(z.title)}</a></td>
          <td>${esc(z.category || "-")}</td>
          <td class="mono">${esc(z.verification_status)}</td>
        </tr>`).join("") + `</tbody></table>`
    : `<div class="mono" style="color:var(--green)">全部经验条目均已被激活使用！</div>`;

  const countPill = document.getElementById("recent-events-count");
  countPill.textContent = `共 ${currentTelemetryTotal} 条`;
  const shownEvents = tel.recent_events.slice(0, 12);
  const footHint = currentTelemetryTotal > shownEvents.length
    ? `当前展示最新 ${shownEvents.length} 条，库内共保存 ${currentTelemetryTotal} 条调用记录`
    : `已展示全部 ${currentTelemetryTotal} 条调用记录`;
  document.getElementById("recent-events").innerHTML = shownEvents.length
    ? `<table><thead><tr><th>时间 (北京时间)</th><th>客户端</th><th>事件</th><th>目标 / 查询</th><th>耗时</th></tr></thead><tbody>` +
      shownEvents.map(ev => `
        <tr>
          <td class="mono">${esc(formatBeijingTimestamp(ev.timestamp))}</td>
          <td><span class="pill">${esc(ev.harness)}</span></td>
          <td class="mono">${esc(ev.event_type)}</td>
          <td class="mono" title="${esc(ev.query || ev.doc_id || ev.outcome || "")}">${esc((ev.query || ev.doc_id || ev.outcome || "").slice(0, 88))}</td>
          <td class="mono">${ev.latency_ms !== null ? ev.latency_ms + "ms" : "-"}</td>
        </tr>`).join("") + `</tbody></table><div class="recent-events-foot mono">${esc(footHint)}</div>`
    : `<div class="mono" style="color:var(--muted)">暂无调用记录（当前共 0 条）</div>`;
}

async function loadOverview() {
  const res = await fetch("/api/overview");
  const data = await res.json();
  renderOverview(data);
}

// 打开调用记录手动清理弹窗
function openTelemetryPruneModal() {
  document.getElementById("prune-current-total").textContent = String(currentTelemetryTotal);
  const input = document.getElementById("prune-keep-input");
  input.value = String(Math.min(20, currentTelemetryTotal));
  document.getElementById("prune-modal-err").textContent = "";
  updatePrunePreview();
  document.getElementById("telemetry-prune-modal").classList.add("open");
  setTimeout(() => { input.focus(); input.select(); }, 30);
}

function closeTelemetryPruneModal() {
  document.getElementById("telemetry-prune-modal").classList.remove("open");
}

function setPruneKeepPreset(n) {
  const input = document.getElementById("prune-keep-input");
  input.value = String(Math.max(0, Number(n) || 0));
  updatePrunePreview();
}

function parsePruneKeepInput() {
  const raw = document.getElementById("prune-keep-input").value.trim();
  if (!/^\d+$/.test(raw)) return null;
  return Number.parseInt(raw, 10);
}

function updatePrunePreview() {
  const preview = document.getElementById("prune-preview-box");
  const errEl = document.getElementById("prune-modal-err");
  const confirmBtn = document.getElementById("prune-modal-confirm");
  const keepVal = parsePruneKeepInput();
  if (keepVal === null) {
    preview.className = "prune-preview";
    preview.textContent = "请输入大于等于 0 的整数。";
    errEl.textContent = "";
    confirmBtn.disabled = true;
    return;
  }
  errEl.textContent = "";
  confirmBtn.disabled = false;
  const toDelete = Math.max(0, currentTelemetryTotal - keepVal);
  if (currentTelemetryTotal === 0) {
    preview.className = "prune-preview";
    preview.textContent = "当前尚无任何调用记录可清理。";
  } else if (keepVal === 0) {
    preview.className = "prune-preview warn";
    preview.textContent = `将清空全部 ${currentTelemetryTotal} 条调用记录，并同步重置统计指标（操作不可撤销）。`;
  } else if (toDelete === 0) {
    preview.className = "prune-preview";
    preview.textContent = `当前共 ${currentTelemetryTotal} 条，未超过保留条数（${keepVal} 条），不会删除任何记录。`;
  } else {
    preview.className = "prune-preview warn";
    preview.textContent = `将删除最早的 ${toDelete} 条历史记录，保留最近 ${keepVal} 条，并同步更新统计指标（操作不可撤销）。`;
  }
}

async function confirmTelemetryPrune() {
  const errEl = document.getElementById("prune-modal-err");
  const keepVal = parsePruneKeepInput();
  if (keepVal === null) {
    errEl.textContent = "请输入大于等于 0 的整数。";
    return;
  }
  const btn = document.getElementById("prune-modal-confirm");
  btn.disabled = true;
  errEl.textContent = "";
  try {
    const res = await fetch("/api/telemetry/prune", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keep_recent: keepVal }),
    });
    const data = await res.json();
    if (!res.ok) {
      errEl.textContent = data.error || "清理失败";
      return;
    }
    closeTelemetryPruneModal();
    if (data.overview) {
      renderOverview(data.overview);
    } else {
      await loadOverview();
    }
    if (data.deleted_count > 0) {
      showToast(`已清理 ${data.deleted_count} 条历史调用记录，当前保留 ${data.remaining_count} 条`, "ok");
    } else {
      showToast(`无需清理，当前共保存 ${data.remaining_count} 条调用记录`, "ok");
    }
  } catch (err) {
    errEl.textContent = `请求失败：${err.message || err}`;
  } finally {
    btn.disabled = false;
  }
}

function formatDocKindBadge(kind) {
  if (kind === "template") return `<span class="pill" style="background:rgba(167,139,250,0.16);color:var(--purple);border-color:rgba(167,139,250,0.35);">复用模板</span>`;
  if (kind === "meta") return `<span class="pill warn">仓库元数据</span>`;
  if (kind === "unclassified") return `<span class="pill" style="background:rgba(251,146,60,0.16);color:#fb923c;border-color:rgba(251,146,60,0.4);">待分类</span>`;
  return `<span class="pill ok">经验</span>`;
}

async function doSearch() {
  const q = document.getElementById("search-input").value.trim();
  if (!q) return;
  const kind = document.getElementById("search-kind").value;
  const qs = new URLSearchParams({ q });
  if (kind) qs.set("kind", kind);
  const res = await fetch("/api/search?" + qs.toString());
  const data = await res.json();
  document.getElementById("search-meta").textContent =
    `检索方式：${formatSearchModeLabel(data.mode_used)} · 命中 ${data.hits.length} 条 · 耗时 ${data.latency_ms} ms` +
    (data.fallback_reason ? ` · 提示：${data.fallback_reason}` : "");
  document.getElementById("search-results").innerHTML = data.hits.length
    ? data.hits.map(h => `
        <div class="hit-card" onclick="openDoc('${jsAttr(h.doc_id)}')">
          <div class="hit-title" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            ${formatDocKindBadge(h.doc_kind)}
            <span>${esc(h.title)}</span>
            ${h.matched_heading ? `<span class="pill" style="background:rgba(56,189,248,0.14);color:var(--accent);border-color:rgba(56,189,248,0.35);font-size:11px;">命中章节：${esc(h.matched_heading)}</span>` : ""}
          </div>
          <div class="hit-meta mono">${esc(h.doc_id)}${h.category ? ` · ${esc(h.category)}` : ""} · ${esc(h.verification_status)} · 得分 ${h.score} (${esc(h.match_sources.join(" + "))})</div>
          ${h.matched_snippet ? `<div class="hit-summary" style="color:var(--accent);margin-bottom:4px;">命中片段：${esc(h.matched_snippet)}</div>` : ""}
          <div class="hit-summary">${esc(h.summary)}</div>
          ${h.conditions ? `<div class="hit-cond">适用条件：${esc(h.conditions)}</div>` : ""}
        </div>`).join("")
    : `<div class="card mono" style="color:var(--muted)">未找到匹配经验或模板条目。</div>`;
  loadOverview();
}

document.getElementById("search-btn").addEventListener("click", doSearch);
document.getElementById("search-kind").addEventListener("change", () => {
  if (document.getElementById("search-input").value.trim()) doSearch();
});
document.getElementById("search-input").addEventListener("keydown", e => { if (e.key === "Enter") doSearch(); });
