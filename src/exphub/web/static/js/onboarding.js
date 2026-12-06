// 首次启动仓库接入探测与向导提交

let onboardHasRepoConfig = false;
let onboardEditingDirs = false;

function formatOnboardDirSummary(rootVal, dirsVal, noneLabel) {
  const r = (rootVal || "").trim();
  const dl = Array.isArray(dirsVal) ? dirsVal.filter(Boolean) : [];
  if (r) return `唯一目录 ${r}/`;
  if (dl.length) return `辅助目录 ${dl.join(", ")}`;
  return noneLabel;
}

async function probeOnboardingRepo() {
  const errEl = document.getElementById("onboard-err");
  const hintEl = document.getElementById("onboard-probe-hint");
  const repoPath = document.getElementById("onboard-repo-input").value.trim();
  errEl.textContent = "";
  hintEl.textContent = "";
  if (!repoPath) {
    errEl.textContent = "请先填写本地 Markdown 仓库路径。";
    return;
  }
  const res = await fetch("/api/probe-repo?path=" + encodeURIComponent(repoPath));
  const data = await res.json();
  if (!res.ok) {
    errEl.textContent = data.error || "探测失败";
    return;
  }
  const d = data.detected;
  applyDirModeState("onboard", "exp", d.experience_root, d.experience_dirs, d.experience_categories_enabled);
  applyDirModeState("onboard", "tpl", d.template_root, d.template_dirs, d.template_categories_enabled);
  onboardHasRepoConfig = Boolean(d.has_repo_config);
  onboardEditingDirs = false;

  const repoCard = document.getElementById("onboard-repo-cfg-card");
  const dirSection = document.getElementById("onboard-dir-section");
  const editBtn = document.getElementById("btn-onboard-edit-dirs");
  if (onboardHasRepoConfig) {
    const expText = formatOnboardDirSummary(d.experience_root, d.experience_dirs, "不按目录区分");
    const tplText = formatOnboardDirSummary(d.template_root, d.template_dirs, "无独立模板目录");
    document.getElementById("onboard-repo-cfg-summary").textContent =
      `已检测到 .exphub/repo.toml（经验：${expText} ｜ 模板：${tplText} ｜ 已启质检：${d.active_lint_rules || 0} 项），接入后将自动继承。`;
    repoCard.style.display = "flex";
    dirSection.style.display = "none";
    editBtn.textContent = "仍要修改目录";
    hintEl.textContent = "已跳过目录配置步，确认本机检索方式后点击「确认并接入」即可。";
  } else {
    repoCard.style.display = "none";
    dirSection.style.display = "grid";
    hintEl.textContent = `已探测子目录（${(data.subfolders || []).join(", ") || "无"}）并预填建议 — 请确认组织方式，不需要可直接选「不按目录区分」。`;
  }
}

async function submitOnboarding() {
  const errEl = document.getElementById("onboard-err");
  const btn = document.getElementById("btn-onboard-submit");
  const repoPath = document.getElementById("onboard-repo-input").value.trim();
  const mode = document.getElementById("onboard-mode-select").value;
  const watcherEnabled = document.getElementById("onboard-watcher-enabled").checked;
  const useFormDirs = !(onboardHasRepoConfig && !onboardEditingDirs);
  const dirs = readDirModePayload("onboard");
  errEl.textContent = "";
  if (!repoPath) {
    errEl.textContent = "请先填写本地 Markdown 仓库路径。";
    return;
  }
  btn.disabled = true;
  btn.textContent = "正在建索引...";
  try {
    const payload = {
      repo_path: repoPath,
      embedder_mode: mode,
      watcher_enabled: watcherEnabled,
      use_form_dirs: useFormDirs,
      ...(useFormDirs ? dirs : {}),
    };
    const res = await fetch("/api/onboard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    if (!res.ok) {
      errEl.textContent = data.error || "接入失败";
      return;
    }
    document.getElementById("onboarding-banner").style.display = "none";
    const unclsMsg = data.unclassified_count > 0 ? `，其中 ${data.unclassified_count} 篇待分类` : "";
    const repoCfgMsg = data.detected.has_repo_config ? "（已自动继承 .exphub/repo.toml）" : "";
    showToast(
      `接入完成${repoCfgMsg}！已索引 ${data.reindex.total_files} 篇文档${unclsMsg}（${data.reindex.latency_ms} ms）`,
      data.unclassified_count > 0 ? "warn" : "ok"
    );
    loadOverview();
    if (document.getElementById("tab-graph").classList.contains("active")) loadGraph();
    if (document.getElementById("tab-classify").classList.contains("active")) loadClassifications();
    if (document.getElementById("tab-lint").classList.contains("active")) loadLintAndRules(false);
    if (document.getElementById("tab-template").classList.contains("active")) loadEntryTemplate(false, { preserveDraft: false });
    if (document.getElementById("tab-guidance").classList.contains("active")) loadGuidance();
    if (document.getElementById("tab-sync").classList.contains("active")) loadSyncPreview();
  } finally {
    btn.disabled = false;
    btn.textContent = "确认并接入";
  }
}

// 经验模板页（对应 MCP get_entry_template / <repo>/.exphub/entry-template.md）
