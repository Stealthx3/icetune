# SPDX-License-Identifier: GPL-3.0-or-later
"""The manifest loader against the contract's examples, its reading order and the checks a schema can't make."""
from pathlib import Path

import pytest

from icetune import manifest as m
from icetune.runtime import urls

EXAMPLES = Path(__file__).parents[1] / "examples" / "connectors"
GOOD = """\
manifest: 0
id: good
name: Good
version: 1.0.0
kind: code
entry: good:Good
api: "0.1"
capabilities: [search]
content: [track]
license: MIT
hosts: []
"""


def refusal(text, **kwargs):
    with pytest.raises(m.ManifestError) as caught:
        m.load(text.encode() if isinstance(text, str) else text, **kwargs)
    return str(caught.value)


def changed(**lines):
    """GOOD with some top-level lines replaced, added or (None) left out."""
    fields = dict(line.split(": ", 1) for line in GOOD.splitlines()) | lines
    return "".join(f"{key}: {value}\n" for key, value in fields.items() if value is not None)


# The contract's examples


def test_the_good_examples_load():
    loaded = {p.name: m.load(p.read_bytes(), built_in=True) for p in EXAMPLES.glob("*.connector.yaml")}
    assert len(loaded) == 3
    fixture = loaded["fixture.connector.yaml"]
    assert fixture.entry == "icetune.connectors.fixture:FixtureConnector"
    assert (fixture.hosts, fixture.open_hosts, fixture.memory_mb, fixture.cpu) == ((), None, 64, 0.25)
    playlists = loaded["playlists.connector.yaml"]
    assert playlists.multiple and playlists.memory_mb == 128
    assert playlists.open_hosts.settings == ("source",) and playlists.open_hosts.content
    assert playlists.open_hosts.ports is None
    radio = loaded["example-radio.connector.yaml"]
    assert radio.hosts == (m.Host("api.example.org", ("https",), (443,), "Directory search and station details"),)


REASONS = {  # part of the message each refused example must give, so that none fails for another reason
    "address-host": "hosts[0].host: '10.0.0.1'",  # pii-scan: allow (the example's private test address)
    "auth-api-key": "auth: 'api-key'",
    "cap-units-empty-cost": "limits.caps[0].cost",
    "cap-units-no-cost": "'cost' is a required property",
    "code-no-entry": "'entry' is a required property",
    "default-type": "settings[0].default: 'ten'",
    "definition-entry": "should not be valid under",
    "host-no-purpose": "hosts[0]: 'purpose' is a required property",
    "host-uppercase": "hosts[0].host: 'API.Example.org'",
    "host-with-port": "hosts[0].host: 'api.example.org:8080'",
    "id-newline": "line 3: text holds the control character U+000A",
    "no-hosts": "'hosts' is a required property",
    "open-hosts-no-purpose": "open_hosts: 'purpose' is a required property",
    "path-escape": "settings[0].default: '../../etc'",
    "permission-unknown": "permissions[0]: 'root'",
    "scheme-ftp": "hosts[0].schemes[0]: 'ftp'",
    "secret-default": "settings[0]: ",
    "unknown-key": "'strange'",
}


def test_every_refused_example_has_a_reason():
    assert {p.stem for p in (EXAMPLES / "invalid").glob("*.yaml")} == set(REASONS)


@pytest.mark.parametrize("name", sorted(REASONS))
def test_refused_examples(name):
    assert REASONS[name] in refusal((EXAMPLES / "invalid" / f"{name}.yaml").read_bytes())


# Reading order


def test_control_the_base_manifest_loads():
    assert m.load(GOOD.encode()).id == "good"
    assert m.load(changed(**{"x-note": "[any, {thing: 1}]"}).encode()).id == "good"


@pytest.mark.parametrize("number, shown", [("1", "format 1"), ("false", "format False"), ('"0"', "format '0'"),
                                           (None, "without a format number")])
def test_the_format_comes_first(number, shown):
    message = refusal(changed(manifest=number, api='"9.9"', strange="true"))
    assert shown in message and "(supports 0)" in message and "strange" not in message


@pytest.mark.parametrize("api", ["0.2", "0.0", "1.0", "1.1"])
def test_the_api_version_comes_second(api):
    assert refusal(changed(api=f'"{api}"', strange="true")) == (
        f"api: needs connector API {api}; this IceTune serves 0.1")


def test_an_api_version_that_is_a_number_is_explained():
    assert "in quotes" in refusal(changed(api="0.1"))


@pytest.mark.parametrize("served, asked, fine", [((1, 2), "1.0", True), ((1, 2), "1.2", True), ((1, 2), "1.3", False),
                                                 ((1, 2), "0.1", False), ((2, 0), "1.0", False)])
def test_api_versions_from_1_0_on(monkeypatch, served, asked, fine):
    monkeypatch.setattr(m, "API", served)
    if fine:
        m.check_versions({"manifest": 0, "api": asked})
    else:
        with pytest.raises(m.ManifestError):
            m.check_versions({"manifest": 0, "api": asked})


# The YAML subset


@pytest.mark.parametrize("text, value", [
    ("no", "no"), ("on", "on"), ("1:30", "1:30"), ("2026-12-31", "2026-12-31"), ("1_000", "1_000"), ("010", 10),
    ("0o17", 15), ("0x1F", 31), ("-5", -5), ("1.5", 1.5), ("2.0", 2), ("1e3", 1000), ("true", True), ("~", None),
    ('"5"', "5"), ("!!str 5", "5"), ("!!float 5", 5), ("=", "="), ("\u0665", "\u0665"),
])
def test_values_follow_yaml_1_2(text, value):
    got = m.parse_yaml(f"a: {text}\n".encode())["a"]
    assert got == value and type(got) is type(value)


@pytest.mark.parametrize("text, reason", [
    ("a: 1\na: 2\n", "line 2: duplicate key 'a'"),
    ("a: {b: 1, b: 2}\n", "duplicate key 'b'"),
    ("a: &x 1\n", "aliases and anchors"),
    ("a: &x [1]\nb: *x\n", "aliases and anchors"),
    ("a: {<<: {b: 1}}\n", "merge keys"),
    ("a: !custom 1\n", "tags"),
    ("a: ! x\n", "tags"),
    ("a: !!python/object/apply:os.system [id]\n", "tags"),
    ("a: !!binary aGk=\n", "tags"),
    ("a: !!int x\n", "'x' is not a int"),
    ("a: 1\n---\nb: 2\n", "only one YAML document"),
    ("1: a\n", "a key must be text"),
    ("? [a]\n: b\n", "a key must be text"),
    ("a: .inf\n", "not a number a manifest can use"),
    ("a: 1e999\n", "too large"),
    ("a: [\n", "not valid YAML"),
    ('a: "x\\0"\n', "U+0000"),
    ('a: "x\\u202Ey"\n', "U+202E"),
    ('"a\\n": 1\n', "U+000A"),
    ("a: |\n  two\n  lines\n", "U+000A"),
    ("a: " + "[" * 50 + "]" * 50, "nested too deeply"),
    ("# " + "x" * 70000, "larger than 64 KiB"),
    (b"a: \xff\n", "not UTF-8"),
    ('a: "\\U00110000"\n', "out of range"),
    ("%YAML 1." + "1" * 5000 + "\n---\na: 1\n", "out of range"),
    ("a: 1\n# only a comment\u2028hosts: []\n", "line 2: U+2028"),
    ("# only a comment\u2029hosts: []\n", "U+2029"),
    ("# only a comment\u0085hosts: []\n", "U+0085"),
    ("# only a comment\rhosts: []\n", "U+000D"),
    ("a: [" + "1, " * 201 + "]\n", "a list with more than 200 entries"),
    ("a: {" + ", ".join(f"k{n}: 1" for n in range(201)) + "}\n", "a mapping with more than 200 entries"),
    ("", "must be a mapping"),
    ("- a\n", "must be a mapping"),
])
def test_refused_yaml(text, reason):
    assert reason in refusal(text)


# Beyond the schema


def settings(*items):
    return changed(settings="[" + ", ".join("{label: L, " + item + "}" for item in items) + "]")


@pytest.mark.parametrize("text, reason", [
    (changed(id="fixture"), "id: fixture is reserved"),
    (changed(auth="oauth2"), "auth: oauth2 is reserved"),
    (changed(permissions="[lan]"), "permissions: lan is reserved"),
    (changed(hosts='[{host: "*.co.uk", purpose: P}]'), "covers a public suffix"),
    (changed(hosts='[{host: "*.duckdns.org", purpose: P}]'), "covers a public suffix"),
    (changed(hosts='[{host: "b\u00fccher.example", purpose: P}]'), "hosts[0].host"),
    (changed(limits="{requests: [{host: a.example.org, requests: 1, per_seconds: 1}]}"),
     "a.example.org is not one of the manifest's hosts"),
    (changed(open_hosts='{from: ["setting:feed"], purpose: P}'), "feed is not a setting of type url"),
    (changed(open_hosts='{from: ["setting:feed"], purpose: P}', settings="[{key: feed, type: string, label: L}]"),
     "feed is not a setting of type url"),
    (settings("key: a, type: string", "key: a, type: url"), "settings[1].key: a is used twice"),
    (settings("key: a, type: string, minimum: 1"), "for integers only"),
    (settings("key: a, type: integer, minimum: 5, maximum: 1"), "minimum is above maximum"),
    (settings("key: a, type: integer, minimum: 5, default: 1"), "outside minimum and maximum"),
    (settings("key: a, type: integer, maximum: 0, default: 1"), "outside minimum and maximum"),
    (settings("key: a, type: choice, choices: [{value: x, label: X}], default: y"), "not one of the choices"),
    (settings("key: a, type: choice, choices: [{value: x, label: X}, {value: x, label: Y}]"), "a value is used twice"),
])
def test_refused_beyond_the_schema(text, reason):
    assert reason in refusal(text)


@pytest.mark.parametrize("text", [
    changed(hosts='[{host: "*.example.org", purpose: P}]', limits="{requests: [{host: '*.example.org', requests: 1, "
            "per_seconds: 0.5}]}"),
    changed(open_hosts='{from: ["setting:feed"], purpose: P}', settings="[{key: feed, type: url, label: L}]"),
    settings("key: a, type: integer, minimum: 0, maximum: 9, default: 0"),
    settings("key: a, type: choice, choices: [{value: x, label: X}], default: x"),
])
def test_control_the_right_forms_load(text):
    m.load(text.encode())


def test_control_limits_and_line_ends_that_pass():
    assert len(m.parse_yaml(("a: [" + "1, " * 200 + "]\r\n").encode())["a"]) == 200


def test_messages_stay_short():
    hosts = ", ".join(f"{{host: {n}{'<b>' * 90}}}" for n in range(200))
    with pytest.raises(m.ManifestError) as caught:
        m.load(changed(hosts=f"[{hosts}]").encode())
    assert len(caught.value.problems) == 21 and caught.value.problems[-1].startswith("and ")
    assert all(len(p) <= 300 for p in caught.value.problems) and len(str(caught.value)) < 7000


def test_a_connector_gets_at_least_32_mb():
    assert m.load(changed(resources="{memory_mb: 32}").encode()).memory_mb == 32
    assert "resources.memory_mb: 31 is less than the minimum of 32" in refusal(changed(resources="{memory_mb: 31}"))


@pytest.mark.parametrize("field, line, text", [
    ("amount", "limits", "{caps: [{what: streams, amount: %s, period: day}]}"),
    ("search", "limits", "{caps: [{what: units, amount: 5, period: day, cost: {search: %s}}]}"),
    ("requests", "limits", "{requests: [{requests: %s, per_seconds: 1}]}"),
    ("per_seconds", "limits", "{requests: [{requests: 1, per_seconds: %s}]}"),
    ("burst", "limits", "{requests: [{requests: 1, per_seconds: 1, burst: %s}]}"),
    ("minimum", "settings", "[{key: n, type: integer, label: N, minimum: -%s}]"),
    ("maximum", "settings", "[{key: n, type: integer, label: N, maximum: %s}]"),
    ("default", "settings", "[{key: n, type: integer, label: N, default: %s}]"),
    ("default", "settings", "[{key: n, type: integer, label: N, default: -%s}]"),
])
def test_numbers_have_a_maximum(field, line, text):
    assert m.load(changed(**{line: text % "1e12"}).encode())
    assert field in refusal(changed(**{line: text % "1000000000001"}))
    assert field in refusal(changed(**{line: text % "1e300"}))


def test_every_problem_is_listed():
    message = refusal(changed(auth="oauth2", permissions="[lan]"))
    assert "auth" in message and "permissions" in message


def test_ports_follow_the_schemes():
    loaded = m.load(changed(hosts="[{host: a.example.org, schemes: [https, http], purpose: P}]").encode())
    assert loaded.hosts[0].ports == (80, 443)
    settled = [(scheme, port) for scheme in ("https", "http") for port in (80, 443, 8080)
               if urls.fits(loaded.hosts[0], scheme, port)]
    assert settled == [("https", 443), ("http", 80)]
    with pytest.raises(m.ManifestError, match="exactly one scheme"):
        m.load(changed(hosts="[{host: a.example.org, schemes: [https, http], ports: [8080], purpose: P}]").encode())
    assert m.load(changed(hosts="[{host: a.example.org, schemes: [http], ports: [8080], purpose: P}]").encode())
