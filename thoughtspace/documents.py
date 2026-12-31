"""会話の前提となる資料の読み込み。

論文ドラフトのような資料を先に読ませてから話し始めるための層。

資料は3つの形で持つ。用途が違うので、どれか1つでは足りない。

| 形 | 実体 | 誰が使うか |
|---|---|---|
| 要旨 | `digest`（構造化 JSON） | 音声エージェントの instructions。常に見えている |
| 全文 | `text`（pdftotext の出力） | `consult()`。細部を訊かれたときに読み直す |
| ページ画像 | `pages`（pdftoppm の PNG） | `consult()` と要旨づくり。**図・グラフ・数式** |

**全文を instructions に入れることはしない。** 長い資料をそのまま持ち込むと
文脈を食い潰すうえ、注視状態が変わるたびに instructions を送り直す作りなので、
毎回それを運ぶことになる。かわりに `consult()` で、必要になった時点で
全文とページ画像を読み直す（要旨だけを渡して「細部は分かりません」と
言わせるのでは、資料を読ませた意味がない）。

pdftotext は文字しか取り出せない。図・グラフ・スクリーンショットは丸ごと
落ちるので、pdftoppm でページ画像も作り、視覚モデルにそのまま渡す。

同時に、資料から取り出した概念を地図に流し込む。話し始める前から地形が
できていれば、「資料のここ」を指しながら議論を始められる。
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import aiohttp

RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_DIGEST_MODEL = "gpt-5.4-mini"
FETCH_TIMEOUT = 60
# URL 取得に使うヘッダ。aiohttp の既定 User-Agent（"Python/3.x aiohttp/…"）は
# 出版社サイトや CDN のボット対策に 403 で弾かれる——**ブラウザなら普通に
# 読めるページでも**。ブラウザ相当のヘッダで要求する。
# 真に購読が要るページ（ペイウォール）はこれでも 403 のままで、それは
# 権利の問題（システムの問題ではない）。
FETCH_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en;q=0.8",
}
DIGEST_TIMEOUT = 120
CONSULT_TIMEOUT = 120
# 要旨づくり・参照に送る本文の上限。論文ドラフト1本なら十分に収まる。
MAX_TEXT_CHARS = 120_000
# ページ画像の解像度。figure のキャプションや軸ラベルが読める下限がこのあたり。
# 上げるほど転送量とビジョンのコストが増える。
PAGE_DPI = 110
# 保持するページ画像の上限。長い資料でメモリと時間を食い潰さないための天井。
MAX_PAGES = 60
# 要旨づくりに送るページ数。全ページは送らず、等間隔で拾う。
# 図の一覧はこのページ群から作られるので、少なすぎると図を取りこぼす
# （実測で Fig1 が「登録されていない」状態になった）。
DIGEST_PAGES = 12
# 参照（consult）1回で送るページ数。本文は全文送るので、ここは図のための枠。
CONSULT_PAGES = 12
# 切り出した図の解像度。カードのサムネイルと、開いて眺めるのに足りる程度。
FIGURE_DPI = 150
# 切り出しに足す余白（ページに対する割合）。モデルの見立ては数%ずれるので、
# 狭く取ると軸ラベルや図の題が切れる（実測で 0.04 では上端の題が欠けた）。
# 広すぎると本文が混ざるが、切れているより読める方がよい。
FIGURE_PAD = 0.07
# 切り出す図の上限。番号付きの図を取りこぼさないための天井。
MAX_FIGURES = 10
# 右の棚にカードとして並べる図の上限（残りはビューアのページ送りで見る）
FIGURE_CARD_LIMIT = 3
# 精緻化（2段階目）の切り出しに足す余白。1段階目の FIGURE_PAD より狭いのは、
# 精緻化は既に図の近くだけを見て答えており、ずれが小さいため。
REFINE_PAD = 0.015
# 精緻化の1回の呼び出しの時間上限。
REFINE_TIMEOUT = 60

# 図の切り出しの精緻化。要旨づくりの bbox はページ全体を見て答えるため
# 数%〜十数%ずれ、「ページの適当なところが切り出される」として現れた。
# そこで一度粗く切り出した画像だけを見せ、その中での正確な位置を答えさせる。
# 見る範囲が狭いほど位置の答えは正確になる。
REFINE_INSTRUCTIONS = """\
渡される画像は、論文のページから図を切り出そうとした**粗い候補**です。
それぞれについて、**図の本体と、そのキャプション（Figure N: … / 図N の行）だけ**が
ちょうど収まる矩形を、その画像に対する割合 [左, 上, 右, 下] で答えてください。
左上が [0,0]、右下が [1,1] です。

- 本文の段落・別の図・ヘッダやページ番号は矩形の外に出す。
- キャプションは必ず入れる（図の直下または直上の "Figure N" で始まる行）。
- 画像に図がほとんど写っていない（本文ばかり・白紙）なら contains_figure を
  false にする。bbox は [0,0,1,1] でよい。
- 画像の大部分が既に図とキャプションだけなら、そのまま [0,0,1,1] に近い値でよい。
"""

REFINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "figures": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "contains_figure": {"type": "boolean"},
                    "bbox": {"type": "array", "items": {"type": "number"}},
                },
                "required": ["index", "contains_figure", "bbox"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["figures"],
    "additionalProperties": False,
}

_NODE_TYPES = ["concept", "subtopic", "question", "assumption", "uncertainty", "term", "idea"]

DIGEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "authors": {"type": "array", "items": {"type": "string"}},
        "venue": {"type": "string"},
        "year": {"type": "string"},
        "summary": {"type": "string"},
        "key_claims": {"type": "array", "items": {"type": "string"}},
        "structure": {"type": "array", "items": {"type": "string"}},
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "figures": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "page": {"type": "integer"},
                    "summary": {"type": "string"},
                    "bbox": {"type": "array", "items": {"type": "number"}},
                },
                "required": ["label", "page", "summary", "bbox"],
                "additionalProperties": False,
            },
        },
        "concepts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "type": {"type": "string", "enum": _NODE_TYPES},
                    "importance": {"type": "number"},
                    "summary": {"type": "string"},
                    "terms": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["label", "type", "importance", "summary", "terms"],
                "additionalProperties": False,
            },
        },
    },
    "required": [
        "title",
        "authors",
        "venue",
        "year",
        "summary",
        "key_claims",
        "structure",
        "open_questions",
        "figures",
        "concepts",
    ],
    "additionalProperties": False,
}

CONSULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean"},
        "answer": {"type": "string"},
        "quotes": {"type": "array", "items": {"type": "string"}},
        "figure": {"type": "string"},
    },
    "required": ["found", "answer", "quotes", "figure"],
    "additionalProperties": False,
}

CONSULT_INSTRUCTIONS = """\
共有された資料（本文とページ画像）を実際に読んで、質問に答えてください。
答えは音声で読み上げられます。

found: 資料の中に根拠があれば true。無ければ false。
answer: 答え。**200文字以内**。読み上げられるので、記号や箇条書きを使わない。
  数値・定義・固有名詞は資料のとおりに正確に写す。
  図・グラフについて訊かれたら、ページ画像を見て、何が描かれているかを答える
  （軸・系列・傾向・具体的な値）。
quotes: 根拠になった原文。最大2件、各120文字以内。本文から一字一句そのまま。
  図から読み取った場合は「図: 」で始めて、そのページ番号と読み取った内容を書く。
figure: 図を見て答えた場合、その図の呼び名（「Figure 1」「図2」など。
  資料の中で使われている表記のまま）。**その図が画面に大きく表示されます。**
  口で説明するより見せた方が早いので、図に基づいて答えるときは必ず入れること。
  本文だけで答えた場合は空文字。

規則:
- 資料に書かれていないことを、一般知識で補って答えない。
  資料に無ければ found=false にして、answer にその旨を1文で書く。
- 「資料には概要しかありません」とは絶対に書かない。あなたには全文が渡されている。
- 推測で数値や図の値を作らない。読めない場合は読めないと書く。
"""

DIGEST_INSTRUCTIONS = """\
これから議論の前提として使う資料です。読んで、話し始めるための要旨を作ってください。

title: 資料の題。論文なら**論文の正式なタイトルをそのまま**（訳さない・縮めない）。
  無ければ内容から付ける。
authors / venue / year: **書誌情報。第1ページの記載から一字一句正確に写す。**
- authors は著者名の並び（記載の順で最大8名）。
- venue は学会・論文誌名（例: "CHI '24", "ACM UIST", "Nature"）。プレプリントなら "arXiv"。
- year は出版年（4桁の文字列）。
- **推測で埋めないこと。** 記載が見つからないフィールドは空にする。
  あとで「この図はどの論文の図か」と聞かれたとき、ここが出典として読み上げられる。
  誤った著者名や年を出すくらいなら空の方がよい。
summary: 何を主張する資料か。3〜4文。
key_claims: 中心的な主張。最大6件、各40文字以内。
structure: 節の並び。最大8件。無ければ空配列。
open_questions: 資料の中で未解決・弱いと思われる点。最大4件。
  著者を責める調子ではなく、議論の足がかりとして書く。

figures: 資料に含まれる図・グラフ・表。ページ画像が渡されているときだけ
  埋める（本文だけのときは空配列）。
  **番号の付いた図（Figure 1, 2, …）は、取りこぼさず番号順にすべて挙げること。**
  あとで「Figure 1 を見せて」と頼まれる。一覧に無い図は表示できない。最大10件。
- label は図の呼び名。本文中の「図1」「Table 2」などがあればそれを使う。
- page はその図があるページ番号（渡された画像の 1 始まり）。
- summary は何を示す図か。20文字以内。
- bbox はその図がページの中で占める領域。**ページ画像に対する割合**で
  [左, 上, 右, 下] の4つ。左上が [0,0]、右下が [1,1]。
  **囲むのは「図の本体」と「そのキャプション（Figure N: … の行）」だけ。**
  本文の段落・隣の図・ページ番号は囲まない。2段組なら図のある段だけを囲む。
  位置に自信が無ければ空配列にしてください（ページ全体を使います）。

  ここで囲んだ領域は、実際にその通りに切り出されて画面に並びます。
  「あの図」と指して話すための実体になるので、本文だけを囲まないこと。

concepts: 資料の骨格になる概念。最大8件。
- label は名詞句、最大14文字。会話中の地図にノードとして描かれる。
- terms は資料の中で実際に使われている表記を最大2件。
  話し手がその語を口にしたときに地図が反応するために使う。
- importance は 0.0〜1.0。

資料に書かれていないことを足さないこと。
"""

IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
IMAGE_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
}

IMAGE_INSTRUCTIONS = """\
議論の材料として共有された画像です。見て、話し始めるための要旨を作ってください。

title: 画像の内容を表す短い名前。20文字以内。
authors / venue / year: 画像の中に明記されていれば写す。無ければ空。
summary: 何が写っているか。図表なら何を示す図か。3文以内。
key_claims: この画像が示していること。最大4件、各40文字以内。
structure: 図の構成要素（軸・系列・領域など）。最大6件。写真なら空配列。
open_questions: この図から読み取れない点、議論の余地がある点。最大3件。
figures: 空配列でよい（画像そのものが1枚の図なので）。
concepts: 議論に効く概念。最大6件。terms は画像中の文字表記があればそれを使う。

読み取れない文字を推測で埋めないこと。読めなければその旨を summary に書く。
"""

ENGLISH_OUTPUT = """

## 出力言語
この会話は英語で行われている。出力するすべてのフィールド
（title・summary・key_claims・figures の label / summary・concepts・answer・quotes の
説明部分など）を**英語**で書くこと。answer は音声で読み上げられる自然な英語にする。
"""

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"[ \t　]+")
_BLANK = re.compile(r"\n{3,}")


def is_image(name: str, data: bytes = b"") -> bool:
    if Path(name).suffix.lower() in IMAGE_SUFFIXES:
        return True
    return data[:8] in (b"\x89PNG\r\n\x1a\n",) or data[:3] == b"\xff\xd8\xff"


@dataclass
class Figure:
    """資料から切り出した図1点。

    ページ画像をそのまま見せると、どこが「その図」なのか指せません。
    切り出して1枚のカードにすると、「この図」と指して話せるようになります。
    """

    label: str
    page: int
    summary: str
    image: bytes = b""
    # 画面へ渡すときの名前（/media/{name} で引ける）。
    name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "page": self.page,
                "summary": self.summary, "name": self.name}


def _png_size(data: bytes) -> tuple[int, int]:
    """PNG のヘッダから幅と高さを読む（画像ライブラリを増やさないため）。"""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return (0, 0)
    return (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))


def _padded_bbox(
    bbox: list[float], pad: float = FIGURE_PAD
) -> tuple[float, float, float, float] | None:
    """bbox（ページに対する割合）を検査し、余白を足した矩形を返す。不正は None。"""
    if len(bbox) != 4:
        return None
    x0, y0, x1, y1 = (float(v) for v in bbox)
    if not (0.0 <= x0 < x1 <= 1.0 and 0.0 <= y0 < y1 <= 1.0):
        return None
    return (
        max(0.0, x0 - pad),
        max(0.0, y0 - pad),
        min(1.0, x1 + pad),
        min(1.0, y1 + pad),
    )


def _compose_bbox(
    rect: tuple[float, float, float, float], inner: list[float]
) -> list[float]:
    """切り出し画像の中での bbox（inner）を、ページ座標に戻す。

    rect は最初の切り出しに使ったページ座標の矩形。精緻化（_refine_figures）は
    切り出し画像しか見ていないので、その中の割合をページの割合へ写す。
    """
    x0, y0, x1, y1 = rect
    left, top, right, bottom = (float(v) for v in inner)
    width, height = x1 - x0, y1 - y0
    return [x0 + left * width, y0 + top * height, x0 + right * width, y0 + bottom * height]


# 余白スナップの調整値。SNAP_GAP_PX は「ブロックの境界」とみなす空白の高さ
# （PAGE_DPI=110 で本文の行間は 12〜18px。それより広い空白だけを境界と見る）。
# 塊の境界とみなす空白の候補（px。PAGE_DPI=110）。小さい値は密な紙面用、
# 大きい値は行間の広い図（対話例・コード）用。どれを採るかは _best_band が
# モデルの矩形との重なりで決める。
SNAP_GAPS_Y = (12, 16, 20, 24, 28, 34, 42, 52)
SNAP_GAPS_X = (16, 22, 28, 36, 46)
SNAP_DARK = 240        # これより暗い画素を「内容」とみなす（紙面はほぼ白）
SNAP_MARGIN = 0.008    # スナップ結果に足す仕上げの余白（ページ比）


def _interval_runs(mask) -> list[tuple[int, int]]:
    """真の並び（内容のある行/列）を連続区間 [(start, end)] にまとめる。"""
    import numpy as np

    idx = np.where(mask)[0]
    if idx.size == 0:
        return []
    breaks = np.where(np.diff(idx) > 1)[0]
    starts = np.concatenate(([idx[0]], idx[breaks + 1]))
    ends = np.concatenate((idx[breaks], [idx[-1]]))
    return list(zip(starts.tolist(), ends.tolist()))


def _merge_runs(runs: list[tuple[int, int]], gap: int) -> list[tuple[int, int]]:
    """gap 未満の隙間で隔てられた区間を1つの塊にまとめる。"""
    merged: list[tuple[int, int]] = []
    for start, end in runs:
        if merged and start - merged[-1][1] - 1 < gap:
            merged[-1] = (merged[-1][0], end)
        else:
            merged.append((start, end))
    return merged


def _best_band(
    runs: list[tuple[int, int]], centre: int, reference: tuple[int, int],
    gaps: tuple[int, ...],
) -> tuple[int, int] | None:
    """複数の隙間閾値で塊の候補を作り、モデルの矩形（reference）との重なり
    （IoU）が最大の候補を返す。

    固定の閾値では決められない: 密な紙面では小さな閾値でないと本文まで
    融合し、対話例のような疎な図では内部の行間が閾値を超えて1行だけに
    割れる（実際に両方起きた）。モデルの矩形は「だいたいの大きさ」は
    合っているので、どの粒度の塊が図なのかは矩形との重なりで選べる。
    """
    r0, r1 = reference
    best: tuple[int, int] | None = None
    best_iou = 0.0
    for gap in gaps:
        for start, end in _merge_runs(runs, gap):
            if not start <= centre <= end:
                continue
            # モデルの矩形より大きく育った塊は図ではない（本文まで融合した
            # 巨大な帯を選ばないための上限。矩形の大きさは概ね合っている）。
            if end - start + 1 > (r1 - r0 + 1) * 1.6:
                continue
            inter = min(end, r1) - max(start, r0) + 1
            union = max(end, r1) - min(start, r0) + 1
            iou = max(0, inter) / max(1, union)
            if iou > best_iou:
                best_iou = iou
                best = (start, end)
    return best if best_iou >= 0.25 else None


def _snap_bbox_to_content(
    page_png: bytes, rect: tuple[float, float, float, float]
) -> tuple[float, float, float, float] | None:
    """モデルの bbox を、実際の内容ブロックの境界へスナップする。

    視覚モデルの座標推定は2段構えでも十数%ずれ、「図と関係ない領域が
    切り出される」として現れた（実際に報告された）。図＋キャプションは
    紙面上では**空白で区切られた塊**なので、モデルの矩形は「だいたいの
    位置と大きさ」の手がかりとだけ扱い、境界はページ画素の余白解析で
    決め直す。塊の粒度（どの空白を境界とみなすか）は固定の閾値では
    決められないため、複数の閾値で候補を作り、**モデルの矩形との重なりが
    最大の塊**を選ぶ（_best_band）。行の判定は矩形の中心寄り半分だけを
    見る（2段組で隣の段の行が混ざると空白が見つからない）。

    どの候補も矩形と重ならなければ None（従来の切り出しに落ちる）。
    Pillow が無い環境も None（requirements は増やさない guarded import）。
    """
    try:
        import io

        import numpy as np
        from PIL import Image
    except ImportError:
        return None
    try:
        img = np.asarray(Image.open(io.BytesIO(page_png)).convert("L"))
    except Exception:
        return None
    height, width = img.shape
    if height < 40 or width < 40:
        return None
    dark = img < SNAP_DARK
    x0 = max(0, min(width - 1, int(rect[0] * width)))
    x1 = max(x0 + 1, min(width, int(rect[2] * width)))
    y0 = max(0, min(height - 1, int(rect[1] * height)))
    y1 = max(y0 + 1, min(height, int(rect[3] * height)))

    # 縦: 行プロファイルは矩形の中心寄り半分で取る（隣の段を混ぜない）。
    core_x0 = x0 + (x1 - x0) // 4
    core_x1 = max(core_x0 + 1, x1 - (x1 - x0) // 4)
    row_has = dark[:, core_x0:core_x1].any(axis=1)
    rows = np.where(row_has)[0]
    if rows.size == 0:
        return None
    centre = (y0 + y1) // 2
    if not row_has[centre]:
        centre = int(rows[int(np.argmin(np.abs(rows - centre)))])
    band = _best_band(_interval_runs(row_has), centre, (y0, y1), SNAP_GAPS_Y)
    if band is None:
        return None
    top, bottom = band
    if bottom - top < height * 0.04:
        return None   # 小さすぎる塊（本文1行など）。図ではない

    # 横: 塊の中の列プロファイルで同じことをする（段間の溝で止まる）。
    col_has = dark[top : bottom + 1, :].any(axis=0)
    cols = np.where(col_has)[0]
    if cols.size == 0:
        return None
    centre_x = (core_x0 + core_x1) // 2
    if not col_has[centre_x]:
        centre_x = int(cols[int(np.argmin(np.abs(cols - centre_x)))])
    span = _best_band(_interval_runs(col_has), centre_x, (x0, x1), SNAP_GAPS_X)
    if span is None:
        return None
    left, right = span[0], span[1] + 1
    if right - left < width * 0.08:
        return None

    return (
        max(0.0, left / width - SNAP_MARGIN),
        max(0.0, top / height - SNAP_MARGIN),
        min(1.0, right / width + SNAP_MARGIN),
        min(1.0, (bottom + 1) / height + SNAP_MARGIN),
    )



def _crop_page(
    pdf: bytes, page: int, bbox: list[float],
    dpi: int = FIGURE_DPI, pad: float = FIGURE_PAD,
) -> bytes:
    """PDF のページから領域を切り出して PNG にする。

    pdftoppm は画素指定の切り出し（-x -y -W -H）ができるので、画像ライブラリを
    増やさずに済む。bbox はページに対する割合で受け、少し余白を足してから
    画素に直す。モデルの見立ては数%ずれるので、狭く取ると軸ラベルや
    キャプションが切れる（実測で左端が欠けた）。
    """
    tool = shutil.which("pdftoppm")
    if tool is None:
        return b""
    rect = _padded_bbox(bbox, pad)
    if rect is None:
        return b""
    x0, y0, x1, y1 = rect

    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "in.pdf"
        source.write_bytes(pdf)
        base = ["pdftoppm", "-png", "-r", str(dpi), "-f", str(page), "-l", str(page)]
        try:
            # 切り出す画素位置を決めるために、まずページ全体の大きさを知る。
            subprocess.run([*base, str(source), str(Path(tmp) / "full")],
                           check=True, capture_output=True, timeout=60)
            full = next(Path(tmp).glob("full-*.png"), None)
            if full is None:
                return b""
            width, height = _png_size(full.read_bytes())
            if width == 0:
                return b""
            args = ["-x", str(int(x0 * width)), "-y", str(int(y0 * height)),
                    "-W", str(int((x1 - x0) * width)), "-H", str(int((y1 - y0) * height))]
            subprocess.run([*base, *args, str(source), str(Path(tmp) / "fig")],
                           check=True, capture_output=True, timeout=60)
            cropped = next(Path(tmp).glob("fig-*.png"), None)
            return cropped.read_bytes() if cropped else b""
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
            return b""


@dataclass
class Document:
    name: str
    source: str
    text: str
    digest: dict[str, Any] = field(default_factory=dict)
    # 画像資料はここに元データを持つ。会話に貼るときと、画面に出すときに使う。
    image: bytes = b""
    mime: str = ""
    # PDF のページ画像（PNG）。図・グラフは本文の抽出では落ちるので、
    # 見て答えるためにはこちらが要る。
    pages: list[bytes] = field(default_factory=list)
    # ページから切り出した図。画面の右に並び、「この図」と指せるようになる。
    figures: list[Figure] = field(default_factory=list)
    # 切り出しのために PDF の実体を保持する（要旨ができてから切り出すため）。
    raw: bytes = b""
    # 表示言語。地図に流し込むエッジ名など、データとして残る文字列に効く
    # （参照事例の kind は日本語の列挙のまま。画面側が表示時に訳す）。
    language: str = "ja"

    @property
    def is_image(self) -> bool:
        return bool(self.image)

    def data_url(self) -> str:
        return f"data:{self.mime or 'image/png'};base64,{base64.b64encode(self.image).decode()}"

    @staticmethod
    def _png_url(data: bytes) -> str:
        return f"data:image/png;base64,{base64.b64encode(data).decode()}"

    def sampled_pages(self, limit: int) -> list[tuple[int, str]]:
        """(ページ番号, data URL) を最大 limit 件。多いときは等間隔で間引く。

        図が資料のどこにあるかは分からないので、先頭から順に切るのではなく
        全体に散らして拾う。1ページ目（題と要旨）は必ず含める。
        """
        total = len(self.pages)
        if total == 0:
            return []
        if total <= limit:
            indexes = range(total)
        else:
            step = total / limit
            indexes = sorted({int(i * step) for i in range(limit)})
        return [(i + 1, self._png_url(self.pages[i])) for i in indexes]

    def page_url(self, number: int) -> str | None:
        """1 始まりのページ番号で1枚だけ取り出す。"""
        if 1 <= number <= len(self.pages):
            return self._png_url(self.pages[number - 1])
        return None

    @property
    def title(self) -> str:
        return self.digest.get("title") or self.name

    def citation(self) -> str:
        """人に見せる書誌行。「Authors. Title. Venue, Year.」の形。

        揃っているものだけ並べる。要旨づくりに「推測で埋めない」と指示して
        あるので、ここに出るものは資料の第1ページに実際に書かれていた情報。
        """
        digest = self.digest
        authors = [str(a).strip() for a in (digest.get("authors") or []) if str(a).strip()]
        parts = []
        if authors:
            parts.append(", ".join(authors[:4]) + (" et al." if len(authors) > 4 else ""))
        parts.append(self.title)
        tail = ", ".join(
            str(digest.get(key) or "").strip()
            for key in ("venue", "year")
            if str(digest.get(key) or "").strip()
        )
        if tail:
            parts.append(tail)
        # 紙面の venue が句点で終わっていても「..」にならないよう整える。
        return ". ".join(part.rstrip(".。 ") for part in parts if part.strip()) + "."



    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "title": self.title,
            "summary": self.digest.get("summary", ""),
            "chars": len(self.text),
            "is_image": self.is_image,
            "pages": len(self.pages),
        }

    def as_prompt_block(self) -> str:
        """プロンプトに入れる要旨。全文は入れない（consult_document で読む）。"""
        lines = [f"## {self.title}", self.digest.get("summary", "")]
        claims = self.digest.get("key_claims") or []
        if claims:
            lines.append("主張:")
            lines += [f"- {claim}" for claim in claims]
        structure = self.digest.get("structure") or []
        if structure:
            lines.append("構成: " + " / ".join(structure))
        questions = self.digest.get("open_questions") or []
        if questions:
            lines.append("弱い点・未解決:")
            lines += [f"- {question}" for question in questions]
        # 図があることを知らせておかないと、AI は図の話を振られたときに
        # 「図は見えません」と答えてしまう。実際には consult で見られる。
        figures = self.digest.get("figures") or []
        if figures:
            lines.append("図表（consult_document で中身を見られる）:")
            lines += [
                f"- {f.get('label', '図')}（p.{f.get('page', '?')}）{f.get('summary', '')}"
                for f in figures
            ]
        detail = [f"全文 {len(self.text):,}文字"] if self.text else []
        if self.pages:
            detail.append(f"{len(self.pages)}ページの画像")
        if detail:
            lines.append(
                f"（{('・'.join(detail))}が手元にあり、consult_document で参照できる）"
            )
        return "\n".join(line for line in lines if line)

    def as_extraction(self) -> dict[str, Any]:
        """地図に流し込むための、抽出結果と同じ形。

        地図に入れるのは概念だけにする。節見出し（Abstract, 1. Introduction …）や
        文章のままの問いをノードにすると、地図が資料の目次で埋まって
        「いま議論していること」が見えなくなる。それらは要旨としてプロンプトに
        渡してあるので、AI 側は参照できる。

        **資料そのものも1つのノードとして置く。** 話題（main_topic）にはしない。
        資料を読み込んだ瞬間に会話の話題を乗っ取ってしまうし、次の抽出で
        すぐ概念へ降格して、やがて減衰で消えてしまう。`document` 型なら
        会話が別の話題へ移っても地図に残り、どの概念がその資料から来たのかが
        線で辿れる。
        """
        concepts = self.digest.get("concepts") or []
        labels = [c.get("label", "") for c in concepts if c.get("label")]

        return {
            # 話題は会話が決める。資料は資料として置く。
            "main_topic": "",
            "subtopics": [],
            "concepts": [
                {
                    "label": self.title,
                    "type": "document",
                    "importance": 0.85,
                    "summary": self.digest.get("summary", "")[:120],
                    "source": "document",
                    # URL から読んだものは、そこへ戻れるようにしておく。
                    # ローカルのファイルはブラウザから開けないので入れない。
                    "url": self.source if self.source.startswith(("http://", "https://")) else "",
                    "terms": [self.name],
                },
                *concepts,
            ],
            # 資料ノードと各概念を繋ぐ。繋がりが無いと、レイアウトが
            # 孤立したノードとして詰め込み、地図が団子になる。
            # どの資料から来た概念かが分かるという実利もある。
            "relationships": [
                {"source": self.title, "target": label,
                 "relation": "topic" if self.language == "en" else "論点"}
                for label in labels[:8]
            ],
            "references": [
                {
                    "title": self.title,
                    "kind": "資料",
                    "note": self.digest.get("summary", "")[:40],
                    "media": self.name if self.is_image else "",
                    "url": self.source if self.source.startswith(("http://", "https://")) else "",
                    # 資料はその時々の話題ではなく、常に「前提資料」の束に置く。
                    "topic": "前提資料",
                },
                # 切り出した図も同じ棚に並べる。「この図」と指せる実体になる。
                *[
                    {
                        "title": figure.label,
                        "kind": "図",
                        "note": (
                            f"{figure.summary} ({self.title} p.{figure.page})"
                            if self.language == "en"
                            else f"{figure.summary}（{self.title} p.{figure.page}）"
                        )[:40],
                        "media": figure.name,
                        # 図のリンク先は、その論文そのもの。
                        "url": self.source
                        if self.source.startswith(("http://", "https://"))
                        else "",
                        "topic": "前提資料",
                        # 同じ論文の図を右の棚で枠にまとめるためのグループキー。
                        "group": self.title,
                    }
                    # カードは先頭の数点だけ。全図を並べると他のカードを
                    # 押し出してしまう（実際に指摘された）。残りの図は、
                    # 図カードを開いた画面のページ送り（/docpage kind=figures）と
                    # AI の show_figure から届く。
                    for figure in self.figures[:FIGURE_CARD_LIMIT]
                ],
            ],
            # 入れ子表示をオンにしたとき、資料ごとに束ねて見えるようにする。
            "contains": [{"parent": self.title, "children": labels[:4]}] if labels else [],
            "key_points": (self.digest.get("key_claims") or [])[:3],
            "questions": [],
            "assumptions": [],
            "uncertainties": [],
            "important_terms": [],
            "focus": [],
        }


def _clean(text: str) -> str:
    text = _TAG.sub(" ", text) if "<" in text and ">" in text else text
    text = _SPACE.sub(" ", text)
    return _BLANK.sub("\n\n", text).strip()


def _html_to_text(raw: str) -> str:
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style", "nav", "header", "footer"]):
            tag.decompose()
        return _clean(soup.get_text("\n"))
    except ImportError:
        return _clean(raw)


def _pdf_to_text(data: bytes) -> str | None:
    """PDF はコマンドラインの pdftotext に任せる。

    Python の PDF ライブラリを増やすより、既にある道具を使う方が、
    共有の conda 環境に手を入れずに済む。
    """
    tool = shutil.which("pdftotext")
    if tool is None:
        return None
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "in.pdf"
        source.write_bytes(data)
        result = subprocess.run(
            [tool, "-layout", "-q", str(source), "-"],
            capture_output=True,
            timeout=120,
        )
        if result.returncode != 0:
            return None
        return _clean(result.stdout.decode("utf-8", errors="replace"))


def _pdf_to_pages(data: bytes) -> list[bytes]:
    """PDF の各ページを PNG にする。

    pdftotext は文字しか取り出せない。図・グラフ・スクリーンショット・
    数式画像は丸ごと落ちる。「PDF を読んだ」と言うためには、ページを
    そのまま視覚モデルに見せられる必要がある。

    poppler が無い、または失敗したら空リスト。本文だけで動き続ける。
    """
    tool = shutil.which("pdftoppm")
    if tool is None:
        return []
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "in.pdf"
        source.write_bytes(data)
        try:
            result = subprocess.run(
                [tool, "-png", "-r", str(PAGE_DPI), "-l", str(MAX_PAGES),
                 str(source), str(Path(tmp) / "page")],
                capture_output=True,
                timeout=180,
            )
        except (subprocess.TimeoutExpired, OSError):
            return []
        if result.returncode != 0:
            return []
        # pdftoppm は page-01.png / page-1.png のように出す。番号順に読む。
        files = sorted(Path(tmp).glob("page-*.png"), key=lambda p: p.name)
        return [f.read_bytes() for f in files[:MAX_PAGES]]


def _find_chrome() -> str | None:
    """画面写真に使うブラウザを探す。無ければ None（機能ごと諦める）。"""
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome"):
        path = shutil.which(name)
        if path:
            return path
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return mac_chrome if Path(mac_chrome).exists() else None


# クッキー同意バナーを自動で受諾するクリック台本（CDP の Runtime.evaluate で
# 実行する）。同意しないとオーバーレイがページを覆い、画面写真に中身が
# 写らない（実際に報告された）。主要な CMP の既知セレクタと、ボタン文言の
# 照合の2段構え。**メインフレームのみ**（iframe 型の CMP は対象外）。
# 素の <a> は文言照合の対象にしない——本文中の「OK」リンクを踏んで
# 別ページへ飛ぶ事故を避ける。
CONSENT_CLICK_JS = r"""
(() => {
  const patterns = /^(すべて(に)?同意(する|します)?|同意する|同意します|全て同意|同意して(閉じる|続ける)|承諾する?|許可する|受け入れる|accept all( cookies)?|accept( cookies)?|i (agree|accept)|agree( and close)?|allow (all|cookies)|got it|ok(ay)?|consent|alle akzeptieren|akzeptieren|zustimmen|tout accepter|j'accepte|aceptar( todo)?|accetta( tutto)?)$/i;
  const known = [
    "#onetrust-accept-btn-handler",
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "#didomi-notice-agree-button",
    ".fc-cta-consent",
    ".qc-cmp2-summary-buttons button[mode='primary']",
    "button[data-cookiebanner='accept_button']",
    "#L2AGLb",
    "button[aria-label*='accept' i]",
  ];
  let clicked = 0;
  const click = (el) => { try { el.click(); clicked++; } catch (e) {} };
  known.forEach((sel) => document.querySelectorAll(sel).forEach(click));
  document
    .querySelectorAll("button, [role='button'], input[type='button'], input[type='submit']")
    .forEach((el) => {
      const text = (el.innerText || el.value || "").trim().replace(/\s+/g, " ");
      if (text && text.length <= 30 && patterns.test(text)) click(el);
    });
  return clicked;
})()
"""


async def _cdp_shot(
    ws_url: str, url: str, width: int, height: int, consent: bool
) -> bytes:
    """CDP セッション1本でページを開き、同意を押してから撮る。"""
    import websockets

    async with websockets.connect(ws_url, max_size=None, open_timeout=10) as ws:
        next_id = [0]
        events: list[dict[str, Any]] = []

        async def call(method: str, params: dict | None = None, wait: float = 10.0) -> dict:
            next_id[0] += 1
            mid = next_id[0]
            await ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, deadline - time.monotonic())
                    )
                except asyncio.TimeoutError:
                    break
                data = json.loads(raw)
                if data.get("id") == mid:
                    return data.get("result") or {}
                events.append(data)
            return {}

        async def wait_event(name: str, wait: float) -> bool:
            if any(e.get("method") == name for e in events):
                return True
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(
                        ws.recv(), timeout=max(0.1, deadline - time.monotonic())
                    )
                except asyncio.TimeoutError:
                    return False
                data = json.loads(raw)
                events.append(data)
                if data.get("method") == name:
                    return True
            return False

        await call("Page.enable")
        await call(
            "Emulation.setDeviceMetricsOverride",
            {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
        )
        await call("Page.navigate", {"url": url})
        await wait_event("Page.loadEventFired", 15.0)
        await asyncio.sleep(1.2)                     # バナーの描画を待つ
        if consent:
            # 2段階の同意（選択→確定）に備えて2周押す。
            for _ in range(2):
                await call(
                    "Runtime.evaluate",
                    {"expression": CONSENT_CLICK_JS, "returnByValue": True},
                )
                await asyncio.sleep(0.9)
        result = await call("Page.captureScreenshot", {"format": "png"}, wait=15.0)
        payload = result.get("data") or ""
        return base64.b64decode(payload) if payload else b""


def _cdp_screenshot(
    chrome: str, url: str, width: int, height: int, consent: bool
) -> bytes:
    """CDP 経由の画面写真。ワンショットの --screenshot と違い、ページの中で
    クリック（同意バナーの受諾）ができる。失敗したら空を返し、呼び出し側が
    従来方式へフォールバックする。

    ignore_cleanup_errors: kill した Chrome がプロファイルへ書き残す
    ことがあり、掃除が Directory not empty で落ちる（実測）。
    """
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        profile = Path(tmp) / "profile"
        try:
            process = subprocess.Popen(
                [
                    chrome,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--hide-scrollbars",
                    "--disable-extensions",
                    f"--user-agent={FETCH_HEADERS['User-Agent']}",
                    f"--user-data-dir={profile}",
                    f"--window-size={width},{height}",
                    "--remote-debugging-port=0",   # 実ポートは下のファイルで知る
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return b""
        try:
            port_file = profile / "DevToolsActivePort"
            port = None
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if port_file.exists():
                    first = (port_file.read_text().splitlines() or [""])[0].strip()
                    if first.isdigit():
                        port = int(first)
                        break
                if process.poll() is not None:
                    return b""
                time.sleep(0.1)
            if port is None:
                return b""

            import urllib.request

            request = urllib.request.Request(
                f"http://127.0.0.1:{port}/json/new?about:blank", method="PUT"
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                target = json.loads(response.read().decode())
            ws_url = target.get("webSocketDebuggerUrl") or ""
            if not ws_url:
                return b""
            # page_screenshot は asyncio.to_thread で呼ばれる（＝このスレッドに
            # ループは無い）ので、ここで自前のループを回してよい。
            data = asyncio.run(_cdp_shot(ws_url, url, width, height, consent))
            return data if _png_size(data) != (0, 0) else b""
        except Exception:
            return b""
        finally:
            try:
                process.kill()
                process.wait(timeout=5)   # 終了を待ってから tempdir を掃除する
            except Exception:
                pass


def page_screenshot(
    url: str,
    width: int = 1180,
    height: int = 1600,
    virtual_time: bool = True,
    dismiss_consent: bool = True,
) -> bytes:
    """ウェブページを1枚の PNG に写す。

    ウェブページは PDF と違って「ページ画像」を持たないため、これが無いと
    画面に見せる実体が無い（本文テキストしか取れない）。ヘッドレスの Chrome を
    使うのは、pdftotext と同じ理由——依存を増やすより、既にある道具を使う。
    Chrome が無ければ空を返し、呼び出し側は諦める。

    dismiss_consent が真なら、CDP でページを開いてクッキー同意バナーを
    自動で受諾してから撮る（同意のオーバーレイが中身を覆ったまま写るのを
    防ぐ）。CDP が使えない環境では従来のワンショット方式へフォールバック。
    自前 UI の撮影（look_at_screen）は誤クリックを避けるため偽で呼ぶ。

    **ブロッキングで数秒かかるので、必ず asyncio.to_thread で呼ぶこと。**
    イベントループの上で直接呼ぶと、音声パイプラインまで止まる。
    """
    if not url.startswith(("http://", "https://")):
        # file:// などを渡せると、画面からローカルファイルを写し取れてしまう。
        return b""
    chrome = _find_chrome()
    if chrome is None:
        return b""
    if dismiss_consent:
        try:
            data = _cdp_screenshot(chrome, url, width, height, consent=True)
        except Exception:
            data = b""
        if data:
            return data
        # CDP が使えなければ従来方式（バナーは写るが、無いよりよい）。
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "shot.png"
        try:
            process = subprocess.Popen(
                [
                    chrome,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-first-run",
                    "--hide-scrollbars",
                    "--disable-extensions",
                    # ヘッドレスの既定 UA は "HeadlessChrome" を名乗り、
                    # ボット対策のあるサイトで 403 のページが写ってしまう。
                    f"--user-agent={FETCH_HEADERS['User-Agent']}",
                    # 使用中の Chrome とプロファイルを取り合わない
                    f"--user-data-dir={tmp}/profile",
                    f"--window-size={width},{height}",
                    # 仮想時間は**実時間の待ちを飛ばす**。WebSocket で状態が届く
                    # 自前 UI の撮影では、load を遅らせている待ち（/slow の画像）
                    # ごとスキップされて空画面が写るため、外す（virtual_time=False）。
                    *(["--virtual-time-budget=6000"] if virtual_time else []),
                    f"--screenshot={out}",
                    url,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            return b""

        # Chrome は撮り終えた後も居座ることがある（実測: 毎回タイムアウトまで
        # 待たされた）。プロセスの終了ではなく**ファイルが書き上がったこと**を
        # 待ち、書けた時点で切り上げる。
        deadline = time.monotonic() + 20
        last_size = -1
        while time.monotonic() < deadline:
            if out.exists():
                size = out.stat().st_size
                if size > 0 and size == last_size:
                    break                      # 大きさが変わらなくなった＝書き終わり
                last_size = size
            elif process.poll() is not None:
                break                          # 撮れずに終了した
            time.sleep(0.3)
        if process.poll() is None:
            process.kill()

        if not out.exists():
            return b""
        data = out.read_bytes()
        # 途中まで書かれた壊れた PNG を画面に出さない。
        return data if _png_size(data) != (0, 0) else b""


def frame_allowed(headers: Any) -> bool:
    """このページを iframe に埋め込めるか（応答ヘッダから判定）。

    埋め込めるなら、画面写真ではなく**生のページ**を右の窓に出せる
    （クッキー同意を押す・広告を閉じる・スクロールする、といった操作を
    ユーザー自身ができる）。判定はブラウザと同じ規則:
    X-Frame-Options の DENY / SAMEORIGIN、または CSP の frame-ancestors が
    別オリジンを許していなければ不可。
    """
    xfo = str(headers.get("X-Frame-Options") or "").lower()
    if "deny" in xfo or "sameorigin" in xfo:
        return False
    csp = str(headers.get("Content-Security-Policy") or "")
    match = re.search(r"frame-ancestors([^;]*)", csp, re.IGNORECASE)
    if match:
        sources = match.group(1).strip().lower()
        # '*' か、スキーム全体（https:）を許していれば埋め込める。
        # 'none' や特定オリジンの列挙は、こちらのオリジンを含まないので不可。
        if "*" in sources or "https:" in sources.split():
            return True
        return False
    return True


def is_pdf(name: str, data: bytes, content_type: str = "") -> bool:
    return (
        Path(name).suffix.lower() == ".pdf"
        or "pdf" in content_type
        or data[:5] == b"%PDF-"
    )


# macOS の textutil で変換できる Word 系の形式。
# python-docx のようなライブラリを増やさず、OS にある道具でテキスト化する
# （PDF を poppler に任せているのと同じ方針。無い環境ではその形式が読めないだけ）。
TEXTUTIL_SUFFIXES = {".docx", ".doc", ".rtf", ".rtfd", ".odt"}


def _office_to_text(name: str, data: bytes) -> str | None:
    """docx / doc / rtf / odt を textutil でテキストにする。できなければ None。"""
    if shutil.which("textutil") is None:
        return None
    path = None
    try:
        with tempfile.NamedTemporaryFile(
            suffix=Path(name).suffix.lower(), delete=False
        ) as handle:
            handle.write(data)
            path = handle.name
        result = subprocess.run(
            ["textutil", "-convert", "txt", "-stdout", path],
            capture_output=True,
            timeout=60,
        )
        # textutil は読めないファイルでも rc=0 で stderr にだけ文句を言う。
        # 空の stdout は変換失敗として扱う（空の「本文」を通さない）。
        if result.returncode != 0 or not result.stdout.strip():
            return None
        return result.stdout.decode("utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        if path:
            Path(path).unlink(missing_ok=True)


def extract_content(
    name: str, data: bytes, content_type: str = ""
) -> tuple[str, list[bytes]] | None:
    """バイト列を (本文, ページ画像) に変換する。対応できない形式は None。"""
    if is_pdf(name, data, content_type):
        text = _pdf_to_text(data)
        if text is None:
            return None
        return text, _pdf_to_pages(data)

    suffix = Path(name).suffix.lower()
    # Word 系はバイナリなので、utf-8 として読む前に textutil へ回す
    # （回さないと文字化けした「本文」として通ってしまう）。
    if suffix in TEXTUTIL_SUFFIXES:
        converted = _office_to_text(name, data)
        if converted is None:
            return None
        return _clean(converted), []

    text = data.decode("utf-8", errors="replace")
    if suffix in {".html", ".htm"} or "html" in content_type:
        return _html_to_text(text), []
    return _clean(text), []


def decode_bytes(name: str, data: bytes, content_type: str = "") -> str | None:
    """本文だけが要るときの入口。"""
    content = extract_content(name, data, content_type)
    return content[0] if content is not None else None


class DocumentLoader:
    """資料を読み、要旨に畳む。"""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_DIGEST_MODEL,
        verbose: bool = False,
        language: str = "ja",
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._verbose = verbose
        self._language = language

    # ------------------------------------------------------------------
    async def from_source(self, source: str) -> Document | None:
        """URL またはローカルパスから読む。"""
        parsed = urlparse(source)
        if parsed.scheme in {"http", "https"}:
            loaded = await self._fetch(source)
        else:
            loaded = self._read_file(Path(source).expanduser())

        if loaded is None:
            return None
        name, text, pages, raw = loaded
        if not text.strip() and not pages:
            self._warn(f"本文を取り出せませんでした: {source}")
            return None

        document = Document(name=name, source=source, text=text, pages=pages, raw=raw,
                            language=self._language)

        # ウェブページにはページ画像が無い（PDF と違い pdftoppm が使えない）。
        # ヘッドレスの Chrome で1枚写しておくと、show_page で画面に見せられるし、
        # 要旨づくりも見た目（図・レイアウト）を読める。
        if not document.pages and source.startswith(("http://", "https://")):
            shot = await asyncio.to_thread(page_screenshot, source)
            if shot:
                document.pages = [shot]

        document.digest = await self.digest(document) or {}
        await self._refine_figures(document, self._cut_figures(document))
        return document

    async def from_bytes(self, name: str, data: bytes) -> Document | None:
        if is_image(name, data):
            mime = IMAGE_MIME.get(Path(name).suffix.lower(), "image/png")
            document = Document(name=name, source=name, text="", image=data, mime=mime,
                                language=self._language)
            document.digest = await self.digest(document) or {}
            return document

        content = extract_content(name, data)
        if content is None:
            if Path(name).suffix.lower() in TEXTUTIL_SUFFIXES:
                self._warn(f"Word 系の変換に失敗しました（textutil が必要）: {name}")
            else:
                self._warn(f"PDF を読むには pdftotext が必要です（brew install poppler）: {name}")
            return None
        text, pages = content
        if not text.strip() and not pages:
            self._warn(f"本文を取り出せませんでした: {name}")
            return None
        document = Document(name=name, source=name, text=text, pages=pages, raw=data,
                            language=self._language)
        document.digest = await self.digest(document) or {}
        await self._refine_figures(document, self._cut_figures(document))
        return document

    # ------------------------------------------------------------------
    async def _fetch(self, url: str) -> tuple[str, str, list[bytes], bytes] | None:
        try:
            timeout = aiohttp.ClientTimeout(total=FETCH_TIMEOUT)
            async with aiohttp.ClientSession(
                timeout=timeout, headers=FETCH_HEADERS
            ) as session:
                async with session.get(url) as response:
                    if response.status in (401, 402, 403):
                        # ブラウザ相当のヘッダでも拒否された＝購読・認証が要る
                        # ページの可能性が高い。手元のブラウザで開けるなら、
                        # PDF を保存して画面にドロップすれば読める。
                        self._warn(
                            f"取得を拒否されました ({response.status}): {url} "
                            "（購読が必要なページの可能性。ブラウザで開けるなら "
                            "PDF を保存して画面にドロップしてください）"
                        )
                        return None
                    if response.status != 200:
                        self._warn(f"取得できません ({response.status}): {url}")
                        return None
                    data = await response.read()
                    content_type = response.headers.get("Content-Type", "")
        except Exception as exc:
            self._warn(f"取得に失敗しました: {exc}")
            return None

        name = unquote(Path(urlparse(url).path).name) or url
        content = extract_content(name, data, content_type)
        if content is None:
            self._warn(f"PDF を読むには pdftotext が必要です: {url}")
            return None
        return name, content[0], content[1], data

    def _read_file(self, path: Path) -> tuple[str, str, list[bytes], bytes] | None:
        if not path.is_file():
            self._warn(f"ファイルが見つかりません: {path}")
            return None
        data = path.read_bytes()
        content = extract_content(path.name, data)
        if content is None:
            self._warn(f"PDF を読むには pdftotext が必要です（brew install poppler）: {path}")
            return None
        return path.name, content[0], content[1], data

    # ------------------------------------------------------------------
    async def digest(self, document: Document) -> dict[str, Any] | None:
        if document.is_image:
            payload: Any = [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": f"ファイル名: {document.name}"},
                        {"type": "input_image", "image_url": document.data_url()},
                    ],
                }
            ]
            instructions = IMAGE_INSTRUCTIONS
        else:
            content: list[dict[str, Any]] = [
                {
                    "type": "input_text",
                    "text": f"# ファイル名\n{document.name}\n\n# 本文\n{document.text[:MAX_TEXT_CHARS]}",
                }
            ]
            # 本文だけでは図・グラフが落ちる。ページ画像も一緒に見せる。
            content += self._page_content(document, DIGEST_PAGES)
            payload = [{"role": "user", "content": content}]
            instructions = DIGEST_INSTRUCTIONS

        return await self._respond(
            instructions, payload, "document_digest", DIGEST_SCHEMA, DIGEST_TIMEOUT
        )

    async def consult(self, document: Document, question: str) -> dict[str, Any] | None:
        """全文とページ画像を読み直して質問に答える。

        要旨だけを instructions に置く設計の裏側。細部を訊かれたときに
        ここで読み直すので、「概要しかありません」とは言わせない。
        音声セッションとは別の HTTP 呼び出しなので、会話は止まらない。
        """
        if document.is_image:
            content: list[dict[str, Any]] = [
                {"type": "input_text", "text": f"# 資料（画像）\n{document.title}"},
                {"type": "input_image", "image_url": document.data_url()},
            ]
        else:
            content = [
                {
                    "type": "input_text",
                    "text": (
                        f"# 資料\n{document.title}（{document.name}）\n\n"
                        f"# 本文（全文）\n{document.text[:MAX_TEXT_CHARS]}"
                    ),
                }
            ]
            content += self._page_content(document, CONSULT_PAGES)
        content.append({"type": "input_text", "text": f"# 質問\n{question}"})

        return await self._respond(
            CONSULT_INSTRUCTIONS,
            [{"role": "user", "content": content}],
            "document_consult",
            CONSULT_SCHEMA,
            CONSULT_TIMEOUT,
        )

    def _cut_figures(self, document: Document) -> list[tuple[int, int, tuple]]:
        """要旨が挙げた図を、実際にページから切り出す。

        要旨づくりの後に行う。どこに何の図があるかは、ページ画像を見た
        モデルにしか分からないため。

        **要旨に載った図は必ず登録する。** 位置（bbox）が無い・不正・切り出しに
        失敗した場合は、その図があるページ全体を画像として使う。以前は黙って
        落としていたため、「Fig4 は出せるが Fig1 は登録されていない」という
        歯抜けが起きた。ページ全体なら図は必ず写っているので、落とすより良い。

        返り値は精緻化（_refine_figures）に渡す候補:
        (document.figures の添字, ページ番号, 切り出しに使ったページ座標の矩形)。
        bbox から切り出せた図だけが対象（ページ全体へのフォールバックは
        位置情報が無いので精緻化できない）。
        """
        raw = document.raw
        figures = document.digest.get("figures") or []
        if not figures or not document.pages:
            return []

        cut: list[Figure] = []
        pending: list[tuple[int, int, tuple]] = []
        dropped = 0
        for index, item in enumerate(figures[:MAX_FIGURES], start=1):
            if not isinstance(item, dict):
                continue
            page = int(item.get("page") or 0)
            if not 1 <= page <= len(document.pages):
                # ページ番号すら合っていない図は、出しても指し先にならない。
                dropped += 1
                continue
            bbox = list(item.get("bbox") or [])
            image = b""
            rect = _padded_bbox(bbox)
            if raw and rect is not None:
                # モデルの bbox は手がかり扱いで、実際の境界は余白解析で
                # 決め直す（_snap_bbox_to_content）。スナップの参照には
                # **パディング前**の bbox を渡す（パディングは参照を倍近く
                # 膨らませ、正しい塊が IoU で選ばれなくなる）。スナップ
                # できなければ従来どおり余白つきの bbox で切る。
                reference = _padded_bbox(bbox, pad=0.0)
                snapped = (
                    _snap_bbox_to_content(document.pages[page - 1], reference)
                    if reference is not None
                    else None
                )
                if snapped is not None:
                    rect = snapped
                image = _crop_page(raw, page, list(rect), pad=0.0)
            if image:
                pending.append((len(cut), page, rect))
            else:
                # 位置が分からなくても、そのページ全体なら図は必ず写っている。
                image = document.pages[page - 1]
            label = str(item.get("label") or f"図{index}").strip()
            cut.append(
                Figure(
                    label=label,
                    page=page,
                    summary=str(item.get("summary") or "").strip(),
                    image=image,
                    name=f"{document.name}#fig{index}.png",
                )
            )
        document.figures = cut
        if cut or dropped:
            self._warn(
                f"図を {len(cut)} 点登録しました"
                f"{f'（{dropped} 点はページ番号が不正で捨てた）' if dropped else ''}: "
                f"{document.name}"
            )
        return pending

    async def _refine_figures(
        self, document: Document, pending: list[tuple[int, int, tuple]]
    ) -> None:
        """粗く切り出した図を、図とキャプションだけに絞り直す（2段階目）。

        要旨づくりの bbox はページ全体を見て答えるため十数%ずれることがあり、
        「ページの適当なところが切り出される」として現れた（実際に報告された）。
        切り出した画像**だけ**を見せてその中での位置を答えさせると、見る範囲が
        狭いぶん正確になる。答えはページ座標に写し直して切り直す
        （`_compose_bbox`）。

        - 「図が写っていない」と答えた候補は、ページ全体の画像に戻す
          （場所を外した画像を並べる方が、無いより悪い）。
        - 呼び出しが失敗したら粗い切り出しのまま（会話は止めない）。
        """
        if not pending or not document.raw:
            return

        content: list[dict[str, Any]] = []
        for slot, (index, _page, _rect) in enumerate(pending, start=1):
            figure = document.figures[index]
            content.append(
                {"type": "input_text", "text": f"--- 候補{slot}: {figure.label} ---"}
            )
            content.append(
                {
                    "type": "input_image",
                    "image_url": "data:image/png;base64,"
                    + base64.b64encode(figure.image).decode(),
                }
            )

        result = await self._respond(
            REFINE_INSTRUCTIONS,
            [{"role": "user", "content": content}],
            "figure_refine",
            REFINE_SCHEMA,
            REFINE_TIMEOUT,
        )
        if result is None:
            return

        refined = 0
        for entry in result.get("figures") or []:
            if not isinstance(entry, dict):
                continue
            slot = int(entry.get("index") or 0)
            if not 1 <= slot <= len(pending):
                continue
            index, page, rect = pending[slot - 1]
            figure = document.figures[index]
            if not entry.get("contains_figure"):
                # 粗い切り出しが図を外していた。ページ全体なら必ず写っている。
                figure.image = document.pages[page - 1]
                refined += 1
                continue
            inner = list(entry.get("bbox") or [])
            checked = _padded_bbox(inner, pad=0.0)
            if checked is None:
                continue
            # ほぼ全面なら切り直す価値が無い（現状のままでよい）。
            if (checked[2] - checked[0]) * (checked[3] - checked[1]) > 0.9:
                continue
            composed_raw = _compose_bbox(rect, list(checked))
            composed = _padded_bbox(composed_raw, pad=REFINE_PAD)
            if composed is None:
                continue
            # 絞り直した矩形も余白解析でブロック境界へスナップする
            # （参照はパディング前の値。上と同じ理由）。
            reference = _padded_bbox(composed_raw, pad=0.0)
            snapped = (
                _snap_bbox_to_content(document.pages[page - 1], reference)
                if reference is not None
                else None
            )
            image = _crop_page(
                document.raw, page, list(snapped or composed), pad=0.0
            )
            if image:
                figure.image = image
                refined += 1
        if refined:
            self._warn(f"図の切り出しを {refined} 点絞り直しました: {document.name}")

    @staticmethod
    def _page_content(document: Document, limit: int) -> list[dict[str, Any]]:
        """ページ画像を、何ページ目かを添えて並べる。

        番号を添えないと、答えの中で「3ページの図」と言えない。
        """
        blocks: list[dict[str, Any]] = []
        for number, url in document.sampled_pages(limit):
            blocks.append({"type": "input_text", "text": f"--- {number}ページ ---"})
            blocks.append({"type": "input_image", "image_url": url})
        return blocks

    # ------------------------------------------------------------------
    async def _respond(
        self,
        instructions: str,
        payload: Any,
        schema_name: str,
        schema: dict[str, Any],
        timeout_sec: int,
    ) -> dict[str, Any] | None:
        if self._language == "en":
            instructions = instructions + ENGLISH_OUTPUT
        body = {
            "model": self._model,
            "instructions": instructions,
            "input": payload,
            "reasoning": {"effort": "low"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": schema_name,
                    "schema": schema,
                    "strict": True,
                }
            },
        }

        try:
            timeout = aiohttp.ClientTimeout(total=timeout_sec)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    RESPONSES_URL,
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=body,
                ) as response:
                    raw = await response.text()
                    if response.status != 200:
                        self._warn(f"{schema_name} に失敗 ({response.status}): {raw[:300]}")
                        return None
        except asyncio.TimeoutError:
            self._warn(f"{schema_name} がタイムアウトしました")
            return None
        except Exception as exc:
            self._warn(f"{schema_name} でエラー: {exc}")
            return None

        data = json.loads(raw)
        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    return json.loads(chunk["text"])
        return None

    def _warn(self, message: str) -> None:
        print(f"[資料] {message}", file=sys.stderr)
