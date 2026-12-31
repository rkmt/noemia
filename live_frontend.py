"""GPT-Live フロントエンド(--frontend live)。

gpt-realtime-2 の経路(noemia.run_agent)には一切手を
入れず、GPT-Live API(v1/live/sessions)を並列の実装として追加する。
中心は **翻訳シム(LiveShim)**: 既存コード(receive_events・各ブリッジ・
SessionControl・send_microphone_audio)は Realtime プロトコルのまま
シムに送受信し、シムが GPT-Live プロトコルと相互変換する。

実測(experiments/live-spike/PROTOCOL-NOTES.md)に基づく前提:
- 出力音声は実時間ペースの連続ストリーム(無音もフレーム配信)
- 転写は start_ms/end_ms 付きで音声より先行して届く(先行量は可変・負も
  ありうる)→ シムが「音声位置 >= start_ms」まで保留して等速で流す
- instructions / thinking / commentary の append 系は delegation_id が必須
  (null でセッション全体スコープ)
- 黒板の全文書き換えは無い → session.update の instructions を前回と
  行単位で diff し、変わった行だけを thinking.append で注入する
- 委譲(session.delegation.created)は確率的に来る。タスク本文が無いので
  直近のユーザー発話を検索クエリとして search_web に転送する
- barge-in はモデルが約1秒で処理する(こちらの flush は小さな保険)

翻訳表(送信: Realtime → Live)
    input_audio_buffer.append   → session.input_audio.append
    session.update(instructions)→ 行 diff → session.thinking.append
    conversation.item.create(system 差し込み)
                                → commentary.append(委譲待ちがあれば紐付け)
                                  / thinking.append(それ以外)
    response.create(instructions=締めの原稿) → session.commentary.append
    response.create / cancel / commit 等 → 破棄(発話タイミングはモデル管理)

翻訳表(受信: Live → Realtime)
    session.output_audio.delta      → response.output_audio.delta(即時)
    session.output_transcript.delta → 音声位置まで保留 →
                                      response.output_audio_transcript.delta
    (転写の活動から response.created / done を合成)
    session.input_transcript.delta  → input_audio_buffer.speech_started(合成)
                                      + conversation.item.input_audio_transcription.delta
    (入力の静けさから speech_stopped + transcription.completed を合成)
    session.delegation.created      → response.function_call_arguments.done
                                      (search_web・クエリは直近のユーザー発話)
    session.started → session.updated / error → error
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import re
import signal
import ssl
import sys
import time
from pathlib import Path
from typing import Any

LIVE_URL = "wss://api.openai.com/v1/live/sessions"
LIVE_SESSIONS_REST = "https://api.openai.com/v1/live/sessions"
LIVE_ATTACH_URL = "wss://api.openai.com/v1/live/sessions/{sid}/attach"

# GPT-Live が受け付ける声。ヘッダの声メニュー(set_voice)の選択肢になる。
# 前半10種は 2026-09 に gpt-live-1 で実測(session.start で全て started)。
# 後半は gpt-live-1.1 の API ガイド(live-conversations「Voice options」)の
# 表のとおり。日本語の声は harema(女性)・shida(男性)の2つで、2026-11 に
# gpt-live-1.1 で started を確認。ChatGPT アプリの「Himari」「Rindō」は API の
# 名前ではない(rindo / himari は forbidden で拒否される——実測)。
# 存在しない名前を渡すと "Voice session access denied." で開始できず、
# 無音のまま立ち上がったように見える(LiveStartError が原因を出す)。
LIVE_VOICES = (
    "marin", "cedar", "harema", "shida",
    "alloy", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse",
    # 英語(豪・英・愛・北米・比・米南部)
    "pearl", "quartz", "ripple", "halo", "vesper", "willow", "stone",
    "gleam", "meridian", "beacon", "delta", "cinder",
    # ポルトガル語・スペイン語・ドイツ語・フランス語・ヒンディー語・韓国語
    "bossa", "tempo", "calandria", "compas", "hornero", "luciernaga",
    "destello", "nuri", "juni", "flitz", "brise", "sillage", "nira", "noeul",
)
BYTES_PER_MS = 48                 # PCM16 mono 24kHz = 48 bytes/ms

# 合成イベントのしきい値(実測に基づく)
IN_IDLE_MS = 900                  # 入力転写がこれだけ途絶えたら発話終了とみなす
VOICE_PEAK = 500                  # 有音判定(粗いピーク)の振幅閾値
OUT_IDLE_MS = 2500                # 出力転写がこれだけ途絶えたら応答終了とみなす
HELD_TAIL_MS = 1500               # barge-in 時、音声位置+これ以内の保留転写は残す
LIVE_JITTER_MS = 300              # 応答の頭で貯めるジッタバッファ(音の穴の防止)
# speech_started の遅延。確定転写(pacer.finish)は「配信済み音声を再生し
# 切った時点」で配られるが、ジッタバッファの蓄え(約300ms)が捌けるまで
# かかる。それより先に speech_started を出すと interrupt が確定を捨て、
# 左パネルから AI の発言が消える(「時々記録されない」——実際に報告された)。
SPEECH_STARTED_DELAY = 0.5
# 応答の外で届いたフレームの持ち置き(プリロール)。応答の立ち上がりの
# 小さい音や、ユーザーの発話終了間際に始まった返事の冒頭を捨てると、
# 音は語の途中から・字幕は歯抜けになる(実際に報告された)。ユーザーの
# 発話に重なって始まった返事を丸ごと拾えるよう 1.5 秒持つ。それより
# 古いものは混ぜない(前の発話の尻尾の再生=エコーの防止)。
PREROLL_MS = 1500
PREROLL_MAX_AGE = 1.6
YIELD_QUIET_MS = 600              # 入力中にモデルの有音がこれだけ止まったら「譲った」
APPEND_QUIET_MS = 2000            # 文脈 append は入力がこれだけ静かになってから流す
# 「移ろう状態」の行の接頭辞。黒板 append の統合時に最新の1行だけ残す
# (追記式の GPT-Live では古い指し先が文脈に積もり、「少し前に指していた
# ものの話に戻る」の一因になる——実際に報告された)。
VOLATILE_PREFIXES = (
    "- ユーザーがいま指しているもの:",
    "- ユーザーがつい先ほどまで指しているもの:",
    "- ユーザーがつい先ほどまで指していたもの:",
    "- ユーザーはいま画面上の特定のものを指していません",
    "- **共同注視**:",
)
NOTE_MAX_CHARS = 1800             # append 系の content 上限(500 トークンの安全側)
DELEGATION_MAX_AGE = 120.0        # 委譲 id を結果に紐付ける有効期間(秒)

# ユーザーの明示的な画面操作の検出(live には function call が無いため、
# モデルは play_video 等を呼べない。「再生しますね」と言うだけで実行手段が
# 無い——実際に報告された。ユーザーの依頼をシムが直接ツール経路へ流す)。
PLAY_RE = re.compile(r"(ビデオ|動画|映像).{0,15}(再生|見せて|開いて|流して|かけて)|再生して")
CLOSE_RE = re.compile(r"(ビデオ|動画|映像|図|表|窓|画面).{0,10}(閉じて|消して|止めて)")
# 作図の依頼(「SVG で画面案を出して」「構成を図にして」)。live のモデルは
# draw_graphic を呼べないので、委譲が来ても検索へ流れ、モデルは「出しました」
# と言うだけで画面には何も出なかった(実際に報告された)。依頼文を検出して
# draw_graphic(裏の作図役)へ直接流す。論文の図(「図1を出して」)は番号が
# 付くので除外する(show_figure の領分)。「地図を見せて」(概念地図)・
# 「意図」「合図」の「図」も作図ではない。
DRAW_RE = re.compile(
    r"((?<![地意合])図(?![0-9０-９一二三四五六七八九書])|図解|画面案|画面例|画面イメージ|"
    r"モックアップ|ワイヤーフレーム|UI案|レイアウト案|スケッチ|イメージ図|"
    r"ダイアグラム|概念図|構成図|年表|SVG|イラスト|絵)"
    r".{0,14}(出して|描いて|書いて|作って|つくって|見せて|ほしい|欲しい|ください|"
    r"もらえ|くれ|いただけ|できますか|できる)"
    r"|(作図|図示|図解|可視化|描画|ビジュアル化)して|(図|絵)にして",
    re.IGNORECASE,
)
# 文書・レポートの作成依頼(「レポートにまとめて」「議事録をファイルに保存して」)。
# live のモデルは save_document を呼べないので、以前(realtime)はファイルに
# なっていた依頼が、「できません」か**本文の全文読み上げ**になる(実際に
# 報告された: 2026-12-23 のセッションで「レポートにまとめて」→ 2 分の
# 口頭レポート→「ファイルはまだ作っていません」)。依頼文を検出して
# save_document(裏の書記役 FileWriter)へ直接流す。名詞(文書の種類)と
# 動詞(作る・保存する)の組で判定し、「簡単にまとめて」(口頭の要約)や
# 「報告して」は巻き込まない。
_WRITE_NOUNS = (
    r"(レポート|報告書|文書|ドキュメント|ノート|議事録|メモ|論文|原稿|記事|"
    r"サマリー|まとめ(?!て)|ファイル|テキスト|資料|マークダウン|markdown|latex|tex|"
    r"report|document|memo|notes?|summary|file|draft|write-?up)"
)
WRITE_RE = re.compile(
    _WRITE_NOUNS
    + r".{0,12}(作成|作って|つくって|書いて|書き出して|まとめて|保存|出力|生成|"
    r"用意して|起こして|にして|化して|にまとめ|"
    r"write|create|make|save|generate|put together|draft|export)"
    r"|\b(write|create|make|save|generate|draft|export)\b.{0,20}\b"
    r"(report|document|memo|notes?|summary|file|write-?up)\b",
    re.IGNORECASE,
)
WRITE_DEDUP_SEC = 20.0            # 同じ依頼の言い直し・先回り委譲を二重に書かない窓


def write_filename(text: str) -> str:
    """依頼文からファイル名を決める(形式は拡張子で決まる。FileWriter が
    同名を (2) とずらすので衝突は気にしない)。"""
    low = text.lower()
    if "latex" in low or "tex" in low or "論文" in text or "原稿" in text:
        ext = ".tex" if ("latex" in low or "tex" in low) else ".md"
        base = "draft"
    elif "議事録" in text or "minutes" in low:
        ext, base = ".md", "minutes"
    elif "メモ" in text or "memo" in low:
        ext, base = ".md", "memo"
    elif "ノート" in text or "note" in low:
        ext, base = ".md", "note"
    elif "レポート" in text or "報告書" in text or "report" in low:
        ext, base = ".md", "report"
    else:
        ext, base = ".md", "document"
    if "テキスト" in text or "txt" in low:
        ext = ".txt"
    return base + ext


# 割り込み(barge-in)の補助。GPT-Live のターン管理はモデル側で、割り込みを
# 止める API は無い(公式: 「Instructions can influence how soon GPT-Live
# stops speaking」「An instruction sent during the conversation can
# interrupt speech in progress」)。実測(2026-12-23)では日本語の
# 「ストップ」「ちょっと待って」「わかったわかった」に対してモデルが
# 話し続けた。そこで: (1) 明示的な停止語は**即座に**ローカルで切り、
# モデルが黙るまでの出力を捨て、(2) 停止語でなくても相手の発話が
# INTERRUPT_MIN_CHARS 以上続いているのにモデルが譲らなければ、
# session.instructions.append で「いま割り込まれている。止まれ」を送る
# (応答ごとに1回・間隔つき。instructions は積み上がる(上限 16k トークン)
# ので乱発しない)。
STOP_RE = re.compile(
    r"ストップ|すとっぷ|待って|まって|止めて|とめて|やめて|もういい|わかった|"
    r"分かった|オッケー|OK|\bstop\b|\bwait\b|hold on|\benough\b|got it",
    re.IGNORECASE,
)
INTERRUPT_MIN_CHARS = 6           # 相槌ではなく割り込みとみなす入力の長さ(正規化後)
STOP_NUDGE_AFTER = 1.0            # 割り込みを検知してから、モデルが自分で譲るのを待つ秒数
STOP_NUDGE_MIN_INTERVAL = 15.0    # 促しの最小間隔(instructions の肥大防止)
STOP_SUPPRESS_MAX_SEC = 4.0       # 停止語の後、モデルの尻尾を捨てる上限
STOP_NUDGE_TEXT = (
    "Interruption policy(最優先): 相手がいま割り込んで話し始めている。"
    "文の途中でも即座に話をやめ、黙って聞く。中断した説明は、頼まれない限り"
    "再開しない。相手が言い終えてから、その新しい発言にだけ応じる。"
)
CMD_DEDUP_SEC = 5.0               # 直後の委譲を同じ操作として扱う窓
# エコー判定(スピーカー運用): AI の発話がマイクに回り込み、ユーザー発話
# として転写される(実際に報告された)。入力転写の冒頭が AI 自身の直近の
# 発話テキストに含まれていたらエコーとみなし、そのひと続きを丸ごと無視
# する(吹き出し・barge-in・影の思考のどれにも渡さない)。
ECHO_PROBE_CHARS = 6              # 判定に使う冒頭の文字数(短いと誤爆する)
ECHO_PROBE_TIMEOUT = 0.45         # 冒頭が溜まらなくても、この秒数で判定する
ECHO_TAIL_CHARS = 500             # 照合対象にする AI 発話の末尾


def _echo_norm(text: str) -> str:
    """エコー照合用の正規化(空白・記号を除き、大小を無視)。"""
    return "".join(ch for ch in text if ch.isalnum()).casefold()


def _clip(text: str, limit: int = NOTE_MAX_CHARS) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"



# live/webrtc 共通の追加指示。gpt-live-1 は「相手の要約で返す」癖が出やすく、
# 深い内容は委譲が前提のモデルなので、明示しておく。
LIVE_SPEAKING_GUIDANCE = (
    "\n\n# この構成での話し方\n"
    # GPT-Live の既定の人格は「calm, friendly voice assistant」(公式テンプレート)で、
    # 放っておくと親しげでカジュアルな口調に寄る(実際に「フレンドリー/カジュアル
    # すぎる」と報告された)。公式ガイドは register を「語彙と文構造で指定する」
    # としているので、冒頭で文体を明示的に上書きする。
    "- **話し方の基調**: 落ち着いた丁寧語(です・ます)の研究アシスタント。"
    "完結した文・正確な語で話し、既定の親しげでカジュアルな話し方(「いいですね！」"
    "「なるほどー」「うんうん」「〜かな」「〜じゃないですか」、語尾の伸ばし、"
    "感嘆の多用)は使わない。英語で話すときも formal register(完全な文・正確な"
    "語彙・俗語や感嘆を避け、短縮形は控える)。正確さを優先し、不確かなことは"
    "不確かだと言う。\n"
    "- Backchannel policy: 相手の発話中に相槌・短い発声(「ええ」「はい」"
    "「なるほど」「mm-hmm」)を一切出さない。黙って聞く。\n"
    "- Interruption policy: 相手が割り込んだら、**文の途中でも即座に**話を止めて"
    "聞く。「ストップ」「ちょっと待って」「わかった」「OK」は停止の合図。"
    "中断した説明は頼まれない限り再開しない。\n"
    "- Response length: 1回の発話は**1〜3文・一つの論点だけ**で止めて相手に返す。"
    "委譲の結果や思考メモが長くても、全部を読み上げず要点を1つ言って続きは"
    "相手の反応を待つ。説明を列挙で続けない(「まず…次に…さらに…」と一人で"
    "進めない)。\n"
    "- Delegation policy: 深い分析・調べ物・多段の推論が要る問いはためらわず"
    "バックエンドに委譲し、届いた中身で答える。即答できる短い確認・相手の"
    "考えへの応答は委譲しない。\n"
    "- 相手の発言の復唱・要約(「◯◯ということですね」「◯◯の事例"
    "ですね」)から返答を始めない。依頼の受け付けも作業内容を"
    "言い直さず「わかりました。少しお待ちください」程度で足りる。"
    "最初の一文から内容に踏み込む。\n"
    "- 委譲を待つ間は一言添えるだけでよい(埋め草の長話をしない)。\n"
    "- 【画面の状態】【裏の思考メモ】として届く文脈は、画面と裏の"
    "思考の共有です。そのラベル名を使って画面を指してよい。"
    "ただし届いた文面をそのまま読み上げない。\n"
    "- 相手の発話の途中の短い沈黙(考えている間)で話し始めない。"
    "言い終えたことが明確になってから話す。\n"
    "- 聞いていることは、言い終えた後の返答の中身で示す(相槌ではなく)。\n"
    "- 「指しているもの」の記載は数秒で移ろう。**最新の記載だけが"
    "有効**で、相手がいま話題にしていない過去の指し先を、自分から"
    "蒸し返さない(相手の最新の発言の主題を常に優先する)。\n"
    "- 画面の操作(ビデオ・図を開く/閉じる など)と**作図**(図・画面案・"
    "SVG)は、あなた自身では実行できない。頼まれたら裏の仕組みが実行し、"
    "結果は【裏の処理】等の通知で届く。**「再生しますね」「出しました」と"
    "だけ言って完了を装わない**——作図は数十秒かかるので「描かせています」"
    "と一言添えて会話を続け、完成の報告が来てから図の中身に触れる。\n"
    "- 絵で見せた方が伝わる説明では、裏の思考層が自分から SVG の図を描かせる"
    "ことがある(【裏の思考メモ】の補足で知らされる)。その場合は「図を描かせて"
    "います」と一言添えて説明を先へ進め、「図ができました」の通知が来てから"
    "図の中身に触れる。\n"
    "- **文書・レポート・ファイルの作成**(「レポートにまとめて」「議事録を"
    "ファイルに保存して」)も、あなたではなく裏の書記役が会話の記録から"
    "組み立てて保存する。頼まれたら本文を口頭で述べない——「作成を始めました。"
    "できたらお知らせします」の一言で止めて会話を続け、完成の通知が来たら"
    "ファイル名だけ伝える。「ファイルは作れません」と答えるのは禁止。\n"
    "- 図・画面案・表などを頼まれたら、**確認の質問をせずにまず一案を出す**。"
    "「二つ並べますか、一つにしますか」「どの粒度で」のような細かな選択は"
    "自分で決める(迷ったら簡単な方)。相手は出たものを見てから直す。"
    "細かな質問の連発は会話を止める。"
)


def live_instructions(base: str) -> str:
    """黒板(compose_instructions)に live 固有の話し方を足す。

    --lang en では base の末尾が ENGLISH_MODE(「この会話は英語」の宣言)で、
    §11.5 の規則どおり**必ず最後**に置く。後ろに日本語の節を足すと「日本語に
    戻った」合図に見えるので、live の追加指示は ENGLISH_MODE の手前に挟む。
    """
    import noemia as rt
    tail = getattr(rt, "ENGLISH_MODE", "")
    if tail and base.endswith(tail):
        return base[: -len(tail)] + LIVE_SPEAKING_GUIDANCE + tail
    return base + LIVE_SPEAKING_GUIDANCE


def build_delegation(args: Any, search_available: bool) -> dict[str, Any]:
    """委譲設定。--live-backend があれば responses 委譲、無ければ client。"""
    backend = getattr(args, "live_backend", "") or ""
    if not backend:
        return {"type": "client"}
    responses_cfg: dict[str, Any] = {"model": backend}
    if search_available:
        responses_cfg["tools"] = [{"type": "web_search"}]
        responses_cfg["tool_choice"] = "auto"
    return {"type": "responses", "responses": responses_cfg}


class LiveStartError(RuntimeError):
    """session.start が拒否された(声の名前の誤り・モデルの権限・レート制限など)。

    黙って 15 秒待ってタイムアウトすると、ユーザーには「立ち上げたのに音声に
    反応しない」としか見えない(theme.yaml の声が "ceder" と誤記されていて、
    実際にそう報告された)。API のエラー文と当たりそうな原因を添えて落とす。
    """


class LiveShim:
    """GPT-Live の WebSocket を包み、Realtime プロトコルに見せかける。

    receive_events からは `async for raw in ws` で読まれ、各所からは
    `await ws.send(json_str)` で書かれる——どちらも Realtime の形のまま。
    """

    def __init__(self, verbose: bool = False, search_enabled: bool = False,
                 clock=time.monotonic, browser_audio: bool = False) -> None:
        self.verbose = verbose
        self.search_enabled = search_enabled
        # --frontend webrtc: 音声はブラウザ⇄OpenAI 直結で、サイドバンドには
        # 音声が「リフレクション」として届く。位置・有音・転写の保留計算には
        # 使うが、player へは転送しない(再生はブラウザ)。
        self.browser_audio = browser_audio
        self.session_id = ""
        self._clock = clock
        self._ws: Any = None
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._tasks: list[asyncio.Task[Any]] = []
        self._closed = False
        # 出力側の状態
        self.out_pos_ms = 0                    # 受信した出力音声の累計(ms)
        self._held: list[tuple[int, str]] = []  # (start_ms, delta) 保留中の出力転写
        self._out_text = ""                    # いまの応答の転写(確定用)
        self._last_out_tr: float | None = None
        self._last_voiced: float | None = None
        self._response_active = False
        self._response_seq = 0
        # 入力側の状態
        self._in_text = ""                     # いまのユーザー発話の転写
        self._last_in_tr: float | None = None
        self._in_speaking = False
        self._speech_started_due: float | None = None
        self._await_yield = False              # 入力中・モデルが譲るのを待っている
        self._prebuffer: list[str] = []        # 応答の頭のジッタバッファ(b64)
        self._prebuffer_ms = 0
        self._prebuffer_first_at: float | None = None
        self._cushioned = False
        self._preroll: list[tuple[str, int, float]] = []  # (b64, ms, 受信時刻)
        self.last_user_text = ""               # 直近の確定発話(委譲のクエリ用)
        self._cmd_routed_at = -1e9             # 画面操作を直接実行した時刻
        self._write_routed_at = -1e9           # save_document を合成した時刻
        # 割り込みの補助(STOP_RE / INTERRUPT_MIN_CHARS)
        self._nudge_due: float | None = None   # 促しの予定時刻(モデルが譲るのを待つ)
        self._nudged_seq = -1                  # 促しを送った応答(応答ごとに1回)
        self._last_nudge_at = -1e9
        self._suppress_until: float | None = None  # 停止語の後、モデルの尻尾を捨てる期限
        self._ai_tail = ""                     # AI の直近の発話(エコー照合用)
        self._in_verdict = ""                  # ""=未判定 / "real" / "echo"
        self._in_probe: list[dict[str, Any]] = []   # 判定待ちの入力転写
        self._in_probe_at: float | None = None
        # ユーザー発話中に届いた文脈 append の保留(GPT-Live は append が
        # 発話のきっかけになりうる——ユーザーに割り込む形になる)。
        self._append_buffer: list[dict[str, Any]] = []
        # 黒板(instructions diff)と委譲
        self._last_instructions = ""
        self._pending_delegations: list[tuple[float, str]] = []  # (t, id)
        self._started = asyncio.Event()
        self._start_error: dict[str, Any] | None = None   # session.started 前の error
        # 声の切り替え(restart_session)用。接続情報とセッション設定を控える。
        self._restarting = False
        self._conn_headers: dict[str, str] = {}
        self._session_model = ""
        self._session_voice = ""
        self._session_delegation: dict[str, Any] | None = None
        self._session_eagerness: str | None = None   # speech_eagerness(low/medium/high)
        # 張り直し時に最新の黒板(compose_instructions)を取るためのフック。
        # run_live_agent が結線する。None なら前回の instructions を使う。
        self.instructions_provider: Any = None

    # ---------------------------------------------------------------- 接続

    async def connect(self, headers: dict[str, str]) -> None:
        import websockets
        self._conn_headers = dict(headers)
        ssl_ctx = ssl.create_default_context()
        try:
            self._ws = await websockets.connect(
                LIVE_URL, additional_headers=headers, ssl=ssl_ctx,
                max_size=1 << 24)
        except TypeError:      # websockets < 14 は extra_headers
            self._ws = await websockets.connect(
                LIVE_URL, extra_headers=headers, ssl=ssl_ctx, max_size=1 << 24)

    async def start_session(self, model: str, voice: str, instructions: str,
                            delegation: dict[str, Any] | None = None,
                            timeout: float = 15.0,
                            speech_eagerness: str | None = None) -> None:
        """session.start を送り、session.started を待つ。

        delegation 省略時は client 委譲（Noemia の裏方が受ける）。
        responses 委譲（--live-backend）なら、中身の生成を OpenAI 側の
        上位モデルに任せ、gpt-live-1 は口として喋る。
        speech_eagerness(low/medium/high)は返事を始める早さ。low は相手が
        言い終えるまでよく待つ(公式: 「If GPT-Live starts answering during
        pauses in the caller's speech, try low」)。realtime 経路の
        semantic_vad eagerness=low と同じ趣旨。
        """
        self._last_instructions = instructions
        self._session_model = model
        self._session_voice = voice
        self._session_delegation = delegation
        self._session_eagerness = speech_eagerness or None
        session: dict[str, Any] = {
            "model": model,
            "instructions": instructions,
            "audio": {
                "format": {"type": "audio/pcm", "rate": 24000},
                "output": {"voice": voice},
            },
            "delegation": delegation or {"type": "client"},
        }
        if speech_eagerness:
            session["speech_eagerness"] = speech_eagerness
        await self._live_send({
            "type": "session.start",
            "event_id": "ev_start",
            "session": session,
        })
        self._tasks.append(asyncio.create_task(self._pump()))
        self._tasks.append(asyncio.create_task(self._ticker()))
        try:
            await asyncio.wait_for(self._started.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            raise LiveStartError(
                f"GPT-Live から {timeout:.0f} 秒以内に session.started も error も"
                f"届きませんでした(model={model}, voice={voice})。"
                "ネットワークか API キーを確認してください。") from None
        if self._start_error is not None:
            raise LiveStartError(self._describe_start_error(model, voice))

    def _describe_start_error(self, model: str, voice: str) -> str:
        err = (self._start_error or {}).get("error") or {}
        msg = str(err.get("message") or json.dumps(self._start_error, ensure_ascii=False))
        code = str(err.get("code") or "")
        text = (f"GPT-Live のセッションを開始できません(model={model}, voice={voice}): "
                f"{msg}" + (f" [{code}]" if code else ""))
        # 実測: 声の名前が存在しないとき・短時間に何度も開始したとき、どちらも
        # "Voice session access denied." (forbidden) が返る。見分けはこちらで。
        if "denied" in msg.lower() or code == "forbidden":
            known = ", ".join(LIVE_VOICES)
            hints = []
            if voice not in LIVE_VOICES:
                hints.append(f"声 \"{voice}\" はこの版の API で受け付けられる名前"
                             f"ではないかもしれません(確認済み: {known})。"
                             "theme.yaml の voices.live / --live-voice の綴りを確認")
            hints.append(f"モデル \"{model}\" がこのアカウントで使えるか"
                         "(新しい版は段階的に開放される)")
            hints.append("短時間に何度も起動し直すと同じエラーで一時的に拒否される"
                         "(1〜2 分待って再試行)")
            text += "\n  考えられる原因: " + " / ".join(hints)
        return text

    async def attach_sideband(self, session_id: str,
                              headers: dict[str, str]) -> None:
        """既存セッションへサイドバンドで接続する(--frontend webrtc)。
        音声はブラウザ⇄OpenAI の WebRTC が主接続で、こちらはイベント
        (転写・委譲・音声のリフレクション)の受信と操縦だけを担う。"""
        import websockets
        url = LIVE_ATTACH_URL.format(sid=session_id)
        ssl_ctx = ssl.create_default_context()
        try:
            self._ws = await websockets.connect(
                url, additional_headers=headers, ssl=ssl_ctx, max_size=1 << 24)
        except TypeError:      # websockets < 14 は extra_headers
            self._ws = await websockets.connect(
                url, extra_headers=headers, ssl=ssl_ctx, max_size=1 << 24)
        self.session_id = session_id
        self._tasks.append(asyncio.create_task(self._pump()))
        self._tasks.append(asyncio.create_task(self._ticker()))
        # セッションは REST の作成時点で始まっている。接続の合図だけ流す。
        self._started.set()
        self._emit({"type": "session.updated"})

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            await self._live_send({"type": "session.close", "event_id": "ev_close"})
        for task in self._tasks:
            task.cancel()
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
        # receive_events のループを閉じる
        self._queue.put_nowait(None)

    async def restart_session(self, voice: str) -> None:
        """声を切り替えるためにセッションを張り直す(--frontend live のみ)。

        GPT-Live はセッション途中の声変更を受け付けない(実測:
        session.update の audio は unknown_parameter)。会話アイテムは
        新セッションへ持ち越されないが、instructions(黒板)が要約・地図・
        要点を運ぶので大筋は途切れない。webrtc は音声が SDP に束ねられて
        いるので対象外(呼ばれても何もしない)。
        """
        if self._closed or self.browser_audio or self._restarting:
            return
        self._restarting = True
        try:
            if self._response_active:
                self._end_response()
            for task in self._tasks:
                task.cancel()
            self._tasks = []
            if self._ws is not None:
                with contextlib.suppress(Exception):
                    await self._live_send({"type": "session.close",
                                           "event_id": "ev_voice_close"})
                    await self._ws.close()
            self._ws = None
            self._reset_session_state()
            instructions = self._last_instructions
            if self.instructions_provider is not None:
                with contextlib.suppress(Exception):
                    instructions = str(self.instructions_provider())
            previous = self._session_voice
            await self.connect(self._conn_headers)
            try:
                await self.start_session(self._session_model, voice, instructions,
                                         self._session_delegation,
                                         speech_eagerness=self._session_eagerness)
            except LiveStartError as exc:
                # 声の名前が通らなかった。黙って無音のセッションにせず、元の声へ戻す。
                print(f"[live] {exc}", file=sys.stderr)
                if previous and previous != voice:
                    for task in self._tasks:
                        task.cancel()
                    self._tasks = []
                    if self._ws is not None:
                        with contextlib.suppress(Exception):
                            await self._ws.close()
                    self._ws = None
                    self._reset_session_state()
                    await self.connect(self._conn_headers)
                    await self.start_session(self._session_model, previous,
                                             instructions, self._session_delegation,
                                             speech_eagerness=self._session_eagerness)
                    print(f"[live] 声を {previous} に戻しました", file=sys.stderr)
                raise
            if self.verbose:
                print(f"[live] 声を {voice} に切り替えました(セッション張り直し)",
                      file=sys.stderr)
        finally:
            self._restarting = False

    def _reset_session_state(self) -> None:
        """セッション張り直しの前に、セッション単位の状態を初期化する。

        残すもの: _ai_tail(前セッションの音がまだ鳴っていることがあり、
        スピーカー運用のエコー照合に要る)・last_user_text・_cmd_routed_at。
        """
        self.session_id = ""
        self.out_pos_ms = 0
        self._held = []
        self._out_text = ""
        self._last_out_tr = None
        self._last_voiced = None
        self._response_active = False
        self._in_text = ""
        self._last_in_tr = None
        self._in_speaking = False
        self._speech_started_due = None
        self._await_yield = False
        self._nudge_due = None
        self._nudged_seq = -1
        self._suppress_until = None
        self._prebuffer = []
        self._prebuffer_ms = 0
        self._prebuffer_first_at = None
        self._cushioned = False
        self._preroll = []
        self._in_verdict = ""
        self._in_probe = []
        self._in_probe_at = None
        self._append_buffer = []
        self._pending_delegations = []
        self._started = asyncio.Event()
        self._start_error = None

    # ---------------------------------------------------------------- 受信(Live → Realtime)

    def __aiter__(self) -> "LiveShim":
        return self

    async def __anext__(self) -> str:
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item

    def _emit(self, event: dict[str, Any]) -> None:
        self._queue.put_nowait(json.dumps(event, ensure_ascii=False))

    async def _pump(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    event = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                self.handle_live_event(event)
        except Exception as exc:  # 切断は receive_events 側の終了に翻訳する
            if not self._closed and self.verbose:
                print(f"[live] 接続が閉じました: {exc!r}", file=sys.stderr)
        finally:
            # 声の切り替え(restart_session)による意図的な閉鎖では
            # receive_events を終わらせない(番兵を流すと全体が止まる)。
            if not self._restarting:
                self._queue.put_nowait(None)

    async def _ticker(self) -> None:
        while not self._closed:
            await asyncio.sleep(0.1)
            self.tick(self._clock())

    # 純粋ロジック(テストから直接呼べるよう async にしない) ----------------

    def handle_live_event(self, event: dict[str, Any]) -> None:
        typ = event.get("type", "")
        now = self._clock()
        if typ == "session.output_audio.delta":
            delta = event.get("delta", "")
            try:
                raw = base64.b64decode(delta)
            except (TypeError, ValueError):
                raw = b""
            self.out_pos_ms += len(raw) // BYTES_PER_MS
            voiced = False
            for i in range(0, len(raw) - 1, 100):
                v = int.from_bytes(raw[i:i + 2], "little", signed=True)
                if abs(v) > VOICE_PEAK:
                    voiced = True
                    break
            if self._suppress_until is not None:
                # 停止語の直後。モデルが自分で止まるまでの約1秒の尻尾を
                # 鳴らさない(プリロールにも載せない)。無音が YIELD_QUIET_MS
                # 続くか、上限の秒数が過ぎたら解く。
                if voiced:
                    self._last_voiced = now
                if now >= self._suppress_until or (
                        not voiced and self._last_voiced is not None
                        and (now - self._last_voiced) * 1000 > YIELD_QUIET_MS):
                    self._suppress_until = None
                return
            if voiced:
                self._last_voiced = now
                # 転写より音声が先に来る応答(短い返事は転写の先行が負になる
                # ことがある——実測)でも、有音の時点で応答を開始しておかないと
                # 前の応答の id のまま届いて stale 判定で捨てられる。
                # ただし speech_started の発行待ちの間は開かない——先に開くと
                # speech_started がその新応答をキャンセル扱いにし、以降の
                # 音声・転写が全部捨てられる(「発話が止まったまま」の正体)。
                # ユーザーの発話中も開かない——gpt-live-1 は全二重で相槌
                # (「ええ」等)を打つが、ユーザーを遮る方が害が大きい
                # (実際に報告された)。有音はプリロールに載るので、本物の
                # 返事なら発話終了後に頭から鳴る。
                if (not self._response_active
                        and self._speech_started_due is None
                        and not self._in_speaking):
                    self._begin_response()
            if self._response_active and not self.browser_audio:
                # 応答の頭は LIVE_JITTER_MS ぶん貯めてから流す。配信が実時間で
                # クライアントにバッファが無いと、ネットワークの揺らぎがそのまま
                # 音の穴になる(「発話が一瞬滞る」——実際に報告された)。
                if not self._cushioned:
                    self._prebuffer.append(delta)
                    self._prebuffer_ms += len(raw) // BYTES_PER_MS
                    if self._prebuffer_first_at is None:
                        self._prebuffer_first_at = now
                    if self._prebuffer_ms >= LIVE_JITTER_MS:
                        self._flush_prebuffer()
                else:
                    self._emit({"type": "response.output_audio.delta",
                                "delta": delta, "response_id": self._rid()})
            elif not self.browser_audio:
                # 応答の外のフレームは直近ぶんをプリロールに持ち置く。
                # 応答が開いた瞬間に頭へ繋ぎ、立ち上がりを欠けさせない。
                self._preroll.append((delta, len(raw) // BYTES_PER_MS, now))
                total = sum(ms for _, ms, _ in self._preroll)
                while self._preroll and total > PREROLL_MS:
                    total -= self._preroll[0][1]
                    self._preroll.pop(0)
            self._release_held()
        elif typ == "session.output_transcript.delta":
            start_ms = int(event.get("start_ms") or 0)
            text = str(event.get("delta") or "")
            self._ai_tail = (self._ai_tail + text)[-ECHO_TAIL_CHARS:]
            if self._suppress_until is not None:
                return      # 鳴らさない尻尾の字幕も出さない
            # ユーザー発話中は応答を**開かない**が、転写は捨てずに保留する。
            # 転写は音声より数秒先行して届くため、本物の返事の転写が
            # 「発話終了判定(0.9s)より前」に届くのは普通のこと——ここで
            # 捨てると返事の字幕・確定発話が丸ごと消える(実際に起きた)。
            # 相槌の残骸は _begin_response が「予定時刻を過ぎたもの」として
            # 間引く。
            if (not self._response_active
                    and self._speech_started_due is None
                    and not self._in_speaking):
                self._begin_response()
            self._last_out_tr = now
            self._held.append((start_ms, text))
            self._release_held()
        elif typ == "session.input_transcript.delta":
            self._last_in_tr = now
            if self._in_verdict == "echo":
                return          # エコーと判定済みのひと続き。丸ごと無視
            if self._in_verdict == "":
                # 冒頭を溜めて、AI 自身の発話の写しかどうかを先に決める。
                self._in_probe.append(event)
                if self._in_probe_at is None:
                    self._in_probe_at = now
                probe = _echo_norm("".join(
                    str(e.get("delta") or "") for e in self._in_probe))
                if len(probe) < ECHO_PROBE_CHARS and (
                        now - self._in_probe_at) < ECHO_PROBE_TIMEOUT:
                    return
                if len(probe) >= ECHO_PROBE_CHARS and probe in _echo_norm(self._ai_tail):
                    self._in_verdict = "echo"
                    if self.verbose:
                        print(f"[live] エコーを除外: {probe[:24]}", file=sys.stderr)
                    self._in_probe = []
                    return
                # 本物の発話。溜めた分を順に通常処理に流す
                self._in_verdict = "real"
                pending, self._in_probe = self._in_probe, []
                for ev in pending[:-1]:
                    self._accept_input_delta(ev, now)
                event = pending[-1]
            self._accept_input_delta(event, now)
            return

        elif typ == "session.input_audio.append":
            # webrtc モードでサイドバンドに映るブラウザのマイク音声。
            # いまは使わない(将来 replay.wav の復活に使える)。
            pass
        elif typ == "session.delegation.created":
            deleg = event.get("delegation") or {}
            did = str(deleg.get("id") or "")
            target = str(deleg.get("target") or "client")
            # responses 委譲（--live-backend）ではサーバ側が処理する。
            # こちらが受けるのは target=client のものだけ。
            if did and target == "client":
                self._pending_delegations.append((now, did))
                self._on_delegation(did)
        elif typ == "session.started":
            self._started.set()
            self._emit({"type": "session.updated"})
        elif typ == "error":
            if not self._started.is_set():
                # session.start への拒否。待っている start_session に渡す。
                self._start_error = event
                self._started.set()
            else:
                self._emit(event)
        # session.usage.updated / instructions.appended 等は黙って落とす
        if self.verbose and typ not in (
            "session.output_audio.delta", "session.output_transcript.delta",
            "session.input_transcript.delta", "session.input_audio.append",
        ):
            print(f"[live] {typ}", file=sys.stderr)

    def _accept_input_delta(self, event: dict[str, Any], now: float) -> None:
        """エコーではないと判定された入力転写の通常処理。"""
        if not self._in_speaking:
            self._in_speaking = True
            if self._response_active:
                # モデルが喋っている最中の入力は、まだ barge-in と断定
                # しない(相槌かもしれない)。モデルの有音が YIELD_QUIET_MS
                # 止まったら「譲った」= 本物の barge-in として tick が確定。
                self._await_yield = True
            else:
                # speech_started は遅らせて出す(直前の応答の確定転写が
                # pacer から配られる前に interrupt が捨てないように)。
                self._speech_started_due = now + SPEECH_STARTED_DELAY
        self._in_text += str(event.get("delta") or "")
        if self._response_active or self._await_yield:
            self._consider_interrupt(now)
        self._emit({
            "type": "conversation.item.input_audio_transcription.delta",
            "delta": event.get("delta") or "",
        })

    def _consider_interrupt(self, now: float) -> None:
        """モデルの発話中に届いた相手の発話が、相槌ではなく割り込みか。

        停止語(STOP_RE)なら即座に切る(ローカルで応答を確定・尻尾を捨てる・
        モデルへ促す)。停止語でなくても一定の長さを超えたら、モデルが自分で
        譲るのを STOP_NUDGE_AFTER だけ待ってから促す(tick が見る)。"""
        text = self._in_text
        if STOP_RE.search(text):
            self._nudge_stop(now)
            self._confirm_barge_in(now, hard=True)
            return
        if len(_echo_norm(text)) >= INTERRUPT_MIN_CHARS and self._nudge_due is None:
            self._nudge_due = now + STOP_NUDGE_AFTER

    def _nudge_stop(self, now: float) -> None:
        """「いま割り込まれている。止まれ」を instructions として送る
        (公式ガイド: 会話中に送った instruction は進行中の発話を中断できる)。
        応答ごとに1回・STOP_NUDGE_MIN_INTERVAL 以上あける。"""
        if (self._nudged_seq == self._response_seq
                or now - self._last_nudge_at < STOP_NUDGE_MIN_INTERVAL):
            return
        self._nudged_seq = self._response_seq
        self._last_nudge_at = now
        self._send_soon({
            "type": "session.instructions.append",
            "event_id": f"ev_stop_{int(now * 1000)}",
            "delegation_id": None,
            "content": STOP_NUDGE_TEXT,
        })
        if self.verbose:
            print("[live] 割り込み: モデルに停止を促した", file=sys.stderr)

    def _confirm_barge_in(self, now: float, hard: bool = False) -> None:
        """barge-in を確定させる: 音声位置に近い保留転写を出し切り、応答を
        閉じ、speech_started を予約する(receive_events が player.flush と
        pacer.interrupt を行う)。hard(停止語)なら speech_started を遅らせず、
        モデルが黙るまでの出力を捨てる。"""
        self._await_yield = False
        self._nudge_due = None
        if self._response_active:
            for ms, tx in self._held:
                if ms <= self.out_pos_ms + HELD_TAIL_MS:
                    self._out_text += tx
                    self._emit({
                        "type": "response.output_audio_transcript.delta",
                        "delta": tx,
                        "response_id": self._rid(),
                    })
            self._held = []
            self._end_response()
        if hard:
            self._held = []
            self._speech_started_due = None
            self._emit({"type": "input_audio_buffer.speech_started"})
            self._suppress_until = now + STOP_SUPPRESS_MAX_SEC
        else:
            self._speech_started_due = now + SPEECH_STARTED_DELAY

    def tick(self, now: float) -> None:
        """時間経過で合成するイベント(発話・応答の終わり)。"""
        self._release_held()
        # 入力中にモデルの有音が止まった=譲った。ここで初めて barge-in を確定
        # させる(尻尾の転写を出し切り、応答を閉じ、speech_started を予約)。
        if (self._await_yield and self._response_active
                and self._last_voiced is not None
                and (now - self._last_voiced) * 1000 > YIELD_QUIET_MS):
            self._confirm_barge_in(now)
        if self._await_yield and not self._in_speaking:
            self._await_yield = False   # 相槌だった(モデルは話し続けた)
            self._nudge_due = None
        # 相手が割り込んで話し続けているのに、モデルが譲らない → 促す。
        if self._nudge_due is not None and now >= self._nudge_due:
            self._nudge_due = None
            if (self._await_yield and self._response_active and self._in_speaking
                    and self._last_voiced is not None
                    and (now - self._last_voiced) * 1000 <= YIELD_QUIET_MS):
                self._nudge_stop(now)
        # ジッタバッファの保険: 貯まりきる前にストリームが途切れたら流す。
        if (self._prebuffer and self._prebuffer_first_at is not None
                and (now - self._prebuffer_first_at) * 1000 > 500):
            self._flush_prebuffer()
        if self._speech_started_due is not None and now >= self._speech_started_due:
            self._speech_started_due = None
            self._emit({"type": "input_audio_buffer.speech_started"})
        # エコー判定待ちのまま入力が止まった(短い断片)→ 本物として流す
        if (self._in_verdict == "" and self._in_probe
                and self._in_probe_at is not None
                and now - self._in_probe_at >= ECHO_PROBE_TIMEOUT):
            self._in_verdict = "real"
            pending, self._in_probe = self._in_probe, []
            for ev in pending:
                self._accept_input_delta(ev, now)
        # ひと続きの入力が終わったら、次の発話のために判定をリセットする
        if (self._in_verdict and self._last_in_tr is not None
                and (now - self._last_in_tr) * 1000 > IN_IDLE_MS):
            self._in_verdict = ""
            self._in_probe = []
            self._in_probe_at = None
        if (self._in_speaking and self._last_in_tr is not None
                and (now - self._last_in_tr) * 1000 > IN_IDLE_MS):
            self._in_speaking = False
            self._emit({"type": "input_audio_buffer.speech_stopped"})
            text = self._in_text.strip()
            self._in_text = ""
            if text:
                self.last_user_text = text
                self._emit({
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": text,
                })
                self._route_user_command(text, now)
        if self._response_active and not self._held:
            acts = [t for t in (self._last_out_tr, self._last_voiced)
                    if t is not None]
            if acts and (now - max(acts)) * 1000 > OUT_IDLE_MS:
                self._end_response()
        # ユーザーの発話が終わって少し(APPEND_QUIET_MS)静かになってから、
        # 保留していた文脈 append を流す。発話終了の 0.9 秒と同時に流すと、
        # 考え中の間(ま)にちょうど文脈が届いてモデルが喋り出す
        # (「人間の発話中に割り込む」——実際に報告された)。
        if (not self._in_speaking and self._speech_started_due is None
                and self._append_buffer
                and (self._last_in_tr is None
                     or (now - self._last_in_tr) * 1000 > APPEND_QUIET_MS)):
            pending, self._append_buffer = self._append_buffer, []
            for obj in self._coalesce_appends(pending):
                self._send_soon(obj)

    # ---- 内部: 応答のライフサイクル -------------------------------------

    def _rid(self) -> str:
        return f"live-{self._response_seq}"

    def _begin_response(self) -> None:
        self._response_seq += 1
        self._response_active = True
        self._out_text = ""
        now = self._clock()
        fresh = [(d, ms) for d, ms, t in self._preroll
                 if now - t <= PREROLL_MAX_AGE]
        self._preroll = []
        # 抑止した相槌の転写の残骸: 予定時刻(start_ms)がプリロールの
        # 範囲より過去のものは、対応する音声が鳴らないまま終わっている。
        # 新しい応答に混ぜない(「ええ」が次の返事の頭に付く)。基準は
        # プリロールと同じ——再生される音声には字幕を付け、されない音声の
        # 字幕は捨てる。
        self._held = [(ms, tx) for ms, tx in self._held
                      if ms > self.out_pos_ms - PREROLL_MS]
        self._prebuffer = [d for d, _ in fresh]
        self._prebuffer_ms = sum(ms for _, ms in fresh)
        self._prebuffer_first_at = now if fresh else None
        self._cushioned = False
        self._emit({"type": "response.created", "response": {"id": self._rid()}})

    @staticmethod
    def _coalesce_appends(pending: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """保留中の黒板 append(ev_board)を1通に統合する。

        保留中に画面は先へ進んでいる。差分を届いた順に全部流すと、古い
        指し先の行が最後に読まれる形になり、モデルが「少し前に指していた
        もの」を現在と取り違える。統合では: 行の重複を除き、移ろう状態
        (VOLATILE_PREFIXES)は**最新の1行だけ**を残す。"""
        boards = [o for o in pending if o.get("event_id") == "ev_board"]
        others = [o for o in pending if o.get("event_id") != "ev_board"]
        if len(boards) <= 1:
            return pending
        seen: list[str] = []
        volatile_latest: dict[str, str] = {}
        for obj in boards:
            for line in str(obj.get("content") or "").splitlines():
                if line.startswith("【画面の状態"):
                    continue
                prefix = next((p for p in VOLATILE_PREFIXES
                               if line.startswith(p)), None)
                if prefix is not None:
                    volatile_latest[prefix] = line
                    continue
                if line.strip() and line not in seen:
                    seen.append(line)
        seen.extend(volatile_latest.values())
        merged = dict(boards[-1])
        merged["content"] = _clip(
            "【画面の状態の更新。最新のこの記載が、以前の同じ項目より優先】\n"
            + "\n".join(seen))
        return others + [merged]

    def _flush_prebuffer(self) -> None:
        for d in self._prebuffer:
            self._emit({"type": "response.output_audio.delta", "delta": d,
                        "response_id": self._rid()})
        self._prebuffer = []
        self._prebuffer_first_at = None
        self._cushioned = True

    def _end_response(self) -> None:
        if self._prebuffer:
            self._flush_prebuffer()   # 短い返事(300ms 未満)を失わない
        self._response_active = False
        self._emit({
            "type": "response.output_audio_transcript.done",
            "transcript": self._out_text,
            "response_id": self._rid(),
        })
        self._emit({"type": "response.done", "response": {"id": self._rid()}})
        self._out_text = ""

    def _release_held(self) -> None:
        """音声位置に追いついた保留転写を、届いた順に流す(応答が開いて
        いる間だけ——閉じている間に流すと旧 id が付いて捨てられる)。

        文の区切り(。!?)が流れたら、その文で transcript.done を合成する。
        pacer は「確定(final)が境界」の複数発話対応なので、長い発話でも
        文ごとに吹き出しが確定し、いま喋っている内容がすぐ左パネルに出る
        (1つの巨大な吹き出しを応答の最後まで待たない——実際に要望された)。"""
        if not self._response_active:
            return
        while self._held and self._held[0][0] <= self.out_pos_ms:
            _, text = self._held.pop(0)
            self._out_text += text
            self._emit({
                "type": "response.output_audio_transcript.delta",
                "delta": text,
                "response_id": self._rid(),
            })
            if text and text[-1] in "。！？!?":
                self._emit({
                    "type": "response.output_audio_transcript.done",
                    "transcript": self._out_text,
                    "response_id": self._rid(),
                })
                self._out_text = ""

    def _route_user_command(self, text: str, now: float) -> None:
        """ユーザーの明示的な画面操作(再生・閉じる)を既存のツール経路へ流す。

        live には function call が無く、モデルは play_video / close_display を
        呼べない。依頼はユーザーの発話に現れるので、シムが検出して
        receive_events のツール分岐(Realtime と同じ経路)へ合成する。"""
        if CLOSE_RE.search(text):
            self._cmd_routed_at = now
            self._emit({
                "type": "response.function_call_arguments.done",
                "name": "close_display",
                "call_id": f"livecmd:{int(now * 1000)}",
                "arguments": "{}",
            })
        elif PLAY_RE.search(text):
            self._cmd_routed_at = now
            self._emit({
                "type": "response.function_call_arguments.done",
                "name": "play_video",
                "call_id": f"livecmd:{int(now * 1000)}",
                "arguments": "{}",
            })
        elif WRITE_RE.search(text):
            # 書記役(FileWriter)へ。live のモデルは save_document を呼べず、
            # 本文を口で読み上げてしまう(実際に報告された)。委譲が依頼の
            # 途中で先回りして来ることがあるので、確定発話での再検出は
            # WRITE_DEDUP_SEC の窓で二重に書かない(操作のデデュープとは別の
            # 窓——画面操作の 5 秒では、長い依頼の言い切りに届かない)。
            self._cmd_routed_at = now
            if now - self._write_routed_at < WRITE_DEDUP_SEC:
                return
            self._write_routed_at = now
            self._emit({
                "type": "response.function_call_arguments.done",
                "name": "save_document",
                "call_id": f"livecmd:{int(now * 1000)}",
                "arguments": json.dumps({
                    "filename": write_filename(text),
                    "brief": (
                        f"ユーザーの依頼: 「{text}」。直前までの会話の記録"
                        "(議論の経緯・挙がった研究事例や参照・画面の要点)をもとに、"
                        "この依頼に沿った文書を書く。見出しと箇条書きで読みやすく、"
                        "出典(URL)が会話にあれば添える。依頼が曖昧な点(分量・構成)"
                        "は質問せず常識的な既定で決め、まず一版をまとめる。"
                    ),
                }, ensure_ascii=False),
            })
        elif DRAW_RE.search(text):
            # 作図役(GraphicArtist)へ。依頼文をそのまま description に渡す
            # (作図役は会話の記録も読むので、文脈は向こうで補える)。
            # 確認の質問を挟まず、まず一案を描かせる——修正は見てから。
            self._cmd_routed_at = now
            self._emit({
                "type": "response.function_call_arguments.done",
                "name": "draw_graphic",
                "call_id": f"livecmd:{int(now * 1000)}",
                "arguments": json.dumps({
                    "title": "",
                    "description": (
                        f"ユーザーの依頼: 「{text}」。直前の会話の内容を題材に、"
                        "この依頼に沿った図を1枚描く。依頼が曖昧な点(枚数・"
                        "構成・粒度)は質問せず、常識的な既定で決めてまず一案に"
                        "まとめる(ユーザーは見てから修正を頼む)。"
                    ),
                }, ensure_ascii=False),
            })

    def _on_delegation(self, did: str) -> None:
        """委譲要求。タスク本文が無いので、直近のユーザー発話から意図を
        推定して振り分ける(検索なし構成では「調査不可」を返して閉じる)。"""
        now = self._clock()
        if now - self._cmd_routed_at < CMD_DEDUP_SEC:
            # 直前にユーザーの操作要求を直接実行済み。二重実行しない。
            self._send_soon({
                "type": "session.thinking.append",
                "event_id": f"ev_cmd_{did[-6:]}",
                "delegation_id": did,
                "content": "頼まれた画面操作は実行済みです。画面に結果が出るので、"
                           "それに基づいて続けてください。",
            })
            return
        text = (self.last_user_text or self._in_text).strip()
        if (CLOSE_RE.search(text) or PLAY_RE.search(text)
                or WRITE_RE.search(text) or DRAW_RE.search(text)):
            self._route_user_command(text, now)
            return
        if self.search_enabled:
            query = (self.last_user_text or self._in_text).strip()[-120:]
            self._emit({
                "type": "response.function_call_arguments.done",
                "name": "search_web",
                "call_id": f"deleg:{did}",
                "arguments": json.dumps({"query": query}, ensure_ascii=False),
            })
        else:
            self._send_soon({
                "type": "session.thinking.append",
                "event_id": f"ev_nodeleg_{did[-6:]}",
                "delegation_id": did,
                "content": "外部調査は使えません。自分の知識でそのまま答えてください。",
            })

    def _take_delegation(self) -> str | None:
        """結果の差し込みに紐付ける委譲 id(新しい順・期限内)。"""
        now = self._clock()
        while self._pending_delegations:
            t, did = self._pending_delegations[-1]
            if now - t <= DELEGATION_MAX_AGE:
                self._pending_delegations.pop()
                return did
            self._pending_delegations.pop()
        return None

    # ---------------------------------------------------------------- 送信(Realtime → Live)

    async def send(self, raw: str) -> None:
        try:
            event = json.loads(raw)
        except (TypeError, ValueError):
            return
        typ = event.get("type", "")
        if typ == "input_audio_buffer.append":
            await self._live_send({
                "type": "session.input_audio.append",
                "audio": event.get("audio", ""),
            })
        elif typ == "session.update":
            await self._translate_session_update(event.get("session") or {})
        elif typ == "conversation.item.create":
            await self._translate_item_create(event.get("item") or {})
        elif typ == "response.create":
            # 発話のタイミングはモデル管理。締めの原稿(instructions)だけは
            # 「声に出してよい内容」として渡す。
            script = str((event.get("response") or {}).get("instructions") or "")
            if script:
                await self._append_send({
                    "type": "session.commentary.append",
                    "event_id": "ev_script",
                    "delegation_id": None,
                    "content": _clip(script),
                })
        # response.cancel / input_audio_buffer.commit 等は黙って落とす
        elif self.verbose and typ not in ("response.cancel",):
            print(f"[live] 未翻訳の送信を破棄: {typ}", file=sys.stderr)

    async def _translate_session_update(self, session: dict[str, Any]) -> None:
        """黒板: instructions の全文書き換えを「変わった行だけの注入」に翻訳。"""
        instructions = str(session.get("instructions") or "")
        if not instructions or instructions == self._last_instructions:
            return
        old_lines = set(self._last_instructions.splitlines())
        changed = [
            line for line in instructions.splitlines()
            if line.strip() and line not in old_lines
        ]
        self._last_instructions = instructions
        if not changed:
            return
        await self._append_send({
            "type": "session.thinking.append",
            "event_id": "ev_board",
            "delegation_id": None,
            "content": _clip(
                "【画面の状態の更新。最新のこの記載が、以前の同じ項目より優先】\n"
                + "\n".join(changed)
            ),
        })

    async def _translate_item_create(self, item: dict[str, Any]) -> None:
        """ブリッジの差し込み(system メッセージ)を append 系に翻訳。"""
        if item.get("type") == "function_call_output":
            # ツールの ack(「検索を開始しました」等)。文脈としてだけ渡す。
            output = str(item.get("output") or "")
            if output:
                await self._append_send({
                    "type": "session.thinking.append",
                    "event_id": "ev_ack",
                    "delegation_id": None,
                    "content": _clip(f"(裏の処理: {output})", 500),
                })
            return
        if item.get("type") != "message":
            return
        parts = item.get("content") or []
        texts = [str(p.get("text") or "") for p in parts
                 if isinstance(p, dict) and p.get("type") in ("input_text", "text")]
        text = "\n".join(t for t in texts if t).strip()
        if not text:
            return    # 画像などは live には渡せない(v1 の制限)
        did = self._take_delegation()
        if did is not None:
            # 委譲への答え: 声に出してよい内容として返す
            await self._append_send({
                "type": "session.commentary.append",
                "event_id": "ev_result",
                "delegation_id": did,
                "content": _clip(text),
            })
        else:
            await self._append_send({
                "type": "session.thinking.append",
                "event_id": "ev_note",
                "delegation_id": None,
                "content": _clip(text),
            })

    async def _append_send(self, obj: dict[str, Any]) -> None:
        """文脈の append(thinking / commentary / 黒板)の送信口。
        GPT-Live では append が発話のきっかけになりうるため、ユーザーの
        発話中は保留し、発話が終わってから(tick で)流す——Realtime の
        user_speaking 抑制のシム版。"""
        if self._in_speaking or self._speech_started_due is not None:
            self._append_buffer.append(obj)
            return
        await self._live_send(obj)

    def _send_soon(self, obj: dict[str, Any]) -> None:
        task = asyncio.ensure_future(self._live_send(obj))
        self._tasks.append(task)

    async def _live_send(self, obj: dict[str, Any]) -> None:
        if self._ws is None or self._closed:
            return
        with contextlib.suppress(Exception):
            await self._ws.send(json.dumps(obj, ensure_ascii=False))


async def create_webrtc_session(api_key: str, session_cfg: dict[str, Any],
                                 sdp: str, safety_identifier: str = "") -> tuple[str, str]:
    """ブラウザの SDP offer で GPT-Live セッションを作り、(id, answer) を返す。

    統一インタフェース: セッション作成とSDP交換が1回のRESTで済み、
    client secret をブラウザへ渡す必要が無い(こちらのサーバーが仲介)。
    """
    import aiohttp

    headers = {"Authorization": f"Bearer {api_key}"}
    if safety_identifier:
        headers["OpenAI-Safety-Identifier"] = safety_identifier
    body = {"session": session_cfg, "transport": {"type": "webrtc", "sdp": sdp}}
    timeout = aiohttp.ClientTimeout(total=20)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(LIVE_SESSIONS_REST, headers=headers,
                                json=body) as response:
            data = await response.json()
            if response.status not in (200, 201):
                raise RuntimeError(
                    f"live session create failed: {response.status} "
                    f"{json.dumps(data, ensure_ascii=False)[:300]}")
    sid = str((data.get("session") or {}).get("id") or "")
    answer = str((data.get("transport") or {}).get("sdp") or "")
    if not sid or not answer:
        raise RuntimeError("live session create: missing id or sdp answer")
    return sid, answer


# -------------------------------------------------------------------- 起動

async def run_live_agent(args: Any) -> None:
    """GPT-Live 版のメインループ。run_agent(realtime)の並列実装。

    Thoughtspace 一式・ブリッジ・音声入出力は realtime 実装をそのまま
    使い、WebSocket だけ LiveShim に差し替える。
    """
    import noemia as rt

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set.")

    instructions = rt.read_prompt(args.prompt or Path(f"prompt_{args.lang}.txt"))

    stop = asyncio.Event()
    muted = asyncio.Event()
    player = rt.AudioPlayer()
    mic_meter = rt.MicMeter()
    mic_device = rt.MicDevice()
    if args.mic:
        index = rt.find_audio_device(args.mic, "input")
        if index is not None:
            mic_device.set(index)
    if args.speaker:
        index = rt.find_audio_device(args.speaker, "output")
        if index is not None:
            player.set_output_device(index)
    started_at = time.time()

    loop = asyncio.get_running_loop()
    interrupts = 0

    def on_interrupt() -> None:
        nonlocal interrupts
        interrupts += 1
        if interrupts == 1:
            print("\n終了しています…(もう一度 Ctrl-C で即座に終了)", flush=True)
            stop.set()
            rt.force_exit_after(rt.FORCE_EXIT_SECONDS)
            return
        print("\n強制終了します。", flush=True)
        os._exit(130)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_interrupt)

    async with contextlib.AsyncExitStack() as stack:
        utterances = engine = control = search = closer = None
        shelf = screen = writer = expert = artist = recorder = None
        if args.ui:
            (utterances, engine, control, search, closer, shelf,
             screen, writer, expert, artist, recorder) = await rt.setup_thoughtspace(
                args, api_key, stack, instructions, player, stop, started_at,
                mic_muted=muted, mic_meter=mic_meter, mic_device=mic_device,
            )

        shim = LiveShim(verbose=args.verbose, search_enabled=search is not None)
        await shim.connect({
            "Authorization": f"Bearer {api_key}",
            "OpenAI-Safety-Identifier": args.safety_identifier,
        })
        stack.push_async_callback(shim.close)

        for bridge in (control, search, shelf, screen, writer, expert, artist):
            if bridge is not None and hasattr(bridge, "attach"):
                bridge.attach(shim)
        if closer is not None:
            closer.attach(shim, engine)

        session_instructions = live_instructions(
            control.compose_instructions() if control is not None else instructions
        )
        delegation = build_delegation(args, search is not None)
        backend = getattr(args, "live_backend", "") or ""
        try:
            await shim.start_session(
                model=args.live_model,
                voice=args.live_voice,
                instructions=session_instructions,
                delegation=delegation,
                speech_eagerness=getattr(args, "speech_eagerness", None),
            )
        except LiveStartError as exc:
            print(f"\n[live] 起動失敗: {exc}", file=sys.stderr)
            raise SystemExit(1) from None
        # 声の切り替え(ヘッダのメニュー → set_voice → restart_session)。
        # 張り直し時は最新の黒板を持って接続し直す。
        if control is not None:
            shim.instructions_provider = (
                lambda: live_instructions(control.compose_instructions())
            )
            control.extra_state = {
                "frontend": "live",
                "voice": args.live_voice,
                "voice_options": list(LIVE_VOICES),
            }
        print(f"[live] GPT-Live に接続しました(model={args.live_model}, "
              f"voice={args.live_voice}"
              + (f", eagerness={args.speech_eagerness}"
                 if getattr(args, "speech_eagerness", None) else "")
              + (f", backend={backend}" if backend else "")
              + ")。gpt-realtime-2 に戻すには --frontend realtime。")
        if shelf is not None:
            await shelf.share_pending()

        player.start()
        stack.callback(player.close)

        pacer = rt.SpeechPacer(player, rt.make_emitter(utterances, "assistant"))
        mic_filter = rt.make_mic_filter(args.echo_cancel, player)

        tasks = [
            asyncio.create_task(rt.send_microphone_audio(
                shim, stop, muted, mic_filter=mic_filter,
                on_muted_speech=(control.note_muted_speech if control is not None else None),
                mic_meter=mic_meter, mic_device=mic_device, recorder=recorder,
            )),
            asyncio.create_task(rt.receive_events(
                shim, player, stop, args.verbose, utterances, search, screen,
                pacer, shelf, engine, control, writer, expert, artist,
            )),
            asyncio.create_task(rt.pace_speech(
                pacer, stop,
                on_speaking=(control.note_agent_speaking if control is not None else None),
            )),
        ]
        if engine is not None and utterances is not None:
            tasks.append(asyncio.create_task(engine.run(utterances, stop)))
        tasks.append(asyncio.create_task(
            rt.retry_pending_speech((search, shelf, writer, expert, artist), stop)
        ))
        if control is not None and getattr(control, "_closer", None) is not None:
            control._closer.pacer = pacer
            control._closer.bridges = (search, shelf, writer, expert, artist)

        def on_task_done(task: asyncio.Task[Any]) -> None:
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                print(f"\n内部エラーで停止します: {error!r}", file=sys.stderr)
                stop.set()

        for task in tasks:
            task.add_done_callback(on_task_done)

        await stop.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def run_webrtc_agent(args: Any) -> None:
    """--frontend webrtc: 音声はブラウザ⇄OpenAI の WebRTC 直結、Python は
    サイドバンドで同じセッションを操縦する(サーバー・ブラウザ構成)。

    - エコーはブラウザの AEC が処理する(スピーカー運用でもループしない)
    - 会話音声は Python を通らないため replay.wav には録音されない。
      音声込みの記録が要るときは --frontend live / realtime を使う
    - シングルセッション: ブラウザの再接続はエージェントの再起動が必要
    """
    import noemia as rt

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set.")

    instructions = rt.read_prompt(args.prompt or Path(f"prompt_{args.lang}.txt"))

    stop = asyncio.Event()
    muted = asyncio.Event()          # webrtc ではマイクはブラウザ側(未使用)
    player = rt.AudioPlayer()        # チャイム・ビープ用にローカル出力は生かす
    mic_meter = rt.MicMeter()
    mic_device = rt.MicDevice()
    if args.speaker:
        index = rt.find_audio_device(args.speaker, "output")
        if index is not None:
            player.set_output_device(index)
    started_at = time.time()

    if getattr(args, "record", False):
        print("[webrtc] 会話音声はブラウザ⇄OpenAI 直結のため replay.wav には"
              "録音されません(画面イベントの replay.jsonl は記録)。音声込みの"
              "記録が要るときは --frontend live / realtime を使ってください。")

    loop = asyncio.get_running_loop()
    interrupts = 0

    def on_interrupt() -> None:
        nonlocal interrupts
        interrupts += 1
        if interrupts == 1:
            print("\n終了しています…(もう一度 Ctrl-C で即座に終了)", flush=True)
            stop.set()
            rt.force_exit_after(rt.FORCE_EXIT_SECONDS)
            return
        print("\n強制終了します。", flush=True)
        os._exit(130)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_interrupt)

    async with contextlib.AsyncExitStack() as stack:
        # /webrtc-offer は setup(サーバー起動)より先に登録が要るが、
        # 実体は setup 後にしか組めない。スロット経由で遅延結線する。
        offer_slot: dict[str, Any] = {"handler": None}

        async def on_webrtc_offer(sdp: str) -> dict[str, Any]:
            handler = offer_slot.get("handler")
            if handler is None:
                return {"ok": False, "error": "starting up"}
            return await handler(sdp)

        (utterances, engine, control, search, closer, shelf,
         screen, writer, expert, artist, recorder) = await rt.setup_thoughtspace(
            args, api_key, stack, instructions, player, stop, started_at,
            mic_muted=muted, mic_meter=mic_meter, mic_device=mic_device,
            on_webrtc_offer=on_webrtc_offer,
        )

        shim = LiveShim(verbose=args.verbose, search_enabled=search is not None,
                        browser_audio=True)
        stack.push_async_callback(shim.close)

        for bridge in (control, search, shelf, screen, writer, expert, artist):
            if bridge is not None and hasattr(bridge, "attach"):
                bridge.attach(shim)
        if closer is not None:
            closer.attach(shim, engine)

        # ブラウザに「webrtc モードで音声を張れ」と告知する(接続時の
        # control_state と、既接続ブラウザへの再配信の両方)。
        if control is not None:
            control.extra_state = {"frontend": "webrtc"}
            broadcast = getattr(control, "_broadcast", None)
            if broadcast is not None:
                with contextlib.suppress(Exception):
                    await broadcast(control.state())

        headers = {
            "Authorization": f"Bearer {api_key}",
            "OpenAI-Safety-Identifier": args.safety_identifier,
        }

        async def handle_offer(sdp: str) -> dict[str, Any]:
            if shim.session_id:
                return {"ok": False, "error": (
                    "既にセッションが確立しています。ブラウザの再接続は"
                    "エージェントの再起動が必要です(シングルセッション)。")}
            session_instructions = live_instructions(
                control.compose_instructions() if control is not None
                else instructions
            )
            session_cfg = {
                "model": args.live_model,
                "instructions": session_instructions,
                "audio": {"output": {"voice": args.live_voice}},
                "delegation": build_delegation(args, search is not None),
            }
            if getattr(args, "speech_eagerness", None):
                session_cfg["speech_eagerness"] = args.speech_eagerness
            sid, answer = await create_webrtc_session(
                api_key, session_cfg, sdp, args.safety_identifier)
            await shim.attach_sideband(sid, headers)
            backend = getattr(args, "live_backend", "") or ""
            print(f"[webrtc] GPT-Live セッション確立(model={args.live_model}, "
                  f"voice={args.live_voice}"
                  + (f", backend={backend}" if backend else "")
                  + f", session={sid})。音声はブラウザ⇄OpenAI 直結です。")
            return {"ok": True, "sdp": answer, "session_id": sid}

        offer_slot["handler"] = handle_offer
        print("[webrtc] ブラウザで画面を開くと音声が繋がります"
              "(マイク許可のダイアログが出ます)。")

        if shelf is not None:
            await shelf.share_pending()

        player.start()
        stack.callback(player.close)

        pacer = rt.SpeechPacer(player, rt.make_emitter(utterances, "assistant"))

        tasks = [
            asyncio.create_task(rt.receive_events(
                shim, player, stop, args.verbose, utterances, search, screen,
                pacer, shelf, engine, control, writer, expert, artist,
            )),
            asyncio.create_task(rt.pace_speech(
                pacer, stop,
                on_speaking=(control.note_agent_speaking if control is not None else None),
            )),
        ]
        if engine is not None and utterances is not None:
            tasks.append(asyncio.create_task(engine.run(utterances, stop)))
        tasks.append(asyncio.create_task(
            rt.retry_pending_speech((search, shelf, writer, expert, artist), stop)
        ))
        if control is not None and getattr(control, "_closer", None) is not None:
            control._closer.pacer = pacer
            control._closer.bridges = (search, shelf, writer, expert, artist)

        def on_task_done(task: asyncio.Task[Any]) -> None:
            if task.cancelled():
                return
            error = task.exception()
            if error is not None:
                print(f"\n内部エラーで停止します: {error!r}", file=sys.stderr)
                stop.set()

        for task in tasks:
            task.add_done_callback(on_task_done)

        await stop.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
