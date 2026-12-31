#!/usr/bin/env node
/*
 * verify_motion.js — 画面の「動き」を実セッションで定量する（motion score）。
 *
 * --record したセッションの replay.jsonl（画面へ流れた全メッセージ）を、
 * verify_layout.js と同じ**実物の配置アルゴリズム**（app.js から切り出し）に
 * 流し、パッチ適用のたびにノード位置の変化を測る:
 *
 *   - moved px/分 : 2px を超えて動いたノードの移動距離の合計（毎分あたり）
 *   - 最大同時移動 : 1回の更新で同時に動いたノード数の最大
 *   - 更新回数     : 位置が変わった更新の回数（静かな更新は数えない）
 *
 * 「複数の要素が同時に動くと混乱する」「動きが多すぎる」という利用者評価の
 * 指摘を回帰テスト化するための物差し。レイアウトや抑制（BOARD_HOLD・
 * ステージング・微小移動の即時適用）を触ったら、これで前後比較する。
 *
 * 使い方:
 *   node verify_motion.js sessions/<dir> [--mode=outline] [--thin]
 *   node verify_motion.js --latest 3 [--mode=outline]
 *
 * --thin は graph.py の IMP_SEND_DELTA と同じ実質変化フィルタを**受信側で**
 * かける（古い録画 = 間引き前のサーバの出力に、間引き後の挙動を重ねて
 * 効果を見積もるため）。
 *
 * 注意: ヘッドレスでは位置は同期適用される（アニメーションなし）ので、
 * ここで測るのは「最終的にどれだけ・いくつ動いたか」。補間の速さは対象外。
 */

const fs = require("fs");
const path = require("path");

const ROOT = __dirname;
const IMP_SEND_DELTA = 0.12;   // graph.py と揃える

// verify_layout.js の部品（buildSandbox / applyTiers / patchBoundingBox …）を
// 単一ソースのまま使う: 末尾の main() 起動だけを外して評価する。
let layoutSrc = fs.readFileSync(path.join(ROOT, "verify_layout.js"), "utf8");
layoutSrc = layoutSrc.replace(/if \(require\.main === module\) \{[\s\S]*?\n\}\n/, "");
layoutSrc = layoutSrc.replace(/\nmodule\.exports[\s\S]*$/, "\n");
layoutSrc = layoutSrc.replace(
  '"MIN_FIT_ZOOM, MINDMAP_WRAP_AT, OUTLINE_TITLE_WRAP_AT, mindmapEnabled };"',
  '"MIN_FIT_ZOOM, MINDMAP_WRAP_AT, OUTLINE_TITLE_WRAP_AT, mindmapEnabled, " +\n' +
  '    "outlineOrphanSince };"'
);

const runner = `
async function motionMain() {
  const args = process.argv.slice(2);
  const mode = (args.find((a) => a.startsWith("--mode=")) || "--mode=outline").slice(7);
  const thin = args.includes("--thin");
  const holdMs = 1000 * parseFloat(
    (args.find((a) => a.startsWith("--hold=")) || "--hold=0").slice(7));
  let dirs = args.filter((a) => !a.startsWith("--"));
  const latest = args.indexOf("--latest");
  if (latest >= 0) {
    const n = parseInt(args[latest + 1] || "3", 10);
    dirs = fs.readdirSync(path.join(ROOT, "sessions"))
      .filter((d) => fs.existsSync(path.join(ROOT, "sessions", d, "replay.jsonl")))
      .sort().slice(-n).map((d) => path.join("sessions", d));
  }
  if (!dirs.length) {
    console.error("usage: node verify_motion.js sessions/<dir> [--mode=outline] [--thin]");
    process.exit(2);
  }
  for (const dir of dirs) {
    const file = dir.endsWith(".jsonl")
      ? path.join(ROOT, dir)
      : path.join(ROOT, dir, "replay.jsonl");
    if (!fs.existsSync(file)) { console.log(dir + ": replay.jsonl なし"); continue; }
    const cy = cytoscape({ headless: true, styleEnabled: false });
    cy.width = () => SCREEN_W;
    cy.height = () => SCREEN_H;
    patchBoundingBox(cy);
    const api = buildSandbox(cy, { mode });
    const sentNodes = new Map();   // --thin 用: 最後に「通した」内容
    const sentEdges = new Map();
    const drift = new Set(["importance", "last_rev", "weight"]);
    const significant = (last, cur) => {
      if (!last) return true;
      for (const k of new Set([...Object.keys(last), ...Object.keys(cur)])) {
        if (drift.has(k)) continue;
        if (JSON.stringify(last[k]) !== JSON.stringify(cur[k])) return true;
      }
      for (const k of ["importance", "weight"]) {
        if (k in cur && Math.abs((cur[k] || 0) - (last[k] || 0)) >= IMP_SEND_DELTA) return true;
      }
      return false;
    };

    let first = true;
    let passes = 0;          // 位置が動いた更新の回数
    let lastLayoutT = -1e9;  // --hold 用
    let dirty = false;
    let totalMoved = 0;      // 動いた距離の合計 px（>2px のみ）
    let maxMovers = 0;       // 1回の更新で動いたノード数の最大
    let maxDivergent = 0;    // 1回の更新で**別方向に**動いたノード数の最大
    let totalDivergent = 0;
    let lastT = 0;
    const posSnap = () => {
      const m = new Map();
      cy.nodes().forEach((n) => {
        if (n.data("outlineGhost") || n.data("outlineBox")) return;
        const p = n.position();
        m.set(n.id(), { x: p.x, y: p.y });
      });
      return m;
    };
    for (const line of fs.readFileSync(file, "utf8").trim().split("\\n")) {
      let j; try { j = JSON.parse(line); } catch { continue; }
      const m = j.m || {};
      lastT = Math.max(lastT, j.t || 0);
      if (m.type !== "patch" && m.type !== "snapshot") continue;
      let up = m.nodes_upsert || m.nodes || [];
      let eup = m.edges_upsert || m.edges || [];
      if (thin) {
        up = up.filter((n) => {
          const keep = significant(sentNodes.get(n.id), n);
          if (keep) sentNodes.set(n.id, n);
          return keep;
        });
        eup = eup.filter((e) => {
          const keep = significant(sentEdges.get(e.id), e);
          if (keep) sentEdges.set(e.id, e);
          return keep;
        });
      }
      const fresh = new Set();
      up.forEach((n) => {
        const ex = cy.getElementById(n.id);
        const data = {
          id: n.id, label: n.label,
          display: api.displayLabel(n.label),
          displayWide: api.displayLabel(n.label, api.MINDMAP_WRAP_AT, 2),
          displayTitle: api.displayLabel(n.label, api.OUTLINE_TITLE_WRAP_AT, 2),
          type: n.type, importance: n.importance, pinned: !!n.pinned,
          external: (n.source === "document" || !!n.url) ? true : undefined,
          container: n.parent || null,
        };
        if (ex.nonempty()) { ex.data(data); } else {
          cy.add({ group: "nodes", data, position: { x: 0, y: 0 } });
          fresh.add(n.id);
        }
      });
      (m.edges_remove || []).forEach((id) => cy.getElementById(id).remove());
      (m.nodes_remove || []).forEach((id) => cy.getElementById(id).remove());
      eup.forEach((e) => {
        if (cy.getElementById(e.id).nonempty()) return;
        if (cy.getElementById(e.source).empty() || cy.getElementById(e.target).empty()) return;
        cy.add({ group: "edges", data: { id: e.id, source: e.source, target: e.target,
          relation: e.relation || "", count: (e.relations || []).length || 1 } });
      });
      if (!up.length && !eup.length && !(m.nodes_remove || []).length) continue;
      // BOARD_HOLD 相当: 前回の適用から hold 秒たつまではデータだけ溜め、
      // レイアウトは走らせない（実クライアントの5秒静止のシミュレーション）。
      if (holdMs > 0 && j.t - lastLayoutT < holdMs) { dirty = true; continue; }
      lastLayoutT = j.t;
      dirty = false;

      const before = posSnap();
      applyTiers(cy, api, fresh);
      if (api.outlineOrphanSince) {
        for (const k of api.outlineOrphanSince.keys()) {
          api.outlineOrphanSince.set(k, Date.now() - 60000);
        }
      }
      api.runMindmapLayout(1, first);
      first = false;
      let movers = 0, moved = 0;
      const deltas = [];
      posSnap().forEach((p, id) => {
        const b = before.get(id);
        if (!b) return;   // 新規の出現は「移動」に数えない（fresh はフェードで出る）
        const dx = p.x - b.x, dy = p.y - b.y;
        const d = Math.hypot(dx, dy);
        if (d > 2) { movers += 1; moved += d; deltas.push([dx, dy]); }
      });
      // **別方向の同時移動**を数える。全体が同じ方向へ動くのはスクロールと
      // して許容されている（板の成長）。混乱を生むのは、支配的な移動
      // ベクトル（中央値）から 8px 超それて動く要素が同時に複数あるとき。
      let divergent = 0;
      if (deltas.length) {
        const med = (arr) => arr.slice().sort((a, b) => a - b)[Math.floor(arr.length / 2)];
        const mx = med(deltas.map((v) => v[0]));
        const my = med(deltas.map((v) => v[1]));
        divergent = deltas.filter(
          (v) => Math.hypot(v[0] - mx, v[1] - my) > 8).length;
      }
      if (movers) {
        passes += 1;
        totalMoved += moved;
        maxMovers = Math.max(maxMovers, movers);
        maxDivergent = Math.max(maxDivergent, divergent);
        totalDivergent += divergent;
      }
    }
    const mins = Math.max(1e-6, lastT / 60000);
    console.log(
      dir.replace(/^sessions\\//, "") + (thin ? "  [thin]" : "        ") +
      "  mode=" + mode +
      "  moved " + Math.round(totalMoved / mins) + " px/分" +
      "  動いた更新 " + passes + "回" +
      "  最大同時移動 " + maxMovers +
      "  別方向の同時移動 max " + maxDivergent + " / 計 " + totalDivergent
    );
    if (args.includes("--check")) {
      // 回帰の門番（testdata/motion-fixture.jsonl・--hold=5 の基準値 ×1.25）。
      // レイアウトを触ってこれを超えたら、動きが増えている。
      const limits = { px: 8000, passes: 25, movers: 15, divergent: 10 };
      const bad = [];
      if (totalMoved / mins > limits.px) bad.push("moved px/分 > " + limits.px);
      if (passes > limits.passes) bad.push("動いた更新 > " + limits.passes);
      if (maxMovers > limits.movers) bad.push("最大同時移動 > " + limits.movers);
      if (maxDivergent > limits.divergent) bad.push("別方向の同時移動 > " + limits.divergent);
      if (bad.length) {
        console.error("[NG] motion score が基準を超過: " + bad.join(" / "));
        process.exit(1);
      }
      console.log("[ok] motion score は基準内");
    }
  }
}
motionMain();
`;

eval(layoutSrc + runner);
