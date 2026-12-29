// 系统设置抽屉、嵌入模型卸载与索引重建

function selectEmbedderMode(mode) {
  const normalized = mode === "local" ? "local" : "none";
  selectedEmbedderMode = normalized;
  document.querySelectorAll("#cfg-mode-grid .mode-option").forEach(el => {
    el.classList.toggle("selected", el.dataset.mode === normalized);
  });
  document.getElementById("cfg-local-panel").style.display = normalized === "local" ? "flex" : "none";
}

document.querySelectorAll("#cfg-mode-grid .mode-option").forEach(el => {
  el.addEventListener("click", () => selectEmbedderMode(el.dataset.mode));
});

function syncDirModeWidgets(prefix) {
  ["exp", "tpl"].forEach(kind => {
    const mode = document.getElementById(`${prefix}-${kind}-mode`).value;
    document.getElementById(`${prefix}-${kind}-root-wrap`).style.display = mode === "root" ? "flex" : "none";
    document.getElementById(`${prefix}-${kind}-dirs-wrap`).style.display = mode === "dirs" ? "block" : "none";
  });
}

function applyDirModeState(prefix, kind, rootVal, dirsVal, catEnabled) {
  const cleanRoot = (rootVal || "").trim();
  const dirsList = Array.isArray(dirsVal) ? dirsVal.filter(Boolean) : [];
  const modeEl = document.getElementById(`${prefix}-${kind}-mode`);
  if (cleanRoot) {
    modeEl.value = "root";
    document.getElementById(`${prefix}-${kind}-root`).value = cleanRoot;
    document.getElementById(`${prefix}-${kind}-dirs`).value = "";
    document.getElementById(`${prefix}-${kind}-cat-enabled`).checked = Boolean(catEnabled);
  } else if (dirsList.length > 0) {
    modeEl.value = "dirs";
    document.getElementById(`${prefix}-${kind}-root`).value = "";
    document.getElementById(`${prefix}-${kind}-dirs`).value = dirsList.join(", ");
    document.getElementById(`${prefix}-${kind}-cat-enabled`).checked = true;
  } else {
    modeEl.value = "none";
    document.getElementById(`${prefix}-${kind}-root`).value = "";
    document.getElementById(`${prefix}-${kind}-dirs`).value = "";
    document.getElementById(`${prefix}-${kind}-cat-enabled`).checked = true;
  }
  syncDirModeWidgets(prefix);
}

function readDirModePayload(prefix) {
  const expMode = document.getElementById(`${prefix}-exp-mode`).value;
  const tplMode = document.getElementById(`${prefix}-tpl-mode`).value;
  const expRoot = expMode === "root" ? document.getElementById(`${prefix}-exp-root`).value.trim() : "";
  const tplRoot = tplMode === "root" ? document.getElementById(`${prefix}-tpl-root`).value.trim() : "";
  const expDirs = expMode === "dirs" ? document.getElementById(`${prefix}-exp-dirs`).value.trim() : "";
  const tplDirs = tplMode === "dirs" ? document.getElementById(`${prefix}-tpl-dirs`).value.trim() : "";
  const expCat = expMode === "root" ? document.getElementById(`${prefix}-exp-cat-enabled`).checked : true;
  const tplCat = tplMode === "root" ? document.getElementById(`${prefix}-tpl-cat-enabled`).checked : true;
  return {
    experience_root: expRoot,
    template_root: tplRoot,
    experience_dirs: expDirs,
    template_dirs: tplDirs,
    experience_categories_enabled: expCat,
    template_categories_enabled: tplCat,
  };
}

function renderSettingsFromState(data) {
  configState = data;
  const cfg = data.config;
  document.getElementById("cfg-machine-path").textContent = data.config_path || "";
  document.getElementById("cfg-project-path").textContent =
    data.repo_config_path || (cfg.repo_path ? `${cfg.repo_path}/.exphub/repo.toml` : "请先填写经验库路径");
  selectEmbedderMode(cfg.embedder.mode);

  const rtPill = document.getElementById("cfg-embedder-runtime-pill");
  if (cfg.embedder.mode === "none") {
    rtPill.textContent = "纯词法 · 零模型占用";
    rtPill.className = "pill muted";
  } else {
    rtPill.textContent = `${data.embedder_loaded ? "模型已加载" : "模型待机"} · 缓存 ${data.cached_vectors} 向量`;
    rtPill.className = "pill " + (data.embedder_loaded ? "ok" : "");
  }

  document.getElementById("cfg-local-model").value = cfg.embedder.local.model_name || "";
  document.getElementById("cfg-local-ttl").value = cfg.embedder.local.idle_ttl_seconds || 300;
  document.getElementById("cfg-fallback-fts").checked = Boolean(cfg.embedder.fallback_to_fts);

  document.getElementById("cfg-repo-path").value = cfg.repo_path || "";
  renderScanScope(data);
  renderRepoStatus(data);

  applyDirModeState("cfg", "exp", cfg.experience_root, cfg.experience_dirs, cfg.experience_categories_enabled);
  applyDirModeState("cfg", "tpl", cfg.template_root, cfg.template_dirs, cfg.template_categories_enabled);

  document.getElementById("cfg-meta-files").value = (cfg.meta_files || []).join(", ");
  document.getElementById("cfg-watcher-enabled").checked = cfg.watcher ? Boolean(cfg.watcher.enabled) : true;
}

function renderRepoStatus(data) {
  const cfg = data.config;
  const repoPill = document.getElementById("cfg-repo-pill");
  repoPill.textContent = data.repo_exists ? `路径有效 (${data.total_documents} 篇)` : "路径不存在";
  repoPill.className = "pill " + (data.repo_exists ? "ok" : "warn");

  const repoCfgPill = document.getElementById("cfg-repo-config-pill");
  repoCfgPill.textContent = data.repo_config_active ? "已生效" : "按需生成";
  repoCfgPill.className = "pill " + (data.repo_config_active ? "ok" : "muted");
  document.getElementById("btn-open-project-dir").disabled = !data.repo_exists;

  const needsEmbed = Boolean(
    data.needs_vector_reindex ||
    (cfg.embedder.mode !== "none" && data.total_documents > 0 && data.cached_vectors < data.total_documents)
  );
  document.getElementById("settings-reindex-callout").style.display = needsEmbed ? "flex" : "none";
}

async function openConfigFolder(scope) {
  const res = await fetch("/api/config/open-folder", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ scope }),
  });
  const data = await res.json();
  if (!res.ok) {
    showToast("无法打开目录：" + (data.error || "unknown"), "err");
    return;
  }
  const labelMap = {
    machine: "机器级配置目录",
    project: "项目级配置目录",
    entry_template: "经验模板目录",
  };
  const label = labelMap[scope] || "配置目录";
  showToast(`已在文件资源管理器中打开${label}`, "ok");
}

document.getElementById("btn-open-machine-dir").addEventListener("click", () => openConfigFolder("machine"));
document.getElementById("btn-open-project-dir").addEventListener("click", () => openConfigFolder("project"));

async function openSettingsDrawer() {
  document.getElementById("settings-toast").style.display = "none";
  document.getElementById("settings-err").style.display = "none";
  document.getElementById("reindex-feedback").textContent = "";
  const res = await fetch("/api/config");
  const data = await res.json();
  renderSettingsFromState(data);
  document.getElementById("settings-drawer").classList.add("open");
}

function closeSettingsDrawer() {
  document.getElementById("settings-drawer").classList.remove("open");
}

async function saveSettings() {
  const errBox = document.getElementById("settings-err");
  const toastBox = document.getElementById("settings-toast");
  errBox.style.display = "none";
  toastBox.style.display = "none";

  const dirs = readDirModePayload("cfg");
  const payload = {
    repo_path: document.getElementById("cfg-repo-path").value.trim(),
    ...dirs,
    meta_files: document.getElementById("cfg-meta-files").value,
    watcher: {
      enabled: document.getElementById("cfg-watcher-enabled").checked,
    },
    embedder: {
      mode: selectedEmbedderMode,
      fallback_to_fts: document.getElementById("cfg-fallback-fts").checked,
      local: {
        model_name: document.getElementById("cfg-local-model").value.trim() || "BAAI/bge-small-zh-v1.5",
        idle_ttl_seconds: parseInt(document.getElementById("cfg-local-ttl").value, 10) || 300,
      },
    },
  };

  const res = await fetch("/api/config", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const data = await res.json();
  if (!res.ok) {
    errBox.textContent = "保存失败：" + (data.error || "unknown");
    errBox.style.display = "block";
    return;
  }
  renderSettingsFromState(data);
  toastBox.textContent = "配置已保存并热生效！";
  toastBox.style.display = "block";
  loadOverview();
  if (document.getElementById("tab-classify").classList.contains("active")) loadClassifications();
  if (document.getElementById("tab-graph").classList.contains("active")) loadGraph();
  if (document.getElementById("tab-template").classList.contains("active")) loadEntryTemplate(false, { preserveDraft: true });
  if (document.getElementById("tab-sync").classList.contains("active")) loadSyncPreview();
  if (document.getElementById("tab-guidance").classList.contains("active")) loadGuidance();
}

async function unloadEmbedderNow() {
  const res = await fetch("/api/config/unload-embedder", { method: "POST" });
  const data = await res.json();
  const toastBox = document.getElementById("settings-toast");
  toastBox.textContent = data.unloaded ? "已立即卸载本地 ONNX 模型并释放内存。" : "当前模型处于待机状态，无需卸载。";
  toastBox.style.display = "block";
  const cfgRes = await fetch("/api/config");
  renderSettingsFromState(await cfgRes.json());
  loadOverview();
}

async function triggerReindex(force) {
  document.getElementById("reindex-feedback").textContent = "正在索引...";
  const res = await fetch("/api/reindex?force=" + (force ? "true" : "false"), { method: "POST" });
  const data = await res.json();
  document.getElementById("reindex-feedback").textContent =
    `完成 (${data.latency_ms} ms)：总计 ${data.total_files}，新增 ${data.added}，更新 ${data.updated}，移除 ${data.removed}`;
  const cfgRes = await fetch("/api/config");
  renderSettingsFromState(await cfgRes.json());
  loadOverview();
  if (document.getElementById("tab-classify").classList.contains("active")) loadClassifications();
}

// Document Classification Management Tab
