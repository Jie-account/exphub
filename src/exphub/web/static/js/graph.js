// 知识图谱分层可视化、文档全文弹窗与反馈上报

const GRAPH_KIND_META = {
  meta:         { label: "仓库元数据", color: "#fbbf24", bg: "rgba(251,191,36,0.12)" },
  experience:   { label: "经验正文",   color: "#34d399", bg: "rgba(52,211,153,0.12)" },
  template:     { label: "复用模板",   color: "#a78bfa", bg: "rgba(167,139,250,0.12)" },
  unclassified: { label: "待分类",     color: "#fb923c", bg: "rgba(251,146,60,0.12)" },
};
let graphCache = null;
const graphEnabledKinds = { meta: true, experience: true, template: true, unclassified: true };

async function loadGraph() {
  const res = await fetch("/api/graph");
  graphCache = await res.json();

  const catSelect = document.getElementById("graph-cat-filter");
  const currentCat = catSelect.value;
  const cats = [...new Set(graphCache.nodes.filter(n => n.kind === "experience" && n.category).map(n => n.category))].sort();
  const showCats = Boolean(graphCache.experience_categories_enabled) && cats.length > 0;
  catSelect.style.display = showCats ? "inline-block" : "none";
  if (showCats) {
    catSelect.innerHTML = `<option value="">全部分类 (${cats.length})</option>` +
      cats.map(c => `<option value="${esc(c)}">${esc(c)}</option>`).join("");
    catSelect.value = cats.includes(currentCat) ? currentCat : "";
  } else {
    catSelect.innerHTML = `<option value="">全部分类</option>`;
    catSelect.value = "";
  }

  renderGraphLegend();
  renderGraphSvg();
}

function renderGraphLegend() {
  if (!graphCache) return;
  const counts = { meta: 0, experience: 0, template: 0, unclassified: 0 };
  graphCache.nodes.forEach(n => { if (counts[n.kind] !== undefined) counts[n.kind]++; });
  document.getElementById("graph-legend").innerHTML = Object.entries(GRAPH_KIND_META)
    .filter(([kind]) => kind !== "unclassified" || counts.unclassified > 0)
    .map(([kind, meta]) => `
    <span class="legend-chip ${graphEnabledKinds[kind] ? "" : "off"}" onclick="toggleGraphKind('${kind}')">
      <span class="legend-dot" style="background:${meta.color}"></span>
      <span>${esc(meta.label)}</span>
      <span class="mono" style="color:var(--muted)">(${counts[kind] || 0})</span>
    </span>
  `).join("");
}

function toggleGraphKind(kind) {
  graphEnabledKinds[kind] = !graphEnabledKinds[kind];
  renderGraphLegend();
  renderGraphSvg();
}

function renderGraphSvg() {
  if (!graphCache) return;
  const crossOnly = document.getElementById("graph-cross-only").checked;
  const catFilter = document.getElementById("graph-cat-filter").value;

  const visibleNodes = graphCache.nodes.filter(n => {
    if (!graphEnabledKinds[n.kind]) return false;
    if (catFilter && n.kind === "experience" && n.category !== catFilter) return false;
    return true;
  });
  const visibleIds = new Set(visibleNodes.map(n => n.id));
  const visibleEdges = graphCache.edges.filter(e => {
    if (!visibleIds.has(e.source) || !visibleIds.has(e.target)) return false;
    if (crossOnly && e.kind === "hierarchy") return false;
    return true;
  });

  const hierCount = visibleEdges.filter(e => e.kind === "hierarchy").length;
  const crossCount = visibleEdges.filter(e => e.kind === "cross_ref").length;
  document.getElementById("graph-meta").textContent =
    `${visibleNodes.length} 节点 · ${hierCount} 索引导航 · ${crossCount} 交叉引用`;

  const CANVAS_W = 1160;
  const PAD_X = 28;
  const COL_GAP = 38;
  const NODE_H = 30;
  const NODE_GAP = 10;
  const TOP_Y = 58;

  const tierLists = {
    0: visibleNodes.filter(n => n.tier === 0).sort((a, b) => a.id.localeCompare(b.id)),
    1: visibleNodes.filter(n => n.tier === 1).sort((a, b) => a.category.localeCompare(b.category)),
    2: visibleNodes.filter(n => n.tier === 2),
    3: visibleNodes.filter(n => n.tier === 3).sort((a, b) => a.label.localeCompare(b.label)),
    4: visibleNodes.filter(n => n.tier === 4).sort((a, b) => a.label.localeCompare(b.label)),
  };
  const TIER_META = {
    0: { title: "仓库元数据", weight: 0.78 },
    1: { title: "索引导航", weight: 1.0 },
    2: { title: "经验正文", weight: 1.82 },
    3: { title: "复用模板", weight: 1.05 },
    4: { title: "待分类", weight: 1.0 },
  };

  const activeTiers = [0, 1, 2, 3, 4].filter(t => tierLists[t].length > 0);
  const svg = document.getElementById("graph-svg");
  if (activeTiers.length === 0) {
    svg.setAttribute("viewBox", `0 0 ${CANVAS_W} 240`);
    svg.style.height = "240px";
    svg.innerHTML = `<text x="${CANVAS_W / 2}" y="120" text-anchor="middle" fill="#94a3b8" font-size="14">当前筛选条件下暂无可展示文档节点</text>`;
    return;
  }

  const pos = {};
  const groupBoxes = [];
  const headers = [];
  let maxEndY = 320;

  const useExpGroups = Boolean(graphCache.experience_categories_enabled) &&
    tierLists[2].some(n => Boolean(n.category));

  // Special clean layout for flat repositories containing only experience entries
  if (activeTiers.length === 1 && activeTiers[0] === 2) {
    if (useExpGroups) {
      const byCat = {};
      tierLists[2].forEach(n => { const k = n.category || "root"; (byCat[k] = byCat[k] || []).push(n); });
      const sortedCats = Object.keys(byCat).sort((a, b) => byCat[b].length - byCat[a].length || a.localeCompare(b));
      const colCount = sortedCats.length >= 2 ? 2 : 1;
      const usableW = CANVAS_W - PAD_X * 2 - COL_GAP * (colCount - 1);
      const colW = Math.floor(usableW / colCount);
      const colY = Array(colCount).fill(TOP_Y + 6);
      for (let c = 0; c < colCount; c++) {
        const cx = PAD_X + c * (colW + COL_GAP);
        headers.push({ x: cx, w: colW, title: colCount === 1 ? "经验正文" : `经验正文 · 分栏 ${c + 1}` });
      }
      sortedCats.forEach(cat => {
        const targetCol = colCount === 1 ? 0 : (colY[0] <= colY[1] ? 0 : 1);
        const cx = PAD_X + targetCol * (colW + COL_GAP);
        const items = byCat[cat].sort((a, b) => (b.heat || 0) - (a.heat || 0) || a.label.localeCompare(b.label));
        const boxTop = colY[targetCol];
        let y = boxTop + 28;
        items.forEach(n => {
          pos[n.id] = { x: cx + 10, y, w: colW - 20, h: NODE_H, tier: 2 };
          y += NODE_H + 8;
        });
        const boxHeight = (y - boxTop) + 6;
        groupBoxes.push({ x: cx, y: boxTop, w: colW, h: boxHeight, label: `${cat} (${items.length})` });
        colY[targetCol] = y + 16;
      });
      maxEndY = Math.max(maxEndY, ...colY);
    } else {
      const items = [...tierLists[2]].sort((a, b) => (b.heat || 0) - (a.heat || 0) || a.label.localeCompare(b.label));
      const colCount = items.length >= 8 ? 2 : 1;
      const usableW = CANVAS_W - PAD_X * 2 - COL_GAP * (colCount - 1);
      const colW = Math.floor(usableW / colCount);
      const colY = Array(colCount).fill(TOP_Y + 12);
      for (let c = 0; c < colCount; c++) {
        const cx = PAD_X + c * (colW + COL_GAP);
        headers.push({ x: cx, w: colW, title: colCount === 1 ? "经验正文" : `经验正文 · 分栏 ${c + 1}` });
      }
      items.forEach((n, idx) => {
        const targetCol = colCount === 1 ? 0 : (idx % colCount);
        const cx = PAD_X + targetCol * (colW + COL_GAP);
        pos[n.id] = { x: cx, y: colY[targetCol], w: colW, h: NODE_H, tier: 2 };
        colY[targetCol] += NODE_H + NODE_GAP + 2;
      });
      maxEndY = Math.max(maxEndY, ...colY.map(v => v + 24));
    }
  } else {
    // Adaptive N-column layout hiding any empty tiers cleanly
    const totalWeight = activeTiers.reduce((acc, t) => acc + TIER_META[t].weight, 0);
    const usableW = CANVAS_W - PAD_X * 2 - COL_GAP * (activeTiers.length - 1);
    const colGeom = {};
    let curX = PAD_X;
    activeTiers.forEach((t, idx) => {
      const w = idx === activeTiers.length - 1
        ? (CANVAS_W - PAD_X - curX)
        : Math.round((usableW * TIER_META[t].weight) / totalWeight);
      colGeom[t] = { x: curX, w };
      headers.push({ x: curX, w, title: TIER_META[t].title });
      curX += w + COL_GAP;
    });

    activeTiers.forEach(t => {
      const g = colGeom[t];
      if (t !== 2 || !useExpGroups) {
        let y = TOP_Y + 12;
        const list = t === 2
          ? [...tierLists[2]].sort((a, b) => (b.heat || 0) - (a.heat || 0) || a.label.localeCompare(b.label))
          : tierLists[t];
        list.forEach(n => {
          pos[n.id] = { x: g.x, y, w: g.w, h: NODE_H, tier: t };
          y += NODE_H + NODE_GAP + 4;
        });
        maxEndY = Math.max(maxEndY, y + 30);
      } else {
        const byCat = {};
        tierLists[2].forEach(n => { const k = n.category || "root"; (byCat[k] = byCat[k] || []).push(n); });
        const sortedCats = Object.keys(byCat).sort((a, b) => byCat[b].length - byCat[a].length || a.localeCompare(b));
        let y2 = TOP_Y + 6;
        sortedCats.forEach(cat => {
          const items = byCat[cat].sort((a, b) => (b.heat || 0) - (a.heat || 0) || a.label.localeCompare(b.label));
          const boxTop = y2;
          y2 += 28;
          items.forEach(n => {
            pos[n.id] = { x: g.x + 10, y: y2, w: g.w - 20, h: NODE_H, tier: 2 };
            y2 += NODE_H + 8;
          });
          const boxHeight = (y2 - boxTop) + 6;
          groupBoxes.push({ x: g.x, y: boxTop, w: g.w, h: boxHeight, label: `${cat} (${items.length})` });
          y2 += 16;
        });
        maxEndY = Math.max(maxEndY, y2 + 24);
      }
    });
  }

  const totalH = Math.max(420, maxEndY);
  svg.setAttribute("viewBox", `0 0 ${CANVAS_W} ${totalH}`);
  svg.style.height = `${totalH}px`;

  const headerSvg = headers.map(h => `
    <g>
      <rect x="${h.x}" y="12" width="${h.w}" height="28" rx="6" fill="#1e293b" stroke="#334155" stroke-width="1"/>
      <text x="${h.x + h.w / 2}" y="30" text-anchor="middle" fill="#94a3b8" font-size="12" font-weight="600">${esc(h.title)}</text>
    </g>`).join("");

  const groupSvg = groupBoxes.map(b => `
    <g>
      <rect x="${b.x}" y="${b.y}" width="${b.w}" height="${b.h}" rx="10"
            fill="rgba(30,41,59,0.55)" stroke="#334155" stroke-dasharray="4 3" stroke-width="1"/>
      <text x="${b.x + 12}" y="${b.y + 18}" fill="#94a3b8" font-size="11" font-weight="600">${esc(b.label)}</text>
    </g>`).join("");

  const defsSvg = `
    <defs>
      <marker id="arrow-hier" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
        <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#64748b"/>
      </marker>
      <marker id="arrow-cross" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
        <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#22d3ee"/>
      </marker>
    </defs>`;

  const edgeSvg = visibleEdges.map((e, idx) => {
    const a = pos[e.source], b = pos[e.target];
    if (!a || !b) return "";
    const isCross = e.kind === "cross_ref";
    let d = "";
    if (Math.abs(a.x - b.x) < 10) {
      const x1 = a.x + a.w, y1 = a.y + a.h / 2;
      const x2 = b.x + b.w, y2 = b.y + b.h / 2;
      const arcOffset = Math.min(64, 24 + Math.abs(y2 - y1) * 0.14);
      d = `M ${x1} ${y1} C ${x1 + arcOffset} ${y1}, ${x2 + arcOffset} ${y2}, ${x2} ${y2}`;
    } else if (a.x < b.x) {
      const x1 = a.x + a.w, y1 = a.y + a.h / 2;
      const x2 = b.x, y2 = b.y + b.h / 2;
      const mx = (x1 + x2) / 2;
      d = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
    } else {
      const x1 = a.x, y1 = a.y + a.h / 2;
      const x2 = b.x + b.w, y2 = b.y + b.h / 2;
      const mx = (x1 + x2) / 2;
      d = `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`;
    }
    return `<path class="g-edge" data-edge-idx="${idx}" data-source="${esc(e.source)}" data-target="${esc(e.target)}"
              d="${d}" fill="none"
              stroke="${isCross ? '#22d3ee' : '#64748b'}"
              stroke-width="${isCross ? '1.6' : '1.15'}"
              stroke-dasharray="${isCross ? '5 3' : ''}"
              opacity="${isCross ? '0.85' : '0.45'}"
              marker-end="url(#${isCross ? 'arrow-cross' : 'arrow-hier'})" />`;
  }).join("");

  function truncateGraphLabel(text, boxWidth, hasBadge) {
    const usablePx = Math.max(80, boxWidth - (hasBadge ? 64 : 34));
    const maxUnits = usablePx / 6.6; // ~6.6px per ASCII char, ~12.4px per CJK char at 12px font
    let used = 0;
    let out = "";
    for (const ch of text) {
      const w = ch.charCodeAt(0) > 127 ? 1.88 : 1.0;
      if (used + w > maxUnits - 1.5) return out + "…";
      out += ch;
      used += w;
    }
    return out;
  }

  const nodeSvg = visibleNodes.map(n => {
    const p = pos[n.id];
    if (!p) return "";
    const meta = GRAPH_KIND_META[n.kind] || { color: "#94a3b8", bg: "rgba(148,163,184,0.12)" };
    const label = truncateGraphLabel(n.label, p.w, n.heat > 0);
    const heatBadge = n.heat > 0
      ? `<rect x="${p.x + p.w - 30}" y="${p.y + 6}" width="24" height="18" rx="9" fill="rgba(52,211,153,0.22)"/>
         <text x="${p.x + p.w - 18}" y="${p.y + 19}" text-anchor="middle" fill="#34d399" font-size="10" font-weight="700">${n.heat}</text>`
      : "";
    return `
      <g class="g-node" data-node-id="${esc(n.id)}"
         onmouseenter="highlightGraphNode('${esc(n.id)}')"
         onmouseleave="clearGraphHighlight()"
         onclick="openDoc('${esc(n.id)}')">
        <rect x="${p.x}" y="${p.y}" width="${p.w}" height="${p.h}" rx="7"
              fill="#0f172a" stroke="${meta.color}" stroke-width="${n.heat > 0 ? '1.8' : '1.1'}"/>
        <circle cx="${p.x + 12}" cy="${p.y + p.h / 2}" r="4.2" fill="${meta.color}"/>
        <text x="${p.x + 22}" y="${p.y + 19}" fill="#e2e8f0" font-size="12">${esc(label)}</text>
        ${heatBadge}
        <title>${esc(n.id)}&#10;类型: ${esc(meta.label)}${n.category ? ` | 分类: ${esc(n.category)}` : ""} | 入度: ${n.in_degree} | 出度: ${n.out_degree} | 命中热度: ${n.heat}</title>
      </g>`;
  }).join("");

  svg.innerHTML = defsSvg + headerSvg + groupSvg + edgeSvg + nodeSvg;
}

function highlightGraphNode(nodeId) {
  if (!graphCache) return;
  const node = graphCache.nodes.find(n => n.id === nodeId);
  const neighborIds = new Set([nodeId]);
  document.querySelectorAll("#graph-svg .g-edge").forEach(el => {
    const s = el.getAttribute("data-source");
    const t = el.getAttribute("data-target");
    if (s === nodeId || t === nodeId) {
      neighborIds.add(s);
      neighborIds.add(t);
      el.classList.remove("g-dim");
      el.classList.add("g-highlight");
      el.setAttribute("stroke-width", "2.4");
    } else {
      el.classList.add("g-dim");
      el.classList.remove("g-highlight");
    }
  });
  document.querySelectorAll("#graph-svg .g-node").forEach(el => {
    const id = el.getAttribute("data-node-id");
    if (neighborIds.has(id)) {
      el.classList.remove("g-dim");
      el.classList.add("g-highlight");
    } else {
      el.classList.add("g-dim");
      el.classList.remove("g-highlight");
    }
  });
  if (node) {
    const meta = GRAPH_KIND_META[node.kind] || { label: node.kind };
    const namePart = node.label === node.id
      ? `<strong>${esc(node.id)}</strong>`
      : `<strong>${esc(node.label)}</strong> · ${esc(node.id)}`;
    const tagPart = node.category ? `${esc(meta.label)} | ${esc(node.category)}` : esc(meta.label);
    document.getElementById("graph-inspector").innerHTML =
      `<span>${namePart}</span>` +
      `<span>[${tagPart}] 被引用=${node.in_degree} · 引用=${node.out_degree} · 热度=${node.heat}</span>`;
  }
}

function clearGraphHighlight() {
  document.querySelectorAll("#graph-svg .g-edge").forEach(el => {
    el.classList.remove("g-dim", "g-highlight");
    const isDash = Boolean(el.getAttribute("stroke-dasharray"));
    el.setAttribute("stroke-width", isDash ? "1.6" : "1.15");
  });
  document.querySelectorAll("#graph-svg .g-node").forEach(el => {
    el.classList.remove("g-dim", "g-highlight");
  });
  document.getElementById("graph-inspector").innerHTML =
    `<span>提示：将鼠标悬停在任意节点上可高亮其上下游引用关系，点击图例色块可按类型显隐节点。</span><span></span>`;
}

document.getElementById("graph-cross-only").addEventListener("change", renderGraphSvg);
document.getElementById("graph-cat-filter").addEventListener("change", renderGraphSvg);

// Document Modal
async function openDoc(docId) {
  const res = await fetch("/api/document?id=" + encodeURIComponent(docId));
  if (!res.ok) return;
  const doc = await res.json();
  activeDocId = doc.doc_id;
  document.getElementById("modal-title").textContent = doc.title;
  document.getElementById("modal-id").textContent = `${doc.doc_id} · ${doc.category} · ${doc.verification_status}`;
  document.getElementById("modal-content").textContent = doc.content;
  document.getElementById("doc-modal").classList.add("open");
}

async function sendFeedback(outcome) {
  if (!activeDocId) return;
  await fetch("/api/feedback", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entry_id: activeDocId, outcome }),
  });
  document.getElementById("doc-modal").classList.remove("open");
  loadOverview();
}

document.getElementById("modal-close").addEventListener("click", () => {
  document.getElementById("doc-modal").classList.remove("open");
});

// Agent Instructions (Guidance) + Multi-Harness Sync
