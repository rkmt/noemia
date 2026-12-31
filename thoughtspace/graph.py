"""Shared Thoughtspace の内部グラフ表現。

研究プロトタイプ上の設計判断:

LLM には「いま焦点になっている断片」だけをスナップショットとして返させ、
グラフ全体の再構築はさせない。ノードの同定・統合・重要度の増減・古いノードの
削除は、すべてこのモジュール内で決定的に処理する。

理由は2つある。

1. 見た目の安定性。毎回 LLM にグラフ全体を作り直させると、同じ概念に違う
   ラベルが付いてノードが入れ替わり、画面が発話のたびに暴れる。
2. レイテンシ。差分だけを扱えば、ブラウザには小さなパッチを送るだけで済む。

したがって LLM は「観測」、このモジュールは「状態」を担当する。
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable
from urllib.parse import quote

# 言及されなかったノードが 1 リビジョンで失う重要度の割合。
# 0.82 だと、重要度 0.5 のノードは約7リビジョン（実測で30秒前後）触れられないと消える。
# ここを上げると地図に古い概念が溜まり、下げると話が戻ってきたときに消えている。
DECAY = 0.82
# 熱（heat）で減衰を緩める側の上限（下の HEAT_* 参照）。
# かつてはピンの減衰率だったが、いまの**ピンは減衰も削除もされない**
# （マークしたノードが議論の進行で消える、と実際に報告された。ピンは
# クリックで外せるので、自動の掃除に任せる必要がない）。
PINNED_DECAY = 0.96
# これを下回った非 pin ノードは削除される。
PRUNE_BELOW = 0.12
# 保持するノードの上限。超えた分は重要度の低い順に落とす。
# なお、このうち中心のグラフに描かれるのは一部だけで、残りは画面下の
# 「関連」帯に退避される（振り分けは web/app.js 側の責務）。
MAX_NODES = 34
# パッチに載せる「実質的な変化」の閾値。減衰・熱で importance は毎リビジョン
# 数%ずつ動くため、素朴な差分では毎パッチ20ノード級の再送になり、画面側で
# 大きさの transition とレイアウトが5秒ごとに発火する（「画面が動きすぎる」
# の主因のひとつ。実験の replay で実測）。前回**送った**値からの差がこれ未満で、
# 他のフィールドが不変なら送らない（送り基準の記憶 _sent_nodes からの累積差な
# ので、ゆっくり減衰するノードもいずれ必ず送られ、画面が実態から乖離しない）。
# 0.12 = ノードの大きさに換算して数px。減衰1回ぶん（0.18×importance）は
# 中重要度でこれを下回り、2リビジョンに1回へ間引かれる。
IMP_SEND_DELTA = 0.12
# 削除を猶予するリビジョン数（一瞬言及が途切れただけで消えないように）。
GRACE_REVISIONS = 2
# 「よく参照されるノードは目立ち、なかなか消えない」ための熱（heat）。
# 発話中の即時言及・抽出の焦点・カーソルの注視が加点し、リビジョンごとに冷める。
# 効果は2つ: importance の小さな底上げ（→ ノードが大きくなる）と、
# 減衰率を pin 側へ寄せる（→ 消えにくくなる。pin の連続版）。
HEAT_MENTION = 1.0   # 発話中の言及（find_mentions の差分）1件ぶん
HEAT_FOCUS = 0.5     # 抽出が焦点とみなした
HEAT_GAZE = 1.0      # カーソルの注視が成立した
HEAT_KEYPOINT = 2.0  # 箇条書きの論点・見出しとして立っている（毎抽出で再加熱）
HEAT_FULL = 3.0      # 熱の上限。これ以上は効果が頭打ち（居座り防止）
HEAT_DECAY = 0.90    # 1リビジョンで冷める割合。冷まさないと昔の話題が居座る
HEAT_BONUS = 0.03    # 加点 1.0 あたりの importance の底上げ。大きくすると
                     # 言及のたびにノードの大きさが跳ねて読めない（平滑化と同じ理由）
# 曖昧一致でノードを統合する閾値。短いラベルには適用しない（"AI" と "AR" の誤統合防止）。
FUZZY_THRESHOLD = 0.87
FUZZY_MIN_LENGTH = 4
SUFFIX_MIN_STEM = 4    # 語尾違い統合に要る共通接頭辞の最短長（_match_by_suffix_variant）

# 似た概念の決定的な集約（§3.1.2）。
#
# 「保存主体の説明が焦点」「保存主体が再質問されている」「保存主体の不明確さ」
# のように、**同じ対象（保存主体）に述語・評価・メタの尾が付いただけ**の
# ラベルが別ノードとして並び、画面（板書のソフト上限）を占有して、重要な
# 論点をドックへ押し出していた（実際に報告された。1セッションで 34 ノード中
# 十数組）。文字列の曖昧一致（0.87）では尾の違いが大きすぎて届かず、LLM の
# merges は確率的に漏れる。そこで、ラベルを助詞で区切り、述語・メタの区分を
# 落とした**中核（core_key）**で同一視する。中核が同じ・包含・酷似なら同じ
# 概念として統合し、残る側のラベルに吸収側は別名として残る。
_CORE_PARTICLES = (
    "における", "について", "として", "による", "によって", "への", "との",
    "では", "には", "での", "から", "まで", "こそ", "さえ",
    "の", "は", "が", "を", "に", "へ", "と", "で", "も", "や",
)
# 述語・評価・メタの区分（これで**終わる**区分は中核ではない）。
# 「◯◯について何を言ったか」であって、◯◯ そのものではない語。議論の中身に
# なりうる名詞（「限界」「方式」「理由」）は入れない。
_CORE_TAIL_WORDS = (
    "焦点", "説明", "主張", "表明", "否定", "拒否", "移行", "特定", "撤回",
    "取消", "取り消し", "質問", "再質問", "確認", "確認中", "提示", "指摘",
    "言及", "強調", "整理", "検討", "議論", "論点", "話題", "矛盾", "不明確さ",
    "不明確", "曖昧さ", "有無", "是非", "要否", "可否", "問いかけ",
)
# 区分の末尾が動詞・形容詞の活用で終わる＝述語（「されている」「できない」）。
_CORE_PREDICATE_ENDINGS = (
    "されている", "していない", "している", "されない", "されてる", "された",
    "される", "できない", "できる", "しない", "した", "する", "れる", "れない",
    "ている", "ない", "たい", "行う", "問う", "問われる", "求める", "示す",
)
CORE_MIN_LENGTH = 4        # 中核がこれ未満なら集約の根拠にしない（「主体」「本文」）
CORE_DICE_THRESHOLD = 0.75 # 中核どうしの文字 bigram Dice がこれ以上なら同一視
CORE_DICE_MIN_LENGTH = 6   # Dice を使うのは中核がこれ以上のときだけ
CONSOLIDATE_MAX_PER_REV = 6  # 1リビジョンで決定的に統合する上限（画面の跳びを抑える）


def _split_core_segments(text: str) -> list[str]:
    """助詞で区切って区分の列にする（長い助詞から先に当てる）。"""
    segments: list[str] = []
    buf = ""
    i = 0
    while i < len(text):
        hit = None
        for particle in _CORE_PARTICLES:
            if text.startswith(particle, i):
                hit = particle
                break
        # 区分の先頭の助詞（＝直前で区切ったばかり）は語の一部とみなす
        # （「の」で始まる語は無いが、「に」で始まる「認知」等は NFKC 後も
        # 漢字なので当たらない。かな始まりの語を守るため、空バッファのとき
        # は区切らない）。
        if hit and buf:
            segments.append(buf)
            buf = ""
            i += len(hit)
            continue
        buf += text[i]
        i += 1
    if buf:
        segments.append(buf)
    return segments


def core_key(label: str) -> str:
    """ラベルの中核（同じ対象を指す別表現を同一視するためのキー）。

    「保存主体の説明が焦点」→「保存主体」/「保存完了の主張を取消」→「保存完了」
    /「個人情報は把握していない」→「個人情報」/「本文提示への拒否」→「本文提示」。
    述語・メタの尾を持たない「触覚の提示方式」は助詞を落とした「触覚提示方式」。
    何も残らなければ（全部が述語）正規化ラベルそのものを返す。
    """
    text = unicodedata.normalize("NFKC", label or "").strip()
    # 「◯◯の問題」型の包み紙は先に語幹へ畳む（既存の規則と同じ物差し）
    text, _ = strip_derivational_suffix(text)
    text = _PUNCT.sub("", text)
    if not text:
        return ""
    segments = [s.strip() for s in _split_core_segments(text) if s.strip()]
    kept: list[str] = []
    for index, s in enumerate(segments):
        last = index == len(segments) - 1
        if s in _CORE_TAIL_WORDS:
            continue                      # 「…の説明」「…が焦点」の裸の尾
        if last:
            # 末尾の区分が「語幹＋尾」（「進捗確認」「主体説明」）なら語幹を残す。
            # 途中の区分の複合語（「本文提示への拒否」の「本文提示」）は
            # 概念そのものなので触らない（「触覚提示」は中身）。
            stem = next((s[: -len(w)] for w in _CORE_TAIL_WORDS
                         if s.endswith(w) and len(s) - len(w) >= 2), "")
            if stem:
                kept.append(stem)
                continue
        if any(s.endswith(e) for e in _CORE_PREDICATE_ENDINGS):
            continue                      # 述語（「されている」「できない」）
        if (len(s) >= 2 and s[-1] in "うくぐすつぬぶむるただ"
                and not any(ch.isdigit() for ch in s)):
            continue                      # 動詞の終止形で終わる区分（「困る」「問う」。「3つ」は数詞）
        kept.append(s)
    core = "".join(kept)
    return core.casefold() if core else normalize_label(label)


def _bigram_dice(a: str, b: str) -> float:
    if len(a) < 2 or len(b) < 2:
        return 0.0
    ga = [a[i:i + 2] for i in range(len(a) - 1)]
    gb = [b[i:i + 2] for i in range(len(b) - 1)]
    shared = 0
    pool = list(gb)
    for g in ga:
        if g in pool:
            shared += 1
            pool.remove(g)
    return 2.0 * shared / (len(ga) + len(gb))


def cores_match(a: str, b: str) -> bool:
    """2つの中核が同じ概念を指すとみなせるか（同一 / 包含 / 酷似）。"""
    if not a or not b:
        return False
    if a == b:
        return len(a) >= CORE_MIN_LENGTH
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if (len(short) >= CORE_MIN_LENGTH and short in long_
            and len(short) / len(long_) >= CONTAIN_MIN_RATIO):
        return True
    if len(short) >= CORE_DICE_MIN_LENGTH:
        return _bigram_dice(a, b) >= CORE_DICE_THRESHOLD
    return False

# 「◯◯の問題」型の派生語尾。新しい固有名詞・術語の初出がこの形だと、
# 続く抽出が「◯◯の現状」「◯◯の可能性」と語尾の変異を増産する（実際に
# 指摘された）。初出は裸の「◯◯」をテーマのラベルにし、派生形は別名として
# 吸収する（既に「◯◯」ノードがあるときは包含一致が同じ仕事をする）。
DERIVATIONAL_SUFFIXES = (
    "の問題", "の課題", "の現状", "の可能性", "の限界", "の将来", "の展望",
    "の意義", "の役割", "の重要性", "の必要性", "の是非", "の懸念",
    # 「◯◯の要点」型の包み紙。中身の概念は ◯◯ そのもの（「処理の要点」の
    # ような抽象ラベルが実際に指摘された。語幹が具体的なら語幹に畳む）。
    "の要点", "のポイント", "のまとめ", "の概要", "の全体像",
    # 進行のメタ語の包み紙(「電極配置の確認点」→「電極配置」)。
    # 「確認対象」「直近の確認点」が実際にチップとして指摘された。
    "の確認点", "の確認事項", "の確認対象",
)
# 英語セッションの同型。"BCI overview" と "BCI basics" が別ノードとして
# 並んだ（実際に報告された）。裸の "BCI" に畳み、言い回しは別名にする。
# 照合は大文字小文字を無視する（"BCI Overview" も畳む）。
DERIVATIONAL_SUFFIXES_EN = (
    " overview", " basics", " fundamentals", " essentials",
    " introduction", " summary", " in general",
)
DERIVATIONAL_MIN_STEM = 3   # 剥がした後の語幹の最短長（「AIの問題」→「AI」は2文字で対象外）


def strip_derivational_suffix(label: str) -> tuple[str, str]:
    """「筋電発話の問題」→ ("筋電発話", "筋電発話の問題")。対象外なら (label, "")。"""
    text = label.strip()
    for suffix in DERIVATIONAL_SUFFIXES:
        if text.endswith(suffix):
            stem = text[: -len(suffix)].strip()
            if len(stem) >= DERIVATIONAL_MIN_STEM:
                return stem, text
    low = text.casefold()
    for suffix in DERIVATIONAL_SUFFIXES_EN:
        if low.endswith(suffix):
            stem = text[: -len(suffix)].strip()
            if len(stem) >= DERIVATIONAL_MIN_STEM:
                return stem, text
    return text, ""
# 包含関係による統合。発話途中の書き起こしは "Xerox P" のように途切れるため、
# 短い方が長い方に含まれていれば同じ概念とみなす。
# ただし短すぎるラベル（"GUI" が "GUIの起源" に飲まれる等）は対象外にし、
# 長さ比が離れすぎているものも除く。
CONTAIN_MIN_LENGTH = 4
CONTAIN_MIN_RATIO = 0.5
# 発話テキストとの即時照合に使う最短ラベル長。1文字だと何にでも当たる。
MENTION_MIN_LENGTH = 2
# 参照事例（カード）の題名照合の最短長（正規化後）。題名は自由文なので、
# ノードの別名より誤爆しやすい。短すぎる題は光らせない。
REFERENCE_MENTION_MIN_LENGTH = 5
# 画面に出す要点の件数上限。増やすと2列目が縦に伸びて一瞥できなくなる。
MAX_KEY_POINTS = 3
# 1本の線に束ねる関係名の上限。これを超えたぶんは古い順に忘れる。
# 線の上に書けるのは実質2つまでで、履歴として持っていても読めない。
MAX_EDGE_RELATIONS = 4
# 参照事例を「いま関連」とみなすリビジョン幅。
RECENT_REVISIONS = 2
# 参照事例は捨てない。
#
# 会話が進んで消えてしまうと「さっき出てた事例」を指せなくなる。指すための
# 足場が消えるのでは意味がないので、履歴として残し、画面側でスクロールさせる。
# 上限は暴走時の天井であって、通常の会話で到達することは想定していない。
MAX_REFERENCES = 200
REFERENCE_DECAY = 0.97
# 参照カードの説明文（note）の上限。プロンプト側の指示は「1文・最大40文字」
# だが、モデルはしばしば超過する（「説明文が長すぎる」と実際に報告された）。
# 画面・instructions・summary.md の全経路で簡潔さを保つため、入口で
# 決定的に切り詰める。
REFERENCE_NOTE_MAX = 60
# 会話の要約（左パネル上段の議事録）。追記のみで書き換えない。
# 上限は暴走時の天井。1行50文字×300行で、長時間の会話でも読み返せる量。
MAX_SUMMARY_LINES = 300
# 追記候補が既存の行とこれ以上似ていたら「同じ展開の言い換え」とみなして捨てる。
# 抽出は数秒おきに走るので、同じ結論が表現を変えて何度も届く。
SUMMARY_DUP_THRESHOLD = 0.8

NODE_TYPES = (
    "topic",
    "subtopic",
    # 読み込んだ資料そのもの。会話から生まれた概念とは出自が違うので型を分ける。
    # 「この話はどの資料から来たのか」が地図の上で分かるようにするためで、
    # 減衰も削除もしない（会話が別の話題へ移っても、資料は共有され続けている）。
    "document",
    "concept",
    "question",
    "assumption",
    "uncertainty",
    "term",
    "idea",
    "disagreement",
)

_PUNCT = re.compile(r"[\s・,、。．\.\-_/（）\(\)「」『』\[\]{}:：;；!！\?？\"'`]+")


def clip_note(text: str) -> str:
    """参照カードの説明文を REFERENCE_NOTE_MAX に切り詰める（超過分は「…」）。"""
    text = (text or "").strip()
    if len(text) <= REFERENCE_NOTE_MAX:
        return text
    return text[: REFERENCE_NOTE_MAX - 1].rstrip() + "…"


def normalize_label(label: str) -> str:
    """ラベルをノード同定用のキーに正規化する。"""
    text = unicodedata.normalize("NFKC", label).strip().casefold()
    return _PUNCT.sub("", text)


# ---------------------------------------------------------------------------
# システム操作のメタラベルの棄却。
#
# 「図版の確認」「出典論文の検索」のような **AI・システムの行動**のノードは、
# プロンプトで禁止しても確率的に漏れてくる（実際に報告された）。ここで
# 決定的に検査し、通らないラベルはノードとして生まれない（棄却は記録され、
# instructions 経由で表の AI にも伝わる）。
#
# 判定は意図的に狭い: 「行為の名詞で終わり、かつ対象がこのシステムが
# 取り回す素材」の組み合わせだけを弾く。行為語や素材語の単独の出現は
# 弾かない——「情報検索」（研究分野）や「検索エンジン」は正当な論点だし、
# 「カーソル」「ノード」そのものが HCI の議論の主題になることもある。
# 「マインドマップとKJ法の比較」のような議論対象どうしの関係も通る
# （「比較」は行為語に入れていない）。「画像の生成」「論文の要約」は
# 生成 AI・要約技術の議論でありうるので「生成」「要約」も入れていない。
_META_ACTIONS_JA = (
    "確認", "検索", "表示", "再生", "読み込み", "読込", "保存",
    "照合", "探索", "取得", "ダウンロード", "アップロード",
    "抽出", "切り出し",
    # エージェントの作業そのもの（「図の作成」「図解の確認点」が実際に
    # ノードになった）。作業は議論の中身ではない。「生成」「要約」は
    # 従来どおり入れない（生成 AI・要約技術の議論でありうる）。
    "作成", "作図", "描画", "執筆", "押さえる", "おさえる",
)
# 素材語の部分一致は2文字以上に限る。単漢字の「図」を部分一致にすると
# 「意図の確認」「構図の確認」（正当な議論）まで巻き込む。「図」単独は
# head 全体が「図」のときだけ当てる（下の判定を参照）。「データ」「事例」は
# 入れない——「センサデータの取得」「事例検索（CBR）」は議論の中身でありうる。
_META_MATERIALS_JA = (
    "図", "図版", "図表", "地図", "資料", "文献", "論文", "出典", "動画",
    "ビデオ", "映像", "画像", "写真", "サムネイル", "画面", "ファイル",
    "ページ", "カード", "リンク", "URL", "記事", "サイト", "タイトル",
    "検索結果", "関連研究", "参照事例",
    # 画面の表示要素と会話の取り回しの素材（「要点の抽出」が実際に
    # ノードになった）。「意図」「情報」「知識」「概念」は議論の主題に
    # なりうるので入れない。
    "要点", "箇条書き", "要約", "字幕", "ノード", "ラベル", "内容", "中身",
    # 「グラフ」は入れない——グラフ描画（graph drawing）は研究分野の名で、
    # 議論の主題になりうる。「表」は単漢字なので head 全体一致のみ。
    "図解", "SVG", "表",
)
_META_ACTIONS_EN = (
    "search", "check", "checking", "display", "playback", "loading",
    "retrieval", "lookup", "download", "upload", "verification",
    "drawing", "creating",
)
_META_MATERIALS_EN = (
    "figure", "document", "paper", "source", "citation", "video", "image",
    "photo", "thumbnail", "screen", "file", "page", "card", "link", "url",
    "article", "site", "title", "reference", "data", "diagram", "svg",
    "chart",
)


# どの論文・どの議論にもある**中身の無い一般語**。単独でラベルになっても
# 情報が無い（「アブストラクト」——論文なら必ずある。「EarSSR の下に
# 『アブストラクト』は不要。『耳介センシング』なら具体概念があるので良い」
# と実際に指摘された）。完全一致だけを弾く（「評価実験の設計」のような
# 複合語は中身があるので通す）。
_GENERIC_LABELS = {
    "アブストラクト", "概要", "要旨", "序論", "導入", "イントロ",
    "イントロダクション", "本文", "結論", "まとめ", "考察", "背景",
    "目的", "手法", "方法", "実験", "評価", "結果", "議論", "全体像",
    "内容", "中身", "ポイント", "論点", "テーマ", "トピック", "課題",
    "問題", "詳細", "その他", "補足",
    # 「処理の流れ」が実際にノードになった。一般語どうしの組は包み紙と
    # 同じで情報が無い（固有名詞・具体的な技術名が入れば通る——
    # 「BCIの処理の流れ」は可）。
    "処理", "流れ", "手順", "プロセス", "動向", "技術動向",
    # 「確認対象」「直近の確認点」「確認中の焦点」が実際に帯のチップに
    # 並んだ。会話の進行そのものを指すメタ語で、議論の中身ではない。
    # (「確認バイアス」「焦点距離」のような固有の術語は別の語なので通る)
    "確認", "確認点", "確認事項", "確認対象", "対象", "焦点",
    "直近", "確認中", "直近の確認点", "確認中の焦点", "直近の確認",
    "abstract", "introduction", "conclusion", "summary", "overview",
    "method", "methods", "approach", "background", "results",
    "discussion", "evaluation", "details", "misc", "others",
    # 単独でも情報の無い英語の一般語（"system" 単独のラベルなど）。
    "system", "systems", "technology", "basics", "fundamentals",
    "structure",
}
_GENERIC_KEYS = {normalize_label(w) for w in _GENERIC_LABELS}

# 英語の「一般語だけの組」用の語彙。"computer system" が実際にノードに
# なった。1語でも固有名詞・具体的な技術名が入れば通す（"BCI system" は可。
# "data flow" も通す——日本語側の「データの流れ」を通す判断に合わせ、
# data は入れない）。
_GENERIC_WORDS_EN = {
    "computer", "system", "systems", "overview", "basics", "basic",
    "fundamentals", "essentials", "introduction", "intro", "summary",
    "abstract", "conclusion", "method", "methods", "approach",
    "approaches", "background", "result", "results", "discussion",
    "evaluation", "detail", "details", "process", "processes",
    "procedure", "procedures", "flow", "structure", "technology",
    "technologies", "trend", "trends", "topic", "topics", "theme",
    "themes", "point", "points", "issue", "issues", "problem",
    "problems", "concept", "concepts", "idea", "ideas", "content",
    "contents", "general", "overall", "misc", "other", "others",
    "key", "main", "current",
}
# 組の判定で無視する機能語（"overview of the system" も一般語だけの組）。
_EN_FUNCTION_WORDS = {
    "of", "the", "a", "an", "and", "or", "for", "to", "in", "on", "with",
}


def _is_generic_phrase_en(text: str, min_words: int = 2) -> bool:
    """英語の一般語**だけ**でできた組か（"computer system"）。

    非 ASCII を含むラベル（日本語）は対象外。1語の一般語はここでは
    弾かない——ノード側は _GENERIC_KEYS の完全一致が受け持ち、要点の
    項目としての1語（"Evaluation"）は正当なため。
    """
    if re.search(r"[^\x00-\x7F]", text):
        return False
    words = [w.casefold() for w in re.findall(r"[A-Za-z]+", text)]
    content = [w for w in words if w not in _EN_FUNCTION_WORDS]
    if len(content) < min_words:
        return False
    return all(w in _GENERIC_WORDS_EN for w in content)


# 「◯◯の要点」型の包み紙の尻尾。語幹が具体的なら DERIVATIONAL_SUFFIXES の
# 経路で語幹に畳まれるが、語幹まで一般語（「処理の要点」）・短すぎる
# （畳めない）ものは、包み紙ごと情報が無い。
_GENERIC_TAILS = (
    "の要点", "のポイント", "のまとめ", "の概要", "の全体像",
    # 「処理の流れ」型。語幹が具体的なら通す（「BCIの処理の流れ」は可）。
    # DERIVATIONAL_SUFFIXES には入れない——「◯◯の流れ」は ◯◯ とは別の
    # 中身（流れそのもの）なので、語幹に畳んで改名しない。
    "の流れ", "の手順", "のプロセス", "の動向",
    # 「確認中の焦点」型。語幹が具体的なら通す(「レーザーの焦点」は可)。
    "の焦点", "の対象", "の確認",
)


def is_wrapper_label(label: str) -> bool:
    """「◯◯の要点」型の包み紙で、◯◯ 自体が一般語か短すぎて畳めないもの
    （「処理の要点」）。語幹が具体的なら strip_derivational_suffix が
    語幹に畳むので、ここには来ない。"""
    text = unicodedata.normalize("NFKC", label or "").strip()
    for tail in _GENERIC_TAILS:
        if not text.endswith(tail):
            continue
        stem = text[: -len(tail)].strip()
        if len(stem) < DERIVATIONAL_MIN_STEM or normalize_label(stem) in _GENERIC_KEYS:
            return True
    # 英語の「一般語だけの組」（"computer system"）も包み紙と同じ扱い。
    # 要点（key_points）の入口もこの関数を通るので、英語の組はそこでも
    # 弾かれる（1語の一般語は要点では正当なので弾かない）。
    return _is_generic_phrase_en(text)


def is_generic_label(label: str) -> bool:
    """単独では情報の無い一般語か。

    完全一致（「アブストラクト」「手法」）に加え、「◯◯の要点」型で
    ◯◯ 自体が一般語か短すぎて畳めないもの（「処理の要点」）も弾く。
    """
    if normalize_label(label) in _GENERIC_KEYS:
        return True
    return is_wrapper_label(label)


def is_system_meta_label(label: str, language: str = "ja") -> bool:
    """ラベルが「システムの行動」（議論の中身ではないメタ話題）かを判定する。"""
    text = unicodedata.normalize("NFKC", label or "").strip()
    if not text:
        return False
    if language == "en":
        words = set(re.findall(r"[a-z]+", text.casefold()))
        return bool(words & set(_META_ACTIONS_EN)) and bool(words & set(_META_MATERIALS_EN))
    # 「どんな内容か」「どの論文か」型。中身を指さない疑問形のラベルで、
    # 議論の論点ではなくシステムへの問いかけの写し（実際にノードになった）。
    m = re.match(r"^(どんな|どの|何の|なんの)(.+?)か?$", text)
    if m and m.group(2) in _META_MATERIALS_JA:
        return True
    for action in _META_ACTIONS_JA:
        # 「確認」だけでなく「確認点」（「図解の確認点」が実際にノードに
        # なった）も同じ行為語として見る。
        for suffix in (action, action + "点"):
            if text.endswith(suffix):
                break
        else:
            continue
        head = text[: -len(suffix)]
        # 「図の作成」の「の」だけでなく「ファイルを執筆」「要点を押さえる」の
        # 「を」も落として素材語を照合する。
        if head.endswith("の") or head.endswith("を"):
            head = head[:-1]
        if not head:
            continue
        for material in _META_MATERIALS_JA:
            # 単漢字（「図」）は head 全体との一致だけ。部分一致にすると
            # 「意図」「構図」を巻き込む。
            if len(material) == 1:
                if head == material:
                    return True
            elif material in head:
                return True
    return False


# ---------------------------------------------------------------------------
# 関係名の統制語彙。
#
# 以前は抽出の自由生成に任せていたため、「例」「歴史的類推」「原因」「背景」…と
# 関係名が際限なく増え、議論の最中に線のラベルを読み分けられなかった。
# 語彙は議論の構造化の古典（IBIS の issue/position/argument、Toulmin の
# 根拠・裏付け）に沿って、会話の地図に効く7種へ絞る:
#
#   根拠（〜だから）/ 例（たとえば）/ 対比（一方で）/ 前提(〜を仮定して)/
#   手段（〜によって）/ 帰結（その結果）/ 関連（それ以外の繋がり）
#
# 抽出プロンプトにもこの7語から選ばせる規則を置くが、LLM は同義語へ逸れる
# （「原因」「理由」「実例」…）。ここで決定的に正規化して束を収束させる。
# グラフが自動で張る関係（サブトピック・問い・不確か・用語・論点）は
# 構造上の意味が別なのでそのまま通す。
RELATION_CANON_JA = ("根拠", "例", "対比", "前提", "手段", "帰結", "関連")
RELATION_CANON_EN = ("support", "example", "contrast", "premise", "means", "result", "related")
_RELATION_FIXED = (
    "サブトピック", "問い", "前提", "不確か", "用語", "論点",
    "subtopic", "question", "assumption", "uncertainty", "term", "topic", "point",
)
_RELATION_SYNONYMS: dict[str, str] = {
    # 日本語
    "理由": "根拠", "原因": "根拠", "裏付け": "根拠", "証拠": "根拠", "動機": "根拠",
    "事例": "例", "具体例": "例", "実例": "例", "類推": "例", "類例": "例", "例示": "例",
    "対立": "対比", "対照": "対比", "反例": "対比", "相違": "対比", "緊張": "対比",
    "批判": "対比", "反論": "対比",
    "仮定": "前提", "条件": "前提", "背景": "前提",
    "方法": "手段", "手法": "手段", "実現": "手段", "技術": "手段", "応用": "手段",
    "利用": "手段", "道具": "手段",
    "結果": "帰結", "影響": "帰結", "効果": "帰結", "帰着": "帰結",
    "定義": "用語", "別名": "用語",
    "関係": "関連", "連想": "関連",
    "疑問": "問い", "問題提起": "問い",
    # 英語
    "reason": "support", "cause": "support", "evidence": "support",
    "basis": "support", "justification": "support", "ground": "support",
    "instance": "example", "case": "example", "illustration": "example",
    "analogy": "example",
    "opposition": "contrast", "counterexample": "contrast", "tension": "contrast",
    "critique": "contrast", "difference": "contrast", "comparison": "contrast",
    "condition": "premise",
    "method": "means", "approach": "means", "technique": "means",
    "implementation": "means", "application": "means", "tool": "means", "enables": "means",
    "consequence": "result", "effect": "result", "outcome": "result",
    "impact": "result", "leadsto": "result",
    "definition": "term",
    "relation": "related", "association": "related",
}
# 正規化キー → 正規形。正規形と固定関係は自分自身に写す。
_RELATION_LOOKUP: dict[str, str] = {}
for _canon in (*RELATION_CANON_JA, *RELATION_CANON_EN, *_RELATION_FIXED):
    _RELATION_LOOKUP[normalize_label(_canon)] = _canon
for _syn, _canon in _RELATION_SYNONYMS.items():
    _RELATION_LOOKUP.setdefault(normalize_label(_syn), _canon)


# 収集した情報（YouTube の出典）からノードの画像を得るための URL 解釈。
_YOUTUBE_ID = re.compile(
    r"(?:youtube\.com/(?:watch\?[^#\s]*v=|embed/|shorts/)|youtu\.be/)([A-Za-z0-9_-]{6,})"
)


def _youtube_thumb(url: str) -> str:
    """YouTube の URL ならサムネイル画像の URL を返す。それ以外は空。"""
    match = _YOUTUBE_ID.search(url or "")
    return f"https://i.ytimg.com/vi/{match.group(1)}/mqdefault.jpg" if match else ""


# 列挙の合図。「ひとつめの課題は」と喋っているとき、要点の箇条書きの上でも
# その項目を指すために使う。話し言葉に実際に現れる言い方だけを並べる。
#
# ここは正規化後（NFKC・記号除去）のキーで照合するので、全角数字や
# 読点の有無は吸収される。
_ORDINAL_CUES: tuple[tuple[int, tuple[str, ...]], ...] = (
    (0, ("ひとつめ", "一つ目", "1つ目", "1つめ", "一点目", "1点目", "第一", "1番目", "一番目")),
    (1, ("ふたつめ", "二つ目", "2つ目", "2つめ", "二点目", "2点目", "第二", "2番目", "二番目")),
    (2, ("みっつめ", "三つ目", "3つ目", "3つめ", "三点目", "3点目", "第三", "3番目", "三番目")),
    (3, ("よっつめ", "四つ目", "4つ目", "4つめ", "四点目", "4点目", "第四", "4番目", "四番目")),
)
# 件数の予告（「特徴は3つあります」）。まだ番号は言っていないが、列挙が
# 始まる合図としては最も早い。これを聞いたら抽出を急がせ、箇条書きを
# 追いつかせる（話者が show_key_points を呼び損ねたときの保険）。
# 正規化後のテキストに掛ける。「3つ目」は順序の合図（上）なので除く。
_COUNT_CUE_JA = re.compile(r"[2-9２-９二三四五六七八九][つ点個](?![目め])")
_COUNT_CUE_EN = re.compile(
    r"\b(?:there are|here are|i have|we have|i see)\s+(?:two|three|four|five|\d)\b",
    re.IGNORECASE,
)

# 見出しラベルの中の件数表現（"Popular BCI methods: 3 types"・
# 「侵襲の3種類の技術動向」）。件数つきの見出しの箱に、数と合わない項目
# しか無い状態が実際に報告された（"3 types" の箱に2項目）。項目は減衰・
# 引退で後からも減るので、地図のラベルは件数を**維持できない**——数を
# 明示するなら必ず整合させる、できないなら数を書かない、が原則。
# counted noun（types/種類…）との組だけを件数と見なす（"3D printing"・
# "Five Eyes" のような普通の語は触らない）。
_LABEL_COUNT_JA = re.compile(
    r"([0-9０-９一二三四五六七八九十]{1,2})(つ(?![目め])|種類|類型)の?"
)
_LABEL_COUNT_EN = re.compile(
    r"(?::\s*|-\s*)?\b(\d{1,2}|two|three|four|five|six|seven|eight|nine|ten)\s+"
    r"(types?|kinds?|categories|methods?|approaches?|ways?|factors?|examples?|"
    r"reasons?|steps?|techniques?|trends?|aspects?|options?|pillars?|"
    r"components?|points?)\b(\s+of\b)?",
    re.IGNORECASE,
)
_EN_NUMBER_WORDS = {
    "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10,
}
_JA_NUMBER_CHARS = {
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def _parse_count_token(token: str) -> int | None:
    token = (token or "").strip()
    low = token.casefold()
    if low in _EN_NUMBER_WORDS:
        return _EN_NUMBER_WORDS[low]
    norm = unicodedata.normalize("NFKC", token)
    if norm.isdigit():
        return int(norm)
    if len(token) == 1 and token in _JA_NUMBER_CHARS:
        return _JA_NUMBER_CHARS[token]
    return None


def label_count_cue(label: str) -> int | None:
    """ラベルが明示している件数（「3種類の◯◯」"3 types"）。無ければ None。"""
    text = (label or "").strip()
    m = _LABEL_COUNT_EN.search(text)
    if m:
        return _parse_count_token(m.group(1))
    m = _LABEL_COUNT_JA.search(text)
    if m:
        return _parse_count_token(m.group(1))
    return None


def strip_label_count(label: str) -> str:
    """ラベルから件数表現を外す。"Popular BCI methods: 3 types" →
    "Popular BCI methods"、"3 types of BCI" → "BCI"、
    「侵襲の3種類の技術動向」→「侵襲の技術動向」。空になったら空を返す。"""
    text = (label or "").strip()
    out = _LABEL_COUNT_EN.sub(" ", text)
    out = _LABEL_COUNT_JA.sub("", out)
    out = re.sub(r"\s{2,}", " ", out).strip()
    return out.strip(":：-‐・、, ").strip()


# 件数つき見出しと項目を繋ぐ関係名（add_group / _materialize_key_points が張る）。
_COUNT_GROUP_RELATIONS = {"論点", "point"}

# 番号を言わない列挙（「まず…、次に…、最後に…」）。単体では会話の相槌にも
# 現れる弱い手がかりなので、要点が2件以上あるときだけ使う。
_FIRST_CUES = ("まず", "はじめに", "最初に")
_NEXT_CUES = ("次に", "つぎに", "それから", "続いて")
_LAST_CUES = ("最後に", "さいごに", "最後は")
# 要点との即時照合に使う最短の言い方。
KEY_POINT_MIN_LENGTH = 2

# 英語の列挙の合図。日本語と違い、正規化（空白除去）後の部分一致では
# "seconds" が "second" に、"context" が "next" に誤爆するため、
# **正規化前のテキストに単語境界付きの正規表現**で照合する。
_ORDINAL_PATTERNS_EN: tuple[tuple[int, "re.Pattern[str]"], ...] = tuple(
    (index, re.compile(pattern, re.IGNORECASE))
    for index, pattern in (
        (0, r"\b(first(ly)?|1st|number one)\b"),
        (1, r"\b(second(ly)?|2nd)\b"),
        (2, r"\b(third(ly)?|3rd)\b"),
        (3, r"\b(fourth(ly)?|4th)\b"),
    )
)
_NEXT_EN = re.compile(r"\b(next|moving on)\b", re.IGNORECASE)
_LAST_EN = re.compile(r"\b(final(ly)?|last(ly)?)\b", re.IGNORECASE)


@dataclass
class Node:
    id: str
    label: str
    type: str
    importance: float
    summary: str = ""
    # "conversation" = 会話から生まれた / "document" = 読み込んだ資料そのもの。
    # 画面はこれを見て形を変える（会話の概念は円、外部の資料は角丸四角）。
    source: str = "conversation"
    # 外部の実体を指しているノードの参照先（PDF の URL など）。
    # 出どころを持つノードは、それだけで会話の中での位置づけが違う。
    url: str = ""
    # 収集した情報から当てた画像（資料の図・出典動画のサムネイル）。
    # 画面はノードの塗りに使う。地図の視認性のための飾りであって、
    # 実体は参照事例側にある（_assign_images が割り当てる）。
    image: str = ""
    pinned: bool = False
    parent: str = ""
    # よく参照されている度合い（即時言及・焦点・注視で温まり、毎リビジョン冷める）。
    # 効果は importance と減衰率に畳み込むので、画面へは送らない。
    heat: float = 0.0
    # 箇条書き（key_points）の何番目の項目か（0始まり。項目でなければ None）。
    # 画面の箇条書きモードは箱の中の行をこの順に並べる——初出順のままだと、
    # 既存ノードが項目に再利用されたとき、口頭の列挙・表（show_table）と
    # 並びが食い違う（「表と順序が一致しないと混乱する」と実際に報告された）。
    point_order: int | None = None
    first_rev: int = 0
    last_rev: int = 0

    @property
    def external(self) -> bool:
        """会話の外にある実体（資料・URL）を指しているか。"""
        return self.source == "document" or bool(self.url)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "type": self.type,
            "importance": round(self.importance, 3),
            "summary": self.summary,
            "source": self.source,
            "url": self.url,
            "image": self.image,
            "external": self.external,
            "pinned": self.pinned,
            # 最後に触れられたリビジョン。画面下の帯の並び（新しい順）に使う。
            "last_rev": self.last_rev,
            "parent": self.parent,
            **(
                {"point_order": self.point_order}
                if self.point_order is not None
                else {}
            ),
        }


@dataclass
class KeyPoint:
    """画面2列目に並ぶ「いまの要点」1件。

    text は要約された短文なので、話し言葉の中にはそのままの形では現れない。
    ノードの別名と同じ理由で、会話で実際に使われた言い方（terms）を併せ持つ。
    「いまこの項目を喋っている」を箇条書きの上で示すために使う。
    """

    text: str
    terms: list[str] = field(default_factory=list)

    def keys(self) -> list[str]:
        """発話との照合に使う正規化済みのキー。"""
        raw = [self.text, *self.terms]
        keys = []
        for item in raw:
            key = normalize_label(str(item))
            if len(key) >= KEY_POINT_MIN_LENGTH and key not in keys:
                keys.append(key)
        return keys

    def to_dict(self) -> dict[str, Any]:
        return {"text": self.text, "terms": list(self.terms)}


def _parse_key_point(raw: Any) -> KeyPoint | None:
    """抽出結果／保存状態のどちらの形（文字列 or dict）も受ける。"""
    if isinstance(raw, dict):
        text = str(raw.get("text") or "").strip()
        terms = [str(t).strip() for t in (raw.get("terms") or []) if str(t).strip()]
    else:
        text, terms = str(raw).strip(), []
    if not text:
        return None
    return KeyPoint(text=text, terms=terms[:3])


@dataclass
class Reference:
    """画面右に並ぶ参照事例。グラフのノードとは別枠で持つ。

    会話に出た概念ではなく「指させる足場」なので、地形の中に混ぜると
    どれが議論の対象でどれが例示なのか分からなくなる。
    """

    id: str
    title: str
    kind: str
    note: str
    importance: float = 0.6
    source: str = "conversation"
    topic: str = ""
    # 検索で見つけたものの出典。カードから開けるようにする。
    # 「調べてきた事例」と「言い出しただけの例示」は、出典の有無で見分けられる。
    url: str = ""
    # 画像資料のファイル名。カードにサムネイルを出すのに使う。
    media: str = ""
    # 出どころの資料の題。同じ論文から切り出した複数の図を、右の棚で
    # 枠にまとめて見せるためのグループキー（documents.as_extraction が入れる）。
    group: str = ""
    last_rev: int = 0
    # ユーザーが実際に触れた印。"" / "focused"（カーソルで注視した）/
    # "opened"（動画・図・ページとして画面に開いた）。opened が強い。
    # セッション保存の summary.md で「実際に見たもの」を強調するのに使う。
    engaged: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "kind": self.kind,
            "note": self.note,
            "importance": round(self.importance, 3),
            "source": self.source,
            "topic": self.topic,
            "url": self.url,
            "media": self.media,
            "group": self.group,
            "engaged": self.engaged,
        }


@dataclass
class Edge:
    """2つの概念のあいだの関係。**同じ組には1本しか引きません。**

    抽出は同じ組に「例」「前提」「対比」と別の関係を何度も返します。それを
    そのまま描くと、2つのノードのあいだに線が3本走り、ラベルが重なって
    どれがどれか読めなくなります。関係は1本にまとめ、束ねた数を太さで、
    名前をその上に書いて表します。
    """

    id: str
    source: str
    target: str
    relation: str
    # まとめた関係名。新しいものほど前に来る（いまの文脈で呼ばれた名前を優先）。
    relations: list[str] = field(default_factory=list)
    weight: float = 0.5
    last_rev: int = 0

    def label(self, limit: int = 2) -> str:
        """線の上に書く名前。多すぎると読めないので先頭だけ。"""
        names = self.relations or ([self.relation] if self.relation else [])
        return "・".join(names[:limit])

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source": self.source,
            "target": self.target,
            "relation": self.label(),
            "relations": list(self.relations),
            # 束ねた本数。画面側で太さに使う。
            "count": max(1, len(self.relations)),
            "weight": round(self.weight, 3),
        }


class Thoughtspace:
    """会話から立ち上がる概念地形の現在状態。"""

    def __init__(self, language: str = "ja") -> None:
        # 開けない（url も media も無い）会話由来の参照を捨てるか。
        # setup が検索の有無に合わせて設定する（既定は従来どおり通す）。
        self.require_openable_references = False
        # 列挙の合図（「ひとつめ」/ "first"）の照合方法を言語で切り替える。
        # ラベルや terms の照合は正規化ベースなのでどちらの言語でも同じ。
        self.language = language
        self.nodes: dict[str, Node] = {}
        # パッチで**最後に送った**ノード・エッジの内容（差分の基準。表示専用）。
        self._sent_nodes: dict[str, dict[str, Any]] = {}
        self._sent_edges: dict[str, dict[str, Any]] = {}
        self.edges: dict[str, Edge] = {}
        self.references: dict[str, Reference] = {}
        self.revision = 0
        self.main_topic = ""
        self.key_points: list[KeyPoint] = []
        # 箇条書き全体を表す見出し。main_topic（地図の話題）とは別物——
        # 「要因は3つ」の列挙は話題より狭いことが多く、話題を見出しに
        # 使うと「タイトルが全体を示していない」となる（実際に指摘された）。
        # 空なら画面側が main_topic に落とす。
        self.key_points_title = ""
        # 会話の要約（追記されていく議事録）。key_points が「いまの要点」なのに
        # 対し、こちらは会話全体の経緯。抽出が summary_additions で足し、
        # 消えない（上限まで）。左パネルの上段に出る。
        self.summary_lines: list[str] = []
        # 直近の apply_extraction で追記された行。パッチ組み立て用。
        self._summary_added: list[str] = []
        self.focus: set[str] = set()
        # ユーザーがいまカーソルを乗せているノードの id。
        # 指している最中に減衰で消えられると、「これ」と言った先が無くなる。
        self.gazed = ""
        # True の間、抽出は key_points を置き換えない。話者が show_key_points で
        # 宣言した並びを、列挙し終わるまで抽出の揺れから守る。
        self.keep_key_points = False
        # ユーザーがクリックでピンした要点（「とくに重要な論点」）。
        # key_points（入れ替わる）と違い、抽出には触らせない。まとめ・
        # instructions・summary.md で「必ず拾うもの」として使う。
        self.pinned_points: list[str] = []
        # 表記ゆれ -> ノード id。一度見たラベルは同じノードに吸い込む。
        self._aliases: dict[str, str] = {}
        # 棄却したメタラベルの記録（rev, ラベル）。instructions 経由で
        # 表の AI に「画面には無い」と伝えるための短い記憶。保存はしない
        # （セッションを跨いで意味のある情報ではない）。
        self.rejected_meta: list[tuple[int, str]] = []

    # ------------------------------------------------------------------
    # ノード同定
    # ------------------------------------------------------------------
    def resolve(self, label: str) -> str | None:
        """既存ノードの id を返す。見つからなければ None。

        完全一致 → 包含 → 曖昧一致 の順に試す。包含を曖昧一致より先に見るのは、
        発話途中の切れ端（"Xerox P"）や修飾違い（"PARC起源説" と
        "Xerox PARC起源説"）が、文字列比では閾値に届かないため。
        """
        key = normalize_label(label)
        if not key:
            return None
        if key in self._aliases:
            return self._aliases[key]

        match = (
            self._match_by_containment(key)
            or self._match_by_suffix_variant(key)
            or self._match_by_similarity(key)
            or self._match_by_core(label)
        )
        if match is not None:
            # 別表記として学習し、次回以降は完全一致で解決する。
            self._aliases[key] = match
        return match

    def _match_by_containment(self, key: str) -> str | None:
        best_id, best_length = None, 0
        for alias, node_id in self._aliases.items():
            short, long_ = (alias, key) if len(alias) <= len(key) else (key, alias)
            if len(short) < CONTAIN_MIN_LENGTH:
                continue
            if len(short) / len(long_) < CONTAIN_MIN_RATIO:
                continue
            if short in long_ and len(short) > best_length:
                best_id, best_length = node_id, len(short)
        return best_id

    def _match_by_suffix_variant(self, key: str) -> str | None:
        """語尾が1文字違うだけの表記を同じノードに解決する。

        「制度の変化」と「制度の変革」のような**語尾違い**は、包含でも
        （どちらも相手を含まない）曖昧一致でも（4/6 文字一致 ≈0.8 <閾値）
        拾えず、別ノードとして並ぶ（実際に指摘された）。共通接頭辞が
        SUFFIX_MIN_STEM 以上で、残り（語尾）が両方1文字以内なら同一視する。
        「可視化の利点/欠点」のような対義の組は語尾2文字なので巻き込まない。
        """
        for alias, node_id in self._aliases.items():
            n = min(len(key), len(alias))
            i = 0
            while i < n and key[i] == alias[i]:
                i += 1
            if i >= SUFFIX_MIN_STEM and len(key) - i <= 1 and len(alias) - i <= 1:
                return node_id
        return None

    def _match_by_core(self, label: str) -> str | None:
        """中核（core_key）が同じ既存ノードに解決する（§3.1.2）。

        「保存主体の不明確さ」が立っているところへ「保存主体が再質問されて
        いる」が来たら、新しいノードを作らず同じノードに当てる。固有の実体
        （資料・URL 持ち）は中核で同一視しない（固有名詞は独立のまま）。
        """
        core = core_key(label)
        if len(core) < CORE_MIN_LENGTH:
            return None
        best_id, best_len = None, 0
        for node_id, node in self.nodes.items():
            if node.external or self._permanent(node):
                continue
            other = core_key(node.label)
            if cores_match(core, other) and len(other) > best_len:
                best_id, best_len = node_id, len(other)
        return best_id

    def _match_by_similarity(self, key: str) -> str | None:
        if len(key) < FUZZY_MIN_LENGTH:
            return None
        best_id, best_score = None, 0.0
        for alias, node_id in self._aliases.items():
            if len(alias) < FUZZY_MIN_LENGTH:
                continue
            score = difflib.SequenceMatcher(None, key, alias).ratio()
            if score > best_score:
                best_id, best_score = node_id, score
        return best_id if best_score >= FUZZY_THRESHOLD else None

    # ------------------------------------------------------------------
    # システム操作のメタラベルの棄却の記録

    META_REJECTION_KEEP = 12       # 覚えておく件数の上限
    META_REJECTION_WINDOW = 8      # 「最近」とみなすリビジョン幅

    def _note_meta_rejection(self, label: str) -> None:
        key = normalize_label(label)
        for _, kept in self.rejected_meta:
            if normalize_label(kept) == key:
                return   # 同じラベルは繰り返し記録しない（毎抽出で届きうる）
        self.rejected_meta.append((self.revision, label))
        del self.rejected_meta[: -self.META_REJECTION_KEEP]

    def recent_meta_rejections(self) -> list[str]:
        """最近のリビジョンで棄却したラベル（新しい順）。instructions 用。"""
        floor = self.revision - self.META_REJECTION_WINDOW
        return [label for rev, label in reversed(self.rejected_meta) if rev >= floor]

    def _upsert_node(
        self,
        label: str,
        node_type: str,
        importance: float,
        summary: str = "",
        source: str = "conversation",
        url: str = "",
        touched: set[str] | None = None,
        terms: list[str] | None = None,
        allow_count: bool = False,
    ) -> str | None:
        label = label.strip()
        key = normalize_label(label)
        if not key:
            return None

        # システム操作のメタラベル（「図版の確認」「出典論文の検索」）は
        # ノードとして生まれない。プロンプトで禁じても確率的に漏れるため、
        # ここで決定的に弾く。ユーザーが持ち込んだ資料（source="document"）は
        # 題名がたまたま形に合っても弾かない（持ち込んだ実体は必ず出す）。
        if source != "document" and is_system_meta_label(label, self.language):
            self._note_meta_rejection(label)
            return None
        # 中身の無い一般語（「アブストラクト」「手法」単独）も同じ扱い。
        # 具体性のないラベルは情報が無い（実際に指摘された）。
        if source != "document" and is_generic_label(label):
            self._note_meta_rejection(label)
            return None

        # 件数つきのラベル（"…: 3 types"）は、項目が数どおり揃っていると
        # 呼び元が確認できたとき（allow_count。add_group と箇条書きの見出し）
        # だけ数を残す。それ以外の経路では数を検証できないので外して立てる
        # （「3 types の箱に2項目」が実際に報告された）。残した数は
        # _prune の保護と _reconcile_count_headings が守る。
        count_alias = ""
        if (source != "document" and not allow_count
                and label_count_cue(label) is not None):
            stripped = strip_label_count(label)
            if stripped and normalize_label(stripped) != key:
                count_alias = label
                label = stripped
                key = normalize_label(label)

        node_id = self.resolve(label)
        derived_alias = ""
        if node_id is None and source != "document":
            # 初出が「◯◯の問題」型なら、ノードは裸の「◯◯」で立てる
            # （テーマとしてのラベル）。元の言い回しは別名として登録し、
            # 「◯◯の現状」「◯◯の可能性」の増産を語幹への解決に変える。
            stem, full = strip_derivational_suffix(label)
            if full and not is_system_meta_label(stem, self.language):
                label = stem
                key = normalize_label(stem)
                derived_alias = full
                node_id = self.resolve(stem)
        if node_id is None:
            node_id = key
            # 正規化衝突は resolve で吸収済みなので、ここは常に新規。
            self.nodes[node_id] = Node(
                id=node_id,
                label=label,
                type=node_type if node_type in NODE_TYPES else "concept",
                importance=max(0.2, min(1.0, importance)),
                summary=summary,
                source=source,
                url=url,
                first_rev=self.revision,
                last_rev=self.revision,
            )
        else:
            node = self.nodes[node_id]
            # 発話の途中で "Xerox P" のような断片からノードが生まれることがある。
            # 後からより完全なラベルが来たら、そちらを正式な表示名に昇格させる。
            # ただし**話題と資料は改名しない**。「超個体の設計条件の論点」の
            # ような見出しが包含一致で話題に吸収されると、この昇格が話題名を
            # 静かに書き換えてしまう（実際にテストで検出。話題名は main_topic の
            # 表示そのもの・資料の題は出自の記録なので、どちらも守る）。
            if (node.type not in ("topic", "document")
                    and normalize_label(node.label) in key
                    and len(label) > len(node.label)):
                node.label = label
            # 言及されるたび少しずつ重みを足す。提案値だけに従うと、
            # LLM が毎回違う数字を返して重要度が振動する。
            node.importance = min(1.0, 0.6 * node.importance + 0.4 * importance + 0.08)
            node.last_rev = self.revision
            if summary and not node.summary:
                node.summary = summary
            # 出どころは後から分かることがある（会話に出た語が、あとで
            # 資料として読み込まれる）。上書きはするが、消しはしない。
            if url:
                node.url = url
            if source == "document":
                node.source = source
            # topic と document は他の型に降格させない。
            # topic は main_topic の座を守るため。document は、会話の中で
            # 資料名が概念として言及されたときに「ただの概念」に化けると、
            # どれが持ち込んだ資料なのか地図から分からなくなるため。
            if node.type not in ("topic", "document") and node_type in NODE_TYPES:
                node.type = node_type

        self._aliases[key] = node_id
        # 「◯◯の問題」型の初出から語幹ノードを立てた場合、元の言い回しも
        # 別名にする（次に同じ言い方が来ても語幹に解決される）。
        for alias in (derived_alias, count_alias):
            if not alias:
                continue
            alias_key = normalize_label(alias)
            if alias_key and alias_key not in self._aliases:
                self._aliases[alias_key] = node_id

        # 会話で実際に使われた言い方を別名として登録する。ラベルは要約なので
        # 話し言葉には現れず、これが無いと発話との即時照合がほとんど当たらない。
        for term in terms or []:
            term_key = normalize_label(str(term))
            if len(term_key) >= MENTION_MIN_LENGTH and term_key not in self._aliases:
                self._aliases[term_key] = node_id

        if touched is not None:
            touched.add(node_id)
        return node_id

    def _upsert_edge(
        self, source: str, target: str, relation: str, touched: set[str] | None = None
    ) -> str | None:
        if source == target or source not in self.nodes or target not in self.nodes:
            return None
        relation = self._canonical_relation(relation)
        # id は向きを問わない組で作る。同じ2つを結ぶ線は、向きが逆でも1本に
        # まとめる。逆向きの線が並んでいても、地図としては同じ「繋がり」で、
        # 2本描くと重なって読めなくなるだけ。
        edge_id = "|".join(sorted((source, target)))
        edge = self.edges.get(edge_id)
        if edge is None:
            self.edges[edge_id] = Edge(
                id=edge_id,
                source=source,
                target=target,
                relation=relation,
                relations=[relation],
                last_rev=self.revision,
            )
        else:
            # 同じ関係名なら重みだけ増やす。違う名前なら束に加える。
            # 新しいものを先頭に置き、線の上にはそれを書く（いまの文脈で
            # 呼ばれた名前を優先する）。
            if relation in edge.relations:
                edge.relations.remove(relation)
            edge.relations.insert(0, relation)
            del edge.relations[MAX_EDGE_RELATIONS:]
            edge.relation = relation
            edge.weight = min(1.0, edge.weight + 0.15)
            edge.last_rev = self.revision
        if touched is not None:
            touched.add(edge_id)
        return edge_id

    def _canonical_relation(self, relation: str) -> str:
        """関係名を統制語彙（ファイル冒頭の7種＋固定関係）へ寄せる。

        完全一致 → 包含（「歴史的類推」⊃「類推」→ 例）→ どれにも
        当たらなければ「関連」。抽出の逸脱をここで決定的に吸収しないと、
        束（relations）が同義語で埋まって語彙を絞った意味がなくなる。
        """
        fallback = "related" if self.language == "en" else "関連"
        key = normalize_label(relation)
        if not key:
            return fallback
        if key in _RELATION_LOOKUP:
            return _RELATION_LOOKUP[key]
        # 修飾付き（「歴史的類推」）は中の語で当てる。長いキーを優先し、
        # 1文字キー（「例」）は何にでも当たるので包含には使わない。
        for lookup_key in sorted(_RELATION_LOOKUP, key=len, reverse=True):
            if len(lookup_key) >= 2 and lookup_key in key:
                return _RELATION_LOOKUP[lookup_key]
        return fallback

    # ------------------------------------------------------------------
    # 抽出結果の取り込み
    # ------------------------------------------------------------------
    def apply_extraction(self, data: dict[str, Any]) -> dict[str, Any]:
        """抽出結果をマージし、ブラウザに送る差分パッチを返す。"""
        self.revision += 1
        before_nodes = {nid: n.to_dict() for nid, n in self.nodes.items()}
        before_edges = {eid: e.to_dict() for eid, e in self.edges.items()}

        touched_nodes: set[str] = set()
        touched_edges: set[str] = set()

        if not self.keep_key_points:
            points = [_parse_key_point(raw) for raw in (data.get("key_points") or [])]
            # エージェントの作業（「図の作成」）や包み紙（「処理の要点」）は
            # 箇条書きにも出さない。ノードの棄却（_upsert_node）と同じ物差し
            # ——箇条書きだけに残ると、そこから materialize で地図へ戻る。
            # 一般語の完全一致（「評価」単独）は要点では**許す**——列挙の
            # 項目としては正当（「3つの課題: 遅延・コスト・評価」）。落とすのは
            # 作業（メタ）と包み紙（「処理の要点」）だけ。
            self.key_points = [
                point for point in points
                if point is not None
                and not is_system_meta_label(point.text, self.language)
                and not is_wrapper_label(point.text)
            ][:MAX_KEY_POINTS]
            # 見出しも抽出に付けさせる（無ければ空＝画面は話題に落とす）。
            # 件数つきの見出し（「3つの◯◯」）は、項目が数どおり並んで
            # いるときだけ数を残す（数と整合しない見出しは実際に報告された）。
            title = str(data.get("key_points_title") or "").strip()
            want = label_count_cue(title)
            if want is not None and len(self.key_points) != want:
                title = strip_label_count(title) or title
            self.key_points_title = title

        self._summary_added = self._append_summary(data.get("summary_additions") or [])

        main_topic = (data.get("main_topic") or "").strip()
        topic_id = None
        if main_topic:
            topic_id = self._upsert_node(
                main_topic, "topic", 1.0, touched=touched_nodes
            )
            if topic_id:
                self.nodes[topic_id].type = "topic"
                self.main_topic = self.nodes[topic_id].label
                # 話題は常に1つだけにする。過去の話題を topic のまま残すと、
                # 会話が進むほど「いまの話題」を示す大きなノードが増えていき、
                # どれが現在地なのか分からなくなる。降格させても、
                # 概念としては地図に残るので文脈は失われない。
                for node_id, node in self.nodes.items():
                    if node_id != topic_id and node.type == "topic":
                        node.type = "concept"

        # 自動で張るエッジの関係名。抽出由来の relation は言語指示で揃うが、
        # ここはグラフ側の固定文字列なので、自分で言語に合わせる
        # （--lang en で「サブトピック」が残っていた）。
        english = self.language == "en"

        for sub in data.get("subtopics") or []:
            sid = self._upsert_node(sub, "subtopic", 0.72, touched=touched_nodes)
            if sid and topic_id:
                self._upsert_edge(topic_id, sid,
                                  "subtopic" if english else "サブトピック",
                                  touched_edges)

        for item in data.get("concepts") or []:
            if not isinstance(item, dict):
                continue
            self._upsert_node(
                item.get("label", ""),
                item.get("type", "concept"),
                float(item.get("importance") or 0.5),
                summary=item.get("summary", ""),
                source=item.get("source", "conversation"),
                url=item.get("url", ""),
                touched=touched_nodes,
                terms=item.get("terms"),
            )

        # 抽出が提案した「同じ趣旨の言い換え」の統合。提案は LLM、実行と検証は
        # こちら（固有の実体は統合しない・ピンは残す側を優先）。
        merged_nodes, merged_edges = self._apply_merges(
            data.get("merges") or [], touched_nodes
        )

        # 単純な文字列リストは、対応する型のノードとして取り込み、話題に繋ぐ。
        for field_name, node_type, weight, relation_ja, relation_en in (
            ("questions", "question", 0.6, "問い", "question"),
            ("assumptions", "assumption", 0.55, "前提", "assumption"),
            ("uncertainties", "uncertainty", 0.55, "不確か", "uncertainty"),
            ("important_terms", "term", 0.5, "用語", "term"),
        ):
            relation = relation_en if english else relation_ja
            for text in data.get(field_name) or []:
                nid = self._upsert_node(text, node_type, weight, touched=touched_nodes)
                if nid and topic_id:
                    self._upsert_edge(topic_id, nid, relation, touched_edges)

        # 箇条書きの論点と見出しを地図のノードにもする。会話に即応する概念より
        # 議論として重要なので、長く残す（実際にそう要望された）。
        # main_topic の確定より**後**に呼ぶこと（見出しを話題に繋ぐため）。
        self._materialize_key_points(touched_nodes, touched_edges)

        self._apply_contains(data.get("contains") or [])
        self._apply_references(data.get("references") or [])

        for rel in data.get("relationships") or []:
            if not isinstance(rel, dict):
                continue
            src = self.resolve(rel.get("source", "") or "")
            dst = self.resolve(rel.get("target", "") or "")
            if src and dst:
                self._upsert_edge(src, dst, rel.get("relation", ""), touched_edges)

        # ユーザーが「ここが大事」「その視点が面白い」と明言した概念は
        # 自動でピン留めする（残り続け、あとで立ち返れる。外すのはクリック）。
        self._apply_emphasis(data.get("emphasized") or [], touched_nodes)

        # 焦点。明示指定が無ければ、このリビジョンで触れたノードを焦点とみなす。
        focus_labels = data.get("focus") or []
        focus_ids = {fid for fid in (self.resolve(f) for f in focus_labels) if fid}
        self.focus = focus_ids or set(touched_nodes)
        # AI（抽出）が着目した頻度もノードの目立ち方に効かせる。
        self.add_heat(self.focus, HEAT_FOCUS)

        self._decay(touched_nodes, touched_edges)
        removed_nodes, removed_edges = self._prune()
        # 件数つき見出しの数を実際の項目数と突き合わせる（統合などで正当に
        # 数が減ったら、見出しから数を外して嘘を残さない）。
        self._reconcile_count_headings(touched_nodes)
        # 統合で消えたノード・繋ぎ替えたエッジも削除としてブラウザへ届ける。
        # 入れないと、吸収されたノードが画面に残り続ける。
        removed_nodes |= merged_nodes
        removed_edges |= merged_edges
        # 似た概念の決定的な集約（§3.1.2）。resolve の段階で同一視し損ねた組
        # （別々の抽出で立った・後から尾の違う表現が来た）を、毎リビジョン
        # 掃除する。LLM の merges は確率的に漏れるので、こちらが本体。
        core_nodes, core_edges = self._consolidate_similar(touched_nodes)
        removed_nodes |= core_nodes
        removed_edges |= core_edges
        self._assign_images()

        return self._build_patch(before_nodes, before_edges, removed_nodes, removed_edges)

    def _apply_contains(self, groups: list[Any]) -> None:
        """入れ子（親の中に子を描く）を設定する。

        入れ子は地図の意味を強く主張する表現なので、条件を満たさないものは
        黙って捨てる。誤った入れ子は、関係が無いという情報より害が大きい。

        - 親子とも既存ノードであること
        - 自分自身を親にしない
        - 1段だけ（親が誰かの子になっているなら入れ子にしない）
        """
        for group in groups:
            if not isinstance(group, dict):
                continue
            parent_id = self.resolve(group.get("parent", "") or "")
            if parent_id is None or parent_id not in self.nodes:
                continue
            # 親自身が誰かの子なら、孫ができてしまうので採用しない。
            if self.nodes[parent_id].parent:
                continue

            for child in group.get("children") or []:
                child_id = self.resolve(str(child))
                if child_id is None or child_id == parent_id:
                    continue
                if child_id not in self.nodes:
                    continue
                # この子がすでに誰かの親なら、入れ子が2段になるので採用しない。
                if any(n.parent == child_id for n in self.nodes.values()):
                    continue
                self.nodes[child_id].parent = parent_id

    def _upsert_reference(self, item: Any, source: str) -> None:
        if not isinstance(item, dict):
            return
        title = (item.get("title") or "").strip()
        key = normalize_label(title)
        if not key:
            return

        # 地図にもうノードとして立っているものは、参照事例には並べない。
        #
        # 抽出は放っておくと、会話に出たばかりの固有名詞をそのまま references にも
        # 書き写す。すると右の棚が「いま話しているキーワードの並び」になり、
        # 「たとえばこれ」と指すための足場という役目を失う（実際にそうなった）。
        # 検索で裏を取ったもの（web）と、ユーザーが明示的に持ち込んだ資料
        # （document。add_document_reference 経由）は、地図と重なっていても
        # 開き直せる実体として意味があるので残す。落とすのは会話由来だけ。
        if source == "conversation" and self.resolve(title) is not None:
            return

        # 開けないカードを棚に出さない。会話由来の参照は出典 URL も画像も
        # 持たないことがあり、「見せて」に応えられないカードになる（実際に
        # 報告された）。検索が生きている構成では、実在の出典で棚を埋めるのは
        # 自動検索の役目（§6.3）なので、開けない提案はここで落とす。
        # --no-search のとき（require_openable_references が False）だけは、
        # 抽出の控えめな肩代わり（NO_SEARCH_REFERENCES）を通す。
        if (
            self.require_openable_references
            and source == "conversation"
            and not (item.get("url") or "").strip()
            and not (item.get("media") or "").strip()
        ):
            return

        existing = self.references.get(key)
        if existing is None:
            self.references[key] = Reference(
                id=key,
                title=title,
                kind=item.get("kind", "事例"),
                note=clip_note(item.get("note") or ""),
                source=source,
                url=(item.get("url") or "").strip(),
                media=(item.get("media") or "").strip(),
                group=(item.get("group") or "").strip(),
                # どの話題のときに出てきたかを記録する。会話が別の主題へ移ったとき、
                # 画面に残っている事例が「いまの話に関係あるのか、前の話の残りなのか」
                # を見分けられないと、参照の足場としてかえって邪魔になる。
                # 資料のように話題に紐づかないものは、呼び出し側が指定する。
                topic=(item.get("topic") or self.main_topic),
                last_rev=self.revision,
            )
            return

        existing.importance = min(1.0, existing.importance + 0.15)
        existing.last_rev = self.revision
        if item.get("note"):
            existing.note = clip_note(item["note"])
        if item.get("url"):
            existing.url = item["url"].strip()
        if item.get("media"):
            existing.media = item["media"].strip()
        if item.get("group"):
            existing.group = item["group"].strip()
        # 検索で裏付けが取れたもの・資料として持ち込まれたものは、
        # その出どころを優先して表示する。
        if source in {"web", "document"}:
            existing.source = source

    def add_web_references(self, items: list[Any]) -> list[dict[str, Any]]:
        """検索で見つけたものを参照事例に加える。

        抽出とは別のタイミングで呼ばれるため、ここでは減衰させない。
        減衰は抽出のリビジョンに紐づく処理で、検索のたびに走らせると
        会話由来の事例が不当に早く消える。
        """
        for item in items:
            self._upsert_reference(item, source="web")
        self._trim_references()
        return self.reference_list()

    def add_document_reference(self, item: Any) -> list[dict[str, Any]]:
        """ユーザーが持ち込んだ資料そのものを参照カードとして登録する。

        地図の document ノードと題が重なるが、それは承知の上。ドロップした
        資料が右の棚から見えないと「読み込めたのかどうか分からない・
        開き直せない」ため、明示的に持ち込まれたものはカードにする
        （実際にそう要望された）。減衰の扱いは add_web_references と同じで、
        検索や抽出のリビジョンに紐づけない。
        """
        self._upsert_reference(item, source="document")
        self._trim_references()
        return self.reference_list()

    def _apply_references(self, items: list[Any]) -> None:
        """参照事例を取り込む。並び順が毎回変わると指しにくいので、
        既にあるものは同じ id のまま更新し、新規だけ追加する。"""
        for item in items:
            self._upsert_reference(item, source="conversation")

        for key, reference in self.references.items():
            if reference.last_rev != self.revision:
                reference.importance *= REFERENCE_DECAY

        self._trim_references()

    def _trim_references(self) -> None:
        # 古い順・弱い順に落として上限内に収める。
        if len(self.references) > MAX_REFERENCES:
            ranked = sorted(
                self.references.values(), key=lambda r: (r.last_rev, r.importance)
            )
            for reference in ranked[: len(self.references) - MAX_REFERENCES]:
                self.references.pop(reference.id, None)

    def mark_reference_engaged(self, label: str, how: str) -> None:
        """ユーザーが実際に触れた参照事例に印を付ける。

        how は "focused"（注視）か "opened"（画面に開いた）。opened の方が
        強い事実なので focused では上書きしない。label は画面から来る題
        （注視のラベル・set_viewing の title）なので、id との照合は
        find_reference_mentions と同じく正規化＋双方向の包含で行う。
        """
        key = normalize_label(label)
        if len(key) < REFERENCE_MENTION_MIN_LENGTH:
            return
        for rid, reference in self.references.items():
            if key == rid or key in rid or rid in key:
                if how == "opened" or not reference.engaged:
                    reference.engaged = how
                return

    @staticmethod
    def _reference_image(reference: Reference) -> str:
        """参照事例から使える画像 URL を返す。無ければ空。

        media（資料から切り出した図。ローカル配信）を出典の動画サムネイル
        より優先する。media 名には '#' が入る（`資料名#fig1.png`）ので、
        素の f-string で組むと fragment に化ける。必ずエンコードする。
        """
        if reference.media:
            return "/media/" + quote(reference.media, safe="")
        return _youtube_thumb(reference.url)

    def _assign_images(self) -> None:
        """収集した情報の画像を、対応するノードの塗りに割り当てる。

        「Engelbart」のノードに、検索で見つかったデモ動画のサムネイルが
        付く、という経路。画像はここで作らず、既に手元にあるもの
        （参照事例の media・出典の YouTube・ノード自身の url）だけを使う。

        照合は find_mentions と同じく別名テーブル全体 × 参照事例の題。
        ラベルは要約された名詞句なので、題との照合はラベルだけでは当たらない。
        一度付いた画像は上書きしない。抽出のたびに画像が入れ替わると、
        ノードの見た目が発話のたびに揺れる（重要度の平滑化と同じ理由）。
        """
        for node in self.nodes.values():
            if not node.image:
                # ノード自身が動画を指しているなら、それが最良の画像。
                node.image = _youtube_thumb(node.url)

        candidates = [
            (reference, self._reference_image(reference))
            for reference in self.references.values()
        ]
        # media（資料の図）を出典サムネイルより先に、同格なら新しい順に。
        candidates = sorted(
            (pair for pair in candidates if pair[1]),
            key=lambda pair: (not bool(pair[0].media), -pair[0].last_rev),
        )
        # 出典 URL が一致するなら、題の照合を待たずにその画像を使う
        # （「画像が埋め込めるなら積極的に」という要望。同じ出典なので
        # 取り違えの心配が無い。候補は media 優先・新しい順に並んでいる
        # ので、同じ URL の最初の候補＝最良の画像が勝つ）。
        by_url: dict[str, str] = {}
        for reference, image in candidates:
            if reference.url and reference.url not in by_url:
                by_url[reference.url] = image
        for node in self.nodes.values():
            if not node.image and node.url and node.url in by_url:
                node.image = by_url[node.url]
        for reference, image in candidates:
            title_key = normalize_label(reference.title)
            for alias, node_id in self._aliases.items():
                node = self.nodes.get(node_id)
                if node is None or node.image:
                    continue
                # 短い別名（"AI" 等）は何にでも当たるので照合しない。
                if len(alias) >= CONTAIN_MIN_LENGTH and alias in title_key:
                    node.image = image
                elif len(title_key) >= CONTAIN_MIN_LENGTH and title_key in alias:
                    node.image = image

    def toggle_node_pin(self, node_id: str) -> bool | None:
        """ノードのピンをトグルする。新しい状態を返す（無ければ None）。

        ピンされたノードは**減衰も削除もされない**。外すのはユーザーの
        クリックだけ（マークしたノードが議論の進行で消える、と実際に
        報告されたため。手で外せるものを自動で掃除する必要はない）。
        """
        node = self.nodes.get(node_id)
        if node is None:
            return None
        node.pinned = not node.pinned
        return node.pinned

    def toggle_point_pin(self, text: str) -> bool:
        """要点（箇条書きの文言）のピンをトグルする。新しい状態を返す。"""
        text = text.strip()
        if text in self.pinned_points:
            self.pinned_points.remove(text)
            return False
        self.pinned_points.append(text)
        return True

    def pinned_highlights(self) -> list[str]:
        """ユーザーが「とくに重要」とピンで印を付けたものの一覧。

        ノードのラベルと要点の文言を合わせて返す。instructions・終了時の
        要約・summary.md が「必ず拾うもの」として読む。
        """
        labels = [n.label for n in self.nodes.values() if n.pinned]
        return labels + [p for p in self.pinned_points if p not in labels]

    def reference_list(self) -> list[dict[str, Any]]:
        """新しい順に全件返す。画面側でスクロールして見返せるようにする。

        直近のリビジョンで触れられたものには current を立てる。古いものも
        残すが、いま効いているものと見分けられる必要がある。
        """
        ranked = sorted(
            self.references.values(), key=lambda r: (-r.last_rev, -r.importance)
        )
        items = []
        for reference in ranked:
            entry = reference.to_dict()
            entry["current"] = reference.last_rev >= self.revision - RECENT_REVISIONS
            items.append(entry)
        return items

    @staticmethod
    def _permanent(node: Node) -> bool:
        """減衰も削除もしないノード。

        - 資料そのもの（会話が別の話題へ移っても、共有されている事実は変わらない）
        - いま指しているもの（指し先が消えると「これ」が宙に浮く）

        pin は以前ここに居たが、「消えにくいが不滅ではない」に変えた
        （減衰を遅らせる。_decay の PINNED_DECAY）。ユーザーが昔ピンした
        論点で地図が埋まり続けるのを防ぐ。
        """
        return node.type == "document"

    def apply_insights(self, data: dict[str, Any]) -> dict[str, Any]:
        """深い抽出（遅い上位モデル）が掘り出した論点を地図に足す。

        apply_extraction とは別の入口にしてある。あちらはリビジョンを進めて
        減衰・削除・要点の入れ替えまで行うが、深い抽出は**足すだけ**:
        数分おきの追加のために他のノードを余計に減衰させたり、
        画面の要点（key_points）を消したりしてはいけない。

        掘り出された論点は重要度を平滑化せずそのまま受け、熱も与える
        （「大事な論点」として出てきた以上、すぐ消えては意味がない）。
        """
        before_nodes = {nid: n.to_dict() for nid, n in self.nodes.items()}
        before_edges = {eid: e.to_dict() for eid, e in self.edges.items()}

        touched: set[str] = set()
        for item in data.get("insights") or []:
            if not isinstance(item, dict):
                continue
            node_id = self._upsert_node(
                item.get("label", ""),
                item.get("type", "concept"),
                float(item.get("importance") or 0.65),
                summary=item.get("summary", ""),
                touched=touched,
                terms=item.get("terms"),
            )
            if node_id:
                self.add_heat([node_id], HEAT_FOCUS)

        for rel in data.get("relationships") or []:
            if not isinstance(rel, dict):
                continue
            src = self.resolve(rel.get("source", "") or "")
            dst = self.resolve(rel.get("target", "") or "")
            if src and dst:
                self._upsert_edge(src, dst, rel.get("relation", ""), None)

        return self._build_patch(before_nodes, before_edges, set(), set())

    def add_group(self, title: str, items: list[Any]) -> dict[str, Any]:
        """見出しと項目の組を、箱（subtopic）＋中のラベル（idea）として立てる。

        「侵襲の3つの技術動向」のような**件数つきの見出しだけ**がノードに
        なり、肝心の3項目がラベルになっていない、という指摘への対応。
        show_table で表を出したときも、同じ名前（表の題と1列目）で箱と
        ラベルを地図に立て、表と地図の対応を取る。

        apply_insights と同じ「足すだけ」の入口: リビジョンを進めず、
        減衰も要点（key_points）も一切触らない。構造は
        _materialize_key_points と同じ（見出し=subtopic を話題へ
        「サブトピック」で、各項目=idea を見出しへ「論点」で繋ぎ、
        HEAT_KEYPOINT で残す。containment ではなくエッジ——箇条書き・
        マインドマップの箱はエッジの木から導出される）。
        """
        heading = str(title or "").strip()
        labels = [str(item or "").strip() for item in items or []]
        labels = [label for label in labels if label]
        if not heading or not labels:
            return {}

        # 「3つある」は情報として有効なので、**項目が数どおり揃っている
        # ときは見出しの件数を残す**（数と箱の中身は _prune の保護と
        # _reconcile_count_headings が守る）。揃っていないときは
        # _upsert_node が件数を外して立てる（数を明示するなら必ず整合、
        # できないなら数を書かない）。
        want = label_count_cue(heading)
        heading_allow = want is not None and want == len(labels)

        before_nodes = {nid: n.to_dict() for nid, n in self.nodes.items()}
        before_edges = {eid: e.to_dict() for eid, e in self.edges.items()}
        touched: set[str] = set()
        touched_edges: set[str] = set()
        english = self.language == "en"

        topic_id = self.resolve(self.main_topic) if self.main_topic else None
        title_id = self._upsert_node(
            heading, "subtopic", 0.8, touched=touched, allow_count=heading_allow
        )
        if title_id == topic_id:
            title_id = None   # 見出しが話題そのものなら、項目は話題へ直接
        if title_id:
            self.add_heat([title_id], HEAT_KEYPOINT)
            if topic_id:
                self._upsert_edge(
                    topic_id, title_id,
                    "subtopic" if english else "サブトピック", touched_edges,
                )
        anchor = title_id or topic_id
        for index, label in enumerate(labels):
            node_id = self._upsert_node(label, "idea", 0.65, touched=touched)
            if not node_id or node_id == anchor:
                continue
            self.nodes[node_id].point_order = index
            self.add_heat([node_id], HEAT_KEYPOINT)
            if anchor:
                self._upsert_edge(
                    anchor, node_id, "point" if english else "論点", touched_edges,
                )

        if not touched and not touched_edges:
            return {}
        # 項目が既存ノードへ吸収されて数が欠けたら、見出しの数を外す。
        self._reconcile_count_headings(touched)
        return self._build_patch(before_nodes, before_edges, set(), set())

    def _materialize_key_points(
        self, touched_nodes: set[str], touched_edges: set[str]
    ) -> None:
        """箇条書きの論点と見出しを、地図のノードとしても立てる。

        会話に即応して出てくる概念はすぐ減衰してよいが、要点として立った
        論点は議論の骨格なので、ノードとして長く残す（実際にそう要望された）。
        仕掛けは pin ではなく**強い熱**（HEAT_KEYPOINT）: 箇条書きに立って
        いる間は毎抽出で再加熱されて残り続け、箇条書きから外れれば冷めて、
        普通のノードと同じようにやがて消える（不滅ではない）。

        見出しはサブトピックとして話題に繋ぎ、各論点は見出し（無ければ話題）
        に「論点」で繋ぐ。繋がないと地図で孤島になる。

        **ラベルは箇条書きの表記をそのまま使う。** 論点が既存の似たノード
        （抽出が別の言い回しで出した概念）に resolve で吸収されると、画面には
        「似ているが違う名前」が並び、箇条書きと地図の対応が読めない
        （実際に混乱すると指摘された）。箇条書きは議論の骨格なので、その
        表記を正とし、吸収先のラベルを箇条書きの文言に付け替える（元の
        ラベルは別名として残り、以後の言及も同じノードに当たる）。
        """
        english = self.language == "en"
        topic_id = self.resolve(self.main_topic) if self.main_topic else None

        def adopt_label(node_id: str, text: str) -> None:
            # 話題と資料は名前を守る（話題名の乗っ取り・資料の題の書き換えは
            # どちらも既存の不変条件）。それ以外は箇条書きの表記を正とする。
            node = self.nodes[node_id]
            if node.type in ("topic", "document") or node.label == text:
                return
            node.label = text

        title_id = None
        if self.key_points_title:
            # 見出しの件数は set_key_points / apply_extraction が項目数と
            # 突き合わせ済みなので、そのまま地図の箱にも残す（allow_count）。
            title_id = self._upsert_node(
                self.key_points_title, "subtopic", 0.8, touched=touched_nodes,
                allow_count=True,
            )
            # 見出しが話題そのものに包含一致で当たることがある（「◯◯」と
            # 「◯◯の論点」）。そのときは見出しノードを別に立てず、論点は
            # 話題へ直接ぶら下げる（話題を見出しに改名させない）。
            if title_id == topic_id:
                title_id = None
            if title_id:
                adopt_label(title_id, self.key_points_title)
                self.add_heat([title_id], HEAT_KEYPOINT)
                if topic_id:
                    self._upsert_edge(
                        topic_id, title_id,
                        "subtopic" if english else "サブトピック", touched_edges,
                    )

        anchor = title_id or topic_id
        for index, point in enumerate(self.key_points):
            node_id = self._upsert_node(
                point.text, "idea", 0.7, touched=touched_nodes, terms=point.terms
            )
            if not node_id:
                continue
            adopt_label(node_id, point.text)
            # 箇条書きの並び（＝口頭の列挙・表と同じ順）を画面に伝える。
            # 既存ノードの再利用でも宣言の順に上書きする。
            self.nodes[node_id].point_order = index
            self.add_heat([node_id], HEAT_KEYPOINT)
            if anchor:
                self._upsert_edge(
                    anchor, node_id,
                    "point" if english else "論点", touched_edges,
                )

    def _apply_emphasis(self, labels: list[Any], touched: set[str]) -> None:
        """ユーザーが重要だと明言した概念を**目立たせる**（ピンはしない）。

        「ここが大事」のような発言から抽出が emphasized を返す。以前は
        ここで pinned にしていたが、**ピンはユーザーのクリックだけ**という
        指定に変更された（AI・システムが勝手にピンし、「あなたがピンした
        ◯◯」と実際には無いピンを口にする事故が起きた）。効果は強い熱と
        重要度の底上げ（大きく・消えにくく）に留め、pinned には触れない。
        """
        for label in labels[:2]:
            node_id = self.resolve(str(label or "").strip())
            if not node_id:
                continue
            node = self.nodes[node_id]
            # 目立たせる（大きさは importance が決める）。既に大きければ保つ。
            node.importance = min(1.0, max(node.importance, 0.85))
            self.add_heat([node_id], HEAT_FULL)
            touched.add(node_id)

    def _apply_merges(
        self, merges: list[Any], touched: set[str] | None = None
    ) -> tuple[set[str], set[str]]:
        """抽出が提案した「同じ趣旨の言い換え」を統合する。

        提案は LLM（既知ラベル一覧を毎回見ている）、実行と検証はこちら。
        文字列の曖昧一致（resolve）では「即時性と深度」と「即答と深掘りの分離」
        のような**意味の言い換え**を捉えられないため、そこだけ LLM に任せる。
        誤統合は分裂より害が大きいので、検証は厳しめに:

        - 両方が既存ノードに解決できること（別々のノードであること）
        - 固有の実体（document 型・URL 持ち＝external）は統合しない。
          固有名詞は独立したノードのままにする、という要望
        - ピンされている方を残す（両方ピンなら keep の指定に従う）
        - 1回の抽出で最大2組

        返り値は（消えたノード id, 繋ぎ替えで消えたエッジ id）。パッチの
        削除に合流させる。
        """
        removed_nodes: set[str] = set()
        removed_edges: set[str] = set()
        # 上限はプロンプト側の「最大5組」と揃える（表現の細かい差のノードが
        # 増えて画面に収まらない、と報告され 2→3→5 に広げた。決定的な集約
        # （_consolidate_similar）が本体で、こちらは意味の言い換えの補完）。
        for item in (merges or [])[:5]:
            if not isinstance(item, dict):
                continue
            keep_id = self.resolve((item.get("keep") or "").strip())
            absorb_id = self.resolve((item.get("absorb") or "").strip())
            if not keep_id or not absorb_id or keep_id == absorb_id:
                continue
            keep = self.nodes[keep_id]
            absorb = self.nodes[absorb_id]
            if self._permanent(keep) or self._permanent(absorb):
                continue
            if keep.external or absorb.external:
                continue
            if absorb.pinned and not keep.pinned:
                keep_id, absorb_id = absorb_id, keep_id
                keep, absorb = absorb, keep
            removed_edges |= self._merge_nodes(keep_id, absorb_id)
            removed_nodes.add(absorb_id)
            if touched is not None:
                # 統合はそのノードへの言及でもある。このリビジョンの減衰で
                # 統合直後に縮まないようにする。
                touched.add(keep_id)
        return removed_nodes, removed_edges

    def _consolidate_similar(
        self, touched: set[str] | None = None
    ) -> tuple[set[str], set[str]]:
        """中核（core_key）が同じ・包含・酷似のノード対を決定的に統合する。

        対象は会話由来の抽象概念だけ: 固有の実体（external）・資料（permanent）
        は触らない。箇条書きの項目どうし（両方に point_order）も統合しない
        （列挙の項目はたとえ中核が似ていても別の項目——「3つ」の数が崩れる）。
        残す側は ピン > 話題（topic）> 重要度 > 短いラベル の順。
        1リビジョンの統合は CONSOLIDATE_MAX_PER_REV までにして画面の跳びを抑える
        （残りは次のリビジョンで続く）。
        """
        removed_nodes: set[str] = set()
        removed_edges: set[str] = set()
        candidates = [
            n for n in self.nodes.values()
            if not n.external and not self._permanent(n)
        ]
        cores = {n.id: core_key(n.label) for n in candidates}
        merges = 0
        for i, a in enumerate(candidates):
            if a.id in removed_nodes or merges >= CONSOLIDATE_MAX_PER_REV:
                continue
            for b in candidates[i + 1:]:
                if b.id in removed_nodes or merges >= CONSOLIDATE_MAX_PER_REV:
                    continue
                if a.point_order is not None and b.point_order is not None:
                    continue
                if not cores_match(cores[a.id], cores[b.id]):
                    continue
                keep, absorb = self._pick_survivor(a, b)
                removed_edges |= self._merge_nodes(keep.id, absorb.id)
                removed_nodes.add(absorb.id)
                merges += 1
                if touched is not None:
                    touched.add(keep.id)
                if absorb.id == a.id:
                    break   # a は消えた。残りの比較は keep（b）側が次の周回で担う
        return removed_nodes, removed_edges

    @staticmethod
    def _pick_survivor(a: "Node", b: "Node") -> tuple["Node", "Node"]:
        def rank(n: "Node") -> tuple:
            return (
                1 if n.pinned else 0,
                1 if n.type == "topic" else 0,
                1 if n.point_order is not None else 0,
                round(n.importance, 2),
                -len(n.label),
            )
        return (a, b) if rank(a) >= rank(b) else (b, a)

    def _merge_nodes(self, keep_id: str, absorb_id: str) -> set[str]:
        """absorb を keep に吸収する。呼び出し側で検証済みであること。"""
        keep = self.nodes[keep_id]
        absorb = self.nodes[absorb_id]

        # 強い方の性質を残す（統合で急に小さくならないように）
        keep.importance = min(1.0, max(keep.importance, absorb.importance))
        keep.heat = min(HEAT_FULL, max(keep.heat, absorb.heat))
        keep.pinned = keep.pinned or absorb.pinned
        keep.last_rev = max(keep.last_rev, absorb.last_rev)
        if absorb.summary and not keep.summary:
            keep.summary = absorb.summary
        if absorb.image and not keep.image:
            keep.image = absorb.image

        # 別名を引き継ぐ。吸収された言い方が今後の会話に出ても、残った
        # ノードが光る（find_mentions / resolve が keep に当たる）。
        for alias, node_id in list(self._aliases.items()):
            if node_id == absorb_id:
                self._aliases[alias] = keep_id
        self._aliases[absorb_id] = keep_id

        # 入れ子の付け替え（吸収された親の子は残る方の子に）
        for node in self.nodes.values():
            if node.parent == absorb_id:
                node.parent = keep_id if node.id != keep_id else ""
        if keep.parent == absorb_id:
            keep.parent = ""
        elif absorb.parent and not keep.parent and absorb.parent != keep_id:
            keep.parent = absorb.parent

        # エッジの繋ぎ替え。id は端点の組なので、作り直すしかない。
        removed_edges: set[str] = set()
        for edge_id, edge in list(self.edges.items()):
            if absorb_id not in (edge.source, edge.target):
                continue
            removed_edges.add(edge_id)
            del self.edges[edge_id]
            src = keep_id if edge.source == absorb_id else edge.source
            dst = keep_id if edge.target == absorb_id else edge.target
            if src == dst:
                continue   # keep と absorb を結んでいた線は要らなくなる
            for relation in reversed(edge.relations or [edge.relation]):
                self._upsert_edge(src, dst, relation, None)

        if absorb_id in self.focus:
            self.focus.discard(absorb_id)
            self.focus.add(keep_id)
        if self.gazed == absorb_id:
            self.gazed = keep_id
        if self.main_topic == absorb.label:
            self.main_topic = keep.label
        del self.nodes[absorb_id]
        return removed_edges

    def add_heat(self, node_ids: Iterable[str], amount: float) -> None:
        """よく参照されているノードを「温める」。

        発話中の即時言及（engine）・抽出の焦点（apply_extraction）・カーソルの
        注視（SessionControl）が呼ぶ。温まったノードは少し大きくなり
        （importance の底上げ）、消えにくくなる（_decay が pin 側へ寄る）。

        加点は小さく・上限つき。一度の言及で跳ねると、地図のノードの大きさが
        揺れて読めない（importance を平滑化しているのと同じ理由）。
        底上げぶんが画面に届くのは次のパッチ（数秒後）で、それで足りる。
        """
        for node_id in node_ids:
            node = self.nodes.get(node_id)
            if node is None:
                continue
            node.heat = min(HEAT_FULL, node.heat + amount)
            node.importance = min(1.0, node.importance + HEAT_BONUS * amount)

    def _decay(self, touched_nodes: set[str], touched_edges: set[str]) -> None:
        for node_id, node in self.nodes.items():
            # ピンされたノードは減衰させない。ピンはクリックで外せるので、
            # 自動の掃除に任せる必要がない（マークしたのに消える、と報告された）。
            if (node_id in touched_nodes or self._permanent(node)
                    or node_id == self.gazed or node.pinned):
                continue
            # 熱いノードほど減衰を緩める（PINNED_DECAY が緩さの上限）。
            warmth = min(1.0, node.heat / HEAT_FULL)
            node.importance *= DECAY + (PINNED_DECAY - DECAY) * warmth
        # 熱は毎リビジョン冷ます。冷まさないと、昔よく触れた概念が居座って
        # 今の話を押し出す（updateTiers が避けているのと同じ失敗）。
        for node in self.nodes.values():
            node.heat = 0.0 if node.heat < 0.05 else node.heat * HEAT_DECAY
        for edge_id, edge in self.edges.items():
            if edge_id in touched_edges:
                continue
            edge.weight *= DECAY

    def _count_group_members(self) -> set[str]:
        """件数つき見出しと、その項目（「論点」で繋がった隣）の id。

        見出しが「3 types」と数を掲げている間は項目を数どおり保つ、という
        約束のための保護対象（「数を明示するなら必ず整合させる」という
        指定）。見出し自身が消えれば保護も終わり、普通に減衰・削除される。
        """
        headings = {nid for nid, n in self.nodes.items()
                    if label_count_cue(n.label) is not None}
        if not headings:
            return set()
        # 守るのは**項目だけ**。見出し自身は普通に減衰・削除される
        # （見出しまで守ると件数グループが不滅になる。見出しが消えた
        # 時点で保護は終わり、項目も普通のノードに戻る）。
        protected: set[str] = set()
        for edge in self.edges.values():
            if not (_COUNT_GROUP_RELATIONS & set(edge.relations)):
                continue
            if edge.source in headings:
                protected.add(edge.target)
            if edge.target in headings:
                protected.add(edge.source)
        protected -= headings
        return protected

    def _reconcile_count_headings(self, touched: set[str]) -> None:
        """件数つき見出しの数を、実際に繋がっている項目数と突き合わせる。

        _prune の保護と画面側のドック免除で数は原則守られるが、統合
        （merges）で項目どうしが1つになる・項目が見出しに吸収される等、
        正当に数が減ることはある。そのときは見出しから件数を外す（数の
        主張を嘘のまま画面に残さない）。元の言い回しは別名として残すので、
        以後の言及は同じノードに解決する。
        """
        headings = {nid: n for nid, n in self.nodes.items()
                    if label_count_cue(n.label) is not None}
        if not headings:
            return
        children: dict[str, set[str]] = {nid: set() for nid in headings}
        for edge in self.edges.values():
            if not (_COUNT_GROUP_RELATIONS & set(edge.relations)):
                continue
            if edge.source in children and edge.target in self.nodes:
                children[edge.source].add(edge.target)
            if edge.target in children and edge.source in self.nodes:
                children[edge.target].add(edge.source)
        for nid, node in headings.items():
            want = label_count_cue(node.label)
            if want is None or len(children[nid]) >= want:
                continue
            stripped = strip_label_count(node.label)
            if not stripped or stripped == node.label:
                continue
            alias = node.label
            node.label = stripped
            for key in (normalize_label(alias), normalize_label(stripped)):
                if key and key not in self._aliases:
                    self._aliases[key] = nid
            touched.add(nid)

    def _prune(self) -> tuple[set[str], set[str]]:
        removed_nodes: set[str] = set()
        # 件数つき見出しの項目は、見出しが生きている間は落とさない
        # （「3 types」の箱が2項目になる、という不整合の防止）。
        count_kept = self._count_group_members()
        for node_id, node in list(self.nodes.items()):
            # ピンされたノードは削除しない（減衰もしないので通常ここには
            # 来ないが、明示しておく）。
            if self._permanent(node) or node_id == self.gazed or node.pinned:
                continue
            if node_id in count_kept:
                continue
            stale = self.revision - node.last_rev > GRACE_REVISIONS
            if node.importance < PRUNE_BELOW and stale:
                removed_nodes.add(node_id)

        keepers = [n for nid, n in self.nodes.items() if nid not in removed_nodes]
        if len(keepers) > MAX_NODES:
            keepers.sort(key=lambda n: (
                self._permanent(n) or n.id == self.gazed, n.pinned,
                n.id in count_kept, n.importance))
            for node in keepers[: len(keepers) - MAX_NODES]:
                # 上限あふれでも、ピンされたノードと件数グループは落とさない。
                if (not self._permanent(node) and node.id != self.gazed
                        and not node.pinned and node.id not in count_kept):
                    removed_nodes.add(node.id)

        # 親が消えると、残った子の parent が存在しない id を指してしまう。
        # 画面側では親ごと子が消えるので、先に外しておく。
        for node in self.nodes.values():
            if node.parent in removed_nodes:
                node.parent = ""

        for node_id in removed_nodes:
            self.nodes.pop(node_id, None)
        self._aliases = {
            alias: nid for alias, nid in self._aliases.items() if nid in self.nodes
        }

        removed_edges: set[str] = set()
        for edge_id, edge in list(self.edges.items()):
            if edge.source not in self.nodes or edge.target not in self.nodes:
                removed_edges.add(edge_id)
            elif edge.weight < PRUNE_BELOW:
                removed_edges.add(edge_id)
        for edge_id in removed_edges:
            self.edges.pop(edge_id, None)

        self.focus -= removed_nodes
        return removed_nodes, removed_edges

    def _append_summary(self, additions: list[Any]) -> list[str]:
        """会話の要約への追記。書き換えはしない（追記だけの議事録）。

        抽出には「既に書かれている展開を繰り返さない」と指示してあるが、
        数秒おきに走る以上、同じ結論が表現を変えて何度も届くのは避けられない。
        正規化して同一・酷似（SUMMARY_DUP_THRESHOLD）の行はここで捨てる。
        """
        added: list[str] = []
        for raw in additions:
            text = str(raw or "").strip()
            key = normalize_label(text)
            if not key:
                continue
            duplicate = False
            for line in self.summary_lines[-30:]:
                existing = normalize_label(line)
                if key == existing or (
                    difflib.SequenceMatcher(None, key, existing).ratio()
                    >= SUMMARY_DUP_THRESHOLD
                ):
                    duplicate = True
                    break
            if duplicate:
                continue
            self.summary_lines.append(text)
            added.append(text)
        if len(self.summary_lines) > MAX_SUMMARY_LINES:
            self.summary_lines = self.summary_lines[-MAX_SUMMARY_LINES:]
        return added

    def _build_patch(
        self,
        before_nodes: dict[str, dict[str, Any]],
        before_edges: dict[str, dict[str, Any]],
        removed_nodes: set[str],
        removed_edges: set[str],
    ) -> dict[str, Any]:
        # 差分の基準は「前回**送った**内容」（_sent_nodes）。抽出前後の比較
        # （before_nodes）だと、減衰による毎リビジョンの微変動がすべて載り、
        # パッチが20ノード級になって画面が5秒ごとに揺れる。importance と
        # last_rev・weight だけの微差（IMP_SEND_DELTA 未満）は見送り、閾値を
        # 超えて溜まった時点で送る（乖離は有界）。
        def significant(last: dict[str, Any] | None, cur: dict[str, Any]) -> bool:
            if last is None:
                return True
            drift = ("importance", "last_rev", "weight")
            for key in set(last) | set(cur):
                if key in drift:
                    continue
                if last.get(key) != cur.get(key):
                    return True
            for key in ("importance", "weight"):
                if key in cur and abs(
                    float(cur.get(key) or 0) - float(last.get(key) or 0)
                ) >= IMP_SEND_DELTA:
                    return True
            return False

        nodes_upsert = []
        for node_id, node in self.nodes.items():
            current = node.to_dict()
            if significant(self._sent_nodes.get(node_id), current):
                nodes_upsert.append(current)
                self._sent_nodes[node_id] = current

        edges_upsert = []
        for edge_id, edge in self.edges.items():
            current = edge.to_dict()
            if significant(self._sent_edges.get(edge_id), current):
                edges_upsert.append(current)
                self._sent_edges[edge_id] = current

        for node_id in removed_nodes:
            self._sent_nodes.pop(node_id, None)
        for edge_id in removed_edges:
            self._sent_edges.pop(edge_id, None)

        return {
            "type": "patch",
            "rev": self.revision,
            "main_topic": self.main_topic,
            "nodes_upsert": nodes_upsert,
            "nodes_remove": sorted(removed_nodes),
            "edges_upsert": edges_upsert,
            "edges_remove": sorted(removed_edges),
            "focus": sorted(self.focus),
            "references": self.reference_list(),
            "key_points": self.key_point_texts(),
            "key_points_title": self.key_points_title,
            "pinned_points": list(self.pinned_points),
            # 要約は追記しかされないので、差分は「増えた行」だけでよい。
            "summary_append": list(self._summary_added),
        }

    # ------------------------------------------------------------------
    def key_point_texts(self) -> list[str]:
        """画面に送る要点。terms は照合用の内部情報なので送らない。"""
        return [point.text for point in self.key_points]

    def snapshot(self) -> dict[str, Any]:
        """新規接続したブラウザに送る全体状態。"""
        return {
            "type": "snapshot",
            "rev": self.revision,
            "main_topic": self.main_topic,
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges.values()],
            "focus": sorted(self.focus),
            "references": self.reference_list(),
            "key_points": self.key_point_texts(),
            "key_points_title": self.key_points_title,
            "pinned_points": list(self.pinned_points),
            "summary": list(self.summary_lines),
        }

    def export_state(self) -> dict[str, Any]:
        """次回の続きのために、地形をそのまま書き出す。"""
        return {
            "revision": self.revision,
            "main_topic": self.main_topic,
            "key_points": [point.to_dict() for point in self.key_points],
            "key_points_title": self.key_points_title,
            "pinned_points": list(self.pinned_points),
            "summary": list(self.summary_lines),
            "nodes": [vars(n) for n in self.nodes.values()],
            "edges": [vars(e) for e in self.edges.values()],
            "references": [vars(r) for r in self.references.values()],
            "aliases": self._aliases,
        }

    def import_state(self, state: dict[str, Any]) -> None:
        """書き出した地形を読み戻す。

        リビジョンは引き継がず 0 から数え直す。前回の rev のまま続けると、
        復元直後の減衰計算で「ずっと触れられていない」と判定されて
        一斉に消えてしまう。
        """
        # 復元後の最初のパッチは全ノードを送り直す（送信記憶を破棄）。
        self._sent_nodes.clear()
        self._sent_edges.clear()
        self.revision = 0
        self.main_topic = state.get("main_topic", "")
        # 古い thoughtspace.json は要点を文字列の配列で持っている。どちらでも読む。
        restored = [_parse_key_point(raw) for raw in (state.get("key_points") or [])]
        self.key_points = [point for point in restored if point is not None]
        # 古い保存には無い（既定は空）。
        self.key_points_title = str(state.get("key_points_title") or "")
        # 要約。古い保存には無いので既定は空（消すと復元が落ちる）。
        self.summary_lines = [str(s) for s in (state.get("summary") or []) if str(s).strip()]
        # ピンした要点。古い保存には無い。
        self.pinned_points = [str(s) for s in (state.get("pinned_points") or []) if str(s).strip()]

        for raw in state.get("nodes") or []:
            node = Node(**raw)
            node.first_rev = 0
            node.last_rev = 0
            self.nodes[node.id] = node
        for raw in state.get("edges") or []:
            edge = Edge(**raw)
            edge.last_rev = 0
            self.edges[edge.id] = edge
        for raw in state.get("references") or []:
            reference = Reference(**raw)
            reference.last_rev = 0
            self.references[reference.id] = reference

        self._aliases = {
            alias: node_id
            for alias, node_id in (state.get("aliases") or {}).items()
            if node_id in self.nodes
        }

    def find_mentions(self, text: str) -> list[str]:
        """発話テキストに現れている既存ノードの id を返す。

        LLM の抽出を待たずに「いまこの概念の話をしている」を出すための、
        純粋な文字列照合。抽出は 2〜4 秒かかるので、それだけに頼ると
        「AI が聞いている」という手応えが出ない。

        照合はノード同定と同じ正規化を通すので、表記ゆれや全角半角の違い、
        英字の大小は吸収される。

        照合先はラベルだけでなく別名テーブル全体。ラベルは要約された名詞句で
        話し言葉には現れないことが多く、抽出時に集めた「実際に使われた言い方」
        まで見ないと、ほとんど当たらない。
        """
        haystack = normalize_label(text)
        if not haystack:
            return []

        hits: list[str] = []
        for alias, node_id in self._aliases.items():
            if node_id in hits or node_id not in self.nodes:
                continue
            if len(alias) >= MENTION_MIN_LENGTH and alias in haystack:
                hits.append(node_id)
        return hits

    def find_reference_mentions(self, text: str) -> list[str]:
        """発話テキストに現れている参照事例（右の棚のカード）の id を返す。

        AI には「代名詞だけで指さず、題名を口に出す」規則を課している
        （GAZE_GUIDANCE）。題名が口に出た瞬間にカードを光らせることで、
        「名前を言えば画面が指す」という対応をユーザーからも見えるようにする。
        find_mentions と同じ正規化を通すが、照合先は題名だけ。短い題は
        誤爆しやすいので照合しない。
        """
        haystack = normalize_label(text)
        if not haystack:
            return []
        hits: list[str] = []
        for ref_id, reference in self.references.items():
            key = normalize_label(reference.title)
            if len(key) >= REFERENCE_MENTION_MIN_LENGTH and key in haystack:
                hits.append(ref_id)
        return hits

    def set_key_points(self, items: list[Any], title: str = "") -> list[str]:
        """話者が宣言した要点をそのまま置く（抽出を経由しない）。

        「〜は3つあります」と言った時点で3項目を画面に出すための入口。
        抽出と違い、並びは話者の宣言そのものなので揺れない。
        """
        points = [_parse_key_point(raw) for raw in items]
        # 宣言経由でも、システムの作業の話は議論の要点にしない（同じ物差し。
        # 一般語単独は列挙の項目として正当なので落とさない）。
        self.key_points = [
            point for point in points
            if point is not None
            and not is_system_meta_label(point.text, self.language)
            and not is_wrapper_label(point.text)
        ][:MAX_KEY_POINTS + 1]
        # 見出しは**箇条書きの見出し**にだけ効かせる。以前は main_topic を
        # 書き換えていたため、列挙のたびに地図の「話題」まで乗っ取られた。
        # 件数つきの見出しは項目が数どおり並んでいるときだけ数を残す。
        title = title.strip()
        want = label_count_cue(title)
        if want is not None and len(self.key_points) != want:
            title = strip_label_count(title) or title
        self.key_points_title = title
        return self.key_point_texts()

    def find_key_point(self, text: str, current: int | None = None) -> int | None:
        """発話テキストが、いまどの要点を喋っているかを返す。当たらなければ None。

        find_mentions と同じく API を呼ばない純粋な文字列照合。手がかりは2種類ある。

        1. 列挙の合図（「ひとつめは」「次に」「最後に」）。
           「3つの課題があります。ひとつめは…」という話し方では、要点の並びが
           そのまま列挙の順序になるので、番号だけで正しい項目に届く。
        2. 要点ごとの terms（会話で実際に使われた言い方）。
           番号を言わずに話題を移ったときはこちらで拾う。

        末尾に近い手がかりを優先する。いま喋っているのは末尾だから。
        `current` はいま光っている項目で、「次に」のような相対的な合図の起点になる。
        """
        total = len(self.key_points)
        if total == 0:
            return None
        haystack = normalize_label(text)
        if not haystack:
            return None

        best_index, best_pos = None, -1.0

        # 位置は「テキスト全体に対する割合」で比べる。列挙の合図は言語によって
        # 正規化前（英語・正規表現）と正規化後（日本語）の別のテキストで探すため、
        # 素の添字どうしでは比べられない。
        def consider(index: int | None, pos: int, length: int) -> None:
            nonlocal best_index, best_pos
            if index is None or not 0 <= index < total or pos < 0:
                return
            fraction = pos / max(1, length)
            if fraction > best_pos:
                best_index, best_pos = index, fraction

        ordinal = self._scan_ordinal(text, haystack)
        if ordinal is not None:
            consider(ordinal[0], ordinal[1], ordinal[2])

        # 番号を言わない列挙。相槌の「まず」を拾ってしまわないよう、
        # 要点が並んでいるときだけ見る。
        if total >= 2:
            if self.language == "en":
                for match in _NEXT_EN.finditer(text):
                    consider((current + 1) if current is not None else 1,
                             match.start(), len(text))
                for match in _LAST_EN.finditer(text):
                    consider(total - 1, match.start(), len(text))
            else:
                for cue in _FIRST_CUES:
                    consider(0, haystack.rfind(normalize_label(cue)), len(haystack))
                for cue in _NEXT_CUES:
                    consider((current + 1) if current is not None else 1,
                             haystack.rfind(normalize_label(cue)), len(haystack))
                for cue in _LAST_CUES:
                    consider(total - 1, haystack.rfind(normalize_label(cue)), len(haystack))

        for index, point in enumerate(self.key_points):
            for key in point.keys():
                consider(index, haystack.rfind(key), len(haystack))

        return best_index

    def find_ordinal(self, text: str, current: int | None = None) -> int | None:
        """列挙の合図だけを見て何件目かを返す。要点の件数では絞らない。

        抽出は数秒遅れるので、「ふたつめは」と言った瞬間には、まだ2件目が
        画面に出ていないことがある。その合図を覚えておき、要点が追いついた
        ところで光らせるために使う（`ThoughtspaceEngine._pending_cue`）。
        """
        haystack = normalize_label(text)
        if not haystack:
            return None
        found = self._scan_ordinal(text, haystack)
        return found[0] if found is not None else None

    def _scan_ordinal(self, text: str, haystack: str) -> tuple[int, int, int] | None:
        """列挙の合図を探し、(何件目, 位置, 探したテキストの長さ) を返す。

        日本語は正規化後の部分一致（「ふたつめ」は他の語に埋もれない）。
        英語は**正規化前のテキストに単語境界付きの正規表現**で照合する。
        正規化してしまうと "3.0 seconds" が "second" に、"context" が
        "next" に誤爆するため。
        """
        best: tuple[int, int, int] | None = None
        if self.language == "en":
            for index, pattern in _ORDINAL_PATTERNS_EN:
                for match in pattern.finditer(text):
                    if best is None or match.start() > best[1]:
                        best = (index, match.start(), len(text))
            return best
        for index, cues in _ORDINAL_CUES:
            for cue in cues:
                pos = haystack.rfind(normalize_label(cue))
                if pos >= 0 and (best is None or pos > best[1]):
                    best = (index, pos, len(haystack))
        return best

    def has_count_cue(self, text: str) -> bool:
        """「〜は3つあります」のような件数の予告が含まれるかを返す。

        番号（「ひとつめ」）より早い、列挙の最初の合図。当たったら抽出を
        急がせて、件数が口に出た直後に箇条書きが並ぶようにする。誤検知の
        害は「抽出が少し早く走る」だけなので、照合はゆるくてよい。
        """
        if self.language == "en":
            return bool(_COUNT_CUE_EN.search(text or ""))
        return bool(_COUNT_CUE_JA.search(normalize_label(text)))

    def known_labels(self, limit: int = 40) -> list[str]:
        """抽出プロンプトに渡す既知ラベル（重要度の高い順）。"""
        ranked = sorted(self.nodes.values(), key=lambda n: -n.importance)
        return [n.label for n in ranked[:limit]]

    def stats(self) -> dict[str, int]:
        return {"nodes": len(self.nodes), "edges": len(self.edges)}


def iter_labels(items: Iterable[Any]) -> list[str]:
    """文字列 / {"label": ...} の混在リストからラベルだけ取り出す。"""
    labels = []
    for item in items:
        if isinstance(item, str):
            labels.append(item)
        elif isinstance(item, dict) and item.get("label"):
            labels.append(str(item["label"]))
    return labels
