/* マインドマップ表示（web/app.js）のヘッドレス検証。API・ブラウザ不要（数秒）。
 *
 *     node test_mindmap.js
 *
 * app.js から該当関数のソースをそのまま切り出し、DOM のスタブと
 * 本物の cytoscape（web/vendor 同梱）で実行する。検査するのは、
 * 木の導出（根の選定・包含の優先・孤立した塊の接続）と、
 * 決定的な配置（左右の振り分け・段の距離・座標の衝突なし）と、
 * エッジの塗り分け（tree-link / cross-link / 仮想枝）の片付け。 */
const fs = require("fs");
const path = require("path");

const ROOT = process.argv[2] || __dirname;
const cytoscape = require(path.join(ROOT, "web/vendor/cytoscape.min.js"));
const src = fs.readFileSync(path.join(ROOT, "web/app.js"), "utf8");

function cut(name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`not found: ${name}`);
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
  if (!m) throw new Error(`const not found: ${name}`);
  return m[0];
}

const cy = cytoscape({ headless: true, styleEnabled: false });
// 話題 + 概念2つ + 包含の子 + 根から切れた塊（2ノード）
cy.add([
  { group: "nodes", data: { id: "topic", label: "話題", type: "topic", importance: 1.0 } },
  { group: "nodes", data: { id: "a", label: "概念A", type: "concept", importance: 0.8 } },
  { group: "nodes", data: { id: "b", label: "概念B", type: "concept", importance: 0.6 } },
  { group: "nodes", data: { id: "c", label: "子C", type: "concept", importance: 0.5, container: "a" } },
  { group: "nodes", data: { id: "o1", label: "孤立1", type: "concept", importance: 0.7 } },
  { group: "nodes", data: { id: "o2", label: "孤立2", type: "concept", importance: 0.3 } },
  { group: "edges", data: { id: "e1", source: "topic", target: "a", relation: "関連", count: 1 } },
  { group: "edges", data: { id: "e2", source: "topic", target: "b", relation: "関連", count: 1 } },
  { group: "edges", data: { id: "e3", source: "a", target: "b", relation: "対比", count: 1 } }, // 横断になるはず
  { group: "edges", data: { id: "e4", source: "o1", target: "o2", relation: "関連", count: 1 } },
]);
cy.nodes().positions(() => ({ x: 100, y: 100 }));

// スタブ。uiMode.value を書き換えるとモードが切り替わる
const uiMode = { value: "mindmap" };
const el = (id) => (id === "layout-mode" ? uiMode : { checked: id === "autofit" });
const documentStub = { visibilityState: "hidden" };
const fits = [];
const fitView = (force) => fits.push(!!force);
const mapLost = () => false;
const LAYOUT_SETTLE_MS = 10;
let layoutToken = 1;
let runningLayout = null;

const code = [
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
  // 安定化の記憶（app.js のトップレベル変数と同じもの）
  "const mindmapSeen = new Map(); let mindmapSeq = 0; const mindmapSideOf = new Map();",
  "let mindmapRoot = \"\"; const mindmapParent = new Map(); const mindmapPos = new Map();",
  "const mindmapRoots = new Set();",
  "const animMs = (base) => base;   // アニメ倍率はハーネスでは等倍",
  // 見張りの合わせ直し抑制（app.js のトップレベル変数と同じもの）
  cutConst("WATCHDOG_FIT_HOLD_MS"),
  "let lastGestureAt = 0; let layoutScheduled = false;",
  cut("centralElements"),
  cutConst("ZOOM_OUT_FLOOR_RATIO"),
  cutConst("MAX_FIT_ZOOM"),
  cutConst("REFIT_ZOOM_RATIO"),
  cutConst("OFFCENTER_ROOM_RATIO"),
  cutConst("OFFCENTER_MIN_PX"),
  cutConst("OFFCENTER_MIN_ROOM"),
  cutConst("ENTER_MS"),
  cut("fitTarget"),
  cut("fitsComfortably"),
  cut("clearFade"),
  cut("fadeIn"),
  cut("markEntering"),
  cut("revealEntering"),
  cut("updateZoomLimit"),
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
  cut("mindmapFit"),
  cut("runMindmapLayout"),
  cut("runClusterLayout"),
  // 箇条書き（outline）モード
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
  // 箇条書きの追記型の記憶（app.js のトップレベル変数と同じもの）
  "const outlineRowSizes = new Map(); const outlineSlots = new Map(); let outlineColumns = []; let outlineColX = []; let outlineMiscRight = null;",
  "const outlineParentMem = new Map(); const outlineRootMem = new Set();",
  "let layoutDeferred = false; let convEverActive = false; let convLastActiveAt = 0;",
  "const convSpeaking = {user:false, assistant:false}; function conversationLive(){ return true; }",
  "const outlineAttachMem = new Map(); let outlineAttachSeq = 0;",
  cut("outlineReset"),
  cut("setOutlineStageForce"),
  cut("displayLabel"),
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
  // 中心/周辺の振り分け（出したばかりの居残り・帯からの復帰は出現待ち）
  cutConst("CENTRAL_MAX"),
  cutConst("CENTRAL_HOLD_MS"),
  cutConst("BOARD_MAX"),
  cutConst("BOARD_OVERFLOW"),
  "const renderPeriphery = () => {};   // 帯の DOM 描画はハーネスでは不要",
  cut("recentlyEntered"),
  cut("seedPosition"),
  cut("byImportance"),
  cutConst("LABEL_COUNT_EN"),
  cutConst("LABEL_COUNT_JA"),
  cut("hasLabelCount"),
  cut("outlineRootOf"),
  cut("countGroupHeld"),
  cut("updateTiers"),
  "return { buildMindmapTree, syncTreeEdges, clearTreeDecorations, runMindmapLayout, " +
  "MINDMAP_H_STEP, CLUSTER_CELL_X, CLUSTER_CELL_Y, mindmapPos, " +
  "updateZoomLimit, centralElements, ZOOM_OUT_FLOOR_RATIO, " +
  "fitTarget, fitsComfortably, MAX_FIT_ZOOM, OFFCENTER_ROOM_RATIO, OFFCENTER_MIN_PX, " +
  "markEntering, revealEntering, buildOutlineForest, runOutlineLayout, " +
  "outlineReset, mindmapReset, setOutlineStageForce, " +
  "clearOutlineDecorations, OUTLINE_MISC_ID, OUTLINE_INDENT, OUTLINE_ROW, " +
  "OUTLINE_BOX_PREFIX, OUTLINE_BOX_PAD, OUTLINE_GROUP_GAP, " +
  "updateTiers, CENTRAL_HOLD_MS, BOARD_MAX, BOARD_OVERFLOW, " +
  "outlineOrphanSince, OUTLINE_ORPHAN_GRACE_MS };",
].join("\n");

const api = new Function(
  "cy", "el", "document", "fitView", "mapLost", "LAYOUT_SETTLE_MS",
  "layoutToken", "runningLayout", "setTimeout", "t", "uiLang",
  code
)(cy, el, documentStub, fitView, mapLost, LAYOUT_SETTLE_MS,
  layoutToken, runningLayout, setTimeout, (ja) => ja, "ja");

let failures = 0;
function check(cond, msg) {
  console.log(`  [${cond ? "ok  " : "FAIL"}] ${msg}`);
  if (!cond) failures++;
}

const tree = api.buildMindmapTree();
check(tree.root === "topic", "根は topic 型");
check(tree.parentOf.get("a") === "topic" && tree.parentOf.get("b") === "topic",
      "topic の隣接が第1層の枝");
check(tree.parentOf.get("c") === "a", "包含（container）が親子になる");
check(tree.parentOf.get("o1") === "topic" && tree.virtual.includes("o1"),
      "根から切れた塊は代表が根の子（仮想枝）");
check(tree.parentOf.get("o2") === "o1", "塊の中は塊の代表から辿る");

api.runMindmapLayout(1, true);
const pos = (id) => cy.getElementById(id).position();
check(pos("topic").x === 100 && pos("topic").y === 100, "根は今の位置に据え置き");
const STEP = api.MINDMAP_H_STEP;
const xs = ["a", "b", "o1"].map((id) => pos(id).x - 100);
check(xs.every((x) => Math.abs(x) === STEP), `第1層は根から H_STEP (実際: ${xs})`);
check(xs.some((x) => x > 0) && xs.some((x) => x < 0), "枝は左右に振り分けられる");
check(Math.abs(pos("c").x - 100) === STEP * 2, "第2層はさらに1段外");
const uniq = new Set(cy.nodes().map((n) => `${n.position().x},${n.position().y}`));
check(uniq.size === cy.nodes().length, "同じ座標に2ノード置かない");

check(cy.nodes().every((n) => n.hasClass("mindmap")),
      "全ノードが箱型（.mindmap）になる");
check(cy.getElementById("e1").hasClass("tree-link"), "木の枝に tree-link");
check(cy.getElementById("e3").hasClass("cross-link"), "木に収まらない繋がりは cross-link");
const virt = cy.edges("[?virtualLink]");
check(virt.length === 1 && virt[0].hasClass("tree-virtual"),
      "仮想の枝は1本・tree-virtual");

// 土地勘の維持: 同じ状態でレイアウトし直しても位置は動かない
const posBefore = new Map(cy.nodes().map((n) => [n.id(), { ...n.position() }]));
api.runMindmapLayout(1, true);
const movedNodes = cy.nodes().filter((n) => {
  const p = posBefore.get(n.id());
  return Math.abs(p.x - n.position().x) > 0.5 || Math.abs(p.y - n.position().y) > 0.5;
});
check(movedNodes.length === 0, "同じ状態のレイアウトし直しで位置が動かない（土地勘）");

// 枝が増えても、既存の第1層の枝の左右は変わらない
const sideOfA = Math.sign(pos("a").x - 100);
const sideOfB = Math.sign(pos("b").x - 100);
cy.add([
  { group: "nodes", data: { id: "new1", label: "新しい枝", type: "concept", importance: 0.95 } },
  { group: "edges", data: { id: "e5", source: "topic", target: "new1", relation: "関連", count: 1 } },
]);
api.runMindmapLayout(1, false);
check(Math.sign(pos("a").x - 100) === sideOfA && Math.sign(pos("b").x - 100) === sideOfB,
      "枝が増えても既存の枝の左右は変わらない（記憶した側を守る）");
// 追記型の核心: 既存のノードは**1px も動かない**（新しいノードが足される
// だけ）。詰め直し方式は1ノードの追加で下の枝全体がずれ、土地勘を壊した。
const movedAfterAdd = [...posBefore.entries()].filter(([id, p]) => {
  const n = cy.getElementById(id);
  return n.nonempty()
    && (Math.abs(p.x - n.position().x) > 0.5 || Math.abs(p.y - n.position().y) > 0.5);
});
check(movedAfterAdd.length === 0,
      `ノードが増えても既存のノードは動かない (動いた: ${movedAfterAdd.map(([i]) => i)})`);
check(cy.getElementById("new1").position().x !== 0 || cy.getElementById("new1").position().y !== 0,
      "新しいノードにも位置が付く");

api.clearTreeDecorations();
check(cy.edges("[?virtualLink]").length === 0, "片付けで仮想の枝が消える");
check(!cy.getElementById("e3").hasClass("cross-link"), "片付けで塗り分けが外れる");
check(cy.nodes().every((n) => !n.hasClass("mindmap")), "片付けで箱型も外れる");

// ---------------------------------------------------------------- 右へ展開
console.log("右へ展開モード（複数ルートの縦積み・黒板の箇条書き型）");
uiMode.value = "right";
api.runMindmapLayout(1, true);   // モード切り替え＝記憶を捨てて組み直す

const rTree = api.buildMindmapTree();
check(rTree.roots.length === 2 && rTree.roots[0] === "topic",
      `孤立した塊の代表が独立ルートになる (実際: ${rTree.roots})`);
check(cy.edges("[?virtualLink]").length === 0, "右へ展開では仮想の枝を張らない");

const originX = pos("topic").x;
const leftmost = Math.min(...cy.nodes(":childless")
  .filter((n) => !n.hasClass("peripheral")).map((n) => n.position().x));
check(leftmost >= originX, "すべてのノードがルートの列から右にだけ展開する");
check(pos("o1").x === originX, "追加ルートは主根と同じ列（左端）");
check(pos("o1").y > Math.max(pos("a").y, pos("b").y, pos("c").y),
      "追加ルートは前の内容の下に付く（縦積み）");
check(pos("o2").x === originX + api.MINDMAP_H_STEP, "追加ルートの子も右へ1段");

// 追記の安定性は右モードでも同じ
const rBefore = new Map(cy.nodes().map((n) => [n.id(), { ...n.position() }]));
cy.add([
  { group: "nodes", data: { id: "new2", label: "追記", type: "concept", importance: 0.4 } },
  { group: "edges", data: { id: "e6", source: "topic", target: "new2", relation: "関連", count: 1 } },
]);
api.runMindmapLayout(1, false);
const rMoved = [...rBefore.entries()].filter(([id, p]) => {
  const n = cy.getElementById(id);
  return n.nonempty()
    && (Math.abs(p.x - n.position().x) > 0.5 || Math.abs(p.y - n.position().y) > 0.5);
});
check(rMoved.length === 0, "右へ展開でも既存のノードは動かない");

// 置き去りの子は親の隣へ置き直す（無駄に長い横エッジを作らない）
api.mindmapPos.set("c", { x: 5000, y: 700 });   // 親から遠くに置き去りの状態を作る
api.runMindmapLayout(1, false);
check(Math.abs(pos("c").x - (pos("a").x + api.MINDMAP_H_STEP)) < 1
      && Math.abs(pos("c").y - pos("a").y) < api.MINDMAP_H_STEP,
      `親から離れて置き去りの子は隣の列へ置き直す (実際: ${JSON.stringify(pos("c"))})`);

// ---------------------------------------------------------------- クラスタ
console.log("クラスタモード（独立に現れ、関連ができたら線で結ばれる）");
uiMode.value = "cluster";
api.runMindmapLayout(1, true);   // モード切り替え＝記憶を捨てて組み直す

check(cy.edges("[?virtualLink]").length === 0, "クラスタでは仮想の枝を張らない");
check(cy.edges().every((e) => !e.hasClass("tree-link") && !e.hasClass("cross-link")),
      "クラスタでは枝/横断の塗り分けをしない（全エッジを素の線で見せる）");
check(cy.nodes().every((n) => n.hasClass("mindmap")), "クラスタでもノードは箱型");

const CX = api.CLUSTER_CELL_X;
const CY = api.CLUSTER_CELL_Y;
const cUniq = new Set(cy.nodes(":childless").map((n) => `${n.position().x},${n.position().y}`));
check(cUniq.size === cy.nodes(":childless").length, "クラスタでも同じ座標に2ノード置かない");

// 関連のあるノードは近くに置かれる（塊が育つ）
const near = (a, b, cells) =>
  Math.hypot(pos(a).x - pos(b).x, pos(a).y - pos(b).y) <= cells * Math.max(CX, CY);
check(near("topic", "a", 3) && near("topic", "b", 3), "隣接ノードは重心のそばの空きマスへ");
check(near("o1", "o2", 3), "孤立した塊の中も互いに近い");

// 独立した塊でも全体の面積を過度に広げない（重心のそばの隙間を使う）
const bb = cy.nodes(":childless").boundingBox();
check(bb.w <= 8 * CX && bb.h <= 8 * CY,
      `全体の面積が過度に広がらない (実際: ${Math.round(bb.w)}x${Math.round(bb.h)})`);

// 追記の安定性: 独立した新しい話題が増えても既存は 1px も動かない
const cBefore = new Map(cy.nodes().map((n) => [n.id(), { ...n.position() }]));
cy.add({ group: "nodes", data: { id: "island", label: "急な話題", type: "concept", importance: 0.9 } });
api.runMindmapLayout(1, false);
const cMoved = [...cBefore.entries()].filter(([id, p]) => {
  const n = cy.getElementById(id);
  return n.nonempty()
    && (Math.abs(p.x - n.position().x) > 0.5 || Math.abs(p.y - n.position().y) > 0.5);
});
check(cMoved.length === 0, "独立した話題が増えても既存のノードは動かない");
const islandP = { ...cy.getElementById("island").position() };
check(cy.nodes(":childless").filter((n) =>
        n.id() !== "island"
        && Math.abs(n.position().y - islandP.y) < 1
        && Math.abs(n.position().x - islandP.x) <= CX + 1).length === 0,
      "独立した話題は既存ノードの真横に置かない（緩衝1マス）");
const bb2 = cy.nodes(":childless").boundingBox();
check(bb2.w <= 9 * CX && bb2.h <= 9 * CY,
      `独立した話題を足しても面積は広がりすぎない (実際: ${Math.round(bb2.w)}x${Math.round(bb2.h)})`);

// 後から関連ができたら、位置はそのままで線だけ結ばれる
cy.add({ group: "edges", data: { id: "e7", source: "topic", target: "island", relation: "関連", count: 1 } });
api.runMindmapLayout(1, false);
check(Math.abs(cy.getElementById("island").position().x - islandP.x) < 0.5
      && Math.abs(cy.getElementById("island").position().y - islandP.y) < 0.5,
      "後からエッジができてもノードは動かず、線だけが結ばれる");
check(cy.getElementById("e7").nonempty()
      && !cy.getElementById("e7").hasClass("cross-link"),
      "結ばれた線は素の描画のまま");

// ---------------------------------------------------------------- ズーム下限
console.log("ズームの下限（グラフ全体が画面の約1/2より小さくしない）");
cy.width = () => 1600;
cy.height = () => 900;
api.updateZoomLimit();
const zbb = api.centralElements().boundingBox({ includeLabels: true });
const zfit = Math.min(1600 / Math.max(1, zbb.w), 900 / Math.max(1, zbb.h));
const expected = Math.max(0.02, Math.min(zfit * api.ZOOM_OUT_FLOOR_RATIO, cy.maxZoom() * 0.9));
check(Math.abs(cy.minZoom() - expected) < 1e-9,
      `minZoom が「全体=画面の1/2」の縮尺になる (実際: ${cy.minZoom().toFixed(3)})`);
check(cy.minZoom() > 0.02 - 1e-9, "下限は保険の 0.02 を下回らない");
cy.zoom(cy.minZoom() / 2);   // それ以上引こうとしても
check(cy.zoom() >= cy.minZoom() - 1e-9, "minZoom より先へはズームダウンできない");

/* 視点合わせ。「画面いっぱいまで拡大してから一定比率へ戻る」不連続と、
 * 「右へ寄ったまま中央へ戻らない」の両方を検査する。 */
console.log("視点合わせ（頭打ちと寄りの検知）");
const VW = 1200, VH = 800, PAD = 80;
cy.width = () => VW;
cy.height = () => VH;
cy.minZoom(0.02);
cy.maxZoom(3.2);
const fels = api.centralElements();
const fbb = fels.boundingBox();
const target = api.fitTarget(fels, PAD);

// 素の fit（cytoscape の getFitViewport 相当）は手動ズームの上限までしか
// 見ないので、自動フィットの上限を超える＝跳ね戻りが起きる状況であること。
const naive = Math.min((VW - 2 * PAD) / fbb.w, (VH - 2 * PAD) / fbb.h);
check(naive > api.MAX_FIT_ZOOM,
      `素の fit は自動フィットの上限を超える＝跳ね戻りの条件 (実際: ${naive.toFixed(2)})`);
check(target.zoom <= api.MAX_FIT_ZOOM + 1e-9,
      `fitTarget の倍率は MAX_FIT_ZOOM で頭打ち (実際: ${target.zoom.toFixed(3)})`);
check(target.zoom >= cy.minZoom() - 1e-9, "fitTarget の倍率は minZoom を下回らない");
const rcx = target.zoom * ((fbb.x1 + fbb.x2) / 2) + target.pan.x;
const rcy = target.zoom * ((fbb.y1 + fbb.y2) / 2) + target.pan.y;
check(Math.abs(rcx - VW / 2) < 1e-6 && Math.abs(rcy - VH / 2) < 1e-6,
      "fitTarget は枠の中心を画面の中心へ置く");

cy.viewport(target);
check(api.fitsComfortably(fels) === true, "合わせた直後は動かさない");

// 右へ寄せる。はみ出しては別の分岐（inside）に当たるので、収まる範囲で寄せる。
const rbox = fels.renderedBoundingBox();
const roomX = (VW - rbox.w) / 2;
const shift = roomX - 5;   // 右端いっぱいまで（ただし画面内）
cy.pan({ x: cy.pan().x + shift, y: cy.pan().y });
const shifted = fels.renderedBoundingBox();
console.log(`    （画面 ${VW}px / 枠 ${Math.round(rbox.w)}px / 余地 ${Math.round(roomX)}px ` +
            `/ 寄せ ${Math.round(shift)}px）`);
check(shifted.x2 < VW && shifted.x1 > 0, "寄せた後もはみ出してはいない（inside の分岐ではない）");
check(cy.zoom() >= api.MAX_FIT_ZOOM - 1e-9, "倍率は上限のまま（旧判定なら『快適』と答える状況）");
check(api.fitsComfortably(fels) === false, "右へ寄ったままなら合わせ直す側に倒れる");

// 合わせ直せば中央に戻り、以後は動かない（＝5秒の見張りで揺れ続けない）。
cy.viewport(api.fitTarget(fels, PAD));
check(api.fitsComfortably(fels) === true, "合わせ直した後は落ち着く（揺れ続けない）");

// 上へ寄った場合も同じ（縦でも検知する。実際に「上に寄ったまま」と報告された）。
const vbox = fels.renderedBoundingBox();
cy.pan({ x: cy.pan().x, y: cy.pan().y - ((VH - vbox.h) / 2 - 5) });
check(api.fitsComfortably(fels) === false, "上へ寄ったままなら合わせ直す側に倒れる");
cy.viewport(api.fitTarget(fels, PAD));

// わずかなずれでは動かさない（じわじわ動く地図にしない）。
cy.pan({ x: cy.pan().x + api.OFFCENTER_MIN_PX - 5, y: cy.pan().y });
check(api.fitsComfortably(fels) === true, "小さなずれ（閾値未満）では動かさない");

/* 出現待ち（新しいノードは、場所が空いてから現れる）。 */
console.log("ノードの出現（場所が空いてから出す）");
const born = cy.getElementById("a");
api.markEntering(born);
check(born.hasClass("entering"), "追加直後は出現待ち（見えない）");
// 出現待ちでもレイアウトの対象には入る（＝先に場所を空けられる）
check(api.centralElements().nodes().filter((n) => n.id() === "a").nonempty(),
      "出現待ちでもレイアウトには参加する");
api.revealEntering();
check(!born.hasClass("entering"), "レイアウトが終われば出る");
check(cy.elements(".entering").empty(), "出現待ちは残さない");

/* 箇条書き（outline）モード。大項目→中項目（→小項目）の木だけを並べる。 */
console.log("箇条書きモード（大項目→中項目の木を複数）");
// AI の列挙（「BCIの技法には3つあります」）を模す: 見出し（subtopic）＋項目2つ
cy.add([
  { group: "nodes", data: { id: "head", label: "BCIの技法", type: "subtopic", importance: 0.9 } },
  { group: "nodes", data: { id: "p1", label: "侵襲型", type: "idea", importance: 0.7 } },
  { group: "nodes", data: { id: "p2", label: "非侵襲型", type: "idea", importance: 0.7 } },
  { group: "edges", data: { id: "h1", source: "head", target: "p1", relation: "論点", count: 1 } },
  { group: "edges", data: { id: "h2", source: "head", target: "p2", relation: "論点", count: 1 } },
]);
uiMode.value = "outline";
// 孤児の猶予（OUTLINE_ORPHAN_GRACE_MS）を過去に倒す。以降は「猶予が切れた
// 孤児」の挙動を検査する（保留そのものの挙動は下の専用テストで見る）。
api.outlineOrphanSince.set("o1", 0);
api.outlineOrphanSince.set("o2", 0);
const forest = api.buildOutlineForest();
check(forest.roots.includes("topic") && forest.roots.includes("head"),
      "大項目は複数（話題と見出しがそれぞれ根）");
check(forest.parentOf.get("p1") === "head" && forest.parentOf.get("p2") === "head",
      "列挙の項目は見出しの中項目になる");
check(forest.parentOf.get("head") === undefined, "見出しは他の木にぶら下がらない");
check(forest.parentOf.get("c") === "a", "包含は親子として引き継がれる（小項目）");
check(forest.roots.includes(api.OUTLINE_MISC_ID) && forest.parentOf.get("o1") === api.OUTLINE_MISC_ID,
      "どの見出しにも属さない概念は仮の大項目「現状の論点」へ");
check(forest.parentOf.get("o2") === "o1", "孤立した塊は塊のまま（代表の下に続く）");

/* 若い孤児（繋がりがまだ届いていない新しい概念）は、すぐ仮の大項目に
 * 出さず保留する。すぐ出すと、数秒後に繋がりが届いた瞬間に本来の箱へ
 * 引っ越し、箱またぎのラベル移動が視覚の注意を奪う（実際に報告された）。 */
console.log("若い孤児の保留（箱またぎの引っ越し防止）");
cy.add({ group: "nodes", data: { id: "young1", label: "若い孤児", type: "concept", importance: 0.5 } });
api.markEntering(cy.getElementById("young1"));   // 新しいノード＝まだ出現待ち
let fy = api.buildOutlineForest();
check(fy.held.has("young1") && !fy.parentOf.has("young1"),
      "若い孤児は猶予の間、仮の大項目に出さず保留する");
cy.add({ group: "edges", data: { id: "ye1", source: "head", target: "young1", relation: "関連", count: 1 } });
fy = api.buildOutlineForest();
check(fy.parentOf.get("young1") === "head" && !fy.held.has("young1"),
      "繋がりが届いたら、最初から本来の箱の中に現れる（引っ越しではない）");
cy.getElementById("ye1").remove();
cy.getElementById("young1").remove();

api.runOutlineLayout(2, true);
// 仮の大項目「現状の論点」は通常の列に混ぜず、常に全体の左（左上の専用位置）
{
  const ghost = cy.getElementById(api.OUTLINE_MISC_ID);
  const topicX = cy.getElementById("topic").position().x;
  check(ghost.nonempty() && ghost.position().x < topicX,
        "仮の大項目は通常の列より左の専用位置に置かれる");
  check(cy.getElementById("o1").position().x < topicX,
        "仮の大項目の中身も一緒に左へ");
}
const px = (id) => cy.getElementById(id).position().x;
const py = (id) => cy.getElementById(id).position().y;
check(px("p1") > px("head") && px("p2") > px("head"), "中項目は大項目より字下げされる");
check(Math.abs(px("p1") - px("p2")) < 1e-6, "同じ深さの項目は字下げが揃う");
check(py("p2") - py("p1") >= api.OUTLINE_ROW - 1e-6, "項目は1行ずつ縦に並ぶ（重ならない）");
check(py("p1") > py("head"), "並びは読み順（大項目→中項目）");
check(cy.getElementById(api.OUTLINE_MISC_ID).nonempty(), "仮の大項目のノードが立つ");
// 線は木の枝も含めて一切描かない（字下げが構造を語る。「リンクで繋がず、
// 箇条書きのグループとして表示するだけでよい」という指定）。
check(cy.getElementById("h1").hasClass("outline-hidden"), "木の枝も描かない");
check(cy.getElementById("e3").hasClass("outline-hidden"),
      "木に採用されない繋がりも描かない（ネットワーク構造は出さない）");
check(cy.edges("[?outlineGhostEdge]").empty(), "仮の大項目への仮の枝も張らない");

// グループ枠（薄いラウンドレクト）。線の代わりに所属を面で示す。
const boxes = cy.nodes("[?outlineBox]");
check(boxes.length === forest.roots.length, "大項目1つにつきグループ枠が1つ敷かれる");
check(cy.getElementById(api.OUTLINE_BOX_PREFIX + "head").nonempty(),
      "見出しのグループにも枠が付く");
check(boxes.every((b) => b.hasClass("outline-box")), "枠は行のスタイルにしない（outline-box）");
check(cy.nodes(".outline-box.outline").empty(), "枠に行のクラスが混ざらない");
// 枠の中心はそのグループの行の範囲の中にある（囲んでいる）。
{
  const bx = cy.getElementById(api.OUTLINE_BOX_PREFIX + "head").position();
  const xs = ["head", "p1", "p2"].map(px);
  const ys = ["head", "p1", "p2"].map(py);
  check(bx.x > Math.min(...xs) - 200 && bx.x < Math.max(...xs) + 200 &&
        bx.y > Math.min(...ys) - 200 && bx.y < Math.max(...ys) + 200,
        "枠はグループの行のそばに敷かれる");
}
// グループは縦一列に固定しない。画面の縦横比に近づくなら横にも並ぶ
// （この規模なら topic のグループと head のグループは同じ段に並ぶ）。
check(px("head") > px("topic"), "グループは横方向にも並ぶ（右隣の枠）");
check(Math.abs(py("head") - py("topic")) < api.OUTLINE_ROW * 2,
      "横に並んだグループは同じ段に揃う");

/* 追記型の安定性。「いったん配置が決まったら、むやみに動かさない」
 * （常に何かがアニメーションしていて読みづらい、と実際に指摘された）。 */
console.log("箇条書きの安定性（席の記憶）");
const held = {};
["topic", "a", "b", "head", "p1", "p2"].forEach((id) => {
  held[id] = { ...cy.getElementById(id).position() };
});
const same = (id) => {
  const p = cy.getElementById(id).position();
  return Math.abs(p.x - held[id].x) < 1e-6 && Math.abs(p.y - held[id].y) < 1e-6;
};
api.runOutlineLayout(20, false);   // 何も変わっていない再レイアウト
check(["topic", "a", "b", "head", "p1", "p2"].every(same),
      "何も変わらなければ1pxも動かない");

// 行が1つ増えても、動くのはそのグループの中の増えた行だけ。
cy.add([
  { group: "nodes", data: { id: "p3", label: "追加項目", type: "idea", importance: 0.6 } },
  { group: "edges", data: { id: "h3", source: "head", target: "p3", relation: "論点", count: 1 } },
]);
api.runOutlineLayout(21, false);
check(["topic", "a", "b", "head", "p1", "p2"].every(same),
      "行が増えても、他のグループと既存の行は動かない");
check(py("p3") > py("p2"), "増えた行は自分のグループの末尾に付く");

/* 所属も追記型。エッジが増えるたびに木を組み直すと、行がグループ間を
 * 渡り歩く（「ノードが箱の間を移動しているように見える」と実際に報告
 * された）。一度決めた所属は動かさない。例外は仮の大項目（現状の論点）
 * からの一方向の引っ越しだけ。 */
console.log("箇条書きの安定性（所属の記憶）");
// head の行 p1 に、より古い根（topic）への線が後からできても、渡り歩かない。
cy.add({ group: "edges", data: { id: "steal", source: "topic", target: "p1", relation: "関連", count: 1 } });
const f2 = api.buildOutlineForest();
check(f2.parentOf.get("p1") === "head", "後からの線で行がグループ間を渡り歩かない");
// 仮の大項目に居た塊は、本物のグループへ繋がったら一度だけ引っ越す。
cy.add({ group: "edges", data: { id: "adopt", source: "head", target: "o1", relation: "関連", count: 1 } });
const f3 = api.buildOutlineForest();
check(f3.parentOf.get("o1") === "head", "仮の大項目からは本物のグループへ引っ越せる");
check(f3.parentOf.get("o2") === "o1", "塊は塊のまま付いてくる");
api.runOutlineLayout(22, false);
check(["topic", "a", "b", "head", "p1", "p2"].every(same),
      "引っ越しがあっても、他のグループの行は動かない");
check(py("o1") > py("p3"), "引っ越してきた行は新しいグループの末尾に付く（割り込まない）");
// 話題が移って型が降格しても（topic→concept）、根はグループごと居座る。
cy.getElementById("topic").data("type", "concept");
const f4 = api.buildOutlineForest();
check(f4.roots.includes("topic"), "型が降格しても一度根になったものは根のまま（解散しない）");
cy.getElementById("topic").data("type", "topic");

/* 列挙の見出しが**後から**立ったとき（「手法は3つあります」）、項目は先に
 * 地図に居て別のグループに所属済みなことが多い。記憶だけに任せると
 * 「3つの手法」の箱に新規の1項目しか入らない（実際に報告された）。
 * 見出しが立ったその回に限り、直接の線で繋がる項目を引き取る。 */
cy.add([
  { group: "nodes", data: { id: "m1", label: "手法その1", type: "concept", importance: 0.5 } },
  { group: "nodes", data: { id: "m2", label: "手法その2", type: "concept", importance: 0.5 } },
  { group: "edges", data: { id: "tm1", source: "topic", target: "m1", relation: "関連", count: 1 } },
  { group: "edges", data: { id: "tm2", source: "topic", target: "m2", relation: "関連", count: 1 } },
]);
let f5 = api.buildOutlineForest();
check(f5.parentOf.get("m1") === "topic" && f5.parentOf.get("m2") === "topic",
      "（前提）項目は先に別のグループに居る");
cy.add([
  { group: "nodes", data: { id: "head2", label: "3つの手法", type: "subtopic", importance: 0.8 } },
  { group: "nodes", data: { id: "m3", label: "手法その3", type: "idea", importance: 0.5 } },
  { group: "edges", data: { id: "hm1", source: "head2", target: "m1", relation: "論点", count: 1 } },
  { group: "edges", data: { id: "hm2", source: "head2", target: "m2", relation: "論点", count: 1 } },
  { group: "edges", data: { id: "hm3", source: "head2", target: "m3", relation: "論点", count: 1 } },
]);
f5 = api.buildOutlineForest();
check(f5.parentOf.get("m1") === "head2" && f5.parentOf.get("m2") === "head2"
      && f5.parentOf.get("m3") === "head2",
      "新しい見出しは、別グループに居た項目も直接の線で引き取る（3つの手法に3項目）");
f5 = api.buildOutlineForest();
check(f5.parentOf.get("m1") === "head2" && f5.parentOf.get("m2") === "head2",
      "引き取りは一度きり（以後は追記型のまま安定）");

/* 帯（board_max の退避）に居る項目は、見出しが立った瞬間の引き取りから
 * 漏れる。戻ってきたときエッジの BFS が古いグループへ吸うと「3つと
 * 言っているのに箱の中が2つ」になる（実際に報告された）。見出しの包含
 * （container）なら記憶だけ先に書いておき、戻った行を見出しの下へ置く。 */
console.log("帯に居る項目も、見出しの包含なら記憶で引き取る");
cy.add([
  { group: "nodes", data: { id: "band1", label: "感覚の回復", type: "idea",
                            importance: 0.6, container: "head3" } },
  // 古いグループの項目（m1）への線 = BFS が吸い込む競合相手
  { group: "edges", data: { id: "bb1", source: "m1", target: "band1", relation: "関連", count: 1 } },
]);
cy.getElementById("band1").addClass("peripheral");   // 帯に退避中
cy.add([
  { group: "nodes", data: { id: "head3", label: "3つの応用", type: "subtopic", importance: 0.9 } },
  { group: "edges", data: { id: "hb1", source: "head3", target: "band1", relation: "論点", count: 1 } },
]);
let f6 = api.buildOutlineForest();   // head3 が新しい根。band1 は帯なので表示されない
check(f6.roots.includes("head3") && !f6.parentOf.has("band1"),
      "帯の間は表示に加えない");
cy.getElementById("band1").removeClass("peripheral");   // 中心へ戻ってきた
f6 = api.buildOutlineForest();
check(f6.parentOf.get("band1") === "head3",
      "戻った項目は（古いグループへの線があっても）見出しの下へ入る");

/* 記憶の無い新しいノードは、包含（graph が明示した親）をエッジの BFS より
 * 先に見る。エッジ任せだと seen 順で先に来る別のグループへ吸われる。 */
console.log("包含はエッジの BFS より優先");
cy.add([
  { group: "nodes", data: { id: "cc1", label: "包含の子", type: "concept",
                            importance: 0.5, container: "head3" } },
  { group: "edges", data: { id: "bb2", source: "m1", target: "cc1", relation: "関連", count: 1 } },
]);
f6 = api.buildOutlineForest();   // head3 はもう新しい根ではない（引き取りは走らない）
check(f6.parentOf.get("cc1") === "head3",
      "container の親が居れば、他グループへの線より container を優先");
cy.getElementById("band1").remove();
cy.getElementById("cc1").remove();
cy.getElementById("head3").remove();

// 後続のテスト（仮の大項目が立つか）のため、引っ越し用の線は片付けて
// o1/o2 を孤児に戻す（所属の記憶は clearOutlineDecorations が捨てる）。
cy.getElementById("adopt").remove();

api.clearOutlineDecorations();
check(cy.getElementById(api.OUTLINE_MISC_ID).empty(), "モードを離れれば仮の大項目は片付く");
check(cy.nodes("[?outlineBox]").empty(), "グループ枠も片付く");
check(cy.nodes(".outline").empty(), "箱のクラスも残さない");

/* モードの往復。片付け漏れがあると「マインドマップに戻したのに箱が箇条書きの
 * まま」「仮の大項目が居座る」という壊れ方をする。 */
console.log("モードの切り替え（箇条書き ⇄ マインドマップ）");
uiMode.value = "outline";
api.outlineOrphanSince.set("o1", 0);   // 切り替え直後でも孤児の猶予は切れている想定
api.outlineOrphanSince.set("o2", 0);
api.runMindmapLayout(3, true);           // 入口は共通（runMindmapLayout が振り分ける）
check(cy.nodes(".outline").nonempty(), "箇条書きへ切り替えると箱が箇条書きになる");
check(cy.getElementById(api.OUTLINE_MISC_ID).nonempty(), "仮の大項目が立つ");
check(cy.getElementById(api.OUTLINE_MISC_ID).position().x <
        cy.getElementById("topic").position().x,
      "再結成された仮の大項目も左の専用位置（右下に現れない）");

uiMode.value = "mindmap";
api.runMindmapLayout(4, true);
check(cy.getElementById(api.OUTLINE_MISC_ID).empty(), "戻すと仮の大項目は消える");
check(cy.nodes(".outline").empty(), "戻すと箇条書きのクラスも残らない");
check(cy.edges(".outline-hidden").empty(), "隠した線も戻る");
check(cy.nodes().every((n) => n.hasClass("mindmap")), "マインドマップの箱に戻る");

uiMode.value = "outline";
api.runMindmapLayout(5, true);
check(cy.nodes(".mindmap").empty(), "また箇条書きへ戻すとマインドマップの名残は消える");
check(cy.edges("[?virtualLink]").empty(), "仮想の枝も残らない");

/* 中心/周辺の振り分け。出したばかりのノードの居残り猶予と、帯からの復帰。
 * どちらも「置き場所へ動いて収まった瞬間に消える」「突然現れて既存の
 * ノードを隠す」という不連続として実際に報告された。
 * 帯への出し入れがあるのは**ネットワークモードだけ**（板書系は下で別試験）。 */
console.log("振り分け（出した直後は消えない・帯からの復帰は出現待ち）");
uiMode.value = "mindmap";
api.runMindmapLayout(6, true);   // 箇条書きの名残（仮の大項目）を片付ける
uiMode.value = "network";

// 誰とも繋がらない新顔。出した直後の振り分けで帯へ落とされないこと。
cy.add({ group: "nodes", data: { id: "iso", label: "孤立X", type: "concept", importance: 0.4 } });
api.markEntering(cy.getElementById("iso"));
api.revealEntering();            // 出した時刻がここで刻まれる
api.updateTiers();
check(!cy.getElementById("iso").hasClass("peripheral"),
      "出したばかりのノードは帯へ落とさない（居残りの猶予）");

// 猶予が切れれば普通の基準に戻る（孤立した生存者は帯へ）。
cy.getElementById("iso").scratch("noemaEnteredAt", Date.now() - api.CENTRAL_HOLD_MS - 1);
api.updateTiers();
check(cy.getElementById("iso").hasClass("peripheral"), "猶予が切れれば普通の基準（孤立は帯へ）");

// 帯からの復帰は「出現待ち」で戻る（seedPosition＝既存ノードの近くに
// 即座に現れない。レイアウトが席を決めてからフェードで出る）。
cy.getElementById("iso").addClass("mention-user");   // 言及で呼び戻す
api.updateTiers();
const back = cy.getElementById("iso");
check(!back.hasClass("peripheral"), "言及で帯から中心へ戻る");
check(back.hasClass("entering"), "戻る瞬間は出現待ち（突然現れない）");
api.revealEntering();
check(!back.hasClass("entering"), "レイアウト後には出る");
api.updateTiers();
check(!back.hasClass("peripheral"), "出た直後の振り分けでも消えない（猶予が再度効く）");
back.removeClass("mention-user");

/* 板書系（マインドマップ・右へ展開・クラスタ・箇条書き）は帯を使わない。
 * 追記型の「一度置いたら動かさない」約束の上で帯への出し入れをすると、
 * 言及リングの寿命に合わせてノード・行が消えては現れ、それ自体が最大の
 * 不連続になる（「常に何かが動いてちらちらする」「グループの枠が空のまま」
 * と実際に報告された）。 */
console.log("板書系モードは帯を使わない（全ノードが中心）");
cy.getElementById("iso").scratch("noemaEnteredAt", Date.now() - api.CENTRAL_HOLD_MS - 1);
["mindmap", "right", "cluster", "outline"].forEach((mode) => {
  uiMode.value = mode;
  api.updateTiers();
  check(cy.nodes(".peripheral").empty(), `${mode}: 孤立や上限あふれでも帯へ落とさない`);
});
uiMode.value = "network";
api.updateTiers();
check(cy.getElementById("iso").hasClass("peripheral"),
      "ネットワークに戻せば帯の基準も戻る");
uiMode.value = "mindmap";

/* 板書系のソフト上限（BOARD_MAX）。厳密に N で切らず、1.5 倍まではあふれて
 * よい（N 付近で出し入れが往復するちらつきを防ぐヒステリシス）。超えたら
 * 触れられた新しさの順に N 近くまで下ろすが、ピン・話題は必ず残す。 */
console.log("板書系のソフト上限（N の 1.5 倍まではあふれてよい）");
const boardRows = () => cy.nodes().filter((n) =>
  !n.hasClass("peripheral") && !n.isParent()
  && !n.data("outlineBox") && !n.data("outlineGhost")).length;
cy.getElementById("a").data("pinned", 1);
{
  const fillers = [];
  for (let i = 0; i < 30; i++) {
    fillers.push({ group: "nodes", data: {
      id: `fill${i}`, label: `埋め${i}`, type: "concept",
      importance: 0.2, last_rev: i } });
  }
  cy.add(fillers);
}
api.updateTiers();
check(boardRows() <= api.BOARD_MAX + 8,
      `上限を大きく超えたら N 近くまで下ろす（表示 ${boardRows()}）`);
check(cy.nodes(".peripheral").length > 0, "下ろされたぶんは帯に並ぶ");
check(!cy.getElementById("a").hasClass("peripheral"), "ピンしたノードは下ろさない");
check(!cy.getElementById("topic").hasClass("peripheral"), "話題は下ろさない");
api.updateTiers();
check(boardRows() <= api.BOARD_MAX + 8, "続けて呼んでも表示は増減で暴れない");
cy.nodes().filter((n) => n.id().startsWith("fill")).remove();
api.updateTiers();
check(cy.nodes(".peripheral").empty(),
      "N の 1.5 倍以内なら全員そのまま（あふれを許す）");
cy.getElementById("a").data("pinned", 0);

/* 空白の箱を出さない（出現待ちの行しか無いグループに枠を立てない）。
 * 「空白のボックスがある」と実際に報告された症状の回帰テスト。 */
console.log("枠は見えている行が2つ以上のときだけ（出現待ちは数えない）");
uiMode.value = "outline";
cy.elements().remove();
api.mindmapReset();
api.outlineReset();
cy.add([
  { group: "nodes", data: { id: "eb_head", label: "見出しEB", type: "subtopic", importance: 0.9 } },
  { group: "nodes", data: { id: "eb_r1", label: "行EB1", type: "idea", importance: 0.6, container: "eb_head" } },
  { group: "nodes", data: { id: "eb_r2", label: "行EB2", type: "idea", importance: 0.6, container: "eb_head" } },
]);
cy.getElementById("eb_r1").addClass("entering");
cy.getElementById("eb_r2").addClass("entering");
api.runMindmapLayout(1, true);
check(cy.nodes("[?outlineBox]").empty(),
      "中身がすべて出現待ちのうちは枠を立てない（空白の箱）");
cy.getElementById("eb_r1").removeClass("entering");
cy.getElementById("eb_r2").removeClass("entering");
api.runMindmapLayout(1, false);
check(cy.nodes("[?outlineBox]").length === 1,
      "行が見えたら枠が現れる");

/* 箱の外で待つ行（staging）が既存のラベルを隠さない。
 * 「新しく登場するラベルが既存のラベルの上に置かれて下が見えなくなる」と
 * 実際に報告された症状の回帰テスト。 */
console.log("待機行は既存の箱・行の上に置かれない");
cy.elements().remove();
api.mindmapReset();
api.outlineReset();
cy.add([
  { group: "nodes", data: { id: "sgA", label: "見出しSA", type: "subtopic", importance: 0.9 } },
  { group: "nodes", data: { id: "sgA1", label: "行SA1", type: "idea", importance: 0.6, container: "sgA" } },
  { group: "nodes", data: { id: "sgA2", label: "行SA2", type: "idea", importance: 0.6, container: "sgA" } },
  { group: "nodes", data: { id: "sgB", label: "見出しSB", type: "subtopic", importance: 0.9 } },
  { group: "nodes", data: { id: "sgB1", label: "行SB1", type: "idea", importance: 0.6, container: "sgB" } },
  { group: "nodes", data: { id: "sgB2", label: "行SB2", type: "idea", importance: 0.6, container: "sgB" } },
]);
api.runMindmapLayout(1, true);   // 席とスロットが記憶される（boxExisted の前提）
api.setOutlineStageForce(true);   // staging は前面のときだけ働く（テスト用の強制）
cy.add([{ group: "nodes",
          data: { id: "sgNew", label: "新しい行SN", type: "idea",
                  importance: 0.6, container: "sgA" } }]);
api.runMindmapLayout(1, false);
api.setOutlineStageForce(false);
{
  const sp = cy.getElementById("sgNew").position();
  let clash = false;
  cy.nodes().forEach((n) => {
    if (n.id() === "sgNew" || n.data("outlineBox") || n.data("outlineGhost")) return;
    const q = n.position();
    if (Math.abs(q.x - sp.x) < 24 && Math.abs(q.y - sp.y) < 12) clash = true;
  });
  check(!clash, "待機行が他のラベルの真上に置かれない");
  check(sp.x !== 0 || sp.y !== 0, "待機行にも位置が与えられる（原点に置き去りにしない）");
}

setTimeout(() => {
  process.exit(failures ? 1 : 0);
}, 50);
