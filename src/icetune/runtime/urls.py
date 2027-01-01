# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks a URL a connector returned, before anything is done with it. The egress gateway (F2) checks again what only
it can know: the address a name resolves to, and every redirect."""
import base64
import ipaddress
import json
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from icetune.manifest import DEFAULT_PORTS, Manifest

NAME = re.compile(r"([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,59})")
# Names that mean the home network or this machine (RFC 6761, 6762, 8375, 9476 and common router names).
LOCAL = ("localhost", "local", "internal", "intranet", "lan", "home", "corp", "private", "arpa", "test", "invalid",
         "example", "onion", "alt")
NAT64 = ipaddress.ip_network("64:ff9b::/96")
REFUSED_V6 = [ipaddress.ip_network(n) for n in ("::/96", "64:ff9b:1::/48", "2001::/32")]


class UrlError(Exception):
    pass


def public(address) -> bool:
    """Whether an address is on the public internet. IPv6 forms that carry an IPv4 address are judged by it."""
    if address.version == 6:
        carried = address.ipv4_mapped or address.sixtofour
        if address in NAT64:
            carried = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if carried:
            return public(carried)
        if any(address in network for network in REFUSED_V6):
            return False
    return address.is_global and not address.is_multicast


def declared(manifest: Manifest, scheme, host, port, settings) -> bool:
    """Whether the connector's own process may contact it, too."""
    for entry in manifest.hosts:
        rest = host.split(".", 1)[-1] if entry.host.startswith("*.") else host
        if rest == entry.host.removeprefix("*.") and scheme in entry.schemes and port in entry.ports:
            return True
    opened = manifest.open_hosts
    if not opened or not allowed(opened, scheme, port):
        return False
    return any(urlsplit(settings[key]).hostname == host for key in opened.settings if key in settings)


def allowed(opened, scheme, port) -> bool:
    return scheme in opened.schemes and (opened.ports is None or port in opened.ports)


def check(manifest: Manifest, url, settings: dict, secrets: list[str]) -> bool:
    """Raises UrlError, or returns whether the connector's own headers may go with the request."""
    if not isinstance(url, str) or not 1 <= len(url) <= 4096 or not re.fullmatch(r"[\x21-\x7e]+", url) or "\\" in url:
        raise UrlError("not an address")
    try:
        parts = urlsplit(url)
        scheme, host, port = parts.scheme, parts.hostname, parts.port
    except ValueError:
        raise UrlError("not an address") from None
    if scheme not in ("http", "https") or not host:
        raise UrlError("must be an http or https address")
    if "@" in parts.netloc:
        raise UrlError("must not hold a user name or password")
    port = DEFAULT_PORTS[scheme] if port is None else port
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # This also refuses 2130706433, 0x7f.1 and 0177.0.0.1, which some resolvers read as addresses.
        if not NAME.fullmatch(host) or host.rsplit(".", 1)[-1] in LOCAL:
            raise UrlError("must name a public host") from None
    else:
        if not public(address):
            raise UrlError("must not point at a private or special address")
    own = declared(manifest, scheme, host, port, settings)
    if own:
        return True
    opened = manifest.open_hosts
    if not opened or not opened.content or not allowed(opened, scheme, port):
        raise UrlError("is outside what the manifest declares")
    if any(holds(url, secret) for secret in secrets):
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
