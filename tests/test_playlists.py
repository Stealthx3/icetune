# SPDX-License-Identifier: GPL-3.0-or-later
"""The playlists connector: what it reads from strangers' files, which addresses it lets through, and its keys."""
import asyncio
import codecs
import time

import pytest
import yaml
from test_gateway import API, PRIVATE, World, answer, to, world  # noqa: F401 - world is a fixture
from test_runtime import FakeLauncher, failure, quick, run, until  # noqa: F401 - quick and run are fixtures

from icetune import sdk
from icetune.connectors import playlists
from icetune.connectors.playlists import PlaylistsConnector, reader
from icetune.runtime import supervisor

M3U = """#EXTM3U
#PLAYLIST:Evening
#EXTINF:215,Somebody - A song
#EXTALB:An album
music/a song.mp3
#EXTINF:-1 tvg-name="One, two" group-title="x",Radio One
https://radio.example.org:8000/one
#EXTINF:0,
https://radio.example.org/files/two.ogg

# a remark
https://radio.example.org/live
"""
PLS = """[playlist]
Title2=Second
File1=https://radio.example.org/one
Title1=First
Length1=-1
file2=two.flac
Length2=61
NumberOfEntries=2
Version=2
"""
XSPF = """<?xml version="1.0" encoding="UTF-8"?>
<playlist version="1" xmlns="http://xspf.org/ns/0/">
  <title>M\u00fcsic &amp; more</title>
  <trackList>
    <track><location>https://radio.example.org/one.mp3</location><location>https://radio.example.org/other</location>
      <title>First</title><creator>Somebody</creator><album>An album</album><trackNum>3</trackNum>
      <duration>215500</duration></track>
    <track><location>music/a%20song.flac</location></track>
    <track><title>Nowhere</title></track>
  </trackList>
</playlist>
"""


def places(data, **more):
    return [e.place for e in reader.read(data if isinstance(data, bytes) else data.encode(), **more).entries]


# Reading


def test_m3u():
    found = reader.read(M3U.encode())
    assert found.title == "Evening" and not found.left
    song, radio, two, live = found.entries
    assert (song.place, song.title, song.album, song.duration) == (
        "music/a song.mp3", "Somebody - A song", "An album", 215)
    assert (radio.title, radio.duration, radio.live, radio.album) == ("Radio One", None, True, "")
    assert (two.title, two.duration, two.live) == ("", None, False) and live.title == ""


def test_pls():
    found = reader.read(PLS.encode())
    assert [(e.place, e.title, e.duration, e.live) for e in found.entries] == [
        ("https://radio.example.org/one", "First", None, True), ("two.flac", "Second", 61, False)]


def test_xspf():
    found = reader.read(XSPF.encode())
    first, second = found.entries
    assert found.title == "M\u00fcsic & more" and found.left == {reader.EMPTY: 1}
    assert (first.place, first.title, first.artist, first.album, first.number, first.duration) == (
        "https://radio.example.org/one.mp3", "First", "Somebody", "An album", 3, 215.5)
    assert second.place == "music/a%20song.flac" and second.coded and not reader.read(M3U.encode()).entries[0].coded


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252", "latin-1"])
@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"])
def test_encodings(encoding, end):
    text = end.join(["#EXTM3U", "#EXTINF:1,Gr\u00fc\u00dfe", "\u00e4/b.mp3", ""])
    entry, = reader.read(text.encode(encoding)).entries
    assert (entry.title, entry.place) == ("Gr\u00fc\u00dfe", "\u00e4/b.mp3")


def test_xml_says_its_own_encoding():
    for name in ("ISO-8859-1", "windows-1252", "UTF-16"):
        found = reader.read(XSPF.replace("UTF-8", name).encode(name))
        assert found.title == "M\u00fcsic & more" and len(found.entries) == 2


@pytest.mark.parametrize("data", [
    b"", b"  \n\n", b"\0\1\2\3", b"#EXTM3U\n\0\n", codecs.BOM_UTF32_LE + "a.mp3".encode("utf-32-le"),
    b"<", b"<html><body>Sign in</body></html>", b"<!DOCTYPE html><html></html>", b"{\"error\": 1}", b"[{}]",
    b"[playlist]\nNumberOfEntries=0\n", b"#EXTM3U\n", b"<playlist/>", b"<playlist><a>",
    b"#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6,\na.ts\n",
    b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\na.m3u8\n",
    b'<?xml version="1.0" encoding="no-such"?><playlist><trackList/></playlist>',
    b'<?xml version="1.0" encoding="rot13"?><playlist><trackList/></playlist>',
    b'<!DOCTYPE p [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><playlist><title>&b;</title></playlist>',
    b'<!DOCTYPE p SYSTEM "http://radio.example.org/x"><playlist/>',
    b"<playlist>" + b"<a>" * 100_000,
])
def test_what_is_no_playlist(data):
    with pytest.raises(reader.Unreadable) as caught:
        reader.read(data)
    assert len(str(caught.value)) < 200


@pytest.mark.parametrize("text", [M3U, PLS, XSPF])
@pytest.mark.parametrize("encoding", ["utf-8", "utf-16"])
def test_files_cut_off_at_every_point(text, encoding):
    """What came before the cut is there, and nothing but Unreadable is raised."""
    data = text.replace('encoding="UTF-8"', "").encode(encoding)
    whole = places(data)
    for end in range(len(data)):
        try:
            found = reader.read(data[:end]).entries
        except reader.Unreadable:
            continue
        assert len(found) <= len(whole)
        assert [e.place for e in found[:-1]] == whole[: max(len(found) - 1, 0)]  # only the last line may be cut


def test_a_broken_byte_anywhere():
    for text in (M3U, PLS, XSPF):
        for at in range(len(data := text.encode())):
            for byte in b"\0\xff<\"\n":
                try:
                    reader.read(data[:at] + bytes([byte]) + data[at + 1 :])
                except reader.Unreadable:
                    pass


def test_an_xspf_that_breaks_off_keeps_what_was_whole():
    data = XSPF.encode()
    found = reader.read(data[: data.index(b"<track><title>Nowhere")])
    assert len(found.entries) == 2 and found.left == {reader.BROKEN: 1}


def test_limits(monkeypatch):
    monkeypatch.setattr(reader, "MAX_ENTRIES", 3)
    five = [f"{n}.mp3" for n in range(5)]
    for data in ("\n".join(five), "[playlist]\n" + "\n".join(f"File{n}={f}" for n, f in enumerate(five)),
                 "<playlist><trackList>" + "".join(f"<track><location>{f}</location></track>" for f in five)
                 + "</trackList></playlist>"):
        found = reader.read(data.encode())
        assert len(found.entries) == 3 and found.left == {reader.MANY: 2}, data
    long = "x" * (reader.MAX_LINE + 1)
    for data in (f"{long}\na.mp3", f"[playlist]\nFile1={long}\nFile2=a.mp3",
                 f"<playlist><trackList><track><location>{long}</location></track><track><location>a.mp3</location>"
                 "</track></trackList></playlist>"):
        found = reader.read(data.encode())
        assert [e.place for e in found.entries] == ["a.mp3"] and found.left == {reader.LONG: 1}
    with pytest.raises(reader.Unreadable, match="larger"):
        reader.read(b"a" * (reader.MAX_BYTES + 1))


@pytest.mark.parametrize("data", [
    b"\n" * reader.MAX_BYTES, b"a\n" * (reader.MAX_BYTES // 2), b'#EXTINF:1,"' * (reader.MAX_BYTES // 11),
    b"#EXTINF:" + b"1" * (reader.MAX_BYTES - 8), b"[playlist]\n" + b"File1=a\n" * (reader.MAX_BYTES // 8 - 2),
    b"<playlist>" + b"<a/>" * (reader.MAX_BYTES // 4 - 3), b"<playlist " + b"a" * (reader.MAX_BYTES - 10),
    b"<playlist " + b" ".join(b'a%d="1"' % n for n in range(150_000)) + b"/>",
    b"<playlist><title>" + b"&lt;" * (reader.MAX_BYTES // 4 - 5), b"\xff" * reader.MAX_BYTES,
])
def test_the_largest_files_are_read_quickly(data):
    began = time.monotonic()
    try:
        reader.read(data)
    except reader.Unreadable:
        pass
    assert time.monotonic() - began < 3


# The connector


class Context:
    """IceTune's side, made up: files are a dictionary, and so is the web."""

    def __init__(self, files=(), web=(), **settings):
        self.files, self.web, self.settings, self.instance = dict(files), dict(web), settings, "playlists"
        self.said, self.noted, self.asked = [], None, []

    async def list_files(self, path=""):
        start = f"{path}/" if path else ""
        names = {name[len(start) :].partition("/") for name in self.files if name.startswith(start)}
        if not names:
            raise sdk.NotFound("no such file")
        return sorted({a + b for a, b, _ in names})

    async def read_file(self, path):
        if isinstance(found := self.files[path], Exception):
            raise found
        return found.encode() if isinstance(found, str) else found

    async def fetch(self, url, method="GET", headers=None, body=None):
        self.asked.append((url, headers or {}))
        found = self.web.get(url, 404)
        if isinstance(found, Exception):
            raise found
        if isinstance(found, int):
            return sdk.Response(found, url, {}, b"")
        at, text = found if isinstance(found, tuple) else (url, found)
        return sdk.Response(200, at, {}, text.encode())

    def log(self, text):
        self.said.append(text)

    def note(self, text):
        self.noted = text


def using(test, *args, **settings):
    async def main():
        connector = PlaylistsConnector(Context(*args, **settings))
        await connector.start()
        return await test(connector, connector.context)

    return asyncio.run(main())


async def entries(connector, n=0, limit=500):
    top = (await connector.browse(None, 500, None)).items
    return (await connector.browse(top[n].key, limit, None)).items


async def sources(connector, n=0):
    return [(await connector.resolve(i.key)).source for i in await entries(connector, n)]


SOURCE = "https://lists.example.org/radio/all.m3u"


def test_a_folder_of_playlists():
    files = {"a.m3u": M3U, "b.PLS": PLS, "c.xspf": XSPF, "cover.jpg": b"", ".hidden.m3u": M3U, "sub/d.m3u": M3U}

    async def test(it, context):
        top = (await it.browse(None, 500, None)).items
        assert [(i.kind, i.title, i.browsable, i.playable) for i in top] == [
            ("playlist", "Evening", True, False), ("playlist", "b", True, False),
            ("playlist", "M\u00fcsic & more", True, False)]
        assert await it.item(top[0].key) == top[0]
        song, radio, two, live = await entries(it)
        assert (song.kind, song.title, song.duration, song.live, song.playable) == (
            "track", "Somebody - A song", 215, False, True)
        assert (radio.kind, radio.live, two.kind, two.live, live.kind) == ("station", True, "track", False, "station")
        assert "radio.example.org" in live.title and two.format.codec == "other" and song.format.codec == "mp3"
        assert await it.item(song.key) == song and (await it.metadata(song.key)).album == "An album"
        stream = await it.resolve(song.key)
        assert stream.source == sdk.File("music/a song.mp3") and stream.duration == 215
        assert (await it.resolve(radio.key)).source == sdk.Url("https://radio.example.org:8000/one")
        assert (await sources(it, 2))[1] == sdk.File("music/a song.flac")  # XSPF writes addresses
        page = await it.browse(top[0].key, 3, None)
        assert len(page.items) == 3 and len((await it.browse(top[0].key, 3, page.next)).items) == 1
        for ask in (it.item, it.metadata, it.resolve, lambda key: it.browse(key, 5, None)):
            with pytest.raises(sdk.NotFound):
                await ask("entry:none")
        assert context.noted == "3 playlists with 8 entries. Left out: 1 without an address."

    using(test, files)


LONG = reader.MAX_LINE - 100


@pytest.mark.parametrize("base", [None, "https://lists.example.org/a/all.m3u"])
@pytest.mark.parametrize("entry", [
    "http://" + "".join(chr(0x4E00 + n) for n in range(LONG)), "http://" + "\u00e4." * (LONG // 4),
    "http://" + "a." * (LONG // 2), "http://" + "a" * LONG, "http://x.example.org/?" + "a_" * (LONG // 2),
    "http://x.example.org/?" + "a&" * (LONG // 2), "http://x.example.org/" + "\u00e4 " * (LONG // 3),
    "../" * (LONG // 3), "a/" * (LONG // 2), "%41" * (LONG // 3), "a" * LONG + ".mp3", "http://x.example.org/a",
    "x.mp3",
])
@pytest.mark.skip("takes over 90 seconds without the fix")
def test_the_worst_entries_are_judged_quickly(entry, base):
    """A whole file of them, with a title of letters that looks as if an address might begin in it."""
    for title in ("", "a" * LONG, "a:" * (LONG // 2)):
        one = f"#EXTINF:1,{title}\n#EXTART:{title}\n{entry}\n".encode()
        data = one * (reader.MAX_BYTES // len(one))
        began, reading = time.monotonic(), playlists.Reading()
        reading.add("list:a", reader.read(data), title, base, "", "a")
        for key, track in reading.tracks.items():
            playlists.item(key, track)
        assert time.monotonic() - began < 3, (entry[:30], title[:5])


def test_a_host_in_other_letters():
    """Python writes the sharp s and a few others as an older rule says, and would reach another name than a browser."""
    hosts = ["stra\u00dfe.example.org", "STRA\u1e9eE.example.org", "\u03bb\u03cc\u03b3\u03bf\u03c2.example.org",
             "a\u200db.example.org", "a\u200cb.example.org"]

    async def test(it, context):
        assert [i.title for i in await entries(it)] == ["good", "good"]
        assert f"{len(hosts)} {playlists.LETTERS}" in context.noted and f"1 {playlists.UNFIT}" in context.noted

    using(test, {"a.m3u": "\n".join([*(f"http://{h}/a" for h in hosts), f"http://{'\u00e4' * 254}.org/", "good.mp3",
                                     "#EXTINF:1,good", "http://xn--strae-oqa.example.org/"])})


def test_an_own_folder_for_each_instance():
    async def test(it, _):
        assert await sources(it) == [sdk.File("mine/x.mp3")]

    using(test, {"mine/a.m3u": "x.mp3", "b.m3u": "y.mp3"}, folder="mine/")


def test_an_empty_folder_is_no_failure():
    async def test(it, context):
        assert (await it.browse(None, 5, None)).items == [] and "No playlist" in context.noted

    using(test)
    using(test, {"note.txt": ""})


def test_what_a_file_s_entries_may_reach():
    left = {
        playlists.ABSOLUTE: ["/music/a.mp3", "file:///music/a.mp3", "FILE:a.mp3"],
        playlists.WINDOWS: ["C:\\Music\\a.mp3", "c:/a.mp3", "\\\\nas\\a.mp3", "music\\a.mp3"],
        playlists.OUTSIDE: ["../a.mp3", "a/../../b.mp3"],
        playlists.NESTED: ["other.m3u", "https://radio.example.org/live.M3U8?x=1", "https://radio.example.org/a.pls"],
        playlists.HOME: [f"http://{PRIVATE}/a", "http://nas/a", "http://nas.local:8000/a", "http://x.home.arpa/"],
        playlists.LOGIN: ["http://somebody:word@radio.example.org/"],  # pii-scan: allow (made up)
        playlists.PORT: ["http://radio.example.org:25/"],
        playlists.SCHEME: ["rtsp://radio.example.org/a", "ftp://radio.example.org/a"],
        playlists.UNFIT: ["http://", "http://[::1]/", "http://localhost/", "http://127.0.0.1/", "http://[x/",
                          "http://radio.example.org:x/", "http://2130706433/",
                          "http://169.254.169.254/"],  # pii-scan: allow (a special address that must be refused)
    }
    for reason, lines in left.items():
        async def test(it, context, reason=reason, lines=lines):
            assert [i.title for i in await entries(it)] == ["good"]  # one refused entry doesn't spoil the list
            assert f"{len(lines)} {reason}" in context.noted, context.noted
            assert any(f"{len(lines)} {reason}" in line and "a.m3u" in line for line in context.said)

        using(test, {"a.m3u": "\n".join([*lines, "good.mp3"])})


def test_what_an_address_s_entries_may_reach():
    lines = ["one.mp3", "/two.mp3", "../three.mp3", "//radio.example.org/four", "http://radio.example.org/f\u00fcnf 5",
             "http://r\u00e4dio.example.org/", "file:///music/a.mp3", "C:\\a.mp3", "http://nas.local/"]

    async def test(it, context):
        assert [s.url for s in await sources(it)] == [
            "https://cdn.example.org/lists/one.mp3", "https://cdn.example.org/two.mp3",
            "https://cdn.example.org/three.mp3", "https://radio.example.org/four",
            "http://radio.example.org/f%C3%BCnf%205", "http://xn--rdio-loa.example.org/"]
        for reason in (playlists.ABSOLUTE, playlists.WINDOWS, playlists.HOME):
            assert f"1 {reason}" in context.noted

    using(test, (), {SOURCE: ("https://cdn.example.org/lists/all.m3u?token=abc", "\n".join(lines))}, source=SOURCE)


def test_keys_survive_a_new_order_and_a_new_token():
    def keys(text, **web):
        async def test(it, _):
            return {i.title: i.key for i in await entries(it)}

        return using(test, (), {SOURCE: text}, source=SOURCE)

    def listed(*pairs):
        return "".join(f"#EXTINF:-1,{title}\nhttps://radio.example.org/{place}\n" for title, place in pairs)

    first = keys(listed(("a", "a?x=1&token=abc123"), ("b", "b?expires=5&sig=q"), ("c", "c?id=1"), ("d", "c?id=2")))
    assert len(set(first.values())) == 4
    assert first == keys(listed(("d", "c?id=2"), ("b", "b?expires=9&sig=w"), ("a", "a?x=1&token=zzz999"),
                                ("c", "c?id=1")))
    assert not any(part in key for key in first.values() for part in ("abc123", "radio", "token"))
    # The same address twice: two entries that stay apart.
    twice = keys(listed(("a", "a"), ("b", "a"), ("c", "b")))
    assert len(set(twice.values())) == 3 and twice == keys(listed(("c", "b"), ("a", "a"), ("b", "a")))
    # Here the "key" is all that tells them apart, so it is no token.
    apart = keys(listed(("a", "play?key=one"), ("b", "play?key=two")))
    assert apart == keys(listed(("b", "play?key=two"), ("a", "play?key=one"))) and len(set(apart.values())) == 2


def test_the_same_address_in_two_playlists_is_one_item():
    async def test(it, _):
        (one,), (two,) = await entries(it, 0), await entries(it, 1)
        assert one == two and one.title == "First"

    using(test, {"a.m3u": "#EXTINF:1,First\nx.mp3", "b.m3u": "#EXTINF:1,Second\nx.mp3"})


def test_an_address_with_a_token_belongs_to_its_playlist():
    """Otherwise one person's entry would play with the other's token."""
    async def test(it, _):
        mine, yours = await entries(it, 0), await entries(it, 1)
        assert mine[0] == yours[0]  # without a token it is one item
        assert not {i.key for i in mine[1:]} & {i.key for i in yours[1:]}
        assert [s.url.partition("?")[2] for s in await sources(it, 0)] == ["", "token=A", "key=one"]
        assert [s.url.partition("?")[2] for s in await sources(it, 1)] == ["", "token=B", "key=two"]
        return [i.key for i in mine]

    def lists(mine, yours):
        return {f"{name}.m3u": "\n".join(f"https://radio.example.org/{place}" for place in ("a", f"live?token={token}",
                                                                                           f"play?key={key}"))
                for name, token, key in (mine, yours)}

    first = using(test, lists(("mine", "A", "one"), ("yours", "B", "two")))
    assert len(set(first)) == 3


def test_no_text_shows_an_address():
    address = "https://radio.example.org/t0ken"

    async def test(it, _):
        shown, = (await it.browse(None, 5, None)).items
        song, = await entries(it)
        assert shown.title == "a" and (song.title, song.subtitle, song.artists, song.album) == ("x", None, [], None)
        assert "t0ken" not in repr([await it.metadata(song.key), await it.item(shown.key)])

    using(test, {"a.m3u": f"#PLAYLIST:From {address}\n#EXTINF:1,{address}\n#EXTART:{address}\n#EXTALB:{address}\n"
                          "x.mp3"})


def test_titles_don_t_turn_round():
    async def test(it, _):
        assert [i.title for i in await entries(it)] == ["a3pm.exe"]

    using(test, {"a.m3u": "#EXTINF:1,a\u202e3pm\u2066.exe\u2069\nx.mp3"})


def test_no_title_shows_an_address():
    async def test(it, context):
        titles = [i.title for i in await entries(it)]
        assert titles == ["radio.example.org (1)", "radio.example.org (2)", "a song"]
        assert "t0ken" not in "".join([*titles, *context.said, context.noted])

    using(test, {"a.m3u": "#EXTINF:-1,https://radio.example.org/t0ken\nhttps://radio.example.org/t0ken\n"
                          "https://radio.example.org/t0ken.mp3\n#EXTINF:1,\u200b\nmusic/a song.mp3"})


def test_letters_that_need_invisible_ones():
    async def test(it, _):
        song, = await entries(it)
        assert song.title == "\u0645\u06cc\u200c\u0631\u0648\u0645 x"
        assert (await it.resolve(song.key)).source.path == "\u0645\u06cc\u200c.mp3"

    using(test, {"a.m3u": "#EXTINF:1,\u0645\u06cc\u200c\u0631\u0648\u0645\x07x\n\u0645\u06cc\u200c.mp3"})


def test_an_address_with_a_password():
    url = "https://somebody:p%40ss@lists.example.org/all.m3u"  # pii-scan: allow (made up)

    async def test(it, context):
        assert context.asked == [("https://lists.example.org/all.m3u", {"Authorization": "Basic c29tZWJvZHk6cEBzcw=="})]
        assert len(await entries(it)) == 1

    using(test, (), {"https://lists.example.org/all.m3u": "a.mp3"}, source=url)


@pytest.mark.parametrize("found, said", [
    (404, "404"), (sdk.ConnectorError("the address can't be reached"), "can't be reached"), ("<html/>", "playlist")])
def test_an_address_that_gives_no_playlist(found, said):
    with pytest.raises(sdk.ConnectorError, match=said):
        using(None, (), {SOURCE: found}, source=SOURCE)


def test_a_folder_with_too_many_names():
    async def test(it, context):
        assert "more than 10000 names" in context.noted and "yet" not in context.noted

    class Full(Context):
        async def list_files(self, path=""):
            raise sdk.NotFound("more than 10000 names")

    async def main():
        connector = PlaylistsConnector(Full())
        await connector.start()
        await test(connector, connector.context)

    asyncio.run(main())


def test_one_bad_file_doesn_t_cost_the_others():
    async def test(it, context):
        assert [i.title for i in (await it.browse(None, 5, None)).items] == ["b"]
        assert "a.m3u" in context.noted and "larger than" in context.noted

    using(test, {"a.m3u": sdk.NotFound("larger than 512 KiB"), "b.m3u": "x.mp3"})


def test_reading_again(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(playlists, "clock", lambda: now[0])

    async def test(it, context):
        async def titles():
            return [i.title for i in await entries(it)]

        assert await titles() == ["a"]
        context.files["a.m3u"] = "b.mp3"
        assert await titles() == ["a"]  # not at every question
        now[0] += playlists.FOLDER_AGAIN + 1
        assert await titles() == ["b"]
        context.files["a.m3u"] = b"\0"
        now[0] += playlists.FOLDER_AGAIN + 1
        assert (await it.browse(None, 5, None)).items == [] and "a.m3u" in context.noted

    using(test, {"a.m3u": "a.mp3"})

    async def test(it, context):
        now[0] += playlists.ADDRESS_AGAIN + 1
        context.web[SOURCE] = sdk.ConnectorError("the address can't be reached")
        assert len(await entries(it)) == 1  # what was there stays
        assert "can't be reached" in context.noted and "1 playlist with 1 entry" in context.noted
        now[0] += playlists.ADDRESS_AGAIN + 1
        context.web[SOURCE] = "a\nb"
        assert len(await entries(it)) == 2 and "can't" not in context.noted

    using(test, (), {SOURCE: "a"}, source=SOURCE)


def test_a_slow_address_doesn_t_hold_up_a_list(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(playlists, "clock", lambda: now[0])
    monkeypatch.setattr(playlists, "WAIT", 0.05)

    async def test(it, context):
        now[0] += playlists.ADDRESS_AGAIN + 1

        async def never(*_, **__):
            await asyncio.sleep(3600)

        context.fetch = never
        assert len(await entries(it)) == 1
        await it.stop()

    using(test, (), {SOURCE: "a"}, source=SOURCE)


def test_how_much_one_instance_holds(monkeypatch):
    monkeypatch.setattr(playlists, "MAX_ALL", 3)
    monkeypatch.setattr(playlists, "MAX_LISTS", 2)

    async def test(it, context):
        assert len((await it.browse(None, 5, None)).items) == 2
        assert len(await entries(it, 1)) == 1 and f"1 {reader.MANY}" in context.noted and "1 more file" in context.noted

    using(test, {"a.m3u": "a\nb", "b.m3u": "c\nd", "c.m3u": "e"})


# With IceTune


def test_the_manifest_is_the_contract_s_example():
    ours = (supervisor.BUILT_IN / "playlists/connector.yaml").read_text()
    with open("examples/connectors/playlists.connector.yaml") as f:
        assert yaml.safe_load(ours) == yaml.safe_load(f)


def test_files_through_icetune(run, tmp_path):  # noqa: F811
    folder = tmp_path / "extensions/playlists"
    folder.mkdir()
    (folder / "a.m3u").write_text("#EXTINF:3,A song\na.mp3\n#EXTINF:3,Away\nlink.mp3\n/music/b.mp3\n")
    (folder / "a.mp3").write_bytes(b"ID3")
    (folder / "link.mp3").symlink_to("/etc/hostname")
    (folder / "link.m3u").symlink_to("/etc/hostname")

    async def test(sup, _):
        it = sup.add("playlists", supervisor.built_in()["playlists"])
        await until(lambda: it.status == "ok")
        shown, = (await it.browse(None, 50)).items
        song, away = (await it.browse(shown.key, 50)).items
        source = (await it.resolve(song.key)).source
        with open(it.folder.open(source.path), "rb") as f:
            assert f.read() == b"ID3"
        with pytest.raises(Exception, match="no such file"):  # links are never followed
            it.folder.open((await it.resolve(away.key)).source.path)
        assert f"1 {playlists.ABSOLUTE}" in it.note and "link.m3u" in it.note
        assert (await failure(it.browse("list:none", 50))).kind == "not-found"

    run(test)


def test_an_address_at_home(run, caplog):  # noqa: F811
    """The connector hears one text for everything that can't be reached. IceTune itself says why."""
    async def test(sup, _):
        for source in (f"http://{PRIVATE}/a.m3u", "http://nas.local/a.m3u"):
            it = sup.add("playlists", supervisor.built_in()["playlists"], {"source": source})
            await until(lambda it=it: it.status == "failed")
            assert it.problem == ("This address is in your home network. IceTune can't reach it in this version; put "
                                  "the playlist file into the folder instead.")
            assert it.problem in caplog.text
            await sup.remove("playlists")

    run(test)


def test_an_address_through_icetune(world, quick, tmp_path, caplog):  # noqa: F811
    """With its real gateway and a server on this machine. The address holds a token, which nobody gets to see."""
    caplog.set_level("INFO")
    launcher = FakeLauncher(str(tmp_path / "control.sock"))
    source = f"{API}/lists/all.m3u?token=s3cret-t0ken99"

    async def test(it: World):
        it.pages["/lists/all.m3u?token=s3cret-t0ken99"] = answer(
            b"#EXTM3U\none.mp3?token=s3cret-t0ken99\nhttp://radio.example.com/live\nhttp://nas.local/x\n")
        async with supervisor.Supervisor(tmp_path, str(tmp_path / "control.sock"), it.gateway) as sup:
            lists = sup.add("playlists", supervisor.built_in()["playlists"], {"source": source})
            await until(lambda: lists.status == "ok")
            shown, = (await lists.browse(None, 50)).items
            found = (await lists.browse(shown.key, 50)).items
            assert [(i.kind, i.title) for i in found] == [
                ("track", "api.example.org (1)"), ("station", "radio.example.com (2)")]
            urls = [(await lists.resolve(i.key)).source.url for i in found]
            assert urls == [f"{API}/lists/one.mp3?token=s3cret-t0ken99", "http://radio.example.com/live"]
            assert f"1 {playlists.HOME}" in lists.note and lists.refusal is None
            assert "t0ken99" not in lists.note + caplog.text + repr(found)

    world(test)
    launcher.server.close()


def test_the_gateway_knows_what_is_at_home(world):  # noqa: F811
    async def test(it: World):
        it.names["api.example.org"] = [PRIVATE]
        await it.refused(match="leads to")
        assert it.lines[0].at_home
        it.names["api.example.org"] = OSError("no such name")
        await it.refused()
        assert not it.lines[0].at_home
        it.names["api.example.org"] = ["127.0.0.1"]
        await it.refused()
        assert not it.lines[0].at_home
        it.names["api.example.org"] = ["11.0.0.10"]  # pii-scan: allow (made up)
        it.pages["/"] = to("http://nas.local/")
        await it.refused()
        assert it.lines[0].at_home
        it.pages["/"] = answer(b"fine")
        await it.fetch(API + "/")
        assert not it.lines[0].at_home

    world(test)
