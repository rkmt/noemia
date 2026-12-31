#!/usr/bin/env python3
"""資料の読み込みと受け渡しの検証。API を呼ばない（数秒）。

    python3 test_documents.py

ここが壊れると、AI が「資料には概要しかありません」「もう一度貼ってください」と
答えるようになる。実際にそう報告された。検査するのは次の契約。

- PDF から本文だけでなく**ページ画像**も取り出していること（図は本文に無い）
- 要旨の文面に、全文と図を参照できることが書かれていること
- 同じ資料を貼り直しても二重にならないこと
- 短い資料は全文とページ画像がそのまま会話へ貼られること
- 接続前に読んだ資料が捨てられないこと
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys

import noemia as rt
from thoughtspace.documents import Document, Figure, extract_content
from thoughtspace.graph import Thoughtspace

FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    status = "ok  " if condition else "FAIL"
    print(f"  [{status}] {message}")
    if not condition:
        FAILURES.append(message)


def minimal_pdf(text: str) -> bytes:
    """依存を増やさずに、poppler が読める最小の PDF を1ページ作る。"""
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 120] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    stream = f"BT /F1 12 Tf 20 60 Td ({text}) Tj ET"
    objects.append(f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream")

    out, offsets = "%PDF-1.4\n", []
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n{body}\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n"
    out += "".join(f"{offset:010d} 00000 n \n" for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n"
    return out.encode("latin-1")


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))


def make_shelf(loader=None) -> rt.DocumentShelf:
    """本物の graph と、何もしないブロードキャストを繋いだ棚。"""

    async def broadcast(message):
        return None

    return rt.DocumentShelf(loader, Thoughtspace(), broadcast, {})


def document(name="paper.pdf", text="本文", pages=0, digest=None) -> Document:
    return Document(
        name=name,
        source=name,
        text=text,
        pages=[b"\x89PNG" + bytes([i]) for i in range(pages)],
        digest=digest or {},
    )


# ----------------------------------------------------------------------
print("PDF から本文とページ画像の両方を取り出す")

if shutil.which("pdftotext") is None:
    print("  [skip] poppler が無いので飛ばします（brew install poppler）")
else:
    content = extract_content("mini.pdf", minimal_pdf("Latency was 4.7 seconds"))
    check(content is not None, "PDF を読み込める")
    if content is not None:
        text, pages = content
        check("4.7" in text, f"本文を取り出す (実際: {text.strip()[:40]!r})")
        if shutil.which("pdftoppm") is None:
            print("  [skip] pdftoppm が無いのでページ画像は飛ばします")
        else:
            check(len(pages) == 1, f"ページ画像を作る (実際: {len(pages)}枚)")
            check(
                bool(pages) and pages[0][:8] == b"\x89PNG\r\n\x1a\n",
                "ページ画像が PNG になっている",
            )

check(extract_content("memo.txt", "ただのメモ".encode()) == ("ただのメモ", []),
      "PDF 以外はページ画像を作らない")


# ----------------------------------------------------------------------
print("ページの間引き（図がどこにあるか分からないので全体から拾う）")

doc = document(pages=20)
sampled = [number for number, _ in doc.sampled_pages(8)]
check(len(sampled) == 8, f"上限の枚数に収める (実際: {len(sampled)}枚)")
check(sampled[0] == 1, "1ページ目は必ず含める")
check(sampled[-1] > 15, f"末尾側のページも拾う (実際: {sampled})")
check([n for n, _ in document(pages=3).sampled_pages(8)] == [1, 2, 3],
      "枚数が上限以下なら全ページ")
check(document(pages=0).sampled_pages(8) == [], "ページが無ければ空")
check(document(pages=3).page_url(2) is not None, "ページ番号で1枚取り出せる")
check(document(pages=3).page_url(9) is None, "無いページ番号は None")


# ----------------------------------------------------------------------
print("図の切り出し")

if shutil.which("pdftoppm") is None:
    print("  [skip] pdftoppm が無いので飛ばします")
else:
    from thoughtspace.documents import _crop_page, _png_size

    pdf = minimal_pdf("Figure 1 sample")
    full = _crop_page(pdf, 1, [0.0, 0.0, 1.0, 1.0])
    part = _crop_page(pdf, 1, [0.1, 0.1, 0.5, 0.5])
    check(bool(full) and bool(part), "ページの一部を切り出せる")
    if full and part:
        fw, fh = _png_size(full)
        pw, ph = _png_size(part)
        check(pw < fw and ph < fh, f"指定した領域だけになる (全体 {fw}x{fh} / 一部 {pw}x{ph})")

    check(_crop_page(pdf, 1, []) == b"", "bbox が無ければ切り出さない")
    check(_crop_page(pdf, 1, [0.6, 0.1, 0.2, 0.5]) == b"", "左右が逆の bbox は捨てる")
    check(_crop_page(pdf, 1, [-1, 0, 2, 1]) == b"", "範囲外の bbox は捨てる")
    check(_crop_page(b"", 1, [0, 0, 1, 1]) == b"", "PDF が無ければ何もしない")


def figured(**digest):
    doc = document(pages=2, digest=digest)
    doc.figures = [
        Figure(label="Figure 1", page=2, summary="遅延の分布",
               image=b"\x89PNG-fake", name="paper.pdf#fig1.png")
    ]
    return doc


extraction = figured(title="実験ノート", summary="遅延の測定", concepts=[]).as_extraction()
figure_refs = [r for r in extraction["references"] if r["kind"] == "図"]
check(len(figure_refs) == 1, "切り出した図が参照事例として並ぶ")
check(figure_refs and figure_refs[0]["media"] == "paper.pdf#fig1.png",
      "サムネイルの実体を指す")
check(figure_refs and "p.2" in figure_refs[0]["note"], "どのページの図かが分かる")
check(figure_refs and figure_refs[0]["topic"] == "前提資料", "前提資料の束に置く")
check(figure_refs and figure_refs[0]["group"] == "実験ノート",
      "同じ資料の図を棚で枠にまとめるためのグループキーが付く")

# ----------------------------------------------------------------------
print("図の切り出しの精緻化（座標の写像）")
from thoughtspace.documents import _compose_bbox, _padded_bbox

check(_padded_bbox([0.2, 0.2, 0.6, 0.6], pad=0.0) == (0.2, 0.2, 0.6, 0.6),
      "正しい bbox はそのまま通る")
check(_padded_bbox([0.6, 0.1, 0.2, 0.5]) is None, "左右が逆の bbox は捨てる")
check(_padded_bbox([0.0, 0.0, 1.0, 1.0], pad=0.07) == (0.0, 0.0, 1.0, 1.0),
      "余白はページの端で頭打ち")

# 切り出し画像の中央半分 → ページ座標では最初の矩形の中央半分
composed = _compose_bbox((0.2, 0.2, 0.6, 0.6), [0.25, 0.25, 0.75, 0.75])
check(all(abs(a - b) < 1e-9 for a, b in zip(composed, [0.3, 0.3, 0.5, 0.5])),
      f"精緻化の bbox がページ座標へ正しく写る (実際: {composed})")
composed_full = _compose_bbox((0.1, 0.3, 0.5, 0.9), [0.0, 0.0, 1.0, 1.0])
check(all(abs(a - b) < 1e-9 for a, b in zip(composed_full, [0.1, 0.3, 0.5, 0.9])),
      "全面 [0,0,1,1] なら元の矩形のまま")


# ----------------------------------------------------------------------
print("資料そのものが地図のノードになる")

extraction = figured(title="実験ノート", summary="遅延の測定",
                     concepts=[{"label": "応答の遅延", "type": "concept",
                                "importance": 0.7, "summary": "", "terms": []}]).as_extraction()
check(extraction["main_topic"] == "", "資料は会話の話題を乗っ取らない")
first = extraction["concepts"][0]
check(first["label"] == "実験ノート" and first["type"] == "document",
      f"資料そのものがノードになる (実際: {first})")
check(any(r["source"] == "実験ノート" for r in extraction["relationships"]),
      "資料から来た概念と線で繋がる")
check(all(r["relation"] == "論点" for r in extraction["relationships"]),
      "エッジ名は日本語（既定言語）")

# 英語モードでは、データとして残る文字列（エッジ名・図の注記）も英語になる
english_doc = figured(title="Lab Notes", summary="latency measurement",
                      concepts=[{"label": "response latency", "type": "concept",
                                 "importance": 0.7, "summary": "", "terms": []}])
english_doc.language = "en"
english = english_doc.as_extraction()
check(all(r["relation"] == "topic" for r in english["relationships"]),
      "--lang en では資料エッジ名も英語になる")
en_figures = [r for r in english["references"] if r["kind"] == "図"]
check(en_figures and "（" not in en_figures[0]["note"],
      "図の注記も英語の括弧になる（kind の列挙は画面側が訳す）")


# ----------------------------------------------------------------------
print("図を画面に出す（show_figure）")


async def showing() -> None:
    shelf = make_shelf()
    ws = FakeWS()
    shelf.attach(ws)
    sent: list[dict] = []
    shelf._broadcast = lambda m: asyncio.sleep(0, result=sent.append(m))

    doc = figured(title="実験ノート", summary="遅延の測定", concepts=[])
    shelf.documents = [doc]

    check(shelf.find_figure("Figure 1") is not None, "呼び名で図を見つける")
    check(shelf.find_figure("figure1") is not None, "表記の揺れを吸収する")
    check(shelf.find_figure("遅延の分布") is not None, "説明文でも見つかる")
    check(shelf.find_figure("") is not None, "指定が無ければ手元の図を出す")

    reply = await shelf.show_figure("Figure 1")
    shown = [m for m in sent if m.get("type") == "show_figure"]
    check(len(shown) == 1, f"画面へ表示を指示する (実際: {len(shown)}件)")
    check(shown and shown[0]["media"] == "paper.pdf#fig1.png", "どの画像かを渡す")
    check(shown and "p.2" in shown[0]["note"], "どの資料の何ページかを渡す")
    check(shown and "source" in shown[0], "図の下に出す出典（書誌）を渡す")
    check("表示しました" in reply, "AI には表示できたことを返す")
    check("描写ではなく" in reply, "見えているものを読み上げさせない")

    empty = make_shelf()
    empty.attach(FakeWS())
    check(empty.find_figure("Figure 1") is None, "図が無ければ見つからない")
    check("切り出せていません" in await empty.show_figure("Figure 1"), "無いときはそう返す")

    # 図が2点あるとき、当たらない呼び名で適当に選ばない
    two = make_shelf()
    two.attach(FakeWS())
    other = figured(title="別資料", summary="", concepts=[])
    other.name = "other.pdf"
    other.figures[0].label = "Figure 9"
    other.figures[0].name = "other.pdf#fig1.png"
    two.documents = [doc, other]
    check(two.find_figure("Figure 9")[1].label == "Figure 9", "複数あっても呼び名で選ぶ")
    check(two.find_figure("まったく別の何か") is None, "当たらなければ諦める")
    reply = await two.show_figure("まったく別の何か")
    check("Figure 9" in reply and "別資料" in reply,
          "特定できないときは、表示できる図の一覧を返して言い直させる")


asyncio.run(showing())


# ----------------------------------------------------------------------
print("複数の PDF に同じ「Figure 1」があるとき")


async def ambiguous() -> None:
    # 1本目と2本目、どちらにも Figure 1 がある（実際に報告された状況）
    first = figured(title="一本目の論文", summary="", concepts=[])
    first.name = "first.pdf"
    first.figures[0].name = "first.pdf#fig1.png"
    second = figured(title="二本目の論文", summary="", concepts=[])
    second.name = "second.pdf"
    second.figures[0].name = "second.pdf#fig1.png"

    shelf = make_shelf()
    shelf.attach(FakeWS())
    shelf.documents = [first, second]

    check(shelf.find_figure("Figure 1")[0] is second,
          "指定が無ければ、新しく読み込んだ方を選ぶ（以前は常に1本目だった）")
    check(shelf.find_figure("Figure 1", "一本目")[0] is first, "資料の題で選び分けられる")
    check(shelf.find_figure("Figure 1", "二本目")[0] is second, "2本目も指定できる")
    check(shelf.find_figure("二本目の論文のFigure 1")[0] is second,
          "figure に資料名を混ぜて呼んでも当たる")

    # 1本目を読み直した直後は、曖昧な「Figure 1」は1本目を指す
    shelf._active = "first.pdf"
    check(shelf.find_figure("Figure 1")[0] is first, "直近に触れた資料を優先する")

    # consult が図に基づいて答えたときは、読み直した資料の図を出す
    sent: list[dict] = []
    loader = FakeLoader({"found": True, "answer": "図1より遅延は2.4秒",
                         "quotes": [], "figure": "Figure 1"})
    consulting_shelf = make_shelf(loader)
    consulting_shelf.attach(FakeWS())
    consulting_shelf._broadcast = lambda m: asyncio.sleep(0, result=sent.append(m))
    consulting_shelf.documents = [first, second]
    await consulting_shelf.handle_function_call(
        "c9", json.dumps({"question": "図1は", "document": "一本目"})
    )
    await asyncio.sleep(0.05)
    shown = [m for m in sent if m.get("type") == "show_figure"]
    check(shown and shown[0]["media"] == "first.pdf#fig1.png",
          "読み直した資料の図を出す（新しい方の Figure 1 ではなく）")


class FakeLoader:
    def __init__(self, result):
        self.result = result
        self.asked = None

    async def consult(self, document, question):
        self.asked = (document, question)
        return self.result


asyncio.run(ambiguous())


# ----------------------------------------------------------------------
print("資料の取り違えを起こさない（find が黙って別の資料に落ちない）")


async def no_mixup() -> None:
    first = figured(title="Attention Is All You Need", summary="", concepts=[])
    first.name = "1706.03762"
    first.figures[0].name = "1706.03762#fig1.png"
    second = figured(title="Entity Workspace", summary="", concepts=[])
    second.name = "ew.pdf"
    second.figures[0].name = "ew.pdf#fig1.png"

    shelf = make_shelf()
    ws = FakeWS()
    shelf.attach(ws)
    sent: list[dict] = []
    shelf._broadcast = lambda m: asyncio.sleep(0, result=sent.append(m))
    shelf.documents = [first, second]

    # 題の言い方が揺れても正しい資料に当たる（正規化＋双方向包含）
    check(shelf.find("attention") is first, "大小・部分の違いを吸収して当てる")
    check(shelf.find("ＥＮＴＩＴＹ　Workspace") is second, "全角・空白も吸収する")

    # 当たらないときは None（以前はここで黙って1本目に落ちていた）
    check(shelf.find("全く別の論文") is None,
          "一致しない題は None（最初の資料に落ちない）")

    # 「知らない論文の Figure 1」→ 1本目の Figure 1 を出してはいけない
    reply = await shelf.show_figure("Figure 1", "全く別の論文")
    shown = [m for m in sent if m.get("type") == "show_figure"]
    check(shown == [], "資料が特定できないのに図を出さない（取り違えの再発防止）")
    check("Attention Is All You Need" in reply and "Entity Workspace" in reply,
          "何が表示できるかを一覧で返して言い直させる")

    # ページ表示・読み直しも同じ（間違った資料を黙って開かない）
    reply = await shelf.show_page(1, "全く別の論文")
    check("見つかりません" in reply and "Attention" in reply,
          "ページ表示も、無い資料はそう言って一覧を返す")
    await shelf.handle_function_call(
        "c1", json.dumps({"question": "評価は", "document": "全く別の論文"})
    )
    outputs = [m for m in ws.sent if m["item"].get("type") == "function_call_output"]
    check(outputs and "見つかりません" in outputs[-1]["item"]["output"],
          "読み直しも、無い資料を黙って別の資料にすり替えない")

    # 同名ファイルでも出どころが違えば共存する（図の配信名も衝突しない）
    same_name = make_shelf()
    same_name.attach(FakeWS())
    a = figured(title="一本目", summary="", concepts=[])
    a.source = "https://example.org/a/paper.pdf"
    b = figured(title="二本目", summary="", concepts=[])
    b.source = "https://example.com/b/paper.pdf"
    await same_name._accept(a)
    await same_name._accept(b)
    check(len(same_name.documents) == 2, "同名でも出どころが違えば両方残る")
    names = {d.name for d in same_name.documents}
    check(len(names) == 2, f"資料名が衝突しない (実際: {sorted(names)})")
    figure_names = {f.name for d in same_name.documents for f in d.figures}
    check(len(figure_names) == 2, f"図の配信名も衝突しない (実際: {sorted(figure_names)})")


asyncio.run(no_mixup())


# ----------------------------------------------------------------------
print("要旨に載った図は必ず登録される（歯抜けを作らない）")

with_pages = document(name="paper.pdf", text="本文", pages=3)
with_pages.raw = b""   # 切り出し不能な状況を作る（bbox があっても切れない）
with_pages.digest = {
    "figures": [
        {"label": "Figure 1", "page": 1, "summary": "全体構成", "bbox": []},        # 位置なし
        {"label": "Figure 2", "page": 2, "summary": "遅延の分布", "bbox": [0.6, 0.1, 0.2, 0.5]},  # 位置が不正
        {"label": "Figure 3", "page": 99, "summary": "存在しないページ", "bbox": []},  # ページ不正
    ]
}


from thoughtspace.documents import DocumentLoader

DocumentLoader._cut_figures(DocumentLoader.__new__(DocumentLoader), with_pages)
labels = [f.label for f in with_pages.figures]
check(labels == ["Figure 1", "Figure 2"],
      f"位置が取れない図も落とさない（以前は歯抜けになった）(実際: {labels})")
check(with_pages.figures[0].image == with_pages.pages[0],
      "位置が無い図は、そのページ全体を画像として使う")
check(all(f.image for f in with_pages.figures), "登録された図は必ず画像を持つ")
check("Figure 3" not in labels, "ページ番号すら不正な図は捨てる")


# ----------------------------------------------------------------------
print("任意のページを画面に出す（show_page）")


async def paging() -> None:
    shelf = make_shelf()
    shelf.attach(FakeWS())
    sent: list[dict] = []
    shelf._broadcast = lambda m: asyncio.sleep(0, result=sent.append(m))
    media: dict = {}
    shelf._media = media
    shelf.documents = [document(name="paper.pdf", text="本文", pages=3,
                                digest={"title": "実験ノート"})]

    reply = await shelf.show_page(2)
    shown = [m for m in sent if m.get("type") == "show_figure"]
    check(len(shown) == 1, "ページを画面へ出す")
    check(shown and shown[0]["media"] == "paper.pdf#p2.png", "そのページの画像を指す")
    check("paper.pdf#p2.png" in media, "配信できるよう登録する")
    check("表示しました" in reply, "AI には表示できたことを返す")

    check("全3ページです" in await shelf.show_page(9), "範囲外はページ数を教えて言い直させる")
    no_pages = make_shelf()
    no_pages.documents = [document(name="memo.txt", text="テキスト", pages=0,
                                   digest={"title": "メモ"})]
    check("ページ画像がありません" in await no_pages.show_page(1),
          "PDF でない資料はその旨を返す")
    check("まだ資料が" in await make_shelf().show_page(1), "資料が無いときも黙らない")


asyncio.run(paging())


# ----------------------------------------------------------------------
print("検索で見つけた論文を自分で読み込む（load_document）")


async def loading() -> None:
    shelf = make_shelf()
    ws = FakeWS()
    shelf.attach(ws)

    # 参照事例（検索結果）に出典 URL 付きの論文が並んでいる状況
    shelf._graph.add_web_references([
        {"title": "Entity Workspace", "kind": "論文", "note": "",
         "url": "https://arxiv.org/abs/2606.18413"},
    ])

    check(shelf.resolve_source("https://example.org/x.pdf") == "https://example.org/x.pdf",
          "URL はそのまま使う")
    check(shelf.resolve_source("Entity Workspace") == "https://arxiv.org/pdf/2606.18413",
          "参照事例の題から出典を引き、arXiv の abs は PDF に変換する")
    check(shelf.resolve_source("Entity") == "https://arxiv.org/pdf/2606.18413",
          "題の一部でも引ける")
    check(shelf.resolve_source("知らない論文") == "", "出典が無ければ空")

    # 読み込みの流れ: 即座に返し、裏で読み、完了を会話へ差し込む
    loaded: list[str] = []

    async def fake_add(url):
        loaded.append(url)
        return document(name="ew.pdf", text="本文" * 100, pages=4,
                        digest={"title": "Entity Workspace"})

    shelf.add_from_source = fake_add
    await shelf.handle_load_call("c1", json.dumps({"source": "Entity Workspace"}))
    outputs = [m for m in ws.sent if m["item"].get("type") == "function_call_output"]
    check(len(outputs) == 1 and "待たずに" in outputs[0]["item"]["output"],
          "function call には即座に返す（読み込みを待たない）")

    await asyncio.sleep(0.05)
    check(loaded == ["https://arxiv.org/pdf/2606.18413"], "裏で実際に読みに行く")
    injected = json.dumps(ws.sent, ensure_ascii=False)
    check("読み込みました" in injected, "完了を会話へ差し込む")
    check("4ページ" in injected, "何が手元に来たかを伝える")

    # 出典が引けないときは、ユーザーに頼む前に URL を求める
    ws2 = FakeWS()
    shelf.attach(ws2)
    await shelf.handle_load_call("c2", json.dumps({"source": "全く知らない資料"}))
    outputs = [m for m in ws2.sent if m["item"].get("type") == "function_call_output"]
    check(outputs and "分かりませんでした" in outputs[0]["item"]["output"],
          "出典不明はその旨を返す（黙らない）")


asyncio.run(loading())


# ----------------------------------------------------------------------
print("出典（書誌）の組み立てと受け渡し")

cited = document(digest={
    "title": "Attention Is All You Need",
    "authors": ["Ashish Vaswani", "Noam Shazeer", "Niki Parmar", "Jakob Uszkoreit",
                "Llion Jones"],
    "venue": "NeurIPS", "year": "2017", "summary": "",
})
line = cited.citation()
check("Vaswani" in line and "et al." in line, f"著者は4名+et al. ({line!r})")
check("NeurIPS, 2017" in line, "学会と年が入る")

sparse = document(digest={"title": "無題のメモ"})
check(sparse.citation() == "無題のメモ.", "書誌が無ければ題だけ（推測で埋めない）")

# 図を表示したときの出典が AI の返答にも入る（出典を聞かれたときの正解になる）
async def figure_source() -> None:
    shelf = make_shelf()
    shelf.attach(FakeWS())
    sent: list[dict] = []
    shelf._broadcast = lambda m: asyncio.sleep(0, result=sent.append(m))
    doc = figured(title="Attention Is All You Need", summary="", concepts=[])
    doc.digest.update({"authors": ["Ashish Vaswani"], "venue": "NeurIPS", "year": "2017"})
    shelf.documents = [doc]
    reply = await shelf.show_figure("Figure 1")
    shown = [m for m in sent if m.get("type") == "show_figure"][0]
    check("Vaswani" in shown["source"] and "2017" in shown["source"],
          "画面の図の下に書誌が出る")
    check("Vaswani" in reply and "推測で補わない" in reply,
          "AI にも書誌を渡し、推測で答えさせない")

asyncio.run(figure_source())

# 資料の案内文にも書誌が載る（「どの論文？」に正確に答える材料）
biblio_shelf = make_shelf()
biblio_shelf.documents = [cited]
check("書誌: " in biblio_shelf.prompt_block() and "NeurIPS" in biblio_shelf.prompt_block(),
      "instructions に書誌が載る")


# ----------------------------------------------------------------------
print("ウェブページのプレビュー（POST /preview）")


async def previewing() -> None:
    import aiohttp
    from thoughtspace.server import ThoughtspaceServer

    async def on_preview(url):
        return {"ok": True, "media": "preview1.png"}

    server = ThoughtspaceServer(Thoughtspace(), "127.0.0.1", 8792, on_preview=on_preview)
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            async def post(url):
                async with session.post("http://127.0.0.1:8792/preview",
                                        json={"url": url}) as response:
                    return response.status
            check(await post("https://example.com/") == 200, "http(s) は受ける")
            for bad in ("file:///etc/passwd", "/etc/passwd", ""):
                check(await post(bad) == 400, f"{bad!r} は弾く（ローカルを写させない）")
    finally:
        await server.stop()

    # 同じ URL は撮り直さない（Chrome の起動は重い）
    shelf = make_shelf()
    calls = []
    import thoughtspace.documents as documents_module
    original = documents_module.page_screenshot
    documents_module.page_screenshot = lambda url: calls.append(url) or b"\x89PNG fake"
    try:
        first = await shelf.preview("https://example.com/")
        second = await shelf.preview("https://example.com/")
        check(first == second and len(calls) == 1, "同じページは1回しか撮らない")
        check(first in shelf._media, "撮ったものは配信できる")
    finally:
        documents_module.page_screenshot = original


asyncio.run(previewing())


# ----------------------------------------------------------------------
print("画面キャプチャは全体を写す（look_at_screen）")


async def capturing() -> None:
    import thoughtspace.documents as documents_module

    bridge = rt.ScreenBridge(lambda m: None)
    bridge.set_url("http://127.0.0.1:9999/")

    original = documents_module.page_screenshot
    calls = []
    documents_module.page_screenshot = (
        lambda url, w=0, h=0, vt=True, dc=True: calls.append((url, w, h)) or b"\x89PNG whole-screen"
    )
    try:
        image = await bridge.capture()
        check(image is not None and image.startswith("data:image/png;base64,"),
              "ヘッドレスで画面全体を撮って data URI にする")
        check(calls and calls[0][0].startswith("http://127.0.0.1:9999/"),
              "撮るのは UI 自身の URL（地図だけでなく全パネルが写る）")

        # Chrome が無い等で撮れなければ、従来の地図だけの経路（ブラウザ要求）へ
        documents_module.page_screenshot = lambda url, w=0, h=0, vt=True, dc=True: b""
        fallback = rt.ScreenBridge(lambda m: None)
        fallback.set_url("http://127.0.0.1:9999/")
        check(await fallback.capture(timeout=0.01) is None,
              "撮れず、ブラウザも居なければ None（黙って壊れない）")
    finally:
        documents_module.page_screenshot = original


asyncio.run(capturing())


# ----------------------------------------------------------------------
print("外部を参照しているノードの印")

from_url = Document(name="paper.pdf", source="https://example.org/paper.pdf",
                    text="本文", digest={"title": "外部の論文"})
node = from_url.as_extraction()["concepts"][0]
check(node["url"] == "https://example.org/paper.pdf", "URL から読んだ資料は参照先を持つ")

from_file = Document(name="paper.pdf", source="/home/me/paper.pdf",
                     text="本文", digest={"title": "手元の論文"})
check(from_file.as_extraction()["concepts"][0]["url"] == "",
      "ローカルのパスは持たせない（ブラウザから開けない）")


# ----------------------------------------------------------------------
print("要旨の文面")

doc = document(
    text="x" * 5000,
    pages=4,
    digest={
        "title": "実験ノート",
        "summary": "遅延の測定",
        "key_claims": ["遅延は3秒未満"],
        "figures": [{"label": "Figure 1", "page": 2, "summary": "遅延の分布"}],
    },
)
block = doc.as_prompt_block()
check("Figure 1" in block and "p.2" in block, "図の存在と場所を知らせる")
check("consult_document" in block, "全文と図を参照する手段を知らせる")

shelf = make_shelf()
shelf.documents = [doc]
guide = shelf.prompt_block()
check("貼り直し" in guide or "貼ってください" in guide, "貼り直しについて明示的に触れる")
check("絶対に言わないでください" in guide, "「概要しかない」と言わせない指示がある")
check("見えません" in guide, "図について「見えません」と答えさせない指示がある")
check(make_shelf().prompt_block() == "",
      "資料が無いときは何も足さない")


# ----------------------------------------------------------------------
print("貼り直しと選択")


async def shelf_behaviour() -> None:
    shelf = make_shelf()
    ws = FakeWS()

    first = document(name="paper.pdf", text="v1", digest={"title": "初稿"})
    second = document(name="paper.pdf", text="v2", digest={"title": "改稿"})
    other = document(name="notes.txt", text="別の資料", digest={"title": "メモ"})

    shelf.documents = [first]
    shelf.attach(ws)
    await shelf._accept(second)
    check(len(shelf.documents) == 1, f"同じ名前なら置き換える (実際: {len(shelf.documents)}件)")
    check(shelf.documents[0].text == "v2", "新しい方を残す")

    await shelf._accept(other)
    check(len(shelf.documents) == 2, "違う資料は積む")
    check(shelf.find("メモ") is other, "題の一部で選べる")
    check(shelf.find("") is not None, "指定が無くても1件返す")
    check(make_shelf().find("") is None, "資料が無ければ None")


asyncio.run(shelf_behaviour())


# ----------------------------------------------------------------------
print("会話への貼り付け")


async def sharing() -> None:
    # 短い資料は全文とページ画像をそのまま貼る
    shelf = make_shelf()
    ws = FakeWS()
    shelf.attach(ws)
    await shelf._share_text(document(text="短い資料の全文", pages=2))
    kinds = [c["type"] for c in ws.sent[0]["item"]["content"]] if ws.sent else []
    check("短い資料の全文" in json.dumps(ws.sent, ensure_ascii=False), "全文を貼る")
    check(kinds.count("input_image") == 2, f"ページ画像も貼る (実際: {kinds})")

    # 中身が同じ資料を貼り直されても、会話には二重に入れない
    await shelf._share_text(document(text="短い資料の全文", pages=2))
    check(len(ws.sent) == 1, f"同じ資料は貼り直しても1回だけ (実際: {len(ws.sent)}回)")
    await shelf._share_text(document(text="改稿された全文", pages=2))
    check(len(ws.sent) == 2, "中身が変わっていれば貼り直す")

    # 長い資料は貼らない（要旨 + consult に任せる）
    shelf = make_shelf()
    ws = FakeWS()
    shelf.attach(ws)
    await shelf._share_text(document(text="あ" * (rt.INLINE_TEXT_CHARS + 1)))
    check(ws.sent == [], "上限を超える資料は会話に貼らない")

    # ページが多い PDF は画像を貼らない（文脈を食い潰さない）
    shelf = make_shelf()
    ws = FakeWS()
    shelf.attach(ws)
    await shelf._share_text(document(text="短い", pages=rt.INLINE_PAGE_LIMIT + 1))
    kinds = [c["type"] for c in ws.sent[0]["item"]["content"]]
    check("input_image" not in kinds, f"ページ数が多ければ画像は貼らない (実際: {kinds})")

    # 接続前に読んだ資料を捨てない（--document の経路）
    shelf = make_shelf()
    await shelf._share_text(document(text="起動時に読んだ資料"))
    check(len(shelf._pending_share) == 1, "接続前は持ち越す")
    ws = FakeWS()
    shelf.attach(ws)
    await shelf.share_pending()
    check("起動時に読んだ資料" in json.dumps(ws.sent, ensure_ascii=False), "接続後に貼る")
    await shelf.share_pending()
    check(len(ws.sent) == 1, "二重には貼らない")


asyncio.run(sharing())


# ----------------------------------------------------------------------
print("URL を貼って読み込む（POST /fetch）")


async def fetching() -> None:
    import aiohttp
    from thoughtspace.server import ThoughtspaceServer

    asked: list[str] = []

    async def on_fetch(url):
        asked.append(url)
        return {"ok": True, "title": "貼られた資料", "chars": 120, "pages": 0}

    server = ThoughtspaceServer(Thoughtspace(), "127.0.0.1", 8791, on_fetch=on_fetch)
    await server.start()
    try:
        async with aiohttp.ClientSession() as session:
            async def post(url):
                async with session.post(
                    "http://127.0.0.1:8791/fetch", json={"url": url}
                ) as response:
                    return response.status, await response.json()

            status, body = await post("https://example.com/paper.pdf")
            check(status == 200 and body.get("ok"), f"http(s) の URL を受け取る (実際: {body})")
            check(asked == ["https://example.com/paper.pdf"], "そのまま棚へ渡す")

            # ローカルパスを渡されても読みに行かない。
            # DocumentShelf の入口はローカルファイルも読めるので、ここで絞らないと
            # 画面に文字列を貼るだけでサーバ上のファイルを会話へ流し込めてしまう。
            for bad in ["/etc/passwd", "file:///etc/passwd", "~/secret.txt", ""]:
                status, body = await post(bad)
                check(status == 400, f"{bad!r} は受け付けない (実際: {status})")
            check(len(asked) == 1, "弾いたものは棚へ渡さない")

            # 静的ファイルにもキャッシュ禁止。古い app.js がブラウザに残ると、
            # 「新しいトグルは見える（HTML は新しい）のに押しても効かない
            # （JS は古い）」という原因の分からない不具合として現れる。
            async with session.get("http://127.0.0.1:8791/static/app.js") as response:
                check(response.status == 200
                      and response.headers.get("Cache-Control") == "no-store",
                      "静的ファイルの配信に no-store が付く")

            # index.html の app.js / style.css には更新時刻のバージョンが付く。
            # no-store 以前の版で保存されたキャッシュは URL が同じ限り居座る
            # ので、URL 自体を変えて確実に外す。
            async with session.get("http://127.0.0.1:8791/") as response:
                body = await response.text()
                check("app.js?v=" in body and "style.css?v=" in body,
                      "index.html の静的 URL にキャッシュバスターが付く")
    finally:
        await server.stop()


asyncio.run(fetching())


# ----------------------------------------------------------------------
print("資料を読み直す（consult_document）")


class FakeLoader:
    def __init__(self, result):
        self.result = result
        self.asked = None

    async def consult(self, document, question):
        self.asked = (document, question)
        return self.result


async def consulting() -> None:
    loader = FakeLoader({"found": True, "answer": "遅延は2.4秒でした", "quotes": ["2.4 s"]})
    shelf = make_shelf(loader)
    ws = FakeWS()
    shelf.attach(ws)
    shelf.documents = [document(digest={"title": "実験ノート"})]

    await shelf.handle_function_call("call1", json.dumps({"question": "遅延は", "document": ""}))
    outputs = [m for m in ws.sent if m["item"].get("type") == "function_call_output"]
    check(len(outputs) == 1, "function call には即座に返す（待たない）")
    check("待たずに" in outputs[0]["item"]["output"], "待たずに会話を続けるよう返す")

    await asyncio.sleep(0.05)   # 裏の読み直しが終わるのを待つ
    injected = json.dumps(ws.sent, ensure_ascii=False)
    check(loader.asked is not None and loader.asked[1] == "遅延は", "全文を読み直しに行く")
    check("遅延は2.4秒でした" in injected, "答えを会話へ差し込む")
    check("読み上げ禁止" in injected, "通知の地の文を読み上げさせない")
    check("response.create" in injected, "応答中でなければ発話を促す")

    # 資料が無いときに黙り込まない（function call に応答が返らないと会話が止まる）
    empty = make_shelf(FakeLoader(None))
    ws = FakeWS()
    empty.attach(ws)
    await empty.handle_function_call("call2", json.dumps({"question": "何か", "document": ""}))
    outputs = [m for m in ws.sent if m["item"].get("type") == "function_call_output"]
    check(len(outputs) == 1, "資料が無くても function call に必ず答える")


asyncio.run(consulting())


# ----------------------------------------------------------------------
print("ページの埋め込み可否（生のページ vs 画像）")
from thoughtspace.documents import frame_allowed

check(frame_allowed({}), "制限ヘッダが無ければ埋め込める")
check(not frame_allowed({"X-Frame-Options": "DENY"}), "X-Frame-Options: DENY は不可")
check(not frame_allowed({"X-Frame-Options": "SAMEORIGIN"}), "SAMEORIGIN も不可")
check(not frame_allowed({"Content-Security-Policy": "frame-ancestors 'self'"}),
      "frame-ancestors 'self' は不可")
check(not frame_allowed({"Content-Security-Policy": "default-src *; frame-ancestors 'none'"}),
      "frame-ancestors 'none' は不可")
check(frame_allowed({"Content-Security-Policy": "frame-ancestors *"}),
      "frame-ancestors * は可")
check(frame_allowed({"Content-Security-Policy": "frame-ancestors https:"}),
      "https: の全許可は可")
check(frame_allowed({"Content-Security-Policy": "default-src 'self'"}),
      "frame-ancestors の無い CSP は埋め込みと無関係")


# ----------------------------------------------------------------------
print("資料のコピーは docs/ に残り、再開時に読み直せる")


async def docs_persistence() -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        docs = Path(tmp) / "docs"
        shelf = make_shelf()
        shelf.set_save_dir(docs)

        # 受け入れた資料（PDF 相当: raw を持つ）のコピーが保存される
        doc = document(name="paper.pdf", text="本文", digest={"title": "論文"})
        doc.raw = b"%PDF-raw-bytes"
        await shelf._accept(doc)
        check((docs / "paper.pdf").read_bytes() == b"%PDF-raw-bytes",
              "raw（PDF の実体）が docs/ に保存される")

        # テキスト資料は本文を保存（拡張子が無ければ .txt）
        note = document(name="memo", text="テキストの中身", digest={"title": "メモ"})
        await shelf._accept(note)
        check((docs / "memo.txt").read_text() == "テキストの中身",
              "テキスト資料は本文が保存される")

        # docs/ から読み直したもの（再開）は、また保存しない（増殖防止）
        before = sorted(p.name for p in docs.iterdir())
        again = document(name="paper.pdf", text="本文", digest={"title": "論文"})
        again.raw = b"%PDF-raw-bytes"
        again.source = str(docs / "paper.pdf")
        await shelf._accept(again)
        check(sorted(p.name for p in docs.iterdir()) == before,
              "同じ docs/ から読んだ資料は保存し直さない")

        # 再開時の読み直し: docs/ の中身が棚に戻る
        class ReloadLoader:
            def __init__(self):
                self.loaded = []

            async def from_source(self, source):
                self.loaded.append(source)
                return document(name=Path(source).name, text="再読込",
                                digest={"title": Path(source).stem})

        loader = ReloadLoader()
        shelf2 = make_shelf(loader)
        await shelf2.reload_saved(docs)
        check(len(shelf2.documents) == 2 and len(loader.loaded) == 2,
              f"docs/ の全資料が棚に戻る (実際: {len(shelf2.documents)}件)")


asyncio.run(docs_persistence())


# ----------------------------------------------------------------------
print("load_document はセッション内のファイル名も解決する")


def file_resolution() -> None:
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        session = Path(tmp)
        (session / "note.md").write_text("生成したノート", encoding="utf-8")
        (session / "docs").mkdir()
        (session / "docs" / "paper.pdf").write_bytes(b"%PDF")
        (session / ".." / "secret.txt")  # 外のファイル（作らない）

        shelf = make_shelf()
        shelf.set_file_dirs([session, session / "docs"])

        check(shelf.resolve_source("note.md") == str(session / "note.md"),
              "自分が保存したファイル名で解決できる（もう一回読み込んで）")
        check(shelf.resolve_source("paper.pdf") == str(session / "docs" / "paper.pdf"),
              "docs/ の資料もファイル名で解決できる")
        check(shelf.resolve_source("../note.md") == str(session / "note.md"),
              "パス区切りは剥がして basename で照合する")
        outside = Path(tmp).parent / "outside.txt"
        try:
            outside.write_text("外", encoding="utf-8")
            check(shelf.resolve_source(str(outside)) == "",
                  "登録ディレクトリの外のパスは解決しない（任意ファイルを読ませない）")
        finally:
            outside.unlink(missing_ok=True)
        check(shelf.resolve_source("https://example.com/x.pdf").startswith("https://"),
              "URL は従来どおり通る")
        check(shelf.resolve_source("無いファイル.md") == "", "無ければ空（従来の案内へ）")


file_resolution()


# ----------------------------------------------------------------------
print("Word 系（docx / rtf）のテキスト化")

if shutil.which("textutil") is None:
    print("  [skip] textutil が無いので飛ばします（macOS 以外）")
else:
    rtf = rb"{\rtf1\ansi Hello NoemaScape.}"
    content = extract_content("note.rtf", rtf)
    check(content is not None and "Hello NoemaScape" in content[0],
          "rtf を textutil でテキストにできる")
    check(extract_content("note.docx", b"PK\x03\x04broken-zip") is None,
          "壊れた docx は None（文字化けを本文として通さない）")


# ----------------------------------------------------------------------
print("ドロップした資料は右の棚にもカードとして残る")


async def document_cards() -> None:
    shelf = make_shelf()
    doc = document(name="draft.pdf", text="本文", pages=2,
                   digest={"title": "設計ドラフト", "summary": "設計の要点をまとめた資料"})
    await shelf._accept(doc)

    refs = shelf._graph.reference_list()
    card = next((r for r in refs if r["title"] == "設計ドラフト"), None)
    check(card is not None, "資料そのものがカードになる（地図のノードと重なっても落とさない）")
    check(card is not None and card["kind"] == "資料"
          and card["group"] == "設計ドラフト",
          "種別は「資料」・図のカードと同じ group で枠にまとまる")
    check(card is not None and card["media"] == "draft.pdf#p1.png"
          and "draft.pdf#p1.png" in shelf._media,
          "1ページ目がサムネイルとして配信される")

    # 読み込めなかった URL も、貼った事実をカードとして残す
    url = "https://example.com/very/long/path/to/some/paper"
    await shelf.note_failed_url(url)
    refs = shelf._graph.reference_list()
    card = next((r for r in refs if r.get("url") == url), None)
    check(card is not None and "読み込めませんでした" in card["note"],
          "失敗した URL もカードから開き直せる")
    check(card is not None and len(card["title"]) <= 30, "題は URL を短く刻んだもの")


asyncio.run(document_cards())


# ----------------------------------------------------------------------
print()
if FAILURES:
    print(f"{len(FAILURES)} 件失敗:")
    for message in FAILURES:
        print(f"  - {message}")
    sys.exit(1)
print("すべて通過")
