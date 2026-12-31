"""Thoughtspace を表示するブラウザ UI を配信するローカルサーバ。

設計判断: 別プロセスにせず、音声エージェントと同じ asyncio ループに相乗りする。

別サーバに分けると起動手順が2つになり、プロセス間で状態を同期する必要が出る。
研究プロトタイプでは実験の反復速度が最優先なので、`python noemia.py`
一発で音声も UI も立ち上がる構成にしてある。

ブラウザへの配信は WebSocket 一方向（サーバ → クライアント）。
クライアントからのメッセージは Phase 4（pin / 展開 / 誤認識マーク）で使う。
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Awaitable, Callable, Sequence
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from .graph import Thoughtspace

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
# 資料1件あたりの上限。論文ドラフトなら十分。
MAX_UPLOAD_BYTES = 32 * 1024 * 1024


class ThoughtspaceServer:
    """静的 UI の配信と、グラフ差分のブロードキャスト。"""

    def __init__(
        self,
        graph: Thoughtspace,
        host: str = "127.0.0.1",
        port: int = 8765,
        verbose: bool = False,
        on_client_message: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        on_upload: Callable[[str, bytes], Awaitable[dict[str, Any]]] | None = None,
        on_fetch: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        on_preview: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        on_docpage: Callable[..., dict[str, Any]] | None = None,
        on_pdfpreview: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        on_webrtc_offer: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
        media: dict[str, tuple[str, bytes]] | None = None,
        theme: dict[str, Any] | Callable[[], dict[str, Any]] | None = None,
        state_providers: Sequence[Callable[[], Any]] = (),
    ) -> None:
        self._graph = graph
        # セッション記録（--record）。設定されていれば、broadcast へ渡された
        # すべてのメッセージがタイムスタンプつきで記録される（クライアントが
        # 1人もいなくても記録はする——記録は画面の状態の写しだから）。
        self.recorder: Any = None
        self._host = host
        self._port = port
        self._verbose = verbose
        self._on_client_message = on_client_message
        self._on_upload = on_upload
        self._on_fetch = on_fetch
        self._on_preview = on_preview
        self._on_docpage = on_docpage
        self._on_pdfpreview = on_pdfpreview
        self._on_webrtc_offer = on_webrtc_offer
        # 画像資料の実体。参照カードのサムネイル配信に使う。
        self._media = media if media is not None else {}
        self._theme = theme or {}
        self._state_providers = list(state_providers)
        self._clients: set[web.WebSocketResponse] = set()
        self._runner: web.AppRunner | None = None

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self._port}/"

    # ------------------------------------------------------------------
    async def start(self) -> None:
        app = web.Application()

        # 静的ファイルにもキャッシュ禁止を徹底する。index.html だけ no-store に
        # していた頃、app.js が古いままブラウザに残り、「新しいトグルは見える
        # （HTML は新しい）のに押しても何も起きない（JS は古い）」という
        # 原因の分からない不具合として現れた（実際に報告された）。
        # ローカルの研究プロトタイプなので、キャッシュの利得は要らない。
        async def _no_store(request: web.Request, response: web.StreamResponse) -> None:
            response.headers.setdefault("Cache-Control", "no-store")

        app.on_response_prepare.append(_no_store)
        app.router.add_get("/", self._handle_index)
        app.router.add_get("/ws", self._handle_ws)
        app.router.add_post("/upload", self._handle_upload)
        app.router.add_post("/fetch", self._handle_fetch)
        app.router.add_post("/preview", self._handle_preview)
        app.router.add_post("/docpage", self._handle_docpage)
        app.router.add_post("/pdfpreview", self._handle_pdfpreview)
        app.router.add_post("/webrtc-offer", self._handle_webrtc_offer)
        app.router.add_get("/media/{name}", self._handle_media)
        app.router.add_get("/theme", self._handle_theme)
        app.router.add_get("/slow", self._handle_slow)
        app.router.add_static("/static", WEB_DIR)

        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self._host, self._port)
        await site.start()

    async def stop(self) -> None:
        for ws in list(self._clients):
            await ws.close()
        self._clients.clear()
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # ------------------------------------------------------------------
    async def _handle_index(self, request: web.Request) -> web.StreamResponse:
        index = WEB_DIR / "index.html"
        if not index.exists():
            return web.Response(status=500, text=f"UI not found: {index}")
        # 開発中に画面を書き換えたのに古い HTML が使われると、原因の分からない
        # 不具合として現れる（実際に script タグの追加が反映されず混乱した）。
        #
        # さらに app.js / style.css の URL には**ファイルの更新時刻**を付ける。
        # no-store を配る前の版で開いたことのあるブラウザには古い app.js が
        # キャッシュに居座り、「直したはずの機能が無い」として何度も現れた
        # （トグルは見える＝HTML は新しいのに、押しても効かない＝JS が古い）。
        # URL 自体が変われば、過去にどう保存されたキャッシュでも必ず外れる。
        html = index.read_text("utf-8")
        for name in ("style.css", "app.js"):
            path = WEB_DIR / name
            if path.exists():
                html = html.replace(
                    f"/static/{name}",
                    f"/static/{name}?v={int(path.stat().st_mtime)}",
                )
        return web.Response(
            text=html, content_type="text/html",
            headers={"Cache-Control": "no-store"},
        )

    async def _handle_webrtc_offer(self, request: web.Request) -> web.StreamResponse:
        """--frontend webrtc: ブラウザの SDP offer を受け、GPT-Live との
        セッション作成(サーバー側で SDP 交換)を仲介する。answer を返す。
        webrtc フロントでない起動では 400(ハンドラ未設定)。"""
        if self._on_webrtc_offer is None:
            return web.json_response(
                {"ok": False, "error": "webrtc frontend is not active"}, status=400)
        try:
            data = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "bad json"}, status=400)
        sdp = str((data or {}).get("sdp") or "")
        if not sdp:
            return web.json_response({"ok": False, "error": "missing sdp"}, status=400)
        try:
            result = await self._on_webrtc_offer(sdp)
        except Exception as exc:
            result = {"ok": False, "error": str(exc)[:300]}
        return web.json_response(result)

    async def _handle_upload(self, request: web.Request) -> web.StreamResponse:
        """画面にドロップされた資料を受け取る。"""
        if self._on_upload is None:
            return web.json_response({"error": "資料の受け入れが無効です"}, status=503)

        reader = await request.multipart()
        field = await reader.next()
        if field is None or field.name != "file":
            return web.json_response({"error": "ファイルがありません"}, status=400)

        name = field.filename or "document"
        chunks = []
        size = 0
        while True:
            chunk = await field.read_chunk()
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_UPLOAD_BYTES:
                return web.json_response({"error": "ファイルが大きすぎます"}, status=413)
            chunks.append(chunk)

        try:
            result = await self._on_upload(name, b"".join(chunks))
        except Exception as exc:
            self._log(f"upload handler failed: {exc}")
            return web.json_response({"error": "読み込みに失敗しました"}, status=500)
        return web.json_response(result)

    async def _handle_fetch(self, request: web.Request) -> web.StreamResponse:
        """画面に貼られた URL を資料として読み込む。

        ドロップと同じ入口（DocumentShelf）に合流させる。違うのは、
        中身をブラウザから受け取るか、サーバが取りに行くかだけ。
        """
        if self._on_fetch is None:
            return web.json_response({"error": "資料の受け入れが無効です"}, status=503)

        try:
            payload = await request.json()
        except Exception:
            payload = {}
        url = str(payload.get("url") or "").strip()

        # http/https 以外は受け付けない。
        #
        # DocumentShelf の入口はローカルパスも読めるため（--document の都合）、
        # ここで絞らないと、画面に文字列を貼るだけでサーバ上の任意のファイルを
        # 会話に流し込めてしまう。
        scheme = urlparse(url).scheme.lower()
        if scheme not in {"http", "https"}:
            return web.json_response(
                {"ok": False, "error": "http / https の URL を貼ってください"}, status=400
            )

        try:
            result = await self._on_fetch(url)
        except Exception as exc:
            self._log(f"fetch handler failed: {exc}")
            return web.json_response({"error": "読み込みに失敗しました"}, status=500)
        return web.json_response(result)

    async def _handle_docpage(self, request: web.Request) -> web.StreamResponse:
        """資料プレビューのページ送り。{title, page} → {ok, media, page, pages}。

        実体は DocumentShelf.page_preview（ローカルの照合と配信登録だけ。
        AI は介在しない）。資料の題に当たらなければ ok: False。
        """
        if self._on_docpage is None:
            return web.json_response({"ok": False}, status=503)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        title = str(payload.get("title") or "").strip()
        try:
            page = int(payload.get("page") or 1)
        except (TypeError, ValueError):
            page = 1
        kind = str(payload.get("kind") or "")
        media = str(payload.get("media") or "")
        try:
            result = self._on_docpage(title, page, kind, media)
        except Exception as exc:
            self._log(f"docpage handler failed: {exc}")
            return web.json_response({"ok": False}, status=500)
        return web.json_response(result)

    async def _handle_pdfpreview(self, request: web.Request) -> web.StreamResponse:
        """arXiv・PDF の URL カードの紙面プレビュー。{url} → {ok, media, page, pages, key}。

        /preview と同じく http / https 以外は弾く（緩めるとローカルファイルを
        読み取れてしまう）。実体は DocumentShelf.pdf_preview。
        """
        if self._on_pdfpreview is None:
            return web.json_response({"ok": False}, status=503)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        url = str(payload.get("url") or "").strip()
        if urlparse(url).scheme.lower() not in {"http", "https"}:
            return web.json_response({"ok": False}, status=400)
        try:
            result = await self._on_pdfpreview(url)
        except Exception as exc:
            self._log(f"pdfpreview handler failed: {exc}")
            return web.json_response({"ok": False}, status=500)
        return web.json_response(result)

    async def _handle_preview(self, request: web.Request) -> web.StreamResponse:
        """参照カードのウェブページを、画面に見せる1枚の画像にする。

        /fetch と同じく http / https 以外は弾く。ここを緩めると、画面からの
        POST 1つでサーバ上のローカルファイルを画像として写し取れてしまう。
        """
        if self._on_preview is None:
            return web.json_response({"error": "プレビューが無効です"}, status=503)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        url = str(payload.get("url") or "").strip()
        if urlparse(url).scheme.lower() not in {"http", "https"}:
            return web.json_response({"ok": False, "error": "http / https のみ"}, status=400)
        try:
            result = await self._on_preview(url)
        except Exception as exc:
            self._log(f"preview handler failed: {exc}")
            return web.json_response({"error": "取得に失敗しました"}, status=500)
        return web.json_response(result)

    async def _handle_theme(self, request: web.Request) -> web.StreamResponse:
        """theme.yaml の中身。app.js が起動時に読んで画面へ適用する。

        theme が callable なら**毎リクエストで読み直す**。約束は「theme.yaml の
        編集はブラウザの再読み込みで反映」なのに、起動時のスナップショットを
        返し続けると、エージェントを再起動するまで references.width 等の編集が
        効かない（実際に報告された）。読み直しの失敗は theme.py 側が既定値に
        落とすので、ここでは何もしない。"""
        theme = self._theme() if callable(self._theme) else self._theme
        return web.json_response(theme if isinstance(theme, dict) else {})

    async def _handle_slow(self, request: web.Request) -> web.StreamResponse:
        """指定ミリ秒だけ待ってから返す。ヘッドレス撮影の待ち合わせ用。

        ヘッドレスの Chrome は読み込み完了で即撮影するため、WebSocket の
        スナップショットが届く前の**空の画面**が写ってしまう。ページ側が
        これを読み込み中リソースとして掴んでいる間、撮影が保留される。
        """
        try:
            ms = min(8000, max(0, int(request.query.get("ms", "3000"))))
        except ValueError:
            ms = 3000
        await asyncio.sleep(ms / 1000)
        return web.Response(text="ok")

    async def _handle_media(self, request: web.Request) -> web.StreamResponse:
        entry = self._media.get(request.match_info["name"])
        if entry is None:
            return web.Response(status=404)
        mime, data = entry
        return web.Response(body=data, content_type=mime)

    async def _handle_ws(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30)
        await ws.prepare(request)
        self._clients.add(ws)

        # 途中から開いたブラウザにも、今の地形・設定・これまでの発話を見せる。
        await ws.send_str(json.dumps(self._graph.snapshot(), ensure_ascii=False))
        for provider in self._state_providers:
            payload = provider()
            for message in payload if isinstance(payload, list) else [payload]:
                await ws.send_str(json.dumps(message, ensure_ascii=False))

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._dispatch(msg.data)
                elif msg.type == WSMsgType.ERROR:
                    self._log(f"ws error: {ws.exception()}")
        finally:
            self._clients.discard(ws)
        return ws

    async def _dispatch(self, raw: str) -> None:
        """ブラウザからの操作を上位のハンドラへ渡す。

        ここで例外を外に出すと、その WebSocket が閉じて画面が固まる。
        操作の失敗で会話まで巻き込まないよう、握って記録するだけにする。
        """
        if self._on_client_message is None:
            self._log(f"client message ignored: {raw[:120]}")
            return
        try:
            message = json.loads(raw)
        except json.JSONDecodeError:
            self._log(f"client sent non-JSON: {raw[:120]}")
            return
        if not isinstance(message, dict):
            return
        # セッション記録（--record）: ユーザーのカーソル注視（350ms の dwell を
        # 通ったハイライト）はブラウザ→サーバの向きなので broadcast には現れない。
        # ここで拾って記録する。再生側は {type:"user_gaze"} を受けて、ライブと
        # 同じハイライト（.gazed / .focus-user）を画面に付け直す。
        recorder = getattr(self, "recorder", None)
        if (
            recorder is not None
            and message.get("type") == "control"
            and message.get("action") == "set_gaze"
        ):
            try:
                recorder.note_event({"type": "user_gaze", "target": message.get("target")})
            except Exception:
                pass   # 記録の失敗で操作を止めない
        try:
            await self._on_client_message(message)
        except Exception as exc:
            self._log(f"client message handler failed: {exc}")

    # ------------------------------------------------------------------
    # 1クライアントへの送信を待つ上限。スリープしたタブ・切れかけの接続は
    # TCP のバックプレッシャで send がいつまでも返らないことがある。
    BROADCAST_TIMEOUT = 2.0

    async def broadcast(self, message: dict[str, Any]) -> None:
        """全クライアントへ**並列に**送る。遅い1人に全体を塞がせない。

        以前は for ループで順番に await していたため、死にかけの接続が
        1つあると（スリープした別マシンのタブなど）ここが数十秒止まり、
        engine の消費が止まって発話キューが溢れ、**長い発言の途中で字幕が
        更新されなくなる**として現れた（実際に報告された）。
        並列送信＋タイムアウトで、遅いクライアントはその場で切り離す。
        音声パイプラインはこの経路を通らないので、いずれにせよ影響しない。
        """
        recorder = getattr(self, "recorder", None)   # __new__ で作るテストの都合
        if recorder is not None:
            try:
                recorder.note_event(message)
            except Exception:
                pass   # 記録の失敗で会話を止めない
        if not self._clients:
            return
        payload = json.dumps(message, ensure_ascii=False)
        dead: list[web.WebSocketResponse] = []

        async def send_one(ws: web.WebSocketResponse) -> None:
            if ws.closed:
                dead.append(ws)
                return
            try:
                await asyncio.wait_for(ws.send_str(payload), timeout=self.BROADCAST_TIMEOUT)
            except (
                ConnectionResetError,
                RuntimeError,
                asyncio.TimeoutError,
                asyncio.CancelledError,
            ):
                # タイムアウト＝受け取れないクライアント。切り離して先へ進む
                # （復帰すれば再接続してスナップショットを受け取り直す）。
                dead.append(ws)

        await asyncio.gather(
            *(send_one(ws) for ws in list(self._clients)), return_exceptions=True
        )
        for ws in dead:
            self._clients.discard(ws)

    def _log(self, message: str) -> None:
        if self._verbose:
            print(f"[thoughtspace-server] {message}", file=sys.stderr)
