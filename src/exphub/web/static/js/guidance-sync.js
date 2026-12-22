// Agent 个人指令中心与多端 MCP/规则幂等同步

// 切换 Agent 指令页折叠卡片的展开/收起状态
function toggleGuidanceCard(cardId) {
  const el = document.getElementById(cardId);
  if (el) el.classList.toggle("expanded");
}

async function loadGuidance() {
  const res = await fetch("/api/guidance");
  guidanceData = await res.json();
  renderGuidance();
  loadSyncPreview();
}

function renderGuidance() {
  if (!guidanceData) return;
  document.getElementById("guidance-path-label").textContent = "指令源：" + guidanceData.guidance_path;
  const pill = document.getElementById("guidance-status-pill");
  const initBtn = document.getElementById("btn-guidance-init");
  if (guidanceData.exists) {
    pill.textContent = `已就绪 (${guidanceData.rules.length} 条)`;
    pill.className = "pill ok";
    initBtn.style.display = "none";
  } else {
    pill.textContent = "尚未初始化";
    pill.className = "pill warn";
    initBtn.style.display = "inline-block";
  }
  document.getElementById("g-builtin-toggle").checked = Boolean(guidanceData.settings.include_builtin_workflow);

  const fTarget = document.getElementById("g-filter-target").value;
  const fCat = document.getElementById("g-filter-cat").value;
  const fEnabledOnly = document.getElementById("g-filter-enabled").checked;

  const filtered = guidanceData.rules.filter(r => {
    if (fEnabledOnly && !r.enabled) return false;
    if (fCat && r.category !== fCat) return false;
    if (fTarget) {
      if (fTarget === "*") {
        if (!r.targets.includes("*")) return false;
      } else if (!r.targets.includes(fTarget) && !r.targets.includes("*")) {
        return false;
      }
    }
    return true;
  });

  document.getElementById("guidance-list").innerHTML = filtered.length
    ? `<table><thead><tr><th>状态</th><th>优先级</th><th>指令名称 / 标识</th><th>生效客户端</th><th>类型</th><th>内容摘要</th><th>操作</th></tr></thead><tbody>` +
      filtered.map(r => {
        const fbEntries = Object.entries(r.feedback || {});
        const fbHtml = fbEntries.length
          ? `<div class="mono" style="margin-top:4px;color:var(--yellow);">反馈：${esc(fbEntries.map(([k, v]) => `${k}=${v}`).join(", "))}</div>`
          : "";
        const bodyPreview = r.body.length > 90 ? r.body.slice(0, 89) + "…" : r.body;
        return `
          <tr>
            <td>
              <span class="pill ${r.enabled ? "ok" : "muted"}" style="cursor:pointer" onclick="toggleRule('${esc(r.id)}')">
                ${r.enabled ? "ON" : "OFF"}
              </span>
            </td>
            <td class="mono">${r.priority}</td>
            <td>
              <strong>${esc(r.title)}</strong>
              <div class="mono" style="color:var(--muted)">${esc(r.id)}</div>
              ${fbHtml}
            </td>
            <td>${r.targets.map(t => `<span class="pill">${esc(formatTargetBadge(t))}</span>`).join(" ")}</td>
            <td><span class="pill ${r.category === 'workflow' ? '' : 'muted'}">${esc(formatCategoryLabel(r.category))}</span></td>
            <td style="max-width:330px;font-size:12px;color:var(--muted);">${esc(bodyPreview)}</td>
            <td style="white-space:nowrap;">
              <button class="btn secondary" style="padding:4px 9px;font-size:12px;" onclick="openGuidanceModal('${esc(r.id)}')">编辑</button>
              <button class="btn secondary" style="padding:4px 9px;font-size:12px;color:var(--red);" onclick="deleteRule('${esc(r.id)}')">删除</button>
            </td>
          </tr>`;
      }).join("") + `</tbody></table>`
    : `<div class="mono" style="color:var(--muted);padding:12px 0;">当前筛选条件下暂无 Agent 指令。可点击右上角「生成默认指令集」或「+ 新建指令」。</div>`;
}

function openGuidanceModal(ruleId) {
  const existing = ruleId && guidanceData ? guidanceData.rules.find(r => r.id === ruleId) : null;
  document.getElementById("g-modal-title").textContent = existing ? `编辑指令 · ${existing.id}` : "新建 Agent 指令";
  document.getElementById("g-input-id").value = existing ? existing.id : "";
  document.getElementById("g-input-id").readOnly = Boolean(existing);
  document.getElementById("g-input-title").value = existing ? existing.title : "";
  document.getElementById("g-input-cat").value = existing ? existing.category : "rule";
  document.getElementById("g-input-priority").value = existing ? String(existing.priority) : "50";
  document.getElementById("g-input-tags").value = existing ? existing.tags.join(", ") : "";
  document.getElementById("g-input-body").value = existing ? existing.body : "";
  document.getElementById("g-modal-err").textContent = "";

  const targets = existing ? existing.targets : ["*"];
  document.getElementById("g-tgt-all").checked = targets.includes("*");
  document.getElementById("g-tgt-codex").checked = targets.includes("codex");
  document.getElementById("g-tgt-agy").checked = targets.includes("antigravity");
  const extra = targets.filter(t => !["*", "codex", "antigravity"].includes(t));
  document.getElementById("g-tgt-extra").value = extra.join(", ");

  document.getElementById("guidance-modal").classList.add("open");
}

async function saveGuidanceRule() {
  const targets = [];
  if (document.getElementById("g-tgt-all").checked) targets.push("*");
  if (document.getElementById("g-tgt-codex").checked) targets.push("codex");
  if (document.getElementById("g-tgt-agy").checked) targets.push("antigravity");
  const extra = document.getElementById("g-tgt-extra").value.split(",").map(s => s.trim()).filter(Boolean);
  extra.forEach(t => { if (!targets.includes(t)) targets.push(t); });

  const payload = {
    id: document.getElementById("g-input-id").value.trim(),
    title: document.getElementById("g-input-title").value.trim(),
    category: document.getElementById("g-input-cat").value,
    priority: parseInt(document.getElementById("g-input-priority").value, 10) || 50,
    targets: targets.length ? targets : ["*"],
    tags: document.getElementById("g-input-tags").value.split(",").map(s => s.trim()).filter(Boolean),
    body: document.getElementById("g-input-body").value.trim(),
    enabled: true,
  };
  const existing = guidanceData ? guidanceData.rules.find(r => r.id === payload.id) : null;
  if (existing) payload.enabled = existing.enabled;

  const res = await fetch("/api/guidance/rule", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("g-modal-err").textContent = data.error || "保存失败";
    return;
  }
  guidanceData = data;
  document.getElementById("guidance-modal").classList.remove("open");
  const savedMsg = `已保存指令 ${payload.id} 至 guidance.toml`;
  document.getElementById("guidance-toast").textContent = savedMsg;
  showToast(savedMsg, "ok");
  renderGuidance();
  loadSyncPreview();
}

async function toggleRule(ruleId) {
  const res = await fetch("/api/guidance/toggle", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ id: ruleId }),
  });
  guidanceData = await res.json();
  const toggleMsg = `已切换指令 ${ruleId} 启停状态`;
  document.getElementById("guidance-toast").textContent = toggleMsg;
  showToast(toggleMsg, "ok");
  renderGuidance();
  loadSyncPreview();
}

async function deleteRule(ruleId) {
  if (!confirm(`确认从指令源删除 "${ruleId}" 吗？`)) return;
  const res = await fetch("/api/guidance/rule?id=" + encodeURIComponent(ruleId), { method: "DELETE" });
  guidanceData = await res.json();
  const delMsg = `已删除指令 ${ruleId}`;
  document.getElementById("guidance-toast").textContent = delMsg;
  showToast(delMsg, "ok");
  renderGuidance();
  loadSyncPreview();
}

document.getElementById("btn-guidance-add").addEventListener("click", () => openGuidanceModal(null));
document.getElementById("btn-guidance-init").addEventListener("click", async () => {
  const res = await fetch("/api/guidance/init", { method: "POST" });
  guidanceData = await res.json();
  const initMsg = `已生成默认指令集（${guidanceData.rules.length} 条）`;
  document.getElementById("guidance-toast").textContent = `${initMsg}：${guidanceData.guidance_path}`;
  showToast(initMsg, "ok");
  // 初次初始化后自动展开指令库，方便直接查看与调整生成的默认指令
  const libCard = document.getElementById("guidance-lib-card");
  if (libCard) libCard.classList.add("expanded");
  renderGuidance();
  loadSyncPreview();
});
document.getElementById("g-builtin-toggle").addEventListener("change", async (e) => {
  const res = await fetch("/api/guidance/toggle", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ include_builtin_workflow: e.target.checked }),
  });
  guidanceData = await res.json();
  const builtinMsg = "已更新内置检索与沉淀技能开关。";
  document.getElementById("guidance-toast").textContent = builtinMsg;
  showToast(builtinMsg, "ok");
  renderGuidance();
  loadSyncPreview();
});
document.getElementById("g-filter-target").addEventListener("change", renderGuidance);
document.getElementById("g-filter-cat").addEventListener("change", renderGuidance);
document.getElementById("g-filter-enabled").addEventListener("change", renderGuidance);
document.getElementById("g-modal-close").addEventListener("click", () => document.getElementById("guidance-modal").classList.remove("open"));
document.getElementById("g-modal-cancel").addEventListener("click", () => document.getElementById("guidance-modal").classList.remove("open"));
document.getElementById("g-modal-save").addEventListener("click", saveGuidanceRule);

// Integrations & Sync
function formatClientDisplayName(name) {
  if (name === "codex") return "Codex";
  if (name === "antigravity") return "Antigravity";
  return name;
}

async function loadSyncPreview() {
  const scope = document.getElementById("sync-scope").value;
  const project = document.getElementById("sync-project-dir").value.trim();
  const tags = document.getElementById("sync-tags-filter").value.trim();
  const qs = new URLSearchParams({ scope });
  if (project) qs.set("project", project);
  if (tags) qs.set("tags", tags);

  const res = await fetch("/api/sync-preview?" + qs.toString());
  const data = await res.json();
  syncPreviewData = data;

  document.getElementById("sync-active-count").textContent = `生效指令 ${data.active_guidance_count} 条`;

  document.getElementById("sync-compiled-preview").innerHTML = data.adapters.map(ad => {
    const displayName = formatClientDisplayName(ad.name);
    return `
    <div style="border:1px solid var(--border);border-radius:10px;padding:12px;margin-bottom:12px;background:var(--panel-alt);">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;gap:10px;flex-wrap:wrap;">
        <div>
          <strong>${esc(displayName)}</strong>
          <span class="mono" style="color:var(--muted);margin-left:8px;">目标目录：${esc(ad.target_dir)}</span>
        </div>
        <button class="btn" style="padding:6px 12px;font-size:12px;" onclick="applySyncHarness('${esc(ad.name)}')">同步至 ${esc(displayName)}</button>
      </div>
      ${ad.compiled_files.map(f => `
        <details style="margin-top:6px;">
          <summary class="mono clickable">${esc(f.target_path)} — ${esc(f.description)}</summary>
          <pre class="mono" style="background:var(--bg);padding:10px;border-radius:8px;overflow-x:auto;border:1px solid var(--border);margin-top:6px;max-height:260px;">${esc(f.content)}</pre>
        </details>
      `).join("")}
    </div>`;
  }).join("");

  document.getElementById("sync-adapters-grid").innerHTML = data.adapters.map((ad, idx) => `
    <div class="card">
      <h2>
        <span>${esc(formatClientDisplayName(ad.name))} · MCP 接入片段</span>
        <button class="btn secondary" onclick="copySnippet(${idx})">复制配置</button>
      </h2>
      <pre id="mcp-snippet-${idx}" class="mono" style="background:var(--panel-alt);padding:12px;border-radius:8px;overflow-x:auto;border:1px solid var(--border);margin:0;">${esc(ad.mcp_config_text)}</pre>
    </div>
  `).join("");
}

async function applySyncHarness(harnessName) {
  if (!syncPreviewData) return;
  const ad = syncPreviewData.adapters.find(a => a.name === harnessName);
  const paths = ad ? ad.compiled_files.map(f => f.target_path).join("\n") : harnessName;
  if (!confirm(`确认将受管指令区块幂等写入以下文件？\n（仅更新 EXPHUB:START/END 区块，保留手写内容）\n\n${paths}`)) return;

  const scope = document.getElementById("sync-scope").value;
  const project = document.getElementById("sync-project-dir").value.trim() || null;
  const tagsRaw = document.getElementById("sync-tags-filter").value.trim();
  const tags = tagsRaw ? tagsRaw.split(",").map(s => s.trim()).filter(Boolean) : null;

  const res = await fetch("/api/sync-apply", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ harnesses: [harnessName], project, scope, tags }),
  });
  const data = await res.json();
  if (!res.ok) {
    document.getElementById("sync-apply-status").textContent = "同步失败：" + (data.error || "unknown");
    return;
  }
  document.getElementById("sync-apply-status").textContent =
    `同步成功！已幂等更新：${data.written_files.map(f => f.target_path).join(" ; ")}`;
  loadSyncPreview();
}

document.getElementById("btn-sync-refresh").addEventListener("click", loadSyncPreview);
document.getElementById("sync-scope").addEventListener("change", loadSyncPreview);

async function copySnippet(idx) {
  const el = document.getElementById("mcp-snippet-" + idx);
  if (!el) return;
  try {
    await navigator.clipboard.writeText(el.textContent || "");
    document.getElementById("mcp-copy-toast").textContent = "已复制 MCP 接入配置到剪贴板！";
  } catch (_) {
    document.getElementById("mcp-copy-toast").textContent = "请手动选中代码块复制。";
  }
}

// System Settings Slide-over Drawer (Fixed Two-Bucket Model: none / local only)
