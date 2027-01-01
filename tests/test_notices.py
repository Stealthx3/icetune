# SPDX-License-Identifier: GPL-3.0-or-later
"""What scripts/notices.py makes of parts that Debian says it compiled into a package. The image has none now, so its
own test can't show this."""
import hashlib
import importlib.util
import json
import types
from pathlib import Path

import pytest



def script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).parents[1] / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


notices, sources = script("notices"), script("sources")


@pytest.fixture
def listing(tmp_path, monkeypatch):
    """Run `debian` on one installed package with these two fields."""
    (tmp_path / "doc/tool").mkdir(parents=True)
    (tmp_path / "doc/tool/copyright").write_text("the tool's licence")
    (tmp_path / "common").mkdir()
    (tmp_path / "texts/debian").mkdir(parents=True)
    monkeypatch.setattr(notices, "DOC", tmp_path / "doc")
    monkeypatch.setattr(notices, "COMMON", tmp_path / "common")

    def run(built, static):
        line = "\t".join(("tool", "1-1+b2", "tool-source", "1-1", "installed", built, static)) + "\n"
        monkeypatch.setattr(notices.subprocess, "run", lambda *_, **__: types.SimpleNamespace(stdout=line))
        notice = notices.Notice()
        notices.debian(notice, tmp_path / "texts")
        notice.write(tmp_path, "1", "abc")
        return (tmp_path / "THIRD-PARTY-NOTICES.txt").read_text(), (tmp_path / "SOURCES.txt").read_text().splitlines()

    run.texts = tmp_path / "texts/debian"
    return run


def test_what_debian_compiled_in_is_listed_with_its_source(listing):
    (listing.texts / "rust-a-1.0-2.txt").write_text("the licence of a")
    (listing.texts / "b-1%3a3.txt").write_text("the licence of b")
    text, sources = listing("b (= 1:3)", "rust-a (= 1.0-2), b (= 1:3)")
    assert "COMPILED INTO TOOL" in text and "the licence of a" in text and "the licence of b" in text
    assert sources == ["debian b 1:3", "debian rust-a 1.0-2", "debian tool-source 1-1"]


@pytest.mark.parametrize("fields", [("", "rust-a (= 1.0-2)"), ("c (= 4)", ""), ("something else", "")])
def test_a_part_without_a_text_stops_the_build(listing, fields):
    with pytest.raises(SystemExit, match="no licence text for:\n  Compiled into tool"):
        listing(*fields)


def test_without_any_the_package_stands_alone(listing):
    assert listing("", "")[1] == ["debian tool-source 1-1"]


@pytest.mark.parametrize("licenses, licence, asks", [
    ([{"expression": "MIT OR Apache-2.0"}], "MIT OR Apache-2.0", False),
    ([{"license": {"id": "MPL-2.0"}}], "MPL-2.0", True),
    ([{"license": {"id": "MIT"}}, {"license": {"name": "GNU LGPL"}}], "MIT AND GNU LGPL", True),
    ([], "", True), (None, "", True)])
def test_a_crate_that_may_be_copyleft_gets_its_source_listed(tmp_path, monkeypatch, licenses, licence, asks):
    (tmp_path / "wheel.cyclonedx.json").write_text(json.dumps(
        {"components": [{"name": "a", "version": "1.0", "licenses": licenses}]}))
    dist = types.SimpleNamespace(name="wheel", version="2", metadata={"License": "MIT"}, locate_file=lambda _: tmp_path,
                                 files=[Path("wheel.cyclonedx.json")])
    monkeypatch.setattr(notices.importlib.metadata, "distributions", lambda: [dist])
    notice = notices.Notice()
    notices.python_packages(notice, tmp_path)
    assert notice.sources == ({"crates a 1.0"} if asks else set())
    assert ("Compiled into wheel", "a 1.0" + (f" ({licence})" if licence else "")) in notice.parts


def test_a_crates_source_is_checked(monkeypatch):
    data = b"the crate"
    answers = {
        "https://index.crates.io/so/me/some-crate": "\n".join(json.dumps(
            {"vers": v, "cksum": hashlib.sha256(d).hexdigest()}) for v, d in (("1.0", data), ("2.0", b"x"))).encode(),
        "https://static.crates.io/crates/Some-crate/Some-crate-1.0.crate": data,
        "https://static.crates.io/crates/Some-crate/Some-crate-2.0.crate": data}
    monkeypatch.setattr(sources, "get", answers.__getitem__)
    assert sources.crates("Some-crate", "1.0") == {"Some-crate-1.0.crate": data}
    for version, said in (("2.0", "not the file"), ("3.0", "doesn't have it")):
        with pytest.raises(SystemExit, match=said):
            sources.crates("Some-crate", version)
