/*
 * Shared Thoughtspace — 可視化クライアント
 *
 * サーバから届くのは常に差分パッチ。ここでグラフ全体を作り直すことはしない。
 * ノードの追加・削除・重要度変化をその都度アニメーションで反映し、
 * レイアウトはデバウンスしてまとめて流す（発話のたびに全体が跳ねるのを防ぐ）。
 */

// どの版の app.js が動いているかをコンソールで確認できるようにする
// （URL の ?v= はファイルの更新時刻。「直したはずの機能が無い」の切り分け用）。
console.log("NoemaScape UI:", document.currentScript ? document.currentScript.src : "(inline)");

const TYPE_STYLE = {
  topic:        { color: "#f5c542", legend: "話題" },
  // 読み込んだ資料そのもの。会話から生まれた概念とは出自が違うので、
  // 色だけでなく形（角丸の四角）も変えて、一目で見分けられるようにする。
  document:     { color: "#d8c9a3", legend: "資料" },
  subtopic:     { color: "#7cc4ff", legend: "サブトピック" },
  concept:      { color: "#8be0c0", legend: "概念" },
  idea:         { color: "#a3e635", legend: "新しい着想" },
  question:     { color: "#ff9ecb", legend: "問い" },
  assumption:   { color: "#c3a6ff", legend: "前提" },
  uncertainty:  { color: "#ffab6b", legend: "不確かさ" },
  disagreement: { color: "#ff7676", legend: "対立点" },
  term:         { color: "#9aa5b1", legend: "用語" },
};

const LAYOUT_DEBOUNCE_MS = 420;
// 概念が数個しか無いときに、円が画面いっぱいに拡大されるのを防ぐ上限。
const MAX_FIT_ZOOM = 1.15;
// 言及リングの色。白＝あなた、青＝AI。
// 「AI が何の話をしているか」と「AI が自分の話をどう受け取ったか」を
// 同じ地図の上で見分けられるようにするための区別。
const MENTION_COLOR = { user: "#ffffff", assistant: "#7cc4ff" };
// 言及されてからリングが消えるまで。会話のテンポより少し長く残す。
const MENTION_HOLD_MS = 5000;
// 「ひとつめは…」と言った項目を光らせておく時間。
// リングより長いのは、1項目の説明が数十秒に及ぶことがあるため。
const KEY_POINT_HOLD_MS = 20000;
// 中心のグラフに同時に描く最大ノード数。これを超えた分は下の周辺帯へ回す。
// theme.yaml の graph.central_max で上書きできる（表示の振り分けだけ。
// graph.py が保持する総数の上限 MAX_NODES とは別）。
let CENTRAL_MAX = 12;
// 周辺帯に並べる最大数。溢れた分は横スクロールではなく単に出さない。
// theme.yaml の graph.periphery_max で上書きできる。
let PERIPHERY_MAX = 24;
// 板書系（マインドマップ・右へ展開・クラスタ・箇条書き）に出すノード数の
// **ソフト上限**。theme.yaml の graph.board_max で上書き（0 以下で無制限）。
// 厳密に N で切ると N 付近で出し入れが往復してちらつくので、
// BOARD_OVERFLOW 倍まではあふれてよく、超えたときだけ N まで下ろす
// （ヒステリシス。「N が 10 なら 15 まで OK」という指定）。
let BOARD_MAX = 20;
const BOARD_OVERFLOW = 1.5;
// レイアウト開始から、遅くともこの時間後には視点を合わせ直す。
// レイアウトの計算時間 + animationDuration より十分に後ろへ置く。
const LAYOUT_SETTLE_MS = 1600;
// これ以下の数しか増えていなければ、既存のノードは固定したまま置き直す。
// 超えたら地図の性格が変わったとみなして全体を組み直す。
const INCREMENTAL_MAX_NEW = 4;
// 視点を合わせ直す閾値。少し伸び縮みしただけで倍率を変えると、
// ノードは動いていないのに画面全体が動いたように見える。
const REFIT_ZOOM_RATIO = 1.12;
// 画面に収めたときの縮尺の下限（快適さの基準）。レイアウトがモデル座標で
// 広がりすぎると、fit しても縮尺がここを割ってノードが読めない大きさになる。
// そのときは視点ではなく**配置の方**を縮める（compactIfSprawled）。
const MIN_FIT_ZOOM = 0.45;
// 片側への寄りを「合わせ直すべき」と見なす閾値。画面の大きさではなく
// **動かせる余地**（画面と枠の差の半分）に対する割合で見る。画面幅に対する
// 割合だと、枠が画面の2/3を占めるときに寄り切っていても閾値に届かない。
// 小さな偏りまで直すと地図がじわじわ揺れるので、下限も併せて置く。
// 目安: 片側の余白がもう一方の半分程度まで偏ったら合わせ直す
// （0.3 は「余白の比が 0.7 : 1.3」に相当）。上下でも左右でも同じ物差し。
const OFFCENTER_ROOM_RATIO = 0.3;   // 余地に対してこの割合を超えて寄ったら直す
const OFFCENTER_MIN_PX = 30;        // これ未満のずれは無視する（揺らさない）
const OFFCENTER_MIN_ROOM = 24;      // 動かせる余地がこれ未満なら諦める
const ENTER_MS = 450;
const EXIT_MS = 320;
// 地図の変形アニメーションの速さ。theme.yaml の graph.animation_scale で
// 上書きできる（1 = 既定、2 = 2倍ゆっくり、0.5 = きびきび）。「変形が
// 早すぎて観ていて忙しい」という指摘から。レイアウトの移動・視点合わせ・
// ノードの大きさの transition すべてに同じ倍率が掛かる。
let ANIM_SCALE = 1;
const animMs = (base) => Math.round(base * ANIM_SCALE);
// 日本語ラベルは空白が無く cytoscape の text-wrap が効かないため、
// 表示用にこの文字数で明示的に改行を入れる。
const WRAP_AT = 8;
const NO_LINE_START = /^[ぁぃぅぇぉっゃゅょゎァィゥェォッャュョヮヵヶーゝゞ・、。，．,.!?！？：；」』）\)】〕]/;

const el = (id) => document.getElementById(id);

// 注視デバッグの表示状態。宣言は最初の使用（トグルの配線）より前に置くこと。
let gazeDebugOn = localStorage.getItem("thoughtspace.gazedebug") === "1";

/* ------------------------------------------------------------------ */
/* テーマ（theme.yaml → GET /theme → CSS 変数と地図のスタイル）           */
/* ------------------------------------------------------------------ */

/* フォント・色・サイズの一括設定。既定値は CSS の var(--x, fallback) と
 * TYPE_STYLE が持ち、ここでは「設定があるものだけ」上書きする。 */
const THEME_CSS_VARS = {
  "colors.accent": ["--accent", ""],
  "colors.background": ["--bg", ""],
  // 3ペインの背景色。center は body の --bg そのもの（colors.background の
  // 別名。中央＝地図の地の色で、半透明の左右パネルにも薄く透ける）。
  "colors.center_background": ["--bg", ""],
  "colors.left_background": ["--panel-left-bg", ""],
  "colors.right_background": ["--panel-right-bg", ""],
  "colors.foreground": ["--fg", ""],
  "key_points.font_size": ["--kp-size", "px"],
  "key_points.title_size": ["--kp-title-size", "px"],
  "key_points.color": ["--kp-color", ""],
  "transcript.font_size": ["--tr-size", "px"],
  "transcript.agent_bubble": ["--tr-agent-bg", ""],
  "transcript.agent_color": ["--tr-agent-color", ""],
  "transcript.user_bubble": ["--tr-user-bg", ""],
  "transcript.user_color": ["--tr-user-color", ""],
  "subtitle.font_size": ["--sub-size", "px"],
  "subtitle.color": ["--sub-color", ""],
  "references.title_size": ["--ref-title-size", "px"],
  "references.note_size": ["--ref-note-size", "px"],
  "references.kind_size": ["--ref-kind-size", "px"],
  "references.title_color": ["--ref-title-color", ""],
  "references.note_color": ["--ref-note-color", ""],
  "references.kind_color": ["--ref-kind-color", ""],
  "references.icon_size": ["--ref-icon-size", "px"],
  "references.thumb_size": ["--ref-thumb-size", "px"],
  "references.width": ["--right-w", "px"],
  "transcript.width": ["--left-w", "px"],
  "summary.font_size": ["--sum-size", "px"],
  "tasks.font_size": ["--task-size", "px"],
  "periphery.font_size": ["--chip-size", "px"],
  "tasks.width": ["--task-w", "px"],
  "tasks.color": ["--task-color", ""],
  "clock.font_size": ["--clock-size", "px"],
  "clock.color": ["--clock-color", ""],
  "figure.left": ["--figure-left", "vw"],
};

async function loadTheme() {
  let theme;
  try {
    theme = await (await fetch("/theme")).json();
  } catch (error) {
    return;   // テーマが無くても画面は既定値で成り立つ
  }
  if (!theme || typeof theme !== "object") return;

  const dig = (path) =>
    path.split(".").reduce((node, key) => (node && typeof node === "object" ? node[key] : undefined), theme);

  Object.entries(THEME_CSS_VARS).forEach(([path, [cssVar, unit]]) => {
    const value = dig(path);
    if (value === undefined || value === null || value === "") return;
    document.documentElement.style.setProperty(cssVar, `${value}${typeof value === "number" ? unit : ""}`);
  });

  // 地図側（cytoscape は CSS 変数を読めないので、直接スタイルを更新する）
  const nodeColors = dig("graph.node_colors");
  if (nodeColors && typeof nodeColors === "object") {
    Object.entries(nodeColors).forEach(([key, color]) => {
      if (TYPE_STYLE[key] && color) TYPE_STYLE[key].color = String(color);
    });
    buildLegend();
  }
  const labelSize = dig("graph.label_size");
  if (labelSize) cy.style().selector("node").style("font-size", Number(labelSize));
  // 変形アニメーションの速さ（1 = 既定、2 = 2倍ゆっくり）。レイアウトの
  // 移動（animMs 経由）に加え、ノードの大きさの transition にも掛ける。
  const animScale = Number(dig("graph.animation_scale"));
  if (Number.isFinite(animScale) && animScale > 0) {
    ANIM_SCALE = animScale;
    cy.style().selector("node").style("transition-duration", `${Math.round(320 * animScale)}ms`);
  }
  // 箇条書きの折り返し幅（見出しと行）。大きくするほど普通の箇条書きに
  // 近い横長の行になる。既存ノードの表示も作り直す（loadTheme は非同期で、
  // スナップショットが先に描かれていることがある）。
  {
    const outlineWrap = Number(dig("outline.wrap"));
    if (Number.isInteger(outlineWrap) && outlineWrap >= 8) {
      OUTLINE_TITLE_WRAP_AT = outlineWrap;
      cy.nodes().forEach((n) => {
        const label = n.data("label");
        if (label) n.data("displayTitle", displayLabel(label, OUTLINE_TITLE_WRAP_AT, 2));
      });
      if (outlineMode()) scheduleLayout();
    }
  }

  // 箇条書きのグループ枠（node.outline-box）。cytoscape のノードなので
  // CSS 変数では届かず、ここで直接上書きする。色と不透明度は別のキー
  // （cytoscape は background-opacity / border-opacity が独立のため）。
  {
    const boxStyle = {};
    const bg = dig("outline.box_background");
    if (bg) boxStyle["background-color"] = String(bg);
    const bgOpacity = Number(dig("outline.box_background_opacity"));
    if (Number.isFinite(bgOpacity) && bgOpacity >= 0 && bgOpacity <= 1) {
      boxStyle["background-opacity"] = bgOpacity;
    }
    const border = dig("outline.box_border");
    if (border) boxStyle["border-color"] = String(border);
    const borderOpacity = Number(dig("outline.box_border_opacity"));
    if (Number.isFinite(borderOpacity) && borderOpacity >= 0 && borderOpacity <= 1) {
      boxStyle["border-opacity"] = borderOpacity;
    }
    const borderWidth = Number(dig("outline.box_border_width"));
    if (Number.isFinite(borderWidth) && borderWidth >= 0) {
      boxStyle["border-width"] = borderWidth;
    }
    if (Object.keys(boxStyle).length) {
      cy.style().selector("node.outline-box").style(boxStyle);
    }
  }
  cy.style().update();

  // 画面に出すノード数（中心の地図 / 下の周辺帯）。表示の振り分けだけで、
  // graph.py が保持する総数（MAX_NODES）は変えない。テーマの読み込みは
  // 非同期なので、先にスナップショットが描かれていたら振り分け直す。
  const centralMax = Number(dig("graph.central_max"));
  const peripheryMax = Number(dig("graph.periphery_max"));
  let tiersTouched = false;
  if (Number.isInteger(centralMax) && centralMax > 0) {
    CENTRAL_MAX = centralMax;
    tiersTouched = true;
  }
  if (Number.isInteger(peripheryMax) && peripheryMax >= 0) {
    PERIPHERY_MAX = peripheryMax;
    tiersTouched = true;
  }
  // 板書系のソフト上限（0 で無制限にできるので、0 も受け付ける）。
  const boardMax = Number(dig("graph.board_max"));
  if (Number.isInteger(boardMax) && boardMax >= 0) {
    BOARD_MAX = boardMax;
    tiersTouched = true;
  }
  if (tiersTouched && cy.nodes().length && updateTiers()) scheduleLayout();

  // ヘッダの「通知」切り替え（声/チャイム/なし）。既定では出さない
  // （通知手段は既定のチャイムのまま。切り替えを使う人だけが
  // theme.yaml の header.announce_switch: true で出す）。
  if (dig("header.announce_switch") === true) {
    const group = el("announce-group");
    if (group) group.hidden = false;
  }

  // 字幕・注視表示・黒板・入れ子のトグルとメーター（概念/関係/更新/抽出）も
  // 既定では出さない（実験画面をシンプルに保つ）。機能は生きたまま——
  // 字幕そのものは既定オンのまま出る。使う人だけが theme.yaml で表示する。
  [["header.subtitle_switch", "caption-toggle"],
   ["header.gaze_switch", "gaze-debug-toggle"],
   ["header.blackboard_switch", "blackboard-toggle"],
   ["header.nesting_switch", "nesting"]].forEach(([path, id]) => {
    if (dig(path) === true) {
      const input = el(id);
      const label = input && input.closest("label");
      if (label) label.hidden = false;
    }
  });
  if (dig("header.meters_switch") === true) {
    const meters = el("meters");
    if (meters) meters.hidden = false;
  }
}

loadTheme();

// ヘッドレス撮影（look_at_screen）の待ち合わせ。?shotdelay=3500 付きで開かれたら、
// 遅い画像リソースを掴んで **window の load イベントを遅らせる**。
// ヘッドレスの Chrome は load を待ってから撮影するので、そのあいだに
// WebSocket のスナップショットが届いて描画された画面が写る
// （fetch では load を止められない。画像の読み込みは load を遅らせる）。
{
  const shotDelay = new URLSearchParams(location.search).get("shotdelay");
  if (shotDelay) {
    const holder = new Image();
    holder.src = `/slow?ms=${encodeURIComponent(shotDelay)}`;
  }
}

/* ------------------------------------------------------------------ */
/* 言語（--lang en で全 UI が英語になる）                                */
/* ------------------------------------------------------------------ */

/* サーバの --lang が control_state で届く。ja は HTML/CSS の既定の日本語を
 * そのまま使い、en のときだけこの表で引く。t(ja, en) が全ての動的文の入口。 */
let uiLang = "ja";
const t = (ja, en) => (uiLang === "en" ? en : ja);

/* 全体一時停止（⌘S）の状態。宣言をここ（ファイル先頭側）に置くのは、
 * runLayout・時計・見張りなど前方で定義される関数からも参照するため。
 * 実体（トグルの送信・保留の適用）は音声コントロール節の setFrozenUI。 */
let screenFrozen = false;
const frozenQueue = [];
let frozenLayoutPending = false;

// 参照事例の kind と話題見出しは抽出スキーマ側が日本語の列挙なので、表示で訳す。
const EN_KIND = {
  事例: "example", 製品: "product", 論文: "paper", 人物: "person",
  出来事: "event", 技術: "technology", 書籍: "book", 資料: "document", 図: "figure",
  動画: "video",
};

const EN_LEGEND = {
  topic: "topic", document: "document", subtopic: "subtopic", concept: "concept",
  idea: "idea", question: "question", assumption: "assumption",
  uncertainty: "uncertainty", disagreement: "disagreement", term: "term",
};

/* セッションの経過時間（ヘッダの時計）。開始時刻はサーバが持ち、
 * control_state の started_at で届く（ブラウザを開き直しても続きから数える）。
 * countdown_minutes（--countdown。実験セッションでは自動で 10 分）が来ていれば
 * 残り時間のカウントダウン表示になり、0 で赤い 0:00 のまま止まる。 */
let sessionClockTimer = null;

function startSessionClock(startedAt, countdownMinutes) {
  const node = el("session-clock");
  if (!node) return;
  clearInterval(sessionClockTimer);
  const limit = Number(countdownMinutes) > 0 ? Math.round(Number(countdownMinutes) * 60) : 0;
  const tick = () => {
    if (screenFrozen) return;   // ⌘S 中は時計の表示も止める（解除で追いつく）
    const elapsed = Math.max(0, Math.floor(Date.now() / 1000 - startedAt));
    const total = limit ? Math.max(0, limit - elapsed) : elapsed;
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    node.textContent = hours
      ? `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`
      : `${minutes}:${String(seconds).padStart(2, "0")}`;
    node.classList.toggle("clock-expired", limit > 0 && elapsed >= limit);
  };
  tick();
  sessionClockTimer = setInterval(tick, 1000);
}

/* 評価実験の条件（--condition）。サーバの control_state で
 * 届く。c1 = 音声＋書き起こしのみ（書き起こしはリアルタイムのまま。他は空白）、
 * c2 = 可視化を見るだけ（参照事例と指さしが無い）、c3 = フル（既定）。
 * 表示の隠しは CSS（body.cond-c1 / .cond-c2）、指さしの停止はこの変数で行う。 */
let experimentCondition = "c3";

/* 会議への参加のしかた（control_state の participation）。text=声を出さず
   テキストで発言 / silent=一切発言しない。バッジと字幕の残し時間が変わる。 */
let participationMode = "voice";
const SUBTITLE_HOLD_TEXT_MS = 30000;   // テキスト参加: 字幕が発言そのものなので長く残す

function applyParticipation(mode) {
  if (!["voice", "text", "silent"].includes(mode)) return;
  participationMode = mode;
  document.body.classList.toggle("part-text", mode === "text");
  document.body.classList.toggle("part-silent", mode === "silent");
  const badge = el("participation-badge");
  if (!badge) return;
  badge.hidden = mode === "voice";
  badge.textContent = mode === "text"
    ? t("💬 テキストで参加", "💬 Text only")
    : mode === "silent" ? t("👁 整理のみ（発言しない）", "👁 Observing only") : "";
}

function applyCondition(condition) {
  if (!["c1", "c2", "c3"].includes(condition)) return;
  experimentCondition = condition;
  document.body.classList.toggle("cond-c1", condition === "c1");
  document.body.classList.toggle("cond-c2", condition === "c2");
}

function applyLanguage(lang) {
  if (lang === uiLang) return;
  uiLang = lang;
  if (lang !== "en") return;
  document.documentElement.lang = "en";

  // 静的な文字列を差し替える。CSS の :empty::after は style.css 側の
  // html[lang="en"] 上書きが受け持つ。
  const set = (id, text) => { const node = el(id); if (node) node.textContent = text; };
  // 言語が届く前に描かれたエッジ名を引き直す（初期スナップショット対策）
  cy.edges().forEach((edge) => {
    const relations = edge.data("relations");
    if (Array.isArray(relations) && relations.length)
      edge.data("relation", relations.slice(0, 2).join(" / "));
  });
  set("topic-label", "TOPIC");
  if (el("topic").textContent === "まだ会話が始まっていません")
    set("topic", "The conversation has not started yet");
  set("caption-topic-label", "TOPIC");
  set("refit", "Fit view");
  set("leave", "End session");
  set("summary-head", "Summary");
  set("transcript-head", "Utterances");
  const refHead = document.querySelector("#reference-panel .panel-head");
  refHead.firstChild.textContent = "References ";
  document.querySelector("#effort-group .control-label").textContent = "Reasoning";
  const toggles = { "caption-toggle": "Subtitles", nesting: "Nesting",
                    "blackboard-toggle": "Board", autofit: "Auto fit" };
  const bbHead = el("blackboard-head");
  if (bbHead) bbHead.firstChild.textContent = "Blackboard (instructions sent to the AI)";
  el("figure-dock").title = "Send to the dock (you can bring it back)";
  el("figure-close").title = "Close (Esc)";
  const layoutLabels = { network: "Network", mindmap: "Mind map", right: "Rightward",
                         cluster: "Clusters", outline: "Outline" };
  document.querySelectorAll("#layout-mode option").forEach((option) => {
    option.textContent = layoutLabels[option.value] || option.textContent;
  });
  // アイコンボタンの説明（title）。ボタンの見た目は言語に依らない。
  setMicUI(micMuted);
  setPauseUI(aiPaused);
  const userWave = el("user-wave");
  if (userWave) userWave.title = "You are speaking";
  const aiWave = el("ai-wave");
  if (aiWave) aiWave.title = "The AI is speaking";
  document.querySelector("#announce-group .control-label").textContent = "Alerts";
  const announceLabels = { voice: "Voice", chime: "Chime", none: "Off" };
  document.querySelectorAll("#announce button").forEach((button) => {
    button.textContent = announceLabels[button.dataset.announce] || button.textContent;
  });
  Object.entries(toggles).forEach(([id, text]) => {
    const label = el(id)?.closest("label");
    if (label) label.childNodes[label.childNodes.length - 1].textContent = " " + text;
  });
  el("hint").innerHTML =
    'Start talking and the concept terrain will grow here.<br>' +
    '<span class="hint-sub">Drop documents, or paste text or a URL (⌘V) onto this screen to load them.</span>';
  const dz = document.querySelector("#dropzone-card");
  dz.childNodes[0].textContent = "Drop documents here";
  dz.querySelector("span").textContent = "PDF / text / Markdown / HTML / images / links / selected text (text, URLs and images can also be pasted)";
  document.querySelector("#periphery-title").firstChild.textContent = "Related ";
  const rings = document.querySelectorAll("#ring-legend .legend-item");
  if (rings[0]) rings[0].lastChild.textContent = "you mentioned";
  if (rings[1]) rings[1].lastChild.textContent = "AI mentioned";
  buildLegend();
  // 接続状態の文字は、初期表示のままのときだけ差し替える
  // （すでに「接続済み」等に変わっていたら setStatus 側が t() で出している）。
  if (el("status-text").textContent === "接続中…")
    el("status-text").textContent = "Connecting…";
  else if (el("status-text").textContent === "接続済み")
    el("status-text").textContent = "Connected";
  // メーターの単位と推論量ボタン
  const units = ["concepts", "links", "updates", "extract"];
  document.querySelectorAll(".meter-unit").forEach((node, i) => {
    if (units[i]) node.textContent = units[i];
  });
  const efforts = { low: "Lo", medium: "Mid", high: "Hi" };
  document.querySelectorAll("#effort button").forEach((b) => {
    b.textContent = efforts[b.dataset.effort] || b.textContent;
  });
  // control_state はスナップショット（参照事例の描画）より後に届くので、
  // すでに日本語で描いたカードを英語で描き直す。
  renderReferences(null);
}

// 入れ子対応のレイアウトを登録する。読めなければ内蔵 cose に落とす
// （入れ子は崩れるが、地図そのものは出る）。
const LAYOUT_NAME = (() => {
  try {
    cytoscape.use(window.cytoscapeFcose);
    return "fcose";
  } catch (error) {
    console.warn("fcose を読み込めませんでした。内蔵 cose を使います。", error);
    return "cose";
  }
})();

/* ------------------------------------------------------------------ */
/* cytoscape 初期化                                                     */
/* ------------------------------------------------------------------ */

const cy = cytoscape({
  container: el("canvas"),
  // minZoom は起動時の仮値。ノードが入ったら updateZoomLimit() が
  // 「グラフ全体が画面の約1/2より小さくならない」動的な下限に置き換える
  // （ズームダウンしすぎて地図が点になる、と実際に報告された）。
  minZoom: 0.15,
  // 一部を詳しく見たい場合のために、手動のズームインは深めに許す
  // （自動フィットの上限は別で MAX_FIT_ZOOM が持つ）。
  maxZoom: 3.2,
  style: [
    {
      // ラベルはノードの外（下）に置く。日本語ラベルは円の中に収まらず、
      // 中に入れると文字が円からはみ出して読めなくなる。
      selector: "node",
      style: {
        "background-color": (n) => styleOf(n.data("type")).color,
        "background-opacity": 0.95,
        // 話題から外れたものは小さく。焦点との差を大きく取ることで、
        // 「いまどこを見ているか」がひと目で分かるようにする。
        width: "mapData(importance, 0, 1, 20, 40)",
        height: "mapData(importance, 0, 1, 20, 40)",
        label: "data(display)",
        "text-wrap": "wrap",
        "text-valign": "bottom",
        "text-halign": "center",
        "text-margin-y": 5,
        "font-size": 11,
        "font-weight": 600,
        "line-height": 1.3,
        color: "#dbe4ee",
        "text-outline-color": "#0d1016",
        "text-outline-width": 2.5,
        "text-outline-opacity": 0.95,
        "border-width": 0,
        "transition-property": "width height background-color border-width opacity",
        "transition-duration": "320ms",
      },
    },
    {
      // 入れ子の親。中に子を並べる枠として描く。
      //
      // 大きさは cytoscape が子から自動で決めるため、こちらでは指定できない。
      // 塗りを薄くして枠線で示し、ラベルは中身と重ならないよう上に置く。
      selector: "node:parent",
      style: {
        "background-opacity": 0.1,
        "background-color": (n) => styleOf(n.data("type")).color,
        "border-width": 1.5,
        "border-color": (n) => styleOf(n.data("type")).color,
        "border-opacity": 0.55,
        shape: "round-rectangle",
        padding: 12,
        "text-valign": "top",
        "text-halign": "center",
        "text-margin-y": -6,
        "font-size": 12,
        color: (n) => styleOf(n.data("type")).color,
        "z-index": 1,
      },
    },
    {
      // 話題は常に地図の芯なので、焦点でなくても大きめに保つ。
      selector: 'node[type = "topic"]',
      style: {
        width: "mapData(importance, 0, 1, 38, 56)",
        height: "mapData(importance, 0, 1, 38, 56)",
        "font-size": 12,
      },
    },
    {
      // **外部の実体を指しているノードは角丸四角にする。**
      //
      // 会話から立ち上がった概念（円）と、持ち込まれた資料や URL（四角）は
      // 出自が違う。色だけで分けると、話題や問いの色と competing してしまい
      // 「これは会話の中の概念か、外から来たものか」が読み取れない。
      // 形は色と独立に効くので、どの型の上にも重ねられる。
      //
      // 判定は型ではなく `external`（source が document、または url を持つ）。
      // 型は会話の中で変わりうるが、出どころは変わらないため。
      selector: "node[?external]",
      style: {
        shape: "round-rectangle",
        width: "mapData(importance, 0, 1, 34, 50)",
        height: "mapData(importance, 0, 1, 24, 34)",
        "border-width": 1.5,
        "border-color": "#d8c9a3",
        "border-opacity": 0.6,
        "font-size": 11,
      },
    },
    {
      // 収集した情報に画像がある概念は、その画像をノードの塗りにする
      // （Engelbart のノードにデモ動画のサムネイル、資料の概念に切り出した図）。
      // 形（出どころ）と大きさ（焦点）の意味はそのまま残る。:childless は
      // 入れ子の親（枠）に画像を貼らないため。読めない大きさで引き伸ばされ、
      // 中の子が見えなくなる。
      selector: "node[image]:childless",
      style: {
        "background-image": "data(image)",
        "background-fit": "cover",
        "background-image-opacity": 1,
      },
    },
    {
      // pin は破線にして、言及リング（実線）と見分けられるようにする。
      selector: "node[?pinned]",
      style: {
        "border-width": 2,
        "border-style": "dashed",
        "border-color": "#ffffff",
        "border-opacity": 0.7,
      },
    },
    {
      // 抽出が「いま議論の中心」と判断した概念。
      //
      // 大きさとハローだけで示し、枠線は使わない。枠線は「誰が言及したか」
      // 専用の表現にしてある。両方が枠線を使うと、白い枠が焦点なのか
      // 自分の発言なのか区別できなくなる。
      selector: "node.focus",
      style: {
        width: "mapData(importance, 0, 1, 54, 84)",
        height: "mapData(importance, 0, 1, 54, 84)",
        "font-size": 13,
        "overlay-color": "#ffffff",
        "overlay-opacity": 0.1,
        "overlay-padding": 8,
        color: "#ffffff",
        "z-index": 10,
      },
    },
    {
      // いま口に出された概念。リングの色が「誰が言ったか」を表す。
      // 抽出（2〜4秒）を待たず、発話テキストとの文字列照合で即座に点く。
      selector: "node.mention-agent",
      style: {
        "border-width": 4,
        "border-color": MENTION_COLOR.assistant,
        "border-opacity": 1,
        "overlay-color": MENTION_COLOR.assistant,
        "overlay-opacity": 0.15,
        "overlay-padding": 11,
        color: "#ffffff",
        "z-index": 20,
      },
    },
    {
      selector: "node.mention-user",
      style: {
        "border-width": 4,
        "border-color": MENTION_COLOR.user,
        "border-opacity": 1,
        "overlay-color": MENTION_COLOR.user,
        "overlay-opacity": 0.18,
        "overlay-padding": 11,
        color: "#ffffff",
        "z-index": 21,
      },
    },
    {
      // いま指しているノード。
      //
      // 枠線（言及・pin）とハロー（焦点）はすでに意味を持っているので、
      // 注視には underlay を使う。ノードの背後に敷く光で、「そこに指がある」
      // ことだけを示し、他のどの状態とも重ねて読める。
      selector: "node.gazed",
      style: {
        "underlay-color": "#ffffff",
        "underlay-opacity": 0.22,
        "underlay-padding": 10,
        "z-index": 22,
      },
    },
    {
      // 共同注視。ユーザーがカーソルで指しているノードを、AI も直前に
      // 口にしている（青リング）とき。同じものを一緒に見ている状態なので、
      // どちらか一方のときより強い光（金色）で示す。
      selector: "node.joint",
      style: {
        "underlay-color": "#ffd76a",
        "underlay-opacity": 0.42,
        "underlay-padding": 15,
        "z-index": 23,
      },
    },
    {
      // 周辺帯に退避した概念は中心のグラフから外す。
      // 消してしまうと会話が戻ってきたときに再構築になるので、隠すだけにする。
      // display:none は他のどの指定より後に置く必要がある。
      selector: "node.peripheral",
      style: { display: "none" },
    },
    {
      selector: "edge",
      style: {
        "curve-style": "bezier",
        // 同じ組の関係は1本にまとめてある（graph.py 側）。束ねた本数を
        // 太さで表す。何度も結ばれた繋がりほど太い。
        width: "mapData(count, 1, 4, 1.0, 5.0)",
        "line-color": "rgba(255,255,255,0.16)",
        "target-arrow-color": "rgba(255,255,255,0.22)",
        "target-arrow-shape": "triangle",
        "arrow-scale": 0.65,
        "transition-property": "line-color width opacity",
        "transition-duration": "320ms",
      },
    },
    {
      // 関係ラベルは、焦点の周りと「束ねた線」にだけ出す。
      //
      // 全エッジに出すと「用語」「前提」の文字で画面が埋まり、地形が読めなく
      // なる。逆に、何度も結び直された線は地図の骨格なので、焦点から外れて
      // いても名前が見えていた方がよい。
      selector: "edge.focus, edge.bundled",
      style: {
        "line-color": "rgba(255,255,255,0.5)",
        "target-arrow-color": "rgba(255,255,255,0.55)",
        label: "data(relation)",
        "font-size": 9,
        color: "#aab6c4",
        "text-rotation": "autorotate",
        "text-background-color": "#0d1016",
        "text-background-opacity": 0.8,
        "text-background-padding": 2,
      },
    },
    {
      // 束ねた線は太いので、その上に載る文字は下地を濃くしないと読めない。
      selector: "edge.bundled",
      style: {
        "font-size": 10,
        color: "#e8eef6",
        "text-background-opacity": 0.92,
        "text-background-padding": 3,
      },
    },
    {
      // 入れ子表示のときの親子間エッジ。包含は親の枠で既に表現されているのに、
      // 同じ親子を線でも結ぶと枠の中を曲線が走って煩雑になる（実際にそう
      // 指摘された）。display:none は他の指定より後に置く。
      selector: "edge.nested-link",
      style: { display: "none" },
    },
    {
      // マインドマップ表示のノード。ラベルを**中に収めた横長のラウンドレクト**
      // にする（jsMind 等の見慣れた形）。円の下にラベルを置く通常表示と違い、
      // 箱そのものが文字の入れ物になる。ラベルは折り返さず原文のまま
      // （data(label)）。大きさ＝重要度の意味は文字の大きさで残す。
      // このブロックは node.focus / node[type="topic"] より後に置くこと
      // （width/height/shape の上書きは後勝ち）。
      selector: "node.mindmap",
      style: {
        shape: "round-rectangle",
        // 1行のままだと長いラベルで横長になりすぎる。箱用に広めの幅で
        // 折った displayWide を使う（\n を効かせるため text-wrap は wrap）。
        label: "data(displayWide)",
        width: "label",
        height: "label",
        padding: "7px",
        "text-valign": "center",
        "text-halign": "center",
        "text-margin-y": 0,
        "font-size": "mapData(importance, 0, 1, 10, 14)",
        "text-wrap": "wrap",
        "line-height": 1.25,
        // 基底の transition（width height …）を**必ず外す**。数値 → "label" は
        // 補間できず、トグル直後のノードが円の大きさのまま固まる
        // （実測: 幹のノードだけ 80px 四方の巨大な箱になった）。
        "transition-property": "background-color opacity",
      },
    },
    {
      // マインドマップの焦点は、大きさの代わりに文字とハローで際立たせる。
      selector: "node.mindmap.focus",
      style: { "font-size": 16 },
    },
    {
      // マインドマップ表示の「木の枝」。直角の枝（taxi）にすると、
      // 力学レイアウトの自由な線と一目で区別でき、木構造として読める。
      selector: "edge.tree-link",
      style: {
        "curve-style": "taxi",
        "taxi-direction": "horizontal",
        "taxi-turn": "40%",
        "line-color": "rgba(255,255,255,0.28)",
        "target-arrow-shape": "none",
      },
    },
    {
      // マインドマップ表示で、木に採用されなかった繋がり（横断リンク）は
      // **描かない**。当初は破線で残していたが、会話が進むと本数が増えて
      // 木が読めなくなった（「多すぎて煩雑」と実際に指摘された）。
      selector: "edge.cross-link",
      style: { display: "none" },
    },
    {
      // 例外は「いま議論している繋がり」（焦点）だけ。破線で控えめに出す。
      // このブロックは .cross-link より後に置くこと（後の指定が勝つ）。
      selector: "edge.cross-link.focus",
      style: {
        display: "element",
        "line-style": "dashed",
        "line-dash-pattern": [6, 4],
        "line-color": "rgba(255,255,255,0.4)",
        "target-arrow-color": "rgba(255,255,255,0.45)",
      },
    },
    {
      // 根から辿れない塊を根に繋ぐ仮想の枝。データ上の関係ではないことを
      // 点線で示す（graph には存在しない、画面だけの線）。
      selector: "edge.tree-virtual",
      style: {
        "line-style": "dotted",
        "line-color": "rgba(255,255,255,0.18)",
        width: 1.5,
        "target-arrow-shape": "none",
      },
    },
    {
      // 箇条書き（outline）モードの項目。左上の「いまの要点」と同じ形を
      // キャンバスの上でやる: 大項目（見出し）に中項目がぶら下がる木を、
      // 字下げした行として並べる。箱は文字の入れ物で、行頭に「・」を置く。
      selector: "node.outline",
      style: {
        shape: "round-rectangle",
        // 行も見出しと同じ広い折り返し（displayTitle）。マインドマップの
        // 12 文字折り（displayWide）を流用すると縦長の箱が並んでしまう。
        // 普通の箇条書きのように横長の行で読ませる。
        label: "data(displayTitle)",
        width: "label",
        height: "label",
        padding: "6px",
        "text-valign": "center",
        "text-halign": "center",
        "font-size": "mapData(importance, 0, 1, 11, 14)",
        // 基本の node スタイル（600）のままだと箱の中が全部半太字で
        // 読みづらい、と指摘された。行は普通の太さに戻す。
        "font-weight": "normal",
        "text-wrap": "wrap",
        "line-height": 1.3,
        "background-opacity": 0.28,
        "border-width": 0,
        // グループ枠（.outline-box）より上に描く（同じ z だと挿入順で
        // 後から作られた枠が行の上に乗る）。
        "z-index": 1,
        // 数値 → "label" は補間できない（.mindmap と同じ理由）。
        "transition-property": "background-color opacity",
      },
    },
    {
      // 大項目（木の根）＝箱のタイトル。行と見分けが付かないと指摘されたので、
      // **塗りつぶしのタイトルバー**にする: 濃い塗り＋暗い文字＋太字＋大きめ。
      // 行（background-opacity 0.28・明るい文字）とは一目で別物になる。
      selector: "node.outline.outline-root",
      style: {
        // 見出しは広めの幅で折る（12 文字折りだと不要な2行になる）。
        label: "data(displayTitle)",
        "font-size": "mapData(importance, 0, 1, 15, 18)",
        // bold は潰れる・暗色文字は基本スタイルの暗い縁取りと同化して
        // 読めない（スクリーンショットで報告された）。文字は行と同じ
        // 明色＋縁取りのまま、見出しらしさは濃いめの塗り・大きさ・
        // 広い折り返しで出す。
        "font-weight": 600,
        "background-opacity": 0.5,
        padding: "8px",
        "border-width": 0,
      },
    },
    {
      // 話題からそれて graph から消えた行（引退中）。薄く残す。
      selector: "node.outline-retired",
      style: { opacity: 0.35 },
    },
    {
      // 箇条書きでも**ピンの破線が見える**ように（.outline の border-width: 0
      // が後勝ちで消していた——タップは効いているのに印が出ず「ピンできない」
      // ように見える）。ピン → 言及の順（言及リングが勝つ）は通常表示と同じ。
      selector: "node.outline[?pinned]",
      style: {
        "border-width": 2,
        "border-style": "dashed",
        "border-color": "#ffffff",
        "border-opacity": 0.7,
      },
    },
    {
      // 言及リングも同じ理由で .outline より後に置き直す。
      // いま話題の行の点灯。枠線だけでは目立たないと指摘されたので、
      // 濃い塗り＋背後の光（underlay）で「いまここ」をはっきり示す。
      // 白=ユーザー / 青=AI の約束（§8.4）はそのまま。
      selector: "node.outline.mention-agent",
      style: { "border-width": 4, "border-style": "solid",
               "border-color": MENTION_COLOR.assistant, "border-opacity": 1,
               "background-opacity": 0.8,
               "underlay-color": MENTION_COLOR.assistant,
               "underlay-opacity": 0.3, "underlay-padding": 10 },
    },
    {
      selector: "node.outline.mention-user",
      style: { "border-width": 4, "border-style": "solid",
               "border-color": MENTION_COLOR.user, "border-opacity": 1,
               "background-opacity": 0.8,
               "underlay-color": MENTION_COLOR.user,
               "underlay-opacity": 0.3, "underlay-padding": 10 },
    },
    {
      // マインドマップ系の箱も同じ強さで点ける。
      selector: "node.mindmap.mention-agent",
      style: { "background-opacity": 0.8,
               "underlay-color": MENTION_COLOR.assistant,
               "underlay-opacity": 0.3, "underlay-padding": 10 },
    },
    {
      selector: "node.mindmap.mention-user",
      style: { "background-opacity": 0.8,
               "underlay-color": MENTION_COLOR.user,
               "underlay-opacity": 0.3, "underlay-padding": 10 },
    },
    {
      // 収集した画像を持つ概念は、箱（マインドマップ・箇条書き）の塗りにも
      // 写真を敷く（「画像が埋め込めるなら積極的に」という要望）。箱は文字の
      // 入れ物なので、画像は薄めに敷き、文字に縁取りを付けて読めるまま保つ。
      // 余白も広げて、文字の外に写真が見える面を作る。
      selector: "node.mindmap[image], node.outline[image]",
      style: {
        "background-image-opacity": 0.45,
        padding: "12px",
        color: "#ffffff",
        "text-outline-color": "#0d1016",
        "text-outline-width": 2,
        "text-outline-opacity": 0.9,
      },
    },
    {
      // 箇条書きのグループ枠。大項目1つぶん（見出し＋中項目の行）を薄い
      // ラウンドレクトで囲み、線を描かない代わりに所属を面で示す。
      // graph には無い画面だけの飾りノード（outlineBox）で、行の下に敷く。
      // 位置はレイアウトの一員として行と一緒にアニメし、大きさ（数値）は
      // transition で滑らかに追従する。
      selector: "node.outline-box",
      style: {
        shape: "round-rectangle",
        label: "",
        "background-color": "#ffffff",
        "background-opacity": 0.05,
        "border-width": 1,
        "border-color": "rgba(255,255,255,0.14)",
        "z-index": 0,
        // タップでグループごとピンできるようにイベントは受ける
        // （「この箱の議論に注力したい」の受け皿）。注視（mouseover）の側は
        // ハンドラが outlineBox を無視するので、カーソルの的にはならない。
        events: "yes",
        // opacity は入れない——出現・消滅は fadeIn / removeOutlineBox の
        // 明示的なアニメーションが担い、transition と二重にしない。
        "transition-property": "width height",
        "transition-duration": "450ms",
      },
    },
    {
      // ピンされたグループ（箱のタップでトグル）。行・ノードのピンと同じ
      // 破線の約束（§8.4）。
      selector: "node.outline-box[?pinned]",
      style: {
        "border-width": 2,
        "border-style": "dashed",
        "border-color": "rgba(255, 255, 255, 0.7)",
      },
    },
    {
      // いま話題の行を含む箱。行だけ光っても、どの箱に論点があるかが
      // 一目で分からない（実際に要望された）。行より控えめな輪郭で
      // 「この箱の中」を示す。白=ユーザー / 青=AI の約束はそのまま。
      selector: "node.outline-box.mention-agent",
      style: { "border-width": 2.5, "border-style": "solid",
               "border-color": MENTION_COLOR.assistant, "border-opacity": 0.9 },
    },
    {
      selector: "node.outline-box.mention-user",
      style: { "border-width": 2.5, "border-style": "solid",
               "border-color": MENTION_COLOR.user, "border-opacity": 0.9 },
    },
    {
      // 箇条書きの枝。字下げが構造を語るので、線は細く控えめにする。
      selector: "edge.outline-link",
      style: {
        "curve-style": "taxi",
        "taxi-direction": "vertical",
        "taxi-turn": "18px",
        width: 1,
        "line-color": "rgba(255,255,255,0.22)",
        "target-arrow-shape": "none",
      },
    },
    {
      // 木に採用されなかった繋がりは、箇条書きモードでは一切描かない
      // （「それ以外のネットワーク構造は不要」という指定）。焦点の
      // 横断リンクを出す .cross-link.focus より**後**に置くこと。
      selector: "edge.outline-hidden",
      style: { display: "none" },
    },
    {
      // 出現待ち。増えたノードは**まず見えないまま**レイアウトに参加し、
      // 既存の地図が場所を空けてから現れる（revealEntering）。
      //
      // 以前は追加した瞬間に出していたので、隣接ノードの重心（＝たいてい
      // 誰かの上）に何個も突然現れ、その後アニメーションで散っていた。
      // 「複数個が突然出現する」不連続として実際に指摘された。
      //
      // このブロックは**最後に置くこと**（後の指定が勝つ）。
      // events:no は、見えない要素をカーソルが拾って注視扱いにしないため。
      selector: ".entering",
      style: { opacity: 0, events: "no" },
    },
  ],
});

function styleOf(type) {
  return TYPE_STYLE[type] || TYPE_STYLE.concept;
}

function displayLabel(label, wrapAt = WRAP_AT, maxLines = 4) {
  // 日本語には空白が無く cytoscape の text-wrap が効かないので、明示的に改行を入れる。
  // ただし単純な N 文字ごとの分割だと "Smalltal / k" のように英単語が割れるため、
  // 英数字の連なりは1トークンとして扱う。
  const tokens = label.match(/[A-Za-z0-9][A-Za-z0-9._+'-]*|\s+|[\s\S]/g) || [label];
  const lines = [];
  let line = "";

  for (const token of tokens) {
    if (/^\s+$/.test(token)) {
      if (line) line += " ";
      continue;
    }
    // 行頭に来てはいけない文字（小書き仮名・長音・句読点・閉じ括弧）は
    // 前の行に押し込む。1文字はみ出すが、その方が読みやすい。
    if (line && line.length + token.length > wrapAt && !NO_LINE_START.test(token)) {
      lines.push(line.trimEnd());
      line = token;
    } else {
      line += token;
    }
  }
  if (line) lines.push(line.trimEnd());
  // 行数の上限。概念ラベルは最大14文字の規則があるが、資料ノードは
  // 論文の正式題（100文字超）をそのまま持つことがあり、10行を超える
  // 縦長のラベルが隣のノードに突き刺さる（実データ検証で検出）。
  // 地図で読むのは冒頭だけで足りるので、超過分は「…」に畳む。
  if (lines.length > maxLines) {
    return lines.slice(0, maxLines).join("\n") + "…";
  }
  return lines.join("\n");
}

/* ピンの目印。破線リングだけでは「ピンされている」と読めない、という
 * 指摘への対応で、実際のピンのアイコンをラベルの頭に添える。
 * data("label")（照合・resolve に使う正の名前）は触らず、表示用の
 * display 系だけに付ける。 */
const PIN_MARK = "📌";

function pinShownLabel(label, pinned) {
  return pinned ? PIN_MARK + (label || "") : (label || "");
}

/* ピンのトグル後に表示ラベルを作り直す（nodeData を通らない経路用:
 * {type:"pin"} メッセージと、引退行のローカルピン）。 */
function refreshPinBadge(node) {
  const shown = pinShownLabel(node.data("label"), node.data("pinned"));
  node.data("display", displayLabel(shown));
  node.data("displayWide", displayLabel(shown, MINDMAP_WRAP_AT, 2));
  node.data("displayTitle", displayLabel(shown, OUTLINE_TITLE_WRAP_AT, 2));
}

function nodeData(node) {
  const shown = pinShownLabel(node.label, node.pinned);
  return {
    id: node.id,
    label: node.label,
    display: displayLabel(shown),
    // マインドマップの箱用。1行のままだと横長になりすぎ、8文字折りだと
    // 縦長になるので、箱には広めの幅で折る（実際に「横長すぎる」と指摘された）。
    // 箱は縦の間隔（MINDMAP_V_SLOT）が2行を前提に決まっているので、
    // 2行を超えるぶんは畳む（長い資料題が箱を縦に貫いて重なった）。
    displayWide: displayLabel(shown, MINDMAP_WRAP_AT, 2),
    // 箇条書きの見出し（箱のタイトル）用。横幅に余裕があるので広めに折る。
    displayTitle: displayLabel(shown, OUTLINE_TITLE_WRAP_AT, 2),
    // 箇条書き（key_points）の宣言順。箱の中の行の並びに使う（表・口頭の
    // 列挙と順序を一致させる）。項目でなければ undefined。
    pointOrder: node.point_order,
    type: node.type,
    importance: node.importance,
    summary: node.summary || "",
    pinned: !!node.pinned,
    // 外部の実体（資料・URL）を指しているか。形の判定に使う。
    // cytoscape のセレクタは false を「無い」とは見なさないので、
    // 真のときだけ持たせる（node[?external] が効くように）。
    external: node.external ? true : undefined,
    url: node.url || "",
    // 収集した情報から当てた画像（資料の図・出典動画のサムネイル）。
    // node[image] セレクタは「キーがある」ことで効くので、空文字は持たせない。
    image: node.image || undefined,
    // 包含関係は container に保持する。cytoscape の data.parent は入れ子を
    // 実際に作る指定なので、トグルがオンのときだけ設定する（applyNesting）。
    container: node.parent || null,
  };
}

/* ------------------------------------------------------------------ */
/* レイアウト                                                           */
/* ------------------------------------------------------------------ */

let layoutTimer = null;
let runningLayout = null;
// レイアウトが予約済み（デバウンス待ち）の目印。5秒ごとの見張りが
// この間に先回りして出現待ちを解いたり視点を触ったりしないため
// （出すのは 420ms 後の layoutstop が正しい位置でやる）。
let layoutScheduled = false;
// 直近のユーザーのジェスチャ（ズーム・パン）の時刻。猶予（autofitSuspended、
// 15秒）が切れた後も、**何も起きていない見張りのティック**での合わせ直しは
// もっと長く控える。眺めている最中に、地図は何も変わっていないのに視点だけが
// 突然戻るのが、最も不連続に見える（「ズームしてから最後に突然リサイズ
// される」と実際に指摘された）。構造が変わったとき（レイアウト後）は
// 15秒の猶予だけで復帰する——ノードが動く自然な間に紛れるため。
const WATCHDOG_FIT_HOLD_MS = 90000;
let lastGestureAt = 0;
// 前回のレイアウト以降に増えたノード。デバウンスの間に複数のパッチが来るので、
// 「今回どれが新しいか」はここに溜めておく（固定する対象を決めるのに使う）。
const pendingNewNodes = new Set();
// 重なり修復の再入防止。修復のためのレイアウトが再び重なっても繰り返さない。
let overlapRepairing = false;
// 細長つぶれ修復の再入防止（下の layoutstop の縦横比検査）。
let shapeRepairing = false;

/* 離れた塊どうしを、画面の縦横比に合わせて詰め直す。
 *
 * fcose の packComponents は layout-utilities 拡張が必要で、同梱していない。
 * そのため繋がっていない塊（会話の塊と、読み込んだ資料の塊など）の相対位置は
 * 成り行きで決まり、実際に横一列へ広がって縮尺が下限まで落ちた。
 *
 * 塊の中は動かさず、塊ごと平行移動だけ行う。形が保たれるので、詰め直しても
 * 「読んでいた場所」は塊の中で見失わない。同じ入力なら同じ結果になる。 */
function packComponents() {
  const comps = centralElements().components().filter((c) => c.nodes().nonempty());
  if (comps.length <= 1) return;

  const pad = 70;
  const boxes = comps.map((c) => ({ c, bb: c.boundingBox() }));
  boxes.sort((a, b) => b.bb.w * b.bb.h - a.bb.w * a.bb.h);
  const aspect = Math.max(0.6, cy.width() / Math.max(1, cy.height()));

  let x = 0;
  let y = 0;
  let rowHeight = 0;
  let widest = 0;   // これまでの行の最大幅
  cy.startBatch();
  boxes.forEach(({ c, bb }) => {
    if (x > 0) {
      // 同じ行に足すか、次の行へ折り返すか。固定の行幅で折るのではなく、
      // **全体の縦横比が画面に近づく方**を選ぶ（固定幅だと縦積みや
      // 横一列に偏り、縮尺が下限まで落ちて読めなくなった）。
      const stayW = Math.max(widest, x + bb.w);
      const stayH = y + Math.max(rowHeight, bb.h);
      const wrapW = Math.max(widest, bb.w);
      const wrapH = y + rowHeight + pad + bb.h;
      const stay = Math.abs(Math.log(stayW / stayH / aspect));
      const wrap = Math.abs(Math.log(wrapW / wrapH / aspect));
      if (wrap < stay) {
        x = 0;
        y += rowHeight + pad;
        rowHeight = 0;
      }
    }
    const dx = x - bb.x1;
    const dy = y - bb.y1;
    if (dx || dy) {
      c.nodes()
        .filter((n) => !n.isParent())
        .forEach((n) => {
          const p = n.position();
          n.position({ x: p.x + dx, y: p.y + dy });
        });
    }
    x += bb.w + pad;
    rowHeight = Math.max(rowHeight, bb.h);
    widest = Math.max(widest, x - pad);
  });
  cy.endBatch();
}

/* 重なったノードどうしを押し離す。
 *
 * **ラベルまで含めた矩形**で見る。円だけを離しても、日本語ラベルは円より
 * 横に大きいため、文字どうしが重なって読めないままだった（実際に
 * 「重なっているのはどうにもならない」と指摘された）。
 *
 * 押す向きは、重なりの浅い軸（x か y）。動きが最小で済み、何度かけても
 * 同じ結果に収束する決定的な処理。広がるぶんは fit が引き受ける ——
 * 小さいのはユーザーがズームで直せるが、重なりは直せない。 */
function separateOverlaps(rounds = 40) {
  const nodes = centralElements()
    .nodes()
    .filter((n) => !n.isParent());
  const pad = 10;
  for (let round = 0; round < rounds; round++) {
    let moved = false;
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const a = nodes[i];
        const b = nodes[j];
        const boxA = a.boundingBox({ includeLabels: true, includeOverlays: false });
        const boxB = b.boundingBox({ includeLabels: true, includeOverlays: false });
        const overlapX = Math.min(boxA.x2, boxB.x2) - Math.max(boxA.x1, boxB.x1) + pad;
        const overlapY = Math.min(boxA.y2, boxB.y2) - Math.max(boxA.y1, boxB.y1) + pad;
        if (overlapX <= 0 || overlapY <= 0) continue;

        const pa = a.position();
        const pb = b.position();
        moved = true;
        if (overlapX < overlapY) {
          const dir = pa.x <= pb.x ? 1 : -1;
          const push = overlapX / 2 + 0.5;
          a.position({ x: pa.x - dir * push, y: pa.y });
          b.position({ x: pb.x + dir * push, y: pb.y });
        } else {
          const dir = pa.y <= pb.y ? 1 : -1;
          const push = overlapY / 2 + 0.5;
          a.position({ x: pa.x, y: pa.y - dir * push });
          b.position({ x: pb.x, y: pb.y + dir * push });
        }
      }
    }
    if (!moved) break;
  }
}

/* ラベルまで含めた矩形が重なっている組の数。分離と同じ物差しで数える。
 *
 * pad は「ほぼ接触」も重なりとして数えるための余白。厳密な交差だけを
 * 見ていると、ラベルが数px まで接近して読めない状態が「重なっていない」
 * ことになり、検知漏れになる（実際に「検知できていないのでは」と
 * 指摘された）。分離側は 10px の隙間まで押すので、4px で数えても
 * 修復後に再検知され続けることはない。 */
function overlappingPairs(pad = 4) {
  // 箇条書きのグループ枠（outlineBox）は行を囲む面なので、行との重なりが
  // 仕様そのもの。数えると見張りが毎回「重なり有り」と誤検知する。
  const boxes = centralElements()
    .nodes()
    .filter((n) => !n.isParent() && !n.data("outlineBox"))
    .map((n) => n.boundingBox({ includeLabels: true, includeOverlays: false }));
  let count = 0;
  for (let i = 0; i < boxes.length; i++) {
    for (let j = i + 1; j < boxes.length; j++) {
      const a = boxes[i];
      const b = boxes[j];
      if (a.x1 < b.x2 + pad && b.x1 < a.x2 + pad
          && a.y1 < b.y2 + pad && b.y1 < a.y2 + pad) count += 1;
    }
  }
  return count;
}

/* 重なりの最終手段。押し離し（separateOverlaps）で解けない配置
 * （3つ以上の団子・押した先にまた別のノード）は、決定的な処理では
 * 同じ局所解に戻り続けて**永遠に直らない**。ここでは「動かせない・
 * 動かしたくない順」にノードを確定していき、後から来たノードは
 * 確定済みと重ならない位置まで螺旋で逃がす。半径を広げながら探すので
 * **必ず終わり、必ず重ならない**。見た目の最適さより解消を優先する
 * 最後の砦（普段は separateOverlaps が先に解く）。 */
function hardResolveOverlaps() {
  const nodes = centralElements().nodes().filter((n) => !n.isParent());
  if (nodes.length < 2) return;
  const pad = 10;
  const box = (n) => n.boundingBox({ includeLabels: true, includeOverlays: false });
  const ordered = nodes.toArray().sort((a, b) => {
    if (a.locked() !== b.locked()) return a.locked() ? -1 : 1;   // ホバー中は不動
    return (b.data("importance") || 0) - (a.data("importance") || 0);
  });
  const accepted = [];
  const collides = (candidate) => accepted.some(
    (other) =>
      candidate.x1 < other.x2 + pad && other.x1 < candidate.x2 + pad &&
      candidate.y1 < other.y2 + pad && other.y1 < candidate.y2 + pad
  );
  ordered.forEach((node) => {
    let current = box(node);
    if (node.locked() || !collides(current)) {
      accepted.push(current);
      return;
    }
    const origin = { ...node.position() };
    const step = Math.max(current.w, current.h) / 2 + pad;
    let placed = false;
    for (let radius = 1; radius <= 24 && !placed; radius++) {
      const spokes = 8 * radius;
      for (let k = 0; k < spokes && !placed; k++) {
        const angle = (2 * Math.PI * k) / spokes;
        node.position({
          x: origin.x + Math.cos(angle) * step * radius,
          y: origin.y + Math.sin(angle) * step * radius,
        });
        current = box(node);
        if (!collides(current)) placed = true;
      }
    }
    if (!placed) node.position(origin);   // 理論上は到達しない
    accepted.push(current);
  });
}

/* 重なりを解く一連の手順。押し離し → 残れば最終手段。
 * 焦点ノードの大きさは 320ms の transition で変わるため、layoutstop 直後の
 * 測定は**小さいままの矩形**を見ていることがある。呼び出し側は transition が
 * 落ち着いた頃（RESOLVE_RECHECK_MS 後）にもう一度これを呼ぶこと。 */
const RESOLVE_RECHECK_MS = 700;
function resolveOverlaps() {
  if (overlappingPairs() === 0) return false;
  separateOverlaps();
  if (overlappingPairs() > 0) {
    console.warn("[thoughtspace] 押し離しで解けない重なりを最終手段で解消します");
    hardResolveOverlaps();
  }
  return true;
}
/* 配置がモデル座標で広がりすぎていたら、画面に収まる密度まで縮める。
 *
 * 差分レイアウト（既存ノードの固定・削除で組み直さない方針）は、動きを
 * 最小にする代わりに広がりを直さない。積もると fit しても縮尺が下限へ
 * 落ち、「地図が極度に小さい」として現れる（実際に報告された）。
 * そのときは視点ではなく**ノードの間隔の方**を縮める。
 *
 * 縮める中心はホバー中（ロック中）のノード。カーソルの下のノードを
 * 動かさないことが唯一の制約なので、そのノードを不動点にすれば守られる
 * （ロックされたノードは position() を受け付けないが、不動点なら
 * そもそも動かない）。ホバーが無ければ全体の中心。縮めた後の重なりは
 * separateOverlaps が解く（ラベル込みの矩形で最小限だけ離す）。 */
function compactIfSprawled() {
  const nodes = centralElements().nodes().filter((n) => !n.isParent());
  if (nodes.length < 4) return false;
  const bb = centralElements().boundingBox({ includeLabels: true, includeOverlays: false });
  const pad = 160;
  const zoomNeeded = Math.min(
    (cy.width() - pad) / Math.max(1, bb.w),
    (cy.height() - pad) / Math.max(1, bb.h)
  );
  if (zoomNeeded >= MIN_FIT_ZOOM) return false;

  const factor = Math.max(0.3, zoomNeeded / MIN_FIT_ZOOM);
  const locked = cy.nodes(":locked");
  const pivot = locked.nonempty()
    ? { ...locked.first().position() }
    : { x: (bb.x1 + bb.x2) / 2, y: (bb.y1 + bb.y2) / 2 };
  nodes.forEach((n) => {
    const p = n.position();
    n.position({
      x: pivot.x + (p.x - pivot.x) * factor,
      y: pivot.y + (p.y - pivot.y) * factor,
    });
  });
  separateOverlaps();
  return true;
}

/* 地図が視界から失われているか。**ノードの中心が1つも画面内に無い**とき真。
 *
 * 自動フィットを切って操作していると、その後のレイアウト（塊の詰め直しの
 * 平行移動・組み直し）でモデル座標がずれ、地図が画面の隅や外へ行ったまま
 * 戻ってこないことがある（実際に報告された）。ユーザーがズームして一部を
 * 見ている状態と区別するため、「はみ出している」ではなく「1つも見えて
 * いない」で判定する。見失った地図はどんな設定でも正しくないので、
 * このときだけは自動フィットが切れていても合わせ直す。 */
function mapLost() {
  const nodes = centralElements().nodes().filter((n) => !n.isParent());
  if (nodes.empty()) return false;
  const width = cy.width();
  const height = cy.height();
  return !nodes.some((n) => {
    const p = n.renderedPosition();
    return p.x >= 0 && p.x <= width && p.y >= 0 && p.y <= height;
  });
}

/* 地図の一部が画面の外へはみ出しているか（mapLost は「全部見えない」、
 * こちらは「一部でも欠けている」）。マインドマップは土地勘を守るため
 * ノードを動かさないので、木が育つと必ず端からはみ出す。構成は固定の
 * まま**視点（ズーム・パン）だけで収める**ときの判定に使う。 */
function viewportOverflows() {
  const eles = centralElements();
  if (eles.empty()) return false;
  const box = eles.renderedBoundingBox();
  const margin = 8;
  return (
    box.x1 < -margin || box.y1 < -margin ||
    box.x2 > cy.width() + margin || box.y2 > cy.height() + margin
  );
}

/* はみ出しを視点の合わせ直しで救うべきか（自動フィットを切っているときの判定）。
 *
 * はみ出しには2種類ある。木が育って端から出た（直すべき）と、ユーザーが
 * ズームして一部を拡大して見ている（全体が画面より大きいのが**正常**——
 * 直してはいけない）。区別せずに合わせ直すと、枝を読んでいる最中に猶予が
 * 切れた瞬間、突然全体表示へ引き戻される（「ズームしてから最後に突然
 * リサイズされる」と実際に指摘された）。最近ジェスチャがあった間は
 * その視点を尊重し、完全に見失ったときだけ mapLost が別に救う。 */
function overflowNeedsViewportFix() {
  if (!viewportOverflows()) return false;
  if (Date.now() - lastGestureAt < WATCHDOG_FIT_HOLD_MS) return false;
  return true;
}

// 走っているレイアウトを識別する。停止させた古いレイアウトの layoutstop も
// 発火するため、これが無いと後発のレイアウトの最中に fit が割り込み、
// 画面の切り取り位置が壊れる。
let layoutToken = 0;

/*
 * 中心のグラフに属する要素。
 *
 * cytoscape の :visible は opacity も見るため、登場アニメーションが走らない
 * 状況（背景タブでは requestAnimationFrame が止まる）では opacity 0 のまま
 * 「不可視」と判定され、レイアウトも視点合わせも空振りする。
 * 見た目の途中経過ではなく、クラスで決まる論理的な所属で判断する。
 */
function centralElements() {
  const nodes = cy.nodes().difference(cy.nodes(".peripheral"));
  return nodes.union(nodes.edgesWith(nodes));
}

function scheduleLayout() {
  clearTimeout(layoutTimer);
  layoutScheduled = true;
  layoutTimer = setTimeout(runLayout, LAYOUT_DEBOUNCE_MS);
}

/* 会話が動いているか（どちらかが発話中、または止んでから間もない）。
 * 抽出は発話の数秒後に届くので、素直に流すと**沈黙してから**地図が動き
 * 出す。沈黙中のユーザーは考えごとをしていて、画面の動きは思考の邪魔に
 * なる（実際に報告された）。レイアウトは会話が動いている間だけ走らせ、
 * 沈黙中に届いた更新は保留して、次の発話が始まった瞬間に適用する。 */
const CONV_QUIET_MS = 1200;
const convSpeaking = { user: false, assistant: false };
let convLastActiveAt = 0;
let convEverActive = false;
let layoutDeferred = false;

/* ホワイトボードの約束（箇条書き）: 一度形が決まったら BOARD_HOLD_MS は
 * 動かさない。発話・抽出のたびに変形させず、更新は5秒ごとにまとめて
 * 適用する（「動的なダッシュボードではない」と指定された）。 */
const BOARD_HOLD_MS = 5000;
let boardHoldUntil = 0;

/* 沈黙の**入り口で一度だけ**「落ち着かせる」レイアウトを走らせる。
 * 喋り終わりの抽出は数秒遅れて届くため、沈黙を完全に凍らせると、
 * 出現待ちの行（箱が空白のまま）や箱の外の待機行（半透明の重なり）が
 * 沈黙のあいだ宙に浮いたままになる（実際に報告された）。会話の切れ目は
 * 「議論の切れ目で変形させる」の変形どころそのものなので、そこで1回だけ
 * 整え、その後は従来どおり凍結する。 */
const SETTLE_AFTER_QUIET_MS = 4000;
let settleTimer = null;
let settledThisQuiet = false;
let settlePass = false;

function conversationLive() {
  return (
    convSpeaking.user ||
    convSpeaking.assistant ||
    Date.now() - convLastActiveAt < CONV_QUIET_MS
  );
}

function noteConversationActivity(role, active) {
  convSpeaking[role === "user" ? "user" : "assistant"] = Boolean(active);
  convLastActiveAt = Date.now();
  if (active) {
    convEverActive = true;
    settledThisQuiet = false;
    clearTimeout(settleTimer);
    if (layoutDeferred) {
      layoutDeferred = false;
      scheduleLayout();   // 沈黙中に保留した更新を、会話の再開に合わせて出す
    }
  }
}

function runLayout(randomize = false) {
  layoutScheduled = false;
  // 全体一時停止（⌘S）中は地図を1pxも動かさない（スナップショット撮影に
  // も使う）。フリーズ前に予約されたデバウンスがここで着火しても走らせず、
  // 解除時（setFrozenUI）に1回だけ流す。例外は**明示的な操作**
  // （randomize/force 系＝表示メソッドの切り替え・全体表示）: 同じグラフを
  // 別モードで撮り比べたい、という要望による。データの変化（パッチ）は
  // dispatchMessage の保留が効いたままなので、ノードの追加・削除・改名は
  // フリーズ中には起きない——変わるのは既存要素の配置だけ。
  if (screenFrozen && !randomize) { frozenLayoutPending = true; return; }
  // 沈黙中は地図を動かさない（上のコメント）。明示的な操作（表示の
  // 切り替え・全体表示 = randomize/force 系）は例外として通す。
  // 会話がまだ始まっていない起動直後（スナップショットの描画）も通す。
  if (!randomize && !settlePass && convEverActive && !conversationLive()) {
    layoutDeferred = true;
    // 切れ目の settle（上の宣言部を参照）。1回だけ・数秒後。
    if (!settledThisQuiet) {
      clearTimeout(settleTimer);
      settleTimer = setTimeout(() => {
        if (conversationLive() || settledThisQuiet) return;
        settledThisQuiet = true;
        layoutDeferred = false;
        settlePass = true;
        try { runLayout(); } finally { settlePass = false; }
      }, SETTLE_AFTER_QUIET_MS);
    }
    return;
  }
  // 箇条書きは5秒間の静止を守る（上記）。明示操作（randomize）は例外。
  if (!randomize && !settlePass && outlineMode() && convEverActive) {
    const wait = boardHoldUntil - Date.now();
    if (wait > 0) {
      layoutScheduled = true;
      clearTimeout(layoutTimer);
      layoutTimer = setTimeout(runLayout, wait + 20);
      return;
    }
  }
  // 周辺帯へ退避したノードはレイアウトの対象から外す。含めると、
  // 見えないノードが力を及ぼして中心のグラフが不自然に歪む。
  const visible = centralElements();
  if (visible.nodes().empty()) return;
  const token = ++layoutToken;
  if (runningLayout) runningLayout.stop();

  // マインドマップ表示は決定的な木のレイアウトで、force 系の経路
  // （固定・分離・詰め直し）を一切通らない。
  if (mindmapEnabled()) {
    pendingNewNodes.clear();
    runMindmapLayout(token, randomize);
    if (outlineMode()) boardHoldUntil = Date.now() + BOARD_HOLD_MS;
    return;
  }
  clearTreeDecorations();
  clearOutlineDecorations();   // 箇条書きモードから戻ったときの片付け

  // 増えたのが少しなら、**すでに置かれているノードは動かさない。**
  //
  // 力学レイアウトは1つノードが増えるだけでも全体の釣り合いを取り直すので、
  // 読んでいる途中で地図が作り替わる。既存を固定すれば、変わるのは
  // 新しいノードの置き場所だけになり、目で追える。
  //
  // 増えた数が多いとき（起動直後・話題の大きな転換）は、固定すると
  // 新しい概念が隙間に押し込まれて読めなくなるので、全体を組み直す。
  const fresh = [...pendingNewNodes].filter((id) => cy.getElementById(id).nonempty());
  pendingNewNodes.clear();
  // 入れ子表示のときは固定しない。親の枠は子の位置から決まるので、
  // 子を止めると枠が縮められず、入れ子の配置が破綻する。
  const nested = visible.nodes().some((n) => n.isParent());
  const incremental =
    !randomize && !nested && fresh.length > 0 && fresh.length <= INCREMENTAL_MAX_NEW;
  const anchored = incremental
    ? visible
        .nodes()
        .filter((n) => !fresh.includes(n.id()) && !n.isParent())
        .map((n) => ({ nodeId: n.id(), position: { ...n.position() } }))
    : [];

  const options = {
    name: LAYOUT_NAME,
    // 前面では確定位置へなめらかに移す。**背景タブでは即時に適用する。**
    // アニメーションは requestAnimationFrame で進むため、背景では1フレームも
    // 進まず、レイアウト結果が永遠に反映されない（ノードが重なったまま残る）。
    animate: document.visibilityState === "visible" ? "end" : false,
    animationDuration: animMs(650),
    animationEasing: "ease-out",
    // 通常は既存の座標を初期値にして地形の連続性を保つ。ただし全ノードが
    // 同じ位置から始まると力が釣り合って広がらないため、初回だけ散らす。
    randomize,
    fit: false,
    padding: 60,
    // 話題ノードに問い・前提・用語がすべてぶら下がる星型になりやすい。
    // 辺長を短くすると葉が同じ円周上で重なるので、ある程度長く取る。
    nodeRepulsion: 160000,
    idealEdgeLength: 180,
    edgeElasticity: 0.4,
    nestingFactor: 0.2,      // 入れ子の中は外より詰めて描く
    // 重力は塊を締める向きに。ただし強すぎるとラベルが重なるまで潰れる
    // （潰れは separateOverlaps が解くが、初期配置が良い方が動きが少ない）。
    gravity: 0.22,
    gravityRangeCompound: 1.2,
    gravityCompound: 1.6,    // 子を親の中心へ引き寄せ、枠が広がりすぎないようにする
    numIter: 2500,
    nodeDimensionsIncludeLabels: true,
    uniformNodeDimensions: false,
  };

  // **キー自体を渡さないこと。** fcose は `fixedNodeConstraint` があると
  // 制約付きの経路に入り、中身が undefined だと**何も動かさずに終わる**
  // （エラーも出ないので、地図が原点に固まったままになる）。
  if (anchored.length) options.fixedNodeConstraint = anchored;

  runningLayout = visible.layout(options);

  runningLayout.one("layoutstop", () => {
    if (token !== layoutToken) return;   // 後発のレイアウトに追い越されている
    runningLayout = null;

    // 重なったノードを離し、離れた塊を画面の縦横比に合わせて詰め直し、
    // 広がりすぎていたら画面に収まる密度まで縮める。
    separateOverlaps();
    packComponents();
    compactIfSprawled();

    // 力学レイアウトは縦横どちらかに極端に伸びた「線状」の配置に落ちる
    // ことがある（fit すると縮尺が下限まで落ち、ノードが潰れて重なって
    // 見える——実際に報告された）。画面の縦横比から大きく外れていたら、
    // 一度だけ散らして組み直す。
    const bb = centralElements().boundingBox();
    const stretch =
      (bb.w / Math.max(1, bb.h)) / (cy.width() / Math.max(1, cy.height()));
    if ((stretch > 2.8 || stretch < 1 / 2.8)
        && centralElements().nodes().length > 3 && !shapeRepairing) {
      shapeRepairing = true;
      runLayout(true);
      return;
    }
    shapeRepairing = false;

    // それでも解けない重なりが残ったら、一度だけ全体を組み直す
    // （現在位置から流すので、動きは穏やかで済む）。**二度目も残るなら
    // 組み直さない** —— 現在位置から流す組み直しは同じ局所解に戻るだけで、
    // 永遠に直らない（実際に「改善できない」と報告された）。最終手段の
    // hardResolveOverlaps で必ず解いてから先へ進む。
    if (overlappingPairs() > 0) {
      if (!overlapRepairing) {
        overlapRepairing = true;
        runLayout();
        return;
      }
      hardResolveOverlaps();
    }
    overlapRepairing = false;
    updateZoomLimit();

    // 全体を組み直したときは配置が変わりきっているので、必ず合わせ直す。
    // 差分の置き直しでは、収まっている限り視点を動かさない。
    if (el("autofit").checked) fitView(randomize);
    else if (mapLost()) fitView(true);   // 地図を見失ったときだけは救出する

    // 場所が空いた。ここで初めて新しいノードを出す（§8.2.1）。
    revealEntering();

    // 焦点ノードの大きさは 320ms の transition で変わるため、直後の分離は
    // **小さいままの矩形**で測っていることがある。広がり切った頃に
    // もう一度だけ点検して、出てきた重なりをその場で解く。
    setTimeout(() => {
      if (token === layoutToken && !runningLayout && resolveOverlaps()
          && el("autofit").checked) {
        fitView();
      }
    }, RESOLVE_RECHECK_MS);
  });
  runningLayout.run();

  // 保険。レイアウトのアニメーションも requestAnimationFrame で進むため、
  // タブが非アクティブだと layoutstop が来ないことがある。視点合わせだけは
  // それに依存させない。
  setTimeout(() => {
    if (token !== layoutToken) return;
    // layoutstop が来ないまま（背景タブ・アニメーションが途中で殺された等）
    // でも、レイアウト中の印は下ろす。残すと5秒ごとの見張りが永遠に
    // 何もしなくなる（視点の補正も出現待ちの解除も止まる）。
    runningLayout = null;
    if (el("autofit").checked) fitView(randomize);
    // layoutstop が来ないまま（背景タブ等）でも、出現待ちは必ず出す。
    // 出さないと、そのノードは opacity 0 のまま二度と現れない。
    revealEntering();
  }, LAYOUT_SETTLE_MS);
}

/* 自動フィットの一時停止（猶予）。
 *
 * ユーザーがズーム・スクロールしたら、しばらくはその視点を優先して自動の
 * 合わせ直しを止める。ただし**自動フィットのモード自体は外さない**:
 * グラフが伸びて新しい内容が生まれたら（＝見るべきものが画面の外にできたら）
 * 猶予を打ち切って合わせ直す。時間が経っても普通に復帰する。
 * （以前はジェスチャで自動フィットを切っていたため、スクロールしただけで
 * 外れっぱなしになった——実際に指摘された。） */
const AUTOFIT_GRACE_MS = 15000;
let userViewAt = 0;
let userViewBox = null;   // ジェスチャ時点のモデル座標の大きさ（伸び検知用）

function noteUserViewport() {
  userViewAt = Date.now();
  lastGestureAt = userViewAt;
  const box = centralElements().boundingBox();
  userViewBox = { w: box.w, h: box.h };
}

function clearUserViewport() {
  userViewAt = 0;
  userViewBox = null;
}

function autofitSuspended() {
  if (!userViewAt) return false;
  if (Date.now() - userViewAt > AUTOFIT_GRACE_MS) {
    clearUserViewport();
    return false;
  }
  // グラフが目に見えて伸びたら猶予を打ち切る（新しい内容の方が優先）。
  if (userViewBox) {
    const box = centralElements().boundingBox();
    if (box.w > userViewBox.w + 120 || box.h > userViewBox.h + 80) {
      clearUserViewport();
      return false;
    }
  }
  return true;
}

/* ズームアウトの下限を「グラフ全体が画面の約1/2」に合わせて動かす。
 *
 * 固定の minZoom だと、地図が小さいときにズームダウンで点のようになり
 * 「非常に小さくなってしまう」と報告された。全体がぴったり収まる縮尺
 * （fit 相当）の半分を下限にすれば、どれだけ引いても地図は画面の半分程度の
 * 大きさで止まる。グラフは育つので、レイアウト後と定期見張りで更新する。
 * ホイール・ピンチ・Orbital2 のズームは cytoscape が minZoom で自動的に
 * 止めるため、入力側の変更は要らない。 */
const ZOOM_OUT_FLOOR_RATIO = 0.5;

function updateZoomLimit() {
  if (!cy.width() || !cy.height()) return;   // まだ実寸が無い（起動直後）
  const nodes = centralElements().nodes().filter((n) => !n.isParent());
  if (nodes.empty()) return;
  const bb = centralElements().boundingBox({ includeLabels: true });
  const fitZoom = Math.min(
    cy.width() / Math.max(1, bb.w),
    cy.height() / Math.max(1, bb.h)
  );
  // 下限が上限を追い越さないよう保険を挟む（極端に小さい地図では
  // fit 相当が maxZoom を超えることがある）。
  cy.minZoom(Math.max(0.02, Math.min(fitZoom * ZOOM_OUT_FLOOR_RATIO, cy.maxZoom() * 0.9)));
}

/* 「合わせるならどこへ」を先に決める。倍率は MAX_FIT_ZOOM で頭打ちにする。
 *
 * cy.fit() が見るのは cy.maxZoom()（手動ズームの上限。3.2）であって、
 * 自動フィットの上限 MAX_FIT_ZOOM ではない。そのため「fit してから戻す」
 * 順序だと、アニメーションで寄せる経路（mindmapFit）で画面いっぱいまで
 * 広がってから一定比率へ跳ね戻る、という不連続な動きになる（実際に
 * 指摘された）。目標の倍率と位置を先に計算し、そこへ一度で寄せる。
 *
 * 計算は cytoscape の getFitViewport と同じ（枠の中心を画面の中心へ）。
 * 下限は cy.minZoom()（updateZoomLimit が動かすズームアウトの床）を尊重する。
 * 返り値は cy.viewport() にも cy.animate() にもそのまま渡せる形。 */
function fitTarget(eles, padding = 80) {
  const box = eles.boundingBox();
  const width = cy.width();
  const height = cy.height();
  if (!(box.w > 0) || !(box.h > 0) || width <= 0 || height <= 0) return null;
  // 余白が画面より大きい（極端に細い窓）ときのための下限。
  const usableW = Math.max(1, width - 2 * padding);
  const usableH = Math.max(1, height - 2 * padding);
  let zoom = Math.min(usableW / box.w, usableH / box.h);
  zoom = Math.min(zoom, MAX_FIT_ZOOM, cy.maxZoom());
  zoom = Math.max(zoom, cy.minZoom());
  return {
    zoom,
    pan: {
      x: width / 2 - zoom * (box.x1 + box.w / 2),
      y: height / 2 - zoom * (box.y1 + box.h / 2),
    },
  };
}

function fitView(force = false) {
  updateZoomLimit();
  const eles = centralElements();
  if (eles.empty()) return;
  // ユーザーが視点を操作した直後は、自動の合わせ直しを控える
  // （明示的な操作＝全体表示ボタン等は clearUserViewport してから呼ぶ）。
  if (autofitSuspended()) return;

  // すでにおおむね収まっているなら、倍率も位置も動かさない。
  //
  // ノードが1つ増えて枠がわずかに伸びるたびに合わせ直すと、地図は
  // 動いていないのに画面全体がじわじわ動いて見える。はみ出したときと、
  // 大きく縮尺が合わなくなったときだけ合わせる。
  if (!force && fitsComfortably(eles)) return;

  // 視点合わせは同期的に適用する。アニメーションに任せない。
  //
  // cytoscape のビューポートアニメーション（cy.animate に zoom/pan/fit を渡す形）は
  // requestAnimationFrame で進むため、タブが非アクティブだと一切進まず、
  // 地図が画面外に置き去りになる。会話の裏で開きっぱなしにする画面なので、
  // 「見ていない間は正しくならない」という失敗の仕方は許容できない。
  //
  // ノード位置のアニメーション（レイアウト側）は残してあるので、
  // 概念が動く様子は見える。
  cy.stop();
  // 倍率の頭打ち（MAX_FIT_ZOOM）は fitTarget が織り込み済みなので、
  // 「合わせてから戻す」の2段構えは要らない（アニメーション経路と同じ道）。
  const target = fitTarget(eles);
  if (target) cy.viewport(target);
  else cy.fit(eles, 80);
}

/* ------------------------------------------------------------------ */
/* 差分適用                                                             */
/* ------------------------------------------------------------------ */

/* 新しいノードを、繋がる相手のそばへ置く。
 *
 * **必ずエッジを足した後に呼ぶこと。** 以前はノードを追加する時点で位置を
 * 決めていたが、その時点ではまだエッジが無いので相手が見つからず、
 * すべての新ノードが原点に置かれていた。原点は地図の中心とは限らないため、
 * レイアウトがそれを引き取ろうとして**地図全体が動く**（これが「表示が
 * 大幅に変わる」の主因だった）。
 *
 * 置き場所は隣接ノードの重心。隣がまだ置かれていなければ、地図の重心の
 * 少し外側に置く（原点ではなく、いま見えている塊の近く）。
 */
function placeNewNodes(ids) {
  const placed = cy.nodes().filter((n) => !ids.includes(n.id()));
  const centre = placed.nonempty()
    ? placed.reduce(
        (acc, n) => {
          const p = n.position();
          return { x: acc.x + p.x / placed.length, y: acc.y + p.y / placed.length };
        },
        { x: 0, y: 0 }
      )
    : { x: 0, y: 0 };

  ids.forEach((id, index) => {
    const node = cy.getElementById(id);
    if (node.empty()) return;
    const anchors = node
      .neighborhood()
      .nodes()
      .filter((n) => !ids.includes(n.id()));

    let base = centre;
    let spread = 220;
    if (anchors.nonempty()) {
      base = anchors.reduce(
        (acc, n) => {
          const p = n.position();
          return { x: acc.x + p.x / anchors.length, y: acc.y + p.y / anchors.length };
        },
        { x: 0, y: 0 }
      );
      spread = 90;
    }
    // 同じパッチの新ノードが重ならないよう、少しずつ角度をずらして配る。
    const angle = (index / Math.max(1, ids.length)) * Math.PI * 2 + index;
    node.position({
      x: base.x + Math.cos(angle) * spread,
      y: base.y + Math.sin(angle) * spread,
    });
  });
}

/*
 * 登場アニメーション。
 *
 * 最後に必ず inline の opacity を消す。アニメーションが完了しなかった場合
 * （背景タブなど）に opacity 0 で固まると、その要素は二度と現れない。
 *
 * **eles.animate() / eles.stop() は使わない。** animate() は要素が別の
 * アニメーション（レイアウトの位置移動）の最中だと**後ろに並ぶ**ため、
 * opacity 0 を当てた直後のフェードが待たされ、「薄く映った後に消え、
 * 位置アニメが終わってから現れ直す」ちらつきになる（実際に報告された）。
 * stop() は逆に**レイアウトの位置アニメーションまで殺す**。cytoscape の
 * アニメーション promise は完走でしか解決しないので、preset レイアウトの
 * layoutstop（全アニメーションの Promise.all）が永遠に発火しなくなり、
 * runningLayout が立ちっぱなし → 5秒ごとの見張り（視点の補正・出現待ちの
 * 解除）が全部止まる（「寄ったまま停留する」の正体）。フェードは
 * ele.animation() で作って位置アニメと**並走**させ、止めるときも
 * このフェードだけを止める（scratch に持つ）。
 */
function fadeIn(element) {
  element.style("opacity", 0);
  element.forEach((ele) => {
    const ani = ele.animation({
      style: { opacity: 1 },
      duration: ENTER_MS,
      easing: "ease-out",
      complete: () => clearFade(ele),
    });
    ele.scratch("noemaFade", ani);
    ani.play();
  });
  // 保険。removeStyle だけでは足りず、止まっていないアニメーションが
  // 途中の値を保持し続ける（実測で opacity 0.48 のまま固着した）。
  setTimeout(() => clearFade(element), ENTER_MS + 400);
}

function clearFade(element) {
  element.forEach((ele) => {
    const ani = ele.scratch("noemaFade");
    if (ani) {
      ani.stop();
      ele.removeScratch("noemaFade");
    }
  });
  element.removeStyle("opacity");
}

/* 出現待ちにする（.entering）。見えないままレイアウトには参加させる。
 *
 * 新しいノードを追加した瞬間に見せると、置き場所がまだ決まっていない
 * （隣接ノードの重心＝たいてい誰かの上）ので、既存のノードに重なった状態で
 * 何個も現れ、そのあと散っていく。地図の側が先に場所を空け、空いたところへ
 * 現れる順序にすれば、視覚的な飛びが無くなる。 */
function markEntering(element) {
  element.addClass("entering");
}

/* 出現待ちを実際に出す。レイアウトが終わった（＝場所が空いた）ときに呼ぶ。 */
function revealEntering() {
  // 次のレイアウトが予約されているなら、その layoutstop に任せる。前の
  // レイアウトの layoutstop（アニメーション中に届いたパッチのぶん）で出すと、
  // まだ席が決まっていない仮の位置（隣接の重心＝たいてい既存ノードの上）で
  // 薄く現れてしまう。予約が空振りしても、5秒ごとの見張りが必ず出す。
  // 沈黙で保留中（layoutDeferred）も同じ——席が決まるのは会話の再開後。
  if (layoutScheduled || layoutDeferred) return;
  // 保留中の孤児（noemaHeldRow）はまだ席が無いので出さない（箇条書き）。
  const eles = cy
    .elements(".entering")
    .filter((ele) => !ele.scratch("noemaHeldRow"));
  if (eles.empty()) return;
  eles.removeClass("entering");
  // 出した時刻を刻む。updateTiers はこの猶予（CENTRAL_HOLD_MS）内のノードを
  // 帯へ落とさない——出した直後に消しては、出した意味がない。
  eles.nodes().forEach((n) => n.scratch("noemaEnteredAt", Date.now()));
  // 背景タブではアニメーションが1フレームも進まない（§8.2）。
  // opacity 0 のまま固まると二度と現れないので、即時に出す。
  if (document.visibilityState === "visible") fadeIn(eles);
  else clearFade(eles);
}

function upsertNodes(nodes) {
  const added = [];

  // 親を先に追加する。cytoscape は存在しない親 id を渡すと例外を投げるので、
  // 同じパッチに親子が混ざっていても順序で壊れないようにする。
  const ordered = [...nodes].sort((a, b) => (a.parent ? 1 : 0) - (b.parent ? 1 : 0));

  ordered.forEach((node) => {
    if (node.type === "topic") everTopic.add(node.id);
    const existing = cy.getElementById(node.id);
    if (existing.nonempty()) {
      existing.data(nodeData(node));
      // 引退中の行が graph に再登場した（同じ概念がまた話に出た）。
      // 引退を取り消して普通の行に戻す。
      if (outlineRetiredAt.has(node.id)) {
        outlineRetiredAt.delete(node.id);
        existing.removeClass("outline-retired");
        if (existing.scratch("noemaDocked")) {
          existing.removeScratch("noemaDocked");
          existing.removeScratch("noemaDismissed");
          existing.removeClass("peripheral");
        }
      }
      return;
    }
    const ele = cy.add({ group: "nodes", data: nodeData(node) });
    if (outlineMode()) {
      // 箇条書きの項目として生まれる（次のレイアウトで行に並ぶ）。
      ele.addClass("outline");
      ele.style({ width: "label", height: "label" });
    } else if (mindmapEnabled()) {
      // マインドマップ中に増えたノードは、次のレイアウト（デバウンス後）を
      // 待たず生まれた時点で箱にする。円のまま現れると、そこだけ
      // ネットワーク図に見える（実際に「丸いノードが現れる」と指摘された）。
      ele.addClass("mindmap");
      ele.style({ width: "label", height: "label" });
    }
    // ここではまだ出さない。レイアウトが場所を空けてから現れる。
    markEntering(ele);
    added.push(node.id);
  });

  applyNesting();
  return added;
}

/* 線の上に書く関係名。サーバは日本語の中黒で結合するので、英語では
 * relations の配列から作り直す（"example / premise" の形）。 */
function edgeRelationLabel(edge) {
  if (uiLang === "en" && Array.isArray(edge.relations) && edge.relations.length)
    return edge.relations.slice(0, 2).join(" / ");
  return edge.relation;
}

function upsertEdges(edges) {
  edges.forEach((edge) => {
    edge = { ...edge, relation: edgeRelationLabel(edge) };
    const existing = cy.getElementById(edge.id);
    if (existing.nonempty()) {
      // 関係は1本にまとめてあるので、後から名前と太さが変わる。
      // 作り直すと線が一瞬消えてちらつくため、データだけ差し替える。
      existing.data(edge);
      markBundled(existing, edge);
      return;
    }
    if (cy.getElementById(edge.source).empty() || cy.getElementById(edge.target).empty()) return;
    const added = cy.add({ group: "edges", data: edge });
    markBundled(added, edge);
    // 箇条書きモードでは線を描かない。レイアウト（デバウンス後）が隠すのを
    // 待つと、追加からの数百ミリ秒だけ素の線が見えて「一瞬リンクが出る」
    // ちらつきになる（実際に報告された）。生まれた時点で隠す。
    if (outlineMode()) {
      added.addClass("outline-hidden");
      return;
    }
    // 端点が出現待ちなら線も一緒に待つ（行き先の無い線を先に出さない）。
    if (added.source().hasClass("entering") || added.target().hasClass("entering")) {
      markEntering(added);
    } else {
      fadeIn(added);
    }
  });
  // 新しいエッジが入れ子の親子に張られたときのため。applyNesting は
  // upsertNodes 側（エッジ追加より前）で走るので、ここでも見直す。
  refreshContainedEdges();
}

/* 2つ以上の関係を束ねた線は、焦点から外れていても名前を出す。
 * 何度も結び直された繋がりは地図の骨格なので、太さだけだと何の関係か分からない。 */
function markBundled(edge, data) {
  edge.toggleClass("bundled", (data.count || 1) > 1);
}

function removeElements(ids) {
  ids.forEach((id) => {
    const target = cy.getElementById(id);
    if (target.empty()) return;
    // 箇条書き（ホワイトボード）では、graph から消えた行もすぐには消さない。
    // 薄い表示で板に残し、期限が明けたら watchdog が下のドックへしまう
    // （見出しは話題名として板に残る）。減衰の削除で板書が数項目まで
    // 痩せる、と実際に報告された。
    if (outlineMode() && target.hasClass("outline") && !target.data("outlineGhost")) {
      target.addClass("outline-retired");
      if (!outlineRetiredAt.has(id)) outlineRetiredAt.set(id, Date.now());
      return;
    }
    // cytoscape は親を消すと子孫もまとめて消す。子は残すべきなので先に外す。
    if (target.isParent && target.isParent()) {
      target.children().forEach((child) => child.move({ parent: null }));
    }
    target.animate(
      { style: { opacity: 0 } },
      { duration: EXIT_MS, complete: () => target.remove() }
    );
  });
}

function applyFocus(focusIds) {
  const focus = new Set(focusIds || []);
  cy.nodes().forEach((n) => n.toggleClass("focus", focus.has(n.id())));
  // 焦点ノードに触れているエッジまで強調する。両端が焦点のときだけだと、
  // 焦点が1つしか無い場合に関係が何も見えない。
  cy.edges().forEach((e) => {
    e.toggleClass("focus", focus.has(e.data("source")) || focus.has(e.data("target")));
  });
  // 焦点は共同注視の判定材料（AI 側の注意）なので、変わったら判定し直す。
  // これが無いと、指した後から焦点が移ってきたときに金色にならない。
  refreshUserFocus();
}

/* ------------------------------------------------------------------ */
/* 言及ハイライト                                                       */
/* ------------------------------------------------------------------ */

const mentionTimers = new Map();

/* 行が属する箱（グループ枠）。箇条書きモード以外・枠が無ければ null。 */
function outlineBoxOf(id) {
  if (!outlineMode()) return null;
  let current = id;
  for (let hop = 0; hop < 20; hop++) {
    const parent = outlineParentMem.get(current);
    if (parent === undefined) break;
    current = parent;
  }
  const box = cy.getElementById(OUTLINE_BOX_PREFIX + current);
  return box.nonempty() ? box : null;
}

/* 箱の点灯を「いま点いている行」から作り直す。行の点灯・消灯のたびに呼ぶ。
 * 行に合わせた導出なので、複数の行が別々に消えても取り残しが出ない。 */
function syncBoxMentions() {
  if (!outlineMode()) return;
  cy.nodes(".outline-box").removeClass("mention-user mention-agent");
  cy.nodes(".mention-user, .mention-agent").forEach((n) => {
    if (n.data("outlineBox")) return;
    const box = outlineBoxOf(n.id());
    if (!box) return;
    if (n.hasClass("mention-agent")) box.addClass("mention-agent");
    if (n.hasClass("mention-user")) box.addClass("mention-user");
  });
}

function applyMention(role, ids) {
  const active = role === "user" ? "mention-user" : "mention-agent";
  const other = role === "user" ? "mention-agent" : "mention-user";
  let touched = false;

  (ids || []).forEach((id) => {
    const node = cy.getElementById(id);
    if (node.empty()) return;
    touched = true;

    // 直近に言った方を表示する。両方が同じ概念に触れたときは後勝ち。
    node.removeClass(other).addClass(active);
    flashNode(node);

    clearTimeout(mentionTimers.get(id));
    mentionTimers.set(
      id,
      setTimeout(() => {
        mentionTimers.delete(id);
        cy.getElementById(id).removeClass("mention-user mention-agent");
        syncBoxMentions();   // この箱に点いた行が残っていなければ箱も消す
        refreshUserFocus();   // 共同注視がリングの消滅で終わったかもしれない
        // 帯に戻してよくなったかもしれないので振り分けをやり直す。
        if (updateTiers()) scheduleLayout();
      }, MENTION_HOLD_MS)
    );
  });
  syncBoxMentions();
  refreshUserFocus();

  if (!touched) return;
  // 言及された概念は帯からでも中心に引き戻す（updateTiers がアンカーとして扱う）。
  if (updateTiers()) scheduleLayout();
}

function flashNode(node) {
  // 点いた瞬間だけ強く光らせる。常時点滅させると会話中ずっと視界が騒がしい。
  node
    .animate({ style: { "overlay-opacity": 0.36 } }, { duration: 160 })
    .animate(
      { style: { "overlay-opacity": 0.15 } },
      { duration: 620, complete: () => node.removeStyle("overlay-opacity") }
    );
}

/* ------------------------------------------------------------------ */
/* 入れ子（包含関係）の表示切り替え                                       */
/* ------------------------------------------------------------------ */

/*
 * 包含関係を「親の枠の中に子を入れる」形で描くかどうか。
 *
 * 入れ子にすると関係は明快になるが、枠のぶん場所を取るので他のノードが
 * 相対的に小さくなり、枠をまたぐ線が増えて読みにくくなる。話題によって
 * 得か損かが変わるので、その場で切り替えられるようにしてある。
 */
function nestingEnabled() {
  // マインドマップ表示中は入れ子（compound）を使わない。包含は木の枝として
  // 表現される（親→子の枝）ので、枠と枝で二重に描くと読めない。
  return el("nesting").checked && !mindmapEnabled();
}

/* 地図の描き方。"network"（力学レイアウト）/ "mindmap"（左右に広がる木）/
 * "right"（右へだけ展開。複数ルートを縦に積む——黒板に箇条書きを
 * 書き足していくイメージ。左右の行き来が視覚的に混乱する、という指摘から）。 */
function layoutMode() {
  const select = el("layout-mode");
  const value = select ? select.value : "network";
  return value === "mindmap" || value === "right" || value === "cluster" || value === "outline"
    ? value : "network";
}

function mindmapEnabled() {
  return layoutMode() !== "network";
}

function rightOnlyMode() {
  return layoutMode() === "right";
}

function clusterMode() {
  return layoutMode() === "cluster";
}

/* 箇条書きモード。議論を「大項目 → 中項目（→ 小項目）」の木**だけ**で見せる。
 * 左上の「いまの要点」（見出し＋箇条書き）をキャンバスに統合したもので、
 * このモードでは左上の表示は出さない（body.mode-outline の CSS）。 */
function outlineMode() {
  return layoutMode() === "outline";
}

function applyNesting() {
  const on = nestingEnabled();
  let changed = false;

  cy.nodes().forEach((node) => {
    const container = node.data("container");
    const target = on && container && cy.getElementById(container).nonempty() ? container : null;
    const current = node.isChild() ? node.parent().id() : null;
    if (target === current) return;
    // 付け替えは move() でしかできない。data.parent を書き換えても効かない。
    node.move({ parent: target });
    changed = true;
  });

  refreshContainedEdges();
  return changed;
}

/*
 * 入れ子表示のとき、親と子を直接結ぶエッジを隠す。
 *
 * 包含は親の枠で既に表現されているので、同じ親子を線でも結ぶと
 * 枠の中を曲線が走って煩雑になるだけ（実際にそう指摘された）。
 * 入れ子をオフに戻したら包含を示すのは線だけになるので、クラスを外して
 * 再び表示する。
 */
function refreshContainedEdges() {
  const on = nestingEnabled();
  cy.edges().forEach((edge) => {
    const src = edge.source();
    const tgt = edge.target();
    // 「親子間の線」の判定は両方向・二重に見る:
    // data.container（包含の保持先。入れ子オフでも持っている）と、
    // cytoscape 上の実際の parent（applyNesting が move() した結果）。
    const contained =
      src.data("container") === tgt.id() ||
      tgt.data("container") === src.id() ||
      (src.isChild() && src.parent().id() === tgt.id()) ||
      (tgt.isChild() && tgt.parent().id() === src.id());
    edge.toggleClass("nested-link", on && contained);
  });
}

/* ------------------------------------------------------------------ */
/* マインドマップ表示                                                    */
/* ------------------------------------------------------------------ */

/*
 * グラフをそのまま、話題を根にした木として描き直すオプション。
 *
 * **これは表示の切り替えであって、データの変換ではない。** graph.py が持つ
 * ノード・エッジはそのままに、ブラウザ側で「木として読むならこう」という
 * 親子を導出して配置だけを変える（graph.py が状態の唯一の持ち主、という
 * 不変条件を崩さない）。議論は完全な木にはならないので、木に採用されなかった
 * エッジは破線の横断リンクとして残す（.cross-link）。根から辿れない塊は、
 * その中で最重要のノードを根の子として点線（.tree-virtual、画面だけの仮想線）
 * で繋ぐ。浮いたノードが線も無く漂うと、壊れたように見えるため。
 */
const MINDMAP_H_STEP = 260;  // 深さ1段ぶんの横の距離（ラベル幅 + 余白）
const MINDMAP_V_SLOT = 66;   // 葉1枚ぶんの縦の間隔（箱は最大2行になる）
const MINDMAP_WRAP_AT = 12;  // 箱の中のラベルの折り返し幅（通常表示の 8 より広め）
let OUTLINE_TITLE_WRAP_AT = 24;  // 箇条書き（見出しと行の両方）の折り返し幅。
                                 // 12（displayWide）のままだと箱の横幅に余裕が
                                 // あるのに2行に折れる（実際に指摘された）。
                                 // 普通の箇条書きに近い横長の行にする。
                                 // theme.yaml の outline.wrap で変更可（let なのはそのため）
// 「右へ展開」の列の折り返し高さ（モデル座標）。縦積みだけだと会話が進む
// ほど縦長になり、実測で縦横比 x5〜7・縮尺 0.35 まで潰れた（verify_layout.js
// で検出）。この高さを超えたら、次のルートは右隣の新しい列の先頭に付ける
// （黒板の2列目に移るイメージ。置いたものは動かさない）。
const MINDMAP_RIGHT_WRAP = 760;
// 横と縦の予算（runMindmapLayout の place が使う。§8.7）。
// 全ノードを常に見せる板書系では、深いチェーンが横へ・大きな枝が1列に
// 縦へ、際限なく伸びる。根から FOLD_COLS 列で横へ伸びるのを止めて親の列へ
// 折り返し、1列には親から SPILL_ROWS 段まで（あふれたら SPILL_COLS 列先
// までの隣の列へ流す）。右へ展開は列が右にしか無いぶん予算を広めに取る。
const MINDMAP_FOLD_COLS = 3;    // 左右モード: 根から片側へ伸びてよい列数
const MINDMAP_RIGHT_COLS = 5;   // 右へ展開: ルートの列から伸びてよい列数
const MINDMAP_SPILL_ROWS = 5;   // 1列に親から離れて積んでよい段数
const MINDMAP_SPILL_COLS = 3;   // あふれを流してよい隣の列数

// 「地図」としての土地勘を守るための記憶（実際に「見た目が大幅に変わる」と
// 指摘された）。枝の上下は**初出の順**で固定し、第1層の枝の左右は一度
// 決めたら覚えておく。バランスは新しい枝を軽い側へ足すことで取り、
// 振り直すのは片側へ極端に偏ったときだけ。
const mindmapSeen = new Map();    // ノード id → 初出の通し番号（枝の並び順）
let mindmapSeq = 0;
const mindmapSideOf = new Map();  // 第1層の枝 id → 1（右）/ -1（左）
// 追記型レイアウトの記憶。**一度置いたノードは動かさない**（詰め直しは、
// 1ノード増えるだけで下の枝全体がずれ、土地勘を壊す——実際に指摘された）。
let mindmapRoot = "";             // 木の根（居座る。消えたときだけ選び直す）
const mindmapParent = new Map();  // 子 id → 親 id（一度決めたら変えない）
const mindmapPos = new Map();     // id → {x, y}（一度置いたら動かさない）
// 「右へ展開」モードの追加ルート（根から辿れない塊の代表）。仮想の枝で
// 主根に繋ぐ代わりに、独立した箇条書きの項目として縦に積む。
const mindmapRoots = new Set();

// 幽霊席の追い出し。帯へ退避中のノードの席（mindmapPos の予約）は、
// 戻ってきたとき同じ場所に現れるための記憶だが、会話が長くなると予約だけが
// 積もり、地図の枠が縦横に伸び続ける（実データ検証で縦横比 x3〜8・
// 縮尺 0.35 まで潰れた）。予約の広がりがこの箱を超えたら、いま木に
// いないノードの席を解放する。追い出されたノードは、中心へ戻ってきたとき
// 新しい席に着く——「前と同じ場所」の記憶より、いま読める地図を優先する。
const GHOST_SPAN_H = 1000;   // 予約全体の許容高さ（モデル座標）
const GHOST_SPAN_W = 2200;   // 同・許容幅

function evictGhostSeats(presentIds) {
  if (!mindmapPos.size) return;
  let x1 = Infinity;
  let y1 = Infinity;
  let x2 = -Infinity;
  let y2 = -Infinity;
  mindmapPos.forEach((p) => {
    x1 = Math.min(x1, p.x);
    y1 = Math.min(y1, p.y);
    x2 = Math.max(x2, p.x);
    y2 = Math.max(y2, p.y);
  });
  if (x2 - x1 <= GHOST_SPAN_W && y2 - y1 <= GHOST_SPAN_H) return;
  [...mindmapPos.keys()].forEach((id) => {
    if (!presentIds.has(id)) mindmapPos.delete(id);
  });
}

// 木の導出: 根 = topic 型（常に1つ）、無ければ重要度最大。
// 親子は (1) 抽出が明示した包含（data.container）を最優先、
// (2) エッジの隣接を重要度順、の BFS。順序を安定させないと
// 抽出のたびに枝の場所が入れ替わって読めない。
// 記憶をすべて忘れて次のレイアウトで組み直す（トグルの入れ直し・
// 根の消失・左右の極端な偏りのときだけ）。
function mindmapReset() {
  mindmapParent.clear();
  mindmapPos.clear();
  mindmapSideOf.clear();
  mindmapRoots.clear();
  mindmapRoot = "";
}

function buildMindmapTree(reset = false) {
  const nodes = centralElements().nodes().filter((n) => !n.isParent());
  if (nodes.empty()) return null;
  const ids = new Set(nodes.map((n) => n.id()));

  if (reset) mindmapReset();
  // グラフから完全に消えたノードの記憶は捨てる。**帯へ退避しただけなら
  // 残す**——中心へ戻ってきたとき、前と同じ場所に現れる（土地勘）。
  [...mindmapPos.keys()].forEach((id) => {
    if (cy.getElementById(id).empty()) {
      mindmapPos.delete(id);
      mindmapParent.delete(id);
      mindmapSideOf.delete(id);
      mindmapRoots.delete(id);
    }
  });

  // 根は居座る。話題（main_topic）が移っても木は組み替えない——話題の
  // ハイライトが移るだけで、地形は変わらない方が土地勘が保てる。
  // 根のノードそのものが消えたときだけ選び直し、全体を組み直す。
  if (!mindmapRoot || !ids.has(mindmapRoot)) {
    let root = null;
    nodes.forEach((n) => {
      const better =
        !root ||
        (n.data("type") === "topic") > (root.data("type") === "topic") ||
        (n.data("type") === "topic") === (root.data("type") === "topic") &&
          (n.data("importance") || 0) > (root.data("importance") || 0);
      if (better) root = n;
    });
    mindmapReset();
    mindmapRoot = root.id();
  }

  // 親子は**一度決めたら変えない**（mindmapParent）。毎回 BFS で組み直すと、
  // 新しいエッジが増えるたびに親の取り合いが起きてサブツリーごと別の枝へ
  // 飛ぶ（「毎回の形状変化が大きい」の一因）。繋ぎ直すのは、親が消えた・
  // 帯へ退避した子だけ。
  const parentOf = new Map();
  ids.forEach((id) => {
    const p = mindmapParent.get(id);
    if (id !== mindmapRoot && !mindmapRoots.has(id) && p && ids.has(p)) {
      parentOf.set(id, p);
    }
  });
  // 根へ辿れる鎖だけを「配置済みの木」と認める（途中が切れた鎖は繋ぎ直す）。
  // 「右へ展開」モードでは追加ルート（mindmapRoots）も根として数える。
  const attached = new Set([mindmapRoot]);
  mindmapRoots.forEach((id) => {
    if (ids.has(id)) attached.add(id);
  });
  let grew = true;
  while (grew) {
    grew = false;
    parentOf.forEach((p, c) => {
      if (attached.has(p) && !attached.has(c)) {
        attached.add(c);
        grew = true;
      }
    });
  }
  [...parentOf.keys()].forEach((c) => {
    if (!attached.has(c)) parentOf.delete(c);
  });

  const attach = (pid, cid) => {
    attached.add(cid);
    parentOf.set(cid, pid);
    mindmapParent.set(cid, pid);   // 記憶する（次回も同じ親）
  };

  const containChildren = new Map();  // 包含の親 id → [子 id]
  nodes.forEach((n) => {
    const c = n.data("container");
    if (c && c !== n.id() && ids.has(c)) {
      if (!containChildren.has(c)) containChildren.set(c, []);
      containChildren.get(c).push(n.id());
    }
  });

  // 枝の並びは**初出の順**で固定（重要度順だと入れ替わる）。
  // 初出番号は整列の前に配列順で確定させる（比較関数内で振ると
  // 呼び出し順に依存して非決定になる）。
  const seenOrder = (id) => {
    if (!mindmapSeen.has(id)) mindmapSeen.set(id, mindmapSeq++);
    return mindmapSeen.get(id);
  };
  const bySeen = (list) => {
    list.forEach(seenOrder);
    return list.sort((a, b) => seenOrder(a) - seenOrder(b));
  };

  // まだ親の無いノードを、配置済みの木から辿って繋ぐ（包含を最優先）。
  const bfs = (seeds) => {
    const queue = [...seeds];
    while (queue.length) {
      const pid = queue.shift();
      const kids = [];
      (containChildren.get(pid) || []).forEach((cid) => {
        if (!attached.has(cid)) kids.push(cid);
      });
      cy.getElementById(pid)
        .neighborhood("node")
        .forEach((n) => {
          const nid = n.id();
          if (ids.has(nid) && !attached.has(nid) && !kids.includes(nid)) kids.push(nid);
        });
      bySeen(kids).forEach((cid) => {
        if (attached.has(cid)) return;
        attach(pid, cid);
        queue.push(cid);
      });
    }
  };
  bfs(bySeen([...attached]));

  // 根から辿れない塊の扱いはモードで分かれる:
  // - マインドマップ（左右）: 代表を主根へ**仮想の枝**で繋ぐ（木は1本）
  // - 右へ展開: 代表を**独立したルート**にして縦に積む（黒板の箇条書き。
  //   ルートは複数あってよい、という指定）
  const virtual = [];
  const rightOnly = rightOnlyMode();
  for (;;) {
    const rest = bySeen([...ids].filter((id) => !attached.has(id)));
    if (!rest.length) break;
    if (rightOnly) {
      mindmapRoots.add(rest[0]);
      attached.add(rest[0]);
    } else {
      attach(mindmapRoot, rest[0]);
      virtual.push(rest[0]);
    }
    bfs([rest[0]]);
  }

  const childrenOf = new Map();
  parentOf.forEach((p, c) => {
    if (!childrenOf.has(p)) childrenOf.set(p, []);
    childrenOf.get(p).push(c);
  });
  childrenOf.forEach((list) => bySeen(list));

  // ルートの並び（右へ展開モードの縦積みの順）: 主根が先頭、あとは初出順。
  const roots = [mindmapRoot,
                 ...bySeen([...mindmapRoots].filter((id) => ids.has(id) && id !== mindmapRoot))];

  return { root: mindmapRoot, roots, parentOf, childrenOf, virtual };
}

// 木の枝 / 横断リンクの塗り分けと、仮想の枝の張り替え。
function syncTreeEdges(tree) {
  cy.edges("[?virtualLink]").remove();
  cy.edges().forEach((edge) => {
    const s = edge.source().id();
    const t = edge.target().id();
    const isTree = tree.parentOf.get(s) === t || tree.parentOf.get(t) === s;
    edge.toggleClass("tree-link", isTree);
    edge.toggleClass("cross-link", !isTree);
  });
  tree.virtual.forEach((cid) => {
    cy.add({
      group: "edges",
      data: {
        id: `vt|${tree.root}|${cid}`,
        source: tree.root,
        target: cid,
        relation: "",
        count: 1,
        virtualLink: 1,
      },
      classes: "tree-link tree-virtual",
    });
  });
}

// マインドマップをやめたら、仮想の枝・塗り分け・箱型ノードを片付ける。
// 残すと通常表示の線が破線のまま・ノードが箱のままになる。
function clearTreeDecorations() {
  const virt = cy.edges("[?virtualLink]");
  if (virt.length) virt.remove();
  cy.edges().removeClass("tree-link cross-link");
  cy.nodes().removeClass("mindmap");
  // 箱サイズのバイパスを外す。**グループ枠（outlineBox）は除く**——枠の
  // 大きさは数値バイパスで、剥がすと既定（30px）へ縮む transition が走り、
  // 直後の boundingBox（スタイルを確定させる）で「枠が一瞬なくなって
  // ノードだけになる」ちらつきになる（実際に報告された。枠のバイパスは
  // syncOutlineBoxes / clearOutlineDecorations が持ち主）。
  cy.nodes().filter((n) => !n.data("outlineBox")).removeStyle("width height");
}

/*
 * 配置: 根を中心に、第1層の枝を左右へ振り分ける古典的なマインドマップ。
 * 各サブツリーに「葉の数ぶんの縦幅」を割り当て、親は子の帯の中央に置く。
 * 決定的な計算なので、力学レイアウトの後処理（重なりの分離・塊の詰め直し・
 * 線状つぶれの検査）は要らない。
 */
function runMindmapLayout(token, force = false) {
  // 箇条書きモードは木だけを見せる別系統。他のモードへ移ったら仮の大項目を片付ける。
  if (outlineMode()) {
    runOutlineLayout(token, force);
    return;
  }
  clearOutlineDecorations();
  if (clusterMode()) {
    runClusterLayout(token, force);
    return;
  }
  let tree = buildMindmapTree(force);
  if (!tree) return;

  // 左右の負荷（葉の数）を数え、新しい枝だけを軽い側へ。極端に偏った
  // ときだけ（85% 超）、記憶ごと捨てて組み直す——「右と左のバランスが
  // 極端に失われたときのみ全体を再配置」という指定どおり。
  const countLoads = (t) => {
    const leaves = new Map();
    const count = (id) => {
      const kids = t.childrenOf.get(id) || [];
      const total = kids.length ? kids.reduce((s, k) => s + count(k), 0) : 1;
      leaves.set(id, total);
      return total;
    };
    count(t.root);
    const load = { 1: 0, "-1": 0 };
    (t.childrenOf.get(t.root) || []).forEach((id) => {
      const side = mindmapSideOf.get(id);
      if (side) load[side] += leaves.get(id);
    });
    (t.childrenOf.get(t.root) || []).forEach((id) => {
      if (mindmapSideOf.has(id)) return;
      const side = load[1] <= load[-1] ? 1 : -1;
      mindmapSideOf.set(id, side);
      load[side] += leaves.get(id);
    });
    return load;
  };
  // 「右へ展開」モードでは左右の振り分けが無いので、偏りの検査ごと飛ばす。
  if (!rightOnlyMode()) {
    let load = countLoads(tree);
    const totalLoad = load[1] + load[-1];
    // 全体の組み直しは**本当に極端なときだけ**（9割超・十分な規模）。
    // 閾値が緩いと枝の成長のたびに全面組み替えが起き、視覚的にうるさい
    // （実際に指摘された）。
    if (totalLoad >= 12 && Math.max(load[1], load[-1]) > 0.9 * totalLoad) {
      mindmapReset();
      tree = buildMindmapTree(false);
      if (!tree) return;
      countLoads(tree);
    }
  }

  // ノードを「ラベルを中に収めた横長の箱」に切り替える（.mindmap スタイル）。
  // 途中で増えたノードにも毎レイアウトで付け直す。
  cy.nodes().addClass("mindmap");
  // 大きさはバイパスでも明示する。width の transition（数値）の最中に
  // スタイルが "label" へ切り替わると、cytoscape が幅を再解決せず
  // **円の大きさのまま固まった箱**が残ることがある（実測）。バイパスは
  // 転移の状態に関係なく必ず効く。外すのは clearTreeDecorations。
  cy.nodes().style({ width: "label", height: "label" });
  syncTreeEdges(tree);

  const { root, childrenOf } = tree;

  // **一度置いたノードは動かさない**（mindmapPos）。以前は毎回サブツリーに
  // 帯を割り当てて詰め直していたため、どこかに1ノード増えるだけで下の枝
  // 全体がずれ、「毎回の形状変化が大きく土地勘が得られない」と指摘された。
  // 新しいノードだけを、親の隣の列の空いている場所へ**追記**する。
  // 空白や左右の非対称は許容する——地図が動かないことの方が価値が高い。
  const origin = mindmapPos.get(root) || { ...cy.getElementById(root).position() };
  mindmapPos.set(root, origin);

  // 幽霊席が積もって枠が伸びすぎていたら、席を明け渡させてから配置する。
  {
    const presentIds = new Set([root, ...(tree.roots || [])]);
    tree.parentOf.forEach((par, child) => {
      presentIds.add(child);
      presentIds.add(par);
    });
    evictGhostSeats(presentIds);
  }

  const pos = new Map([[root, origin]]);
  // 衝突判定用: **記憶しているすべての位置**（帯へ退避中のノードも含む）。
  // 中心にいるノードだけを見ていると、退避中のノードの席に新顔が置かれ、
  // 退避が戻ってきたときに重なる（verify_layout.js の実データ検証で検出）。
  const occupied = [...mindmapPos.values()];
  occupied.push(origin);

  const collides = (x, y) =>
    occupied.some(
      (p) => Math.abs(p.x - x) < MINDMAP_H_STEP / 2 && Math.abs(p.y - y) < MINDMAP_V_SLOT * 0.8
    );
  const freeSlot = (x, wantY) => {
    // 親の高さに最も近い空きを**上下交互に**探す（下優先）。下方向だけだと、
    // 予約席（帯へ退避中）が積もった列で子が際限なく下へ連なり、地図が
    // 縦長に伸びる（実データ検証で縦横比 x3.7・高さ1500pxを実測）。
    if (!collides(x, wantY)) return wantY;
    for (let k = 1; k <= 200; k++) {
      const down = wantY + k * MINDMAP_V_SLOT;
      if (!collides(x, down)) return down;
      const up = wantY - k * MINDMAP_V_SLOT;
      if (!collides(x, up)) return up;
    }
    return wantY + 201 * MINDMAP_V_SLOT;   // 保険（実際には到達しない）
  };
  // 段数を限った空き探し。見つからなければ null（呼び元が隣の列へあふれる）。
  const boundedSlot = (x, wantY, rows) => {
    if (!collides(x, wantY)) return wantY;
    for (let k = 1; k <= rows; k++) {
      const down = wantY + k * MINDMAP_V_SLOT;
      if (!collides(x, down)) return down;
      const up = wantY - k * MINDMAP_V_SLOT;
      if (!collides(x, up)) return up;
    }
    return null;
  };

  const sideOf = (id) => {
    // 右へ展開モードは常に右。それ以外は、第1層は記憶した側・深い層は
    // 親の側を継ぐ（親は先に確定している）。
    if (rightOnlyMode()) return 1;
    let cur = id;
    while (tree.parentOf.get(cur) && tree.parentOf.get(cur) !== root) cur = tree.parentOf.get(cur);
    return mindmapSideOf.get(cur) || 1;
  };

  // 横の予算。全ノードを常に見せるようになって（updateTiers の板書分岐）
  // 木が深くなると、「子は必ず親の隣の列」だけでは深いチェーンが際限なく
  // 横へ伸び（実測: 幅2600・高さ330の平たい地図。縮尺0.52）、逆に1本の
  // 列に何十段も積むと縦長になる（実測: 高さ1518）。そこで、
  //   - 木の根から MINDMAP_FOLD_COLS 列を超えて横に伸びない（超えた先の
  //     子孫は親と同じ列の下へ折り返す＝箇条書きのように縦へ続く）
  //   - 1列に親から MINDMAP_SPILL_ROWS 段を超えて積まない（あふれたら
  //     隣の列へ流す。遠い縦一列より、近い隣の列の方がエッジが短い）
  // の2つで、幅も高さも予算の内に収める。
  const budgetCols = rightOnlyMode() ? MINDMAP_RIGHT_COLS : MINDMAP_FOLD_COLS;

  const place = (id, rootX) => {
    const parentP = pos.get(tree.parentOf.get(id)) || origin;
    const dir = sideOf(id);
    const lim = rootX + dir * budgetCols * MINDMAP_H_STEP;
    let p = mindmapPos.get(id);
    // 記憶した位置は「親の近く」（親より後ろでない・横は spill の範囲・
    // 縦は8段以内）で、予算の内側にある限り使う。外れていたら（親の
    // 繋ぎ替え・根の交代の名残り）、捨てて置き直す。位置を保ったまま
    // 遠い親に繋ぐと、画面を横断する**無駄に長いエッジ**ができ、全体が
    // 横長になって収まらなくなる（実際に報告された）。動かすのは当人
    // だけで、兄弟や他の枝は動かない。
    if (p && (dir * (p.x - parentP.x) < -1
              || Math.abs(p.x - parentP.x) > MINDMAP_H_STEP * MINDMAP_SPILL_COLS + 1
              || dir * (p.x - lim) > 1
              || Math.abs(p.y - parentP.y) > MINDMAP_V_SLOT * 8)) {
      mindmapPos.delete(id);
      p = null;
    }
    if (!p) {
      // 候補の列: 親の隣から予算の端まで（無ければ折り返し＝親の列）。
      const cands = [];
      for (let c = 1; c <= MINDMAP_SPILL_COLS; c++) {
        const x = parentP.x + dir * c * MINDMAP_H_STEP;
        if (dir * (x - lim) > 1) break;
        cands.push(x);
      }
      if (!cands.length) cands.push(parentP.x);
      for (const x of cands) {
        const y = boundedSlot(x, parentP.y, MINDMAP_SPILL_ROWS);
        if (y !== null) {
          p = { x, y };
          break;
        }
      }
      if (!p) p = { x: cands[0], y: freeSlot(cands[0], parentP.y) };   // 保険
      mindmapPos.set(id, p);
      occupied.push(p);
    }
    pos.set(id, p);
    (childrenOf.get(id) || []).forEach((cid) => place(cid, rootX));
  };

  if (rightOnlyMode()) {
    // 複数ルートを縦に積む（黒板に箇条書きの項目を書き足していく形)。
    // 新しいルートは、いまの列の**内容の下**に付ける。列が
    // MINDMAP_RIGHT_WRAP を超えて縦に伸びたら、右隣の新しい列の先頭へ
    // 移る（黒板の2列目）。縦積みだけだと縦横比が x5〜7 まで潰れた。
    (tree.roots || [root]).forEach((rid) => {
      let p = mindmapPos.get(rid);
      if (!p) {
        // いまの列 = 最も右にあるルートの列。列の高さは、その列の x 以右に
        // 置かれた内容（サブツリーは右へ伸びる）で測る。
        // いまの列 = 最も右にあるルートの列。列の高さは、その列以右に
        // 置かれた**すべての席**（退避中の予約席も含む）で測る。予約席を
        // 無視すると、席が取られたまま同じ座標に新ルートが重なる
        // （実データ検証で同座標に3ノード積まれた）。
        const rootXs = (tree.roots || [root])
          .map((id) => mindmapPos.get(id))
          .filter(Boolean)
          .map((q) => q.x);
        const colX = rootXs.length ? Math.max(...rootXs) : origin.x;
        const colYs = occupied.filter((q) => q.x >= colX - 1).map((q) => q.y);
        const top = colYs.length ? Math.min(...colYs) : origin.y;
        const bottom = colYs.length ? Math.max(...colYs) : origin.y - MINDMAP_V_SLOT;
        if (bottom - top > MINDMAP_RIGHT_WRAP) {
          // 新しい列は **H_STEP のグリッドに整列**させる（右端 + 1.5段の
          // ような端数にすると、既存の列と 130px だけずれた第2グリッドが
          // でき、隣り合う箱が横に重なる——実データ検証で検出）。
          // 右端の列の次のグリッド位置に置く（列を空けると、折り返しが
          // 積もったとき幅が伸びすぎて縮尺が下限を割る）。
          const rightEdge = occupied.reduce((m, q) => Math.max(m, q.x), origin.x);
          const grid = Math.round((rightEdge - origin.x) / MINDMAP_H_STEP);
          p = { x: origin.x + (grid + 1) * MINDMAP_H_STEP, y: top };
        } else {
          p = { x: colX, y: bottom + MINDMAP_V_SLOT * 1.5 };
        }
        mindmapPos.set(rid, p);
        occupied.push(p);
      }
      pos.set(rid, p);
      // 横の予算は**そのルートの列**から数える（折り返しで右の列に生まれた
      // ルートの子が、原点からの予算で永遠に折り返されないように）。
      (childrenOf.get(rid) || []).forEach((cid) => place(cid, p.x));
    });
  } else {
    (childrenOf.get(root) || []).forEach((cid) => place(cid, origin.x));
  }

  applyPresetPositions(pos, token, force);
}

/*
 * クラスタ表示: 論点はまず**独立したノード**として現れ、関連ができたら
 * エッジで結ばれる。木は複数あってよく、無関係な話題（例:「AI」）を
 * 既存の木へ無理に組み込まない（マインドマップの「必ず1本の木へ繋ぐ」
 * とはそこが違う）。仮想の枝も張らず、枝/横断の塗り分けもしない——
 * この表示ではエッジそのものが構造なので、全部を素の線で見せる。
 *
 * 配置は追記型（一度置いたら動かさない。土地勘の維持はマインドマップと
 * 同じ約束）。新しいノードは:
 *   - 配置済みの隣接があれば、その重心に最も近い空きマスへ
 *   - 隣接が無い（独立した新しい話題）なら、**地図全体の重心に最も近い
 *     空きマス**へ。ただし既存ノードの真横には置かない（左右1マスの
 *     緩衝を要求。横並びは「繋がっている」ように読めてしまう）。
 *     面積を過度に広げないため、遠くへ逃がすのではなく塊の隙間を使う。
 */
const CLUSTER_CELL_X = 230;  // マスの幅（箱ラベルの最大幅 + 余白）
const CLUSTER_CELL_Y = 76;   // マスの高さ（2行ラベルの箱 + 余白）
const CLUSTER_SEARCH_R = 40; // 空きマス探索の最大リング（保険。実際は数リングで決まる）

function runClusterLayout(token, force = false) {
  if (force) mindmapReset();
  // グラフから完全に消えたノードの記憶は捨てる（帯へ退避しただけなら残す）。
  [...mindmapPos.keys()].forEach((id) => {
    if (cy.getElementById(id).empty()) {
      mindmapPos.delete(id);
      mindmapSideOf.delete(id);
      mindmapParent.delete(id);
      mindmapRoots.delete(id);
    }
  });

  const nodes = centralElements().nodes().filter((n) => !n.isParent());
  if (nodes.empty()) return;

  // 箱型ノードは他の追記型モードと同じ（バイパスの理由も同じ）。
  cy.nodes().addClass("mindmap");
  cy.nodes().style({ width: "label", height: "label" });
  // 木の飾りは使わない。仮想の枝を消し、全エッジを素の描画に戻す。
  cy.edges("[?virtualLink]").remove();
  cy.edges().removeClass("tree-link cross-link");

  const pos = new Map();
  const occupied = new Set();               // "gx,gy"
  const key = (gx, gy) => gx + "," + gy;
  const cellOf = (p) => [Math.round(p.x / CLUSTER_CELL_X), Math.round(p.y / CLUSTER_CELL_Y)];
  // 幽霊席が積もって枠が伸びすぎていたら、席を明け渡させてから配置する。
  evictGhostSeats(new Set(nodes.map((n) => n.id())));

  nodes.forEach((n) => {
    const p = mindmapPos.get(n.id());
    if (p) pos.set(n.id(), p);
  });
  // マスの占有は**記憶しているすべての位置**で数える（帯へ退避中の席も
  // 予約のまま）。中心にいる分だけ見ていると、退避中のノードの席に新顔が
  // 置かれ、退避が戻ってきたとき重なる（実データ検証で検出）。
  mindmapPos.forEach((p) => occupied.add(key(...cellOf(p))));

  const centroid = (pts) => {
    const s = pts.reduce((a, p) => ({ x: a.x + p.x, y: a.y + p.y }), { x: 0, y: 0 });
    return { x: s.x / pts.length, y: s.y / pts.length };
  };

  // target に最も近い空きマスをリング状に探す。spaced のときは左右の
  // 隣マスも空いていることを要求する（独立した話題を既存の塊の真横に
  // 置かない）。見つからなければ緩衝なしへ落とす。
  const nearestFree = (target, spaced) => {
    const [cx, cyy] = cellOf(target);
    const fits = (gx, gy) => {
      if (occupied.has(key(gx, gy))) return false;
      if (spaced && (occupied.has(key(gx - 1, gy)) || occupied.has(key(gx + 1, gy)))) return false;
      return true;
    };
    for (let r = 0; r <= CLUSTER_SEARCH_R; r++) {
      let best = null;
      let bestD = Infinity;
      for (let dx = -r; dx <= r; dx++) {
        for (let dy = -r; dy <= r; dy++) {
          if (Math.max(Math.abs(dx), Math.abs(dy)) !== r) continue;
          const gx = cx + dx;
          const gy = cyy + dy;
          if (!fits(gx, gy)) continue;
          const d = Math.hypot(gx * CLUSTER_CELL_X - target.x, gy * CLUSTER_CELL_Y - target.y);
          if (d < bestD) {
            bestD = d;
            best = [gx, gy];
          }
        }
      }
      if (best) return best;
    }
    return spaced ? nearestFree(target, false) : [cx, cyy];
  };

  // 新顔は初出順で置く（順序が非決定だと同じ会話でも形が変わる）。
  const newcomers = nodes.filter((n) => !pos.has(n.id())).toArray();
  newcomers.forEach((n) => {
    if (!mindmapSeen.has(n.id())) mindmapSeen.set(n.id(), mindmapSeq++);
  });
  newcomers.sort((a, b) => mindmapSeen.get(a.id()) - mindmapSeen.get(b.id()));

  newcomers.forEach((n) => {
    const nbr = n
      .neighborhood("node")
      .toArray()
      .map((m) => pos.get(m.id()))
      .filter(Boolean);
    let target;
    let spaced = false;
    if (nbr.length) {
      target = centroid(nbr);           // 関連の重心のそば＝塊が育つ
    } else if (pos.size) {
      target = centroid([...pos.values()]);  // 独立した話題は全体の隙間へ
      spaced = true;
    } else {
      target = { x: 0, y: 0 };
    }
    const [gx, gy] = nearestFree(target, spaced);
    const p = { x: gx * CLUSTER_CELL_X, y: gy * CLUSTER_CELL_Y };
    mindmapPos.set(n.id(), p);
    pos.set(n.id(), p);
    occupied.add(key(gx, gy));
  });

  applyPresetPositions(pos, token, force);
}

/* ------------------------------------------------------------------ */
/* 箇条書き（outline）モード                                             */
/* ------------------------------------------------------------------ */

/*
 * 議論を「大項目 → 中項目（→ 小項目）」の木**だけ**で見せるモード。
 * 左上の「いまの要点」（見出し＋箇条書き）をキャンバスに統合したもので、
 * ネットワークの線は描かない（「それ以外のネットワーク構造は不要」）。
 *
 * 木は**複数あってよい**。想定している大項目は2種類:
 *
 *   - AI の列挙（「BCIの技法には3つあります。ひとつめは…」）。
 *     graph 側が見出しを subtopic、各項目を idea として立てるので、
 *     見出しがそのまま大項目になる。
 *   - 議論から抽出された論点（話題・資料）。
 *
 * どちらにも属さない概念は、仮の大項目「現状の論点」の下にまとめる
 * （名前が見つからないときは仮の名前でよい、という指定）。この仮ノードは
 * **画面だけの存在**で graph には無い（仮想の枝と同じ扱い。id は
 * OUTLINE_MISC_ID、`outlineGhost` を持ち、モードを離れるときに片付ける）。
 */
const OUTLINE_INDENT = 40;      // 深さ1段ぶんの字下げ
const OUTLINE_ROW = 44;         // 1行の高さ（箱＋行間）の下限
const OUTLINE_ROW_GAP = 10;     // 行の間の余白（箱が2行になったとき用）
const OUTLINE_GROUP_GAP = 28;   // グループ（大項目1つぶんの枠）どうしの間
const OUTLINE_WRAP_BIAS = 1.5;  // 新しい列（横）を始める側へのバイアス。
                                // 1 = 縦横比が良くなるときだけ横（縦に偏る）
const OUTLINE_ORPHAN_GRACE_MS = 15000;  // 孤児を仮の大項目に出すまでの猶予。
                                // 繋がりはたいてい数秒遅れの抽出で届くので、
                                // 待ってから出せば箱またぎの引っ越しが消える
const outlineOrphanSince = new Map();   // id → 孤児として最初に見た時刻
const OUTLINE_BOX_PAD = 18;     // グループ枠の内側の余白
const OUTLINE_TITLE_PAD = 6;    // 見出し（箱のタイトル）だけの余白。枠の
                                // 左上に寄せてタイトルらしく見せる（18px の
                                // 均一マージンは見出しには広すぎると指摘された）
const OUTLINE_MISC_ID = "__outline_misc__";
const OUTLINE_BOX_PREFIX = "__outline_box__";
const OUTLINE_SLOT_STEP_W = 64;   // グループの予約幅の刻み（育つだけ）
const OUTLINE_SLOT_STEP_H = 32;   // グループの予約高さの刻み（1行弱。
                                  // 112→48 と詰めてもまだ「明らかに無駄な
                                  // 隙間」と報告され、さらに詰めた。刻みの
                                  // 端数がそのまま箱の下の空白になる）
const OUTLINE_GROUP_WRAP = 720;   // グループ内の1列の高さ上限（超えたら枠の中で段組）

/* 箇条書きの追記型の記憶（§8.7 の mindmapPos と同じ思想）。
 * 「いったん配置が決まったら、むやみに動かさない」（実際に要望された）ために、
 * 行・グループの大きさは**育つだけ**（量子化した予約サイズ）、グループの
 * 列と並び順は**一度決めたら変えない**（消えたグループの席も残す——空白は
 * 許容する。動かないことの方が価値が高い）。捨てるのは force（表示の
 * 切り替え・スナップショット）のときだけ。 */
const outlineRowSizes = new Map();   // nodeId -> {w, h} 行の予約サイズ
const outlineSlots = new Map();      // rootId -> {w, h} グループの予約サイズ
let outlineColumns = [];             // 列ごとの rootId の並び（追記型）
let outlineMiscRight = null;         // 仮の大項目「現状の論点」の右端 x（固定）。
                                     // 常に全体の**左上**の専用位置に置く（下記）
let outlinePullBudget = 0;           // 左詰めの回数予算（1レイアウトにつき1列。
                                     // 複数列が同時に左へ動くと、縦の伸びと
                                     // 重なって「別方向の同時移動」になる）
let outlineColX = [];                // 各列の x（**固定**）。列幅が育っても既存の
                                     // 列は動かさない——横ずれと縦の伸びが同時に
                                     // 起きると「複数の箱が別方向に動く」見づらさに
                                     // なる（実際に報告された）。右の列を押すのは
                                     // 左の列が本当に重なるときだけ（一度きり）
/* 所属の記憶。木の導出（buildOutlineForest）を毎回ゼロからやり直すと、
 * エッジが増えるたびに BFS が親を取り合い、行がグループ間を渡り歩く
 * （「ノードが箱の間を移動しているように見える」と実際に報告された）。
 * 一度決めた親は覚えて揺らさない。例外は一方向だけ: 仮の大項目
 * 「現状の論点」に居るノードは、本物のグループへ繋がった時点で
 * 一度だけ引っ越せる（仮の受け皿より良い名前が見つかった、という移動）。 */
/* 新しい論点は**箱の外側に現れ、次の更新で箱に収まる**（ホワイトボードの
 * 流儀。箱の中へ直接挿すと、箱が伸びて下の箱まで同時に動く——「複数の
 * 要素が同時に動くと混乱する」と指定された。外に出しておけば、現れる
 * 動きと収まる動きが1要素ずつに分かれる）。背景タブでは即収容（§8.2）。 */
const OUTLINE_STAGE_MS = 5000;      // 箱の外で待つ時間（次の再配置で収容）
/* 話題からそれて graph から消えた行は、すぐ消さずに**引退**させる:
 * まず薄い表示のまま板に残し（席は保つ・箱は縮まない）、期限が明けたら
 * 下のドック（帯）へしまう。見出し（話題名）は薄いまま板に残す。
 * 「アイテムが妙に少なくなる」（減衰の削除が板書を空にする）への対応。 */
const OUTLINE_RETIRE_DOCK_MS = 30000;  // 薄い表示で板に残す時間
const OUTLINE_TOPIC_DOCK_MS = 180000;  // 見出し・過去の話題を板に残す時間
                                       // （薄く残すが、これを過ぎたらドックへ。
                                       // 全体の複雑さを抑える、という指定）
const OUTLINE_RETIRE_MAX = 8;          // 板に薄く残す数の上限（超過は古い順にドックへ）
const outlineRetiredAt = new Map();    // nodeId → 引退（graph から消えた）時刻
/* 一度でも話題（type: topic）になったノード。話題が移ると graph は
 * concept へ降格させるが、「過去の話題のトピック名だけでも画面に残る」
 * ため（実際に要望された）、板書ではドックへしまわず・上限からも守る。 */
const everTopic = new Set();
const outlineRowSeen = new Set();   // 一度でも箱の中に置いた行
const outlineStagedAt = new Map();  // nodeId → 箱の外に現れた時刻
let outlineStageForce = false;      // テスト用: 背景タブ判定を無視して staging を有効化

function setOutlineStageForce(value) {
  outlineStageForce = Boolean(value);
}
let outlineStageTimer = 0;

const outlineParentMem = new Map();  // nodeId -> parentId（OUTLINE_MISC_ID も含む）
const outlineRootMem = new Set();    // 一度根（大項目）になった id。型が変わっても根のまま
const outlineAttachMem = new Map();  // nodeId -> 何番目にグループへ付いたか（行の並び順）
let outlineAttachSeq = 0;

/* 件数つき見出し（"…: 3 types"・「3種類の◯◯」）の判定。graph.py の
 * label_count_cue の表示側ミラー。見出しが数を掲げている間は、その項目を
 * 板から下ろさない（数と箱の中身を一致させる、という指定）。counted noun
 * との組だけを件数と見なす（"3D printing"・「3つ目」は対象外）。 */
const LABEL_COUNT_EN = /\b(\d{1,2}|two|three|four|five|six|seven|eight|nine|ten)\s+(types?|kinds?|categories|methods?|approaches?|ways?|factors?|examples?|reasons?|steps?|techniques?|trends?|aspects?|options?|pillars?|components?|points?)\b/i;
const LABEL_COUNT_JA = /[0-9０-９一二三四五六七八九十]{1,2}(つ(?![目め])|種類|類型)/;

function hasLabelCount(label) {
  const text = String(label || "");
  return LABEL_COUNT_EN.test(text) || LABEL_COUNT_JA.test(text);
}

/* 行の属するグループの根（所属の記憶を根まで辿る）。 */
function outlineRootOf(id) {
  let cur = id;
  for (let hop = 0; hop < 20; hop += 1) {
    const p = outlineParentMem.get(cur);
    if (!p || p === cur) break;
    cur = p;
  }
  return cur;
}

/* この行は「件数つき見出しの項目」として板に留めるべきか。
 * 見出し（根）が板に生きていて、そのラベルが数を掲げている間は true。
 * 見出し自身がドックへ下がれば保護は終わる。 */
function countGroupHeld(id) {
  if (!outlineMode()) return false;
  const root = outlineRootOf(id);
  if (!root || root === id) return false;
  const rootNode = cy.getElementById(root);
  if (rootNode.empty() || rootNode.scratch("noemaDocked")) return false;
  return hasLabelCount(rootNode.data("label"));
}

function outlineReset() {
  outlineRowSizes.clear();
  outlineSlots.clear();
  outlineRowSeen.clear();
  outlineStagedAt.clear();
  outlineColumns = [];
  outlineColX = [];
  outlineMiscRight = null;
  outlineParentMem.clear();
  outlineRootMem.clear();
  outlineAttachMem.clear();
  outlineAttachSeq = 0;
  // outlineOrphanSince は消さない——「孤児として最初に見た時刻」はノードの
  // 年齢であってレイアウトの記憶ではない。消すと force の組み直しのたびに
  // 猶予が振り出しに戻り、孤児がいつまでも仮の大項目に出られない。
  // 付いたノードのぶんは毎ビルドの attached 掃除で消える。
}

/* 大項目になれる型。見出し（subtopic）＝AI の列挙の題、話題（topic）、
 * 持ち込まれた資料（document）。それ以外は中項目・小項目として下に付く。 */
function outlineHeadType(type) {
  return type === "topic" || type === "subtopic" || type === "document";
}

/* 木（森）を組む。決定的な計算で、位置の記憶は使わない。
 *
 * 箇条書きは**並び順そのものが意味**なので、マインドマップ系の「一度置いた
 * ものは動かさない」より、初出順の並びを保つ方を優先する（「ひとつめ・
 * ふたつめ」の順が入れ替わっては読めない）。 */
function buildOutlineForest() {
  const nodes = centralElements()
    .nodes()
    .filter((n) => !n.isParent() && !n.data("outlineGhost"));
  if (nodes.empty()) return null;
  const ids = new Set(nodes.map((n) => n.id()));

  const seenOrder = (id) => {
    if (!mindmapSeen.has(id)) mindmapSeen.set(id, mindmapSeq++);
    return mindmapSeen.get(id);
  };
  const bySeen = (list) => {
    list.forEach(seenOrder);
    return list.sort((a, b) => seenOrder(a) - seenOrder(b));
  };

  const parentOf = new Map();
  const attached = new Set();
  const roots = [];

  // 新しくグループへ付いた（親が決まった）ときだけ呼ぶ。記憶に書き、
  // 並び順の番号を振り直す——引っ越し（misc→本物のグループ）のときも
  // 番号を振り直すので、引っ越した行は新しいグループの**末尾**に付く
  // （初出順のまま途中へ割り込むと、下の行がまとめてずれる）。
  const attach = (cid, pid) => {
    attached.add(cid);
    parentOf.set(cid, pid);
    outlineParentMem.set(cid, pid);
    outlineAttachMem.set(cid, outlineAttachSeq++);
  };

  // 大項目（見出し級）を初出順に。すべて根なので、見出しどうしが
  // 親子になることはない＝木は複数になる。**一度根になったものは、型が
  // 変わっても根のまま**（話題の移動で topic→concept に降格した瞬間に
  // グループが解散すると、行が丸ごと別の枠へ流れて大きく動く）。逆に、
  // すでにどこかの行として覚えているものは根に昇格させない（行→根の
  // 移動も不連続。仮の大項目に居るものだけは昇格してよい）。
  const newRoots = [];
  bySeen(nodes.filter((n) => {
    const id = n.id();
    const memP = outlineParentMem.get(id);
    if (memP !== undefined && memP !== OUTLINE_MISC_ID) return false;
    return outlineHeadType(n.data("type")) || outlineRootMem.has(id);
  }).map((n) => n.id()))
    .forEach((id) => {
      roots.push(id);
      attached.add(id);
      if (!outlineRootMem.has(id)) newRoots.push(id);
      outlineRootMem.add(id);
      outlineParentMem.delete(id);
    });

  // **語幹を共有する見出しは1つの箱にまとめる。**「孤立化の問題」と
  // 「孤立化の支援」のような似た見出しが別々の箱に割れ、同じ話題なのに
  // 箱が分裂して見える（実際に報告された）。**新しく立った見出し**が、
  // 先にある見出しと正規化ラベルの共通接頭辞（3文字以上・短い方の半分
  // 以上）を共有するなら、新しい箱は作らずその見出しの下のサブ見出しに
  // する。既存の箱は壊さない一方向の統合。話題・資料・過去の話題は
  // 降格させない。
  if (roots.length > 1) {
    const normLabel = (id) =>
      String(cy.getElementById(id).data("label") || "")
        .normalize("NFKC")
        .toLowerCase()
        .replace(/[\s\u3000・、。,．.:：;；\-_（）()「」『』]/g, "")
        // 数え言葉の接頭辞は語幹ではない（「3つの手法」と「3つの応用」が
        // 統合されてしまう）。剥がしてから比べる。
        .replace(/^\d+(つ|個|種類|本|点|件)の?/, "");
    const norm = new Map(roots.map((id) => [id, normLabel(id)]));
    newRoots.forEach((rid) => {
      const rl = norm.get(rid) || "";
      if (rl.length < 3) return;
      const t = cy.getElementById(rid).data("type");
      if (t === "topic" || t === "document" || everTopic.has(rid)) return;
      for (const keeper of roots) {
        if (keeper === rid || keeper === OUTLINE_MISC_ID) continue;
        if (seenOrder(keeper) >= seenOrder(rid)) continue;  // 先にできた方が残る
        const kl = norm.get(keeper) || "";
        let i = 0;
        while (i < rl.length && i < kl.length && rl[i] === kl[i]) i += 1;
        if (i >= 3 && i * 2 >= Math.min(rl.length, kl.length)) {
          roots.splice(roots.indexOf(rid), 1);
          outlineRootMem.delete(rid);
          attach(rid, keeper);
          break;
        }
      }
    });
  }

  // 包含（抽出が明示した親子）の索引。引き取り・BFS の両方が使う。
  const containChildren = new Map();
  nodes.forEach((n) => {
    const c = n.data("container");
    if (c && c !== n.id() && ids.has(c)) {
      if (!containChildren.has(c)) containChildren.set(c, []);
      containChildren.get(c).push(n.id());
    }
  });

  // **新しい見出しは、直接繋がっている項目を一度だけ引き取る。**
  // 列挙の項目は見出しより先に地図に居ることが多い（会話で触れられて
  // concept として抽出済み）。所属の記憶だけに任せると、AI が「手法は
  // 3つあります」と見出しを立てても既存の項目は元のグループに残り、
  // 「3つの手法」の箱に新規の1項目しか入らない（実際に報告された）。
  // 見出しが**立ったその回に限り**、包含とエッジで直接繋がる行（根は
  // 除く）を記憶ごと引き取る。子孫は記憶で付いてくる。以後は普通の
  // 追記型に戻る（後からの線では渡り歩かない）。
  newRoots.forEach((rid) => {
    const kids = [];
    (containChildren.get(rid) || []).forEach((cid) => {
      if (!attached.has(cid)) kids.push(cid);
    });
    cy.getElementById(rid)
      .neighborhood("node")
      .forEach((n) => {
        const nid = n.id();
        if (ids.has(nid) && !attached.has(nid) && !kids.includes(nid)) kids.push(nid);
      });
    bySeen(kids).forEach((cid) => {
      if (attached.has(cid)) return;
      // 既にこの見出しの行として覚えているものは復元に任せる（並びを守る）
      if (outlineParentMem.get(cid) === rid) return;
      attach(cid, rid);
    });
    // 帯（board_max の退避）に居る項目にも**記憶だけ**書いておく。見出しが
    // 立った瞬間に席を外していた項目は上の引き取りから漏れ、中心へ戻った
    // ときにエッジの BFS が別のグループへ吸ってしまう（「3つと言っているのに
    // 箱の中が2つ」と実際に報告された）。表示には加えない（中心に居ないため。
    // 戻ってきたとき restore() がこの記憶で見出しの下へ置く）。
    cy.nodes().forEach((n) => {
      const nid = n.id();
      if (nid === rid || ids.has(nid) || n.isParent() || n.data("outlineGhost")) return;
      if (n.data("container") === rid && outlineParentMem.get(nid) !== rid) {
        outlineParentMem.set(nid, rid);
        outlineAttachMem.set(nid, outlineAttachSeq++);
      }
    });
  });

  // 覚えている所属を復元する（親が付いてから子、なので固定点まで回す）。
  // 仮の大項目（OUTLINE_MISC_ID）の記憶はここでは使わない——本物の
  // グループへ繋がっていれば、後段の BFS が一度だけ引き取る（misc からの
  // 引っ越しだけを許す一方向の移動）。親が graph から消えた子だけが
  // 記憶を失い、BFS で繋ぎ直される（マインドマップと同じ流儀）。
  const restore = () => {
    for (let moved = true; moved; ) {
      moved = false;
      ids.forEach((id) => {
        if (attached.has(id)) return;
        const p = outlineParentMem.get(id);
        if (p !== undefined && p !== OUTLINE_MISC_ID && attached.has(p)) {
          attached.add(id);
          parentOf.set(id, p);
          moved = true;
        }
      });
    }
  };
  restore();

  // 記憶の無いノードは、まず包含（graph が明示した親）で繋ぐ。エッジの
  // BFS に任せると、複数の相手と線を持つノードが「seen 順で先に来る別の
  // グループ」へ吸われる（帯から戻った項目が見出しではなく古い箱に
  // 入っていた——「3つと言っているのに2つ」の一因）。
  const restoreContain = () => {
    for (let moved = true; moved; ) {
      moved = false;
      ids.forEach((id) => {
        if (attached.has(id) || outlineParentMem.has(id)) return;
        const c = cy.getElementById(id).data("container");
        if (c && c !== id && attached.has(c)) {
          attach(id, c);
          moved = true;
        }
      });
    }
  };
  restoreContain();

  // 記憶に無い（新しい）ノードを拾う。包含を最優先、次にエッジの隣接。
  const bfs = (seeds) => {
    const queue = [...seeds];
    while (queue.length) {
      const pid = queue.shift();
      const kids = [];
      (containChildren.get(pid) || []).forEach((cid) => {
        if (!attached.has(cid)) kids.push(cid);
      });
      cy.getElementById(pid)
        .neighborhood("node")
        .forEach((n) => {
          const nid = n.id();
          if (ids.has(nid) && !attached.has(nid) && !kids.includes(nid)) kids.push(nid);
        });
      bySeen(kids).forEach((cid) => {
        if (attached.has(cid)) return;
        attach(cid, pid);
        queue.push(cid);
      });
    }
  };
  bfs(bySeen([...attached]));
  restore();   // 引っ越しで親が付いたことで、覚えていた子孫も戻せるようになった

  // どの見出しからも辿れなかった概念は、仮の大項目「現状の論点」にまとめる。
  // 塊は塊のまま（代表を中項目にして、その先は小項目として下に付く）。
  // 孤児（どの見出しからも辿れない概念）は、すぐには仮の大項目に出さない。
  // 概念は多くの場合ノードが先に抽出され、繋がり（エッジ）は数秒〜1回後の
  // 抽出で届く。すぐ仮の箱に出すと、繋がりが届いた瞬間に本来の箱へ
  // **引っ越す**——この箱またぎのラベル移動が視覚の注意を奪う（実際に
  // 報告された）。猶予の間は**非表示のまま待ち**、繋がりが届けば最初から
  // 正しい箱の中に現れる。猶予が切れた本当の孤児だけが仮の箱に出る。
  const misc = [];
  const held = new Set();
  for (;;) {
    const rest = bySeen([...ids].filter((id) => !attached.has(id) && !held.has(id)));
    let head = null;
    const now = Date.now();
    for (const id of rest) {
      // 保留できるのは**まだ一度も画面に出ていない**（出現待ちのままの）
      // 新しいノードだけ。すでに見えている行（親の削除で孤児に戻った等）を
      // 隠すと「消えた」という別の不連続になる。
      const node = cy.getElementById(id);
      if (node.nonempty() && node.hasClass("entering")) {
        if (!outlineOrphanSince.has(id)) outlineOrphanSince.set(id, now);
        if (now - outlineOrphanSince.get(id) < OUTLINE_ORPHAN_GRACE_MS) {
          held.add(id);
          continue;
        }
      }
      head = id;
      break;
    }
    if (head === null) break;
    attached.add(head);
    parentOf.set(head, OUTLINE_MISC_ID);
    outlineParentMem.set(head, OUTLINE_MISC_ID);
    if (!outlineAttachMem.has(head)) outlineAttachMem.set(head, outlineAttachSeq++);
    misc.push(head);
    restore();   // 覚えている塊の中身は元の並びのまま戻す
    bfs([head]);   // 塊の仲間（保留中の若い孤児も含む）はここで一緒に付く
  }
  if (misc.length) roots.push(OUTLINE_MISC_ID);
  // 付けられた・消えたものは保留から外す（付いた行は次から普通の追記型）。
  [...held].forEach((id) => {
    if (attached.has(id)) held.delete(id);
  });
  attached.forEach((id) => outlineOrphanSince.delete(id));

  const childrenOf = new Map();
  parentOf.forEach((p, c) => {
    if (!childrenOf.has(p)) childrenOf.set(p, []);
    childrenOf.get(p).push(c);
  });
  // 行の並びは「そのグループへ付いた順」（＝実質は初出順の追記。
  // 引っ越してきた行だけが末尾に付く）。ただし**箇条書きの宣言順
  // （pointOrder）を持つ行はそれを最優先**——既存ノードが項目に再利用されると
  // 付いた順は宣言とずれ、口頭の列挙・表（show_table）と並びが食い違う
  // （「表と順序が一致しないと混乱する」と実際に報告された）。
  const attachOrder = (id) =>
    outlineAttachMem.has(id) ? outlineAttachMem.get(id) : seenOrder(id);
  const rowRank = (id) => {
    const declared = cy.getElementById(id).data("pointOrder");
    return typeof declared === "number" ? declared : 1e9 + attachOrder(id);
  };
  childrenOf.forEach((list) => list.sort((a, b) => rowRank(a) - rowRank(b)));

  return { roots, parentOf, childrenOf, misc, held };
}

/* 仮の大項目「現状の論点」を用意する（不要なら片付ける）。
 * graph には無い画面だけのノードなので、カーソルの的にしない（events: no）。 */
function syncOutlineGhost(forest) {
  const ghost = cy.getElementById(OUTLINE_MISC_ID);
  if (!forest.misc.length) {
    if (ghost.nonempty()) ghost.remove();   // 繋がる仮の枝も一緒に消える
    return;
  }
  const label = t("現状の論点", "Current points");
  if (ghost.empty()) {
    cy.add({
      group: "nodes",
      data: {
        id: OUTLINE_MISC_ID,
        label,
        display: displayLabel(label),
        displayWide: displayLabel(label, MINDMAP_WRAP_AT, 2),
        displayTitle: displayLabel(label, OUTLINE_TITLE_WRAP_AT, 2),
        type: "subtopic",
        importance: 0.55,
        summary: "",
        outlineGhost: 1,
      },
    });
    cy.getElementById(OUTLINE_MISC_ID).style({ events: "no" });
  } else {
    // 言語が切り替わったら名前も切り替える。
    ghost.data({ label, display: displayLabel(label),
                 displayWide: displayLabel(label, MINDMAP_WRAP_AT, 2),
                 displayTitle: displayLabel(label, OUTLINE_TITLE_WRAP_AT, 2) });
  }
  // 仮の枝は張らない（このモードは線を描かない。所属は字下げが語る）。
  // 以前張っていた名残が残っていれば片付けるだけ。仮の枝が無くても
  // 中身の項目が帯へ落ちないのは、updateTiers が箇条書きモードでは
  // 「孤立した生存者」の検査を飛ばすため。
  cy.edges("[?outlineGhostEdge]").remove();
}

/* 箇条書きモードを離れるときの片付け。残すと、通常表示に戻したのに
 * 箱のまま・仮の大項目が居座る、という壊れ方をする。 */
function clearOutlineDecorations() {
  // 引退中・ドック行きの行は graph にもう無い。箇条書きを離れたら消す
  // （他のモードに骨だけ残さない）。
  outlineRetiredAt.forEach((at, id) => {
    const n = cy.getElementById(id);
    if (n.nonempty()) n.remove();
  });
  outlineRetiredAt.clear();
  const ghost = cy.getElementById(OUTLINE_MISC_ID);
  if (ghost.nonempty()) ghost.remove();
  const ghostEdges = cy.edges("[?outlineGhostEdge]");
  if (ghostEdges.length) ghostEdges.remove();
  const boxes = cy.nodes("[?outlineBox]");
  if (boxes.length) boxes.remove();   // モード切り替えは即時でよい（全体が変わる）
  cy.edges().removeClass("outline-link outline-hidden");
  cy.nodes().removeClass("outline outline-root");
  outlineReset();   // 席の記憶はモードの外では意味を持たない
}

/* 配置。大項目ごとに深さ優先で行を並べ、列が長くなったら右隣の列へ折り返す。 */
function runOutlineLayout(token, force = false) {
  clearTreeDecorations();   // マインドマップ系の名残（箱・仮想の枝）を落とす
  // 明示的な組み直し（表示の切り替え・スナップショット）のときだけ、
  // 席の記憶を捨てて最初から組む。普段の更新では捨てない（追記型）。
  if (force) outlineReset();
  const forest = buildOutlineForest();
  if (!forest) return;
  syncOutlineGhost(forest);

  // 保留中の孤児（若い・まだ繋がりが無い）はまだ席が無い。出現待ち
  // （entering）のまま待たせる（保留対象は entering のノードだけなので、
  // ここでは reveal に拾われないよう印を付けるだけ。繋がりが届いて席が
  // 決まったら、layoutstop の revealEntering で正しい箱の中に現れる）。
  cy.nodes().forEach((n) => n.removeScratch("noemaHeldRow"));
  forest.held.forEach((id) => {
    const node = cy.getElementById(id);
    if (node.nonempty()) node.scratch("noemaHeldRow", 1);
  });

  // 席の主が graph から消えたら（削除・仮の大項目の解散）、席も返す。
  // 全ノードが常に中心に居るいま（updateTiers の板書分岐）、席の主が
  // 消える＝もう戻らない、なので空席を取っておく意味が無い。残すと
  // 「箱と箱の間が空いたまま」の穴になる（実際に報告された）。返すと
  // 下のグループが一段上がる——実際の削除のときだけの一度きりの移動として
  // 許容する（「削除だけでは組み直さない」の例外）。
  outlineColumns = outlineColumns
    .map((col) => col.filter(
      (id) => id !== OUTLINE_MISC_ID && cy.getElementById(id).nonempty()
    ))
    .filter((col) => col.length > 0);
  [...outlineSlots.keys()].forEach((id) => {
    if (cy.getElementById(id).empty()) outlineSlots.delete(id);
  });

  // このモードでは線を**一切描かない**。字下げしたグループの並びが構造
  // そのもので、行と行を結ぶ線は情報を足さずに画面を汚すだけ（「リンクで
  // 繋がず、箇条書きのグループとして表示するだけでよい」という指定。
  // 列をまたぐ親子に taxi 線が画面を横断する問題も一緒に消える）。
  // エッジは木の**導出**（グループ分け）にだけ使う。
  cy.edges().forEach((edge) => {
    edge.removeClass("outline-link");
    edge.addClass("outline-hidden");
  });

  const rootSet = new Set(forest.roots);
  cy.nodes().forEach((n) => {
    if (n.data("outlineBox")) return;   // グループ枠は行のスタイルにしない
    n.addClass("outline");
    n.toggleClass("outline-root", rootSet.has(n.id()));
    // 数値 → "label" の転移で箱が固まるのを避ける（.mindmap と同じ理由）。
    n.style({ width: "label", height: "label" });
  });

  // 行の高さ・字下げは**ラベル込みの実寸**から決める。width()/height() は
  // 箱の内寸しか返さず、ラベルがはみ出す描き方（検証ハーネスや、スタイルが
  // まだ効いていない直後）では行が重なる（実データ検証で検出）。
  // overlay（言及リング・注視の光）は**含めない**。含めると、リングが
  // 点くたびに行の高さが変わって並び全体が上下に揺れる。
  const sizeOf = (id) => {
    const n = cy.getElementById(id);
    if (n.empty()) return { w: 120, h: 26 };
    const bb = n.boundingBox({ includeLabels: true, includeOverlays: false });
    return { w: bb.w || 120, h: bb.h || 26 };
  };

  // 1) 各グループ（大項目1つぶん）の内部を相対座標で組む。
  //    行を深さ優先（＝箇条書きの読み順）で縦に積み、字下げで深さを示す。
  //    行の大きさは**予約サイズ**（実寸を粗く量子化し、育つだけ）を使う。
  //    実寸をそのまま使うと、重要度で文字が数px育つたびに全行が計算し直され、
  //    画面のどこかが常にアニメーションしている状態になる（「常に何かが
  //    変化していて読みづらい」と実際に指摘された）。
  const rowSize = (id) => {
    const m = sizeOf(id);
    const held = outlineRowSizes.get(id) || { w: 0, h: 0 };
    const grown = {
      w: Math.max(held.w, Math.ceil(m.w / 24) * 24),
      h: Math.max(held.h, Math.ceil(m.h / 8) * 8),
    };
    outlineRowSizes.set(id, grown);
    return grown;
  };
  outlinePullBudget = 1;   // 左詰めは1回のレイアウトで1列だけ（宣言部を参照）

  const groups = forest.roots.map((rootId) => {
    const rows = [];
    const staged = [];
    // 既に表示中の箱に**新しく**加わる行は、すぐ中へ挿さずに箱の外で待つ
    // （挿すと箱が伸びて下の箱まで動く）。新しい箱は丸ごと現れるので対象外。
    const boxExisted = outlineSlots.has(rootId);
    const collect = (id) => {   // 待つ行は子孫ごと外に置く（親なしの行を作らない）
      staged.push(id);
      (forest.childrenOf.get(id) || []).forEach(collect);
    };
    const walk = (id, depth) => {
      if (
        id !== rootId && boxExisted && !outlineRowSeen.has(id) &&
        !settlePass &&
        (outlineStageForce || document.visibilityState === "visible")
      ) {
        const at = outlineStagedAt.get(id) || 0;
        if (!at) {
          outlineStagedAt.set(id, Date.now());
          collect(id);
          return;
        }
        if (Date.now() - at < OUTLINE_STAGE_MS) {
          collect(id);
          return;
        }
        outlineStagedAt.delete(id);   // 待ち明け。ここから箱に収まる
      }
      outlineRowSeen.add(id);
      rows.push({ id, depth });
      (forest.childrenOf.get(id) || []).forEach((cid) => walk(cid, depth + 1));
    };
    walk(rootId, 0);
    // 枠の要否は**見えている行**で数える。出現待ち（entering）の行まで
    // 数えると、中身がまだ1つも見えていないのに枠だけが立つ
    // （「空白のボックス」として実際に報告された）。
    const shownCount = rows.filter(
      (r) => !cy.getElementById(r.id).hasClass("entering")).length;

    const rel = new Map();
    let colX = 0;    // グループ内部の列の左端（下記の折り返しで進む）
    let colW = 0;    // いまの内部列の幅
    let y = 0;
    let width = 0;
    let height = 0;
    rows.forEach((row) => {
      const { w, h } = rowSize(row.id);
      // 1つのグループが際限なく縦に伸びない。1列の高さが
      // OUTLINE_GROUP_WRAP を超えたら、**同じ枠の中で**右隣の内部列へ
      // 折り返す（新聞の段組。実データ検証で、22行のグループが高さ1200の
      // 縦一列になり縮尺が落ちた）。行の並びは変わらず追記型のまま——
      // 折り返し位置は行の予約サイズだけで決まるので、行が増えない限り
      // 1px も動かない。
      if (y > 0 && y + h > OUTLINE_GROUP_WRAP) {
        colX += colW + OUTLINE_INDENT;
        colW = 0;
        y = 0;
      }
      const left = colX + row.depth * OUTLINE_INDENT;
      if (row.id === rootId && row.depth === 0) {
        // 見出しは箱のタイトルなので、枠の左上へ寄せる（余白は
        // OUTLINE_TITLE_PAD だけ）。続く行はそのぶん上に詰める。
        const tuck = OUTLINE_BOX_PAD - OUTLINE_TITLE_PAD;
        rel.set(row.id, { x: left + w / 2 - tuck, y: y + h / 2 - tuck });
        colW = Math.max(colW, w - tuck);
        width = Math.max(width, left + w - tuck);
        y += Math.max(OUTLINE_ROW, h + OUTLINE_ROW_GAP) - tuck;
        height = Math.max(height, y);
        return;
      }
      rel.set(row.id, { x: left + w / 2, y: y + h / 2 });
      colW = Math.max(colW, row.depth * OUTLINE_INDENT + w);
      width = Math.max(width, left + w);
      y += Math.max(OUTLINE_ROW, h + OUTLINE_ROW_GAP);
      height = Math.max(height, y);
    });
    return { rootId, rel, rowCount: rows.length, shownCount, staged,
             needW: width + OUTLINE_BOX_PAD * 2, needH: height + OUTLINE_BOX_PAD * 2 };
  });

  // 2) グループの席は**追記型**。予約サイズ（育つだけ・粗い刻み）を確保し、
  //    新しいグループだけ列に割り付ける。一度決めた列・並び順は動かさない
  //    ——毎回詰め直すと、どこかのグループが1行育つだけで全体が組み替わる
  //    （「全体がアニメーションで変化して追いづらい」と実際に指摘された）。
  //    新しいグループを最後の列の下に足すか・右に新しい列を始めるかは、
  //    **全体の縦横比が画面に近づく方**を選ぶ（packComponents と同じ流儀。
  //    縦一列に固定すると細長くなって縮尺が落ちる）。決めたら動かさない。
  groups.forEach((g) => {
    const held = outlineSlots.get(g.rootId) || { w: 0, h: 0 };
    // 予約は原則「育つだけ」（文字の微増で行送りが揺れない）。ただし予約が
    // 1刻みを超えて過大になったら実寸まで縮める——縮めないと消えた行の
    // ぶんが箱の下の空白として残り続ける（「明らかに無駄な隙間」と実際に
    // 報告された）。縮小は行の削除に伴う一度きりで、1刻み以内の揺れは
    // 従来どおり吸収する（行送りのばたつき防止）。
    const wantW = Math.ceil(g.needW / OUTLINE_SLOT_STEP_W) * OUTLINE_SLOT_STEP_W;
    const wantH = Math.ceil(g.needH / OUTLINE_SLOT_STEP_H) * OUTLINE_SLOT_STEP_H;
    outlineSlots.set(g.rootId, {
      w: held.w > wantW + OUTLINE_SLOT_STEP_W ? wantW : Math.max(held.w, wantW),
      h: held.h > wantH + OUTLINE_SLOT_STEP_H ? wantH : Math.max(held.h, wantH),
    });
  });

  const vw = (typeof cy.width === "function" ? cy.width() : 0) || 0;
  const vh = (typeof cy.height === "function" ? cy.height() : 0) || 0;
  const aspect = vw > 200 && vh > 200 ? vw / vh : 1.6;
  const dev = (w, h) => Math.abs(Math.log((w / Math.max(1, h)) / aspect));
  const slotOf = (id) => outlineSlots.get(id) || { w: OUTLINE_SLOT_STEP_W, h: OUTLINE_SLOT_STEP_H };
  // 列の幾何。消えたグループ（tombstone）も席を保つので、残ったグループが
  // 詰め直されて動くことはない（空白は次の再構築まで残る）。
  const present = new Set(groups.map((g) => g.rootId));
  const colMetrics = () => {
    // 列の x は**固定**（outlineColX）。幅の集計から毎回積み直すと、左の列の
    // 箱が育った瞬間に右の列が横へずれ、同時に列の中では縦の移動が起きる
    // ——「複数の箱が別方向に動く」見づらさの主因だった。新しい列はいまの
    // 右端に置き、以後は動かさない。右へ押すのは左の列が本当に重なった
    // ときだけ（一度きりの一方向の移動として許容する）。
    let cursor = 0;
    let boundW = 0;
    let boundH = 0;
    const cols = outlineColumns.map((ids, index) => {
      // 幅と高さは**いま表示中**のグループだけで数える。帯（board_max）へ
      // 退避中のグループの席を幅つきで残すと、見えない席のぶんだけ箱と箱が
      // 離れたままになる（実際に報告された）。所属（どの列か）の記憶は
      // 残すので、戻ってきたときは同じ列に付く。
      const live = ids.filter((id) => present.has(id));
      if (!live.length) {
        return { x: cursor, w: 0, h: 0 };   // 空の列は場所を取らない
      }
      const w = live.reduce((m, id) => Math.max(m, slotOf(id).w), OUTLINE_SLOT_STEP_W);
      const h = live.reduce((s, id) => s + slotOf(id).h + OUTLINE_GROUP_GAP, 0);
      if (outlineColX[index] === undefined) outlineColX[index] = cursor;
      else if (outlineColX[index] < cursor) outlineColX[index] = cursor;
      else if (outlineColX[index] > cursor + OUTLINE_GROUP_GAP) {
        // 左側の列が消えて大きな空きができた。左へ詰める（空きを残すより
        // 害が小さい——「箱が離れたまま」対策）。ただし**1レイアウトに
        // つき1列だけ**。複数列が同時に左へ動くと、行の縦の伸びと重なって
        // 「複数の要素が別方向に動く」混乱になる（motion score の
        // divergent が示した）。残りは次の更新（5秒後）が順に詰める。
        if (outlinePullBudget > 0) {
          outlinePullBudget -= 1;
          outlineColX[index] = cursor;
        }
      }
      const col = { x: outlineColX[index], w, h };
      cursor = col.x + w + OUTLINE_GROUP_GAP;
      boundW = Math.max(boundW, col.x + w);
      boundH = Math.max(boundH, h);
      return col;
    });
    return { cols, boundW, boundH };
  };
  // 割り付けはグループが小さいうちに行うため、その後の成長で全体が極端な
  // 縦長・横長になることがある（列は動かさない約束の代償）。形が画面比から
  // 3倍以上外れたときだけ、列の割り付けを捨てて組み直す（線状つぶれの
  // 検査と同じ流儀の一度きりの修復。頻発しないよう閾値は極端な形に限る）。
  if (outlineColumns.length) {
    const { boundW, boundH } = colMetrics();
    const ratio = boundW / Math.max(1, boundH) / aspect;
    if (ratio < 1 / 3 || ratio > 3) {
      outlineColumns = [];
      outlineColX = [];
    }
  }
  const assigned = new Set(outlineColumns.flat());
  groups.forEach((g) => {
    if (g.rootId === OUTLINE_MISC_ID) return;   // 仮の大項目は専用の位置（下記）
    if (assigned.has(g.rootId)) return;
    const s = slotOf(g.rootId);
    if (!outlineColumns.length) {
      outlineColumns.push([g.rootId]);
    } else {
      const { cols, boundW, boundH } = colMetrics();
      const last = cols[cols.length - 1];
      const stay = dev(Math.max(boundW, last.x + Math.max(last.w, s.w)),
                       Math.max(boundH, last.h + s.h));
      const wrap = dev(boundW + OUTLINE_GROUP_GAP + s.w, Math.max(boundH, s.h));
      // 縦横比の比較だけだと縦に積む側へ偏る——割り付けはグループが
      // **まだ小さい生まれた瞬間**に行うため「下に足す」が安く見え、
      // その後グループが育って縦に伸びる（「縦に並ぶ傾向が強い」と実際に
      // 指摘された）。育つぶんを見込んで、新しい列（横）を優遇する。
      // 加えて、いまの列が段組の折り返し高さに近いなら横へ。
      // ただし**すでに画面比より横長**なら優遇を切り、素の比較に戻す
      // （優遇しっぱなしだと列が増え続けて横に潰れる。実データ検証で調整）。
      const alreadyWide = boundW > Math.max(1, boundH) * aspect;
      const wrapNow = alreadyWide
        ? wrap < stay
        : wrap < stay * OUTLINE_WRAP_BIAS || last.h >= OUTLINE_GROUP_WRAP * 0.9;
      if (wrapNow) outlineColumns.push([g.rootId]);
      else outlineColumns[outlineColumns.length - 1].push(g.rootId);
    }
    assigned.add(g.rootId);
  });

  // 席 → 絶対座標。枠の幅は列の幅に揃える（列の見た目が揃い、幅が変わるのは
  // 列単位の稀な瞬間だけになる）。枠の高さは中身にフィットし、席の予約の
  // 中で下へ育つ（下のグループは予約の刻みを越えるまで動かない）。
  const { cols } = colMetrics();
  const originOf = new Map();
  outlineColumns.forEach((ids, ci) => {
    let y = 0;
    ids.forEach((id) => {
      if (!present.has(id)) return;   // 帯へ退避中の席は場所を取らない
      originOf.set(id, { x: cols[ci].x, y, colW: cols[ci].w });
      y += slotOf(id).h + OUTLINE_GROUP_GAP;
    });
  });

  // 仮の大項目「現状の論点」は、通常の列に混ぜず**常に同じ場所**に置く:
  // 最初の列のすぐ左・最上段。位置は定数で、記憶に依存しない（以前は
  // 「そのときの最左列の左」を記憶する方式で、セッションの経過とともに
  // 位置が漂い「毎回探すことになる」と報告された）。幅が育つときは
  // 右端を固定して左へ伸びる（既存の列と重ならない）。
  if (present.has(OUTLINE_MISC_ID)) {
    const s = slotOf(OUTLINE_MISC_ID);
    originOf.set(OUTLINE_MISC_ID, {
      x: -OUTLINE_GROUP_GAP - s.w, y: 0, colW: s.w,
    });
  }

  const pos = new Map();
  groups.forEach((g) => {
    const o = originOf.get(g.rootId);
    if (!o) return;   // 念のため（席が無いグループは描かない）
    g.x = o.x;
    g.y = o.y;
    g.w = o.colW;
    g.h = g.needH;
    g.rel.forEach((p, id) => pos.set(id, {
      x: g.x + OUTLINE_BOX_PAD + p.x,
      y: g.y + OUTLINE_BOX_PAD + p.y,
    }));
  });

  // 箱の外で待つ行は箱の右肩に縦に並べる（「新しく出た論点は箱の外側に
  // 登場し、その後箱に収容する」という指定）。ただし**既存の表示を隠さない**
  // ——右肩が隣の箱に食い込むときは、空きが見つかるまで下へずらす
  // （「新しく登場するラベルが既存のラベルの上に置かれて下が見えなくなる」
  // と実際に報告された。抑制で動きが少ないぶん、重なりは長く残る）。
  {
    const occupied = groups
      .filter((g) => originOf.has(g.rootId))
      .map((g) => ({ x: g.x, y: g.y, w: g.w, h: g.h }));
    const hits = (r) => occupied.some((o) =>
      r.x < o.x + o.w && o.x < r.x + r.w && r.y < o.y + o.h && o.y < r.y + r.h);
    groups.forEach((g) => {
      if (!originOf.has(g.rootId)) return;
      let sy = g.y;
      (g.staged || []).forEach((id) => {
        const { w, h } = rowSize(id);
        const rect = { x: g.x + g.w + OUTLINE_INDENT, y: sy, w, h };
        for (let guard = 0; guard < 400 && hits(rect); guard += 1) rect.y += 8;
        pos.set(id, { x: rect.x + w / 2, y: rect.y + h / 2 });
        occupied.push({ ...rect });
        sy = rect.y + Math.max(OUTLINE_ROW, h + OUTLINE_ROW_GAP);
      });
    });
  }

  // 3) グループ枠（薄いラウンドレクト）を行の下に敷く。
  syncOutlineBoxes(groups, pos);

  // 外で待っている行があれば、待ち明けのころに収容の再配置を予約する
  // （次のパッチを待つと、会話が止まった場合に外に残り続ける）。
  if (outlineStagedAt.size && typeof scheduleLayout === "function") {
    clearTimeout(outlineStageTimer);
    outlineStageTimer = setTimeout(scheduleLayout, OUTLINE_STAGE_MS + 100);
  }

  applyPresetPositions(pos, token, force);
}

/* グループ枠の飾りノードを揃える。graph には無い画面だけの要素
 * （data.outlineBox。仮の大項目と同じ扱いで、updateTiers は帯へ落とさず、
 * 木の導出・重なりの検査からは外れる）。不連続を出さないための約束が3つ:
 * 位置は pos に載せて**行と同じ preset レイアウトで一緒に動かす**、
 * 大きさは数値バイパスで **transition が滑らかに追従**、新しい枠は
 * 出現待ち（entering）で**席が決まってからフェードで出す**。 */
function syncOutlineBoxes(groups, pos) {
  // 枠を描くのは**中身のあるグループだけ**（見出し＋1行以上）。見出しだけの
  // 空の箱は枠が画面を汚すだけ（実際に指摘された）。行そのものは同じ位置に
  // 出る——空のグループはラベルだけが独立で立ち、行が付けば枠が現れる。
  const boxed = groups.filter((g) =>
    (g.shownCount !== undefined ? g.shownCount : g.rowCount || 0) >= 2);
  const wanted = new Set(boxed.map((g) => OUTLINE_BOX_PREFIX + g.rootId));
  cy.nodes("[?outlineBox]").forEach((n) => {
    if (!wanted.has(n.id())) removeOutlineBox(n);
  });
  boxed.forEach((g) => {
    const id = OUTLINE_BOX_PREFIX + g.rootId;
    const centre = { x: g.x + g.w / 2, y: g.y + g.h / 2 };
    let box = cy.getElementById(id);
    if (box.empty()) {
      box = cy.add({
        group: "nodes",
        // outlineGhost も付ける（buildOutlineForest が木の材料にしないため）。
        data: { id, label: "", outlineBox: 1, outlineGhost: 1 },
        classes: "outline-box",
        position: centre,   // 新しい枠は最初から席に置く（動かして出さない）
      });
      markEntering(box);
    } else if (box.scratch("noemaBoxGone")) {
      // 消えかけ（フェードアウト中）の枠が戻ってきた。フェードだけ止めて
      // 使い直す（枠の位置アニメは殺さない——§8.2.1 の5番と同じ理由）。
      box.removeScratch("noemaBoxGone");
      const ani = box.scratch("noemaFade");
      if (ani) {
        ani.stop();
        box.removeScratch("noemaFade");
      }
      box.removeStyle("opacity");
    }
    box.style({ width: g.w, height: g.h });
    // 大項目（見出しノード）のピン状態を箱にも写す（破線の枠。
    // 箱のタップは見出しのピンをトグルするので、見た目も対にする）。
    const rootNode = cy.getElementById(g.rootId);
    box.data("pinned", rootNode.nonempty() && rootNode.data("pinned") ? 1 : 0);
    pos.set(id, centre);
  });
  // 点いている行の箱の輪郭も付け直す（枠は作り直されることがある）。
  syncBoxMentions();
}

/* グループ枠の片付け。突然消すと不連続なので、前面ではフェードで消す。
 * フェードは scratch（noemaFade）に持ち、位置アニメには触れない。 */
function removeOutlineBox(box) {
  box.scratch("noemaBoxGone", 1);
  if (document.visibilityState !== "visible") {
    box.remove();
    return;
  }
  const ani = box.animation({
    style: { opacity: 0 },
    duration: ENTER_MS,
    easing: "ease-out",
    complete: () => {
      if (box.inside() && box.scratch("noemaBoxGone")) box.remove();
    },
  });
  box.scratch("noemaFade", ani);
  ani.play();
  // 保険。背面に回るとアニメーションが完走しないまま止まる。
  setTimeout(() => {
    if (box.inside() && box.scratch("noemaBoxGone")) box.remove();
  }, ENTER_MS + 600);
}

/* 空のグループ枠の掃除（5秒ごとの見張りから）。行の削除・ドック・退避は
 * レイアウトの外でも起きるが、枠の作り直しは syncOutlineBoxes（レイアウト
 * 内）だけなので、沈黙ゲートや保留でレイアウトが走らない間、空の枠が
 * 残り続ける（「空のままのボックスがある」と実際に報告された）。見えて
 * いる中身（見出し＋行）が2つ未満になった枠は、次のレイアウトを待たずに
 * フェードで消す。中身の判定は幾何（枠の矩形の中に中心がある可視ノード）
 * ——所属の記憶から数え直すと buildOutlineForest の再実行になり、追記型の
 * 記憶を横から動かしかねない。行は枠の中に置かれる構造なので、ここでは
 * 幾何で足りる。誤検知の防止: 出現待ち（entering。行もまだ隠れている）と
 * 消えかけ（noemaBoxGone）の枠は見ない。呼び元の見張りが
 * runningLayout / layoutScheduled 中を弾いているので、移動の途中も見ない。 */
function sweepEmptyOutlineBoxes() {
  let removed = 0;
  cy.nodes("[?outlineBox]").forEach((box) => {
    if (box.hasClass("entering") || box.scratch("noemaBoxGone")) return;
    const bb = box.boundingBox({ includeLabels: false, includeOverlays: false });
    let inside = 0;
    cy.nodes().forEach((n) => {
      if (n.data("outlineBox")) return;          // 枠どうしは数えない
      if (n.hasClass("entering")) return;        // まだ見えていない
      if (n.scratch("noemaDocked")) return;      // ドックへしまった行
      if (!n.visible()) return;                  // 帯へ退避中など
      const p = n.position();
      if (p.x >= bb.x1 && p.x <= bb.x2 && p.y >= bb.y1 && p.y <= bb.y2) inside += 1;
    });
    // syncOutlineBoxes の「見出し＋1行以上（≥2）で枠を描く」と同じ物差し。
    if (inside < 2) {
      removeOutlineBox(box);
      removed += 1;
    }
  });
  return removed;
}

/* 沈黙中でも1回だけ通す「詰め直し」レイアウト。ドック・空箱の掃除で
 * 席が空いたときに呼ぶ。素の scheduleLayout は沈黙ゲート
 * （layoutDeferred）に保留され、空白が次の発話まで残る。settle の
 * settlePass と同じ抜け道を使い、席の返却（CLAUDE.md §8.7.1 で
 * 「一度きりの移動として許容」とされている）だけを即時に流す。 */
function runCompactPass() {
  settlePass = true;
  try { runLayout(); } finally { settlePass = false; }
}

/* 追記型モード（マインドマップ・右へ展開・クラスタ）共通の適用部。
 * preset で位置を流し、視点だけを整える（force 系の後処理は通らない）。 */
function applyPresetPositions(pos, token, force) {
  const targets = centralElements().nodes().filter((n) => pos.has(n.id()));
  // 微小な移動（数px のにじり寄り）は**アニメーションせず先に置いてしまう**。
  // 小さな移動ほど時間をかけて動くと「常に何かが動いている」印象になり、
  // 注意を奪う（実際に報告された）。先に目的地へ置けば、後続の preset の
  // 補間は距離ゼロで、何も動いて見えない。目に立つ距離の移動だけが残る。
  const MICRO_MOVE_PX = 14;
  targets.forEach((n) => {
    const t = pos.get(n.id());
    const c = n.position();
    if (
      Math.abs(t.x - c.x) < MICRO_MOVE_PX &&
      Math.abs(t.y - c.y) < MICRO_MOVE_PX
    ) n.position({ x: t.x, y: t.y });
  });
  const layout = targets.layout({
    name: "preset",
    positions: (n) => pos.get(n.id()),
    // 背景タブではアニメーションが進まないので即時に適用する（§8.2 と同じ）。
    animate: document.visibilityState === "visible",
    // 箇条書きは短め: 長い補間はそれ自体が目を引く（ホワイトボードの流儀）。
    animationDuration: animMs(outlineMode() ? 320 : 500),
    animationEasing: "ease-out",
    fit: false,
  });
  runningLayout = layout;
  layout.one("layoutstop", () => {
    if (token !== layoutToken) return;
    runningLayout = null;
    updateZoomLimit();
    // 収まっているなら視点を動かさない（fitsComfortably）。表示の切り替え
    // など明示的な組み直し（force）のときだけ必ず合わせ直す。
    if (el("autofit").checked) mindmapFit(force);
    // ノードを動かさない（土地勘の維持）ぶん、育つと必ず端からはみ出す。
    // 自動フィットを切っていても、レイアウトのタイミングでは視点だけ
    // 合わせ直して収める（構成は固定のままズーム・パンで収めてよい）。
    // ただしユーザーが最近ズームしているなら、その視点を奪わない。
    else if (overflowNeedsViewportFix() || mapLost()) mindmapFit(true);
    // 席が決まった。ここで初めて新しいノードを出す。
    revealEntering();
  });
  layout.run();

  // 背景タブの保険（layoutstop が来なくても視点だけは合わせる）。
  setTimeout(() => {
    if (token !== layoutToken) return;
    // layoutstop が来ないままでもレイアウト中の印は下ろす（見張りを止めない）。
    runningLayout = null;
    if (el("autofit").checked) mindmapFit(force);
    else if (overflowNeedsViewportFix() || mapLost()) mindmapFit(true);
    revealEntering();   // layoutstop が来なくても出現待ちは必ず出す
  }, LAYOUT_SETTLE_MS);
}

/* マインドマップ用の視点合わせ。前面ではアニメーションでなめらかに寄せる。
 * ノードを動かさない設計のぶん、視点の即時ジャンプが「大幅に変わった」
 * ように見えていた（実際に指摘された）。背景タブではアニメーションが
 * 進まないので、従来どおり同期的に合わせる（§8.2 の原則）。 */
function mindmapFit(force = false) {
  if (document.visibilityState !== "visible") {
    fitView(force);
    return;
  }
  const eles = centralElements();
  if (eles.empty()) return;
  if (autofitSuspended()) return;   // ユーザーの視点操作の直後は控える
  if (!force && fitsComfortably(eles)) return;
  cy.stop();
  // fit をアニメーションさせてから倍率を戻すと、画面いっぱいまで広がった
  // 直後に MAX_FIT_ZOOM へ跳ね戻る（cy.fit が見るのは手動ズームの上限）。
  // 目標を先に決めて、そこへ一度で寄せる。
  const target = fitTarget(eles);
  if (!target) return;
  cy.animate(
    { zoom: target.zoom, pan: target.pan },
    { duration: animMs(380), easing: "ease-out" }
  );
}

/* ------------------------------------------------------------------ */
/* 中心 / 周辺の振り分け                                                 */
/* ------------------------------------------------------------------ */

/*
 * 会話が進むとノードは増え続けるが、地図として一度に読めるのは十数個までなので、
 * 「いま話している近傍」だけを中心のグラフに残し、残りは下の帯へ退避する。
 *
 * 中心に残す基準は重要度の順位ではなく、焦点からの距離にしてある。
 * 重要度だけで選ぶと、昔よく話した概念が居座って今の話が押し出される。
 * 焦点とその隣接だけを残せば、話が移るたびに地図もついて移る。
 */

/* 出したばかりのノードの居残り猶予。この時間内は updateTiers が帯へ落とさない。
 *
 * 言及のリング（5秒）が消えるとアンカーでなくなるため、置き場所へ動いて
 * 収まった数秒後の抽出で帯へ退避（display:none）され、「収まった、と思った
 * 瞬間に消える」不連続になっていた（実際に報告された）。出したなら
 * しばらく居させる。猶予が切れれば普通の基準に戻る。 */
const CENTRAL_HOLD_MS = 30000;

function recentlyEntered(node) {
  const at = node.scratch("noemaEnteredAt");
  return typeof at === "number" && Date.now() - at < CENTRAL_HOLD_MS;
}

function updateTiers() {
  const all = cy.nodes();
  if (all.empty()) {
    renderPeriphery([]);
    return false;
  }

  let central;
  if (mindmapEnabled()) {
    // 板書系（マインドマップ・右へ展開・クラスタ・箇条書き）では**帯を
    // 使わない**。これらは追記型の記憶で「一度置いたものは動かさない」を
    // 約束しているのに、ここで帯への出し入れをすると、言及リング（5秒）や
    // 焦点の移ろいに合わせて数十秒おきにノード・行が消えては現れ、それ
    // 自体が最大の不連続になる（「常に何かが動いていてちらちらする」
    // 「グループの枠だけが空のまま残る」「箱と箱の間が空いたまま」と実際に
    // 報告された——空の枠・膨らんだ予約席の正体は、行の一時退避だった）。
    // 全ノードを中心に置く。総量は graph 側の上限（MAX_NODES）が抑える。
    // 例外は「引退してドックへしまった行」（noemaDocked）——graph には
    // もう無く、帯（下のドック）に置き続ける。
    central = new Set(
      all.filter((n) => !n.scratch("noemaDocked")).map((n) => n.id())
    );

    // そのうえで**ソフト上限**（BOARD_MAX。「N 個以内程度でよい・多少の
    // オーバーは可」という指定）。厳密に N で切ると N 付近で出し入れが
    // 往復してちらつくので、BOARD_OVERFLOW(1.5) 倍まではあふれを許し、
    // 超えたときだけ N まで下ろす（ヒステリシス）。残すのは会話の現在地
    // （話題・ピン・注視・言及・焦点・出したばかり）と、触れられた新しさの
    // 順。下ろされたノードは帯に並び、言及・ピンで中心へ戻れる。
    const rows = all.filter((n) => !n.isParent()
      && !n.data("outlineBox") && !n.data("outlineGhost")
      && !n.scratch("noemaDocked"));
    if (BOARD_MAX > 0 && rows.length > BOARD_MAX * BOARD_OVERFLOW) {
      const keep = new Set();
      rows.forEach((n) => {
        if (n.data("type") === "topic" || n.data("pinned")
            || everTopic.has(n.id())   // 過去の話題は名前だけでも板に残す
            || countGroupHeld(n.id())  // 件数つき見出しの項目は数を守る
            || n.hasClass("focus") || n.hasClass("gazed")
            || n.hasClass("mention-user") || n.hasClass("mention-agent")
            || (!n.hasClass("peripheral") && recentlyEntered(n))) keep.add(n.id());
      });
      const ranked = rows.toArray().slice().sort((a, b) =>
        (b.data("last_rev") || 0) - (a.data("last_rev") || 0)
        || (b.data("importance") || 0) - (a.data("importance") || 0)
        || (a.id() < b.id() ? -1 : 1));
      for (const n of ranked) {
        if (keep.size >= BOARD_MAX) break;
        keep.add(n.id());
      }
      // 木・グループがばらけないように、残すノードの親系列も残す
      // （箇条書きは所属の記憶、マインドマップ系は親の記憶を辿る。親が
      // 抜けると子が別の根へ繋ぎ直され、席が動く）。ソフト上限なので
      // この分のあふれは許容する。
      const parentMem = outlineMode() ? outlineParentMem : mindmapParent;
      [...keep].forEach((id) => {
        let cur = id;
        for (let hop = 0; hop < 20; hop++) {
          const p = parentMem.get(cur);
          if (!p || keep.has(p) || cy.getElementById(p).empty()) break;
          keep.add(p);
          cur = p;
        }
      });
      central = keep;
    }
  } else {
  // 話題・焦点・いま言及されたもの・いま指しているものは必ず中心に残す。
  // ピン（[?pinned]）もアンカー。中心から帯へ退避されると「マークしたのに
  // 消えた」と見える（実際に報告された。グラフ側は保持していても、画面の
  // 中心に居続けなければマークの意味がない）。
  const anchors = cy.nodes('[type = "topic"], [?pinned], .focus, .mention-user, .mention-agent, .gazed');
  central = new Set(anchors.map((n) => n.id()));
  anchors.neighborhood().nodes().forEach((n) => central.add(n.id()));

  // 起動直後など焦点がまだ無いときは、重要度の上位で埋める。
  if (central.size === 0) {
    byImportance(all.toArray())
      .slice(0, CENTRAL_MAX)
      .forEach((n) => central.add(n.id()));
  }

  // 枠が余っていれば、焦点から2ホップ以内のものを重要度順で埋める。
  // 空けたままにすると、話の流れを支える文脈まで帯に落ちてしまう。
  if (central.size < CENTRAL_MAX) {
    const twoHop = anchors.closedNeighborhood().closedNeighborhood().nodes();
    for (const node of byImportance(twoHop.toArray()).concat(byImportance(all.toArray()))) {
      if (central.size >= CENTRAL_MAX) break;
      central.add(node.id());
    }
  }

  // 出したばかりのノードは落とさない（居残りの猶予。CENTRAL_HOLD_MS）。
  // 帯にいるものをここで蘇生はしない——猶予は「出したものを消さない」ため
  // だけにある。
  const held = new Set();
  all.forEach((node) => {
    if (node.hasClass("peripheral")) return;
    if (recentlyEntered(node)) {
      central.add(node.id());
      held.add(node.id());
    }
  });

  // 上限超過分は、アンカー以外から重要度の低い順に周辺へ落とす。
  if (central.size > CENTRAL_MAX) {
    const anchorIds = new Set(anchors.map((n) => n.id()));
    const droppable = byImportance(
      [...central].filter((id) => !anchorIds.has(id) && !held.has(id))
        .map((id) => cy.getElementById(id))
    ).reverse();
    for (const node of droppable) {
      if (central.size <= CENTRAL_MAX) break;
      central.delete(node.id());
    }
  }

  // **孤立した生存者は帯へ移す。** ピンや資料の「消えない」ノードが、
  // 繋がりを失ったまま地図に残ると、遠い位置に固定されて全体フィットの
  // 縮尺を際限なく下げる（実際に指摘された）。中心（地図）に居られるのは
  // 他の中心ノードと線で繋がっているものだけにし、孤立した生存者は
  // 画面下の帯に並べる（帯は地図のズーム・パンと独立。ピンの印も付く）。
  // 話題・注視・いま言及/焦点のもの・出したばかりのものは会話の現在地なので例外。
  [...central].forEach((id) => {
    const node = cy.getElementById(id);
    if (node.empty() || node.isParent()) return;
    if (node.data("type") === "topic") return;
    if (held.has(id)) return;
    if (node.hasClass("gazed") || node.hasClass("focus")
        || node.hasClass("mention-user") || node.hasClass("mention-agent")) return;
    const hasCentralLink = node.connectedEdges().connectedNodes().some(
      (peer) => peer.id() !== id && central.has(peer.id())
    );
    if (!hasCentralLink) central.delete(id);
  });
  }

  // 入れ子は親子まとめて扱う。
  //
  // 親を隠すと中の子も見えなくなり、逆に子だけ隠すと、その子は古い座標のまま
  // 枠の内側に残り続けて入れ子の枠を極端に引き伸ばす（実測で幅1688まで広がり、
  // 全体が縮尺の下限まで縮んで何も見えなくなった）。枠と中身は分けられない。
  [...central].forEach((id) => {
    const node = cy.getElementById(id);
    if (node.nonempty() && node.isChild()) central.add(node.parent().id());
  });
  [...central].forEach((id) => {
    const node = cy.getElementById(id);
    if (node.nonempty() && node.isParent()) {
      node.children().forEach((child) => central.add(child.id()));
    }
  });

  // 箇条書きモードの仮の大項目（「現状の論点」）は画面だけの存在で、
  // 帯へ落とすと中身の項目だけが根無しで残る。常に中心に置く。
  // グループ枠（outlineBox）も同じ扱い（帯にいる意味が無い）。
  const ghostId = cy.getElementById(OUTLINE_MISC_ID).nonempty() ? OUTLINE_MISC_ID : null;
  if (ghostId) central.add(ghostId);
  cy.nodes("[?outlineBox]").forEach((n) => central.add(n.id()));

  // ユーザーが右クリックで明示的にドックへしまったノード
  // （noemaDismissed）は、アンカー・言及・重要度でも中心へ戻さない。
  // 戻すのは下のドックのチップをクリックしたときだけ。板書系は
  // noemaDocked の除外で既に落ちるが、ネットワークモードのアンカー
  // 経路はここで塞ぐ。
  all.forEach((n) => {
    if (n.scratch("noemaDismissed")) central.delete(n.id());
    // ドックのチップから「マップに戻す」で呼び戻されたノードは、
    // アンカーでなくても CENTRAL_HOLD_MS のあいだ中心に招き入れる
    // （帯の蘇生を禁じる通常規則の、明示操作による例外）。
    const recall = n.scratch("noemaRecall");
    if (recall) {
      if (Date.now() - recall < CENTRAL_HOLD_MS) central.add(n.id());
      else n.removeScratch("noemaRecall");
    }
  });

  let changed = false;
  const peripheral = [];
  all.forEach((node) => {
    const isPeripheral = !central.has(node.id());
    const wasPeripheral = node.hasClass("peripheral");
    if (wasPeripheral !== isPeripheral) {
      changed = true;
      // 帯から中心へ戻ってきたノードは、隠れている間に座標が古くなっている。
      // 隣接の近くへ置き直してからレイアウトに渡す。**その場では出さない**:
      // 置き直し先は隣接の重心（＝たいてい既存ノードの上）なので、即座に
      // 表示すると「突然ノードが現れて既存のノードを隠す」不連続になる
      // （実際に報告された）。新しいノードと同じ「出現待ち」に入れ、
      // レイアウトが席を決めてからフェードで出す。線も一緒に待たせる
      // （見えないノードへ向かう線を先に出さない）。
      if (wasPeripheral) {
        node.position(seedPosition(node.id()));
        node.scratch("noemaEnteredAt", Date.now());
        markEntering(node);
        markEntering(node.connectedEdges());
      }
    }
    node.toggleClass("peripheral", isPeripheral);
    if (isPeripheral) peripheral.push(node);
  });

  // 帯の並びは左が優先: ピンされたもの → 新しく触れられた順 → 重要度。
  // 重要度だけの並びだと、マークした論点が帯の奥に埋もれて探せない
  // （実際にそう要望された）。
  renderPeriphery(
    peripheral.slice().sort(
      (a, b) =>
        (b.data("pinned") ? 1 : 0) - (a.data("pinned") ? 1 : 0) ||
        (b.data("last_rev") || 0) - (a.data("last_rev") || 0) ||
        b.data("importance") - a.data("importance")
    )
  );
  return changed;
}

/* 帯から中心へ戻ってきたノードの置き直し先。隠れている間に座標が古く
 * なっているので、繋がっている見えている相手の重心のそば（無ければ
 * 見えている塊の重心のそば）に置いてからレイアウトへ渡す。
 *
 * かつて存在した関数が過去の整理で**定義だけ消え、呼び出しが残って**いた。
 * 帯→中心の遷移があるパッチのたびに ReferenceError で handlePatch が
 * 途中で死に、レイアウトが二度と走らず「マインドマップがネットワーク状に
 * 崩れる」として現れた（実際に報告され、コンソールで特定した）。 */
function seedPosition(id) {
  const node = cy.getElementById(id);
  let base = node.nonempty()
    ? node.neighborhood("node").filter((n) => !n.hasClass("peripheral") && !n.isParent())
    : cy.collection();
  if (base.empty()) {
    base = centralElements().nodes().filter((n) => !n.isParent());
  }
  if (base.empty()) return { x: 0, y: 0 };
  const centre = { x: 0, y: 0 };
  base.forEach((n) => {
    const p = n.position();
    centre.x += p.x / base.length;
    centre.y += p.y / base.length;
  });
  // 真上に重ねない。少しずらして置けば、あとはレイアウトが引き取る。
  return { x: centre.x + 36, y: centre.y + 24 };
}

function byImportance(nodes) {
  return nodes.slice().sort((a, b) => b.data("importance") - a.data("importance"));
}

function renderPeriphery(nodes) {
  lastPeripheryNodes = nodes || [];
  const container = el("periphery-items");
  container.textContent = "";
  el("periphery-count").textContent = nodes.length + dockedDisplays.length;

  // しまった表示（図・表・図解・動画・ページ）のチップ。概念のチップより
  // 左に置く——「さっきの図」を探すとき、概念の列の中を探させない。
  dockedDisplays.forEach((entry) => {
    const chip = document.createElement("div");
    chip.className = "chip chip-display chip-dismissed";
    chip.title = `${entry.kind}「${entry.title}」` + t("（クリックで右の窓に戻す）", " (click to reopen)");
    const icon = document.createElement("span");
    icon.className = "chip-icon";
    icon.textContent = DISPLAY_ICON[entry.kind] || DISPLAY_ICON["図"];
    const label = document.createElement("span");
    label.className = "chip-label";
    label.textContent = entry.title || entry.kind;
    chip.append(icon, label);
    chip.addEventListener("click", () => restoreDisplay(entry));
    chip.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      showCtxMenu([
        { label: t("右の窓に戻す", "Reopen"), run: () => restoreDisplay(entry) },
        { label: t("ドックから消す", "Remove from the dock"), run: () => discardDockedDisplay(entry) },
      ], e.clientX, e.clientY);
    });
    container.appendChild(chip);
  });

  nodes.slice(0, PERIPHERY_MAX).forEach((node) => {
    const type = styleOf(node.data("type"));
    const chip = document.createElement("div");
    chip.className = "chip";
    // 帯にいるあいだに言及された概念も光らせる。次の振り分けで中心へ戻るが、
    // その一瞬に「下にあるこれの話だ」と分かるようにしておく。
    if (node.hasClass("mention-user")) chip.classList.add("mentioned-user");
    else if (node.hasClass("mention-agent")) chip.classList.add("mentioned-agent");
    // 孤立して帯へ退避したピン（マークした論点）。印を付けて、地図の破線
    // リングと同じ「消えないもの」だと分かるようにする。
    if (node.data("pinned")) chip.classList.add("chip-pinned");
    chip.title = `${node.data("label")}（${type.legend}）`;

    const dot = document.createElement("span");
    dot.className = "chip-dot";
    dot.style.background = type.color;
    // 重要度を明るさで示す。薄いものほど会話から遠ざかっている。
    dot.style.opacity = (0.35 + 0.65 * node.data("importance")).toFixed(2);

    const label = document.createElement("span");
    label.className = "chip-label";
    label.textContent = node.data("label");
    if (node.data("pinned")) label.textContent = "📌 " + node.data("label");

    chip.append(dot, label);
    // ユーザーが右クリックでしまったノードのチップは、クリックで板に戻す
    // （明示的にしまったものは、言及でも自動では戻らない——戻す口はここだけ）。
    if (node.scratch("noemaDismissed")) {
      chip.classList.add("chip-dismissed");
      chip.title += t("（クリックで板に戻す）", " (click to bring back)");
      chip.addEventListener("click", () => restoreFromDock(node));
    }
    // どのチップも右クリックで「マップに戻す」（引退でドックへ来たものや、
    // ネットワークモードで帯に下りたものも同じ口で戻せる）。
    chip.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      e.stopPropagation();
      showCtxMenu([{
        label: t("マップに戻す", "Return to the map"),
        run: () => restoreFromDock(node),
      }], e.clientX, e.clientY);
    });
    // 帯の概念も指せる。注視の検出は resolveHover（カーソル座標からの解決）
    // に一本化してある。要素ごとの mouseenter を併用すると、再描画やスクロールの
    // 瞬間に2つの経路が食い違い、指していないものが送られることがあった。
    container.appendChild(chip);
  });
  requestAnimationFrame(resolveHover);
}

el("references").addEventListener("mouseleave", () => {
  if (pendingReferences) {
    const queued = pendingReferences;
    pendingReferences = null;
    renderReferences(queued);
  }
});

/* ------------------------------------------------------------------ */
/* 字幕                                                                */
/* ------------------------------------------------------------------ */

/*
 * いまの要点。発話そのものではなく、抽出が捉えた論点を出す。
 *
 * 書き起こしをそのまま流すと、読むのに発話と同じ時間がかかって
 * 「一瞥して掴む」ことができない。抽出は2〜5秒遅れるが、
 * 要点なら遅れて出ても価値が落ちない。
 */
let pinnedPoints = [];
let lastKeyPoints = [];

function renderKeyPoints(points) {
  const list = el("caption-points");
  lastKeyPoints = points || [];
  // ピンの状態も署名に含める（ピンだけ変わったときも作り直すため）。
  const next = lastKeyPoints.join("\u0000") + "|" + pinnedPoints.join("\u0000");
  if (next === list.dataset.signature) return;   // 同じ内容で作り直さない
  list.dataset.signature = next;

  list.textContent = "";
  lastKeyPoints.forEach((point) => {
    const item = document.createElement("li");
    item.textContent = point;
    if (pinnedPoints.includes(point)) item.classList.add("pinned");
    // クリックでピンをトグル（「とくに重要な論点」として記憶される）。
    item.addEventListener("click", () => {
      if (experimentCondition !== "c3") return;
      if (!socket || socket.readyState !== WebSocket.OPEN) return;
      socket.send(JSON.stringify({
        type: "control",
        action: "toggle_pin",
        target: { kind: "key_point", text: point },
      }));
    });
    // 要点も指せる（検出は resolveHover に一本化。上の chips と同じ理由）
    list.appendChild(item);
  });
  // 作り直したので光は消える。点け直すかどうかはサーバ側が決め、
  // 同じ番号を指し続けてよければ patch の直後に key_point が届く。
  clearKeyPointFocus();
  requestAnimationFrame(resolveHover);
  refreshUserFocus();
}

/* いまの視点のままで、地図が余裕をもって画面に収まっているか。
 *
 * 収まっているなら視点は動かさない。「はみ出していないか」だけでなく
 * 「小さくなりすぎていないか」も見る。話が進んで概念が消え、枠が縮んだのに
 * 倍率が小さいままだと、地図が画面の真ん中で豆粒になる。 */
function fitsComfortably(eles) {
  const box = eles.renderedBoundingBox();
  const width = cy.width();
  const height = cy.height();
  const margin = 24;
  const inside =
    box.x1 > -margin && box.y1 > -margin &&
    box.x2 < width + margin && box.y2 < height + margin;
  if (!inside) return false;

  // 収まってはいるが、片側に寄り切っていないか。
  //
  // 「収まっているなら動かさない」の例外。下の余白判定は倍率しか見ないので、
  // 倍率が上限（MAX_FIT_ZOOM）に達していると、どこに寄っていても
  // 「快適」と答えてしまう。画面の大きさが変わったとき（図のドック・窓の
  // リサイズ）にこの形になり、地図が右へ寄ったまま二度と中央へ戻らない
  // ——実際に報告された。寄りが大きく、かつ動かす余地があるときだけ
  // 合わせ直す側に倒す（小さな偏りで動かすと、地図がじわじわ揺れる）。
  const offX = Math.abs((box.x1 + box.x2) / 2 - width / 2);
  const offY = Math.abs((box.y1 + box.y2) / 2 - height / 2);
  const roomX = (width - box.w) / 2;
  const roomY = (height - box.h) / 2;
  const leaning = (off, room) =>
    room > OFFCENTER_MIN_ROOM && off > OFFCENTER_MIN_PX &&
    off > room * OFFCENTER_ROOM_RATIO;
  if (leaning(offX, roomX) || leaning(offY, roomY)) return false;

  // 収まってはいるが、余白が広すぎないか（倍率を上げ直すべきか）。
  const slack = Math.min(width / Math.max(1, box.w), height / Math.max(1, box.h));
  return slack < REFIT_ZOOM_RATIO || cy.zoom() >= MAX_FIT_ZOOM;
}

/* ------------------------------------------------------------------ */
/* 図の表示                                                             */
/* ------------------------------------------------------------------ */

/* 資料から切り出した図を画面に大きく出す。
 *
 * AI が show_figure を呼んだとき（会話しながら「これです」と出す）と、
 * 参照カードを押したときの両方から呼ばれる。別タブに飛ばさないのは、
 * 会話の画面から離れると「同じものを見ている」状態が切れるため。 */
/* 右の窓の中身（図・図解・SVG・表）のホイールズーム。
 *
 * 初期サイズを大きくしても、細かい図は読めないことがある（実際に要望
 * された）。カーソルを中身の上に置いてホイールで拡大・縮小する。拡大は
 * transform ではなく**レイアウト上の幅**を変える（箱は overflow:auto なので
 * はみ出た分はスクロールして読める。transform だと card の overflow:hidden
 * に切られる）。資料のページ送り（docPaging）が有効なときは素のホイールは
 * めくりに使われているので、⌘/Ctrl＋ホイール（トラックパッドのピンチも
 * ctrlKey 付きの wheel で届く）だけがズームになる。 */
const FIGURE_ZOOM_MIN = 0.5;
const FIGURE_ZOOM_MAX = 4;
let figureZoom = 1;

function figureZoomTargets() {
  const targets = [];
  const image = el("figure-image");
  if (!image.hidden && image.getAttribute("src")) targets.push(["image", image]);
  const svg = el("figure-diagram").querySelector("svg");
  if (svg && !el("figure-diagram").hidden) targets.push(["diagram", svg]);
  const graphic = el("figure-graphic").querySelector("img");
  if (graphic && !el("figure-graphic").hidden) targets.push(["graphic", graphic]);
  const table = el("figure-table").querySelector("table");
  if (table && !el("figure-table").hidden) targets.push(["table", table]);
  return targets;
}

function applyFigureZoom() {
  for (const [kind, node] of figureZoomTargets()) {
    if (kind === "table") {
      node.style.fontSize = figureZoom === 1 ? "" : `${Math.round(18 * figureZoom)}px`;
      continue;
    }
    // 基準幅は「ズーム 1 のときの実寸」。最初に拡大する瞬間に測って覚える。
    if (!node.dataset.baseWidth) {
      const rect = node.getBoundingClientRect();
      if (!rect.width) continue;
      node.dataset.baseWidth = String(rect.width);
    }
    const base = Number(node.dataset.baseWidth);
    if (kind === "image") el("figure-stage").classList.toggle("zoomed", figureZoom !== 1);
    if (figureZoom === 1) {
      node.style.width = kind === "diagram" ? `${Math.round(base)}px` : "";
      if (kind === "graphic") node.style.width = "";
      node.style.height = kind === "diagram" ? "auto" : "";
      if (kind === "graphic") node.style.maxWidth = "";
    } else {
      node.style.width = `${Math.round(base * figureZoom)}px`;
      node.style.height = "auto";
      if (kind === "graphic") node.style.maxWidth = "none";
    }
  }
}

function resetFigureZoom() {
  figureZoom = 1;
  for (const id of ["figure-image"]) delete el(id).dataset.baseWidth;
  el("figure-image").style.width = "";
  el("figure-image").style.height = "";
  el("figure-stage")?.classList.remove("zoomed");
  const table = el("figure-table").querySelector("table");
  if (table) table.style.fontSize = "";
}

el("figure-card").addEventListener(
  "wheel",
  (event) => {
    const over = event.target.closest(
      "#figure-image, #figure-diagram, #figure-graphic, #figure-table"
    );
    if (!over) return;
    const modifier = event.ctrlKey || event.metaKey;
    // ページ送りが有効なら、素のホイールはめくり（下の handler が担う）
    if (docPaging && docPaging.pages > 1 && !modifier) return;
    event.preventDefault();
    const factor = Math.exp(-event.deltaY * (modifier ? 0.01 : 0.0015));
    const next = Math.min(FIGURE_ZOOM_MAX, Math.max(FIGURE_ZOOM_MIN, figureZoom * factor));
    if (Math.abs(next - figureZoom) < 0.001) return;
    figureZoom = next;
    applyFigureZoom();
  },
  { passive: false }
);

/* 図・動画の窓を右にドックし、グラフを左へ寄せる。 */
function dockFigure() {
  resetFigureZoom();   // 新しい中身は等倍から（前の図の拡大率を引き継がない）
  if (document.body.classList.contains("figure-docked")) return;
  document.body.classList.add("figure-docked");
  // canvas の幅が変わったことを cytoscape に知らせ、左半分に収め直す。
  setTimeout(() => { cy.resize(); refitAfterResize(); }, 280);
}

function undockFigure() {
  if (!document.body.classList.contains("figure-docked")) return;
  document.body.classList.remove("figure-docked");
  setTimeout(() => { cy.resize(); refitAfterResize(); }, 280);
}

/* 画面（canvas）の大きさが変わった後の合わせ直し。
 *
 * 幅が変わっても cytoscape は pan を保つので、地図は左右どちらかに寄ったまま
 * 残る（図をドックした・窓の大きさを変えた後に「右に寄ったまま戻らない」と
 * 報告された）。ユーザーが選んだ視点も、画面の大きさが変わった時点で前提を
 * 失っているので、猶予（autofitSuspended）を明示的に解いてから合わせ直す。
 * マインドマップ系はなめらかに寄せる（即時ジャンプは視覚的にうるさい）。 */
function refitAfterResize() {
  clearUserViewport();
  updateZoomLimit();
  if (mindmapEnabled()) mindmapFit(true);
  else fitView(true);
}

function sendViewing(value) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({ type: "control", action: "set_viewing", value }));
}

/* ------------------------------------------------------------------ */
/* 右の窓の表示（図・表・図解・動画・ページ）を下のドックへしまう          */
/* ------------------------------------------------------------------ */

/* ノード・箱と同じ流儀で、右の窓に出した表示もドック（下の帯）へしまえる。
 * 「いまの話に使っていないが、捨てたくはない」ものの置き場。しまい方は3つ:
 *   (1) 窓の ⇣ ボタン / 右クリック（ユーザーの明示操作）
 *   (2) サーバの close_display に stow が付いて届いたとき（開いたときの
 *       話題から議論が離れた自動判定・AI の close_display）
 *   (3) 別の表示で窓が置き換わったとき（前の表示を黙ってしまう）
 * 戻すのはチップのクリック（またはAI の reopen_display）。✕ と Esc は従来
 * どおり**捨てる**（ユーザーが「消して」と言ったものをチップに残さない）。
 * ドックの実体は表示の**作り直し手順**（reopen）で、DOM は保持しない——
 * 窓は1つなので、しまった表示は閉じ、戻すときに同じ引数で開き直す。 */
let currentDisplay = null;     // いま窓に出ているもの {kind, title, key, reopen}
const dockedDisplays = [];     // しまった表示（新しい順）
const DISPLAY_DOCK_MAX = 8;    // チップが帯を占領しない上限（古いものから落ちる）
const DISPLAY_ICON = {
  "図": "\u{1F5BC}", "図解": "\u{1F9E9}", diagram: "\u{1F9E9}",
  "表": "\u{1F4CA}", table: "\u{1F4CA}", "動画": "\u25B6", video: "\u25B6",
  "ページ": "\u{1F310}", page: "\u{1F310}",
};
let lastPeripheryNodes = [];   // renderPeriphery に最後に渡した帯のノード

function displayKey(kind, title) {
  return `${kind}|${(title || "").trim()}`;
}

function removeDockedDisplay(key) {
  const idx = dockedDisplays.findIndex((d) => d.key === key);
  if (idx >= 0) dockedDisplays.splice(idx, 1);
  return idx >= 0;
}

function pushDockedDisplay(entry) {
  removeDockedDisplay(entry.key);
  dockedDisplays.unshift(entry);
  if (dockedDisplays.length > DISPLAY_DOCK_MAX) dockedDisplays.length = DISPLAY_DOCK_MAX;
}

function sendDisplayDock(entry, restored, how) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "note_display_dock",
    value: {
      kind: entry.kind, title: entry.title, restored, how: how || "",
      docked: dockedDisplays.map((d) => ({ kind: d.kind, title: d.title })),
    },
  }));
}

/* 各 show* が窓を切り替えるたびに呼ぶ。reopen(overrides) は同じ表示を
 * 開き直す手順。窓に別の表示が出ていたら、それを黙ってドックへしまう
 * （置き換えで前の図が消えてしまわないように）。 */
function noteDisplay(kind, title, reopen) {
  const key = displayKey(kind, title);
  if (currentDisplay && currentDisplay.key !== key && !el("figure-view").hidden) {
    pushDockedDisplay(currentDisplay);
    sendDisplayDock(currentDisplay, false, "replaced");
  }
  removeDockedDisplay(key);   // 開いているものはドックに残さない
  currentDisplay = { kind, title: (title || "").trim(), key, reopen };
  renderPeriphery(lastPeripheryNodes);
}

/* いま窓に出ている表示をドックへしまう。how は記録用（user / auto / ai）。
 * 資料のページ送り中なら、いま開いているページから再開できるように写す。 */
function stowDisplay(how) {
  if (!currentDisplay || el("figure-view").hidden) return false;
  const entry = { ...currentDisplay };
  if (docPaging && !el("figure-image").hidden) {
    const paging = { ...docPaging };
    const src = el("figure-image").getAttribute("src") || "";
    const media = decodeURIComponent(src.replace(/^\/media\//, ""));
    const title = el("figure-title").textContent;
    const inner = entry.reopen;
    entry.reopen = () => { inner({ media, title }); setDocPaging(paging); };
  }
  pushDockedDisplay(entry);
  hideFigure();   // 動画の停止・ドック解除・set_viewing(null) まで片付く
  sendDisplayDock(entry, false, how || "user");
  renderPeriphery(lastPeripheryNodes);
  return true;
}

/* ドックのチップから窓へ戻す。 */
function restoreDisplay(entry) {
  removeDockedDisplay(entry.key);
  sendDisplayDock(entry, true, "user");
  entry.reopen({});
  renderPeriphery(lastPeripheryNodes);
}

/* チップをドックから捨てる（右クリックの「ドックから消す」）。 */
function discardDockedDisplay(entry) {
  removeDockedDisplay(entry.key);
  sendDisplayDock(entry, false, "discard");
  renderPeriphery(lastPeripheryNodes);
}

/* AI の reopen_display: 題で探して戻す（正規化した双方向の包含）。 */
function reopenDisplayByTitle(title) {
  const norm = (x) => (x || "").normalize("NFKC").toLowerCase().replace(/[\s\u3000・、。,.「」『』"']/g, "");
  const want = norm(title);
  let hit = null;
  if (want) {
    hit = dockedDisplays.find((d) => {
      const have = norm(d.title);
      return have && (have === want || have.includes(want) || want.includes(have));
    }) || null;
  }
  if (!hit && dockedDisplays.length === 1) hit = dockedDisplays[0];   // 1つなら「さっきの図」
  if (hit) restoreDisplay(hit);
  return Boolean(hit);
}

/* 資料プレビューのページ送り。カードから開いたときだけ有効になり、
 * クリック（左=前 / 右=次）とホイールでページをめくれる。ページ画像は
 * POST /docpage がその場で配信登録して返す（ローカル処理・AI は介在しない）。 */
let docPaging = null;   // {title, page, pages} または null
let docWheelAccum = 0;

let docPageHintUntil = 0;    // 開いた直後だけフルの案内文を出す期限
let docPageHintTimer = null;

function updateDocPageIndicator() {
  const box = el("figure-page");
  if (!box) return;
  if (!docPaging || docPaging.pages <= 1) {
    box.hidden = true;
    return;
  }
  const prefix = docPaging.kind === "figures" ? t("図 ", "Fig. ") : "";
  // 開いた直後の数秒はフルの案内、その後はコンパクトな ⇅ n / N に落とす
  // （めくれることに気付けない、という指摘への表示）。
  const hint = Date.now() < docPageHintUntil
    ? t("　マウススクロールでページめくり", "  scroll to turn pages")
    : "";
  box.textContent = `⇅ ${prefix}${docPaging.page} / ${docPaging.pages}${hint}`;
  box.title = t("マウススクロールでページ送り（下=次・上=前）",
                "Scroll to turn pages (down = next, up = prev)");
  box.hidden = false;
}

/* ページ送りを有効にする唯一の入口。案内文の点灯もここで揃える。 */
function setDocPaging(paging) {
  docPaging = paging;
  docPageHintUntil = Date.now() + 5000;
  clearTimeout(docPageHintTimer);
  docPageHintTimer = setTimeout(updateDocPageIndicator, 5200);
  updateDocPageIndicator();
}

function clearDocPaging() {
  docPaging = null;
  docWheelAccum = 0;
  updateDocPageIndicator();
}

async function fetchDocPage(title, page, kind = "", media = "") {
  const response = await fetch("/docpage", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, page, kind, media }),
  });
  return response.json();
}

async function turnDocPage(delta) {
  if (!docPaging) return;
  const next = Math.max(1, Math.min(docPaging.page + delta, docPaging.pages));
  if (next === docPaging.page) return;
  try {
    const result = await fetchDocPage(docPaging.title, next, docPaging.kind);
    if (!result.ok || !docPaging) return;
    docPaging.page = result.page;
    docPaging.pages = result.pages;
    el("figure-image").src = `/media/${encodeURIComponent(result.media)}`;
    // 図めくりでは、窓の題もその図の呼び名（Figure 2 など）に合わせる。
    if (docPaging.kind === "figures" && result.label) {
      el("figure-title").textContent = result.label;
    }
    updateDocPageIndicator();
  } catch (error) { /* ページ送りの失敗で他を巻き込まない */ }
}

async function armDocPaging(title) {
  try {
    const result = await fetchDocPage(title, 1);
    if (result.ok && result.pages > 1) {
      setDocPaging({ title, page: result.page, pages: result.pages });
    }
  } catch (error) {}
}

/* 図カード用: 同じ資料の図をめくる。media から開始位置を求めるので、
 * 3枚目の図のカードから開けば 図3/N から始まる。 */
async function armFigPaging(reference) {
  const title = reference.group || reference.title;
  if (!title) return;
  try {
    const result = await fetchDocPage(title, 1, "figures", reference.media || "");
    if (result.ok && result.pages > 1) {
      setDocPaging({ kind: "figures", title, page: result.page, pages: result.pages });
    }
  } catch (error) {}
}

function showFigure({ media, title, note, source, url, rid, origin }) {
  if (!media) return;
  clearDocPaging();   // 別の表示に切り替わった（カード側が後から arm し直す）
  setCallout({ rid, title, url, media });
  dockFigure();
  sendViewing({ kind: "図", title: title || "", origin: origin || "" });
  noteDisplay("図", title, (over) =>
    showFigure({ media, title, note, source, url, rid, ...(over || {}), origin: "user" }));
  // 動画・図解が開いたままなら消す（窓は常にどれか一方）。
  el("figure-frame").src = "";
  el("figure-frame").hidden = true;
  el("figure-fallback").hidden = true;
  hideDiagram();
  hideTable();
  hideGraphic();
  el("figure-image").hidden = false;
  el("figure-image").src = `/media/${encodeURIComponent(media)}`;
  el("figure-image").alt = title || "";
  // クリックで元（論文・ページ）を別タブに開く。無ければ画像そのものを原寸で。
  el("figure-image").dataset.href = url || `/media/${encodeURIComponent(media)}`;
  el("figure-image").title = url
    ? t("クリックでリンク先を開く", "Click to open the source")
    : t("クリックで原寸表示", "Click to open full size");
  el("figure-title").textContent = title || "";
  el("figure-note").textContent = note || "";
  setFigureSource(source, url);
  el("figure-view").hidden = false;
}

// 表示中の画像のクリック。資料のページ送りが有効な間は何もしない
// （めくりは**マウススクロール**が担う——行き来が直感的、という指定。
// クリックで別タブが開くのも紙面を読んでいる最中には邪魔）。ページ送りが
// 無いときは従来どおりリンク先（論文・元ページ）を別ウィンドウで開く。
el("figure-image").addEventListener("click", () => {
  if (docPaging && docPaging.pages > 1) return;
  const href = el("figure-image").dataset.href;
  if (href) window.open(href, "_blank", "noopener");
});

// ホイールでもページ送り。慣性スクロール（トラックパッド・Magic Mouse）は
// 1操作で数十イベントを吐くので、めくった直後はクールダウンを置いて
// **1操作=1枚**にする（数ページ飛ぶ、と実際に報告された）。
let docWheelLockUntil = 0;
el("figure-image").addEventListener(
  "wheel",
  (event) => {
    if (!docPaging || docPaging.pages <= 1) return;
    if (event.ctrlKey || event.metaKey) return;   // ⌘/Ctrl＋ホイールはズーム
    event.preventDefault();
    const now = Date.now();
    if (now < docWheelLockUntil) {
      docWheelAccum = 0;   // クールダウン中の慣性の余韻は捨てる
      return;
    }
    docWheelAccum += event.deltaY;
    if (Math.abs(docWheelAccum) < 60) return;
    turnDocPage(docWheelAccum > 0 ? 1 : -1);
    docWheelAccum = 0;
    docWheelLockUntil = now + 450;
  },
  { passive: false }
);

/* 窓の下の出典行。text は書誌、url があれば「開く」リンクを添える。 */
function setFigureSource(text, url) {
  const box = el("figure-source");
  box.textContent = "";
  const hasText = Boolean(text && text.trim());
  if (hasText) box.append(t("出典: ", "Source: ") + text.trim() + " ");
  if (url) {
    const link = document.createElement("a");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = t("元のページを開く ↗", "Open original ↗");
    box.appendChild(link);
  }
  box.hidden = !hasText && !url;
}

function hideFigure() {
  clearDocPaging();
  resetFigureZoom();
  undockFigure();
  calloutRid = "";
  updateCallout();
  sendViewing(null);
  el("figure-view").hidden = true;
  el("figure-image").src = "";
  el("figure-fallback").hidden = true;
  el("figure-unmute").hidden = true;
  el("figure-play").hidden = true;
  // src を空にしないと、窓を閉じても音声が鳴り続ける。
  el("figure-frame").src = "";
  el("figure-frame").hidden = true;
  el("figure-frame").removeAttribute("sandbox");
  hideDiagram();
  hideTable();
  hideGraphic();
  el("figure-image").hidden = false;
  // 窓を閉じた＝再生は止まった。infoDelivery はもう来ないので自分で報告する。
  reportVideoPlaying(false);
  currentDisplay = null;
}

/* ------------------------------------------------------------------ */
/* AI の説明図（Mermaid / show_diagram）                                */
/* ------------------------------------------------------------------ */

/* 論文の図や動画は「外部からの情報の表示」、こちらは「AI が説明のために
 * 描く図」。出どころは違うが、見る場所は同じ右の窓に統一する。
 * 描画は同梱の mermaid.js。壊れた記法は黙って捨てる（壊れた図を出すより
 * 出さない方がよい。AI には「表示した」と返っているが、話は図なしでも通じる）。 */
let diagramSeq = 0;

function hideDiagram() {
  const box = el("figure-diagram");
  box.hidden = true;
  box.replaceChildren();
}

async function showDiagram({ title, mermaid: source }) {
  clearDocPaging();
  if (!window.mermaid || !source) return;
  if (!showDiagram._initialized) {
    window.mermaid.initialize({
      startOnLoad: false,
      theme: "dark",
      securityLevel: "strict",   // 図の中のリンク・script を無効化
      fontFamily: "inherit",
    });
    showDiagram._initialized = true;
  }
  let svg;
  try {
    ({ svg } = await window.mermaid.render(`mermaid-${++diagramSeq}`, source));
  } catch (error) {
    // mermaid は失敗時に作業用要素を残すことがある。掃除だけして諦める。
    document.getElementById(`dmermaid-${diagramSeq}`)?.remove();
    console.warn("show_diagram: 記法エラー", error);
    return;
  }
  dockFigure();
  setCallout(null);   // AI の説明図はカード由来ではない（尻尾を消す）
  sendViewing({ kind: t("図解", "diagram"), title: title || "" });
  noteDisplay(t("図解", "diagram"), title, () => showDiagram({ title, mermaid: source }));
  // 図・動画が開いたままなら消す（窓は常にどれか一方）。
  el("figure-image").hidden = true;
  el("figure-image").src = "";
  el("figure-frame").src = "";
  el("figure-frame").hidden = true;
  el("figure-fallback").hidden = true;
  el("figure-unmute").hidden = true;
  el("figure-play").hidden = true;
  hideTable();
  hideGraphic();
  const box = el("figure-diagram");
  box.innerHTML = svg;
  box.hidden = false;
  el("figure-title").textContent = title || "";
  el("figure-note").textContent = t("AI が描いた説明図", "Diagram drawn by the AI");
  setFigureSource("", "");
  el("figure-view").hidden = false;
  // mermaid の SVG は中身なりの固定幅で、窓に対して小さく文字が読めない
  // （実際に報告された）。ベクタなので窓幅に合わせる。ノード数個の
  // 小さな図が巨大化しすぎないよう拡大は3倍まで。横に広い図は縮めて
  // 収めるが、**縮小には読める下限を置く**——下限なしで窓幅に収めると
  // 文字が潰れる（「サイズが小さすぎる」と実際に報告された）。下限に
  // 当たった図は幅に収まらないが、窓（#figure-diagram）は overflow:auto
  // なので横スクロールで読める（はみ出しはページを汚さない）。
  // 計測は窓を可視にした後でないと 0 になる。
  const MIN_DIAGRAM_SCALE = 0.65;
  const svgEl = box.querySelector("svg");
  if (svgEl) {
    svgEl.style.maxWidth = "none";
    const natural = (svgEl.viewBox && svgEl.viewBox.baseVal.width)
      || svgEl.getBoundingClientRect().width;
    const room = box.clientWidth - 28;
    if (natural > 0 && room > 0) {
      const scale = Math.min(3, Math.max(MIN_DIAGRAM_SCALE, room / natural));
      svgEl.style.width = `${Math.round(natural * scale)}px`;
      svgEl.style.height = "auto";
      svgEl.dataset.baseWidth = String(Math.round(natural * scale));   // ズームの基準
    }
  }
}

/* AI の説明の表（show_table）。図解と同じ「話す前にスライドを出す」構図。
 * DOM は textContent で組む（モデル出力を innerHTML に入れない）。 */
function hideTable() {
  const box = el("figure-table");
  box.hidden = true;
  box.replaceChildren();
}

function showTable({ title, columns, rows }) {
  clearDocPaging();
  if (!Array.isArray(columns) || !columns.length) return;
  dockFigure();
  setCallout(null);   // AI の説明の表はカード由来ではない（尻尾を消す）
  sendViewing({ kind: t("表", "table"), title: title || "" });
  noteDisplay(t("表", "table"), title, () => showTable({ title, columns, rows }));
  // 図・動画・図解が開いたままなら消す（窓は常にどれか一方）。
  el("figure-image").hidden = true;
  el("figure-image").src = "";
  el("figure-frame").src = "";
  el("figure-frame").hidden = true;
  el("figure-fallback").hidden = true;
  el("figure-unmute").hidden = true;
  el("figure-play").hidden = true;
  hideDiagram();
  hideGraphic();

  const table = document.createElement("table");
  const thead = document.createElement("thead");
  const headRow = document.createElement("tr");
  columns.forEach((column) => {
    const th = document.createElement("th");
    th.textContent = String(column);
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  const tbody = document.createElement("tbody");
  (rows || []).forEach((cells) => {
    const tr = document.createElement("tr");
    columns.forEach((_, index) => {
      const td = document.createElement("td");
      td.textContent = String((cells || [])[index] ?? "");
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  table.append(thead, tbody);

  const box = el("figure-table");
  box.replaceChildren(table);
  box.hidden = false;
  el("figure-title").textContent = title || "";
  el("figure-note").textContent = t("AI が作った説明の表", "Table drawn by the AI");
  setFigureSource("", "");
  el("figure-view").hidden = false;
}

/* 裏の作図役（draw_graphic）が描いた SVG の図（show_svg）。
 * 図解（Mermaid）と同じ右の窓を使うが、こちらは裏のモデルが数十秒かけて
 * 描いたもの。描画は <img> の data URI ——innerHTML に入れないので、
 * SVG の中に何が書いてあってもスクリプトは実行されず、外部への読み込みも
 * 起きない（サーバ側の svg_is_safe と二重の守り）。 */
function hideGraphic() {
  const box = el("figure-graphic");
  box.hidden = true;
  box.replaceChildren();
}

function showSvgGraphic({ title, svg }) {
  clearDocPaging();
  if (typeof svg !== "string" || !svg.trim().startsWith("<svg")) return;
  dockFigure();
  setCallout(null);   // AI の説明図はカード由来ではない（尻尾を消す）
  sendViewing({ kind: t("図解", "diagram"), title: title || "" });
  noteDisplay(t("図解", "diagram"), title, () => showSvgGraphic({ title, svg }));
  // 図・動画・図解・表が開いたままなら消す（窓は常にどれか一方）。
  el("figure-image").hidden = true;
  el("figure-image").src = "";
  el("figure-frame").src = "";
  el("figure-frame").hidden = true;
  el("figure-fallback").hidden = true;
  el("figure-unmute").hidden = true;
  el("figure-play").hidden = true;
  hideDiagram();
  hideTable();
  const img = document.createElement("img");
  img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
  img.alt = title || "";
  const box = el("figure-graphic");
  box.replaceChildren(img);
  box.hidden = false;
  el("figure-title").textContent = title || "";
  el("figure-note").textContent = t("AI が描いた説明図（SVG）", "Diagram drawn by the AI (SVG)");
  setFigureSource("", "");
  el("figure-view").hidden = false;
}

/* YouTube の視聴 URL から動画 id を取り出す。動画でなければ null。 */
function youtubeId(url) {
  const match = (url || "").match(
    /(?:youtube\.com\/(?:watch\?(?:.*&)?v=|shorts\/|embed\/|live\/)|youtu\.be\/)([\w-]{6,})/
  );
  return match ? match[1] : null;
}

/* 動画を図と同じ窓で再生する。別タブに飛ばさないのは図と同じ理由 ——
 * 会話の画面から離れると「同じものを見ている」状態が切れる。 */
/* ウェブページを**生のまま**右の窓に出す（動画・図と同じ場所）。
 *
 * 画面写真（静止画）と違い、クッキー同意を押す・広告を閉じる・スクロール
 * するといった操作をユーザー自身ができる（実際に要望された）。出せるのは
 * 埋め込みを拒否しないページだけで、可否はサーバが応答ヘッダで判定する
 * （X-Frame-Options / CSP frame-ancestors。拒否ページは従来どおり画像）。 */
function showWebPage({ url, title, note, rid, origin }) {
  clearDocPaging();
  dockFigure();
  setCallout({ rid, title, url });
  sendViewing({ kind: "ページ", title: title || url, origin: origin || "" });
  noteDisplay("ページ", title || url, () => showWebPage({ url, title, note, rid, origin: "user" }));
  hideDiagram();
  hideTable();
  hideGraphic();
  el("figure-image").hidden = true;
  el("figure-image").src = "";
  el("figure-fallback").hidden = true;
  el("figure-unmute").hidden = true;
  el("figure-play").hidden = true;
  const frame = el("figure-frame");
  frame.hidden = false;
  // **親タブの乗っ取りを禁止する。** サンドボックス無しの iframe は、
  // ユーザーのクリック（同意ボタン等）をきっかけに top.location を書き換え
  // られる。フレーム嫌いのサイトはこれで自分をトップに開き直すので、
  // 「Accept All を押したら NoemaScape から離れた」として現れる（実際に
  // 報告された）。allow-top-navigation を**与えない**ことで防ぐ。
  // スクリプト・フォーム（同意はフォームのことが多い）・ポップアップ
  // （target=_blank のリンク。こちらの画面は残る）は許す。
  frame.setAttribute(
    "sandbox",
    "allow-scripts allow-same-origin allow-forms allow-popups"
  );
  frame.src = url;
  el("figure-title").textContent = title || "";
  el("figure-note").textContent = note || "";
  setFigureSource("", url);
  el("figure-view").hidden = false;
}

function showVideo({ id, title, note, url, gesture = false, rid, origin }) {
  clearDocPaging();
  currentVideo = { id, title, note, url };
  dockFigure();
  setCallout({ rid, title, url });
  // カードのクリック（gesture）はユーザーが開いた印。▶ボタンの再読み込みも同じ。
  sendViewing({ kind: "動画", title: title || "", origin: origin || (gesture ? "user" : "") });
  // 戻すときはクリック＝ジェスチャなので音付きで始められる。
  noteDisplay("動画", title, () =>
    showVideo({ id, title, note, url, gesture: true, rid, origin: "user" }));
  el("figure-image").hidden = true;
  el("figure-image").src = "";
  el("figure-fallback").hidden = true;
  hideDiagram();
  hideTable();
  hideGraphic();
  el("figure-frame").hidden = false;
  currentVideoUrl = url || `https://www.youtube.com/watch?v=${id}`;
  // 窓を可視にしてから読み込む。display:none のまま読み込むと、
  // プレイヤーが不可視と判断して自動再生を始めないことがある。
  el("figure-view").hidden = false;
  // nocookie ドメイン + 明示の autoplay。素の youtube.com/embed は動画によって
  // 「YouTube で見る」に誘導されて画面内で再生できないことがある。
  // enablejsapi は埋め込み不可（onError）の検出と、ミュート解除の指示に使う。
  //
  // **音付きの自動再生はユーザーのジェスチャが要る**（ブラウザの方針）。
  // カードのクリック（gesture=true）ならそのまま音付きで始められるが、
  // AI からの play_video はジェスチャが無いのでブロックされ、「再生できない」
  // ように見えていた。ミュート付きなら常に許可されるので、まず音無しで
  // 確実に動かし、音は解除ボタン（クリック＝ジェスチャ）と自動試行に任せる。
  const params = gesture
    ? "?autoplay=1&playsinline=1&rel=0&enablejsapi=1"
    : "?autoplay=1&mute=1&playsinline=1&rel=0&enablejsapi=1";
  // ページ用のサンドボックス（showWebPage）が残っていると YouTube の
  // プレイヤーが動かない。動画は従来どおり無指定で読む。
  el("figure-frame").removeAttribute("sandbox");
  el("figure-frame").src =
    `https://www.youtube-nocookie.com/embed/${encodeURIComponent(id)}` +
    params + `&origin=${encodeURIComponent(location.origin)}`;
  el("figure-title").textContent = title || "";
  el("figure-note").textContent = note || "";
  el("figure-unmute").hidden = gesture;   // AI 起動のときだけ出す
  setFigureSource("YouTube", currentVideoUrl);
  el("figure-view").hidden = false;

  videoState.playing = false;
  videoState.muted = !gesture;
  videoState.gesture = gesture;
  blockedReported = false;
  el("figure-play").hidden = true;
  if (!gesture) startVideoAutoplay();
}

/* AI 起動（ジェスチャ無し）の再生開始。
 *
 * autoplay パラメータだけに任せない。固定タイマーで playVideo を送る方式は、
 * プレイヤーの初期化前に届いて**黙って捨てられていた**（「再生を開始しました」と
 * 言うのに動かない、という報告の原因）。listening ハンドシェイクを送り直しつつ、
 * 再生が始まったと確認できるまで数秒間くり返し命じる。 */
let autoStartTimer = null;

function startVideoAutoplay() {
  clearInterval(autoStartTimer);
  let attempts = 0;
  autoStartTimer = setInterval(() => {
    attempts += 1;
    if (videoState.playing || el("figure-frame").hidden || attempts > 14) {
      clearInterval(autoStartTimer);
      autoStartTimer = null;
      if (videoState.playing) {
        // ミュートで動き出した。音の解除を一度だけ試す
        // （ページを一度でもクリックしていれば通る）。
        ytCommand("unMute");
        ytCommand("setVolume", [100]);
      }
      setTimeout(updateUnmuteButton, 700);
      return;
    }
    // ハンドシェイク → ミュート → 再生。準備が済むまで捨てられるので毎回送る。
    const frame = el("figure-frame");
    try {
      frame.contentWindow.postMessage(
        JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*"
      );
    } catch (error) { /* まだ読み込み中 */ }
    ytCommand("mute");
    ytCommand("playVideo");
  }, 500);
}

/* いまの再生状態。YouTube からの infoDelivery で更新される。 */
const videoState = { playing: false, muted: false, gesture: false };
let currentVideo = null;

let blockedReported = false;

function updateUnmuteButton() {
  const pill = el("figure-unmute");
  const overlay = el("figure-play");
  if (el("figure-frame").hidden || videoState.gesture) {
    pill.hidden = true;
    overlay.hidden = true;
    return;
  }
  if (videoState.playing && !videoState.muted) {
    pill.hidden = true;
    overlay.hidden = true;
  } else if (!videoState.playing) {
    // 自動再生がブラウザに拒否された。動画の上に大きな ▶ を出し、
    // サーバへも知らせる（AI が「▶を押してください」と正直に案内できる）。
    overlay.hidden = false;
    pill.hidden = true;
    if (!blockedReported && socket && socket.readyState === WebSocket.OPEN) {
      blockedReported = true;
      socket.send(JSON.stringify({ type: "control", action: "video_state", value: "blocked" }));
    }
  } else {
    overlay.hidden = true;
    pill.textContent = t("🔊 音を出す", "🔊 Unmute");
    pill.hidden = false;
  }
}

/* YouTube の埋め込みプレイヤーへ操作を送る（enablejsapi=1 が前提）。 */
function ytCommand(func, args = []) {
  const frame = el("figure-frame");
  if (!frame.src || frame.hidden) return;
  try {
    frame.contentWindow.postMessage(
      JSON.stringify({ event: "command", func, args }), "*"
    );
  } catch (error) { /* 閉じた直後などは無視してよい */ }
}

el("figure-play").addEventListener("click", () => {
  el("figure-play").hidden = true;
  if (currentVideo) showVideo({ ...currentVideo, gesture: true });
});

el("figure-unmute").addEventListener("click", () => {
  // クリック＝ジェスチャ。ただし postMessage では iframe（別オリジン）に
  // ジェスチャが伝わらないため、**カードのクリックと同じ経路**——
  // ジェスチャの最中に iframe を音付きで読み直す——が確実に効く。
  el("figure-unmute").hidden = true;
  if (!videoState.playing) {
    if (currentVideo) showVideo({ ...currentVideo, gesture: true });
    return;
  }
  // 再生中でミュートだけの場合は、まず API で解除を試し、
  // 効かなければ読み直す（読み直しは頭からになるため最後の手段）。
  ytCommand("unMute");
  ytCommand("setVolume", [100]);
  setTimeout(() => {
    if (videoState.muted && currentVideo) showVideo({ ...currentVideo, gesture: true });
  }, 900);
});

/* 埋め込み禁止の動画は、YouTube の方針で**どのサイトでも**画面内再生できない。
 * 黙って黒画面のままにせず、その旨と「外で開く」道を大きく出す。 */
let currentVideoUrl = "";

function showVideoFallback() {
  if (el("figure-frame").hidden) return;   // もう閉じている・図に切り替わった
  el("figure-frame").src = "";
  el("figure-frame").hidden = true;
  reportVideoPlaying(false);
  const box = el("figure-fallback");
  box.textContent = "";
  const message = document.createElement("div");
  message.textContent = t(
    "この動画は配信者が埋め込み再生を許可していないため、画面内では再生できません。",
    "This video's owner does not allow embedded playback."
  );
  const open = document.createElement("a");
  open.href = currentVideoUrl;
  open.target = "_blank";
  open.rel = "noopener noreferrer";
  open.textContent = t("YouTube で開く ↗", "Watch on YouTube ↗");
  box.append(message, open);
  box.hidden = false;
}

// YouTube の埋め込みは postMessage でイベントを流してくる。
// load 後に「listening」を送ると配信が始まり、onError で埋め込み不可が分かる。
el("figure-frame").addEventListener("load", () => {
  const frame = el("figure-frame");
  if (!frame.src) return;
  try {
    frame.contentWindow.postMessage(
      JSON.stringify({ event: "listening", id: 1, channel: "widget" }), "*"
    );
  } catch (error) { /* クロスオリジンの都合で失敗しても再生には影響しない */ }
});

window.addEventListener("message", (event) => {
  if (!/(^|\.)youtube(-nocookie)?\.com$/.test(new URL(event.origin).hostname || "")) return;
  let data;
  try { data = JSON.parse(event.data); } catch (error) { return; }
  // 100=非公開/削除済み 101/150=埋め込み禁止
  if (data.event === "onError" && [100, 101, 150].includes(Number(data.info))) {
    showVideoFallback();
  }
  // 再生状態を追いかけ、ボタンの要不要と文言を更新する
  if (data.event === "infoDelivery" && data.info) {
    if (data.info.playerState !== undefined) {
      videoState.playing = Number(data.info.playerState) === 1;
    }
    if (data.info.muted !== undefined) videoState.muted = Boolean(data.info.muted);
    updateUnmuteButton();
    reportVideoPlaying(videoState.playing);
  }
});

/* いま鳴っているかをサーバへ報告する（遷移のときだけ）。
 * 再生中は AI が自分から喋らないようにするための状態。 */
let reportedPlaying = false;

function reportVideoPlaying(playing) {
  if (playing === reportedPlaying) return;
  reportedPlaying = playing;
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "video_state", value: playing ? "playing" : "stopped",
  }));
}

el("figure-close").addEventListener("click", hideFigure);
el("figure-dock").addEventListener("click", () => stowDisplay("user"));
// 窓の右クリックでも「ドックへしまう」（ノード・箱と同じ口）。中身の
// iframe（動画・ページ）の上では別文書なので届かないが、題・余白では効く。
el("figure-card").addEventListener("contextmenu", (e) => {
  if (e.target.closest && e.target.closest("a, button, iframe")) return;
  e.preventDefault();
  showCtxMenu([{
    label: t("ドックへしまう", "Send to the dock"),
    run: () => stowDisplay("user"),
  }], e.clientX, e.clientY);
});
// 背景は素通し（pointer-events: none）なので、閉じるのは ✕ か Esc。
// 背景クリックで閉じる作りにすると、後ろの地図に触れなくなってしまう。
window.addEventListener("keydown", (event) => {
  if (event.key === "Escape") hideFigure();
});

/* ------------------------------------------------------------------ */
/* AI 発話の字幕                                                        */
/* ------------------------------------------------------------------ */

/* 画面下に AI の発話を字幕で出す。
 *
 * 流れてくるテキストは SpeechPacer が再生位置に合わせて配ったものなので、
 * 声と同じテンポで伸びていく。ミュート中は、これが音の代わりになる。 */
const SUBTITLE_HOLD_MS = 4000;
let subtitleTimer = null;
// 既定はオン。声を聞き逃しても目で追える方が親切で、邪魔なら切ればよい。
// 一度でも切り替えた人の選択（localStorage）はそのまま尊重する。
const storedCaption = localStorage.getItem("thoughtspace.caption");
let captionEnabled = storedCaption === null ? true : storedCaption === "1";

/* 字幕に出す長さ。発言の全文を出すと数行で枠からあふれ、新しい部分が
 * 枠の外（下）に隠れて「字幕が止まった」ように見える。テレビの字幕と同じで、
 * いま喋っているあたり＝末尾だけを見せる。 */
const SUBTITLE_TAIL_CHARS = 120;

function handleCaption(message) {
  if (!captionEnabled) return;
  const box = el("subtitle");
  clearTimeout(subtitleTimer);
  const text = message.text.length > SUBTITLE_TAIL_CHARS
    ? "…" + message.text.slice(-SUBTITLE_TAIL_CHARS)
    : message.text;
  box.textContent = text;
  box.hidden = !message.text;
  if (message.final) {
    // 言い終わってもすぐには消さない。読み終わる時間を残す。テキスト参加では
    // 字幕が発言そのもの（声が無い）なので、次の発言まで読めるよう長く残す。
    const hold = participationMode === "text" ? SUBTITLE_HOLD_TEXT_MS : SUBTITLE_HOLD_MS;
    subtitleTimer = setTimeout(() => { box.hidden = true; }, hold);
  }
}

el("gaze-debug-toggle").checked = gazeDebugOn;
el("gaze-debug").hidden = !gazeDebugOn;
el("gaze-debug-toggle").addEventListener("change", (event) => {
  gazeDebugOn = event.target.checked;
  localStorage.setItem("thoughtspace.gazedebug", gazeDebugOn ? "1" : "0");
  el("gaze-debug").hidden = !gazeDebugOn;
  if (gazeDebugOn) updateGazeDebug("—");
});

el("caption-toggle").checked = captionEnabled;
el("caption-toggle").addEventListener("change", (event) => {
  captionEnabled = event.target.checked;
  localStorage.setItem("thoughtspace.caption", captionEnabled ? "1" : "0");
  if (!captionEnabled) el("subtitle").hidden = true;
});

/* ------------------------------------------------------------------ */
/* 音声コントロール（マイクのミュート / AI の声の一時停止）               */
/* ------------------------------------------------------------------ */

/* どちらも Zoom 流のアイコンボタン。押すたびにトグルし、状態はサーバが
 * 持って control_state で全ブラウザに同期する（ボタンの見た目は
 * サーバから返ってきた状態で更新する。楽観更新はしない——押した端末と
 * 他の端末で状態がずれるため）。 */
let micMuted = false;
let aiPaused = false;

/* 自分のマイクを止める。実体はサーバ側（音声コールバックが chunk を捨てる）。 */
el("mic-btn").addEventListener("click", () => {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "set_mic_muted", value: !micMuted,
  }));
});

/* AI の声の一時停止。ミュート（時計は進む）と違い、再生の消費ごと止める。
 * 字幕・地図もそこで一緒に止まり、もう一度押すと続きから流れる。 */
el("pause-btn").addEventListener("click", () => {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "set_paused", value: !aiPaused,
  }));
});

function setMicUI(muted) {
  micMuted = muted;
  el("mic-btn").classList.toggle("muted", muted);
  el("mic-btn").title = muted
    ? t("マイクのミュートを解除", "Unmute microphone")
    : t("マイクをミュート", "Mute microphone");
}

function setPauseUI(paused) {
  aiPaused = paused;
  el("pause-btn").classList.toggle("paused", paused);
  el("pause-btn").title = paused
    ? t("AIの声を再開（続きから）", "Resume AI voice")
    : t("AIの声を一時停止（もう一度で再開）", "Pause AI voice");
}

/* 全体一時停止（⌘S のトグル）。音声（マイク＋AI の声）も画面の更新も
 * まとめて止める。サーバ側の実体は「マイクミュート＋AI の一時停止」の束
 * （set_frozen → SessionControl._set_frozen。切り替えビープつき）で、
 * 状態は control_state の frozen で全ブラウザに同期する。凍結中に届いた
 * 更新は frozenQueue に保留し、解除の瞬間に届いた順のまま適用する
 * （捨てると patch の差分が繋がらなくなる）。状態変数はファイル先頭側で
 * 宣言（前方の関数からも参照するため）。 */
function setFrozenUI(frozen) {
  if (frozen === screenFrozen) return;
  screenFrozen = frozen;
  // 画面には何も出さない（フリーズはスナップショット撮影にも使うので、
  // 余計な表示が写り込んではいけない）。フィードバックはビープだけ。
  // body.frozen は CSS アニメーション（スピナー・波形・点滅）を止める
  // ためだけのクラスで、見た目そのものは変えない。
  document.body.classList.toggle("frozen", frozen);
  if (frozen) {
    // 走行中の位置・視点アニメーションもその場で止める（§8.2 の
    // visibilitychange と同じ流儀。止めた古いレイアウトの layoutstop は
    // 来なくなるが、LAYOUT_SETTLE_MS の保険タイマーが runningLayout を
    // 掃除する）。中途半端な不透明度は clearFade で論理状態へ戻す。
    try {
      cy.stop(true);
      cy.elements().stop(true);
      clearFade(cy.elements().not(".entering"));
    } catch (err) { /* cy が未初期化の接続直後は何もしない */ }
  }
  if (!frozen) {
    while (frozenQueue.length) dispatchMessage(frozenQueue.shift());
    // フリーズ中に runLayout が着火していたら、ここで1回だけ流す。
    if (frozenLayoutPending) {
      frozenLayoutPending = false;
      scheduleLayout();
    }
  }
}

/* ⌘S / Ctrl+S。ブラウザの「ページを保存」より先に奪う（preventDefault は
 * 接続の有無に関係なく行う——保存ダイアログが出ること自体が邪魔）。 */
window.addEventListener("keydown", (event) => {
  if (!(event.metaKey || event.ctrlKey) || event.shiftKey || event.altKey) return;
  if ((event.key || "").toLowerCase() !== "s") return;
  event.preventDefault();
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "set_frozen", value: !screenFrozen,
  }));
});

/* 「いま喋っている」の波形。サーバの {type:"speaking"} で点く。
 * ユーザー側はサーバ VAD の判定、AI 側は実際に音が流れているか。 */
function setSpeakingUI(role, active) {
  const wave = el(role === "user" ? "user-wave" : "ai-wave");
  if (wave) wave.classList.toggle("active", Boolean(active));
  if (role === "user") {
    userSpeakingNow = Boolean(active);
    // 指してから喋り出した瞬間、留まり待ちが残っていたら畳んで即送る。
    // 「これ」の一言は短く、待ちの 350ms が応答の生成に間に合わない。
    if (userSpeakingNow && gazeDwellTimer && pendingGazeTarget) {
      clearTimeout(gazeDwellTimer);
      gazeDwellTimer = null;
      sendGaze(pendingGazeTarget);
    }
  }
  noteConversationActivity(role, active);
}

/* webrtc モード: webrtc_audio.js が実音声レベルから呼ぶ入口。
 * サーバの {type:"speaking"}（転写ベース・数秒遅れ）の代わりに、
 * マイクが本当に音を拾えているかを即座に波形へ映す。 */
window.noemiaLocalSpeaking = (role, active) => {
  setSpeakingUI(role, active);
  if (role === "user") {
    if (active) showListeningBubble();
    else settleListeningBubble();
  }
};

/* 裏で走っているサブプロセスの一覧（左パネル右下の #tasks）。
 * サーバの {type:"task", id, state, label, detail} で増減する。
 * start で行が現れ（回るスピナー）、done は ✓・fail は ✕ を出して
 * 数秒後に消える。「裏で調べている間に」と頼んだ後の進行が見える。 */
const taskRows = new Map();

/* 裏方タスクのラベルの英訳（--lang en の画面用）。サーバは日本語の
 * ラベルを送ってくる（§11.5 の「表示時に訳す」流儀。EN_KIND と同じ）。 */
const EN_TASK_LABEL = {
  "検索": "Searching",
  "関連研究の探索": "Finding related work",
  "資料の読み込み": "Loading document",
  "資料の読み直し": "Re-reading document",
  "ファイルを執筆": "Writing file",
  "図の作成": "Drawing figure",
  "深い推論": "Deep reasoning",
  "深い思考": "Deep thinking",
  "深い論点の抽出": "Mining deeper issues",
  "終了時の要約": "Summarizing session",
};

function taskLabelText(label) {
  return uiLang === "en" ? (EN_TASK_LABEL[label] || label) : label;
}

function handleTask(message) {
  const panel = el("tasks");
  if (!panel || !message.id) return;
  let row = taskRows.get(message.id);
  if (message.state === "start") {
    if (row) return;   // 同じタスクの重複 start は無視
    row = document.createElement("div");
    row.className = "task-row";
    const mark = document.createElement("span");
    mark.className = "task-spin";
    const label = document.createElement("span");
    label.className = "task-label";
    label.textContent = taskLabelText(message.label || "");
    // どのモデルが動いているか（gpt-5.4 など）。裏方のモニターとして
    // 「いつ・何のために・どのモデルが」を左下で読めるようにする。
    const model = document.createElement("span");
    model.className = "task-model";
    model.textContent = message.model || "";
    const detail = document.createElement("span");
    detail.className = "task-detail";
    detail.textContent = message.detail || "";
    detail.title = message.detail || "";
    row.append(mark, label, model, detail);
    panel.appendChild(row);
    taskRows.set(message.id, row);
    panel.hidden = false;
    return;
  }
  if (!row) return;
  const ok = message.state === "done";
  const mark = row.querySelector(".task-spin, .task-mark");
  if (mark) {
    mark.className = "task-mark " + (ok ? "task-ok" : "task-fail");
    mark.textContent = ok ? "✓" : "✕";
  }
  if (message.detail) {
    const detail = row.querySelector(".task-detail");
    if (detail) detail.textContent = message.detail;
  }
  setTimeout(() => {
    row.remove();
    taskRows.delete(message.id);
    if (!panel.children.length) panel.hidden = true;
  }, ok ? 4000 : 8000);
}

/* 概念抽出のモニター行。抽出は数秒おきに走る常連なので、start/done の
 * タスク行（✓が数秒残る）にすると一覧が明滅で埋まる。動いている間だけ
 * スピナー付きの1行を出し、終わったら即座に消す。 */
function updateExtractRow(active, model) {
  const panel = el("tasks");
  if (!panel) return;
  let row = taskRows.get("@extract");
  if (active) {
    if (row) return;
    row = document.createElement("div");
    row.className = "task-row";
    const mark = document.createElement("span");
    mark.className = "task-spin";
    const label = document.createElement("span");
    label.className = "task-label";
    label.textContent = t("概念抽出", "Extracting");
    const modelTag = document.createElement("span");
    modelTag.className = "task-model";
    modelTag.textContent = model || "";
    row.append(mark, label, modelTag);
    panel.appendChild(row);
    taskRows.set("@extract", row);
    panel.hidden = false;
    return;
  }
  if (!row) return;
  row.remove();
  taskRows.delete("@extract");
  if (!panel.children.length) panel.hidden = true;
}

function clearTasks() {
  taskRows.forEach((row) => row.remove());
  taskRows.clear();
  const panel = el("tasks");
  if (panel) panel.hidden = true;
}

/* マイクミュート中に喋った（ミュートを忘れている可能性が高い）。
 * 字幕の位置に赤字で出す。喋り続けている間はサーバから 1.5 秒おきに
 * 届くので、届かなくなってから消える。 */
let micAlertTimer = null;
function showMicAlert() {
  const box = el("mic-alert");
  box.hidden = false;
  clearTimeout(micAlertTimer);
  micAlertTimer = setTimeout(() => { box.hidden = true; }, 2200);
}

/* 完了通知の知らせ方: 声 / チャイム（既定） / なし。どれでも吹き出しと
 * カードの光は出る。状態はサーバが持ち、全ブラウザに同期する。 */
function setAnnounceUI(mode) {
  document.querySelectorAll("#announce button").forEach((button) => {
    button.classList.toggle("active", button.dataset.announce === mode);
  });
}

el("announce").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-announce]");
  if (!button || !socket || socket.readyState !== WebSocket.OPEN) return;
  setAnnounceUI(button.dataset.announce);
  socket.send(JSON.stringify({
    type: "control", action: "set_announce_mode", value: button.dataset.announce,
  }));
});

/* マイク・スピーカーの選択。一覧はサーバが起動時に列挙したもの
 * （PortAudio は起動後のデバイスの抜き差しを検知できない）。選択は
 * サーバが持ち、control_state で全ブラウザに同期する（切り替えに
 * 失敗したときも、返ってきた state でメニューが元の選択へ巻き戻る）。 */
function populateDeviceSelects(devices) {
  const fill = (select, list, selected) => {
    select.textContent = "";
    const fallback = document.createElement("option");
    fallback.value = "";
    fallback.textContent = t("既定", "Default");
    select.appendChild(fallback);
    (list || []).forEach((device) => {
      const option = document.createElement("option");
      option.value = String(device.index);
      option.textContent = device.name || String(device.index);
      select.appendChild(option);
    });
    select.value =
      selected === null || selected === undefined ? "" : String(selected);
  };
  fill(el("mic-device"), devices.inputs, devices.input);
  fill(el("spk-device"), devices.outputs, devices.output);
}

/* AI の声のメニュー（GPT-Live のみ。control_state の voice_options で現れる）。
 * GPT-Live はセッション途中の声変更を受け付けないため、選択はサーバ側で
 * セッションの張り直しになる（黒板が文脈を運ぶので会話の大筋は続く）。 */
function populateVoiceSelect(options, current) {
  const group = el("voice-group");
  const select = el("voice-select");
  if (!group || !select) return;
  select.textContent = "";
  (options || []).forEach((name) => {
    const option = document.createElement("option");
    option.value = name;
    option.textContent = name;
    select.appendChild(option);
  });
  if (current) select.value = String(current);
  group.hidden = !(options && options.length);
}

el("voice-select").addEventListener("change", () => {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "set_voice", value: el("voice-select").value,
  }));
});

[["mic-device", "input"], ["spk-device", "output"]].forEach(([id, kind]) => {
  el(id).addEventListener("change", () => {
    if (!socket || socket.readyState !== WebSocket.OPEN) return;
    const raw = el(id).value;
    socket.send(JSON.stringify({
      type: "control", action: "set_audio_device",
      value: { kind, index: raw === "" ? null : Number(raw) },
    }));
  });
});

/* 検索・読み込みの完了で増えたカードを光らせ、最初の1枚まで棚をスクロールする。
 * 数十秒かかる操作は、終わったことを画面でも指さないと右端の変化に気付けない。 */
const REF_FLASH_MS = 8000;

/* id からカードを探す。デッキ（同じ資料の図の束）に畳まれた図は自分の
 * カードを持たないので、束の見えている1枚（data-deck-rids に id を含む）に
 * 落とす。ハイライトも吹き出しの尻尾も、束ごと指せば意図は伝わる。 */
function findRefCard(id) {
  const container = el("references");
  return (
    container.querySelector(`.ref[data-rid="${CSS.escape(id)}"]`) ||
    container.querySelector(`.ref[data-deck-rids~="${CSS.escape(id)}"]`)
  );
}

function highlightReferences(ids) {
  let first = null;
  (ids || []).forEach((id) => {
    const card = findRefCard(id);
    if (!card) return;
    card.classList.add("ref-flash");
    if (!first) first = card;
    setTimeout(() => {
      card.classList.remove("ref-flash");
      refreshUserFocus();   // 共同注視が光の消滅で終わったかもしれない
    }, REF_FLASH_MS);
  });
  refreshUserFocus();
  // 新しいカードへの自動スクロールは、ユーザーが右の列に関わっている間は
  // しない: カーソルが列の上にある・カードが注視（.focus-user）や
  // 共同注視（.focus-joint、金色）で光っている最中にスクロールすると、
  // せっかくの指し先が画面外へ流れて共同注視が壊れる（実際に報告された）。
  const engaged = el("references").matches(":hover")
    || document.querySelector("#references .focus-user, #references .focus-joint");
  if (first && !engaged) {
    first.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
}

/* ------------------------------------------------------------------ */
/* いま喋っている要点                                                   */
/* ------------------------------------------------------------------ */

/* 「ひとつめの課題は」と喋っている間、その項目を光らせる。
 *
 * 判定はサーバ側（graph.find_key_point）。ここは受け取った番号を点けるだけ。
 * 同時に光るのは常に1件にする。2件光っていると、どちらを喋っているのか
 * 分からなくなり、対応が取れているという手応えが消える。
 */
let keyPointTimer = null;

function clearKeyPointFocus() {
  clearTimeout(keyPointTimer);
  keyPointTimer = null;
  el("caption-points")
    .querySelectorAll("li.speaking")
    .forEach((item) => item.classList.remove("speaking", "speaking-user"));
  refreshUserFocus();
}

function applyKeyPointFocus(role, index) {
  const item = el("caption-points").children[index];
  if (!item) return;

  clearKeyPointFocus();
  item.classList.add("speaking");
  // 誰が喋っているかで色を変える。地図のリング（白=ユーザー / 青=AI）と同じ約束。
  if (role === "user") item.classList.add("speaking-user");

  // 箇条書きモードでは左上の一覧を出さないので、対応するノードを言及として
  // 光らせる（「いまどれを喋っているか」の手応えを、統合先でも失わせない）。
  // 要点のノードは箇条書きの文言をそのままラベルにしている（graph 側の
  // _materialize_key_points の adopt_label）ので、文字列で引き当てられる。
  if (outlineMode()) {
    const node = cy.nodes().filter((n) => n.data("label") === item.textContent);
    if (node.nonempty()) applyMention(role, [node[0].id()]);
  }

  // 喋り終わってもしばらく残す。次の合図が来たら上書きされる。
  keyPointTimer = setTimeout(clearKeyPointFocus, KEY_POINT_HOLD_MS);
  refreshUserFocus();
}

/* ------------------------------------------------------------------ */
/* ヘッダ更新                                                           */
/* ------------------------------------------------------------------ */

let currentTopic = "";
// 箇条書き（2列目）の見出し。話題とは別物——「要因は3つ」の列挙は話題より
// 狭いことが多く、話題を見出しに使うと「タイトルが全体を示していない」と
// なる（実際に指摘された）。空のときだけ話題に落とす。
let currentPointsTitle = "";

function setTopic(topic) {
  if (!topic || topic === currentTopic) return;
  currentTopic = topic;
  const node = el("topic");
  node.classList.add("changing");
  setTimeout(() => {
    node.textContent = topic;
    node.classList.remove("changing");
  }, 220);
  if (!currentPointsTitle) el("caption-topic-text").textContent = topic;
}

function setKeyPointsTitle(title) {
  currentPointsTitle = (title || "").trim();
  el("caption-topic-text").textContent = currentPointsTitle || currentTopic;
}

function setMeters(message) {
  // 中心のグラフに描かれている数を出す。保持している総数を出すと、
  // 画面に見えている数と合わずに混乱する（残りは下の「関連」に出ている）。
  // 箇条書きモードの仮の大項目（画面だけの存在）は数に入れない。
  const central = centralElements();
  el("node-count").textContent = central.nodes().filter((n) => !n.data("outlineGhost")).length;
  el("edge-count").textContent = central.edges().filter((e) => !e.data("outlineGhostEdge")).length;
  if (message.rev !== undefined) el("rev").textContent = message.rev;
  if (message.elapsed_ms !== undefined) el("elapsed").textContent = (message.elapsed_ms / 1000).toFixed(1) + "s";
}

function setStatus(state, text) {
  const dot = el("status-dot");
  dot.classList.toggle("live", state === "live");
  dot.classList.toggle("busy", state === "busy");
  el("status-text").textContent = text;
}

/*
 * 推論量スイッチ。
 *
 * 押した瞬間に確定表示にはしない。実際に効くのはサーバが Realtime セッションへ
 * session.update を送り、control_state が返ってきた時点なので、それまでは
 * pending 表示にして「まだ切り替わっていない」ことを見せる。
 */
function setEffortUI(value, pending) {
  document.querySelectorAll("#effort button").forEach((button) => {
    const selected = button.dataset.effort === value;
    button.classList.toggle("active", selected && !pending);
    button.classList.toggle("pending", selected && pending);
  });
}

function requestEffort(value) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  setEffortUI(value, true);
  socket.send(JSON.stringify({ type: "control", action: "set_reasoning_effort", value }));
}

/* ------------------------------------------------------------------ */
/* 注視（カーソル位置）を AI に伝える                                    */
/* ------------------------------------------------------------------ */

/*
 * カーソルが乗っている概念を「ユーザーがいま見ているもの」として送る。
 * AI 側では instructions に差し込まれ、「ここ」「この事例」の指示語が
 * 解決できるようになる。
 *
 * カーソルは細かく動くので、離れた瞬間に消すと点滅する。少し余韻を置く。
 */
const GAZE_LINGER_MS = 700;
/* カーソルが**この時間留まってから**注視として送る。地図や右のリストへ向かう
 * 通り道で一瞬かすめたカードまで送ると、「これ」の指し先が通りすがりの
 * 動画になってしまう（実際に誤認識が報告された）。指すときの静止は
 * これより長く、通過は短い。 */
const GAZE_DWELL_MS = 350;
/* 発話中は留まり待ちを短くする。「これ」と言いながら指すとき、350ms の
 * 待ちの間に VAD がターンを閉じて応答が始まると、指し先が届く前の古い
 * 注視（＝前のもの）で解決されてしまう（実際に報告された）。喋りながらの
 * ホバーは通りすがりではなく指さしなので、待ちを詰めてよい。 */
const GAZE_DWELL_SPEAKING_MS = 100;
let userSpeakingNow = false;
let pendingGazeTarget = null;   // 留まり待ち中の対象（発話開始で即送るため）
let gazeTarget = null;
let gazeClearTimer = null;
let gazeDwellTimer = null;
// いまカーソルが乗っている地図ノードのラベル（即時。350ms の確定を待つ
// gazeTarget とは別物——cursor 欄にはこちらを出す）。
let hoveredNodeLabel = "";

let gazeSentAt = 0;

function sendGaze(target) {
  // 実験条件 C1/C2 では指さしを AI に伝えない（サーバ側でも弾くが、
  // 手元でも送らない——注視表示の錯覚を作らないため）。
  if (experimentCondition !== "c3") return;
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  if (JSON.stringify(target) === JSON.stringify(gazeTarget)) return;
  gazeTarget = target;
  gazeSentAt = Date.now();
  socket.send(JSON.stringify({ type: "control", action: "set_gaze", target }));
  el("gaze-label").textContent = target ? target.label : "";
  el("gaze").classList.toggle("active", Boolean(target));
  updateGazeDebug();
  refreshUserFocus();
}

/* ------------------------------------------------------------------ */
/* ユーザーのフォーカス表示と共同注視                                     */
/* ------------------------------------------------------------------ */

/* 色の約束はリングと同じ: **白＝ユーザー / 青＝AI**。そのうえで、
 * 両者が**同じ対象**を見ているときだけ金色で強調する（共同注視）。
 *
 * - ユーザーのフォーカス = カーソルの注視（dwell を通ったもの）。
 *   地図のノードは既存の白い underlay（.gazed）、要点・参照カード・帯の
 *   チップには .focus-user を付ける。
 * - AI のフォーカス = いま口にしている・光らせているもの
 *   （ノードの青リング .mention-agent / 要点の .speaking /
 *   カードの .ref-flash / チップの .mentioned-agent）。
 * - 両方が一致 → .focus-joint（金）。サーバへも知らせ、AI は
 *   「同じものを一緒に見ている」を議論の足場にする。log.md にも残る。
 *
 * 要点・カードは描き直しで DOM が作り替えられるため、要素は持ち回らず
 * 毎回ラベルから引き直す（注視の resolveHover と同じ理由）。 */
let jointKey = "";

function focusElementFor(target) {
  if (!target) return null;
  if (target.kind === "key_point")
    return [...el("caption-points").children]
      .find((item) => item.textContent === target.label) || null;
  if (target.kind === "reference")
    return [...document.querySelectorAll("#references .ref")]
      .find((card) => card.querySelector(".ref-title")?.textContent === target.label) || null;
  if (target.kind === "peripheral")
    return [...document.querySelectorAll("#periphery-items .chip")]
      .find((chip) => chip.querySelector(".chip-label")?.textContent === target.label) || null;
  return null;
}

function aiFocusOn(target, element) {
  if (target.kind === "key_point")
    return Boolean(element && element.classList.contains("speaking")
      && !element.classList.contains("speaking-user"));
  if (target.kind === "reference")
    return Boolean(element && element.classList.contains("ref-flash"));
  if (target.kind === "peripheral")
    return Boolean(element && element.classList.contains("mentioned-agent"));
  return false;
}

function refreshUserFocus() {
  document.querySelectorAll(".focus-user, .focus-joint").forEach((node) =>
    node.classList.remove("focus-user", "focus-joint"));
  cy.nodes(".joint").removeClass("joint");

  const target = gazeTarget;
  let joint = false;
  if (target) {
    if (target.kind === "concept") {
      // ノードの user focus は既存の .gazed underlay が担っている。
      // AI 側の注意は、言及リング（.mention-agent、5秒で消える）だけでなく
      // **焦点（.focus、いま議論の中心）も数える**。リングだけだと、AI が
      // その概念について話し続けているのに5秒過ぎたら金色が消え、
      // 「一致しているのに光らない」ように見える（実際に報告された）。
      const node = cy.nodes().filter((n) => n.data("label") === target.label);
      joint = node.nonempty()
        && node.some((n) => n.hasClass("mention-agent") || n.hasClass("focus"));
      if (joint) node.addClass("joint");
    } else {
      const element = focusElementFor(target);
      if (element) {
        element.classList.add("focus-user");
        joint = aiFocusOn(target, element);
        if (joint) element.classList.add("focus-joint");
      }
    }
  }

  // 共同注視の始まり・終わりをサーバへ（同じ状態は送り直さない）。
  // 実験条件 C1/C2 では共同注視そのものが無い。
  if (experimentCondition !== "c3") return;
  const key = joint ? `${target.kind}:${target.label}` : "";
  if (key === jointKey) return;
  jointKey = key;
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({
      type: "control",
      action: "joint_attention",
      value: joint ? { kind: target.kind, label: target.label } : null,
    }));
  }
}

/* ------------------------------------------------------------------ */
/* 注視の検出（カーソル位置からの解決）とデバッグ表示                     */
/* ------------------------------------------------------------------ */

/* イベントリスナーだけに頼らず、**カーソル座標から毎回解決し直す**。
 *
 * 参照カード・要点・帯は描き直しのたびに DOM が作り替えられる。カーソルが
 * 乗ったまま作り替えられると、mouseleave は来ず、新しい要素の mouseenter も
 * 来ない（カーソルが動いていないから）。イベント頼みでは注視が古いまま残り、
 * 「システムが把握できていない」状態になる。座標からの解決なら取りこぼさない。 */
const lastMouse = { x: -1, y: -1 };
let lastResolvedKey = "";

/* カーソル（またはユーザーのスクロール）が最後に動いた時刻。
 *
 * 注視は「ユーザーが指した」ことの表明なので、**ユーザー側の動きが無いのに
 * 成立してはいけない**。カーソルが止まったままでも、検索完了のハイライトが
 * 棚を自動スクロールしたり、リストが描き直されたりすると、座標の下には
 * 別のカードが来る。それを注視にすると、システムが光らせたものを
 * 「ユーザーが指したもの」と取り違える（実際に報告された誤認識）。
 * 画面の方が動いたときにできるのは、いまの指し先を**手放す**ことだけ。 */
let lastPointerAt = 0;
const POINTER_RECENT_MS = 1000;

function hoverFromPoint() {
  if (lastMouse.x < 0) return { verdict: "wait", raw: "（カーソル未移動）" };
  const under = document.elementFromPoint(lastMouse.x, lastMouse.y);
  if (!under) return { verdict: "none", raw: "（画面外）" };
  const ref = under.closest ? under.closest(".ref") : null;
  if (ref) {
    const kind = ref.dataset.kind || "";
    return {
      verdict: "hit",
      raw: `${kind || "参照事例"}「${ref.querySelector(".ref-title")?.textContent || ""}」`,
      target: {
        kind: "reference",
        sub: kind,
        label: ref.querySelector(".ref-title")?.textContent || "",
        summary: ref.querySelector(".ref-note")?.textContent || "",
      },
    };
  }
  const point = under.closest ? under.closest("#caption-points li") : null;
  if (point) {
    return {
      verdict: "hit",
      raw: `要点「${point.textContent}」`,
      target: { kind: "key_point", label: point.textContent, summary: "" },
    };
  }
  const chip = under.closest ? under.closest(".chip") : null;
  if (chip && chip.classList.contains("chip-display")) {
    // しまった表示のチップ。概念ではないので「帯の概念」として送らない。
    const label = chip.querySelector(".chip-label")?.textContent || "";
    return {
      verdict: "hit",
      raw: `ドックの表示「${label}」`,
      target: { kind: "reference", label, summary: "", sub: t("ドックにしまった表示", "docked display") },
    };
  }
  if (chip) {
    const label = chip.querySelector(".chip-label")?.textContent || "";
    return {
      verdict: "hit",
      raw: `帯の概念「${label}」`,
      target: { kind: "peripheral", label, summary: "" },
    };
  }
  if (under.closest && under.closest("#canvas")) {
    // 地図の上。ノードかどうかは cytoscape のイベントが決める。
    // cursor 欄には**いま乗っているノード**（hoveredNodeLabel、即時）を出す。
    // 以前は送信済みの注視（gazeTarget）から作っていたため、cursor 欄が
    // AI 欄より後に変わり、「ラベルが逆では」と見えていた（実際に報告された。
    // gazeTarget は 350ms の確定後にしか変わらない＝それは AI 欄の中身）。
    return { verdict: "canvas", raw: hoveredNodeLabel
      ? `ノード「${hoveredNodeLabel}」` : "地図（ノード外）" };
  }
  const describe = under.id ? `#${under.id}` : under.className
    ? `.${String(under.className).split(" ")[0]}` : under.tagName;
  return { verdict: "none", raw: `（対象外: ${describe}）` };
}

function resolveHover() {
  if (document.hidden) return;   // 背景タブは指し先を主張しない
  const found = hoverFromPoint();
  updateGazeDebug(found.raw);
  if (found.verdict === "wait") return;
  if (found.verdict === "canvas") {
    // 地図の上。ノードの出入りは cytoscape のイベントが決める。
    // キーを地図に切り替えておかないと、カード→地図→同じカードと戻ったとき
    // 古いキーと一致してしまい、注視が送り直されない（指し先が古いまま残る）。
    lastResolvedKey = "@canvas";
    // 地図の**何もない場所**に居るなら、カード等の古い注視は手放す。
    // これが無いと、カード→地図の余白と動いたとき前のカードが
    // 「いま指しているもの」のまま残る（誤認識として実際に報告された）。
    if (cyHoverNodeId === null && gazeTarget) leaveGaze();
    return;
  }
  const key = found.target ? `${found.target.kind}:${found.target.label}` : "";
  if (key === lastResolvedKey) return;
  if (Date.now() - lastPointerAt > POINTER_RECENT_MS) {
    // カーソルは止まっていて、**画面の方が動いた**（描き直し・自動スクロール）。
    // それは指さしではないので、新しい注視は立てない。いままで指していたものが
    // カーソルの下から消えたのなら手放す（信じ続けると古い指し先で答える）。
    if (gazeTarget) {
      lastResolvedKey = "";
      leaveGaze();
    }
    return;
  }
  lastResolvedKey = key;
  if (found.target) enterGaze(found.target);
  else leaveGaze();
}

window.addEventListener("mousemove", (event) => {
  lastMouse.x = event.clientX;
  lastMouse.y = event.clientY;
  lastPointerAt = Date.now();
  resolveHover();
}, { passive: true });

// ホイール・タッチはユーザー自身の操作。この直後の scroll イベントでの
// 解決は「ユーザーが動かした」として扱う（scrollIntoView 等の自動スクロール
// は wheel を伴わないので、上の判定で区別できる）。
["wheel", "touchmove"].forEach((type) =>
  window.addEventListener(type, () => { lastPointerAt = Date.now(); }, { passive: true }));

// スクロールでもカーソル直下の要素は変わる（mousemove は来ない）。
// 右のリストを流し読みしているだけで下のカードが次々に注視になるのを、
// 上の dwell（留まってから送る）と組で防ぐ。
document.addEventListener("scroll", () => resolveHover(), { capture: true, passive: true });

/* カーソルが窓から出たら、注視の根拠そのものが無くなる。座標を無効化して
 * 指し先を手放す。これが無いと、別のアプリや別のウィンドウへ移った後も
 * 最後の座標が生き続け、リストが描き替わるたびに「その座標の下に来た
 * 別のカード」を注視として送ってしまう（全く違う対象を言い出す誤認識の正体）。
 * 2枚目のタブを裏で開いている場合も、この無効化でそのタブは黙る。 */
function invalidateCursor() {
  lastMouse.x = -1;
  lastMouse.y = -1;
  lastResolvedKey = "";
  updateGazeDebug("（カーソルは画面の外）");
  leaveGaze();
}
document.documentElement.addEventListener("mouseleave", invalidateCursor);
window.addEventListener("blur", invalidateCursor);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) invalidateCursor();
});

/* デバッグ表示（ヘッダの「注視表示」でオン。宣言はファイル冒頭） */
function updateGazeDebug(raw) {
  if (!gazeDebugOn) return;
  if (raw !== undefined) el("gd-cursor").textContent = raw;
  const age = gazeTarget ? "" : gazeSentAt
    ? `（${Math.round((Date.now() - gazeSentAt) / 1000)}秒前まで）` : "";
  el("gd-sent").textContent = gazeTarget
    ? `${gazeTarget.kind}「${gazeTarget.label}」`
    : `（無し）${age}`;
}

function enterGaze(target) {
  clearTimeout(gazeClearTimer);
  clearTimeout(gazeDwellTimer);
  // 既に同じものを指しているなら何もしない（点滅させない）
  if (gazeTarget && JSON.stringify(target) === JSON.stringify(gazeTarget)) return;
  pendingGazeTarget = target;
  gazeDwellTimer = setTimeout(() => {
    pendingGazeTarget = null;
    sendGaze(target);
  }, userSpeakingNow ? GAZE_DWELL_SPEAKING_MS : GAZE_DWELL_MS);
}

function leaveGaze() {
  clearTimeout(gazeDwellTimer);   // 留まる前に離れた＝通過。何も送らない
  pendingGazeTarget = null;
  clearTimeout(gazeClearTimer);
  gazeClearTimer = setTimeout(() => sendGaze(null), GAZE_LINGER_MS);
}

/* ------------------------------------------------------------------ */
/* 参照事例                                                             */
/* ------------------------------------------------------------------ */

const REFERENCE_ICON = {
  資料: "📎",
  図: "🖼",
  動画: "▶️",
  事例: "🔎",
  製品: "📦",
  論文: "📄",
  人物: "👤",
  出来事: "🕐",
  技術: "⚙️",
  書籍: "📕",
};

// 読み込んだ資料の一覧。カードそのものはグラフ側の参照事例として届くので、
// ここでは持っているだけ（二重に描かないため）。
let loadedDocuments = [];

function renderDocuments(documents) {
  loadedDocuments = documents || [];
}

let lastReferences = [];

let pendingReferences = null;

let lastReferencesSig = "";

function renderReferences(references) {
  const container = el("references");
  // カーソルが乗っている間は作り替えない。ホバー中に DOM が入れ替わると、
  // 指しているカードそのものが動いて、注視の状態が壊れる。
  if (container.matches(":hover")) {
    pendingReferences = references || lastReferences;
    return;
  }
  // **内容が変わっていなければ作り替えない。** 参照リストは毎パッチ全量で
  // 届く（約10回/分）ため、素朴に毎回 DOM を組み直すと棚全体がちらつく
  // （「画面が動きすぎる」の一因）。表示に効くフィールドだけの署名で比べる。
  const next = references || lastReferences;
  const sig = JSON.stringify((next || []).map((r) => [
    r.id, r.title, r.kind, r.note, r.url, r.media, r.group, r.topic, r.current,
  ]));
  if (sig === lastReferencesSig && container.childElementCount > 0) {
    lastReferences = next;
    return;
  }
  lastReferencesSig = sig;
  container.textContent = "";

  lastReferences = references || lastReferences;
  const items = lastReferences;
  el("reference-count").textContent = items.length;

  // 出てきたときの話題ごとに束ねる。会話が別の主題へ移ると、前の話題の事例が
  // そのまま残って「いまの話に関係あるのか、前の話の残りなのか」が分からなくなる。
  // 見出しを付ければ、残しつつ出どころが分かる。
  //
  // items は新しい順。話題が行ったり来たりすると同じ見出しが何度も出てしまうので、
  // 話題ごとにまとめ直す。並び順は「その話題の最新の事例がどれだけ新しいか」。
  const groups = new Map();
  items.forEach((reference) => {
    const topic = reference.topic || "その他";
    if (!groups.has(topic)) groups.set(topic, []);
    groups.get(topic).push(reference);
  });

  requestAnimationFrame(resolveHover);
  groups.forEach((entries, topic) => {
    const head = document.createElement("div");
    head.className = "ref-group";
    head.textContent =
      uiLang === "en" && topic === "前提資料" ? "Source documents" : topic;
    // その話題の事例がすべて過去のものなら、見出しも控えめにする。
    if (entries.every((e) => e.current === false)) head.classList.add("ref-group-past");
    container.appendChild(head);

    // 同じ資料から切り出した図（group が同じもの）は、枠でひとまとまりに
    // 見せる。2件以上のときだけ枠にする（1件なら note に出典があり十分）。
    const clusters = [];
    const byGroup = new Map();
    entries.forEach((entry) => {
      if (entry.group) {
        if (!byGroup.has(entry.group)) {
          const cluster = { group: entry.group, items: [] };
          byGroup.set(entry.group, cluster);
          clusters.push(cluster);
        }
        byGroup.get(entry.group).items.push(entry);
      } else {
        clusters.push({ group: "", items: [entry] });
      }
    });
    clusters.forEach((cluster) => {
      if (!cluster.group || cluster.items.length < 2) {
        cluster.items.forEach((entry) => container.appendChild(referenceCard(entry)));
        return;
      }
      const box = document.createElement("div");
      box.className = "ref-doc-group";
      const title = document.createElement("div");
      title.className = "ref-doc-group-title";
      title.textContent = cluster.group;
      title.title = cluster.group;
      box.appendChild(title);
      // 同じ資料から切り出した図は**カードデッキのように重ねて1枚ぶん**にする。
      // 図が1枚ずつ面積を取ると棚が縦に伸び、他の論文・動画が押し出される
      // （実際に指摘された）。見えるのは先頭の1枚＋枚数バッジ。クリックで
      // 開けば、マウススクロールの図めくり（armFigPaging）で残りも見られる。
      const figures = cluster.items.filter((e) => e.kind === "図" && e.media);
      const rest = cluster.items.filter((e) => !(e.kind === "図" && e.media));
      rest.forEach((entry) => box.appendChild(referenceCard(entry)));
      if (figures.length === 1) {
        box.appendChild(referenceCard(figures[0]));
      } else if (figures.length > 1) {
        const top = referenceCard(figures[0]);
        top.classList.add("ref-deck");
        // 重なって隠れた図の id も持たせる（ハイライト・吹き出しの尻尾が
        // 「デッキの中の図」を指せるように。id は正規化済みで空白を含まない）。
        top.dataset.deckRids = figures.map((e) => e.id || "").join(" ").trim();
        const badge = document.createElement("div");
        badge.className = "ref-deck-count";
        badge.textContent = t(`図 ${figures.length}枚`, `${figures.length} figs`);
        top.appendChild(badge);
        box.appendChild(top);
      }
      container.appendChild(box);
    });
  });
  refreshUserFocus();   // 作り替えた DOM にフォーカスの印を付け直す
  updateCallout();      // カードを作り替えたら、吹き出しの尻尾も引き直す
}

/* ------------------------------------------------------------------ */
/* 表示窓とカードの対応（吹き出しの尻尾）                                  */
/* ------------------------------------------------------------------ */

/*
 * 右の窓（図・動画・ページ）が**どのカードから開かれたのか**を、窓とカードを
 * 結ぶ楔形（吹き出しの尻尾）で示す。カードが並んでいると、いま見ている
 * 映像がリストのどれなのか分からなくなる（実際にそう要望された）。
 *
 * 描くのは画面全体に重ねた SVG のポリゴン1枚（pointer-events: none）。
 * 窓の右辺からカードの左辺へ向けて窄まる。z-index は窓のすぐ下なので、
 * 窓にもカードにも被らない。
 */
let calloutRid = "";          // 対応するカードの id（無ければ空）
let lastCalloutCard = null;   // .ref-showing を付けたカード

// 開いた中身からカードを特定する。カードのクリック経由なら id が直接分かる。
// AI 起動（play_video / show_figure の broadcast）は id を運ばないので、
// いま並んでいるカード（lastReferences）と url / media / 題名で照合する。
function resolveCalloutRid({ rid, title, url, media }) {
  if (rid) return rid;
  const norm = (s) => (s || "").trim().toLowerCase();
  const hit = (lastReferences || []).find(
    (r) =>
      (url && r.url && r.url === url) ||
      (media && r.media && r.media === media) ||
      (title && norm(r.title) && norm(r.title) === norm(title))
  );
  return hit ? hit.id : "";
}

function setCallout(source) {
  calloutRid = resolveCalloutRid(source || {});
  if (!calloutRid && source && (source.title || source.url || source.media)) {
    // 楔形が出ないときの切り分け用（照合に外れたのか、描画に失敗したのか）。
    console.debug("[callout] 対応するカードを特定できませんでした", source);
  }
  updateCallout();
}

function updateCallout() {
  const svg = el("figure-callout");
  if (!svg) return;
  // SVG 要素に HTMLElement の hidden プロパティは**無い**（ただの expando に
  // なり、属性が残って display:none のまま——実際に「出ない」として現れた）。
  // 必ず属性で切り替える。
  const hide = () => {
    svg.setAttribute("hidden", "");
    if (lastCalloutCard) {
      lastCalloutCard.classList.remove("ref-showing");
      lastCalloutCard = null;
    }
  };
  if (!calloutRid || el("figure-view").hidden) return hide();
  const card = findRefCard(calloutRid);
  if (!card) return hide();

  const from = el("figure-card").getBoundingClientRect();
  const cardRect = card.getBoundingClientRect();
  const panelRect = el("references").getBoundingClientRect();
  // 窓の右にカードが無い配置（重なっている等）では引かない。
  if (from.width === 0 || cardRect.left <= from.right + 4) return hide();
  // カードがスクロールで見えていない間は、リストの見えている範囲の端に
  // 窄めて「その方向にある」ことだけ示す。
  const top = Math.min(Math.max(cardRect.top, panelRect.top), panelRect.bottom - 3);
  const bottom = Math.max(Math.min(cardRect.bottom, panelRect.bottom), panelRect.top + 3);

  svg.querySelector("polygon").setAttribute(
    "points",
    `${from.right - 2},${from.top + 12} ${cardRect.left},${top} ` +
      `${cardRect.left},${bottom} ${from.right - 2},${from.bottom - 12}`
  );
  svg.removeAttribute("hidden");
  if (lastCalloutCard !== card) {
    if (lastCalloutCard) lastCalloutCard.classList.remove("ref-showing");
    card.classList.add("ref-showing");
    lastCalloutCard = card;
  }
}

/* ------------------------------------------------------------------ */
/* 共通黒板のデバッグ表示（ヘッダの「黒板」トグル）                        */
/* ------------------------------------------------------------------ */

/* サーバが AI へ instructions を送るたびに {type:"blackboard", text} が届く。
 * 表示用に整形はしない——「AI が実際に何を知っているか」をそのまま見るのが
 * 目的（別の文を組むと必ずずれる）。テキストは隠れていても保持し、
 * トグルを入れた瞬間に最新が出る。 */
let blackboardText = "";
let blackboardOn = localStorage.getItem("thoughtspace.blackboard") === "1";

function handleBlackboard(text) {
  blackboardText = text;
  if (!blackboardOn) return;
  const box = el("blackboard-text");
  // 末尾（注視・裏のタスクなど動く部分）を追いやすいよう、いちばん下まで
  // スクロールしていたときだけ追従する（読んでいる途中は動かさない）。
  const follow = box.scrollTop + box.clientHeight >= box.scrollHeight - 8;
  box.textContent = text;
  el("blackboard-stamp").textContent = new Date().toLocaleTimeString();
  if (follow) box.scrollTop = box.scrollHeight;
}

function applyBlackboardToggle() {
  el("blackboard").hidden = !blackboardOn;
  if (blackboardOn) handleBlackboard(blackboardText);
}

el("blackboard-toggle").checked = blackboardOn;
el("blackboard-toggle").addEventListener("change", (event) => {
  blackboardOn = event.target.checked;
  localStorage.setItem("thoughtspace.blackboard", blackboardOn ? "1" : "0");
  applyBlackboardToggle();
});
applyBlackboardToggle();

// カードはスクロール・再描画・ドックの開閉で動くので、位置は都度引き直す。
// interval は保険（ドックの CSS transition 中など、イベントの無い動きを追う）。
el("references").addEventListener("scroll", updateCallout, { passive: true });
window.addEventListener("resize", updateCallout);
setInterval(updateCallout, 400);

// 窓の大きさが変わったら、地図も合わせ直す。
//
// cytoscape は窓のリサイズで実寸を取り直すが pan はそのままなので、
// 地図は左右どちらかへ寄ったまま残る。連続して飛んでくるイベントなので
// 落ち着いてから1回だけ動かす。自動フィットを切っているときは、
// はみ出し・見失いの救出だけにとどめる（手で決めた視点を奪わない）。
let resizeRefitTimer = 0;
window.addEventListener("resize", () => {
  clearTimeout(resizeRefitTimer);
  resizeRefitTimer = setTimeout(() => {
    if (cy.nodes().empty()) return;
    if (el("autofit").checked) refitAfterResize();
    else if (overflowNeedsViewportFix() || mapLost()) refitAfterResize();
  }, 220);
});

function referenceCard(reference) {
  const card = document.createElement("div");
  card.className = "ref";
  // ハイライト（reference_highlight）で「いま増えたカード」を探すための印。
  card.dataset.rid = reference.id || "";
  card.dataset.kind = reference.kind || "";
  // 種類を**形**でも見分けられるようにする。絵文字だけでは一瞥で区別できない。
  // 紙もの（論文・資料・図・書籍）は角張った枠、動画は丸い枠。
  if (reference.kind === "動画") card.classList.add("ref-video");
  else if (["論文", "資料", "図", "書籍"].includes(reference.kind)) card.classList.add("ref-paper");
  // 会話から外れた事例も残す（「さっきの事例」を指せるように）が、
  // いま効いているものと見分けられるよう控えめにする。
  if (reference.current === false) card.classList.add("ref-past");

  card.title = `${reference.title}（${reference.kind}）\n${reference.note}`;

  const icon = document.createElement("div");
  icon.className = "ref-icon";
  const videoThumbId = youtubeId(reference.url);
  if (videoThumbId && !reference.media) {
    // YouTube はそのビデオのサムネイルを出す。▶️ の絵文字だけでは
    // どの動画か分からない。画像は YouTube の公開サムネイル API。
    card.classList.add("ref-media");
    const thumb = document.createElement("img");
    // mqdefault が無い動画もある。hqdefault → 絵文字と段階的に落とす。
    thumb.src = `https://i.ytimg.com/vi/${encodeURIComponent(videoThumbId)}/mqdefault.jpg`;
    thumb.alt = reference.title;
    let attempt = 0;
    thumb.addEventListener("error", () => {
      attempt += 1;
      if (attempt === 1) {
        thumb.src = `https://i.ytimg.com/vi/${encodeURIComponent(videoThumbId)}/hqdefault.jpg`;
      } else {
        icon.textContent = REFERENCE_ICON["動画"];
        card.classList.remove("ref-media");
      }
    });
    icon.appendChild(thumb);
  } else if (reference.media) {
    // 画像資料と、資料から切り出した図は中身そのものを見せる。
    // 題名だけでは何の図か分からないし、指して話す対象にもならない。
    card.classList.add("ref-media");
    const media = `/media/${encodeURIComponent(reference.media)}`;
    const thumb = document.createElement("img");
    thumb.src = media;
    thumb.alt = reference.title;
    icon.appendChild(thumb);
    // サムネイルでは読めないので、押したらその場で大きく出す。
    // 別タブに飛ばすと会話の画面から離れてしまう。
    card.classList.add("ref-openable");
    card.addEventListener("click", () => {
      showFigure({ media: reference.media, title: reference.title,
                   note: reference.note, rid: reference.id, origin: "user" });
      // 資料本体のカードならページ送り、図のカードなら**図めくり**を有効にする
      // （カードは先頭数枚しか並ばないので、残りの図はめくって見る）。
      if (reference.kind === "資料") armDocPaging(reference.title);
      else if (reference.kind === "図") armFigPaging(reference);
    });
  } else {
    icon.textContent = REFERENCE_ICON[reference.kind] || "\u{1F50E}";
  }

  // YouTube はカードを押すとその場で再生する。図と同じ窓を使う。
  const videoId = youtubeId(reference.url);
  if (videoId) {
    card.classList.add("ref-openable");
    card.addEventListener("click", () =>
      showVideo({
        id: videoId,
        title: reference.title,
        note: reference.note,
        url: reference.url,
        gesture: true,   // クリック＝ジェスチャなので音付きで始められる
        rid: reference.id,
      })
    );
  } else if (reference.kind === "動画" && reference.url) {
    // 「動画」なのに視聴 URL でない（チャンネル・検索結果など）。
    // 画面内では再生しようがないので、押したら外部で開く（死んだカードにしない）。
    card.classList.add("ref-openable");
    card.addEventListener("click", () => {
      window.open(reference.url, "_blank", "noopener");
      // 右の窓は開かない（set_viewing は使えない）が、開いた事実は記録に残す。
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify({
          type: "control", action: "note_open",
          value: { title: reference.title },
        }));
      }
    });
  } else if (reference.url && !reference.media) {
    // ウェブページ（検索で見つけた論文など）は、押すとページの画像を
    // その場で見せる。サーバがヘッドレスブラウザで1枚写してくる。
    // 動かないただの画像だが、会話の画面から離れずに中身を確かめられる。
    card.classList.add("ref-openable");
    card.addEventListener("click", async () => {
      // URL カードは**まず常に PDF として開けるか試す**。URL の見た目
      // （.pdf / arxiv）で判定すると、出版社の DOI リンクのように実体は
      // PDF なのに画面写真になる経路が残る（「経由を問わず同じに」と
      // 指摘された）。サーバ側は中身の %PDF で判定するので確実で、
      // PDF でなければ ok:false が返って従来のプレビューへ落ちる。
      showToast(t("取得しています…", "Fetching…"), 0);
      try {
        const response = await fetch("/pdfpreview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: reference.url }),
        });
        const result = await response.json();
        if (result.ok) {
          el("doc-toast").hidden = true;
          showFigure({
            media: result.media,
            title: reference.title,
            note: reference.note,
            url: reference.url,
            rid: reference.id,
            origin: "user",
          });
          if (result.pages > 1) {
            setDocPaging({ title: result.key, page: result.page, pages: result.pages });
          }
          return;
        }
      } catch (error) { /* 従来のプレビューへ */ }
      showToast(t("ページを取得しています…", "Capturing the page…"), 0);
      try {
        const response = await fetch("/preview", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ url: reference.url }),
        });
        const result = await response.json();
        if (result.ok && result.embed) {
          // 埋め込めるページは生のまま出す（同意・広告・スクロールを
          // ユーザーが直接操作できる）。
          el("doc-toast").hidden = true;
          showWebPage({
            url: result.embed,
            title: reference.title,
            note: reference.note,
            rid: reference.id,
            origin: "user",
          });
        } else if (result.ok) {
          el("doc-toast").hidden = true;
          showFigure({
            media: result.media,
            title: reference.title,
            note: reference.note,
            url: reference.url,
            rid: reference.id,
            origin: "user",
          });
        } else {
          // 写せないページ（要ログイン等）は、外で開く道を残す。
          showToast(result.error || t("画像にできませんでした", "Could not capture it"));
        }
      } catch (error) {
        showToast(t("取得に失敗しました", "Failed to capture"));
      }
    });
  }

  const body = document.createElement("div");
  const title = document.createElement("div");
  title.className = "ref-title";
  if (videoId) {
    // 動画は題を押してもその場で再生（外部タブに飛ばさない）。
    title.textContent = reference.title;
  } else if (reference.url) {
    // 出典があるものは開けるようにする。「調べてきた事例」と
    // 「言い出しただけの例示」の違いが、リンクの有無で一目で分かる。
    const link = document.createElement("a");
    link.href = reference.url;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = reference.title;
    // 題のリンクは外部で開く。カード本体のクリック（画面内プレビュー）に
    // 巻き込まれないよう、伝播だけ止める。
    link.addEventListener("click", (event) => event.stopPropagation());
    title.appendChild(link);
  } else {
    title.textContent = reference.title;
  }

  const kind = document.createElement("div");
  kind.className = "ref-kind";
  kind.textContent = uiLang === "en" ? (EN_KIND[reference.kind] || reference.kind) : reference.kind;
  // 検索で裏付けを取ったものは区別する。会話から出た例示と、
  // 実際に調べてきたものでは信頼の度合いが違う。
  if (reference.source === "web") {
    card.classList.add("ref-web");
    const badge = document.createElement("span");
    badge.className = "ref-badge";
    badge.textContent = t("検索", "web");
    kind.append(" ", badge);
  }

  const note = document.createElement("div");
  note.className = "ref-note";
  note.textContent = reference.note;
  note.title = reference.note;   // 2行に丸めたときの全文（ツールチップ）

  body.append(title, kind, note);
  card.append(icon, body);
  // 注視の検出は resolveHover（座標からの解決）に一本化。ここに mouseenter を
  // 足さないこと（凍結中の古い DOM の closure が、いま指していない参照を送る）。
  return card;
}

/* ------------------------------------------------------------------ */
/* 会話の要約（左パネル上段）                                            */
/* ------------------------------------------------------------------ */

/* 追記されていく議事録。サーバ（graph.summary_lines）が状態の持ち主で、
 * ここは受け取った行を積むだけ。スナップショットで全量、パッチで増分が届く。 */

function summaryLine(text) {
  const line = document.createElement("div");
  line.className = "sum-line";
  line.textContent = text;
  return line;
}

function renderSummary(lines) {
  const box = el("summary");
  box.replaceChildren(...(lines || []).map(summaryLine));
  box.scrollTop = box.scrollHeight;
}

function appendSummary(lines) {
  if (!lines || !lines.length) return;
  const box = el("summary");
  // 読み返している最中（上へスクロール中）は末尾へ飛ばさない
  const following = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  lines.forEach((text) => box.appendChild(summaryLine(text)));
  if (following) box.scrollTop = box.scrollHeight;
}

/* ------------------------------------------------------------------ */
/* 発話の記録                                                           */
/* ------------------------------------------------------------------ */

const TRANSCRIPT_MAX = 60;

/* 進行中の発話の吹き出し（話者ごとに1つ）。確定したら appendUtterance が
 * 正式な吹き出しに置き換える。これが無いと、長い発言の間、左のリストは
 * ずっと沈黙する（「更新されなくなる」と報告された）。 */
const liveBubbles = {};

function updateLiveUtterance(role, text) {
  const container = el("transcript");
  let line = liveBubbles[role];
  if (!line || !line.isConnected) {
    line = document.createElement("div");
    line.className = `line ${role === "user" ? "line-user" : "line-agent"} line-live`;
    const body = document.createElement("div");
    body.className = "line-text";
    body.title = role === "user" ? t("あなた（発話中）", "You (speaking)") : t("AI（発話中）", "AI (speaking)");
    line.append(body);
    container.appendChild(line);
    liveBubbles[role] = line;
  }
  // 確定した吹き出しが割り込んだら、育っている吹き出しは常に末尾へ
  if (line !== container.lastElementChild) container.appendChild(line);
  // 本物の書き起こしが届いたら「聞き取り中」の印は外す
  // （showListeningBubble はこの後に付け直す）。
  line.classList.remove("line-listening");
  line.firstChild.textContent = text;
  container.scrollTop = container.scrollHeight;
}

function removeLiveUtterance(role) {
  const line = liveBubbles[role];
  if (line && line.isConnected) line.remove();
  delete liveBubbles[role];
}

/* 「聞き取り中」のプレースホルダ吹き出し。
 *
 * ユーザーの書き起こしは発話が終わってからまとめて届くことが多く、
 * 喋っている間は左パネルに何も出ない——「入力できているか不安になる」と
 * 実際に報告された。VAD の {type:"speaking"} は話し始めた瞬間に届くので、
 * それで 🎤… の吹き出しを即座に出し、書き起こし（partial / 確定）が
 * 届いたら通常の経路がそのまま置き換える。 */
let listeningTimer = null;

function showListeningBubble() {
  const line = liveBubbles.user;
  // すでに文字が育っている吹き出しがあるなら邪魔しない
  if (line && line.isConnected && !line.classList.contains("line-listening")) return;
  updateLiveUtterance("user", "🎤 …");
  liveBubbles.user.classList.add("line-listening");
  clearTimeout(listeningTimer);
}

function settleListeningBubble() {
  // 発話が止まった。書き起こしは数秒遅れて届くので少し待ち、
  // それでも来なければ（無音・ノイズの誤検知）プレースホルダを片付ける。
  clearTimeout(listeningTimer);
  listeningTimer = setTimeout(() => {
    const line = liveBubbles.user;
    if (line && line.isConnected && line.classList.contains("line-listening")) {
      removeLiveUtterance("user");
    }
  }, 5000);
}

function appendUtterance(role, text) {
  removeLiveUtterance(role);   // 育っていた吹き出しを確定版で置き換える
  const container = el("transcript");
  const line = document.createElement("div");
  // ショートメッセージ風: AI は左、あなたは右。位置が話者を表す。
  line.className = `line ${role === "user" ? "line-user" : "line-agent"}`;

  const body = document.createElement("div");
  body.className = "line-text";
  body.textContent = text;
  body.title = role === "user" ? t("あなた", "You") : "AI";

  line.append(body);
  container.appendChild(line);

  while (container.children.length > TRANSCRIPT_MAX) container.firstChild.remove();
  container.scrollTop = container.scrollHeight;
}

/* システム通知の吹き出し。会話の吹き出しと区別できる形（中央寄せ・薄い枠）で
 * 左のリストに積む。「ビデオが見つかりました」等は声で割り込む代わりにこれが基本。 */
function appendNotice(text) {
  const container = el("transcript");
  const line = document.createElement("div");
  line.className = "line line-notice";
  const body = document.createElement("div");
  body.className = "line-text notice-text";
  body.textContent = text;
  line.append(body);
  container.appendChild(line);
  while (container.children.length > TRANSCRIPT_MAX) container.firstChild.remove();
  container.scrollTop = container.scrollHeight;
}

function hideHintIfPopulated() {
  el("hint").classList.toggle("hidden", cy.nodes().length > 0);
}

/* ------------------------------------------------------------------ */
/* メッセージ処理                                                       */
/* ------------------------------------------------------------------ */

function handleSnapshot(message) {
  cy.elements().remove();
  cy.add(message.nodes.map((n) => ({ group: "nodes", data: nodeData(n) })));
  // 束ねた線の印は差分と同じ経路で付ける。ここで付け忘れると、
  // 途中から開いたブラウザだけ関係名が出ない。
  message.edges
    .filter((e) => cy.getElementById(e.source).nonempty() && cy.getElementById(e.target).nonempty())
    .forEach((e) => markBundled(cy.add({ group: "edges", data: e }), e));
  applyNesting();
  setTopic(message.main_topic);
  setKeyPointsTitle(message.key_points_title || "");
  applyFocus(message.focus);
  updateTiers();
  renderReferences(message.references);
  if (message.pinned_points) pinnedPoints = message.pinned_points;
  renderKeyPoints(message.key_points);
  renderSummary(message.summary);
  setMeters(message);
  hideHintIfPopulated();
  // スナップショットのノードは座標を持たないので、散らした状態から組み直す。
  if (cy.nodes().length) runLayout(true);
}

function handlePatch(message) {
  const added = upsertNodes(message.nodes_upsert || []);
  upsertEdges(message.edges_upsert || []);
  // 位置決めはエッジを足した後。繋がる相手が分かってからでないと、
  // 新しいノードの置き場所が決まらない。
  if (added.length) placeNewNodes(added);
  removeElements(message.edges_remove || []);
  removeElements(message.nodes_remove || []);
  setTopic(message.main_topic);
  setKeyPointsTitle(message.key_points_title || "");
  applyFocus(message.focus);
  // 焦点が移れば中心に残すノードも入れ替わる。
  const tiersChanged = updateTiers();
  renderReferences(message.references);
  if (message.pinned_points) pinnedPoints = message.pinned_points;
  renderKeyPoints(message.key_points);
  appendSummary(message.summary_append);
  setMeters(message);
  hideHintIfPopulated();

  added.forEach((id) => pendingNewNodes.add(id));

  // 削除だけでは組み直さない。
  //
  // 抜けた場所は穴のまま残るが、そのために地図全体を動かす方が視認性を損なう。
  // どうせ次に概念が増えたときに整うので、そこまで待つ。
  // 箇条書きモードは箱の実寸（ラベル・重要度で変わる）が並びを決めるので、
  // 構造が変わらない更新でも組み直す。位置が同じなら何も動かない（決定的な
  // 再計算）ので、余計な揺れにはならない。
  const structureChanged =
    added.length > 0 || tiersChanged || (message.edges_upsert || []).length > 0
    || ((message.nodes_upsert || []).length > 0 && outlineMode());
  if (structureChanged) scheduleLayout();
}

/* ------------------------------------------------------------------ */
/* WebSocket（切断しても勝手に繋ぎ直す）                                 */
/* ------------------------------------------------------------------ */

let socket = null;
let reconnectDelay = 500;
let searching = false;
// 資料の読み直し（consult_document）。検索と同じく数秒かかる。
let consulting = false;
// AI が自分で資料を読み込んでいる（load_document）。数十秒かかる。
let loadingDoc = false;

function connect() {
  socket = new WebSocket(`ws://${location.host}/ws`);

  socket.onopen = () => {
    reconnectDelay = 500;
    setStatus("live", t("接続済み", "Connected"));
    // 切断中に終わったタスクの done は届かない。回りっぱなしのスピナーを
    // 残さないよう、繋ぎ直したら一覧を作り直す（動いていれば start が来る）。
    clearTasks();
  };

  socket.onmessage = (event) => {
    // 1通の処理中の例外で画面全体を止めない。以前、未定義関数の参照が
    // パッチのたびに投げられ、レイアウトが二度と走らず地図が崩れたまま
    // になった（サーバ側 _dispatch と同じ理由の防御。エラーは console へ）。
    try {
      dispatchMessage(JSON.parse(event.data));
    } catch (error) {
      console.error("[thoughtspace] メッセージ処理に失敗:", error);
    }
  };

  socket.onclose = () => {
    // 終了処理に入っていれば、切断は想定どおり。再接続を装わない。
    if (!el("farewell").hidden) {
      setStatus("", t("終了しました", "Session ended"));
      return;
    }
    setStatus("", t("切断 — 再接続中…", "Disconnected — reconnecting…"));
    setTimeout(connect, reconnectDelay);
    reconnectDelay = Math.min(reconnectDelay * 2, 5000);
  };

  socket.onerror = () => socket.close();
}

// ライブ（WebSocket）とリプレイ（replay_session.py の記録）の両方が
// 同じ経路で画面を動かす。ここをモジュールスコープに置いてあるのは
// リプレイから呼ぶため。
const dispatchMessage = (message) => {
    // 全体一時停止（⌘S）中は、画面を変えるメッセージを保留する。素通しは
    // 3種だけ: control_state（解除の指示そのものがここで届く）・closing
    // （セッション終了は見せる）・request_snapshot（応答を待つ側がいて、
    // 保留すると ScreenBridge がタイムアウトまで待たされる）。
    if (screenFrozen && message.type !== "control_state"
        && message.type !== "closing" && message.type !== "request_snapshot") {
      frozenQueue.push(message);
      return;
    }
    if (message.type === "snapshot") handleSnapshot(message);
    else if (message.type === "patch") handlePatch(message);
    else if (message.type === "status") {
      if (message.searching !== undefined) searching = message.searching;
      if (message.consulting !== undefined) consulting = message.consulting;
      if (message.loading !== undefined) loadingDoc = message.loading;
      if (message.extracting !== undefined) {
        updateExtractRow(Boolean(message.extracting), message.model || "");
      }
      // 何が走っているかの中身は左下のサブプロセス一覧（#tasks）が受け持つ。
      // ヘッダに「◯◯を検索中」まで出すと表示が重複する（実際に指摘された）
      // ので、ここは接続状態の文字と、忙しさを示す点の明滅だけにする。
      const busy = searching || loadingDoc || consulting || Boolean(message.extracting);
      setStatus(busy ? "busy" : "live", t("接続済み", "Connected"));
    } else if (message.type === "request_snapshot") {
      sendSnapshot(message.id);
    } else if (message.type === "documents") {
      renderDocuments(message.documents);
    } else if (message.type === "closing") {
      showFarewell(message);
    } else if (message.type === "references") {
      renderReferences(message.references);
    } else if (message.type === "utterance") {
      appendUtterance(message.role, message.text);
    } else if (message.type === "notice") {
      appendNotice(message.text);
    } else if (message.type === "utterance_partial") {
      updateLiveUtterance(message.role, message.text);
    } else if (message.type === "mention") {
      applyMention(message.role, message.ids);
    } else if (message.type === "key_point") {
      applyKeyPointFocus(message.role, message.index);
    } else if (message.type === "blackboard") {
      handleBlackboard(message.text || "");
    } else if (message.type === "reference_highlight") {
      highlightReferences(message.ids);
    } else if (message.type === "play_video") {
      // AI が「再生して」に応えたとき。カードを押したのと同じ経路。
      const id = youtubeId(message.url);
      if (id) showVideo({ id, title: message.title, note: message.note, url: message.url });
    } else if (message.type === "key_points") {
      // 話者が「これから話す項目」を宣言した。抽出を待たずにその場で出す。
      renderKeyPoints(message.key_points);
      setKeyPointsTitle(message.title || "");
      if (message.main_topic) setTopic(message.main_topic);
    } else if (message.type === "orbital") {
      handleOrbital(message);
    } else if (message.type === "show_diagram") {
      showDiagram(message);
    } else if (message.type === "show_svg") {
      showSvgGraphic(message);
    } else if (message.type === "show_table") {
      showTable(message);
    } else if (message.type === "show_figure") {
      showFigure(message);
      // AI が開いた表示（show_page / show_figure / consult の自動表示）にも
      // ページ送りを付ける。「開き方によってめくれたりめくれなかったり」の
      // 不統一を無くす（実際に指摘された）。
      if (message.paging && message.paging.pages > 1) {
        setDocPaging({
          kind: message.paging.kind === "figures" ? "figures" : "",
          title: message.paging.title,
          page: message.paging.page || 1,
          pages: message.paging.pages,
        });
      }
    } else if (message.type === "speaking") {
      // webrtc モードでは音声がブラウザ⇄OpenAI 直結なので、サーバの
      // 判定（転写ベース・数秒遅れ）よりローカルの実音声レベル
      // （webrtc_audio.js → noemiaLocalSpeaking）が正確。二重駆動で
      // 明滅させない。
      if (window.noemiaFrontend !== "webrtc") {
        setSpeakingUI(message.role, message.active);
        // 話し始めた瞬間に「聞き取り中」の吹き出しを出す（書き起こしは
        // 発話後にまとめて届くため、これが無いと喋っている間は無反応に見える）
        if (message.role === "user") {
          if (message.active) showListeningBubble();
          else settleListeningBubble();
        }
      }
    } else if (message.type === "mic_muted_alert") {
      showMicAlert();
    } else if (message.type === "task") {
      handleTask(message);
    } else if (message.type === "pin") {
      // ノードのピン状態。破線リング（node[?pinned] スタイル）と
      // ラベルの 📌（refreshPinBadge）が切り替わる
      const node = cy.getElementById(message.id);
      if (node.nonempty()) {
        node.data("pinned", Boolean(message.pinned));
        refreshPinBadge(node);
      }
      // 箇条書きのグループ枠にも写す（箱のタップでピンした直後、次の
      // レイアウトを待たずに破線が出る）
      const box = cy.getElementById(OUTLINE_BOX_PREFIX + message.id);
      if (box.nonempty()) box.data("pinned", message.pinned ? 1 : 0);
    } else if (message.type === "pinned_points") {
      pinnedPoints = message.texts || [];
      renderKeyPoints(lastKeyPoints);
    } else if (message.type === "close_display") {
      // AI が「ビデオを消して」に応えたとき、または議論が離れた自動判定。
      // stow 付きなら捨てずに下のドックへしまう（チップから戻せる）。
      // どちらも hideFigure に合流するので、動画の停止・ドック解除・
      // set_viewing(null) までまとめて片付く。
      if (!(message.stow && stowDisplay(message.how || "auto"))) hideFigure();
    } else if (message.type === "reopen_display") {
      // AI が「さっきの図をもう一度」に応えたとき。ドックのチップを探して戻す。
      reopenDisplayByTitle(message.title || "");
    } else if (message.type === "user_gaze") {
      // 記録の再生（replay_session.py）だけで届く: 記録時にユーザーの
      // カーソルが指していた対象。ライブと同じハイライトを付け直す。
      applyReplayGaze(message.target || null);
    } else if (message.type === "caption") {
      handleCaption(message);
    } else if (message.type === "control_state") {
      setEffortUI(message.reasoning_effort, false);
      // --frontend webrtc: 会話音声はブラウザ⇄OpenAI 直結。サーバーの
      // 告知(frontend フィールド)で音声層を張り、ミュート・⏸ を
      // ブラウザ側のトラックにも反映する(webrtc_audio.js)。
      if (message.frontend === "webrtc" && window.NoemiaWebRTC) {
        window.noemiaFrontend = "webrtc";
        NoemiaWebRTC.start();
      }
      if (window.noemiaFrontend === "webrtc" && window.NoemiaWebRTC) {
        if (message.mic_muted !== undefined) NoemiaWebRTC.setMicMuted(Boolean(message.mic_muted));
        if (message.paused !== undefined) NoemiaWebRTC.setPaused(Boolean(message.paused));
      }
      if (message.mic_muted !== undefined) setMicUI(message.mic_muted);
      if (message.paused !== undefined) setPauseUI(message.paused);
      if (message.announce_mode !== undefined) setAnnounceUI(message.announce_mode);
      if (message.audio_devices) populateDeviceSelects(message.audio_devices);
      if (message.voice_options) populateVoiceSelect(message.voice_options, message.voice);
      if (message.lang) applyLanguage(message.lang);
      if (message.condition) applyCondition(message.condition);
      if (message.participation) applyParticipation(message.participation);
      if (message.started_at) startSessionClock(message.started_at, message.countdown_minutes);
      if (message.layout_mode) applyServerLayout(message.layout_mode);
      // 最後に凍結。解除のときはここで保留分がまとめて適用される。
      if (message.frozen !== undefined) setFrozenUI(Boolean(message.frozen));
    }
  };

/* ------------------------------------------------------------------ */
/* 操作                                                                */
/* ------------------------------------------------------------------ */

function buildLegend() {
  const legend = el("legend");
  legend.textContent = "";   // 言語切り替えで作り直せるように
  Object.entries(TYPE_STYLE).forEach(([key, { color, legend: label }]) => {
    const row = document.createElement("div");
    row.className = "legend-item";
    const swatch = document.createElement("span");
    swatch.className = "legend-swatch";
    swatch.style.background = color;
    row.append(swatch, document.createTextNode(
      uiLang === "en" ? (EN_LEGEND[key] || label) : label
    ));
    legend.appendChild(row);
  });
}

buildLegend();

// いまカーソルが乗っている地図のノード。mouseover/mouseout のイベント順が
// 逆転しても（B に入ってから A を出る）、後から来た A の mouseout が
// B の注視を消さないための台帳。
let cyHoverNodeId = null;

cy.on("mouseover", "node", (event) => {
  const node = event.target;
  if (node.data("outlineBox")) return;   // グループ枠は注視の的にしない（タップ専用）
  cyHoverNodeId = node.id();
  hoveredNodeLabel = node.data("label");   // cursor 欄の即時表示用
  cy.nodes(".gazed").removeClass("gazed");
  // ホバー中のノードは**動かさない**。話しているうちにレイアウトが走って
  // 指し先が滑っていくと、「このノード」の指す物が変わってしまう。
  cy.nodes(":locked").unlock();
  node.lock();
  node.addClass("gazed");
  enterGaze({
    kind: "concept",
    label: node.data("label"),
    summary: node.data("summary") || "",
  });
  updateGazeDebug(`ノード「${node.data("label")}」`);
  // 指しているものが帯へ落ちると、指した先が消える。中心に留める。
  if (updateTiers()) scheduleLayout();
});
cy.on("mouseout", "node", (event) => {
  if (event.target.data("outlineBox")) return;   // mouseover と対称に無視
  event.target.removeClass("gazed");
  event.target.unlock();
  // すでに別のノードへ移った後に届いた古い mouseout は、見た目の後始末
  // だけして注視には触れない（新しいノードの注視が消され、古い指し先が
  // 「いま指しているもの」として残る誤認識になっていた）。
  if (event.target.id() !== cyHoverNodeId) return;
  cyHoverNodeId = null;
  hoveredNodeLabel = "";
  leaveGaze();
});

// URL から読み込んだ資料のノードは、**ダブルタップ**で元の資料を開く
// （シングルタップはピンに使う。地図の上の四角が外の実体への入口になる）。
cy.on("dbltap", "node[url]", (event) => {
  const url = event.target.data("url");
  if (url) window.open(url, "_blank", "noopener");
});

// シングルタップ = ピンのトグル（「とくに重要な論点」の印）。
// ピンされたノードは破線リングが付き、地図から消えにくくなる
// （不滅ではない）。まとめ・instructions にも「必ず拾うもの」として渡る。
/* ------------------------------------------------------------------ */
/* 右クリックメニュー（ノード・箱をドックへしまう）                       */
/* ------------------------------------------------------------------ */

/* 「この論点はもう画面に要らない」をユーザーが明示するための口。
 * しまい先は既存のドック（下の帯）で、graph の知識は消さない（AI は
 * 覚えたまま・話題が戻れば普通に言及される）。明示的にしまったものは
 * noemaDismissed が立ち、言及・アンカーでも自動では板に戻らない。
 * 戻すのはドックのチップのクリックだけ（renderPeriphery）。 */
const ctxMenuEl = document.createElement("div");
ctxMenuEl.id = "ctx-menu";
ctxMenuEl.hidden = true;
document.body.appendChild(ctxMenuEl);

function hideCtxMenu() {
  ctxMenuEl.hidden = true;
}

/* items = [{label, run}]。地図のノードにもドックのチップにも使う。 */
function showCtxMenu(items, x, y) {
  ctxMenuEl.textContent = "";
  items.forEach(({ label, run }) => {
    const item = document.createElement("div");
    item.className = "ctx-item";
    item.textContent = label;
    item.addEventListener("click", (e) => {
      e.stopPropagation();
      hideCtxMenu();
      run();
    });
    ctxMenuEl.appendChild(item);
  });
  ctxMenuEl.hidden = false;
  // 画面からはみ出さないように置く（メニューは小さいので簡易クランプ）。
  const mw = ctxMenuEl.offsetWidth || 180;
  const mh = ctxMenuEl.offsetHeight || 32;
  ctxMenuEl.style.left = `${Math.min(x, window.innerWidth - mw - 8)}px`;
  ctxMenuEl.style.top = `${Math.min(y, window.innerHeight - mh - 8)}px`;
}

cy.on("cxttap", "node", (event) => {
  if (experimentCondition !== "c3") return;   // 実験条件では地図操作ごと無効
  const node = event.target;
  if (node.isParent()) return;                          // 入れ子の枠は対象外
  if (node.id() === OUTLINE_MISC_ID) return;            // 仮の大項目は対象外
  if (node.data("outlineGhost") && !node.data("outlineBox")) return;
  const rp = event.renderedPosition || { x: 0, y: 0 };
  const rect = cy.container().getBoundingClientRect();
  const isBox = Boolean(node.data("outlineBox"));
  showCtxMenu([{
    label: isBox
      ? t("この箱をドックへしまう", "Send this box to the dock")
      : t("ドックへしまう", "Send to the dock"),
    run: () => { if (node.inside()) dismissToDock(node); },
  }], rect.left + rp.x, rect.top + rp.y);
});
cy.on("cxttap", (event) => {
  if (event.target === cy) hideCtxMenu();
});
cy.container().addEventListener("contextmenu", (e) => e.preventDefault());
window.addEventListener("mousedown", (e) => {
  if (!ctxMenuEl.contains(e.target)) hideCtxMenu();
});
window.addEventListener("keydown", (e) => {
  if (e.key === "Escape") hideCtxMenu();
});

function dismissNoteSend(labels, restored) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  socket.send(JSON.stringify({
    type: "control", action: "note_dismiss",
    value: { labels, restored },
  }));
}

/* ノード（または箱＝グループ全体）をドックへしまう。 */
function dismissToDock(target) {
  let members;
  if (target.data("outlineBox")) {
    const rootId = target.id().slice(OUTLINE_BOX_PREFIX.length);
    if (!rootId || rootId === OUTLINE_MISC_ID) return;
    members = cy.nodes().filter((n) =>
      !n.isParent() && !n.data("outlineBox") && !n.data("outlineGhost")
      && (n.id() === rootId || outlineRootOf(n.id()) === rootId));
  } else {
    members = cy.collection().union(target);
  }
  if (members.empty()) return;
  members.forEach((n) => {
    n.scratch("noemaDocked", 1);
    n.scratch("noemaDismissed", 1);
    outlineRetiredAt.delete(n.id());
    n.removeClass("outline-retired");
  });
  dismissNoteSend(members.map((n) => String(n.data("label") || "").slice(0, 80)), false);
  updateTiers();      // ドック（帯）のチップに載せる
  runCompactPass();   // 空いた席を詰める（沈黙中でも1回だけ）
}

/* ドックのチップから板へ戻す（renderPeriphery から呼ばれる）。 */
function restoreFromDock(node) {
  if (node.removed()) return;   // graph から消えた実体は戻せない
  node.removeScratch("noemaDismissed");
  node.removeScratch("noemaDocked");
  node.removeClass("outline-retired");
  // ネットワークモードでは帯のノードをアンカー選定が拾わないため、
  // 「呼び戻し」の刻印で CENTRAL_HOLD_MS のあいだ中心に招き入れる
  // （updateTiers の recall 枝）。復帰の置き直し・出現待ちは従来の
  // 帯→中心の経路がそのまま面倒を見る。
  node.scratch("noemaRecall", Date.now());
  dismissNoteSend([String(node.data("label") || "").slice(0, 80)], true);
  updateTiers();
  runCompactPass();
  // 保険: レイアウトの都合（沈黙ゲート・出現待ちの解除漏れ）で
  // 隠れたまま残ったら、1.5 秒後に必ず出す。「戻すを押しても戻らない」
  // （実際に報告された）は、押した本人が見ている前で起きる失敗なので、
  // 黙って待たない。
  setTimeout(() => {
    if (node.removed()) return;
    if (node.hasClass("entering") || node.hasClass("peripheral")) {
      node.removeClass("entering peripheral");
      clearFade(node);
      node.connectedEdges().removeClass("entering");
      scheduleLayout();
    }
  }, 1500);
}

cy.on("tap", "node", (event) => {
  if (experimentCondition !== "c3") return;   // 実験条件では指さし系ごと無効
  const node = event.target;
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  // 箇条書きのグループ枠のタップ＝その大項目（見出しノード）のピン。
  // 「この箱の議論に注力したい」の受け皿。仮の大項目（現状の論点）は
  // graph に無い画面だけのノードなのでピンできない。
  if (node.data("outlineBox")) {
    const rootId = node.id().slice(OUTLINE_BOX_PREFIX.length);
    if (!rootId || rootId === OUTLINE_MISC_ID) return;
    socket.send(JSON.stringify({
      type: "control",
      action: "toggle_pin",
      target: { kind: "concept", id: rootId },
    }));
    return;
  }
  if (node.isParent()) return;                // 入れ子の枠は対象外
  // graph からもう消えている行（引退して薄く残っている表示専用の行）は、
  // サーバに実体が無く toggle_pin が空振りする（「ピンできない場面がある」
  // と実際に報告された）。**ローカルピン**で応える: 破線の印・薄さの解除・
  // ドック行きの免除は画面側の状態だけで成立する（graph に無い以上、
  // もう減衰もしないので、サーバ側の不滅化は不要）。
  if (outlineRetiredAt.has(node.id())) {
    const on = !node.data("pinned");
    node.data("pinned", on ? 1 : 0);
    refreshPinBadge(node);
    node.toggleClass("outline-retired", !on);   // マークした行は薄くしない
    return;
  }
  socket.send(JSON.stringify({
    type: "control",
    action: "toggle_pin",
    target: { kind: "concept", id: node.id() },
  }));
});

/* ------------------------------------------------------------------ */
/* 画面のスナップショット                                                */
/* ------------------------------------------------------------------ */

/*
 * AI が「画面を見たい」と言ってきたときに、地図を画像にして返す。
 *
 * テキストで渡している状態（話題・概念の一覧）では、配置や大きさ、
 * どれが中心にあるかといった空間的な情報が落ちる。同じ地図を見ている
 * という前提で話す以上、AI 側も同じものを見られる必要がある。
 */
function sendSnapshot(id) {
  if (!socket || socket.readyState !== WebSocket.OPEN) return;
  let image = "";
  try {
    // 大きすぎると転送も解析も重いので、幅を抑えて書き出す。
    image = cy.png({ output: "base64uri", bg: "#0d1016", full: true, maxWidth: 1400 });
  } catch (error) {
    console.warn("スナップショットを作れませんでした", error);
  }
  socket.send(JSON.stringify({ type: "snapshot", id, image }));
  showToast(t("AI が画面を確認しました", "The AI looked at the screen"), 2500);
}

/* ------------------------------------------------------------------ */
/* 資料の読み込み（ドラッグ&ドロップ）                                    */
/* ------------------------------------------------------------------ */

/*
 * 画面のどこに落としても受ける。資料を読ませたい人は、地図のどこに
 * 落とすべきか考えたくない。
 *
 * dragenter/dragleave は子要素をまたぐたびに発火するので、素朴に数えると
 * 表示が点滅する。深さを数えて 0 になったときだけ閉じる。
 */
let dragDepth = 0;

function showToast(text, holdMs = 4000) {
  const toast = el("doc-toast");
  toast.textContent = text;
  toast.hidden = false;
  clearTimeout(showToast.timer);
  if (holdMs) showToast.timer = setTimeout(() => (toast.hidden = true), holdMs);
}

function describeDocument(result) {
  if (result.is_image)
    return t(`資料を読み込みました: ${result.title}（画像）`,
             `Loaded: ${result.title} (image)`);
  const pages = result.pages
    ? t(`・${result.pages}ページ`, `, ${result.pages} pages`)
    : "";
  return t(
    `資料を読み込みました: ${result.title}（${result.chars.toLocaleString()}文字${pages}）`,
    `Loaded: ${result.title} (${result.chars.toLocaleString()} chars${pages})`
  );
}

async function sendDocument(label, request) {
  showToast(t(`${label}を読んでいます…`, `Reading ${label}…`), 0);
  try {
    const response = await fetch(request.url, request.init);
    const result = await response.json();
    if (result.ok) showToast(describeDocument(result));
    else showToast(result.error || t("読み込めませんでした", "Could not load it"));
  } catch (error) {
    showToast(t("読み込みに失敗しました", "Failed to load"));
  }
}

async function uploadDocument(file) {
  const form = new FormData();
  form.append("file", file, file.name);
  await sendDocument(`「${file.name}」`, {
    url: "/upload",
    init: { method: "POST", body: form },
  });
}

/* URL を資料として読み込む。
 *
 * ファイルをドロップするのと同じ棚に入る。違うのは、中身をブラウザから
 * 送るか、サーバが取りに行くかだけ。ローカルパスは受け付けない
 * （サーバ側でも弾いているが、無駄な往復をしない）。 */
async function fetchDocument(url) {
  await sendDocument(`${url}`, {
    url: "/fetch",
    init: {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
    },
  });
}

/* 貼り付け・ドロップされた**生のテキスト**を資料として渡す。
 *
 * 論文の一節・メールの本文・メモなど、ファイルになっていない文章も
 * 議論の足場にしたい（実際に要望された）。新しいサーバ経路は作らず、
 * ブラウザ側で .txt / .md のファイルに包んで /upload に流す——ドロップした
 * ファイルと同じ入口（DocumentShelf）に合流するので、要旨・棚のカード・
 * 短ければ会話への全文貼り付け・docs/ への保存がそのまま効く。
 * 名前は先頭行から作る（棚のカードと「◯◯という資料」の呼び名になる）。
 * 同じ名前を貼り直せば置き換わる（_accept の規則）。 */
const PASTE_TEXT_MIN_CHARS = 2;
const PASTE_NAME_CHARS = 24;

function textDocumentName(text) {
  const firstLine = (text.split(/\r?\n/).find((line) => line.trim()) || "")
    .replace(/^[#>\-*\s]+/, "")
    .replace(/[\\/:*?"<>|]/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  const base = (firstLine || t("貼り付けたテキスト", "pasted text")).slice(0, PASTE_NAME_CHARS);
  const markdown = /^(#{1,6}\s|\s*[-*]\s|```|\d+\.\s)/m.test(text);
  return base + (markdown ? ".md" : ".txt");
}

async function uploadText(text) {
  const body = (text || "").replace(/\r\n/g, "\n").trim();
  if (body.length < PASTE_TEXT_MIN_CHARS) return false;
  const name = textDocumentName(body);
  await uploadDocument(new File([body], name, { type: "text/plain" }));
  return true;
}

function asHttpUrl(text) {
  const candidate = (text || "").trim().split(/\s+/)[0];
  if (!/^https?:\/\//i.test(candidate)) return null;
  try {
    return new URL(candidate).href;
  } catch (error) {
    return null;
  }
}

function droppable(transfer) {
  // ファイルだけでなく、リンクを掴んで落とすのも受ける。
  const types = [...(transfer?.types || [])];
  return types.includes("Files") || types.includes("text/uri-list") || types.includes("text/plain");
}

window.addEventListener("dragenter", (event) => {
  if (!droppable(event.dataTransfer)) return;
  dragDepth += 1;
  el("dropzone").hidden = false;
});

window.addEventListener("dragover", (event) => event.preventDefault());

window.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) el("dropzone").hidden = true;
});

window.addEventListener("drop", async (event) => {
  event.preventDefault();
  dragDepth = 0;
  el("dropzone").hidden = true;

  for (const file of event.dataTransfer.files) await uploadDocument(file);
  if (event.dataTransfer.files.length) return;

  // ブラウザのアドレスバーやリンクを掴んで落とした場合。
  const plain = event.dataTransfer.getData("text/plain");
  const url = asHttpUrl(event.dataTransfer.getData("text/uri-list") || plain);
  if (url) {
    await fetchDocument(url);
    return;
  }
  // 選択したテキストをそのまま落とした場合（URL でなければ本文として受ける）。
  if (plain) await uploadText(plain);
});

/* 貼り付けでも資料を渡せるようにする。
 *
 * URL を読み込ませたいとき、いちいちリンクを掴んで運ぶより Cmd-V の方が速い。
 * スクリーンショットをそのまま貼れると、図を見せるのも一手で済む。 */
window.addEventListener("paste", async (event) => {
  const target = event.target;
  if (target && (target.isContentEditable || /^(INPUT|TEXTAREA)$/.test(target.tagName))) return;

  const files = [...(event.clipboardData?.files || [])];
  if (files.length) {
    event.preventDefault();
    for (const file of files) await uploadDocument(file);
    return;
  }

  const plain = event.clipboardData?.getData("text/plain") || "";
  const url = asHttpUrl(plain);
  if (url) {
    event.preventDefault();
    await fetchDocument(url);
    return;
  }
  // URL でもファイルでもない文章は、本文の資料として受ける。
  if (plain.trim().length >= PASTE_TEXT_MIN_CHARS) {
    event.preventDefault();
    await uploadText(plain);
  }
});

/* ------------------------------------------------------------------ */
/* セッションの終了                                                     */
/* ------------------------------------------------------------------ */

// 押し間違いで会話が終わらないよう、一度確認を挟む。この時間内に
// もう一度押されなければ元に戻す。
const LEAVE_CONFIRM_MS = 4000;
let leaveConfirmTimer = null;

el("leave").addEventListener("click", () => {
  const button = el("leave");
  if (!button.classList.contains("confirm")) {
    button.classList.add("confirm");
    button.textContent = t("もう一度押すと終了", "Press again to end");
    leaveConfirmTimer = setTimeout(() => {
      button.classList.remove("confirm");
      button.textContent = t("セッションを終了", "End session");
    }, LEAVE_CONFIRM_MS);
    return;
  }

  clearTimeout(leaveConfirmTimer);
  button.disabled = true;
  button.textContent = t("終了中…", "Ending…");
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({ type: "control", action: "end_session" }));
  }
});

function showFarewell(message) {
  const overlay = el("farewell");
  overlay.hidden = false;
  if (message.stage === "summarizing") {
    el("farewell-stage").textContent = t("まとめを作成しています…", "Preparing the summary…");
    el("farewell-note").textContent = t(
      "書き起こしと要約を保存しています。AI が締めくくりを話しています。",
      "Saving the transcript and summary. The AI is wrapping up."
    );
    document.querySelector("#farewell-resume .farewell-label").textContent =
      t("次回、この続きから", "Resume next time with");
  }

  if (message.stage === "done") {
    el("farewell-stage").textContent = t("セッション終了", "Session ended");
    el("farewell-title").textContent =
      message.title || t("記録を保存しました", "The record has been saved");
    el("farewell-note").textContent = t(
      "書き起こしと要約を保存しました。AI が締めくくりを話しています。",
      "Transcript and summary saved. The AI is wrapping up."
    );
    if (message.resume_command) {
      el("farewell-resume").hidden = false;
      el("farewell-command").textContent = message.resume_command;
    }
  }
}

el("nesting").addEventListener("change", () => {
  // 保存するのはチェックの生の状態。nestingEnabled() はマインドマップ中に
  // false を返すので、ここで使うとオンの選択が保存から消える。
  localStorage.setItem("thoughtspace.nesting", el("nesting").checked ? "1" : "0");
  applyNesting();
  updateTiers();
  runLayout(true);   // 入れ子の有無で最適な配置が変わるので、散らして組み直す
});

// 既定はオフ。入れ子は得なときと損なときがあり、常時オンにすると
// 枠のぶん他のノードが小さくなって地図が読みにくくなる。
el("nesting").checked = localStorage.getItem("thoughtspace.nesting") === "1";

/* 表示モードを body のクラスに写す。箇条書きモードでは左上の「いまの要点」を
 * 出さない（キャンバスの木に統合したので、二重に出すと同じ内容が2箇所に並ぶ）。 */
function applyLayoutModeClass() {
  document.body.classList.toggle("mode-outline", outlineMode());
}

function applyLayoutChange() {
  clearUserViewport();   // 表示の切り替えは明示的な操作（猶予を破ってよい）
  localStorage.setItem("thoughtspace.layout", layoutMode());
  applyLayoutModeClass();
  applyNesting();   // マインドマップ系では入れ子を解く／戻したら復元する
  updateTiers();
  runLayout(true);  // 表示の骨格が変わるので組み直す（記憶もリセット）
}

el("layout-mode").addEventListener("change", () => {
  applyLayoutChange();
  // サーバにも覚えさせる（セッション保存 → --resume で復元。localStorage は
  // ブラウザ・オリジン単位でしか残らず、「再開したらネットワークモードに
  // 戻っていた」と報告された）。
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify({
      type: "control", action: "set_layout", value: layoutMode(),
    }));
  }
});

/* サーバが覚えている表示モード（control_state の layout_mode）を反映する。
 * 再開時・別ブラウザからの接続時に、セッションの表示モードへ揃える。 */
function applyServerLayout(value) {
  const valid = ["network", "mindmap", "right", "cluster", "outline"];
  if (!valid.includes(value)) return;
  const select = el("layout-mode");
  if (!select || select.value === value) return;
  select.value = value;
  applyLayoutChange();   // set_layout は送り返さない（エコーのループ防止）
}

// 既定はネットワーク。旧キー（thoughtspace.mindmap）からも引き継ぐ。
{
  const stored = localStorage.getItem("thoughtspace.layout");
  el("layout-mode").value =
    stored || (localStorage.getItem("thoughtspace.mindmap") === "1" ? "mindmap" : "network");
  if (el("layout-mode").selectedIndex < 0) el("layout-mode").value = "network";
  applyLayoutModeClass();
}

// 「全体表示」は明示的な操作なので、猶予も破って必ず合わせ直す。
el("refit").addEventListener("click", () => {
  clearUserViewport();
  fitView(true);
});

el("effort").addEventListener("click", (event) => {
  const button = event.target.closest("button[data-effort]");
  if (button) requestEffort(button.dataset.effort);
});

// ユーザーが自分で視点を動かしても、自動フィットは**切らない**。
// しばらく（AUTOFIT_GRACE_MS）はユーザーの視点を優先して自動の
// 合わせ直しを止め、グラフが伸びて新しい内容が生まれたら再開する
// （以前は切っていたため、スクロールしただけでフィットが外れっぱなしに
// なった——実際に指摘された。完全に切りたいときはチェックボックス）。
cy.on("dragpan zoom", (event) => {
  if (event.originalEvent) noteUserViewport();
});

/* Google Maps 風のキーボード操作。+ / - でズーム、矢印キーでスクロール。
 * ズームは画面中央を基準にする（マウスホイールと違いカーソル位置は使わない）。
 * cy.panBy / cy.zoom には originalEvent が無いので、自動フィットは自分で切る
 * （切らないと、次のパッチの fitView で視点が戻される）。 */
const KEY_PAN_PX = 80;
const KEY_ZOOM_FACTOR = 1.25;

window.addEventListener("keydown", (event) => {
  if (event.metaKey || event.ctrlKey || event.altKey) return;
  const target = event.target;
  if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA"
      || target.isContentEditable)) return;
  const zoomAt = (factor) => cy.zoom({
    level: cy.zoom() * factor,
    renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
  });
  switch (event.key) {
    case "+": case "=": zoomAt(KEY_ZOOM_FACTOR); break;
    case "-": case "_": zoomAt(1 / KEY_ZOOM_FACTOR); break;
    // 矢印は「視点がその方向へ動く」= 中身は逆方向へずれる
    case "ArrowLeft": cy.panBy({ x: KEY_PAN_PX, y: 0 }); break;
    case "ArrowRight": cy.panBy({ x: -KEY_PAN_PX, y: 0 }); break;
    case "ArrowUp": cy.panBy({ x: 0, y: KEY_PAN_PX }); break;
    case "ArrowDown": cy.panBy({ x: 0, y: -KEY_PAN_PX }); break;
    default: return;
  }
  noteUserViewport();
  event.preventDefault();
});

/* ------------------------------------------------------------------ */
/* Orbital2（ダイヤル＋ジョイスティック）による地図操作                   */
/* ------------------------------------------------------------------ */

/* サーバがシリアルから読んだ入力が {type:"orbital"} で届く。
 * 右回転=ズームイン / 左回転=ズームアウト / ジョイスティック=スクロール。
 *
 * x, y はサーバ側で較正済みの**中立からの差分**（起動後最初のサンプルが基準。
 * センサーの基準はドリフトするので固定値 128 は使わない）。
 * デバイスは傾けたまま止まると送信を止めるので、最後の値を速度として
 * 保持し、rAF で回し続ける。0 に戻ったら止まる。ばね戻りの行き過ぎは
 * デッドゾーンで吸収する。 */
const ORBITAL_ZOOM_FACTOR = 1.06;   // 1デテントあたり（1.12 は1段が大きすぎた）
const ORBITAL_DEADZONE = 10;        // 中立からの遊び（生バイト差分）
const ORBITAL_MAX_SPEED = 30;       // 最大 px/フレーム
const orbitalVel = { x: 0, y: 0 };
let orbitalTicking = false;

function orbitalSpeed(delta) {
  const magnitude = Math.abs(delta) - ORBITAL_DEADZONE;
  if (magnitude <= 0) return 0;
  const normalized = Math.min(1, magnitude / (127 - ORBITAL_DEADZONE));
  // 3乗カーブ: 浅い傾きは微調整のままに、深く倒すほど強く加速する
  return Math.sign(delta) * normalized ** 3 * ORBITAL_MAX_SPEED;
}

function handleOrbital(message) {
  if (message.rotate) {
    cy.zoom({
      level: cy.zoom() * Math.pow(ORBITAL_ZOOM_FACTOR, message.rotate),
      renderedPosition: { x: cy.width() / 2, y: cy.height() / 2 },
    });
    noteUserViewport();
  }
  if (typeof message.x === "number") {
    orbitalVel.x = orbitalSpeed(message.x);
    orbitalVel.y = orbitalSpeed(message.y);
    if ((orbitalVel.x || orbitalVel.y) && !orbitalTicking) {
      orbitalTicking = true;
      noteUserViewport();
      requestAnimationFrame(orbitalTick);
    }
  }
}

function orbitalTick() {
  if (!orbitalVel.x && !orbitalVel.y) {
    orbitalTicking = false;
    return;
  }
  // 倒した方向へ**中身（地図）が動く**。以前は「倒した方向へ視点が動く」
  // 約束だったが、逆の方が直感に合うと指摘されて反転した。
  cy.panBy({ x: orbitalVel.x, y: -orbitalVel.y });
  requestAnimationFrame(orbitalTick);
}

// 別タブに切り替えている間はブラウザが描画を止めるため、レイアウトが
// 途中で凍る。戻ってきたときに組み直して視点を合わせる。
// この画面は会話の裏で開きっぱなしにするので、この復帰は実際に効いてくる。
/* 定期的に地図の可読性を点検する。会話が進むとラベルの重なりが徐々に
 * 溜まる（差分レイアウトは動きを最小にする分、崩れも直さない）ので、
 * 重なりを見つけたら組み直す。前面のときだけ・レイアウト中は見送る。 */
setInterval(() => {
  if (document.visibilityState !== "visible") return;
  // 全体一時停止（⌘S）中は見張りも動かさない。重なりの修復・視点合わせ・
  // 引退のドックしまいはどれも画面を動かす（フリーズの意味が無くなる）。
  if (screenFrozen) return;
  // レイアウトが予約済み（デバウンス待ち）の間も先回りしない。ここで
  // 出現待ちを解くと、置き場所が決まる前の仮の位置（隣接の重心＝たいてい
  // 既存ノードの上）で薄く現れてしまう（ちらつきとして実際に報告された）。
  // 420ms 後の layoutstop が、場所を空けてから正しい位置で出す。
  if (runningLayout || layoutScheduled || cy.nodes().empty()) return;
  // レイアウトが走らずに終わった（帯に退避した・組み直しが要らなかった）
  // ときの取りこぼし。出現待ちのまま置き去りにしない。
  revealEntering();
  updateZoomLimit();
  // 引退（薄い表示）の期限が明けた行を下のドックへしまう。見出しは
  // 話題名として板に残す（「重要な話題は話題名だけでも残す」という指定）。
  if (outlineMode() && outlineRetiredAt.size) {
    let docked = false;
    // 板に薄く残っている引退者を古い順に並べる。行は30秒・見出しと過去の
    // 話題は3分（名前だけでも残す）——ただしどちらも永住はしない。議論が
    // 進むと薄い箱・ラベルが積もって画面が複雑になる（実際に報告された）
    // ので、時間切れに加えて総数の上限（OUTLINE_RETIRE_MAX）でも古い順に
    // ドックへしまう。
    const board = [];
    outlineRetiredAt.forEach((at, id) => {
      const n = cy.getElementById(id);
      if (n.empty()) { outlineRetiredAt.delete(id); return; }
      if (n.scratch("noemaDocked")) return;
      if (n.data("pinned")) return;   // ピンした行はしまわない（ローカルピン含む）
      // 件数つき見出し（"3 types"）の項目は、見出しが板に生きている間は
      // ドックへしまわない（箱の中身が数と食い違う、と実際に報告された）。
      if (countGroupHeld(id)) return;
      board.push({ id, at, n });
    });
    board.sort((a, b) => a.at - b.at);
    const overCap = Math.max(0, board.length - OUTLINE_RETIRE_MAX);
    board.forEach(({ id, at, n }, i) => {
      const head = n.hasClass("outline-root") || outlineRootMem.has(id)
        || everTopic.has(id);
      const limit = head ? OUTLINE_TOPIC_DOCK_MS : OUTLINE_RETIRE_DOCK_MS;
      if (i >= overCap && Date.now() - at < limit) return;
      n.scratch("noemaDocked", 1);
      docked = true;
    });
    if (docked) {
      updateTiers();      // ドック（帯）のチップに載せる
      // 空いた席を返す（一度きりの移動）。ドックは沈黙が長引いた後に
      // 起きるため、素の scheduleLayout は沈黙ゲート（layoutDeferred）に
      // 阻まれ、行だけ消えて空白が次の発話まで画面に残っていた（実際に
      // 報告された）。settle と同じ流儀でゲートを通す。
      runCompactPass();
    }
  }
  // 中身が無くなったグループ枠は、次のレイアウトを待たずにフェードで消す。
  // 枠が消えた（＝グループが空いた）ときも席を詰め直す（同上）。
  if (outlineMode() && sweepEmptyOutlineBoxes() > 0) runCompactPass();
  // ユーザーが最近視点を触っているなら、「ついで」の合わせ直しはしない。
  // 何も変わっていないのに視点だけが突然動くのが最も不連続に見える。
  // 構造が変わったとき（レイアウト後）の合わせ直しは別枠（15秒の猶予）で復帰する。
  const gestureIdle = Date.now() - lastGestureAt > WATCHDOG_FIT_HOLD_MS;
  if (mindmapEnabled()) {
    // 箇条書きは箱の実寸が後から変わる（重要度で文字が育つ・焦点の移動）と
    // 行が触れ合うことがある。見つけたら並べ直す——決定的な再計算なので、
    // 実寸が同じなら位置も同じで、直すとき以外は何も動かない。
    if (outlineMode() && overlappingPairs() > 0) {
      scheduleLayout();
      return;
    }
    // 木の配置は決定的で重ならないので、点検するのは視点だけ
    // （なめらかに寄せる。即時ジャンプは視覚的にうるさい）。
    if (mapLost()) mindmapFit(true);
    else if (el("autofit").checked && gestureIdle) mindmapFit();
    return;
  }
  if (resolveOverlaps()) {
    // 重なりはその場の分離で直す。以前は全体レイアウトを流していたが、
    // 解けない配置だと5秒ごとに地図が跳ね続けるだけだった（同じ局所解に
    // 戻るため）。分離＋最終手段なら必ず解け、動くのは重なった当人だけ。
    if (el("autofit").checked) fitView();
  } else if (compactIfSprawled()) {
    // 広がりすぎを縮めたら、視点も合わせ直す（自動フィットが入っている場合）。
    if (el("autofit").checked) fitView(true);
  } else if (mapLost()) fitView(true); // 隅や画面外へ行ったまま戻れない状態の救出
  else if (el("autofit").checked && gestureIdle) fitView();
  // 最後の fitView は「収まっていて縮尺も適正なら何もしない」
  // （fitsComfortably）。はみ出し・過剰な余白だけをここで直すので、
  // 眺めている地図が5秒ごとに揺れることはない。
}, 5000);

document.addEventListener("visibilitychange", () => {
  if (document.visibilityState !== "visible") return;
  // 裏にいる間に始まったアニメーションは進まないまま止まっている。
  // 位置もフェードも一度すべて止める（clearFade はフェードしか止めない。
  // 古いレイアウトの位置アニメーションを前面復帰と同時に再開させると、
  // 直後の組み直しと取り合いになる）。そのうえで中途半端な不透明度を戻す。
  cy.elements().stop(true);
  clearFade(cy.elements());
  // 裏で増えたノードが出現待ちのまま止まっていることがある。
  // クラスは bypass では消えないので、明示的に出す。
  revealEntering();
  if (cy.nodes().empty()) return;

  // 裏にいる間はレイアウトが1回も完走できていない可能性がある（fcose も
  // requestAnimationFrame で進むため）。ノードが重なったままなら、
  // 差分の置き直しでは解けないので散らして組み直す。
  const spread = cy.nodes().renderedBoundingBox();
  const collapsed = spread.w < 120 && spread.h < 120 && cy.nodes().length > 2;
  pendingNewNodes.clear();          // 溜まった「新しい」は、この組み直しで解消する
  runLayout(collapsed);
});

/* ------------------------------------------------------------------ */
/* セッションの再現（リプレイ）                                          */
/* ------------------------------------------------------------------ */

/*
 * replay_session.py が index.html に window.NOEMA_REPLAY を差し込んで配る。
 * このとき WebSocket は張らず（socket は null のまま。送信は全箇所ガード済み
 * なので、押しても何も起きないだけ）、記録された全メッセージ（replay.jsonl）を
 * **音声の再生位置を時計にして** dispatchMessage へ流す。ライブと同じ経路を
 * 通るので、地図の変形・字幕・参照事例・タスク表示・発話がそのままの
 * タイミングで再現される。音声はステレオ（左=人間、右=AI）の replay.wav。
 *
 * AI は関与しない。巻き戻しは「読み込み直して早送り」で実現する
 * （画面の状態は追記で育つので、逆再生はできない）。
 */
/* 記録されたユーザーの注視（{type:"user_gaze"}）を、ライブのときと同じ
 * ハイライトとして画面に付け直す。gazeTarget に入れておくのが要点——
 * 要点・カード・チップの .focus-user と共同注視（金色）は refreshUserFocus が
 * gazeTarget から毎回引き直すので、再描画で DOM が作り替えられても、
 * AI 側の光（リング・点灯）が後から届いても、ライブと同じに追従する。 */
function applyReplayGaze(target) {
  gazeTarget = target;
  // ヘッダの注視表示（ライブの sendGaze と同じ見せ方）
  el("gaze-label").textContent = target ? target.label : "";
  el("gaze").classList.toggle("active", Boolean(target));
  // 地図ノードの白い underlay（ライブではホバーが直接付けている）
  cy.nodes(".gazed").removeClass("gazed");
  if (target && (target.kind === "concept" || target.kind === "peripheral")) {
    cy.nodes().filter((n) => n.data("label") === target.label).addClass("gazed");
  }
  refreshUserFocus();
}

async function startReplay() {
  document.body.classList.add("replay");
  setStatus("live", t("記録の再生", "Replay"));

  let events = [];
  try {
    const text = await (await fetch("/replay/events")).text();
    events = text.split("\n").filter(Boolean).map((line) => {
      try { return JSON.parse(line); } catch (error) { return null; }
    }).filter(Boolean);
  } catch (error) {
    setStatus("", t("記録が読めません", "Cannot load recording"));
    return;
  }
  const lastEventMs = events.length ? events[events.length - 1].t : 0;

  // 音声があれば audio 要素を時計にする（字幕・地図が声と揃う）。
  // 無ければ実時間の時計で進める。
  const audio = new Audio();
  let useAudio = false;
  try {
    useAudio = (await fetch("/replay/audio", { method: "HEAD" })).ok;
  } catch (error) { /* 音声なし */ }
  if (useAudio) audio.src = "/replay/audio";

  // 再生コントロール（下端の帯）
  const bar = document.createElement("div");
  bar.id = "replay-bar";
  bar.innerHTML =
    '<button id="replay-play" type="button">▶</button>' +
    '<input id="replay-seek" type="range" min="0" value="0" step="100">' +
    '<span id="replay-time"></span>' +
    '<select id="replay-speed"><option value="1">1x</option>' +
    '<option value="1.5">1.5x</option><option value="2">2x</option></select>';
  document.body.appendChild(bar);
  const playBtn = el("replay-play");
  const seekBar = el("replay-seek");
  const timeLabel = el("replay-time");
  const speedSel = el("replay-speed");

  let durationMs = lastEventMs;
  seekBar.max = String(durationMs);
  audio.addEventListener("loadedmetadata", () => {
    if (Number.isFinite(audio.duration)) {
      durationMs = Math.max(durationMs, Math.round(audio.duration * 1000));
      seekBar.max = String(durationMs);
    }
  });

  let cursor = 0;      // 次に配るイベント
  let clockMs = 0;     // 音声なしのときの手動時計
  let playing = false;
  let lastTick = 0;

  const fmt = (ms) => {
    const s = Math.floor(ms / 1000);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  };

  const deliver = (uptoMs) => {
    while (cursor < events.length && events[cursor].t <= uptoMs) {
      try {
        dispatchMessage(events[cursor].m);
      } catch (error) {
        console.warn("[replay] メッセージ処理に失敗:", error);
      }
      cursor += 1;
    }
  };

  const nowMs = () => (useAudio ? audio.currentTime * 1000 : clockMs);

  // 起動時の早送り（巻き戻しは読み込み直しでここへ戻ってくる）
  const resumeAt = Number(sessionStorage.getItem("noema.replay.seek") || 0);
  sessionStorage.removeItem("noema.replay.seek");
  if (resumeAt > 0) {
    deliver(resumeAt);
    clockMs = resumeAt;
    if (useAudio) audio.currentTime = resumeAt / 1000;
  }

  const setPlaying = (on) => {
    playing = on;
    playBtn.textContent = on ? "⏸" : "▶";
    lastTick = performance.now();
    if (useAudio) {
      if (on) audio.play().catch(() => {});
      else audio.pause();
    }
  };

  playBtn.addEventListener("click", () => setPlaying(!playing));
  speedSel.addEventListener("change", () => {
    audio.playbackRate = Number(speedSel.value) || 1;
  });
  seekBar.addEventListener("change", () => {
    const target = Number(seekBar.value);
    if (target < nowMs() - 500) {
      // 巻き戻し: 画面の状態は追記で育つので、最初から作り直して早送りする
      sessionStorage.setItem("noema.replay.seek", String(target));
      location.reload();
      return;
    }
    deliver(target);
    clockMs = target;
    if (useAudio) audio.currentTime = target / 1000;
  });

  setInterval(() => {
    const t0 = performance.now();
    if (playing && !useAudio) clockMs += (t0 - lastTick) * (Number(speedSel.value) || 1);
    lastTick = t0;
    if (playing || useAudio) deliver(nowMs());
    seekBar.value = String(Math.min(nowMs(), durationMs));
    timeLabel.textContent = `${fmt(nowMs())} / ${fmt(durationMs)}`;
    if (playing && nowMs() >= durationMs && cursor >= events.length) setPlaying(false);
  }, 100);

  timeLabel.textContent = `0:00 / ${fmt(durationMs)}`;
}

if (window.NOEMA_REPLAY) startReplay();
else connect();
