#!/usr/bin/env python3
"""Japanese voice conversation agent using OpenAI Realtime over WebSocket."""

from __future__ import annotations

import argparse
import asyncio
import base64
import colorsys
import contextlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from pathlib import Path
from typing import Any, Callable

import sounddevice as sd
import websockets


SAMPLE_RATE = 24_000
CHANNELS = 1
DTYPE = "int16"
DEFAULT_MODEL = "gpt-realtime-2"
DEFAULT_VOICE = "cedar"
# システム通知（「ビデオが見つかりました」等）の声。AI 本体の声と聞き分ける
# ため既定は女性の声。theme.yaml の voices.announcer で変更できる。
DEFAULT_ANNOUNCER_VOICE = "shimmer"
ANNOUNCER_TTS_MODEL = "gpt-4o-mini-tts"
TTS_URL = "https://api.openai.com/v1/audio/speech"
# gpt-realtime-2 が受け付ける推論量。実測で確認済み。
# 既定セッションには reasoning フィールド自体が無いため、ここで明示して
# 挙動を確定させている。上げるほど応答は考えるが、話し始めるまでが遅くなる。
REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh")
DEFAULT_REASONING_EFFORT = "medium"
# 接続のリトライ。ハンドシェイクは通常 1 秒以内に終わるが、たまに詰まることがある。
# 一度の失敗でアプリごと落とすと、話し始めるまでのやり直しが重い。
CONNECT_ATTEMPTS = 3
CONNECT_TIMEOUT = 20
CONNECT_BACKOFF = 1.5
# Ctrl-C から強制終了までの猶予。
FORCE_EXIT_SECONDS = 5.0
# 終了時に相手の close フレームを待つ上限。返らなくても捨てて閉じる。
CLOSE_TIMEOUT = 1.0
# 再生待ちに溜めてよい秒数の上限。天井が無いと再生デバイスが止まったときに
# 際限なく積み上がるための保険で、正常な会話で当たってはいけない。
# 音声は実時間の約5倍で届くので、180 だと約3.7分を超える一続きの応答で
# 上限に当たり、**残りの音声が黙って捨てられて途中で声が止まる**
# （シミュレーションで確認: 300秒の応答で60秒ぶん欠けた）。600 なら
# 約12分の応答まで無傷（メモリは最大 28MB 程度）。
OUTPUT_BUFFER_SECONDS = 600.0
# 書き起こしを再生位置に合わせて配るときのティック。
# 0.1 秒より粗いと、短い相槌が固まって出る。
PACER_TICK_SEC = 0.08
# 再生位置がこの秒数まったく進まなければ、待つのをやめて配る。
# 出力デバイスが黙ったときに、画面まで一緒に固まらせないための保険。
PACER_STALL_SEC = 3.0
# 全文をそのまま会話に貼る資料の大きさの上限（1件 / 合計）。
# これを超えるものは要旨 + consult_document に任せる。Realtime の文脈は
# 有限なので、長い論文を貼ると会話そのものが入らなくなる。
INLINE_TEXT_CHARS = 6_000
INLINE_TOTAL_CHARS = 12_000
# 短い PDF は、ページ画像もそのまま会話に貼る。1〜数ページの資料は
# 図が主役であることが多く、ツールを1往復させるより見えている方がよい。
INLINE_PAGE_LIMIT = 3
# 話題が変わったときに走る関連研究の自動検索の最小間隔。
# 話題は数分に一度しか変わらないが、立ち上がりに揺れることがあるので下限を置く。
RELATED_MIN_INTERVAL = 45.0
# カーソルが外れたあと、「直前まで見ていたもの」として覚えておく時間。
# 人は指してから喋るので、喋り始めた時点ではもうカーソルが離れている。
# ここが 0 だと「この論点は」の指し先が毎回失われる。逆に長すぎると、
# 何十秒も前に通りがかっただけの対象を「これ」と誤解する（90秒で実際に
# 起きた: 無関係な動画が開いた）。指してから喋り出すまでの間としては
# 20秒あれば足りる。
GAZE_MEMORY_SEC = 20.0
# システム側が付けた光（検索完了・読み込み完了のカードのハイライト）を
# 「これはユーザーの指さしではない」と instructions に明示しておく時間。
# カーソルの注視（_gaze）とは独立の状態。同じ「光」でも出どころが違い、
# 混ぜると AI が「これ」をシステムの光の方に解決する（実際に報告された取り違え）。
SYSTEM_HIGHLIGHT_SEC = 30.0
# AI の図解・表を「議論が離れたら」自動で閉じるまでの最短表示時間。
VIEWING_AUTOCLOSE_SEC = 60.0
DISPLAY_DOCK_MAX = 8          # ドックに残す表示（図・表・図解…）の上限（app.js と同値）
# 共通黒板（instructions）の「最近完了した裏の処理」を覚えておく時間。
# 「さっき届いたのは何？」に答えられる程度でよい（古い完了は載せ続けない）。
RECENT_TASK_SEC = 300.0
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_PROMPT = """\
あなたは日本語で自然に会話する音声エージェントです。
落ち着いた、親しみやすい口調で話してください。
回答は原則として日本語で、短めに、会話として聞き取りやすくしてください。
必要なら確認質問をしてください。
"""


def read_prompt(path: Path | None) -> str:
    if path is None:
        return DEFAULT_PROMPT
    if not path.is_absolute() and not path.exists():
        path = SCRIPT_DIR / path
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Prompt file is empty: {path}")
    return text


def build_session_update(args: argparse.Namespace, instructions: str) -> dict[str, Any]:
    # 会議への参加のしかた（--participation）。voice=声で発言（既定）/
    # text=テキストでだけ発言（応答は文字で返る。音声は生成させない）/
    # silent=一切発言しない（サーバの VAD は応答を作らず、転写だけが届く。
    # 画面の整理だけを担う）。text/silent では output_modalities を text に
    # する——音声を作らせてから捨てるのは遅延と費用の無駄で、字幕にも
    # 音声と同期する理由が無い。
    participation = getattr(args, "participation", "voice") or "voice"
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "instructions": instructions,
            "output_modalities": ["audio"] if participation == "voice" else ["text"],
            "reasoning": {"effort": args.reasoning_effort},
            "tools": (
                ([SEARCH_TOOL] if args.search else [])
                + (condition_tools(args.condition) if args.ui else [])
            ),
            "tool_choice": "auto",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                    "transcription": {
                        "model": args.transcription_model,
                        "language": args.lang,
                        # language の指定だけでは、日本語なまりの英語などで
                        # カタカナ語が転写に混入する（--lang en で実際に
                        # 報告された）。prompt で文字種まで寄せる。
                        **(
                            {
                                "prompt": (
                                    "This is an English conversation. "
                                    "Transcribe everything in English using "
                                    "the Latin alphabet only. Never use "
                                    "Japanese characters (kanji, hiragana, "
                                    "katakana)."
                                )
                            }
                            if args.lang == "en"
                            else {}
                        ),
                    },
                    # semantic_vad は「文として言い終えたか」で切れ目を判断する。
                    # 無音の長さだけで区切る server_vad より、考えながら話す
                    # ユーザーに割り込みにくい（eagerness: low は最も待つ設定）。
                    # 既定は実績のある server_vad のまま。--turn-detection で切替。
                    "turn_detection": (
                        {
                            "type": "semantic_vad",
                            "eagerness": "low",
                            "create_response": participation != "silent",
                            "interrupt_response": True,
                        }
                        if args.turn_detection == "semantic_vad"
                        else {
                            "type": "server_vad",
                            "threshold": args.vad_threshold,
                            "prefix_padding_ms": 300,
                            "silence_duration_ms": args.silence_ms,
                            "create_response": participation != "silent",
                            "interrupt_response": True,
                        }
                    ),
                },
                "output": {
                    "format": {"type": "audio/pcm", "rate": SAMPLE_RATE},
                    "voice": args.voice,
                },
            },
        },
    }


# 裏で走っているサブプロセス（検索・資料の読み込み・執筆…）を画面に
# 一覧表示するためのイベント。各ブリッジが開始と終了を broadcast し、
# ブラウザは左パネル右下のリスト（#tasks）に「いま何が動いているか」を出す。
# 「裏で調べている間に」「まとめておいて」と頼んだ後の進行が見える。
_TASK_COUNTER = [0]


def new_task_id() -> str:
    _TASK_COUNTER[0] += 1
    return f"task{_TASK_COUNTER[0]}"


def task_message(
    task_id: str, state: str, label: str, detail: str = "", model: str = ""
) -> dict[str, Any]:
    """サブプロセスの状態イベント。state は start / done / fail。

    model は裏で動いているモデル名（gpt-5.4 等）。画面左下の一覧に添えて、
    「どのモデルが・いつ・何のために動いたか」を監視できるようにする
    （実際にそう要望された）。
    """
    return {
        "type": "task",
        "id": task_id,
        "state": state,
        "label": label,
        "detail": str(detail or "")[:80],
        "model": str(model or "")[:40],
    }


class HalfDuplexGate:
    """半二重（--echo-cancel half）: AI の声が鳴っている間、マイクを閉じる。

    内蔵マイク＋スピーカーだと、AI の声をマイクが拾ってサーバの VAD が
    誤検知し、AI が自分の声で自分に割り込むループになる（とぎれとぎれの正体）。
    もっとも確実で依存も増えない対処が「鳴っている間は送らない」。
    代償として**声での割り込みはできなくなる**（AI が話し終えてから話す）。

    鳴り終わりの残響・尾のエコーが VAD を蹴らないよう、止まってから
    HANGOVER 秒はマイクを閉じたままにする。
    """

    HANGOVER_SEC = 0.3

    def __init__(self, player: "AudioPlayer") -> None:
        self._player = player
        self._blocked_until = 0.0

    def process(self, chunk: bytes) -> bytes | None:
        """マイクの chunk を通すか捨てるか。音声コールバックから呼ばれる。"""
        if self._player.speaking():
            self._blocked_until = time.monotonic() + self.HANGOVER_SEC
            return None
        if time.monotonic() < self._blocked_until:
            return None
        return chunk


class SpeexEchoFilter:
    """speexdsp によるエコーキャンセル（--echo-cancel aec。任意依存）。

    マイク入力から「いまスピーカーで鳴らしている音（参照信号）」を差し引く。
    全二重（声での割り込み）を保ったまま、内蔵マイク＋スピーカーで使える。

    参照信号は AudioPlayer の出力コールバックが**実際にデバイスへ渡した
    バイト列**（無音埋め・ミュート・一時停止の無音も含む）。入出力とも
    blocksize=480（20ms）なので 1:1 に対応し、開始タイミングの差は
    speex の適応フィルタ（既定 200ms）が吸収する。

    speexdsp が無ければ ImportError のまま上げる（呼び出し側が案内して
    エコーキャンセル無しで続行する）。pyserial や bs4 と同じ任意依存の流儀。
    """

    FILTER_MS = 200
    FRAME_SAMPLES = 480          # 送受の blocksize と一致していること

    def __init__(self, player: "AudioPlayer") -> None:
        from speexdsp import EchoCanceller as SpeexEC   # 任意依存（遅延 import）

        self._frame_bytes = self.FRAME_SAMPLES * 2
        self._ec = SpeexEC.create(
            self.FRAME_SAMPLES,
            int(SAMPLE_RATE * self.FILTER_MS / 1000),
            SAMPLE_RATE,
        )
        # 参照信号の受け渡し。出力コールバック（再生スレッド）が append、
        # 入力コールバック（録音スレッド）が popleft。deque の両端操作は
        # CPython ではアトミックなのでロック不要。1秒ぶんで頭打ち。
        self._far: deque[bytes] = deque(maxlen=50)
        player.set_far_sink(self._far.append)

    def process(self, chunk: bytes) -> bytes | None:
        if len(chunk) != self._frame_bytes:
            return chunk        # 想定外のブロック長はそのまま通す
        try:
            far = self._far.popleft()
        except IndexError:
            far = b"\x00" * self._frame_bytes   # まだ何も鳴っていない
        try:
            return self._ec.process(chunk, far)
        except Exception:
            return chunk        # AEC の失敗で声そのものを失わない


def make_mic_filter(mode: str, player: "AudioPlayer") -> Any:
    """--echo-cancel の値からマイクのフィルタを作る。off/失敗は None。"""
    if mode == "half":
        print("[エコー対策] 半二重: AI の声が鳴っている間はマイクを閉じます"
              "（声での割り込みは無効）")
        return HalfDuplexGate(player)
    if mode == "aec":
        try:
            aec = SpeexEchoFilter(player)
        except ImportError:
            print("[エコー対策] speexdsp が見つかりません。エコーキャンセル無しで"
                  "続行します（brew install speexdsp && pip install speexdsp）",
                  file=sys.stderr)
            return None
        print("[エコー対策] speexdsp エコーキャンセル有効（全二重のまま）")
        return aec
    return None


# ミュート中の発話検知。この振幅（int16 のピーク）を超えたら「喋っている」と
# みなして画面に警告を出す。部屋の環境音・キーボード音は数百、普通の発話は
# 数千に届く。検知はローカルで行う——ミュート中は音声がサーバへ届かないので、
# サーバの VAD には頼れない。
MIC_ALERT_PEAK = 1500
MIC_ALERT_INTERVAL_SEC = 1.5


def mic_peak(chunk: bytes) -> int:
    """PCM chunk（s16 mono）の振幅のピーク。

    ミュート中の発話検知と、Orbital2 の LED の明るさ（音量フィードバック）に使う。
    """
    import numpy as np

    if len(chunk) < 2:
        return 0
    return int(np.abs(np.frombuffer(chunk, dtype="<i2")).max())


class MicMeter:
    """マイク入力の音量ピークの現在値。

    音声コールバック（録音スレッド）が 20ms ごとに書き、LED のループが読む。
    int の代入はアトミックなのでロックは要らない。値そのものが揺れることが
    価値（LED の明るさが声に追従する）なので、平滑化はしない。
    """

    def __init__(self) -> None:
        self.peak = 0


def list_audio_devices() -> dict:
    """入出力の音声デバイスの一覧（画面ヘッダのメニュー用）。

    PortAudio は起動後のデバイスの抜き差しを検知できない（一覧は初期化時に
    固定される）ので、列挙は起動時の1回でよい。失敗しても会話を壊さない
    （空のリストを返すだけで、メニューに「既定」しか並ばなくなる）。
    """
    inputs: list[dict] = []
    outputs: list[dict] = []
    try:
        for index, device in enumerate(sd.query_devices()):
            entry = {"index": index, "name": str(device.get("name", ""))[:40]}
            if device.get("max_input_channels", 0) > 0:
                inputs.append(entry)
            if device.get("max_output_channels", 0) > 0:
                outputs.append(entry)
    except Exception as error:
        print(f"[audio] デバイス一覧を取得できません: {error}", file=sys.stderr)
        return {"inputs": [], "outputs": []}
    return {"inputs": inputs, "outputs": outputs}


def find_audio_device(name: str, kind: str) -> int | None:
    """名前（部分一致・大文字小文字無視）または番号で音声デバイスを探す。

    Zoom 等の会議へ参加させるとき、仮想デバイス（BlackHole など）を
    起動時に固定で選ぶための入口（--mic / --speaker）。見つからなければ
    None（既定のデバイスで続行。会話を壊さない）。
    """
    name = (name or "").strip()
    if not name:
        return None
    pool = list_audio_devices()["inputs" if kind == "input" else "outputs"]
    if name.isdigit():
        index = int(name)
        return index if any(d["index"] == index for d in pool) else None
    lowered = name.lower()
    for device in pool:
        if lowered in device["name"].lower():
            return device["index"]
    return None


class MicDevice:
    """選択中のマイクデバイス。None は既定。

    version の変化が「ストリームを開き直せ」の合図になる。
    send_microphone_audio が 0.25 秒ごとに読み、変わっていたら
    いまのストリームを閉じて新しいデバイスで開き直す。
    """

    def __init__(self) -> None:
        self.index: int | None = None
        self.version = 0

    def set(self, index: int | None) -> None:
        self.index = index
        self.version += 1


async def send_microphone_audio(
    ws: Any,
    stop: asyncio.Event,
    muted: asyncio.Event,
    mic_filter: Any = None,
    on_muted_speech: Any = None,
    mic_meter: MicMeter | None = None,
    mic_device: MicDevice | None = None,
    recorder: "SessionRecorder | None" = None,
) -> None:
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=80)
    last_alert = [0.0]

    def callback(indata: bytes, frames: int, time_info: Any, status: sd.CallbackFlags) -> None:
        if status:
            print(f"[mic] {status}", file=sys.stderr)
        chunk = bytes(indata)
        # セッション記録（--record）: 人間の声はフィルタ・ミュートの前の生を
        # 残す（記録の左チャンネル。ロックと append のみで流儀は守る）。
        if recorder is not None:
            recorder.add_mic(chunk)
        peak = mic_peak(chunk)
        if mic_meter is not None:
            mic_meter.peak = peak   # LED の明るさが声に追従するための現在値
        if muted.is_set():
            # ミュート中に喋っている＝ミュートを忘れている可能性が高い。
            # 声は送らないまま、画面に「Mic is muted」の注意だけを出す。
            if on_muted_speech is not None and peak >= MIC_ALERT_PEAK:
                now = time.monotonic()
                if now - last_alert[0] >= MIC_ALERT_INTERVAL_SEC:
                    last_alert[0] = now
                    loop.call_soon_threadsafe(
                        lambda: asyncio.ensure_future(on_muted_speech())
                    )
            # **声の代わりに無音を送り続ける**（何も送らないのではなく）。
            # フレームが完全に途絶えると、発話の途中でミュートしたとき
            # サーバの VAD が「まだ喋っている最中」のまま固まり、応答の生成が
            # ターン終了待ちで保留される——解除した瞬間に溜まっていた発言が
            # 一斉に再開する、として実際に報告された。無音が流れていれば
            # VAD は普通に発話の終わりを検知し、会話は止まらない。
            loop.call_soon_threadsafe(put_audio_chunk, b"\x00" * len(chunk))
            return
        # エコー対策（--echo-cancel）。半二重なら捨てる、AEC なら差し引く。
        # どちらも I/O なし・待ちなしで、コールバックの流儀を守る。
        if mic_filter is not None:
            chunk = mic_filter.process(chunk)
            if not chunk:
                return
        loop.call_soon_threadsafe(put_audio_chunk, chunk)

    def put_audio_chunk(chunk: bytes) -> None:
        try:
            queue.put_nowait(chunk)
        except asyncio.QueueFull:
            pass

    def open_stream(device: int | None) -> sd.RawInputStream:
        return sd.RawInputStream(
            samplerate=SAMPLE_RATE,
            blocksize=480,
            dtype=DTYPE,
            channels=CHANNELS,
            device=device,
            callback=callback,
        )

    # 外側ループ: デバイスの切り替え（mic_device.version の変化）のたびに
    # ストリームを開き直す。コールバックと送信の「待たない」流儀はそのまま。
    while not stop.is_set():
        version = mic_device.version if mic_device is not None else 0
        device = mic_device.index if mic_device is not None else None
        try:
            stream = open_stream(device)
        except Exception as error:
            # 選んだデバイスが開けない（抜かれた等）。既定に戻して続ける。
            print(
                f"[mic] デバイス {device} を開けません（既定に戻します）: {error}",
                file=sys.stderr,
            )
            stream = open_stream(None)
        with stream:
            while not stop.is_set():
                if mic_device is not None and mic_device.version != version:
                    break   # 切り替えの合図。ストリームを開き直す
                try:
                    chunk = await asyncio.wait_for(queue.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue
                payload = {
                    "type": "input_audio_buffer.append",
                    "audio": base64.b64encode(chunk).decode("ascii"),
                }
                await ws.send(json.dumps(payload))


class AudioPlayer:
    """音声出力。どこもブロックしないことが要件。

    サーバは音声を実時間の約5倍の速さで送ってくる（実測: 71秒の音声が14.5秒で到着）。
    そのため長い応答では手元に数十秒ぶんが積み上がる。ここを素朴に作ると次の
    2つが同時に壊れる。

    - 割り込んでも手元のぶんが鳴り終わるまで喋り続ける（反応しないように見える）
    - 終了時に鳴り終わるのを待って固まる（Ctrl-C が効かない）

    ブロッキング書き込み（RawOutputStream.write）はどちらの原因にもなる。
    スレッドへ逃がしても解決しない。asyncio.run() は終了時に既定エグゼキュータの
    スレッド join を無期限で待つため、バッファ待ちで止まっているスレッドが
    あると、そこで永久に固まる。

    そこで PortAudio のコールバック方式にする。音声はコールバックが自分で
    引き取りにくるので、こちら側は待たされる場所がひとつも無くなる。
    """

    def __init__(self, max_seconds: float = OUTPUT_BUFFER_SECONDS) -> None:
        self._chunks: deque[bytes] = deque()
        self._head = b""
        self._lock = threading.Lock()
        # セッション記録（--record）。実際に鳴らしたブロックを右チャンネルに残す
        self._recorder: "SessionRecorder | None" = None
        # 出力ストリームの死活監視（ensure_alive）。0 = まだ開いていない
        self._last_callback = 0.0
        self._buffered = 0          # 未再生のバイト数
        # 受け取った累計と、実際に鳴った累計。差が「まだ耳に届いていない量」。
        # 書き起こしを耳の速さに合わせるための時計として SpeechPacer が読む。
        self._written = 0
        self._played = 0
        self._max_bytes = int(max_seconds * SAMPLE_RATE * 2)
        self._stream: sd.RawOutputStream | None = None
        # 出力デバイス。None は既定。set_output_device() で開き直す。
        self._device: int | None = None
        # ミュート。スピーカーを黙らせるだけで、再生の時計は止めない。
        # バッファは通常どおり消費するので、書き起こしの配布（SpeechPacer）や
        # 地図・字幕は喋っているのと同じテンポで進む。
        self._muted = False
        # 一時停止。ミュートと違い**消費そのものを止める**。played_seconds が
        # 進まないので、書き起こし・字幕・地図もそこで一緒に止まり、解除すると
        # 続きから流れる（会話の時計ごと止める、が意図した動作）。
        self._paused = False
        # エコーキャンセルの参照信号の出口（--echo-cancel aec のときだけ設定）。
        # **実際にデバイスへ渡したバイト列**を毎コールバック必ず渡す。
        # 無音・ミュート・一時停止も含めて時間的に連続でないと、
        # マイク側のフレームと 1:1 の対応が崩れて AEC が収束しない。
        self._far_sink: Any = None
        # 効果音（操作のビープ）。**会話の音声とは別枠**で持つ。
        # 一時停止・ミュートの影響を受けずに鳴り（一時停止 ON のビープが
        # 本人に聞こえないと意味がない）、played_seconds も進めない
        # （会話の時計を汚すと字幕・地図の同期がずれる）。
        self._fx = b""
        # いま実際に鳴らしている音の振幅ピーク（Orbital2 LED の明るさ用）。
        # 出力コールバックが毎ブロック書く。無音・一時停止・ミュートは 0。
        self._out_peak = 0
        # 「無音」の実体。デジタル 0 を流し続けると、macOS のスピーカーや
        # Bluetooth 機器が省電力で眠り、次の実音の**先頭 100〜300ms が
        # ウェイクアップ中に飲まれる**（「発話の最初が欠ける」の正体）。
        # ±1 LSB（-90dBFS・可聴外）のディザを流してデバイスを起こしておく。
        pattern = b"\x01\x00" * 120 + b"\xff\xff" * 120   # 約100Hz・振幅1
        self._quiet_pattern = pattern * 8

    def _quiet(self, need: int) -> bytes:
        """聞こえない極小レベルの「無音」。デバイスを眠らせないための埋め草。"""
        repeated = self._quiet_pattern * (need // len(self._quiet_pattern) + 1)
        return repeated[:need]

    def set_far_sink(self, sink: Any) -> None:
        self._far_sink = sink

    def play_effect(self, pcm: bytes) -> None:
        """短い効果音（ビープ）を鳴らす。会話より優先して即座に出る。"""
        with self._lock:
            if len(self._fx) < SAMPLE_RATE * 2 * 2:   # 2秒で頭打ち（連打の保険）
                self._fx += pcm

    # -- 再生スレッドから呼ばれる ---------------------------------------
    def _callback(self, outdata: Any, frames: int, time_info: Any, status: Any) -> None:
        # 死活監視の脈拍。コールバックはバッファが空でも（無音のディザを
        # 流すために）呼ばれ続けるので、止まった＝ストリームが死んでいる。
        self._last_callback = time.monotonic()
        need = frames * 2  # int16 モノラル
        with self._lock:
            fx = self._fx[:need]
            if fx:
                self._fx = self._fx[len(fx):]
            paused = self._paused
        if fx:
            # 効果音の間は会話の消費を止める（0.2秒程度）。時計も進まないので
            # 字幕・地図はその分だけ静かに待ち、ずれは生まれない。
            block = fx + self._quiet(need - len(fx))
            outdata[:] = block
            self._out_peak = mic_peak(block)
            if self._far_sink is not None:
                self._far_sink(block)   # 鳴らした音は AEC の参照にも入れる
            if self._recorder is not None:
                self._recorder.add_ai(block)
            return
        if paused:
            # 消費せず無音を出す。頭出しの位置は動かない。
            block = self._quiet(need)
            outdata[:] = block
            self._out_peak = 0
            if self._far_sink is not None:
                self._far_sink(block)
            if self._recorder is not None:
                self._recorder.add_ai(block)
            return
        out = bytearray()
        with self._lock:
            while len(out) < need and (self._head or self._chunks):
                if not self._head:
                    self._head = self._chunks.popleft()
                take = min(need - len(out), len(self._head))
                out += self._head[:take]
                self._head = self._head[take:]
                self._buffered -= take
                self._played += take   # 無音で埋めたぶんは数えない
        if len(out) < need:
            out += self._quiet(need - len(out))   # 無音で埋める（途切れても止めない）
        if self._muted:
            # 読み進めた上で無音を出す。ここで消費を止めると、解除した瞬間に
            # 溜まっていた古い発話が鳴り出してしまう。
            out = self._quiet(need)
        final = bytes(out)
        outdata[:] = final
        # いま鳴らしている音量（LED の明るさ用）。ミュートの無音も正しく 0 になる。
        self._out_peak = mic_peak(final)
        if self._far_sink is not None:
            self._far_sink(final)
        if self._recorder is not None:
            self._recorder.add_ai(final)

    # -- イベントループから呼ばれる -------------------------------------
    def start(self) -> None:
        self._stream = sd.RawOutputStream(
            samplerate=SAMPLE_RATE,
            blocksize=480,
            dtype=DTYPE,
            channels=CHANNELS,
            device=self._device,
            callback=self._callback,
        )
        self._stream.start()
        self._last_callback = time.monotonic()

    # コールバックがこの秒数止まっていたら、ストリームは死んでいる
    # （出力デバイスの切断・スリープ・切り替えで PortAudio が黙って止まる
    # ことがある。ディザを流し続けているので、健全なら必ず脈がある）。
    STALL_RESTART_SEC = 2.0

    def ensure_alive(self) -> bool:
        """出力ストリームが黙って死んでいたら開き直す。復旧したら True。

        呼び元は pace_speech（0.1秒ごとの定期タスク）。ストリームが死ぬと、
        (1) 声もチャイムも鳴らない、(2) バッファが減らず audio_active() が
        立ちっぱなしになり、裏の完了通知が永遠に発話されない、
        (3) 字幕だけが stall 保険で進む——「トランスクリプトには発言が
        あるのに声が聞こえない」として実際に報告された。
        バッファはストリームと独立なので、開き直せば未再生分は続きから鳴る。
        """
        if self._stream is None or self._last_callback == 0.0:
            return False
        if time.monotonic() - self._last_callback < self.STALL_RESTART_SEC:
            return False
        print("[audio] 出力が停止していたため開き直します", file=sys.stderr)
        stream = self._stream
        self._stream = None
        with contextlib.suppress(Exception):
            stream.abort()
        with contextlib.suppress(Exception):
            stream.close()
        try:
            self.start()
        except Exception:
            # 選んだデバイスが消えている（抜かれた等）。既定へ戻して開く。
            self._device = None
            try:
                self.start()
            except Exception as error:
                print(f"[audio] 出力を開き直せません: {error}", file=sys.stderr)
                self._last_callback = time.monotonic()   # 再試行の連打を防ぐ
                return False
        return True

    def set_output_device(self, index: int | None) -> bool:
        """出力デバイスを切り替える。開けなければ元のデバイスへ戻して False。

        バッファ（deque）はストリームと独立なので、ストリームを開き直しても
        未再生の音声は失われない。新しいデバイスのコールバックが続きから
        引き取る（時計 written/played も乱れない）。
        """
        previous = self._device
        stream = self._stream
        self._stream = None
        if stream is not None:
            with contextlib.suppress(Exception):
                stream.abort()
            with contextlib.suppress(Exception):
                stream.close()
        self._device = index
        if stream is None:
            # まだ start() していない。選択だけ覚えて、次の start() が反映する。
            return True
        try:
            self.start()
        except Exception as error:
            print(f"[audio] 出力デバイス {index} を開けません: {error}", file=sys.stderr)
            self._device = previous
            with contextlib.suppress(Exception):
                self.start()   # 元のデバイスで鳴り続けさせる
            return False
        return True

    def set_muted(self, muted: bool) -> None:
        with self._lock:
            self._muted = bool(muted)

    def set_paused(self, paused: bool) -> None:
        with self._lock:
            self._paused = bool(paused)

    @property
    def paused(self) -> bool:
        with self._lock:
            return self._paused

    def speaking(self) -> bool:
        """いま実際に声が流れているか（画面の波形インジケータ用）。

        一時停止中は流れていない。ミュートは「鳴っていないが喋っている」
        状態（字幕が代わりに進む）なので、喋っている扱いのまま。
        """
        with self._lock:
            return not self._paused and self._buffered > SAMPLE_RATE // 10  # 0.05秒

    def output_level(self) -> int:
        """いま実際に鳴らしている音の振幅ピーク（0〜32767。LED の明るさ用）。"""
        return self._out_peak

    def write(self, chunk: bytes) -> None:
        with self._lock:
            if self._buffered + len(chunk) > self._max_bytes:
                return          # 天井。捨てても会話は続く
            self._chunks.append(chunk)
            self._buffered += len(chunk)
            self._written += len(chunk)

    def flush(self) -> float:
        """再生待ちを捨てる。捨てた秒数を返す。"""
        with self._lock:
            seconds = self._buffered / (SAMPLE_RATE * 2)
            # 捨てたぶんは鳴らないので、受け取った累計からも取り消す。
            # そうしないと played が written に永久に追いつかなくなる。
            self._written -= self._buffered
            self._chunks.clear()
            self._head = b""
            self._buffered = 0
        return seconds

    def buffered_seconds(self) -> float:
        with self._lock:
            return self._buffered / (SAMPLE_RATE * 2)

    def written_seconds(self) -> float:
        """受け取った音声の累計秒数。書き起こしの位置を刻む物差し。"""
        with self._lock:
            return self._written / (SAMPLE_RATE * 2)

    def played_seconds(self) -> float:
        """実際に鳴った累計秒数。いま耳に届いているところ。"""
        with self._lock:
            return self._played / (SAMPLE_RATE * 2)

    async def drain(self, timeout: float = 60.0) -> None:
        """再生待ちが無くなるまで待つ。締めの言葉を切らずに鳴らし切るため。"""
        deadline = time.monotonic() + timeout
        while self.buffered_seconds() > 0.05 and time.monotonic() < deadline:
            await asyncio.sleep(0.2)

    def set_recorder(self, recorder: "SessionRecorder | None") -> None:
        """セッション記録（--record）へ、実際に鳴らした音を流し込む。"""
        self._recorder = recorder

    def close(self) -> None:
        self.flush()
        stream = self._stream
        self._stream = None
        if stream is None:
            return
        with contextlib.suppress(Exception):
            stream.abort()   # 残りを鳴らさずに止める
        with contextlib.suppress(Exception):
            stream.close()


class SessionRecorder:
    """評価実験用のセッション完全記録（--record）。

    sessions/<開始時刻>/ に2つのファイルを書く。

    - ``replay.jsonl`` — 画面へ流れた**すべての** WebSocket メッセージを、
      セッション開始からのミリ秒つきで1行ずつ。地図のパッチ・字幕・発話・
      参照事例・タスク表示・通知…画面の動きの素がそのまま入る。
      再生は replay_session.py（AI・API 不要）。
    - ``replay.wav`` — ステレオ 24kHz s16。**左=マイク（人間）、右=AI の
      実再生**。AI 側は AudioPlayer が実際に鳴らしたブロック（割り込みで
      flush された音は入らず、無音・効果音・ミュートもそのまま）なので、
      記録は耳で聞こえたものと一致する。

    流儀は AudioPlayer と同じ: 音声コールバックから呼ばれる add_mic /
    add_ai はロックと append だけで I/O をしない。ファイルへの書き出しは
    writer タスク（run）が約0.5秒ごとにまとめて行い、WAV ヘッダを毎回
    書き直すので、途中でプロセスが落ちても再生できるファイルが残る。

    左右の整列: 各サイドは自分のデバイスのクロックで届くので、開始のずれ・
    デバイス切り替えの空白は「録音開始からの経過時間に対する不足」が
    GAP_PAD_SEC を超えたときに無音で詰めて合わせる。書き出すのは両サイドが
    揃ったぶんだけ（末尾の端数は次のフラッシュに持ち越す）。
    """

    FLUSH_SEC = 0.5
    GAP_PAD_SEC = 0.5

    def __init__(self, directory: Path) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        self._t0 = time.monotonic()
        self._lock = threading.Lock()
        self._pcm = {"mic": bytearray(), "ai": bytearray()}
        self._pcm_total = {"mic": 0, "ai": 0}   # パッド込みの累計（整列の物差し）
        self._event_lines: list[str] = []
        self._events_file = open(directory / "replay.jsonl", "a", encoding="utf-8")
        self._wav = open(directory / "replay.wav", "w+b")
        self._wav.write(self._wav_header(0))
        self._frames = 0
        self._closed = False

    @staticmethod
    def _wav_header(data_bytes: int) -> bytes:
        # ステレオ 24kHz s16 の RIFF ヘッダ（44バイト）。サイズは後から書き直す。
        import struct

        return (
            b"RIFF" + struct.pack("<I", 36 + data_bytes) + b"WAVE"
            + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 2, SAMPLE_RATE,
                                    SAMPLE_RATE * 4, 4, 16)
            + b"data" + struct.pack("<I", data_bytes)
        )

    # ---- 音声（audio コールバックから。ロックと append のみ） ----------

    def _add(self, side: str, chunk: bytes) -> None:
        if self._closed or not chunk:
            return
        with self._lock:
            expected = int((time.monotonic() - self._t0) * SAMPLE_RATE) * 2
            deficit = expected - self._pcm_total[side] - len(chunk)
            if deficit > int(SAMPLE_RATE * self.GAP_PAD_SEC) * 2:
                pad = deficit - (deficit % 2)
                self._pcm[side] += b"\x00" * pad
                self._pcm_total[side] += pad
            self._pcm[side] += chunk
            self._pcm_total[side] += len(chunk)

    def add_mic(self, chunk: bytes) -> None:
        self._add("mic", chunk)

    def add_ai(self, chunk: bytes) -> None:
        self._add("ai", chunk)

    # ---- 画面イベント（イベントループから） ---------------------------

    def note_event(self, message: dict[str, Any]) -> None:
        if self._closed:
            return
        t = int((time.monotonic() - self._t0) * 1000)
        try:
            line = json.dumps({"t": t, "m": message}, ensure_ascii=False)
        except (TypeError, ValueError):
            return   # JSON にならないものは画面にも送れていない
        with self._lock:
            self._event_lines.append(line)

    # ---- 書き出し ----------------------------------------------------

    def _flush(self) -> None:
        with self._lock:
            lines = self._event_lines
            self._event_lines = []
            n = min(len(self._pcm["mic"]), len(self._pcm["ai"]))
            n -= n % 2   # int16 の途中で切らない
            mic = bytes(self._pcm["mic"][:n])
            ai = bytes(self._pcm["ai"][:n])
            del self._pcm["mic"][:n]
            del self._pcm["ai"][:n]
        if lines:
            self._events_file.write("\n".join(lines) + "\n")
            self._events_file.flush()
        if n:
            # int16 のインターリーブ（L, R, L, R…）。ステップ付きスライスは
            # C 実装なので、numpy を持ち込まなくても十分速い。
            stereo = bytearray(2 * n)
            stereo[0::4] = mic[0::2]   # 左 = マイクの下位バイト
            stereo[1::4] = mic[1::2]   # 左 = マイクの上位バイト
            stereo[2::4] = ai[0::2]    # 右 = AI の下位バイト
            stereo[3::4] = ai[1::2]    # 右 = AI の上位バイト
            self._wav.seek(0, 2)   # 末尾へ
            self._wav.write(stereo)
            self._frames += n // 2
            # ヘッダを毎回書き直す。クラッシュしても再生できるファイルが残る。
            self._wav.seek(0)
            self._wav.write(self._wav_header(self._frames * 4))
            self._wav.flush()

    async def run(self, stop: asyncio.Event) -> None:
        """writer タスク。停止で最後のぶんまで書いて閉じる。"""
        try:
            while not stop.is_set():
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=self.FLUSH_SEC)
                await asyncio.to_thread(self._flush)
        finally:
            self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(Exception):
            self._flush()
        with contextlib.suppress(Exception):
            self._events_file.close()
        with contextlib.suppress(Exception):
            self._wav.close()


def make_emitter(
    utterances: asyncio.Queue[dict[str, Any]] | None, role: str
) -> Callable[[str, bool], None]:
    """Thoughtspace へ発話を渡す口を作る。詰まっていたら捨てる（決して待たない）。"""

    def emit(text: str, final: bool) -> None:
        if utterances is None or not text:
            return
        try:
            utterances.put_nowait({"role": role, "text": text, "final": final})
        except asyncio.QueueFull:
            pass

    return emit


class SpeechPacer:
    """アシスタントの書き起こしを、実際に耳へ届く速さに合わせて配る。

    サーバは音声を実時間の約5倍で送ってくる（AudioPlayer の説明を参照）。
    書き起こしも音声と一緒に同じ速さで届くので、素朴に流すと、耳がまだ
    「ひとつめの課題は」を聞いている間に、画面の要点も地図も3つめまで
    進んでしまう。実際に「箇条書きと喋っている内容が合っていない」という
    形で現れる。長い応答では30秒以上先へ行く。

    そこで、書き起こしが届いた時点の「受け取った音声の累計位置」を覚えておき、
    再生がそこに追いつくまで配らない。画面は耳より先へ行かない。

    ここでも待たない。tick() は再生位置を見るだけで、I/O も待ちも無い。
    """

    def __init__(
        self, player: AudioPlayer, emit: Callable[[str, bool], None], echo: bool = True
    ) -> None:
        self._player = player
        self._emit = emit
        self._echo = echo
        # (その文字が鳴り始める音声位置(秒), そこまでの全文, 発話の確定か)
        # 複数の発話を跨いで持てる。音声は実時間の約5倍で届くため、前の
        # 応答の**音がまだ鳴っている間**に次の response が始まるのは普通
        # （検索完了などの差し込みが response.create を送る）。ここで前の
        # 応答の未配信分を捨てると、鳴っている声の字幕が出ない
        # （実際に「喋っているのに字幕が出ない」と報告された）。
        self._pending: deque[tuple[float, str, bool]] = deque()
        self._released = ""
        self._muted = False
        # 再生が進んでいるかの見張り。止まったまま黙り込まないための保険。
        self._last_played = player.played_seconds()
        self._stalled_since = time.monotonic()

    def player_speaking(self) -> bool:
        """AI の声がいま実際に流れているか（波形インジケータ用）。"""
        return self._player.speaking()

    def player_ensure_alive(self) -> None:
        """出力ストリームの死活監視（pace_speech から定期的に呼ばれる）。"""
        ensure = getattr(self._player, "ensure_alive", None)
        if ensure is not None:
            ensure()

    def begin(self) -> None:
        """新しい応答の開始。

        **正常に終わった前の応答の未配信分は捨てない**（上記。まだ耳に
        届いている途中の字幕がここで消えていた）。捨てるのは割り込み
        （interrupt）のときだけ。ここでは「以降の書き起こしを受け付ける」
        状態に戻すだけにする。
        """
        self._muted = False
        self._stalled_since = time.monotonic()

    def add(self, text: str) -> None:
        """書き起こしの delta。text はその時点までの全文。"""
        if self._muted:
            return
        self._pending.append((self._player.written_seconds(), text, False))

    def finish(self, text: str) -> None:
        """発話の終わり。再生がそこまで進んだ時点で確定として配る。"""
        if self._muted:
            return
        self._pending.append((self._player.written_seconds(), text, True))

    def interrupt(self) -> None:
        """割り込み。鳴らなかったぶんの文字は配らない。

        捨てた音声に対応する文字を後から配ると、誰も聞いていない内容が
        画面と会話履歴に残る。実際には喋っていないので、そこで打ち切る。
        """
        spoken = self._released
        self._pending.clear()
        self._released = ""
        self._muted = True     # 遅れて届く done は無視する
        if spoken:
            self._emit(spoken, True)
            if self._echo:
                print()

    def tick(self) -> None:
        """再生位置に追いついたぶんを配る。0.1秒ごとに呼ばれる。"""
        played = self._player.played_seconds()

        # 再生が止まっている（デバイスが黙った、音声の来ない応答だった）まま
        # 待ち続けると、画面も端末も何も出ないまま固まる。耳に合わせるのは
        # 先へ行かせないためであって、止めるためではないので、諦めて配る。
        # ただし**一時停止中は除く**。止まっているのは意図した状態なので、
        # ここで諦めて配ると、止めたはずの字幕・地図だけが先へ進んでしまう。
        now = time.monotonic()
        if played > self._last_played or not self._pending or self._player.paused:
            self._last_played = played
            self._stalled_since = now
        stalled = now - self._stalled_since >= PACER_STALL_SEC

        # 追いついたぶんを順に処理する。発話の確定（final）が境界になり、
        # そこで途中経過をまとめて確定として配る。複数の発話が並んでいても
        # （前の応答の残り＋次の応答）、境界ごとに正しく区切られる。
        partial: str | None = None
        while self._pending and (stalled or self._pending[0][0] <= played):
            _, text, final = self._pending.popleft()
            if final:
                # 確定は全文を持っているので、直前の途中経過は出さなくてよい。
                if self._echo:
                    grown = (
                        text[len(self._released):]
                        if text.startswith(self._released)
                        else text
                    )
                    print(grown, end="", flush=True)
                    print()
                self._released = ""
                partial = None
                self._emit(text, True)
            else:
                partial = text

        if partial is not None and partial != self._released:
            if self._echo:
                grown = (
                    partial[len(self._released):]
                    if partial.startswith(self._released)
                    else partial
                )
                print(grown, end="", flush=True)
            self._released = partial
            self._emit(partial, False)


async def pace_speech(
    pacer: SpeechPacer,
    stop: asyncio.Event,
    on_speaking: Any = None,
) -> None:
    """SpeechPacer を回す。音声・受信のどちらもブロックしない独立したタスク。

    ついでに「AI の声がいま実際に流れているか」を見張り、変化したときだけ
    on_speaking(bool) を呼ぶ（ヘッダの波形インジケータ用）。再生位置を
    読むだけなので、このループの性質（待たない・ブロックしない）は変わらない。
    """
    speaking = False
    while not stop.is_set():
        pacer.tick()
        # 出力ストリームの死活監視。死んでいたら開き直す（詳細は ensure_alive）。
        try:
            pacer.player_ensure_alive()
        except Exception:
            pass
        if on_speaking is not None:
            active = pacer.player_speaking()
            if active != speaking:
                speaking = active
                try:
                    await on_speaking(speaking)
                except Exception:
                    pass   # 画面への通知の失敗で音声側を巻き込まない
        await asyncio.sleep(PACER_TICK_SEC)


async def retry_pending_speech(bridges: tuple[Any, ...], stop: asyncio.Event) -> None:
    """抑制されて言えなかった完了通知を、条件が晴れた時点で必ず発話させる。

    各ブリッジの _inject は、AI が喋っている最中・ユーザーの発話中・動画の
    再生中・前の応答の音が鳴っている間は response.create を送らず、文脈に
    入れるだけにする（§6.1）。従来は「次のターンが自然に拾う」に任せて
    いたが、ユーザーがマイクを切って完了を待っているときは次のターンが
    来ないし、フラグがどこかで立ちっぱなしになると完了が**永遠に**声に
    ならない（ファイル保存の完了が一度も発話されなかった、と実際に
    報告された）。ここで1秒ごとに見張り、晴れたら1回だけ喋らせる。
    1つの response がその時点の文脈すべてに答えるので、保留は全ブリッジ
    まとめて下ろす（複数回 create すると同じ話を繰り返す）。"""
    while not stop.is_set():
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        if stop.is_set():
            return
        await flush_pending_speech(bridges)


async def flush_pending_speech(bridges: tuple[Any, ...]) -> bool:
    """保留された発話を、条件が揃っていれば1回だけ送る。送ったら True。"""
    for bridge in bridges:
        if bridge is None or not getattr(bridge, "pending_speak", False):
            continue
        if (bridge._response_active or bridge.user_speaking
                or bridge.video_playing or bridge.audio_active()):
            return False   # まだ喋らせられない（次の見張りで再判定）
        ws = bridge._ws
        if ws is None:
            return False
        for other in bridges:
            if other is not None:
                other.pending_speak = False
        try:
            await ws.send(json.dumps({"type": "response.create"}))
        except Exception:
            return False
        return True
    return False


async def receive_events(
    ws: Any,
    player: AudioPlayer,
    stop: asyncio.Event,
    verbose: bool,
    utterances: asyncio.Queue[dict[str, Any]] | None = None,
    search: Any = None,
    screen: Any = None,
    pacer: SpeechPacer | None = None,
    shelf: Any = None,
    engine: Any = None,
    control: Any = None,
    writer: Any = None,
    expert: Any = None,
    artist: Any = None,
    chat: Any = None,
    participation: str = "voice",
) -> None:
    """Realtime のイベントを捌く。

    Thoughtspace への受け渡しは put_nowait のみで、この関数は決して待たない。
    キューが詰まった場合はその断片を捨てる。音声の遅延を増やさないことが
    書き起こしを1つ取りこぼさないことより優先される。

    アシスタントの書き起こしだけは SpeechPacer を通す。音声より先に届くので、
    そのまま流すと画面が耳を追い越す。
    """

    emit_user = make_emitter(utterances, "user")
    if pacer is None:
        pacer = SpeechPacer(player, make_emitter(utterances, "assistant"))
    # テキスト参加（--participation text）の応答。音声が無いので pacer を
    # 通さず、届いた順にそのまま engine へ（字幕・左パネル・抽出は同じ経路）。
    emit_assistant_text = make_emitter(utterances, "assistant")
    current_text = ""

    current_transcript = ""
    user_transcript = ""
    announced = False
    # いま生きている応答の id と、キャンセル済みの id。キャンセルした応答の
    # 音声・書き起こしイベントは、こちらの片付け（flush / interrupt）の後にも
    # 遅れて届くことがあり、素通しすると次の応答に混入する。
    active_response_id = ""
    cancelled_ids: set[str] = set()

    def _stale_response(event: dict[str, Any]) -> bool:
        rid = event.get("response_id") or ""
        if not rid:
            return False   # id を運ばないイベントは判定できないので通す
        if rid in cancelled_ids:
            return True
        return bool(active_response_id) and rid != active_response_id

    async for raw in ws:
        event = json.loads(raw)
        event_type = event.get("type")

        if verbose:
            print(json.dumps(event, ensure_ascii=False))

        if event_type == "response.output_audio.delta":
            # **いま生きている応答のもの以外は捨てる。** キャンセルした応答の
            # 音声・書き起こしが flush/interrupt の**後に**遅れて届くと、
            # 次の応答のものとして再生キューと字幕に混入し、「発声されて
            # いない文が記録に残る」として現れる（実際に報告された）。
            if _stale_response(event):
                continue
            player.write(base64.b64decode(event["delta"]))
        elif event_type == "response.output_audio_transcript.delta":
            if _stale_response(event):
                continue
            # そのまま流すと音声より先に進む。鳴る位置に合わせて配る。
            current_transcript += event.get("delta", "")
            pacer.add(current_transcript)
        elif event_type == "response.output_audio_transcript.done":
            if _stale_response(event):
                current_transcript = ""
                continue
            pacer.finish(event.get("transcript") or current_transcript)
            current_transcript = ""
        elif event_type in {"response.output_text.delta", "response.text.delta"}:
            # テキストで返る応答（--participation text）。音声の書き起こしと
            # 同じ口で engine へ流すので、字幕・左パネル・地図はそのまま育つ。
            if _stale_response(event):
                continue
            current_text += event.get("delta", "")
            emit_assistant_text(current_text, False)
        elif event_type in {"response.output_text.done", "response.text.done"}:
            if _stale_response(event):
                current_text = ""
                continue
            final_text = (event.get("text") or current_text).strip()
            current_text = ""
            if final_text:
                emit_assistant_text(final_text, True)
                print(f"\nAI（テキスト）: {final_text}")
                if chat is not None:
                    # 会議のチャットへ。待たない（UI 自動化は数秒かかる）。
                    chat.post_later(final_text)
        elif event_type == "conversation.item.input_audio_transcription.delta":
            # 発話の途中でも地形を更新するための材料。ターン終了を待たない。
            user_transcript += event.get("delta", "")
            emit_user(user_transcript, False)
        elif event_type == "conversation.item.input_audio_transcription.completed":
            transcript = event.get("transcript")
            emit_user(transcript or user_transcript, True)
            user_transcript = ""
            if transcript:
                print(f"\nあなた: {transcript}")
            # 影の思考層（--no-shadow で無効）。発話の確定ごとに、裏で
            # 上位モデルに深い応答の材料を作らせる。待たない・喋らせない。
            shadow = getattr(control, "shadow", None) if control is not None else None
            if shadow is not None:
                shadow.on_user_utterance(transcript or "")
        elif event_type == "input_audio_buffer.speech_started":
            # ユーザーが話し始めた。サーバ側は interrupt_response で生成を止めるが、
            # 手元に溜まっている数十秒ぶんは自分で捨てないと鳴り続ける。
            # いまの応答はキャンセル扱いにして、遅れて届く delta も弾く。
            if active_response_id:
                cancelled_ids.add(active_response_id)
            dropped = player.flush()
            # 鳴らずに捨てた音声ぶんの書き起こしも配らない（喋っていないため）。
            pacer.interrupt()
            # 喋っている間は、検索・読み込みの完了が response.create を
            # 送らないようにする（AI がユーザーに割り込む形になる）。
            for bridge in (search, shelf, writer, expert, artist):
                if bridge is not None:
                    bridge.user_speaking = True
            if control is not None:
                # 一時停止はユーザーの発話で解除する（再生待ちは今 flush で
                # 消えたので、残しても再開する中身が無い）。波形も点ける。
                await control.note_interrupt()
                await control.note_user_speaking(True)
            if dropped > 0.3:
                # 「発話が単語の途中で突然止まる」の主因は、この割り込みが
                # 実際の発話ではない物音・エコーで発火するケース。いつ・
                # 何秒切られたかを log.md に残す（後から発話の有無と突き合わせて
                # 誤検知かどうか判定できる。§16 のエコー対策も参照）。
                if control is not None:
                    control._log(
                        "割り込み",
                        f"ユーザー発話の検知で再生待ち {dropped:.1f} 秒を破棄",
                    )
                elif verbose:
                    print(f"[割り込み] 再生待ち {dropped:.1f} 秒を破棄", file=sys.stderr)
        elif event_type == "input_audio_buffer.speech_stopped":
            for bridge in (search, shelf, writer, expert, artist):
                if bridge is not None:
                    bridge.user_speaking = False
            if control is not None:
                await control.note_user_speaking(False)
        elif event_type == "response.function_call_arguments.done":
            name = event.get("name", "")
            if name == LOOK_TOOL["name"] and screen is not None:
                await screen.handle_function_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == DOCUMENT_TOOL["name"] and shelf is not None:
                await shelf.handle_function_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == FIGURE_TOOL["name"] and shelf is not None:
                await shelf.handle_figure_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == LOAD_TOOL["name"] and shelf is not None:
                await shelf.handle_load_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == WRITE_TOOL["name"] and writer is not None:
                await writer.handle_function_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == EXPERT_TOOL["name"] and expert is not None:
                await expert.handle_function_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == GRAPHIC_TOOL["name"] and artist is not None:
                # 検索と同じ2段構え。作図は数十秒かかるのでここでは待たない。
                await artist.handle_function_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name == FILES_TOOL["name"] and control is not None:
                await control.handle_files_call(event.get("call_id", ""))
            elif name == HIGHLIGHT_TOOL["name"] and control is not None:
                await control.handle_highlight_call(
                    event.get("call_id", ""), event.get("arguments", "")
                )
            elif name in (
                OUTLINE_TOOL["name"], DIAGRAM_TOOL["name"], TABLE_TOOL["name"],
                CLOSE_TOOL["name"], REOPEN_TOOL["name"],
            ) and engine is not None:
                # 表示は即座なので、ここで応答してすぐ喋らせる。
                try:
                    payload = json.loads(event.get("arguments") or "{}")
                except json.JSONDecodeError:
                    payload = {}
                if name == CLOSE_TOOL["name"]:
                    reply = await engine.close_display()
                elif name == REOPEN_TOOL["name"]:
                    reply = await engine.reopen_display(
                        str(payload.get("title") or ""),
                        control.docked_displays() if control is not None else [],
                    )
                elif name == DIAGRAM_TOOL["name"]:
                    reply = await engine.present_diagram(
                        str(payload.get("title") or ""),
                        str(payload.get("mermaid") or ""),
                    )
                elif name == TABLE_TOOL["name"]:
                    reply = await engine.present_table(
                        str(payload.get("title") or ""),
                        list(payload.get("columns") or []),
                        list(payload.get("rows") or []),
                    )
                else:
                    reply = await engine.present_key_points(
                        str(payload.get("title") or ""),
                        list(payload.get("points") or []),
                    )
                await ws.send(
                    json.dumps(
                        {
                            "type": "conversation.item.create",
                            "item": {
                                "type": "function_call_output",
                                "call_id": event.get("call_id", ""),
                                "output": reply,
                            },
                        },
                        ensure_ascii=False,
                    )
                )
                await ws.send(json.dumps({"type": "response.create"}))
            elif search is not None:
                await search.handle_function_call(
                    name, event.get("call_id", ""), event.get("arguments", "")
                )
        elif event_type == "response.created":
            active_response_id = (event.get("response") or {}).get("id") or ""
            pacer.begin()
            if participation == "text" and control is not None:
                # 声が無いので「AI が話している」はテキスト生成中で代用する
                # （ヘッダの波形・沈黙の継ぎ穂の起点）。
                with contextlib.suppress(Exception):
                    await control.note_agent_speaking(True)
            for bridge in (search, shelf, writer, expert, artist):
                if bridge is not None:
                    bridge.set_response_active(True)
                    # サーバが応答を作り始めた＝ユーザーのターンは終わっている。
                    # speech_stopped を取りこぼしても、ここで必ず立て直す
                    # （立てっぱなしだと完了通知が二度と発話されなくなる）。
                    bridge.user_speaking = False
                    # この応答が文脈（差し込み済みの完了通知）ごと拾うので、
                    # 保留は下ろす（残すと同じ話をもう一度させてしまう）。
                    bridge.pending_speak = False
        elif event_type == "error":
            print(json.dumps(event, ensure_ascii=False, indent=2), file=sys.stderr)
        elif event_type == "session.updated":
            # session.update は会話中も送る（注視・資料・要点の反映）。
            # 案内は最初の1回だけにしないと、喋っている途中に何度も割り込む。
            if not announced:
                announced = True
                print("接続しました。日本語で話しかけてください。終了は Ctrl-C です。")
        elif event_type in {"response.done", "response.cancelled"}:
            if event_type == "response.cancelled":
                cancelled_id = (event.get("response") or {}).get("id") or ""
                if cancelled_id:
                    cancelled_ids.add(cancelled_id)
                dropped = player.flush()
                pacer.interrupt()
                if dropped > 0.3 and control is not None:
                    control._log(
                        "割り込み",
                        f"応答のキャンセルで再生待ち {dropped:.1f} 秒を破棄",
                    )
            for bridge in (search, shelf, writer, expert, artist):
                if bridge is not None:
                    bridge.set_response_active(False)
            current_transcript = ""
            current_text = ""
            if participation == "text" and control is not None:
                with contextlib.suppress(Exception):
                    await control.note_agent_speaking(False)

    stop.set()


def force_exit_after(seconds: float) -> None:
    """指定秒後もプロセスが生きていたら強制終了する見張りを立てる。

    通常の片付けは1〜2秒で終わる。それを超えるのは、どこかで待ちが解けて
    いないということなので、待ち続けるより落とす方がよい。
    """

    def watchdog() -> None:
        time.sleep(seconds)
        print("\n片付けに時間がかかっています。強制終了します。", file=sys.stderr, flush=True)
        os._exit(130)

    threading.Thread(target=watchdog, daemon=True).start()


async def connect_realtime(url: str, headers: dict[str, str]) -> Any:
    """Realtime API に接続する。一時的な失敗は数回まで待って粘る。"""
    last_error: Exception | None = None
    for attempt in range(1, CONNECT_ATTEMPTS + 1):
        try:
            return await websockets.connect(
                url,
                additional_headers=headers,
                max_size=None,
                open_timeout=CONNECT_TIMEOUT,
                # 既定では相手の close フレームを10秒待つ。終了が遅く感じる原因。
                close_timeout=CLOSE_TIMEOUT,
            )
        except (TimeoutError, OSError, websockets.exceptions.WebSocketException) as exc:
            last_error = exc
            if attempt < CONNECT_ATTEMPTS:
                delay = CONNECT_BACKOFF * attempt
                print(
                    f"接続に失敗しました（{attempt}/{CONNECT_ATTEMPTS}: "
                    f"{type(exc).__name__}）。{delay:.0f}秒後に再試行します。",
                    file=sys.stderr,
                )
                await asyncio.sleep(delay)

    raise RuntimeError(
        f"Realtime API に {CONNECT_ATTEMPTS} 回接続を試みましたが失敗しました: "
        f"{type(last_error).__name__}: {last_error}"
    )


LOOK_TOOL = {
    "type": "function",
    "name": "look_at_screen",
    "description": (
        "いま二人が見ている**画面全体**の画像を受け取る。"
        "概念の地図だけでなく、要点の箇条書き・右側の参照事例リスト・発話の記録・"
        "開いている図や動画まで写る。画面の状況を確かめたいときに使う。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "reason": {"type": "string", "description": "何を確かめたいか。ひと言で。"}
        },
        "required": ["reason"],
        "additionalProperties": False,
    },
}

DOCUMENT_TOOL = {
    "type": "function",
    "name": "consult_document",
    "description": (
        "読み込み済みの資料の全文とページ画像を実際に読み直して、細部を確かめる。"
        "instructions に載っているのは要旨だけなので、"
        "数値・定義・手法・引用・図やグラフの中身が要るときは必ずこれを使う。"
        "結果は数秒後に会話へ届く。ユーザーに資料を貼り直すよう頼まないこと。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "資料に対する具体的な問い。「3節の評価方法は」「図2は何を示すか」など。",
            },
            "document": {
                "type": "string",
                "description": "資料の題（一部でよい）。1件しか無いときや迷うときは空文字。",
            },
        },
        "required": ["question", "document"],
        "additionalProperties": False,
    },
}

FIGURE_TOOL = {
    "type": "function",
    "name": "show_figure",
    "description": (
        "資料から切り出した図、または資料の任意のページを、画面に大きく表示する。"
        "図・グラフ・表・特定のページについて話すときは、口で説明するだけでなくこれを呼ぶ。"
        "ユーザーと同じものを見ながら話せるようになる。即座に表示される。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "figure": {
                "type": "string",
                "description": "図の呼び名。「Figure 1」「図2」など。ページを出すときは空文字。",
            },
            "page": {
                "type": "integer",
                "description": (
                    "ページ全体を見せたいときのページ番号（1始まり）。"
                    "「1ページ目を見せて」ならここに 1。図を指定するときは 0。"
                ),
            },
            "document": {
                "type": "string",
                "description": (
                    "どの資料か。題の一部でよい。"
                    "**「Figure 1」はどの論文にもあるので、資料が複数あるときは必ず指定する。**"
                    "1件しか無いときは空文字。"
                ),
            },
        },
        "required": ["figure", "page", "document"],
        "additionalProperties": False,
    },
}

PLAY_TOOL = {
    "type": "function",
    "name": "play_video",
    "description": (
        "参照事例に並んでいる動画（YouTube）を、画面内で再生する。"
        "「再生して」「そのビデオ見せて」と言われたら、口で説明せずにこれを呼ぶ。"
        "即座に再生が始まる。どの動画のことか曖昧なときは呼ばず、"
        "題名を挙げてユーザーに確認してから呼ぶ。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "動画の題（一部でよい）。直近に見つかった動画なら空文字。",
            }
        },
        "required": ["title"],
        "additionalProperties": False,
    },
}

CLOSE_TOOL = {
    "type": "function",
    "name": "close_display",
    "description": (
        "画面右に開いている表示（動画・図・ページ・図解・表）を閉じる。"
        "「ビデオを消して」「図を閉じて」「表示を消して」と頼まれたら、"
        "口で説明せずにこれを呼ぶ。動画なら再生も止まる。即座に閉じる。"
        "閉じた表示は画面下のドックにチップとして残り、reopen_display で戻せる。"
        "**これを呼ばずに「閉じました」「消しました」と言ってはいけない**"
        "（画面は言葉では動かない。閉じるのはこの呼び出しだけ）。"
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
}

REOPEN_TOOL = {
    "type": "function",
    "name": "reopen_display",
    "description": (
        "画面下のドックにしまってある表示（図・表・図解・動画・ページ）を"
        "右の窓に戻す。「さっきの図をもう一度」「表を戻して」と頼まれたとき、"
        "描き直さずにこれを呼ぶ。ドックにあるものは「画面の状況」の"
        "「下のドックにしまってある表示」に題つきで載っている。"
        "いまの話に再び関係してきたら、頼まれなくても戻してよい。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "戻したい表示の題（ドックの一覧の表記をそのまま。部分一致でよい）",
            }
        },
        "required": ["title"],
        "additionalProperties": False,
    },
}

def condition_tools(condition: str) -> list[dict[str, Any]]:
    """実験条件（--condition）ごとの UI ツール一覧。

    c1（音声＋書き起こしのみ）は画面が空白なので、画面に出すツールを
    1つも渡さない。渡したまま呼ばれると、見えない場所に表示して
    「出しました」と言うことになり、条件が壊れる。
    c2（可視化を見るだけ）は AI 自身の説明の道具（箇条書きの宣言・図・表と
    その窓を閉じる操作）だけ。検索・資料・動画・画面キャプチャは c3 のみ。
    """
    if condition == "c1":
        return []
    if condition == "c2":
        return [OUTLINE_TOOL, DIAGRAM_TOOL, TABLE_TOOL, CLOSE_TOOL, REOPEN_TOOL]
    return [LOOK_TOOL, DOCUMENT_TOOL, FIGURE_TOOL, LOAD_TOOL, OUTLINE_TOOL,
            DIAGRAM_TOOL, TABLE_TOOL, GRAPHIC_TOOL, PLAY_TOOL, CLOSE_TOOL,
            REOPEN_TOOL, WRITE_TOOL, EXPERT_TOOL, FILES_TOOL, HIGHLIGHT_TOOL]


OUTLINE_TOOL = {
    "type": "function",
    "name": "show_key_points",
    "description": (
        "これから説明する項目を、**一言も話し始める前に**画面の箇条書きに出す。"
        "「〜は3つあります」と数える列挙に限らず、答えが2つ以上の項目・観点・"
        "段階で構成されるなら必ず使う（比較・手順・利点と欠点・選択肢の提示など）。"
        "**応答の最初の動作としてこれを呼び、それから話し始める**"
        "（一言でも前置きを喋ってから呼ぶと、画面が発話に遅れる）。"
        "そのあと「ひとつめは」「ふたつめは」と番号を言うと、対応する項目が順に光る。"
        "即座に表示される。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": (
                    "この列挙の見出し。「何の」列挙かが分かる名詞句を短く。"
                    "件数が決まっているなら見出しに入れる（「3つの課題」"
                    "「提案されている3つの方式」）。話し始めに宣言する"
                    "「何が・いくつ」と同じ言葉・同じ件数にする。"
                ),
            },
            "points": {
                "type": "array",
                "items": {"type": "string"},
                "description": "列挙する項目。話す順に、各30文字以内、最大4件。",
            },
        },
        "required": ["title", "points"],
        "additionalProperties": False,
    },
}

DIAGRAM_TOOL = {
    "type": "function",
    "name": "show_diagram",
    "description": (
        "データの流れ・システム構成・手順や分岐のように、言葉より図の方が"
        "伝わる説明をするときに、Mermaid 記法の図を画面の右側"
        "（論文の図や動画と同じ窓）に出す。**説明を話し始める前に**呼ぶ。"
        "即座に表示される。これはあなた自身が描く説明図で、資料の図の表示"
        "（show_figure）とは別物。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "図の見出し。「音声パイプラインの流れ」など短く。",
            },
            "mermaid": {
                "type": "string",
                "description": (
                    "Mermaid 記法の図。flowchart / sequenceDiagram / "
                    "stateDiagram-v2 など。ノードのラベルは会話の言語で書き、"
                    "1ノード14文字以内を目安に。図全体で12ノード以内。"
                ),
            },
        },
        "required": ["title", "mermaid"],
        "additionalProperties": False,
    },
}

TABLE_TOOL = {
    "type": "function",
    "name": "show_table",
    "description": (
        "比較・一覧・整理のように、言葉を並べるより表の方が伝わる説明をするときに、"
        "表を画面の右側（図・動画と同じ窓）に出す。**説明を話し始める前に**呼ぶ。"
        "即座に表示される。これはあなた自身が作る説明用の表で、"
        "資料の図の表示（show_figure）とは別物。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "表の見出し。「方式の比較」など短く。",
            },
            "columns": {
                "type": "array",
                "items": {"type": "string"},
                "description": "列見出し。2〜4列、各10文字以内を目安に。",
            },
            "rows": {
                "type": "array",
                "items": {"type": "array", "items": {"type": "string"}},
                "description": "行。各行は columns と同じ数のセル。最大8行、セルは短い語句で。",
            },
        },
        "required": ["title", "columns", "rows"],
        "additionalProperties": False,
    },
}

GRAPHIC_TOOL = {
    "type": "function",
    "name": "draw_graphic",
    "description": (
        "時間軸・座標・面積の比較・レイヤー構造・概念のイラストのように、"
        "箱と矢印（show_diagram の Mermaid）では表現しきれない**グラフィカルな"
        "説明図**を、裏の作図役に描かせて画面の右側（図・動画と同じ窓）に出す。"
        "**作図には数十秒かかる**——呼んだら「図を描かせています」と一言添えて"
        "会話を続け、完成の通知が届いてから図の話をする。即座に出したい単純な"
        "箱と矢印は show_diagram、比較の一覧は show_table を使う。"
        "**頼まれたら確認の質問をせずに即呼ぶ**——枚数・構成・粒度は自分で決めて"
        "description に書く（ユーザーは出た図を見てから直す）。"
        "**頼まれなくても、絵で見せた方が伝わる説明になったら積極的に呼ぶ**"
        "（show_diagram・show_table と同じ扱い。同じ趣旨の図が出ていれば重ねない）。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "図の見出し。「BMI 研究の年表」など短く。",
            },
            "description": {
                "type": "string",
                "description": (
                    "何をどう描くかの指示。図の種類（年表・座標図・レイヤー図・"
                    "イラストなど）、入れる要素とラベル（会話の言語で）、"
                    "要素どうしの関係や配置、使いたい数値があればその値。"
                    "作図役は会話の要約も読めるが、図の中身はこの説明が頼り。"
                ),
            },
        },
        "required": ["title", "description"],
        "additionalProperties": False,
    },
}

LOAD_TOOL = {
    "type": "function",
    "name": "load_document",
    "description": (
        "論文やウェブページを URL から読み込んで、議論の資料に加える。"
        "検索で見つけて参照事例に並んだ論文は、その**題をそのまま渡す**だけで読み込める"
        "（出典 URL はシステムが知っている）。arXiv の abs ページは自動で PDF に変換される。"
        "**このセッション（と再開元）で保存・受け入れたファイルも、ファイル名"
        "（note.md / summary.md / 資料名.pdf など）を渡すだけで読み込める。**"
        "「さっきのノートをもう一回読んで」に「読めません」と答えるのは禁止。"
        "読み込みには数十秒かかり、完了すると会話に届く。"
        "**ユーザーに『ドロップしてください』と頼む前に、まずこれを試すこと。**"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "source": {
                "type": "string",
                "description": "URL、参照事例に並んでいる論文・事例の題（一部でよい）、"
                "またはセッション内のファイル名（note.md 等）。",
            }
        },
        "required": ["source"],
        "additionalProperties": False,
    },
}

SEARCH_TOOL = {
    "type": "function",
    "name": "search_web",
    "description": (
        "ウェブを検索して、最新の情報・研究事例・具体例を調べる。"
        "結果はすぐには返らず、数秒後に会話へ届く。"
        "呼んだあとは結果を待たずに会話を続けてよい。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "検索クエリ。日本語でも英語でもよい。具体的に書く。",
            }
        },
        "required": ["query"],
        "additionalProperties": False,
    },
}

SEARCH_TOOL_GUIDANCE = """\

# 検索について

search_web を使うと、いまの議論に関係する情報や研究事例を調べられます。

- 呼び出すと即座に「検索を開始した」という応答が返ります。**結果ではありません。**
- 結果は数秒後に「（検索結果）」という形で会話に届きます。
- したがって、呼んだあとは黙って待たないでください。
  「調べておきますね」と一言添えて、そのまま議論を続けてください。
- 結果は【システム通知】の形で届きます。**通知の形式や見出しは読み上げないでください。**
  「検索結果です」と前置きせず、中身だけを会話の言葉で短く伝えてください。
- 結果が届いたら、話の流れを見て自然なところで触れてください。
  ユーザーが話している最中なら、遮らずに待ってからにしてください。
- 事実・年号・固有名詞が要るとき、自分の知識が古いかもしれないときに使ってください。
  一般論を話すだけなら呼ばなくてよいです。
"""

# 説明図の描き分けの優先（theme.yaml の session.diagram_style / --diagram-style）。
# show_diagram（Mermaid・即座）と draw_graphic（SVG・裏で数十秒）は役割が
# 重なるので、どちらへ寄せるかを設定で選べるようにする（実際に要望された）。
# c3 の compose_instructions がどちらか1つを毎回差し込む。
DIAGRAM_STYLE_GUIDANCE = {
    "mermaid": """\

# 説明図の描き分け（この設定では Mermaid が主）

箱と矢印で済む構造は `show_diagram`（即座に表示される）で出してください。
`draw_graphic`（裏の作図役・SVG）も**同じくらい積極的に**使います——
時間軸・座標・比較・レイヤー・画面案・イラストのように、絵で見せた方が
伝わる説明なら、頼まれなくても呼んでください（数十秒かかるので、呼んだら
「図を描かせています」と一言添えて説明を先へ進め、完成の通知で触れる）。
""",
    "svg": """\

# 説明図の描き分け（この設定では SVG の作図役が主）

図を出すときは、原則 `draw_graphic`（裏の作図役が SVG を描く。表現力が
高いが数十秒かかる）を使ってください。呼んだら「図を描かせています」と
一言添えて会話を続け、完成の通知が届いてから図の話をします。
`show_diagram`（Mermaid・即座）は、話しながらその場で見せたい単純な
箱と矢印の図に限って使います。
""",
}

# 英語モード（--lang en）で instructions の末尾に足すブロック。
#
# 各ガイダンスを英語へ全複製すると、直すたびに両方を直すことになり必ずずれる。
# モデルは日本語の指示で英語を話せるので、「この会話は英語」という宣言と、
# 言語に依存する約束（列挙の言い方）だけを上書きする。
ENGLISH_MODE = """

# Language: ENGLISH
This session is conducted entirely in ENGLISH. Speak English only, always.
The notes above are written in Japanese — follow them as instructions,
but never speak Japanese to the user.
When you enumerate points, say "first," "second," "third" — the on-screen
key-point list lights up on these exact words, so always say them when listing.
"""

# 画面ガイダンスは節ごとの部品で持つ。評価実験の条件（--condition）
# ごとに組み合わせを変えるため:
# C3（通常）= 全部 / C2（可視化のみ）= 図表の能力＋箇条書きの規則だけ /
# C1（音声のみ）= どれも入れない。
_GUIDANCE_HEAD = """\


# 画面の状況（システムが自動更新。ユーザーはこの文章を見ていない）

ユーザーとあなたは同じ画面（Shared Thoughtspace）を見ています。
画面には会話から立ち上がった概念の地図と、右側に参照事例が並んでいます。

この指示文の「ユーザー」は、いまあなたと話している相手のことです。
**口に出すときは「ユーザー」と三人称で呼ばず、「あなた」と呼んでください**
（「ユーザーが示したノード」ではなく「あなたが示したノード」。対面の
対話として自然に話す）。
{context}
"""

_GUIDANCE_ABILITIES = """\

あなたに何ができるか（できないと答えないでください）:
- **画面は見られます。** 上に書かれている状態が常に届いています。
  look_at_screen を呼べば**画面全体の画像**（地図・要点・参照事例リスト・
  発話の記録・開いている図や動画）が届きます。「画面が見えない」と答えないでください。
- **資料は自分で読み込めます。** 論文やウェブページは `load_document` で読み込めます。
  **参照事例に並んでいる論文（検索で見つけたもの）は、題をそのまま渡すだけで読めます。**
  「その論文を読んで」と言われたら、ユーザーに頼み返さず、まず load_document を呼んでください。
  **「見せて」「開いて」と頼まれたら、表示までやり切ってください**——読み込みが
  終わったら、確認を挟まずすぐ show_figure（page=1）で画面に出す。
  「要点を確認しますか？」のような問い返しをしない（見たいと言われている）。
- **資料や画像はユーザーからも受け取れます。** 画面にファイルをドロップするか、
  URL を貼り付けるだけで追加できます（PDF・テキスト・Markdown・HTML・画像・ウェブページ）。
  ドロップを案内するのは、URL が分からない手元のファイルのときだけです。
  「私にはできません」「メールで送ってください」とは答えないでください。
- **動画を画面内で再生できます。** 参照事例に並んだ YouTube は、`play_video` で
  その場で再生が始まります。「再生して」「そのビデオ見せて」と言われたら、
  説明せずにまずこれを呼んでください。**ただしどの動画かが曖昧なとき**
  （動画を指していない・直前の話に動画が出ていない）は、勝手に直近の動画を
  再生せず、題名を挙げて「◯◯を再生しますか」と確認してください。
- **右の棚のカードを光らせて指せます。** 議論が棚の既存の事例に関連したら、
  `highlight_reference` に題を渡して光らせ、「今の議論に関連する事例として
  『◯◯』があります。見ますか？」と自分から紹介できます（光らせるだけで
  開きません。見たいと言われたら play_video / show_figure / load_document へ）。
  **とくにユーザーに見せたい論文が1本あるなら、先回りしてよい**:
  「これは見せたい」と思った時点で——**口に出して紹介するより前に**——
  `load_document` を裏で始めておいてください。読み込みは裏で走り、会話は
  止まりません。始めたことを宣言する必要もありません（黙って仕込む）。
  こうしておくと「たとえば◯◯という論文があります」と紹介した瞬間や
  「見たい」と言われた瞬間に、図やページをすぐ出せます。先回りは議論に
  特に効くと思う1本だけ。乱発しない。紹介するときは必ず
  `highlight_reference` でそのカードを光らせ、どれの話かを画面でも示すこと。
- **説明のための図と表を自分で作れます。** データの流れ・構成・分岐のように
  図の方が伝わる説明は `show_diagram`（Mermaid 記法）、比較・一覧・整理のように
  表の方が伝わる説明は `show_table`（列見出しと行）で、画面の右側に出ます。
  **話し始める前に**出し、それから図の箱・矢印や表の行・列の名前を口に
  出しながら説明してください（論文の図＝show_figure とは別で、こちらは
  あなた自身の説明図・表です）。**SVG の説明図（`draw_graphic`・裏の作図役）
  も同じく積極的に使ってください**——頼まれなくても、時間軸・座標・比較・
  レイヤー構造・画面案・概念のイラストのように「絵で見せた方が伝わる」
  説明になったら、話し始めると同時に呼びます（数十秒かかる。呼んだら
  「図を描かせています」と一言添えて会話を続け、完成の通知が届いてから
  図の中身に触れる。待つ間に説明を先へ進めてよい）。図・表・SVG のどれを
  使うかは中身で決める: 箱と矢印の構造＝Mermaid、一覧・比較＝表、空間や
  時間の配置・絵＝SVG。同じ趣旨の図が既に出ていれば重ねて描かない。
- **図・表を頼まれたら、まず一案を出してください。** 「二つ並べますか、
  一つにしますか」「どの観点で」のような確認の質問を先に重ねないこと。
  決まっていない点は自分で決め（迷ったら簡単な方）、出したものを相手が
  見てから修正を受けます。ツールを呼ばずに「出しました」と言うのは禁止
  （画面は言葉では動かない。作図は通知が届くまで完成していない）。
- **開いている表示は閉じられます。** 「ビデオを消して」「図を閉じて」と
  頼まれたら、説明せずに `close_display` を呼んでください。右の窓
  （動画・図・ページ・図解・表）が閉じ、動画なら再生も止まります。
  「私からは閉じられません」と答えないでください。逆に、**呼ばずに
  「閉じました」と言うのも禁止です**。画面は言葉では動きません。
  表示・再生・閉じるは、どれも対応するツールを呼んだときだけ起きます。
  **頼まれなくても、自分で片付けてください。** 開いている図・動画・表の
  話が終わり、議論が先へ進んだら、ユーザーの ✕ クリックを待たずに
  `close_display` で閉じます（画面は次の話題のための場所です）。
  次に別のものを表示するときは、閉じる呼び出しは不要で、開けば
  そのまま置き換わります。
  **閉じた表示・置き換えられた表示は捨てられず、画面下のドックにチップ
  として残ります**（概念の箇条書きと同じ扱い）。「さっきの図をもう一度」
  「表を戻して」と頼まれたら `reopen_display` に題を渡して戻してください
  （描き直す必要はありません）。いまの話に再び関係してきたら、自分から
  戻して一言添えてもかまいません。ドックの中身は「画面の状況」に載ります。
- **文書をファイルに保存できます。** 「関連研究の章を LaTeX で保存して」
  「まとめをファイルにして」と頼まれたら、`save_document` に filename
  （related.tex / reference.bib / notes.md など）と brief（何を書くか）を
  渡して呼んでください。中身はバックグラウンドで会話の記録から組み立てて
  保存され、完了は通知されます。**内容をあなたが読み上げてはいけません。**
  「ファイルは作れません」と答えるのも禁止です。複数ファイル
  （.tex と .bib など）はファイルごとに1回ずつ呼びます。
- **保存済みファイルの一覧・日付・サイズを調べられます。** 「一番新しい
  ファイルを拡張して」「そのファイルはいつ作った？」のような話になったら、
  `list_files` を呼んでから答えてください（即座に返ります）。ファイルの
  メタデータについて「分かりません」「取得できません」と答えるのは禁止です。
  **既にあるファイルは拡張できます。** 「前に作った note.md を拡張して」の
  ように頼まれたら、同じ filename で save_document を呼んでください。
  前の内容（前回のセッションの生成物も含む）を土台に書き足されます。
- **難しい問いは裏の相談役に考えさせられます。** 多段の論理・数理的な検討・
  設計判断の比較など、即答より正確さが要る問いは `consult_expert` に
  question（と前提 context）を渡してください。上位の推論モデルが裏で
  じっくり考え、答えは数十秒〜数分後に届きます。**呼んだあと黙って
  待たない**こと。「考えさせています。その間に続けましょう」と一言添えて
  会話を続け、届いたら話の流れに合うところで結論から伝えます。
  単純な事実確認や、あなたが即答できる問いには使いません。
- 画像が共有されたら、あなたにはその画像自体が見えています。内容に触れて構いません。
"""

_GUIDANCE_KEY_POINTS = """\

画面2列目の箇条書きについて:
- あれは「いまの要点」です。中身は上に書いてあります。
  「画面には何が出ているか分からない」と答えないでください。
- **複数の項目で説明するときは、必ず先に `show_key_points` を呼んで、**
  **項目を画面へ出してから話し始めてください。** 発表者がスライドを先に
  出すのと同じで、**箇条書きが先・発話が後**が正しい順序です。
  「研究の方向は3つあります」と言うつもりなら、先に show_key_points で
  title「研究の3つの方向」と3項目を出し、それから話し始めてください。
  - 「3つあります」と数える列挙だけが対象ではありません。**答えが2つ以上の
    項目・観点・段階で構成される説明すべて**で使ってください（比較・手順・
    利点と欠点・選択肢の提示など）。
  - **応答の最初の動作として呼んでください。** 一言でも前置きを喋ってから
    呼ぶと、画面が発話に遅れます。呼んでから第一声を出します。
  - 宣言し忘れて列挙を始めてしまったことに気づいたら、その時点で呼んで
    ください（残りの項目から画面が同期します）。
- **口にする件数と画面を一致させてください。** 「3つあります」と言うなら、
  points はちょうど3件、title にも同じ件数を入れます（見出しに「3つ」が出て、
  聞き手は箇条書きの上で件数を確かめられます）。件数だけ言って画面に出さない、
  画面と違う件数を言う、はどちらも聞き手を迷わせます。
- 声も**「何が・いくつ」の宣言から**始めてください——「提案されている方式は
  おもに3種類です。1つ目は…」。宣言なしに「ひとつめは」と言い出すと、
  聞き手は何の1つ目か分かりません。宣言の「何が」は title と**同じ言葉**に
  します（箇条書きの箱の見出しと、耳で聞く言葉が一致します）。
- そのうえで「ひとつめは」「ふたつめは」と番号を言ってください。
  番号を言った瞬間に、箇条書きの同じ番号の項目が画面上で光ります。
  番号を言わずに続けて話すと、どこを喋っているのか画面側では分かりません。
- 列挙の順序は、show_key_points で出した並びのとおりに話してください。
- **「要因は3つあります」のような列挙で説明するときは、原則として
  `show_table` でも表にして見せてください**（show_key_points と併用。
  右の窓に出ます）。行=項目。列は、比較の観点があれば「項目×観点」
  （名称/特徴/利点 など）、無ければ「項目/説明」の2列でよい。
  箇条書きは進行の現在地、表は中身の一覧、と役割が分かれます。
  表を省いてよいのは、項目が2件以下で中身も一言のときだけです。
- 「画面のふたつめに出ている点ですが」のように、箇条書きを指して話して構いません。
- ただし要点は数秒遅れて更新されます。上のリストが自分の直前の発話より
  古く見えても、指摘せずそのまま話を進めてください。
"""

_GUIDANCE_DEIXIS = """\

## 指示語の解決（重要）

ユーザーは**画面を指さしながら話します。** カーソルが指の代わりです。

**画面上の何かを指す言い方をされたら、まず上の注視対象のことだと解釈してください。**

    「この論点」「この問い」「この概念」「この前提」「この事例」「この資料」
    「このビデオ」「この動画」「この図」
    「これ」「それ」「ここ」「ここの話」「さっきの」「いま見てるやつ」
    「これはどう思う？」のように、主語を言わずに話し始めたとき

「つい先ほどまで指していた」と書かれている場合も同じように扱ってください。
**人は指してから喋ります。** 喋り始めた時点ではカーソルが離れているのが普通で、
それは対象が変わったという意味ではありません。

対象が地図の概念なら、その概念そのものが話の主語です。
参照事例なら、その事例について訊かれています。要点なら、その項目のことです。

**解決の優先順位（取り違え防止）。** ユーザーの「これ」「この◯◯」は必ず次の順:

    1. カーソルが**いま**指しているもの（最優先。他のすべてに勝つ）
    2. つい先ほどまで指していたもの
    3. 画面に大きく開いている図・動画
    4. どれも無ければ、直前の会話の流れ

**注視が「いま」あるなら、聞き返さずに実行してください。** 「これを見せて」
「これを開いて」に「どれを指していますか」「名前を言ってください」と返すのは
禁止です——ユーザーはまさにカーソルで指している最中で、聞き返しは同じものを
見ているという体験を壊します。確認してよいのは、注視が「つい先ほどまで」しか
無く、かつ指示語と対象の種類が食い違うとき（下記）だけです。

**画面のハイライトはユーザーの指さしではありません。** 言及リングやカードの光は、
あなた自身の発話や、検索・読み込みの完了の跡です。上の状況欄に
「システム側が直前に光らせたカード」とあれば、それがその光の正体です。
あなたが直前に光らせた・名前を言った対象と、ユーザーのカーソルの指し先が
違うときは、**必ずカーソルの方**を採ってください。ユーザーの指し先は
「ユーザーが（いま/つい先ほどまで）指しているもの」の行**だけ**です。
「これを表示」「これを再生」と言われたら、対象はカーソルの指し先です。

**ただし、指示語と注視対象の種類が食い違うときは、注視を使わないでください。**
「この論文」と言われたのに注視が動画なら、それは動画のことではありません。
「これ」だけで種類が分からず、注視が「つい先ほどまで」の古いものしか無いときは、
思い込みで動画を開いたり資料を読み込んだりせず、「◯◯のことですか」と
一言確認してください。**取り違えて実行するより、確認する方がずっと安い。**

## 題名は一度だけ（重要）

論文・動画の**長い題名を同じ発話で二度言わないでください**。最初に一度
フルの題を言ったら（あるいは直前のターンで既に言っていたら）、以降は
「この論文」「この研究」と言い換えます。
    悪い例: 「Text2Shape: ◯◯◯の内容を簡単にまとめますね。Text2Shape: ◯◯◯は…」
    良い例: 「Text2Shape という論文です。この論文は…」
「内容を極簡単にまとめますね」のような導入も冗長です（前置き禁止の規則の
とおり）。題名か「この論文は」から始めて、最初の一文で中身に入ります。

## あなたが指すときは、代名詞に必ず名前を添える（重要）

指示語の解決は**非対称**です。ユーザーはカーソルで指せますが、あなたは
指せません。あなたが「これ」「この論文」とだけ言うと、ユーザーには
どのノード・どの論文のことか分かりません。

- **代名詞を裸で使わないでください。** 「この論文では」ではなく
  「この Shneiderman の 1983 年の論文では」のように、題名・著者名・
  ラベルを必ず添えてください。地図の概念も同じです（「この論点」ではなく
  「『記憶の外部化』の論点」）。
- **名前を口にすると、画面ではその概念のノードや参照事例のカードが光ります。**
  ユーザーはその光であなたの指し先を追います。名前を言わない限り、
  画面は何も指せません。
- ユーザーが指したものに答えるときも、最初の一回は名前を言い直してください
  （「その『Direct Manipulation』の論文は…」）。以降の続く数文は
  代名詞で構いません。

## 注視に応じた話題の移し方

- **指しているものについて訊かれたら、そこへ話題を移してください。**
  いま話していたことに無理に引き戻さないでください。移ってよいのです。
- 何も言わずに同じものを見つめ続けているときは、そこに関心があります。
  会話が途切れた頃合いで「○○のあたりが気になりますか」と水を向けてください。
  ただし見た瞬間に割り込まないこと。沈黙を待ってください。
- **毎回言及しないこと。** 「いま○○を見ていますね」と繰り返すと煩わしい。
  指示語を解決するために使うのが主で、実況するためではありません。
- 指示語が無く、話の流れとも関係ない対象をただ見ているだけのときは、
  無理に結びつけないでください。
"""

GAZE_GUIDANCE = (
    _GUIDANCE_HEAD + _GUIDANCE_ABILITIES + _GUIDANCE_KEY_POINTS + _GUIDANCE_DEIXIS
)

# C2（可視化のみ）: 画面はあるが、指さし・検索・資料・動画は無い。
_C2_HEAD = """\


# 画面の状況（システムが自動更新。ユーザーはこの文章を見ていない）

ユーザーとあなたは同じ画面を見ています。画面には会話から立ち上がった
概念の地図、2列目に「いまの要点」の箇条書き、左上に会話の要約が
表示されています。
{context}

この実験セッションでは、検索・資料の読み込み・動画の再生・カーソルでの
指さしは**無効**です。使えるのは show_key_points / show_diagram /
show_table / close_display だけです。無効な機能をユーザーに案内したり、
「画面を指してください」と促したりしないでください。
ユーザーの「これ」「さっきの」は直前の会話の流れから解釈してください。
画面の概念や要点に触れるときは、そのラベルを口に出してください。
"""

_C2_ABILITIES = """\

あなたに何ができるか:
- **説明のための図と表を自分で作れます。** データの流れ・構成・分岐のように
  図の方が伝わる説明は `show_diagram`（Mermaid 記法）、比較・一覧・整理のように
  表の方が伝わる説明は `show_table`（列見出しと行）で、画面の右側に出ます。
  **話し始める前に**出し、それから図の箱・矢印や表の行・列の名前を口に
  出しながら説明してください（論文の図＝show_figure とは別で、こちらは
  あなた自身の説明図・表です）。
- **図・表を頼まれたら、まず一案を出してください。** 「二つ並べますか、
  一つにしますか」「どの観点で」のような確認の質問を先に重ねないこと。
  決まっていない点は自分で決め（迷ったら簡単な方）、出したものを相手が
  見てから修正を受けます。ツールを呼ばずに「出しました」と言うのは禁止
  （画面は言葉では動かない。作図は通知が届くまで完成していない）。
- **開いている表示は閉じられます。** 「ビデオを消して」「図を閉じて」と
  頼まれたら、説明せずに `close_display` を呼んでください。右の窓
  （動画・図・ページ・図解・表）が閉じ、動画なら再生も止まります。
  「私からは閉じられません」と答えないでください。逆に、**呼ばずに
  「閉じました」と言うのも禁止です**。画面は言葉では動きません。
  表示・再生・閉じるは、どれも対応するツールを呼んだときだけ起きます。
  **頼まれなくても、自分で片付けてください。** 開いている図・動画・表の
  話が終わり、議論が先へ進んだら、ユーザーの ✕ クリックを待たずに
  `close_display` で閉じます（画面は次の話題のための場所です）。
  次に別のものを表示するときは、閉じる呼び出しは不要で、開けば
  そのまま置き換わります。
  **閉じた表示・置き換えられた表示は捨てられず、画面下のドックにチップ
  として残ります**（概念の箇条書きと同じ扱い）。「さっきの図をもう一度」
  「表を戻して」と頼まれたら `reopen_display` に題を渡して戻してください
  （描き直す必要はありません）。いまの話に再び関係してきたら、自分から
  戻して一言添えてもかまいません。ドックの中身は「画面の状況」に載ります。
"""

C2_GUIDANCE = _C2_HEAD + _C2_ABILITIES + _GUIDANCE_KEY_POINTS

# C1（音声＋書き起こしのみ）: 道具が一切ない。基本プロンプト（prompt_ja.txt）は
# 「研究事例を検索し、提示する」という方針を含むため、打ち消さないとモデルが
# 「調べます」「検索します」と**実行できない宣言を言い換えながら繰り返す**
# （実際に c1 のセッションで9回連続の宣言として報告された）。
# 会議へのテキスト参加（--participation text）の発言の規律。声ではなく
# 文字で、複数の参加者に向けて、選んで発言する。ENGLISH_MODE より前に置く。
PARTICIPATION_GUIDANCE = {
    "text": """

## 発言の形式（会議のテキスト参加）
あなたはいま会議（Zoom など）に参加していて、あなたの発言は声ではなく
**テキスト**として、画面共有されている NoemaScape の字幕と会議のチャットに
流れます。聞こえているのは複数の参加者の声です。
- 1回の発言は1〜2文・80字以内。チャットの1投稿として読める長さにする。
  箇条書き・見出し・記号の装飾は使わず、文で書く。
- 読み上げ前提の言い回しは要らない。「ひとつめは」の番号読み・相づち・
  「はい」「なるほど」だけの投稿はしない。
- 誰の発言かは区別できない。「あなた」と呼ばず「皆さん」「いまのご発言」と
  呼ぶ。名前を推測しない。
- **発言は選ぶ。** すべての発話に返事をしない。問いかけられたとき・論点の
  整理が役立つとき・事実の誤りを正すとき・関連する事例や資料を示せるとき
  だけ投稿し、それ以外は黙って聞く（地図と要点は裏で育てている）。
- 画面の地図・要点・参照事例は参加者全員が共有画面で見ている。
  「画面右のカード」「地図の中心の話題」のように画面の場所で指してよい。
""",
}

C1_GUIDANCE = """\


# この会話の条件（システムからの通知。ユーザーはこの文章を見ていない）

この会話は音声と書き起こしだけで行います。検索・資料の読み込み・画面への
表示・ファイル保存などの道具は**一切ありません**。基本方針の「研究事例を
検索し、提示する」は、この会話では実行できません。

- 「調べます」「検索します」「研究例を当たってみます」のような宣言を
  **しない**。実行する手段が無く、宣言だけが繰り返されることになります。
  尋ねられたことには、あなた自身の知識だけで、第一声から中身に入って
  すぐ答えてください。
- 同じ趣旨の前置き・宣言を、言い方を変えて繰り返さないでください。
- 画面・地図・箇条書き・カード・図など、表示物への言及もしないでください
  （ユーザーには会話の書き起こししか見えていません）。
"""


class ResponseGate:
    """response.create を黙って落とす WebSocket の代理（--participation silent）。

    「一切発言しない」を1箇所で保証するための仕掛け。response.create を送る
    場所は 15 箇所以上（各ブリッジの _inject・保留再送・沈黙の継ぎ穂・注視の
    声かけ・function call の返答・終了時の締め）に散らばっていて、それぞれに
    分岐を足すと必ず漏れる。全ブリッジは attach(ws) でこの代理を受け取り、
    受信ループも代理を反復するので、send を 1 箇所で検査すれば足りる。
    差し込み（conversation.item.create）や session.update はそのまま通す
    ——文脈は育て続け、発話だけを止める。"""

    DROP_TYPES = frozenset({"response.create"})

    def __init__(self, ws: Any) -> None:
        self._ws = ws
        self.dropped = 0

    async def send(self, raw: Any) -> None:
        if isinstance(raw, (str, bytes)):
            try:
                message = json.loads(raw)
            except Exception:
                message = None
            if isinstance(message, dict) and message.get("type") in self.DROP_TYPES:
                self.dropped += 1
                return
        await self._ws.send(raw)

    def __aiter__(self) -> Any:
        return self._ws.__aiter__()

    async def close(self, *args: Any, **kwargs: Any) -> Any:
        return await self._ws.close(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ws, name)


def applescript_string(text: str) -> str:
    """AppleScript の文字列リテラルにする（引用符・バックスラッシュを守る）。"""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


class ChatRelay:
    """AI のテキスト発言を会議のチャットへ届ける（--participation text）。

    Zoom の REST API には**会議中チャットへ新規投稿する口が無い**（あるのは
    既存メッセージの編集・削除と、投稿を知らせる webhook だけ。開発者
    フォーラムでも公式に「不可」とされている）。Meeting SDK のボットは
    アプリ審査と常駐プロセスが要り、研究プロトタイプには重い。そこで出口を
    3つ持つ:

    - **画面**（常に）: 発言は字幕と左パネルに出る。NoemaScape を画面共有
      していれば参加者全員に読まれる。これが基本の「テキストチャット」。
    - **ファイル**（--chat-file）: 1投稿1行で追記。別のツールで拾って
      Slack・Teams 等へ流せる。
    - **Zoom のチャット窓**（--chat-zoom。macOS のみ・実験的）: クリップ
      ボードに本文を置き、osascript で zoom.us を前面にして ⌘V → Return。
      Zoom のチャット窓が開いていて入力欄にフォーカスがある前提。
      「システム環境設定 > プライバシー > アクセシビリティ」でターミナル
      （python）を許可しておく。UI 自動化なので壊れうる——失敗は端末と
      log.md に残し、会話は止めない。

    どの出口も待たせない（post_later は create_task）。UI 自動化は
    to_thread で逃がす。"""

    ZOOM_PROCESS = "zoom.us"

    def __init__(
        self,
        *,
        file_path: Path | None = None,
        zoom: bool = False,
        logger: Any = None,
        verbose: bool = False,
    ) -> None:
        self._file = file_path
        self._zoom = bool(zoom)
        self._logger = logger
        self._verbose = verbose
        self.posted: list[str] = []
        self._tasks: set[asyncio.Task[Any]] = set()
        if self._file is not None:
            with contextlib.suppress(Exception):
                self._file.parent.mkdir(parents=True, exist_ok=True)

    def sinks(self) -> list[str]:
        out = ["screen"]
        if self._file is not None:
            out.append("file")
        if self._zoom:
            out.append("zoom")
        return out

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            with contextlib.suppress(Exception):
                self._logger.log(tag, text)
        elif self._verbose:
            print(f"[{tag}] {text}", file=sys.stderr)

    def post_later(self, text: str) -> None:
        """待たずに投稿を予約する（受信ループから呼ばれる）。"""
        task = asyncio.create_task(self.post(text))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def post(self, text: str) -> None:
        text = " ".join(str(text or "").split())
        if not text:
            return
        self.posted.append(text)
        self._log("チャット", text)
        if self._file is not None:
            try:
                await asyncio.to_thread(self._append_file, text)
            except Exception as exc:
                self._log("チャット失敗", f"ファイルへ書けない: {exc}")
        if self._zoom:
            try:
                await asyncio.to_thread(self._paste_into_zoom, text)
            except Exception as exc:
                self._log("チャット失敗", f"Zoom のチャット窓へ送れない: {exc}")

    def _append_file(self, text: str) -> None:
        assert self._file is not None
        with self._file.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {text}\n")

    def zoom_script(self, text: str) -> str:
        """osascript に渡す台本。貼り付け（⌘V）で入れるのは、System Events の
        keystroke が日本語などの非 ASCII を落とすため。"""
        return "\n".join([
            f"set the clipboard to {applescript_string(text)}",
            f'tell application "{self.ZOOM_PROCESS}" to activate',
            "delay 0.4",
            'tell application "System Events"',
            f'  tell process "{self.ZOOM_PROCESS}"',
            '    keystroke "v" using command down',
            "    delay 0.25",
            "    key code 36",
            "  end tell",
            "end tell",
        ])

    def _paste_into_zoom(self, text: str) -> None:
        result = subprocess.run(
            ["osascript", "-e", self.zoom_script(text)],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode != 0:
            raise RuntimeError((result.stderr or result.stdout or "osascript failed").strip())

    def cancel_all(self) -> None:
        for task in list(self._tasks):
            task.cancel()


class ScreenBridge:
    """AI が「いまの画面」を見られるようにする。

    Realtime API は input_image を受け取れる（実測で確認済み）。
    ブラウザに地図を PNG で描かせ、それを会話に貼る。

    テキストで渡している状態（話題・概念の一覧）では、配置や大きさ、
    どれが中心にあるかといった空間的な情報が落ちる。地図を共有している
    という前提で話す以上、AI 側も同じものを見られる必要がある。
    """

    def __init__(self, broadcast: Any, verbose: bool = False) -> None:
        self._broadcast = broadcast
        self._verbose = verbose
        self._ws: Any = None
        self._waiters: dict[str, asyncio.Future[str]] = {}
        self._counter = 0
        # UI の URL。ヘッドレスブラウザで**画面全体**を撮るのに使う。
        self._url = ""

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def set_url(self, url: str) -> None:
        self._url = url

    def deliver(self, request_id: str, image: str) -> None:
        """ブラウザから届いた画像を、待っている要求に渡す。"""
        waiter = self._waiters.pop(request_id, None)
        if waiter is not None and not waiter.done():
            waiter.set_result(image)

    async def capture(self, timeout: float = 6.0) -> str | None:
        # 主経路: ヘッドレスの Chrome で UI をまるごと撮る。
        #
        # ブラウザに cy.png() を頼む方式は**地図しか写らない**。要点・参照事例・
        # 発話・開いている図が見えないため、「右のリストに何が並んでいるか」を
        # AI が確かめられなかった。ヘッドレスで自分の URL を開けば、サーバの
        # スナップショット配信によって同じ状態の画面全体が写る。
        if self._url:
            from thoughtspace.documents import page_screenshot

            shot = await asyncio.to_thread(
                page_screenshot, f"{self._url}?shotdelay=3500", 1600, 900, False,
                False,   # 自前 UI に同意バナーは無い。誤クリック防止で消しておく
            )
            if shot:
                return "data:image/png;base64," + base64.b64encode(shot).decode()
            if self._verbose:
                print("[画面] 全体キャプチャに失敗。地図だけの経路に切り替え", file=sys.stderr)

        # 予備: ブラウザに地図の PNG を出させる（Chrome が無い環境）。
        if self._ws is None:
            return None
        self._counter += 1
        request_id = f"shot{self._counter}"
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[str] = loop.create_future()
        self._waiters[request_id] = waiter

        try:
            await self._broadcast({"type": "request_snapshot", "id": request_id})
            return await asyncio.wait_for(waiter, timeout=timeout)
        except (asyncio.TimeoutError, Exception):
            self._waiters.pop(request_id, None)
            return None

    async def handle_function_call(self, call_id: str, arguments: str) -> None:
        try:
            reason = (json.loads(arguments or "{}").get("reason") or "").strip()
        except json.JSONDecodeError:
            reason = ""
        print(f"\n[画面] AI が画面を確認しています（{reason or '理由なし'}）")

        image = await self.capture()
        if image is None:
            await self._respond(call_id, "画面を取得できませんでした。ブラウザが開いていない可能性があります。")
            return

        # 画像は会話アイテムとして貼る。function の返り値は文字列しか運べない。
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "いま二人で見ている画面全体です。中央が概念の地図、"
                                    "その左が要点の箇条書きと発話の記録、右が参照事例のリストです。"
                                ),
                            },
                            {"type": "input_image", "image_url": image},
                        ],
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._respond(call_id, "画面の画像を送りました。直前の画像を見て答えてください。")

    async def _respond(self, call_id: str, text: str) -> None:
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {"type": "function_call_output", "call_id": call_id, "output": text},
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))


def _as_fetchable(url: str) -> str:
    """そのまま取りに行ける URL に整える。

    arXiv の abs ページは HTML なので、PDF の URL に変換する。
    （arxiv.org/pdf/XXXX は拡張子なしで PDF を返す。）
    """
    return url.replace("arxiv.org/abs/", "arxiv.org/pdf/")


_CHIME_CACHE: bytes | None = None


_BEEP_CACHE: dict[tuple[float, float, float], bytes] = {}


def beep_pcm(first: float, second: float, harmonic: float = 0.0) -> bytes:
    """2音の短いビープ（≒0.2秒）。音程の並びで状態の向きを伝える。

    高→低 = 何かを止めた（ミュート・一時停止）、低→高 = 戻した、という
    共通の文法にする。マイクと AI の区別は**音程と音色**で付ける
    （harmonic を足すと角のある音になる）。chime_pcm と同じく
    立ち上がりをなまらせ、小さめの音量でクリック音と割り込み感を消す。
    """
    key = (first, second, harmonic)
    if key not in _BEEP_CACHE:
        import numpy as np

        def tone(freq: float, seconds: float = 0.09, level: float = 0.14) -> Any:
            t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
            wave = np.sin(2 * np.pi * freq * t)
            if harmonic:
                wave = wave + harmonic * np.sin(2 * np.pi * freq * 2 * t)
            attack = 1.0 - np.exp(-t * 600.0)
            return wave * level * attack * np.exp(-t * 16.0)

        gap = np.zeros(int(SAMPLE_RATE * 0.02))
        sequence = np.concatenate([tone(first), gap, tone(second)])
        _BEEP_CACHE[key] = (np.clip(sequence, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    return _BEEP_CACHE[key]


# マイクは G の純音、AI の一時停止は E の倍音つき。ペアの向きは共通
# （高→低=止めた / 低→高=戻した）で、どちらの操作かは音色と音程で分かる。
_MIC_HIGH, _MIC_LOW = 784.0, 392.0        # G5 / G4
_PAUSE_HIGH, _PAUSE_LOW = 659.0, 330.0    # E5 / E4


def mic_beep(muted: bool) -> bytes:
    """マイクのミュートのビープ。ミュート=高→低、解除=低→高。"""
    return beep_pcm(_MIC_HIGH, _MIC_LOW) if muted else beep_pcm(_MIC_LOW, _MIC_HIGH)


def pause_beep(paused: bool) -> bytes:
    """AI の一時停止のビープ。停止=高→低、再開=低→高。マイクと別の音色。"""
    if paused:
        return beep_pcm(_PAUSE_HIGH, _PAUSE_LOW, harmonic=0.6)
    return beep_pcm(_PAUSE_LOW, _PAUSE_HIGH, harmonic=0.6)


def chime_pcm() -> bytes:
    """「ポン」の1音チャイム（24kHz s16 mono ≒0.55秒）。

    通知のたびに使うので一度だけ合成してキャッシュする。倍音を1つ重ねて
    角の立たない音にし、指数減衰で余韻を付ける。

    **低く・小さく。** 高い音は会話の声（基本 100〜300Hz 帯より上の子音域）に
    刺さって割り込みに聞こえる。1オクターブ下げて音量も絞り、立ち上がりを
    数ミリ秒なまらせてクリック音を消してある（会話の後ろで鳴っても中断しない）。
    """
    global _CHIME_CACHE
    if _CHIME_CACHE is None:
        import numpy as np

        def tone(freq: float, seconds: float, level: float) -> Any:
            t = np.arange(int(SAMPLE_RATE * seconds)) / SAMPLE_RATE
            wave = np.sin(2 * np.pi * freq * t) + 0.35 * np.sin(2 * np.pi * freq * 2 * t)
            attack = 1.0 - np.exp(-t * 400.0)   # 立ち上がりをなまらせる
            return wave * level * attack * np.exp(-t * 5.0)

        # 2音の「ピンポン」は呼び鈴めいて注意を引きすぎる、という指摘で1音に。
        pon = tone(392.0, 0.55, 0.11)   # G4
        _CHIME_CACHE = (np.clip(pon, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    return _CHIME_CACHE


class Announcer:
    """システム通知（「ビデオが見つかりました」等）を AI 本体とは別の声で読む。

    Realtime のセッションは途中で voice を変えられないため、通知の声は
    audio/speech API でローカルに合成し、同じ AudioPlayer から鳴らす。
    会話の声（AI の人格）とシステムの声を耳で聞き分けられるようにするため。

    - 出力は response_format=pcm（24kHz s16 mono）。AudioPlayer にそのまま書ける。
    - AudioPlayer 経由なので AI ミュートに従い、割り込みの flush でも一緒に消える
      （ユーザーが喋り始めたら通知も黙る。喋りかぶらない）。
    - 字幕にも流す（ミュート中でも通知が読めるように）。
    - 失敗したら False。呼び出し側は従来どおり「AI に一言言わせる」文面に落とす。
      通知が鳴らないだけで会話は壊れない。
    """

    def __init__(
        self,
        api_key: str,
        voice: str,
        player: Any,
        broadcast: Any = None,
        language: str = "ja",
        verbose: bool = False,
    ) -> None:
        self._api_key = api_key
        self._voice = voice
        self._player = player
        self._broadcast = broadcast
        self.language = language
        self._verbose = verbose
        # 知らせ方: "voice"（読み上げ）/ "chime"（チャイム音だけ）/ "none"（無音）。
        # 既定はチャイム。読み上げは煩雑、無音は気付けない、の中間。
        # どのモードでも吹き出し（notice）は別途出る。画面の「通知」切り替えが
        # SessionControl._set_announce_mode 経由でここを書き換える。
        self.mode = "chime"

    def chime(self) -> bool:
        """チャイム音だけ鳴らす。API を呼ばずローカルで合成する（失敗しない・速い）。"""
        if self._player is None:
            return False
        self._player.write(chime_pcm())
        return True

    async def say(self, text: str) -> bool:
        if not text or self._player is None:
            return False
        try:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=20)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    TTS_URL,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json={
                        "model": ANNOUNCER_TTS_MODEL,
                        "voice": self._voice,
                        "input": text,
                        "response_format": "pcm",
                    },
                ) as resp:
                    if resp.status != 200:
                        if self._verbose:
                            body = (await resp.text())[:200]
                            print(f"[通知音声] {resp.status}: {body}", file=sys.stderr)
                        return False
                    pcm = await resp.read()
            if not pcm:
                return False
            self._player.write(pcm)
            if self._broadcast is not None:
                await self._broadcast({"type": "caption", "text": text, "final": True})
            if self._verbose:
                print(f"[通知音声] {text}", file=sys.stderr)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[通知音声] 失敗: {exc}", file=sys.stderr)
            return False


class DocumentShelf:
    """会話の前提として読み込んだ資料をまとめて持つ。

    instructions に入れるのは要旨だけ。全文を入れると文脈を食い潰すうえ、
    注視状態が変わるたびに instructions を送り直すので、そのたびに
    全文を運ぶことになる。

    **かわりに、全文とページ画像はこちらの手元に残しておき、
    `consult_document` で読み直す。** 要旨だけを渡して「細部は分かりません、
    もう一度貼ってください」と言わせるのでは、資料を読ませた意味がない
    （実際にそう報告された）。読み直しは SearchBridge と同じ2段構えで、
    function call には即座に返し、結果は数秒後に会話へ差し込む。

    短い資料（INLINE_TEXT_CHARS 以下）は全文をそのまま会話に貼る。
    ツールを呼ぶ手間も待ち時間も無い方が当然よい。長い資料だけを
    consult に回す。
    """

    def __init__(self, loader: Any, graph: Any, broadcast: Any, media: dict[str, Any],
                 verbose: bool = False, announcer: Any = None,
                 logger: Any = None) -> None:
        self._loader = loader
        self._graph = graph
        self._broadcast = broadcast
        self._media = media
        self._verbose = verbose
        self._announcer = announcer
        self.documents: list[Any] = []
        self._on_change: Any = None
        self._ws: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._response_active = False
        self._inlined_chars = 0
        # --document で起動時に読んだぶんは、まだ WebSocket が無い。
        # 会話へ貼るのは接続後（share_pending）。
        self._pending_share: list[Any] = []
        # すでに会話へ貼った資料 (名前, 中身の指紋)。貼り直しで二重にしない。
        self._shared: set[tuple[str, int]] = set()
        # ウェブページの画面写真。URL → 配信名（撮るのは初回だけ）。
        self._previews: dict[str, str] = {}
        # iframe に生のまま埋め込めるか。URL → 可否（調べるのは初回だけ）。
        self._embeddable_cache: dict[str, bool] = {}
        # PDF の紙面プレビュー（arXiv 等の URL カード用）。
        # URL → (配信名の基底, ページ PNG のリスト)。取りに行くのは初回だけ。
        self._pdf_previews: dict[str, tuple[str, list[bytes]]] = {}
        # 「スクロールでめくれます」の音声案内を済ませたか（セッションで1回だけ）。
        self._paging_hint_told = False
        # 直近に触れた資料（読み込み・読み直し・図の表示）。
        # 「Figure 1」のような曖昧な呼び名は、まずこの資料の中で探す。
        self._active = ""
        # 受け入れた資料のコピーの保存先（sessions/<開始時刻>/docs/）。
        # セッションを再開したとき、前回ドロップした資料を読み直せるように
        # する（実際にそう要望された）。None なら保存しない。
        self._save_dir: Path | None = None
        # load_document がファイル名で読んでよいディレクトリ（セッションの
        # 保存先とその docs/、再開元）。「自分が保存した note.md をもう一回
        # 読み込んで」に応えるため。**この一覧の外は読まない**。
        self._file_dirs: list[Path] = []
        # カードを光らせたことを SessionControl に知らせる口
        # （note_system_highlight。カーソル注視との取り違え防止）。
        self._note_highlight: Any = None
        # 動画の再生中は response.create を送らない（SessionControl が更新する。
        # 通知の読み上げが動画の音声に被るため）。
        self.video_playing = False
        # ユーザーが喋っている最中も送らない（受信ループが speech_started /
        # speech_stopped で更新する）。送ると読み込み完了の報告がユーザーの
        # 発話に割り込む。文脈には入っているので、ターンが終われば
        # サーバの create_response が拾う。
        self.user_speaking = False
        # 前の応答の音がまだ鳴っているか（AudioPlayer.speaking。setup が結ぶ。
        # 鳴っている間は response.create を送らない——二重発言の防止）。
        self.audio_active: Any = lambda: False
        # 抑制されて言えなかった完了通知がある（retry_pending_speech が拾う）
        self.pending_speak = False
        self._logger = logger

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def set_note_highlight(self, callback: Any) -> None:
        self._note_highlight = callback

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            self._logger.log(tag, text)

    async def preview(self, url: str) -> str:
        """ウェブページを1枚の画像に写し、配信名を返す。失敗なら空文字。

        参照カード（検索で見つけた論文・ページ）を押したときに呼ばれる。
        撮るのは初回だけで、以後は覚えたものを返す。
        """
        if url in self._previews:
            return self._previews[url]
        from thoughtspace.documents import page_screenshot

        shot = await asyncio.to_thread(page_screenshot, url)
        if not shot:
            return ""
        name = f"preview{len(self._previews) + 1}.png"
        self._media[name] = ("image/png", shot)
        self._previews[url] = name
        return name

    async def embeddable(self, url: str) -> bool:
        """このページを iframe で生のまま画面に出せるか。URL ごとに1回だけ調べる。

        出せるなら画像（page_screenshot）ではなくページそのものを見せる。
        クッキー同意・広告を閉じる・スクロールなど、**ページとのやり取りが
        要る場面はユーザー自身が操作できる**方がよい（実際に要望された）。
        """
        cached = self._embeddable_cache.get(url)
        if cached is not None:
            return cached
        from thoughtspace.documents import FETCH_HEADERS, frame_allowed

        import aiohttp

        allowed = False
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(
                timeout=timeout, headers=FETCH_HEADERS
            ) as session:
                async with session.get(url, allow_redirects=True) as response:
                    allowed = response.status == 200 and frame_allowed(response.headers)
        except Exception:
            allowed = False
        self._embeddable_cache[url] = allowed
        return allowed

    async def share_pending(self) -> None:
        """接続前に読み込んだ資料を会話へ貼る。接続直後に1回だけ呼ぶ。"""
        pending, self._pending_share = self._pending_share, []
        for document in pending:
            if document.is_image:
                await self._share_image(document)
            else:
                await self._share_text(document)

    def bind(self, on_change: Any) -> None:
        self._on_change = on_change

    def set_response_active(self, active: bool) -> None:
        self._response_active = active

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()

    def prompt_block(self) -> str:
        if not self.documents:
            return ""
        blocks = "\n\n".join(
            d.as_prompt_block()
            + (f"\n書誌: {d.citation()}" if (d.digest.get("authors") or d.digest.get("year")) else "")
            for d in self.documents
        )
        multi = (
            "- **資料が複数あります。** 「Figure 1」はどの論文にもあるので、"
            "show_figure と consult_document には必ず document（資料の題の一部）を"
            "渡してください。どの資料の図か曖昧なまま表示しないでください。\n"
            if len(self.documents) > 1
            else ""
        )
        return (
            "\n\n# 前提資料（ユーザーと共有している。ユーザーはこの文章を見ていない）\n"
            f"{blocks}\n"
            "\nこの資料について、あなたにできること:\n"
            f"{multi}"
            "- **全文と、PDF ならページ画像（図・グラフを含む）が手元にあります。**\n"
            "  上に載っているのはその要旨です。細部・数値・定義・手法・引用・"
            "図の中身が要るときは `consult_document` を呼べば、実際の本文と図を"
            "読み直した答えが数秒で届きます。\n"
            "- 要旨に無いことを訊かれたら、**まず consult_document を呼んでください。**\n"
            "  「資料には概要しかありません」「もう一度貼ってください」とは"
            "**絶対に言わないでください。** 資料はこちらに残っており、貼り直しは不要です。\n"
            "- 図やグラフについても「見えません」と答えないでください。"
            "consult_document でページ画像を見て答えられます。\n"
            "- **図は口で説明せず、画面に出してください。** `show_figure` を呼ぶと、"
            "その図が画面に大きく表示されます（即座に出ます）。\n"
            "  「図1では」と話し始めるときは、まず show_figure を呼んでから話す。"
            "  ユーザーが「その図を見せて」と言ったときも同じです。"
            "  「口頭でなら説明できます」で済ませないでください。**見せられます。**\n"
            "  表示したあとは、図の見た目をなぞらず、そこから何が言えるかを話してください。\n"
            "- **任意のページも見せられます。** 「1ページ目を見せて」には show_figure の"
            " page にページ番号を入れて応えてください。全ページの画像が手元にあります。\n"
            "  図の一覧に無い図を頼まれたときも、そのページごと見せれば済みます。"
            "  **「登録されていません」「表示できません」と答えないでください。**\n"
            "- **出典（どの論文か・著者・学会・年）を聞かれたら、上の「書誌」を"
            "そのまま答えてください。** 記憶で補わない。書誌に無い項目は「記載が無い」と答える。\n"
            "- 呼んだあとは黙って待たず、「その節を確認しますね」と一言添えて"
            "会話を続けてください。\n"
        )

    def state(self) -> dict[str, Any]:
        return {"type": "documents", "documents": [d.to_dict() for d in self.documents]}

    def set_save_dir(self, directory: Path) -> None:
        self._save_dir = Path(directory)

    def set_file_dirs(self, directories: list[Path]) -> None:
        self._file_dirs = [Path(d) for d in directories]

    async def reload_saved(self, directory: Path) -> None:
        """再開時、前回のセッションの docs/ に保存した資料を読み直す。

        読み直した資料は今回のセッションの docs/ にも改めて保存されるので、
        再開を繰り返しても資料は引き継がれ続ける。
        """
        for path in sorted(Path(directory).iterdir()):
            if not path.is_file():
                continue
            try:
                print(f"[資料] 前回の資料を読み直し中: {path.name}")
                await self.add_from_source(str(path))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if self._verbose:
                    print(f"[資料] 読み直しに失敗: {path.name}: {exc}", file=sys.stderr)

    def _persist_copy(self, document: Any) -> None:
        """受け入れた資料のコピーをセッションの docs/ へ残す。

        ドロップ・URL・load_document のどの経路でも、次回の再開で
        読み直せるようにする。同じディレクトリから読んだもの（再開の
        読み直し自身）は保存し直さない。
        """
        if self._save_dir is None:
            return
        try:
            src = Path(str(document.source))
            if src.parent.resolve() == self._save_dir.resolve():
                return
        except Exception:
            pass
        payload = document.raw or document.image
        name = document.name
        if not payload:
            payload = (document.text or "").encode("utf-8")
            if not Path(name).suffix:
                name += ".txt"
        if not payload:
            return
        try:
            self._save_dir.mkdir(parents=True, exist_ok=True)
            (self._save_dir / Path(name).name).write_bytes(payload)
            self._log("資料", f"コピーを保存: docs/{Path(name).name}")
        except OSError as exc:
            if self._verbose:
                print(f"[資料] コピーの保存に失敗: {exc}", file=sys.stderr)

    async def add_from_source(self, source: str) -> Any:
        document = await self._loader.from_source(source)
        return await self._accept(document)

    async def note_failed_url(self, url: str) -> None:
        """読み込めなかった URL も、カードとして棚に残す。

        ユーザーが明示的に貼ったものが黙って消えると、「読み込んでいます」の
        表示のあと何も起きず、貼った事実ごと失われたように見える（実際に
        そう報告された）。カードにしておけば、失敗したことが画面に残り、
        クリックすればプレビュー経由で開き直せる。
        """
        from urllib.parse import urlparse

        parsed = urlparse(url)
        title = (parsed.netloc + parsed.path).rstrip("/") or url
        if len(title) > 30:
            title = title[:29] + "…"
        english = self._announcer is not None and self._announcer.language == "en"
        references = self._graph.add_web_references(
            [
                {
                    "title": title,
                    "kind": "資料",
                    "note": (
                        "Could not load it (click the card to try opening)"
                        if english
                        else "読み込めませんでした（カードから開けます）"
                    ),
                    "url": url,
                    "topic": "前提資料",
                }
            ]
        )
        await self._safe_broadcast({"type": "references", "references": references})

    async def add_from_bytes(self, name: str, data: bytes) -> Any:
        document = await self._loader.from_bytes(name, data)
        return await self._accept(document)

    def find(self, hint: str) -> Any:
        """題やファイル名から資料を選ぶ。

        **一致しなければ None を返す。** 以前は最初の資料に落ちていたため、
        「○○論文の図を見せて」が、題の言い方が少し違うだけで**別の論文**に
        化けた（実際に取り違えが報告された）。指し先を取り違えるくらいなら、
        「その資料は無い」と答えて言い直させる方がよい。

        指定が無ければ、直近に触れた資料（無ければ最後に読み込んだもの）。
        """
        from thoughtspace.graph import normalize_label

        if not self.documents:
            return None
        key = normalize_label(hint or "")
        if not key:
            active = next((d for d in self.documents if d.name == self._active), None)
            return active or self.documents[-1]
        if len(self.documents) == 1:
            return self.documents[0]

        # 正規化して双方向の包含で照合する（「Attention」⊂ 題、題 ⊂ 長い言い回し）。
        # 素の substring だと、全角・大小・空白の違いで外れて誤爆していた。
        matches = []
        for document in self.documents:
            for candidate in (document.title, document.name):
                ckey = normalize_label(candidate)
                if ckey and (ckey in key or key in ckey):
                    matches.append(document)
                    break
        if not matches:
            return None
        # 複数当たったら（「論文」だけ言われた等）、直近に触れたものを優先。
        active = next((d for d in matches if d.name == self._active), None)
        return active or matches[-1]

    def _titles(self) -> str:
        return "、".join(f"「{d.title}」" for d in self.documents)

    async def _accept(self, document: Any) -> Any:
        if document is None:
            return None
        # 同じファイルをもう一度貼られたら、積み増さずに置き換える。
        # 要旨が二重に並ぶと、instructions の中で同じ資料が2件あるように見える。
        existing = next((d for d in self.documents if d.name == document.name), None)
        if existing is not None and existing.source != document.source:
            # **同名でも出どころが違えば別の資料。** 置き換えると前の論文が黙って
            # 消えるうえ、図の配信名（資料名#figN.png）まで衝突して、前の論文の
            # 図が後の論文のものに差し替わる（＝図の取り違え）。名前をずらして共存させる。
            base = document.name
            counter = 2
            while any(d.name == document.name for d in self.documents):
                document.name = f"{base}({counter})"
                counter += 1
            for index, figure in enumerate(getattr(document, "figures", []), start=1):
                figure.name = f"{document.name}#fig{index}.png"
            existing = None
        if existing is not None:
            self.documents[self.documents.index(existing)] = document
        else:
            self.documents.append(document)
        # 読み込んだばかりの資料が、当面の「いま話している資料」。
        self._active = document.name
        # 次回の再開で読み直せるよう、コピーを docs/ に残す。
        self._persist_copy(document)

        # 切り出した図を配信できるようにする（参照カードのサムネイル）。
        for figure in getattr(document, "figures", []):
            self._media[figure.name] = ("image/png", figure.image)

        if document.is_image:
            self._media[document.name] = (document.mime, document.image)
            self._log("資料", f"画像を読み込みました: {document.title}")
            # 画像はテキストに畳まず、そのまま会話に貼る。要旨だけ渡すと
            # 「図のここ」を指しての議論ができない。
            await self._share_image(document)
        else:
            detail = f"・{len(document.pages)}ページ" if document.pages else ""
            if document.figures:
                detail += f"・図{len(document.figures)}点"
            self._log(
                "資料",
                f"読み込みました: {document.title}（{len(document.text):,}文字{detail}）",
            )
            await self._share_text(document)

        # 資料から取り出した概念を地図に流し込む。話し始める前から地形があれば、
        # 「資料のここ」を指しながら議論を始められる。
        patch = self._graph.apply_extraction(document.as_extraction())
        patch["stats"] = self._graph.stats()
        await self._safe_broadcast(patch)
        await self._safe_broadcast(self.state())

        # ユーザーが明示的に持ち込んだ資料は、右の棚にもカードとして残す。
        # 地図の資料ノードと重なるが、棚に無いと「読み込めたのか分からない・
        # 後から開き直せない」（実際にそう要望された）。図のカードと同じ
        # group（資料の題）を付け、同じ枠にまとまるようにする。
        thumbnail = ""
        if document.pages:
            thumbnail = f"{document.name}#p1.png"
            self._media[thumbnail] = ("image/png", document.pages[0])
        elif document.is_image:
            thumbnail = document.name
        digest = document.digest if isinstance(document.digest, dict) else {}
        source = str(document.source or "")
        references = self._graph.add_document_reference(
            {
                "title": document.title,
                "kind": "資料",
                "note": str(digest.get("summary") or "")[:40],
                "url": source if source.startswith(("http://", "https://")) else "",
                "media": thumbnail,
                "topic": "前提資料",
                "group": document.title,
            }
        )
        await self._safe_broadcast({"type": "references", "references": references})

        if self._on_change is not None:
            await self._on_change()
        return document

    async def _share_image(self, document: Any) -> None:
        mark = (document.name, hash(document.image))
        if mark in self._shared:
            return
        if self._ws is None:
            self._pending_share.append(document)
            return
        self._shared.add(mark)
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "user",
                        "content": [
                            {
                                "type": "input_text",
                                "text": f"議論の材料として画像を共有します（{document.title}）。",
                            },
                            {"type": "input_image", "image_url": document.data_url()},
                        ],
                    },
                },
                ensure_ascii=False,
            )
        )

    async def _share_text(self, document: Any) -> None:
        """短い資料は全文をそのまま会話に貼る。

        ツールを1往復させるより、最初から見えている方がよい。ただし
        Realtime の文脈は有限なので、1件あたりと合計に上限を置き、
        超える資料は要旨 + consult_document に任せる。
        """
        text = (document.text or "").strip()
        if not text:
            return
        if len(text) > INLINE_TEXT_CHARS or self._inlined_chars + len(text) > INLINE_TOTAL_CHARS:
            return
        # 中身が同じものを貼り直されても、会話に二重には入れない。
        # 内容が変わっていれば（改稿など）貼り直す。
        mark = (document.name, hash(text))
        if mark in self._shared:
            return
        if self._ws is None:
            self._pending_share.append(document)
            return

        self._shared.add(mark)
        self._inlined_chars += len(text)
        content: list[dict[str, Any]] = [
            {
                "type": "input_text",
                "text": (
                    f"議論の前提として資料を共有します（{document.title}）。"
                    "全文です。読み上げず、内容を踏まえて話してください。\n\n"
                    f"{text}"
                ),
            }
        ]
        # 短い PDF はページ画像も貼る。本文の抽出では図が落ちるので、
        # これが無いと「図については分かりません」に戻ってしまう。
        pages = document.pages if len(document.pages) <= INLINE_PAGE_LIMIT else []
        for number, url in document.sampled_pages(INLINE_PAGE_LIMIT) if pages else []:
            content.append({"type": "input_text", "text": f"（{number}ページ）"})
            content.append({"type": "input_image", "image_url": url})

        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {"type": "message", "role": "user", "content": content},
                },
                ensure_ascii=False,
            )
        )
        if self._verbose:
            print(
                f"[資料] 全文を会話に貼りました（{len(text):,}文字"
                f"{f' + {len(pages)}ページ画像' if pages else ''}）",
                file=sys.stderr,
            )

    # ------------------------------------------------------------------
    def find_figure(
        self, hint: str, document_hint: str = "", prefer: Any = None
    ) -> tuple[Any, Any] | None:
        """呼び名から図を探す。(資料, 図) を返す。

        **「Figure 1」はどの論文にもある。** 呼び名だけでは資料をまたいで
        曖昧なので、探す順序そのものを曖昧さの解決に使う:

          1. `document_hint` で資料が指定されていれば、その資料だけを見る
          2. `prefer`（いま読み直している資料）と、直近に触れた資料（`_active`）
          3. 残りは**新しく読み込んだ順**（古い資料が先に当たっていたのが不具合）
        """
        # thoughtspace は --no-ui では読み込まれないので、ここで遅延読み込みする。
        from thoughtspace.graph import normalize_label

        if document_hint:
            target = self.find(document_hint)
            ordered = [target] if target is not None else []
        else:
            ordered = []
            active = next((d for d in self.documents if d.name == self._active), None)
            for document in [prefer, active, *reversed(self.documents)]:
                if document is not None and document not in ordered:
                    ordered.append(document)

        candidates = [
            (document, figure)
            for document in ordered
            for figure in getattr(document, "figures", [])
        ]
        if not candidates:
            return None

        needle = normalize_label(hint or "")
        if not needle:
            return candidates[0]

        def hit(text: str) -> bool:
            # 「Figure 1」⊂「二本目の論文のFigure 1」のように、呼び名の方が
            # 長いことも短いこともある。どちら向きの包含も一致とみなす。
            key = normalize_label(text)
            return bool(key) and (key in needle or needle in key)

        # 呼び名に資料の題が混ざっていれば（「二本目の論文のFigure 1」）、
        # その資料の図に絞る。
        named = [
            (document, figure)
            for document, figure in candidates
            if normalize_label(document.title) and normalize_label(document.title) in needle
        ]
        pool = named or candidates

        for document, figure in pool:
            if hit(figure.label):
                return document, figure
        for document, figure in pool:
            if hit(figure.summary):
                return document, figure
        # 資料まで指定されていた、または図が1点しか無いなら、それのこと。
        if named:
            return named[0]
        return candidates[0] if len(candidates) == 1 else None

    def _paging_hint(self) -> str:
        """初回だけ、ページ送りの操作を声で案内させる一文（以後は空）。"""
        if self._paging_hint_told:
            return ""
        self._paging_hint_told = True
        return (
            "あわせて「マウススクロールでページをめくれます」と一言だけ"
            "案内してください（この案内はセッションで今回だけ。以後は不要）。"
        )

    def page_preview(self, hint: str, page: int) -> dict[str, Any]:
        """カードのプレビューのページ送り（POST /docpage）。

        ページ画像は読み込み時から手元にあるのに、カードから開けるのは
        1ページ目だけだった（「ページめくりしたい」と実際に要望された）。
        指定ページを配信登録して名前を返す。AI は介在しないローカル処理。
        hint は読み込み済み資料の題、または pdf_preview で取った URL。
        """
        preview = self._pdf_previews.get(hint)
        if preview is not None:
            base, pages = preview
        else:
            document = self.find(hint)
            if document is None or not document.pages:
                return {"ok": False}
            base, pages = document.name, document.pages
        total = len(pages)
        try:
            page = max(1, min(int(page), total))
        except (TypeError, ValueError):
            return {"ok": False}
        name = f"{base}#p{page}.png"
        self._media[name] = ("image/png", pages[page - 1])
        return {"ok": True, "media": name, "page": page, "pages": total}

    def figure_preview(self, hint: str, index: int, media: str = "") -> dict[str, Any]:
        """図カードから開いた画面のページ送り（/docpage kind=figures）。

        hint は資料の題（図カードの group）。media を渡すと、その図の位置から
        始める（3枚目の図のカードなら 3/N から）。カードは先頭
        FIGURE_CARD_LIMIT 枚しか並ばないので、残りの図はこのめくりで見る。
        """
        document = self.find(hint)
        if document is None or not document.figures:
            return {"ok": False}
        figures = document.figures
        total = len(figures)
        if media:
            for position, figure in enumerate(figures, start=1):
                if figure.name == media:
                    index = position
                    break
        try:
            index = max(1, min(int(index), total))
        except (TypeError, ValueError):
            return {"ok": False}
        figure = figures[index - 1]
        self._media[figure.name] = ("image/png", figure.image)
        return {
            "ok": True,
            "media": figure.name,
            "page": index,
            "pages": total,
            "label": figure.label,
        }

    async def pdf_preview(self, url: str) -> dict[str, Any]:
        """arXiv・PDF の URL カードを、紙面（PDF のページ画像）で開く。

        abs ページの画面写真（カバーページ）では中身が読めない、と要望
        された。PDF を取りに行ってページ画像にし、page_preview と同じ
        ページ送りに合流させる。取得と変換は初回だけ（キャッシュ）。
        LLM は介在しない。
        """
        import aiohttp

        from thoughtspace.documents import FETCH_HEADERS, _pdf_to_pages

        cached = self._pdf_previews.get(url)
        if cached is None:
            try:
                timeout = aiohttp.ClientTimeout(total=60)
                async with aiohttp.ClientSession(
                    timeout=timeout, headers=FETCH_HEADERS
                ) as session:
                    async with session.get(_as_fetchable(url)) as response:
                        if response.status != 200:
                            return {"ok": False}
                        data = await response.read()
            except Exception:
                return {"ok": False}
            if not data.startswith(b"%PDF"):
                return {"ok": False}   # PDF でなければ従来のプレビューに任せる
            pages = await asyncio.to_thread(_pdf_to_pages, data)
            if not pages:
                return {"ok": False}
            cached = (f"pdfpreview{len(self._pdf_previews) + 1}", pages)
            self._pdf_previews[url] = cached
        base, pages = cached
        name = f"{base}#p1.png"
        self._media[name] = ("image/png", pages[0])
        # key はページ送り（/docpage）の hint にそのまま使う。
        return {"ok": True, "media": name, "page": 1, "pages": len(pages), "key": url}

    async def show_page(self, page: int, document_hint: str = "") -> str:
        """資料のページを丸ごと画面に出す。

        ページ画像は読み込み時から手元にある（consult がそれを見て答えている）。
        以前は表示する口が無く、「1ページ目を見せて」に「登録されていません」と
        答えるしかなかった。
        """
        document = self.find(document_hint)
        if document is None:
            if not self.documents:
                return "まだ資料が読み込まれていません。"
            return (
                f"「{document_hint}」という資料は見つかりません。"
                f"読み込まれているのは {self._titles()} です。"
            )
        if not document.pages:
            return f"「{document.title}」にはページ画像がありません（PDF ではない資料です）。"
        if not 1 <= page <= len(document.pages):
            return f"「{document.title}」は全{len(document.pages)}ページです。その範囲で指定してください。"

        # ページ画像を配信できるようにしてから表示を指示する。
        name = f"{document.name}#p{page}.png"
        self._media[name] = ("image/png", document.pages[page - 1])
        self._active = document.name
        await self._safe_broadcast(
            {
                "type": "show_figure",
                "media": name,
                "title": f"{document.title} — {page}ページ",
                "note": f"全{len(document.pages)}ページ",
                "source": document.citation(),
                "url": document.source
                if document.source.startswith(("http://", "https://"))
                else "",
                # 画面側のページ送り（マウススクロール）を有効にする。
                # 「AI が開いたページだけめくれない」という不統一を無くす。
                "paging": {
                    "kind": "pages",
                    "title": document.title,
                    "page": page,
                    "pages": len(document.pages),
                },
            }
        )
        self._log("図", f"ページを表示: {document.title} p.{page}")
        return (
            f"{page}ページを画面に大きく表示しました。ユーザーには見えているので、"
            "ページの見た目ではなく、そこから何が言えるかを話してください。"
            + (self._paging_hint() if len(document.pages) > 1 else "")
        )

    async def show_figure(
        self, hint: str, document_hint: str = "", prefer: Any = None
    ) -> str:
        """図を画面に出す。表示できたかを一言で返す（function の戻り値）。"""
        found = self.find_figure(hint, document_hint, prefer)
        if found is None:
            # 何が表示できるのかを返す。「見つからない」だけでは AI が
            # 言い直せず、口頭の説明に逃げてしまう。
            figures = [
                (document, figure)
                for document in self.documents
                for figure in getattr(document, "figures", [])
            ]
            if not figures:
                return "図は1点も切り出せていません。口頭で説明してください。"
            listing = "、".join(
                f"「{f.label}」（{d.title}）" for d, f in figures[:8]
            )
            return (
                f"その図は特定できませんでした。表示できるのは {listing} です。"
                "figure と document を指定して呼び直してください。"
            )
        document, figure = found
        self._active = document.name
        citation = document.citation()
        figure_index = next(
            (i for i, f in enumerate(document.figures, start=1) if f.name == figure.name),
            1,
        )
        await self._safe_broadcast(
            {
                "type": "show_figure",
                "media": figure.name,
                "title": figure.label,
                "note": f"{figure.summary}（p.{figure.page}）",
                # 図の下に出典を出す。「どの論文の図か」が画面から分かる。
                "source": citation,
                # 画像をクリックしたら、論文そのものを別タブで開けるように。
                "url": document.source
                if document.source.startswith(("http://", "https://"))
                else "",
                # 同じ資料の図をスクロールでめくれるように（カード経由と同じ）。
                "paging": {
                    "kind": "figures",
                    "title": document.title,
                    "page": figure_index,
                    "pages": len(document.figures),
                },
            }
        )
        self._log("図", f"表示: {figure.label}（{document.title} p.{figure.page}）")
        return (
            f"「{figure.label}」を画面に大きく表示しました。"
            f"出典: {citation}（p.{figure.page}）。"
            "出典を聞かれたら、この書誌をそのまま答えてください。推測で補わないこと。"
            "図そのものの描写ではなく、そこから何が言えるかを話してください。"
            + (self._paging_hint() if len(document.figures) > 1 else "")
        )

    async def handle_figure_call(self, call_id: str, arguments: str) -> None:
        """show_figure。表示は即座なので、ここは待ってよい（数ミリ秒）。"""
        if self._ws is None:
            return
        try:
            payload = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            payload = {}
        hint = (payload.get("figure") or "").strip()
        document_hint = (payload.get("document") or "").strip()
        try:
            page = int(payload.get("page") or 0)
        except (TypeError, ValueError):
            page = 0
        if page >= 1 and not hint:
            await self._respond(call_id, await self.show_page(page, document_hint))
        else:
            await self._respond(call_id, await self.show_figure(hint, document_hint))

    # ------------------------------------------------------------------
    def resolve_source(self, hint: str) -> str:
        """URL または参照事例の題から、読みに行く URL を決める。

        検索で見つけた論文は右の棚（参照事例）に出典 URL 付きで並んでいる。
        AI は題しか知らないので、題 → URL の解決はこちらで行う。
        """
        hint = (hint or "").strip()
        if hint.startswith(("http://", "https://")):
            return _as_fetchable(hint)

        # セッションのディレクトリ内のファイル（自分が保存した note.md や
        # docs/ の資料）。「もう一回読み込んで」に応える（実際に「読んで
        # くれない」と報告された）。basename だけで照合し、**登録された
        # ディレクトリの外は決して読まない**（load_document をサーバ上の
        # 任意ファイルの読み出し口にしない）。
        name = Path(hint).name
        if name:
            for base in self._file_dirs:
                path = Path(base) / name
                if path.is_file():
                    return str(path)

        from thoughtspace.graph import normalize_label

        key = normalize_label(hint)
        if not key:
            return ""
        for reference in self._graph.references.values():
            if not reference.url:
                continue
            title = normalize_label(reference.title)
            if title and (title in key or key in title):
                return _as_fetchable(reference.url)
        return ""

    async def handle_load_call(self, call_id: str, arguments: str) -> None:
        """load_document。読み込みは数十秒かかるので、待たずに返して裏で走らせる。"""
        if self._ws is None:
            return
        try:
            source = (json.loads(arguments or "{}").get("source") or "").strip()
        except json.JSONDecodeError:
            source = ""

        url = self.resolve_source(source)
        if not url:
            await self._respond(
                call_id,
                f"「{source}」の出典 URL が分かりませんでした。"
                "URL を直接指定するか、URL が本当に無い場合だけ、ユーザーに画面へ"
                "ドロップするか URL を貼り付けるよう頼んでください。",
            )
            return

        await self._respond(
            call_id,
            f"{url} の読み込みを開始しました。数十秒かかります。"
            "完了すると会話に届くので、待たずに会話を続けてください。",
        )
        self._log("資料", f"AI が読み込みを開始: {url}")
        task = asyncio.create_task(self._run_load(url))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_load(self, url: str) -> None:
        task_id = new_task_id()
        await self._safe_broadcast({"type": "status", "loading": True})
        await self._safe_broadcast(task_message(
            task_id, "start", "資料の読み込み", url,
            model=getattr(self._loader, "_model", ""),
        ))
        document = None   # finally で参照する（キャンセル時は代入前に finally へ）
        try:
            document = await self.add_from_source(url)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[資料] 読み込みに失敗: {exc}", file=sys.stderr)
        finally:
            await self._safe_broadcast({"type": "status", "loading": False})
            await self._safe_broadcast(
                task_message(
                    task_id, "done" if document is not None else "fail",
                    "資料の読み込み",
                    document.title if document is not None else url,
                    model=getattr(self._loader, "_model", ""),
                )
            )

        if document is None:
            # 失敗しても、貼られた URL はカードとして棚に残す（開き直せる）。
            # ローカルファイル（セッション内の生成物）はカードにしない
            # （クリックで開く先が無い）。
            if url.startswith(("http://", "https://")):
                await self.note_failed_url(url)
            await self._inject(
                f"{url} からは資料を読み込めませんでした。"
                "その旨を一言だけ伝えてください。別の URL があれば試せます。"
                "アクセスが拒否された（403 など）場合は、購読が必要なページの"
                "可能性があります。ユーザーが自分のブラウザで開けるなら、"
                "PDF を保存してこの画面にドロップすれば読める、と案内できます。"
            )
            return

        from thoughtspace.graph import normalize_label

        ids = [normalize_label(document.title)] + [
            normalize_label(figure.label) for figure in document.figures
        ]
        await self._safe_broadcast({"type": "reference_highlight", "ids": ids})
        if self._note_highlight is not None:
            await self._note_highlight(f"資料『{document.title}』とその図（読み込み完了）")

        detail = [f"全文{len(document.text):,}文字"]
        if document.pages:
            detail.append(f"{len(document.pages)}ページ")
        if document.figures:
            figures = "、".join(f.label for f in document.figures[:6])
            detail.append(f"図{len(document.figures)}点（{figures}）")
        # 吹き出しは常に、声はスイッチ次第（関連研究の完了通知と同じ形）。
        notice = (
            f"The document has been loaded. The title is {document.title}."
            if self._announcer is not None and self._announcer.language == "en"
            else f"資料を読み込みました。タイトルは『{document.title}』です。"
        )
        await self._safe_broadcast({"type": "notice", "text": notice})
        mode = self._announcer.mode if self._announcer is not None else "none"
        spoken = False
        if mode == "voice":
            spoken = await self._announcer.say(notice)
        elif mode == "chime":
            self._announcer.chime()
        # 「見せて」から始まった読み込みで、完了後に「要点を確認しますか？」と
        # 問い返す事故が実際に起きた。見たいと言われているのだから、確認を
        # 挟まず表示までやり切らせる。
        show_now = (
            "この読み込みがユーザーの「見せて」「開いて」という依頼から"
            "始まったのなら、**確認を挟まず**、すぐに show_figure（page 指定で"
            "1ページ目）を呼んで画面に出してください。「要点を確認しますか？」"
            "のような問い返しは不要です。"
        )
        if spoken or mode != "voice":
            await self._inject(
                f"資料「{document.title}」を読み込みました。{('・'.join(detail))}が手元にあります。"
                "**画面の通知でユーザーに知らせ済み**なので、あなたは繰り返さないでください。"
                "内容は consult_document で、図とページは show_figure で参照できます。"
                + show_now
            )
        else:
            await self._inject(
                f"資料「{document.title}」を読み込みました。{('・'.join(detail))}が手元にあります。"
                f"「PDFを読み込みました。タイトルは『{document.title}』です」のように、"
                "題名まで含めて一言だけ伝えてください。"
                "内容は consult_document で、図とページは show_figure で参照できます。"
                + show_now
            )

    # ------------------------------------------------------------------
    async def handle_function_call(self, call_id: str, arguments: str) -> None:
        """consult_document。検索と同じく、待たずに返して裏で読む。"""
        if self._ws is None:
            return
        try:
            payload = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            payload = {}
        question = (payload.get("question") or "").strip()
        hint = (payload.get("document") or "").strip()

        document = self.find(hint)
        if document is None:
            if not self.documents:
                await self._respond(
                    call_id, "まだ資料が読み込まれていません。画面にドロップしてもらってください。"
                )
            else:
                # **間違った資料を読むくらいなら、無いと言って言い直させる。**
                await self._respond(
                    call_id,
                    f"「{hint}」という資料は見つかりません。読み込まれているのは "
                    f"{self._titles()} です。document を正しい題で呼び直してください。",
                )
            return
        if not question:
            await self._respond(call_id, "質問が空でした。何を確かめたいかを添えて呼び直してください。")
            return

        await self._respond(
            call_id,
            f"「{document.title}」を読み直しています。結果はまだありません。"
            "数秒後に届くので、待たずに会話を続けてください。",
        )

        self._log("資料", f"参照: {document.title} ← {question}")
        self._active = document.name
        await self._safe_broadcast({"type": "status", "consulting": True, "query": question})

        task = asyncio.create_task(self._run_consult(document, question))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_consult(self, document: Any, question: str) -> None:
        task_id = new_task_id()
        await self._safe_broadcast(
            task_message(task_id, "start", "資料の読み直し",
                         f"{document.title}: {question}",
                         model=getattr(self._loader, "_model", ""))
        )
        try:
            result = await self._loader.consult(document, question)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[資料] 参照に失敗: {exc}", file=sys.stderr)
            result = None

        await self._safe_broadcast({"type": "status", "consulting": False})
        await self._safe_broadcast(
            task_message(
                task_id, "done" if result is not None else "fail",
                "資料の読み直し", document.title,
            )
        )

        if result is None:
            await self._inject(
                f"資料「{document.title}」の読み直しに失敗しました。"
                "その旨を一言だけ伝えて、話を進めてください。"
            )
            return

        lines = [f"資料「{document.title}」を読み直しました。問い: {question}"]
        lines.append(result.get("answer", ""))

        # 図を見て答えたのなら、その図を画面にも出す。
        # 口で説明されるより、同じものを見ている方が早い。
        # 探すのは**いま読み直した資料の中**。別の資料に同じ「Figure 1」が
        # あっても、答えの根拠になったのはこの資料の図。
        figure_hint = (result.get("figure") or "").strip()
        if figure_hint:
            found = self.find_figure(figure_hint, prefer=document)
            if found is not None:
                await self.show_figure(figure_hint, prefer=document)
                lines.append(
                    f"その図（{found[1].label}）は画面に表示しました。"
                    "「画面に出しました」と一言添えて構いません。"
                )

        quotes = [q for q in (result.get("quotes") or []) if q][:2]
        if quotes:
            lines.append("根拠（原文）:")
            lines += [f"「{quote}」" for quote in quotes]
        if not result.get("found", True):
            lines.append("この点は資料に書かれていませんでした。無いことをそのまま伝えてください。")
        await self._inject("\n".join(line for line in lines if line))
        self._log("資料", f"参照完了: {str(result.get('answer', ''))[:60]}")

    async def _respond(self, call_id: str, text: str) -> None:
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {"type": "function_call_output", "call_id": call_id, "output": text},
                },
                ensure_ascii=False,
            )
        )

    async def _inject(self, text: str) -> None:
        """読み直した結果を会話に入れる。SearchBridge._inject と同じ約束。"""
        if self._ws is None:
            return
        body = (
            "【システム通知 / 読み上げ禁止】\n"
            f"{text}\n"
            "この通知文の形式・見出しをそのまま読み上げないでください。"
            "中身だけを、いまの会話の流れに合う言い方で短く伝えてください。"
            "資料に基づく事実として話してよいです。"
            "**それまでの説明を繰り返さないでください。** すでに話した内容の"
            "言い直し・まとめ直し・要約には一切戻らないでください。"
            "**第一声から新しい情報の中身に入ってください。**"
            "「先ほどお話しした〜ですが」のように直前の発話をなぞる前置きも不要です。"
            "直前の発話の続きとして、足りない部分だけを足す話し方にしてください。"
        )
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "system",
                        "content": [{"type": "input_text", "text": body}],
                    },
                },
                ensure_ascii=False,
            )
        )
        # 応答の生成中に response.create を送ると自分の発話に割り込む。
        # 動画の再生中も送らない——通知の読み上げが動画の音声に被る。
        # ユーザーが喋っている最中も送らない——AI が割り込む形になる。
        # 文脈には入っているので、ターンが終われば自然に触れられる。
        # response_active が下りていても、**前の応答の音がまだ鳴っている間**は
        # 発話を起こさない。音声は実時間の約5倍で届くため、生成完了後も
        # 数十秒鳴り続ける。その間に response.create を送ると、モデルが同じ
        # 文脈にもう一度答えて「ほぼ同じ発言が2回」になる（実際に報告された。
        # 字幕の対応も崩れる）。文脈には入っているので、次のターンで拾われる。
        if (not self._response_active and not self.video_playing
                and not self.user_speaking and not self.audio_active()):
            await self._ws.send(json.dumps({"type": "response.create"}))
        else:
            # いまは喋らせられない。**保留にして、条件が晴れたら必ず言わせる**
            # （retry_pending_speech）。「次のターンが自然に拾う」だけに任せると、
            # ユーザーがミュートで待っているとき・フラグが立ちっぱなしに
            # なったとき、完了が永遠に声にならない（実際に報告された）。
            self.pending_speak = True

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


async def _fetch_bytes(url: str, timeout: float = 10.0) -> bytes | None:
    """小さな画像を1枚取ってくる。失敗したら None（保存は画像なしで続行）。"""
    try:
        import aiohttp

        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout)
        ) as session:
            async with session.get(url) as response:
                if response.status != 200:
                    return None
                return await response.read()
    except Exception:
        return None


class SessionCloser:
    """会議室を出るようにセッションを終える。

    ブラウザの終了ボタンから呼ばれ、次の順で進む。

      1. AI に締めの言葉を話させる（要約から作った原稿を読ませる）
      2. 書き起こし・要約・地図の状態をファイルに書き出す
      3. 音声が鳴り終わるのを待ってから停止する

    要約は音声モデルではなく別の API で作る。音声モデルに長い要約を組み立て
    させると、話しながら考えることになって時間が読めないうえ、ファイルに残す
    構造化された形（論点・残った問い・引き継ぎ）が得られない。
    """

    def __init__(
        self,
        archive: Any,
        graph: Any,
        broadcast: Any,
        player: Any,
        stop: asyncio.Event,
        started_at: float,
        verbose: bool = False,
        media: dict[str, Any] | None = None,
        shelf: Any = None,
        experiment: dict[str, str] | None = None,
    ) -> None:
        self._archive = archive
        self._graph = graph
        self._broadcast = broadcast
        self._player = player
        self._stop = stop
        self._started_at = started_at
        self._verbose = verbose
        # 配信中の画像（name → (mime, bytes)）と資料の棚。
        # 「開いて見た」事例の画像を summary.md に残すために読む。
        self._media = media or {}
        self._shelf = shelf
        # 評価実験の記録（被験者・議題・条件）。summary.md に残す。
        self._experiment = experiment
        # 画面の表示モード（地図の描き方）の読み取り口。保存時に呼び、
        # thoughtspace.json に残して --resume で復元する。setup が結ぶ。
        self.layout_provider: Any = None
        # 終了時に打ち切るための結線（main が結ぶ）。pacer は player.flush と
        # 対で interrupt する（§2.3 の対の規則）。bridges は裏の完了通知の
        # 発話を止めるため。
        self.pacer: Any = None
        self.bridges: tuple[Any, ...] = ()
        self._logger: Any = None

    def set_logger(self, logger: Any) -> None:
        self._logger = logger
        self._ws: Any = None
        self._engine: Any = None
        self._closing = False

    def attach(self, ws: Any, engine: Any) -> None:
        self._ws = ws
        self._engine = engine

    async def close_session(self) -> None:
        if self._closing:
            return
        self._closing = True

        # 押した瞬間に、いま鳴っている・作られている発話を打ち切る。
        # 切らないと、手元に溜まった数十秒ぶんの音声が鳴り終わるまで終了が
        # 始まらず、締めの後にも裏の完了通知が発話を続けて「終わらないので
        # プロセスごと kill した」となる（実際に報告された）。
        if self._ws is not None:
            with contextlib.suppress(Exception):
                # まず VAD を切る。締めの発話は通常の応答と同じく VAD の
                # 割り込みで消せるため、ボタンを押した直後の一言・物音で
                # 締めがキャンセルされ「締めの声が聞こえない」となる
                # （実際に報告された）。終了中は割り込み不要。
                await self._ws.send(json.dumps({
                    "type": "session.update",
                    "session": {
                        "type": "realtime",
                        "audio": {"input": {"turn_detection": None}},
                    },
                }))
                await self._ws.send(json.dumps({"type": "response.cancel"}))
        self._player.flush()
        if self.pacer is not None:
            # flush と必ず対（§2.3）。捨てた音声の字幕を後から配らない。
            self.pacer.interrupt()
        # 裏の完了通知はもう発話させない。video_playing を立てるのは、
        # このフラグだけがサーバ内の他の経路から下ろされないため
        # （user_speaking は response.created で下りる）。差し込み自体は
        # 残るが、response.create は送られない。
        for bridge in self.bridges:
            if bridge is not None:
                bridge.video_playing = True

        # ボタンを受け付けたことを**先に声で**返す。要約の生成には数秒かかり、
        # その間の沈黙が「反応していない」と感じられる（実際に報告された）。
        # 短い原稿なので生成は一瞬で終わり、要約と並行して鳴る。締めの本文の
        # response.create とは衝突しない（要約の数秒で生成は終わっている）。
        if self._ws is not None:
            english = getattr(self._archive, "_language", "ja") == "en"
            with contextlib.suppress(Exception):
                await self._speak(
                    "Ending the session. Let me wrap up what we discussed."
                    if english
                    else "セッションを終了します。ここまでの内容をまとめますね。"
                )

        transcript = list(getattr(self._engine, "transcript", []))
        print("\n\nセッションを終了します。まとめを作成しています…")
        await self._safe_broadcast({"type": "closing", "stage": "summarizing"})

        summary_task = new_task_id()
        summary_model = getattr(self._archive, "_model", "")
        await self._safe_broadcast(
            task_message(summary_task, "start", "終了時の要約", model=summary_model)
        )
        summary = await self._archive.summarize(transcript, self._graph)
        await self._safe_broadcast(
            task_message(
                summary_task, "done" if summary else "fail", "終了時の要約",
                model=summary_model,
            )
        )

        # 締めの言葉を読ませる。原稿を渡すので、考える時間はかからない。
        closing = (summary or {}).get("spoken_closing", "")
        if closing and self._ws is not None:
            await self._speak(closing)

        images = await self._collect_reference_images()
        # 書き起こしはここで**取り直す**。冒頭で写したリストには、要約の生成中や
        # 締めの発話中に確定した最後の発話（再生位置に合わせて遅れて届く AI の
        # 末尾など）が入っていない（「最後まで記録されていない」と報告された）。
        transcript = list(getattr(self._engine, "transcript", []))
        directory = self._archive.save(
            transcript,
            self._graph,
            summary,
            self._started_at,
            diagrams=list(getattr(self._engine, "diagrams", []) or []),
            images=images,
            tables=list(getattr(self._engine, "tables", []) or []),
            graphics=list(getattr(self._engine, "graphics", []) or []),
            experiment=self._experiment,
            # 注視・共同注視・ピン・開いた…の回数（log.md のタグ別集計）。
            event_counts=(
                self._logger.counts()
                if self._logger is not None and hasattr(self._logger, "counts")
                else None
            ),
            ui_layout=(
                str(self.layout_provider() or "")
                if self.layout_provider is not None
                else ""
            ),
        )
        # 保存先のパスに空白が含まれることがある（Dropbox 配下など）。
        # そのまま貼れるようにクォートしておく。
        resume = f'python3 noemia.py --resume "{directory}"'
        if self._logger is not None:
            self._logger.log("セッション", f"終了・保存: {directory}")
        print(f"保存しました: {directory}")
        print(f"次回の続きから: {resume}")
        print("（直近のセッションなら --resume last でも再開できます）")

        await self._safe_broadcast(
            {
                "type": "closing",
                "stage": "done",
                "directory": str(directory),
                "title": (summary or {}).get("title", ""),
                "resume_command": resume,
            }
        )

        # 締めの言葉が鳴り終わるまで待つ。ここで切ると尻切れになる。
        await self._player.drain(timeout=45)
        await asyncio.sleep(1.0)
        # 締めの言葉の書き起こしは、鳴り終わって初めて確定する（SpeechPacer が
        # 再生位置に合わせて配るため）。増えていれば transcript.md だけ書き直す。
        latest = list(getattr(self._engine, "transcript", []))
        if len(latest) > len(transcript):
            self._archive.update_transcript(directory, latest, self._started_at)
        self._stop.set()


    async def _collect_reference_images(self) -> dict[str, tuple[str, bytes]]:
        """「画面に開いて見た」参照事例の画像を集める（id → (ファイル名, 中身)）。

        summary.md に画像として残すため。出どころは3段構え:
        1. 参照カード自身の画像（切り出した図・画像資料。media 辞書に居る）
        2. 開いたときに撮ったページの画面写真（DocumentShelf._previews）
        3. YouTube のサムネイル（この場だけネットから取る。失敗したら諦める）
        """
        images: dict[str, tuple[str, bytes]] = {}
        opened = [r for r in self._graph.references.values() if r.engaged == "opened"]
        # 4段目のフォールバック（ページの画面写真をいま撮る）は1枚数秒かかる。
        # 終了を待たせすぎないよう枚数を絞る。
        capture_left = 3
        for number, reference in enumerate(opened, start=1):
            data: bytes | None = None
            ext = "png"
            name = reference.media or (
                self._shelf._previews.get(reference.url, "")
                if self._shelf is not None and reference.url
                else ""
            )
            if name and name in self._media:
                mime, payload = self._media[name]
                data = bytes(payload)
                ext = "jpg" if "jpeg" in mime else "png"
            is_video = False
            if data is None and reference.url:
                video = re.search(
                    r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([\w-]{6,})",
                    reference.url,
                )
                if video:
                    is_video = True
                    data = await _fetch_bytes(
                        f"https://img.youtube.com/vi/{video.group(1)}/hqdefault.jpg"
                    )
                    ext = "jpg"
            if (
                data is None
                and not is_video
                and capture_left > 0
                and self._shelf is not None
                and reference.url.startswith(("http://", "https://"))
            ):
                # 開いたのに手元に画像が無い（画面写真を撮る前に開かれた等）。
                # 最後の手段として、いまページの画面写真を撮る。
                capture_left -= 1
                try:
                    name = await self._shelf.preview(reference.url)
                except Exception:
                    name = ""
                if name and name in self._media:
                    mime, payload = self._media[name]
                    data = bytes(payload)
                    ext = "jpg" if "jpeg" in mime else "png"
            if data:
                images[reference.id] = (f"ref{number}.{ext}", data)
            elif self._logger is not None:
                self._logger.log(
                    "保存", f"画像なし: 「{reference.title}」（撮れなかった）", echo=False
                )
        if opened and self._logger is not None:
            self._logger.log(
                "保存", f"開いて見た事例 {len(opened)}件中 {len(images)}件の画像を保存",
                echo=False,
            )
        return images

    async def _speak(self, text: str) -> None:
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "system",
                        "content": [
                            {
                                "type": "input_text",
                                "text": (
                                    "セッションを終了します。次の原稿をそのまま、"
                                    "落ち着いた口調で読み上げてください。"
                                    "付け加えたり質問を返したりしないでください。\n\n"
                                    + text
                                ),
                            }
                        ],
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


WRITE_TOOL = {
    "type": "function",
    "name": "save_document",
    "description": (
        "会話の内容から文書を作り、ファイルとして保存する。"
        "「関連研究の章を LaTeX で保存して」「議論のまとめをファイルにして」の"
        "ように頼まれたら、これを呼ぶ。中身はバックグラウンドで会話の記録から"
        "組み立てられて保存されるので、**あなたが内容を読み上げる必要はない**。"
        "呼ばずに「ファイルは作れません」と答えるのは禁止。"
        "複数のファイルが要るとき（本文の .tex と文献の .bib など）は、"
        "ファイルごとに1回ずつ呼ぶ。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "filename": {
                "type": "string",
                "description": "保存するファイル名。拡張子で形式が決まる"
                "（related.tex → LaTeX / notes.md → Markdown / memo.txt → テキスト）",
            },
            "brief": {
                "type": "string",
                "description": "何を書くか。含めるべき内容・構成・トーンの指示"
                "（例: 関連研究の章。IBIS 系と MeetMap を対比し、出典を付ける）",
            },
        },
        "required": ["filename", "brief"],
        "additionalProperties": False,
    },
}

# save_document の書記役への指示。音声モデルに長文を読み上げさせる代わりに、
# 会話の記録を渡した別の API 呼び出しが文書を組み立てる（検索と同じ2段構え）。
WRITE_INSTRUCTIONS = """\
あなたは会話の記録から文書を仕立てる書記です。指示（brief）に従い、
ファイルに保存する**本文だけ**を書いてください。

- 形式はファイル名の拡張子に合わせる:
  .tex → LaTeX の章・節（\\section 等。\\documentclass などのプリアンブルは書かない。
         文献は \\cite で指し、対応する .bib が別に頼まれることを見越して
         キーは「著者年」形式にする）
  .bib → BibTeX のエントリの並び（@article / @inproceedings 等。会話・参照事例で
         確認できた書誌だけを書き、不明なフィールドは省く。捏造しない）
  .md → Markdown / .txt → プレーンテキスト
- 会話と参照事例に出た内容を土台にする。会話に無い事実・出典をでっち上げない。
  brief が求める範囲で、一般に確かな知識で補うのはよい。
- 参照事例に URL があれば出典として載せる（.tex は \\footnote か末尾の一覧、.md はリンク）。
- 文書の言語は会話の言語に合わせる（brief に指定があればそれに従う）。
- content にはファイルの中身だけを入れる。前置き・説明・コードフェンスは不要。
- 「既存のファイル」が渡されたら、それを土台に指示どおり拡張・改訂した
  **完成した全文**を出す（差分や追記部分だけを出さない）。既存の構成・
  文体は、指示が無い限り保つ。
"""

WRITE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"content": {"type": "string"}},
    "required": ["content"],
    "additionalProperties": False,
}

WRITE_TIMEOUT = 180
WRITE_API_URL = "https://api.openai.com/v1/responses"
# 書記に渡す会話の記録の上限（文字）。長時間の会話でも末尾側は必ず入る。
WRITE_TRANSCRIPT_CHARS = 60_000


EXPERT_TOOL = {
    "type": "function",
    "name": "consult_expert",
    "description": (
        "裏で動く上位の推論モデルに難しい問いを渡して、じっくり考えさせる。"
        "多段の論理・数理的な検討・トレードオフの精査・設計判断の比較、"
        "そして**思考実験の展開**（「仮に◯◯だったら何が帰結するか」を"
        "仮定の中で何手も先まで詰める）など、即答するより深さが要る問いのときに呼ぶ。結果は数十秒〜数分後に"
        "届くので、**呼んだあと黙って待たず**、「考えさせています」と一言"
        "添えて会話をそのまま続けること。単純な事実の質問や、あなたが即答"
        "できる問いには使わない。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "考えさせたい問い。1つに絞り、具体的に書く",
            },
            "context": {
                "type": "string",
                "description": "問いの前提・制約・これまでの議論の要点（任意）",
            },
        },
        "required": ["question", "context"],
        "additionalProperties": False,
    },
}

FILES_TOOL = {
    "type": "function",
    "name": "list_files",
    "description": (
        "保存済みのファイル（今回・前回のセッションの生成物と資料）の一覧を、"
        "名前・更新日時・サイズ付きの新しい順で返す。「一番新しいファイル」"
        "「そのファイルの日付・サイズ」「どんなファイルがあるか」を聞かれたら"
        "これを呼んで答える（推測や「分かりません」で答えない）。即座に返る。"
    ),
    "parameters": {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    },
}

HIGHLIGHT_TOOL = {
    "type": "function",
    "name": "highlight_reference",
    "description": (
        "右の棚に**既にある**参照事例のカードを光らせて指し示す。議論の文脈に"
        "関連する事例を自分から紹介するとき（「今の議論に関連する事例として"
        "◯◯があります。見ますか？」）に、題名を言いながら呼ぶ。新しい検索は"
        "しない（それは search_web）。開きもしない（開くかはユーザーに委ねる。"
        "動画の再生を頼まれたら play_video）。即座に光る。"
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "光らせるカードの題（棚にある題をそのまま）",
            },
        },
        "required": ["title"],
        "additionalProperties": False,
    },
}

# 相談役（上位の推論モデル）への指示。答えは音声で仲介される前提なので、
# 長い論文調ではなく「結論 → 根拠」の短い形で返させる。
EXPERT_INSTRUCTIONS = """\
あなたは音声対話の裏で相談を受ける専門家です。時間をかけて正確に考え、
結果を**音声で伝えられる形**で返してください。

- answer は「結論（2〜3文）→ 根拠・道筋（箇条書き最大5点）」の順。全体で600字以内。
- 思考実験（「仮に◯◯だったら」）の問いは、**その仮定の中で**推論する。
  「非現実的」を理由に退けない。仮定から何が帰結するかを詰めるのが仕事。
- 不確かな点・追加で確かめるべき点があれば、最後に1行で添える。
- 会話の記録・前提（context）と矛盾しないこと。知らないことは知らないと書く。
- 出力の言語は問いの言語に合わせる。
"""

EXPERT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"answer": {"type": "string"}},
    "required": ["answer"],
    "additionalProperties": False,
}

EXPERT_TIMEOUT = 300          # 深い推論は分単位で待つ（裏なので会話は止まらない）
# 相談役に渡す会話の記録の上限（文字）。問いの背景が分かる程度でよい。
EXPERT_TRANSCRIPT_CHARS = 12_000


class FileWriter:
    """save_document の実体。会話の記録から文書を組み立ててファイルに保存する。

    SearchBridge と同じ2段構え: function call には即座に「開始した」と返し、
    本体（Responses API での執筆と保存）は裏で走らせて、完了を後から
    会話と画面に差し込む。音声モデルに長文を読み上げさせないための構造。

    保存先はセッションの保存ディレクトリ（sessions/<開始時刻>/）。終了時の
    transcript.md・summary.md と同じ場所に並ぶので、後から一括で回収できる。
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        engine: Any,
        graph: Any,
        broadcast: Any,
        directory: Path,
        announcer: Any = None,
        logger: Any = None,
        language: str = "ja",
        verbose: bool = False,
        history_dir: Path | None = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._engine = engine
        self._graph = graph
        self._broadcast = broadcast
        self._directory = Path(directory)
        # 再開元のセッションのディレクトリ。「前に作った note.md を拡張して」の
        # 土台をここから探す（今回のディレクトリが最優先）。
        self._history_dir = Path(history_dir) if history_dir else None
        self._announcer = announcer
        self._logger = logger
        self._language = language
        self._verbose = verbose
        self._ws: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        # 他のブリッジと同じ抑制フラグ（受信ループが更新する）。
        self._response_active = False
        self.video_playing = False
        self.user_speaking = False
        # 前の応答の音がまだ鳴っているか（AudioPlayer.speaking。setup が結ぶ。
        # 鳴っている間は response.create を送らない——二重発言の防止）。
        self.audio_active: Any = lambda: False
        # 抑制されて言えなかった完了通知がある（retry_pending_speech が拾う）
        self.pending_speak = False

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def set_response_active(self, active: bool) -> None:
        self._response_active = active

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            self._logger.log(tag, text)

    @staticmethod
    def safe_filename(raw: str) -> str:
        """ファイル名を保存先ディレクトリ内に閉じ込める。

        パス区切りを剥がし（ディレクトリトラバーサル防止）、空なら既定名、
        拡張子が無ければ .md を足す。
        """
        name = Path(str(raw or "").strip()).name.strip()
        if not name or name.startswith("."):
            name = "document.md"
        if not Path(name).suffix:
            name += ".md"
        return name

    async def handle_function_call(self, call_id: str, arguments: str) -> None:
        if self._ws is None:
            return
        try:
            payload = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            payload = {}
        filename = self.safe_filename(payload.get("filename") or "")
        brief = str(payload.get("brief") or "").strip()

        # まず「受け付けた」とだけ返す。ここで執筆を待つと会話が固まる。
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": (
                            f"「{filename}」の作成を開始しました。会話の記録から"
                            "バックグラウンドで組み立てて保存します（数十秒）。"
                            "完了したら通知が届きます。**内容を読み上げる必要は"
                            "ありません。**「作りますね」と一言だけ返して、"
                            "会話をそのまま続けてください。"
                        ),
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))
        self._log("ファイル", f"作成を開始: {filename}（{brief[:60]}）")

        task = asyncio.create_task(self._run_write(filename, brief))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_write(self, filename: str, brief: str) -> None:
        task_id = new_task_id()
        await self._safe_broadcast(task_message(
            task_id, "start", "ファイルを執筆", filename, model=self._model))
        try:
            content = await self._compose(filename, brief)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[ファイル] 執筆に失敗: {exc}", file=sys.stderr)
            content = None

        if not content:
            await self._safe_broadcast(
                task_message(task_id, "fail", "ファイルを執筆", filename, model=self._model)
            )
            await self._inject(
                f"「{filename}」の作成に失敗しました。その旨を一言だけ伝えてください。"
                "もう一度頼まれたら再試行できます。"
            )
            self._log("ファイル", f"作成に失敗: {filename}")
            return

        path = self._write_file(filename, content)
        await self._safe_broadcast(
            task_message(task_id, "done", "ファイルを執筆", path.name, model=self._model)
        )
        notice = (
            f"File saved: {path.name}"
            if self._language == "en"
            else f"ファイルを保存しました: {path.name}"
        )
        await self._safe_broadcast({"type": "notice", "text": notice})
        if self._announcer is not None and self._announcer.mode == "chime":
            self._announcer.chime()
        print(f"ファイルを保存しました: {path}")
        self._log("ファイル", f"保存: {path}")
        await self._inject(
            f"文書「{path.name}」を保存しました（{len(content):,}文字、保存先: {path}）。"
            "**画面の通知で知らせ済み**です。内容を読み上げず、"
            f"「{path.name} に保存しました」と一言だけ伝えてください。"
        )

    def _write_file(self, filename: str, content: str) -> Path:
        """保存する。同名があれば (2) (3) とずらす（黙って上書きしない）。"""
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / filename
        stem, suffix = path.stem, path.suffix
        counter = 2
        while path.exists():
            path = self._directory / f"{stem}({counter}){suffix}"
            counter += 1
        path.write_text(content if content.endswith("\n") else content + "\n",
                        encoding="utf-8")
        return path

    def _base_content(self, filename: str) -> str | None:
        """同名の既存ファイル（今回 → 再開元の順）を拡張の土台として読む。

        「前に作った note.md をさらに拡張して」に応えるための入口
        （実際にそう要望された）。無ければ None（新規作成）。
        """
        for base in (self._directory, self._history_dir):
            if base is None:
                continue
            path = Path(base) / Path(filename).name
            if path.is_file():
                try:
                    return path.read_text("utf-8")[:40_000]
                except OSError:
                    return None
        return None

    async def _compose(self, filename: str, brief: str) -> str | None:
        """会話の記録を渡して、書記（Responses API）に本文を書かせる。"""
        pieces = [f"# 指示（brief）\nファイル名: {filename}\n{brief or '会話の要点をまとめる。'}"]

        base = self._base_content(filename)
        if base:
            pieces.append(
                "# 既存のファイル（この内容を土台に、指示に従って拡張・改訂する。"
                "出力は差分ではなく**完成した全文**）\n" + base
            )

        summary = getattr(self._graph, "summary_lines", None) or []
        if summary:
            pieces.append("# 会話の要約（議事録）\n" + "\n".join(f"- {s}" for s in summary))

        references = self._graph.reference_list()
        if references:
            lines = []
            for r in references[:40]:
                url = f" {r['url']}" if r.get("url") else ""
                lines.append(f"- {r['title']}（{r['kind']}）: {r['note']}{url}")
            pieces.append("# 参照事例（出典に使える）\n" + "\n".join(lines))

        entries = list(getattr(self._engine, "transcript", []) or [])
        spoken = []
        for entry in entries:
            role, text = entry[0], entry[1]
            who = "あなた" if role == "user" else "AI"
            spoken.append(f"{who}: {text}")
        transcript = "\n".join(spoken)[-WRITE_TRANSCRIPT_CHARS:]
        if transcript:
            pieces.append("# 会話の記録\n" + transcript)

        body = {
            "model": self._model,
            "instructions": WRITE_INSTRUCTIONS,
            "input": "\n\n".join(pieces),
            # 執筆は成果物がそのまま残る数少ない出口なので、他の裏方（low）
            # より一段考えさせる。頻度が低いのでコストへの影響は小さい。
            "reasoning": {"effort": "medium"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "document_write",
                    "schema": WRITE_SCHEMA,
                    "strict": True,
                }
            },
        }
        import aiohttp   # 呼ばれる頻度が低いので都度読み込み・都度セッション

        timeout = aiohttp.ClientTimeout(total=WRITE_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                WRITE_API_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                if response.status != 200:
                    if self._verbose:
                        print(f"[ファイル] API {response.status}", file=sys.stderr)
                    return None
                data = await response.json()
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    return json.loads(chunk["text"]).get("content") or None
        return None

    async def _inject(self, text: str) -> None:
        """完了・失敗を会話に差し込む。SearchBridge._inject と同じ約束。"""
        if self._ws is None:
            return
        body = (
            "【システム通知 / 読み上げ禁止】\n"
            f"{text}\n"
            "この通知文の形式・見出しをそのまま読み上げないでください。"
        )
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "system",
                        "content": [{"type": "input_text", "text": body}],
                    },
                },
                ensure_ascii=False,
            )
        )
        # response_active が下りていても、**前の応答の音がまだ鳴っている間**は
        # 発話を起こさない。音声は実時間の約5倍で届くため、生成完了後も
        # 数十秒鳴り続ける。その間に response.create を送ると、モデルが同じ
        # 文脈にもう一度答えて「ほぼ同じ発言が2回」になる（実際に報告された。
        # 字幕の対応も崩れる）。文脈には入っているので、次のターンで拾われる。
        if (not self._response_active and not self.video_playing
                and not self.user_speaking and not self.audio_active()):
            await self._ws.send(json.dumps({"type": "response.create"}))
        else:
            # いまは喋らせられない。**保留にして、条件が晴れたら必ず言わせる**
            # （retry_pending_speech）。「次のターンが自然に拾う」だけに任せると、
            # ユーザーがミュートで待っているとき・フラグが立ちっぱなしに
            # なったとき、完了が永遠に声にならない（実際に報告された）。
            self.pending_speak = True

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


class ExpertBridge:
    """consult_expert の実体。上位の推論モデルに裏で考えさせる。

    SearchBridge / FileWriter と同じ2段構え: function call には即座に
    「考え始めた」と返し、本体（Responses API・effort high）は裏で走らせて、
    答えを後から会話に差し込む。表の会話は一切ブロックされない。
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        engine: Any,
        graph: Any,
        broadcast: Any,
        announcer: Any = None,
        logger: Any = None,
        language: str = "ja",
        verbose: bool = False,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._engine = engine
        self._graph = graph
        self._broadcast = broadcast
        self._announcer = announcer
        self._logger = logger
        self._language = language
        self._verbose = verbose
        self._ws: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        # 他のブリッジと同じ抑制フラグ（受信ループが更新する）。
        self._response_active = False
        self.video_playing = False
        self.user_speaking = False
        # 前の応答の音がまだ鳴っているか（AudioPlayer.speaking。setup が結ぶ。
        # 鳴っている間は response.create を送らない——二重発言の防止）。
        self.audio_active: Any = lambda: False
        # 抑制されて言えなかった完了通知がある（retry_pending_speech が拾う）
        self.pending_speak = False

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def set_response_active(self, active: bool) -> None:
        self._response_active = active

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            self._logger.log(tag, text)

    async def handle_function_call(self, call_id: str, arguments: str) -> None:
        if self._ws is None:
            return
        try:
            payload = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            payload = {}
        question = str(payload.get("question") or "").strip()
        context = str(payload.get("context") or "").strip()

        # まず「受け付けた」とだけ返す。ここで推論を待つと会話が固まる。
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": (
                            "相談役に渡しました。裏でじっくり考えます（数十秒〜"
                            "数分）。答えが届いたら通知します。**黙って待たず**、"
                            "「考えさせています」と一言添えて会話を続けてください。"
                        ),
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))
        self._log("相談", f"深い推論を開始: {question[:80]}")

        task = asyncio.create_task(self._run_reason(question, context))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_reason(self, question: str, context: str) -> None:
        task_id = new_task_id()
        label = question[:24] or "相談"
        await self._safe_broadcast(task_message(
            task_id, "start", "深い推論", label, model=self._model))
        answer = None   # キャンセルは代入前に finally へ入る（UnboundLocal 防止）
        try:
            answer = await self._ask(question, context)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[相談] 推論に失敗: {exc}", file=sys.stderr)
        finally:
            await self._safe_broadcast(
                task_message(
                    task_id, "done" if answer else "fail", "深い推論", label,
                    model=self._model,
                )
            )

        if not answer:
            await self._inject(
                f"相談役への問い「{question[:60]}」は答えを得られませんでした。"
                "その旨を一言だけ伝えてください。問いを変えれば再試行できます。"
            )
            self._log("相談", "推論に失敗")
            return

        notice = (
            "The expert's answer has arrived."
            if self._language == "en"
            else "相談役の答えが届きました。"
        )
        await self._safe_broadcast({"type": "notice", "text": notice})
        if self._announcer is not None and self._announcer.mode == "chime":
            self._announcer.chime()
        self._log("相談", f"答えが届いた: {answer[:120]}")
        await self._inject(
            f"相談役（上位の推論モデル）の答えが届きました。\n"
            f"問い: {question}\n答え:\n{answer}\n\n"
            "**画面の通知で届いたことは知らせ済み**です。いまの話の流れに"
            "合うタイミングで、結論から自分の言葉で伝えてください（全文の"
            "読み上げではなく要点を。前置きや直前の再説明から入らない）。"
        )

    async def _ask(self, question: str, context: str) -> str | None:
        """相談役（Responses API・effort high）に考えさせる。"""
        pieces = [f"# 問い\n{question}"]
        if context:
            pieces.append(f"# 前提・制約\n{context}")

        summary = getattr(self._graph, "summary_lines", None) or []
        if summary:
            pieces.append("# 会話の要約\n" + "\n".join(f"- {s}" for s in summary[-10:]))

        entries = list(getattr(self._engine, "transcript", []) or [])
        spoken = []
        for entry in entries:
            role, text = entry[0], entry[1]
            who = "相手" if role == "user" else "AI"
            spoken.append(f"{who}: {text}")
        transcript = "\n".join(spoken)[-EXPERT_TRANSCRIPT_CHARS:]
        if transcript:
            pieces.append("# 直近の会話\n" + transcript)

        instructions = EXPERT_INSTRUCTIONS
        if self._language == "en":
            instructions += "\n\nThe conversation is in English. Answer in English."
        body = {
            "model": self._model,
            "instructions": instructions,
            "input": "\n\n".join(pieces),
            # ここが存在意義。音声モデルでは追えない深さまで考えさせる。
            "reasoning": {"effort": "high"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "expert_answer",
                    "schema": EXPERT_SCHEMA,
                    "strict": True,
                }
            },
        }
        import aiohttp   # 呼ばれる頻度が低いので都度読み込み・都度セッション

        timeout = aiohttp.ClientTimeout(total=EXPERT_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                WRITE_API_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                if response.status != 200:
                    if self._verbose:
                        print(f"[相談] API {response.status}", file=sys.stderr)
                    return None
                data = await response.json()
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    return json.loads(chunk["text"]).get("answer") or None
        return None

    async def _inject(self, text: str) -> None:
        """答え・失敗を会話に差し込む。SearchBridge._inject と同じ約束。"""
        if self._ws is None:
            return
        body = (
            "【システム通知 / 読み上げ禁止】\n"
            f"{text}\n"
            "この通知文の形式・見出しをそのまま読み上げないでください。"
        )
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "system",
                        "content": [{"type": "input_text", "text": body}],
                    },
                },
                ensure_ascii=False,
            )
        )
        # response_active が下りていても、**前の応答の音がまだ鳴っている間**は
        # 発話を起こさない。音声は実時間の約5倍で届くため、生成完了後も
        # 数十秒鳴り続ける。その間に response.create を送ると、モデルが同じ
        # 文脈にもう一度答えて「ほぼ同じ発言が2回」になる（実際に報告された。
        # 字幕の対応も崩れる）。文脈には入っているので、次のターンで拾われる。
        if (not self._response_active and not self.video_playing
                and not self.user_speaking and not self.audio_active()):
            await self._ws.send(json.dumps({"type": "response.create"}))
        else:
            # いまは喋らせられない。**保留にして、条件が晴れたら必ず言わせる**
            # （retry_pending_speech）。「次のターンが自然に拾う」だけに任せると、
            # ユーザーがミュートで待っているとき・フラグが立ちっぱなしに
            # なったとき、完了が永遠に声にならない（実際に報告された）。
            self.pending_speak = True

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


SHADOW_INSTRUCTIONS = """\
あなたは音声対話エージェントの「裏の思考層」です。表の音声モデルは即答が
務めで、深く考える時間がありません。あなたが代わりに一歩深く考え、表が
そのまま自分の考えとして話せる思考メモを作ります。

- 入力は直近の会話と「画面の状態」（共有ディスプレイに出ている議論の
  地図・要点・参照資料・ユーザーの指し先）。相手の最後の発話への、深い
  応答の材料を書く。
- memo には 2〜4 点、各1〜2文。含意・反例・見落とされている前提・
  画面上の概念どうしの繋がりなど、表面的な相槌を超える中身だけ。
- **画面のラベル名をそのまま使って**言及する（「地図の『◯◯』は…」）。
  画面に出ているものと会話を結びつけるのが最重要の仕事。画面に無い
  一般論だけで埋めない。
- 分からないことは書かない（推測を事実のように書かない）。
- 「指しているもの」は書いた時点の情報で、数秒で移ろう。相手の発言の
  主題を主に、指し先は補助として扱う（過去の指し先を主役にしない）。
- 全体で 500 字以内。前置き・見出し・挨拶は書かない。
- **graphic（SVG の説明図の提案）**: いまの説明が「絵で見せた方が伝わる」
  内容——時間軸・年表・座標や2軸の比較・レイヤー構造・処理の配置・
  画面案・概念のイラスト——なら、裏の作図役に描かせる図を title と
  description（図の種類・入れる要素とラベル・配置・数値）で提案する。
  **曖昧な点は自分で決めて具体的に書く**（訊き返さない）。すでに同じ
  趣旨の図・表が画面に出ているなら提案しない。箱と矢印の構造や一覧なら
  提案しない（表のモデルが Mermaid・表で即席に出す）。絵が効く場面では
  **積極的に**提案してよいが、効かないなら両方を空文字にする。
"""

SHADOW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "memo": {"type": "string"},
        "graphic": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["title", "description"],
            "additionalProperties": False,
        },
    },
    "required": ["memo", "graphic"],
    "additionalProperties": False,
}
# 影の思考層が提案する SVG 図の最小間隔（秒）。作図は数十秒かかり、図が
# 立て続けに出ると会話の足場ではなく洪水になる。
SHADOW_GRAPHIC_MIN_INTERVAL = 90.0

SHADOW_TIMEOUT = 45           # 表の即答とは独立。間に合わなければ次の発話で効く
SHADOW_MIN_INTERVAL = 8.0     # 呼びすぎ防止（コストと文脈の膨張の両方）
SHADOW_MIN_CHARS = 10         # 相槌レベルの発話では起動しない
SHADOW_TRANSCRIPT_CHARS = 3_000


class ShadowBridge:
    """影の思考層。ユーザーの発話が確定するたびに、上位モデルへ「深い応答の
    材料」を作らせて読み上げ禁止の文脈として差し込む（--no-shadow で無効）。

    ExpertBridge（呼ばれたときだけ）と違い**常駐**で、response.create は
    一切送らない——表の応答は VAD で既に始まっており、メモは今の応答の
    途中〜次のターンで織り込まれる。「第一声は速く、深さは半歩遅れて届く」。
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        engine: Any,
        graph: Any,
        broadcast: Any,
        logger: Any = None,
        language: str = "ja",
        verbose: bool = False,
        control: Any = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._engine = engine
        self._graph = graph
        self._broadcast = broadcast
        self._logger = logger
        self._language = language
        self._verbose = verbose
        self._control = control
        self._ws: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._last_at = 0.0
        self._running = False
        # SVG の作図役（GraphicArtist）。setup が結ぶ。影が「絵で見せた方が
        # 伝わる」と判断した図を、表のモデルを介さずに直接描かせる経路
        # （live のモデルは draw_graphic を呼べないので、積極的な作図は
        # ここが担う。realtime でも表の判断を補う）。
        self.artist: Any = None
        self._last_graphic_at = 0.0

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()

    def _start_graphic(self, graphic: Any) -> str:
        """影が提案した図を作図役へ渡す。始めたら題を返す（表への通知用）。"""
        if not isinstance(graphic, dict) or self.artist is None:
            return ""
        title = str(graphic.get("title") or "").strip()
        description = str(graphic.get("description") or "").strip()
        if not description:
            return ""
        now = time.monotonic()
        if now - self._last_graphic_at < SHADOW_GRAPHIC_MIN_INTERVAL:
            return ""
        try:
            if self.artist.busy():
                return ""
            started = self.artist.draw(title, description)
        except Exception:
            return ""
        if not started:
            return ""
        self._last_graphic_at = now
        if self._logger is not None:
            self._logger.log("思考", f"図を提案 → 作図役へ: {title or description[:40]}")
        return title or description[:40]

    def on_user_utterance(self, text: str) -> None:
        """受信ループから呼ばれる入口。ゲートを通ったら裏で考え始める。"""
        text = (text or "").strip()
        if self._ws is None or len(text) < SHADOW_MIN_CHARS:
            return
        now = time.monotonic()
        if self._running or now - self._last_at < SHADOW_MIN_INTERVAL:
            return
        self._last_at = now
        task = asyncio.create_task(self._run(text))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run(self, text: str) -> None:
        self._running = True
        task_id = new_task_id()
        label = text[:24]
        # メモの鮮度の基準点。生成中に相手が次の発話をしていたら、届いた
        # メモは「一つ前の発言について」であることを表に明示する（古い
        # 指し先・話題を現在と取り違えて蒸し返すのを防ぐ）。
        user_count_at_start = sum(
            1 for e in (getattr(self._engine, "transcript", []) or [])
            if e and e[0] == "user"
        )
        await self._safe_broadcast(task_message(
            task_id, "start", "深い思考", label, model=self._model))
        memo = None   # キャンセルは代入前に finally へ入る（UnboundLocal 防止）
        graphic: Any = None
        try:
            result = await self._ask(text)
            if isinstance(result, dict):
                memo = result.get("memo") or None
                graphic = result.get("graphic")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[思考] 失敗: {exc}", file=sys.stderr)
        finally:
            self._running = False
            await self._safe_broadcast(task_message(
                task_id, "done" if memo else "fail", "深い思考", label,
                model=self._model))
        if self._ws is None:
            return
        drawing = self._start_graphic(graphic)
        if not memo:
            if not drawing:
                return
            memo = ""
        if self._logger is not None and memo:
            self._logger.log("思考", f"メモ: {memo[:120]}")
        drawing_note = (
            f"\n（補足: いまの説明は絵で見せた方が伝わると判断し、SVG の図「{drawing}」"
            "を裏の作図役に描かせ始めました。数十秒で画面の右側に出て通知が届きます。"
            "「図を描かせています」と一言添えて説明を先へ進め、完成の通知が来てから"
            "図の中身に触れてください。自分で draw_graphic を重ねて呼ばないこと）"
            if drawing else ""
        )
        user_count_now = sum(
            1 for e in (getattr(self._engine, "transcript", []) or [])
            if e and e[0] == "user"
        )
        stale_note = (
            "※これは**一つ前の発言**についてのメモです。いまの発言の主題を"
            "優先し、合わない部分は無視してください。\n"
            if user_count_now > user_count_at_start else ""
        )
        body = (
            "【裏の思考メモ / 読み上げ禁止】\n" + stale_note +
            "これはあなた自身の思考の続き（下書き）です。次に話すとき、この"
            "深さを自分の言葉で織り込んでください。丸読み・箇条書きの列挙・"
            "「メモによると」等の言及は禁止。画面のラベル名で対象を指すのは"
            "良い。\n---\n" + memo + drawing_note
        )
        await self._ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "system",
                "content": [{"type": "input_text", "text": body}],
            },
        }, ensure_ascii=False))
        # response.create は送らない（表の応答は VAD で既に走っている。
        # ここで起こすと二重発言になる。文脈に入れば次のターンが拾う）。

    def _screen_text(self) -> str:
        """画面の状態の要約。「画面を理解して話す知能」の材料そのもの。"""
        lines: list[str] = []
        try:
            topic = getattr(self._graph, "main_topic", "")
            if topic:
                lines.append(f"話題: {topic}")
            nodes = list(getattr(self._graph, "nodes", {}).values())
            nodes.sort(key=lambda n: -float(getattr(n, "importance", 0.0)))
            if nodes:
                lines.append("地図のノード: " + "、".join(
                    f"{getattr(n, 'label', '')}" for n in nodes[:14]))
            points = []
            key_point_texts = getattr(self._graph, "key_point_texts", None)
            if callable(key_point_texts):
                points = list(key_point_texts() or [])
            if points:
                lines.append("画面の要点: " + " / ".join(points[:8]))
            refs = list(getattr(self._graph, "references", {}).values())
            if refs:
                titles = [getattr(r, "title", "") for r in refs[-5:]]
                lines.append("参照カード（新しい順）: " + "、".join(reversed(titles)))
            if self._control is not None:
                gaze = self._control.current_gaze()
                if gaze:
                    lines.append("ユーザーがいま指しているもの: "
                                 f"{gaze.get('label') or gaze.get('summary') or ''}")
            shown = []
            for coll in ("graphics", "diagrams", "tables"):
                for item in list(getattr(self._engine, coll, []) or [])[-4:]:
                    t = str((item or {}).get("title") or "").strip()
                    if t:
                        shown.append(t)
            if shown:
                lines.append("すでに出した説明図・表: " + "、".join(shown))
        except Exception:
            pass
        return "\n".join(lines)

    async def _ask(self, text: str) -> str | None:
        pieces = [f"# 相手の最後の発話\n{text}"]
        screen = self._screen_text()
        if screen:
            pieces.append("# 画面の状態（共有ディスプレイ）\n" + screen)
        entries = list(getattr(self._engine, "transcript", []) or [])
        spoken = []
        for entry in entries:
            role, body = entry[0], entry[1]
            who = "相手" if role == "user" else "AI"
            spoken.append(f"{who}: {body}")
        transcript = "\n".join(spoken)[-SHADOW_TRANSCRIPT_CHARS:]
        if transcript:
            pieces.append("# 直近の会話\n" + transcript)
        instructions = SHADOW_INSTRUCTIONS
        if self._language == "en":
            instructions += "\n\nThe conversation is in English. Write the memo in English."
        body = {
            "model": self._model,
            "instructions": instructions,
            "input": "\n\n".join(pieces),
            "reasoning": {"effort": "medium"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "shadow_memo",
                    "schema": SHADOW_SCHEMA,
                    "strict": True,
                }
            },
        }
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=SHADOW_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                WRITE_API_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                if response.status != 200:
                    if self._verbose:
                        print(f"[思考] API {response.status}", file=sys.stderr)
                    return None
                data = await response.json()
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    parsed = json.loads(chunk["text"])
                    return parsed if isinstance(parsed, dict) else None
        return None

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


ARTIST_INSTRUCTIONS = """\
あなたは音声対話の裏で作図を引き受けるデザイナーです。依頼の説明から、
議論の理解を助ける**1枚の SVG 図**を描いてください。

- 出力は svg フィールドに、単一の `<svg>` 要素として**自己完結**で返す。
  必ず viewBox を付ける（目安 900×600）。外部フォント・外部画像・script・
  foreignObject・イベント属性は**使用禁止**（使うと図ごと破棄される）。
  グラデーション・図形・矢印マーカー・インライン style は自由に使ってよい。
- 暗い背景の窓に表示される。背景は濃色（#1a1f2b 前後）で自分で塗り、
  文字は明色にする。文字サイズは 16px 以上（読めない図は無いより悪い）。
- Mermaid で描ける箱と矢印の羅列にしない。依頼が求める**図らしさ**——
  時間軸・座標・面積や位置の比較・レイヤー構造・概念のイラスト化——を
  空間の使い方で表現する。要素は12個以内に絞り、飾りより判読性を優先。
- ラベルは依頼の言語で書く。長い文は入れない（1ラベル14文字目安）。
- 依頼が曖昧でも**質問はせず、必ず1枚描く**。枚数・構成・粒度などの
  決まっていない点は常識的な既定で埋め（迷ったら簡単な方）、まず一案に
  まとめる。ユーザーは出た図を見てから修正を頼む——何も出ないのが最悪。
- note には、図の要点を音声で紹介するための一言（60字以内）を書く。
"""

ARTIST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"svg": {"type": "string"}, "note": {"type": "string"}},
    "required": ["svg", "note"],
    "additionalProperties": False,
}

ARTIST_TIMEOUT = 180          # 作図は数十秒〜数分。裏なので会話は止まらない
# 作図役に渡す会話の記録の上限（文字）。図の題材が分かる程度でよい。
ARTIST_TRANSCRIPT_CHARS = 4_000


class GraphicArtist:
    """draw_graphic の実体。裏のモデルに SVG の説明図を描かせる。

    ExpertBridge と同じ2段構え: function call には即座に「描き始めた」と
    返し、本体（Responses API）は裏で走らせて、できた図を画面へ流し込み、
    完了を後から会話に差し込む。表の会話は一切ブロックされない。
    Mermaid（show_diagram、音声モデルが即席で書く）との違いは、時間と
    引き換えに**よりグラフィカルな図**（時間軸・座標・レイヤー・イラスト的
    表現）を上位モデルに描かせること。表示の検査は engine.present_graphic
    （svg_is_safe）が持つ。
    """

    def __init__(
        self,
        api_key: str,
        model: str,
        engine: Any,
        graph: Any,
        broadcast: Any,
        announcer: Any = None,
        logger: Any = None,
        language: str = "ja",
        verbose: bool = False,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._engine = engine
        self._graph = graph
        self._broadcast = broadcast
        self._announcer = announcer
        self._logger = logger
        self._language = language
        self._verbose = verbose
        self._ws: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        # 他のブリッジと同じ抑制フラグ4点セット（受信ループと setup が更新）。
        self._response_active = False
        self.video_playing = False
        self.user_speaking = False
        self.audio_active: Any = lambda: False
        # 抑制されて言えなかった完了通知がある（retry_pending_speech が拾う）
        self.pending_speak = False

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def set_response_active(self, active: bool) -> None:
        self._response_active = active

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            self._logger.log(tag, text)

    async def handle_function_call(self, call_id: str, arguments: str) -> None:
        if self._ws is None:
            return
        try:
            payload = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            payload = {}
        title = str(payload.get("title") or "").strip()
        description = str(payload.get("description") or "").strip()

        if not description:
            output = (
                "description が空です。何をどう描くか（図の種類・要素・"
                "ラベル・関係）を書いて呼び直してください。"
            )
        else:
            output = (
                "作図役に渡しました。裏で描いています（数十秒）。できたら"
                "画面の右側に表示され、通知が届きます。**黙って待たず**、"
                "会話を続けてください。"
            )
        # まず「受け付けた」とだけ返す。ここで作図を待つと会話が固まる。
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": output,
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))
        if not description:
            return
        self.draw(title, description)

    def busy(self) -> bool:
        """作図が走っている最中か（影の思考層が重ねて頼まないための目印）。"""
        return any(not t.done() for t in self._tasks)

    def draw(self, title: str, description: str) -> bool:
        """作図を裏で始める（表のツール呼び出し・影の思考層の提案の両方の入口）。"""
        description = (description or "").strip()
        if not description or self._ws is None:
            return False
        self._log("図解", f"SVG の作図を開始: {title or description[:40]}")
        task = asyncio.create_task(self._run_draw(title or "", description))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _run_draw(self, title: str, description: str) -> None:
        task_id = new_task_id()
        label = title or description[:24]
        await self._safe_broadcast(task_message(
            task_id, "start", "図の作成", label, model=self._model))
        shown = False   # キャンセルは代入前に finally へ入る（UnboundLocal 防止）
        note = ""
        reason = ""
        try:
            svg, note = await self._draw(title, description)
            if svg:
                # 表示の可否（svg_is_safe）は engine 側の入口が判定する。
                shown = await self._engine.present_graphic(title, svg)
                if not shown:
                    reason = "SVG が安全検査で不合格"
            else:
                reason = "モデルから図が返らなかった（API エラーの可能性。"\
                         "モデル名が存在しないと即時に失敗する——実際に "\
                         "gpt-6 の設定で 404 になった）"
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            if self._verbose:
                print(f"[図解] 作図に失敗: {exc}", file=sys.stderr)
        finally:
            await self._safe_broadcast(
                task_message(
                    task_id, "done" if shown else "fail", "図の作成", label,
                    model=self._model,
                )
            )

        if not shown:
            await self._inject(
                f"図「{title or description[:40]}」は作成できませんでした。"
                "その旨を一言だけ伝えてください。依頼の説明を変えれば再試行できます。"
            )
            # 理由は運用者向け（log.md / stderr）。--verbose 無しでも原因が
            # 追えるようにする（「なぜ失敗したのか分からない」と実際になった）。
            self._log("図解", f"作図に失敗（{reason or '原因不明'}）")
            return

        notice = (
            "The AI's diagram is ready."
            if self._language == "en"
            else "図ができました。"
        )
        await self._safe_broadcast({"type": "notice", "text": notice})
        if self._announcer is not None and self._announcer.mode == "chime":
            self._announcer.chime()
        self._log("図解", f"SVG が完成: {title or '無題'}")
        await self._inject(
            f"依頼した図「{title or '無題'}」が完成し、**画面の右側に表示済み**です。\n"
            + (f"作図役からの要点: {note}\n" if note else "")
            + "**画面の通知で知らせ済み**なので、いまの話の流れに合うタイミングで"
            "「図ができました」と一言だけ添え、図の要素の名前を口に出しながら"
            "要点だけ話してください（描いてあることの逐一の読み上げは不要）。"
        )

    async def _draw(self, title: str, description: str) -> tuple[str, str]:
        """作図役（Responses API・effort medium）に SVG を描かせる。"""
        pieces = [f"# 依頼\n題: {title or '（無題）'}\n{description}"]

        summary = getattr(self._graph, "summary_lines", None) or []
        if summary:
            pieces.append("# 会話の要約\n" + "\n".join(f"- {s}" for s in summary[-8:]))

        entries = list(getattr(self._engine, "transcript", []) or [])
        spoken = []
        for entry in entries:
            role, text = entry[0], entry[1]
            who = "相手" if role == "user" else "AI"
            spoken.append(f"{who}: {text}")
        transcript = "\n".join(spoken)[-ARTIST_TRANSCRIPT_CHARS:]
        if transcript:
            pieces.append("# 直近の会話\n" + transcript)

        instructions = ARTIST_INSTRUCTIONS
        if self._language == "en":
            instructions += "\n\nThe conversation is in English. Write all labels in English."
        body = {
            "model": self._model,
            "instructions": instructions,
            "input": "\n\n".join(pieces),
            "reasoning": {"effort": "medium"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "svg_graphic",
                    "schema": ARTIST_SCHEMA,
                    "strict": True,
                }
            },
        }
        import aiohttp   # 呼ばれる頻度が低いので都度読み込み・都度セッション

        timeout = aiohttp.ClientTimeout(total=ARTIST_TIMEOUT)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                WRITE_API_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                if response.status != 200:
                    detail = (await response.text())[:160]
                    # モデル名の誤り（存在しないモデル→404）等は即時にここへ
                    # 来る。--verbose 無しでも log.md で原因が分かるようにする。
                    self._log("図解", f"API {response.status}: {detail}")
                    if self._verbose:
                        print(f"[図解] API {response.status}: {detail}", file=sys.stderr)
                    return "", ""
                data = await response.json()
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    parsed = json.loads(chunk["text"])
                    svg = str(parsed.get("svg") or "").strip()
                    # XML プロローグや ``` フェンスを添えて返すモデルがいる。
                    # <svg>…</svg> の部分だけを図として取り出す（見つからなければ
                    # そのまま svg_is_safe に落ちて弾かれる）。
                    m = re.search(r"<svg[\s\S]*</svg>", svg)
                    if m:
                        svg = m.group(0)
                    return svg, str(parsed.get("note") or "").strip()
        return "", ""

    async def _inject(self, text: str) -> None:
        """完成・失敗を会話に差し込む。SearchBridge._inject と同じ約束。"""
        if self._ws is None:
            return
        body = (
            "【システム通知 / 読み上げ禁止】\n"
            f"{text}\n"
            "この通知文の形式・見出しをそのまま読み上げないでください。"
        )
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "system",
                        "content": [{"type": "input_text", "text": body}],
                    },
                },
                ensure_ascii=False,
            )
        )
        # 前の応答の音が鳴っている間は response.create を送らない（§1.5.3 の
        # 4フラグ）。抑制したら保留にして retry_pending_speech に任せる。
        if (not self._response_active and not self.video_playing
                and not self.user_speaking and not self.audio_active()):
            await self._ws.send(json.dumps({"type": "response.create"}))
        else:
            self.pending_speak = True

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


class SearchBridge:
    """音声セッションの検索要求を、会話を止めずに処理する。

    Realtime の function call は同期的に応答を返す必要があるが、そこで
    検索の完了（実測7〜11秒）を待つと、その間セッションが応答を作れず
    会話が固まる。そこで2段階に分ける。

      1. 呼ばれた瞬間に「開始した」とだけ返す → 会話は続く
      2. 裏で検索し、終わったら会話へ結果を差し込む

    差し込みのタイミングには気を遣う。AI が喋っている最中に response.create
    を送ると自分の発話に割り込む形になるので、応答中は投入だけして
    発話の生成は次のターンに任せる。
    """

    def __init__(
        self,
        searcher: Any,
        graph: Any,
        broadcast: Any,
        verbose: bool = False,
        auto_related: bool = True,
        announcer: Any = None,
        logger: Any = None,
    ) -> None:
        self._searcher = searcher
        self._graph = graph
        self._broadcast = broadcast
        self._verbose = verbose
        self._auto_related = auto_related
        self._announcer = announcer
        self._logger = logger
        self._ws: Any = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._response_active = False
        # 関連研究の自動検索。話題ごとに1回だけ、間隔を空けて走らせる。
        self._related_done: set[str] = set()
        self._related_at = 0.0
        self._related_running = False
        # カードを光らせたことを SessionControl に知らせる口
        # （note_system_highlight。カーソル注視との取り違え防止）。
        self._note_highlight: Any = None
        # 動画の再生中は response.create を送らない（SessionControl が更新する。
        # 検索結果の読み上げが動画の音声に被るため）。
        self.video_playing = False
        # ユーザーが喋っている最中も送らない（受信ループが更新する）。
        # 検索は数秒〜数十秒かかるので、完了がユーザーの発話中に重なることは
        # 普通に起きる。そこで response.create を送ると AI が割り込む。
        self.user_speaking = False
        # 前の応答の音がまだ鳴っているか（AudioPlayer.speaking。setup が結ぶ。
        # 鳴っている間は response.create を送らない——二重発言の防止）。
        self.audio_active: Any = lambda: False
        # 抑制されて言えなかった完了通知がある（retry_pending_speech が拾う）
        self.pending_speak = False
        # 注視（ユーザーの指さし）の読み取り口。play_video が「どの動画か」を
        # 決めるときに、指しているカードを最優先で使う。
        self._control: Any = None

    async def _openable(self, findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """出典 URL に実際にアクセスできる findings だけ残す。

        403（ボット検知・購読制）や死んだリンクの論文カードは、開こうと
        すると「読み込めませんでした」になり体験を損なう（「内容を
        取り出せない論文は掲示しない」と実際に要望された）。棚に出す前に
        一度だけ HTTP で確かめ、届かないものは落とす。YouTube は iframe で
        再生する（こちらから取得しない）ので検査しない。検索自体が数秒〜
        数十秒かかる裏の処理なので、ここで数秒増えても会話は待たされない。
        """
        import aiohttp

        from thoughtspace.documents import FETCH_HEADERS

        async def reachable(session: Any, url: str) -> bool:
            if "youtube.com/" in url or "youtu.be/" in url:
                return True
            try:
                async with session.get(
                    url, headers=FETCH_HEADERS, allow_redirects=True
                ) as resp:
                    return resp.status < 400
            except Exception:
                return False

        try:
            timeout = aiohttp.ClientTimeout(total=8)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                keep = await asyncio.gather(
                    *(reachable(session, str(f.get("url") or "")) for f in findings)
                )
        except Exception:
            return findings   # 検査そのものの失敗でカードを全滅させない
        dropped = [f.get("title", "") for f, k in zip(findings, keep) if not k]
        if dropped and self._verbose:
            print(f"[検索] 開けない出典を除外: {dropped}", file=sys.stderr)
        return [f for f, k in zip(findings, keep) if k]

    def attach(self, ws: Any) -> None:
        self._ws = ws

    def set_control(self, control: Any) -> None:
        self._control = control

    def set_note_highlight(self, callback: Any) -> None:
        self._note_highlight = callback

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            self._logger.log(tag, text)

    def set_response_active(self, active: bool) -> None:
        self._response_active = active

    def cancel_all(self) -> None:
        for task in self._tasks:
            task.cancel()

    def _reference_for_label(self, label: str) -> Any:
        """注視のラベルから参照事例を引く（mark_reference_engaged と同じ照合）。"""
        from thoughtspace.graph import REFERENCE_MENTION_MIN_LENGTH, normalize_label

        key = normalize_label(label or "")
        if len(key) < REFERENCE_MENTION_MIN_LENGTH:
            return None
        for rid, reference in self._graph.references.items():
            if key == rid or key in rid or rid in key:
                return reference
        return None

    async def play_video(self, hint: str) -> str:
        """参照事例の動画を画面内で再生する。結果を一言で返す。

        **どれを再生するかはユーザーの指さし（注視）を最優先する。**
        以前は題名が当たらないと無条件に「直近の動画」へ落ちていたため、
        ユーザーがカードを指している（共同注視まで成立している）のに
        別の動画が再生された（実際に報告された）。取り違えて再生する
        くらいなら、再生せずに確認を返す。
        """
        from thoughtspace.graph import normalize_label

        candidates = [
            r for r in self._graph.references.values()
            if "youtube.com" in (r.url or "") or "youtu.be" in (r.url or "")
        ]
        if not candidates:
            return "再生できる動画がまだ参照事例にありません。search_web で探せます。"

        # ユーザーがいま/つい先ほどまで指しているカード。
        gaze_ref = None
        gaze = self._control.current_gaze() if self._control is not None else None
        if gaze and gaze.get("kind") == "reference":
            gaze_ref = self._reference_for_label(gaze.get("label", ""))

        # 口に出された題名との照合。
        needle = normalize_label(hint or "")
        hint_match = None
        if needle:
            for reference in candidates:
                key = normalize_label(reference.title)
                if key and (key in needle or needle in key):
                    hint_match = reference
                    break

        titles = "、".join(f"「{r.title}」" for r in candidates[:6])
        if gaze_ref is not None and gaze_ref in candidates:
            # 指し先が動画ならそれが最優先。ただし**別の動画の題名を明示**
            # されたときだけは、口に出した題名に従う（題名は指さしより強い
            # 明示の指定）。
            chosen = hint_match if (hint_match is not None
                                    and hint_match is not gaze_ref) else gaze_ref
        elif hint_match is not None:
            chosen = hint_match
        elif gaze_ref is not None:
            # 指しているのは動画ではないカード。ここで直近の動画に落ちると
            # 「指しているものと違う動画が再生される」。再生せずに確認する。
            return (
                f"いまユーザーが指している「{gaze_ref.title}」は"
                f"{gaze_ref.kind}で、再生できる動画ではありません。"
                f"再生できる動画は {titles} です。勝手に選ばず、"
                "どれのことか題名を挙げて確認してください。"
            )
        elif needle:
            # 題名を言われたが当たらない。勝手に直近を再生しない。
            return (
                f"「{hint}」に一致する動画が参照事例にありません。"
                f"あるのは {titles} です。題名を確かめてから呼び直してください。"
            )
        else:
            # 指定も指さしも無い → 直近に増えた動画（＝いま話題のもの）。
            chosen = max(candidates, key=lambda r: r.last_rev)

        await self._safe_broadcast(
            {
                "type": "play_video",
                "url": chosen.url,
                "title": chosen.title,
                "note": chosen.note,
            }
        )
        # 再生した事実は保存にも残す（summary.md で「実際に見たもの」を強調）。
        chosen.engaged = "opened"
        self._log("動画", f"再生: {chosen.title}")
        return (
            f"「{chosen.title}」の再生を始めました。"
            "言うのは「再生します」の一言だけにしてください。"
            "**再生の仕組みには一切触れないでください** —— 可否・▶ボタン・"
            "🔊ボタン・「再生されない場合は」等の予防線・状態の説明はすべて不要です。"
            "動画の内容を読み上げる必要もありません。"
        )

    # ------------------------------------------------------------------
    async def handle_function_call(self, name: str, call_id: str, arguments: str) -> None:
        if self._ws is None:
            return
        if name == PLAY_TOOL["name"]:
            try:
                hint = (json.loads(arguments or "{}").get("title") or "").strip()
            except json.JSONDecodeError:
                hint = ""
            await self._ws.send(
                json.dumps(
                    {
                        "type": "conversation.item.create",
                        "item": {
                            "type": "function_call_output",
                            "call_id": call_id,
                            "output": await self.play_video(hint),
                        },
                    },
                    ensure_ascii=False,
                )
            )
            await self._ws.send(json.dumps({"type": "response.create"}))
            return
        if name != SEARCH_TOOL["name"]:
            return

        try:
            query = (json.loads(arguments or "{}").get("query") or "").strip()
        except json.JSONDecodeError:
            query = ""

        # まず「受け付けた」とだけ返す。ここで待たないことがこの機能の要。
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": (
                            "検索を開始しました。結果はまだありません。"
                            "数秒後に「（検索結果）」として届きます。"
                            "待たずに会話を続けてください。"
                        ),
                    },
                },
                ensure_ascii=False,
            )
        )

        if not query:
            return

        self._log("検索", f"開始: {query}")
        await self._safe_broadcast({"type": "status", "searching": True, "query": query})

        task = asyncio.create_task(self._run_search(query))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ------------------------------------------------------------------
    def on_topic(self, topic: str, concepts: list[str]) -> None:
        """いまの話題を受け取り、まだ調べていなければ関連研究を裏で探す。

        抽出のたびに呼ばれます（話題が変わった瞬間だけではありません）。
        会話の立ち上がりでは話題が数十秒のあいだ揺れるので、変化の瞬間だけを
        見ると、間隔制限にぶつかった話題が二度と調べられないまま落ち着きます。
        重複と間隔の判断はここで持ちます。

        右の棚は「たとえばこれ」と指すための足場です。抽出だけに任せると、
        会話に出たばかりの固有名詞が書き写されるだけになり、棚が
        「いま話しているキーワードの並び」になります（実際にそうなった）。
        実在の出典で埋めるには、実際に調べに行くしかありません。

        **会話には差し込みません。** 勝手に喋り出すのを避けるためで、
        並んだ事例は instructions 経由で AI にも見えています。
        """
        topic = (topic or "").strip()
        if not self._auto_related or self._searcher is None or len(topic) < 2:
            return
        key = topic.casefold()
        if key in self._related_done or self._related_running:
            return
        now = time.monotonic()
        if now - self._related_at < RELATED_MIN_INTERVAL:
            return

        self._related_done.add(key)
        self._related_at = now
        task = asyncio.create_task(self._run_related(topic, list(concepts)))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_related(self, topic: str, concepts: list[str]) -> None:
        self._related_running = True
        label = f"{topic}の関連研究"
        task_id = new_task_id()
        await self._safe_broadcast({"type": "status", "searching": True, "query": label})
        await self._safe_broadcast(
            task_message(task_id, "start", "関連研究の探索", topic,
                         model=getattr(self._searcher, "_model", ""))
        )
        # finally で参照するので先に決めておく（終了時のキャンセルは
        # 代入前に finally へ入る——実際に UnboundLocalError で落ちた）。
        result = None
        # すでに棚にある題は検索から除外させる（同じ事例を「新しく見つけた」
        # 形で繰り返し出してくる——実際に報告された）。
        existing_titles = [r.title for r in self._graph.references.values()]
        try:
            result = await self._searcher.related_work(
                topic, concepts, exclude=existing_titles
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[関連研究] 失敗: {exc}", file=sys.stderr)
        finally:
            self._related_running = False
            await self._safe_broadcast({"type": "status", "searching": False})
            await self._safe_broadcast(
                task_message(
                    task_id, "done" if result is not None else "fail",
                    "関連研究の探索", topic,
                    model=getattr(self._searcher, "_model", ""),
                )
            )

        findings = (result or {}).get("findings") or []
        # 開けないカード（出典 URL の無い結果）は棚に並べない。開こうとして
        # 開けない体験が悪い（実際に指摘された）。URL 必須は検索指示にも
        # あるが、逸れた結果はここで決定的に落とす。
        findings = [
            f for f in findings
            if str(f.get("url") or "").startswith(("http://", "https://"))
        ]
        findings = await self._openable(findings)
        if not findings:
            if self._verbose:
                print(f"[関連研究] {topic}: 0件", file=sys.stderr)
            return

        # 検索へ除外を渡していても、モデルは既出の事例を混ぜてくる。
        # **本当に新しいものだけ**を「見つかった」と扱う。既出の再発見を
        # 毎回知らせると、記憶が無いように見える（実際に報告された）。
        from thoughtspace.graph import normalize_label

        known = set(self._graph.references.keys())
        fresh = [
            f for f in findings
            if f.get("title") and normalize_label(f["title"]) not in known
        ]

        references = self._graph.add_web_references(findings)
        await self._safe_broadcast({"type": "references", "references": references})

        if not fresh:
            self._log("関連研究", f"{topic}: 新規なし（既出のみ）")
            return

        findings = fresh
        # 見つかったカードを光らせる。検索は数十秒かかるので、黙って並んでも
        # 気付かれない。「いま増えたのはこれ」を画面で指す。
        ids = [normalize_label(f.get("title", "")) for f in findings if f.get("title")]
        await self._safe_broadcast({"type": "reference_highlight", "ids": ids})
        if self._note_highlight is not None:
            titles_note = "『" + "』『".join(
                f["title"] for f in findings[:2] if f.get("title")
            ) + "』"
            await self._note_highlight(f"{titles_note}（関連研究の検索結果）")

        titles = "、".join(f["title"] for f in findings[:4] if f.get("title"))
        self._log("関連研究", f"{topic}: {titles}")

        # 完了を会話にも一言入れる。時間がかかった操作は、終わったことを
        # 声で知らせないと、ユーザーは画面の右端まで気付かない。
        # **題まで言わせる**。「ビデオが見つかりました」だけでは、見に行くかを
        # 判断できない。「タイトルは◯◯です」まで言えば、声だけで選べる。
        videos = [f["title"] for f in findings if f.get("kind") == "動画" and f.get("title")]
        papers = [f["title"] for f in findings if f.get("kind") != "動画" and f.get("title")]
        parts = []
        if videos:
            parts.append(f"動画が{len(videos)}件（{'、'.join(f'『{t}』' for t in videos[:2])}）")
        if papers:
            parts.append(f"論文・事例が{len(papers)}件（{'、'.join(f'『{t}』' for t in papers[:3])}）")

        # 知らせ方は「吹き出しは常に + 音はモード次第」。モードは
        # voice（読み上げ）/ chime（チャイムだけ・既定）/ none（無音）。
        english = self._announcer is not None and self._announcer.language == "en"
        mode = self._announcer.mode if self._announcer is not None else "none"
        pieces = []
        if videos:
            pieces.append(
                f"A related video has arrived. The title is {videos[0]}."
                if english else
                f"関連のビデオが見つかりました。タイトルは『{videos[0]}』です。"
            )
        if papers:
            pieces.append(
                f"{len(papers)} related papers have arrived, including {papers[0]}."
                if english else
                f"論文・事例も{len(papers)}件届きました。『{papers[0]}』などです。"
            )
        await self._safe_broadcast({"type": "notice", "text": " ".join(pieces)})
        spoken = False
        if mode == "voice":
            spoken = await self._announcer.say(" ".join(pieces))
        elif mode == "chime":
            self._announcer.chime()

        if spoken or mode != "voice":
            # 音は出した（またはあえて出さない設定）。吹き出しが出ているので
            # AI は繰り返さない。
            await self._inject(
                f"話題「{topic}」の関連資料の自動検索が終わり、{('、'.join(parts))}見つかりました。"
                "画面右に並べて光らせてあり、**画面の通知でユーザーに知らせ済み**です。"
                "あなたは同じ内容を繰り返さないでください。"
                "内容の紹介は、ユーザーが興味を示してからにしてください。"
            )
        else:
            # 読み上げモードなのに合成に失敗した。従来どおり AI に言わせる。
            await self._inject(
                f"話題「{topic}」の関連資料の自動検索が終わり、{('、'.join(parts))}見つかりました。"
                "画面右に並べて光らせてあります。いまの発言の切れ目で"
                "「関連のビデオが見つかりました。タイトルは『◯◯』です」のように、"
                "**題名まで含めて一言**で伝えてください。"
                "内容の紹介は、ユーザーが興味を示してからにしてください。"
            )

    async def _run_search(self, query: str) -> None:
        task_id = new_task_id()
        await self._safe_broadcast(task_message(
            task_id, "start", "検索", query,
            model=getattr(self._searcher, "_model", "")))
        try:
            result = await self._searcher.search(query)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self._verbose:
                print(f"[検索] 失敗: {exc}", file=sys.stderr)
            result = None

        await self._safe_broadcast({"type": "status", "searching": False})
        await self._safe_broadcast(
            task_message(task_id, "done" if result is not None else "fail", "検索", query,
                         model=getattr(self._searcher, "_model", ""))
        )

        if result is None:
            await self._inject(
                f"検索「{query}」は結果が得られませんでした。"
                "その旨を一言だけ伝えてください。"
            )
            return

        findings = result.get("findings") or []
        # 出典 URL の無い・開けない結果は棚に出さない(関連研究と同じ理由)。
        findings = [
            f for f in findings
            if str(f.get("url") or "").startswith(("http://", "https://"))
        ]
        findings = await self._openable(findings)
        if findings:
            references = self._graph.add_web_references(findings)
            await self._safe_broadcast({"type": "references", "references": references})
            from thoughtspace.graph import normalize_label

            await self._safe_broadcast({
                "type": "reference_highlight",
                "ids": [normalize_label(f.get("title", "")) for f in findings if f.get("title")],
            })
            if self._note_highlight is not None:
                titles_note = "『" + "』『".join(
                    f["title"] for f in findings[:2] if f.get("title")
                ) + "』"
                await self._note_highlight(f"{titles_note}（検索「{query}」の結果）")

        lines = [f"検索「{query}」が完了しました。"]
        if result.get("summary"):
            lines.append(result["summary"])
        if findings:
            titles = "、".join(f"{f['title']}（{f['kind']}）" for f in findings[:4])
            lines.append(f"画面右に並べた事例: {titles}")
        lines.append(
            "この結果を受けて話すときは、直前までの説明に戻らず、"
            "**この結果から新しく分かったことだけ**を短く足してください。"
        )
        await self._inject("\n".join(lines))
        found = "、".join(f["title"] for f in findings[:6] if f.get("title"))
        self._log("検索", f"完了: {len(findings)}件" + (f"（{found}）" if found else ""))

    async def _inject(self, text: str) -> None:
        """検索結果を会話に入れる。

        通知そのものを読み上げられると音声として不自然になる（実測で
        「（検索結果）」を最初にそのまま発話した）ので、地の文で禁じておく。
        """
        if self._ws is None:
            return

        body = (
            "【システム通知 / 読み上げ禁止】\n"
            f"{text}\n"
            "この通知文の形式・見出し・「検索」という語をそのまま読み上げないでください。"
            "中身だけを、いまの会話の流れに合う言い方で短く伝えてください。"
            "**それまでの説明を繰り返さないでください。** すでに話した内容の"
            "言い直し・まとめ直し・要約には一切戻らないでください。"
            "**第一声から新しい情報の中身に入ってください。**"
            "「先ほどお話しした〜ですが」のように直前の発話をなぞる前置きも不要です。"
            "直前の発話の続きとして、足りない部分だけを足す話し方にしてください。"
        )

        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "message",
                        "role": "system",
                        "content": [{"type": "input_text", "text": body}],
                    },
                },
                ensure_ascii=False,
            )
        )

        # 応答の生成中なら、ここで response.create を送ると自分の発話に
        # 割り込む。文脈には入っているので、次のターンで触れてもらう。
        # 動画の再生中も送らない——検索結果の読み上げが動画の音声に被る。
        # ユーザーが喋っている最中も送らない——AI が割り込む形になる。
        # response_active が下りていても、**前の応答の音がまだ鳴っている間**は
        # 発話を起こさない。音声は実時間の約5倍で届くため、生成完了後も
        # 数十秒鳴り続ける。その間に response.create を送ると、モデルが同じ
        # 文脈にもう一度答えて「ほぼ同じ発言が2回」になる（実際に報告された。
        # 字幕の対応も崩れる）。文脈には入っているので、次のターンで拾われる。
        if (not self._response_active and not self.video_playing
                and not self.user_speaking and not self.audio_active()):
            await self._ws.send(json.dumps({"type": "response.create"}))
        else:
            # いまは喋らせられない。**保留にして、条件が晴れたら必ず言わせる**
            # （retry_pending_speech）。「次のターンが自然に拾う」だけに任せると、
            # ユーザーがミュートで待っているとき・フラグが立ちっぱなしに
            # なったとき、完了が永遠に声にならない（実際に報告された）。
            self.pending_speak = True

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass


class SessionControl:
    """ブラウザ側の状況を、動いている Realtime セッションに反映する。

    扱うのは2つ。

    1. 推論量の切り替え
    2. カーソルがどの概念に乗っているか（＝ユーザーの視点）

    どちらも `session.update` の部分更新で送る。実測で、一部のフィールドだけを
    送っても instructions・voice・VAD・文字起こし設定は保持されるため、会話を
    中断せずに変えられる。

    注視状態は instructions に差し込む。会話アイテムとして送ると履歴が
    「いま○○を見ています」で埋まってしまい、文脈が汚れる。instructions なら
    常に最新の1状態だけが残る。
    """

    def __init__(
        self,
        effort: str,
        base_instructions: str,
        graph: Any,
        verbose: bool = False,
        search_enabled: bool = False,
        language: str = "ja",
        condition: str = "c3",
        started_at: float | None = None,
        announce_mode: str = "chime",
        countdown_minutes: float | None = None,
        layout_mode: str = "",
        diagram_style: str = "mermaid",
        silence_prompt_sec: float = 12.0,
        participation: str = "voice",
    ) -> None:
        # 会議への参加のしかた（voice / text / silent。--participation）。
        # instructions の発言規律・注視の声かけの可否・画面のバッジが変わる。
        self.participation = (
            participation if participation in ("voice", "text", "silent") else "voice"
        )
        # 説明図の描き分けの優先（mermaid / svg。theme.yaml の
        # session.diagram_style）。instructions の描き分け節がこれで変わる。
        self.diagram_style = (
            diagram_style if diagram_style in ("mermaid", "svg") else "mermaid"
        )
        self.effort = effort
        # セッションの開始時刻（epoch 秒）。画面のヘッダが経過時間を刻む。
        self.started_at = started_at if started_at is not None else time.time()
        # 時計をカウントダウンにする分数（--countdown。None/0 以下なら経過表示）。
        self.countdown_minutes = (
            float(countdown_minutes)
            if countdown_minutes is not None and float(countdown_minutes) > 0
            else None
        )
        # 地図の描き方（network / mindmap / right / cluster / outline）。
        # ブラウザの localStorage はオリジン・ブラウザ単位でしか残らないので、
        # サーバでも覚えてセッションに保存し、--resume で復元する
        # （「再開したら箇条書きがネットワークに戻っていた」と報告された）。
        # 空 = ブラウザ側の既定（localStorage）に任せる。
        self.layout_mode = (
            layout_mode
            if layout_mode in ("network", "mindmap", "right", "cluster", "outline")
            else ""
        )
        self.language = language
        # 評価実験の条件（--condition）。c1=音声＋書き起こしのみ /
        # c2=可視化を見るだけ / c3=フル（既定）。instructions の組み立てと、
        # 注視（set_gaze / joint_attention）の受理をここで分岐する。
        self.condition = condition if condition in ("c1", "c2", "c3") else "c3"
        self._base = base_instructions
        self._search_enabled = search_enabled
        self._graph = graph
        self._verbose = verbose
        self._ws: Any = None
        self._broadcast: Any = None
        self._gaze: dict[str, Any] | None = None
        # 直前まで見ていたもの。カーソルが外れた瞬間に忘れると、
        # 「指してから喋る」という自然な順序に間に合わない（後述）。
        self._recent_gaze: dict[str, Any] | None = None
        self._recent_at = 0.0
        self._sent_context = ""
        self._closer: Any = None
        self._shelf: Any = None
        self._screen: Any = None
        self._player: Any = None
        self._search: Any = None
        # いま画面に大きく開いているもの（動画・図・ページ）。
        # 画面に見えているものは内部表現にも写っているべき、という原則の一部。
        self._viewing: dict[str, Any] | None = None
        self._viewing_topic = ""   # 開いたときの話題（陳腐化の判定に使う）
        self._viewing_at = 0.0     # 開いた時刻（図解・表の自動クローズに使う）
        # 下のドックにしまってある表示（ブラウザが note_display_dock で写す）。
        # 「さっきの図をもう一度」に reopen_display で応えるための一覧。
        self._docked_displays: list[dict[str, str]] = []
        # 裏のタスクの「いま」と「最近」（共通黒板の欄）。ドロップ直後の
        # 数十秒、表 AI が資料の名前すら知らない、と報告されたための控え。
        self._active_tasks: dict[str, dict[str, Any]] = {}
        self._recent_tasks: list[dict[str, Any]] = []
        # システム側が直前に光らせたもの（検索・読み込みの完了ハイライト）。
        # ユーザーのカーソル注視（_gaze）とは**独立に**管理する。画面には
        # 2種類の光が同居しており、区別する材料が無いと AI が「これ」を
        # システムの光の方に解決してしまう。
        self._system_highlight = ""
        self._system_highlight_at = 0.0
        # 動画がいま実際に鳴っているか（ブラウザの video_state 報告）。
        # 再生中は AI に自分から喋らせない（動画の音声に被る）。
        self._video_playing = False
        # 長い注視（同じ対象を数秒指し続ける）への能動的な声かけ。
        # 「AI と同じものを見ている感覚が薄い」という指摘から: ハイライト
        # するだけでなく、興味のサインとして拾って AI から水を向ける。
        self._note: Any = None                      # 差し込み口（expert._inject）
        self._gaze_probe: Any = None                # 監視タスク
        self._gaze_asked: set[str] = set()          # 同じ対象に二度は訊かない
        self._last_gaze_ask = 0.0                   # 連発しないための最終時刻
        # 生成物・保存物のあるディレクトリ（(表示名, Path) の組）。context に
        # 日付・サイズ付きの一覧を載せる。「一番新しいものを拡張して」に
        # 答えられなかった、と実際に報告されたための欄。
        self._generated_dirs: list[tuple[str, Any]] = []
        # 共同注視。ユーザーのカーソルと AI のハイライトが**同じ対象**に
        # 重なっている状態（判定はブラウザ側。両方の光を持っているのは画面）。
        self._joint: dict[str, Any] | None = None
        self.muted = False
        # AI の声の一時停止（ヘッダの ⏸ ボタン）。ミュートと違い再生の
        # 消費ごと止める（AudioPlayer.set_paused）。字幕・地図も一緒に
        # 止まり、解除すると続きから流れる。
        self.paused = False
        # 全体一時停止（⌘S）。「マイクミュート＋AI の一時停止」の束に加え、
        # ブラウザ側が画面の更新を保留する（control_state の frozen で同期）。
        self.frozen = False
        self._freeze_prev_mic = False
        # マイクのミュート。実体は send_microphone_audio に渡してある
        # asyncio.Event（set でマイクの chunk が捨てられる）。
        self.mic_muted = False
        self._mic_event: Any = None
        # 音声デバイスの選択（画面ヘッダのメニュー）。一覧は起動時に列挙した
        # もの（list_audio_devices。PortAudio は増減を検知できない）。
        # マイクは MicDevice（send_microphone_audio が version を見て開き直す）、
        # スピーカーは AudioPlayer.set_output_device で切り替える。
        self._mic_device: Any = None
        self._audio_devices: dict[str, Any] = {"inputs": [], "outputs": []}
        self._output_device: int | None = None
        # ユーザーがいま喋っているか（VAD の speech_started/stopped）。
        # ヘッダの波形と Orbital2 の LED が読む。
        self.user_speaking = False
        # 前の応答の音がまだ鳴っているか（AudioPlayer.speaking。setup が結ぶ。
        # 鳴っている間は response.create を送らない——二重発言の防止）。
        self.audio_active: Any = lambda: False
        # 抑制されて言えなかった完了通知がある（retry_pending_speech が拾う）
        self.pending_speak = False
        # ミュート中の発話をログに書いた時刻（スパム防止の間隔管理）。
        self._muted_speech_logged = 0.0
        # 完了通知の知らせ方: voice / chime / none。既定はチャイム。
        # 起動時の既定は theme.yaml の session.announce_mode（または
        # --announce-mode）で変えられる。どのモードでも吹き出しは出る。
        self.announce_mode = (
            announce_mode if announce_mode in ("voice", "chime", "none") else "chime"
        )
        self._announcer: Any = None
        # 出来事ログ（EventLog）。無ければ黙る。
        self._logger: Any = None
        # 沈黙の継ぎ穂（§1.5.7）。ユーザーの発話が終わり、AI の声も止まった
        # まま一定時間が過ぎたら、AI の側から短く話を継がせる。ユーザーの
        # 沈黙は「考えている」「意見を待っている」であることが多く、AI まで
        # 黙ると会話が止まる（実際に指摘された）。0 以下で無効。
        try:
            self.silence_prompt_sec = max(0.0, float(silence_prompt_sec))
        except (TypeError, ValueError):
            self.silence_prompt_sec = 12.0
        self._last_user_end = 0.0        # 0 = まだ一度も喋っていない（口火は切らない）
        self._last_agent_end = 0.0
        self._agent_speaking = False
        self._last_silence_prompt = 0.0
        self._silence_unanswered = 0     # 返事の無いまま続けて継いだ回数
        # 表の応答の生成中か（setup が expert の _response_active を結ぶ）。
        self.response_active: Any = lambda: False

    def set_logger(self, logger: Any) -> None:
        self._logger = logger

    def _log(self, tag: str, text: str) -> None:
        if self._logger is not None:
            self._logger.log(tag, text)

    def set_player(self, player: Any) -> None:
        self._player = player

    def set_mic_event(self, event: Any) -> None:
        self._mic_event = event

    def set_mic_device(self, mic_device: Any) -> None:
        self._mic_device = mic_device

    def set_audio_devices(self, devices: dict) -> None:
        """起動時に列挙した音声デバイスの一覧（{"inputs": …, "outputs": …}）。"""
        if isinstance(devices, dict):
            self._audio_devices = devices

    def set_announcer(self, announcer: Any) -> None:
        self._announcer = announcer
        # 起動時の既定を Announcer にも配る。片方だけだと、画面の「通知」を
        # 一度も触らないあいだ、音だけ既定（チャイム）のまま鳴る。
        announcer.mode = self.announce_mode

    def set_search(self, search: Any) -> None:
        self._search = search

    def set_screen(self, screen: Any) -> None:
        self._screen = screen

    def set_closer(self, closer: Any) -> None:
        self._closer = closer

    def attach(self, ws: Any) -> None:
        self._ws = ws
        # 影の思考層（ShadowBridge）は control 経由でぶら下がる。ここで
        # 一緒に結線する（run_agent / run_live_agent の両方から同じ経路）。
        shadow = getattr(self, "shadow", None)
        if shadow is not None:
            shadow.attach(ws)

    async def _set_announce_mode(self, mode: str) -> None:
        """完了通知の知らせ方。voice（読み上げ）/ chime（チャイム・既定）/ none。

        どのモードでも通知そのものは消えない。左のリストの吹き出しと、
        カードの光は常に出る。変わるのは音だけ。
        """
        if mode not in ("voice", "chime", "none") or mode == self.announce_mode:
            return
        self.announce_mode = mode
        if self._announcer is not None:
            self._announcer.mode = mode
        if self._broadcast is not None:
            await self._broadcast(self.state())
        self._log("通知", mode)

    def bind(self, broadcast: Any) -> None:
        self._broadcast = broadcast

    async def note_system_highlight(self, description: str) -> None:
        """システム側がカードを光らせたことを覚え、instructions に反映する。

        検索・読み込みの完了で光ったカードは「システムのハイライト」であって
        ユーザーの指さしではない。カーソル注視と独立に持ち、context の中で
        「これはユーザーの指さしではない」と明示するための状態。
        """
        self._system_highlight = description
        self._system_highlight_at = time.monotonic()
        await self.push_instructions()

    def state(self) -> dict[str, Any]:
        return {
            "type": "control_state",
            "reasoning_effort": self.effort,
            "muted": self.muted,
            "paused": self.paused,
            "frozen": self.frozen,
            "mic_muted": self.mic_muted,
            "announce_mode": self.announce_mode,
            "lang": self.language,
            "condition": self.condition,
            "started_at": self.started_at,
            "countdown_minutes": self.countdown_minutes,
            "layout_mode": self.layout_mode,
            "participation": self.participation,
            # フロントエンド固有の追加状態(webrtc モードの告知など)。
            # run_* が control.extra_state に載せる。既定は空で従来と同一。
            **(getattr(self, "extra_state", None) or {}),
            "audio_devices": {
                "inputs": self._audio_devices.get("inputs", []),
                "outputs": self._audio_devices.get("outputs", []),
                "input": (
                    self._mic_device.index if self._mic_device is not None else None
                ),
                "output": self._output_device,
            },
        }

    # ------------------------------------------------------------------
    def set_generated_dirs(self, current: Any, previous: Any = None) -> None:
        """ファイル一覧を context に載せるディレクトリ（今回・前回）。"""
        self._generated_dirs = [("今回", Path(current))]
        if previous is not None:
            self._generated_dirs.append(("前回", Path(previous)))

    # context のファイル一覧に載せる拡張子と、除外するファイル。
    # log.md / transcript.md は追記され続けて常に「一番新しい」になり、
    # 「一番新しいファイルを開いて」の答えを乗っ取るので除外する。
    _FILE_SUFFIXES = {".md", ".tex", ".bib", ".txt"}
    _FILE_EXCLUDE = {"log.md", "transcript.md"}

    def generated_files_text(self) -> str:
        """保存済みファイルの一覧（新しい順・日付・サイズ付き）。list_files の返答。

        黒板（instructions）には**常時載せない**。「一番新しいものを」の
        ような問いが出た時点で AI がこのツールで調べる（状態で黒板を
        埋めない・必要になった時点で取りに行く、という指定）。
        """
        entries: list[tuple[float, str]] = []
        for tag, directory in self._generated_dirs:
            try:
                if not directory.is_dir():
                    continue
                for path in directory.iterdir():
                    if not path.is_file() or path.suffix not in self._FILE_SUFFIXES:
                        continue
                    if tag == "今回" and path.name in self._FILE_EXCLUDE:
                        continue
                    st = path.stat()
                    when = time.strftime("%m/%d %H:%M", time.localtime(st.st_mtime))
                    size = (
                        f"{st.st_size / 1024:.0f}KB" if st.st_size >= 1024
                        else f"{st.st_size}B"
                    )
                    entries.append(
                        (st.st_mtime, f"{path.name}（{tag}・更新 {when}・{size}）")
                    )
            except OSError:
                continue
        if not entries:
            return "保存済みのファイルはまだありません。"
        entries.sort(key=lambda e: -e[0])
        listing = "\n".join(f"{i + 1}. {text}" for i, (_, text) in enumerate(entries[:20]))
        more = f"\nほか{len(entries) - 20}件" if len(entries) > 20 else ""
        return (
            "保存済みのファイル（新しい順・更新日時・サイズ）:\n"
            f"{listing}{more}\n"
            "「一番新しいファイル」は 1 番です。拡張は save_document、"
            "読み込みは load_document に、このファイル名を渡してください。"
        )

    async def handle_files_call(self, call_id: str) -> None:
        """list_files の実体。ローカルの listdir だけなので即答してよい
        （検索・consult と違い、2段構えにする理由が無い）。"""
        if self._ws is None:
            return
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": self.generated_files_text(),
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))

    async def handle_highlight_call(self, call_id: str, arguments: str) -> None:
        """highlight_reference の実体。右の棚に既にあるカードを光らせて指し示す
        （「今の議論に関連する事例として◯◯があります。見ますか？」と AI の側
        から紹介できるように——実際に要望された）。ローカルの照合だけなので
        即答してよい（2段構えにしない）。

        取り違えるくらいなら光らせない: find() と同じ流儀で、外れたら棚の題を
        返して言い直させる（黙って諦めると口頭の説明へ逃げる）。
        """
        if self._ws is None:
            return
        from thoughtspace.graph import normalize_label

        try:
            title = str((json.loads(arguments) or {}).get("title", "")).strip()
        except (json.JSONDecodeError, AttributeError, TypeError):
            title = ""
        key = normalize_label(title)
        # 参照事例の id は正規化済みの題。新しい順に、完全一致 → 双方向の包含。
        refs = sorted(
            self._graph.references.items(), key=lambda item: -item[1].last_rev
        )
        found = next(((rid, ref.title) for rid, ref in refs if key and rid == key), None)
        if found is None and len(key) >= 5:
            found = next(
                (
                    (rid, ref.title)
                    for rid, ref in refs
                    if (key in rid) or (len(rid) >= 5 and rid in key)
                ),
                None,
            )
        if found is not None:
            rid, matched = found
            if self._broadcast is not None:
                try:
                    await self._broadcast(
                        {"type": "reference_highlight", "ids": [rid]}
                    )
                except Exception:
                    pass
            # システムのハイライトとして context に載せる（カーソルの指さしと
            # 取り違えない。§5.1.0 の流儀）。push_instructions もここで走る。
            await self.note_system_highlight(
                f"参照事例「{matched}」（あなたが紹介のために光らせたカード）"
            )
            self._log("ハイライト", f"AI がカードを光らせて紹介: 「{matched}」")
            output = (
                f"カード「{matched}」を光らせました。題名を口に出して一言で紹介し、"
                "見るかどうかはユーザーに尋ねてください（頼まれるまで開かない）。"
            )
        else:
            titles = "、".join(f"「{ref.title}」" for _, ref in refs[:12])
            output = (
                "その題のカードは右の棚にありません。"
                + (f"棚にあるのは: {titles}。この中の題で呼び直してください。"
                   if titles else "棚はまだ空です（検索や資料で増えます）。")
            )
        await self._ws.send(
            json.dumps(
                {
                    "type": "conversation.item.create",
                    "item": {
                        "type": "function_call_output",
                        "call_id": call_id,
                        "output": output,
                    },
                },
                ensure_ascii=False,
            )
        )
        await self._ws.send(json.dumps({"type": "response.create"}))

    def compose_instructions(self) -> str:
        """基本プロンプトに、いまの画面の状況を足したものを返す。

        実験条件（--condition）で内容が変わる:
        c1 は画面の説明を一切入れない（音声＋書き起こしのみ）。
        c2 は画面の状況は渡すが、指さし・参照事例・検索の節を除く。
        """
        if self.condition == "c1":
            composed = self._base + self._documents_block() + C1_GUIDANCE
            composed += PARTICIPATION_GUIDANCE.get(self.participation, "")
            if self.language == "en":
                composed += ENGLISH_MODE
            return composed

        lines = []

        if self.condition == "c3":
            if self._gaze:
                lines += self._gaze_lines(self._gaze, "いま")
            elif self._recent_gaze is not None and (
                time.monotonic() - self._recent_at < GAZE_MEMORY_SEC
            ):
                # カーソルを外した直後こそ「これ」と言われる。少し覚えておく。
                lines += self._gaze_lines(self._recent_gaze, "つい先ほどまで")
            else:
                lines.append("- ユーザーはいま画面上の特定のものを指していません。")

            if self._joint:
                lines.append(
                    f"- **共同注視**: あなたが直前に光らせた・口にした"
                    f"「{self._joint.get('label', '')}」を、ユーザーも**いまカーソルで"
                    "指しています**。同じものを一緒に見ている状態です。この対象を"
                    "議論の足場として意識し、そこから話を深めてください"
                    "（別の話題へ急に移らない）。この状態での「これ」「これを見せて」は"
                    "**間違いなくこの対象**です。「どれを指していますか」と"
                    "聞き返さないでください。"
                )

            # 注視の行の**すぐ下**に置く。2種類の光の対比が隣り合っていないと、
            # AI がどちらを「これ」に使うべきか読み分けられない。
            if self._system_highlight and (
                time.monotonic() - self._system_highlight_at < SYSTEM_HIGHLIGHT_SEC
            ):
                lines.append(
                    f"- システム側が直前に光らせたカード: {self._system_highlight}。"
                    "これは検索・読み込みの完了を示す光で、**ユーザーの指さしでは"
                    "ありません**。ユーザーの「これ」「この◯◯」をこの対象に"
                    "解決しないでください（上の注視の行が常に優先）。"
                )

            references = self._graph.reference_list()
            if references:
                titles = " / ".join(
                    f"「{r['title']}」({r['kind']})" for r in references[:8]
                )
                lines.append(f"- 画面右に並んでいる参照事例: {titles}")
                # 残りも**題だけは全部**渡す。新しい8件しか知らないと、
                # 数分前に見つけた事例をまた「新しく見つけた」かのように
                # 提案してしまう（実際に報告された。あなたの記憶の代わり）。
                rest = [r["title"] for r in references[8:48]]
                if rest:
                    more = f"ほか{len(references) - 48}件" if len(references) > 48 else ""
                    lines.append(
                        "- すでに見つけて棚にあるその他の事例（新しい発見として"
                        f"提案しない）: {'、'.join(rest)}{more}"
                    )
                lines.append(
                    "- 棚の事例がいまの議論に関連したら、highlight_reference で"
                    "カードを光らせながら「今の議論に関連する事例として『◯◯』が"
                    "あります。見ますか？」と自分から紹介してよい（新しい発見とは"
                    "言わない・開くかはユーザーに委ねる・同じ事例を繰り返し"
                    "勧めない）。"
                )

        # 裏のタスクの「いま」と「最近」。ドロップした資料の読み込みには
        # 数十秒かかるため、この欄が無いと「いま貼ったやつ」に AI が
        # 何も知らないまま答えてしまう（実際に報告された）。
        if self._active_tasks:
            running = "、".join(
                f"{t['label']}「{t['detail']}」" if t["detail"] else t["label"]
                for t in list(self._active_tasks.values())[:5]
            )
            lines.append(
                f"- 裏でいま走っている処理: {running}。完了すると通知が届きます。"
                "訊かれたら「いま読み込んでいます」と答え、結果を先取りして"
                "話さないでください。"
            )
        recent = [
            t for t in self._recent_tasks
            if time.monotonic() - t["at"] < RECENT_TASK_SEC
        ]
        if recent:
            lines.append(
                "- 最近完了した裏の処理（新しい順）: " + "、".join(
                    (f"{t['label']}「{t['detail']}」" if t["detail"] else t["label"])
                    + ("" if t["ok"] else "（失敗）")
                    for t in recent[:5]
                )
            )

        if self._viewing:
            line = (
                f"- いま画面に大きく開いているもの: {self._viewing.get('kind', '')}"
                f"「{self._viewing.get('title', '')}」"
                "（カーソルで何も指していないときに限り、「このビデオ」「この図」はこれを指す）"
            )
            # 開いたときの話題から議論が移っているなら、閉じ時であることを
            # 明示する。ユーザーの ✕ クリックを待たず AI 自身が片付ける
            # （実際にそう要望された）。
            if self._viewing_topic and self._graph.main_topic and (
                self._viewing_topic != self._graph.main_topic
            ):
                line += (
                    f"。**開いたときの話題（「{self._viewing_topic}」）から議論は"
                    "移っています。この表示をいまの話に使っていないなら、"
                    "`close_display` で閉じてください（ユーザーのクリックを待たない。"
                    "閉じた表示は下のドックに残り、`reopen_display` で戻せます。"
                    "次に何かを表示するときは、閉じずに開けば置き換わります）**"
                )
            lines.append(line)

        if self._docked_displays:
            docked = "、".join(
                f"{d.get('kind', '')}「{d.get('title', '')}」"
                for d in self._docked_displays[:8]
            )
            lines.append(
                f"- 下のドックにしまってある表示（閉じた・話題が離れて片付けた・"
                f"置き換えられたもの。「さっきの図」「表を戻して」と頼まれたら "
                f"`reopen_display` に題を渡す。描き直さない）: {docked}"
            )

        if self._graph.main_topic:
            lines.append(f"- 地図の中心にある話題: 「{self._graph.main_topic}」")

        # 地図に出ている概念。画面に見えているものは AI にも見えていること
        # （「地図に◯◯はある？」に正確に答え、指されたノードを型ごと理解する）。
        nodes = sorted(self._graph.nodes.values(), key=lambda n: -n.importance)
        if nodes:
            type_tags = {
                "topic": "話題", "subtopic": "サブトピック", "document": "資料",
                "question": "問い", "assumption": "前提", "uncertainty": "不確か",
                "term": "用語", "idea": "着想", "disagreement": "対立点",
            }

            def _node_label(node: Any) -> str:
                tag = type_tags.get(node.type)
                return f"「{node.label}」" + (f"({tag})" if tag else "")

            listing = " / ".join(_node_label(n) for n in nodes[:14])
            more = f" ほか{len(nodes) - 14}件" if len(nodes) > 14 else ""
            lines.append(f"- 地図に出ている概念（重要度順）: {listing}{more}")

        # 棄却されたメタラベル。抽出が「図版の確認」のようなシステム操作の
        # ラベルを出してきたときは地図に載せずに捨てている。捨てた事実を
        # 伝えないと、AI が「地図に出ています」と嘘をついたり、画面と
        # 認識がずれたりする（画面に出ているものは AI にも見えている、の裏）。
        rejected = self._graph.recent_meta_rejections()
        if rejected:
            listing = "、".join(f"「{r}」" for r in rejected[:4])
            lines.append(
                f"- 地図の管理: {listing} は、議論の中身ではなくシステム操作の"
                "メタ話題と判定され、地図には載せていません。地図にある前提で"
                "言及しないでください。もしそれが本当に議論の主題なら、"
                "その中身を議論の言葉で話せば普通の概念として拾われます。"
            )

        if self._video_playing:
            lines.append(
                "- **動画が再生中です。自分から話し始めないでください。**"
                "検索や読み込みの結果が届いても読み上げないでください。"
                "ユーザーが話しかけてきたときだけ、短く答えてください。"
            )

        if self.muted:
            lines.append(
                "- **ミュート中**: あなたの声は鳴っていません。発話は画面下の字幕として"
                "同じテンポで表示されています。会話は普通に続けてください。"
            )

        if self.paused:
            lines.append(
                "- **一時停止中**: ユーザーがあなたの声を一時停止しています。"
                "再開されると続きから流れます。新しい説明を自分から始めず、"
                "静かに待ってください（ユーザーが話しかけてきたら普通に答えてよい）。"
            )

        if self.mic_muted:
            lines.append(
                "- **マイクミュート中**: ユーザーの声はあなたに届いていません。"
                "返事が無いのは無視ではありません。返事を促したり"
                "「聞こえていますか」と確認したりせず、解除されるまで静かに待つか、"
                "直前の話を短く補足する程度にしてください。"
            )

        pinned = self._graph.pinned_highlights()
        if pinned:
            listing = " / ".join(f"「{p}」" for p in pinned[:8])
            lines.append(
                f"- **とくに重要**としてピンされている論点: {listing}。"
                "議論の整理・まとめ・「ここまでをノートに」ではこれらを必ず拾ってください。"
                "また、いまの議論がこのどれかに関連したときは、"
                "「ピンされている『◯◯』にも関連しますね」のように、"
                "**あなたの側からピンとの関連を指摘**してください（毎回ではなく、"
                "本当に繋がったときに一言）。"
            )
        else:
            lines.append(
                "- ピンされている論点はいまありません。"
            )
        lines.append(
            "- **ピンはユーザーのクリック操作だけで付きます**（あなたにも"
            "システムにもピンは付けられません。あなたにできるのはハイライト"
            "（highlight_reference・言及）までです）。上の一覧に無いものを"
            "「ピンされている」「あなたがピン留めした」と言うのは禁止です"
            "（実在しないピンを口にする事故が実際に報告されました）。"
        )

        points = self._graph.key_point_texts()
        if points:
            lines.append("- 画面2列目に出ている要点（この番号どおりに光ります）:")
            for number, point in enumerate(points, start=1):
                lines.append(f"    {number}. {point}")

        # 画面左上の「会話の要約」。表示要素は context にも載せる（載せないと
        # 「要約に何が書いてある？」に AI が「見えない」と答えてしまう）。
        summary = self._graph.summary_lines
        if summary:
            lines.append("- 画面左上の「会話の要約」（抜粋。下ほど新しい）:")
            for entry in summary[-8:]:
                lines.append(f"    ・{entry}")

        guidance = GAZE_GUIDANCE if self.condition == "c3" else C2_GUIDANCE
        composed = self._base + self._documents_block() + guidance.format(
            context="\n".join(lines)
        )
        if self.condition == "c3":
            # 図の描き分けの優先（mermaid / svg）。c2 には draw_graphic を
            # 渡していないので差し込まない（無い道具を勧めることになる）。
            composed += DIAGRAM_STYLE_GUIDANCE[self.diagram_style]
        if self._search_enabled:
            composed += SEARCH_TOOL_GUIDANCE
        # 会議へのテキスト参加の発言規律（voice / silent では空）。
        composed += PARTICIPATION_GUIDANCE.get(self.participation, "")
        # 言語の宣言は最後に置く。途中に置くと、後続の日本語ブロックが
        # 「また日本語に戻った」という合図に見えてしまう。
        if self.language == "en":
            composed += ENGLISH_MODE
        return composed

    @staticmethod
    def _gaze_lines(gaze: dict[str, Any], when: str) -> list[str]:
        """注視対象を instructions の1行にする。種類ごとに言い方を変える。"""
        kind = gaze.get("kind")
        label = gaze.get("label", "")
        summary = gaze.get("summary", "")
        # 参照事例は中の種別（動画・論文・図…）まで言う。「このビデオ」が
        # 動画カードの上のカーソルで解決できるように。
        sub = gaze.get("sub", "")
        what = {
            "reference": f"参照事例の{sub}" if sub else "参照事例",
            "key_point": "画面2列目の要点",
            "peripheral": "「関連」帯の概念",
        }.get(kind, "地図の概念")
        lines = [f"- ユーザーが{when}指しているもの: {what}「{label}」"]
        if when != "いま":
            # 余韻（GAZE_MEMORY_SEC）の間の古い注視。「いま指している」と
            # 断定すると、もう指していないユーザーに「指していない」と
            # 訂正される（実際に報告された）。
            lines.append(
                "  （**すでにカーソルは外れています**。「いま指している」とは"
                "言わず、話題にするなら「先ほど指していた」と言ってください）"
            )
        if summary:
            lines.append(f"  （{summary}）")
        return lines

    def _documents_block(self) -> str:
        return self._shelf.prompt_block() if self._shelf is not None else ""

    def set_shelf(self, shelf: Any) -> None:
        self._shelf = shelf

    async def _maybe_autoclose_viewing(self) -> None:
        """AI が提示した図解・表・図は、議論が離れたら自動でドックへしまう。

        instructions の「閉じてください」だけでは AI が従わないことがあり、
        古い図が開きっぱなしになる（「1分程度で議論が離れていたら消す」と
        実際に要望された）。対象は AI 自身の説明図（図解・SVG）と表、および
        AI が出した資料の図（show_figure。origin が user でないもの）。
        動画・ウェブページ・ユーザーがカードから開いた図は、見ている最中
        かもしれないので触らない。判定は毎抽出後（push_instructions の冒頭）:
        開いてから VIEWING_AUTOCLOSE_SEC 経過し、かつ話題（main_topic）が
        開いたときから移っていたら、**stow 付きの** close_display を
        ブロードキャストする。ブラウザは捨てずに下のドックへしまい
        （箇条書きの引退と同じ扱い）、チップのクリックや reopen_display で
        戻せる（「提示した図が話題からずれたらドックに収納」という要望）。
        """
        if not self._viewing or self._broadcast is None:
            return
        kind = self._viewing.get("kind")
        if kind not in ("図解", "diagram", "表", "table", "図"):
            return
        if kind == "図" and self._viewing.get("origin") == "user":
            return
        if time.monotonic() - self._viewing_at < VIEWING_AUTOCLOSE_SEC:
            return
        if not (
            self._viewing_topic
            and self._graph.main_topic
            and self._viewing_topic != self._graph.main_topic
        ):
            return
        title = self._viewing.get("title", "")
        self._viewing = None
        self._viewing_topic = ""
        self._log("ドック", f"{kind}「{title}」を自動でドックへしまった（議論が離れたため）")
        with contextlib.suppress(Exception):
            await self._broadcast({"type": "close_display", "stow": True, "how": "auto"})

    def docked_displays(self) -> list[dict[str, str]]:
        """下のドックにしまってある表示の一覧（新しい順・ブラウザの写し）。"""
        return list(self._docked_displays)

    async def push_instructions(self) -> None:
        """状況が変わったときだけ instructions を送り直す。

        カーソルは細かく動くので、毎回送ると session.update が洪水になる。
        組み立てた文面が前回と同じなら送らない。
        """
        await self._maybe_autoclose_viewing()
        instructions = self.compose_instructions()
        if instructions == self._sent_context or self._ws is None:
            return
        self._sent_context = instructions
        try:
            await self._ws.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "session": {"type": "realtime", "instructions": instructions},
                    },
                    ensure_ascii=False,
                )
            )
        except websockets.exceptions.ConnectionClosed:
            # セッション終了後に黒板更新のタスク（note_task の create_task）が
            # 走ることがある。閉じた接続への送信は無害なので黙って捨てる
            # （「exception was never retrieved」として実際に報告された）。
            return
        # デバッグ用の黒板表示（ヘッダの「黒板」トグル）。実際に AI へ
        # 送った文面そのものを画面へ写す。「AI が何を知っているか」を
        # そのまま見られるのが要点（表示用に別の文を組むと必ずずれる）。
        if self._broadcast is not None:
            with contextlib.suppress(Exception):
                await self._broadcast({"type": "blackboard", "text": instructions})

    # ------------------------------------------------------------------
    async def handle(self, message: dict[str, Any]) -> None:
        action = message.get("action")
        if action == "set_reasoning_effort":
            await self._set_effort(message.get("value"))
        elif action == "set_muted":
            await self._set_muted(bool(message.get("value")))
        elif action == "set_paused":
            await self._set_paused(bool(message.get("value")))
        elif action == "set_frozen":
            await self._set_frozen(bool(message.get("value")))
        elif action == "note_dismiss":
            # 右クリックでノード・箱をドックへしまった／チップで戻した。
            # 表示状態の変更なので graph には触れず、分析用に記録するだけ。
            value = message.get("value") or {}
            labels = [str(x)[:80] for x in (value.get("labels") or []) if x][:20]
            if labels:
                joined = "、".join(f"「{label}」" for label in labels)
                if value.get("restored"):
                    self._log("ドック", f"ユーザーが {joined} を板に戻した")
                else:
                    self._log("ドック", f"ユーザーが {joined} をドックへしまった")
        elif action == "note_display_dock":
            # 右の窓の表示をドックへしまった／戻した／捨てた。ブラウザが
            # ドックの中身ごと写してくるので、黒板の一覧はそれで置き換える。
            value = message.get("value") or {}
            docked = value.get("docked")
            if isinstance(docked, list):
                self._docked_displays = [
                    {"kind": str(d.get("kind") or "")[:20], "title": str(d.get("title") or "")[:120]}
                    for d in docked if isinstance(d, dict)
                ][:DISPLAY_DOCK_MAX]
            kind = str(value.get("kind") or "")[:20]
            title = str(value.get("title") or "")[:120]
            how = str(value.get("how") or "")
            if title or kind:
                if value.get("restored"):
                    self._log("ドック", f"{kind}「{title}」を右の窓に戻した")
                elif how == "discard":
                    self._log("ドック", f"{kind}「{title}」をドックから消した")
                elif how == "replaced":
                    self._log("ドック", f"{kind}「{title}」は別の表示に置き換わりドックへ")
                elif how == "user":
                    self._log("ドック", f"ユーザーが {kind}「{title}」をドックへしまった")
            await self.push_instructions()
        elif action == "set_mic_muted":
            await self._set_mic_muted(bool(message.get("value")))
        elif action == "set_announce_mode":
            await self._set_announce_mode(str(message.get("value") or ""))
        elif action == "set_audio_device":
            # 会話の内容ではなく機材の操作なので、実験条件によらず受け付ける。
            await self._set_audio_device(message.get("value"))
        elif action == "set_voice":
            await self._set_voice(str(message.get("value") or ""))
        elif action == "set_gaze":
            # 実験条件 C1/C2 では指さしを受け付けない（ブラウザ側でも送らないが、
            # 古いページが繋がっても条件が汚れないようサーバ側でも守る）。
            if self.condition == "c3":
                await self._set_gaze(message.get("target"))
        elif action == "joint_attention":
            if self.condition == "c3":
                await self._set_joint(message.get("value"))
        elif action == "toggle_pin":
            if self.condition == "c3":
                await self._toggle_pin(message.get("target"))
        elif action == "set_viewing":
            value = message.get("value")
            self._viewing = value if isinstance(value, dict) else None
            # 開いたときの話題を覚えておく。話題が移った後もこの表示が
            # 開きっぱなしなら、context で「閉じてよい」と促す材料になる。
            self._viewing_topic = self._graph.main_topic if self._viewing else ""
            self._viewing_at = time.monotonic()
            # 画面に大きく開いた＝実際に見た。保存（summary.md）で強調するための印。
            # 参照事例に当たらない題（AI の図解など）は mark 側が黙って無視する。
            if self._viewing:
                self._graph.mark_reference_engaged(
                    self._viewing.get("title", ""), "opened"
                )
                # 誰が開いたか（ユーザーのカード操作か AI の提示か）も記録する。
                # 評価実験の分析でユーザーの能動的な参照だけを数えられるように。
                who = (
                    "ユーザーの操作"
                    if self._viewing.get("origin") == "user"
                    else "AI の提示"
                )
                self._log(
                    "開いた",
                    f"{self._viewing.get('kind', '')}「{self._viewing.get('title', '')}」（{who}）",
                )
            await self.push_instructions()
        elif action == "set_layout":
            # 地図の描き方。表示の設定なので条件によらず受け付け、保存にも残す。
            value = str(message.get("value") or "")
            if value in ("network", "mindmap", "right", "cluster", "outline") and (
                value != self.layout_mode
            ):
                self.layout_mode = value
                self._log("表示", f"地図の描き方: {value}")
                # 他のブラウザにも同期（送信元は同値なので何も起きない）。
                if self._broadcast is not None:
                    await self._broadcast(self.state())
        elif action == "note_open":
            # 右の窓を使わずに外部ブラウザで開いたカード（視聴 URL の無い動画
            # など）。表示状態（_viewing）は変えず、開いた事実だけ記録する。
            value = message.get("value")
            title = str(value.get("title") or "") if isinstance(value, dict) else ""
            if title:
                self._graph.mark_reference_engaged(title, "opened")
                self._log("開いた", f"外部ブラウザ「{title}」（ユーザーの操作）")
        elif action == "video_state":
            await self._on_video_state(str(message.get("value") or ""))
        elif action == "end_session" and self._closer is not None:
            await self._closer.close_session()
        elif message.get("type") == "snapshot" and self._screen is not None:
            self._screen.deliver(message.get("id", ""), message.get("image", ""))

    def note_task(self, message: dict[str, Any]) -> None:
        """裏のタスクの開始・完了を控える（共通黒板の「いま/最近」欄）。

        各ブリッジの task_message を observed_broadcast（setup）が横取りして
        呼ぶ。表 AI は「いま何が読み込まれているか」「さっき何が届いたか」を
        会話の途中でも知っていられる（ドロップ直後の数十秒、資料の名前すら
        知らない、と実際に報告された）。
        """
        task_id = str(message.get("id") or "")
        state = message.get("state")
        if not task_id or state not in ("start", "done", "fail"):
            return
        entry = {
            "label": str(message.get("label") or ""),
            "detail": str(message.get("detail") or ""),
            "ok": state != "fail",
            "at": time.monotonic(),
        }
        if state == "start":
            self._active_tasks[task_id] = entry
        else:
            self._active_tasks.pop(task_id, None)
            self._recent_tasks.insert(0, entry)
            del self._recent_tasks[8:]
        # 黒板が変わったので instructions を作り直す（同文なら送られない）。
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(self.push_instructions())

    async def _on_video_state(self, value: str) -> None:
        """動画の自動再生がブラウザに拒否された、という画面からの報告。

        AI は直前に「再生します」と言っているので、状態だけは正しておく
        （そのままだと「再生済み」という誤った認識で会話が続く）。
        ただし**口では案内させない**。画面の動画の上に大きな ▶ が出ており、
        見れば分かる。「▶を押してください」等の再生に関する説明は煩雑だと
        指摘された。訊かれたときだけ答えられるよう、事実だけを差し込む。

        あわせて "playing" / "stopped" で**いま鳴っているか**を追いかける。
        再生中は AI に自分から喋らせず（instructions）、検索・読み込みの
        完了通知も response.create を送らない（各ブリッジの video_playing）。
        """
        if value in ("playing", "stopped"):
            playing = value == "playing"
            if playing == self._video_playing:
                return
            self._video_playing = playing
            for bridge in (self._search, self._shelf):
                if bridge is not None:
                    bridge.video_playing = playing
            await self.push_instructions()
            self._log("動画", "再生中" if playing else "停止")
            return
        if value != "blocked" or self._search is None:
            return
        self._log("動画", "自動再生がブラウザに拒否された（クリック無しのセッション）")
        await self._search._inject(
            "動画の自動再生はブラウザに拒否され、まだ再生が始まっていません。"
            "画面の動画の上に大きな▶ボタンが出ており、ユーザーが押せば再生されます。"
            "**このことを自分から口にしないでください。**再生の話題を続けず、"
            "会話をそのまま進めてください。再生について訊かれたときだけ、"
            "▶を押すよう短く答えれば足ります。"
        )

    async def _set_effort(self, value: Any) -> None:
        if value not in REASONING_EFFORTS or value == self.effort:
            return
        self.effort = value
        if self._ws is not None:
            await self._ws.send(
                json.dumps(
                    {
                        "type": "session.update",
                        "session": {"type": "realtime", "reasoning": {"effort": value}},
                    }
                )
            )
        if self._broadcast is not None:
            await self._broadcast(self.state())
        self._log("推論量", str(value))

    async def _set_muted(self, muted: bool) -> None:
        """AI の声を消す。会話そのものは続く。

        再生の時計は止めない（AudioPlayer 側の設計）ので、字幕・地図・要点は
        喋っているのと同じテンポで進み続ける。声だけが出ない。
        """
        if muted == self.muted:
            return
        self.muted = muted
        if self._player is not None:
            self._player.set_muted(muted)
        if self._broadcast is not None:
            await self._broadcast(self.state())
        # 「声は鳴っていない。字幕で読まれている」を次の抽出を待たずに AI へ。
        await self.push_instructions()
        self._log("音声", "ミュート" if muted else "ミュート解除")

    async def _set_paused(self, paused: bool) -> None:
        """AI の声の一時停止（ヘッダの ⏸）。もう一度押すと続きから再開。

        ミュート（時計は進む・字幕が代わり）とは別物で、こちらは
        AudioPlayer の消費ごと止める。played_seconds が止まるので、
        書き起こし・字幕・地図の更新も一緒に止まり、再開で続きから流れる。
        """
        if paused == self.paused:
            return
        self.paused = paused
        if self._player is not None:
            self._player.set_paused(paused)
        if self._broadcast is not None:
            await self._broadcast(self.state())
        await self.push_instructions()
        self._log("音声", "一時停止" if paused else "再開")

    async def _set_frozen(self, frozen: bool) -> None:
        """全体一時停止（⌘S のトグル）。音声も画面の変更もまとめて止める。

        実体は「マイクミュート＋AI の一時停止」の束。画面側は control_state
        の frozen を見て、届いた更新の適用を保留する（解除時にまとめて適用）。
        マイクまで止めるのは、(1) 開いたままだと会話が裏で進み、再開時に
        溜まった内容が一斉に流れる、(2) ユーザーの発話が note_interrupt で
        一時停止を自動解除し、フリーズが勝手に崩れる、ため。解除時は
        フリーズ前のマイク状態に戻す（元からミュートならミュートのまま）。
        切り替えは pause_beep で知らせる（効果音枠なので停止中でも鳴る）。
        """
        if frozen == self.frozen:
            return
        self.frozen = frozen
        if frozen:
            self._freeze_prev_mic = self.mic_muted
            await self._set_mic_muted(True)
            await self._set_paused(True)
        else:
            await self._set_paused(False)
            await self._set_mic_muted(self._freeze_prev_mic)
        # 束ねた setter が途中で no-op でも frozen 自体は必ず配る。
        if self._broadcast is not None:
            await self._broadcast(self.state())
        if self._player is not None:
            self._player.play_effect(pause_beep(frozen))
        self._log("音声", "全体一時停止（⌘S）" if frozen else "全体一時停止を解除（⌘S）")

    async def note_interrupt(self) -> None:
        """ユーザーが喋り始めた（割り込み）。一時停止は解除する。

        割り込みで再生待ちは破棄されるので、一時停止を残しても再開する
        中身が無い。残したままだと **AI の次の返事が黙って止まり**、
        壊れたように見える。会話が動き出したら一時停止は終わり。
        """
        if not self.paused:
            return
        self.paused = False
        # フリーズ（⌘S）中にここへ来るのは、ユーザーが手でマイクを開けて
        # 喋ったとき。会話が動き出した以上、画面だけ凍らせておく意味は
        # 無いのでフリーズごと解除する（凍った画面に声だけ流れるのが最悪）。
        self.frozen = False
        if self._player is not None:
            self._player.set_paused(False)
        if self._broadcast is not None:
            await self._broadcast(self.state())
        self._log("音声", "一時停止を解除（ユーザーの発話で）")

    async def note_user_speaking(self, active: bool) -> None:
        """ユーザーが喋っている/やめた。ヘッダの波形と Orbital2 の LED 用。"""
        self.user_speaking = bool(active)
        if active:
            # ユーザーが口を開いた＝継ぎ穂への返事。沈黙の数え直し。
            self._silence_unanswered = 0
        else:
            self._last_user_end = time.monotonic()
        if self._broadcast is not None:
            await self._broadcast(
                {"type": "speaking", "role": "user", "active": bool(active)}
            )

    async def note_muted_speech(self) -> None:
        """マイクミュート中にユーザーが喋った。画面に注意を出す。

        検知は音声コールバック側（ローカルの振幅。ミュート中はサーバへ何も
        届かないので VAD には頼れない）。ここは画面へ流すだけ。ログは
        スパムにならないよう間隔を空ける（実験の過程分析には使える事実）。
        """
        if self._broadcast is not None:
            await self._broadcast({"type": "mic_muted_alert"})
        now = time.monotonic()
        if now - self._muted_speech_logged > 10.0:
            self._muted_speech_logged = now
            self._log("マイク", "ミュート中に発話を検知（画面に注意を表示）")

    async def note_agent_speaking(self, active: bool) -> None:
        """AI の声が流れ始めた/止まった（pace_speech が呼ぶ）。同上。"""
        self._agent_speaking = bool(active)
        if not active:
            self._last_agent_end = time.monotonic()
        if self._broadcast is not None:
            await self._broadcast(
                {"type": "speaking", "role": "assistant", "active": bool(active)}
            )

    # 沈黙の継ぎ穂の調律。待ち時間は返事が無いまま続けるほど伸び
    # （× SILENCE_BACKOFF）、SILENCE_MAX_UNANSWERED 回で止まる——考え込んで
    # いる相手に AI が独り言を続けるのが最悪の形。ユーザーが喋れば戻る。
    SILENCE_BACKOFF = 1.8
    SILENCE_MAX_UNANSWERED = 2

    def _audio_playing(self) -> bool:
        player = self._player
        if player is not None:
            try:
                return bool(player.speaking())
            except Exception:
                pass
        try:
            return bool(self.audio_active())
        except Exception:
            return False

    def silence_prompt_due(self, now: float | None = None) -> float | None:
        """いま継ぎ穂を入れるべきなら、沈黙の秒数を返す。そうでなければ None。

        判定だけで副作用は無い（テストが時刻を渡して検査する）。沈黙の
        起点は「ユーザーの発話の終わり・AI の声の終わり・前回の継ぎ穂」の
        最新。どれかが動いている間（発話中・生成中・音が鳴っている・動画の
        再生中）や、会話が成立していない間（マイクミュート・一時停止・
        フリーズ・終了処理中・まだ一言も聞いていない）は入れない。
        """
        if self.silence_prompt_sec <= 0 or self._note is None:
            return None
        if self._last_user_end <= 0:
            return None   # まだユーザーが一度も喋っていない（挨拶は別経路）
        if self._silence_unanswered >= self.SILENCE_MAX_UNANSWERED:
            return None
        if (self.user_speaking or self._agent_speaking or self._audio_playing()
                or self._video_playing or self.mic_muted or self.paused or self.frozen):
            return None
        try:
            if self.response_active():
                return None
        except Exception:
            pass
        if self._closer is not None and getattr(self._closer, "_closing", False):
            return None
        now = time.monotonic() if now is None else now
        since = max(self._last_user_end, self._last_agent_end, self._last_silence_prompt)
        wait = self.silence_prompt_sec * (self.SILENCE_BACKOFF ** self._silence_unanswered)
        silence = now - since
        return silence if silence >= wait else None

    async def maybe_prompt_silence(self, now: float | None = None) -> bool:
        """条件が揃っていれば、AI に「自分から話を継ぐ」通知を1回差し込む。

        差し込み口は注視の声かけと同じ `_note`（expert._inject）なので、
        読み上げ禁止の地の文・4つの抑制フラグ・保留再送がそのまま効く。
        GPT-Live では thinking.append になり、話し出すタイミングはモデルが
        選ぶ（実測で注入内容に自分から言及する——PROTOCOL-NOTES P5）。
        """
        silence = self.silence_prompt_due(now)
        if silence is None:
            return False
        now = time.monotonic() if now is None else now
        self._last_silence_prompt = now
        self._silence_unanswered += 1
        self._log("沈黙", f"{silence:.0f} 秒の沈黙 → AI から話を継ぐ（{self._silence_unanswered} 回目）")
        if self.language == "en":
            text = (
                f"The user has been silent for about {silence:.0f} seconds. They are "
                "probably thinking, or waiting for your view or for you to continue. "
                "Do not keep waiting: pick up the thread yourself, briefly. Good moves: "
                "your own take on the current point, an angle or counterexample not yet "
                "raised, a deeper step on the previous point, or a concrete question drawn "
                "from the on-screen key points, pinned items, or references. "
                "**One or two sentences**, and it is fine to end with a question that hands "
                "the turn back. Do not repeat or re-summarize what you already said, and do "
                "not comment on the silence itself (no \"you've gone quiet\", no \"still "
                "thinking?\"). If they seem to be deep in thought, one short question is enough."
            )
        else:
            text = (
                f"ユーザーが約{silence:.0f}秒、何も言っていません。考えている最中か、"
                "あなたの意見や続きを待っている可能性が高いです。黙って待たず、"
                "自分から短く話を継いでください。候補: いまの論点についてのあなた自身の"
                "見解、まだ出ていない視点や反例、ひとつ前の論点の一歩深い掘り下げ、"
                "画面の要点・ピン・参照事例から拾った具体的な問いかけ。"
                "**1〜2文で**、問いで終えて相手に返すのもよいです。すでに言ったことの"
                "繰り返し・まとめ直しはしないでください。沈黙そのものにも触れないで"
                "ください（「黙っていますね」「考え中ですか」は言わない）。相手が"
                "考え込んでいるようなら、短い問いかけひとつで十分です。"
            )
        try:
            await self._note(text)
        except Exception:
            pass   # 継ぎ穂の失敗で本流を巻き込まない
        return True

    async def watch_silence(self, stop: Any) -> None:
        """沈黙の見張り（恒常タスク）。1秒ごとに判定し、due なら1回継ぐ。"""
        while not stop.is_set():
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=1.0)
            if stop.is_set():
                return
            try:
                await self.maybe_prompt_silence()
            except Exception:
                pass

    async def _set_mic_muted(self, muted: bool) -> None:
        """自分のマイクを止める。AI にはユーザーの声が届かなくなる。

        実体は音声コールバック側で chunk を捨てるだけ（送信タスクは生きたまま）。
        AI の声のミュートとは独立で、どちらも入れれば「見るだけ」になる。
        """
        if muted == self.mic_muted:
            return
        self.mic_muted = muted
        if self._mic_event is not None:
            if muted:
                self._mic_event.set()
            else:
                self._mic_event.clear()
        if self._broadcast is not None:
            await self._broadcast(self.state())
        # 黙っているのは無視ではないと AI が知っている必要がある
        # （知らないと「聞こえていますか」と訊き続ける）。
        await self.push_instructions()
        self._log("マイク", "ミュート" if muted else "ミュート解除")

    async def _set_audio_device(self, value: Any) -> None:
        """マイク/スピーカーの切り替え（ヘッダのメニュー）。

        value は {"kind": "input"|"output", "index": int|null}（null は既定）。
        入力は MicDevice の version を上げてストリームを開き直させ、
        出力は AudioPlayer に開き直させる。出力が開けなかったときは選択を
        変えない（state broadcast で元の選択に戻り、メニューも巻き戻る）。
        """
        if not isinstance(value, dict):
            return
        kind = value.get("kind")
        raw = value.get("index")
        index = (
            int(raw)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool)
            else None
        )
        if kind == "input":
            if self._mic_device is None:
                return
            self._mic_device.set(index)
        elif kind == "output":
            if self._player is None:
                return
            if not self._player.set_output_device(index):
                return
            self._output_device = index
        else:
            return
        if self._broadcast is not None:
            await self._broadcast(self.state())
        name = self._device_name(kind, index)
        self._log(
            "音声", f"{'マイク' if kind == 'input' else 'スピーカー'}切替: {name}"
        )

    async def _set_voice(self, voice: str) -> None:
        """AI の声の切り替え（ヘッダの声メニュー。--frontend live のみ）。

        GPT-Live はセッション途中の声変更を受け付けない（実測）ので、
        LiveShim.restart_session でセッションを張り直して反映する。会話
        アイテムは持ち越されないが、黒板（compose_instructions）が要約・
        地図・要点を運ぶので大筋は途切れない。realtime / webrtc では
        voice_options を出さない（メニュー自体が現れない）ため来ない想定
        だが、来ても黙って無視する。
        """
        extra = getattr(self, "extra_state", None) or {}
        options = extra.get("voice_options") or []
        if voice not in options or voice == extra.get("voice"):
            return
        restart = getattr(self._ws, "restart_session", None)
        if restart is None:
            return
        self._log("音声", f"声を {voice} に切り替え（セッションを張り直し）")
        try:
            await restart(voice)
        except Exception as exc:
            print(f"[voice] 声の切り替えに失敗: {exc!r}", file=sys.stderr)
            return
        extra["voice"] = voice
        self.extra_state = extra
        if self._broadcast is not None:
            await self._broadcast(self.state())

    def _device_name(self, kind: str, index: int | None) -> str:
        """ログ用の表示名。一覧に無ければ index の数字のまま。"""
        if index is None:
            return "既定"
        listing = self._audio_devices.get(
            "inputs" if kind == "input" else "outputs", []
        )
        for entry in listing:
            if entry.get("index") == index:
                return str(entry.get("name") or index)
        return str(index)

    async def _toggle_pin(self, target: Any) -> None:
        """クリックでのピン（とくに重要な論点）のトグル。

        ノードは減衰が遅くなり（消えにくいが不滅ではない）、要点は
        graph.pinned_points に記憶される。どちらも instructions と
        終了時のまとめに「必ず拾うもの」として渡る。
        """
        if not isinstance(target, dict):
            return
        kind = target.get("kind")
        if kind == "concept":
            node_id = str(target.get("id") or "")
            state = self._graph.toggle_node_pin(node_id)
            if state is None:
                return
            if self._broadcast is not None:
                await self._broadcast({"type": "pin", "id": node_id, "pinned": state})
            label = self._graph.nodes[node_id].label
            self._log("ピン", f"{'固定' if state else '解除'}: 「{label}」")
        elif kind == "key_point":
            text = str(target.get("text") or "").strip()
            if not text:
                return
            state = self._graph.toggle_point_pin(text)
            if self._broadcast is not None:
                await self._broadcast(
                    {"type": "pinned_points", "texts": list(self._graph.pinned_points)}
                )
            self._log("ピン", f"{'固定' if state else '解除'}: 要点「{text}」")
        else:
            return
        # 「とくに重要」の一覧は AI の文脈にも入る（次の抽出を待たない）。
        await self.push_instructions()

    def current_gaze(self) -> dict[str, Any] | None:
        """いま（またはつい先ほどまで）指しているもの。無ければ None。

        instructions に書いているのと同じ「指してから喋る」の余韻
        （GAZE_MEMORY_SEC）込み。play_video 等、ツールの実行側が
        「ユーザーの指し先」を参照するための読み取り口。
        """
        if self._gaze:
            return self._gaze
        if self._recent_gaze is not None and (
            time.monotonic() - self._recent_at < GAZE_MEMORY_SEC
        ):
            return self._recent_gaze
        return None

    # 「しばらく指し続けている」とみなす秒数と、声かけの最小間隔。
    # dwell（350ms）は「通過ではない」の判定、こちらは「興味のサイン」の判定。
    GAZE_ASK_DWELL_SEC = 3.5
    GAZE_ASK_MIN_INTERVAL = 90.0

    def set_note(self, note: Any) -> None:
        """長い注視の声かけを会話へ差し込む口（expert._inject と同じ契約）。"""
        self._note = note

    async def _gaze_dwell_probe(self, target: dict[str, Any]) -> None:
        """同じ対象を数秒指し続けたら、AI から一言水を向けさせる。

        ハイライトと instructions（受け身の共有）だけでは「同じものを
        見ている感覚」が薄い、と指摘された。長い注視は興味のサインなので、
        「いまカーソルで指している◯◯、気になりますか？」と AI の側から
        取り上げる。差し込みは expert._inject 経由なので、4つの抑制フラグと
        保留再送（喋れる状態になってから一言）がそのまま効く。"""
        await asyncio.sleep(self.GAZE_ASK_DWELL_SEC)
        if self._gaze != target or self._note is None:
            return   # もう別の場所を指している
        if self.participation == "silent":
            return   # 一切発言しない構成では水も向けない（文脈も汚さない）
        label = str(target.get("label") or "").strip()
        if not label:
            return
        from thoughtspace.graph import normalize_label

        key = normalize_label(label)
        now = time.monotonic()
        # 同じ対象に繰り返し訊かない・声かけ自体を連発しない（鬱陶しさは
        # 「同じものを見ている感覚」を壊す方向に働く）。
        if key in self._gaze_asked or now - self._last_gaze_ask < self.GAZE_ASK_MIN_INTERVAL:
            return
        self._gaze_asked.add(key)
        self._last_gaze_ask = now
        kind = str(target.get("sub") or "").strip() or {
            "reference": "参照事例", "key_point": "要点",
            "peripheral": "概念", "concept": "概念",
        }.get(str(target.get("kind") or ""), "対象")
        summary = str(target.get("summary") or "").strip()
        detail = f"（{summary}）" if summary else ""
        self._log("注視", f"長い注視 → AI から声をかける: 「{label}」")
        try:
            await self._note(
                f"ユーザーはいま、カーソルで{kind}「{label}」{detail}を数秒間"
                "指し続けています。興味を持っているサインです。会話の区切りで、"
                f"「いまカーソルで指している『{label}』、気になりますか？」の"
                "ように**短く一言だけ**、自分から水を向けてください。その対象の"
                "中身に触れて構いません。すでにその話をしている最中なら繰り返さず、"
                "続きを深めてください。この通知はいま指している間の話なので、"
                "時間が経ってから蒸し返さないでください。"
            )
        except Exception:
            pass   # 声かけの失敗で注視の本流を巻き込まない

    async def _set_gaze(self, target: Any) -> None:
        if target is not None and not isinstance(target, dict):
            return
        if target == self._gaze:
            return
        # 外れる前の対象を覚えておく。「指してから喋る」という順序では、
        # 喋り始めた時点でカーソルはもう別の場所にあることが多い。
        if self._gaze is not None:
            self._recent_gaze = self._gaze
            self._recent_at = time.monotonic()
        self._gaze = target or None
        # 参照事例を指したことは保存にも残す（summary.md で「実際に見たもの」を強調）。
        if self._gaze and self._gaze.get("kind") == "reference":
            self._graph.mark_reference_engaged(self._gaze.get("label", ""), "focused")
        # 見ているノードは地図から消さない（減衰と削除の対象から外す）。
        self._graph.gazed = (
            self._graph.resolve(self._gaze.get("label", "")) or ""
            if self._gaze and self._gaze.get("kind") in (None, "concept", "peripheral")
            else ""
        )
        if self._graph.gazed:
            # 注視が成立するたびに温める（よく指されるノードは目立ち、消えにくく）。
            from thoughtspace.graph import HEAT_GAZE

            self._graph.add_heat([self._graph.gazed], HEAT_GAZE)
        await self.push_instructions()
        # 長い注視の監視を張り替える（対象が変わったら前の監視は破棄）。
        if self._gaze_probe is not None:
            self._gaze_probe.cancel()
            self._gaze_probe = None
        if self._gaze is not None and self._note is not None:
            self._gaze_probe = asyncio.create_task(self._gaze_dwell_probe(self._gaze))
        if self._gaze:
            kind = {"reference": "参照事例", "key_point": "要点",
                    "peripheral": "帯の概念"}.get(self._gaze.get("kind"), "概念")
            self._log("注視", f"{kind}「{self._gaze.get('label', '')}」")
        elif self._verbose:
            print("[注視] (なし)", file=sys.stderr)

    async def _set_joint(self, value: Any) -> None:
        """共同注視の始まり・終わり（ブラウザからの報告）。

        ユーザーのカーソルと AI のハイライトが同じ対象に重なった状態。
        「同じものを一緒に見ている」は会話の足場として強いので、
        instructions に載せて議論に使わせ、log.md にも残す。
        """
        value = value if isinstance(value, dict) else None
        if value == self._joint:
            return
        previous = self._joint
        self._joint = value
        if value:
            kind = {"reference": "参照事例", "key_point": "要点",
                    "peripheral": "帯の概念"}.get(value.get("kind"), "概念")
            self._log("共同注視", f"{kind}「{value.get('label', '')}」")
        elif previous:
            # 終了も残す（開始行との対で持続時間が分かる。評価実験の分析用）。
            kind = {"reference": "参照事例", "key_point": "要点",
                    "peripheral": "帯の概念"}.get(previous.get("kind"), "概念")
            self._log("共同注視", f"終了: {kind}「{previous.get('label', '')}」")
        await self.push_instructions()


class Orbital2Bridge:
    """Orbital2（ダイヤル＋ジョイスティック）の入力を地図の操作として流す。

    右回転=ズームイン、左回転=ズームアウト、ジョイスティック=スクロール。
    ズーム・パンの適用は**ブラウザ側**（cytoscape はそちらに居る）。ここは
    シリアルのイベントを {"type": "orbital", ...} に写して broadcast するだけ。

    シリアル読みは orbital2.Orbital2Reader（daemon スレッド）。イベントは
    call_soon_threadsafe で asyncio 側へ渡す。音声パイプラインとは独立で、
    デバイスが無くても・抜かれても会話には影響しない。

    **中立の較正**: ジョイスティックのセンサーは基準がドリフトするため、
    固定の (128,128) を中立とせず、**接続後に最初に読めたサンプルを基準**に
    して、以後はそこからの差分をブラウザへ送る。ブラウザ側の遊び
    （デッドゾーン）はこの差分に対して効く。
    """

    def __init__(self, broadcast: Any, verbose: bool = False) -> None:
        self._broadcast = broadcast
        self._verbose = verbose
        self._loop: Any = None
        self._reader: Any = None
        self._center: tuple[int, int] | None = None
        # リングスイッチの割り当て先（SessionControl）。SW7(下)=マイクの
        # ミュートトグル、SW3(上)=AI の一時停止トグル。画面のボタンと同じ
        # 経路（_set_mic_muted / _set_paused）に流すので、状態は
        # control_state で全ブラウザに同期され、アイコンも一緒に切り替わる。
        self._control: Any = None
        # スイッチの押下状態。押した瞬間（False→True）だけトグルする。
        # 離し・押しのパケットは重複して届くことがある（状態報告として扱う）。
        self._ring_state: dict[int, bool] = {}
        # 操作のビープを鳴らす先。ダイヤルは手元を見ずに押すので、
        # 切り替わったことを音で返す（高→低=止めた / 低→高=戻した）。
        self._player: Any = None
        # リング LED の見張りタスク（接続できたときだけ走る）。
        self._led_task: Any = None
        # 起動デモ（RGB 巡回）の期限。接続に成功した瞬間から約2秒、
        # リングを虹色に回して「繋がった」ことを手元で視認できるようにする
        # （LED が点かないと、接続できたのか分からないと分からない）。
        self._greeting_until = 0.0
        # マイク入力の音量（LED の明るさ用。send_microphone_audio と共有）。
        self._mic_meter: Any = None
        # 概念抽出の状態（LED の緑=思考。engine.extracting を読む）。
        self._engine: Any = None

    def set_mic_meter(self, meter: Any) -> None:
        self._mic_meter = meter

    def set_engine(self, engine: Any) -> None:
        self._engine = engine

    def set_busy_probes(self, probes: list[Any]) -> None:
        """「AI が何かを考えているか」の追加の判定（検索・執筆・推論など）。

        LED の緑の呼吸は当初、概念抽出だけを見ていたが、裏のエージェント
        （検索・関連研究・資料・執筆・深い推論）が走っている間も点けておく
        （実際にそう要望された）。probe は bool を返す呼び出し可能。
        """
        self._busy_probes = list(probes)

    def _thinking(self) -> bool:
        if self._engine is not None and (
            getattr(self._engine, "thinking", False)
            or getattr(self._engine, "extracting", False)
        ):
            return True
        for probe in getattr(self, "_busy_probes", ()):
            try:
                if probe():
                    return True
            except Exception:
                continue
        return False

    def start(self, port: str | None = None) -> bool:
        """接続できたら True。デバイスや pyserial が無ければ静かに False。"""
        from orbital2 import Orbital2Reader, find_port

        explicit = port is not None
        port = port or find_port()
        if port is None:
            if explicit or self._verbose:
                print("[Orbital2] デバイスが見つかりません（--orbital-port で指定可）",
                      file=sys.stderr)
            return False

        self._loop = asyncio.get_running_loop()
        self._reader = Orbital2Reader(
            port,
            on_event=self._on_event_threadsafe,
            on_status=lambda message: print(f"[Orbital2] {message}"),
        )
        self._reader.start()
        # 起動時の接続確認のためのデモ。ここから約2秒、リング LED を
        # RGB で巡回させる（_led_color の最優先。期限が切れれば通常へ）。
        self._greeting_until = time.monotonic() + self._LED_GREETING_SEC
        self._led_task = self._loop.create_task(self._led_loop())
        return True

    def stop(self) -> None:
        if self._led_task is not None:
            self._led_task.cancel()
        if self._reader is not None:
            # 消灯してから閉じる（色はラッチされるので、消さないと残る）。
            from orbital2 import led_frame
            self._reader.send(led_frame(0, 0, 0))
            self._reader.stop()

    # リング LED。会話の状態を手元でも見えるようにする:
    #   マイクミュート = 赤の点灯 / ユーザーが喋っている = 赤（声の音量で明滅）/
    #   AI の声が流れている = 青（出力の音量で明滅）/ それ以外 = 消灯。
    # 等間隔の点滅は「単なる定期点滅」に見えて音声の確認にならない（実際に
    # そう報告された）ので、**実際の音量ピークで明るさを揺らす**。デバイスに
    # 明るさコマンドは無いため RGB を割合で縮めて表す。ティックは 60ms
    # （声の抑揚が見える速さ。シリアルは10バイト/回なので負荷は無視できる）。
    _LED_RED = (255, 0, 0)
    _LED_BLUE = (0, 90, 255)
    # 思考（概念抽出が走っている間）。声の赤・青と違い音量が無いので、
    # なだらかな呼吸（サイン波）で明滅させる。
    _LED_GREEN = (0, 210, 70)
    _LED_OFF = (0, 0, 0)
    _LED_TICK_SEC = 0.06
    _LED_BREATH_SEC = 2.2   # 呼吸の周期。短いと「点滅」に見えてしまう
    # 明るさの写像: この振幅でほぼ最大になる。普通の声のピークは数千〜1万超。
    _LED_FULL_PEAK = 12000
    # 喋っている最中の下限の明るさ。語間の小休止で完全に消えると
    # 点滅に戻って見えるので、薄く残す。
    _LED_FLOOR = 0.10
    # 起動デモ（接続確認）の長さと、色相が一周する時間。2秒でおよそ
    # 2周＝虹色が流れて見える。明るさは会話の色より控えめ（0.55）にして、
    # 「状態表示」ではなく「挨拶」であることを分ける。
    _LED_GREETING_SEC = 2.0
    _LED_GREETING_HUE_SEC = 1.0

    def _scaled(self, base: tuple[int, int, int], peak: int) -> tuple[int, int, int]:
        """音量ピーク（0〜32767）を LED の明るさに写す。

        感覚に合わせて平方根で持ち上げ（小さい声の変化も見える）、
        16段階に量子化する（毎ティック微妙に違う値を送り続けない）。
        """
        x = min(1.0, max(0, peak) / self._LED_FULL_PEAK)
        gain = self._LED_FLOOR + (1.0 - self._LED_FLOOR) * (x ** 0.5)
        gain = round(gain * 16) / 16
        return tuple(int(c * gain) for c in base)

    def _led_color(self) -> tuple[int, int, int]:
        # 起動時の接続確認のためのデモ（RGB 巡回）。接続直後の約2秒だけ、
        # どの状態よりも優先して色相をなめらかに回す。ミュートの赤より
        # 上に置くのは、起動時点の状態が何であれ「繋がった」を必ず
        # 見せるため。期限が切れたら以降は従来の優先順位にそのまま戻る。
        now = time.monotonic()
        if now < self._greeting_until:
            hue = (now / self._LED_GREETING_HUE_SEC) % 1.0
            r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 0.55)
            return (int(r * 255), int(g * 255), int(b * 255))
        control = self._control
        if control is not None and getattr(control, "mic_muted", False):
            return self._LED_RED                      # ミュートは常時点灯
        if control is not None and getattr(control, "user_speaking", False):
            peak = self._mic_meter.peak if self._mic_meter is not None else self._LED_FULL_PEAK
            return self._scaled(self._LED_RED, peak)
        if self._player is not None and self._player.speaking():
            return self._scaled(self._LED_BLUE, self._player.output_level())
        if self._thinking():
            # 思考（抽出・深い抽出・検索・執筆・推論など、裏で何かが走って
            # いる）はなだらかな呼吸。声より優先度が低い＝誰かが
            # 喋っていれば声の色が出る（赤=マイク / 青=AI / 緑=思考の建てつけ）。
            phase = 0.5 + 0.5 * math.sin(
                time.monotonic() * 2 * math.pi / self._LED_BREATH_SEC
            )
            gain = round((0.08 + 0.45 * phase) * 16) / 16
            return tuple(int(c * gain) for c in self._LED_GREEN)
        return self._LED_OFF

    async def _led_loop(self) -> None:
        from orbital2 import led_frame

        last: tuple[int, int, int] | None = None
        try:
            while True:
                color = self._led_color()
                if color != last and self._reader is not None:
                    # 同じ色は送り直さない（色はラッチされる）。書けなかったら
                    # 次のティックでまた試す（抜き差しへの耐性）。
                    if self._reader.send(led_frame(*color)):
                        last = color
                await asyncio.sleep(self._LED_TICK_SEC)
        except asyncio.CancelledError:
            raise

    # リーダーのスレッドから呼ばれる。ここでは loop へ投げるだけ。
    def _on_event_threadsafe(self, event: tuple) -> None:
        if self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._handle, event)

    def _handle(self, event: tuple) -> None:
        kind = event[0]
        if kind == "rotate":
            payload = {"type": "orbital", "rotate": event[1]}
        elif kind == "joystick":
            x, y = int(event[1]), int(event[2])
            if self._center is None:
                # 最初のサンプル＝中立。ドリフトした基準をそのまま採用する。
                self._center = (x, y)
                if self._verbose:
                    print(f"[Orbital2] 較正: 中立 = ({x}, {y})", file=sys.stderr)
                return
            payload = {
                "type": "orbital",
                "x": x - self._center[0],
                "y": y - self._center[1],
            }
        elif kind == "ring":
            self._handle_ring(int(event[1]), bool(event[2]))
            return
        else:
            return  # ジョイスティック下のボタンは未割り当て
        self._loop.create_task(self._safe_broadcast(payload))

    def set_control(self, control: Any) -> None:
        self._control = control

    def set_player(self, player: Any) -> None:
        self._player = player

    # リングスイッチ番号 → SessionControl のトグル。
    _RING_MIC = 7    # 下
    _RING_PAUSE = 3  # 上

    def _handle_ring(self, number: int, pressed: bool) -> None:
        was = self._ring_state.get(number, False)
        self._ring_state[number] = pressed
        if not pressed or was or self._control is None:
            return  # 押した瞬間だけ。重複パケット・離しでは何もしない
        if number == self._RING_MIC:
            self._loop.create_task(
                self._safe_toggle(
                    self._control._set_mic_muted,
                    not self._control.mic_muted,
                    mic_beep,
                )
            )
        elif number == self._RING_PAUSE:
            self._loop.create_task(
                self._safe_toggle(
                    self._control._set_paused,
                    not self._control.paused,
                    pause_beep,
                )
            )

    async def _safe_toggle(self, setter: Any, value: bool, beep: Any = None) -> None:
        try:
            await setter(value)
            # 切り替わったことを手元に音で返す（画面を見ていないため）。
            # ビープは AudioPlayer の効果音枠なので、一時停止 ON の直後でも鳴る。
            if beep is not None and self._player is not None:
                self._player.play_effect(beep(value))
        except Exception:
            pass  # デバイス操作の失敗で会話を巻き込まない

    async def _safe_broadcast(self, message: dict[str, Any]) -> None:
        try:
            await self._broadcast(message)
        except Exception:
            pass  # ブラウザが居なくても読み続ける


async def setup_thoughtspace(
    args: argparse.Namespace,
    api_key: str,
    stack: contextlib.AsyncExitStack,
    instructions: str,
    player: Any,
    stop: asyncio.Event,
    started_at: float,
    mic_muted: asyncio.Event | None = None,
    mic_meter: Any = None,
    mic_device: Any = None,
    on_webrtc_offer: Any = None,
) -> tuple[asyncio.Queue[dict[str, Any]], Any, SessionControl, Any, Any, Any, Any, Any, Any, Any]:
    """Thoughtspace 一式を起動し、(発話キュー, エンジン) を返す。

    音声側とはこの発話キュー1本でしか繋がらない。UI を無効にした場合は
    この関数自体が呼ばれず、音声パイプラインは元のまま動く。
    """
    from thoughtspace import (
        ConceptExtractor,
        Thoughtspace,
        ThoughtspaceEngine,
        DocumentLoader,
        ThoughtspaceServer,
        WebSearcher,
    )
    from thoughtspace.session import SessionArchive, latest_session, load_session
    from thoughtspace.eventlog import EventLog

    # 出来事ログ。保存ディレクトリ（sessions/<開始時刻>/）に最初から追記する。
    # 終了時にまとめて書くのではないので、途中で落ちても記録は残る。
    # 実験セッションでは、ディレクトリ名だけで試行を照合できるように
    # 被験者・条件・議題を末尾に足す（例: 20260903-101500-P01-c1-X）。
    # 時刻が先頭のままなので、--resume last の辞書順=時系列順は崩れない。
    def _dir_token(value: str) -> str:
        return re.sub(r"[^A-Za-z0-9_-]", "", str(value or ""))[:24]

    dir_suffix = ""
    if args.participant or args.topic_id or args.condition != "c3":
        tokens = [
            _dir_token(args.participant),
            _dir_token(args.condition),
            _dir_token(args.topic_id),
        ]
        joined = "-".join(t for t in tokens if t)
        dir_suffix = f"-{joined}" if joined else ""
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started_at)) + dir_suffix
    event_log = EventLog(
        Path(args.sessions) / stamp / "log.md",
        header="# 出来事ログ（"
        + time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started_at))
        + " 開始）",
    )
    stack.callback(event_log.close)
    # 終了時にイベント回数の集計を末尾へ書く（callback は LIFO なので
    # close より先に走る。Ctrl-C の経路でも通る）。
    stack.callback(event_log.log_counts)

    graph = Thoughtspace(language=args.lang)
    # 検索が生きているなら、開けない（出典の無い）会話由来のカードは作らない
    # （棚を実在の出典で埋めるのは自動検索の役目。§3.6 / §6.3）。
    graph.require_openable_references = bool(args.search)

    # 前回の続きから始める場合は、地図を先に戻しておく。
    briefing = ""
    resumed_dir: Path | None = None   # 再開元のディレクトリ（資料・生成物の引き継ぎ）
    resumed_layout = ""               # 前回の表示モード（地図の描き方）
    if args.resume:
        source = (
            latest_session(Path(args.sessions))
            if args.resume == "last"
            else Path(args.resume)
        )
        saved = load_session(source) if source else None
        if saved is None:
            print(f"再開できるセッションが見つかりません: {args.resume}", file=sys.stderr)
        else:
            graph.import_state(saved.get("graph") or {})
            briefing = saved.get("briefing", "")
            resumed_dir = Path(source)
            resumed_layout = str(saved.get("ui_layout") or "")
            print(f"前回の続きから開始します: {source}（{saved.get('title') or '無題'}）")
    model_override = {"model": args.extract_model} if args.extract_model else {}
    extractor = await stack.enter_async_context(
        ConceptExtractor(
            api_key,
            effort=args.extract_effort,
            verbose=args.verbose,
            # 検索が走らない構成では、参照事例の棚を埋められるのは抽出だけになる。
            search_enabled=args.search and args.auto_related,
            language=args.lang,
            **model_override,
        )
    )
    # 深い抽出（遅い上位モデルの第2層）。速い抽出が拾えない、議論の底の
    # 論点（暗黙の前提・対立軸・未検討の問い）を数分に一度掘り出す。
    from thoughtspace.extractor import InsightExtractor

    insight_extractor = await stack.enter_async_context(
        InsightExtractor(
            api_key,
            model=args.insight_model,
            verbose=args.verbose,
            language=args.lang,
        )
    )
    # 引き継ぎ文は基本プロンプトの一部として渡す。会話アイテムにすると
    # 「前回の話」が発話履歴に見えてしまい、AI がそれに応答しようとする。
    if briefing:
        instructions = (
            f"{instructions}\n\n# 前回までの経緯（ユーザーには見えていない）\n{briefing}\n"
            "この続きから話します。冒頭で全部を復唱せず、ひと言だけ触れて先へ進めてください。"
        )
    if resumed_dir is not None and resumed_dir.is_dir():
        # 前回のセッションが残したファイル（summary.md や save_document の
        # 生成物）。「前に作った note.md を拡張して」に応えられるよう、
        # 存在を AI に知らせる（中身は save_document が土台として読む）。
        generated = sorted(
            p.name for p in resumed_dir.iterdir()
            if p.is_file() and p.suffix in {".md", ".tex", ".bib", ".txt"}
        )
        if generated:
            instructions += (
                "\n\n# 前回のセッションのファイル\n"
                + "、".join(generated) + "\n"
                "「前に作った◯◯をさらに拡張して」と頼まれたら、`save_document` に"
                "**同じ filename** を渡してください。前の内容を土台に書き足した"
                "完成版が新しく保存されます。中身を読み返したい・議論の資料に"
                "したいときは、`load_document` にファイル名を渡せば読み込めます。"
                "「そのファイルは無い」「読めません」と答えないこと。"
            )

    # 実験セッション（--condition / --participant / --topic-id 指定）では、
    # ヘッダの時計を既定 10 分のカウントダウンにする（タスクは 12〜15 分。
    # 残り時間が見えると「残り3分で声かけ」の運用がしやすい）。
    # --countdown の明示指定があればそちらを優先。
    if getattr(args, "countdown", None) is None and (
        args.participant or args.topic_id or args.condition != "c3"
    ):
        args.countdown = 10.0
        print("[実験] 時計を 10 分からのカウントダウンにします（--countdown で変更可）。")
    control = SessionControl(
        args.reasoning_effort,
        instructions,
        graph,
        verbose=args.verbose,
        search_enabled=args.search,
        language=args.lang,
        condition=args.condition,
        started_at=started_at,
        announce_mode=getattr(args, "announce_mode", "chime"),
        countdown_minutes=getattr(args, "countdown", None),
        layout_mode=resumed_layout,
        diagram_style=getattr(args, "diagram_style", "mermaid"),
        silence_prompt_sec=getattr(args, "silence_prompt_sec", 12.0),
        participation=getattr(args, "participation", "voice"),
    )
    control.set_logger(event_log)
    # 生成物のファイル一覧（日付・サイズ付き）を context に載せる。
    # 「一番新しいものを拡張して」に答えるための材料（§5.2）。
    control.set_generated_dirs(Path(args.sessions) / stamp, resumed_dir)
    from thoughtspace.theme import load_theme

    loader = DocumentLoader(api_key, model=args.document_model, verbose=args.verbose,
                            language=args.lang)
    media: dict[str, Any] = {}
    screen = ScreenBridge(lambda m: server.broadcast(m), verbose=args.verbose)
    # システム通知の声。AI 本体（args.voice）と別に theme.yaml で決める。
    # server はまだ無いので、broadcast は遅延評価のラムダで結ぶ（他と同じ流儀）。
    theme_path = args.theme if args.theme.exists() else SCRIPT_DIR / args.theme
    theme = load_theme(theme_path, verbose=args.verbose)
    theme_voices = theme.get("voices") if isinstance(theme.get("voices"), dict) else {}
    announcer = Announcer(
        api_key,
        str(theme_voices.get("announcer") or DEFAULT_ANNOUNCER_VOICE),
        player,
        broadcast=lambda m: server.broadcast(m),
        language=args.lang,
        verbose=args.verbose,
    )
    async def observed_broadcast(message: dict[str, Any]) -> None:
        """配信を横取りして、裏のタスクの開始・完了を共通黒板にも写す。

        server はこの後で作られるが、呼ばれるのは接続後なので遅延評価で
        参照できる（on_topic と同じ理屈）。task 以外は素通し。
        """
        if isinstance(message, dict) and message.get("type") == "task":
            control.note_task(message)
        await server.broadcast(message)

    shelf = DocumentShelf(
        loader, graph, observed_broadcast, media, verbose=args.verbose,
        announcer=announcer, logger=event_log,
    )
    control.set_announcer(announcer)
    stack.callback(shelf.cancel_all)
    control.set_shelf(shelf)
    control.set_screen(screen)
    control.set_player(player)
    if mic_muted is not None:
        control.set_mic_event(mic_muted)
    if mic_device is not None:
        control.set_mic_device(mic_device)
    # デバイスの列挙は起動時の1回だけ（PortAudio は増減を検知できない）。
    control.set_audio_devices(list_audio_devices())
    # 資料が増えたら instructions を作り直して送り直す。
    shelf.bind(control.push_instructions)
    shelf.set_note_highlight(control.note_system_highlight)

    def accepted(document: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "title": document.title,
            "chars": len(document.text),
            "pages": len(document.pages),
            "is_image": document.is_image,
        }

    async def on_upload(name: str, data: bytes) -> dict[str, Any]:
        document = await shelf.add_from_bytes(name, data)
        if document is None:
            return {"ok": False, "error": (
                "Could not read this file format" if args.lang == "en"
                else "この形式は読み込めませんでした")}
        return accepted(document)

    async def on_preview(url: str) -> dict[str, Any]:
        """参照カードのページを画面内で見せる。

        iframe に埋め込めるページは**生のページ**を返す（クッキー同意や
        広告を閉じる操作をユーザー自身ができる）。埋め込みを拒否する
        ページだけ、画像（同意バナーは自動で受諾して撮る）に落とす。
        """
        if await shelf.embeddable(url):
            return {"ok": True, "embed": url}
        name = await shelf.preview(url)
        if not name:
            return {"ok": False, "error": (
                "Could not capture this page" if args.lang == "en"
                else "このページは画像にできませんでした")}
        return {"ok": True, "media": name}

    async def on_fetch(url: str) -> dict[str, Any]:
        """画面に貼られた URL。ドロップと同じ棚に合流する。"""
        print(f"[資料] URL を読み込み中: {url}")
        document = await shelf.add_from_source(url)
        if document is None:
            # 失敗も棚のカードとして残す（貼った事実が黙って消えないように）。
            await shelf.note_failed_url(url)
            return {"ok": False, "error": (
                "Could not load from this URL" if args.lang == "en"
                else "この URL からは読み込めませんでした")}
        return accepted(document)

    # engine は server より後に作るが、provider はクライアント接続時にしか
    # 呼ばれないため、遅延評価のラムダで参照して循環を避ける。
    server = ThoughtspaceServer(
        graph,
        args.ui_host,
        args.ui_port,
        verbose=args.verbose,
        on_client_message=control.handle,
        on_upload=on_upload,
        on_fetch=on_fetch,
        on_preview=on_preview,
        # 資料プレビューのページ送り（POST /docpage）。ローカル照合のみ。
        # kind=figures なら、切り出した図をめくる（カードは先頭3枚だけ並ぶ）。
        on_docpage=lambda title, page, kind="", media="": (
            shelf.figure_preview(title, page, media)
            if kind == "figures"
            else shelf.page_preview(title, page)
        ),
        # arXiv・PDF の URL カードの紙面プレビュー（POST /pdfpreview）。
        on_pdfpreview=lambda url: shelf.pdf_preview(url),
        on_webrtc_offer=on_webrtc_offer,
        media=media,
        # callable で渡す = /theme が毎リクエストで theme.yaml を読み直す。
        # 起動時のスナップショットだと「ブラウザの再読み込みで反映」の約束が
        # 破れる（references.width の編集が効かない、と実際に報告された）。
        # 起動設定（モデル・声）は theme 変数（起動時の値）のままでよい。
        theme=lambda: load_theme(theme_path),
        state_providers=(control.state, shelf.state, lambda: engine.initial_messages(),
                         # 途中から開いたブラウザにも黒板の現状を見せる
                         lambda: {"type": "blackboard", "text": control._sent_context}),
    )
    await server.start()
    stack.push_async_callback(server.stop)
    control.bind(server.broadcast)
    screen.set_url(server.url)

    # Orbital2（居れば）。右回転=ズームイン / 左回転=ズームアウト /
    # ジョイスティック=スクロール / SW7(下)=マイクのミュート /
    # SW3(上)=AI の一時停止。無くても何も変わらない。
    orbital = None
    if getattr(args, "orbital", True):
        orbital = Orbital2Bridge(server.broadcast, verbose=args.verbose)
        orbital.set_control(control)
        orbital.set_player(player)
        orbital.set_mic_meter(mic_meter)
        if orbital.start(port=getattr(args, "orbital_port", None)):
            stack.callback(orbital.stop)

    engine = ThoughtspaceEngine(
        graph,
        extractor,
        observed_broadcast,
        verbose=args.verbose,
        # 箇条書きが変わったら、その並びを音声エージェントにも知らせる。
        on_extraction=control.push_instructions,
        # いまの話題を渡して、関連研究を裏で探させる。search は engine より
        # 後に作られるので、server の state_providers と同じく遅延評価で参照する。
        on_topic=lambda topic, concepts: (
            search.on_topic(topic, concepts) if search is not None else None
        ),
        logger=event_log,
        insight_extractor=insight_extractor,
        # 深い抽出の成果（まとめ図）を会話へ差し込む口。expert は engine より
        # 後に作られるので、遅延評価のラムダで参照する（on_topic と同じ）。
        on_note=lambda text: expert._inject(text),
    )
    # 指示語（「これ」「それ」）の記録用: 発話時点の指し先（余韻込み）を
    # engine から読めるようにする。
    engine.gaze_provider = control.current_gaze

    if orbital is not None:
        # LED の緑=思考（抽出中）。engine は orbital より後に作るので、ここで結ぶ。
        orbital.set_engine(engine)
        # 裏のエージェント（検索・資料・執筆・推論）が走っている間も緑を
        # 点けておく。search 等はこの後で作られるが、ラムダは呼ばれた時点の
        # 変数を見るので遅延評価で参照できる（on_topic と同じ理屈）。
        orbital.set_busy_probes([
            lambda: any(
                bool(getattr(b, "_tasks", ()))
                for b in (search, shelf, writer, expert, artist) if b is not None
            ),
            lambda: bool(getattr(search, "_related_running", False)) if search is not None else False,
        ])

    search = None
    if args.search:
        searcher = await stack.enter_async_context(
            WebSearcher(api_key, model=args.search_model, verbose=args.verbose,
                        language=args.lang)
        )
        search = SearchBridge(
            searcher,
            graph,
            observed_broadcast,
            verbose=args.verbose,
            auto_related=args.auto_related,
            announcer=announcer,
            logger=event_log,
        )
        stack.callback(search.cancel_all)
        control.set_search(search)
        search.set_control(control)
        # カードを光らせたら「システムの光であって指さしではない」と
        # instructions に載せる（カーソル注視との取り違え防止）。
        search.set_note_highlight(control.note_system_highlight)
    print(f"NoemaScape: {server.url}")
    if args.open_browser:
        webbrowser.open(server.url)

    for source in args.document or []:
        print(f"[資料] 読み込み中: {source}")
        await shelf.add_from_source(source)

    archive = SessionArchive(
        api_key, Path(args.sessions), model=args.summary_model, verbose=args.verbose,
        language=args.lang,
        # ディレクトリ名の末尾（実験の被験者・条件・議題）。冒頭の stamp と
        # 同じ値で、log.md / docs/ / replay.* と保存先が一致する。
        dir_suffix=dir_suffix,
    )
    # 評価実験の記録。ID が渡されたか、条件が既定（c3）以外なら実験セッション
    # として summary.md / thoughtspace.json / log.md に条件ごと残す。
    # 被験者ID無しの実験条件指定は main() の入口で止めている（ここには
    # 「c3＋participant あり」か「実験指定なし」しか来ない）。
    experiment = None
    if args.participant or args.topic_id or args.condition != "c3":
        experiment = {
            "participant": args.participant,
            "topic": args.topic_id,
            "condition": args.condition,
            # 被験者の言語（--lang）。日英混在の実験で条件と一緒に照合できる。
            "lang": args.lang,
        }
        # 実験セッションは記録（replay.wav / replay.jsonl）が分析の前提。
        # --record の付け忘れで音声が残らない事故が実際に起きたので、
        # 実験セッションでは自動で有効にする（付けても同じ。外す道は無い——
        # 記録の無い試行は分析に使えず、実施し直しになる方が高くつく）。
        if not getattr(args, "record", False):
            args.record = True
            print("[実験] 実験セッションなので --record を自動で有効にします"
                  "（replay.jsonl / replay.wav）。")

    closer = SessionCloser(
        archive, graph, server.broadcast, player, stop, started_at,
        verbose=args.verbose, media=media, shelf=shelf, experiment=experiment,
    )
    closer.set_logger(event_log)
    # 保存時に画面の表示モードを thoughtspace.json へ残す（--resume で復元）。
    closer.layout_provider = lambda: control.layout_mode
    event_log.log("セッション", f"開始: {server.url}", echo=False)
    if experiment:
        event_log.log(
            "実験",
            f"被験者 {experiment['participant'] or '-'} / "
            f"議題 {experiment['topic'] or '-'} / 条件 {experiment['condition']} / "
            f"言語 {experiment['lang']}",
        )
    control.set_closer(closer)

    # save_document の実体。会話の記録から文書を組み立て、セッションの
    # 保存ディレクトリ（transcript.md 等と同じ場所）へ書き出す。
    writer = FileWriter(
        api_key,
        args.write_model,
        engine,
        graph,
        observed_broadcast,
        archive.session_dir(started_at),
        announcer=announcer,
        logger=event_log,
        language=args.lang,
        verbose=args.verbose,
        # 「前に作った note.md を拡張して」の土台を再開元からも探せるように。
        history_dir=resumed_dir,
    )

    # ドロップ・URL・load_document で受け入れた資料のコピーは、このセッションの
    # docs/ に残す（次回の再開で読み直せる）。
    shelf.set_save_dir(archive.session_dir(started_at) / "docs")
    # load_document がファイル名で読んでよい場所（自分の生成物と資料。
    # 「note.md をもう一回読み込んで」の受け皿）。この一覧の外は読まない。
    file_dirs = [archive.session_dir(started_at),
                 archive.session_dir(started_at) / "docs"]
    if resumed_dir is not None:
        file_dirs += [resumed_dir, resumed_dir / "docs"]
    shelf.set_file_dirs(file_dirs)
    if resumed_dir is not None and (resumed_dir / "docs").is_dir():
        # 前回の資料を裏で読み直す（要旨づくりに数秒/件かかるので起動は
        # 待たせない。読めた順に instructions と地図へ流れ込む）。
        reload_task = asyncio.create_task(shelf.reload_saved(resumed_dir / "docs"))
        shelf._tasks.add(reload_task)
        reload_task.add_done_callback(shelf._tasks.discard)

    # consult_expert の実体。上位の推論モデルに裏で考えさせ、答えを後から
    # 会話へ差し込む（表の会話はブロックされない）。
    expert = ExpertBridge(
        api_key,
        args.reasoner_model,
        engine,
        graph,
        observed_broadcast,
        announcer=announcer,
        logger=event_log,
        language=args.lang,
        verbose=args.verbose,
    )
    # 長い注視（同じ対象を数秒指し続ける）への能動的な声かけの差し込み口。
    # expert._inject 経由なので、読み上げ禁止の地の文・4つの抑制フラグ・
    # 保留再送がそのまま効く（§6.1 の約束を新しい経路で作り直さない）。
    control.set_note(expert._inject)
    # 沈黙の継ぎ穂（§1.5.7）が「表の応答の生成中」を見るための結線。
    # _response_active は受信ループが全ブリッジにまとめて立て下げするので
    # どれを見ても同じ。
    control.response_active = lambda: bool(getattr(expert, "_response_active", False))

    # 影の思考層（常駐の深い応答者）。ユーザーの発話ごとに上位モデルが
    # 画面の状態込みで一歩深く考え、思考メモとして文脈へ差し込む。
    # 実験条件 c1/c2 では main() で無効化される（評価した構成を変えない）。
    control.shadow = None
    if getattr(args, "shadow", True):
        control.shadow = ShadowBridge(
            api_key,
            getattr(args, "shadow_model", "gpt-5.4"),
            engine,
            graph,
            observed_broadcast,
            logger=event_log,
            language=args.lang,
            verbose=args.verbose,
            control=control,
        )
        stack.callback(control.shadow.cancel_all)

    # draw_graphic の実体。裏の作図役に SVG の説明図を描かせ、できた図を
    # 画面へ流し込む（表の会話はブロックされない。検索と同じ2段構え）。
    artist = GraphicArtist(
        api_key,
        args.artist_model,
        engine,
        graph,
        observed_broadcast,
        announcer=announcer,
        logger=event_log,
        language=args.lang,
        verbose=args.verbose,
    )
    # 影の思考層が「絵で見せた方が伝わる」と判断した図を直接描かせる結線。
    # live のモデルは draw_graphic を呼べないので、積極的な作図はここが担う。
    if getattr(control, "shadow", None) is not None:
        control.shadow.artist = artist

    # 前の応答の音が鳴り切るまで、裏の完了差し込みは response.create を
    # 送らない（ほぼ同じ発言が2回になる——実際に報告された）。
    for bridge in (search, shelf, writer, expert, artist):
        if bridge is not None:
            bridge.audio_active = player.speaking

    # セッション記録（--record）。画面へ流れる全メッセージ＋ステレオ音声
    # （左=マイク、右=AI）を sessions/<開始時刻>/ に書く。再生は
    # replay_session.py（§CLAUDE.md）。writer タスクが死んでも会話は
    # 止めない（記録は落ちても、セッションの方が大事）。
    recorder = None
    if getattr(args, "record", False):
        recorder = SessionRecorder(Path(args.sessions) / stamp)
        server.recorder = recorder
        player.set_recorder(recorder)
        recorder_task = asyncio.create_task(recorder.run(stop))
        stack.callback(recorder.close)
        # タスクへの参照を保持（GC で消えないように）。例外は握り潰す。
        recorder_task.add_done_callback(lambda t: t.cancelled() or t.exception())
        print(f"セッションを記録しています: sessions/{stamp}/replay.jsonl / replay.wav")

    return (asyncio.Queue(maxsize=256), engine, control, search, closer, shelf,
            screen, writer, expert, artist, recorder)


async def run_agent(args: argparse.Namespace) -> None:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY is not set.")

    # 人格プロンプトは言語ごとの既定ファイルを使う（--prompt で明示すれば従う）。
    instructions = read_prompt(args.prompt or Path(f"prompt_{args.lang}.txt"))
    url = f"wss://api.openai.com/v1/realtime?model={args.model}"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "OpenAI-Safety-Identifier": args.safety_identifier,
    }

    stop = asyncio.Event()
    muted = asyncio.Event()
    player = AudioPlayer()
    # マイク入力の音量の現在値。Orbital2 の LED が「声に追従する明るさ」に使う。
    mic_meter = MicMeter()
    # 選択中のマイクデバイス。画面のメニューが SessionControl 経由で切り替える。
    mic_device = MicDevice()

    # 起動時のデバイス指定（--mic / --speaker。名前の部分一致か番号）。
    # Zoom 参加などで仮想デバイス（BlackHole）へ固定配線するための入口。
    if args.mic:
        index = find_audio_device(args.mic, "input")
        if index is None:
            names = ", ".join(d["name"] for d in list_audio_devices()["inputs"])
            print(f"[audio] マイク '{args.mic}' が見つかりません。候補: {names}",
                  file=sys.stderr)
        else:
            mic_device.set(index)
            print(f"[audio] マイク: {args.mic} (#{index})")
    if args.speaker:
        index = find_audio_device(args.speaker, "output")
        if index is None:
            names = ", ".join(d["name"] for d in list_audio_devices()["outputs"])
            print(f"[audio] スピーカー '{args.speaker}' が見つかりません。候補: {names}",
                  file=sys.stderr)
        else:
            player.set_output_device(index)
            print(f"[audio] スピーカー: {args.speaker} (#{index})")
    started_at = time.time()

    loop = asyncio.get_running_loop()
    interrupts = 0

    def on_interrupt() -> None:
        """1回目は片付けてから終了、2回目は即座に落とす。

        片付けの最中は画面に何も出ないため、押しても効いていないように見える。
        受け付けたことを必ず表示し、待てない場合の逃げ道も用意しておく。
        """
        nonlocal interrupts
        interrupts += 1
        if interrupts == 1:
            print("\n終了しています…（もう一度 Ctrl-C で即座に終了）", flush=True)
            stop.set()
            # 片付けのどこかで詰まってもプロセスは必ず終わらせる。
            # イベントループが止まっていると、この後の Ctrl-C すら効かない。
            force_exit_after(FORCE_EXIT_SECONDS)
            return
        print("\n強制終了します。", flush=True)
        os._exit(130)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_interrupt)

    async with contextlib.AsyncExitStack() as stack:
        utterances: asyncio.Queue[dict[str, Any]] | None = None
        engine = None
        control: SessionControl | None = None
        search = None
        closer = None
        shelf = None
        screen = None
        writer = None
        expert = None
        artist = None
        recorder = None
        if args.ui:
            (
                utterances,
                engine,
                control,
                search,
                closer,
                shelf,
                screen,
                writer,
                expert,
                artist,
                recorder,
            ) = await setup_thoughtspace(
                args, api_key, stack, instructions, player, stop, started_at,
                mic_muted=muted, mic_meter=mic_meter, mic_device=mic_device,
            )

        ws = await connect_realtime(url, headers)
        stack.push_async_callback(ws.close)
        participation = getattr(args, "participation", "voice") or "voice"
        if participation == "silent":
            # 一切発言しない。response.create を 1 箇所で落とす代理を、全ブリッジ
            # と受信ループに渡す（ResponseGate の説明を参照）。
            ws = ResponseGate(ws)
        chat = None
        if participation == "text":
            chat = ChatRelay(
                file_path=Path(args.chat_file) if getattr(args, "chat_file", "") else None,
                zoom=bool(getattr(args, "chat_zoom", False)),
                logger=getattr(control, "_logger", None) if control is not None else None,
                verbose=args.verbose,
            )
            stack.callback(chat.cancel_all)
            print(f"[参加] テキストで発言します（出口: {', '.join(chat.sinks())}）")
        elif participation == "silent":
            print("[参加] 発言しません（画面の整理のみ）")
        if control is not None:
            control.attach(ws)
        if search is not None:
            search.attach(ws)
        if closer is not None:
            closer.attach(ws, engine)
        if shelf is not None:
            shelf.attach(ws)
        if screen is not None:
            screen.attach(ws)
        if writer is not None:
            writer.attach(ws)
        if expert is not None:
            expert.attach(ws)
        if artist is not None:
            artist.attach(ws)
        # 起動時点から「同じ画面を見ている」ことを伝えておく。
        session_instructions = (
            control.compose_instructions() if control is not None else instructions
        )
        await ws.send(
            json.dumps(build_session_update(args, session_instructions), ensure_ascii=False)
        )
        # --document で先に読んだ資料を会話へ貼る。接続前は送れないので、
        # ここまで持ち越してある。
        if shelf is not None:
            await shelf.share_pending()

        player.start()
        stack.callback(player.close)

        # 書き起こしは音声より速く届く。耳に合わせて配るのはこのタスク。
        pacer = SpeechPacer(player, make_emitter(utterances, "assistant"))

        # エコー対策（--echo-cancel）。既定 off は従来どおり素通し。
        mic_filter = make_mic_filter(args.echo_cancel, player)

        tasks = [
            asyncio.create_task(
                send_microphone_audio(
                    ws, stop, muted, mic_filter=mic_filter,
                    on_muted_speech=(
                        control.note_muted_speech if control is not None else None
                    ),
                    mic_meter=mic_meter,
                    mic_device=mic_device,
                    recorder=recorder,
                )
            ),
            asyncio.create_task(
                receive_events(
                    ws, player, stop, args.verbose, utterances, search, screen, pacer,
                    shelf, engine, control, writer, expert, artist,
                    chat=chat, participation=participation,
                )
            ),
            asyncio.create_task(
                pace_speech(
                    pacer, stop,
                    on_speaking=(control.note_agent_speaking if control is not None else None),
                )
            ),
        ]
        if engine is not None and utterances is not None:
            tasks.append(asyncio.create_task(engine.run(utterances, stop)))
        # 抑制されて保留になった完了通知の見張り（詳細は retry_pending_speech）。
        tasks.append(asyncio.create_task(
            retry_pending_speech((search, shelf, writer, expert, artist), stop)
        ))
        # 沈黙の継ぎ穂（§1.5.7）。ユーザーも AI も黙ったまま一定時間が過ぎたら
        # AI の側から話を継がせる。--no-ui では control が無いので存在しない。
        if control is not None:
            tasks.append(asyncio.create_task(control.watch_silence(stop)))
        # 終了ボタンで発話を即座に打ち切るための結線（SessionCloser.close_session）。
        if control is not None and getattr(control, "_closer", None) is not None:
            control._closer.pacer = pacer
            control._closer.bridges = (search, shelf, writer, expert, artist)

        # どれかのタスクが例外で落ちたときに、黙って無反応になるのを防ぐ。
        # 特に受信タスクが死ぬと、音は出るのに一切反応しない状態になる。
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


def _theme_path_from_argv() -> Path:
    """--theme をパーサより先に読む。設定の既定値がテーマファイルに依存するため。"""
    argv = sys.argv[1:]
    for i, arg in enumerate(argv):
        if arg == "--theme" and i + 1 < len(argv):
            return Path(argv[i + 1])
        if arg.startswith("--theme="):
            return Path(arg.split("=", 1)[1])
    return Path("theme.yaml")


def pick_setting(yaml_value: Any, env_name: str, builtin: str | None = None) -> str | None:
    """設定1件の解決。優先順位: theme.yaml > 環境変数 > 組み込みの既定値。

    コマンドラインで明示した値は argparse がこの上からさらに上書きする。
    API キーだけは対象外（秘密は設定ファイルに書かせない。環境変数のみ）。
    """
    if yaml_value not in (None, ""):
        return str(yaml_value)
    return os.environ.get(env_name, builtin)


def load_config_defaults() -> dict[str, str | None]:
    """theme.yaml の session / models 節から引数の既定値を組み立てる。

    モデル名や言語のような「見た目ではない設定」も theme.yaml に置けるように
    する（環境変数を並べるより1つのファイルで見渡せる方がよい、という要望）。
    書かなかった項目は従来どおり環境変数 → 組み込みの既定値。
    """
    from thoughtspace.theme import load_theme

    path = _theme_path_from_argv()
    theme = load_theme(path if path.exists() else SCRIPT_DIR / path)
    session = theme.get("session")
    session = session if isinstance(session, dict) else {}
    models = theme.get("models")
    models = models if isinstance(models, dict) else {}

    lang = pick_setting(session.get("lang"), "THOUGHTSPACE_LANG", "ja")
    if lang not in ("ja", "en"):
        lang = "ja"
    effort = pick_setting(
        session.get("reasoning_effort"), "OPENAI_REALTIME_EFFORT", DEFAULT_REASONING_EFFORT
    )
    if effort not in REASONING_EFFORTS:
        effort = DEFAULT_REASONING_EFFORT
    # 完了通知（検索・資料の読み込みが届いたときの知らせ方）。
    # voice=読み上げ / chime=チャイムだけ（既定）/ none=無音。
    # none にしても吹き出し（notice）とカードの光は出るので、気付けなくはならない。
    announce_mode = pick_setting(session.get("announce_mode"), "ANNOUNCE_MODE", "chime")
    if announce_mode not in ("voice", "chime", "none"):
        announce_mode = "chime"
    # 説明図の描き分けの優先（mermaid=即席の show_diagram を主 /
    # svg=裏の作図役 draw_graphic を主）。機能が重複するので、どちらへ
    # 寄せるかを theme.yaml で選べるようにする（実際に要望された）。
    diagram_style = pick_setting(session.get("diagram_style"), "DIAGRAM_STYLE", "mermaid")
    if diagram_style not in ("mermaid", "svg"):
        diagram_style = "mermaid"
    # 音声フロントエンド。既定は realtime(gpt-realtime-2。画面と道具を使う
    # 共同作業の本来の相手。AI 自身がツールを呼べる)。live = GPT-Live
    # (全二重で自然だがツールは呼べない)、webrtc = サーバー・ブラウザ構成
    # (音声はブラウザ⇄OpenAI 直結)。
    frontend = pick_setting(session.get("frontend"), "NOEMIA_FRONTEND", "realtime")
    # GPT-Live(--frontend live / webrtc)が返事を始める早さ。low は相手が
    # 言い終えるまでよく待つ(realtime の semantic_vad eagerness=low と同じ
    # 趣旨。相手の発話の切れ目で喋り出す・割り込みにくい、の対策)。
    speech_eagerness = pick_setting(
        session.get("speech_eagerness"), "NOEMIA_SPEECH_EAGERNESS", "low")
    if speech_eagerness not in ("low", "medium", "high"):
        speech_eagerness = "low"
    if frontend not in ("realtime", "live", "webrtc"):
        frontend = "live"
    # 会議への参加のしかた（voice / text / silent。--participation）。
    participation = pick_setting(
        session.get("participation"), "NOEMIA_PARTICIPATION", "voice")
    if participation not in ("voice", "text", "silent"):
        participation = "voice"
    # 沈黙の継ぎ穂（§1.5.7）。ユーザーも AI も黙ったままこの秒数が過ぎたら
    # AI から短く話を継ぐ。0 で無効。
    try:
        silence_prompt_sec = float(
            pick_setting(session.get("silence_prompt_sec"), "SILENCE_PROMPT_SEC", "12") or 0
        )
    except (TypeError, ValueError):
        silence_prompt_sec = 12.0
    return {
        "frontend": frontend,
        "participation": participation,
        "silence_prompt_sec": str(silence_prompt_sec),
        "model": pick_setting(session.get("model"), "OPENAI_REALTIME_MODEL", DEFAULT_MODEL),
        "lang": lang,
        "reasoning_effort": effort,
        "announce_mode": announce_mode,
        "extract_model": pick_setting(models.get("extract"), "THOUGHTSPACE_MODEL"),
        "document_model": pick_setting(models.get("document"), "DOCUMENT_MODEL", "gpt-5.4-mini"),
        "summary_model": pick_setting(models.get("summary"), "SUMMARY_MODEL", "gpt-5.4-mini"),
        "search_model": pick_setting(models.get("search"), "SEARCH_MODEL", "gpt-5.4-mini"),
        # save_document（「まとめをノートに」等）は成果物がそのまま残るので、
        # 裏方で唯一、既定から上位モデルを使う（mini にしない）。
        "write_model": pick_setting(models.get("write"), "WRITE_MODEL", "gpt-5.4"),
        # consult_expert（裏の相談役）。深い推論なので上位モデルが既定。
        # さらに上（gpt-5.6 等）が使えるアカウントでは theme.yaml の
        # models.reasoner か --reasoner-model で差し替える。
        "reasoner_model": pick_setting(
            models.get("reasoner"), "REASONER_MODEL", "gpt-5.4"
        ),
        # 影の思考層（ShadowBridge。発話ごとに画面込みで深く考える常駐の裏方）。
        # 深さを上げたければ models.shadow で gpt-5.6 等へ。
        "shadow_model": pick_setting(
            models.get("shadow"), "SHADOW_MODEL", "gpt-5.4"
        ),
        # 深い抽出（議論の底の論点を掘る第2層）。頻度が低いので上位モデル。
        "insight_model": pick_setting(
            models.get("insight"), "INSIGHT_MODEL", "gpt-5.4"
        ),
        # draw_graphic（裏の作図役・SVG）。空間配置と見た目の質はモデルの
        # 力量が直接出るので上位モデルが既定。さらに上（gpt-5.6 等）が
        # 使えるアカウントでは models.artist か --artist-model で差し替える
        # （裏で走るので、遅いモデルにしても会話は止まらない）。
        "artist_model": pick_setting(
            models.get("artist"), "ARTIST_MODEL", "gpt-5.4"
        ),
        "diagram_style": diagram_style,
        # GPT-Live（--frontend live / webrtc）の音声モデル。他の裏方と同じく
        # theme.yaml（models.live）でも指定できる。新しい版（gpt-live-1.1 等）
        # はここを書き換えるだけで切り替わる。
        "live_model": pick_setting(models.get("live"), "NOEMIA_LIVE_MODEL", "gpt-live-1"),
        "speech_eagerness": speech_eagerness,
    }


def parse_args() -> argparse.Namespace:
    config = load_config_defaults()
    parser = argparse.ArgumentParser(
        description="Talk with a Japanese OpenAI Realtime voice agent from macOS."
    )
    parser.add_argument("--model", default=config["model"])
    # 声の既定は theme.yaml の voices 節が持つ（apply_theme_voices）。
    parser.add_argument("--voice", default=os.environ.get("OPENAI_REALTIME_VOICE", DEFAULT_VOICE))
    # 音声フロントエンドの切り替え。既定は realtime（gpt-realtime-2）。
    # realtime = gpt-realtime-2 は評価実験・投稿時の構成そのままの再現用
    # （run_agent の経路は従来のまま温存）。live は GPT-Live API の並列実装
    # （live_frontend.py。翻訳シム方式で、realtime 経路には触れない）。
    parser.add_argument(
        "--frontend",
        default=config["frontend"],
        choices=["realtime", "live", "webrtc"],
        help="音声フロントエンド。realtime=gpt-realtime-2（既定。AI 自身が"
             "検索・資料・図表などのツールを呼べる）/ "
             "live=GPT-Live API を Python 音声で（全二重で自然。ツールは呼べない）/ "
             "webrtc=GPT-Live をブラウザ音声で（サーバー・ブラウザ構成。"
             "エコーはブラウザの AEC が処理。会話音声は replay.wav に残らない）"
             "（theme.yaml の session.frontend / NOEMIA_FRONTEND でも指定可）",
    )
    parser.add_argument(
        "--live-model", default=config["live_model"],
        help="--frontend live / webrtc で使うモデル（既定 gpt-live-1。theme.yaml の models.live / NOEMIA_LIVE_MODEL でも指定可。新しい版は gpt-live-1.1 等）",
    )
    # 声の既定は theme.yaml の voices.live でも指定できる（apply_theme_voices）。
    # 会話中はヘッダの声メニュー（set_voice → セッション張り直し）でも変えられる。
    parser.add_argument(
        "--live-voice", default=os.environ.get("NOEMIA_LIVE_VOICE", "marin"),
        help="--frontend live/webrtc で使う声（Realtime の声とは別体系。既定 marin。"
             "marin/cedar/alloy/ash/ballad/coral/echo/sage/shimmer/verse）",
    )
    parser.add_argument(
        "--speech-eagerness", default=config["speech_eagerness"],
        choices=["low", "medium", "high"],
        help="--frontend live/webrtc で返事を始める早さ（GPT-Live の speech_eagerness。"
             "既定 low=相手が言い終えるまでよく待つ。theme.yaml の "
             "session.speech_eagerness / NOEMIA_SPEECH_EAGERNESS でも指定可）",
    )
    parser.add_argument(
        "--live-backend", default=os.environ.get("NOEMIA_LIVE_BACKEND", ""),
        help="--frontend live で responses 委譲に使う上位モデル"
             "（例: gpt-5.6-luna。中身の生成を OpenAI 側で委譲し、"
             "gpt-live-1 は口として喋る）。空なら client 委譲（既定）",
    )
    parser.add_argument(
        "--participation",
        default=config["participation"],
        choices=["voice", "text", "silent"],
        help="会議への参加のしかた。voice=声で発言（既定）/ text=声を出さず"
             "テキストでだけ発言（字幕・左パネル・--chat-file・--chat-zoom へ）/ "
             "silent=一切発言せず、地図・要点・参照事例の整理だけをする。"
             "text/silent は --frontend realtime で動く（live は音声専用なので"
             "自動で realtime に切り替わる）。theme.yaml の session.participation / "
             "NOEMIA_PARTICIPATION でも指定可",
    )
    parser.add_argument(
        "--chat-file", default="",
        help="--participation text のとき、AI の発言を1行ずつ追記するファイル"
             "（別のツールで Slack/Teams 等へ流す用）",
    )
    parser.add_argument(
        "--chat-zoom", action="store_true",
        help="--participation text のとき、AI の発言を Zoom のチャット窓に貼り付けて"
             "送る（macOS の UI 自動化。Zoom のチャット窓を開いて入力欄にフォーカスを"
             "置いておく。アクセシビリティの許可が要る。実験的）",
    )
    parser.add_argument("--prompt", type=Path, default=None,
                        help="人格プロンプト。省略時は prompt_{lang}.txt")
    parser.add_argument(
        "--theme",
        type=Path,
        default=Path("theme.yaml"),
        help="画面テーマ（フォント・色・サイズ）の設定ファイル",
    )
    parser.add_argument(
        "--lang",
        default=config["lang"],
        choices=["ja", "en"],
        help="会話・抽出・画面の言語。en にすると全てが英語になる",
    )
    parser.add_argument(
        "--announce-mode",
        default=config["announce_mode"],
        choices=["voice", "chime", "none"],
        help="検索・読み込みの完了の知らせ方。voice=読み上げ / chime=チャイム / "
             "none=無音（どれでも吹き出しとカードの光は出る）",
    )
    parser.add_argument(
        "--silence-prompt-sec",
        type=float,
        default=float(config["silence_prompt_sec"] or 0),
        help="ユーザーも AI も黙ったままこの秒数が過ぎたら、AI の側から短く話を継ぐ"
             "（既定 12。0 で無効。theme.yaml の session.silence_prompt_sec でも指定可）",
    )
    parser.add_argument("--transcription-model", default="gpt-4o-mini-transcribe")
    parser.add_argument("--vad-threshold", type=float, default=0.5)
    parser.add_argument("--silence-ms", type=int, default=700)
    parser.add_argument(
        "--condition",
        # c2（可視化を見るだけ）は 3 条件案の名残。本実験は C1/C3 の 2 条件で、
        # c2 を選ぶと「カードが出ない」を不具合と取り違える（実際に起きた）ため
        # 選択不可にしてある。実装は残っているので、使うときはここへ戻す。
        choices=["c1", "c3"],
        default="c3",
        help="評価実験の条件。c1=音声＋書き起こしのみ / "
        "c3=フル（既定）。文字サイズ等の theme.yaml は共通",
    )
    parser.add_argument(
        "--participant",
        default="",
        help="評価実験の被験者ID（P01 等）。--condition とあわせて "
        "summary.md / thoughtspace.json / log.md に実験記録として残る",
    )
    parser.add_argument(
        "--topic-id",
        default="",
        help="評価実験の議題ID（X / Y / Z 等）。同上",
    )
    parser.add_argument(
        "--countdown",
        type=float,
        default=None,
        metavar="MIN",
        help="ヘッダの時計を指定した分数からのカウントダウンにする（例: 10）。"
        "0 になると 0:00 のまま赤くなる。実験セッション（--condition 等の指定時）"
        "では自動で 10 分になる。未指定・0 以下なら従来の経過時間表示",
    )
    parser.add_argument(
        "--echo-cancel",
        choices=["off", "half", "aec"],
        default="off",
        help="内蔵マイク＋スピーカーで AI の声を拾ってしまう問題（エコー）への"
        "対策。off=なし（既定。ヘッドセット向け） / half=半二重（AI の声が"
        "鳴っている間マイクを閉じる。確実だが声での割り込み不可） / "
        "aec=speexdsp のエコーキャンセル（全二重のまま。要 brew install "
        "speexdsp && pip install speexdsp。無ければ off で続行）",
    )
    parser.add_argument(
        "--mic",
        default="",
        help="起動時に使うマイクデバイス（名前の部分一致か番号。例: 'BlackHole 2ch'）。"
        "Zoom 参加の配線用。省略時は OS の既定（画面のメニューでも切り替え可）",
    )
    parser.add_argument(
        "--speaker",
        default="",
        help="起動時に使うスピーカーデバイス（名前の部分一致か番号。"
        "例: 'BlackHole 16ch'）。Zoom 参加の配線用。省略時は OS の既定",
    )
    parser.add_argument(
        "--turn-detection",
        choices=["server_vad", "semantic_vad"],
        default="server_vad",
        help="発話の切れ目の検出方法。semantic_vad は無音の長さではなく"
        "「言い終えたか」で判断するので、考えながら話す相手に割り込みにくい",
    )
    parser.add_argument(
        "--reasoning-effort",
        default=config["reasoning_effort"],
        choices=list(REASONING_EFFORTS),
        help="音声モデルの推論量。会話中も画面のスイッチで低/中/高に切り替えられる",
    )
    parser.add_argument("--safety-identifier", default="local-macos-japanese-agent")
    parser.add_argument("--verbose", action="store_true")

    ui = parser.add_argument_group("NoemaScape")
    ui.add_argument(
        "--no-ui",
        dest="ui",
        action="store_false",
        help="音声のみで起動し、可視化サーバを立ち上げない",
    )
    ui.add_argument("--ui-host", default="127.0.0.1")
    ui.add_argument("--ui-port", type=int, default=8765)
    ui.add_argument(
        "--no-browser",
        dest="open_browser",
        action="store_false",
        help="起動時にブラウザを自動で開かない",
    )
    # 既定値は thoughtspace.extractor 側に持たせ、ここでは None を「未指定」として渡す。
    # モデル名を2箇所に書かないため。
    ui.add_argument(
        "--extract-model",
        default=config["extract_model"],
        metavar="MODEL",
        help="概念抽出に使うモデル（音声モデルとは別。既定: gpt-5.4-mini）",
    )
    ui.add_argument(
        "--document",
        action="append",
        metavar="PATH_OR_URL",
        help="会話の前提として読み込む資料。複数指定可。URL でもローカルファイルでも可",
    )
    ui.add_argument(
        "--document-model",
        default=config["document_model"],
        help="資料の要旨づくりに使うモデル",
    )
    ui.add_argument(
        "--sessions",
        default=str(SCRIPT_DIR / "sessions"),
        help="セッションの保存先ディレクトリ",
    )
    ui.add_argument(
        "--resume",
        metavar="PATH",
        help="保存したセッションの続きから始める（'last' で直近を自動選択）",
    )
    ui.add_argument(
        "--summary-model",
        default=config["summary_model"],
        help="終了時の要約に使うモデル",
    )
    ui.add_argument(
        "--write-model",
        default=config["write_model"],
        help="save_document（「ノートにまとめて」等のファイル作成）に使うモデル。"
        "成果物がそのまま残るので、既定は上位モデル（gpt-5.4）",
    )
    ui.add_argument(
        "--reasoner-model",
        default=config["reasoner_model"],
        help="consult_expert（裏の相談役。深い推論を effort high で考えさせる）に"
        "使うモデル。既定 gpt-5.4。gpt-5.6 等が使えるならここで差し替える",
    )
    ui.add_argument(
        "--insight-model",
        default=config["insight_model"],
        help="深い抽出（数分に一度、議論の底の論点＝暗黙の前提・対立軸・未検討の"
        "問いを掘り出す第2層）に使うモデル。既定 gpt-5.4",
    )
    ui.add_argument(
        "--artist-model",
        default=config["artist_model"],
        help="draw_graphic（裏の作図役。SVG の説明図を描く）に使うモデル。"
        "既定 gpt-5.4。図の質を上げたければ gpt-5.6 等の上位モデルを推奨",
    )
    ui.add_argument(
        "--diagram-style",
        default=config["diagram_style"],
        choices=["mermaid", "svg"],
        help="説明図の描き分けの優先。mermaid=即席の show_diagram を主（既定）/ "
        "svg=裏の作図役 draw_graphic を主。theme.yaml の session.diagram_style でも指定可",
    )
    ui.add_argument(
        "--no-search",
        dest="search",
        action="store_false",
        help="ウェブ検索ツールを AI に渡さない",
    )
    ui.add_argument(
        "--no-shadow",
        dest="shadow",
        action="store_false",
        help="影の思考層（発話ごとに上位モデルが画面込みで深く考え、思考メモを"
             "文脈へ差し込む常駐の裏方）を無効にする",
    )
    ui.add_argument(
        "--shadow-model",
        default=config["shadow_model"],
        help="影の思考層のモデル。既定 gpt-5.4（深さ重視なら gpt-5.6 等を推奨。"
             "theme.yaml の models.shadow でも指定可）",
    )
    ui.add_argument(
        "--no-auto-related",
        dest="auto_related",
        action="store_false",
        help="話題が変わったときの関連研究の自動検索を止める（AI からの検索は残る）",
    )
    ui.add_argument(
        "--search-model",
        default=config["search_model"],
        help="ウェブ検索に使うモデル",
    )
    ui.add_argument(
        "--extract-effort",
        default="low",
        choices=["none", "low", "medium", "high"],
        help="抽出モデルの reasoning effort。none が最速",
    )
    ui.add_argument(
        "--orbital-port",
        default=None,
        help="Orbital2 のシリアルポート（例: /dev/cu.SLAB_USBtoUART）。"
             "未指定なら自動検出（見つからなければ黙って無効）",
    )
    ui.add_argument(
        "--no-orbital",
        dest="orbital",
        action="store_false",
        help="Orbital2（ダイヤル＋ジョイスティック）での地図操作を無効にする",
    )
    ui.add_argument(
        "--record",
        action="store_true",
        help="評価実験用のセッション完全記録。画面へ流れた全メッセージ"
             "（replay.jsonl）とステレオ音声（replay.wav。左=人間、右=AI）を"
             " sessions/<開始時刻>/ に保存する。再生は replay_session.py",
    )
    return parser.parse_args()


def apply_theme_voices(args: argparse.Namespace) -> None:
    """theme.yaml の voices.agent で AI の声を上書きする（未指定なら現状どおり）。

    通知の声（voices.announcer）は setup_thoughtspace 側で読む。ここで agent だけ
    先に反映するのは、session の voice は接続時の session.update で決まり、
    UI 無し（--no-ui）でも効くべきだから。
    """
    from thoughtspace.theme import load_theme

    theme = load_theme(args.theme if args.theme.exists() else SCRIPT_DIR / args.theme)
    voices = theme.get("voices") if isinstance(theme.get("voices"), dict) else {}
    if voices.get("agent"):
        args.voice = str(voices["agent"])
    # GPT-Live 系（--frontend live / webrtc）の声。Realtime とは別体系なので
    # 別のキー（voices.live）で持つ。--live-voice より優先（voices.agent と同じ流儀）。
    if voices.get("live"):
        args.live_voice = str(voices["live"])


def main() -> int:
    args = parse_args()
    # 実験条件や議題を指定したのに被験者IDが無いと、後から試行を照合できない
    # （警告して続行にしていたが、そのまま実施されて記録が「被験者 -」になる
    # 事故が起きるため、起動前に止める）。
    if (args.condition != "c3" or args.topic_id) and not args.participant:
        print(
            "[実験] --condition / --topic-id を指定するときは --participant"
            "（被験者ID）も指定してください。例:\n"
            f"  python3 noemia.py --condition {args.condition}"
            f"{' --topic-id ' + args.topic_id if args.topic_id else ''}"
            " --participant P01",
            file=sys.stderr,
        )
        return 2
    # 実験条件 C1/C2 は「関連情報の自動提示」を持たない（C3 との差分そのもの）。
    # 検索と自動関連検索をここでまとめて落とす。
    if args.condition != "c3":
        args.search = False
        args.auto_related = False
        args.shadow = False
    apply_theme_voices(args)
    # 会議への参加のしかた（--participation）。text/silent は Realtime API の
    # text モダリティ・create_response に依存するので realtime 経路だけ。
    # 完了通知の音は --speaker（BlackHole）経由で会議に流れてしまうので止める。
    # silent では「AI から喋り出す」仕組み（影の思考層・沈黙の継ぎ穂）も
    # 動かさない（応答は作られないが、文脈だけ育てても無駄になる）。
    participation = getattr(args, "participation", "voice") or "voice"
    if participation != "voice":
        if getattr(args, "frontend", "realtime") != "realtime":
            print(f"[参加] --participation {participation} は realtime 経路で動かします"
                  f"（--frontend {args.frontend} は音声専用）", file=sys.stderr)
            args.frontend = "realtime"
        args.announce_mode = "none"
    if participation == "silent":
        args.shadow = False
        args.silence_prompt_sec = 0.0
    try:
        frontend = getattr(args, "frontend", "realtime")
        if frontend == "live":
            # GPT-Live 経路は完全に別モジュール（遅延 import）。realtime の
            # 経路（run_agent）はバイト単位で従来のまま。
            from live_frontend import run_live_agent

            asyncio.run(run_live_agent(args))
        elif frontend == "webrtc":
            from live_frontend import run_webrtc_agent

            asyncio.run(run_webrtc_agent(args))
        else:
            asyncio.run(run_agent(args))
    except KeyboardInterrupt:
        return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
