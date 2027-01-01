# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks an address as text, before anything is done with it: one that a connector asks for or returned, and one that a
redirect leads to. The egress gateway (gateway.py) checks what the text can't say: where a name leads."""
import base64
import json
import re
import unicodedata
from urllib.parse import unquote

from icetune.addresses import BLOCKED_PORTS, DEFAULT_PORTS, NAME, Address, UrlError, at_home, fit, public, split
from icetune.manifest import Manifest

__all__ = ["BLOCKED_PORTS", "DEFAULT_PORTS", "NAME", "Address", "Redactor", "UrlError", "at_home", "check", "public",
           "split"]


def declared(manifest: Manifest, scheme, host, port, settings) -> bool:
    """Whether the connector's own process may contact it, too."""
    for entry in manifest.hosts:
        rest = host.split(".", 1)[-1] if entry.host.startswith("*.") else host
        if rest == entry.host.removeprefix("*.") and fits(entry, scheme, port):
            return True
    opened = manifest.open_hosts
    if not opened or not fits(opened, scheme, port):
        return False
    # Scheme and port, too: a password for an https address must not go to the same host over http.
    return any((at.scheme, at.host, at.port) == (scheme, host, port)
               for at in (split(settings[key]) for key in opened.settings if key in settings))


def fits(entry, scheme, port) -> bool:
    """Each port belongs to its scheme: with http and https, 80 is for http only and 443 for https only."""
    other = {DEFAULT_PORTS[s] for s in entry.schemes} - {DEFAULT_PORTS[scheme]}
    return scheme in entry.schemes and (entry.ports is None or port in entry.ports and port not in other)


def check(manifest: Manifest, url, settings: dict, secrets: list[str], tokens=()) -> bool:
    """Raises UrlError, or returns whether the connector's own headers may go with the request. `tokens` may go to an
    open host too, but over https only."""
    at = fit(url)
    scheme, host, port = at.scheme, at.host, at.port
    own = declared(manifest, scheme, host, port, settings)
    if own:
        return True
    opened = manifest.open_hosts
    if not opened or not opened.content or not fits(opened, scheme, port):
        raise UrlError("is outside what the manifest declares")
    if any(holds(url, secret) for secret in (*secrets, *(tokens if scheme == "http" else ()))):
        raise UrlError("holds one of the instance's secrets")
    return False


def encoded(secret: str) -> set[str]:
    """Other ways a secret may be written, except percent-encoding."""
    raw = secret.encode()
    return {raw.hex(), *(f(raw).decode().rstrip("=") for f in (base64.b64encode, base64.urlsafe_b64encode))}


def holds(url, secret) -> bool:
    """Catches carelessness, not intent: a hostile connector can encode a secret in countless ways."""
    if len(secret) < 6:
        return False
    texts = (url.lower(), unquote(url).lower())
    return any(form.lower() in text for form in {secret, *encoded(secret)} for text in texts)


class Redactor:
    """Takes an instance's secrets out of a connector's text, and only then cuts it, so that no half is left."""

    MOST = 65536  # characters looked at; less than wire.TEXT, so that a text cut by the SDK counts as cut here

    def __init__(self, secrets: list[str]):
        self.patterns, self.longest = [], 0
        for secret in sorted(filter(None, secrets), key=len, reverse=True):
            forms = {json.dumps(secret)[1:-1], repr(secret)[1:-1]} | (encoded(secret) if len(secret) >= 6 else set())
            forms = [re.escape(form) for form in sorted(forms, key=len, reverse=True)]
            self.patterns.append(re.compile("|".join(["".join(map(self._character, secret)), *forms]), re.IGNORECASE))
            self.longest = max(self.longest, 5 * len(secret.encode()))

    @staticmethod
    def _character(c):
        """It may stand there as it is or percent-encoded, once or twice."""
        percent = "".join(f"%(?:25)?{byte:02x}" for byte in c.encode())
        return f"(?:{re.escape(c)}|{percent}{'|[+]' if c == ' ' else ''})"

    def __call__(self, text, most: int = 2000) -> str:
        text, cut = str(text), False
        if len(text) > self.MOST:
            text, cut = text[: self.MOST], True
        for pattern in self.patterns:
            text = pattern.sub("[secret]", text)
        if cut and self.longest:
            text = text[: -self.longest]  # the end may hold the beginning of a secret
        text = "".join(" " if unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") else c for c in text[: most * 4])
        return " ".join(text.split())[:most]
