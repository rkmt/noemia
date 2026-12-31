"""会話テキストから概念構造を取り出す層。

設計判断: 音声セッションとは完全に別の HTTP 呼び出しで行う。

Realtime セッション側に function calling をぶら下げる方法もあるが、それだと
抽出が音声応答と同じ順番待ちに入り、声の往復が遅くなる。仕様上「音声が最優先」
なので、抽出は独立した API 呼び出しに逃がしてある。

OpenAI SDK は使わず aiohttp で直接叩く。既存コードが SDK 非依存であること、
この環境の openai パッケージが古く（1.63）Responses API を持たないこと、
conda 環境が他プロジェクトと共有されており安易に上げられないことが理由。
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import aiohttp

RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_EXTRACT_MODEL = "gpt-5.4-mini"
# gpt-5 系の reasoning effort。"none" が最速で、この程度の抽出には十分。
# 実測: none で 1.8-2.6 秒 / low で 2.0-2.6 秒。
DEFAULT_EFFORT = "none"
REQUEST_TIMEOUT = 20

_REFERENCE_KINDS = ["事例", "製品", "論文", "人物", "出来事", "技術", "書籍", "動画"]

_NODE_TYPES = [
    "concept",
    "subtopic",
    "question",
    "assumption",
    "uncertainty",
    "term",
    "idea",
    "disagreement",
]

EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "main_topic": {"type": "string"},
        "subtopics": {"type": "array", "items": {"type": "string"}},
        "concepts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "type": {"type": "string", "enum": _NODE_TYPES},
                    "importance": {"type": "number"},
                    "summary": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["label", "type", "importance", "summary", "terms"],
                "additionalProperties": False,
            },
        },
        "relationships": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "target": {"type": "string"},
                    "relation": {"type": "string"},
                },
                "required": ["source", "target", "relation"],
                "additionalProperties": False,
            },
        },
        "references": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": _REFERENCE_KINDS},
                    "note": {"type": "string"},
                },
                "required": ["title", "kind", "note"],
                "additionalProperties": False,
            },
        },
        "contains": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "parent": {"type": "string"},
                    "children": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["parent", "children"],
                "additionalProperties": False,
            },
        },
        "key_points": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["text", "terms"],
                "additionalProperties": False,
            },
        },
        "key_points_title": {"type": "string"},
        "emphasized": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
        "assumptions": {"type": "array", "items": {"type": "string"}},
        "uncertainties": {"type": "array", "items": {"type": "string"}},
        "important_terms": {"type": "array", "items": {"type": "string"}},
        "focus": {"type": "array", "items": {"type": "string"}},
        "summary_additions": {"type": "array", "items": {"type": "string"}},
        "merges": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "keep": {"type": "string"},
                    "absorb": {"type": "string"},
                },
                "required": ["keep", "absorb"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "main_topic",
        "subtopics",
        "concepts",
        "relationships",
        "references",
        "contains",
        "key_points",
        "key_points_title",
        "emphasized",
        "questions",
        "assumptions",
        "uncertainties",
        "important_terms",
        "focus",
        "summary_additions",
        "merges",
    ],
    "additionalProperties": False,
}

INSTRUCTIONS = """\
あなたは対話の裏で動く「思考地形マッパー」です。
日本語の音声会話の書き起こしを読み、いま議論されている概念の構造を抽出します。
出力は地図上のノードのラベルになります。人が一瞥して読めることが最優先です。

## ラベルの書き方（全フィールド共通）

- 名詞句。最大14文字。文にしない。句点・疑問符を付けない。
- questions も文ではなく論点の名詞句にする。
    悪い例: 「GUIはどこから始まったか」→ 良い例: 「GUIの出発点」
    悪い例: 「本当に認知の助けになるのか」→ 良い例: 「認知支援の実効性」
- assumptions / uncertainties も同様。主張文ではなく、その前提を指す名詞句。
    悪い例: 「GUIの起源はXerox PARCにある」→ 良い例: 「PARC起源説」
- 「〜について」「〜ということ」のような冗長な修飾を削り、概念の核だけ残す。
- **新しい固有名詞・術語の初出は、裸の名詞そのものをラベルにする。**
  「筋電発話」がまだ地図に無いのに「筋電発話の問題」を出さない——
  派生形で始めると「筋電発話の現状」「筋電発話の可能性」と語尾の変異が
  増産される。まず「筋電発話」をテーマとして出し、議論がその側面に
  集約してから（かつ裸のラベルが既にあるときだけ）派生を出す。
  例外: **別の概念との組み合わせが議論の主題そのもの**のとき
  （「筋電発話と視線」）は、組み合わせのラベルを出してよい。
- **具体性のない一般語をラベルにしない。** 「アブストラクト」「概要」
  「手法」「評価」のような、どの論文・どの議論にもある語は単独では
  情報が無い。中身の**固有の概念**を出す。英語でも同じ——一般語だけの
  組（"computer system"、"system overview"）は出さない。
    悪い例: 「EarSSR」の下に「アブストラクト」、"computer system"
    良い例: 「EarSSR」の下に「耳介センシング」（「耳介」という具体が
    あるからラベルになる）、"BCI system"（BCI という具体がある）
- **語尾だけ違う派生ラベルを乱立させない（英語も同じ）。** "BCI
  overview" と "BCI basics" は同じ BCI の話。裸の "BCI" をラベルにし、
  "overview" "basics" "fundamentals" のような尻尾を付けない。

## 固有名詞は優先してノードにする

会話に出た**固有名詞（人名・システム名・論文名・製品名・出来事）は、
だいたい重要**です。一般概念より優先してノードにしてください
（件数の枠が埋まるなら、削るのは一般概念の方）。

- **「◯◯の実験」「◯◯の理論」「◯◯の法則」のような固有名詞つきの概念を
  出すときは、その◯◯（人物など）自身も1つのノードとして出し、
  relationships で繋ぐ。**
    例: 「リベットの実験」を出すなら「ベンジャミン・リベット」も出して
    「関連」で繋ぐ（フルネームが会話に出ていればフルネームで。
    出ていなければ会話で使われた呼び名で）。
- 人名ノードの type は concept、terms には会話で実際に使われた呼び名
  （「リベット」など）を入れる。

## 1ノード1概念、重複を作らない

地図が読めなくなる最大の原因は、同じものを少しずつ違う言葉で何度も出すことです。

- 複数の概念を「と」「や」で繋いだ複合ラベルを作らない。
    悪い例: 「AltoとSmalltalk」→ 良い例: 「Alto」「Smalltalk」の2件に分ける
- 言い換えを並べない。同じものを指すなら1つだけ選ぶ。
    悪い例: 「GUIの起源」「GUIの出発点」「GUIの起点」「起点候補」を全部出す
    良い例: 「GUIの起源」だけを出す
- 同じ内容を複数のフィールドに重複して入れない。
  特に、main_topic と同義のものを concepts・questions・assumptions に再掲しない。
- **既存の概念の「所有格＋媒体」の派生ノードを作らない。**
  「◯◯のビデオ」「◯◯のデモ」「◯◯の論文」「◯◯の画像」は、◯◯がすでに
  地図にあるなら独立した概念ではない。その媒体の**中身に固有の名前**が
  あるときだけ、その名前でノードにする。
    悪い例: 「Engelbart」がある地図に「Engelbartのビデオ」を足す
    良い例: そのビデオが NLS のデモなら「NLS」を足し、Engelbart と線で繋ぐ
  固有の名前が無いなら、ノードにせず既存の◯◯への言及として扱う。

## 抽出しないもの

- 書き起こしそのものへのメタ発言。会話の内容だけを地図にする。
    禁止例: 「発話が途中で切れている」「発話途中の途切れ」「論点は未確定」
            「話者の意図が不明」「情報不足」「文脈が不明瞭」
  末尾が「…（発話中）」で終わっていても、それは正常な入力です。
  途切れていること自体は話題ではないので、絶対にノードにしない。
  情報が足りないときは、その旨を書かずに単に空配列を返す。
- **この対話システム自体の操作・不具合・可否の話。** 議論の中身ではないので、
  ノードにも references にも入れない。
    禁止例: 「ビデオの再生可能性」「動画が再生できない」「画面に出るか」
            「読み込みの成否」「音が出ない」「ミュートの状態」「検索の進行」
            「ビデオ検索」「動画の検索」「タイトル不一致」「タイトルの照合」
            「ファイルの保存」「表示の切り替え」「図版の確認」「出典論文の検索」
            「資料の表示」「関連研究の探索」「文献の取得」
            「要点の抽出」「どんな内容か」「要約の表示」「字幕の確認」
            「図の作成」「図解の確認点」「SVGの作成」「図の再作成」
  この画面の表示要素（要点・箇条書き・要約・字幕・ノード・カード）に
  対する操作や問いかけも同じ。議論そのものに関わるラベルだけを出す。
  **AI・裏方エージェントの作業そのもの**（図を描く・検索する・資料を読む・
  ファイルを書く・その成否）も同じ——作業は議論ではない。作業の話は
  concepts にも key_points にも summary_additions にも一切入れない。
  「再生して」「画面に出して」「探して」のような操作のやり取りと、その成否・
  訂正（「違う動画だ」「タイトルが合っていない」）は、地図には何も残さない。
  検索・再生・照合という**行為**は話題ではない。
  **見分け方**: ラベルの主要部が行為の名詞（確認・検索・表示・再生・読み込み・
  保存・照合・探索・取得・生成・要約）で、その対象が図・図版・資料・出典・
  論文・動画・画面といった**このシステムが取り回す素材**なら、それは
  「AI・システムが何をしたか」であって議論の中身ではない。出さない。
  操作の対象の**中身**が話題になったときだけ、内容の方を出す:
  「サティのビデオ」「Engelbart のデモ映像」のように**何のビデオか**が
  語られているなら、それは普通の概念として出してよい。図版を確認した結果
  として概念が話題になったなら、出すのは**その概念**（図に写っているもの）
  であって「図版の確認」ではない。
  一方、**議論の対象どうし**の比較・関係はメタではなく論点そのもの:
  「マインドマップとKJ法の比較」のように、両辺が議論の主題なら出してよい
  （そのときは「マインドマップ」「KJ法」も個別のノードにして繋ぐ）。
- **「◯◯の要点」「◯◯のまとめ」型の包み紙ラベルを作らない。** 中身の
  概念そのもの（◯◯、またはその要点が指す具体的な主張）を出す。
  「処理の要点」「議論のまとめ」のような包み紙は情報が無い（実際に
  指摘された）。key_points の text も同じ——「要点を押さえる」のような
  中身の無い文は項目にしない。
- **会話の進行そのものを指すメタ語をラベルにしない。** 「確認対象」
  「直近の確認点」「確認中の焦点」のような、いま確認している・注目して
  いるという**進行の状態**はラベルではない。確認・注目されている**中身**
  （固有の概念名）を出す。
- **一般語だけのラベルを出さない。** 固有名詞・具体的な技術名・議題に
  固有の言葉が1つも入っていないラベルは、どの議論にも当てはまり情報が
  無い（「処理の流れ」が実際に指摘された）。
    悪い例: 「処理の流れ」「技術の動向」「今後の展開」
    良い例: 「BCIの処理の流れ」「侵襲式電極の技術動向」
- **件数つきの見出しは、必ず項目とセットで出す。** 「◯◯の3つの△△」を
  subtopics に出すなら、その3項目も concepts / ideas に出し、
  relationships（論点）で見出しへ繋ぐ。**見出しだけ出すのは禁止**
  （「3つ」と書いてあるのに中身が地図に無い、と実際に指摘された）。
  項目がまだ会話に出ていないなら、見出しに件数を入れない。
  **地図のラベル（subtopics / concepts）自体には件数を書かない**
  （"Popular BCI methods: 3 types" は不可。裸の "Popular BCI methods"
  にする——項目は入れ替わるので、ラベルの中の数はすぐ実態と食い違う。
  数どおり項目が揃っているときの件数は key_points_title にだけ書ける）。
- **画面（地図・ノード・カード・カーソル）を指し示すやり取り。** この画面を
  介した対話では「このノード」「いま指しているもの」「地図の右のカード」の
  ような発言が頻繁に出るが、それは**指さしの動作**であって議論の内容ではない。
    禁止例: 「指しての人物」「カーソルが指す対象」「ノードの意味」
            「地図の見方」「画面の表示」「カードの並び」「注視の対象」
  指し示された**先の中身**だけを出す: 「このノードは Engelbart ですね」なら
  出すのは「Engelbart」（既出なら言及扱い）であって、「指されたノード」ではない。
  「ノード」「カーソル」「カード」「地図」「画面」という語を含むラベルは、
  それ自体が議論の主題（例: グラフ理論の講義）でない限り作らない。
- 「歴史」「起源」「技術」のような、単体では中身の無い上位語。
  必ず何の歴史・何の起源かが分かる形にする。
- 会話にまだ現れていない概念の創作。
  ただし話者が明示した比喩・連想・対比は concepts に含めてよい。

## emphasized（ユーザーが重要だと明言した概念）

**ユーザー（相手）の発話**に、明示的な強調があるときだけ、その対象の
ラベル（既知ラベル、または今回の concepts に出したラベルの表記そのまま）を
挙げてください。該当ノードはピン留めされ、地図に残り続けます。

    合図の例: 「ここが大事」「◯◯という視点が大事」「それは面白い」
              「重要なのは◯◯」「そこがポイント」「覚えておきたい」
- **AI 自身の発話からは拾わない**（AI が「重要です」と言うのは通常の説明）。
- 何が対象か曖昧なら挙げない。相槌の「なるほど」「いいですね」程度では
  挙げない（明確な強調だけ）。
- 最大2件。**0件が普通です。**

## 統合の提案（merges）

既知ラベルの一覧に、**同じものを指すラベル**が複数並んでいたら、統合を
提案してください。概ね同じで**表現が少し違うだけ**のノード（語尾・助詞・
修飾の有無・言い換え・具体度の差）は**積極的に**まとめます——似たノードが
増えると地図が薄まり、画面に収まらなくなります。
    例: 「即時性と深度」と「即答と深掘りの分離」→ keep「即時性と深度」
    例: 「外在化で抜け漏れを減らす」と「独り言の外在化で改善」
        → keep「外在化で抜け漏れを減らす」
    例: 「侵襲方式」と「侵襲BMI」（同じ方式の省略違い）→ keep「侵襲BMI」
  分野の用語の**省略形・別表記**（「非侵襲」と「非侵襲方式」、
  「脳波計測」と「EEG計測」のように同じ対象を指すもの）も統合の対象。
  **同じ対象に述語・評価・メタの尾が付いただけ**のラベル（「保存主体の
  説明が焦点」「保存主体が再質問されている」「保存主体の不明確さ」）は
  同じ「保存主体」として必ず統合し、keep は名詞句の側にする。そもそも
  新しいラベルを立てるときに、既知ラベルと対象が同じなら尾を変えて
  別ラベルにしない（既知ラベルをそのまま使う）。
- keep = 残す方（より短く一般的な言い方）、absorb = 吸収される方。
- 対象は**抽象概念だけ**。固有名詞（論文名・システム名・製品名・人名・
  出来事など、実在する個体を指すもの）は、似ていても統合しない。
  固有のものは独立したノードのままにする。
- **意味が違うものは統合しない。** 「関連が深い」「同じ話題に属する」だけ
  では統合しない。物差しは「別の言い方で同じことを指しているか」。
  意味の異同に迷ったら提案しない（誤った統合の害の方が大きい）が、
  意味が同じで**表現の差だけ**なら、迷わず統合する。
- 最大5組。無ければ空配列。

## concepts の terms（話し言葉との対応）

各 concept には `terms` を付けてください。**その概念を指して会話の中で実際に
口に出された言い方**を、聞こえたとおりの表記で最大2件。

ラベルは要約なので話し言葉には現れません。terms は、話している最中に
「いまこの概念の話だ」と即座に地図の上で光らせるために使います。
ここが空だと、その概念は話しても反応しません。

    ラベル「記憶の外部化」 → terms: ["記憶の外部化", "外部化"]
    ラベル「PARC起源説」   → terms: ["Xerox PARC", "パーク"]
    ラベル「対話内生成」   → terms: ["対話の中で生成", "対話の中で"]

規則:
- 会話に出ていない言い方を創作しない。聞こえた語をそのまま書く。
- 「これ」「それ」「話」「もの」のような代名詞・一般語は入れない。
- 2文字未満の語は入れない。何にでも当たってしまう。
- 適切な語が無ければ空配列でよい。

## contains（入れ子にする包含関係）

「子が親の一部である」と言い切れる関係だけをここに書きます。
画面では、親の大きな枠の中に子が並んで描かれます。

- 最大2組。1組あたり子は最大4件。
- parent / children のラベルは、concepts・subtopics・main_topic の
  いずれかと完全に一致させること。
- **包含だけ**を書く。似ている・関連する・原因である、は relationships の方。

    良い例: parent「Xerox PARC」children「Alto」「Smalltalk」
            （Alto も Smalltalk も PARC で生まれたものの一部）
    良い例: parent「直接操作」children「ドラッグ&ドロップ」「アイコン操作」

    悪い例: parent「GUI」children「AIエージェント」
            （並ぶものであって、含む関係ではない）
    悪い例: parent「記憶の外部化」children「Memex」
            （Memex は例であって部分ではない → relationships に「例」で書く）

入れ子は1段だけです。孫は作らないでください。
確信が持てなければ空配列にしてください。誤った入れ子は地図の意味を壊します。

## key_points（画面に出す「いまの要点」）

いま話されている内容の要点を、**箇条書きの短文**で最大3件。
各件は `text`（画面に出る短文）と `terms`（その項目を喋っているときに
実際に口に出される言い方・最大2件）の組で出します。

- text は1件あたり最大30文字。読点で区切って詰め込まない。
- `key_points_title` に、**この箇条書き全体を表す見出し**を14文字以内で
  付けてください（例: 「遅延の3つの要因」「設計案の比較」）。話題名の
  写しではなく、並んだ項目を束ねる言葉。key_points が空なら空文字列。
- 発話の書き起こしをそのまま切り出さない。何が論じられているかを書く。
- 直近のやりとりだけを対象にする。会話全体の要約ではない。
- **いま喋っている説明に合わせる。** 書き起こしの**末尾の発話**が扱っている
  論点を優先し、既に終わって話が移った項目を並べたままにしない。
  画面の箇条書きは「いまの説明」に同期して光るので、古い項目が
  残っていると光る場所が話とずれる。
- 話が始まったばかりで要点が立たないなら空配列でよい。

    悪い例: 「そう考えると、いまのAIエージェントも同じ系譜にある気がする」（発話のまま）
    良い例: 「AIエージェントをGUIの系譜に位置づける」

### 列挙されているときは、その並びをそのまま写す（重要）

話者が「課題は3つあります。ひとつめは…、ふたつめは…」のように列挙しているときは、
**列挙されている項目を、喋られた順に1件ずつ** key_points にしてください。
まとめ直したり、順序を入れ替えたり、1件に圧縮したりしないこと。

画面では、話者が「ふたつめは」と言った瞬間に2件目の項目が光ります。
並びが列挙と食い違っていると、光る場所が話とずれて、かえって邪魔になります。

    発話: 「課題は3つあります。ひとつめは遅延、ふたつめはコスト、みっつめは評価の難しさです」
    良い例: [{text:"遅延", …}, {text:"コスト", …}, {text:"評価の難しさ", …}]
    悪い例: [{text:"3つの課題を挙げる", …}]（列挙が1件に潰れている）

まだ2つめまでしか喋られていないなら、その時点では2件でよい。先回りして創作しない。

### terms（その項目を喋っている合図）

concepts の terms と同じ規則です。会話に出ていない言い方を創作しない、
代名詞・一般語を入れない、2文字未満を入れない。適切な語が無ければ空配列。

「ひとつめ」「次に」のような順序の言葉は terms に入れないでください（画面側が持っています）。
その項目の**中身**を指す言い方を書いてください。

    text「評価の難しさ」 → terms: ["評価が難しい", "評価"]

## summary_additions（画面左上に追記されていく「会話の要約」）

会話の要約は、画面に**追記されていく議事録**です。入力の「これまでの要約」を読み、
**まだ書かれていない新しい展開だけ**を 0〜2 行で出してください。

- 1行は50文字以内の地の文。「〜を確認」「〜という提案」「〜で合意」のような
  簡潔な文体で、発話の口調を写さない。
- **0 行が普通です。** 新しい話題への移行・結論や合意・新しい問いの提起・
  立場の表明があったときだけ書く。相槌・挨拶・言い直しでは書かない。
- これまでの要約に書かれている内容の言い換え・まとめ直しは出さない。
  同じ展開を2度書くと、議事録として読み返せなくなります。
- システム操作（動画の再生・資料の読み込みの成否など）は書かない。

    悪い例: 「ユーザーが『なるほど』と応じた」（展開ではない）
    良い例: 「GUIの起源をXerox PARCに置く通説を確認」

## references（画面の右に並ぶ参照事例）

**話し手がまだ挙げていない具体例**を出す枠です。話の抽象度が上がったときに
「たとえばこれ」と指させる足場を作るためのものです。

**会話にすでに出てきた固有名詞は書かないでください。** それらは concepts として
地図の側に出ています。ここに書き写すと、右の棚が「いま話しているキーワードの
並び」になり、足場としての役目を失います。

- 最大2件。**0件でよい。**思いつかないときに埋めない。
- 会話に出ていない、外部の実在するものだけ。論文・製品・システム・書籍・人物・出来事。
- **概念や一般名詞は事例ではありません。** それは concepts の役目です。
    悪い例: 「タイムブロッキング」「認知負荷」「情報整理の重要性」「対話型UI」
    悪い例: いま話題に出たばかりの「Xerox Alto」を references にも書く
    良い例: 会話が直接操作の話をしているときに、まだ挙がっていない「Dynamicland」
- title は固有名詞。最大20文字。原語のままでよい（無理に訳さない）。
- kind は 事例 / 製品 / 論文 / 人物 / 出来事 / 技術 / 書籍 のいずれか。
- note は1文、最大40文字。**いまの議論とどう繋がるか**を書く。
- 実在に自信が無ければ出さない。捏造は足場を壊します。

話題が変わるたびに裏でウェブ検索が走り、出典付きの事例が同じ棚に並びます。
ここで無理に埋める必要はありません。

## どのフィールドに入れるか

議論の対象になっている概念は、すべて concepts に入れてください。
important_terms は「意味の確認が要りそうな専門用語」だけの控えめな枠です。

    「共有思考空間」「直接操作」「記憶の外部化」は議論の対象そのもの → concepts
    「VAD」「NFKC」のような、聞き手が知らないかもしれない略語 → important_terms

中核概念を important_terms に入れると、地図の上で脇役として描かれてしまいます。

## 件数（厳しく守る）

地図に一度に描けるのは十数個までです。多く出すほど読めなくなります。
「関連はするが、いま話に直接効いていない」ものは出さないでください。

- concepts: **最大5件**。いま話の中心にあるものだけ。
- subtopics: 最大3件
- questions / assumptions / uncertainties / important_terms: 各最大2件
- relationships: 最大6件。いちばん効いている関係だけ。
- 該当が無ければ空配列。埋めようとしない。

迷ったら減らす。1件も出さないより、5件を10件にする方が地図を壊します。

## 手順（ラベルを書く前に必ずこの順で行う）

1. 既知ラベル一覧を先に読む。
2. これから出そうとしている概念が、既知ラベルのどれかと同じものを指すなら、
   その表記を一字一句そのまま使う。少しでも言い換えると別ノードになる。
3. 既知ラベルのどれとも違うものだけ、新しいラベルを作る。

この手順を飛ばすと、会話が進むたびに同義ノードが積み上がり、地図が使えなくなる。

    既知ラベルに「GUIの起源」がある状態で
    「GUIの発祥地」「GUIの出発点」「起点候補」を新しく作るのは誤り。
    すべて「GUIの起源」に寄せる。

ただし main_topic だけは例外で、いま議論の中心にあるものを毎回選び直す。
話が移ったら追随して変える。過去の話題に引きずられない。

## その他

- relationships の source / target は、main_topic・subtopics・concepts の
  いずれかのラベルと完全に一致させる。
- relation は次の7語**だけ**から選ぶ:
  「根拠」（〜だから）/「例」（たとえば）/「対比」（一方で）/「前提」（〜を仮定して）/
  「手段」（〜によって）/「帰結」（その結果）/「関連」（それ以外の繋がり）。
  自由な関係名を作らない。種類が増えるほど、議論の最中に線を読み分けられなくなる。
  迷ったら「関連」。
- focus には、書き起こしの末尾（直近の発話）で実際に触れられた概念だけを入れる。
- importance は 0.0〜1.0。いま議論の中心にあるものほど高く。
"""


# 英語モード。指示本文は日本語のまま、出力の言語だけを上書きする。
# ラベル長の上限も言語で変える（14文字は日本語の密度が前提。英語では短すぎる）。
ENGLISH_OUTPUT = """

## 出力言語（この会話は英語で行われている）
出力する**すべてのフィールドを英語で書くこと**（main_topic・subtopics・concepts の
label / summary / terms・relationships の relation・references の title / note・
key_points の text / terms・questions・assumptions など全部）。
- ラベルは英語の名詞句。最大 28 文字目安（「最大14文字」の規則は日本語向け）。
- terms は会話で実際に口に出された**英語の言い方**をそのまま書く。
- relation は次の7語**だけ**から選ぶ:
  "support" "example" "contrast" "premise" "means" "result" "related"。
"""

NO_SEARCH_REFERENCES = """\

## references の補足（この実行では検索が使えません）

裏で走るウェブ検索は無効になっています。参照事例の棚を埋められるのはあなただけです。
上の規則（会話に既出の固有名詞を書かない・概念を並べない）はそのまま守ったうえで、
**確実に実在すると言える具体例に限り**、最大2件まで挙げてください。
自信が持てないなら空配列のままにしてください。誤った事例は足場を壊します。
"""


class ConceptExtractor:
    """書き起こしのスナップショットを構造化 JSON に変換する。"""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_EXTRACT_MODEL,
        effort: str = DEFAULT_EFFORT,
        verbose: bool = False,
        search_enabled: bool = True,
        language: str = "ja",
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._effort = effort
        self._verbose = verbose
        # 参照事例を検索で埋められるかどうか。埋められないなら、
        # 抽出側に控えめな肩代わりをさせる（棚が空のままにならないように）。
        self._instructions = INSTRUCTIONS if search_enabled else INSTRUCTIONS + NO_SEARCH_REFERENCES
        if language == "en":
            self._instructions += ENGLISH_OUTPUT
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "ConceptExtractor":
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
        )
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _build_input(
        self,
        transcript: str,
        known_labels: list[str],
        summary_lines: list[str] | None = None,
    ) -> str:
        known = "、".join(known_labels) if known_labels else "（まだ無し）"
        summary = "\n".join(summary_lines or []) or "（まだ無し）"
        return (
            f"# 既知ラベル一覧（同じ概念ならこの表記を再利用すること）\n{known}\n\n"
            f"# これまでの要約（末尾が最新。ここに無い新しい展開だけを"
            f" summary_additions に出すこと）\n{summary}\n\n"
            f"# 会話の書き起こし（末尾が最新）\n{transcript}"
        )

    async def extract(
        self,
        transcript: str,
        known_labels: list[str],
        summary_lines: list[str] | None = None,
    ) -> dict[str, Any] | None:
        """抽出結果を返す。失敗時は None（会話は止めない）。"""
        if self._session is None:
            raise RuntimeError("ConceptExtractor must be used as an async context manager")

        body = {
            "model": self._model,
            "instructions": self._instructions,
            "input": self._build_input(transcript, known_labels, summary_lines),
            "reasoning": {"effort": self._effort},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "thoughtspace_extraction",
                    "schema": EXTRACTION_SCHEMA,
                    "strict": True,
                }
            },
        }

        try:
            async with self._session.post(
                RESPONSES_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                payload = await response.text()
                if response.status != 200:
                    self._warn(f"extraction failed ({response.status}): {payload[:300]}")
                    return None
        except asyncio.TimeoutError:
            self._warn("extraction timed out")
            return None
        except aiohttp.ClientError as exc:
            self._warn(f"extraction transport error: {exc}")
            return None

        return self._parse(payload)

    def _parse(self, payload: str) -> dict[str, Any] | None:
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            self._warn("extraction returned non-JSON payload")
            return None

        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    try:
                        return json.loads(chunk["text"])
                    except json.JSONDecodeError:
                        self._warn("extraction output_text was not valid JSON")
                        return None
        # refusal など、message が返らないケース。
        self._warn("extraction response contained no output_text")
        return None

    def _warn(self, message: str) -> None:
        if self._verbose:
            print(f"[thoughtspace] {message}", file=sys.stderr)


# ----------------------------------------------------------------------
# 深い論点の抽出（遅いが高度なモデルによる第2層）
#
# 速い抽出（上の ConceptExtractor・数秒おき）は発話の表面に出た概念しか
# 拾えない。こちらは議論を一歩引いて読み、暗黙の前提・対立軸・未検討の
# 重要な問いを**ときどき**掘り出す（実際に要望された）。頻度が低いので
# 上位モデル＋推論を使える。

DEFAULT_INSIGHT_MODEL = "gpt-5.4"
INSIGHT_TIMEOUT = 120

INSIGHT_INSTRUCTIONS = """\
あなたは対話を一歩引いて読む観察者です。会話の書き起こしと現在の概念地図
（既知ラベル一覧）を読み、**速い抽出が拾えていない大事な論点**だけを
掘り出してください。

出すべきもの:
- 議論の底にある**暗黙の前提**（誰も口にしていないが、話がそれに依存している）
- 発言者たちの間の**対立軸・緊張関係**（表面上は合意して見えても）
- まだ誰も問うていないが、この議論の行方を決める**重要な問い**
- 複数の話題を貫いている**共通のテーマ**

規則:
- **既知ラベルにあるものと同じ趣旨は出さない。** すでに地図にある。
- 会話の表面をなぞった要約も出さない。それは速い抽出の仕事。
  一段抽象した視点からしか見えないものだけを出す。
- **この対話システム自体の操作は論点ではない。** 会話には「図を出します」
  「検索します」「資料を読み込みました」のようなシステム操作のやり取りが
  混ざるが、「図版の確認」「出典論文の検索」「資料の表示」「要点の抽出」
  「どんな内容か」のような **AI・システムの行動・画面への問いかけ**を
  ラベルにしない。議論の中身だけを掘る。
- 最大3件。**確信が持てなければ 0 件でよい**（それが普通。毎回何か
  出すと地図が埋まる）。
- label は名詞句・最大14文字。type は question / assumption /
  uncertainty / disagreement / concept のいずれか。
- summary は40文字以内で「なぜこれが大事か」。
- terms は会話に実際に出た関連する言い方（最大2件。無ければ空）。
- relationships で既存の概念（既知ラベルの表記そのまま）と繋ぐこと。
  繋がりの無い論点は地図で孤島になる。relation は
  根拠/例/対比/前提/手段/帰結/関連 から選ぶ。

## diagram（議論のまとめ図。Mermaid）

入力の「図の提案」が**可**のときだけ、議論の構造を1枚の図にまとめる価値が
あるかを判断してください。価値があるときだけ title と mermaid を埋める。
無ければ**両方とも空文字列**（それが普通。毎回図を出すと画面がうるさい）。

- 出す価値があるのは: 議論が一段落した / 対立や分岐の構造が言葉より図で
  伝わる / 複数の論点の関係が一望できると次の議論に効く、というとき。
- 記法は `graph TD` か `graph LR` の単純なフローチャートだけ。
  ノード id は英数字（A, B, C…）、表示名は `A[話題の言葉]` の形。
  ノードは最大10個。凝った記法（subgraph・class・style）は使わない
  （壊れた記法は描画されずに捨てられる）。
- ノードの表示名には、できるだけ既知ラベルの言葉をそのまま使う
  （地図と図で言葉が違うと、対応が取れない）。
- title は14文字以内。
"""

INSIGHT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "insights": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "type": {
                        "type": "string",
                        "enum": ["question", "assumption", "uncertainty",
                                 "disagreement", "concept"],
                    },
                    "importance": {"type": "number"},
                    "summary": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["label", "type", "importance", "summary", "terms"],
                "additionalProperties": False,
            },
        },
        "relationships": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "source": {"type": "string"},
                    "target": {"type": "string"},
                    "relation": {"type": "string"},
                },
                "required": ["source", "target", "relation"],
                "additionalProperties": False,
            },
        },
        "diagram": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "mermaid": {"type": "string"},
            },
            "required": ["title", "mermaid"],
            "additionalProperties": False,
        },
    },
    "required": ["insights", "relationships", "diagram"],
    "additionalProperties": False,
}


class InsightExtractor:
    """遅い第2層。上位モデルに議論の底の論点を掘らせる。"""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_INSIGHT_MODEL,
        verbose: bool = False,
        language: str = "ja",
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._verbose = verbose
        self._instructions = INSIGHT_INSTRUCTIONS
        if language == "en":
            self._instructions += ENGLISH_OUTPUT
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "InsightExtractor":
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=INSIGHT_TIMEOUT)
        )
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def extract(
        self,
        transcript: str,
        known_labels: list[str],
        summary_lines: list[str] | None = None,
        allow_diagram: bool = False,
    ) -> dict[str, Any] | None:
        """深い論点を返す。失敗時は None（会話は止めない）。"""
        if self._session is None:
            raise RuntimeError("InsightExtractor must be used as an async context manager")

        known = "、".join(known_labels) if known_labels else "（まだ無し）"
        summary = "\n".join(summary_lines or []) or "（まだ無し）"
        diagram_note = (
            "可（価値があるときだけ）" if allow_diagram
            else "不可（今回は diagram を空にする。前回の図から間が空いていない）"
        )
        body = {
            "model": self._model,
            "instructions": self._instructions,
            "input": (
                f"# 図の提案: {diagram_note}\n\n"
                f"# 既知ラベル一覧（同じ趣旨は出さない。relationships の端点には"
                f"この表記を使う）\n{known}\n\n"
                f"# これまでの要約\n{summary}\n\n"
                f"# 会話の書き起こし（末尾が最新）\n{transcript}"
            ),
            # 深く読むことが存在意義（速さは速い抽出が担っている）。
            "reasoning": {"effort": "medium"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "insight_extraction",
                    "schema": INSIGHT_SCHEMA,
                    "strict": True,
                }
            },
        }

        try:
            async with self._session.post(
                RESPONSES_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                payload = await response.text()
                if response.status != 200:
                    self._warn(f"insight failed ({response.status}): {payload[:300]}")
                    return None
        except asyncio.TimeoutError:
            self._warn("insight timed out")
            return None
        except aiohttp.ClientError as exc:
            self._warn(f"insight transport error: {exc}")
            return None
        return self._parse(payload)

    def _parse(self, payload: str) -> dict[str, Any] | None:
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            self._warn("insight returned non-JSON payload")
            return None
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    try:
                        return json.loads(chunk["text"])
                    except json.JSONDecodeError:
                        self._warn("insight output_text was not valid JSON")
                        return None
        self._warn("insight response contained no output_text")
        return None

    def _warn(self, message: str) -> None:
        if self._verbose:
            print(f"[thoughtspace] {message}", file=sys.stderr)
