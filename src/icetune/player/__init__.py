# SPDX-License-Identifier: GPL-3.0-or-later
"""The test player: a page at /player that uses the client API as any app does, with a token of its own. It is for
checking connectors and the API, not a music app. Serving it needs no token, because it holds nothing."""
from pathlib import Path

from aiohttp import web

FILES = {"/player": ("index.html", "text/html"), "/player/player.js": ("player.js", "text/javascript"),
         "/player/player.css": ("player.css", "text/css")}
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "media-src 'self'; img-src data: blob:; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin",
}
HTTPS_HEADERS = {"Cross-Origin-Opener-Policy": "same-origin"}  # over HTTP browsers ignore it, and say so


def add(app: web.Application):
    for path, (file, kind) in FILES.items():
        app.router.add_get(path, page((Path(__file__).parent / file).read_text(encoding="utf-8"), kind))


def page(content: str, kind: str):
    async def show(request):
        # Anybody may claim HTTPS here: all it brings is a stricter header.
        secure = request.secure or request.headers.get("X-Forwarded-Proto") == "https"
        return web.Response(text=content, content_type=kind, charset="utf-8",
                            headers=HEADERS | (HTTPS_HEADERS if secure else {}))

    return show
