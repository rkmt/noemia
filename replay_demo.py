#!/usr/bin/env python3
"""台本の会話を再生して Thoughtspace だけを動かす確認用ツール。

マイクも Realtime API も使わず、音声側が流すのと同じ形のイベントを
エンジンのキューに直接投げる。抽出プロンプトやレイアウトを調整するとき、
毎回しゃべらずに反復できるようにするためのもの。

    python3 replay_demo.py

発話は1文字ずつ流れるので、「発話の途中でグラフが育つ」挙動もそのまま再現される。
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import sys
import webbrowser

from noemia import SessionControl
from thoughtspace import (
    ConceptExtractor,
    Thoughtspace,
    ThoughtspaceEngine,
    ThoughtspaceServer,
)

# (話者, 発話) の台本。仕様書にある GUI / Memex / AI エージェントの例に沿わせてある。
SCRIPT: list[tuple[str, str]] = [
    ("user", "今日はインターフェースの歴史の話をしたいんだけど、GUIってそもそもXerox PARCから始まったんだよね。"),
    ("assistant", "はい。1970年代の Alto と Smalltalk 環境が原型です。Alan Kay たちが直接操作の考え方を作りました。"),
    ("user", "その前にヴァネヴァー・ブッシュのMemexがあったよね。あれは記憶の外部化という発想だったと思う。"),
    ("assistant", "そうですね。Memex は関連付けを辿る装置で、ハイパーテキストの源流とされています。"),
    ("user", "そう考えると、いまのAIエージェントも同じ系譜にある気がするんだけど、決定的に違うのは何だろう。"),
    ("assistant", "GUIは操作の対象が画面上に固定されていました。エージェントでは対象が対話の中で生成されます。"),
    ("user", "つまり、道具を見るんじゃなくて、一緒に見ている対象があるということかな。それが共有思考空間だと思う。"),
    ("assistant", "その整理だと、会話的インターフェースは入口にすぎず、本体は共有される作業空間になりますね。"),
    ("user", "ただ、本当にそれが認知の助けになるのかは分からない。飾りになる危険もある。"),
    # 列挙の再生。要点の箇条書きが「ひとつめ」「ふたつめ」に合わせて光るかを見る。
    ("user", "共有思考空間を実際に作るとして、難しいのはどのあたりだと思う。"),
    (
        "assistant",
        "課題は3つあると思います。ひとつめは応答の遅延です。地図が会話に追いつかないと、"
        "見ている意味がなくなります。ふたつめは情報の量です。全部を出すと読めなくなるので、"
        "何を捨てるかが要ります。みっつめは評価の難しさで、本当に思考を助けたのかを"
        "測る方法がまだありません。",
    ),
]

CHARS_PER_SECOND = 13.0


async def replay(utterances: asyncio.Queue, speed: float) -> None:
    delay = 1.0 / (CHARS_PER_SECOND * speed)
    for role, text in SCRIPT:
        for index in range(1, len(text) + 1):
            await asyncio.sleep(delay)
            utterances.put_nowait({"role": role, "text": text[:index], "final": False})
        utterances.put_nowait({"role": role, "text": text, "final": True})
        speaker = "あなた" if role == "user" else "エージェント"
        print(f"{speaker}: {text}")
        await asyncio.sleep(0.9 / speed)


async def main(args: argparse.Namespace) -> int:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("OPENAI_API_KEY is not set.", file=sys.stderr)
        return 1

    graph = Thoughtspace()
    stop = asyncio.Event()

    async with contextlib.AsyncExitStack() as stack:
        model_override = {"model": args.extract_model} if args.extract_model else {}
        extractor = await stack.enter_async_context(
            ConceptExtractor(api_key, effort=args.extract_effort, verbose=True, **model_override)
        )
        # 音声セッションが無いので Realtime へは何も送られないが、注視の受け口と
        # 参照事例の表示は本番と同じ経路で動く。UI の調整をマイク無しで回せる。
        control = SessionControl(
            "low", "（再生ツール）", graph, verbose=args.verbose
        )
        server = ThoughtspaceServer(
            graph,
            args.ui_host,
            args.ui_port,
            verbose=args.verbose,
            on_client_message=control.handle,
            state_providers=(control.state, lambda: engine.initial_messages()),
        )
        await server.start()
        stack.push_async_callback(server.stop)
        control.bind(server.broadcast)

        engine = ThoughtspaceEngine(
            graph,
            extractor,
            server.broadcast,
            verbose=True,
            on_extraction=control.push_instructions,
        )
        utterances: asyncio.Queue = asyncio.Queue(maxsize=256)

        print(f"Shared Thoughtspace: {server.url}")
        if args.open_browser:
            webbrowser.open(server.url)
        # ブラウザが繋がる前に台本が進むと最初の数手が見えないので、少し待つ。
        await asyncio.sleep(args.warmup)

        engine_task = asyncio.create_task(engine.run(utterances, stop))
        await replay(utterances, args.speed)

        print("\n台本を再生しきりました。")
        stats = graph.stats()
        print(f"nodes={stats['nodes']} edges={stats['edges']} main_topic={graph.main_topic!r}")

        if args.hold:
            print("Ctrl-C で終了します（ブラウザで結果を確認できます）。")
            with contextlib.suppress(asyncio.CancelledError, KeyboardInterrupt):
                await asyncio.sleep(args.hold)

        stop.set()
        engine_task.cancel()
        await asyncio.gather(engine_task, return_exceptions=True)
    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--speed", type=float, default=1.0, help="再生速度の倍率")
    parser.add_argument("--warmup", type=float, default=1.5, help="開始前の待ち秒数")
    parser.add_argument("--hold", type=float, default=600, help="再生後に接続を保つ秒数")
    parser.add_argument("--ui-host", default="127.0.0.1")
    parser.add_argument("--ui-port", type=int, default=8765)
    parser.add_argument("--no-browser", dest="open_browser", action="store_false")
    parser.add_argument("--extract-model", default=os.environ.get("THOUGHTSPACE_MODEL"))
    parser.add_argument(
        "--extract-effort", default="none", choices=["none", "low", "medium", "high"]
    )
    parser.add_argument("--verbose", action="store_true")
    return parser.parse_args()


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(parse_args())))
    except KeyboardInterrupt:
        raise SystemExit(0)
