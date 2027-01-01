# SPDX-License-Identifier: GPL-3.0-or-later
"""Reads and checks a connector's manifest, format 0 (docs/proposals/connector-manifest.md).

It runs before any of the connector's code is loaded, on a file nobody has vouched for yet. The order is the
contract's: the format, then the connector API's version, and only then the rest, so a connector for another IceTune
is refused with the version it needs and never with "unknown key".
"""
import functools
import json
import math
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

import jsonschema
import publicsuffixlist
import yaml

FORMAT = 0
API = (0, 1)  # the connector API this IceTune serves
BUILT_IN = frozenset({"fixture", "playlists"})
RESERVED = BUILT_IN | {"icetune"}
SCHEMA_NAME = "schema/connector-manifest.v0.schema.json"
# In the image it lies inside the package, in the repository beside src.
SCHEMA = next((p for n in (0, 2) if (p := Path(__file__).resolve().parents[n] / SCHEMA_NAME).exists()), None)
MAX_BYTES = 64 * 1024
MAX_DEPTH = 16
MAX_ENTRIES = 200  # in one list or mapping
MAX_PROBLEMS, MAX_PROBLEM = 20, 300
DIRECTION_MARKS = "\u061c\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
HEADER_NAME = re.compile(r"[A-Za-z0-9-]{1,64}")
# These could make a server behind a proxy take the request for another one or for somebody else's, so no manifest may
# name them: where it comes from, where it goes, and what the proxy has checked.
REFUSED_HEADERS = re.compile(
    r"x-(.*(forward|origin|rewrite|override|real-?ip|client-?(ip|cert)|remote|proxy|cluster|envoy|middleware|host"
    r"|method|scheme|auth-?request).*|(.*-)?(ip|ur[il]|path|port|user(-?(id|name|email))?|ssl(-.*)?))", re.IGNORECASE)
DEFAULT_PORTS = {"https": 443, "wss": 443, "http": 80, "ws": 80}


class ManifestError(Exception):
    """The manifest is refused; `problems` lists the reasons found, each starting with the field it is about. They
    may quote the manifest, so show them as plain text."""

    def __init__(self, *problems: str):
        self.problems = [p if len(p) <= MAX_PROBLEM else p[: MAX_PROBLEM - 1] + "…" for p in problems[:MAX_PROBLEMS]]
        if len(problems) > MAX_PROBLEMS:
            self.problems.append(f"and {len(problems) - MAX_PROBLEMS} more")
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class Host:
    host: str  # a leading "*." stands for exactly one more label
    schemes: tuple[str, ...]
    ports: tuple[int, ...]
    purpose: str


@dataclass(frozen=True)
class OpenHosts:
    settings: tuple[str, ...]  # url settings whose host the connector's own process may contact
    content: bool  # URLs the connector returns, which only IceTune fetches
    schemes: tuple[str, ...]
    ports: tuple[int, ...] | None  # None: any
    purpose: str


@dataclass(frozen=True)
class Manifest:
    """A checked manifest with its defaults filled in. Settings, limits and terms stay as the manifest has them."""

    id: str
    name: str
    version: str
    kind: str
    entry: str | None
    capabilities: frozenset[str]
    content: frozenset[str]
    multiple: bool
    hosts: tuple[Host, ...]
    open_hosts: OpenHosts | None
    headers: frozenset[str]  # X-… headers it may send, in lower case
    memory_mb: int
    cpu: float
    data: dict


def load(text: bytes, *, built_in: bool = False) -> Manifest:
    """Check a manifest file. Raises ManifestError."""
    return check(parse_yaml(text), built_in=built_in)


def check(data, *, built_in: bool = False) -> Manifest:
    """Check a manifest that is already parsed. Only for data from `parse_yaml` or from IceTune's own code: control
    characters, duplicate keys and the limits on size are refused while parsing, not here."""
    if not isinstance(data, dict):
        raise ManifestError("a manifest must be a mapping")
    check_versions(data)
    validator = schema()
    problems = [f"{where(e.absolute_path)}{e.message}" for e in validator.iter_errors(data)]
    if problems:
        raise ManifestError(*sorted(problems))
    problems = list(beyond_the_schema(data, built_in))
    if problems:
        raise ManifestError(*problems)
    return build(data)


def check_versions(data: dict) -> None:
    number = data.get("manifest")
    if type(number) is not int or number != FORMAT:
        shown = "a manifest without a format number" if number is None else f"format {number!r:.20}"
        raise ManifestError(f"manifest: {shown} is not supported by this IceTune (supports {FORMAT})")
    api = data.get("api")
    if not isinstance(api, str) or not re.fullmatch(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})", api):
        raise ManifestError('api: must be the connector API version needed, in quotes, such as "0.1"')
    major, minor = map(int, api.split("."))
    # Before 1.0 any minor may break, so it must be the same one.
    if major != API[0] or (minor != API[1] if major == 0 else minor > API[1]):
        raise ManifestError(f"api: needs connector API {api}; this IceTune serves {API[0]}.{API[1]}")


# The YAML subset


KINDS = {"str", "int", "float", "bool", "null", "seq", "map"}
TAG = "tag:yaml.org,2002:"
# PyYAML ends a line at these. YAML 1.2 and most editors don't (or, for a lone carriage return, show it differently), so
# what follows would look like part of a comment.
HIDDEN_BREAKS = re.compile("[\u0085\u2028\u2029]|\r(?!\n)")


def parse_yaml(text: bytes):
    """YAML 1.2's core schema, one document, no aliases, anchors, merge keys, custom tags or duplicate keys. PyYAML
    only splits the text into events here: its own value rules are YAML 1.1's, where `no` is false and `1:30` is 90."""
    if len(text) > MAX_BYTES:
        raise ManifestError(f"the file is larger than {MAX_BYTES // 1024} KiB")
    try:
        decoded = text.decode("utf-8")
        if hidden := HIDDEN_BREAKS.search(decoded):
            line = decoded.count("\n", 0, hidden.start()) + 1
            raise ManifestError(f"line {line}: U+{ord(hidden[0]):04X} is not allowed; it can hide a line in a comment")
        events = yaml.parse(decoded, Loader=yaml.SafeLoader)
        documents = []
        for event in events:
            if isinstance(event, yaml.DocumentStartEvent):
                if documents:
                    raise ManifestError("only one YAML document per file is allowed")
                documents.append(node(next(events), events, 0))
    except UnicodeDecodeError:
        raise ManifestError("the file is not UTF-8 text") from None
    except yaml.YAMLError as err:
        mark = getattr(err, "problem_mark", None)
        at = f" in line {mark.line + 1}" if mark else ""
        raise ManifestError(f"not valid YAML{at}: {getattr(err, 'problem', None) or 'unreadable character'}") from None
    except (ValueError, OverflowError):  # PyYAML passes some through, such as for "\\U00110000"
        raise ManifestError("not valid YAML: a character or number out of range") from None
    return documents[0] if documents else None


def node(event, events, depth):
    at = f"line {event.start_mark.line + 1}: "
    if depth > MAX_DEPTH:
        raise ManifestError(f"{at}nested too deeply")
    if isinstance(event, yaml.AliasEvent) or event.anchor:
        raise ManifestError(f"{at}YAML aliases and anchors are not allowed")
    tag = event.tag
    if tag is not None and not (tag.startswith(TAG) and tag.removeprefix(TAG) in KINDS):
        raise ManifestError(f"{at}YAML tags are not allowed")
    if isinstance(event, yaml.ScalarEvent):
        return scalar(event, at)
    if isinstance(event, yaml.SequenceStartEvent):
        items = []
        while not isinstance(event := next(events), yaml.SequenceEndEvent):
            items.append(node(event, events, depth + 1))
            if len(items) > MAX_ENTRIES:
                raise ManifestError(f"{at}a list with more than {MAX_ENTRIES} entries")
        return items
    mapping, began = {}, at
    while not isinstance(event := next(events), yaml.MappingEndEvent):
        at = f"line {event.start_mark.line + 1}: "
        key = node(event, events, depth + 1)
        if not isinstance(key, str):
            raise ManifestError(f"{at}a key must be text")
        if key == "<<":
            raise ManifestError(f"{at}YAML merge keys are not allowed")
        if key in mapping:
            raise ManifestError(f"{at}duplicate key {key!r}")
        mapping[key] = node(next(events), events, depth + 1)
        if len(mapping) > MAX_ENTRIES:
            raise ManifestError(f"{began}a mapping with more than {MAX_ENTRIES} entries")
    return mapping


def scalar(event, at):
    text, kind = event.value, event.tag and event.tag.removeprefix(TAG)
    value = text
    if kind != "str" and (kind or (event.style is None and event.implicit[0])):
        value = plain(text, at)
        actual = {type(None): "null", bool: "bool", int: "int", float: "float", str: "str"}[type(value)]
        if kind and kind != actual and (kind, actual) != ("float", "int"):
            raise ManifestError(f"{at}{text[:40]!r} is not a {kind}")
    if isinstance(value, str) and (bad := next((c for c in value if forbidden(c)), None)):
        raise ManifestError(f"{at}text holds the control character U+{ord(bad):04X}")
    return value


def plain(text, at):
    """What an unquoted value means in YAML 1.2's core schema. Whole floats become integers, as in JSON Schema."""
    if text in ("", "~", "null", "Null", "NULL"):
        return None
    if text in ("true", "True", "TRUE", "false", "False", "FALSE"):
        return text.lower() == "true"
    if len(text) <= 100:
        if re.fullmatch(r"[-+]?[0-9]+", text, re.ASCII):
            return int(text)
        if m := re.fullmatch(r"0(o[0-7]+|x[0-9a-fA-F]+)", text):
            return int(m[0], 0)
        if re.fullmatch(r"[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?", text, re.ASCII):
            number = float(text)
            if math.isinf(number):
                raise ManifestError(f"{at}the number is too large")
            return int(number) if number.is_integer() else number
    if re.fullmatch(r"[-+]?\.(inf|Inf|INF)|\.(nan|NaN|NAN)", text):
        raise ManifestError(f"{at}{text} is not a number a manifest can use")
    return text


def forbidden(c):
    """Control characters, line separators, lone surrogates, and the marks that reverse the direction of text, which
    could make the review screen show something else than the manifest says."""
    return unicodedata.category(c) in ("Cc", "Cs", "Zl", "Zp") or c in DIRECTION_MARKS


# The contract


@functools.cache
def schema():
    with open(SCHEMA, encoding="utf-8") as f:
        return jsonschema.Draft202012Validator(json.load(f))


@functools.cache
def suffixes():
    return publicsuffixlist.PublicSuffixList()


def where(path) -> str:
    text = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path).lstrip(".")
    return f"{text}: " if text else ""


def beyond_the_schema(data, built_in):
    """What the contract asks for and a JSON Schema can't say."""
    if not built_in and data["id"] in RESERVED:
        yield f"id: {data['id']} is reserved for a connector that comes with IceTune"
    if (auth := data.get("auth", "none")) != "none":
        yield f"auth: {auth} is reserved and can't be used yet"
    for permission in data.get("permissions", []):
        yield f"permissions: {permission} is reserved and can't be used yet"

    settings = {}
    for i, setting in enumerate(data.get("settings", [])):
        at = f"settings[{i}]"
        if setting["key"] in settings:
            yield f"{at}.key: {setting['key']} is used twice"
        settings[setting["key"]] = setting
        yield from check_setting(setting, at)

    for i, host in enumerate(data["hosts"]):
        name = host["host"]
        if "ports" in host and len(host.get("schemes", ["https"])) > 1:
            yield f"hosts[{i}].ports: needs exactly one scheme; write one entry for each"
        if name.startswith("*.") and suffixes().is_public(name[2:]):
            yield f"hosts[{i}].host: {name} covers a public suffix, under which anyone can have a name"
    for i, source in enumerate(data.get("open_hosts", {}).get("from", [])):
        key = source.removeprefix("setting:")
        if key != source and settings.get(key, {}).get("type") != "url":
            yield f"open_hosts.from[{i}]: {key} is not a setting of type url"
    named = [name.lower() for name in data.get("headers", [])]
    for i, name in enumerate(named):
        if REFUSED_HEADERS.fullmatch(name):
            yield f"headers[{i}]: {name} could mislead a server behind a proxy"
        if name in named[:i]:
            yield f"headers[{i}]: {name} is there twice"
    declared = {host["host"] for host in data["hosts"]}
    for i, rate in enumerate(data.get("limits", {}).get("requests", [])):
        if "host" in rate and rate["host"] not in declared:
            yield f"limits.requests[{i}].host: {rate['host']} is not one of the manifest's hosts"


def check_setting(setting, at):
    low, high, default = setting.get("minimum"), setting.get("maximum"), setting.get("default")
    if setting["type"] != "integer":
        if low is not None or high is not None:
            yield f"{at}: minimum and maximum are for integers only"
    elif low is not None and high is not None and low > high:
        yield f"{at}: minimum is above maximum"
    elif default is not None and ((low is not None and default < low) or (high is not None and default > high)):
        yield f"{at}.default: is outside minimum and maximum"
    if setting["type"] == "choice":
        values = [choice["value"] for choice in setting["choices"]]
        if len(set(values)) < len(values):
            yield f"{at}.choices: a value is used twice"
        if default is not None and default not in values:
            yield f"{at}.default: is not one of the choices"


def build(data) -> Manifest:
    resources = data.get("resources", {})
    hosts = []
    for host in data["hosts"]:
        schemes = tuple(host.get("schemes", ["https"]))
        hosts.append(Host(host["host"], schemes, ports_for(host.get("ports"), schemes), host["purpose"]))
    opened = None
    if "open_hosts" in data:
        o = data["open_hosts"]
        schemes = tuple(o.get("schemes", ["https"]))
        opened = OpenHosts(
            settings=tuple(s.removeprefix("setting:") for s in o["from"] if s != "content"),
            content="content" in o["from"],
            schemes=schemes,
            ports=None if o.get("ports") == "any" else ports_for(o.get("ports"), schemes),
            purpose=o["purpose"],
        )
    return Manifest(
        id=data["id"], name=data["name"], version=data["version"], kind=data["kind"], entry=data.get("entry"),
        capabilities=frozenset(data["capabilities"]), content=frozenset(data["content"]),
        multiple=data.get("instances") == "multiple", hosts=tuple(hosts), open_hosts=opened,
        headers=frozenset(name.lower() for name in data.get("headers", [])),
        memory_mb=resources.get("memory_mb", 128), cpu=resources.get("cpu", 0.5), data=data,
    )


def ports_for(ports, schemes) -> tuple[int, ...]:
    return tuple(ports) if ports else tuple(sorted({DEFAULT_PORTS[s] for s in schemes}))
