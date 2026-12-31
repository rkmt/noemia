"""Orbital2（ダイヤル＋ジョイスティックの左手デバイス）をシリアルで読む。

プロトコルは `Orbital2Monitor/orbital2_monitor.py`に従う。要点だけ再掲する:

- 回転: b"RE-R;"（右）/ b"RE-L;"（左）。1デテント=1パケット。
- ジョイスティック: b"JSX" x b"Y" y b";" の7バイト。x, y は **生バイト**
  （ASCII 数字ではない）。中立はおよそ (128, 128)、上に倒すと Y が増える。
- **';' で split してはいけない。** 生バイトが 0x3B（';'）になり得るため、
  b"JSX" で同期して7バイト読み、4バイト目 'Y'・7バイト目 ';' を検証する。
- **傾けたまま止まると送信が止まる。** 最後の値を保持し、無音を中立と
  みなさないこと（中立に戻す判断は値そのもので行う）。
- ボタン（RC4=）とリングスイッチ（SWn=）は、いまは使わないが、
  読み飛ばして同期を保つために解釈だけする。離した時のパケットは
  重複して届くことがある（状態報告として扱う）。

pyserial はこのモジュールの import 時には要らない（遅延 import）。
無ければ Orbital2 の機能だけが無効になり、他は動く。
"""

from __future__ import annotations

import threading
from typing import Any, Callable

BAUD_DEFAULT = 115200

# イベントは軽いタプルで返す:
#   ("rotate", +1)          右に1デテント（-1 は左）
#   ("joystick", x, y)      生バイト（中立ほぼ 128, 128）
#   ("button", True/False)  ジョイスティック下のスイッチ
#   ("ring", n, True/False) 外周スイッチ n=1..8
Event = tuple


def led_frame(r: int, g: int, b: int) -> bytes:
    """リング LED を1色に塗るコマンド（'T' 00 R 00 G 00 B 00 ';' 00）。

    各バイトの後ろに 0x00 のパディングが**必須**（Orbital2Monitor/orbital2_led.py
    のリバースエンジニアリング結果）。リング全体で1色のみ・色はラッチされる・
    (0,0,0) で消灯。点滅はデバイスに機能が無いので、ホスト側で交互に送る。
    """
    clamp = lambda v: max(0, min(255, int(v)))  # noqa: E731
    values = (0x54, clamp(r), clamp(g), clamp(b), 0x3B)
    return b"".join(bytes([value, 0]) for value in values)


class Orbital2Parser:
    """パケット境界をまたぐ読み込みに耐える逐次パーサ。"""

    _PREFIXES = (b"RE-R;", b"RE-L;", b"RC4=1;", b"RC4=0;", b"SW", b"JSX")

    def __init__(self) -> None:
        self.buffer = bytearray()

    def feed(self, data: bytes) -> list[Event]:
        self.buffer.extend(data)
        events: list[Event] = []

        while self.buffer:
            if self.buffer.startswith(b"RE-R;"):
                del self.buffer[:5]
                events.append(("rotate", 1))
                continue
            if self.buffer.startswith(b"RE-L;"):
                del self.buffer[:5]
                events.append(("rotate", -1))
                continue
            if self.buffer.startswith(b"RC4=1;"):
                del self.buffer[:6]
                events.append(("button", True))
                continue
            if self.buffer.startswith(b"RC4=0;"):
                del self.buffer[:6]
                events.append(("button", False))
                continue
            if self.buffer.startswith(b"SW"):
                if len(self.buffer) < 6:
                    break
                if (
                    ord("1") <= self.buffer[2] <= ord("8")
                    and self.buffer[3] == ord("=")
                    and self.buffer[4] in (ord("0"), ord("1"))
                    and self.buffer[5] == ord(";")
                ):
                    number = self.buffer[2] - ord("0")
                    pressed = self.buffer[4] == ord("1")
                    del self.buffer[:6]
                    events.append(("ring", number, pressed))
                    continue
                del self.buffer[0]
                continue
            if self.buffer.startswith(b"JSX"):
                if len(self.buffer) < 7:
                    break
                if self.buffer[4] == ord("Y") and self.buffer[6] == ord(";"):
                    x, y = self.buffer[3], self.buffer[5]
                    del self.buffer[:7]
                    events.append(("joystick", x, y))
                    continue
                # 偽の JSX（データバイトの並びが偶然一致）。1バイト捨てて再同期。
                del self.buffer[0]
                continue

            # 末尾がどれかのパケットの書きかけなら、続きを待つ。
            if any(prefix.startswith(self.buffer) for prefix in self._PREFIXES):
                break
            del self.buffer[0]

        return events


def find_port() -> str | None:
    """Orbital2 らしいシリアルポートを1つ返す。無い・複数・pyserial 無しは None。

    複数あるときに勝手に選ばないのは、別のシリアル機器を掴むと
    その機器側の動作を壊しかねないため（--orbital-port で明示させる）。
    """
    try:
        from serial.tools import list_ports
    except ImportError:
        return None

    candidates = []
    for port in list_ports.comports():
        text = " ".join(
            str(v or "")
            for v in (port.device, port.description, port.manufacturer, port.product)
        ).lower()
        if any(token in text for token in ("slab", "cp210", "silicon labs", "usbserial")):
            candidates.append(port.device)
    return candidates[0] if len(candidates) == 1 else None


class Orbital2Reader(threading.Thread):
    """シリアルを読み続け、イベントごとにコールバックを呼ぶスレッド。

    pyserial はブロッキング API なのでスレッドに置く。daemon なので
    プロセス終了を妨げない（音声側の終了経路に手を入れない）。
    コールバックは**このスレッドから**呼ばれる。asyncio 側へ渡すのは
    呼び出し元の責任（loop.call_soon_threadsafe）。
    """

    def __init__(
        self,
        port: str,
        on_event: Callable[[Event], None],
        on_status: Callable[[str], None] | None = None,
        baud: int = BAUD_DEFAULT,
    ) -> None:
        super().__init__(daemon=True)
        self._port = port
        self._baud = baud
        self._on_event = on_event
        self._on_status = on_status or (lambda message: None)
        self._stop = threading.Event()
        # LED コマンドの書き込み先。読み取りと同じポートなので、開いている
        # あいだだけ send() が書ける（pyserial は別スレッドからの write を許す）。
        self._device: Any = None

    def stop(self) -> None:
        self._stop.set()

    def send(self, payload: bytes) -> bool:
        """デバイスへコマンド（LED 等）を書く。開いていなければ False。

        リーダーのスレッドとは別のスレッド（イベントループ）から呼ばれるが、
        pyserial の read と write は別方向のバッファなので同時でも壊れない。
        失敗で例外は出さない——LED は装飾で、会話を巻き込まない。
        """
        device = self._device
        if device is None:
            return False
        try:
            device.write(payload)
            return True
        except Exception:
            return False

    def run(self) -> None:
        try:
            import serial
        except ImportError:
            self._on_status("pyserial がありません: python3 -m pip install pyserial")
            return
        parser = Orbital2Parser()
        try:
            # timeout を短く取り、stop を見に戻れるようにする（ブロックし続けない）
            with serial.Serial(self._port, self._baud, timeout=0.05) as device:
                self._device = device
                self._on_status(f"接続: {self._port} @ {self._baud}")
                while not self._stop.is_set():
                    data = device.read(256)
                    if not data:
                        continue
                    for event in parser.feed(data):
                        self._on_event(event)
        except Exception as exc:
            # Orbital2 Core が掴んでいる・抜かれた等。会話は続くので報告だけ。
            self._on_status(f"シリアルエラー: {exc}")
        finally:
            self._device = None
