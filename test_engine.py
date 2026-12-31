#!/usr/bin/env python3
"""発話と画面の対応（時間の側）の検証。API もマイクも使わない。

    python3 test_engine.py

test_graph.py が「何を同じものとみなすか」を見るのに対し、こちらは
**いつ画面へ届くか**を見る。壊れると次のように現れる。

- 要点の箇条書きが、喋っている項目と違うところで光る
- 抽出が追いつく前の合図（「ふたつめは」）が黙って捨てられる
- AI の声より画面が先へ進む（長い応答では30秒以上ずれる）
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

import noemia as rt
from thoughtspace.engine import ThoughtspaceEngine
from thoughtspace.graph import Thoughtspace

FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    status = "ok  " if condition else "FAIL"
    print(f"  [{status}] {message}")
    if not condition:
        FAILURES.append(message)


def points(*items) -> dict:
    """(text, terms) の並びから抽出結果を作る。"""
    return {"key_points": [{"text": t, "terms": list(ts)} for t, ts in items]}


class FakeExtractor:
    """用意しておいた抽出結果を順に返す。API を呼ばない。"""

    def __init__(self, results):
        self._results = list(results)

    async def extract(self, transcript, known, summary_lines=None):
        await asyncio.sleep(0)
        return self._results.pop(0) if self._results else {"key_points": []}


class FakePlayer:
    """再生位置を手で進められる AudioPlayer の代わり。"""

    def __init__(self):
        self.written = 0.0
        self.played = 0.0
        self.paused = False

    def written_seconds(self) -> float:
        return self.written

    def played_seconds(self) -> float:
        return self.played

    def speaking(self) -> bool:
        return not self.paused and self.written > self.played


def speak(engine: ThoughtspaceEngine, text: str, role: str = "assistant") -> list[dict]:
    """1文字ずつ delta を流し、配信された通知を集める。"""
    collected, buffer = [], ""
    for char in text:
        buffer += char
        collected += engine._ingest({"role": role, "text": buffer, "final": False})
    return collected


# ----------------------------------------------------------------------
print("列挙に合わせた要点の点灯")

graph = Thoughtspace()
graph.apply_extraction(
    points(
        ("応答の遅延", ["遅延"]),
        ("情報量の制御", ["情報の量"]),
        ("評価の難しさ", ["評価"]),
    )
)
engine = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
engine._point_texts = graph.key_point_texts()

lit = [
    signal["index"]
    for signal in speak(
        engine,
        "課題は3つあります。ひとつめは応答の遅延です。ふたつめは情報の量です。"
        "みっつめは評価の難しさです。",
    )
    if signal["type"] == "key_point"
]
check(lit == [0, 1, 2], f"喋った順に 0→1→2 と光る (実際: {lit})")

engine2 = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
engine2._point_texts = graph.key_point_texts()
lit = [s["index"] for s in speak(engine2, "そこは評価が難しいところで") if s["type"] == "key_point"]
check(lit == [2], f"番号を言わなくても terms で光る (実際: {lit})")

engine3 = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
engine3._point_texts = graph.key_point_texts()
lit = [s["index"] for s in speak(engine3, "今日はいい天気ですね。") if s["type"] == "key_point"]
check(lit == [], f"関係ない発話では光らせない (実際: {lit})")

# ----------------------------------------------------------------------
print("件数の予告は列挙の最初の合図")

engine4 = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
engine4._point_texts = graph.key_point_texts()
engine4._force = False
speak(engine4, "この研究の特徴は3つあります。")
check(engine4._force, "「3つあります」で抽出を急がせる（番号より早い合図）")

engine5 = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
engine5._point_texts = graph.key_point_texts()
engine5._force = False
speak(engine5, "なるほど、面白い視点ですね。")
check(not engine5._force, "普通の発話では急がせない")


# ----------------------------------------------------------------------
print("抽出が追いつく前の合図を捨てない")


async def pending_cue() -> None:
    graph = Thoughtspace()
    graph.apply_extraction(points(("応答の遅延", ["遅延"])))
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    engine = ThoughtspaceEngine(
        graph,
        FakeExtractor(
            [
                points(("応答の遅延", ["遅延"])),                      # まだ1件
                points(("応答の遅延", ["遅延"]), ("情報の量", ["情報"])),  # 追いついた
                points(("応答の遅延", ["遅延"]), ("情報量の制御", ["情報"])),  # 文言だけ変化
            ]
        ),
        broadcast,
    )
    engine._point_texts = graph.key_point_texts()

    # 要点が1件しか無い時点で「ふたつめは」と言われる
    lit = [s for s in speak(engine, "ふたつめは情報の量です。") if s["type"] == "key_point"]
    check(lit == [], "出ていない項目は光らせない")
    check(engine._pending_cue is not None, "その合図を覚えている")
    check(engine._force, "足りない項目を埋めるため抽出を急がせる")

    await engine._extract_once()
    fired = [m["index"] for m in sent if m.get("type") == "key_point"]
    check(fired == [], f"まだ届いていなければ待ち続ける (実際: {fired})")

    await engine._extract_once()
    fired = [m["index"] for m in sent if m.get("type") == "key_point"]
    check(fired == [1], f"届いた時点で2件目が光る (実際: {fired})")

    sent.clear()
    await engine._extract_once()
    fired = [m["index"] for m in sent if m.get("type") == "key_point"]
    check(fired == [1], f"文言が整っただけなら同じ項目に残す (実際: {fired})")

    engine._pending_cue = ("assistant", 2, time.monotonic() - 60.0)
    check(engine._flush_pending_cue() is None, "古すぎる合図は捨てる")


asyncio.run(pending_cue())


# ----------------------------------------------------------------------
print("箇条書きが入れ替わっても、光はいまの発話に同期する")


async def relight_follows_content() -> None:
    """抽出が並びを入れ替えた後、古い番号を点け直すと別の項目が光る。
    番号ではなく中身（いま喋っている内容）で追いかける。"""
    graph = Thoughtspace()
    graph.apply_extraction(points(("応答の遅延", ["遅延"]), ("評価の難しさ", ["評価"])))
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    engine = ThoughtspaceEngine(
        graph,
        FakeExtractor([
            # 並びが入れ替わる（光っていた項目は位置を変えて残る）
            points(("評価の難しさ", ["評価"]), ("応答の遅延", ["遅延"])),
            # まったく別の並びに変わる（いまの発話は「情報の量」の話）
            points(("情報量の制御", ["情報の量"]), ("多言語対応", ["多言語"])),
            # いまの発話に合う項目が無い並び
            points(("関係ない話A", []), ("関係ない話B", [])),
        ]),
        broadcast,
    )
    engine._point_texts = graph.key_point_texts()

    # 「評価」を喋って index 1 が光っている
    speak(engine, "そこは評価が難しいところで")
    check(engine._point_index == 1, "前提: 2件目が光っている")

    # 入れ替え後は、同じ文言の新しい位置（index 0）へ光が移る
    await engine._extract_once()
    fired = [m["index"] for m in sent if m.get("type") == "key_point"]
    check(fired[-1] == 0 and engine._point_index == 0,
          f"光は番号ではなく中身に付いていく (実際: {fired})")

    # 全部入れ替わったら、いま喋っている内容（情報の量）に合う項目を光らせる
    sent.clear()
    speak(engine, "情報の量をどう制御するかというと")
    await engine._extract_once()
    fired = [m["index"] for m in sent if m.get("type") == "key_point"]
    check(fired and fired[-1] == 0 and engine._point_texts[0] == "情報量の制御",
          f"いまの発話に合致する項目が光る (実際: {fired})")

    # 合う項目が無ければ、無理に点けない
    sent.clear()
    await engine._extract_once()
    fired = [m for m in sent if m.get("type") == "key_point"]
    check(fired == [] and engine._point_index is None,
          "いまの話に合う項目が無ければ光らせない（ずれた光は無い方がよい）")


asyncio.run(relight_follows_content())


# ----------------------------------------------------------------------
print("話題が変わったら関連研究を裏で探す")


# テストの findings は実在しない URL なので、出典の到達検査（_openable）は
# 素通しにする。検査そのものはネットワークに依存するためここでは検査しない。
async def _openable_passthrough(self, findings):
    return findings


rt.SearchBridge._openable = _openable_passthrough


class FakeSearcher:
    """related_work だけを持つ WebSearcher の代わり。"""

    def __init__(self, findings):
        self.findings = findings
        self.calls: list[tuple[str, list[str]]] = []
        self._model = "fake-search"   # タスクのモデル表示の検査用

    async def related_work(self, topic, context, exclude=None):
        self.calls.append((topic, list(context)))
        self.excluded = list(exclude or [])
        return {"summary": "", "findings": self.findings}


async def related() -> None:
    graph = Thoughtspace()
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    searcher = FakeSearcher(
        [{"title": "Dynamicland", "kind": "事例", "note": "空間的な計算環境",
          "url": "https://dynamicland.org/"},
         {"title": "Engelbart Demo", "kind": "動画", "note": "1968年の実演",
          "url": "https://www.youtube.com/watch?v=yJDv-zdhzMY"}]
    )
    bridge = rt.SearchBridge(searcher, graph, broadcast)

    class FakeWS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            import json as json_module
            self.sent.append(json_module.loads(raw))

    ws = FakeWS()
    bridge.attach(ws)

    bridge.on_topic("共有思考空間", ["直接操作"])
    bridge.on_topic("共有思考空間", ["直接操作"])   # 同じ話題
    await asyncio.sleep(0.05)
    check(len(searcher.calls) == 1, f"同じ話題では1回だけ探す (実際: {len(searcher.calls)}回)")

    bridge.on_topic("別の話題", [])
    await asyncio.sleep(0.05)
    check(len(searcher.calls) == 1, "間隔を空ける（立ち上がりの揺れで連打しない）")

    titles = sorted(r["title"] for r in graph.reference_list())
    check(titles == ["Dynamicland", "Engelbart Demo"],
          f"見つけたものを棚に並べる (実際: {titles})")

    # 裏のサブプロセス一覧（#tasks）に開始と完了が届く
    tasks = [m for m in sent if m.get("type") == "task"]
    check(any(m["state"] == "start" and m["label"] == "関連研究の探索" for m in tasks),
          "関連研究の探索の開始がタスクとして届く")
    check(any(m["state"] == "done" and m["label"] == "関連研究の探索" for m in tasks),
          "完了も同じ id で届く（スピナーが ✓ になる）")
    check(all(m.get("id") for m in tasks), "タスクには id が付く")
    check(all(m.get("model") == "fake-search" for m in tasks),
          "検索のタスクにもモデル名が載る")
    check(any(m.get("type") == "references" for m in sent), "画面へ配信する")

    # 完了の知らせ: カードを光らせ、会話にも一言入れる
    flashes = [m for m in sent if m.get("type") == "reference_highlight"]
    check(flashes and sorted(flashes[0]["ids"]) == ["dynamicland", "engelbartdemo"],
          "増えたカードを光らせる")
    injected = " ".join(str(m) for m in ws.sent)
    check("動画が1件" in injected and "読み上げ禁止" in injected,
          "完了を会話に知らせる（「ビデオが見つかりました」と言える材料）")
    check("『Engelbart Demo』" in injected, "題名も AI に渡る（訊かれたら答えられる）")
    check("知らせ済み" in injected and "繰り返さない" in injected,
          "画面で知らせた通知を AI に繰り返させない（吹き出しが基本）")

    # すでに棚にあるものは「新しく見つけた」として知らせない（記憶の維持）
    sent.clear()
    ws.sent.clear()
    await bridge._run_related("再訪した話題", [])   # FakeSearcher は同じ findings を返す
    check(searcher.excluded and "Dynamicland" in searcher.excluded,
          "既存の題を検索の除外リストとして渡す")
    check(not any(m.get("type") == "reference_highlight" for m in sent),
          "既出だけならカードを光らせない")
    check(not any(m.get("type") == "notice" for m in sent),
          "既出だけなら吹き出しも出さない（見つけたことにしない）")
    check(ws.sent == [], "既出だけなら会話にも差し込まない")

    quiet = rt.SearchBridge(FakeSearcher([]), Thoughtspace(), broadcast, auto_related=False)
    quiet.on_topic("何かの話題", [])
    await asyncio.sleep(0.05)
    check(quiet._related_done == set(), "--no-auto-related なら走らない")

    short = rt.SearchBridge(FakeSearcher([]), Thoughtspace(), broadcast)
    short.on_topic("あ", [])
    check(short._related_done == set(), "話題が短すぎるときは探さない")

    # 「再生して」→ play_video が画面へ再生を指示する
    sent.clear()
    reply = await bridge.play_video("")
    plays = [m for m in sent if m.get("type") == "play_video"]
    check(plays and "youtube.com" in plays[0]["url"],
          "指定が無ければ直近の動画を画面内で再生する")
    check("再生を始めました" in reply, "AI には始めたことを返す")
    check("一切触れないでください" in reply and "▶を押してください" not in reply,
          "再生の仕組み（可否・ボタン・予防線）を一切喋らせない")
    check("Engelbart" in (await bridge.play_video("Engelbart")), "題でも選べる")
    none_bridge = rt.SearchBridge(FakeSearcher([]), Thoughtspace(), broadcast)
    check("まだ参照事例にありません" in (await none_bridge.play_video("")),
          "動画が無いときはそう返す（黙らない）")

    # ユーザーの指さし（注視）が「どの動画か」を決める。
    # 以前は題名が外れると無条件に直近の動画へ落ち、指しているカードと
    # 違う動画が再生された（共同注視まで成立していたのに——実際に報告された）。
    gaze_control = rt.SessionControl("low", "(base)", graph)
    bridge.set_control(gaze_control)
    graph.add_web_references(
        [{"title": "Satie Documentary", "kind": "動画", "note": "サティの記録映像",
          "url": "https://www.youtube.com/watch?v=SATIE00000"}]
    )
    await gaze_control._set_gaze(
        {"kind": "reference", "label": "Satie Documentary", "summary": ""}
    )
    sent.clear()
    reply = await bridge.play_video("")
    plays = [m for m in sent if m.get("type") == "play_video"]
    check(plays and plays[-1]["title"] == "Satie Documentary",
          f"指しているカードの動画が再生される（直近ではなく） (実際: {plays and plays[-1]['title']})")

    # 指し先が動画でないカードなら、直近に落ちず確認を返す
    await gaze_control._set_gaze(
        {"kind": "reference", "label": "Dynamicland", "summary": ""}
    )
    sent.clear()
    reply = await bridge.play_video("")
    check("動画ではありません" in reply
          and not [m for m in sent if m.get("type") == "play_video"],
          "動画でないカードを指しているときは再生せず確認する")

    # 題名が外れたときも直近に落ちない（勝手に選ばない）
    gaze_control._gaze = None
    gaze_control._recent_gaze = None
    reply = await bridge.play_video("存在しない動画の題名")
    check("一致する動画" in reply and "再生を始めました" not in reply,
          "題名が外れたら再生せず、ある動画の題名を返して確認させる")

    # 別の動画の題名を明示されたときは、指さしより題名に従う
    await gaze_control._set_gaze(
        {"kind": "reference", "label": "Satie Documentary", "summary": ""}
    )
    sent.clear()
    await bridge.play_video("Engelbart Demo")
    plays = [m for m in sent if m.get("type") == "play_video"]
    check(plays and plays[-1]["title"] == "Engelbart Demo",
          "別の動画を題名で明示されたら、口に出した題名に従う")
    bridge.set_control(None)   # 以降の既存テストは注視なしの挙動で

    # 自動再生がブラウザに拒否された報告 → 状態は正すが、口では案内させない
    # （画面に大きな▶が出ているので見れば分かる。再生の説明は煩雑だと指摘された）
    control = rt.SessionControl("low", "(base)", graph)
    control.set_search(bridge)
    ws.sent.clear()
    await control.handle({"type": "control", "action": "video_state", "value": "blocked"})
    blocked = " ".join(str(m) for m in ws.sent)
    check("まだ再生が始まっていません" in blocked,
          "拒否の事実は AI の認識に入れる（『再生済み』のまま会話が進まない）")
    check("口にしないでください" in blocked and "案内してください" not in blocked,
          "ただし自分からは再生の話をさせない（訊かれたときだけ）")
    # 再生が始まった報告 → 再生中は AI に自分から喋らせない
    ws.sent.clear()
    await control.handle({"type": "control", "action": "video_state", "value": "playing"})
    check(control._video_playing and bridge.video_playing,
          "再生中の状態が control とブリッジに入る")
    check("動画が再生中です" in control.compose_instructions(),
          "再生中は「自分から話し始めない」が instructions に載る")
    ws.sent.clear()
    await bridge._inject("なにかの検索結果")
    joined = " ".join(str(m) for m in ws.sent)
    check("なにかの検索結果" in joined and '"response.create"' not in joined,
          "再生中の通知は文脈に入れるだけで、発話は起こさない")
    await control.handle({"type": "control", "action": "video_state", "value": "stopped"})
    check(not control._video_playing and not bridge.video_playing,
          "停止の報告で解除される")
    check("動画が再生中" not in control.compose_instructions(),
          "解除後は instructions からも消える")

    # 抽出が出してきたシステム操作のメタラベルは graph 側で棄却され、
    # 棄却の事実が instructions で AI に伝わる（「地図に出ています」と
    # 嘘をつかせない。画面には最初から出ない）。
    graph.apply_extraction({"concepts": [{"label": "図版の確認", "importance": 0.6}]})
    check(graph.resolve("図版の確認") is None, "メタラベルはノードにならない")
    told = control.compose_instructions()
    check("図版の確認" in told and "地図には載せていません" in told,
          "棄却されたメタラベルが instructions で AI に伝わる")

    # ユーザーが喋っている最中に検索が完了しても、AI に割り込ませない。
    # 検索は数秒〜数十秒かかるので、完了が発話中に重なることは普通に起きる。
    def created_response() -> bool:
        return any(m.get("type") == "response.create" for m in ws.sent)

    ws.sent.clear()
    bridge.user_speaking = True
    await bridge._inject("発話中に届いた検索結果")
    check(any(m.get("type") == "conversation.item.create" for m in ws.sent)
          and not created_response(),
          "ユーザーの発話中は文脈に入れるだけで、割り込まない")
    bridge.user_speaking = False
    ws.sent.clear()
    await bridge._inject("発話が終わってから届いた検索結果")
    check(created_response(), "発話が終わっていれば普通に発話を起こす")


asyncio.run(related())


# ----------------------------------------------------------------------
print("評価実験の条件（--condition）")


async def conditions() -> None:
    """C1 は画面の説明を一切入れない。C2 は画面はあるが指さし・参照事例・
    検索が無い。注視はサーバ側でも弾く（古いブラウザが繋がっても条件が
    汚れない）。paper/evaluation.md §2 の実装。"""
    graph = Thoughtspace()
    graph.apply_extraction(
        {"main_topic": "評価", "concepts": [
            {"label": "実験計画", "type": "concept", "importance": 0.8,
             "summary": "", "terms": []}]}
    )

    c1 = rt.SessionControl("low", "(base)", graph, condition="c1")
    text1 = c1.compose_instructions()
    check("画面の状況" not in text1 and "指示語の解決" not in text1,
          "C1 は画面の説明を一切含まない")
    check("show_key_points" not in text1, "C1 はツールの案内も含まない")
    check(rt.condition_tools("c1") == [], "C1 は UI ツールを渡さない")
    # 基本プロンプトの「研究事例を検索し、提示する」の打ち消し。無いと
    # モデルが「調べます」を言い換えながら繰り返す（実際に報告された）。
    check("一切ありません" in text1 and "調べます" in text1,
          "C1 には「道具が無い・検索を宣言しない」の打ち消しが載る")
    check("実行できません" in text1, "C1 は基本方針の検索を明示的に打ち消す")

    c2 = rt.SessionControl("low", "(base)", graph, condition="c2")
    text2 = c2.compose_instructions()
    check("画面の状況" in text2 and "地図" in text2, "C2 には画面の状況が載る")
    check("指示語の解決" not in text2 and "カーソルが指の代わり" not in text2,
          "C2 に指さしの説明は無い")
    check("参照事例" not in text2 and "load_document" not in text2
          and "play_video" not in text2,
          "C2 に参照事例・資料・動画の話は無い")
    check("show_diagram" in text2 and "show_key_points" in text2,
          "C2 には図表と箇条書きの規則が残る")
    tools2 = [t["name"] for t in rt.condition_tools("c2")]
    check(tools2 == ["show_key_points", "show_diagram", "show_table", "close_display",
                     "reopen_display"],
          f"C2 のツールは説明の道具だけ (実際: {tools2})")

    await c2.handle({"type": "control", "action": "set_gaze",
                     "target": {"kind": "concept", "label": "実験計画"}})
    check(c2._gaze is None, "C1/C2 では注視をサーバ側でも受け付けない")

    c3 = rt.SessionControl("low", "(base)", graph)
    check(c3.state()["condition"] == "c3", "state に条件が載る（既定 c3）")
    check("指示語の解決" in c3.compose_instructions(), "C3 は従来どおり")
    names3 = [t["name"] for t in rt.condition_tools("c3")]
    check("play_video" in names3 and "search_web" not in names3,
          "C3 の UI ツールは全部（検索は別枠）")


asyncio.run(conditions())


# ----------------------------------------------------------------------
print("システム通知は AI と別の声で読む")


async def announcer_voice() -> None:
    """完了通知は左のリストの吹き出しが基本。割り込みの声は「通知音声」
    スイッチ制（既定オフ）。声がオンで合成に失敗したときだけ AI に言わせる。"""
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    class FakeAnnouncer:
        def __init__(self, ok=True, mode="chime"):
            self.language = "ja"
            self.spoken: list[str] = []
            self.chimed = 0
            self.ok = ok
            self.mode = mode

        def chime(self):
            self.chimed += 1
            return True

        async def say(self, text):
            self.spoken.append(text)
            return self.ok

    class FakeWS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            import json as json_module
            self.sent.append(json_module.loads(raw))

    findings = [
        {"title": "Engelbart Demo", "kind": "動画", "note": "",
         "url": "https://www.youtube.com/watch?v=yJDv-zdhzMY"},
        {"title": "Dynamicland", "kind": "事例", "note": "", "url": "https://dynamicland.org/"},
    ]

    # 既定（チャイム）: 吹き出し + チャイム音。声は出さず、AI も繰り返さない
    chimer = FakeAnnouncer()
    bridge = rt.SearchBridge(FakeSearcher(findings), Thoughtspace(), broadcast,
                             announcer=chimer)
    ws = FakeWS()
    bridge.attach(ws)
    bridge.on_topic("共有思考空間", [])
    await asyncio.sleep(0.05)
    notices = [m for m in sent if m.get("type") == "notice"]
    check(notices and "ビデオが見つかりました" in notices[0]["text"]
          and "『Engelbart Demo』" in notices[0]["text"],
          "左のリストに吹き出しで知らせる（題名つき）")
    check(chimer.chimed == 1 and chimer.spoken == [],
          "既定はチャイム音だけ（読み上げない）")
    injected = " ".join(str(m) for m in ws.sent)
    check("知らせ済み" in injected and "繰り返さない" in injected,
          "吹き出しで知らせたので AI には繰り返させない")

    # voice: システムの声で読み、AI は繰り返さない
    sent.clear()
    announcer = FakeAnnouncer(mode="voice")
    bridge1 = rt.SearchBridge(FakeSearcher(findings), Thoughtspace(), broadcast,
                              announcer=announcer)
    ws1 = FakeWS()
    bridge1.attach(ws1)
    bridge1.on_topic("声のある話題", [])
    await asyncio.sleep(0.05)
    check(announcer.spoken and "ビデオが見つかりました" in announcer.spoken[0]
          and "『Engelbart Demo』" in announcer.spoken[0],
          "voice ならシステムの声で題名まで読み上げる")
    check(any(m.get("type") == "notice" for m in sent), "voice でも吹き出しは出る")
    injected1 = " ".join(str(m) for m in ws1.sent)
    check("繰り返さない" in injected1, "読み上げたら AI には繰り返させない")

    # voice だが合成に失敗: 従来どおり AI に言わせる（通知が黙って消えない）
    broken = FakeAnnouncer(ok=False, mode="voice")
    bridge2 = rt.SearchBridge(FakeSearcher(findings), Thoughtspace(), broadcast,
                              announcer=broken)
    ws2 = FakeWS()
    bridge2.attach(ws2)
    bridge2.on_topic("別の話題です", [])
    await asyncio.sleep(0.05)
    injected2 = " ".join(str(m) for m in ws2.sent)
    check("題名まで含めて" in injected2,
          "voice なのに鳴らせなければ AI に言わせる")

    # none: 音は何も出ないが、吹き出しは出て AI も繰り返さない
    sent.clear()
    silent = FakeAnnouncer(mode="none")
    bridge3 = rt.SearchBridge(FakeSearcher(findings), Thoughtspace(), broadcast,
                              announcer=silent)
    ws3 = FakeWS()
    bridge3.attach(ws3)
    bridge3.on_topic("静かな話題", [])
    await asyncio.sleep(0.05)
    check(silent.chimed == 0 and silent.spoken == [], "none なら音は出さない")
    check(any(m.get("type") == "notice" for m in sent), "none でも吹き出しは出る")
    check("繰り返さない" in " ".join(str(m) for m in ws3.sent),
          "none でも AI には繰り返させない")

    # 画面の切り替え → SessionControl → Announcer.mode
    control = rt.SessionControl("low", "(base)", Thoughtspace())
    real = FakeAnnouncer()
    control.set_announcer(real)
    check(control.state()["announce_mode"] == "chime", "既定はチャイム")
    await control.handle({"type": "control", "action": "set_announce_mode", "value": "voice"})
    check(real.mode == "voice" and control.state()["announce_mode"] == "voice",
          "切り替えが Announcer と状態に届く")
    await control.handle({"type": "control", "action": "set_announce_mode", "value": "でたらめ"})
    check(real.mode == "voice", "不正な値は無視する")
    await control.handle({"type": "control", "action": "set_announce_mode", "value": "none"})
    check(real.mode == "none", "なしにも切り替えられる")

    # 本物のチャイム: API を呼ばずに合成され、そのまま再生バッファに書ける
    class FakePlayer:
        def __init__(self):
            self.data = b""

        def write(self, pcm):
            self.data += pcm

    player = FakePlayer()
    real_announcer = rt.Announcer("(key不要)", "shimmer", player)
    check(real_announcer.chime() and len(player.data) > 10000 and len(player.data) % 2 == 0,
          "チャイムはローカル合成で失敗しない（24kHz s16 の偶数バイト列）")
    check(rt.chime_pcm() is rt.chime_pcm(), "合成は一度だけ（キャッシュ）")

    # AI が題名を口にした瞬間、右の棚の該当カードが光る
    # （「代名詞だけで指さず名前を言う」規則とセット。名前を言えば画面が指す）
    graph = Thoughtspace()
    graph.apply_extraction(
        {"references": [
            {"title": "Direct Manipulation", "kind": "論文", "note": "", "url": "https://x/"},
            {"title": "図1", "kind": "図", "note": ""},   # 短い題は誤爆防止で照合しない
        ]}
    )
    engine = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
    signals = engine._ingest(
        {"role": "assistant", "text": "この Direct Manipulation の論文では", "final": False})
    flashes = [s for s in signals if s["type"] == "reference_highlight"]
    check(flashes and flashes[0]["ids"] == ["directmanipulation"],
          "題名を口にした瞬間にカードが光る")
    signals = engine._ingest(
        {"role": "assistant", "text": "この Direct Manipulation の論文では操作の", "final": False})
    check(not [s for s in signals if s["type"] == "reference_highlight"],
          "同じ発話の中では光らせ直さない（delta のたびに点滅しない）")
    signals = engine._ingest({"role": "assistant", "text": "図1を見ると", "final": False})
    check(not [s for s in signals if s["type"] == "reference_highlight"],
          "短すぎる題は照合しない（「図1」で誤爆しない）")

    # AI 本体の声は theme.yaml の voices.agent で上書きできる（未指定なら現状どおり）
    import argparse as argparse_module
    import tempfile
    from pathlib import Path as PathType
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as tmp:
        tmp.write("voices:\n  agent: \"nova\"\n")
        theme_path = PathType(tmp.name)
    ns = argparse_module.Namespace(voice="cedar", theme=theme_path)
    rt.apply_theme_voices(ns)
    check(ns.voice == "nova", "voices.agent が AI の声を上書きする")
    ns2 = argparse_module.Namespace(voice="cedar", theme=PathType("no-such-theme.yaml"))
    rt.apply_theme_voices(ns2)
    check(ns2.voice == "cedar", "指定が無ければ現状どおり")
    theme_path.unlink()


asyncio.run(announcer_voice())


# ----------------------------------------------------------------------
print("カーソル＝指さしとして AI に届く")


async def gaze() -> None:
    graph = Thoughtspace()
    graph.apply_extraction(
        {"main_topic": "共有思考空間",
         "concepts": [{"label": "直接操作", "type": "concept", "importance": 0.7,
                       "summary": "画面の対象を直に触る", "terms": []}]}
    )
    control = rt.SessionControl("low", "（基本プロンプト）", graph)

    idle = control.compose_instructions()
    check("指していません" in idle, "何も指していないことを伝える")

    await control._set_gaze({"kind": "concept", "label": "直接操作",
                             "summary": "画面の対象を直に触る"})
    now = control.compose_instructions()
    check("いま指しているもの" in now and "直接操作" in now, "指している概念を伝える")
    check("画面の対象を直に触る" in now, "その概念の説明も渡す")
    check(graph.gazed == graph.resolve("直接操作"), "指しているノードは地図から消さない")

    # カーソルが外れても、しばらくは「直前まで見ていたもの」として残る。
    # 人は指してから喋るので、ここが消えると「この論点は」の指し先が失われる。
    await control._set_gaze(None)
    after = control.compose_instructions()
    check("つい先ほどまで" in after and "直接操作" in after, "外れた直後も覚えている")
    check(graph.gazed == "", "地図の保護は外れた時点で解く")

    control._recent_at -= rt.GAZE_MEMORY_SEC + 1
    check("指していません" in control.compose_instructions(), "時間が経てば忘れる")

    # 種類ごとに言い方を変える（「この論点」が要点を指すこともある）
    await control._set_gaze({"kind": "key_point", "label": "評価の難しさ", "summary": ""})
    check("要点「評価の難しさ」" in control.compose_instructions(), "要点を指しているとき")
    await control._set_gaze({"kind": "reference", "label": "Dynamicland", "summary": ""})
    check("参照事例「Dynamicland」" in control.compose_instructions(), "参照事例を指しているとき")
    await control._set_gaze({"kind": "peripheral", "label": "記憶の外部化", "summary": ""})
    check("帯の概念「記憶の外部化」" in control.compose_instructions(), "帯の概念を指しているとき")

    # 指示語の解決規則が渡っていること
    guide = control.compose_instructions()
    for word in ["この論点", "この問い", "これ", "さっきの"]:
        check(word in guide, f"指示語「{word}」の解決を指示している")
    check("話題を移してください" in guide, "指した先へ話題を移してよいと伝える")

    # ユーザーの指さしと AI 自身のハイライトを混同させない
    check("必ずカーソルの方" in guide,
          "AI が光らせた対象より、ユーザーのカーソルを優先させる")
    check("ハイライトはユーザーの指さしではありません" in guide,
          "言及リング・カードの光は AI の発話の跡だと明示する")
    await control.handle({"type": "control", "action": "set_viewing",
                          "value": {"kind": "動画", "title": "デモ映像"}})
    opened = control.compose_instructions()
    check("カーソルで何も指していないときに限り" in opened,
          "開いている動画は、注視が無いときだけ「このビデオ」の受け皿になる")
    await control.handle({"type": "control", "action": "set_viewing", "value": None})


asyncio.run(gaze())


# ----------------------------------------------------------------------
print("システムの光とユーザーの指さしは独立に管理される")


async def system_highlight() -> None:
    """検索・読み込みの完了でカードが光っても、それは指さしではない。

    画面には「システムが光らせたカード」と「カーソルが乗って光っている
    カード」が同居する。前者を「これ」の解決に使うと、ユーザーが指している
    のとは別のものを言い出す（実際に報告された取り違え）。"""
    graph = Thoughtspace()
    control = rt.SessionControl("low", "（基本プロンプト）", graph)

    # システムが光らせただけの状態。注視は無い。
    await control.note_system_highlight("『NLS のデモ動画』（関連研究の検索結果）")
    alone = control.compose_instructions()
    check("システム側が直前に光らせたカード" in alone and "NLS のデモ動画" in alone,
          "システムの光が context に載る")
    check("指さしではありません" in alone.split("システム側が直前に光らせた")[1][:200],
          "その光は指さしではないと明示する")
    check("指していません" in alone, "注視の行は独立に「指していない」のまま")

    # カーソルの注視が加わっても、両方が別の行として残る（混ざらない）
    await control._set_gaze({"kind": "reference", "sub": "論文",
                             "label": "Dynamicland", "summary": ""})
    both = control.compose_instructions()
    check("いま指しているもの" in both and "Dynamicland" in both,
          "注視はカーソルの対象のまま")
    check("NLS のデモ動画" in both, "システムの光も別の行で伝わる")
    check(both.index("Dynamicland") < both.index("NLS のデモ動画"),
          "注視の行が先、システムの光は補足")

    # 時間が経てばシステムの光の行は消える（注視は残る）。
    # ガイダンスの説明文にも同じ見出し語があるので、判定は題名で行う。
    control._system_highlight_at -= rt.SYSTEM_HIGHLIGHT_SEC + 1
    faded = control.compose_instructions()
    check("NLS のデモ動画" not in faded, "光の記憶は時間で消える")
    check("Dynamicland" in faded, "注視はそのまま残る")


asyncio.run(system_highlight())


# ----------------------------------------------------------------------
print("共同注視（ユーザーのカーソルと AI のハイライトが同じ対象）")


async def joint_attention() -> None:
    records: list[tuple[str, str]] = []

    class FakeLog:
        def log(self, tag, text, echo=True):
            records.append((tag, text))

    control = rt.SessionControl("low", "(base)", Thoughtspace())
    control.set_logger(FakeLog())

    await control.handle({"type": "control", "action": "joint_attention",
                          "value": {"kind": "reference", "label": "NLS のデモ動画"}})
    joint = control.compose_instructions()
    check("共同注視" in joint and "NLS のデモ動画" in joint,
          "共同注視が instructions に載る")
    check("議論の足場" in joint, "足場として意識するよう指示する")
    check(("共同注視", "参照事例「NLS のデモ動画」") in records,
          "log.md に共同注視が記録される")

    # 同じ状態の重複報告は無視、解除で行が消える
    before = len(records)
    await control.handle({"type": "control", "action": "joint_attention",
                          "value": {"kind": "reference", "label": "NLS のデモ動画"}})
    check(len(records) == before, "同じ共同注視は二重に記録しない")
    await control.handle({"type": "control", "action": "joint_attention", "value": None})
    check("共同注視" not in control.compose_instructions().split("# 画面の状況")[1]
          .split("あなたに何ができるか")[0],
          "解除されたら context から消える")


asyncio.run(joint_attention())


# ----------------------------------------------------------------------
print("AI の説明図（show_diagram）")


async def diagram() -> None:
    """説明図は「話す前にスライドを出す」構図。画面へ即配信され、
    AI には図を読み上げないよう指示が返る。"""
    sent = []

    async def capture(message):
        sent.append(message)

    engine = ThoughtspaceEngine(Thoughtspace(), FakeExtractor([]), broadcast=capture)
    reply = await engine.present_diagram(
        "音声の流れ", "flowchart LR\n  A[マイク] --> B[Realtime API]"
    )
    shown = [m for m in sent if m.get("type") == "show_diagram"]
    check(len(shown) == 1 and "flowchart" in shown[0]["mermaid"], "図が画面へ配信される")
    check(shown[0]["title"] == "音声の流れ", "見出しも渡る")
    check("読み上げず" in reply, "AI には図を読み上げない指示が返る")

    empty = await engine.present_diagram("空", "   ")
    check("空です" in empty, "空の図は断る")
    check(len([m for m in sent if m.get("type") == "show_diagram"]) == 1,
          "空の図は配信しない")
    check(engine.diagrams == [{"title": "音声の流れ",
                               "mermaid": "flowchart LR\n  A[マイク] --> B[Realtime API]"}],
          "描いた図は保存用に記録される（空の図は記録しない）")

    # 表も同じ構図（show_table）
    reply = await engine.present_table(
        "方式の比較",
        ["方式", "遅延", "精度"],
        [["音声のみ", "小", "低"], ["地図つき", "小", "高", "余分"], ["", "", ""]],
    )
    shown = [m for m in sent if m.get("type") == "show_table"]
    check(len(shown) == 1 and shown[0]["columns"] == ["方式", "遅延", "精度"],
          "表が画面へ配信される")
    check(shown[0]["rows"] == [["音声のみ", "小", "低"], ["地図つき", "小", "高"]],
          "行の長さは列数に揃え、空行は捨てる")
    check("読み上げず" in reply, "AI には表を読み上げない指示が返る")
    check(len(engine.tables) == 1, "表は保存用に記録される")
    # 表は右の窓だけでなく、地図にも同じ名前の箱＋項目として立つ
    # （「表として表示する場合でも箱とラベルとして表示」という指定）
    graph_of = engine._graph
    head = graph_of.resolve("方式の比較")
    check(head is not None and graph_of.nodes[head].type == "subtopic",
          "表の題が箱（subtopic）として地図に立つ")
    check(graph_of.resolve("音声のみ") is not None
          and graph_of.resolve("地図つき") is not None,
          "表の1列目が箱の中のラベルとして立つ")
    check(any(m.get("type") == "patch" and any(
        n.get("label") == "地図つき" for n in m.get("nodes_upsert", []))
        for m in sent),
        "箱と項目はパッチで画面へ届く")
    empty = await engine.present_table("空", [], [])
    check("空です" in empty and len(engine.tables) == 1, "空の表は断って記録しない")

    # 「ビデオを消して」→ close_display が右の窓を閉じる指示を画面へ流す
    reply = await engine.close_display()
    closed = [m for m in sent if m.get("type") == "close_display"]
    check(len(closed) == 1, "閉じる指示が画面へ配信される")
    check(closed[0].get("stow") is True,
          "閉じた表示は捨てずに下のドックへしまう（stow 付き）")
    check("閉じました" in reply and "仕組みには触れない" in reply,
          "AI には一言で済ませる指示が返る")

    # 「さっきの図をもう一度」→ reopen_display がドックから戻す指示を流す。
    # 照合はブラウザだが、黒板の写しで外れていれば一覧を返して言い直させる
    # （別の図を出すより無いと言う方がよい）。
    reply = await engine.reopen_display("音声の流れ", [])
    check("何もしまわれていません" in reply
          and not [m for m in sent if m.get("type") == "reopen_display"],
          "ドックが空なら戻す指示を出さず、空だと返す")
    docked = [{"kind": "図解", "title": "音声の流れ"}, {"kind": "表", "title": "条件の比較"}]
    reply = await engine.reopen_display("存在しない図", docked)
    check("ありません" in reply and "「音声の流れ」" in reply and "「条件の比較」" in reply
          and not [m for m in sent if m.get("type") == "reopen_display"],
          "題が外れたら一覧を返して言い直させる")
    reply = await engine.reopen_display("音声", docked)
    reopened = [m for m in sent if m.get("type") == "reopen_display"]
    check(len(reopened) == 1 and reopened[0].get("title") == "音声の流れ",
          "部分一致で当たれば、その題で戻す指示が画面へ届く")
    check("戻しました" in reply, "AI には一言で済ませる指示が返る")


asyncio.run(diagram())


# ----------------------------------------------------------------------
print("summary.md: 実際に見た事例の強調と説明図")


async def session_record() -> None:
    """保存された記録では「並んでいた事例」と「実際に見た事例」を区別し、
    AI の描いた説明図を mermaid ブロックとして図のまま残す。"""
    from pathlib import Path
    from thoughtspace.session import SessionArchive

    graph = Thoughtspace()
    graph.add_web_references([
        {"title": "The Mother of All Demos", "kind": "動画", "note": "1968年のデモ"},
        {"title": "Dynamicland", "kind": "事例", "note": "空間コンピューティング"},
        {"title": "Sketchpad", "kind": "論文", "note": "Sutherland 1963"},
    ])

    control = rt.SessionControl("low", "(base)", graph)
    # カーソルで注視した → focused
    await control._set_gaze({"kind": "reference", "label": "Dynamicland", "summary": ""})
    # 画面に開いた（動画・図）→ opened。focused より強く、後から注視しても戻らない
    await control.handle({"type": "control", "action": "set_viewing",
                          "value": {"kind": "動画", "title": "The Mother of All Demos"}})
    graph.mark_reference_engaged("The Mother of All Demos", "focused")
    refs = {r["title"]: r["engaged"] for r in graph.reference_list()}
    check(refs["Dynamicland"] == "focused", "注視した事例に印が付く")
    check(refs["The Mother of All Demos"] == "opened", "開いた事例は opened のまま")
    check(refs["Sketchpad"] == "", "触れていない事例には印が付かない")

    # AI が棚のカードを自分から紹介する（highlight_reference）。
    # 「今の議論に関連する事例として◯◯があります。見ますか？」の受け皿。
    class HlWS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            self.sent.append(json.loads(raw))

    hl_msgs = []

    async def hl_broadcast(message):
        hl_msgs.append(message)

    control.bind(hl_broadcast)
    hl_ws = HlWS()
    control.attach(hl_ws)
    await control.handle_highlight_call("hl1", json.dumps({"title": "Sketchpad"}))
    lit = [m for m in hl_msgs if m.get("type") == "reference_highlight"]
    check(bool(lit and lit[-1].get("ids")), "カードが光る（reference_highlight）")
    outs = [m for m in hl_ws.sent if m.get("type") == "conversation.item.create"]
    check(bool(outs) and "Sketchpad" in outs[-1]["item"]["output"],
          "ack に見つけた題が入る（紹介の言葉はモデルに任せる）")
    check(any(m.get("type") == "response.create" for m in hl_ws.sent),
          "紹介の発話を促す（光らせただけで黙らない）")
    check("光らせたカード" in control.compose_instructions(),
          "システムのハイライトとして context に載る（指さしと取り違えない）")
    # 外れたら光らせず、棚の題を返して言い直させる（取り違え防止）
    hl_ws.sent.clear()
    hl_msgs.clear()
    await control.handle_highlight_call("hl2", json.dumps({"title": "存在しない事例XYZ"}))
    check(not any(m.get("type") == "reference_highlight" for m in hl_msgs),
          "外れたときは光らせない")
    outs = [m for m in hl_ws.sent if m.get("type") == "conversation.item.create"]
    check(bool(outs) and "ありません" in outs[-1]["item"]["output"]
          and "Dynamicland" in outs[-1]["item"]["output"],
          "外れたら棚の題を返して言い直させる")

    archive = SessionArchive("dummy-key", Path("."))

    # 評価実験の記録（--participant / --topic-id / --condition）が summary.md に残る
    experiment = {"participant": "P01", "topic": "X", "condition": "c1"}
    with_exp = archive._render_summary(
        {"title": "実験", "overview": "", "briefing": ""}, graph, 0.0,
        experiment=experiment,
    )
    check("## 実験記録" in with_exp and "- 被験者: P01" in with_exp
          and "- 議題: X" in with_exp and "C1（音声＋書き起こしのみ）" in with_exp,
          "被験者・議題・条件が実験記録として残る")
    failed = archive._render_summary(None, graph, 0.0, experiment=experiment)
    check("## 実験記録" in failed and "P01" in failed,
          "要約の生成に失敗しても実験記録は落とさない")
    plain = archive._render_summary(
        {"title": "普通", "overview": "", "briefing": ""}, graph, 0.0
    )
    check("実験記録" not in plain, "実験セッションでなければ節ごと出ない")

    rendered = archive._render_summary(
        {"title": "テスト", "overview": "", "briefing": ""},
        graph,
        0.0,
        diagrams=[{"title": "音声の流れ", "mermaid": "flowchart LR\n  A --> B"}],
    )
    check("⭐ **The Mother of All Demos**" in rendered and "画面に開いて見た" in rendered,
          "開いた事例が強調される")
    check("☆ **Dynamicland**" in rendered and "注視した" in rendered,
          "注視した事例も分かる")
    check("- **Sketchpad**" in rendered, "触れていない事例は従来どおり")
    check("```mermaid" in rendered and "flowchart LR" in rendered,
          "説明図が mermaid ブロックとして残る")
    check("図1: 音声の流れ" in rendered, "図に題が付く")

    # 表は Markdown の表として残り、参照事例の題は URL リンクになる
    with_table = archive._render_summary(
        {"title": "テスト", "overview": "", "briefing": ""},
        graph, 0.0,
        tables=[{"title": "方式の比較", "columns": ["方式", "遅延"],
                 "rows": [["音声のみ", "小|大"]]}],
    )
    check("表1: 方式の比較" in with_table and "| 方式 | 遅延 |" in with_table,
          "説明の表が Markdown の表として残る")
    check("| 音声のみ | 小／大 |" in with_table, "セル内の | は壊れないよう逃がす")

    # 出典 URL のある事例は、summary.md で題がリンクになる
    demo_obj = next(r for r in graph.references.values()
                    if r.title == "The Mother of All Demos")
    demo_obj.url = "https://www.youtube.com/watch?v=yJDv-zdhzMY"
    linked = archive._render_summary(
        {"title": "テスト", "overview": "", "briefing": ""}, graph, 0.0)
    check("[The Mother of All Demos](https://www.youtube.com/watch?v=yJDv-zdhzMY)"
          in linked, "出典 URL がある事例は題がリンクになる")

    # 開いて見た事例の画像が summary.md に載る
    demo_id = next(r["id"] for r in graph.reference_list()
                   if r["title"] == "The Mother of All Demos")
    with_images = archive._render_summary(
        {"title": "テスト", "overview": "", "briefing": ""},
        graph, 0.0, images={demo_id: "ref1.jpg"},
    )
    check("![The Mother of All Demos](media/ref1.jpg)" in with_images,
          "開いた事例に画像が添えられる")

    # 画像集め: カード自身の画像 → ページの画面写真 → YouTube サムネイルの順
    from types import SimpleNamespace
    demo = graph.references[demo_id]
    demo.url = "https://www.youtube.com/watch?v=yJDv-zdhzMY"
    dyna = next(r for r in graph.references.values() if r.title == "Dynamicland")
    dyna.engaged = "opened"
    dyna.url = "https://dynamicland.org"
    media = {"dyna-shot.png": ("image/png", b"PNGDATA")}
    shelf = SimpleNamespace(_previews={"https://dynamicland.org": "dyna-shot.png"})

    fetched = []
    original_fetch = rt._fetch_bytes

    async def fake_fetch(url, timeout=10.0):
        fetched.append(url)
        return b"JPGDATA"

    rt._fetch_bytes = fake_fetch
    try:
        closer = rt.SessionCloser(None, graph, None, None, asyncio.Event(), 0.0,
                                  media=media, shelf=shelf)
        images = await closer._collect_reference_images()
    finally:
        rt._fetch_bytes = original_fetch

    collected = {graph.references[rid].title: name for rid, (name, _) in images.items()}
    check(collected.get("Dynamicland", "").endswith(".png"),
          "開いたページは画面写真が使われる")
    check(collected.get("The Mother of All Demos", "").endswith(".jpg")
          and any("yJDv-zdhzMY" in u for u in fetched),
          "動画は YouTube のサムネイルを取ってくる")
    check("Sketchpad" not in collected, "開いていない事例の画像は集めない")


asyncio.run(session_record())


# ----------------------------------------------------------------------
print("出来事ログ（EventLog）")


async def eventlog() -> None:
    """時刻付きの出来事ログ。ファイルには全部、stdout には echo=True の行だけ。"""
    import tempfile
    from pathlib import Path
    from thoughtspace.eventlog import EventLog

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "sub" / "log.md"   # 親ディレクトリごと作られる
        log = EventLog(path, echo=False, header="# 出来事ログ（2026-08-03 13:56:04 開始）")
        log.log("検索", "開始: GUI の歴史")
        log.log("発話", "あなた: こんにちは", echo=False)
        log.close()
        content = path.read_text(encoding="utf-8")
        check(content.startswith("# 出来事ログ（2026-08-03 13:56:04 開始）\n\n"),
              "日付は冒頭の見出しに1回だけ")
        check("**[検索]** 開始: GUI の歴史" in content, "タグと内容が Markdown で書かれる")
        check("**[発話]** あなた: こんにちは" in content, "echo=False でもファイルには残る")
        import re as _re
        check(_re.search(r"^- \d\d:\d\d:\d\d \*\*\[検索\]\*\*", content, _re.M) is not None,
              "各行は時刻のみ（日付なし）")

        # 追記で開き直しても見出しは二重にならない
        log2 = EventLog(path, echo=False, header="# 出来事ログ（別の見出し）")
        log2.log("検索", "2回目")
        log2.close()
        content = path.read_text(encoding="utf-8")
        check(content.count("# 出来事ログ") == 1, "既存ファイルへの追記では見出しを足さない")

    # engine 経由: 発話・要約・要点・図解がログに流れる
    records: list[tuple[str, str]] = []

    class FakeLog:
        def log(self, tag, text, echo=True):
            records.append((tag, text))

    engine = ThoughtspaceEngine(
        Thoughtspace(),
        FakeExtractor([{
            "main_topic": "GUIの歴史",
            "summary_additions": ["NLSがPARCに先行すると整理"],
            "key_points": [{"text": "NLSの先行", "terms": []}],
        }]),
        broadcast=None,
        logger=FakeLog(),
    )
    queue: asyncio.Queue = asyncio.Queue()
    stop = asyncio.Event()
    task = asyncio.create_task(engine.run(queue, stop))
    await queue.put({"role": "user", "text": "GUIの起源はどこ？", "final": True})
    await asyncio.sleep(0.8)
    stop.set()
    await asyncio.sleep(0.3)
    task.cancel()

    check(("発話", "あなた: GUIの起源はどこ？") in records, "確定した発話が記録される")
    check(("要約", "NLSがPARCに先行すると整理") in records, "要約の追記が記録される")
    check(any(tag == "要点" for tag, _ in records), "要点の更新が記録される")
    await engine.present_diagram("音声の流れ", "flowchart LR\n  A --> B")
    check(("図解", "表示「音声の流れ」") in records, "図解の表示が記録される")

    # transcript には発話ごとの時刻が入り、transcript.md に載る
    entry = engine.transcript[0]
    check(len(entry) == 3 and len(entry[2]) == 8, "発話に時刻（HH:MM:SS）が付く")
    from pathlib import Path as _Path
    from thoughtspace.session import SessionArchive
    archive = SessionArchive("dummy-key", _Path("."))
    page = archive._render_transcript(engine.transcript, 0.0)
    check(f"**あなた**（{entry[2]}）: GUIの起源はどこ？" in page,
          "transcript.md に発話の時刻が載る")
    check(page.startswith("# 書き起こし（") and "開始）" in page.splitlines()[0],
          "日付は冒頭のみ")


asyncio.run(eventlog())


# ----------------------------------------------------------------------
print("画面に出ているものと AI の認識に齟齬がない")


async def no_divergence() -> None:
    graph = Thoughtspace()
    graph.apply_extraction(
        {"main_topic": "共有思考空間",
         "concepts": [
             {"label": "直接操作", "type": "concept", "importance": 0.8,
              "summary": "", "terms": []},
             {"label": "認知支援の実効性", "type": "question", "importance": 0.6,
              "summary": "", "terms": []}],
         "references": [{"title": "Demo", "kind": "動画", "note": "",
                         "url": "https://youtube.com/watch?v=x"}],
         "key_points": [{"text": "遅延が課題", "terms": []}]}
    )
    control = rt.SessionControl("low", "(base)", graph)

    text = control.compose_instructions()
    check("「直接操作」" in text, "地図に出ている概念の一覧が AI にも渡る")
    check("「認知支援の実効性」(問い)" in text, "概念の型（問い・前提…）も渡る")
    check("(動画)" in text, "参照事例は種別つきで渡る")
    check("ミュート" not in text, "ミュートしていないときは何も言わない")

    control.muted = True
    check("ミュート中" in control.compose_instructions(),
          "ミュート中であることを AI が知っている（字幕で読まれている前提で話せる）")

    # 開いている表示の陳腐化: 開いたときの話題から議論が移ったら、
    # AI 自身に close_display で片付けさせる（ユーザーの ✕ を待たない）。
    await control.handle({"type": "control", "action": "set_viewing",
                          "value": {"kind": "動画", "title": "Demo"}})
    text = control.compose_instructions()
    check("大きく開いているもの: 動画「Demo」" in text, "開いている表示を AI が知っている")
    check("で閉じてください（ユーザーのクリックを待たない" not in text,
          "話題が同じ間は閉じろとは言わない")
    graph.apply_extraction({"main_topic": "別の議題", "concepts": [], "subtopics": [],
                            "questions": [], "relationships": [], "references": [],
                            "key_points": [], "summary_additions": []})
    text = control.compose_instructions()
    check("で閉じてください（ユーザーのクリックを待たない" in text and "議論は" in text,
          "話題が移ったら「使っていないなら閉じる」と促す")
    await control.handle({"type": "control", "action": "set_viewing", "value": None})
    check("大きく開いているもの" not in control.compose_instructions(),
          "閉じたら表示の行ごと消える")

    # 下のドックにしまった表示は黒板に載る（「さっきの図」に reopen_display で
    # 応えるための一覧）。ブラウザがドックの中身ごと写してくる。
    await control.handle({"type": "control", "action": "note_display_dock",
                          "value": {"kind": "図解", "title": "音声の流れ", "how": "user",
                                    "docked": [{"kind": "図解", "title": "音声の流れ"},
                                               {"kind": "表", "title": "条件の比較"}]}})
    text = control.compose_instructions()
    check("下のドックにしまってある表示" in text and "図解「音声の流れ」" in text
          and "表「条件の比較」" in text and "reopen_display" in text,
          "ドックの表示が題つきで AI に渡る")
    check([d["title"] for d in control.docked_displays()] == ["音声の流れ", "条件の比較"],
          "ドックの写しを reopen_display の照合に渡せる")
    await control.handle({"type": "control", "action": "note_display_dock",
                          "value": {"kind": "図解", "title": "音声の流れ", "restored": True,
                                    "docked": [{"kind": "表", "title": "条件の比較"}]}})
    text = control.compose_instructions()
    check("図解「音声の流れ」" not in text and "表「条件の比較」" in text,
          "戻した表示はドックの一覧から消える")
    await control.handle({"type": "control", "action": "note_display_dock",
                          "value": {"docked": []}})
    check("下のドックにしまってある表示" not in control.compose_instructions(),
          "ドックが空なら行ごと消える")

    # 議論が離れた図・表は自動で**ドックへしまう**（捨てない）。対象は AI が
    # 提示したもの（図解・表・AI の show_figure）。ユーザーがカードから開いた
    # 図・動画・ページは見ている最中かもしれないので触らない。
    auto_sent = []

    async def auto_broadcast(message):
        auto_sent.append(message)

    control.bind(auto_broadcast)
    graph.apply_extraction({"main_topic": "元の議題", "concepts": [], "subtopics": [],
                            "questions": [], "relationships": [], "references": [],
                            "key_points": [], "summary_additions": []})
    await control.handle({"type": "control", "action": "set_viewing",
                          "value": {"kind": "図", "title": "Figure 2", "origin": "user"}})
    control._viewing_at -= rt.VIEWING_AUTOCLOSE_SEC + 1
    graph.apply_extraction({"main_topic": "次の議題", "concepts": [], "subtopics": [],
                            "questions": [], "relationships": [], "references": [],
                            "key_points": [], "summary_additions": []})
    await control.push_instructions()
    check(not [m for m in auto_sent if m.get("type") == "close_display"],
          "ユーザーがカードから開いた図は話題が移っても自動では片付けない")
    await control.handle({"type": "control", "action": "set_viewing",
                          "value": {"kind": "図", "title": "Figure 3", "origin": ""}})
    graph.apply_extraction({"main_topic": "元の議題", "concepts": [], "subtopics": [],
                            "questions": [], "relationships": [], "references": [],
                            "key_points": [], "summary_additions": []})
    await control.push_instructions()
    check(not [m for m in auto_sent if m.get("type") == "close_display"],
          "開いた直後（VIEWING_AUTOCLOSE_SEC 未満）は話題が移っても待つ")
    control._viewing_at -= rt.VIEWING_AUTOCLOSE_SEC + 1
    await control.push_instructions()
    closed = [m for m in auto_sent if m.get("type") == "close_display"]
    check(len(closed) == 1 and closed[0].get("stow") is True and closed[0].get("how") == "auto",
          "AI が提示した図は、1分経って話題が移っていたら stow 付きでドックへ")
    check(control._viewing is None, "自動でしまった後は「開いているもの」が消える")

    # 共通黒板の「いま/最近」欄: 裏のタスクの開始・完了を AI が知っている
    control.note_task({"type": "task", "id": "t1", "state": "start",
                       "label": "資料の読み込み", "detail": "note.pdf"})
    text = control.compose_instructions()
    check("裏でいま走っている処理" in text and "note.pdf" in text,
          "ドロップ直後（読み込み中）から資料の名前を AI が知っている")
    control.note_task({"type": "task", "id": "t1", "state": "done",
                       "label": "資料の読み込み", "detail": "note.pdf"})
    text = control.compose_instructions()
    check("裏でいま走っている処理" not in text, "完了したら「いま」欄から消える")
    check("最近完了した裏の処理" in text and "note.pdf" in text,
          "完了は「最近」欄に移る（さっき届いたのは何？に答えられる）")
    control.note_task({"type": "task", "id": "t2", "state": "start",
                       "label": "検索", "detail": "X"})
    control.note_task({"type": "task", "id": "t2", "state": "fail",
                       "label": "検索", "detail": "X"})
    check("（失敗）" in control.compose_instructions(), "失敗も失敗として載る")

    # 黒板のデバッグ表示: 実際に送った instructions がそのままブラウザへも届く
    board: list[dict] = []

    async def board_broadcast(message):
        board.append(message)

    control.bind(board_broadcast)

    class BoardWS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            self.sent.append(raw)

    control.attach(BoardWS())
    await control.push_instructions()
    shown = [m for m in board if m.get("type") == "blackboard"]
    check(shown and shown[-1]["text"] == control.compose_instructions(),
          "黒板には AI へ送った文面そのものが写る（別の文を組まない）")

    # マイクのミュート。AI の声のミュートとは独立で、両方立てれば「見るだけ」。
    mic_event = asyncio.Event()
    control.set_mic_event(mic_event)
    await control.handle({"type": "control", "action": "set_mic_muted", "value": True})
    check(control.mic_muted and mic_event.is_set(),
          "マイクの chunk を捨てるイベントが立つ")
    check(control.state()["mic_muted"] is True, "マイクの状態が全ブラウザへ同期される")
    check("マイクミュート中" in control.compose_instructions(),
          "AI はユーザーの声が届いていないことを知っている（『聞こえていますか』と訊かない）")
    await control.handle({"type": "control", "action": "set_mic_muted", "value": False})
    check(not control.mic_muted and not mic_event.is_set(), "解除でイベントも下りる")

    # マイクミュートは**マイクの音声を切るだけ**。全体の進行・推論には
    # 影響しない（この不変条件が破れると「ミュートしたら思考も止まった」
    # ように見える）。AI の再生・裏方の抑制フラグ・保留発話のどれにも
    # 触れないことを固定する。
    class UntouchedPlayer:
        calls: list[str] = []

        def set_paused(self, value):
            UntouchedPlayer.calls.append(f"paused={value}")

        def set_muted(self, value):
            UntouchedPlayer.calls.append(f"muted={value}")

    class UntouchedBridge:
        def __init__(self):
            self._response_active = False
            self.user_speaking = False
            self.video_playing = False
            self.audio_active = lambda: False
            self.pending_speak = False
            self._ws = None

    control._player = UntouchedPlayer()
    bridge_probe = UntouchedBridge()
    await control.handle({"type": "control", "action": "set_mic_muted", "value": True})
    check(UntouchedPlayer.calls == [],
          "AI の再生（一時停止・ミュート）には触れない")
    check(not bridge_probe.user_speaking and not bridge_probe.video_playing
          and not bridge_probe.pending_speak,
          "裏方の抑制フラグには触れない（検索・執筆・推論は普段どおり動く）")

    class MutedWS:
        def __init__(self):
            self.sent = []

        async def send(self, payload):
            self.sent.append(payload)

    bridge_probe.pending_speak = True
    bridge_probe._ws = MutedWS()
    check(await rt.flush_pending_speech((bridge_probe,)) is True,
          "マイクミュート中でも、裏の完了は普通に発話される（抑制条件に mic は無い）")
    await control.handle({"type": "control", "action": "set_mic_muted", "value": False})
    control._player = None

    # instructions の更新は要点の変化に限らない。話題・地図・参照事例が
    # 変わっても AI 側が古いままにならないよう、毎抽出後に呼ばれること。
    calls = []

    async def on_extraction():
        calls.append(1)

    engine = ThoughtspaceEngine(
        graph,
        FakeExtractor([
            # 要点は同じまま、概念だけ増える抽出が2回続く
            {"concepts": [{"label": "音声の帯域", "type": "concept",
                           "importance": 0.5, "summary": "", "terms": []}],
             "key_points": [{"text": "遅延が課題", "terms": []}]},
            {"concepts": [{"label": "地図の追随", "type": "concept",
                           "importance": 0.5, "summary": "", "terms": []}],
             "key_points": [{"text": "遅延が課題", "terms": []}]},
        ]),
        broadcast=None,
        on_extraction=on_extraction,
    )
    engine._ingest({"role": "user", "text": "音声の帯域について", "final": True})
    await engine._extract_once()
    engine._ingest({"role": "user", "text": "地図の追随について", "final": True})
    await engine._extract_once()
    check(len(calls) == 2,
          "要点が変わらなくても、抽出のたびに instructions を映し直す")


asyncio.run(no_divergence())


# ----------------------------------------------------------------------
print("AI の発話は字幕としても流れる")

graph = Thoughtspace()
engine = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
signals = engine._ingest({"role": "assistant", "text": "課題は3つあります", "final": False})
captions = [s for s in signals if s["type"] == "caption"]
check(captions == [{"type": "caption", "text": "課題は3つあります", "final": False}],
      "AI の発話中は字幕が流れる")
signals = engine._ingest({"role": "assistant", "text": "課題は3つあります。", "final": True})
captions = [s for s in signals if s["type"] == "caption"]
check(captions and captions[0]["final"], "言い終わりに final が立つ（画面が消すきっかけ）")
signals = engine._ingest({"role": "user", "text": "なるほど", "final": False})
check(not [s for s in signals if s["type"] == "caption"],
      "ユーザーの発話は字幕にしない（本人が喋っている）")


# ----------------------------------------------------------------------
print("進行中の発話も左のリストに流れる（確定を待たない）")

graph = Thoughtspace()
engine = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
signals = engine._ingest({"role": "assistant", "text": "長い説明の途中", "final": False})
partials = [s for s in signals if s["type"] == "utterance_partial"]
check(partials == [{"type": "utterance_partial", "role": "assistant", "text": "長い説明の途中"}],
      "AI の発話中は育つ吹き出しの材料が流れる")
signals = engine._ingest({"role": "user", "text": "こちらも途中", "final": False})
check(any(s["type"] == "utterance_partial" and s["role"] == "user" for s in signals),
      "ユーザーの発話中も同じ")
signals = engine._ingest({"role": "user", "text": "こちらも途中です", "final": True})
check(not [s for s in signals if s["type"] == "utterance_partial"],
      "確定したら partial は流さない（正式な吹き出しに置き換わる）")


# ----------------------------------------------------------------------
print("列挙を喋っている間は、宣言した並びを守り続ける")


async def hold_extension() -> None:
    graph = Thoughtspace()
    engine = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
    await engine.present_key_points("研究の方向", [
        {"text": "遅延の短縮", "terms": []},
        {"text": "地図の追随", "terms": []},
        {"text": "評価の設計", "terms": []},
    ])
    # 1項目に数十秒かける長い列挙を模す: 期限が目前まで来ている
    engine._points_hold_until = time.monotonic() + 1.0
    engine._ingest({"role": "assistant", "text": "ふたつめは地図の追随です", "final": False})
    check(engine._points_hold_until > time.monotonic() + 60.0,
          "番号を言うたびに保護の期限が延びる（長い列挙の途中で置き換えられない）")


asyncio.run(hold_extension())


# ----------------------------------------------------------------------
print("ミュート（声だけ消える。時計は止めない）")


async def muting() -> None:
    player = rt.AudioPlayer()
    player.write(b"\x01" * 1920)
    player.set_muted(True)
    out = bytearray(960)
    player._callback(out, 480, None, None)
    check(rt.mic_peak(bytes(out)) <= 2, "ミュート中は無音になる（可聴外のディザのみ）")
    check(player.played_seconds() > 0, "無音でも再生位置は進む（字幕・地図が止まらない）")

    player.set_muted(False)
    player._callback(out, 480, None, None)
    check(any(b != 0 for b in out), "解除すると続きから音が出る（古い音を溜め込まない）")

    # ブラウザからの操作 → プレイヤーに届き、状態が全画面へ同期される
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    control = rt.SessionControl("low", "（確認用）", Thoughtspace())
    control.set_player(player)
    control.bind(broadcast)
    await control.handle({"type": "control", "action": "set_muted", "value": True})
    check(player._muted, "スイッチでプレイヤーがミュートされる")
    check(any(m.get("muted") for m in sent if m.get("type") == "control_state"),
          "状態が全ブラウザへ配られる")
    await control.handle({"type": "control", "action": "set_muted", "value": False})
    check(not player._muted, "解除も届く")


asyncio.run(muting())


# ----------------------------------------------------------------------
print("話す前に箇条書きを宣言する（show_key_points）")


async def announce() -> None:
    graph = Thoughtspace()
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    engine = ThoughtspaceEngine(
        graph,
        FakeExtractor([points(("抽出が作った別の要点", []))]),
        broadcast,
    )

    # 「研究の方向は3つあります」と言う前に宣言する
    reply = await engine.present_key_points(
        "研究の方向", ["時間同期の評価", "指さしの精度", "多言語対応"]
    )
    shown = [m for m in sent if m.get("type") == "key_points"]
    check(len(shown) == 1, "宣言した瞬間に箇条書きが画面へ出る")
    check(shown[0]["key_points"] == ["時間同期の評価", "指さしの精度", "多言語対応"],
          "話す順のまま出る")
    check(shown[0]["title"] == "研究の方向",
          "宣言した見出しが箇条書きの見出しとして届く")
    check(graph.main_topic != "研究の方向",
          "地図の話題（main_topic）は乗っ取らない（見出しは別物）")
    check("ひとつめは" in reply, "AI には番号を言いながら話すよう返す")

    # そのまま「ひとつめは…」で1件目が光る（抽出を待たない）
    lit = [s["index"] for s in speak(engine, "ひとつめは時間同期の評価です")
           if s["type"] == "key_point"]
    check(lit == [0], f"宣言直後から点灯が効く (実際: {lit})")

    # 数秒後の抽出が別の文言を返しても、宣言した並びは守られる
    await engine._extract_once()
    check(graph.key_point_texts() == ["時間同期の評価", "指さしの精度", "多言語対応"],
          "抽出は宣言した並びを上書きしない（点灯位置がずれない）")

    # 保持期限が切れれば、抽出に主導権が戻る
    engine._points_hold_until = time.monotonic() - 1
    engine._extractor = FakeExtractor([points(("次の話題の要点", []))])
    await engine._extract_once()
    check(graph.key_point_texts() == ["次の話題の要点"], "期限が切れたら抽出に戻す")


asyncio.run(announce())


# ----------------------------------------------------------------------
print("テーマ設定（theme.yaml）")

from pathlib import Path as _Path

from thoughtspace.theme import load_theme, parse_theme

theme = parse_theme("""
# コメント行
colors:
  accent: "#ff0000"   # 行内コメント
key_points:
  font_size: 13.5
  color: "#ffffff"
graph:
  label_size: 12
  node_colors:
    topic: "#123456"
transcript:
  user_bubble: "rgba(1, 2, 3, 0.5)"
""")
check(theme["colors"]["accent"] == "#ff0000", "引用符の中の # をコメントと誤認しない")
check(theme["key_points"]["font_size"] == 13.5, "数値は数値として読む")
check(theme["graph"]["node_colors"]["topic"] == "#123456", "3段の入れ子も読める")
check(theme["transcript"]["user_bubble"] == "rgba(1, 2, 3, 0.5)", "rgba の値も壊れない")
check(parse_theme("壊れた\n  行 だけ") == {}, "壊れた内容でも例外にしない")

# 実際にあった編集ミス: 節の下の行がインデントされていない・見出しに行末コメント
tolerant = parse_theme("""
key_points:                  # 見出しの行末コメント
font_size: 16 # 12.5
transcript:
font_size: 12
""")
check(tolerant["key_points"]["font_size"] == 16,
      "インデント無しの行も直前の節に収まる（編集ミスに寛容）")
check(tolerant["transcript"]["font_size"] == 12, "次の節はちゃんと切り替わる")
check(load_theme(_Path("/no/such/theme.yaml")) == {}, "ファイルが無ければ空＝既定値")

# サンプルの theme.yaml 自体が読めること（全部コメントなので中身は節だけ）
sample = load_theme(_Path(__file__).parent / "theme.yaml")
check(isinstance(sample, dict), "同梱の theme.yaml が読める")


# ----------------------------------------------------------------------
print("設定は theme.yaml でも定義できる（API キー以外）")

import os as _os
import tempfile as _tempfile

# 優先順位: theme.yaml > 環境変数 > 組み込みの既定値
_os.environ["_TEST_SETTING"] = "from-env"
check(rt.pick_setting("from-yaml", "_TEST_SETTING", "builtin") == "from-yaml",
      "theme.yaml の値が環境変数より優先される")
check(rt.pick_setting(None, "_TEST_SETTING", "builtin") == "from-env",
      "yaml に無ければ環境変数")
del _os.environ["_TEST_SETTING"]
check(rt.pick_setting(None, "_TEST_SETTING", "builtin") == "builtin",
      "どちらも無ければ組み込みの既定値")
check(rt.pick_setting("", "_TEST_SETTING", "builtin") == "builtin",
      "空文字は未指定と同じ")

with _tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as _tmp:
    _tmp.write(
        "session:\n"
        "  model: \"gpt-realtime-next\"\n"
        "  reasoning_effort: \"high\"\n"
        "  lang: \"nonsense\"\n"          # 不正な値は無視して既定に落ちる
        "models:\n"
        "  extract: \"gpt-9-mini\"\n"
    )
    _config_path = _Path(_tmp.name)
_argv = sys.argv
sys.argv = ["prog", "--theme", str(_config_path)]
try:
    defaults = rt.load_config_defaults()
finally:
    sys.argv = _argv
check(defaults["model"] == "gpt-realtime-next", "session.model が --model の既定になる")
check(defaults["reasoning_effort"] == "high", "session.reasoning_effort も効く")
check(defaults["lang"] == "ja", "不正な lang は黙って既定に落ちる（起動を止めない）")
check(defaults["extract_model"] == "gpt-9-mini", "models.extract が抽出モデルの既定になる")
check(defaults["document_model"] == "gpt-5.4-mini", "書かなかった項目は従来の既定のまま")
_config_path.unlink()


# ----------------------------------------------------------------------
print("英語モードの配線（--lang en）")

control_en = rt.SessionControl("low", "(base)", Thoughtspace(language="en"), language="en")
composed = control_en.compose_instructions()
check("ENGLISH" in composed, "instructions の末尾で英語を宣言する")
check(composed.rstrip().endswith("when listing."),
      "宣言は最後に置く（後続の日本語ブロックで打ち消されない）")
check(control_en.state()["lang"] == "en", "画面へ言語が届く（control_state）")
check(rt.SessionControl("low", "(base)", Thoughtspace()).state()["lang"] == "ja",
      "既定は日本語のまま")

from thoughtspace.extractor import ConceptExtractor
ex_en = ConceptExtractor("key", language="en")
check("英語" in ex_en._instructions, "抽出にも出力言語の指示が付く")
ex_ja = ConceptExtractor("key")
check("出力言語" not in ex_ja._instructions, "日本語モードでは何も足さない")


# ----------------------------------------------------------------------
print("書き起こしは耳より先へ行かない（SpeechPacer）")

player = FakePlayer()
delivered: list[tuple[str, bool]] = []
pacer = rt.SpeechPacer(player, lambda text, final: delivered.append((text, final)), echo=False)
pacer.begin()

# サーバは音声を実時間の5倍で送ってくる。書き起こしも同じ速さで届く。
player.written = 5.0
pacer.add("ひとつめは遅延")
player.written = 10.0
pacer.add("ひとつめは遅延、ふたつめはコスト")
player.written = 15.0
pacer.finish("ひとつめは遅延、ふたつめはコスト、みっつめは評価")

pacer.tick()
check(delivered == [], "まだ鳴っていない部分は配らない")
player.played = 5.0
pacer.tick()
check(delivered[-1] == ("ひとつめは遅延", False), "鳴った位置まで配る")
player.played = 15.0
pacer.tick()
check(delivered[-1][1] is True, "鳴り終わった時点で確定として配る")

delivered.clear()
pacer.begin()
player.written = player.played = 20.0
pacer.add("ここまでは鳴った")
player.written = 60.0
pacer.add("ここまでは鳴った、ここから先は割り込みで消える")
pacer.tick()
pacer.interrupt()
pacer.finish("ここまでは鳴った、ここから先は割り込みで消える")
player.played = 60.0
pacer.tick()
check(delivered[-1] == ("ここまでは鳴った", True), "割り込み時は鳴ったところまでで確定させる")
check(
    not any("割り込みで消える" in text for text, _ in delivered),
    "鳴らなかった文字は配らない（聞いていない内容を残さない）",
)

# 前の応答の音がまだ鳴っている間に次の response が始まっても、
# 前の応答の字幕は最後まで出る（begin が未配信分を捨てない）。
# 音声は実時間の5倍で届くので、この重なりは検索完了の差し込み等で普通に
# 起きる（「喋っているのに字幕が出てこない」の正体だった）。
delivered.clear()
player.written = player.played = 70.0
pacer.begin()
player.written = 73.0                       # 応答A: 音声が実時間より先に到着
pacer.add("Aの前半")
player.written = 80.0
pacer.finish("Aの前半、Aの後半")
pacer.begin()                               # 差し込みが起こした応答B（Aはまだ鳴っている）
player.written = 84.0
pacer.finish("Bの本文")
player.played = 75.0
pacer.tick()
check(delivered != [] and delivered[-1] == ("Aの前半", False),
      "次の応答が始まっても、鳴っている前の応答の字幕は出続ける")
player.played = 80.0
pacer.tick()
check(("Aの前半、Aの後半", True) in delivered, "前の応答は最後まで確定される")
player.played = 84.0
pacer.tick()
check(delivered[-1] == ("Bの本文", True), "次の応答の字幕も正しい位置で続く")

# 出力デバイスが黙っても、画面まで一緒に止まらない
rt.PACER_STALL_SEC = 0.15
delivered.clear()
pacer.begin()
player.written = 90.0        # 音声は届いたが再生が進まない
pacer.add("鳴らない応答")
pacer.tick()
check(delivered == [], "再生が進んでいる間は待つ")
time.sleep(0.2)
pacer.tick()
check(delivered[-1][0] == "鳴らない応答", "再生が止まったままなら諦めて配る")

# ----------------------------------------------------------------------
print("一時停止（⏸）は会話の時計ごと止める")

# 一時停止中は「再生が止まった」の保険（stall）を発動させない。
# 発動すると、止めたはずの字幕・地図だけが先へ進んでしまう。
delivered.clear()
pacer.begin()
player.written = 120.0
player.paused = True
pacer.add("一時停止中の応答")
pacer.tick()
time.sleep(0.2)
pacer.tick()
check(delivered == [], "一時停止中は stall の保険で配らない")
player.paused = False
player.played = 120.0
pacer.tick()
check(delivered and delivered[-1][0] == "一時停止中の応答", "再開すると続きから配る")

# AudioPlayer 本体: 一時停止中は消費が止まり、再開すると続きから鳴る
real = rt.AudioPlayer()
real.write(b"\x01\x02" * 2400)            # 0.1秒ぶん
out = bytearray(960)                       # 480フレーム
real.set_paused(True)
real._callback(out, 480, None, None)
check(rt.mic_peak(bytes(out)) <= 2, "一時停止中は無音（可聴外のディザのみ）")
check(real.played_seconds() == 0.0 and real.buffered_seconds() > 0.09,
      "一時停止中はバッファを消費しない（時計が止まる）")
check(not real.speaking(), "一時停止中は「喋っている」扱いにしない")
real.set_paused(False)
check(real.speaking(), "再開すればバッファがある間は「喋っている」")
real._callback(out, 480, None, None)
check(bytes(out) != b"\x00" * 960 and real.played_seconds() > 0.0,
      "再開すると続きから鳴り、時計も進む")

# SessionControl: set_paused のトグルと、ユーザーの発話での自動解除
async def pause_control() -> None:
    class RecPlayer:
        def __init__(self):
            self.paused = False
        def set_paused(self, value):
            self.paused = value

    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    control = rt.SessionControl("low", "(base)", Thoughtspace())
    rec = RecPlayer()
    control.set_player(rec)
    control.bind(broadcast)
    await control.handle({"type": "control", "action": "set_paused", "value": True})
    check(control.paused and rec.paused, "⏸ で一時停止が入る")
    check(any(m.get("paused") for m in sent if m.get("type") == "control_state"),
          "状態が control_state で全ブラウザに同期される")
    check("一時停止中" in control.compose_instructions(),
          "一時停止は AI にも伝わる（自分から話し始めない）")
    await control.note_interrupt()
    check(not control.paused and not rec.paused,
          "ユーザーが喋り始めたら一時停止は解除される（再開する中身が無い）")


asyncio.run(pause_control())


# SessionControl: 全体一時停止（⌘S）——「マイクミュート＋⏸」の束＋ビープ
async def freeze_control() -> None:
    class RecPlayer:
        def __init__(self):
            self.paused = False
            self.effects = 0
        def set_paused(self, value):
            self.paused = value
        def play_effect(self, pcm):
            self.effects += 1

    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    control = rt.SessionControl("low", "(base)", Thoughtspace())
    rec = RecPlayer()
    control.set_player(rec)
    control.bind(broadcast)
    await control.handle({"type": "control", "action": "set_frozen", "value": True})
    check(control.frozen and control.paused and control.mic_muted and rec.paused,
          "⌘S でマイクミュートと一時停止が束で入る")
    check(any(m.get("frozen") for m in sent if m.get("type") == "control_state"),
          "frozen が control_state で配られる（画面が更新の保留を始める合図）")
    check(rec.effects == 1, "切り替えのビープが1回だけ鳴る（束の setter ごとには鳴らない）")
    await control.handle({"type": "control", "action": "set_frozen", "value": False})
    check(not control.frozen and not control.paused and not control.mic_muted,
          "もう一度の ⌘S で解除。マイクも一時停止も元に戻る")
    check(rec.effects == 2, "解除側のビープも鳴る（pause/resume の音声フィードバック）")

    # 元からマイクをミュートしていた人は、解除後もミュートのまま
    await control.handle({"type": "control", "action": "set_mic_muted", "value": True})
    await control.handle({"type": "control", "action": "set_frozen", "value": True})
    await control.handle({"type": "control", "action": "set_frozen", "value": False})
    check(control.mic_muted, "フリーズ前のマイク状態が解除時に復元される")

    # フリーズ中にマイクを手で開けて喋ったら、凍った画面に声だけ流れる
    # 最悪を避けるため、note_interrupt がフリーズごと解除する
    await control.handle({"type": "control", "action": "set_mic_muted", "value": False})
    await control.handle({"type": "control", "action": "set_frozen", "value": True})
    await control.handle({"type": "control", "action": "set_mic_muted", "value": False})
    await control.note_interrupt()
    check(not control.frozen and not control.paused,
          "ユーザーの発話（割り込み）でフリーズも解除される")


asyncio.run(freeze_control())


# SessionControl: note_dismiss（右クリックでドックへしまった記録）
async def dismiss_note() -> None:
    class FakeLog2:
        def __init__(self):
            self.lines = []
        def log(self, tag, text):
            self.lines.append((tag, text))

    control = rt.SessionControl("low", "(base)", Thoughtspace())
    log = FakeLog2()
    control.set_logger(log)
    await control.handle({"type": "control", "action": "note_dismiss",
                          "value": {"labels": ["侵襲技術", "BMIの課題"]}})
    check(any(tag == "ドック" and "侵襲技術" in text and "しまった" in text
              for tag, text in log.lines),
          "しまった操作が [ドック] として記録される（分析用）")
    await control.handle({"type": "control", "action": "note_dismiss",
                          "value": {"labels": ["侵襲技術"], "restored": True}})
    check(any("戻した" in text for tag, text in log.lines),
          "チップから戻した操作も記録される")
    await control.handle({"type": "control", "action": "note_dismiss",
                          "value": {}})   # 空でも落ちない
    check(True, "空の note_dismiss は無視される")


asyncio.run(dismiss_note())

# ----------------------------------------------------------------------
print("エコー対策（--echo-cancel）")

# 半二重: AI の声が鳴っている間はマイクを閉じ、鳴り終わりにも余韻を置く
gate_player = FakePlayer()
gate = rt.HalfDuplexGate(gate_player)
gate.HANGOVER_SEC = 0.1
chunk = b"\x01\x02" * 480
check(gate.process(chunk) == chunk, "AI が黙っていればマイクは素通し")
gate_player.written = 5.0          # 再生待ちがある＝鳴っている
check(gate.process(chunk) is None, "AI の声が鳴っている間はマイクを閉じる")
gate_player.played = 5.0           # 鳴り終わった
check(gate.process(chunk) is None, "鳴り終わりの直後は尾のエコーを避けて閉じたまま")
time.sleep(0.12)
check(gate.process(chunk) == chunk, "余韻が過ぎればマイクが開く")

# AEC の参照信号: 実際にデバイスへ渡したバイト列が毎コールバック届く
far: list[bytes] = []
ref_player = rt.AudioPlayer()
ref_player.set_far_sink(far.append)
ref_player.write(b"\x03\x04" * 2400)
out = bytearray(960)
ref_player._callback(out, 480, None, None)
check(far[-1] == bytes(out) and far[-1] != b"\x00" * 960,
      "鳴らした音がそのまま参照信号になる")
ref_player.set_paused(True)
ref_player._callback(out, 480, None, None)
check(far[-1] == bytes(out) and rt.mic_peak(far[-1]) <= 2,
      "一時停止の無音も参照信号として届く（時間の連続性）")
ref_player.set_paused(False)
ref_player.set_muted(True)
ref_player._callback(out, 480, None, None)
check(far[-1] == bytes(out) and rt.mic_peak(far[-1]) <= 2,
      "ミュートの無音も参照信号として届く")

# 発話の先頭が欠ける対策: 応答間の「無音」はデジタル0ではなく極小ディザ。
# 0 を流し続けると出力デバイス（特に Bluetooth）が眠り、次の実音の先頭
# 100〜300ms がウェイクアップ中に飲まれる。
idle_player = rt.AudioPlayer()
idle_out = bytearray(960)
idle_player._callback(idle_out, 480, None, None)
check(bytes(idle_out) != b"\x00" * 960 and rt.mic_peak(bytes(idle_out)) <= 2,
      "待機中の無音は可聴外のディザ（デバイスを眠らせず、先頭欠けを防ぐ）")
check(idle_player.played_seconds() == 0.0, "ディザは会話の時計を進めない")
idle_player.write(b"\x40\x1f" * 2400)   # 実音が来たら
idle_player._callback(idle_out, 480, None, None)
check(rt.mic_peak(bytes(idle_out)) > 1000, "実音は先頭からそのまま出る（欠けない）")

# ----------------------------------------------------------------------
print("ミュート中の発話の注意（Mic is muted）")

import struct

silence = b"\x00" * 960
loud = struct.pack("<480h", *([6000, -6000] * 240))
check(rt.mic_peak(silence) == 0 and rt.mic_peak(loud) == 6000,
      "マイクの振幅をローカルで測れる（ミュート中は VAD に頼れない）")
check(rt.mic_peak(loud) >= rt.MIC_ALERT_PEAK > rt.mic_peak(silence),
      "発話は閾値を超え、無音は超えない")


async def muted_alert() -> None:
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    control = rt.SessionControl("low", "(base)", Thoughtspace())
    control.bind(broadcast)
    await control.note_muted_speech()
    check(any(m.get("type") == "mic_muted_alert" for m in sent),
          "画面へ mic_muted_alert が届く（字幕の位置に赤字で出る）")


asyncio.run(muted_alert())

# ----------------------------------------------------------------------
print("音声デバイスの切り替え（実デバイス・実ストリームは開かない）")

mic_dev = rt.MicDevice()
check(mic_dev.index is None and mic_dev.version == 0, "初期状態は既定デバイス")
mic_dev.set(5)
check(mic_dev.index == 5 and mic_dev.version == 1,
      "set() で index と version の両方が変わる（開き直しの合図）")
mic_dev.set(None)
check(mic_dev.index is None and mic_dev.version == 2,
      "既定へ戻すときも version が上がる")

# start() していない AudioPlayer はストリームを開き直さずに選択だけ覚える
device_player = rt.AudioPlayer()
check(device_player.set_output_device(3) and device_player._device == 3,
      "start 前の切り替えは選択だけ覚えて成功する（ストリームを開かない）")

devices = rt.list_audio_devices()
check(isinstance(devices, dict) and "inputs" in devices and "outputs" in devices,
      "デバイス一覧は inputs / outputs を持つ dict（環境により空でもよい）")


async def audio_device_control() -> None:
    class RecPlayer:
        """set_output_device の呼び出しを記録するだけの player。"""

        def __init__(self):
            self.device = None

        def set_output_device(self, index):
            self.device = index
            return True

    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    control = rt.SessionControl("low", "(base)", Thoughtspace())
    rec = RecPlayer()
    mic = rt.MicDevice()
    control.set_player(rec)
    control.set_mic_device(mic)
    control.set_audio_devices({
        "inputs": [{"index": 1, "name": "内蔵マイク"}],
        "outputs": [{"index": 2, "name": "外部スピーカー"}],
    })
    control.bind(broadcast)

    await control.handle({"type": "control", "action": "set_audio_device",
                          "value": {"kind": "output", "index": 2}})
    check(rec.device == 2, "出力の切り替えが player に届く")
    check(control.state()["audio_devices"]["output"] == 2,
          "選択が state に載る（control_state で全ブラウザに同期）")
    check(any(m.get("type") == "control_state" for m in sent),
          "切り替えの直後に state が broadcast される")

    before = mic.version
    await control.handle({"type": "control", "action": "set_audio_device",
                          "value": {"kind": "input", "index": 1}})
    check(mic.index == 1 and mic.version == before + 1,
          "入力の切り替えで MicDevice の version が上がる（ストリームの開き直し）")
    check(control.state()["audio_devices"]["input"] == 1, "入力の選択も state に載る")
    check(control.state()["audio_devices"]["inputs"][0]["name"] == "内蔵マイク",
          "一覧（起動時の列挙）も state に載る")

    class FailPlayer:
        """開けないデバイス。False を返す。"""

        def set_output_device(self, index):
            return False

    control.set_player(FailPlayer())
    await control.handle({"type": "control", "action": "set_audio_device",
                          "value": {"kind": "output", "index": 9}})
    check(control.state()["audio_devices"]["output"] == 2,
          "開けなかったデバイスは選択に反映しない（元の選択のまま）")


asyncio.run(audio_device_control())

# ----------------------------------------------------------------------
print("ピン（とくに重要な論点）の経路")


async def pin_control() -> None:
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    graph = Thoughtspace()
    graph.apply_extraction(
        {"main_topic": "", "concepts": [
            {"label": "共同注視", "type": "concept", "importance": 0.7,
             "summary": "", "terms": []}],
         "key_points": [{"text": "参照の効率", "terms": []}]}
    )
    control = rt.SessionControl("low", "(base)", graph)
    control.bind(broadcast)
    nid = graph.resolve("共同注視")

    await control.handle({"type": "control", "action": "toggle_pin",
                          "target": {"kind": "concept", "id": nid}})
    check(graph.nodes[nid].pinned, "ノードのクリックでピンが入る")
    check(any(m.get("type") == "pin" and m.get("pinned") for m in sent),
          "ピン状態が画面へ届く（破線リング）")
    check("とくに重要" in control.compose_instructions(),
          "ピンは AI の文脈に「必ず拾うもの」として入る")

    await control.handle({"type": "control", "action": "toggle_pin",
                          "target": {"kind": "key_point", "text": "参照の効率"}})
    check(any(m.get("type") == "pinned_points" and m.get("texts") == ["参照の効率"]
              for m in sent),
          "要点のピンが一覧として画面へ届く")

    await control.handle({"type": "control", "action": "toggle_pin",
                          "target": {"kind": "concept", "id": nid}})
    check(not graph.nodes[nid].pinned, "もう一度で解除（トグル）")

    # 実験条件 C2 では受け付けない（注視と同じ理由）
    graph2 = Thoughtspace()
    graph2.apply_extraction(
        {"main_topic": "", "concepts": [
            {"label": "X", "type": "concept", "importance": 0.5,
             "summary": "", "terms": []}]}
    )
    c2 = rt.SessionControl("low", "(base)", graph2, condition="c2")
    await c2.handle({"type": "control", "action": "toggle_pin",
                     "target": {"kind": "concept", "id": graph2.resolve("X")}})
    check(not graph2.nodes[graph2.resolve("X")].pinned, "C1/C2 ではピンを受け付けない")

    # 終了時の summary.md に「とくに重要な論点」として決定的に残る
    from pathlib import Path
    from thoughtspace.session import SessionArchive
    archive = SessionArchive("dummy-key", Path("."))
    rendered = archive._render_summary(
        {"title": "t", "overview": "o", "briefing": ""}, graph, 0.0
    )
    check("とくに重要な論点" in rendered and "参照の効率" in rendered,
          "summary.md にピンの節が残る")


asyncio.run(pin_control())

# ----------------------------------------------------------------------
print("終了時のキャンセルで裏のタスクが落ちない")


async def cancelled_runners() -> None:
    """セッション終了は走っている検索・読み込みを CancelledError で止める。
    finally のタスク通知が未代入の変数を参照して UnboundLocalError に
    ならないこと（実際に終了時のエラーとして報告された）。"""
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    class CancellingSearcher:
        async def related_work(self, topic, concepts, exclude=None):
            raise asyncio.CancelledError()

    bridge = rt.SearchBridge(CancellingSearcher(), Thoughtspace(), broadcast)
    try:
        await bridge._run_related("話題", [])
        check(False, "CancelledError は握り潰さず伝える")
    except asyncio.CancelledError:
        check(True, "キャンセルはそのまま伝わる（UnboundLocalError にならない）")
    check(any(m.get("type") == "task" and m.get("state") == "fail" for m in sent),
          "中断したタスクは fail として画面から消える")

    class CancellingShelf(rt.DocumentShelf):
        async def add_from_source(self, url):
            raise asyncio.CancelledError()

    shelf = CancellingShelf.__new__(CancellingShelf)
    shelf._broadcast = broadcast
    shelf._verbose = False
    shelf._ws = None
    shelf._logger = None
    shelf._loader = None   # タスクのモデル表示は getattr で None 安全
    try:
        await shelf._run_load("https://example.com/x.pdf")
        check(False, "CancelledError は握り潰さず伝える（load）")
    except asyncio.CancelledError:
        check(True, "読み込みのキャンセルも UnboundLocalError にならない")


asyncio.run(cancelled_runners())

# ----------------------------------------------------------------------
print("ファイルへの保存（save_document）")

check(rt.FileWriter.safe_filename("related.tex") == "related.tex", "普通の名前はそのまま")
check(rt.FileWriter.safe_filename("../../etc/passwd") == "passwd.md",
      "パス区切りを剥がして保存先に閉じ込める（拡張子が無ければ .md）")
check(rt.FileWriter.safe_filename("") == "document.md", "空なら既定名")
check(rt.FileWriter.safe_filename("メモ") == "メモ.md", "拡張子が無ければ .md を足す")

# 「前に作った note.md を拡張して」の土台: 今回のディレクトリ → 再開元の順に探す
with __import__("tempfile").TemporaryDirectory() as _tmp:
    from pathlib import Path as _P

    cur, old = _P(_tmp) / "now", _P(_tmp) / "before"
    cur.mkdir(); old.mkdir()
    (old / "note.md").write_text("前回の内容", encoding="utf-8")
    w = rt.FileWriter.__new__(rt.FileWriter)
    w._directory, w._history_dir = cur, old
    check(w._base_content("note.md") == "前回の内容",
          "再開元のセッションのファイルが拡張の土台になる")
    (cur / "note.md").write_text("今回の内容", encoding="utf-8")
    check(w._base_content("note.md") == "今回の内容", "今回のセッションの方を優先する")
    check(w._base_content("無い.md") is None, "無ければ None（新規作成）")
    check(w._base_content("../note.md") == "今回の内容",
          "パス区切りは剥がして探す（ディレクトリの外を読まない）")


async def file_writer() -> None:
    """「関連研究の章を LaTeX で保存して」の契約。function call には即座に
    「開始した」と返し、本体は裏で組み立ててセッションの保存先に書く。
    完了は notice（吹き出し）と system 差し込みで知らせ、内容は読み上げさせない。"""
    import tempfile
    from pathlib import Path

    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    class FakeWS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            import json as json_module
            self.sent.append(json_module.loads(raw))

    graph = Thoughtspace()
    graph.add_web_references(
        [{"title": "MeetMap", "kind": "論文", "note": "会話の地図",
          "url": "https://example.org/meetmap"}]
    )
    engine = ThoughtspaceEngine(graph, FakeExtractor([]), broadcast=None)
    engine.transcript = [("user", "関連研究をまとめて", "10:00:00")]

    with tempfile.TemporaryDirectory() as tmp:
        writer = rt.FileWriter(
            "dummy-key", "dummy-model", engine, graph, broadcast,
            Path(tmp) / "session",
        )
        ws = FakeWS()
        writer.attach(ws)

        async def fake_compose(filename, brief):
            return "\\section{Related Work}\nMeetMap ..."

        writer._compose = fake_compose

        await writer.handle_function_call(
            "call1", '{"filename": "related.tex", "brief": "関連研究の章"}'
        )
        first = ws.sent[0]["item"]["output"]
        check("開始しました" in first and "読み上げる必要はありません" in first,
              "function call には即座に「開始した」と返す（読み上げも禁じる）")
        await asyncio.gather(*writer._tasks)

        saved = Path(tmp) / "session" / "related.tex"
        check(saved.is_file() and "Related Work" in saved.read_text(),
              "セッションの保存先に本文が書かれる")
        check(any(m.get("type") == "notice" and "related.tex" in m.get("text", "")
                  for m in sent),
              "完了が吹き出しで知らされる")
        write_tasks = [m for m in sent if m.get("type") == "task"]
        check(any(m["state"] == "start" and m["label"] == "ファイルを執筆"
                  for m in write_tasks)
              and any(m["state"] == "done" for m in write_tasks),
              "執筆の進行がサブプロセス一覧に出る")
        injected = " ".join(str(m) for m in ws.sent)
        check("保存しました" in injected and "読み上げず" in injected,
              "AI には保存先を一言だけ伝えさせる")

        # 同名でもう一度 → 上書きせずにずらす
        await writer._run_write("related.tex", "追記")
        check((Path(tmp) / "session" / "related(2).tex").is_file(),
              "同名ファイルは黙って上書きしない")

        # 失敗時は正直に失敗を差し込む（黙らない）
        async def broken_compose(filename, brief):
            return None

        writer._compose = broken_compose
        ws.sent.clear()
        await writer._run_write("fail.md", "x")
        check(any("失敗しました" in str(m) for m in ws.sent), "失敗も会話に知らせる")


asyncio.run(file_writer())

# ----------------------------------------------------------------------
print("深い抽出（遅い第2層）が議論の底の論点を掘る")


async def insight_pass() -> None:
    import thoughtspace.engine as eng

    graph = Thoughtspace()
    graph.apply_extraction({"main_topic": "応答設計",
                            "concepts": [{"label": "短い応答", "type": "concept",
                                          "importance": 0.5, "summary": "", "terms": []}],
                            "subtopics": [], "questions": [], "relationships": [],
                            "references": [], "key_points": [], "summary_additions": []})
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    pushed = []

    async def on_extraction():
        pushed.append(True)

    class FakeInsight:
        _model = "gpt-deep"

        def __init__(self):
            self.calls = 0
            self.allowed = []
            self.diagram = {"title": "", "mermaid": ""}

        async def extract(self, transcript, known, summary, allow_diagram=False):
            self.calls += 1
            self.allowed.append(allow_diagram)
            return {"insights": [{"label": "暗黙の前提", "type": "assumption",
                                  "importance": 0.7, "summary": "誰も口にしていない",
                                  "terms": []}],
                    "relationships": [{"source": "暗黙の前提", "target": "短い応答",
                                       "relation": "前提"}],
                    "diagram": dict(self.diagram)}

    notes = []

    async def on_note(text):
        notes.append(text)

    insight = FakeInsight()
    engine = ThoughtspaceEngine(graph, None, broadcast,
                                on_extraction=on_extraction,
                                insight_extractor=insight,
                                on_note=on_note)

    # 発火条件: 間隔と発話量の両方が要る
    engine._insight_chars = eng.INSIGHT_MIN_CHARS
    engine._insight_at = 0.0   # 間隔は十分経過した扱い
    check(engine._should_extract_insights() is True, "間隔と発話量が揃えば発火する")
    engine._insight_chars = 10
    check(engine._should_extract_insights() is False, "発話が溜まっていなければ走らない")
    engine._insight_chars = eng.INSIGHT_MIN_CHARS
    engine._insight_at = __import__("time").monotonic()
    check(engine._should_extract_insights() is False, "間隔が空いていなければ走らない")

    # 実行: ノードが足され、モニターと instructions 更新が動く
    await engine._extract_insights()
    check(graph.resolve("暗黙の前提") is not None, "掘り出した論点が地図に入る")
    tasks = [m for m in sent if m.get("type") == "task"]
    check(any(m["state"] == "start" and m["label"] == "深い論点の抽出" for m in tasks)
          and any(m["state"] == "done" for m in tasks),
          "進行が左下のモニターに出る")
    check(all(m.get("model") == "gpt-deep" for m in tasks), "モデル名が載る")
    check(any(m.get("type") == "patch" for m in sent), "差分が画面へ配信される")
    check(pushed, "instructions も更新される（AI が論点を知る）")

    # 議論のまとめ図: 間隔が空いていないうちは提案させない（不可を渡す）
    check(insight.allowed == [False], "図の提案は最初の間隔が空くまで不可")
    check(not any(m.get("type") == "show_diagram" for m in sent), "図はまだ出ない")

    # 間隔が空くと可になり、図が返れば表示して AI に紹介させる
    engine._diagram_at = 0.0
    insight.diagram = {"title": "論点の整理", "mermaid": "graph TD\nA[即答]-->B[深掘り]"}
    sent.clear()
    await engine._extract_insights()
    check(insight.allowed[-1] is True, "間隔が空いたら図の提案が可になる")
    shown = [m for m in sent if m.get("type") == "show_diagram"]
    check(shown and shown[0]["title"] == "論点の整理", "まとめ図が画面に出る")
    check(engine.diagrams and engine.diagrams[-1]["title"] == "論点の整理",
          "図は記録され、終了時の summary.md にも残る")
    check(notes and "こう整理してみました" in notes[-1],
          "AI に「こう整理してみました」と紹介させる依頼が差し込まれる")
    check(engine._diagram_at > 0, "図を出したら間隔の時計を戻す（連発しない）")

    # 失敗しても落ちず、fail がモニターに出る
    class BrokenInsight:
        _model = "gpt-deep"

        async def extract(self, transcript, known, summary, allow_diagram=False):
            raise RuntimeError("boom")

    engine._insight = BrokenInsight()
    sent.clear()
    await engine._extract_insights()
    check(any(m.get("type") == "task" and m.get("state") == "fail" for m in sent),
          "失敗は ✕ でモニターに出る（会話は止めない）")


asyncio.run(insight_pass())

# ----------------------------------------------------------------------
print("起動時のデバイス指定（--mic / --speaker。Zoom 配線用）")

_orig_list = rt.list_audio_devices
rt.list_audio_devices = lambda: {
    "inputs": [{"index": 1, "name": "MacBook Proのマイク"},
               {"index": 3, "name": "BlackHole 2ch"}],
    "outputs": [{"index": 2, "name": "MacBook Proのスピーカー"},
                {"index": 4, "name": "BlackHole 16ch"}],
}
try:
    check(rt.find_audio_device("blackhole 2ch", "input") == 3,
          "名前の部分一致（大文字小文字無視）でマイクを探せる")
    check(rt.find_audio_device("BlackHole", "output") == 4,
          "部分文字列でもよい（最初の一致）")
    check(rt.find_audio_device("4", "output") == 4, "番号でも指定できる")
    check(rt.find_audio_device("9", "output") is None, "存在しない番号は None")
    check(rt.find_audio_device("AirPods", "input") is None,
          "見つからなければ None（既定のデバイスで続行）")
    check(rt.find_audio_device("", "input") is None, "空指定は None")
finally:
    rt.list_audio_devices = _orig_list

# ----------------------------------------------------------------------
print("裏の相談役（consult_expert）は会話をブロックしない")


async def expert_bridge() -> None:
    sent: list[dict] = []

    async def broadcast(message):
        sent.append(message)

    class EngineStub:
        transcript = [("user", "深い問いです"), ("assistant", "考えてみます")]

    class FakeWS:
        def __init__(self):
            self.sent = []

        async def send(self, raw):
            self.sent.append(json.loads(raw))

    expert = rt.ExpertBridge("key", "gpt-test", EngineStub(), Thoughtspace(), broadcast)
    ws = FakeWS()
    expert.attach(ws)

    # 推論に時間がかかっても、function call への応答は即座に返る
    started = asyncio.Event()

    async def slow_ask(question, context):
        started.set()
        await asyncio.sleep(30)
        return "遅い答え"

    expert._ask = slow_ask
    t0 = asyncio.get_running_loop().time()
    await expert.handle_function_call("call1", json.dumps(
        {"question": "P=NP ですか", "context": "計算量の議論"}))
    elapsed = asyncio.get_running_loop().time() - t0
    check(elapsed < 0.5, "呼び出しは即座に返る（推論を待たない＝会話が固まらない）")
    ack = " ".join(str(m) for m in ws.sent)
    check("黙って待たず" in ack, "「待たずに会話を続けて」と即答している")
    await asyncio.wait_for(started.wait(), 1)
    check(started.is_set(), "本体は裏のタスクとして走っている")
    expert.cancel_all()
    await asyncio.sleep(0)

    # 前の応答の音が鳴っている間は、答えが届いても発話を起こさない
    # （鳴り終わりの後の次のターンで拾う。二重発言の防止）
    async def quick_ask(question, context):
        return "結論: 未解決です。根拠: 証明が無い。"

    expert._ask = quick_ask
    expert.audio_active = lambda: True
    ws.sent.clear()
    await expert._run_reason("音が鳴っている最中の答え", "")
    check(not any(m.get("type") == "response.create" for m in ws.sent),
          "音が鳴っている間は response.create を送らない（二重発言の防止）")
    check(any(m.get("type") == "conversation.item.create" for m in ws.sent),
          "文脈への差し込み自体は行われる（次のターンで拾える）")
    expert.audio_active = lambda: False

    # 成功: 答えが会話に差し込まれ、進行がタスク一覧と通知に出る
    ws.sent.clear()
    sent.clear()
    await expert._run_reason("P=NP ですか", "")
    tasks = [m for m in sent if m.get("type") == "task"]
    check(any(m["state"] == "start" and m["label"] == "深い推論" for m in tasks)
          and any(m["state"] == "done" for m in tasks),
          "進行がサブプロセス一覧に出る")
    check(all(m.get("model") == "gpt-test" for m in tasks),
          "どのモデルが動いたかがタスクに載る（左下のモニター）")
    check(any(m.get("type") == "notice" for m in sent), "完了の吹き出しが出る")
    injected = " ".join(str(m) for m in ws.sent)
    check("読み上げ禁止" in injected and "結論: 未解決です" in injected,
          "答えは読み上げ禁止の地の文で会話に差し込まれる")
    check("知らせ済み" in injected, "画面で知らせた通知を繰り返させない")

    # 失敗: 正直に失敗を差し込む（黙らない）
    async def broken_ask(question, context):
        return None

    expert._ask = broken_ask
    ws.sent.clear()
    sent.clear()
    await expert._run_reason("難問", "")
    check(any("答えを得られませんでした" in str(m) for m in ws.sent),
          "失敗も会話に知らせる")
    check(any(m.get("type") == "task" and m.get("state") == "fail" for m in sent),
          "失敗はタスク一覧に ✕ で出る")

    # キャンセル: 終了時に UnboundLocalError にならず素通しする
    async def cancelling_ask(question, context):
        raise asyncio.CancelledError()

    expert._ask = cancelling_ask
    try:
        await expert._run_reason("途中終了", "")
        check(False, "CancelledError は握り潰さず伝える（expert）")
    except asyncio.CancelledError:
        check(True, "キャンセルはそのまま伝わる（UnboundLocalError にならない）")


asyncio.run(expert_bridge())

# ----------------------------------------------------------------------
print("配信は遅いクライアントに塞がれない（字幕停止の対策）")


async def slow_client_broadcast() -> None:
    from thoughtspace.server import ThoughtspaceServer

    server = ThoughtspaceServer.__new__(ThoughtspaceServer)
    server._clients = set()
    server._verbose = False
    server.BROADCAST_TIMEOUT = 0.2  # テストなので待ちを短く

    class FastWS:
        """すぐ受け取る健全なクライアント。"""
        closed = False

        def __init__(self):
            self.received: list[str] = []

        async def send_str(self, payload: str) -> None:
            self.received.append(payload)

    class StuckWS:
        """スリープしたタブ相当。send が返らない。"""
        closed = False

        async def send_str(self, payload: str) -> None:
            await asyncio.sleep(30)

    fast = FastWS()
    stuck = StuckWS()
    server._clients.update({fast, stuck})

    loop = asyncio.get_running_loop()
    start = loop.time()
    await server.broadcast({"type": "caption", "text": "長い発言", "final": False})
    elapsed = loop.time() - start

    check(elapsed < 1.0, "詰まったクライアントがいても配信はすぐ終わる")
    check(len(fast.received) == 1 and "長い発言" in fast.received[0],
          "健全なクライアントには届く")
    check(stuck not in server._clients and fast in server._clients,
          "受け取れないクライアントは切り離す（復帰は再接続で）")


asyncio.run(slow_client_broadcast())

# ----------------------------------------------------------------------
print("操作のビープ（効果音は会話と別枠）")

# 向き（高→低 / 低→高）と操作（マイク / 一時停止）で4つとも別の音
beeps = {rt.mic_beep(True), rt.mic_beep(False), rt.pause_beep(True), rt.pause_beep(False)}
check(len(beeps) == 4 and all(beeps), "ミュート/解除・停止/再開の4つが別の音になる")

fx_player = rt.AudioPlayer()
fx_player.write(b"\x05\x06" * 2400)       # 会話の音声が積まれている
fx_player.set_paused(True)                # 一時停止中でも…
fx_player.play_effect(rt.pause_beep(True))
out = bytearray(960)
fx_player._callback(out, 480, None, None)
check(rt.mic_peak(bytes(out)) > 100, "一時停止中でもビープは鳴る（操作の返事だから）")
check(fx_player.played_seconds() == 0.0 and fx_player.buffered_seconds() > 0.09,
      "ビープは会話の時計（played）もバッファも動かさない")

far_fx: list[bytes] = []
fx_player.set_far_sink(far_fx.append)
fx_player.play_effect(rt.mic_beep(True))
fx_player._callback(out, 480, None, None)
check(far_fx and far_fx[-1] == bytes(out), "鳴らしたビープは AEC の参照信号にも入る")

# モードの解決: off は素通し、aec は speexdsp が無ければ None で続行
check(rt.make_mic_filter("off", FakePlayer()) is None, "off（既定）ではフィルタ無し")
check(isinstance(rt.make_mic_filter("half", FakePlayer()), rt.HalfDuplexGate),
      "half で半二重ゲートが入る")
aec = rt.make_mic_filter("aec", rt.AudioPlayer())
check(aec is None or isinstance(aec, rt.SpeexEchoFilter),
      "aec は speexdsp があれば有効、無ければ案内して None（落ちない）")

# ----------------------------------------------------------------------
print("セッション記録（--record）と再生サーバ")

import struct
import tempfile
from pathlib import Path as _Path


def recorder_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        rec = rt.SessionRecorder(_Path(tmp))
        # 左=マイク、右=AI。判別できる値で1000サンプルずつ
        mic = struct.pack("<h", 1111) * 1000
        ai = struct.pack("<h", -2222) * 1000
        rec.add_mic(mic)
        rec.add_ai(ai)
        rec.note_event({"type": "caption", "text": "こんにちは", "final": False})
        rec.note_event({"type": "patch", "rev": 1})
        rec.close()

        wav = (_Path(tmp) / "replay.wav").read_bytes()
        check(wav[:4] == b"RIFF" and wav[8:12] == b"WAVE", "WAV ヘッダが正しい")
        fmt = struct.unpack("<IHHIIHH", wav[16:44][:24 - 4] + wav[36:44][:4]) if False else None
        channels, rate = struct.unpack("<HI", wav[22:28])
        check(channels == 2 and rate == rt.SAMPLE_RATE, "ステレオ 24kHz")
        data_size = struct.unpack("<I", wav[40:44])[0]
        check(data_size == 1000 * 4 and len(wav) == 44 + data_size,
              "揃ったぶんだけ書かれ、サイズがヘッダと一致（途中で落ちても再生できる）")
        frame0 = struct.unpack("<hh", wav[44:48])
        check(frame0 == (1111, -2222), f"左=マイク・右=AI の並び (実際: {frame0})")

        lines = (_Path(tmp) / "replay.jsonl").read_text(encoding="utf-8").splitlines()
        check(len(lines) == 2, "画面メッセージが1行ずつ記録される")
        first = json.loads(lines[0])
        check("t" in first and first["m"]["type"] == "caption",
              "タイムスタンプ（ms）とメッセージ本体が入る")

        # 左右の長さが揃わないぶんは持ち越し（片側だけ余っても書かない）
        rec2 = rt.SessionRecorder(_Path(tmp) / "b")
        rec2.add_mic(struct.pack("<h", 5) * 300)
        rec2.add_ai(struct.pack("<h", 6) * 100)
        rec2.close()
        wav2 = (_Path(tmp) / "b" / "replay.wav").read_bytes()
        check(struct.unpack("<I", wav2[40:44])[0] == 100 * 4,
              "揃った 100 サンプルぶんだけ書かれる（残りは失われるだけで壊れない）")


recorder_roundtrip()


async def replay_server() -> None:
    from aiohttp.test_utils import TestClient, TestServer
    import replay_session

    with tempfile.TemporaryDirectory() as tmp:
        session = _Path(tmp)
        (session / "replay.jsonl").write_text(
            '{"t": 0, "m": {"type": "utterance", "role": "user", "text": "こんにちは"}}\n',
            encoding="utf-8",
        )
        rec = rt.SessionRecorder(session)   # replay.wav を正しいヘッダで作る
        rec.add_mic(b"\x00\x00" * 10)
        rec.add_ai(b"\x00\x00" * 10)
        rec.close()

        client = TestClient(TestServer(replay_session.build_app(session)))
        await client.start_server()
        try:
            index = await (await client.get("/")).text()
            check("NOEMA_REPLAY" in index, "index にリプレイの旗が差し込まれる")
            check(index.find("NOEMA_REPLAY") < index.find('src="/static/app.js'),
                  "旗は app.js の読み込みより前にある")
            events = await client.get("/replay/events")
            check(events.status == 200 and "こんにちは" in await events.text(),
                  "記録されたメッセージが配られる")
            audio = await client.get("/replay/audio")
            check(audio.status == 200, "音声（replay.wav）が配られる")
            missing = await client.get("/media/no-such.png")
            check(missing.status == 404, "無い画像は 404（画面は 📎 で続行）")
            theme = await client.get("/theme")
            check(theme.status == 200, "テーマも本番と同じに配られる")
        finally:
            await client.close()


asyncio.run(replay_server())


async def gaze_recording() -> None:
    """ユーザーのカーソル注視（set_gaze）が記録され、再生用イベントになる。"""
    from thoughtspace.server import ThoughtspaceServer

    recorded: list[dict] = []

    class Rec:
        def note_event(self, message: dict) -> None:
            recorded.append(message)

    seen: list[dict] = []

    async def handler(message: dict) -> None:
        seen.append(message)

    srv = ThoughtspaceServer.__new__(ThoughtspaceServer)
    srv._on_client_message = handler
    srv._verbose = False
    srv.recorder = Rec()

    await srv._dispatch(json.dumps({
        "type": "control", "action": "set_gaze",
        "target": {"kind": "reference", "label": "動画X", "summary": ""},
    }))
    await srv._dispatch(json.dumps({
        "type": "control", "action": "set_reasoning_effort", "value": "low",
    }))
    check(len(recorded) == 1 and recorded[0]["type"] == "user_gaze"
          and recorded[0]["target"]["label"] == "動画X",
          "set_gaze だけが user_gaze として記録される（他の操作は記録しない）")
    await srv._dispatch(json.dumps({
        "type": "control", "action": "set_gaze", "target": None,
    }))
    check(recorded[-1]["target"] is None, "注視が外れたことも記録される（再生で消灯できる）")
    check(len(seen) == 3, "記録してもすべての操作は上位ハンドラへそのまま届く")

    srv.recorder = None
    await srv._dispatch(json.dumps({
        "type": "control", "action": "set_gaze", "target": {"kind": "concept", "label": "x"},
    }))
    check(len(seen) == 4, "記録なし（--record 無し）でも従来どおり動く")


asyncio.run(gaze_recording())

# ----------------------------------------------------------------------
print("長い注視への能動的な声かけ")


async def long_gaze() -> None:
    graph = Thoughtspace()
    control = rt.SessionControl("low", "(base)", graph)
    control.GAZE_ASK_DWELL_SEC = 0.05          # テストでは縮める
    notes: list[str] = []

    async def note(text: str) -> None:
        notes.append(text)

    control.set_note(note)

    paper = {"kind": "reference", "label": "Augmented Human", "sub": "論文", "summary": ""}
    await control.handle({"type": "control", "action": "set_gaze", "target": paper})
    await asyncio.sleep(0.15)
    check(len(notes) == 1 and "Augmented Human" in notes[0] and "気になりますか" in notes[0],
          "同じ対象を指し続けると、AI から水を向ける通知が入る")
    check("論文" in notes[0], "対象の種別（論文・動画…）が声かけに入る")

    # 指し続けても同じ対象には二度と訊かない
    await control.handle({"type": "control", "action": "set_gaze", "target": None})
    await control.handle({"type": "control", "action": "set_gaze", "target": dict(paper)})
    await asyncio.sleep(0.15)
    check(len(notes) == 1, "同じ対象に繰り返し訊かない")

    # 通過（dwell 前に外れた）では訊かない
    control._gaze_asked.clear()
    control._last_gaze_ask = 0.0
    video = {"kind": "reference", "label": "NLSデモ", "sub": "動画", "summary": ""}
    await control.handle({"type": "control", "action": "set_gaze", "target": video})
    await control.handle({"type": "control", "action": "set_gaze", "target": None})
    await asyncio.sleep(0.15)
    check(len(notes) == 1, "指し続ける前に外れたら声をかけない（通過は興味ではない）")

    # 最小間隔の中では別の対象でも連発しない
    await control.handle({"type": "control", "action": "set_gaze", "target": video})
    await asyncio.sleep(0.15)
    check(len(notes) == 2, "別の対象なら（間隔が空いていれば）また声をかける")
    chip = {"kind": "peripheral", "label": "分散認知", "summary": ""}
    await control.handle({"type": "control", "action": "set_gaze", "target": chip})
    await asyncio.sleep(0.15)
    check(len(notes) == 2, "最小間隔の中では連発しない（鬱陶しさは共同注視の感覚を壊す）")

    # ピンした論点との関連指摘: instructions に「あなたの側から指摘」の指示が載る
    graph.apply_extraction({"concepts": [{"label": "身体拡張", "importance": 0.7}]})
    graph.toggle_node_pin(graph.resolve("身体拡張"))
    text = control.compose_instructions()
    check("ピンされている" in text and "関連を指摘" in text,
          "ピンした論点との関連を AI から指摘する指示が instructions に載る")
    # ピンはユーザーの操作のみ（AI・システムはピンしない）。一覧に無いものを
    # 「ピンされている」と言わせない禁止則が常に載る（実在しないピンを口に
    # する事故が実際に報告された）。
    check("ピンはユーザーのクリック操作だけ" in text and "禁止" in text,
          "「一覧に無いピンを口にしない」禁止則が instructions に載る")
    # ピンが1つも無いときは「無い」と明示される（幻のピンの言及を防ぐ）
    graph.toggle_node_pin(graph.resolve("身体拡張"))   # 外す
    text2 = control.compose_instructions()
    check("ピンされている論点はいまありません" in text2,
          "ピンが無いときは「無い」と明示される")
    check("ピンはユーザーのクリック操作だけ" in text2,
          "禁止則はピンの有無によらず載る")
    graph.toggle_node_pin(graph.resolve("身体拡張"))   # 戻す（後続テストのため）


asyncio.run(long_gaze())

# ----------------------------------------------------------------------
print("沈黙の継ぎ穂（ユーザーも AI も黙ったら AI から話を継ぐ）")


async def silence_prompt() -> None:
    graph = Thoughtspace()
    control = rt.SessionControl("low", "(base)", graph, silence_prompt_sec=10.0)
    notes: list[str] = []

    async def note(text: str) -> None:
        notes.append(text)

    control.set_note(note)
    t = 1000.0

    # まだ一言も聞いていない間は口火を切らない（挨拶は別経路）
    check(control.silence_prompt_due(t + 100) is None, "ユーザーが一度も喋る前は継がない")

    # ユーザーが喋って止まり、AI が答えて鳴り終わった → 10 秒で継ぐ
    await control.note_user_speaking(True)
    await control.note_user_speaking(False)
    control._last_user_end = t
    await control.note_agent_speaking(True)
    await control.note_agent_speaking(False)
    control._last_agent_end = t + 5
    check(control.silence_prompt_due(t + 14) is None, "沈黙が閾値に届く前は継がない")
    check(control.silence_prompt_due(t + 15.5) is not None, "AI の声が止まってから閾値を過ぎたら継ぐ")
    check(await control.maybe_prompt_silence(t + 15.5), "継ぎ穂の通知が入る")
    check(len(notes) == 1 and "自分から短く話を継いで" in notes[0] and "黙っていますね" in notes[0],
          "通知は『自分から継ぐ・沈黙そのものに触れない』を指示する")
    check("10秒" in notes[0] or "11秒" in notes[0], "沈黙の長さ（AI の声が止まってから）が通知に入る")

    # 返事が無ければ待ちは伸び（×1.8）、2回で止まる
    check(control.silence_prompt_due(t + 15.5 + 12) is None, "2回目は最初の間隔では継がない（バックオフ）")
    check(await control.maybe_prompt_silence(t + 15.5 + 19), "伸びた間隔を過ぎたら2回目を継ぐ")
    check(len(notes) == 2, "2回目の通知")
    check(control.silence_prompt_due(t + 500) is None, "返事が無いまま3回目は継がない（独り言にしない）")

    # ユーザーが口を開けば数え直し
    await control.note_user_speaking(True)
    await control.note_user_speaking(False)
    control._last_user_end = t + 600
    check(control.silence_prompt_due(t + 611) is not None, "ユーザーが喋れば継ぎ穂は復活する")

    # 会話が成立していない・何かが動いている間は継がない
    control.mic_muted = True
    check(control.silence_prompt_due(t + 611) is None, "マイクミュート中は継がない")
    control.mic_muted = False
    control.paused = True
    check(control.silence_prompt_due(t + 611) is None, "一時停止中は継がない")
    control.paused = False
    control.user_speaking = True
    check(control.silence_prompt_due(t + 611) is None, "ユーザーの発話中は継がない")
    control.user_speaking = False
    control._agent_speaking = True
    check(control.silence_prompt_due(t + 611) is None, "AI の声が鳴っている間は継がない")
    control._agent_speaking = False
    control.response_active = lambda: True
    check(control.silence_prompt_due(t + 611) is None, "表の応答の生成中は継がない")
    control.response_active = lambda: False
    control._video_playing = True
    check(control.silence_prompt_due(t + 611) is None, "動画の再生中は継がない")
    control._video_playing = False

    class Closer:
        _closing = True

    control.set_closer(Closer())
    check(control.silence_prompt_due(t + 611) is None, "終了処理中は継がない")
    control.set_closer(None)
    check(control.silence_prompt_due(t + 611) is not None, "阻む条件が晴れれば継ぐ")

    # 無効化
    off = rt.SessionControl("low", "(base)", graph, silence_prompt_sec=0)
    off.set_note(note)
    off._last_user_end = t
    check(off.silence_prompt_due(t + 999) is None, "silence_prompt_sec=0 で無効")

    # 英語
    en = rt.SessionControl("low", "(base)", graph, language="en", silence_prompt_sec=10.0)
    en.set_note(note)
    en._last_user_end = t
    check(await en.maybe_prompt_silence(t + 20) and "silent for about" in notes[-1],
          "英語セッションでは通知も英語")


asyncio.run(silence_prompt())

# ----------------------------------------------------------------------
print("会議への参加のしかた（--participation voice / text / silent）")
import argparse as _argparse
import tempfile as _tempfile
from pathlib import Path as _Path


def _ns(**over):
    base = dict(
        reasoning_effort="low", search=True, condition="c3", ui=True,
        transcription_model="gpt-4o-mini-transcribe", lang="ja",
        turn_detection="server_vad", vad_threshold=0.5, silence_ms=700,
        voice="cedar", participation="voice",
    )
    base.update(over)
    return _argparse.Namespace(**base)


def _session(ns):
    return rt.build_session_update(ns, "(base)")["session"]


voice_s = _session(_ns())
check(voice_s["output_modalities"] == ["audio"], "voice: 音声モダリティ")
check(voice_s["audio"]["input"]["turn_detection"]["create_response"] is True,
      "voice: VAD が応答を作る")
text_s = _session(_ns(participation="text"))
check(text_s["output_modalities"] == ["text"], "text: 応答はテキストで返す（音声を作らせない）")
check(text_s["audio"]["input"]["turn_detection"]["create_response"] is True,
      "text: VAD は応答を作る（テキストで返事する）")
silent_s = _session(_ns(participation="silent"))
check(silent_s["output_modalities"] == ["text"], "silent: 万一の応答もテキスト")
check(silent_s["audio"]["input"]["turn_detection"]["create_response"] is False,
      "silent: VAD は応答を作らない（転写だけ届く）")
check("transcription" in silent_s["audio"]["input"], "silent: 転写は生きている（地図の材料）")
sem_s = _session(_ns(participation="silent", turn_detection="semantic_vad"))
check(sem_s["audio"]["input"]["turn_detection"]["create_response"] is False,
      "silent: semantic_vad でも応答を作らない")


async def _gate_case():
    class Inner:
        def __init__(self):
            self.sent = []
            self.closed = False
            self.extra = "attr"

        async def send(self, raw):
            self.sent.append(json.loads(raw))

        async def close(self):
            self.closed = True

        def __aiter__(self):
            async def gen():
                yield json.dumps({"type": "response.created"})
            return gen()

    inner = Inner()
    gate = rt.ResponseGate(inner)
    await gate.send(json.dumps({"type": "response.create"}))
    await gate.send(json.dumps({"type": "conversation.item.create", "item": {}}))
    await gate.send(json.dumps({"type": "session.update", "session": {}}))
    await gate.send(json.dumps({"type": "response.cancel"}))
    types = [m["type"] for m in inner.sent]
    check("response.create" not in types, "ResponseGate: response.create は落とす")
    check(types == ["conversation.item.create", "session.update", "response.cancel"],
          f"ResponseGate: 差し込み・session.update・cancel は通す (実際: {types})")
    check(gate.dropped == 1, "ResponseGate: 落とした数を数える")
    received = [json.loads(raw) async for raw in gate]
    check(received == [{"type": "response.created"}], "ResponseGate: 受信の反復は素通し")
    await gate.close()
    check(inner.closed and gate.extra == "attr", "ResponseGate: close と属性は委譲")

    # 全ブリッジが同じ代理を受け取るので、_inject の response.create も落ちる
    graph = Thoughtspace()

    class Searcher:
        async def search(self, query, *a, **k):
            return {"summary": "x", "findings": [], "sources": []}

    bridge = rt.SearchBridge(Searcher(), graph, lambda m: asyncio.sleep(0))
    bridge.attach(gate)
    await bridge._inject("【システム通知 / 読み上げ禁止】テスト")
    types = [m["type"] for m in inner.sent]
    check(types.count("response.create") == 0 and "conversation.item.create" in types[-1:],
          "silent: 完了通知は差し込まれるが発話はさせない")


asyncio.run(_gate_case())


async def _chat_case():
    with _tempfile.TemporaryDirectory() as tmp:
        path = _Path(tmp) / "chat.log"
        relay = rt.ChatRelay(file_path=path)
        check(relay.sinks() == ["screen", "file"], "ChatRelay: 出口は画面＋ファイル")
        await relay.post("  ひとつめの論点は\n 可視化です。 ")
        await relay.post("")
        lines = path.read_text(encoding="utf-8").splitlines()
        check(len(lines) == 1 and lines[0].endswith("ひとつめの論点は 可視化です。"),
              f"ChatRelay: 1投稿1行・改行は空白に・空は書かない (実際: {lines})")
        check(relay.posted == ["ひとつめの論点は 可視化です。"], "ChatRelay: 投稿を記憶")
        relay.post_later("二つめ")
        await asyncio.sleep(0.05)
        check(len(path.read_text(encoding="utf-8").splitlines()) == 2,
              "ChatRelay: post_later は待たずに後で書く")
    zoom = rt.ChatRelay(zoom=True)
    script = zoom.zoom_script('引用 "x" と \\ 記号')
    check('set the clipboard to "引用 \\"x\\" と \\\\ 記号"' in script,
          "ChatRelay: AppleScript の文字列を正しく引用する")
    check('keystroke "v" using command down' in script and "key code 36" in script,
          "ChatRelay: 貼り付け（⌘V）→ Return で送る（keystroke は非 ASCII を落とす）")


asyncio.run(_chat_case())

graph = Thoughtspace()
text_ctrl = rt.SessionControl("low", "(base)", graph, participation="text")
voice_ctrl = rt.SessionControl("low", "(base)", graph)
silent_ctrl = rt.SessionControl("low", "(base)", graph, participation="silent")
check(text_ctrl.state()["participation"] == "text", "control_state に participation が載る")
check("会議のテキスト参加" in text_ctrl.compose_instructions(),
      "text: 発言規律（短く・選んで・皆さんと呼ぶ）が instructions に入る")
check("会議のテキスト参加" not in voice_ctrl.compose_instructions(),
      "voice: 発言規律は入らない（従来どおり）")
check("会議のテキスト参加" not in silent_ctrl.compose_instructions(),
      "silent: 発言しないので規律も入らない")
c1_text = rt.SessionControl("low", "(base)", graph, condition="c1", participation="text")
check("会議のテキスト参加" in c1_text.compose_instructions(), "c1 でもテキスト参加の規律は入る")
en_text = rt.SessionControl("low", "(base)", graph, language="en", participation="text")
composed = en_text.compose_instructions()
check(composed.index("会議のテキスト参加") < composed.index(rt.ENGLISH_MODE.strip()[:20]),
      "英語宣言は規律より後（最後）に置く")
bad = rt.SessionControl("low", "(base)", graph, participation="whisper")
check(bad.participation == "voice", "不正な値は voice に落ちる")

print("出力ストリームの死活監視と、保留された発話の再送")


def stream_watchdog() -> None:
    player = rt.AudioPlayer()

    class DeadStream:
        aborted = False

        def abort(self) -> None:
            DeadStream.aborted = True

        def close(self) -> None:
            pass

    restarted = []
    player._stream = DeadStream()
    player.start = lambda: restarted.append(True)   # 実デバイスは開かない

    player._last_callback = time.monotonic()
    check(player.ensure_alive() is False, "脈があるうちは開き直さない")
    player._last_callback = time.monotonic() - 10
    check(player.ensure_alive() is True and restarted and DeadStream.aborted,
          "コールバックが止まっていたらストリームを開き直す")
    player._stream = None
    check(player.ensure_alive() is False, "ストリームが無ければ何もしない")


stream_watchdog()


async def pending_speech() -> None:
    class WS:
        def __init__(self) -> None:
            self.sent: list[str] = []

        async def send(self, payload: str) -> None:
            self.sent.append(payload)

    class Bridge:
        def __init__(self) -> None:
            self._response_active = False
            self.user_speaking = False
            self.video_playing = False
            self.audio_active = lambda: False
            self.pending_speak = False
            self._ws = WS()

    a = Bridge()
    b = Bridge()
    check(await rt.flush_pending_speech((a, None, b)) is False,
          "保留が無ければ何も送らない")

    a.pending_speak = True
    a.audio_active = lambda: True
    check(await rt.flush_pending_speech((a, b)) is False and not a._ws.sent,
          "音が鳴っている間は送らない（保留のまま）")

    a.audio_active = lambda: False
    b.pending_speak = True
    check(await rt.flush_pending_speech((a, b)) is True,
          "条件が晴れたら response.create を送る")
    check(len(a._ws.sent) == 1 and '"response.create"' in a._ws.sent[0],
          "送るのは response.create 1回だけ")
    check(not a.pending_speak and not b.pending_speak,
          "1つの応答が文脈を全部拾うので、保留は全ブリッジまとめて下ろす")


asyncio.run(pending_speech())


async def generated_files() -> None:
    import tempfile
    from pathlib import Path as P

    with tempfile.TemporaryDirectory() as tmp:
        current = P(tmp) / "cur"
        previous = P(tmp) / "prev"
        current.mkdir()
        previous.mkdir()
        (previous / "note.md").write_text("old", encoding="utf-8")
        (current / "intro.md").write_text("x" * 2048, encoding="utf-8")
        (current / "log.md").write_text("log", encoding="utf-8")   # 除外対象
        os_now = time.time()
        import os as _os
        _os.utime(previous / "note.md", (os_now - 3600, os_now - 3600))
        _os.utime(current / "intro.md", (os_now, os_now))

        control = rt.SessionControl("low", "(base)", Thoughtspace())
        control.set_generated_dirs(current, previous)

        # 黒板には常時載せない（状態で埋めない。必要になった時点で調べる）
        check("保存済みのファイル" not in control.compose_instructions(),
              "ファイル一覧は instructions に常時載せない")

        text = control.generated_files_text()
        check("保存済みのファイル（新しい順" in text, "list_files がファイル一覧を返す")
        check(text.index("intro.md") < text.index("note.md"),
              "新しい順に並ぶ（「一番新しいファイル」に答えられる）")
        check("2KB" in text, "サイズが載る")
        check("今回・" in text and "前回・" in text, "どのセッションの生成物かが分かる")
        check("log.md" not in text,
              "追記され続ける log.md は載せない（常に最新になって答えを乗っ取る）")

        # function call は即答（ローカルの listdir なので2段構えにしない）
        class WS:
            def __init__(self):
                self.sent = []

            async def send(self, payload):
                self.sent.append(payload)

        ws = WS()
        control.attach(ws)
        await control.handle_files_call("call-1")
        joined = " ".join(ws.sent)
        check("intro.md" in joined and '"response.create"' in joined,
              "list_files は一覧を即座に返し、そのまま答えさせる")
        check(any(t["name"] == "list_files" for t in rt.condition_tools("c3")),
              "list_files が c3 のツール一覧に載る")
        check(all(t["name"] != "list_files" for t in rt.condition_tools("c1")),
              "c1 では渡さない（画面系と同じ扱い）")


asyncio.run(generated_files())


async def svg_graphics():
    """draw_graphic（裏の作図役・SVG）の契約。

    - svg_is_safe: スクリプト・外部参照を含む図は表示しない（決定的な検査）
    - present_graphic: 安全な図だけを show_svg で配信し、保存用に記録する
    - GraphicArtist: 2段構え（即 ack → 裏で作図 → 差し込み）と抑制フラグ
    """
    from thoughtspace.engine import svg_is_safe

    clean = '<svg viewBox="0 0 10 10"><rect width="5" height="5" fill="#fff"/></svg>'
    check(svg_is_safe(clean), "素の SVG は通る")
    check(svg_is_safe('<svg viewBox="0 0 1 1"><use href="#a"/>'
                      '<image href="data:image/png;base64,AA=="/></svg>'),
          "内部参照（#id）と data URI の画像は通る")
    check(not svg_is_safe('<svg><script>alert(1)</script></svg>'), "script は弾く")
    check(not svg_is_safe('<svg onload="x()" viewBox="0 0 1 1"></svg>'),
          "イベント属性は弾く")
    check(not svg_is_safe('<svg><foreignObject></foreignObject></svg>'),
          "foreignObject（HTML の埋め込み口）は弾く")
    check(not svg_is_safe('<svg><image href="https://x/y.png"/></svg>'),
          "外部への参照は弾く")
    check(not svg_is_safe('<svg><rect style="fill:url(https://x)"/></svg>'),
          "外部 url() も弾く")
    check(not svg_is_safe('<div>hi</div>'), "svg 以外のルートは弾く")

    sent = []

    async def capture(message):
        sent.append(message)

    engine = ThoughtspaceEngine(Thoughtspace(), FakeExtractor([]), broadcast=capture)
    check(await engine.present_graphic("年表", clean), "安全な図は表示できる")
    shown = [m for m in sent if m.get("type") == "show_svg"]
    check(len(shown) == 1 and shown[0]["title"] == "年表" and shown[0]["svg"] == clean,
          "図が show_svg で画面へ配信される")
    check(engine.graphics == [{"title": "年表", "svg": clean}],
          "描いた図は保存用（summary.md の media/）に記録される")
    check(not await engine.present_graphic("危険", '<svg><script>x</script></svg>'),
          "危険な図は表示せず False を返す")
    check(len([m for m in sent if m.get("type") == "show_svg"]) == 1
          and len(engine.graphics) == 1,
          "危険な図は配信も記録もしない")

    # ブリッジの2段構え: 即 ack → 裏の作図 → 完了の差し込み
    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, payload):
            self.sent.append(payload)

    artist = rt.GraphicArtist("key", "gpt-test", engine, Thoughtspace(), capture)
    ws = WS()
    artist.attach(ws)

    await artist.handle_function_call(
        "c-empty", json.dumps({"title": "t", "description": ""}))
    check("空です" in ws.sent[0] and not artist._tasks,
          "description が空なら言い直させ、裏のタスクは作らない")

    async def fake_draw(title, description):
        return clean, "1970年代から現在までの流れ"

    artist._draw = fake_draw
    ws.sent.clear()
    await artist.handle_function_call(
        "c-draw", json.dumps({"title": "BMI の年表", "description": "年表を描いて"}))
    check("渡しました" in ws.sent[0] and '"response.create"' in ws.sent[1],
          "function call には即座に ack を返して喋らせる（作図は待たない）")
    await asyncio.gather(*list(artist._tasks))
    shown = [m for m in sent if m.get("type") == "show_svg"]
    check(len(shown) == 2 and shown[-1]["title"] == "BMI の年表",
          "作図の完了で図が画面へ流れる")
    tasks = [m for m in sent if m.get("type") == "task" and m.get("label") == "図の作成"]
    check(len(tasks) == 2 and tasks[0]["state"] == "start"
          and tasks[-1]["state"] == "done" and tasks[0]["model"] == "gpt-test",
          "進行が #tasks にモデル名つきで出る")
    joined = " ".join(ws.sent)
    check("【システム通知" in joined and "表示済み" in joined,
          "完了は読み上げ禁止の地の文で差し込まれる")
    check(joined.count('"response.create"') == 2 and not artist.pending_speak,
          "抑制フラグが立っていなければ完了を発話させる")

    # 前の応答の音が鳴っている間は response.create を送らず、保留にする
    artist2 = rt.GraphicArtist("key", "gpt-test", engine, Thoughtspace(), capture)
    ws2 = WS()
    artist2.attach(ws2)
    artist2._draw = fake_draw
    artist2.audio_active = lambda: True
    await artist2.handle_function_call(
        "c-hold", json.dumps({"title": "図", "description": "何か"}))
    await asyncio.gather(*list(artist2._tasks))
    check(" ".join(ws2.sent).count('"response.create"') == 1 and artist2.pending_speak,
          "音が鳴っている間の完了は差し込みだけにして保留する（ack の1回のみ）")

    # ツールの配布と、描き分けの優先（theme.yaml の session.diagram_style）
    check(any(t["name"] == "draw_graphic" for t in rt.condition_tools("c3")),
          "draw_graphic が c3 のツール一覧に載る")
    check(all(t["name"] != "draw_graphic" for t in rt.condition_tools("c1")),
          "c1 では渡さない")
    check(all(t["name"] != "draw_graphic" for t in rt.condition_tools("c2")),
          "c2 では渡さない（描き分けの節も差し込まない）")
    control_svg = rt.SessionControl("low", "(base)", Thoughtspace(),
                                    diagram_style="svg")
    text = control_svg.compose_instructions()
    check("SVG の作図役が主" in text, "svg 優先の描き分けが instructions に載る")
    control_default = rt.SessionControl("low", "(base)", Thoughtspace())
    check("Mermaid が主" in control_default.compose_instructions(),
          "既定は mermaid 優先")
    control_c1 = rt.SessionControl("low", "(base)", Thoughtspace(), condition="c1")
    check("描き分け" not in control_c1.compose_instructions(),
          "c1 には描き分けの節を差し込まない（道具が無い）")


asyncio.run(svg_graphics())

# ----------------------------------------------------------------------
print("影の思考層が SVG 図を自分から提案する（絵で見せた方が伝わる場面）")


async def shadow_graphics() -> None:
    class Eng:
        transcript = [("user", "BMI 研究の歴史を整理したい"), ("assistant", "はい")]
        graphics = [{"title": "既出の図", "svg": "<svg/>"}]
        diagrams: list = []
        tables: list = []

    class WS:
        def __init__(self):
            self.sent = []

        async def send(self, payload):
            self.sent.append(payload)

    class Artist:
        def __init__(self):
            self.calls = []
            self._busy = False

        def busy(self):
            return self._busy

        def draw(self, title, description):
            self.calls.append((title, description))
            return True

    async def noop(_msg):
        pass

    shadow = rt.ShadowBridge("key", "gpt-test", Eng(), Thoughtspace(), noop)
    ws = WS()
    shadow.attach(ws)
    artist = Artist()
    shadow.artist = artist

    check("既出の図" in shadow._screen_text(),
          "すでに出した説明図・表の題が入力に載る（同じ趣旨を重ねない材料）")
    check("graphic" in rt.SHADOW_SCHEMA["properties"] and "graphic" in rt.SHADOW_SCHEMA["required"],
          "スキーマに graphic（title/description）がある")

    answer = {"memo": "Utah array は1990年代。",
              "graphic": {"title": "BMI の年表", "description": "1970→2025 の時間軸に主要な出来事"}}

    async def fake_ask(_text):
        return answer

    shadow._ask = fake_ask
    await shadow._run("BMI の歴史を時間軸で見たい")
    check(artist.calls == [("BMI の年表", "1970→2025 の時間軸に主要な出来事")],
          "提案された図は作図役へ直接渡る（表のモデルを介さない＝live でも出る）")
    joined = " ".join(ws.sent)
    check("Utah array" in joined and "描かせ始めました" in joined and "BMI の年表" in joined,
          "思考メモに『図を描かせ始めた』の補足が付く（表は一言添えて待てる）")
    check("draw_graphic を重ねて呼ばない" in joined, "表に重ねて呼ばせない")

    # 最小間隔の中では描かせない
    ws.sent.clear()
    await shadow._run("次の話")
    check(len(artist.calls) == 1, "最小間隔の中では2枚目を描かせない（洪水にしない）")
    check(ws.sent and "描かせ始めました" not in ws.sent[-1], "描かせていないときは補足も付かない")

    # 間隔が空いても、作図中なら重ねない
    shadow._last_graphic_at = 0.0
    artist._busy = True
    await shadow._run("また次の話")
    check(len(artist.calls) == 1, "作図が走っている最中は重ねて頼まない")
    artist._busy = False

    # 空の提案は何もしない・memo だけ差し込む
    answer = {"memo": "メモのみ", "graphic": {"title": "", "description": ""}}
    ws.sent.clear()
    await shadow._run("メモだけの発話")
    check(len(artist.calls) == 1 and ws.sent and "メモのみ" in ws.sent[-1],
          "graphic が空ならメモだけ差し込む")

    # memo が空でも図の提案があれば、その補足だけを差し込む
    answer = {"memo": "", "graphic": {"title": "座標図", "description": "2軸"}}
    ws.sent.clear()
    await shadow._run("図だけ")
    check(len(artist.calls) == 2 and ws.sent and "座標図" in ws.sent[-1],
          "メモが無くても図の提案だけで作図が始まり、表に知らされる")

    # 作図役が結ばれていなければ黙って無視
    shadow.artist = None
    shadow._last_graphic_at = 0.0
    await shadow._run("作図役なし")
    check(len(artist.calls) == 2, "作図役が無い構成では提案を黙って捨てる")

    # GraphicArtist.draw / busy の契約
    sent: list = []

    async def capture(msg):
        sent.append(msg)

    class Eng2:
        async def present_graphic(self, title, svg):
            return True

    real = rt.GraphicArtist("key", "gpt-test", Eng2(), Thoughtspace(), capture)
    check(not real.draw("t", "何か"), "ws 未接続では描き始めない")
    real.attach(WS())

    async def slow(_t, _d):
        await asyncio.sleep(0.05)
        return "", ""

    real._draw = slow
    check(real.draw("t", "何か") and real.busy(), "draw は裏のタスクを作り busy になる")
    await asyncio.gather(*list(real._tasks))
    check(not real.busy(), "終われば busy が下りる")


asyncio.run(shadow_graphics())

# ----------------------------------------------------------------------
print()
if FAILURES:
    print(f"{len(FAILURES)} 件失敗:")
    for message in FAILURES:
        print(f"  - {message}")
    sys.exit(1)
print("すべて通過")
