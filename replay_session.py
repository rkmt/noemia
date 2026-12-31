#!/usr/bin/env python3
"""記録済みセッション（--record）を画面上で再現する再生サーバ。AI・API 不要。

    python3 replay_session.py sessions/20260816-162024
    python3 replay_session.py last               # 記録のある最新セッション
    python3 replay_session.py sessions/... --port 8770 --no-browser

本番と同じ web/（index.html + app.js）を配り、index に window.NOEMA_REPLAY を
差し込む。ブラウザは WebSocket を張らず、記録された全メッセージ
（replay.jsonl）を**音声の再生位置を時計にして**本番と同じ dispatchMessage へ
流す——地図の変形・字幕・参照事例・タスク表示・発話が、記録どおりの
タイミングで再現される。音声はステレオ（左=人間、右=AI）の replay.wav。

再生側にあるのはこのサーバとブラウザだけで、AI はどこにも関与しない。
"""

from __future__ import annotations

import argparse
import sys
import webbrowser
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"

def build_app(session_dir: Path, web_dir: Path = WEB_DIR) -> web.Application:
    app = web.Application()

    def file_response(path: Path) -> web.FileResponse:
        # FileResponse は Range リクエストに応える（<audio> のシークに必要）。
        if not path.exists() or not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    async def handle_index(request: web.Request) -> web.Response:
        html = (web_dir / "index.html").read_text(encoding="utf-8")
        # app.js より先にリプレイの旗を立てる（app.js が起動時に見て分岐する）
        marker = "<script"
        inject = "<script>window.NOEMA_REPLAY = true;</script>\n"
        idx = html.find(marker)
        html = html[:idx] + inject + html[idx:] if idx >= 0 else html + inject
        return web.Response(text=html, content_type="text/html")

    async def handle_static(request: web.Request) -> web.Response:
        name = request.match_info["path"]
        path = (web_dir / name).resolve()
        if web_dir.resolve() not in path.parents and path != web_dir.resolve():
            raise web.HTTPForbidden()
        return file_response(path)

    async def handle_theme(request: web.Request) -> web.Response:
        try:
            from thoughtspace.theme import load_theme
            theme = load_theme(ROOT / "theme.yaml")
        except Exception:
            theme = {}
        return web.json_response(theme)

    async def handle_events(request: web.Request) -> web.Response:
        return file_response(session_dir / "replay.jsonl")

    async def handle_audio(request: web.Request) -> web.Response:
        return file_response(session_dir / "replay.wav")

    async def handle_media(request: web.Request) -> web.Response:
        # 記録時に画面へ出た画像（参照カードのサムネイル・図）。summary.md の
        # 保存分（media/）から配る。無いものは 404（カードは 📎 で出る）。
        name = request.match_info["name"]
        path = (session_dir / "media" / name).resolve()
        if (session_dir / "media").resolve() not in path.parents:
            raise web.HTTPForbidden()
        return file_response(path)

    async def on_response_prepare(request: web.Request, response: web.StreamResponse) -> None:
        response.headers["Cache-Control"] = "no-store"

    app.on_response_prepare.append(on_response_prepare)
    app.router.add_get("/", handle_index)
    app.router.add_get("/static/{path:.+}", handle_static)
    app.router.add_get("/theme", handle_theme)
    app.router.add_get("/replay/events", handle_events)
    app.router.add_get("/replay/audio", handle_audio)
    app.router.add_get("/media/{name}", handle_media)
    return app


def latest_recorded(sessions_dir: Path) -> Path | None:
    candidates = sorted(
        d for d in sessions_dir.iterdir()
        if d.is_dir() and (d / "replay.jsonl").exists()
    )
    return candidates[-1] if candidates else None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("session", help="sessions/ のディレクトリ、または last")
    parser.add_argument("--port", type=int, default=8770)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--no-browser", dest="browser", action="store_false")
    args = parser.parse_args()

    session_dir = (
        latest_recorded(ROOT / "sessions") if args.session == "last" else Path(args.session)
    )
    if session_dir is None or not (session_dir / "replay.jsonl").exists():
        print("記録（replay.jsonl）が見つかりません。--record 付きのセッションが必要です。",
              file=sys.stderr)
        return 1
    if not (session_dir / "replay.wav").exists():
        print("[note] replay.wav が無いので、音声なし（実時間の時計）で再生します。")

    url = f"http://{args.host}:{args.port}/"
    print(f"セッションを再現します: {session_dir}")
    print(f"  {url}  （▶ で再生開始。Ctrl-C で終了）")
    if args.browser:
        webbrowser.open(url)
    web.run_app(build_app(session_dir), host=args.host, port=args.port,
                print=None, handle_signals=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
