"""画面テーマ（フォント・色・サイズ）の設定ファイル。

`theme.yaml` を読み、そのまま JSON としてブラウザへ配る（GET /theme）。
適用は app.js の applyTheme() が行う。

**PyYAML には依存しない。** requirements を増やさないため、ここで扱う範囲
（入れ子の辞書とスカラーだけ。リスト・アンカー・複数行値は無し）の
最小限のパーサを持つ。テーマ設定にはそれで足りる。

ファイルが無い・壊れている場合は空の辞書＝すべて既定値。設定の既定値は
コード側ではなく CSS の var(--x, fallback) と app.js が持つ（二重管理を防ぐ）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any


def _parse_scalar(raw: str) -> Any:
    text = raw.strip()
    # 引用符付きは閉じ引用符までを値にする（"#7cc4ff" の # をコメントと
    # 誤認しない。引用符の後ろに行内コメントが続いていてもよい）。
    if text and text[0] in "\"'":
        closing = text.find(text[0], 1)
        if closing > 0:
            return text[1:closing]
    # 引用符が無ければ、行内コメントを落とす
    if " #" in text:
        text = text.split(" #", 1)[0].strip()
    if text.lower() in ("true", "false"):
        return text.lower() == "true"
    try:
        return int(text)
    except ValueError:
        pass
    try:
        return float(text)
    except ValueError:
        pass
    return text


def parse_theme(text: str) -> dict[str, Any]:
    """インデント階層の YAML サブセットを辞書にする。"""
    root: dict[str, Any] = {}
    # (インデント幅, その階層の辞書) の積み重ね
    stack: list[tuple[int, dict[str, Any]]] = [(-1, root)]

    for line_number, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if ":" not in stripped:
            continue  # 対応しない行は黙って飛ばす（テーマは欠けても困らない）
        key, _, value = stripped.partition(":")
        key = key.strip()
        if not key:
            continue

        # 「key: 値」が節の見出しか値の行か。行末コメントだけなら見出し
        # （同梱の theme.yaml は「key_points:   # 説明」の形で書いてある）。
        is_section = value.strip() == "" or value.strip().startswith("#")
        # 節の見出しは同じ深さで並ぶので indent <= で階層を戻す。
        # 値の行は **indent < のときだけ**戻す。こうすると、節の下の行を
        # インデントし忘れても（実際にあった編集ミス）、直前の節に収まる。
        while stack and (indent <= stack[-1][0] if is_section else indent < stack[-1][0]):
            stack.pop()
        parent = stack[-1][1] if stack else root

        if is_section:
            child: dict[str, Any] = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = _parse_scalar(value)

    return root


def load_theme(path: Path, verbose: bool = False) -> dict[str, Any]:
    """テーマファイルを読む。無ければ・読めなければ空（＝既定値）。"""
    try:
        if not path.is_file():
            return {}
        theme = parse_theme(path.read_text(encoding="utf-8"))
        if verbose:
            print(f"[theme] {path} を読み込みました: {sorted(theme)}", file=sys.stderr)
        return theme
    except Exception as exc:
        print(f"[theme] {path} を読めませんでした（既定値で続行）: {exc}", file=sys.stderr)
        return {}
