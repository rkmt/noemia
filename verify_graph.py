#!/usr/bin/env python3
"""保存済みセッションの transcript.md から議論のグラフを再構築し、見やすさを検証する。

    python3 verify_graph.py sessions/20260816-162024            # 保存済みの graph で検証
    python3 verify_graph.py --rebuild sessions/20260816-162024  # transcript から抽出し直す
    python3 verify_graph.py --latest 3                           # 新しい順に3件
    python3 verify_graph.py --rebuild --latest 3

2つの段からなる:

1. **グラフの構築**。既定では sessions/<dir>/thoughtspace.json（セッション終了時の
   export_state）をそのまま使う。`--rebuild` を付けると、transcript.md の発話を
   本番と同じ刻み（HISTORY_SIZE の窓・TRIGGER_CHARS で発火・ユーザー発話の確定で
   即時発火）で ConceptExtractor に流し、Thoughtspace を組み立て直す。
   抽出は Responses API を呼ぶ（OPENAI_API_KEY が要る・数分かかる）。結果は
   sessions/<dir>/.graph_replay.json にキャッシュされ、transcript が変わらない限り
   再実行は無料で即座に終わる。

2. **見やすさの検証**。組み上がったグラフを node verify_layout.js に渡し、
   4つの表示モードで実物の配置アルゴリズムを実行して、ラベルの重なり・
   縦横比・縮尺を検査する。

抽出のたびに減衰・削除が走るので、--rebuild は「会話の終わりに地図がどう
なっているか」を本番と同じ力学で再現する。thoughtspace.json との違いは、
プロンプトや graph.py を**いま**の版で試せること（プロンプト調整の A/B に使う）。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from thoughtspace.engine import HISTORY_SIZE, TRIGGER_CHARS  # noqa: E402
from thoughtspace.extractor import ConceptExtractor  # noqa: E402
from thoughtspace.graph import Thoughtspace  # noqa: E402

# transcript.md の発話行。例: **あなた**（16:20:32）: ジローの計算法って…
UTTERANCE_RE = re.compile(r"^\*\*(.+?)\*\*（(\d{2}:\d{2}:\d{2})）: (.*)$")
USER_NAMES = {"あなた", "You", "ユーザー", "User"}


def parse_transcript(path: Path) -> list[tuple[str, str]]:
    """transcript.md → [(role, text)]。role は user / assistant。"""
    utterances: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = UTTERANCE_RE.match(line.strip())
        if not m:
            continue
        speaker, _ts, text = m.groups()
        if not text.strip():
            continue
        role = "user" if speaker in USER_NAMES else "assistant"
        utterances.append((role, text.strip()))
    return utterances


def transcript_fingerprint(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


async def rebuild_graph(session_dir: Path, verbose: bool = False) -> dict | None:
    """transcript.md から本番と同じ刻みで抽出を回し、export_state を返す。"""
    transcript_path = session_dir / "transcript.md"
    if not transcript_path.exists():
        print(f"[skip] {session_dir.name}: transcript.md が無い")
        return None

    cache_path = session_dir / ".graph_replay.json"
    fingerprint = transcript_fingerprint(transcript_path)
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("fingerprint") == fingerprint and "graph" in cached:
                print(f"[cache] {session_dir.name}: 再構築済み（transcript 不変）")
                return cached
        except (json.JSONDecodeError, OSError):
            pass

    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        print("[error] --rebuild には OPENAI_API_KEY が要る（.env を source する）")
        return None

    utterances = parse_transcript(transcript_path)
    if not utterances:
        print(f"[skip] {session_dir.name}: 発話が読めない")
        return None

    graph = Thoughtspace()
    history: list[tuple[str, str]] = []
    pending = 0
    calls = 0

    def window() -> str:
        speaker = {"user": "ユーザー", "assistant": "アシスタント"}
        return "\n".join(f"{speaker[r]}: {t}" for r, t in history[-HISTORY_SIZE:])

    async with ConceptExtractor(api_key, verbose=verbose) as extractor:
        for i, (role, text) in enumerate(utterances):
            history.append((role, text))
            pending += len(text)
            # 本番の発火条件の再現: 40字たまる、またはユーザー発話の確定。
            # （アイドル発火は実時間が無いので、ユーザー確定の即時発火が代役）
            if pending < TRIGGER_CHARS and role != "user" and i != len(utterances) - 1:
                continue
            pending = 0
            data = await extractor.extract(
                window(), graph.known_labels(), graph.summary_lines[-12:]
            )
            calls += 1
            if data is not None:
                graph.apply_extraction(data)
            if calls % 10 == 0:
                print(f"  … {session_dir.name}: 抽出 {calls} 回 / 発話 {i + 1}/{len(utterances)} "
                      f"(ノード {len(graph.nodes)})")

    result = {
        "fingerprint": fingerprint,
        "source": "transcript-rebuild",
        "extract_calls": calls,
        "graph": graph.export_state(),
    }
    cache_path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print(f"[done] {session_dir.name}: 抽出 {calls} 回 → ノード {len(graph.nodes)} / "
          f"エッジ {len(graph.edges)}（{cache_path.name} に保存）")
    return result


def pick_sessions(args: argparse.Namespace) -> list[Path]:
    sessions_dir = ROOT / "sessions"
    if args.sessions:
        return [Path(s) for s in args.sessions]
    dirs = sorted(
        d for d in sessions_dir.iterdir()
        if d.is_dir() and (d / "transcript.md").exists()
    )
    if args.latest:
        dirs = dirs[-args.latest:]
    return dirs


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sessions", nargs="*", help="sessions/ のディレクトリ")
    parser.add_argument("--latest", type=int, default=0, help="新しい順に N 件")
    parser.add_argument("--rebuild", action="store_true",
                        help="transcript.md から抽出し直す（API を使う・キャッシュあり）")
    parser.add_argument("--modes", default="network,mindmap,right,cluster")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    targets = pick_sessions(args)
    if not targets:
        print("検証対象のセッションが無い")
        return 1

    layout_targets: list[str] = []
    for session_dir in targets:
        if args.rebuild:
            result = asyncio.run(rebuild_graph(session_dir, verbose=args.verbose))
            if result is None:
                continue
            layout_targets.append(str(session_dir / ".graph_replay.json"))
        else:
            state = session_dir / "thoughtspace.json"
            if not state.exists():
                print(f"[skip] {session_dir.name}: thoughtspace.json が無い"
                      "（--rebuild なら transcript から作れる）")
                continue
            layout_targets.append(str(state))

    if not layout_targets:
        print("検証できるグラフが無い")
        return 1

    cmd = ["node", str(ROOT / "verify_layout.js"), f"--modes={args.modes}", *layout_targets]
    print(f"\n== 見やすさの検証（verify_layout.js・{len(layout_targets)} 件） ==", flush=True)
    proc = subprocess.run(cmd, cwd=str(ROOT))
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
