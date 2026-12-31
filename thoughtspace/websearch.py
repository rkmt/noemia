"""ウェブ検索。会話を止めずに裏で走らせるための層。

Realtime API 自体は検索機能を持っていない（session.tools が受け付けるのは
'function' と 'mcp' だけで、'web_search' は拒否される）。そこで検索の実体は
Responses API の hosted web_search に置き、音声セッションからは function tool
として呼び出す。

実測で1回の検索に7〜11秒かかる。音声会話でこれを待つと沈黙が長すぎるので、
呼び出し側は結果を待たずに戻り、届いた時点で会話に差し込む。
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

import aiohttp

RESPONSES_URL = "https://api.openai.com/v1/responses"
DEFAULT_SEARCH_MODEL = "gpt-5.4-mini"
REQUEST_TIMEOUT = 60

_KINDS = ["事例", "製品", "論文", "人物", "出来事", "技術", "書籍", "動画"]

SEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "kind": {"type": "string", "enum": _KINDS},
                    "note": {"type": "string"},
                    "url": {"type": "string"},
                },
                "required": ["title", "kind", "note", "url"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "findings"],
    "additionalProperties": False,
}

INSTRUCTIONS = """\
ウェブを検索し、日本語でまとめてください。

summary:
- 音声で読み上げられる前提。**2文以内、120文字以内**。
- 数字や固有名詞は正確に。分からなかったことは「分からなかった」と書く。
- 検索して何も出てこなかった場合は、その旨だけを書く。創作しない。

findings:
- 画面に並べるカード。最大4件。
- title は固有名詞。**論文・システム・製品の正式名はその言語のまま一字一句写す**
  （英語の論文名を日本語に訳さない・縮めない。開いたときに実物と一致しない
  題は、カードとして役に立たない）。説明（note）は会話の言語でよい。
- note は1文、最大40文字。なぜこの問いに効くのかを書く。
- url は検索で実際に開いた出典の URL。無ければ空文字。捏造しない。
  論文はオープンアクセス版（arXiv 等）の URL を優先する。
- 実在するものだけ。確認できなければ出さない。
- 関連する講演・デモ・解説の動画（YouTube）が見つかれば、kind「動画」で
  1件まで含めてよい。url は視聴 URL（画面内で再生される）。
"""

RELATED_INSTRUCTIONS = """\
いま議論されている話題について、**関連研究と先行事例**をウェブで探してください。
画面の右側に「参照事例」として並び、話しながら「たとえばこれ」と指すための足場になります。

findings（ここが本体。最大4件）:
- **会話にすでに出てきた固有名詞は挙げないでください。** それは地図の側に出ています。
  ここに並べるのは、話し手がまだ知らないかもしれない外部の事例です。
- 具体的な**実在するもの**だけ。論文・製品・システム・書籍・研究者・出来事。
    良い例: 「As We May Think」「Xerox Star」「Dynamicland」「Sensemaking理論」
    悪い例: 「対話型インターフェース」「認知負荷」「情報整理の重要性」
      （これは概念であって事例ではない。地図の側の役目）
- title は固有名詞。**論文・システム・製品の正式名はその言語のまま一字一句写す**
  （訳さない・縮めない。開いたときに実物の題と一致すること）。
  説明（note）は会話の言語でよい。
- kind は 事例 / 製品 / 論文 / 人物 / 出来事 / 技術 / 書籍 のいずれか。
- note は1文、最大40文字。**いまの話題とどう繋がるか**を書く。内容の要約ではない。
- url は検索で実際に開いた出典の URL。無ければ空文字。**捏造しない。**
- 論文の url は**オープンアクセス版を優先**する（arXiv・著者のサイト・学会の
  オープンプロシーディングス）。出版社のページ（dl.acm.org・sciencedirect.com・
  onlinelibrary.wiley.com など）はアクセス制限で開けないことが多い。
  arXiv 版があるなら必ずそちらを。
- 確認できなければ件数を減らす。**0件でも構いません。**
  一般名詞を並べるくらいなら空配列にしてください。

- **動画も探すこと。** 関連する講演・デモ・解説が YouTube にあれば、
  kind「動画」で1件まで含める。url は視聴 URL。画面内でそのまま再生されるので、
  論文より先に見る入口として効く。無ければ無理に入れない。

summary:
- 1文、80文字以内。何を見つけたかを一言で。会話には読み上げられません。
"""


ENGLISH_OUTPUT = """

## Output language
The conversation is in English. Write the summary and every note in English.
"""


class WebSearcher:
    """Responses API の hosted web_search を叩くだけの薄い層。"""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_SEARCH_MODEL,
        verbose: bool = False,
        language: str = "ja",
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._verbose = verbose
        self._language = language
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> "WebSearcher":
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
        )
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    async def related_work(
        self, topic: str, context: list[str], exclude: list[str] | None = None
    ) -> dict[str, Any] | None:
        """いまの話題の関連研究・先行事例を探す。

        `search()` との違いは目的で、こちらは**会話に差し込まない**。
        画面右の参照事例を実在の出典で埋めるためだけに走る。したがって
        「会話に既出の固有名詞は挙げない」という別の指示を使う。

        exclude は**すでに棚に並んでいる事例の題**。渡さないと、数分前に
        見つけたものと同じ事例を何度も「新しく見つけた」形で返してくる
        （実際に報告された）。
        """
        around = "、".join(c for c in context[:5] if c)
        have = "、".join(f"「{t}」" for t in (exclude or [])[:20] if t)
        query = (
            f"「{topic}」に関する関連研究・先行事例・具体的なシステムや論文。"
            + (f"周辺の論点: {around}。" if around else "")
            + (f"次の事例はすでに手元にあるので挙げない: {have}。" if have else "")
            + "日本語でも英語でもよい。関連する講演やデモの動画（YouTube）も探す。"
        )
        return await self.search(query, instructions=RELATED_INSTRUCTIONS)

    async def search(
        self, query: str, instructions: str | None = None
    ) -> dict[str, Any] | None:
        """検索結果を返す。失敗時は None（会話は止めない）。"""
        if self._session is None:
            raise RuntimeError("WebSearcher must be used as an async context manager")

        text_instructions = instructions or INSTRUCTIONS
        if self._language == "en":
            text_instructions += ENGLISH_OUTPUT
        body = {
            "model": self._model,
            "instructions": text_instructions,
            "input": query,
            "tools": [{"type": "web_search"}],
            "reasoning": {"effort": "low"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "search_result",
                    "schema": SEARCH_SCHEMA,
                    "strict": True,
                }
            },
        }

        try:
            async with self._session.post(
                RESPONSES_URL,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json=body,
            ) as response:
                payload = await response.text()
                if response.status != 200:
                    self._warn(f"search failed ({response.status}): {payload[:300]}")
                    return None
        except asyncio.TimeoutError:
            self._warn("search timed out")
            return None
        except aiohttp.ClientError as exc:
            self._warn(f"search transport error: {exc}")
            return None

        return self._parse(payload)

    def _parse(self, payload: str) -> dict[str, Any] | None:
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            self._warn("search returned non-JSON payload")
            return None

        for item in data.get("output", []):
            if item.get("type") != "message":
                continue
            for chunk in item.get("content", []):
                if chunk.get("type") == "output_text":
                    try:
                        return json.loads(chunk["text"])
                    except json.JSONDecodeError:
                        self._warn("search output_text was not valid JSON")
                        return None
        self._warn("search response contained no output_text")
        return None

    def _warn(self, message: str) -> None:
        if self._verbose:
            print(f"[websearch] {message}", file=sys.stderr)
