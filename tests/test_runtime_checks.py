# SPDX-License-Identifier: GPL-3.0-or-later
"""The checks on what connectors return: URLs, files and answers. Each group of refusals has a control."""
import ipaddress
import os

import pytest

from icetune import manifest as manifests
from icetune.runtime import gateway, results, settings, supervisor, urls
from icetune.runtime.files import MAX_READ, FileError, Folder


def manifest(**more):
    return manifests.check({
        "manifest": 0, "id": "odd", "name": "Odd", "version": "1.0.0", "kind": "code", "entry": "a:B", "api": "0.1",
        "capabilities": ["search", "resolve"], "content": ["track"], "license": "MIT",
        "hosts": [{"host": "api.example.org", "purpose": "P"}, {"host": "*.cdn.example.net", "purpose": "P"}], **more})


OPEN = manifest(
    open_hosts={"from": ["content", "setting:feed"], "schemes": ["https", "http"], "ports": "any", "purpose": "P"},
    settings=[{"key": "feed", "type": "url", "label": "F"}], headers=["X-Key"])
CLOSED = manifest()
FEED = {"feed": "https://feeds.example.com:8443/list"}


@pytest.mark.parametrize("url, own", [
    ("https://api.example.org/a?b=c", True),
    ("https://eu.cdn.example.net/x", True),
    ("https://feeds.example.com:8443/other", True),
    ("https://feeds.example.com/other", False),  # not the setting's port
    ("http://feeds.example.com:8443/other", False),  # nor its scheme
    ("http://radio.example.com:8000/stream", False),
    ("http://8.8.8.8:8000/stream", False),  # pii-scan: allow (a public resolver's address)
    ("https://[2606:4700:4700::1111]/", False),  # pii-scan: allow (a public resolver's address)
    ("http://api.example.org/", False),  # declared for https only, so it counts as an open host
    ("https://a.b.cdn.example.net/x", False),
])
def test_control_urls_that_pass(url, own):
    assert urls.check(OPEN, url, FEED, []) is own


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://radio.example.com/", "gopher://radio.example.com/", "data:text/plain,x", "//x.org/",
    "", "https://", "https:///x", "radio.example.com", None, 5, "https://a b.org/", "https://a.org/\n",
    "https://radio.example.com:25/", "http://radio.example.com:6667/", "https://radio.example.com:0/",
    "https://a.org\\@b.org/", "https://radio.example.com:99999/",
    "https://user:pass@radio.example.com/",  # pii-scan: allow (not an email address)
    "https://radio.example.com:x/", "http://localhost/", "http://localhost:8740/", "http://icetune:8740/",
    "http://router.lan/", "http://nas.local/", "http://x.localhost/", "http://metadata.google.internal/",
    "http://nas.home.arpa/", "http://radio.example.com./", "http://127.1/", "http://2130706433/", "http://0/",
    "http://127.0.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://0x7f.0.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://0177.0.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://0.0.0.0/",  # pii-scan: allow (a special address that must be refused)
    "http://10.0.0.5/",  # pii-scan: allow (a special address that must be refused)
    "http://172.17.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://192.168.1.1/",  # pii-scan: allow (a special address that must be refused)
    "http://169.254.169.254/",  # pii-scan: allow (a special address that must be refused)
    "http://100.64.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://192.0.2.1/",  # pii-scan: allow (a special address that must be refused)
    "http://198.18.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://224.0.0.1/",  # pii-scan: allow (a special address that must be refused)
    "http://255.255.255.255/",  # pii-scan: allow (a special address that must be refused)
    "http://[::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[::]/",  # pii-scan: allow (a special address that must be refused)
    "http://[fe80::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[fd00::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[ff02::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[::ffff:127.0.0.1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[::ffff:10.0.0.5]/",  # pii-scan: allow (a special address that must be refused)
    "http://[::127.0.0.1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[64:ff9b::a00:5]/",  # pii-scan: allow (a special address that must be refused)
    "http://[64:ff9b:1::a00:5]/",  # pii-scan: allow (a special address that must be refused)
    "http://[2002:a00:5::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[2001::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://192.0.0.9/",  # pii-scan: allow (a special address that must be refused)
    "http://192.88.99.1/",  # pii-scan: allow (a special address that must be refused)
    "http://168.63.129.16/",  # pii-scan: allow (a special address that must be refused)
    "http://[fec0::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[4000::1]/",  # pii-scan: allow (a special address that must be refused)
    "http://[2606:4700:4700::1111%25eth0]/",  # pii-scan: allow (a special address that must be refused)
    "http://[2606:4700:4700::1111%eth0]/",  # pii-scan: allow (a special address that must be refused)
    "http://[fe80::1%25eth0]/",  # pii-scan: allow (a special address that must be refused)
])
def test_refused_urls(url):
    with pytest.raises(urls.UrlError):
        urls.check(OPEN, url, FEED, [])


def test_ipv6_forms_of_public_addresses_are_judged_by_the_address_inside():
    for text in ("::ffff:8.8.8.8",  # pii-scan: allow (a public resolver's address)
                 "64:ff9b::808:808",  # pii-scan: allow (the same, carried in IPv6)
                 "2002:808:808::1"):  # pii-scan: allow (the same, carried in IPv6)
        assert urls.public(ipaddress.ip_address(text))


def test_without_open_hosts_only_declared_ones_pass():
    assert urls.check(CLOSED, "https://api.example.org/", {}, [])
    for url in ("https://radio.example.com/", "http://api.example.org/", "https://api.example.org:8443/"):
        with pytest.raises(urls.UrlError, match="manifest declares"):
            urls.check(CLOSED, url, {}, [])


def test_secrets_in_urls():
    secret = "s3cret/token+1"
    forms = [secret, "s3cret%2Ftoken%2B1", "S3CRET/TOKEN+1", "czNjcmV0L3Rva2VuKzE=", secret.encode().hex()]
    for form in forms:
        with pytest.raises(urls.UrlError, match="secrets"):
            urls.check(OPEN, f"https://radio.example.com/?k={form}", FEED, [secret])
        assert urls.check(OPEN, f"https://api.example.org/?k={form}", FEED, [secret])  # its own host may have it


def checker(m=OPEN):
    return results.Checker(m, FEED, [])


def test_headers_go_to_the_connector_s_own_hosts_only():
    def headers(url, sent):
        return checker().location({"type": "url", "url": url, "headers": sent}).headers

    assert headers("https://api.example.org/", {"X-Key": "k"}) == {"X-Key": "k"}
    assert headers("https://radio.example.com/", {"X-Key": "k"}) == {}
    for bad in ({"Host": "x"}, {"Range": "x"}, {"X-Forwarded-For": "x"}, {"Forwarded": "x"},
                {"Transfer-Encoding": "x"},
                {"X-HTTP-Method-Override": "x"}, {"Accept-Encoding": "x"}, {"User-Agent": "x"}, {"Expect": "x"},
                {"Unheard-Of": "x"}, {"X-Key": "a", "x-key": "b"}, {f"X-{n}": "x" * 1000 for n in range(9)},
                {"A b": "x"}, {"A": "x\r\nB: y"}, {"A": 1}, ["A"]):
        with pytest.raises(results.ResultError):
            headers("https://api.example.org/", bad)


GOOD = {"key": "k", "kind": "track", "title": "T", "duration": 1.5, "playable": True}


def test_only_the_x_headers_that_the_manifest_names():
    def headers(m, **given):
        return results.Checker(m, {}, []).location({
            "type": "url", "url": "https://api.example.org/", "headers": {
                k.replace("_", "-"): v for k, v in given.items()}}).headers

    named = manifest(headers=["X-Api-Key", "X-App-Version"])
    assert headers(named, x_api_key="k", X_App_Version="1", Accept="*/*")
    for m, name in ((named, "X-Other"), (manifest(), "X-Api-Key"), (named, "X-Originating-IP"), (named, "X-ClientIP")):
        with pytest.raises(results.ResultError, match="isn't allowed"):
            headers(m, **{name: "k"})


def test_control_headers_that_sources_ask_for():
    names = ["X-Api-Key", "X-Auth-Token", "X-Client-Id", "X-App-Version", "X-Requested-With", "X-User-Agent",
             "X-Concert-Id", "X-Tip"]
    assert manifest(headers=names).headers == {name.lower() for name in names}


@pytest.mark.parametrize("name", [
    "X-Forwarded-For", "X-Forward-For", "X-Originating-IP", "X-ClientIP", "X-Client-IP", "X-Override-URL", "X-Real-IP",
    "X-Envoy-Original-Path", "X-Middleware-Subrequest", "X-Original-URL", "X-HTTP-Method-Override",
    "X-IP", "X-URL", "X-User", "X-User-Id", "X-Port", "X-SSL-Client-Verify", "X-Client-Cert", "X-Auth-Request-Email",
    "Host", "X-", "X_A"])
def test_headers_that_no_manifest_may_name(name):
    with pytest.raises(manifests.ManifestError, match="headers"):
        manifest(headers=[name])


def test_control_a_good_item_passes():
    item = checker().item({**GOOD, "unknown": 1, "downloadable": True, "browsable": True})
    assert (item.title, item.duration, item.playable) == ("T", 1.5, True)
    assert not item.downloadable and not item.browsable  # the manifest doesn't claim these


@pytest.mark.parametrize("change", [
    {"key": ""}, {"key": "a\nb"}, {"key": "x" * 1001}, {"key": 1}, {"kind": "album"}, {"kind": None}, {"title": ""},
    {"title": "\n"}, {"title": 5}, {"duration": -1}, {"duration": True}, {"duration": "1"}, {"duration": 10**400},
    {"duration": float("nan")}, {"duration": float("inf")}, {"playable": "yes"}, {"format": "mp3"},
    {"format": {"codec": "mp3", "bitrate": 1.5}},
])
def test_refused_items(change):
    with pytest.raises(results.ResultError):
        checker().item(GOOD | change)


@pytest.mark.parametrize("art", [
    {"type": "held"}, {"type": "url", "url": "file:///x"}, {"type": "file", "path": "../x"},
    {"type": "file", "path": "/etc/passwd"}, 5,
])
def test_refused_artwork_is_left_out(art):
    item = checker().item({**GOOD, "art": art})
    assert item.art is None and item.title == "T"
    assert checker().item({**GOOD, "art": {"type": "file", "path": "a.png"}}).art  # control


@pytest.mark.parametrize("name, bad", [
    ("artists", "A"), ("artists", ["A"]), ("artists", [{"name": 1}]), ("artists", [{"name": "A"}] * 101),
    ("album", 5), ("track_number", -1), ("track_number", "3"), ("track_number", 1.5), ("year", 20260), ("isrcs", "Z"),
    ("isrcs", [1]), ("mbid", [1]), ("mbid", {"recording": 5}),
])
def test_a_tag_that_does_not_fit_costs_only_itself(name, bad):
    said = []
    check = results.Checker(OPEN, FEED, [], said.append)
    item = check.item({**GOOD, "album": "Al", "disc_number": 2} | {name: bad})
    assert not getattr(item, name) and item.title == "T" and item.disc_number == 2 and len(said) == 1
    with pytest.raises(results.ResultError):
        check.metadata({name: bad})


def test_identifiers_are_tidied_or_dropped():
    uuid = "00000000-0000-4000-8000-00000000000a"
    item = checker().item({**GOOD, "isrcs": ["zz-z99-26-01001", "ZZZ992601001", "ZZZ99", ""], "mbid": {
        "recording": uuid.upper(), "release": "x", "unheard_of": uuid}, "artists": [
            {"name": "A\nB", "mbid": 5}, {"name": " "}, {"name": "C", "mbid": uuid}]})
    assert item.isrcs == ["ZZZ992601001"] and item.mbid == {"recording": uuid}
    assert [(a.name, a.mbid) for a in item.artists] == [("A B", None), ("C", uuid)]


def test_a_held_stream_needs_the_capability():
    answer = {"source": {"type": "held"}, "format": {"codec": "mp3"}}
    with pytest.raises(results.ResultError, match="live"):
        checker().stream(answer)
    assert checker(manifest(capabilities=["resolve", "live"])).stream(answer)


def test_files_stay_in_the_folder(tmp_path):
    root = tmp_path / "own"
    (root / "a").mkdir(parents=True)
    (tmp_path / "secret").write_text("no")
    (root / "a/f").write_text("yes")
    (root / "link").symlink_to("../secret")
    (root / "up").symlink_to("..")
    os.mkfifo(root / "pipe")
    (root / "big").write_bytes(b"x" * (MAX_READ + 1))
    folder = Folder(root)
    assert folder.read("a/f") == folder.read("./a//f") == b"yes"
    assert folder.names("") == ["a/", "big", "link", "pipe", "up"] and folder.names("a") == ["f"]
    for path in ("../secret", "a/../../secret", "/etc/passwd", "link", "up/secret", "up/own/a/f", "pipe", "a", "",
                 "none", "big", "a\0", "\ud800", 5, None, "x" * 2000):
        with pytest.raises(FileError):
            folder.read(path)
    for path in ("..", "up", "a/f", "none"):
        with pytest.raises(FileError):
            folder.names(path)


def test_settings():
    m = manifest(settings=[
        {"key": "n", "type": "integer", "label": "N", "minimum": 1, "maximum": 5, "default": 2},
        {"key": "s", "type": "secret", "label": "S", "required": True}, {"key": "b", "type": "boolean", "label": "B"},
        {"key": "c", "type": "choice", "label": "C", "choices": [{"value": "x", "label": "X"}]},
        {"key": "u", "type": "url", "label": "U"}, {"key": "p", "type": "path", "label": "P"}])
    assert settings.resolve(m, {"s": "secret"}) == {"n": 2, "s": "secret"}
    full = {"n": 5, "s": "secret", "b": False, "c": "x", "u": "https://a.example.org/", "p": "a/b"}
    assert settings.resolve(m, full) == full and settings.secrets(m, full) == ["secret"]
    for bad in ({}, {"s": ""}, {"n": 6}, {"n": True}, {"n": "2"}, {"b": 1}, {"c": "y"}, {"u": "file:///x"}, {"u": "x"},
                {"u": "http://["}, {"u": "http://a.example.org:99999/"},
                {"u": "http://a.example.org:0/"}, {"p": "/a"}, {"p": "a/../.."}, {"s": "a\nb"}, {"z": 1}):
        with pytest.raises(settings.SettingsError) as caught:
            settings.resolve(m, ({"s": "secret"} if bad and "s" not in bad else {}) | bad)
        assert "secret" not in str(caught.value)


@pytest.mark.parametrize("url, shown, certain, possible", [
    ("https://a.example.org/list.m3u", None, (), ()),
    ("https://a.example.org:8443/top-100-jazz/2026/", None, (), ()),
    ("https://[2001:db8::1]:81/a", None, (), ()),
    ("https://me:p%40ss@a.example.org/", "https://…@a.example.org/",  # pii-scan: allow
     ("p@ss", "p%40ss", "me:p@ss", "me:p%40ss"), ()),
    ("https://t0ken@a.example.org/", "https://…@a.example.org/", ("t0ken",), ()),  # pii-scan: allow
    ("https://me:@a.example.org/", "https://…@a.example.org/", ("me",), ()),
    ("https://a.example.org/?api_key=x+y&a=1&b=&c", "https://a.example.org/?api_key=…&a=…&b=&…", (), ("x y", "x+y")),
    ("https://a.example.org/?api_key=x7+Kp29QmL4", "https://a.example.org/?api_key=…", (),
     ("x7 Kp29QmL4", "x7+Kp29QmL4")),
    ("https://a.example.org/?key=1&token=ab&password=123", "https://a.example.org/?key=…&token=…&password=…", (),
     ("123",)),
    ("https://a.example.org/?sort_key=artist&token=abc", "https://a.example.org/?sort_key=…&token=…", (),
     ("artist", "abc")),
    ("https://me:caf%E9-pass@a.example.org/", "https://…@a.example.org/",  # pii-scan: allow (no email address)
     ("caf\ufffd-pass", "caf%E9-pass", "me:caf\ufffd-pass", "me:caf%E9-pass"), ()),
    ("https://a.example.org/classic-rock/list1.m3u8", None, (), ()),
    ("https://a.example.org/?keyword=classical", "https://a.example.org/?keyword=…", (), ("classical",)),
    ("https://a.example.org/f/8fK2mQ9xLw3d.xml#frag-ment", "https://a.example.org/f/…#…", (),
     ("8fK2mQ9xLw3d.xml", "frag-ment")),
    ("https://a.example.org/00000000-0000-4000-8000-000000000000/a", "https://a.example.org/…/a", (),
     ("00000000-0000-4000-8000-000000000000",)),
])
def test_what_is_secret_in_an_address(url, shown, certain, possible):
    found = settings.address(url)
    assert (found.shown, found.certain, found.possible) == (shown or url, certain, possible)
    m = manifest(settings=[{"key": "u", "type": "url", "label": "U"}])
    assert settings.hidden(m, {"u": url}) == ({"u": shown} if shown else {})
    assert settings.secrets(m, {"u": url}) == list(certain)
    assert settings.secrets(m, {"u": url}, possible=True) == [*certain, *possible]


@pytest.mark.parametrize("key", ["x7Kp2-9QmL4-w8Zt1", "ab12cd34", "1234567890", "QmLxTzWqRb"])
def test_keys_in_a_path_are_hidden(key):
    found = settings.address(f"https://a.example.org/f/{key}/list.m3u")
    assert (found.shown, found.certain, found.possible) == ("https://a.example.org/f/…/list.m3u", (), (key,))


def test_an_encoded_password_stays_out_of_logs():
    m = manifest(settings=[{"key": "u", "type": "url", "label": "U"}])
    redact = urls.Redactor(settings.secrets(m, {"u": "https://a.example.org/?password=sun+flower%E9"}, possible=True))
    for written in ("sun+flower%E9", "sun%2Bflower%25E9", "sun flower\ufffd"):
        assert redact(f"no {written}!") == "no [secret]!"


@pytest.mark.parametrize("entered, returned, fine", [
    ("https://a.example.org/?sort_key=artist", "http://cdn.example.com/artist/1.mp3", True),
    ("https://a.example.org/?token=x7Kp29QmL4w8", "https://cdn.example.com/1.mp3?token=x7Kp29QmL4w8", True),
    ("https://a.example.org/?token=x7Kp29QmL4w8", "http://cdn.example.com/1.mp3?token=x7Kp29QmL4w8", False),
    ("https://a.example.org/?token=x7Kp29QmL4w8", "http://a.example.org/1.mp3?token=x7Kp29QmL4w8", False),
    ("http://a.example.org/?token=x7Kp29QmL4w8", "http://cdn.example.com/1.mp3?token=x7Kp29QmL4w8", True),
    ("https://me:x7Kp29QmL4w8@a.example.org/", "https://cdn.example.com/x7Kp29QmL4w8", False),  # pii-scan: allow
])
def test_a_source_s_own_token_in_the_addresses_it_names(entered, returned, fine):
    """The source gave it out itself, so its entries may carry it, but not from https to http."""
    m = manifest(settings=[{"key": "u", "type": "url", "label": "U"}],
                 open_hosts={"from": ["content", "setting:u"], "schemes": ["http", "https"], "purpose": "P"})
    it = supervisor.Instance(supervisor.Supervisor("none"), "one", m, {"u": entered}, None)
    source = {"type": "url", "url": returned}
    for check in (lambda: it.checker.location(source), lambda: it.line._check(returned, True)):
        if fine:
            check()
        else:
            with pytest.raises((results.ResultError, gateway.GatewayError)) as caught:
                check()
            assert "secrets" in getattr(caught.value, "reason", str(caught.value))


def test_a_default_address_is_no_secret():
    m = manifest(settings=[{"key": "u", "type": "url", "label": "U", "default": "https://a.example.org/?key=public"}])
    assert settings.hidden(m, {"u": "https://a.example.org/?key=public"}) == {}
    assert settings.hidden(m, {"u": "https://a.example.org/?key=mine"})  # control


def test_which_changes_could_send_a_secret_elsewhere():
    fields = [{"key": "u", "type": "url", "label": "U", "default": "https://a.example.org/"},
              {"key": "t", "type": "string", "label": "T"}, {"key": "n", "type": "integer", "label": "N"}]
    fixed = manifest(settings=fields, hosts=[{"host": "api.example.org", "purpose": "P"}])
    domain = manifest(settings=fields, hosts=[{"host": "*.example.org", "purpose": "P"}])
    for before, after, where in (
        ({}, {"u": "https://a.example.org/"}, ()), ({"u": "https://b.example.org/"}, {}, (fixed, domain)),
        ({}, {"t": "x"}, (domain,)), ({"t": "x"}, {}, ()), ({}, {"n": 1}, (domain,)),
    ):
        for m in (fixed, domain):
            assert bool(settings.moved(m, before, after)) == (m in where), (before, after)


def test_whole_numbers_have_limits_without_the_manifest_naming_any():
    m = manifest(settings=[{"key": "n", "type": "integer", "label": "N"}])
    assert settings.resolve(m, {"n": 10**12}) and settings.resolve(m, {"n": -10**12})
    for value in (10**12 + 1, -10**12 - 1):
        with pytest.raises(settings.SettingsError):
            settings.resolve(m, {"n": value})
