# SPDX-License-Identifier: GPL-3.0-or-later
"""An instance's settings, checked against its manifest."""
import re
from urllib.parse import urlsplit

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
        return None if fine else "must be an http or https address"
    return None


def secrets(manifest: Manifest, values: dict) -> list[str]:
    return [values[s["key"]] for s in manifest.data.get("settings", []) if s["type"] == "secret" and s["key"] in values]
