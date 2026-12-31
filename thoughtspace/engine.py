"""音声側とグラフ側をつなぐ非同期エンジン。

設計判断: 音声タスクとはキュー1本だけで繋がっている。

noemia.py 側は put_nowait でテキストを投げるだけで、
このエンジンの処理を待たない。キューが詰まったら投げた側が捨てる。
したがって抽出が何秒かかっても、マイク送信・音声再生は一切ブロックされない。

更新のタイミングは「ターン終了」ではなく発話の途中で決める。仕様の
"The thoughtspace must update while the user is speaking" を満たすため、
入力書き起こしの delta を数えてデバウンス発火させている。
"""

from __future__ import annotations

import asyncio
import re
import sys
import time
from collections import deque
from typing import Any, Awaitable, Callable

from .extractor import ConceptExtractor
from .graph import HEAT_MENTION, Thoughtspace

# 直近何発話ぶんを抽出の文脈として渡すか。
HISTORY_SIZE = 14

# ユーザーの強調発言の合図。emphasized（自動ピン）はこの語が**ユーザーの**
# 直近の発話に出ているときだけ通す（graph._apply_emphasis の前段の決定的な
# 検査。プロンプトは「AI の発話から拾わない」と指示しているが、AI の
# 「ここが重要です」から拾ってピンする漏れが実際に報告された）。
EMPHASIS_CUES = (
    "大事", "重要", "面白い", "おもしろい", "興味深い", "注目", "気になる",
    "ポイント", "肝", "本質",
    "important", "key", "interesting", "crucial", "essential", "matters",
)
# これだけ新しい文字が溜まったら、発話の途中でも抽出する。
TRIGGER_CHARS = 40
# 文字が増えないまま この秒数 経過したら、溜まっている分で抽出する。
TRIGGER_IDLE_SEC = 1.6
# 抽出呼び出しの最小間隔。API を叩きすぎないための下限。
MIN_INTERVAL_SEC = 1.5
# メインループのティック。
TICK_SEC = 0.25
# 要点の照合で見る「いま喋ったばかりの部分」の幅。delta は数文字ずつ届くので、
# 「ふた / つめは」のように合図が分断されるぶんだけ重ねて見る。
POINT_WINDOW_CHARS = 24
# 「ふたつめは」の合図を、要点が追いつくのを待って覚えておく上限。
# これを過ぎたら話はもう先へ行っているので、いまさら光らせない。
CUE_GRACE_SEC = 20.0
# show_key_points で宣言された並びを、抽出の揺れから守る時間。
# 列挙の説明は1項目あたり数十秒に及ぶことがある。
KEY_POINTS_HOLD_SEC = 90.0
# 深い抽出（遅い上位モデルの第2層）の間隔と、走らせる条件となる
# 新しい発話量。頻繁に走らせるものではない——速い抽出が表面を拾い、
# こちらは数分に一度、議論の底の論点を掘る。
INSIGHT_INTERVAL_SEC = 120.0
INSIGHT_MIN_CHARS = 300
# 深い抽出が「議論のまとめ図（Mermaid）」を提案してよい最短間隔。
# 図は要点よりも主張が強い表示なので、論点の抽出よりさらに絞る。
INSIGHT_DIAGRAM_INTERVAL_SEC = 300.0

Broadcast = Callable[[dict[str, Any]], Awaitable[None]]


# 作図モデル（draw_graphic）が返した SVG に許さないもの。ブラウザ側は
# <img> の data URI で描くのでスクリプトはそもそも実行されないが、
# 「安全は二重に」の原則で、サーバ側でも表示前に落とす。foreignObject は
# HTML の埋め込み口、外部参照（http/https の href・url()）は情報の持ち出し口。
_SVG_FORBIDDEN = re.compile(
    r"<\s*script|<\s*foreignObject|javascript:|\son[a-z]+\s*=|"
    r"(?:href|xlink:href)\s*=\s*[\"'](?!#|data:image/)[^\"']*[\"']|"
    r"url\s*\(\s*[\"']?\s*(?:https?:|//)",
    re.IGNORECASE,
)


def svg_is_safe(svg: str) -> bool:
    """draw_graphic の SVG を表示してよいかの決定的な検査。

    <svg> で始まる単一のルート・スクリプト無し・外部参照無しだけを通す。
    通らない図は**表示しない**（場所を外した図と同じで、危険な図は
    無いより悪い）。判定は正規表現の否定リストで、SVG の完全な構文検査は
    しない（描けるかどうかはブラウザが決める。ここは安全だけを見る）。
    """
    text = (svg or "").strip()
    if not text.startswith("<svg") or not text.endswith("</svg>"):
        return False
    return _SVG_FORBIDDEN.search(text) is None


class ThoughtspaceEngine:
    """発話イベントを受け、デバウンスして抽出し、グラフ差分を配信する。"""

    def __init__(
        self,
        graph: Thoughtspace,
        extractor: ConceptExtractor,
        broadcast: Broadcast,
        verbose: bool = False,
        on_extraction: Callable[[], Awaitable[None]] | None = None,
        on_topic: Callable[[str, list[str]], None] | None = None,
        logger: Any = None,
        insight_extractor: Any = None,
        on_note: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._graph = graph
        self._extractor = extractor
        # 深い抽出（遅い上位モデルの第2層。無ければこの層ごと無効）。
        self._insight = insight_extractor
        self._insight_task: asyncio.Task[None] | None = None
        self._insight_at = time.monotonic()   # 起動直後には走らせない
        self._insight_chars = 0               # 前回の深い抽出からの新しい発話量
        self._insight_seq = 0
        self._diagram_at = time.monotonic()   # まとめ図も起動直後には出さない
        # 深い抽出の成果（まとめ図など）を音声エージェントの会話へ差し込む口
        # （本番では ExpertBridge._inject。読み上げ禁止の地の文になる）。
        self._on_note = on_note
        self._broadcast = broadcast
        self._verbose = verbose
        # 抽出のたびに呼ばれる。音声エージェントの instructions に
        # 「いま画面に出ている要点」を反映させるための口。
        self._on_extraction = on_extraction
        # 抽出のたびに「いまの話題」を渡す。関連研究の自動検索の起点。
        self._on_topic = on_topic
        # 出来事ログ（EventLog）。無ければ黙る。
        self._logger = logger

        self._history: deque[tuple[str, str]] = deque(maxlen=HISTORY_SIZE)
        # 抽出に渡す文脈は直近だけで足りるが、保存するのは会話全体なので別に持つ。
        self.transcript: list[tuple[str, str]] = []
        # AI が show_diagram で描いた説明図（{title, mermaid}）。
        # セッション保存時に summary.md へ図として書き出す。
        self.diagrams: list[dict[str, str]] = []
        # AI が show_table で作った説明の表（{title, columns, rows}）。同上。
        self.tables: list[dict[str, Any]] = []
        # 裏の作図役（draw_graphic）が描いた SVG の図（{title, svg}）。
        # セッション保存時に summary.md の media/ へ書き出す。
        self.graphics: list[dict[str, str]] = []
        self._partial: dict[str, str] = {"user": "", "assistant": ""}
        # 発話ごとに、すでに光らせた概念。発話が確定したらクリアする。
        self._mentioned: dict[str, set[str]] = {"user": set(), "assistant": set()}
        # 同じく、すでに光らせた参照カード（題名が口に出たとき）。
        self._mentioned_refs: dict[str, set[str]] = {"user": set(), "assistant": set()}
        # 要点の照合で、どこまで読んだか（話者ごとの文字数）。
        self._point_scanned: dict[str, int] = {"user": 0, "assistant": 0}
        # いま光らせている要点（何件目・誰の発話か）。「次に」の起点にも使う。
        self._point_index: int | None = None
        self._point_role = "assistant"
        self._point_texts: list[str] = []
        # 抽出が追いついていないために光らせられなかった合図 (role, index, 時刻)。
        self._pending_cue: tuple[str, int, float] | None = None
        # show_key_points で宣言された並びを守る期限。
        self._points_hold_until = 0.0
        # 直近に喋っていたのは誰か。抽出結果の帰属先に使う。
        self._last_role = "user"
        self._pending_chars = 0
        self._last_text_at = 0.0
        self._last_extract_at = 0.0
        self._force = False
        self._inflight: asyncio.Task[None] | None = None
        # 直近にログへ書いた要点の並び（同じ並びを繰り返し書かない）。
        self._logged_points: list[str] = []
        # ユーザーの注視（いま/つい先ほどまで指しているもの）の読み取り口。
        # 本番では SessionControl.current_gaze を結ぶ（setup 側）。
        # 指示語（「これ」「それ」）による参照の記録に使う。
        self.gaze_provider: Any = None

    @property
    def extracting(self) -> bool:
        """概念抽出がいま走っているか。Orbital2 の LED（緑=思考）が読む。"""
        return self._inflight is not None and not self._inflight.done()

    @property
    def thinking(self) -> bool:
        """速い抽出か深い抽出のどちらかが走っているか（LED の緑=思考）。"""
        if self.extracting:
            return True
        return self._insight_task is not None and not self._insight_task.done()

    # ------------------------------------------------------------------
    async def run(self, utterances: asyncio.Queue[dict[str, Any]], stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                event = await asyncio.wait_for(utterances.get(), timeout=TICK_SEC)
            except asyncio.TimeoutError:
                event = None

            if event is not None:
                signals = self._ingest(event)
                # 発話が確定したら、画面左の記録に積む。
                if event.get("final") and (event.get("text") or "").strip():
                    role = event.get("role", "user")
                    # 深い抽出の「新しい発話が溜まったか」の物差し。
                    self._insight_chars += len(event["text"])
                    # コンソールにはライブ表示が別にあるので、ログはファイルだけ。
                    self._log(
                        "発話",
                        f"{'あなた' if role == 'user' else 'AI'}: {event['text'].strip()}",
                        echo=False,
                    )
                    # 指示語による参照・ピンへの言及を記録する（評価実験の
                    # 分析用だが、実験モードに限らず常に残す）。
                    if role == "user":
                        self._log_deixis(event["text"])
                    else:
                        self._log_pin_reference(event["text"])
                    await self._safe_broadcast(
                        {
                            "type": "utterance",
                            "role": role,
                            "text": event["text"].strip(),
                        }
                    )
                # 抽出を待たずに、いま触れられた概念・要点をその場で光らせる。
                for signal in signals:
                    await self._safe_broadcast(signal)

            if self._should_extract():
                self._inflight = asyncio.create_task(self._extract_once())

            if self._should_extract_insights():
                self._insight_task = asyncio.create_task(self._extract_insights())

        if self._inflight is not None and not self._inflight.done():
            self._inflight.cancel()
        if self._insight_task is not None and not self._insight_task.done():
            self._insight_task.cancel()

    def initial_messages(self) -> list[dict[str, Any]]:
        """途中から開いたブラウザにも、これまでの発話を見せる。"""
        return [
            {"type": "utterance", "role": role, "text": text}
            for role, text in self._history
        ]

    # ------------------------------------------------------------------
    def _ingest(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """発話イベントを取り込み、その場で画面に返せる通知をまとめて返す。"""
        role = event.get("role", "user")
        text = (event.get("text") or "").strip()
        if not text:
            return []

        if event.get("final"):
            # 確定テキストは delta の積み上げより信頼できるので、そちらで置き換える。
            grew = max(0, len(text) - len(self._partial.get(role, "")))
            self._partial[role] = ""
            self._history.append((role, text))
            self.transcript.append((role, text, time.strftime("%H:%M:%S")))
            self._pending_chars += grew
            if role == "user":
                # ユーザーの発話が切れた瞬間は、地図を更新する自然な間。
                self._force = True
        else:
            previous = self._partial.get(role, "")
            self._partial[role] = text
            self._pending_chars += max(0, len(text) - len(previous))

        self._last_text_at = time.monotonic()
        self._last_role = role

        signals: list[dict[str, Any]] = []
        # 進行中の発話。左のリストは確定した吹き出ししか積まないので、
        # 長い発言の間ずっと沈黙してしまう（「更新されなくなる」と報告された）。
        # 育っていく吹き出しとして見せるための材料。
        if not event.get("final"):
            signals.append({"type": "utterance_partial", "role": role, "text": text})
        mention = self._detect_mentions(role, text)
        if mention is not None:
            signals.append(mention)
        flash = self._detect_reference_mentions(role, text)
        if flash is not None:
            signals.append(flash)
        point = self._detect_key_point(role, text)
        if point is not None:
            signals.append(point)
        # AI の発話は字幕としても流す。書き起こしは SpeechPacer が再生位置に
        # 合わせて配っているので、この text は「いま耳に届いているところ」まで。
        # ミュート中でも同じテンポで届くため、音の代わりに読める。
        if role == "assistant":
            signals.append({"type": "caption", "text": text, "final": bool(event.get("final"))})

        if event.get("final"):
            # 発話が終わったら記録を捨て、次の発話では同じ概念でも光り直す。
            self._mentioned[role].clear()
            self._mentioned_refs[role].clear()
            self._point_scanned[role] = 0

        return signals

    def _detect_mentions(self, role: str, text: str) -> dict[str, Any] | None:
        """この発話で新しく触れられた概念だけを拾う。

        同じ発話の中で毎回すべての一致を送ると、delta のたびに同じ通知が
        流れ続けてしまう。すでに送った分は覚えておき、差分だけを配る。
        """
        seen = self._mentioned.setdefault(role, set())
        fresh = [nid for nid in self._graph.find_mentions(text) if nid not in seen]
        if not fresh:
            return None
        seen.update(fresh)
        # 口に出された頻度をノードの目立ち方に効かせる（差分だけなので、
        # 同じ発話の中で同じ概念が何度も温まることはない）。
        self._graph.add_heat(fresh, HEAT_MENTION)
        return {"type": "mention", "role": role, "ids": fresh}

    def _detect_reference_mentions(self, role: str, text: str) -> dict[str, Any] | None:
        """参照事例の題名が口に出た瞬間に、右の棚の該当カードを光らせる。

        AI には「代名詞だけで指さず名前を言う」規則を課してある（GAZE_GUIDANCE）。
        名前を言えばカードが光る、という対応をユーザーの目に見えるようにする。
        概念の言及と同じく、同じ発話内で送った分は差分管理する。
        """
        seen = self._mentioned_refs.setdefault(role, set())
        fresh = [rid for rid in self._graph.find_reference_mentions(text) if rid not in seen]
        if not fresh:
            return None
        seen.update(fresh)
        return {"type": "reference_highlight", "ids": fresh}

    def _detect_key_point(self, role: str, text: str) -> dict[str, Any] | None:
        """いま喋っている箇所が、2列目の箇条書きのどれに当たるかを返す。

        「ひとつめの課題は」と言った瞬間に1件目を光らせるのが目的なので、
        見るのは**いま届いたばかりの部分**だけ。発話の先頭から毎回照合すると、
        3件目を喋っていても冒頭の「ひとつめ」が当たり続けてしまう。
        """
        scanned = self._point_scanned.get(role, 0)
        if len(text) < scanned:
            # 確定テキストへの置き換えなどで短くなった。読み直す。
            scanned = 0
        window = text[max(0, scanned - POINT_WINDOW_CHARS):]
        self._point_scanned[role] = len(text)

        ordinal = self._graph.find_ordinal(window, current=self._point_index)
        if ordinal is not None:
            # 列挙が始まった（進んだ）。ここは地図と要点を追いつかせる自然な瞬間。
            # 列挙の直前まで出ていた要点は、たいてい前の話題のものなので、
            # 急いで入れ替えないと、古い項目を光らせることになる。
            self._force = True
        elif self._graph.has_count_cue(window):
            # 「〜は3つあります」。番号よりさらに早い、列挙の最初の合図。
            # 話者が show_key_points を呼んでいれば既に並んでいるが、
            # 呼び損ねたときはここで抽出を急がせ、件数が口に出た直後に
            # 箇条書きが追いつくようにする。
            self._force = True

        index = self._graph.find_key_point(window, current=self._point_index)
        if index is None:
            # 合図はあったが、その項目がまだ画面に出ていない場合。抽出は数秒
            # 遅れるので、「ふたつめは」と言った時点では1件目までしか無いことが
            # ある。覚えておいて、要点が追いついたところで光らせる。
            if ordinal is not None:
                self._pending_cue = (role, ordinal, time.monotonic())
            return None

        self._pending_cue = None
        # 番号や項目の言葉が出た＝この並びをまだ喋っている。保護の期限を延ばす
        # （90秒固定だと、1項目に数十秒かける長い列挙の途中で期限が切れ、
        # 抽出が別の文言に置き換えて光る場所がずれる）。
        if self._graph.keep_key_points:
            self._points_hold_until = time.monotonic() + KEY_POINTS_HOLD_SEC
        if index == self._point_index and role == self._point_role:
            return None
        self._point_index, self._point_role = index, role
        return {"type": "key_point", "role": role, "index": index}

    def _recent_speech_tail(self, limit: int = 120) -> str:
        """いま喋っている（直近に喋った）内容の末尾。

        箇条書きが入れ替わった直後に「いまの発話に合う項目」を探すための
        照合材料。進行中の発話（partial）があればその末尾、無ければ
        直近に確定した同じ話者の発話を使う。
        """
        role = self._last_role
        text = self._partial.get(role, "").strip()
        if not text:
            for spoken_role, spoken in reversed(self._history):
                if spoken_role == role:
                    text = spoken
                    break
        return text[-limit:]

    def _flush_pending_cue(self) -> dict[str, Any] | None:
        """要点が追いついたら、待たせておいた合図をいま光らせる。"""
        if self._pending_cue is None:
            return None
        role, index, at = self._pending_cue
        if time.monotonic() - at > CUE_GRACE_SEC:
            self._pending_cue = None      # 古すぎる。もう話は先へ行っている
            return None
        if index >= len(self._graph.key_points):
            return None                    # まだ届いていない。次の抽出を待つ
        self._pending_cue = None
        self._point_index, self._point_role = index, role
        # 番号が言われた＝この並びをまだ喋っている。保護の期限を延ばす。
        # 90秒固定だと、1項目に数十秒かける長い列挙の途中で期限が切れ、
        # 抽出が別の文言に置き換えて光る場所がずれる（「合致しない」の一因）。
        if self._graph.keep_key_points:
            self._points_hold_until = time.monotonic() + KEY_POINTS_HOLD_SEC
        return {"type": "key_point", "role": role, "index": index}

    async def present_key_points(self, title: str, points: list[Any]) -> str:
        """話者（AI）が、これから列挙する項目を**話す前に**画面へ出す。

        抽出由来の要点は「話した内容」から作られるため、必ず発話に遅れる。
        列挙はその典型で、「3つあります」と言った時点では画面に何も無く、
        3つめを言い終わった頃にようやく揃っていた（実際にずれが報告された）。
        話者自身に宣言させれば、スライドを先に出す発表者と同じ構図になる。

        宣言された並びはしばらく抽出から保護する。守らないと、数秒後の抽出が
        別の文言で置き換えて、点灯位置がずれる。
        """
        texts = self._graph.set_key_points(points, title)
        self._log("要点", f"宣言「{title}」: " + " / ".join(texts))
        self._logged_points = list(texts)   # 直後の抽出ログで同じ並びを繰り返さない
        self._graph.keep_key_points = True
        self._points_hold_until = time.monotonic() + KEY_POINTS_HOLD_SEC
        self._point_texts = texts
        self._point_index = None
        self._pending_cue = None
        await self._safe_broadcast(
            {
                "type": "key_points",
                "key_points": texts,
                # 見出しは宣言された title（箇条書き全体を表す言葉）。
                # 地図の話題（main_topic）はもう乗っ取らない。
                "title": self._graph.key_points_title,
                "main_topic": self._graph.main_topic,
            }
        )
        count = len(texts)
        return (
            f"{count}項目を画面の箇条書きに出しました。"
            "このあと「ひとつめは」「ふたつめは」と番号を言いながら、"
            "画面の並びの順で説明してください。番号を言うとその項目が光ります。"
        )

    async def present_diagram(self, title: str, mermaid: str) -> str:
        """話者（AI）が、説明のための図（Mermaid）を画面に出す。

        論文の図や動画（外部からの情報）と同じ右側の窓を使うが、こちらは
        AI 自身が説明のために描く図。present_key_points と同じ
        「スライドを先に出してから話す」構図で、表示は即座なので待ってよい。
        描画はブラウザ側（vendor の mermaid.js）。壊れた記法は画面側で
        黙って捨てられるため、ラベルの指示はツール定義側に置いてある。
        """
        source = (mermaid or "").strip()
        if not source:
            return "図が空です。mermaid に図の本文を入れて呼び直してください。"
        self.diagrams.append({"title": (title or "").strip(), "mermaid": source})
        self._log("図解", f"表示「{(title or '').strip() or '無題'}」")
        await self._safe_broadcast(
            {
                "type": "show_diagram",
                "title": (title or "").strip(),
                "mermaid": source,
            }
        )
        return (
            "図を画面の右側に出しました。図に描いてあることを逐一読み上げず、"
            "要点だけ話してください。図の箱や矢印を指すときは、その名前を"
            "口に出してください。"
        )

    async def present_table(
        self, title: str, columns: list[Any], rows: list[Any]
    ) -> str:
        """話者（AI）が、説明のための表を画面に出す（present_diagram と同じ構図）。

        セルは短い語句を前提とし、行の長さは列数に揃える（足りなければ空欄、
        余れば切り捨て）。空の表は断って、何も出さない。
        """
        heads = [str(c).strip() for c in (columns or []) if str(c).strip()]
        body: list[list[str]] = []
        for row in rows or []:
            cells = [str(c).strip() for c in (row or [])]
            if any(cells) and heads:
                body.append((cells + [""] * len(heads))[: len(heads)])
        if not heads or not body:
            return "表が空です。columns と rows を入れて呼び直してください。"
        table = {"title": (title or "").strip(), "columns": heads, "rows": body}
        self.tables.append(table)
        self._log("表", f"表示「{table['title'] or '無題'}」（{len(body)}行）")
        await self._safe_broadcast({"type": "show_table", **table})
        # 表の題と1列目を、地図にも**同じ名前の箱＋項目ラベル**として立てる
        # （「表として表示する場合でも箱とラベルとして表示」という指定。
        # 表は右の窓に出て消えるが、地図に立てば議論の足場として残る）。
        if table["title"]:
            group_patch = self._graph.add_group(
                table["title"], [row[0] for row in body if row and row[0]]
            )
            if group_patch:
                group_patch["stats"] = self._graph.stats()
                await self._safe_broadcast(group_patch)
                if self._on_extraction is not None:
                    try:
                        await self._on_extraction()
                    except Exception:
                        pass
        return (
            "表を画面の右側に出しました。表の中身を逐一読み上げず、"
            "要点だけ話してください。行や列を指すときは、その名前を"
            "口に出してください。"
        )

    async def present_graphic(self, title: str, svg: str) -> bool:
        """裏の作図役（draw_graphic）が描いた SVG を画面に出す。

        present_diagram と同じ右の窓へ流すが、こちらは**裏のモデルが数十秒
        かけて描いた**もの（呼び元は GraphicArtist の完了経路）。表示の前に
        svg_is_safe で検査し、通らなければ**出さずに False を返す**（壊れた・
        危険な図を出すより無い方がよい。ブラウザ側も <img> の data URI で
        描くのでスクリプトは二重に無効だが、サーバ側の検査を省かない）。
        """
        source = (svg or "").strip()
        if not source or not svg_is_safe(source):
            return False
        self.graphics.append({"title": (title or "").strip(), "svg": source})
        self._log("図解", f"SVG 表示「{(title or '').strip() or '無題'}」")
        await self._safe_broadcast(
            {
                "type": "show_svg",
                "title": (title or "").strip(),
                "svg": source,
            }
        )
        return True

    async def close_display(self) -> str:
        """右の窓（動画・図・ページ・図解・表）を閉じる。

        「ビデオを消して」への応答。ブラウザ側は hideFigure() に合流するので、
        動画なら iframe の src が空になって音も止まり、set_viewing(null) が
        飛んで instructions からも「開いているもの」が消える。
        """
        self._log("表示", "閉じる（AI の close_display。下のドックへ）")
        # stow: ブラウザは捨てずに下のドックへしまう（チップ・reopen_display で戻せる）。
        await self._safe_broadcast({"type": "close_display", "stow": True, "how": "ai"})
        return (
            "画面の表示を閉じました。動画なら再生も止まっています。表示は画面下の"
            "ドックに残り、頼まれれば reopen_display で戻せます。"
            "「閉じました」の一言で十分です。閉じ方の仕組みには触れないでください。"
        )

    async def reopen_display(self, title: str, docked: list[dict[str, str]]) -> str:
        """ドックにしまった表示を右の窓へ戻す（AI の reopen_display）。

        照合はブラウザ側（題の双方向包含。1つしか無ければそれ）。ここでは
        黒板の写し（docked）で当たりそうか確かめ、外れていれば一覧を返して
        言い直させる（find の None 意味論。別の図を出すより無いと言う方がよい）。
        """
        want = (title or "").strip()
        titles = [str(d.get("title") or "") for d in docked]
        if not docked:
            self._log("表示", f"reopen_display「{want}」: ドックは空")
            return (
                "ドックには何もしまわれていません。戻せる表示はありません。"
                "必要なら show_diagram / show_table / show_figure で出し直してください。"
            )
        norm = lambda x: "".join(x.split()).casefold()  # noqa: E731
        hit = (
            next((t for t in titles if norm(t) == norm(want)), None)
            or next((t for t in titles if want and (norm(want) in norm(t) or norm(t) in norm(want))), None)
            or (titles[0] if len(titles) == 1 else None)
        )
        if hit is None:
            listed = "、".join(f"「{t}」" for t in titles[:8])
            self._log("表示", f"reopen_display「{want}」: 該当なし")
            return (
                f"「{want}」はドックにありません。ドックにあるのは {listed} です。"
                "どれかの題で呼び直してください。"
            )
        self._log("表示", f"ドックから戻す「{hit}」（AI の reopen_display）")
        await self._safe_broadcast({"type": "reopen_display", "title": hit})
        return (
            f"「{hit}」を右の窓に戻しました。「戻しました」の一言で十分です。"
            "仕組みには触れないでください。"
        )

    def _should_extract(self) -> bool:
        if self._inflight is not None and not self._inflight.done():
            return False
        if self._pending_chars <= 0:
            return False

        now = time.monotonic()
        if now - self._last_extract_at < MIN_INTERVAL_SEC:
            return False
        if self._force:
            return True
        if self._pending_chars >= TRIGGER_CHARS:
            return True
        return now - self._last_text_at >= TRIGGER_IDLE_SEC

    def _should_extract_insights(self) -> bool:
        """深い抽出（遅い第2層）を走らせるか。

        速い抽出と違い、数分に一度・十分に新しい発話が溜まったときだけ。
        同時実行は1本（前回がまだ考えているなら待つ）。
        """
        if self._insight is None:
            return False
        if self._insight_task is not None and not self._insight_task.done():
            return False
        if self._insight_chars < INSIGHT_MIN_CHARS:
            return False
        return time.monotonic() - self._insight_at >= INSIGHT_INTERVAL_SEC

    async def _extract_insights(self) -> None:
        self._insight_at = time.monotonic()
        self._insight_chars = 0
        self._insight_seq += 1
        task_id = f"insight{self._insight_seq}"
        model = getattr(self._insight, "_model", "")
        # 左下の裏方モニター（task_message と同じ形。循環 import を避けて手組み）
        await self._safe_broadcast({
            "type": "task", "id": task_id, "state": "start",
            "label": "深い論点の抽出", "detail": "", "model": model,
        })
        allow_diagram = (
            time.monotonic() - self._diagram_at >= INSIGHT_DIAGRAM_INTERVAL_SEC
        )
        data = None
        try:
            data = await self._insight.extract(
                self._transcript(),
                self._graph.known_labels(),
                self._graph.summary_lines[-12:],
                allow_diagram=allow_diagram,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[thoughtspace] insight failed: {exc}", file=sys.stderr)
        finally:
            insights = (data or {}).get("insights") or []
            await self._safe_broadcast({
                "type": "task", "id": task_id,
                "state": "done" if data is not None else "fail",
                "label": "深い論点の抽出",
                "detail": f"{len(insights)}件" if data is not None else "",
                "model": model,
            })

        if not data:
            return

        if insights or (data.get("relationships") or []):
            patch = self._graph.apply_insights(data)
            patch["stats"] = self._graph.stats()
            await self._safe_broadcast(patch)
            labels = "、".join(
                str(i.get("label", "")) for i in insights if isinstance(i, dict)
            )
            if labels:
                self._log("深い抽出", f"論点を掘り出した: {labels}")
            # 地図が変わったので、音声エージェントの instructions も更新する。
            if self._on_extraction is not None:
                try:
                    await self._on_extraction()
                except Exception:
                    pass
        else:
            self._log("深い抽出", "新しい論点なし")

        # 議論のまとめ図（Mermaid）。観察役が「一段落した」と判断したときだけ
        # 返してくる。表示して、AI に「こう整理してみました」と紹介させる。
        diagram = data.get("diagram") if isinstance(data.get("diagram"), dict) else {}
        title = str(diagram.get("title") or "").strip()
        mermaid = str(diagram.get("mermaid") or "").strip()
        if allow_diagram and mermaid:
            self._diagram_at = time.monotonic()
            await self.present_diagram(title, mermaid)
            if self._on_note is not None:
                try:
                    await self._on_note(
                        f"裏の観察役がここまでの議論のまとめ図「{title or '無題'}」を"
                        "作り、画面の右側に表示しました。"
                        "「ここで、議論をこう整理してみました」のように**自分の提案として"
                        "一言で紹介**し、図の構造の要点（2〜3点）だけ話してください。"
                        "図の中身を逐一読み上げない。直前の話の再説明から入らない。"
                        "いまの話の流れを遮るタイミングなら、区切りが来てから触れてください。"
                    )
                except Exception:
                    pass

    # 指示語とみなす語（長い語から先に照合する）。「これから」等の文脈語も
    # 引っかかるが、指し先（注視）が生きているときしか記録しないので、
    # 「ホバーしながらの指示語」の近似としては十分（分析側は語も見られる）。
    _DEIXIS = ("さっきの", "いまの", "これ", "それ", "あれ", "この", "その", "ここ")

    def _log_deixis(self, text: str) -> None:
        """ユーザーが注視（ホバー・選択）中に指示語でアイテムを参照した記録。

        「これ」「それ」と言った時点の指し先（GAZE_MEMORY_SEC の余韻込み）を
        アイテム名として残す。指し先が無いときの指示語は記録しない
        （何も指していない「これから」等まで拾うとノイズになる）。"""
        if self.gaze_provider is None:
            return
        word = next((w for w in self._DEIXIS if w in text), None)
        if word is None:
            return
        try:
            target = self.gaze_provider()
        except Exception:
            return
        if not isinstance(target, dict):
            return
        label = str(target.get("label") or "").strip()
        if label:
            self._log("指示語", f"あなた「{word}」→ 指し先「{label}」")

    def _log_pin_reference(self, text: str) -> None:
        """AI が「あなたがピンした◯◯」のようにピンに言及した記録。"""
        if "ピン" not in text and "pin" not in text.lower():
            return
        pinned = [
            node.label for node in self._graph.nodes.values() if node.pinned
        ] + list(getattr(self._graph, "pinned_points", []))
        matched = [p for p in pinned if p and p in text]
        if matched:
            self._log(
                "参照言及",
                "AI がピンに言及: " + "、".join(f"「{p}」" for p in matched),
            )
        else:
            self._log("参照言及", f"AI がピンに言及: {text.strip()[:60]}")

    def _transcript(self) -> str:
        lines = [f"{self._speaker(role)}: {text}" for role, text in self._history]
        for role in ("user", "assistant"):
            partial = self._partial.get(role, "").strip()
            if partial:
                lines.append(f"{self._speaker(role)}: {partial}…（発話中）")
        return "\n".join(lines)

    @staticmethod
    def _speaker(role: str) -> str:
        return "ユーザー" if role == "user" else "アシスタント"

    # ------------------------------------------------------------------
    async def _extract_once(self) -> None:
        # 宣言された要点の保護期間が切れていれば、抽出に主導権を返す。
        if self._graph.keep_key_points and time.monotonic() >= self._points_hold_until:
            self._graph.keep_key_points = False
        transcript = self._transcript()
        # 抽出には数秒かかる。その間に相手が喋り始めるので、帰属は「いま喋っている人」
        # ではなく「この抽出の対象を喋っていた人」で決める必要がある。
        speaker = self._last_role
        self._pending_chars = 0
        self._force = False
        self._last_extract_at = time.monotonic()
        if not transcript:
            return

        # model は画面左下の裏方モニター用（どのモデルが・いつ・何のために）。
        await self._safe_broadcast({
            "type": "status", "extracting": True,
            "model": getattr(self._extractor, "_model", ""),
        })
        started = time.monotonic()
        # これまでの要約の末尾も渡す。「既に書いた展開を繰り返さない」の判断材料。
        data = await self._extractor.extract(
            transcript,
            self._graph.known_labels(),
            self._graph.summary_lines[-12:],
        )
        elapsed = time.monotonic() - started

        if data is None:
            await self._safe_broadcast({"type": "status", "extracting": False})
            return

        # 新しく生まれたラベル・カードは時刻付きで記録する（評価実験の
        # 分析用だが、実験モードに限らず常に残す）。
        before_nodes = set(self._graph.nodes)
        before_refs = set(self._graph.references)
        # 自動ピン（emphasized）はユーザーの発話が根拠のときだけ。直近の
        # ユーザー発話に強調の合図が無ければ、提案ごと捨てる（AI が自分の
        # 発話から「重要」を拾ってピンしてしまう、と実際に報告された）。
        if data.get("emphasized"):
            recent_user = " ".join(
                t for r, t in list(self._history)[-8:] if r == "user"
            )
            if not any(cue in recent_user for cue in EMPHASIS_CUES):
                data["emphasized"] = []
        patch = self._graph.apply_extraction(data)
        patch["elapsed_ms"] = int(elapsed * 1000)
        patch["stats"] = self._graph.stats()
        new_labels = [
            self._graph.nodes[nid].label
            for nid in self._graph.nodes if nid not in before_nodes
        ]
        if new_labels:
            self._log("ノード", "生成: " + "、".join(new_labels))
        new_refs = [
            ref.title
            for key, ref in self._graph.references.items() if key not in before_refs
        ]
        if new_refs:
            self._log("参照事例", "カード生成: " + "、".join(new_refs))
        for line in patch.get("summary_append") or []:
            self._log("要約", line)
        emphasized = [str(x) for x in (data.get("emphasized") or []) if str(x).strip()]
        if emphasized:
            self._log("強調", "ユーザーが重要と明言（強調表示・ピンはしない）: " + "、".join(emphasized))
        points = self._graph.key_point_texts()
        if points != self._logged_points:
            self._logged_points = list(points)
            if points:
                self._log("要点", "更新: " + " / ".join(points))
        await self._safe_broadcast(patch)

        # いまの話題を知らせる。右の棚に並べる関連研究を裏で探すのに使う。
        #
        # 「変わった瞬間だけ」ではなく毎回渡す。会話の立ち上がりでは話題が
        # 数十秒のあいだ揺れるので、変化の瞬間だけを見ると、間隔制限に
        # ぶつかった話題が二度と検索されないまま落ち着いてしまう。
        # 重複と間隔の判断は受け手（SearchBridge）が持つ。
        # 呼び先は待たない約束（重い処理は create_task で逃がす）。
        topic = patch.get("main_topic") or ""
        if topic and self._on_topic is not None:
            try:
                self._on_topic(topic, self._graph.known_labels(limit=6))
            except Exception as exc:  # 検索の都合で会話を落とさない
                if self._verbose:
                    print(f"[thoughtspace] topic hook failed: {exc}", file=sys.stderr)

        changed = patch["key_points"] != self._point_texts
        previous_texts = self._point_texts
        if changed:
            self._point_texts = list(patch["key_points"])

        # 「ふたつめは」と言われた時点では無かった項目が、いま届いたかもしれない。
        # 件数が変わらなかった抽出でも確かめる（文言だけ整うこともある）。
        signal = self._flush_pending_cue()
        if signal is None and changed:
            # 画面側は箇条書きを作り直した時点で消灯している。点け直すか決める。
            #
            # **番号ではなく中身で追いかける。** 抽出が並びを入れ替えた後は、
            # 同じ番号が別の項目を指しうる。古い番号を点け直すと、話している
            # 内容と光る場所がずれる（実際にずれが報告された）。
            #   1. 宣言された列挙（keep_key_points）は並びが固定なので番号のまま
            #   2. いま光っていた項目と同じ文言が新しい並びにあれば、そこへ移す
            #   3. どちらも無ければ、**いま喋っている内容**（直近の発話の末尾）を
            #      要点と照合して、合致した項目を光らせる
            new_index = None
            if self._graph.keep_key_points and self._point_index is not None:
                if self._point_index < len(self._point_texts):
                    new_index = self._point_index
            else:
                lit_text = (
                    previous_texts[self._point_index]
                    if self._point_index is not None
                    and self._point_index < len(previous_texts)
                    else None
                )
                if lit_text in self._point_texts:
                    new_index = self._point_texts.index(lit_text)
                else:
                    new_index = self._graph.find_key_point(
                        self._recent_speech_tail(), current=None
                    )
            if new_index is not None:
                if self._point_index is None:
                    self._point_role = self._last_role   # 新規の点灯はいまの話者
                self._point_index = new_index
                signal = {
                    "type": "key_point",
                    "role": self._point_role,
                    "index": new_index,
                }
            else:
                self._point_index = None       # いまの話に合う項目が無い。消えたまま
        if signal is not None:
            await self._safe_broadcast(signal)

        # 音声エージェントにも「いま画面に何が出ているか」を渡し直す。
        # 要点だけでなく、話題・地図のノード・参照事例の変化も instructions に
        # 映る必要がある（画面と AI の認識に齟齬を作らない）。**毎抽出後に**呼ぶ。
        # 文面が前回と同じなら push 側が送らないので、洪水にはならない。
        if self._on_extraction is not None:
            try:
                await self._on_extraction()
            except Exception as exc:  # instructions の更新で会話を落とさない
                if self._verbose:
                    print(f"[thoughtspace] instructions update failed: {exc}", file=sys.stderr)

        # 抽出が捉えた焦点を、直前に喋っていた人に帰属させて光らせる。
        #
        # 即時照合だけだと、すでに地図にある概念を言い直したときしか点かない。
        # 新しい話題を持ち出した場合こそ「AI はいまの話をこう受け取った」を
        # 見せたいので、抽出が終わった時点でその理解を話者に紐づけて返す。
        if patch["focus"]:
            await self._safe_broadcast(
                {"type": "mention", "role": speaker, "ids": patch["focus"]}
            )

        await self._safe_broadcast({"type": "status", "extracting": False})

        if self._verbose:
            print(
                f"[thoughtspace] rev={patch['rev']} "
                f"+{len(patch['nodes_upsert'])}/-{len(patch['nodes_remove'])} nodes "
                f"in {elapsed:.1f}s",
                file=sys.stderr,
            )

    def _log(self, tag: str, text: str, echo: bool = True) -> None:
        if self._logger is not None:
            self._logger.log(tag, text, echo=echo)

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception as exc:  # 配信の失敗で会話を落とさない
            if self._verbose:
                print(f"[thoughtspace] broadcast failed: {exc}", file=sys.stderr)
