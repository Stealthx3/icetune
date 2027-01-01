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
            fine = parts.scheme in ("http", "https") and parts.hostname and parts.port != 0
            fine = fine and not re.search(r"\s", value)
        except ValueError:
            fine = False
        if fine and HIDDEN in unquote(value):
            return f"holds “{HIDDEN}”, which stands for a hidden part. Enter the whole address"
        return None if fine else "must be an http or https address"
    return None


# Names of query parameters whose value is a secret for certain.
NAMED = re.compile(r"pass(word|wd|phrase)?|pwd|pw|jwt|(.*[_-])?(key|secret|sig|signature|auth|session|sid)|api_?key|"
                   r".*(token|password|secret)", re.IGNORECASE)
UUID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
SHORT = 6  # anything shorter that only might be a secret would take ordinary words out of the log
FILE = re.compile(r"\.(m3u8?|mp[234]|m4[abp])", re.IGNORECASE)  # ends with a digit in them, which say nothing
HIDDEN = "…"


@dataclass(frozen=True)
class Address:
    """A `url` setting taken apart: how it may be shown, what in it is a secret for certain, and what might be one. Each
    stands there decoded and, if that differs, as it was written. `tokens` are those of the last that surely are keys,
    but that the source itself gave out."""

    shown: str
    certain: tuple[str, ...] = ()
    possible: tuple[str, ...] = ()
    tokens: tuple[str, ...] = ()


def address(url: str) -> Address:
    """Hides the user name and password, every value in the query, and parts of the path that look random. Nobody can
    tell for sure which of them is a key, and hiding one too many does no harm."""
    try:
        parts = urlsplit(url)
        user, password = parts.username or "", parts.password or ""
    except ValueError:
        return Address(HIDDEN, (url,))
    certain, possible, tokens = [], [], []

    def note(found, text, read=unquote, least=1):
        found += [form for form in dict.fromkeys((read(text), text)) if len(form) >= least]

    login, _, host = parts.netloc.rpartition("@")
    if password:
        note(certain, password)
        note(certain, f"{user}:{password}")  # as in an Authorization header
        note(possible, user, least=SHORT)
    elif user:
        note(certain, user)
    path = []
    for piece in parts.path.split("/"):
        if random(unquote(piece)):
            note(possible, piece, least=SHORT)
            piece = HIDDEN
        path.append(piece)
    query = []
    for pair in filter(None, parts.query.split("&")):
        name, equals, value = pair.partition("=")
        if equals:
            named = NAMED.fullmatch(unquote_plus(name))
            note(possible, value, unquote_plus, 3 if named else SHORT)  # a shorter one would tear every text apart
            if named and len(value) >= 8 and random(unquote_plus(value)):  # not sort_key=artist
                note(tokens, value, unquote_plus)
            query.append(f"{name}={HIDDEN if value else ''}")
        else:
            note(possible, pair, unquote_plus, SHORT)
            query.append(HIDDEN)
    note(possible, parts.fragment, least=SHORT)
    shown = (f"{parts.scheme}://{f'{HIDDEN}@' if login else ''}{host}{'/'.join(path)}"
             + (f"?{'&'.join(query)}" if query else "") + (f"#{HIDDEN}" if parts.fragment else ""))
    return Address(shown, tuple(certain), tuple(possible), tuple(tokens))


def random(piece: str) -> bool:
    """Whether it may be a key. Rather once too often: the address works all the same, and is only shown without it."""
    if UUID.search(piece):
        return True
    runs = re.findall("[A-Za-z0-9]+", FILE.sub("", piece))
    mixed = [run for run in runs if re.search("[0-9]", run) and re.search("[A-Za-z]", run)]
    return len(mixed) > 1 or any(len(run) >= SHORT for run in mixed) or any(
        len(run) >= 16 or len(run) >= 8 and (run.isdigit() or re.search("[a-z][A-Z]", run)) for run in runs)


def hidden(manifest: Manifest, values: dict) -> dict[str, str | None]:
    """The settings that are never shown again, each with what may be shown instead, if anything. One that the manifest
    doesn't know, as after an update that renamed it, may have been a secret."""
    found = dict.fromkeys(old(manifest, values))
    for setting in manifest.data.get("settings", []):
        key, value = setting["key"], values.get(setting["key"])
        if setting["type"] == "secret" and key in values:
            found[key] = None
        elif setting["type"] == "url" and isinstance(value, str) and value != setting.get("default"):
            address_ = address(value)
            if address_.certain or address_.possible or HIDDEN in address_.shown:
                found[key] = address_.shown
    return found


def old(manifest: Manifest, values: dict) -> list[str]:
    """Settings that are kept although this version of the connector has none of that name."""
    return sorted(set(values) - {s["key"] for s in manifest.data.get("settings", [])})


def secrets(manifest: Manifest, values: dict, possible: bool = False) -> list[str]:
    """What is secret in the settings; with `possible`, also what might be. The first must never be in an address that
    a connector returns. The second only stays out of logs and messages: an ordinary word mustn't stop a song."""
    found = []
    for key, shown in hidden(manifest, values).items():
        if shown is None:
            found.append(str(values[key]))
        else:
            parts = address(values[key])
            found += parts.certain + (parts.possible if possible else ())
    return list(dict.fromkeys(found))


def tokens(manifest: Manifest, values: dict) -> list[str]:
    """Keys in the query of https addresses. The source gave them out and may name them in what it returns, but nothing
    may send them over http."""
    entered = [values[key] for key, shown in hidden(manifest, values).items() if shown is not None]
    return [token for url in entered if url.lower().startswith("https:") for token in address(url).tokens]


def moved(manifest: Manifest, before: dict, after: dict, entered=()) -> list[str]:
    """The labels of settings that could now send kept secrets to another place. Any change of an address counts,
    because one host can have pages of many people. A hidden address counts whenever it is `entered`, even if it is the
    same: the answer would otherwise say whether a guess was right. Where the manifest declares a whole domain, other
    settings may name the host in it, and nothing says which."""
    kinds = {"url"}
    if any(h.host.startswith("*.") for h in manifest.hosts):
        kinds |= {"string", "choice", "integer"}
    secret = hidden(manifest, before)
    return [s.get("label", s["key"]) for s in manifest.data.get("settings", []) if s["type"] in kinds and (
        s["key"] in secret and s["key"] in entered
        or after.get(s["key"], s.get("default")) not in (before.get(s["key"], s.get("default")), None))]
