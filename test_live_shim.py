#!/usr/bin/env python3
"""LiveShim(GPT-Live ⇄ Realtime の翻訳シム)のテスト。API 不要・数秒。

検査するのは翻訳の契約:
- マイク音声の転送 / 出力音声の転送と位置カウント
- 応答の外の無音フレームは転送しない・有音で response.created を合成
  (転写の先行が負の短い返事でも、音声が旧応答 id に紐付かない)
- 出力転写の保留(音声位置 >= start_ms まで)と到着順の解放
- 入力転写からの speech_started / stopped / completed の合成
- 応答ライフサイクル(response.created / done)の合成
- **barge-in で応答を確定させる**(開けたままにすると、直後の AI の返事が
  旧 id のまま届いて receive_events の stale 判定で捨てられ、「割り込むと
  AI が黙る」になる——実際に報告された)
- 委譲 → search_web の function call 合成、結果の commentary 紐付け
- 黒板(session.update の instructions)の行 diff → thinking.append
- 締めの原稿(response.create の instructions)→ commentary.append
"""

import asyncio
import base64
import json
import sys

from live_frontend import (LiveShim, LiveStartError, BYTES_PER_MS,
                           LIVE_SPEAKING_GUIDANCE, live_instructions)

PASS = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS
    if cond:
        PASS += 1
        print(f"  ok: {name}")
    else:
        print(f"  NG: {name} {detail}")
        sys.exit(1)


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self) -> None:
        pass


def drain(shim: LiveShim) -> list[dict]:
    out = []
    while not shim._queue.empty():
        item = shim._queue.get_nowait()
        if item is not None:
            out.append(json.loads(item))
    return out


def audio_delta(ms: int, voiced: bool = False) -> dict:
    pattern = b"\x10\x27" if voiced else b"\x00\x00"   # 0x2710 = 10000(有音)
    return {"type": "session.output_audio.delta",
            "delta": base64.b64encode(pattern * (ms * BYTES_PER_MS // 2)).decode()}


async def main() -> None:
    clock = [100.0]
    shim = LiveShim(search_enabled=True, clock=lambda: clock[0])
    ws = FakeWS()
    shim._ws = ws

    print("[1] マイク音声の転送")
    await shim.send(json.dumps({"type": "input_audio_buffer.append", "audio": "QUJD"}))
    ok("session.input_audio.append に翻訳", ws.sent[-1]["type"] == "session.input_audio.append"
       and ws.sent[-1]["audio"] == "QUJD")

    print("[2] 応答外はプリロール・有音で応答開始・ジッタバッファ")
    shim.handle_live_event(audio_delta(100, voiced=False))
    events = drain(shim)
    ok("応答の外では即時転送しない(プリロールに持ち置く)", events == [],
       f"got {events}")
    ok("位置は無音でも進む", shim.out_pos_ms == 100, f"got {shim.out_pos_ms}")
    shim.handle_live_event(audio_delta(100, voiced=True))
    events = drain(shim)
    ok("有音で response.created を合成",
       events[0]["type"] == "response.created", f"got {events}")
    ok("プリロール込みで貯まる(100+100 < 300 でまだ転送しない)",
       not any(e["type"] == "response.output_audio.delta" for e in events))
    shim.handle_live_event(audio_delta(300, voiced=True))   # 貯まった → 一括転送
    events = drain(shim)
    audio = [e for e in events if e["type"] == "response.output_audio.delta"]
    ok("プリロールも含めてまとめて転送(立ち上がりが欠けない)",
       len(audio) == 3 and audio[0]["response_id"] == "live-1", f"got {len(audio)}")
    ok("位置 500ms", shim.out_pos_ms == 500)
    # 古いプリロール(0.8 秒超)は次の応答に混ぜない(前の発話の尻尾の再生防止)
    clock[0] += 3.0
    shim.tick(clock[0])          # 応答を閉じる
    drain(shim)
    shim.handle_live_event(audio_delta(100, voiced=False))   # 古くなる無音
    clock[0] += 2.0
    shim.handle_live_event(audio_delta(300, voiced=True))
    events = drain(shim)
    audio = [e for e in events if e["type"] == "response.output_audio.delta"]
    ok("古いプリロールは混ぜない(新しい応答は自分のフレームだけ)",
       len(audio) == 1, f"got {len(audio)}")

    print("[3] 転写の保留と解放(現在位置から)")
    base = shim.out_pos_ms
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": base + 200, "delta": "こん"})
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": base + 400, "delta": "にちは"})
    events = drain(shim)
    ok("位置未達の転写は保留",
       not any(e["type"] == "response.output_audio_transcript.delta" for e in events))
    shim.handle_live_event(audio_delta(250, voiced=True))   # 位置 base+250
    deltas = [e for e in drain(shim)
              if e["type"] == "response.output_audio_transcript.delta"]
    ok("追いついた分だけ解放", len(deltas) == 1 and deltas[0]["delta"] == "こん",
       f"got {deltas}")
    shim.handle_live_event(audio_delta(250, voiced=True))   # 位置 base+500
    deltas = [e for e in drain(shim)
              if e["type"] == "response.output_audio_transcript.delta"]
    ok("残りも順に解放", len(deltas) == 1 and deltas[0]["delta"] == "にちは")

    print("[4] 応答の終わりの合成(転写と有音の両方が静か)")
    clock[0] += 3.0
    shim.tick(clock[0])
    events = drain(shim)
    ok("transcript.done + response.done を合成",
       [e["type"] for e in events][-2:] == ["response.output_audio_transcript.done",
                                            "response.done"], f"got {events}")
    ok("確定転写は連結済み", events[-2]["transcript"] == "こんにちは")

    print("[5] 入力転写からの合成")
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "地図を"})
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 200, "delta": "見せて"})
    events = drain(shim)
    ok("入力転写の delta を転送",
       sum(1 for e in events
           if e["type"] == "conversation.item.input_audio_transcription.delta") == 2)
    ok("speech_started は即時には出ない(遅延合成)",
       not any(e["type"] == "input_audio_buffer.speech_started" for e in events))
    clock[0] += 0.6
    shim.tick(clock[0])
    events = drain(shim)
    ok("speech_started を遅延合成",
       any(e["type"] == "input_audio_buffer.speech_started" for e in events),
       f"got {events}")
    clock[0] += 1.0            # 入力が 0.9 秒以上途絶えた
    shim.tick(clock[0])
    events = drain(shim)
    ok("speech_stopped と completed を合成",
       [e["type"] for e in events][:2] == ["input_audio_buffer.speech_stopped",
                                           "conversation.item.input_audio_transcription.completed"],
       f"got {events}")
    ok("確定発話を保持", shim.last_user_text == "地図を見せて")

    print("[6] 委譲 → search_web の合成と結果の紐付け")
    shim.handle_live_event({"type": "session.delegation.created",
                            "delegation": {"id": "item_TEST1", "type": "delegation",
                                           "target": "client"}})
    events = drain(shim)
    call = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("search_web の function call を合成",
       len(call) == 1 and call[0]["name"] == "search_web"
       and "地図を見せて" in call[0]["arguments"], f"got {call}")
    await shim.send(json.dumps({"type": "conversation.item.create",
                                "item": {"type": "function_call_output",
                                         "call_id": "deleg:item_TEST1",
                                         "output": "検索を開始しました"}}))
    ok("ack は thinking(委譲は消費しない)",
       ws.sent[-1]["type"] == "session.thinking.append"
       and ws.sent[-1]["delegation_id"] is None)
    await shim.send(json.dumps({"type": "conversation.item.create",
                                "item": {"type": "message", "role": "system",
                                         "content": [{"type": "input_text",
                                                      "text": "【システム通知】結果: NLS のデモ"}]}}))
    ok("結果は commentary + delegation_id",
       ws.sent[-1]["type"] == "session.commentary.append"
       and ws.sent[-1]["delegation_id"] == "item_TEST1", f"got {ws.sent[-1]}")
    await shim.send(json.dumps({"type": "conversation.item.create",
                                "item": {"type": "message", "role": "system",
                                         "content": [{"type": "input_text",
                                                      "text": "資料を読み込みました"}]}}))
    ok("委譲なしの差し込みは thinking",
       ws.sent[-1]["type"] == "session.thinking.append"
       and ws.sent[-1]["delegation_id"] is None)

    print("[6b] responses 委譲(target=responses)は client 側で受けない")
    n_ws = len(ws.sent)
    shim.handle_live_event({"type": "session.delegation.created",
                            "delegation": {"id": "item_SRV", "type": "delegation",
                                           "target": "responses"}})
    events = drain(shim)
    ok("function call を合成しない",
       not any(e["type"] == "response.function_call_arguments.done" for e in events))
    ok("pending にも積まない・送信もしない",
       shim._pending_delegations == [] and len(ws.sent) == n_ws)

    print("[7] 黒板(instructions の行 diff)")
    shim._last_instructions = "人格\n注視: なし"
    await shim.send(json.dumps({"type": "session.update",
                                "session": {"instructions": "人格\n注視: BCI ノード"}}))
    ok("変わった行だけ thinking で注入",
       ws.sent[-1]["type"] == "session.thinking.append"
       and "注視: BCI ノード" in ws.sent[-1]["content"]
       and "人格" not in ws.sent[-1]["content"], f"got {ws.sent[-1]}")
    n = len(ws.sent)
    await shim.send(json.dumps({"type": "session.update",
                                "session": {"instructions": "人格\n注視: BCI ノード"}}))
    ok("同文は送らない", len(ws.sent) == n)

    print("[8] 締めの原稿は commentary")
    await shim.send(json.dumps({"type": "response.create",
                                "response": {"instructions": "セッションを終了します。"}}))
    ok("commentary.append に翻訳",
       ws.sent[-1]["type"] == "session.commentary.append"
       and "終了します" in ws.sent[-1]["content"])
    n = len(ws.sent)
    await shim.send(json.dumps({"type": "response.create"}))
    ok("素の response.create は破棄", len(ws.sent) == n)

    print("[9] barge-in は応答を確定させる(割り込み後の返事が捨てられない)")
    # 説明の最中: 有音で応答が開き、尻尾+遠方の保留転写がある状態を作る
    shim.handle_live_event(audio_delta(100, voiced=True))
    drain(shim)
    ok("応答が開いている", shim._response_active)
    rid_before = shim._rid()
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": shim.out_pos_ms + 100, "delta": "つづき"})
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": shim.out_pos_ms + 5000, "delta": "とおい"})
    drain(shim)
    # ユーザーが割り込む——停止語でなければ、この時点ではまだ閉じない
    # (相槌かもしれない。モデルの譲りを待つ)。「待って」等の停止語は [9b]。
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "あの、別の話なんですが"})
    events = drain(shim)
    ok("入力だけでは応答を閉じない(相槌対応)",
       shim._response_active and shim._await_yield
       and not any(e["type"] == "response.done" for e in events), f"got {events}")
    # モデルの有音が 0.6 秒止まった=譲った → ここで barge-in を確定
    clock[0] += 0.7
    shim.tick(clock[0])
    events = drain(shim)
    types = [e["type"] for e in events]
    ok("譲りを検知して確定(done が先・speech_started はまだ)",
       "response.done" in types
       and "input_audio_buffer.speech_started" not in types, f"got {types}")
    tail = [e for e in events
            if e["type"] == "response.output_audio_transcript.delta"]
    ok("尻尾(+1.5s 以内)の転写は旧応答へ出し切る",
       [e["delta"] for e in tail] == ["つづき"], f"got {tail}")
    ok("遠方の転写は捨てる・保留は空", shim._held == [])
    ok("応答は閉じた", not shim._response_active)
    # speech_started の発行待ちの間に有音・転写が来ても、新応答は開かない
    # (先に開くと speech_started がそれをキャンセル扱いにし、以降の音声が
    # 全部捨てられる——「発話が止まったまま」の回帰テスト)
    shim.handle_live_event(audio_delta(100, voiced=True))
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": shim.out_pos_ms + 50, "delta": "つぎ"})
    events = drain(shim)
    ok("待ちの間は response.created を出さない",
       not any(e["type"] == "response.created" for e in events), f"got {events}")
    # done(確定転写)が pacer から配られてから speech_started が来る——
    # 同時だと interrupt が確定発話を捨て、左パネルに AI の発言が出ない。
    clock[0] += 0.6
    shim.tick(clock[0])
    started_events = drain(shim)
    ok("speech_started は done の後に遅延合成",
       any(e["type"] == "input_audio_buffer.speech_started" for e in started_events),
       f"got {started_events}")
    # 待ちが明けた後の AI の返事(有音)→ 新しい id の新しい応答になる
    shim.handle_live_event(audio_delta(100, voiced=True))
    events = drain(shim)
    ok("返事は新しい response.created で始まる",
       events[0]["type"] == "response.created"
       and events[0]["response"]["id"] != rid_before, f"got {events}")

    print("[9b] 停止語(「ストップ」「待って」)は即座に切り、モデルの尻尾を捨てる")
    # 2026-12-23 のセッション: 「OK、OK、ストップ、ストップ」「ちょっと待って」
    # 「わかったわかった、じゃあ」にモデルが話し続けた。
    clock[0] += 3.0
    shim.tick(clock[0]); drain(shim)
    shim.handle_live_event(audio_delta(400, voiced=True))
    drain(shim)
    ok("説明中(応答が開いている)", shim._response_active)
    n_ws = len(ws.sent)
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "ちょっと待って"})
    events = drain(shim)
    types = [e["type"] for e in events]
    ok("停止語で即座に応答を閉じ、speech_started を遅らせず出す(player.flush へ)",
       "response.done" in types and "input_audio_buffer.speech_started" in types
       and not shim._response_active, f"got {types}")
    await asyncio.sleep(0); await asyncio.sleep(0)
    nudges = [m for m in ws.sent[n_ws:] if m["type"] == "session.instructions.append"]
    ok("モデルに停止を促す instructions.append を1通送る",
       len(nudges) == 1 and "割り込" in nudges[0]["content"]
       and nudges[0]["delegation_id"] is None, f"got {ws.sent[n_ws:]}")
    # モデルが止まるまでの約1秒の尻尾(有音・転写)は鳴らさない・出さない
    shim.handle_live_event(audio_delta(300, voiced=True))
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": shim.out_pos_ms, "delta": "する手法で、"})
    events = drain(shim)
    ok("停止後の尻尾の音声・転写は捨てる(新応答も開かない)",
       events == [] and not shim._response_active and shim._held == [], f"got {events}")
    # 無音が 0.6 秒続けば解除され、その後の本物の返事は普通に鳴る
    clock[0] += 0.7
    shim.handle_live_event(audio_delta(100, voiced=False))
    ok("無音で尻尾の抑止を解く", shim._suppress_until is None)
    clock[0] += 1.5
    shim.tick(clock[0]); drain(shim)          # 入力の終わり(speech_stopped)
    shim.handle_live_event(audio_delta(400, voiced=True))
    events = drain(shim)
    ok("その後の返事は新しい応答として鳴る",
       any(e["type"] == "response.created" for e in events), f"got {events}")
    clock[0] += 3.0
    shim.tick(clock[0]); drain(shim)

    print("[9c] 停止語でなくても、割り込みが続くのにモデルが譲らなければ促す(応答ごとに1回)")
    clock[0] += 20.0                           # 促しの間隔(15秒)を空ける
    shim.handle_live_event(audio_delta(400, voiced=True))
    drain(shim)
    n_ws = len(ws.sent)
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "いや、それよりも別の論点ですが"})
    drain(shim)
    ok("長い割り込みでもまず 1 秒はモデルの譲りを待つ(即座には促さない)",
       shim._response_active and shim._await_yield and shim._nudge_due is not None)
    clock[0] += 0.5
    shim.handle_live_event(audio_delta(400, voiced=True))   # モデルは話し続けている
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "、こちらの話を"})
    shim.tick(clock[0]); drain(shim)
    await asyncio.sleep(0); await asyncio.sleep(0)
    ok("1 秒前は送らない",
       not any(m["type"] == "session.instructions.append" for m in ws.sent[n_ws:]))
    clock[0] += 0.6
    shim.handle_live_event(audio_delta(400, voiced=True))
    shim.tick(clock[0]); drain(shim)
    await asyncio.sleep(0); await asyncio.sleep(0)
    nudges = [m for m in ws.sent[n_ws:] if m["type"] == "session.instructions.append"]
    ok("1 秒たっても譲らなければ促す", len(nudges) == 1, f"got {ws.sent[n_ws:]}")
    ok("応答は(譲りを待って)まだ閉じない——ローカルで切るのは停止語だけ",
       shim._response_active)
    # モデルが譲ったら従来どおり確定。同じ応答で二度は促さない
    clock[0] += 0.7
    shim.tick(clock[0]); events = drain(shim)
    ok("譲りで確定", any(e["type"] == "response.done" for e in events))
    await asyncio.sleep(0)
    ok("促しは応答ごとに 1 回",
       sum(1 for m in ws.sent[n_ws:] if m["type"] == "session.instructions.append") == 1)
    clock[0] += 3.0
    shim.tick(clock[0]); drain(shim)

    print("[10] ユーザー発話中は文脈 append を保留する")
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "えっと考え中です"})
    drain(shim)
    n_ws = len(ws.sent)
    await shim.send(json.dumps({"type": "conversation.item.create",
                                "item": {"type": "message", "role": "system",
                                         "content": [{"type": "input_text",
                                                      "text": "検索結果が届きました"}]}}))
    ok("発話中は送らず保留", len(ws.sent) == n_ws and len(shim._append_buffer) == 1,
       f"buf={shim._append_buffer}")
    clock[0] += 2.5           # 発話が終わり、さらに静けさ(2秒)が経つ
    shim.tick(clock[0])
    clock[0] += 0.6           # (直前の譲り確定で speech_started の予約が入る
    shim.tick(clock[0])       #  ことがあるため、もう1tick で消化してから流れる)
    await asyncio.sleep(0)    # _send_soon のタスクを走らせる
    await asyncio.sleep(0)
    ok("発話が終わったら流す",
       len(ws.sent) == n_ws + 1
       and ws.sent[-1]["type"] == "session.thinking.append",
       f"sent={ws.sent[n_ws:]}")

    print("[11] ユーザーの画面操作要求をツール経路へ流す(live に function call は無い)")
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "このビデオを再生して"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("play_video の function call を合成",
       len(calls) == 1 and calls[0]["name"] == "play_video", f"got {calls}")
    # 直後に委譲が来ても二重実行しない(実行済みの旨を返す)
    shim.handle_live_event({"type": "session.delegation.created",
                            "delegation": {"id": "item_PLAY", "type": "delegation",
                                           "target": "client"}})
    events = drain(shim)
    ok("委譲は操作に変換せず・検索にもしない",
       not any(e["type"] == "response.function_call_arguments.done" for e in events))
    await asyncio.sleep(0); await asyncio.sleep(0)
    ok("委譲には実行済みを返す",
       ws.sent[-1]["type"] == "session.thinking.append"
       and ws.sent[-1]["delegation_id"] == "item_PLAY", f"got {ws.sent[-1]}")
    # 閉じる要求
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "ビデオを閉じてください"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("close_display の function call を合成",
       len(calls) == 1 and calls[0]["name"] == "close_display", f"got {calls}")

    print("[11b] 作図の依頼を draw_graphic へ流す(「出しました」だけで何も出ない対策)")
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "この構成をSVGで画面案にして出して"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("draw_graphic の function call を合成",
       len(calls) == 1 and calls[0]["name"] == "draw_graphic", f"got {calls}")
    args = json.loads(calls[0]["arguments"]) if calls else {}
    ok("依頼文が description に入り、質問せず一案を描く指示が付く",
       "画面案" in args.get("description", "") and "質問せず" in args.get("description", ""),
       f"got {args}")
    # 直後の委譲は検索にしない(実行済み)
    shim.handle_live_event({"type": "session.delegation.created",
                            "delegation": {"id": "item_DRAW", "type": "delegation",
                                           "target": "client"}})
    events = drain(shim)
    ok("作図直後の委譲は検索へ流さない",
       not any(e["type"] == "response.function_call_arguments.done" for e in events))
    # 論文の図(番号つき)は作図ではない(show_figure の領分)
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "図1を出して"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    ok("「図1を出して」は作図にしない",
       not any(e["type"] == "response.function_call_arguments.done" for e in events),
       f"got {events}")
    # 「図を閉じて」は従来どおり閉じる(作図に取られない)
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "図を閉じて"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("「図を閉じて」は close_display のまま",
       len(calls) == 1 and calls[0]["name"] == "close_display", f"got {calls}")
    # 検索経路: 作図でも操作でもない委譲は従来どおり検索へ
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "この分野の最近の研究を調べて"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    drain(shim)
    shim.handle_live_event({"type": "session.delegation.created",
                            "delegation": {"id": "item_SRCH", "type": "delegation",
                                           "target": "client"}})
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("作図でも操作でもない委譲は検索へ",
       len(calls) == 1 and calls[0]["name"] == "search_web", f"got {calls}")

    print("[11c] 文書・レポートの依頼を save_document へ流す(本文の読み上げ・「できません」対策)")
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "はい、じゃあそれをレポートにまとめてもらえますか"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("save_document の function call を合成",
       len(calls) == 1 and calls[0]["name"] == "save_document", f"got {calls}")
    args = json.loads(calls[0]["arguments"]) if calls else {}
    ok("ファイル名は report.md・依頼文が brief に入る",
       args.get("filename") == "report.md" and "レポートにまとめて" in args.get("brief", ""),
       f"got {args}")
    # 直後の委譲は検索にしない(実行済み)
    shim.handle_live_event({"type": "session.delegation.created",
                            "delegation": {"id": "item_WRITE", "type": "delegation",
                                           "target": "client"}})
    events = drain(shim)
    ok("作成直後の委譲は検索へ流さない",
       not any(e["type"] == "response.function_call_arguments.done" for e in events))
    # 言い直し(20 秒以内)は二重に書かない
    clock[0] += 8
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "簡単にまとめてレポートにしてください"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    ok("20 秒以内の言い直しは二重に書かない",
       not any(e["type"] == "response.function_call_arguments.done" for e in events),
       f"got {events}")
    # 口頭の要約の依頼・作図・読み上げは巻き込まない
    for text in ("簡単にまとめてください", "この構成をSVGで画面案にして出して",
                 "レポートを読み上げて", "報告してください"):
        clock[0] += 30
        shim.handle_live_event({"type": "session.input_transcript.delta",
                                "start_ms": 0, "delta": text})
        drain(shim)
        clock[0] += 1.0
        shim.tick(clock[0])
        events = drain(shim)
        writes = [e for e in events if e["type"] == "response.function_call_arguments.done"
                  and e["name"] == "save_document"]
        ok(f"「{text}」は save_document にしない", writes == [], f"got {writes}")
    # 形式はファイル名の拡張子で(LaTeX → .tex)
    clock[0] += 30
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "関連研究の章を LaTeX で保存して"})
    drain(shim)
    clock[0] += 1.0
    shim.tick(clock[0])
    events = drain(shim)
    calls = [e for e in events if e["type"] == "response.function_call_arguments.done"]
    ok("LaTeX の依頼は .tex",
       len(calls) == 1 and json.loads(calls[0]["arguments"])["filename"].endswith(".tex"),
       f"got {calls}")
    ok("live の追加指示に文書作成の規律(本文を口頭で述べない・「作れません」禁止)",
       "書記役" in LIVE_SPEAKING_GUIDANCE and "作れません" in LIVE_SPEAKING_GUIDANCE)
    ok("live の追加指示に発話の長さの規律(1〜3文)",
       "Response length" in LIVE_SPEAKING_GUIDANCE and "1〜3文" in LIVE_SPEAKING_GUIDANCE)

    print("[12] ユーザー発話中はモデルの相槌を鳴らさない(返事の転写は失わない)")
    clock[0] += 10
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "ながく話して"})
    clock[0] += 0.6
    shim.tick(clock[0])          # speech_started は出る(発話中の状態になる)
    drain(shim)
    ok("発話中の状態", shim._in_speaking)
    shim.handle_live_event(audio_delta(300, voiced=True))   # モデルの「ええ」の音
    ee_ms = shim.out_pos_ms - 300
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": ee_ms, "delta": "ええ"})
    events = drain(shim)
    ok("相槌では応答を開かない・音も字幕も出さない",
       events == [] and not shim._response_active, f"got {events}")
    # 返事の転写(先行して届く・予定時刻は未来)も発話中に届くが、捨てない
    reply_ms = shim.out_pos_ms + 1700
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": reply_ms, "delta": "外耳道の話ですが"})
    drain(shim)
    ok("先行して届いた返事の転写は保留(捨てない)",
       any(tx == "外耳道の話ですが" for _, tx in shim._held), f"held={shim._held}")
    # 発話が終われば応答が開き、古い相槌の残骸は間引かれ、返事の転写は生きる
    # (プリロール 1.5s/1.6s より古くする——それ以内の音声は再生されるので
    #  字幕も残すのが正しい)
    clock[0] += 2.0
    shim.tick(clock[0])
    drain(shim)
    shim.handle_live_event(audio_delta(300, voiced=True))
    events = drain(shim)
    ok("発話終了後は応答が開く",
       events and events[0]["type"] == "response.created", f"got {events}")
    ok("相槌の残骸は新しい応答に混ぜない",
       not any(tx == "ええ" for _, tx in shim._held))
    shim.handle_live_event(audio_delta(900, voiced=True))
    shim.handle_live_event(audio_delta(900, voiced=True))   # 位置が reply_ms を超える
    deltas = [e for e in drain(shim)
              if e["type"] == "response.output_audio_transcript.delta"]
    ok("返事の転写は音声に合わせて流れる",
       any(e["delta"] == "外耳道の話ですが" for e in deltas), f"got {deltas}")

    print("[13] 文の区切りごとに吹き出しを確定する(長い発話を待たない)")
    clock[0] += 10
    shim.tick(clock[0])
    drain(shim)
    shim.handle_live_event(audio_delta(300, voiced=True))   # 応答が開く
    drain(shim)
    base = shim.out_pos_ms
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": base - 100, "delta": "一文目です。"})
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": base - 50, "delta": "二文目"})
    events = drain(shim)
    dones = [e for e in events
             if e["type"] == "response.output_audio_transcript.done"]
    ok("文末で transcript.done を合成",
       len(dones) == 1 and dones[0]["transcript"] == "一文目です。", f"got {dones}")
    clock[0] += 3.0
    shim.tick(clock[0])
    events = drain(shim)
    dones = [e for e in events
             if e["type"] == "response.output_audio_transcript.done"]
    ok("応答の終わりで残りを確定",
       len(dones) == 1 and dones[0]["transcript"] == "二文目", f"got {dones}")

    print("[14] スピーカー運用のエコー除外(AI の発話の写しをユーザー扱いしない)")
    clock[0] += 10
    shim.tick(clock[0])
    drain(shim)
    # AI が喋った内容が _ai_tail に載る
    shim.handle_live_event(audio_delta(300, voiced=True))
    shim.handle_live_event({"type": "session.output_transcript.delta",
                            "start_ms": shim.out_pos_ms - 100,
                            "delta": "外耳道のセンシングで発話認識の事例です。"})
    drain(shim)
    # マイクが拾った AI の声(入力転写に同じ文言が現れる)
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "外耳道の"})
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 200, "delta": "センシングで"})
    events = drain(shim)
    ok("エコーは入力として通さない",
       events == [] and shim._in_verdict == "echo", f"got {events}")
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 400, "delta": "発話認識"})
    ok("ひと続きは丸ごと無視", drain(shim) == [] and not shim._in_speaking)
    # 切れ目でリセットされ、本物の発話は通る
    clock[0] += 1.2
    shim.tick(clock[0])
    drain(shim)
    ok("切れ目で判定がリセット", shim._in_verdict == "")
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 0, "delta": "こんにちは"})
    shim.handle_live_event({"type": "session.input_transcript.delta",
                            "start_ms": 200, "delta": "元気ですか"})
    events = drain(shim)
    n_tr = sum(1 for e in events
               if e["type"] == "conversation.item.input_audio_transcription.delta")
    ok("本物の発話は(溜めた分も含めて)通る",
       shim._in_verdict == "real" and n_tr == 2, f"got {events}")

    print("[15] browser_audio(webrtc): 音声は転送せず、計算にだけ使う")
    shim2 = LiveShim(search_enabled=False, clock=lambda: clock[0],
                     browser_audio=True)
    ws2 = FakeWS()
    shim2._ws = ws2
    shim2.handle_live_event(audio_delta(300, voiced=True))
    events = drain(shim2)
    ok("response.created は合成するが音声は転送しない",
       events == [{"type": "response.created", "response": {"id": "live-1"}}],
       f"got {events}")
    ok("位置は進む(転写の保留計算に使う)", shim2.out_pos_ms == 300)
    base2 = shim2.out_pos_ms
    shim2.handle_live_event({"type": "session.output_transcript.delta",
                             "start_ms": base2 + 200, "delta": "こんにちは。"})
    drain(shim2)
    shim2.handle_live_event(audio_delta(300, voiced=True))
    events = drain(shim2)
    deltas = [e for e in events
              if e["type"] == "response.output_audio_transcript.delta"]
    ok("転写は位置に追いついたら流れる(音声イベントは無し)",
       len(deltas) == 1 and deltas[0]["delta"] == "こんにちは。"
       and not any(e["type"] == "response.output_audio.delta" for e in events),
       f"got {events}")
    # ブラウザのマイク音声のリフレクションは黙って読み捨てる
    shim2.handle_live_event({"type": "session.input_audio.append",
                             "audio": "QUJD"})
    ok("入力音声のリフレクションは無視", drain(shim2) == [] and ws2.sent == [])

    print("[16] 声の切り替え(restart_session): セッション張り直しの契約")
    shim3 = LiveShim(search_enabled=False, clock=lambda: clock[0])
    ws3 = FakeWS()
    shim3._ws = ws3
    shim3._conn_headers = {"Authorization": "Bearer test"}
    shim3._session_model = "gpt-live-1"
    shim3._session_delegation = {"type": "client"}
    shim3._last_instructions = "古い黒板"
    shim3.instructions_provider = lambda: "新しい黒板"
    # 応答の途中で切り替えた場合も、状態が残らないこと
    shim3.handle_live_event(audio_delta(500, voiced=True))
    shim3.handle_live_event({"type": "session.output_transcript.delta",
                             "start_ms": 2000, "delta": "まだ保留の転写"})
    drain(shim3)

    new_ws = FakeWS()

    async def fake_connect(headers):
        ok("張り直しは控えた接続ヘッダを使う",
           headers.get("Authorization") == "Bearer test")
        shim3._ws = new_ws

    shim3.connect = fake_connect          # 実ネットワークは使わない

    async def fake_start(model, voice, instructions, delegation=None, timeout=15.0,
                         speech_eagerness=None):
        # start_session 本体は session.started 待ちが要るので、
        # 送信内容だけ本物の形で再現して検証する
        shim3._started.set()
        shim3._last_instructions = instructions
        shim3._session_model = model
        shim3._session_voice = voice
        await shim3._live_send({"type": "session.start", "session": {
            "model": model, "instructions": instructions,
            "audio": {"output": {"voice": voice}},
            "delegation": delegation or {"type": "client"}}})

    shim3.start_session = fake_start
    await shim3.restart_session("cedar")
    starts = [m for m in new_ws.sent if m["type"] == "session.start"]
    ok("新しい接続に session.start が送られる", len(starts) == 1, f"got {new_ws.sent}")
    ok("声が切り替わっている",
       starts and starts[0]["session"]["audio"]["output"]["voice"] == "cedar")
    ok("instructions は最新の黒板(provider)",
       starts and starts[0]["session"]["instructions"] == "新しい黒板")
    ok("セッション状態はリセットされる",
       shim3.out_pos_ms == 0 and shim3._held == []
       and not shim3._response_active and shim3._prebuffer == [])
    events = drain(shim3)
    ok("張り直し前の応答は response.done で閉じられる",
       any(e["type"] == "response.done" for e in events), f"got {events}")
    ok("受信ループは終わらせない(番兵 None を流さない)",
       shim3._queue.empty())

    print("[17] session.start の拒否は 15 秒待たずに原因つきで落ちる")
    shim4 = LiveShim(search_enabled=False, clock=lambda: clock[0])
    shim4._ws = FakeWS()
    shim4._pump = lambda: asyncio.sleep(0)       # 実ネットワークは読まない
    shim4._ticker = lambda: asyncio.sleep(0)

    async def start_then_reject():
        task = asyncio.create_task(shim4.start_session(
            "gpt-live-1.1", "ceder", "黒板", timeout=5.0))
        await asyncio.sleep(0.05)
        shim4.handle_live_event({"type": "error", "error": {
            "type": "invalid_request_error", "code": "forbidden",
            "message": "Voice session access denied."}})
        try:
            await asyncio.wait_for(task, 2.0)
        except LiveStartError as exc:
            return str(exc)
        return ""

    t0 = clock[0]
    msg = await start_then_reject()
    ok("LiveStartError が上がる", bool(msg), f"got {msg!r}")
    ok("API のエラー文を含む", "Voice session access denied" in msg)
    ok("モデルと声の名前を含む", "gpt-live-1.1" in msg and "ceder" in msg)
    ok("声の綴りを疑うヒントがある(一覧に無い名前)", "voices.live" in msg and "cedar" in msg)
    ok("開始前の error は受信ループへ流さない(起動失敗を二重に報告しない)",
       drain(shim4) == [])
    # 一覧にある声なら綴りのヒントは出さない(モデルの権限・レート制限の方を疑う)
    shim5 = LiveShim(search_enabled=False, clock=lambda: clock[0])
    shim5._start_error = {"type": "error", "error": {
        "code": "forbidden", "message": "Voice session access denied."}}
    msg5 = shim5._describe_start_error("gpt-live-1.1", "marin")
    ok("既知の声では綴りのヒントを出さない", "voices.live" not in msg5 and "再試行" in msg5)
    # 接続後に来た error は従来どおり受信ループへ
    shim5._started.set()
    shim5.handle_live_event({"type": "error", "error": {"message": "later"}})
    ok("開始後の error は従来どおり流れる",
       any(e["type"] == "error" for e in drain(shim5)))

    print("[18] live の追加指示: 文体の上書きと ENGLISH_MODE の位置")
    import noemia as rt
    g = LIVE_SPEAKING_GUIDANCE
    ok("研究アシスタントの丁寧語(です・ます)を基調として明示",
       "です・ます" in g and "研究アシスタント" in g)
    ok("既定のカジュアルな口調を名指しで禁止", "カジュアル" in g and "いいですね！" in g)
    ok("英語でも formal register", "formal register" in g)
    ok("公式テンプレートの policy 見出しを保つ",
       all(h in g for h in ("Backchannel policy", "Interruption policy", "Delegation policy")))
    ja = live_instructions("黒板")
    ok("日本語では末尾に足す", ja == "黒板" + g)
    en = live_instructions("黒板" + rt.ENGLISH_MODE)
    ok("英語では ENGLISH_MODE が最後のまま", en.endswith(rt.ENGLISH_MODE)
       and en.startswith("黒板" + g), f"tail={en[-60:]!r}")
    ok("英語でも追加指示は 1 回だけ", en.count(g) == 1)
    body = open("prompt_ja.txt", encoding="utf-8").read()
    ok("prompt_ja: 研究アシスタント・です・ます・正確さ優先",
       "研究アシスタント" in body and "です・ます" in body and "正確さを優先" in body)
    ok("prompt_ja: 「親しみやすい」を人格に残さない", "親しみやすい" not in body)
    body_en = open("prompt_en.txt", encoding="utf-8").read()
    ok("prompt_en: research-assistant register", "Research-assistant register" in body_en
       and "approachable" not in body_en)

    print("[19] speech_eagerness は session.start に載る(張り直しでも保つ)")
    shim6 = LiveShim(search_enabled=False, clock=lambda: clock[0])
    ws6 = FakeWS()
    shim6._ws = ws6
    shim6._pump = lambda: asyncio.sleep(0)
    shim6._ticker = lambda: asyncio.sleep(0)
    shim6._started.set()
    await shim6.start_session("gpt-live-1.2", "shida", "黒板", speech_eagerness="low")
    start = [m for m in ws6.sent if m["type"] == "session.start"][-1]
    ok("session.speech_eagerness = low", start["session"].get("speech_eagerness") == "low",
       f"got {start}")
    ok("張り直し用に控える", shim6._session_eagerness == "low")
    shim7 = LiveShim(search_enabled=False, clock=lambda: clock[0])
    ws7 = FakeWS()
    shim7._ws = ws7
    shim7._pump = lambda: asyncio.sleep(0)
    shim7._ticker = lambda: asyncio.sleep(0)
    shim7._started.set()
    await shim7.start_session("gpt-live-1.2", "shida", "黒板")
    start = [m for m in ws7.sent if m["type"] == "session.start"][-1]
    ok("未指定なら載せない(API 既定の medium)", "speech_eagerness" not in start["session"])

    print(f"\nすべて成功({PASS} 件)")


if __name__ == "__main__":
    asyncio.run(main())
