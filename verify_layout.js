/* 保存済みセッションの実グラフで、地図の見やすさを検証する。API・ブラウザ不要。
 *
 *     node verify_layout.js sessions/20260816-162024 [sessions/... ...]
 *     node verify_layout.js --all          # thoughtspace.json を持つ全セッション
 *     node verify_layout.js --latest 5     # 新しい順に5件
 *     node verify_layout.js --json ...     # 機械可読の出力
 *
 * sessions/<dir>/thoughtspace.json（export_state。first_rev つき）を読み、
 * 会話の進行どおりに（first_rev の順で）ノードを足しながら、5つの表示モード
 * すべてで app.js の**実物の配置アルゴリズム**を実行する。検査するのは:
 *
 *   - ラベルまで含めた矩形の重なり（overlappingPairs と同じ物差し）
 *   - 全体の縦横比（画面 1600x900 から 2.8 倍以上外れたら「細長」）
 *   - 収めるのに要する縮尺（MIN_FIT_ZOOM を割ったら「小さすぎ」）
 *
 * ラベルの矩形はヘッドレスでは測れない（canvas が無い）ので、ブラウザと同じ
 * 折り返し（displayLabel）とフォント指定から決定的に近似し、cytoscape の
 * boundingBox を差し替える。separateOverlaps などの実アルゴリズムは、その
 * 近似矩形の上でそのまま動く。
 *
 * test_mindmap.js と同じく app.js から関数ソースを名前で切り出す。
 * **関数名を変えたらこのファイルも直すこと。** */
const fs = require("fs");
const path = require("path");

const ROOT = __dirname;
const cytoscape = require(path.join(ROOT, "web/vendor/cytoscape.min.js"));
// fcose の UMD は "cose-base" / "layout-base" をモジュール名で require する。
// どちらも vendor に同梱してあるので、名前をそこへ解決させる。
const Module = require("module");
const origResolve = Module._resolveFilename;
Module._resolveFilename = function (request, ...rest) {
  if (request === "cose-base") return path.join(ROOT, "web/vendor/cose-base.js");
  if (request === "layout-base") return path.join(ROOT, "web/vendor/layout-base.js");
  return origResolve.call(this, request, ...rest);
};
let fcoseAvailable = true;
try {
  cytoscape.use(require(path.join(ROOT, "web/vendor/cytoscape-fcose.js")));
} catch (e) {
  fcoseAvailable = false;
}
const src = fs.readFileSync(path.join(ROOT, "web/app.js"), "utf8");

function cut(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`app.js に関数が見つからない: ${name}`);
  let i = src.indexOf("{", start);
  let depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === "{") depth++;
    else if (src[i] === "}") { depth--; if (!depth) break; }
  }
  return src.slice(start, i + 1);
}
function cutConst(name) {
  const m = src.match(new RegExp(`(?:const|let) ${name} = [^;]+;`));
  if (!m) throw new Error(`app.js に定数が見つからない: ${name}`);
  return m[0];
}

/* 画面の想定サイズ。検証の物差しなので固定でよい。 */
const SCREEN_W = 1600;
const SCREEN_H = 900;
const STRETCH_LIMIT = 2.8;   // app.js の線状つぶれ検査と同じ閾値

/* ------------------------------------------------------------------ */
/* ラベル込み矩形の近似モデル                                            */
/* ------------------------------------------------------------------ */

/* 文字幅の近似: 全角 ≈ フォントサイズ、半角 ≈ 0.6 倍。 */
function textWidth(text, fontSize) {
  let w = 0;
  for (const ch of text) {
    w += ch.codePointAt(0) > 0x2e7f ? fontSize : fontSize * 0.62;
  }
  return w;
}

/* ブラウザのスタイル（app.js のセレクタ）と同じ大きさの決め方。 */
function nodeBoxModel(n, includeLabels) {
  const p = n.position();
  const imp = Math.max(0, Math.min(1, n.data("importance") || 0));
  if (n.hasClass("mindmap") || n.hasClass("outline")) {
    // 箱型: ラベルを中に収める（width/height: "label" + padding 7px）。
    // 箇条書きの項目も同じ形（大項目だけ文字が大きい）。
    const fs = n.hasClass("outline")
      ? (n.hasClass("outline-root") ? 15 + 3 * imp : 11 + 3 * imp)
      : 10 + 4 * imp;
    // 箇条書きは見出しも行も広い折り返し（displayTitle）で描かれる。
    // 実物と同じデータで測らないと、幅を過小に見積もって重なりを見逃す。
    const wide = n.hasClass("outline")
      ? (n.data("displayTitle") || n.data("displayWide"))
      : n.data("displayWide");
    const lines = String(wide || n.data("label") || "").split("\n");
    const w = Math.max(20, ...lines.map((l) => textWidth(l, fs))) + 18;
    const h = lines.length * fs * 1.25 + 18;
    return { x1: p.x - w / 2, y1: p.y - h / 2, x2: p.x + w / 2, y2: p.y + h / 2, w, h };
  }
  const focus = n.hasClass("focus");
  const topic = n.data("type") === "topic";
  const external = !!n.data("external");
  let nw;
  let nh;
  let fs;
  if (focus) { nw = nh = 54 + 30 * imp; fs = 13; }
  else if (topic) { nw = nh = 38 + 18 * imp; fs = 12; }
  else if (external) { nw = 34 + 16 * imp; nh = 24 + 10 * imp; fs = 11; }
  else { nw = nh = 20 + 20 * imp; fs = 12; }
  if (!includeLabels) {
    return { x1: p.x - nw / 2, y1: p.y - nh / 2, x2: p.x + nw / 2, y2: p.y + nh / 2, w: nw, h: nh };
  }
  // ラベルはノードの下（text-valign: bottom、margin 5px）。
  const lines = String(n.data("display") || n.data("label") || "").split("\n");
  const tw = Math.max(0, ...lines.map((l) => textWidth(l, fs)));
  const th = lines.length * fs * 1.2;
  const w = Math.max(nw, tw);
  const h = nh + 5 + th;
  return { x1: p.x - w / 2, y1: p.y - nh / 2, x2: p.x + w / 2, y2: p.y + nh / 2 + 5 + th, w, h };
}

/* cytoscape の boundingBox を近似モデルへ差し替える（プロセス全体で1回）。
 * separateOverlaps / overlappingPairs / packComponents / fcose の
 * nodeDimensionsIncludeLabels が、この矩形の上でそのまま動く。 */
function patchBoundingBox(cy) {
  const proto = Object.getPrototypeOf(cy.collection());
  if (proto.__nsPatched) return;
  proto.__nsPatched = true;
  proto.boundingBox = function (opts) {
    const includeLabels = !opts || opts.includeLabels !== false;
    let x1 = Infinity;
    let y1 = Infinity;
    let x2 = -Infinity;
    let y2 = -Infinity;
    this.forEach((ele) => {
      const points = [];
      if (ele.isNode()) {
        points.push(nodeBoxModel(ele, includeLabels));
      } else {
        points.push(nodeBoxModel(ele.source(), false));
        points.push(nodeBoxModel(ele.target(), false));
      }
      points.forEach((b) => {
        x1 = Math.min(x1, b.x1);
        y1 = Math.min(y1, b.y1);
        x2 = Math.max(x2, b.x2);
        y2 = Math.max(y2, b.y2);
      });
    });
    if (x1 > x2) { x1 = y1 = x2 = y2 = 0; }
    return { x1, y1, x2, y2, w: x2 - x1, h: y2 - y1 };
  };
  proto.renderedBoundingBox = proto.boundingBox;
}

/* ------------------------------------------------------------------ */
/* app.js のアルゴリズムを積んだサンドボックス（モードごとに作り直す）      */
/* ------------------------------------------------------------------ */

function buildSandbox(cy, ui) {
  const code = [
    cutConst("WRAP_AT"),
    cutConst("NO_LINE_START"),
    cutConst("MINDMAP_WRAP_AT"),
    cutConst("OUTLINE_TITLE_WRAP_AT"),
    cutConst("OUTLINE_WRAP_BIAS"),
    cutConst("OUTLINE_ORPHAN_GRACE_MS"),
    "const outlineOrphanSince = new Map();",
    "const outlineRowSeen = new Set(); const outlineStagedAt = new Map(); let outlineStageTimer = 0;",
    "const outlineRetiredAt = new Map(); const OUTLINE_RETIRE_DOCK_MS = 30000;",
    "const everTopic = new Set();",
    "let outlinePullBudget = 0;",
    "let settlePass = false;",
    "let outlineStageForce = false;",
    "let screenFrozen = false; let frozenLayoutPending = false;",
    "const OUTLINE_STAGE_MS = 5000;",
    cutConst("MINDMAP_H_STEP"),
    cutConst("MINDMAP_V_SLOT"),
    cutConst("MINDMAP_RIGHT_WRAP"),
    cutConst("MINDMAP_FOLD_COLS"),
    cutConst("MINDMAP_RIGHT_COLS"),
    cutConst("MINDMAP_SPILL_ROWS"),
    cutConst("MINDMAP_SPILL_COLS"),
    cutConst("GHOST_SPAN_H"),
    cutConst("GHOST_SPAN_W"),
    cutConst("CLUSTER_CELL_X"),
    cutConst("CLUSTER_CELL_Y"),
    cutConst("CLUSTER_SEARCH_R"),
    cutConst("CENTRAL_MAX"),
    cutConst("INCREMENTAL_MAX_NEW"),
    cutConst("MIN_FIT_ZOOM"),
    // 追記型モードの記憶（app.js のトップレベル変数と同じもの）
    "const mindmapSeen = new Map(); let mindmapSeq = 0; const mindmapSideOf = new Map();",
    "let mindmapRoot = \"\"; const mindmapParent = new Map(); const mindmapPos = new Map();",
    "const mindmapRoots = new Set();",
    "const animMs = (base) => base;   // アニメ倍率はハーネスでは等倍",
    "let layoutToken = 1; let runningLayout = null; const LAYOUT_SETTLE_MS = 1;",
    // 見張りの合わせ直し抑制（app.js のトップレベル変数と同じもの）
    "const WATCHDOG_FIT_HOLD_MS = 90000; let lastGestureAt = 0;",
    // 視点合わせは検証の対象外（縮尺は自前で測る）
    "const mindmapFit = () => {}; const fitView = () => {}; const updateZoomLimit = () => {};",
    // 出現待ちの解除（app.js の revealEntering）。配置の検証には関係しない。
    "const revealEntering = () => {};",
    cut("displayLabel"),
    cut("centralElements"),
    cut("overlappingPairs"),
    cut("separateOverlaps"),
    cut("hardResolveOverlaps"),
    cut("resolveOverlaps"),
    cut("packComponents"),
    cut("compactIfSprawled"),
    cut("mapLost"),
    cut("viewportOverflows"),
    cut("overflowNeedsViewportFix"),
    cut("layoutMode"),
    cut("mindmapEnabled"),
    cut("rightOnlyMode"),
    cut("clusterMode"),
    cut("mindmapReset"),
    cut("evictGhostSeats"),
    cut("buildMindmapTree"),
    cut("syncTreeEdges"),
    cut("clearTreeDecorations"),
    cut("runMindmapLayout"),
    cut("runClusterLayout"),
    // 箇条書き（outline）モード
    cutConst("OUTLINE_INDENT"),
    cutConst("OUTLINE_ROW"),
    cutConst("OUTLINE_ROW_GAP"),
    cutConst("OUTLINE_GROUP_GAP"),
    cutConst("OUTLINE_BOX_PAD"),
    cutConst("OUTLINE_TITLE_PAD"),
    cutConst("OUTLINE_MISC_ID"),
    cutConst("OUTLINE_BOX_PREFIX"),
    cutConst("OUTLINE_SLOT_STEP_W"),
    cutConst("OUTLINE_SLOT_STEP_H"),
    cutConst("OUTLINE_GROUP_WRAP"),
    cutConst("ENTER_MS"),
    // 箇条書きの追記型の記憶（app.js のトップレベル変数と同じもの）
    "const outlineRowSizes = new Map(); const outlineSlots = new Map(); let outlineColumns = []; let outlineColX = []; let outlineMiscRight = null;",
    "let layoutDeferred = false; let convEverActive = false; let convLastActiveAt = 0;",
    "const convSpeaking = {user:false, assistant:false}; function conversationLive(){ return true; }",
    "const outlineParentMem = new Map(); const outlineRootMem = new Set();",
    "const outlineAttachMem = new Map(); let outlineAttachSeq = 0;",
    cut("outlineReset"),
    "const t = (ja) => ja;   // 仮の大項目の名前（ハーネスは日本語のまま）",
    cut("markEntering"),
    cut("outlineMode"),
    cut("outlineHeadType"),
    cut("buildOutlineForest"),
    cut("syncOutlineGhost"),
    cut("clearOutlineDecorations"),
    cut("syncOutlineBoxes"),
    cut("outlineBoxOf"),
    cut("syncBoxMentions"),
    cut("removeOutlineBox"),
    cut("runOutlineLayout"),
    cut("applyPresetPositions"),
    "return { displayLabel, centralElements, overlappingPairs, separateOverlaps, " +
    "hardResolveOverlaps, resolveOverlaps, packComponents, compactIfSprawled, " +
    "runMindmapLayout, clearTreeDecorations, CENTRAL_MAX, INCREMENTAL_MAX_NEW, " +
    "MIN_FIT_ZOOM, MINDMAP_WRAP_AT, OUTLINE_TITLE_WRAP_AT, mindmapEnabled, " +
    "buildOutlineForest };",
  ].join("\n");
  const el = (id) => (id === "layout-mode" ? { value: ui.mode } : { checked: false });
  const documentStub = { visibilityState: "hidden" };
  return new Function("cy", "el", "document", "setTimeout", "console", code)(
    cy, el, documentStub, () => {}, { warn: () => {}, log: () => {} }
  );
}

/* ------------------------------------------------------------------ */
/* 中心 / 周辺の振り分け（updateTiers の要点だけ）                        */
/* ------------------------------------------------------------------ */

/* オフラインでは言及・注視のクラスが無いので、直近の抽出で増えたノードを
 * 焦点・言及の代役（アンカー）にする。実物の updateTiers と同じく、
 * アンカー＋隣接は必ず中心、枠の残りは重要度順、超過はアンカー以外から落とす。 */
function applyTiers(cy, api, freshIds) {
  const all = cy.nodes();
  // 板書系モードは帯を使わない（実物の updateTiers と同じ。全ノードが中心）。
  if (api.mindmapEnabled()) {
    all.forEach((n) => n.toggleClass("peripheral", false));
    return;
  }
  const anchorSet = new Set();
  all.forEach((n) => {
    if (n.data("type") === "topic" || n.data("pinned") || freshIds.has(n.id()) || n.hasClass("focus")) {
      anchorSet.add(n.id());
    }
  });
  const central = new Set(anchorSet);
  all.forEach((n) => {
    if (anchorSet.has(n.id())) {
      n.neighborhood("node").forEach((m) => central.add(m.id()));
    }
  });
  const byImp = (nodes) => nodes.sort(
    (a, b) => (b.data("importance") || 0) - (a.data("importance") || 0)
  );
  if (central.size === 0) {
    byImp(all.toArray()).slice(0, api.CENTRAL_MAX).forEach((n) => central.add(n.id()));
  }
  if (central.size < api.CENTRAL_MAX) {
    for (const n of byImp(all.toArray())) {
      if (central.size >= api.CENTRAL_MAX) break;
      central.add(n.id());
    }
  }
  if (central.size > api.CENTRAL_MAX) {
    const droppable = byImp(all.toArray().filter(
      (n) => central.has(n.id()) && !anchorSet.has(n.id())
    )).reverse();
    for (const n of droppable) {
      if (central.size <= api.CENTRAL_MAX) break;
      central.delete(n.id());
    }
  }
  // 画面だけの飾り（箇条書きのグループ枠・仮の大項目）は帯へ落とさない
  // （実物の updateTiers と同じ扱い）。
  all.forEach((n) => {
    if (n.data("outlineBox") || n.data("outlineGhost")) central.add(n.id());
  });
  all.forEach((n) => n.toggleClass("peripheral", !central.has(n.id())));
}

/* ------------------------------------------------------------------ */
/* ネットワークモード（fcose ＋ app.js の後処理パイプライン）              */
/* ------------------------------------------------------------------ */

function fcoseOptions(randomize, anchored) {
  const options = {
    name: fcoseAvailable ? "fcose" : "cose",
    animate: false,
    randomize,
    fit: false,
    padding: 60,
    nodeRepulsion: 160000,
    idealEdgeLength: 180,
    edgeElasticity: 0.4,
    nestingFactor: 0.2,
    gravity: 0.22,
    gravityRangeCompound: 1.2,
    gravityCompound: 1.6,
    numIter: 2500,
    nodeDimensionsIncludeLabels: true,
    uniformNodeDimensions: false,
  };
  if (anchored && anchored.length) options.fixedNodeConstraint = anchored;
  return options;
}

async function runLayoutOnce(eles, options) {
  const layout = eles.layout(options);
  const done = layout.promiseOn("layoutstop");
  layout.run();
  await done;
}

/* runLayout の layoutstop パイプラインの再現:
 * fcose → 分離 → 塊詰め → 圧縮 → 細長なら散らして一度だけ組み直し →
 * 重なりが残れば組み直し → それでも残れば最終手段。 */
async function networkStep(cy, api, freshIds, first) {
  api.clearTreeDecorations();
  // 新しいノードは隣接の重心へ種を置く（placeNewNodes の要点）。
  let k = 0;
  freshIds.forEach((id) => {
    const n = cy.getElementById(id);
    if (n.empty()) return;
    const placed = n.neighborhood("node").filter((m) => !freshIds.has(m.id()));
    if (placed.nonempty()) {
      let sx = 0;
      let sy = 0;
      placed.forEach((m) => { sx += m.position().x; sy += m.position().y; });
      n.position({ x: sx / placed.length + 30 + (k % 3) * 17, y: sy / placed.length + (k % 5) * 13 });
    } else {
      n.position({ x: 120 * (k % 5), y: 90 * Math.floor(k / 5) });
    }
    k += 1;
  });

  const visible = api.centralElements();
  if (visible.nodes().empty()) return;
  const freshVisible = [...freshIds].filter(
    (id) => cy.getElementById(id).nonempty() && !cy.getElementById(id).hasClass("peripheral")
  );
  const incremental = !first && freshVisible.length > 0
    && freshVisible.length <= api.INCREMENTAL_MAX_NEW;
  const anchored = incremental
    ? visible.nodes().filter((n) => !freshVisible.includes(n.id()) && !n.isParent())
        .map((n) => ({ nodeId: n.id(), position: { ...n.position() } }))
    : [];
  await runLayoutOnce(visible, fcoseOptions(first, anchored));
  api.separateOverlaps();
  api.packComponents();
  api.compactIfSprawled();

  const bb = api.centralElements().boundingBox();
  const stretch = (bb.w / Math.max(1, bb.h)) / (SCREEN_W / SCREEN_H);
  if ((stretch > STRETCH_LIMIT || stretch < 1 / STRETCH_LIMIT)
      && api.centralElements().nodes().length > 3) {
    await runLayoutOnce(api.centralElements(), fcoseOptions(true, []));
    api.separateOverlaps();
    api.packComponents();
    api.compactIfSprawled();
  }
  if (api.overlappingPairs() > 0) {
    await runLayoutOnce(api.centralElements(), fcoseOptions(false, []));
    api.separateOverlaps();
    api.packComponents();
    if (api.overlappingPairs() > 0) api.hardResolveOverlaps();
  }
}

/* ------------------------------------------------------------------ */
/* 計測                                                                */
/* ------------------------------------------------------------------ */

function measure(api) {
  const eles = api.centralElements();
  const nodes = eles.nodes().filter((n) => !n.isParent());
  if (nodes.empty()) {
    return { nodes: 0, overlaps: 0, stretch: 1, zoom: 1 };
  }
  const bb = eles.boundingBox({ includeLabels: true });
  const overlaps = api.overlappingPairs();
  const stretch = (bb.w / Math.max(1, bb.h)) / (SCREEN_W / SCREEN_H);
  const zoom = Math.min(
    (SCREEN_W - 160) / Math.max(1, bb.w),
    (SCREEN_H - 160) / Math.max(1, bb.h),
    1.15
  );
  return { nodes: nodes.length, overlaps, stretch, zoom };
}

/* 違反と警告を分ける。ラベルの重なりと、縮尺が下限を割る（＝読めない）のは
 * 違反。細長は、それ自体では読めなくならない（マインドマップは左右に伸びる
 * 表示で、収まってさえいれば読める）ので、縮尺を実際に損ねている
 * （zoom < 0.7）ときだけ違反、それ以外は警告として報告する。 */
/* 「空白の箱」（見えている中身の行が1つも無いグループ枠）を数える。
 * 実際に報告された症状の回帰検査。ヘッドレスでは枠の実寸（スタイル）が
 * 測れないので、幾何ではなく**所属**（buildOutlineForest の親子）で判定:
 * 枠が立っているのに、見えている行（出現待ち・帯を除く）が見出し以外に
 * 1つも属していなければ空白の箱。 */
function countEmptyBoxes(cy, api) {
  if (!api.buildOutlineForest) return 0;
  const forest = api.buildOutlineForest();
  if (!forest) return 0;
  const rootOf = (id) => {
    let cur = id;
    for (let hop = 0; hop < 30; hop++) {
      const parent = forest.parentOf.get(cur);
      if (parent === undefined) return cur;
      cur = parent;
    }
    return cur;
  };
  const visibleMembers = new Map();   // rootId -> 見えている中身の行数
  cy.nodes().forEach((n) => {
    if (n.data("outlineBox") || n.data("outlineGhost")) return;
    if (n.hasClass("peripheral") || n.hasClass("entering")) return;
    const root = rootOf(n.id());
    if (root === n.id()) return;      // 見出し自身は中身に数えない
    visibleMembers.set(root, (visibleMembers.get(root) || 0) + 1);
  });
  let empty = 0;
  cy.nodes("[?outlineBox]").forEach((box) => {
    const rootId = box.id().slice("__outline_box__".length);
    if ((visibleMembers.get(rootId) || 0) < 1) empty += 1;
  });
  return empty;
}

function verdicts(metrics, minFitZoom) {
  const bad = [];
  const warn = [];
  if (metrics.overlaps > 0) bad.push(`重なり${metrics.overlaps}組`);
  if (metrics.zoom < minFitZoom) bad.push(`縮尺 ${metrics.zoom.toFixed(2)} < ${minFitZoom}`);
  const shape = metrics.stretch > STRETCH_LIMIT
    ? `横長 x${metrics.stretch.toFixed(1)}`
    : metrics.stretch < 1 / STRETCH_LIMIT
      ? `縦長 x${(1 / metrics.stretch).toFixed(1)}`
      : "";
  if (shape) (metrics.zoom < 0.7 ? bad : warn).push(shape);
  return { bad, warn };
}

/* ------------------------------------------------------------------ */
/* リプレイ本体                                                          */
/* ------------------------------------------------------------------ */

function loadGraph(dirOrFile) {
  let file = dirOrFile;
  if (fs.statSync(dirOrFile).isDirectory()) {
    file = path.join(dirOrFile, "thoughtspace.json");
  }
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  const graph = raw.graph || raw;
  if (!Array.isArray(graph.nodes)) throw new Error(`グラフが読めない: ${file}`);
  return graph;
}

async function replayMode(graph, mode, onFinal) {
  const cy = cytoscape({ headless: true, styleEnabled: false });
  cy.width = () => SCREEN_W;
  cy.height = () => SCREEN_H;
  patchBoundingBox(cy);
  const ui = { mode };
  const api = buildSandbox(cy, ui);

  // 会話の進行どおり: first_rev でまとめたバッチ = 1回の抽出。
  const nodes = [...graph.nodes].sort((a, b) => (a.first_rev || 0) - (b.first_rev || 0));
  const revs = [...new Set(nodes.map((n) => n.first_rev || 0))];
  const edges = graph.edges || [];
  const added = new Set();
  const addedEdges = new Set();

  const worst = { overlaps: 0, stretch: 1, zoomMin: 1.15 };
  let first = true;
  let step = 0;
  for (const rev of revs) {
    const batch = nodes.filter((n) => (n.first_rev || 0) === rev);
    const freshIds = new Set();
    batch.forEach((n) => {
      const external = n.source === "document" || !!n.url;
      cy.add({
        group: "nodes",
        data: {
          id: n.id,
          label: n.label,
          display: api.displayLabel(n.label),
          displayWide: api.displayLabel(n.label, api.MINDMAP_WRAP_AT, 2),
          displayTitle: api.displayLabel(n.label, api.OUTLINE_TITLE_WRAP_AT, 2),
          type: n.type,
          importance: n.importance,
          pinned: !!n.pinned,
          external: external ? true : undefined,
          container: n.parent || null,
        },
        position: { x: 0, y: 0 },
      });
      added.add(n.id);
      freshIds.add(n.id);
    });
    edges.forEach((e) => {
      if (addedEdges.has(e.id)) return;
      if (!added.has(e.source) || !added.has(e.target)) return;
      cy.add({
        group: "edges",
        data: {
          id: e.id,
          source: e.source,
          target: e.target,
          relation: e.relation || "",
          count: (e.relations || []).length || 1,
        },
      });
      addedEdges.add(e.id);
    });
    if (freshIds.size === 0) continue;

    // 焦点の代役: バッチで最重要のノード（大きくなった状態で検証する）。
    cy.nodes(".focus").removeClass("focus");
    const focusNode = [...freshIds]
      .map((id) => cy.getElementById(id))
      .sort((a, b) => (b.data("importance") || 0) - (a.data("importance") || 0))[0];
    if (focusNode) focusNode.addClass("focus");

    applyTiers(cy, api, freshIds);
    if (mode === "network") {
      await networkStep(cy, api, freshIds, first);
    } else {
      api.runMindmapLayout(1, first);
    }
    first = false;
    step += 1;

    const m = measure(api);
    worst.overlaps = Math.max(worst.overlaps, m.overlaps);
    worst.stretch = Math.max(worst.stretch, m.stretch, 1 / Math.max(1e-6, m.stretch));
    worst.zoomMin = Math.min(worst.zoomMin, m.zoom);
  }

  const finalMetrics = measure(api);
  const { bad, warn } = verdicts(finalMetrics, api.MIN_FIT_ZOOM);
  if (mode === "outline") {
    const empty = countEmptyBoxes(cy, api);
    if (empty > 0) bad.push(`空白の箱 ${empty}個`);
  }
  const result = {
    mode,
    steps: step,
    final: finalMetrics,
    worst,
    bad,
    warn,
    minFitZoom: api.MIN_FIT_ZOOM,
  };
  if (onFinal) onFinal(cy, api);
  cy.destroy();
  return result;
}

/* ------------------------------------------------------------------ */
/* 入口                                                                */
/* ------------------------------------------------------------------ */

async function main() {
  const args = process.argv.slice(2);
  const asJson = args.includes("--json");
  const modesArg = args.find((a) => a.startsWith("--modes="));
  const modes = modesArg
    ? modesArg.slice(8).split(",")
    : ["network", "mindmap", "right", "cluster", "outline"];
  let targets = args.filter((a) => !a.startsWith("--"));

  const sessionsDir = path.join(ROOT, "sessions");
  const latestArg = args.find((a) => a.startsWith("--latest"));
  if (args.includes("--all") || latestArg || targets.length === 0) {
    const count = latestArg ? parseInt(args[args.indexOf(latestArg) + 1] || "5", 10) : Infinity;
    const dirs = fs.readdirSync(sessionsDir)
      .filter((d) => fs.existsSync(path.join(sessionsDir, d, "thoughtspace.json")))
      .sort();
    targets = (args.includes("--all") ? dirs : dirs.slice(-Math.max(1, count || 5)))
      .map((d) => path.join(sessionsDir, d));
  }
  if (!fcoseAvailable) {
    console.warn("[verify] fcose が読めないため cose で代用します（傾向は見られる）");
  }

  const report = [];
  let failures = 0;
  for (const target of targets) {
    let graph;
    try {
      graph = loadGraph(target);
    } catch (e) {
      console.warn(`[skip] ${target}: ${e.message}`);
      continue;
    }
    // 表示名: ファイルを直接指定されたときはセッションのディレクトリ名を使う
    const base = path.basename(target);
    const name = base === "thoughtspace.json" || base === ".graph_replay.json"
      ? path.basename(path.dirname(target))
      : base;
    for (const mode of modes) {
      const r = await replayMode(graph, mode);
      r.session = name;
      report.push(r);
      if (r.bad.length) failures += 1;
      if (!asJson) {
        const f = r.final;
        const notes = [
          ...r.bad.map((b) => `NG: ${b}`),
          ...r.warn.map((w) => `注意: ${w}`),
        ];
        const flag = notes.length ? `  <-- ${notes.join(" / ")}` : "";
        console.log(
          `${name}  ${mode.padEnd(8)} 表示${String(f.nodes).padStart(3)}節 ` +
          `重なり${String(f.overlaps).padStart(2)} 縦横比${f.stretch.toFixed(2).padStart(6)} ` +
          `縮尺${f.zoom.toFixed(2)} (最悪: 重なり${r.worst.overlaps} 縮尺${r.worst.zoomMin.toFixed(2)})${flag}`
        );
      }
    }
  }
  if (asJson) console.log(JSON.stringify(report, null, 1));
  else {
    console.log(failures
      ? `\n${failures} 件のモードで見やすさの基準を満たしていません`
      : "\nすべてのモードで見やすさの基準を満たしています");
  }
  process.exit(failures ? 1 : 0);
}

if (require.main === module) {
  main().catch((e) => {
    console.error(e);
    process.exit(2);
  });
}

module.exports = { loadGraph, replayMode, measure, SCREEN_W, SCREEN_H };
