# SPDX-License-Identifier: GPL-3.0-or-later
"""Checks the server's answers against openapi/icetune-api-v1.yaml, more strictly than clients must: a field that the
description doesn't name fails."""
import copy
import re
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

SPEC = yaml.safe_load((Path(__file__).parents[1] / "openapi" / "icetune-api-v1.yaml").read_text())


def strict(node):
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node:
            node.setdefault("additionalProperties", False)
        for value in node.values():
            strict(value)
    elif isinstance(node, list):
        for value in node:
            strict(value)
    return node


REGISTRY = Registry().with_resource("urn:spec", Resource(strict(copy.deepcopy(SPEC)), DRAFT202012))


def resolved(node):
    while "$ref" in node:
        found = SPEC
        for step in node["$ref"].removeprefix("#/").split("/"):
            found = found[step]
        node = found
    return node


def pointer(*steps):
    return "#/" + "/".join(str(s).replace("~", "~0").replace("/", "~1") for s in steps)


def operation(method, path):
    for template, item in SPEC["paths"].items():
        if re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", template), path) and method.lower() in item:
            return template, item[method.lower()]
    return None, None


def check(method, path, status, headers, body):
    """`body` is the parsed JSON, or None for anything else."""
    template, found = operation("GET" if method == "HEAD" else method, path)
    assert found, f"{method} {path} isn't in the description"
    assert str(status) in found["responses"], f"{method} {template}: {status} isn't declared"
    kind = headers.get("Content-Type", "").split(";")[0]
    response = resolved(found["responses"][str(status)])
    for name, header in response.get("headers", {}).items():
        if name in headers and "pattern" in header["schema"]:
            assert re.search(header["schema"]["pattern"], headers[name]), (name, headers[name])
    if status in (204, 304) or method == "HEAD":
        return
    content = response["content"]
    assert kind in content or f"{kind.split('/')[0]}/*" in content, f"{template}: {kind} isn't declared for {status}"
    if body is not None:
        ref = found["responses"][str(status)].get("$ref") or pointer(
            "paths", template, method.lower(), "responses", status)
        schema = {"$ref": f"urn:spec{ref}{pointer('content', kind, 'schema')[1:]}"}
        Draft202012Validator(schema, registry=REGISTRY).validate(body)
