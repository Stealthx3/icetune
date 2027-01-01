# SPDX-License-Identifier: GPL-3.0-or-later
"""Where the panel can be reached, from the settings, and which addresses it answers to."""
import ipaddress
import logging
import re
from dataclasses import dataclass

logger = logging.getLogger("icetune.admin")

PORT = 8741
HOST = re.compile(r"(\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(:[0-9]{1,5})?")
NAME = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*")
PLAIN = ("Without HTTPS, somebody listening in your home network could take over a session. The better way is a "
         "reverse proxy with HTTPS: docs/ADMIN.md.")


class ReachError(Exception):
    """A setting doesn't fit; the text names it."""


def listed(text: str) -> list[str]:
    return [part for part in re.split(r"[,\s]+", text.strip()) if part]


@dataclass(frozen=True)
class Reach:
    address: str = "127.0.0.1"  # on which Docker publishes the panel
    port: int = PORT  # and its port there
    names: tuple[str, ...] = ()  # further host names it answers to
    proxies: tuple = ()  # whose word about the original request counts

    @classmethod
    def of(cls, env) -> "Reach":
        """From ICETUNE_ADMIN_ADDRESS, _PORT, _NAMES and _PROXY. Raises ReachError."""
        def wrong(name, why):
            return ReachError(f"wrong setting: {name}: {why}")

        text = env.get("ICETUNE_ADMIN_ADDRESS") or cls.address
        try:
            address = ipaddress.ip_address(text.strip("[]"))
        except ValueError:
            raise wrong("ICETUNE_ADMIN_ADDRESS", "must be an IP address of this server") from None
        if address.is_unspecified or address.is_global:
            raise wrong("ICETUNE_ADMIN_ADDRESS", "must be this server's own address in the home network, not one that "
                        "stands for all or is public; for use from elsewhere, put a reverse proxy with HTTPS before it")
        port = env.get("ICETUNE_ADMIN_PORT") or str(PORT)
        if not re.fullmatch(r"[0-9]{1,5}", port) or not 0 < int(port) < 65536:
            raise wrong("ICETUNE_ADMIN_PORT", "must be a port number")
        names = tuple(name.lower() for name in listed(env.get("ICETUNE_ADMIN_NAMES", "")))
        if bad := [name for name in names if not NAME.fullmatch(name)]:
            raise wrong("ICETUNE_ADMIN_NAMES", f"host names only, without https:// or a port: {bad[0]}")
        try:
            proxies = tuple(ipaddress.ip_network(proxy) for proxy in listed(env.get("ICETUNE_ADMIN_PROXY", "")))
        except ValueError:
            raise wrong("ICETUNE_ADMIN_PROXY", "must be the proxy's IP address, as IceTune sees it") from None
        if any(proxy.prefixlen == 0 for proxy in proxies):
            raise wrong("ICETUNE_ADMIN_PROXY", "must name the proxy, not everyone")
        return cls(str(address), int(port), names, proxies)

    @property
    def local(self) -> bool:
        return ipaddress.ip_address(self.address).is_loopback

    def answers_to(self, host: str) -> bool:
        """Whether a Host header is one of the panel's own. A foreign web page can point its own name at this server,
        but can't make the browser send another name."""
        found = HOST.fullmatch(host)
        return bool(found) and found[1].strip("[]").lower() in {
            "localhost", "127.0.0.1", "::1", self.address, *self.names}

    def origin(self, request) -> tuple[str, str]:
        """Scheme and host as the browser has them. Whether it was HTTPS counts only from the proxy in the settings;
        anyone else could make it up. The host always comes from Host, which a proxy has to pass on unchanged: a web
        page can't set that header, but it can set X-Forwarded-Host."""
        headers = request.headers
        hosts = headers.getall("Host", [])
        host = hosts[0] if len(hosts) == 1 else ""
        try:
            peer = ipaddress.ip_address(request.remote or "")
            peer = getattr(peer, "ipv4_mapped", None) or peer
        except ValueError:
            return "http", host
        if not any(peer in proxy for proxy in self.proxies):
            if "X-Forwarded-Proto" in headers:
                hint(str(peer))
            return "http", host

        # With several, the last is the proxy's own.
        scheme = headers.getall("X-Forwarded-Proto", [""])[-1].split(",")[-1].strip().lower()
        return "https" if scheme == "https" else "http", host

    def told(self) -> list[str]:
        """For the administrator: where the panel is right now."""
        shown = f"[{self.address}]" if ":" in self.address else self.address
        lines = [f"Panel: http://{shown}:{self.port}"]
        lines += [f"  or https://{name}, if your reverse proxy serves it there" if self.proxies else
                  f"  or http://{name}:{self.port}, if that name leads to this server" for name in self.names]
        if self.local:
            lines += ["It can be reached on the server itself only. To open it to your home network, set",
                      "ICETUNE_ADMIN_ADDRESS to this server's address there, in the file .env beside compose.yaml, and",
                      "run: docker compose up -d"]
        if not self.local:
            lines.append(PLAIN)
        return lines


_hinted = set()


def hint(peer: str):
    if peer not in _hinted and len(_hinted) < 10:
        _hinted.add(peer)
        logger.warning("ignored what %s says about the original request; if that is your reverse proxy, set "
                       "ICETUNE_ADMIN_PROXY to it", peer)
