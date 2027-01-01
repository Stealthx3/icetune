# SPDX-License-Identifier: GPL-3.0-or-later
"""What the text of an address says about where it leads. Standard library only, because connectors use it, too
(sdk.refusal). What IceTune itself checks is in runtime/urls.py and runtime/gateway.py."""
import ipaddress
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

DEFAULT_PORTS = {"https": 443, "wss": 443, "http": 80, "ws": 80}
NAME = re.compile(r"([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,59})")
# Names that mean the home network (RFC 6762, 8375 and common router names), and others that nobody can look up
# (RFC 6761, 9476).
HOME = ("local", "internal", "intranet", "lan", "home", "corp", "private", "arpa")
LOCAL = (*HOME, "localhost", "test", "invalid", "example", "onion", "alt")
HOME_NETWORKS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",  # pii-scan: allow (everybody's private ranges)
    "fc00::/7")]
NAT64 = ipaddress.ip_network("64:ff9b::/96")
REFUSED_V6 = [ipaddress.ip_network(n) for n in ("::/96", "64:ff9b:1::/48", "2001::/32")]
GLOBAL_V6 = ipaddress.ip_network("2000::/3")  # the only range given out; Python also counts fec0::/10 as public
# Python counts these as public: addresses that the next router answers to, the old 6to4 relays, and Azure's own service
# for its machines.
REFUSED_V4 = [ipaddress.ip_network(n) for n in (
    "192.0.0.0/24",  # pii-scan: allow (a special range)
    "192.88.99.0/24",  # pii-scan: allow (a special range)
    "168.63.129.16/32")]  # pii-scan: allow (a fixed address, the same for everybody)
# What browsers refuse, too (fetch.spec.whatwg.org, "bad port"): other services could take a request for commands.
BLOCKED_PORTS = frozenset((
    0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95, 101, 102, 103, 104, 109,
    110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179, 389, 427, 465, 512, 513, 514, 515, 526, 530, 531,
    532, 540, 548, 554, 556, 563, 587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060,
    5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080))


class UrlError(Exception):
    """`why` is for programs: unfit, scheme, login, port, home or special."""

    def __init__(self, text: str, why: str = "unfit"):
        super().__init__(text)
        self.why = why


def public(address) -> bool:
    """Whether an address is on the public internet. IPv6 forms that carry an IPv4 address are judged by it."""
    if address.version == 6:
        carried = address.ipv4_mapped or address.sixtofour
        if address in NAT64:
            carried = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if carried:
            return public(carried)
        if address not in GLOBAL_V6 or any(address in network for network in REFUSED_V6):
            return False
    elif any(address in network for network in REFUSED_V4):
        return False
    return address.is_global and not address.is_multicast


def at_home(address) -> bool:
    return any(address in network for network in HOME_NETWORKS if network.version == address.version)


@dataclass(frozen=True)
class Address:
    scheme: str
    host: str
    port: int
    path: str
    query: str


def split(url: str) -> Address:
    """Raises ValueError."""
    parts = urlsplit(url)
    port = DEFAULT_PORTS.get(parts.scheme) if parts.port is None else parts.port
    return Address(parts.scheme, parts.hostname, port, parts.path or "/", parts.query)


def fit(url) -> Address:
    """Raises UrlError unless it is an http or https address on a public host, as far as its text says."""
    if not isinstance(url, str) or not 1 <= len(url) <= 4096 or not re.fullmatch(r"[\x21-\x7e]+", url) or "\\" in url:
        raise UrlError("not an address")
    try:
        at = split(url)
    except ValueError:
        raise UrlError("not an address") from None
    if at.scheme not in ("http", "https"):
        raise UrlError("must be an http or https address", "scheme")
    if not at.host:
        raise UrlError("must be an http or https address")
    if "@" in urlsplit(url).netloc:
        raise UrlError("must not hold a user name or password", "login")
    if at.port in BLOCKED_PORTS:
        raise UrlError("has a port that belongs to another service", "port")
    try:
        address = ipaddress.ip_address(at.host)
    except ValueError:
        # This also refuses 2130706433, 0x7f.1 and 0177.0.0.1, which some resolvers read as addresses.
        last = at.host.rsplit(".", 1)[-1]
        if not NAME.fullmatch(at.host) or last in LOCAL:
            plain = "." not in at.host and re.fullmatch("[a-z][a-z0-9_-]*", at.host) and last not in LOCAL
            raise UrlError("must name a public host", "home" if plain or last in HOME else "special") from None
    else:
        if "%" in at.host or not public(address):
            raise UrlError("must not point at a private or special address", "home" if at_home(address) else "special")
    return at
