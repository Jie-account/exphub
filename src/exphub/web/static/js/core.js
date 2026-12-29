// 核心全局状态、提示条、通用格式化与标签页导航

const maintenancePrompt = document.querySelector('meta[name="exphub-maintenance"]').content;

let activeDocId = null;
let guidanceData = null;
let syncPreviewData = null;
let configState = null;
let selectedEmbedderMode = "none";
let lastLintFindings = [];
let toastTimer = null;

function showToast(text, kind = "ok") {
  const box = document.getElementById("app-toast");
  box.textContent = text;
  box.className = "toast-box open " + kind;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.classList.remove("open"); }, 3800);
}
document.getElementById("app-toast").addEventListener("click", () => {
  document.getElementById("app-toast").classList.remove("open");
});

function nowTimeLabel() {
  const d = new Date();
  return [d.getHours(), d.getMinutes(), d.getSeconds()].map(n => String(n).padStart(2, "0")).join(":");
}

function esc(str) {
  return String(str ?? "").replace(/[&<>"']/g, s => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]));
}

function jsAttr(str) {
  return esc(String(str ?? "").replace(/\\/g, "\\\\").replace(/'/g, "\\'"));
}

function formatModePill(mode, loaded) {
  if (mode === "none") return "纯词法检索";
  if (mode === "local") return loaded ? "本地语义混合 · 模型就绪" : "本地语义混合 · 模型待机";
  if (mode === "api") return "云端向量混合";
  return mode;
}

let lastLintActiveRuleCount = 0;

function formatSearchModeLabel(modeUsed) {
  if (modeUsed === "fts_only") return "纯词法检索 (FTS5)";
  if (modeUsed === "hybrid(local)") return "本地语义混合 (FTS5 + ONNX)";
  if (modeUsed === "hybrid(api)") return "云端向量混合 (FTS5 + API)";
  return modeUsed || "-";
}

function formatCategoryLabel(cat) {
  return cat === "workflow" ? "执行技能" : "行为准则";
}

function formatTargetBadge(t) {
  if (t === "*") return "全部 (*)";
  if (t === "codex") return "Codex";
  if (t === "antigravity") return "Antigravity";
  return t;
}

function switchTab(tabName) {
  document.querySelectorAll("nav button").forEach(b => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.id === "tab-" + tabName));
  if (tabName === "overview") loadOverview();
  if (tabName === "lint") loadLintAndRules(false);
  if (tabName === "template") loadEntryTemplate();
  if (tabName === "graph") loadGraph();
  if (tabName === "classify") loadClassifications();
  if (tabName === "guidance") loadGuidance();
  if (tabName === "sync") loadSyncPreview();
}

document.querySelectorAll("nav button").forEach(btn => {
  btn.addEventListener("click", () => switchTab(btn.dataset.tab));
});

function updateClassifyNavBadge(unclassifiedCount) {
  const btn = document.getElementById("nav-tab-classify");
  if (!btn) return;
  btn.textContent = unclassifiedCount > 0 ? `文档分类 (${unclassifiedCount})` : "文档分类";
}
