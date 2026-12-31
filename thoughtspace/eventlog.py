"""セッション中の出来事を時刻付きで記録するログ（Markdown）。

書き先は2つ:

1. `sessions/<開始時刻>/log.md` — セッション開始時から**追記**する。
   終了時にまとめて書くのではないので、途中で落ちても記録は残る。
2. stdout — 同じ行をそのまま流す（echo=False の行はファイルのみ。
   発話のように、コンソールに別の形でライブ表示されているものが対象）。

形式は Markdown。日付は冒頭の見出しにだけ書き、各行は時刻のみ:

    # 出来事ログ（2026-08-03 13:56:04 開始）

    - 13:56:04 **[セッション]** 開始: http://127.0.0.1:8765
    - 13:56:45 **[発話]** あなた: …

人がそのまま読むためのログであって、機械可読性（JSON 等）は狙わない。
復元は thoughtspace.json の役目。
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from pathlib import Path
from typing import IO


class EventLog:
    """時刻付きの1行ログ。ファイルに追記し、stdout にも同じ行を流す。

    ファイルが開けなくても止まらない（ログのために会話を落とさない）。
    書き込みは行ごとに flush する。突然の終了でも書いた行までは残る。
    """

    def __init__(self, path: Path | None, echo: bool = True, header: str = "") -> None:
        self._path = path
        self._echo = echo
        # 新しいファイルの冒頭にだけ書く見出し。日付はここに1回だけ。
        self._header = header
        self._file: IO[str] | None = None
        self._failed = False
        # タグごとの件数。終了時に log_counts() が「集計」行として書く
        # （評価実験の分析で、注視・共同注視・ピン・開いた…の回数を
        # ひと目で見られるように）。
        self._counts: Counter[str] = Counter()

    def log(self, tag: str, text: str, echo: bool | None = None) -> None:
        self._counts[tag] += 1
        clean = str(text).replace("\n", " ").strip()
        line = f"- {time.strftime('%H:%M:%S')} **[{tag}]** {clean}"
        if self._echo and (echo if echo is not None else True):
            print(line, flush=True)
        handle = self._open()
        if handle is not None:
            try:
                handle.write(line + "\n")
                handle.flush()
            except OSError:
                self._failed = True
                self._file = None

    def counts(self) -> dict[str, int]:
        """タグごとの件数（多い順）。summary.md などへの転記用。"""
        return dict(self._counts.most_common())

    def log_counts(self) -> None:
        """イベント回数の集計を1行で書く。セッション終了時（close の前）に呼ぶ。

        Ctrl-C でも通る場所（AsyncExitStack の callback）から呼ばれるので、
        途中で落ちたセッションにも集計は残る。"""
        if not self._counts:
            return
        items = " / ".join(
            f"{tag} {count}回" for tag, count in self._counts.most_common()
        )
        self.log("集計", items)

    def close(self) -> None:
        if self._file is not None:
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None

    def _open(self) -> IO[str] | None:
        if self._file is not None or self._failed or self._path is None:
            return self._file
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fresh = not self._path.exists() or self._path.stat().st_size == 0
            self._file = open(self._path, "a", encoding="utf-8")
            if fresh and self._header:
                self._file.write(self._header.rstrip("\n") + "\n\n")
                self._file.flush()
        except OSError as exc:
            self._failed = True
            print(f"[log] 書けません: {exc}", file=sys.stderr)
        return self._file
