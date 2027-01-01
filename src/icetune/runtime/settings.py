# SPDX-License-Identifier: GPL-3.0-or-later
"""An instance's settings, checked against its manifest."""
import re
from dataclasses import dataclass
from urllib.parse import unquote, unquote_plus, urlsplit

from icetune.manifest import Manifest, forbidden

MAX_INTEGER = 10**12  # the same as in the manifest's schema


class SettingsError(Exception):
    def __init__(self, *problems):
        super().__init__("; ".join(problems))
        self.problems = problems


def resolve(manifest: Manifest, values: dict) -> dict:
    """The values the connector gets: the administrator's, then the manifest's defaults. A setting without either is
    left out. Messages never repeat a value, which may be a secret."""
    declared = {s["key"]: s for s in manifest.data.get("settings", [])}
    problems = [f"{key}: this connector has no such setting" for key in values if key not in declared]
    result = {}
    for key, setting in declared.items():
        value = values.get(key, setting.get("default"))
        if value is None or value == "":
            if setting.get("required"):
                problems.append(f"{key}: is required")
        elif problem := wrong(setting, value):
            problems.append(f"{key}: {problem}")
        else:
            result[key] = value
    if problems:
        raise SettingsError(*problems)
    return result


def wrong(setting, value):
    kind = setting["type"]
    if kind == "integer":
        if type(value) is not int:
            return "must be a whole number"
        if not setting.get("minimum", -MAX_INTEGER) <= value <= setting.get("maximum", MAX_INTEGER):
            return "is outside its limits"
        return None
    if kind == "boolean":
        return None if isinstance(value, bool) else "must be true or false"
    if not isinstance(value, str) or len(value) > 4096 or any(map(forbidden, value)):
        return "must be text without control characters, of at most 4096 characters"
    if kind == "choice" and value not in [c["value"] for c in setting["choices"]]:
        return "is not one of the choices"
    if kind == "path" and (value.startswith("/") or ".." in value.split("/")):
        return "must be a path inside the connector's folder"
    if kind == "url":
        try:
            parts = urlsplit(value)
            fine = parts.scheme in ("http", "https") and parts.hostname and not re.search(r"\s", value)
        except ValueError:
            fine = False
        return None if fine else "must be an http or https address"
    return None


# Names of query parameters whose value is a secret for certain.
NAMED = re.compile(r"pass(word|wd|phrase)?|pwd|pw|jwt|(.*[_-])?(key|secret|sig|signature|auth|session|sid)|api_?key|"
                   r".*(token|password|secret)", re.IGNORECASE)
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
SHORT = 6  # anything shorter that only might be a secret would take ordinary words out of the log
HIDDEN = "…"


@dataclass(frozen=True)
class Address:
    """A `url` setting taken apart: how it may be shown, and what in it is a secret or might be one."""

    shown: str
    certain: tuple[str, ...] = ()
    possible: tuple[str, ...] = ()


def address(url: str) -> Address:
    """Hides the user name and password, every value in the query, and parts of the path that look random. Nobody can
    tell for sure which of them is a key, and hiding one too many does no harm."""
    try:
        parts = urlsplit(url)
        user, password = unquote(parts.username or ""), unquote(parts.password or "")
    except ValueError:
        return Address(HIDDEN, (url,))
    certain, possible = [], []
    login, _, host = parts.netloc.rpartition("@")
    if password:
        certain += [password, f"{user}:{password}"]  # the second as in an Authorization header
        possible.append(user)
    elif user:
        certain.append(user)
    path = []
    for piece in parts.path.split("/"):
        if random(unquote(piece)):
            possible.append(unquote(piece))
            piece = HIDDEN
        path.append(piece)
    query = []
    for pair in filter(None, parts.query.split("&")):
        name, equals, value = pair.partition("=")
        if equals:
            (certain if NAMED.fullmatch(unquote_plus(name)) else possible).append(unquote_plus(value))
            query.append(f"{name}={HIDDEN if value else ''}")
        else:
            possible.append(unquote_plus(pair))
            query.append(HIDDEN)
    possible.append(unquote(parts.fragment))
    shown = (f"{parts.scheme}://{f'{HIDDEN}@' if login else ''}{host}{'/'.join(path)}"
             + (f"?{'&'.join(query)}" if query else "") + (f"#{HIDDEN}" if parts.fragment else ""))
    return Address(shown, tuple(filter(None, certain)), tuple(p for p in possible if len(p) >= SHORT))


def random(piece: str) -> bool:
    return bool(UUID.search(piece)) or any(
        len(run) >= 24 or len(run) >= 10 and re.search("[0-9]", run) and re.search("[A-Za-z]", run)
        for run in re.findall("[A-Za-z0-9]+", piece))


def hidden(manifest: Manifest, values: dict) -> dict[str, str | None]:
    """The settings that are never shown again, each with what may be shown instead, if anything."""
    found = {}
    for setting in manifest.data.get("settings", []):
        key, value = setting["key"], values.get(setting["key"])
        if setting["type"] == "secret" and key in values:
            found[key] = None
        elif setting["type"] == "url" and isinstance(value, str) and value != setting.get("default"):
            address_ = address(value)
            if address_.certain or address_.possible or HIDDEN in address_.shown:
                found[key] = address_.shown
    return found


def secrets(manifest: Manifest, values: dict, possible: bool = False) -> list[str]:
    """What is secret in the settings; with `possible`, also what might be. The first must never be in an address that
    a connector returns. The second only stays out of logs and messages: an ordinary word mustn't stop a song."""
    found = []
    for key, shown in hidden(manifest, values).items():
        if shown is None:
            found.append(values[key])
        else:
            parts = address(values[key])
            found += parts.certain + (parts.possible if possible else ())
    return list(dict.fromkeys(found))


def moved(manifest: Manifest, before: dict, after: dict) -> bool:
    """Whether secrets that are kept could now go to another place. Any change of an address counts, because one host
    can have pages of many people. Where the manifest declares a whole domain, a text may name the host in it."""
    kinds = {"url"} | ({"string", "choice"} if any(h.host.startswith("*.") for h in manifest.hosts) else set())
    return any(after.get(s["key"], s.get("default")) not in (before.get(s["key"], s.get("default")), None)
               for s in manifest.data.get("settings", []) if s["type"] in kinds)
