#!/usr/bin/env python3
"""グラフ統合ロジックの検証。API を呼ばないので単体で速く回せる。

    python3 test_graph.py

ノード同定は Thoughtspace の要で、ここが緩いと同じ概念が二重にノード化され、
逆に厳しすぎると別概念が融合する。閾値をいじったら必ずこれを通すこと。
"""

from __future__ import annotations

import sys

from thoughtspace.graph import PRUNE_BELOW, Thoughtspace


def extraction(**overrides):
    base = {
        "main_topic": "",
        "subtopics": [],
        "concepts": [],
        "relationships": [],
        "questions": [],
        "assumptions": [],
        "uncertainties": [],
        "important_terms": [],
        "focus": [],
    }
    base.update(overrides)
    return base


def concept(label, importance=0.6, node_type="concept", terms=None):
    return {
        "label": label,
        "type": node_type,
        "importance": importance,
        "summary": "",
        "terms": terms or [],
    }


FAILURES: list[str] = []


def check(condition: bool, message: str) -> None:
    status = "ok  " if condition else "FAIL"
    print(f"  [{status}] {message}")
    if not condition:
        FAILURES.append(message)


# ----------------------------------------------------------------------
print("表記ゆれの統合")
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("Xerox PARC")]))
ts.apply_extraction(extraction(concepts=[concept("xerox parc")]))
ts.apply_extraction(extraction(concepts=[concept("Ｘｅｒｏｘ　ＰＡＲＣ")]))
check(len(ts.nodes) == 1, f"大文字小文字・全角・空白の違いを1ノードに統合 (実際: {len(ts.nodes)})")

# ----------------------------------------------------------------------
print("発話途中の断片からの復帰")
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("Xerox P")]))
ts.apply_extraction(extraction(concepts=[concept("Xerox PARC")]))
check(len(ts.nodes) == 1, f"切れ端と完全形を統合 (実際: {len(ts.nodes)})")
label = next(iter(ts.nodes.values())).label
check(label == "Xerox PARC", f"より完全なラベルに昇格 (実際: {label!r})")

# ----------------------------------------------------------------------
print("修飾違いの統合")
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("PARC起源説")]))
ts.apply_extraction(extraction(concepts=[concept("Xerox PARC起源説")]))
check(len(ts.nodes) == 1, f"包含関係にある概念を統合 (実際: {len(ts.nodes)})")

# ----------------------------------------------------------------------
print("過剰統合していないこと")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(concepts=[concept("AI"), concept("AR"), concept("GUI"), concept("CUI")])
)
check(len(ts.nodes) == 4, f"短い別語を融合しない (実際: {len(ts.nodes)})")

ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("直接操作"), concept("間接照明")]))
check(len(ts.nodes) == 2, f"無関係な4文字語を融合しない (実際: {len(ts.nodes)})")

ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("認知科学"), concept("認知")]))
check(len(ts.nodes) == 2, f"長さ比が離れた包含は統合しない (実際: {len(ts.nodes)})")

# ----------------------------------------------------------------------
print("重要度の減衰と削除")
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("一時的な話題", importance=0.4)]))
node_id = next(iter(ts.nodes))
for _ in range(12):
    ts.apply_extraction(extraction(concepts=[concept("別の話題")]))
check(node_id not in ts.nodes, "触れられなくなった概念が消える")
check("別の話題" in [n.label for n in ts.nodes.values()], "話され続けている概念は残る")

print("pin されたノードは消えない（外すのはクリックだけ）")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(concepts=[concept("重要な前提", importance=0.4),
                         concept("普通の話", importance=0.4)])
)
pinned_id = ts.resolve("重要な前提")
check(ts.toggle_node_pin(pinned_id) is True, "クリックでピンが入る")
check(ts.toggle_node_pin("存在しないid") is None, "無いノードは None（落ちない）")
for _ in range(20):
    ts.apply_extraction(extraction(concepts=[concept("別の話題")]))
check(pinned_id in ts.nodes, "ピンしたノードは残る")
check(ts.resolve("普通の話") is None, "ピンしていない同格のノードは先に消える")
check("重要な前提" in ts.pinned_highlights(), "ピン一覧（まとめで必ず拾う）に載る")
for _ in range(80):
    ts.apply_extraction(extraction(concepts=[concept("別の話題")]))
check(pinned_id in ts.nodes, "どれだけ議論が進んでも消えない（減衰・削除の対象外）")

# 上限あふれ（MAX_NODES）でもピンは落とされない
for step in range(5):
    ts.apply_extraction(
        extraction(concepts=[concept(f"概念{step * 12 + i}", importance=0.9)
                             for i in range(12)])
    )
check(pinned_id in ts.nodes, "上限あふれでもピンは落とされない")

# ピンを外せば普通のノードに戻り、やがて消える
ts.toggle_node_pin(pinned_id)
for _ in range(30):
    ts.apply_extraction(extraction(concepts=[concept("別の話題")]))
check(pinned_id not in ts.nodes, "ピンを外せば普通に減衰して消える")

# 要点のピン（クリックでトグル・抽出で入れ替わっても記憶される）
kp = Thoughtspace()
kp.apply_extraction(extraction(key_points=[{"text": "応答の遅延", "terms": []}]))
check(kp.toggle_point_pin("応答の遅延") is True, "要点のピンが入る")
patch = kp.apply_extraction(extraction(key_points=[{"text": "別の要点", "terms": []}]))
check(patch["pinned_points"] == ["応答の遅延"],
      "箇条書きが入れ替わってもピンは記憶され、パッチで画面へ届く")
check("応答の遅延" in kp.pinned_highlights(), "ピン一覧に載る")
check(kp.toggle_point_pin("応答の遅延") is False, "もう一度で解除（トグル）")

restored_pin = Thoughtspace()
kp.toggle_point_pin("残す論点")
restored_pin.import_state(kp.export_state())
check(restored_pin.pinned_points == ["残す論点"], "復元してもピンが残る")

# ----------------------------------------------------------------------
print("話題の追随")
ts = Thoughtspace()
ts.apply_extraction(extraction(main_topic="GUIの歴史", concepts=[concept("Xerox PARC")]))
ts.apply_extraction(extraction(main_topic="AIエージェント", concepts=[concept("自律性")]))
check(ts.main_topic == "AIエージェント", f"main_topic が移る (実際: {ts.main_topic!r})")

ts.apply_extraction(extraction(main_topic="共有思考空間", concepts=[concept("外部認知")]))
topics = [n.label for n in ts.nodes.values() if n.type == "topic"]
check(topics == ["共有思考空間"], f"topic 型は常に1つだけ (実際: {topics})")
check(
    any(n.label == "GUIの歴史" and n.type == "concept" for n in ts.nodes.values()),
    "過去の話題は概念として地図に残る",
)

# ----------------------------------------------------------------------
print("パッチの内容")
ts = Thoughtspace()
ts.apply_extraction(extraction(main_topic="GUI", concepts=[concept("Alto")]))
patch = ts.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("Smalltalk")],
        relationships=[{"source": "Alto", "target": "Smalltalk", "relation": "実装"}],
    )
)
check(patch["type"] == "patch", "patch 型を返す")
new_labels = [n["label"] for n in patch["nodes_upsert"]]
check("Smalltalk" in new_labels, "新規ノードが差分に含まれる")
check(len(patch["edges_upsert"]) >= 1, "新規エッジが差分に含まれる")
check(all(e["source"] in ts.nodes and e["target"] in ts.nodes for e in patch["edges_upsert"]),
      "エッジの端点が実在する")

print("エッジは端点が消えると一緒に消える")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="話題",
        concepts=[concept("A", importance=0.3), concept("B", importance=0.3)],
        relationships=[{"source": "A", "target": "B", "relation": "関連"}],
    )
)
for _ in range(15):
    ts.apply_extraction(extraction(main_topic="話題", concepts=[concept("C")]))
check(
    all(e.source in ts.nodes and e.target in ts.nodes for e in ts.edges.values()),
    "孤立したエッジが残らない",
)

# ----------------------------------------------------------------------
print("上限を超えない")
ts = Thoughtspace()
for round_index in range(12):
    ts.apply_extraction(
        extraction(concepts=[concept(f"概念{round_index}_{i}") for i in range(10)])
    )
check(len(ts.nodes) <= 60, f"ノード数が上限内 (実際: {len(ts.nodes)})")

# ----------------------------------------------------------------------
print("発話との即時照合")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="GUIの起源",
        concepts=[
            concept("記憶の外部化", terms=["記憶の外部化", "外部化"]),
            concept("PARC起源説", terms=["Xerox PARC", "パーク"]),
            concept("対話内生成", terms=["対話の中で生成"]),
        ],
    )
)


def mentioned(text):
    return sorted(ts.nodes[i].label for i in ts.find_mentions(text))


check(mentioned("それって記憶の外部化だよね") == ["記憶の外部化"], "ラベルそのままの言及を拾う")
check(mentioned("パークで生まれた技術です") == ["PARC起源説"], "会話で使われた言い方（terms）で拾う")
check(mentioned("対話の中で生成されるのが違い") == ["対話内生成"], "ラベルと違う言い回しでも拾う")
check(mentioned("ＸＥＲＯＸ　ＰＡＲＣ の話") == ["PARC起源説"], "全角・空白の違いを吸収する")
check(mentioned("今日はいい天気ですね") == [], "無関係な発話では何も拾わない")

ts.apply_extraction(extraction(concepts=[concept("雑音", terms=["あ", "1"])]))
check(
    mentioned("あああ 1234") == [],
    "2文字未満の terms は照合に使わない（何にでも当たるため）",
)

# ----------------------------------------------------------------------
print("同じ組の関係は1本にまとめる")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("直接操作"), concept("Alto")],
        relationships=[
            {"source": "GUI", "target": "直接操作", "relation": "前提"},
            {"source": "GUI", "target": "直接操作", "relation": "例"},
            # 向きが逆でも同じ繋がりとして扱う
            {"source": "直接操作", "target": "GUI", "relation": "対比"},
        ],
    )
)
pair = [e for e in ts.edges.values() if {ts.nodes[e.source].label, ts.nodes[e.target].label}
        == {"GUI", "直接操作"}]
check(len(pair) == 1, f"3つの関係が1本になる (実際: {len(pair)}本)")
edge = pair[0]
check(edge.to_dict()["count"] == 3, f"束ねた本数を持つ (実際: {edge.to_dict()['count']})")
check(edge.to_dict()["relation"] == "対比・例",
      f"線の上には新しい順に2つまで書く (実際: {edge.to_dict()['relation']!r})")

before = edge.weight
ts.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("直接操作")],
        relationships=[{"source": "GUI", "target": "直接操作", "relation": "前提"}],
    )
)
check(edge.weight > before, "結び直されるたびに重みが増える")
check(edge.to_dict()["relation"].startswith("前提"), "いま呼ばれた関係名を前に出す")
check(edge.to_dict()["count"] == 3, "同じ名前を繰り返しても本数は増えない")

# 名前と太さが変わったことが画面へ届くか（新規エッジしか送らないと止まる）
patch = ts.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("直接操作")],
        relationships=[{"source": "GUI", "target": "直接操作", "relation": "原因"}],
    )
)
updated = [e for e in patch["edges_upsert"] if e["id"] == edge.id]
check(bool(updated), "既にある線でも、変わったら差分に載る")
check(updated and updated[0]["relation"].startswith("根拠"),
      f"新しい関係名が（統制語彙に正規化されて）届く (実際: {updated and updated[0]['relation']!r})")

for _ in range(4):
    ts.apply_extraction(
        extraction(
            main_topic="GUI",
            concepts=[concept("直接操作")],
            relationships=[
                {"source": "GUI", "target": "直接操作", "relation": f"関係{_}"},
            ],
        )
    )
check(len(edge.relations) <= 4, f"束ねる関係名には上限がある (実際: {len(edge.relations)})")


# ----------------------------------------------------------------------
print("関係名は統制語彙に収束する")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("Alto"), concept("直接操作"), concept("Star"), concept("マウス")],
        questions=["GUIの出発点"],
        relationships=[
            # 同義語は正規形に寄る
            {"source": "GUI", "target": "Alto", "relation": "実例"},
            # 修飾付きは中の語で当てる
            {"source": "GUI", "target": "直接操作", "relation": "歴史的類推"},
            # 語彙の外は「関連」に落ちる
            {"source": "GUI", "target": "Star", "relation": "きっかけ"},
            # 正規形はそのまま
            {"source": "GUI", "target": "マウス", "relation": "手段"},
        ],
    )
)
names = {frozenset({ts.nodes[e.source].label, ts.nodes[e.target].label}): e.relation
         for e in ts.edges.values()}
check(names.get(frozenset({"GUI", "Alto"})) == "例",
      f"「実例」→「例」 (実際: {names.get(frozenset({'GUI', 'Alto'}))!r})")
check(names.get(frozenset({"GUI", "直接操作"})) == "例",
      f"「歴史的類推」→「例」 (実際: {names.get(frozenset({'GUI', '直接操作'}))!r})")
check(names.get(frozenset({"GUI", "Star"})) == "関連",
      f"語彙の外は「関連」 (実際: {names.get(frozenset({'GUI', 'Star'}))!r})")
check(names.get(frozenset({"GUI", "マウス"})) == "手段", "正規形はそのまま通る")
check(names.get(frozenset({"GUI", "GUIの出発点"})) == "問い",
      "グラフが自動で張る関係（問い）は正規化で潰されない")

# 同義語が正規形に寄るので、束も1つの名前にまとまる
ts.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("Alto")],
        relationships=[{"source": "GUI", "target": "Alto", "relation": "具体例"}],
    )
)
alto_edge = next(e for e in ts.edges.values()
                 if {ts.nodes[e.source].label, ts.nodes[e.target].label} == {"GUI", "Alto"})
check(alto_edge.relations == ["例"],
      f"同義語（実例・具体例）が別名として積み上がらない (実際: {alto_edge.relations})")

en = Thoughtspace(language="en")
en.apply_extraction(
    extraction(
        main_topic="GUI",
        concepts=[concept("Alto"), concept("Star")],
        relationships=[
            {"source": "GUI", "target": "Alto", "relation": "instance"},
            {"source": "GUI", "target": "Star", "relation": "sparked by"},
        ],
    )
)
en_names = {frozenset({en.nodes[e.source].label, en.nodes[e.target].label}): e.relation
            for e in en.edges.values()}
check(en_names.get(frozenset({"GUI", "Alto"})) == "example", "英語の同義語も正規形に寄る")
check(en_names.get(frozenset({"GUI", "Star"})) == "related",
      "英語モードでは語彙の外が \"related\" に落ちる")


# ----------------------------------------------------------------------
print("資料は地図のノードとして残る")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        concepts=[
            {"label": "研究ノート.pdf", "type": "document", "importance": 0.85,
             "summary": "遅延の測定", "source": "document", "terms": []},
            concept("応答の遅延", 0.6),
        ],
        relationships=[{"source": "研究ノート.pdf", "target": "応答の遅延", "relation": "論点"}],
    )
)
doc_id = ts.resolve("研究ノート.pdf")
check(doc_id is not None and ts.nodes[doc_id].type == "document", "資料が document 型のノードになる")
check(any(doc_id in (e.source, e.target) for e in ts.edges.values()),
      "資料と、そこから来た概念が線で繋がる")

# 会話が別の話題へ移っても、資料は地図に残り続ける
for _ in range(15):
    ts.apply_extraction(extraction(main_topic="全く別の話", concepts=[concept("別概念", 0.9)]))
check(doc_id in ts.nodes, "話題が移っても資料ノードは消えない")
check(ts.nodes[doc_id].importance >= 0.8, "資料ノードは減衰しない")
check(ts.resolve("応答の遅延") not in ts.nodes, "資料から来た概念は通常どおり減衰する")

# 会話の中で資料名が概念として言及されても、資料のままにする
ts.apply_extraction(extraction(concepts=[concept("研究ノート.pdf", 0.5)]))
check(ts.nodes[doc_id].type == "document", "資料ノードは概念に降格しない")


# ----------------------------------------------------------------------
print("見ているノードは消えない")
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("直接操作", 0.3), concept("認知科学", 0.3)]))
gazed = ts.resolve("直接操作")
ts.gazed = gazed

# 指したまま、どちらにも触れずに会話が進む
for _ in range(12):
    ts.apply_extraction(extraction(concepts=[concept("別の話", 0.8)]))

check(gazed in ts.nodes, "カーソルを乗せているノードは減衰も削除もされない")
check(ts.resolve("認知科学") not in ts.nodes, "指していない方は通常どおり消える")
check(ts.nodes[gazed].importance >= 0.3, "重要度も削られない")

ts.gazed = ""
for _ in range(12):
    ts.apply_extraction(extraction(concepts=[concept("別の話", 0.8)]))
check(gazed not in ts.nodes, "カーソルが外れれば普通に消えていく")


# ----------------------------------------------------------------------
print("参照事例は地図の写しにならない")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="GUIの起源",
        concepts=[concept("Xerox Alto"), concept("直接操作")],
        references=[
            # 会話に出たばかりで、すでにノードになっているもの
            {"title": "Xerox Alto", "kind": "製品", "note": "GUIの初期実装"},
            # まだ地図に無い、外からの足場
            {"title": "As We May Think", "kind": "論文", "note": "記憶の外部化の古典"},
        ],
    )
)
titles = [r["title"] for r in ts.reference_list()]
check(titles == ["As We May Think"],
      f"地図にあるものは棚に並べない (実際: {titles})")

# 検索で裏を取ったものは、地図と重なっていても出典として意味がある
ts.add_web_references(
    [{"title": "Xerox Alto", "kind": "製品", "note": "実機の資料",
      "url": "https://example.org/alto"}]
)
found = {r["title"]: r for r in ts.reference_list()}
check("Xerox Alto" in found, "検索で見つけたものは地図と重なっていても残す")
check(found.get("Xerox Alto", {}).get("url") == "https://example.org/alto",
      "出典 URL を画面へ渡す")
check(found.get("Xerox Alto", {}).get("source") == "web", "検索由来だと分かる")

ts.add_web_references([{"title": "Dynamicland", "kind": "事例", "note": "空間的な計算環境"}])
check(found is not None and ts.references["dynamicland"].url == "",
      "URL が無くても受け入れる（捏造させない）")

# 説明文は入口で切り詰める（プロンプトの40字指示をモデルが超過しても、
# カード・instructions・summary.md が長文で埋まらない）
from thoughtspace.graph import REFERENCE_NOTE_MAX

ts.add_web_references([{"title": "LongNote", "kind": "事例", "note": "長い説明" * 60}])
long_note = ts.references["longnote"].note
check(len(long_note) <= REFERENCE_NOTE_MAX and long_note.endswith("…"),
      "長すぎる note は REFERENCE_NOTE_MAX で切り詰めて「…」を付ける")
check(ts.references["dynamicland"].note == "空間的な計算環境",
      "上限内の note はそのまま")

media = Thoughtspace()
media.apply_extraction(
    extraction(references=[{"title": "図1", "kind": "資料", "note": "遅延の分布",
                            "media": "chart.png"}])
)
check(media.reference_list()[0]["media"] == "chart.png",
      "画像資料はサムネイル用のファイル名を運ぶ")

restored = Thoughtspace()
restored.import_state(ts.export_state())
check(restored.references["xeroxalto"].url == "https://example.org/alto",
      "復元しても出典が残る")

# ----------------------------------------------------------------------
print("収集した画像がノードに付く")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(main_topic="NLS", concepts=[concept("Engelbart", terms=["エンゲルバート"])])
)
ts.add_web_references(
    [{"title": "Engelbart: The Mother of All Demos", "kind": "動画",
      "note": "1968年のデモ", "url": "https://www.youtube.com/watch?v=yJDv-zdhzMY"}]
)
patch = ts.apply_extraction(extraction(main_topic="NLS", concepts=[concept("Engelbart")]))
engelbart = ts.nodes[ts.resolve("Engelbart")]
check(engelbart.image == "https://i.ytimg.com/vi/yJDv-zdhzMY/mqdefault.jpg",
      f"出典動画のサムネイルがノードの画像になる (実際: {engelbart.image!r})")
check(any(n["id"] == engelbart.id and n.get("image") for n in patch["nodes_upsert"]),
      "画像の割り当てが差分として画面へ届く")

ts.add_web_references(
    [{"title": "Engelbart interview", "kind": "動画", "note": "別の動画",
      "url": "https://youtu.be/AAAABBBBCCC"}]
)
ts.apply_extraction(extraction(main_topic="NLS", concepts=[concept("Engelbart")]))
check(engelbart.image.endswith("yJDv-zdhzMY/mqdefault.jpg"),
      "一度付いた画像は上書きしない（見た目が揺れないように）")

restored = Thoughtspace()
restored.import_state(ts.export_state())
check(restored.nodes[engelbart.id].image == engelbart.image, "復元しても画像が残る")

# 資料から切り出した図。media 名の '#' は URL エンコードされて配信パスになる
figs = Thoughtspace()
figs.apply_extraction(
    extraction(
        concepts=[concept("遅延の分布")],
        references=[{"title": "Figure 3 遅延の分布と応答時間の測定グラフ", "kind": "図",
                     "note": "測定結果", "media": "資料.pdf#fig3.png"}],
    )
)
fig_node = figs.nodes[figs.resolve("遅延の分布")]
check(fig_node.image.startswith("/media/") and "%23" in fig_node.image
      and "#" not in fig_node.image,
      f"図の media はエンコード済みの配信パスになる (実際: {fig_node.image!r})")

# 短いラベルは何にでも当たるので画像を当てない
short = Thoughtspace()
short.apply_extraction(extraction(concepts=[concept("AI")]))
short.add_web_references(
    [{"title": "AIの歴史大全", "kind": "動画", "note": "",
      "url": "https://www.youtube.com/watch?v=ZZZZYYYYXXX"}]
)
short.apply_extraction(extraction(concepts=[concept("AI")]))
ai_node = short.nodes[short.resolve("AI")]
check(ai_node is not None and ai_node.image == "",
      "短いラベル（AI 等）には題名照合で画像を当てない")

# ノード自身が動画を指しているなら、その URL から直接
own = Thoughtspace()
own.apply_extraction(
    extraction(concepts=[{"label": "デモ映像", "type": "concept", "importance": 0.6,
                          "summary": "", "terms": [],
                          "url": "https://www.youtube.com/watch?v=DDDDEEEEFFF"}])
)
own_node = own.nodes[own.resolve("デモ映像")]
check(own_node.image.endswith("DDDDEEEEFFF/mqdefault.jpg"),
      "ノード自身の出典が動画なら、そのサムネイルを使う")

# 出典 URL が参照事例と一致するなら、題の照合が外れても画像が付く
# （同じ出典なので取り違えの心配が無い。「画像は積極的に」という要望）
byurl = Thoughtspace()
byurl.apply_extraction(
    extraction(concepts=[{"label": "操作の実演", "type": "concept", "importance": 0.6,
                          "summary": "", "terms": [],
                          "url": "https://example.com/nls-demo"}],
               references=[{"title": "全く別の題名の資料図", "kind": "図",
                            "note": "", "media": "demo.pdf#fig1.png",
                            "url": "https://example.com/nls-demo"}])
)
byurl_node = byurl.nodes[byurl.resolve("操作の実演")]
check(byurl_node.image.startswith("/media/"),
      f"出典 URL の一致でも画像が付く (実際: {byurl_node.image!r})")


# ----------------------------------------------------------------------
print("要点の箇条書きと発話の対応")
ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        key_points=[
            {"text": "応答の遅延", "terms": ["遅延", "レイテンシ"]},
            {"text": "運用コスト", "terms": ["コスト"]},
            {"text": "評価の難しさ", "terms": ["評価が難しい", "評価"]},
        ]
    )
)

check(ts.key_point_texts() == ["応答の遅延", "運用コスト", "評価の難しさ"],
      "画面に送るのは text だけ")
check(ts.find_key_point("課題はみっつあります。ひとつめは応答の遅延で") == 0,
      "「ひとつめ」で1件目を指す")
check(ts.find_key_point("ふたつめは運用コストです") == 1, "「ふたつめ」で2件目を指す")
check(ts.find_key_point("３つ目は、評価の難しさですね") == 2,
      "全角の「3つ目」も同じ項目を指す")
check(ts.find_key_point("最後に挙げたいのは") == 2, "「最後に」は末尾の項目を指す")
check(ts.find_key_point("次にいきましょう", current=1) == 2,
      "「次に」はいま光っている項目の隣へ進む")
check(ts.find_key_point("そこはコストの問題なんですよ") == 1,
      "番号を言わなくても terms で拾う")
check(ts.find_key_point("今日はいい天気ですね") is None,
      "関係ない発話では光らせない")
check(ts.find_key_point("ひとつめは遅延、ふたつめはコストです") == 1,
      "1発話に複数の合図があれば末尾を採る（いま喋っているのはそこ）")

single = Thoughtspace()
single.apply_extraction(extraction(key_points=[{"text": "唯一の論点", "terms": []}]))
check(single.find_key_point("まず、そうですね") is None,
      "要点が1件のときは「まず」だけで光らせない（相槌を拾わないため）")

restored = Thoughtspace()
restored.import_state(ts.export_state())
check(restored.find_key_point("そこはコストの問題なんですよ") == 1,
      "復元しても terms が生き残る")
legacy = Thoughtspace()
legacy.import_state({"key_points": ["古い形式の要点"]})
check(legacy.key_point_texts() == ["古い形式の要点"], "文字列だけの古い保存も読める")

# ----------------------------------------------------------------------
print("英語モードの列挙（--lang en）")
en = Thoughtspace(language="en")
en.apply_extraction(
    extraction(
        key_points=[
            {"text": "Response latency", "terms": ["latency"]},
            {"text": "Cost", "terms": ["cost"]},
            {"text": "Evaluation", "terms": ["evaluation"]},
        ]
    )
)
check(en.find_key_point("There are three issues. First, response latency") == 0,
      "\"first\" で1件目")
check(en.find_key_point("Second, the cost") == 1, "\"second\" で2件目")
check(en.find_key_point("It took 3.0 seconds to respond") is None,
      "\"seconds\" を \"second\" と誤認しない（単語境界）")
check(en.find_key_point("In this broader context of things") is None,
      "\"context\" を \"next\" と誤認しない")
check(en.find_key_point("And finally, evaluation", current=1) == 2, "\"finally\" で末尾")
check(en.find_key_point("Moving on to the next point", current=0) == 1,
      "\"next\" で隣へ進む")
check(en.find_ordinal("the third one is") == 2, "抽出前の合図も英語で拾う")

# 日本語モードは英語の合図を拾わない（"first" が固有名詞に混ざっても暴発しない）
ja = Thoughtspace()
ja.apply_extraction(extraction(key_points=[
    {"text": "応答の遅延", "terms": []}, {"text": "コスト", "terms": []}]))
check(ja.find_key_point("First Editionという製品の話") is None,
      "日本語モードでは英語の合図を使わない")

# ----------------------------------------------------------------------
print("件数の予告（「3つあります」）の検出")
cue = Thoughtspace()
check(cue.has_count_cue("この研究の特徴は3つあります"), "「3つあります」を拾う")
check(cue.has_count_cue("ポイントは３点。"), "全角数字・「点」も拾う")
check(not cue.has_count_cue("3つ目は評価です"), "「3つ目」は順序の合図なので数えない")
check(not cue.has_count_cue("今日はいい天気ですね"), "普通の発話では反応しない")
cue_en = Thoughtspace(language="en")
check(cue_en.has_count_cue("There are three issues here."), "英語の件数予告を拾う")
check(not cue_en.has_count_cue("It took 3.0 seconds to respond"),
      "ただの数値では反応しない")


# ----------------------------------------------------------------------
print("--lang en では自動エッジの関係名も英語")

en = Thoughtspace(language="en")
en.apply_extraction({
    "main_topic": "shared thoughtspace",
    "subtopics": ["pointing"],
    "questions": ["evaluation design"],
})
relations = sorted(e.relation for e in en.edges.values())
check(relations == ["question", "subtopic"],
      f"サブトピック・問いのエッジ名が英語になる (実際: {relations})")

ja = Thoughtspace()
ja.apply_extraction({"main_topic": "共有思考空間", "subtopics": ["指さし"]})
check([e.relation for e in ja.edges.values()] == ["サブトピック"],
      "日本語モードは従来どおり")

# ----------------------------------------------------------------------
print("会話の要約は追記だけの議事録")
ts = Thoughtspace()
patch = ts.apply_extraction({
    "main_topic": "GUIの歴史",
    "summary_additions": ["GUIの起源をXerox PARCに置く通説を確認"],
})
check(ts.summary_lines == ["GUIの起源をXerox PARCに置く通説を確認"], "行が追記される")
check(patch["summary_append"] == ["GUIの起源をXerox PARCに置く通説を確認"],
      "パッチには増えた行だけが載る")

patch = ts.apply_extraction({
    "main_topic": "GUIの歴史",
    "summary_additions": [
        "GUI の起源を Xerox PARC に置く通説を確認した",   # 言い換えの重複
        "Engelbartのデモを次に見る方針",                   # 新しい展開
        "",                                                # 空
    ],
})
check(ts.summary_lines == [
    "GUIの起源をXerox PARCに置く通説を確認",
    "Engelbartのデモを次に見る方針",
], f"言い換えの重複は捨て、新しい展開だけ足す (実際: {ts.summary_lines})")
check(patch["summary_append"] == ["Engelbartのデモを次に見る方針"],
      "重複を捨てた後の増分だけがパッチに載る")

patch = ts.apply_extraction({"main_topic": "GUIの歴史"})
check(patch["summary_append"] == [], "追記が無いパッチでは空")
check("summary" in ts.snapshot() and ts.snapshot()["summary"] == ts.summary_lines,
      "スナップショットには全量が載る")

# 保存と復元。古い保存（summary キー無し）でも落ちない。
restored = Thoughtspace()
restored.import_state(ts.export_state())
check(restored.summary_lines == ts.summary_lines, "復元で要約が戻る")
legacy = Thoughtspace()
legacy.import_state({"main_topic": "旧形式", "nodes": [], "edges": []})
check(legacy.summary_lines == [], "summary の無い古い保存でも落ちない")

# ----------------------------------------------------------------------
print("同じ趣旨の言い換えノードの統合（merges。提案は LLM・実行はこちら）")

ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="応答設計",
        concepts=[concept("即時性と深度", importance=0.6, terms=["即時性"]),
                  concept("即答と深掘りの分離", importance=0.8, terms=["即答と深掘り"]),
                  concept("短い応答", importance=0.5)],
        relationships=[{"source": "即答と深掘りの分離", "target": "短い応答",
                        "relation": "根拠"}],
    )
)
absorb_id = ts.resolve("即答と深掘りの分離")
keep_id = ts.resolve("即時性と深度")
patch = ts.apply_extraction(
    extraction(merges=[{"keep": "即時性と深度", "absorb": "即答と深掘りの分離"}])
)
check(absorb_id not in ts.nodes, "吸収された方のノードが消える")
check(keep_id in ts.nodes, "残す方は残る")
check(ts.nodes[keep_id].importance >= 0.8, "重要度は強い方を引き継ぐ")
check(ts.resolve("即答と深掘りの分離") == keep_id,
      "吸収された言い方は別名になる（今後の言及は残った方に当たる）")
check(keep_id in ts.find_mentions("さっきの即答と深掘りの話ですが"),
      "吸収された方の terms でも残った方が光る")
edge_ids = set(ts.edges.keys())
check(any(keep_id in eid and ts.resolve("短い応答") in eid for eid in edge_ids),
      "エッジは残った方へ繋ぎ替えられる")
check(all(absorb_id not in eid for eid in edge_ids), "吸収された方のエッジは残らない")
check(absorb_id in patch["nodes_remove"], "削除がパッチで画面へ届く")

# 固有の実体（external）は統合しない
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("生成支援", importance=0.5)]))
ts.apply_extraction({"main_topic": "", "concepts": [
    {"label": "VRCopilot", "type": "concept", "importance": 0.7, "summary": "",
     "source": "document", "url": "https://example.com/p.pdf", "terms": []}],
    "subtopics": [], "questions": [], "relationships": [], "references": [],
    "key_points": [], "summary_additions": []})
ts.apply_extraction(extraction(merges=[{"keep": "生成支援", "absorb": "VRCopilot"}]))
check(ts.resolve("VRCopilot") is not None and ts.resolve("生成支援") is not None,
      "固有の実体（論文・URL 持ち）は統合されない")

# ピンされている方が残る（keep の指定より優先）
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("概念A"), concept("概念B")]))
ts.toggle_node_pin(ts.resolve("概念B"))
ts.apply_extraction(extraction(merges=[{"keep": "概念A", "absorb": "概念B"}]))
check(ts.resolve("概念B") is not None and ts.nodes[ts.resolve("概念B")].pinned,
      "ピンされている方が生き残る")
check(ts.resolve("概念A") == ts.resolve("概念B"), "指定の keep は別名として吸収される")

# 壊れた提案は黙って捨てる
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("何か")]))
ts.apply_extraction(extraction(merges=[
    {"keep": "無いラベル", "absorb": "何か"},
    {"keep": "何か", "absorb": "何か"},
    "文字列", None,
]))
check(ts.resolve("何か") is not None, "解決できない・自己統合の提案は無視して落ちない")

# ----------------------------------------------------------------------
print("よく参照されるノードは目立ち、なかなか消えない（熱）")

from thoughtspace.graph import HEAT_FULL, HEAT_GAZE, HEAT_MENTION

ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="話題",
        concepts=[concept("常連の概念", importance=0.5),
                  concept("一見の概念", importance=0.5)],
    )
)
regular = ts.resolve("常連の概念")
passing = ts.resolve("一見の概念")

# 言及・注視で温めると importance が底上げされる（＝ノードが大きくなる）
before = ts.nodes[regular].importance
ts.add_heat([regular], HEAT_MENTION)
ts.add_heat([regular], HEAT_GAZE)
check(ts.nodes[regular].importance > before, "言及・注視で importance が底上げされる")
check(ts.nodes[regular].importance <= 1.0, "底上げは 1.0 で頭打ち")

for _ in range(20):
    ts.add_heat([regular], HEAT_MENTION)
check(ts.nodes[regular].heat <= HEAT_FULL, "熱には上限がある（居座り防止）")
ts.add_heat(["存在しないid"], HEAT_MENTION)
check(True, "無い id を温めても落ちない")

# 熱いノードは減衰が遅い（pin の連続版）
ts.nodes[regular].importance = 0.5
ts.nodes[passing].importance = 0.5
for _ in range(4):
    ts.apply_extraction(extraction(main_topic="別の話"))
check(ts.nodes[regular].importance > ts.nodes[passing].importance,
      "熱いノードは触れられなくても減衰が遅い")

# 熱は冷める。冷めれば普通の減衰に戻り、最後は消える
for _ in range(30):
    ts.apply_extraction(extraction(main_topic="さらに別の話"))
check(regular not in ts.nodes, "熱は冷める（不滅ではない。昔の話題は居座らない）")

# 保存と復元（古い保存には heat キーが無い）
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("温かい概念")]))
ts.add_heat([ts.resolve("温かい概念")], HEAT_MENTION)
restored = Thoughtspace()
restored.import_state(ts.export_state())
check(restored.nodes[restored.resolve("温かい概念")].heat > 0, "熱も保存・復元される")
legacy = Thoughtspace()
legacy.import_state({"nodes": [{"id": "旧", "label": "旧", "type": "concept",
                                "importance": 0.5}], "edges": []})
check(legacy.nodes["旧"].heat == 0.0, "heat の無い古い保存でも落ちない")

# ----------------------------------------------------------------------
print("「大事」と明言された概念は目立つが**ピンはされない**（ピンはユーザーの操作のみ）")

ts = Thoughtspace()
ts.apply_extraction(
    extraction(main_topic="応答設計",
               concepts=[concept("受容性の視点", importance=0.5),
                         concept("通りすがりの話", importance=0.5)])
)
patch = ts.apply_extraction(extraction(emphasized=["受容性の視点"]))
marked = ts.resolve("受容性の視点")
# ピンはユーザーのクリックだけ（AI・抽出は絶対にピンしない——
# 「あなたがピンした◯◯」と実在しないピンを口にする事故が実際に起きた）。
check(not ts.nodes[marked].pinned, "emphasized でもピンは入らない")
check("受容性の視点" not in ts.pinned_highlights(),
      "「とくに重要な論点」（ピン一覧）にも載らない")
check(ts.nodes[marked].importance >= 0.85, "重要度は引き上がる（画面で目立つ）")
check(ts.nodes[marked].heat > 1.0, "強い熱が入る（消えにくい）")

ts.apply_extraction(extraction(emphasized=["存在しない概念", None, 123]))
check(True, "解決できない・壊れた emphasized は無視して落ちない")

# クリック（ユーザーの操作）でだけピンが入る
check(ts.toggle_node_pin(marked) is True, "クリックでピンが入る")
check(ts.toggle_node_pin(marked) is False, "もう一度のクリックで外れる（トグル）")

# ----------------------------------------------------------------------
print("語尾が1文字違うだけのラベルは同じノードに解決される（suffix variant）")

ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("制度の変化", importance=0.6)]))
check(ts.resolve("制度の変革") == ts.resolve("制度の変化"),
      "「制度の変化」と「制度の変革」は同一視（語尾1文字違い）")
ts.apply_extraction(extraction(concepts=[concept("可視化の利点", importance=0.6)]))
check(ts.resolve("可視化の欠点") is None,
      "「利点」と「欠点」（語尾2文字違いの対義語）は巻き込まない")
ts.apply_extraction(extraction(concepts=[concept("認知", importance=0.6)]))
check(ts.resolve("認知") is not None and ts.resolve("認知") != ts.resolve("制度の変化"),
      "短い語幹（4文字未満）は語尾違い統合の対象外")

# ----------------------------------------------------------------------
print("固有名詞の初出は裸のラベルで立つ（「◯◯の問題」型は語幹に剥がす）")

ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("筋電発話の問題", importance=0.6)]))
stem = ts.resolve("筋電発話")
check(stem is not None and ts.nodes[stem].label == "筋電発話",
      "初出が「筋電発話の問題」でもノードは「筋電発話」")
check(ts.resolve("筋電発話の問題") == stem, "元の言い回しは別名として同じノードへ")
count_before = len(ts.nodes)
ts.apply_extraction(extraction(concepts=[concept("筋電発話の現状", importance=0.6),
                                         concept("筋電発話の可能性", importance=0.6)]))
check(len(ts.nodes) == count_before,
      "「の現状」「の可能性」の語尾変異はノードを増やさない（増産の防止）")
check(ts.resolve("筋電発話の現状") == stem, "変異も語幹に解決される")

ts.apply_extraction(extraction(concepts=[concept("AIの問題", importance=0.6)]))
check(any(n.label == "AIの問題" for n in ts.nodes.values()),
      "語幹が短すぎる（3文字未満）ものは剥がさない")

# ----------------------------------------------------------------------
print("具体性のない一般語はラベルにならない（「アブストラクト」型の棄却）")

ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("EarSSR", importance=0.8),
                                         concept("アブストラクト", importance=0.6),
                                         concept("手法", importance=0.6),
                                         concept("Abstract", importance=0.6)]))
check(ts.resolve("EarSSR") is not None, "固有名詞は普通に立つ")
labels = [n.label for n in ts.nodes.values()]
check("アブストラクト" not in labels and "手法" not in labels
      and "Abstract" not in labels,
      "「アブストラクト」「手法」「Abstract」単独は棄却される（情報が無い）")
ts.apply_extraction(extraction(concepts=[concept("耳介センシング", importance=0.6),
                                         concept("評価実験の設計", importance=0.6)]))
check(ts.resolve("耳介センシング") is not None,
      "具体のある概念（耳介センシング）は通る")
check(ts.resolve("評価実験の設計") is not None,
      "一般語を含む複合語（評価実験の設計）は通る（完全一致だけを弾く）")
check(any("アブストラクト" in r for r in ts.recent_meta_rejections()),
      "棄却は記録され instructions 経由で AI に伝わる")

# ----------------------------------------------------------------------
print("箇条書きの見出し（key_points_title）は話題とは別物")

ts = Thoughtspace()
patch = ts.apply_extraction(
    extraction(main_topic="音声対話の設計",
               key_points=[{"text": "モデルの遅延", "terms": []},
                           {"text": "文脈の欠落", "terms": []}],
               key_points_title="遅延の2つの要因")
)
check(ts.key_points_title == "遅延の2つの要因", "抽出が付けた見出しが入る")
check(ts.main_topic == "音声対話の設計", "地図の話題は別のまま")
check(patch["key_points_title"] == "遅延の2つの要因", "見出しがパッチで画面へ届く")

ts.set_key_points(["項目1", "項目2"], "宣言の見出し")
check(ts.key_points_title == "宣言の見出し", "宣言（show_key_points）の見出しも入る")
check(ts.main_topic == "音声対話の設計",
      "宣言しても話題（main_topic）は乗っ取らない")

restored = Thoughtspace()
restored.import_state(ts.export_state())
check(restored.key_points_title == "宣言の見出し", "見出しは保存・復元される")
legacy = Thoughtspace()
legacy.import_state({"nodes": [], "edges": []})
check(legacy.key_points_title == "", "見出しの無い古い保存でも落ちない")

# ----------------------------------------------------------------------
print("箇条書きの論点・見出しは地図のノードにもなり、長く残る")

ts = Thoughtspace()
ts.apply_extraction(
    extraction(main_topic="応答設計",
               concepts=[concept("即応の雑談ノード", importance=0.7)],
               key_points=[{"text": "モデルの遅延", "terms": ["遅延"]},
                           {"text": "文脈の欠落", "terms": []}],
               key_points_title="遅延の2つの要因")
)
title_id = ts.resolve("遅延の2つの要因")
point_id = ts.resolve("モデルの遅延")
check(title_id is not None and ts.nodes[title_id].type == "subtopic",
      "見出しがサブトピックのノードになる")
check(point_id is not None and ts.nodes[point_id].type == "idea",
      "各論点もノードになる")
check(any(title_id in eid and point_id in eid for eid in ts.edges),
      "論点は見出しに繋がる（孤島にしない）")
check(any(ts.resolve("応答設計") in eid and title_id in eid for eid in ts.edges),
      "見出しは話題に繋がる")
check(point_id in ts.find_mentions("その遅延の件ですが"), "論点の terms でも光る")

# 会話に即応するだけのノードは先に消え、要点は箇条書きに立っている間残る
for _ in range(12):
    ts.apply_extraction(
        extraction(main_topic="応答設計",
                   key_points=[{"text": "モデルの遅延", "terms": []},
                               {"text": "文脈の欠落", "terms": []}],
                   key_points_title="遅延の2つの要因")
    )
check(ts.resolve("即応の雑談ノード") is None, "即応のノードは触れられなければ消える")
check(point_id in ts.nodes and title_id in ts.nodes,
      "箇条書きに立っている論点・見出しは残り続ける（毎抽出で再加熱）")

# 箇条書きから外れれば冷めて、やがて普通に消える（不滅ではない）
for _ in range(40):
    ts.apply_extraction(extraction(main_topic="別の話題"))
check(point_id not in ts.nodes, "箇条書きから外れた論点は冷めて消える")

# ----------------------------------------------------------------------
print("深い抽出（apply_insights）は足すだけ——減衰も要点も触らない")

ts = Thoughtspace()
ts.apply_extraction(
    extraction(
        main_topic="応答設計",
        concepts=[concept("短い応答", importance=0.5)],
        key_points=[{"text": "要点その1", "terms": []}],
    )
)
importance_before = ts.nodes[ts.resolve("短い応答")].importance
points_before = ts.key_point_texts()

patch = ts.apply_insights({
    "insights": [
        {"label": "速度と正確さの緊張", "type": "disagreement",
         "importance": 0.8, "summary": "即答の設計は正確さと衝突する",
         "terms": ["速さと正確さ"]},
    ],
    "relationships": [
        {"source": "速度と正確さの緊張", "target": "短い応答", "relation": "対比"},
    ],
})
insight_id = ts.resolve("速度と正確さの緊張")
check(insight_id is not None, "掘り出した論点がノードになる")
check(ts.nodes[insight_id].type == "disagreement", "型（対立軸など）が付く")
check(ts.nodes[insight_id].heat > 0, "大事な論点として熱が入る（すぐ消えない）")
check(any(insight_id in eid for eid in ts.edges), "既存の概念と線で繋がる")
check(any(n["id"] == insight_id for n in patch["nodes_upsert"]),
      "追加が差分パッチで画面へ届く")
check(ts.nodes[ts.resolve("短い応答")].importance == importance_before,
      "他のノードは減衰しない（apply_extraction と違い、足すだけ）")
check(ts.key_point_texts() == points_before, "画面の要点（key_points）を消さない")
check(insight_id in ts.find_mentions("速さと正確さの話ですが"),
      "論点の terms でも即時照合が効く")

ts.apply_insights({"insights": [None, "文字列", {"label": ""}], "relationships": ["x"]})
check(True, "壊れた深い抽出の出力でも落ちない")

# ----------------------------------------------------------------------
print("箇条書きの表記とノードのラベルの統一")

ts = Thoughtspace()
# 抽出が先に別の言い回し（断片）で概念を出している状態を作る
ts.apply_extraction(extraction(
    main_topic="超個体の設計条件",
    concepts=[concept("合意形成と自律両立", importance=0.8),
              concept("超個体の未来像", importance=0.7)],
))
# 箇条書きが立つ。「合意形成と自律両立が課題」は包含一致で既存の
# 「合意形成と自律両立」に吸収されるが、表記は箇条書きを正とする。
# 「超個体を人間拡張の未来像に置く」は吸収されず、そのまま新ノードになる。
ts.apply_extraction(extraction(
    main_topic="超個体の設計条件",
    key_points=[
        {"text": "合意形成と自律両立が課題", "terms": []},
        {"text": "超個体を人間拡張の未来像に置く", "terms": ["未来像"]},
    ],
    key_points_title="超個体の設計条件の論点",
))
labels = {n.label for n in ts.nodes.values()}
check("超個体を人間拡張の未来像に置く" in labels,
      f"箇条書きの文言がその表記のままノードになる (実際: {sorted(labels)})")
check("合意形成と自律両立が課題" in labels,
      "既存の似たノードに吸収されても、ラベルは箇条書きの表記に付け替わる")
absorbed = ts.resolve("合意形成と自律両立が課題")
check(ts.resolve("合意形成と自律両立") == absorbed,
      "元のラベルも別名として同じノードに当たる（言及の連続性が切れない）")
topic_id = ts.resolve("超個体の設計条件")
check(ts.nodes[topic_id].label == "超個体の設計条件",
      "話題ノードの名前は乗っ取らない（見出し「◯◯の論点」が話題に吸収されても改名しない）")
check(ts.resolve("超個体の設計条件の論点") == topic_id,
      "話題に当たった見出しは独立ノードを立てず、論点は話題へ直接ぶら下がる")
point_id = ts.resolve("超個体を人間拡張の未来像に置く")
check(any(point_id in eid and topic_id in eid for eid in ts.edges),
      "論点は話題（見出しが無いとき）へ「論点」エッジで繋がる")
# 宣言の並び（＝口頭の列挙・表と同じ順）が point_order に載る。既存ノードの
# 再利用（吸収）でも宣言の順に上書きされる（表と箇条書きの順序一致）。
check(ts.nodes[absorbed].point_order == 0 and ts.nodes[point_id].point_order == 1,
      "箇条書きの宣言順が point_order に載る（吸収された既存ノードにも）")
check(ts.nodes[absorbed].to_dict().get("point_order") == 0,
      "point_order は画面へも届く（to_dict）")
check("point_order" not in ts.nodes[topic_id].to_dict(),
      "項目でないノードには point_order を載せない")

# ----------------------------------------------------------------------
print("システム操作のメタラベルの棄却")
from thoughtspace.graph import is_system_meta_label

check(is_system_meta_label("図版の確認"), "「図版の確認」は棄却対象")
check(is_system_meta_label("出典論文の検索"), "「出典論文の検索」は棄却対象")
check(is_system_meta_label("資料の表示"), "「資料の表示」は棄却対象")
check(is_system_meta_label("関連研究の探索"), "「関連研究の探索」は棄却対象")
check(is_system_meta_label("動画の再生"), "「動画の再生」は棄却対象")
check(is_system_meta_label("ビデオ検索"), "「ビデオ検索」（の抜き）も棄却対象")
check(is_system_meta_label("図の確認"), "「図の確認」は棄却対象")
check(not is_system_meta_label("マインドマップとKJ法の比較"),
      "議論対象どうしの比較は論点そのもの（通す）")
check(not is_system_meta_label("情報検索"), "「情報検索」（研究分野）は通す")
check(not is_system_meta_label("検索エンジン"), "「検索エンジン」は通す")
check(not is_system_meta_label("意図の確認"), "「意図の確認」は通す（「図」の部分一致に巻き込まない）")
check(not is_system_meta_label("構図の確認"), "「構図の確認」は通す")
check(not is_system_meta_label("画像の生成"), "「画像の生成」（生成AIの議論）は通す")
check(not is_system_meta_label("地動説"), "普通の概念は通す")
# エージェントの作業そのもの（「図の作成」等）。作業は議論ではない。
check(is_system_meta_label("図の作成"), "「図の作成」（作図役の作業）は棄却対象")
check(is_system_meta_label("図解の確認点"), "「図解の確認点」（行為語＋点）は棄却対象")
check(is_system_meta_label("SVGの作成"), "「SVGの作成」は棄却対象")
check(is_system_meta_label("ファイルを執筆"), "「ファイルを執筆」（を格）は棄却対象")
check(is_system_meta_label("センシング部分の要点を押さえる"),
      "「◯◯の要点を押さえる」（中身の無い文）は棄却対象")
check(not is_system_meta_label("教材の作成"),
      "「教材の作成」（議論の主題になりうる）は通す")
check(not is_system_meta_label("グラフ描画"),
      "「グラフ描画」（研究分野）は通す")
from thoughtspace.graph import is_generic_label as _generic
check(_generic("処理の要点"), "「処理の要点」（包み紙×一般語）は棄却対象")
check(_generic("議論のまとめ"), "「議論のまとめ」は棄却対象")
check(_generic("処理の流れ"), "「処理の流れ」（一般語だけ）は棄却対象")
check(_generic("処理"), "「処理」単独は棄却対象")
check(_generic("技術動向"), "「技術動向」単独は棄却対象")
check(not _generic("BCIの処理の流れ"),
      "「BCIの処理の流れ」（固有名詞入り）は通す")
check(not _generic("データの流れ"), "「データの流れ」（具体的な語幹）は通す")
check(not _generic("BMIの要点"), "「BMIの要点」は棄却せず語幹 BMI に畳まれる")
from thoughtspace.graph import strip_derivational_suffix as _strip
check(_strip("BMIの要点") == ("BMI", "BMIの要点"), "「◯◯の要点」は語幹に畳む")

# 英語の一般語の組と語尾派生（"BCI overview"/"BCI basics"/"computer system"
# が実際に報告された）
check(_generic("computer system"), "\"computer system\"（一般語だけの組）は棄却対象")
check(_generic("system overview"), "\"system overview\" も棄却対象")
check(_generic("overview of the system"), "機能語を挟んだ一般語の組も棄却対象")
check(_generic("System"), "\"system\" 単独も棄却対象")
check(not _generic("BCI system"), "\"BCI system\"（固有の語入り）は通す")
check(not _generic("operating system"), "\"operating system\"（実在の概念）は通す")
check(not _generic("data flow"), "\"data flow\" は通す（「データの流れ」と同じ判断）")
check(_strip("BCI overview") == ("BCI", "BCI overview"),
      "\"BCI overview\" は裸の BCI に畳む")
check(_strip("BCI Basics") == ("BCI", "BCI Basics"),
      "\"BCI Basics\"（大文字混じり）も畳む")

ts = Thoughtspace(language="en")
ts.apply_extraction(extraction(concepts=[concept("BCI overview", importance=0.7)]))
ts.apply_extraction(extraction(concepts=[concept("BCI basics", importance=0.7),
                                         concept("Computer system", importance=0.6)]))
check(ts.resolve("BCI") is not None
      and ts.resolve("BCI overview") == ts.resolve("BCI basics") == ts.resolve("BCI"),
      "\"BCI overview\" と \"BCI basics\" は同じ BCI ノードに畳まれる")
check(sum(1 for n in ts.nodes.values() if "bci" in n.label.casefold()) == 1,
      "BCI のノードは1つだけ（派生の乱立が起きない）")
check(ts.resolve("Computer system") is None,
      "\"Computer system\" はノードにならない")

# ----------------------------------------------------------------------
print("件数つきの見出しは数と整合させる（維持できない地図ラベルからは外す）")

from thoughtspace.graph import label_count_cue as _cue, strip_label_count as _uncount
check(_cue("Popular BCI methods: 3 types") == 3, "英語の件数表現を読み取る")
check(_uncount("Popular BCI methods: 3 types") == "Popular BCI methods",
      "\"…: 3 types\" の件数を外す")
check(_uncount("3 types of BCI") == "BCI", "\"3 types of ◯◯\" は ◯◯ に畳む")
check(_cue("侵襲の3種類の技術動向") == 3, "日本語の件数表現を読み取る")
check(_uncount("侵襲の3種類の技術動向") == "侵襲の技術動向",
      "「3種類の」を外す")
check(_cue("3D printing") is None, "\"3D\" は件数ではない（counted noun が無い）")
check(_cue("Five Eyes") is None, "\"Five Eyes\" も件数ではない")
check(_cue("3つ目の課題") is None, "「3つ目」（順序）は件数ではない")

ts = Thoughtspace(language="en")
ts.add_group("Popular BCI methods: 3 types",
             ["Non-invasive EEG", "Semi-invasive ECoG"])
gid = ts.resolve("Popular BCI methods")
check(gid is not None and ts.nodes[gid].label == "Popular BCI methods",
      "箱の見出しから件数が外れる（\"3 types\" の箱に2項目、の不整合を防ぐ）")
check(ts.resolve("Popular BCI methods: 3 types") == gid,
      "元の言い回しは別名として同じノードに解決する")

ts = Thoughtspace()
ts.set_key_points(["信号の質", "装着性"], title="電極の3つの課題")
check(ts.key_points_title == "電極の課題",
      "項目が数と合わない箇条書きの見出しからも件数を外す")
ts.set_key_points(["信号の質", "装着性"], title="電極の2つの課題")
check(ts.key_points_title == "電極の2つの課題",
      "数どおり項目が並んでいれば見出しの件数は残る")

# 数どおり揃っているときは、地図の箱の見出しにも件数が残る
ts = Thoughtspace(language="en")
ts.add_group("Popular BCI methods: 3 types",
             ["Non-invasive EEG", "Semi-invasive ECoG", "Invasive arrays"])
gid = ts.resolve("Popular BCI methods: 3 types")
check(gid is not None and ts.nodes[gid].label == "Popular BCI methods: 3 types",
      "項目が3つ揃っていれば \"3 types\" は見出しに残る（数は情報）")

# 残した数は守られる: 項目は見出しが生きている間、減衰しても削除されない
for _ in range(12):
    ts.apply_extraction(extraction(concepts=[concept("別の話題", importance=0.9)]))
members = [ts.resolve(l) for l in
           ("Non-invasive EEG", "Semi-invasive ECoG", "Invasive arrays")]
check(all(m is not None for m in members),
      "件数つき見出しの項目は減衰では消えない（数と箱の中身を一致させ続ける）")

# 統合などで正当に数が減ったら、見出しから数を外す（嘘を残さない）
ts.apply_extraction(extraction(
    merges=[{"keep": "Non-invasive EEG", "absorb": "Semi-invasive ECoG"}]))
check(gid in ts.nodes and ts.nodes[gid].label == "Popular BCI methods",
      "項目が2つに減ったら見出しの \"3 types\" は外れる")
check(ts.resolve("Popular BCI methods: 3 types") == gid,
      "外した後も元の言い回しは別名で解決する")
check(is_system_meta_label("figure check", language="en"), "英語のメタラベルも棄却対象")
check(not is_system_meta_label("information retrieval models", language="en"),
      "英語も素材語との組だけを弾く（研究分野の retrieval は通す）")
check(not is_system_meta_label("heliocentrism", language="en"), "英語の普通の概念は通す")

ts = Thoughtspace()
patch = ts.apply_extraction(extraction(
    main_topic="地動説",
    concepts=[concept("図版の確認"), concept("コペルニクス")],
    questions=["出典論文の検索"],
))
check(ts.resolve("図版の確認") is None, "棄却されたラベルはノードにならない")
check(ts.resolve("出典論文の検索") is None, "questions 経由でも棄却される")
check(ts.resolve("コペルニクス") is not None, "同じ抽出の正当な概念は入る")
check(all(n["label"] != "図版の確認" for n in patch["nodes_upsert"]),
      "棄却されたラベルはパッチにも載らない（画面に出ない）")
rejected = ts.recent_meta_rejections()
check("図版の確認" in rejected and "出典論文の検索" in rejected,
      "棄却は記録され、AI への通知に使える")
ts.apply_extraction(extraction(concepts=[concept("図版の確認")]))
check(len([r for r in ts.rejected_meta if r[1] == "図版の確認"]) == 1,
      "同じラベルの棄却は繰り返し記録しない")

# 箇条書き（要点）にも同じ物差しが効く。作業や包み紙が要点に残ると、
# materialize でそのまま地図のノードへ戻ってしまう。
ts_kp = Thoughtspace()
ts_kp.apply_extraction(extraction(
    main_topic="BMI",
    key_points=[{"text": "図の作成", "terms": []},
                {"text": "処理の要点", "terms": []},
                {"text": "侵襲型は帯域が広い", "terms": ["侵襲型"]}],
))
kp_texts = ts_kp.key_point_texts()
check(kp_texts == ["侵襲型は帯域が広い"],
      "要点からも作業（図の作成）と包み紙（処理の要点）が落ちる")
ts_kp.set_key_points(["センシング部分の要点を押さえる", "非侵襲型の限界"], title="論点")
check(ts_kp.key_point_texts() == ["非侵襲型の限界"],
      "show_key_points の宣言経由でも同じ物差しで落ちる")

# 見出し＋項目の組を箱とラベルとして立てる（add_group。show_table の経路）。
# 「件数つきの見出しだけがノードになり、中の項目がラベルにならない」への対応。
ts_g = Thoughtspace()
ts_g.apply_extraction(extraction(main_topic="BMI"))
patch = ts_g.add_group("侵襲の3つの技術動向",
                       ["皮質電極の高密度化", "血管内電極", "無線化"])
head_id = ts_g.resolve("侵襲の3つの技術動向")
check(head_id is not None and ts_g.nodes[head_id].type == "subtopic",
      "見出しが subtopic（箱の題）として立つ")
item_ids = [ts_g.resolve(t) for t in ("皮質電極の高密度化", "血管内電極", "無線化")]
check(all(i is not None for i in item_ids), "3項目がすべてラベルとして立つ")
check(all(any({e.source, e.target} == {head_id, i} for e in ts_g.edges.values())
          for i in item_ids),
      "各項目は見出しへ「論点」で繋がる（箱の中身になる）")
check([ts_g.nodes[i].point_order for i in item_ids] == [0, 1, 2],
      "項目の並び（表の行順）が point_order に残る")
labels_in_patch = {n["label"] for n in patch.get("nodes_upsert", [])}
check("血管内電極" in labels_in_patch, "パッチで画面へ届く")
check(ts_g.add_group("", ["a"]) == {} and ts_g.add_group("題", []) == {},
      "見出し・項目が無ければ何もしない")
for _ in range(ts.META_REJECTION_WINDOW + 1):
    ts.apply_extraction(extraction())
check("図版の確認" not in ts.recent_meta_rejections(),
      "古い棄却は「最近」から外れる（通知が居座らない）")

# ユーザーが持ち込んだ資料は、題名が形に合っても弾かない
doc_id = ts._upsert_node("資料の表示", "document", 0.8, source="document")
check(doc_id is not None, "持ち込んだ資料（source=document）は棄却しない")

# ----------------------------------------------------------------------
print("似た概念の決定的な集約（core_key。述語・メタの尾が違うだけのラベルを1ノードに）")
from thoughtspace.graph import core_key, cores_match

check(core_key("保存主体の説明が焦点") == "保存主体", "「◯◯の説明が焦点」→ ◯◯")
check(core_key("保存主体が再質問されている") == "保存主体", "「◯◯が再質問されている」→ ◯◯")
check(core_key("保存完了の主張を取消") == "保存完了", "「◯◯の主張を取消」→ ◯◯")
check(core_key("個人情報は把握していない") == "個人情報", "述語で終わる区分を落とす")
check(core_key("本文提示への拒否") == "本文提示", "途中の複合語（本文提示）は中身として残す")
check(core_key("触覚の提示方式") == core_key("触覚提示方式"), "助詞の有無は中核に影響しない")
check(core_key("筋電発話の問題") == "筋電発話", "「◯◯の問題」型は語幹に畳む")
check(not cores_match(core_key("ユーザーの発話"), core_key("ユーザーの注視")),
      "主要部（発話/注視）が違えば同一視しない")
check(not cores_match(core_key("可視化の利点"), core_key("可視化の欠点")), "利点/欠点は別")
check(not cores_match(core_key("触覚提示"), core_key("視覚提示")), "触覚/視覚は別")
check(not cores_match(core_key("認知"), core_key("認知科学")), "短い中核は根拠にしない")

# 別々の抽出で尾の違う表現が来ても、resolve が同じノードに当てる
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("保存主体の不明確さ", importance=0.5)]))
first = ts.resolve("保存主体の不明確さ")
ts.apply_extraction(extraction(concepts=[
    concept("保存主体が再質問されている", importance=0.6),
    concept("保存主体の説明が焦点", importance=0.7),
]))
check(ts.resolve("保存主体の説明が焦点") == first and ts.resolve("保存主体が再質問されている") == first,
      "尾の違う表現は既存ノードに解決される（新しいノードを立てない）")
check(sum(1 for n in ts.nodes.values() if "保存主体" in n.label) == 1, "保存主体のノードは1つ")

# すでに別ノードとして並んでいても、次のリビジョンで決定的に統合される
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("概念X", importance=0.5),
                                          concept("概念Y", importance=0.8)]))
x, y = ts.resolve("概念X"), ts.resolve("概念Y")
ts.nodes[x].label = "保存完了の説明は撤回された"
ts.nodes[y].label = "保存完了の主張を取消"
patch = ts.apply_extraction(extraction())
check(len({x, y} & set(ts.nodes)) == 1, "並んでいた2ノードが1つに統合される")
check(y in ts.nodes, "重要度の高い方が残る")
check(x in patch["nodes_remove"], "吸収は削除としてパッチに載る")
check(ts.resolve("保存完了の説明は撤回された") == y, "吸収側のラベルは別名として残る")

# ピンされている方が残る
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("概念X", importance=0.9),
                                          concept("概念Y", importance=0.3)]))
x, y = ts.resolve("概念X"), ts.resolve("概念Y")
ts.nodes[x].label = "個人情報の把握範囲"
ts.nodes[y].label = "個人情報は把握していない"
ts.toggle_node_pin(y)
ts.apply_extraction(extraction())
check(y in ts.nodes and x not in ts.nodes, "ピンされている方が生き残る（重要度より優先）")

# 固有の実体（external）と箇条書きの項目どうしは統合しない
ts = Thoughtspace()
ts.apply_extraction({"main_topic": "", "concepts": [
    {"label": "本文提示への拒否", "type": "concept", "importance": 0.7, "summary": "",
     "source": "document", "url": "https://example.com/a", "terms": []},
    concept("本文提示への移行", importance=0.5)],
    "subtopics": [], "questions": [], "relationships": [], "references": [],
    "key_points": [], "summary_additions": []})
check(ts.resolve("本文提示への拒否") != ts.resolve("本文提示への移行"),
      "固有の実体（URL 持ち）は中核が同じでも独立のまま")
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[concept("項目A"), concept("項目B")]))
a, b = ts.resolve("項目A"), ts.resolve("項目B")
ts.nodes[a].label, ts.nodes[a].point_order = "保存完了の説明は撤回された", 0
ts.nodes[b].label, ts.nodes[b].point_order = "保存完了の主張を取消", 1
ts.apply_extraction(extraction())
check(a in ts.nodes and b in ts.nodes, "箇条書きの項目どうしは統合しない（列挙の数を守る）")

# 似ていないものは減らない
ts = Thoughtspace()
ts.apply_extraction(extraction(concepts=[
    concept("ユーザーの発話"), concept("ユーザーの注視"),
    concept("可視化の利点"), concept("可視化の欠点"),
    concept("触覚提示"), concept("視覚提示")]))
check(len(ts.nodes) == 6, f"別の概念は統合されない (実際: {len(ts.nodes)})")

print("壊れた入力で落ちない")
ts = Thoughtspace()
ts.apply_extraction({})
ts.apply_extraction(extraction(concepts=[{"label": ""}, "文字列", None]))
ts.apply_extraction(extraction(relationships=[{"source": "無い", "target": "無い方"}]))
ts.apply_extraction(extraction(concepts=[concept("　　")]))
check(True, "欠損・型違いの入力を例外なく処理")

# ----------------------------------------------------------------------
print()
if FAILURES:
    print(f"{len(FAILURES)} 件失敗:")
    for message in FAILURES:
        print(f"  - {message}")
    sys.exit(1)
# --- 進行メタ語のラベル(「確認対象」「直近の確認点」「確認中の焦点」)---
from thoughtspace.graph import is_generic_label, is_wrapper_label, strip_derivational_suffix
for bad in ("確認対象", "直近の確認点", "確認中の焦点", "確認点", "直近の確認"):
    assert is_generic_label(bad) or is_wrapper_label(bad), f"棄却されるべき: {bad}"
for good in ("確認バイアス", "焦点距離", "研究対象の高齢者", "P300の確認精度"):
    assert not (is_generic_label(good) or is_wrapper_label(good)), f"通るべき: {good}"
stem, orig = strip_derivational_suffix("電極配置の確認点")
assert stem == "電極配置", f"語幹に畳まれるべき: {stem}"
print("[ok] 進行メタ語の棄却(確認対象・直近の確認点・確認中の焦点)")

print("すべて通過")
