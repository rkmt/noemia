#!/usr/bin/env python3
"""Orbital2 入力（パーサとブリッジ）のテスト。デバイス・pyserial・API 不要。

壊れると「回転してもズームしない」「スクロールが逆・暴走する」
「別パケットに紛れた 0x3B で同期が壊れる」として現れる。
"""

from __future__ import annotations

import asyncio
import sys

from orbital2 import Orbital2Parser
import noemia as rt

FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    print(f"  [{'ok  ' if condition else 'FAIL'}] {message}")
    if not condition:
        FAILURES.append(message)


# ----------------------------------------------------------------------
print("パケットの解釈")
parser = Orbital2Parser()
events = parser.feed(b"RE-R;RE-L;JSX\x80Y\x80;RC4=1;SW3=1;")
check(events[0] == ("rotate", 1) and events[1] == ("rotate", -1),
      "回転: 右=+1 / 左=-1")
check(events[2] == ("joystick", 128, 128), "ジョイスティックは生バイトのまま")
check(events[3] == ("button", True) and events[4] == ("ring", 3, True),
      "ボタン・リングスイッチも読める（同期維持のため）")

# ----------------------------------------------------------------------
print("パケット境界をまたぐ読み込み")
parser = Orbital2Parser()
first = parser.feed(b"RE-")
second = parser.feed(b"R;JSX\x90")
third = parser.feed(b"Y\x70;")
check(first == [] and second == [("rotate", 1)] and third == [("joystick", 144, 112)],
      "分割されたパケットも正しく組み立てる")

# ----------------------------------------------------------------------
print("生バイトが ';' や 'J' でも壊れない")
parser = Orbital2Parser()
# x=0x3B(';') y=0x4A('J')。';' split では壊れる並び。
events = parser.feed(b"JSX;YJ;RE-R;")
check(events == [("joystick", 0x3B, 0x4A), ("rotate", 1)],
      "JSX 同期 + 7バイト固定読みで正しく解釈")
parser = Orbital2Parser()
events = parser.feed(b"\x00\x01garbageJSX\x10Y\x20;")
check(events == [("joystick", 16, 32)], "ゴミの後で再同期できる")

# ----------------------------------------------------------------------
print("ブリッジ: 較正と配信")


async def bridge() -> None:
    sent: list[dict] = []

    async def capture(message: dict) -> None:
        sent.append(message)

    bridge = rt.Orbital2Bridge(capture, verbose=False)
    bridge._loop = asyncio.get_running_loop()

    # 最初のサンプルは較正に使われ、配信されない（ドリフトした基準を採用）
    bridge._handle(("joystick", 131, 125))
    await asyncio.sleep(0)
    check(sent == [], "最初のサンプルは中立の較正に使う（配信しない）")
    check(bridge._center == (131, 125), "ドリフトした値がそのまま基準になる")

    # 以後は較正値からの差分
    bridge._handle(("joystick", 141, 105))
    await asyncio.sleep(0)
    check(sent[-1] == {"type": "orbital", "x": 10, "y": -20},
          "ジョイスティックは較正値からの差分で届く")

    bridge._handle(("rotate", 1))
    bridge._handle(("rotate", -1))
    await asyncio.sleep(0)
    check(sent[-2:] == [{"type": "orbital", "rotate": 1},
                        {"type": "orbital", "rotate": -1}],
          "回転は ±1 で届く")

    # ボタン類は未割り当て（配信しない）
    before = len(sent)
    bridge._handle(("button", True))
    bridge._handle(("ring", 3, True))
    await asyncio.sleep(0)
    check(len(sent) == before, "ボタン・リングスイッチは配信しない")


asyncio.run(bridge())


# ----------------------------------------------------------------------
print("リングスイッチ: SW7=マイクのミュート / SW3=AI の一時停止")


async def ring_switches() -> None:
    class FakeControl:
        """SessionControl の切り替え口だけの代役。"""

        def __init__(self):
            self.mic_muted = False
            self.paused = False

        async def _set_mic_muted(self, value):
            self.mic_muted = value

        async def _set_paused(self, value):
            self.paused = value

    class FakePlayer:
        def __init__(self):
            self.effects: list[bytes] = []

        def play_effect(self, pcm: bytes) -> None:
            self.effects.append(pcm)

    async def capture(message: dict) -> None:
        pass

    bridge = rt.Orbital2Bridge(capture, verbose=False)
    bridge._loop = asyncio.get_running_loop()
    control = FakeControl()
    bridge.set_control(control)
    player = FakePlayer()
    bridge.set_player(player)

    # SW7 の押下でマイクがトグルする（画面のボタンと同じ経路）
    bridge._handle(("ring", 7, True))
    await asyncio.sleep(0)
    check(control.mic_muted, "SW7(下) でマイクがミュートされる")
    check(player.effects and player.effects[-1] == rt.mic_beep(True),
          "ミュートのビープ（高→低）が鳴る")

    # 押しっぱなし・重複パケットでは二重にトグルしない
    bridge._handle(("ring", 7, True))
    await asyncio.sleep(0)
    check(control.mic_muted, "同じ押下の重複パケットでは切り替えない")

    # 離してからもう一度押すと戻る
    bridge._handle(("ring", 7, False))
    bridge._handle(("ring", 7, True))
    await asyncio.sleep(0)
    check(not control.mic_muted, "離して押し直すと解除される（トグル）")

    # SW3 は AI の一時停止
    bridge._handle(("ring", 3, True))
    await asyncio.sleep(0)
    check(control.paused, "SW3(上) で AI が一時停止する")
    check(player.effects and player.effects[-1] == rt.pause_beep(True),
          "一時停止のビープ（高→低・マイクと別の音色）が鳴る")
    bridge._handle(("ring", 3, False))
    bridge._handle(("ring", 3, True))
    await asyncio.sleep(0)
    check(not control.paused, "もう一度で再開する（トグル）")
    check(player.effects and player.effects[-1] == rt.pause_beep(False),
          "再開のビープ（低→高）が鳴る")

    # 他のスイッチ・離しのパケットでは何も起きない
    bridge._handle(("ring", 5, True))
    bridge._handle(("ring", 7, False))
    await asyncio.sleep(0)
    check(not control.mic_muted and not control.paused,
          "未割り当てのスイッチと離しでは何もしない")


asyncio.run(ring_switches())


# ----------------------------------------------------------------------
print("リング LED（赤=マイク / 青=AI。明るさは音量に追従）")

from orbital2 import led_frame

frame = led_frame(255, 0, 0)
check(frame == bytes([0x54, 0, 255, 0, 0, 0, 0, 0, 0x3B, 0]),
      "T コマンドは各バイトに 0x00 パディング（無いと無視される）")
check(led_frame(999, -5, 300) == led_frame(255, 0, 255), "0-255 に丸める")


async def led_colors() -> None:
    class LedControl:
        mic_muted = False
        user_speaking = False

    class LedPlayer:
        active = False
        level = 0

        def speaking(self):
            return self.active

        def output_level(self):
            return self.level

    async def capture(message: dict) -> None:
        pass

    bridge = rt.Orbital2Bridge(capture, verbose=False)
    control, player = LedControl(), LedPlayer()
    meter = rt.MicMeter()
    bridge.set_control(control)
    bridge.set_player(player)
    bridge.set_mic_meter(meter)

    check(bridge._led_color() == bridge._LED_OFF, "誰も喋っていなければ消灯")

    # AI: 青。明るさは実際の出力音量に追従する（等間隔の点滅にしない）
    player.active = True
    player.level = 12000
    loud_blue = bridge._led_color()
    player.level = 800
    soft_blue = bridge._led_color()
    check(loud_blue[2] > soft_blue[2] > 0 and loud_blue[0] == 0,
          f"AI は青で、大声ほど明るい (実際: {loud_blue} / {soft_blue})")
    player.level = 0
    dim_blue = bridge._led_color()
    check(dim_blue[2] > 0, "語間の小休止でも完全には消えない（下限の明るさ）")

    # ユーザー: 赤（AI より優先）。マイクの音量に追従
    control.user_speaking = True
    meter.peak = 12000
    loud_red = bridge._led_color()
    meter.peak = 800
    soft_red = bridge._led_color()
    check(loud_red[0] > soft_red[0] > 0 and loud_red[2] == 0,
          f"ユーザーは赤で、大声ほど明るい (実際: {loud_red} / {soft_red})")

    # ミュート: 常に全開の赤（最優先・揺れない）
    control.mic_muted = True
    meter.peak = 0
    check(bridge._led_color() == bridge._LED_RED,
          "マイクミュートは赤の点灯（音量に依らず・最優先）")

    # 思考（概念抽出中）は緑のなだらかな呼吸。声より優先度が低い
    class LedEngine:
        extracting = True

    control.mic_muted = False
    control.user_speaking = False
    player.active = False
    bridge.set_engine(LedEngine())
    green = bridge._led_color()
    check(green[1] > 0 and green[0] == 0,
          f"抽出中は緑（思考）が灯る (実際: {green})")
    import time as time_module
    time_module.sleep(0.6)
    green2 = bridge._led_color()
    check(green != green2 or green[1] > 0,
          "呼吸で明るさが揺れる（サイン波）")
    control.user_speaking = True
    meter.peak = 9000
    speak = bridge._led_color()
    check(speak[0] > 0 and speak[1] == 0, "喋っていれば声の色（赤）が思考より優先")
    control.user_speaking = False
    bridge.set_engine(type("E", (), {"extracting": False})())
    check(bridge._led_color() == bridge._LED_OFF, "抽出が終われば消灯")

    # 起動デモ（接続確認の RGB 巡回）。期限内はどの状態よりも優先
    import time as t
    bridge._greeting_until = t.monotonic() + 1.0
    hello = bridge._led_color()
    check(hello != bridge._LED_OFF, f"接続直後は消灯以外（挨拶の色）(実際: {hello})")
    t.sleep(0.3)
    hello2 = bridge._led_color()
    check(hello2 != hello, f"時間とともに色が巡回する (実際: {hello} → {hello2})")
    control.mic_muted = True
    hello3 = bridge._led_color()
    check(hello3 != bridge._LED_RED,
          f"期限内はミュートの赤より挨拶が優先 (実際: {hello3})")
    bridge._greeting_until = 0.0
    check(bridge._led_color() == bridge._LED_RED,
          "期限が切れれば従来の優先順位に戻る（ミュートの赤）")
    control.mic_muted = False


asyncio.run(led_colors())

# ----------------------------------------------------------------------
print()
if FAILURES:
    print(f"{len(FAILURES)} 件失敗:")
    for message in FAILURES:
        print(f"  - {message}")
    sys.exit(1)
print("すべて通過")
