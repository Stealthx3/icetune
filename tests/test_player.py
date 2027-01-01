# SPDX-License-Identifier: GPL-3.0-or-later
"""The test player's page. tests/image/browser.py uses it in a real browser."""
import re
from pathlib import Path

import contract
from test_api import lab  # noqa: F401 - a fixture

from icetune import player

FOLDER = Path(player.__file__).parent


def test_the_page_needs_no_token_and_opens_nothing_else(lab):  # noqa: F811
    async def test(it):
        for path, (file, kind) in player.FILES.items():
            async with it.http.get(path) as response:
                assert response.status == 200 and response.content_type == kind
                assert await response.text() == (FOLDER / file).read_text(encoding="utf-8")
                assert "default-src 'none'" in response.headers["Content-Security-Policy"]
                assert response.headers["X-Content-Type-Options"] == "nosniff"
                assert "Cross-Origin-Opener-Policy" not in response.headers  # ignored over HTTP, with a complaint
            async with it.http.get(path, headers={"X-Forwarded-Proto": "https"}) as response:
                assert response.headers["Cross-Origin-Opener-Policy"] == "same-origin"
        assert await it.problem("/api/v1/browse", token="") == "token-invalid"
        assert (await it.ask("/player/../config.db", token="", checked=False))[0] == 404

    lab(test)


def test_it_loads_nothing_from_elsewhere_and_shows_text_as_text():
    unwanted = r"https?://|@import|innerHTML|insertAdjacentHTML|eval\(|localStorage|document\.cookie"
    for file, _ in player.FILES.values():
        assert not re.search(unwanted, (FOLDER / file).read_text(encoding="utf-8")), file


def test_it_uses_only_what_the_contract_describes():
    used = set(re.findall(r'[`"](/(?:api|version)[^`"?]*)', (FOLDER / "player.js").read_text(encoding="utf-8")))
    known = {re.sub(r"\{\w+\}", "*", path) for path in contract.SPEC["paths"]}
    assert used and {re.sub(r"\$\{[^}]*\}|…", "*", path) for path in used} <= known
