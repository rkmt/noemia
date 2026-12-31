"""セッションの保存と復元。

会議室を出るように会話を終える。終わるときに、

- 何を話したか（書き起こし全文）
- 何が論じられたか（要約）
- 地図の状態（次回そのまま続けるため）
- 次回の頭出しに使う短い引き継ぎ文

をディレクトリにまとめて残す。

引き継ぎ文を別に作るのは、書き起こし全文を次回のプロンプトに入れられないため。
長い会話をそのまま持ち込むと文脈を食い潰すので、要点だけに畳んで渡す。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

import aiohttp

RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_SUMMARY_MODEL = "gpt-5.4-mini"
REQUEST_TIMEOUT = 90

SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "overview": {"type": "string"},
        "threads": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"},
                    "points": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["topic", "points"],
                "additionalProperties": False,
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "next_steps": {"type": "array", "items": {"type": "string"}},
        "briefing": {"type": "string"},
        "spoken_closing": {"type": "string"},
    },
    "required": [
        "title",
        "overview",
        "threads",
        "open_questions",
        "next_steps",
        "briefing",
        "spoken_closing",
    ],
    "additionalProperties": False,
}

SUMMARY_INSTRUCTIONS = """\
音声で行われた議論の記録を読み、セッションの締めくくりとしてまとめてください。

title: セッションの名前。20文字以内。
overview: 何を巡る議論だったか。3文以内。
threads: 論点ごとの整理。最大5件。points は各3件まで、1件30文字以内。
open_questions: answered されずに残った問い。最大4件。
next_steps: 次に話すとよさそうなこと。最大4件。

briefing: **次回このセッションを再開するときに読ませる引き継ぎ文**。
- 600文字以内。
- 「前回は〜を話した。〜で合意し、〜が未解決のまま」という形で、
  再開した人がすぐ続きから話せる密度で書く。
- 固有名詞と結論は落とさない。雑談や言い直しは落とす。

spoken_closing: **その場で読み上げる締めの言葉**。
- 2〜3文、120文字以内。話し言葉。
- 今日何を話したかと、次に何が残っているかに触れる。
- 「本日はありがとうございました」のような定型で終わらせない。

事実を作らないこと。記録に無いことは書かない。
"""


ENGLISH_OUTPUT = """

## 出力言語
この会話は英語で行われた。title・overview・threads・open_questions・next_steps・
briefing・spoken_closing の**すべてを英語で書くこと**。
spoken_closing はそのまま読み上げられる自然な話し言葉の英語にする。
"""


class SessionArchive:
    """セッションを要約してディレクトリに書き出す。"""

    def __init__(
        self,
        api_key: str,
        base_dir: Path,
        model: str = DEFAULT_SUMMARY_MODEL,
        verbose: bool = False,
        language: str = "ja",
        dir_suffix: str = "",
    ) -> None:
        self._api_key = api_key
        self._base_dir = base_dir
        self._model = model
        self._verbose = verbose
        self._language = language
        # ディレクトリ名の末尾（実験セッションでは "-P01-c1-X" のように
        # 被験者・条件・議題が付く。呼び出し側の stamp と揃えること）。
        self._dir_suffix = dir_suffix

    # ------------------------------------------------------------------
    async def summarize(
        self, transcript: list[tuple[str, str]], graph: Any
    ) -> dict[str, Any] | None:
        if not transcript:
            return None

        lines = [
            f"{'ユーザー' if entry[0] == 'user' else 'アシスタント'}: {entry[1]}"
            for entry in transcript
        ]
        concepts = "、".join(graph.known_labels(30)) or "（なし）"
        references = "、".join(r["title"] for r in graph.reference_list()[:12]) or "（なし）"
        pinned = "、".join(graph.pinned_highlights()) if hasattr(graph, "pinned_highlights") else ""
        payload = (
            f"# 書き起こし\n{chr(10).join(lines)}\n\n"
            f"# 地図に出ていた概念\n{concepts}\n\n"
            f"# 参照された事例\n{references}"
        )
        if pinned:
            payload += (
                f"\n\n# ユーザーがとくに重要とピンで印を付けた論点\n{pinned}\n"
                "（要約・論点・引き継ぎでは、これらを必ず拾うこと）"
            )

        body = {
            "model": self._model,
            "instructions": SUMMARY_INSTRUCTIONS
            + (ENGLISH_OUTPUT if self._language == "en" else ""),
            "input": payload,
            "reasoning": {"effort": "low"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "session_summary",
                    "schema": SUMMARY_SCHEMA,
                    "strict": True,
                }
            },
        }

        try:
            timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    RESPONSES_URL,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=body,
                ) as response:
                    raw = await response.text()
                    if response.status != 200:
                        self._warn(f"summary failed ({response.status}): {raw[:300]}")
                        return None
        except Exception as exc:
            self._warn(f"summary error: {exc}")
            return None

        data = json.loads(raw)
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    return json.loads(chunk["text"])
        return None

    # ------------------------------------------------------------------
    def session_dir(self, started_at: float) -> Path:
        """このセッションの保存先。save() と同じ開始時刻のスタンプで決まる。

        セッション中にファイルを書き出す機能（save_document）が、終了時の
        保存と同じディレクトリを先に使えるようにするための入口。
        """
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started_at)) + self._dir_suffix
        return self._base_dir / stamp

    def save(
        self,
        transcript: list[tuple[str, str]],
        graph: Any,
        summary: dict[str, Any] | None,
        started_at: float,
        diagrams: list[dict[str, str]] | None = None,
        images: dict[str, tuple[str, bytes]] | None = None,
        tables: list[dict[str, Any]] | None = None,
        graphics: list[dict[str, str]] | None = None,
        experiment: dict[str, str] | None = None,
        event_counts: dict[str, int] | None = None,
        ui_layout: str = "",
    ) -> Path:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(started_at)) + self._dir_suffix
        directory = self._base_dir / stamp
        directory.mkdir(parents=True, exist_ok=True)

        (directory / "transcript.md").write_text(
            self._render_transcript(transcript, started_at), encoding="utf-8"
        )
        # 開いて見た事例の画像（動画のサムネイル・ページの画面写真・図）。
        # summary.md から相対パスで参照する。
        names: dict[str, str] = {}
        if images:
            media_dir = directory / "media"
            media_dir.mkdir(exist_ok=True)
            for reference_id, (filename, payload) in images.items():
                (media_dir / filename).write_bytes(payload)
                names[reference_id] = filename
        # 作図役（draw_graphic）の SVG は実体を media/ に置き、summary.md
        # からは画像として参照する（mermaid と違いソースの転記では見えない）。
        graphic_files: list[tuple[str, str]] = []
        for number, graphic in enumerate(graphics or [], start=1):
            source = (graphic.get("svg") or "").strip()
            if not source:
                continue
            media_dir = directory / "media"
            media_dir.mkdir(exist_ok=True)
            filename = f"graphic-{number}.svg"
            (media_dir / filename).write_text(source, encoding="utf-8")
            graphic_files.append((graphic.get("title") or "", filename))
        (directory / "summary.md").write_text(
            self._render_summary(summary, graph, started_at, diagrams, names, tables,
                                 experiment=experiment, event_counts=event_counts,
                                 graphics=graphic_files),
            encoding="utf-8",
        )
        # 地図をそのまま持ち越すための状態。読むためではなく復元のためのファイル。
        (directory / "thoughtspace.json").write_text(
            json.dumps(
                {
                    "started_at": started_at,
                    "briefing": (summary or {}).get("briefing", ""),
                    "title": (summary or {}).get("title", ""),
                    # 評価実験の記録（--participant / --topic-id / --condition）。
                    # 実験セッションでないときは載せない（従来の形のまま）。
                    **({"experiment": experiment} if experiment else {}),
                    # 画面の表示モード（地図の描き方）。--resume で復元する。
                    **({"ui_layout": ui_layout} if ui_layout else {}),
                    "graph": graph.export_state(),
                },
                ensure_ascii=False,
                indent=1,
            ),
            encoding="utf-8",
        )
        return directory

    def update_transcript(
        self, directory, transcript: list, started_at: float
    ) -> None:
        """発話の記録だけを書き直す。

        締めの言葉の書き起こしは、音声が鳴り終わった後に確定する。
        保存の時点では入っていないので、終了の最後にここで追いつかせる。
        要約は作り直さない（足りないのは発話の記録だけ）。"""
        try:
            (directory / "transcript.md").write_text(
                self._render_transcript(transcript, started_at), encoding="utf-8"
            )
        except OSError:
            pass

    def _render_transcript(
        self, transcript: list[tuple[str, str]], started_at: float
    ) -> str:
        # 日付は冒頭に1回だけ。各発話には時刻（HH:MM:SS）を添える。
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(started_at))
        lines = [f"# 書き起こし（{when} 開始）", ""]
        for entry in transcript:
            role, text = entry[0], entry[1]
            stamp = f"（{entry[2]}）" if len(entry) > 2 and entry[2] else ""
            lines.append(f"**{'あなた' if role == 'user' else 'AI'}**{stamp}: {text}")
            lines.append("")
        return "\n".join(lines)

    # 実験条件（--condition）の表示名。summary.md を後から読む人のための注釈。
    _CONDITION_LABELS = {
        "c1": "C1（音声＋書き起こしのみ）",
        "c2": "C2（可視化を見るだけ）",
        "c3": "C3（フル）",
    }

    def _experiment_block(self, experiment: dict[str, str] | None) -> list[str]:
        """評価実験の記録（被験者・議題・条件）。実験セッションでなければ空。"""
        if not experiment:
            return []
        out = ["## 実験記録", ""]
        if experiment.get("participant"):
            out.append(f"- 被験者: {experiment['participant']}")
        if experiment.get("topic"):
            out.append(f"- 議題: {experiment['topic']}")
        condition = experiment.get("condition") or ""
        if condition:
            out.append(f"- 条件: {self._CONDITION_LABELS.get(condition, condition)}")
        lang = experiment.get("lang") or ""
        if lang:
            out.append(
                f"- 言語: {'日本語' if lang == 'ja' else 'English' if lang == 'en' else lang}"
            )
        out.append("")
        return out

    def _counts_block(self, counts: dict[str, int] | None) -> list[str]:
        """イベント回数の集計（log.md のタグ別件数）。評価実験の分析用。"""
        if not counts:
            return []
        out = ["## イベント集計", ""]
        out += [f"- {tag}: {number}回" for tag, number in counts.items()]
        out.append("")
        return out

    def _render_summary(
        self,
        summary: dict[str, Any] | None,
        graph: Any,
        started_at: float,
        diagrams: list[dict[str, str]] | None = None,
        images: dict[str, str] | None = None,
        tables: list[dict[str, Any]] | None = None,
        experiment: dict[str, str] | None = None,
        event_counts: dict[str, int] | None = None,
        graphics: list[tuple[str, str]] | None = None,
    ) -> str:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(started_at))
        if summary is None:
            # 要約に失敗しても実験記録は落とさない（分析でセッションを
            # 条件に紐づけられなくなる）。
            lines = [f"# セッション記録（{when}）", ""]
            lines += self._experiment_block(experiment)
            lines += self._counts_block(event_counts)
            lines.append("要約の生成に失敗しました。")
            return "\n".join(lines) + "\n"

        out = [f"# {summary.get('title') or 'セッション記録'}", "", f"{when}", ""]
        out += self._experiment_block(experiment)
        out += self._counts_block(event_counts)
        if summary.get("overview"):
            out += ["## 概要", "", summary["overview"], ""]

        # ユーザーがクリックでピンした「とくに重要な論点」。モデルの要約とは
        # 独立に、決定的にそのまま残す（ピンした事実は加工しない）。
        pinned = graph.pinned_highlights() if hasattr(graph, "pinned_highlights") else []
        if pinned:
            out += ["## ⭐ とくに重要な論点（ユーザーがピン）", ""]
            out += [f"- {item}" for item in pinned]
            out.append("")

        for thread in summary.get("threads") or []:
            out.append(f"## {thread.get('topic', '')}")
            out.append("")
            out += [f"- {point}" for point in thread.get("points") or []]
            out.append("")

        for heading, key in (("残った問い", "open_questions"), ("次に話すこと", "next_steps")):
            items = summary.get(key) or []
            if items:
                out += [f"## {heading}", ""] + [f"- {item}" for item in items] + [""]

        references = graph.reference_list()
        if references:
            out += ["## 参照した事例", ""]
            # ユーザーが実際に触れたものを一覧の中で目立たせる。
            # 「並んでいた」と「見た」は記録として別の事実。
            if any(r.get("engaged") for r in references):
                out += ["⭐ = 画面に開いて見たもの / ☆ = カーソルで注視したもの", ""]
            for reference in references:
                mark = "（検索）" if reference.get("source") == "web" else ""
                engaged = reference.get("engaged") or ""
                badge = {"opened": "⭐ ", "focused": "☆ "}.get(engaged, "")
                note = {"opened": " — **画面に開いて見た**",
                        "focused": " — **注視した**"}.get(engaged, "")
                # 題は出典 URL があればリンクにする（summary.md から直接開ける）
                url = reference.get("url") or ""
                shown = (
                    f"[{reference['title']}]({url})" if url else reference["title"]
                )
                out.append(
                    f"- {badge}**{shown}**（{reference['kind']}）{mark}"
                    f" — {reference['note']}{note}"
                )
                # 開いて見たものは、その画像（サムネイル・画面写真・図）も添える。
                filename = (images or {}).get(reference["id"])
                if filename:
                    out.append(f"  ![{reference['title']}](media/{filename})")
            out.append("")

        # AI が show_diagram で描いた説明図。mermaid コードブロックとして
        # 残せば、GitHub や VS Code のプレビューでそのまま図として見える。
        for number, diagram in enumerate(diagrams or [], start=1):
            if number == 1:
                out += ["## 説明図（AI が描いた図）", ""]
            out += [
                f"### 図{number}: {diagram.get('title') or '無題'}",
                "",
                "```mermaid",
                (diagram.get("mermaid") or "").strip(),
                "```",
                "",
            ]

        # 作図役（draw_graphic）が描いた SVG の図。実体は media/ に保存済み。
        for number, (title, filename) in enumerate(graphics or [], start=1):
            if number == 1:
                out += ["## 説明図（作図役が描いた SVG）", ""]
            out += [
                f"### 図S{number}: {title or '無題'}",
                "",
                f"![{title or '無題'}](media/{filename})",
                "",
            ]

        # AI が show_table で作った説明の表。Markdown の表として残す。
        for number, table in enumerate(tables or [], start=1):
            if number == 1:
                out += ["## 説明の表（AI が作った表）", ""]
            columns = [str(c) for c in table.get("columns") or []]
            if not columns:
                continue
            escape = lambda cell: str(cell).replace("|", "／")
            out += [f"### 表{number}: {table.get('title') or '無題'}", ""]
            out.append("| " + " | ".join(escape(c) for c in columns) + " |")
            out.append("|" + "---|" * len(columns))
            for row in table.get("rows") or []:
                cells = [escape(c) for c in row] + [""] * len(columns)
                out.append("| " + " | ".join(cells[: len(columns)]) + " |")
            out.append("")

        out += ["## 次回への引き継ぎ", "", summary.get("briefing", ""), ""]
        return "\n".join(out)

    def _warn(self, message: str) -> None:
        if self._verbose:
            print(f"[session] {message}", file=sys.stderr)


def load_session(path: Path) -> dict[str, Any] | None:
    """保存したセッションを読み戻す。ディレクトリでもファイルでも受ける。"""
    candidate = path / "thoughtspace.json" if path.is_dir() else path
    if not candidate.exists():
        return None
    try:
        return json.loads(candidate.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def latest_session(base_dir: Path) -> Path | None:
    if not base_dir.is_dir():
        return None
    sessions = sorted(d for d in base_dir.iterdir() if (d / "thoughtspace.json").exists())
    return sessions[-1] if sessions else None
