#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Collects the source packages that go beside a release of the image: all of Debian's, whatever their licence, and
those of Python packages and Rust crates under a copyleft licence. Publishes nothing.

  sources.py FOLDER LIST...     LIST is an image's /usr/share/licenses/icetune/SOURCES.txt, one for each architecture

Every file is checked against the hash its archive gives, and Debian's also against the package's own .dsc file.
"""
import hashlib
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

DEBIAN = "https://snapshot.debian.org"


def get(url: str) -> bytes:
    for attempt in range(6):
        try:
            with urllib.request.urlopen(url, timeout=120) as answer:
                return answer.read()
        except (urllib.error.URLError, TimeoutError, ConnectionError) as err:
            if isinstance(err, urllib.error.HTTPError) and err.code == 404 or attempt == 5:
                sys.exit(f"{url}: {err}")
            time.sleep(5 * 2**attempt)  # the archive slows eager callers down
    raise AssertionError


def checked(url: str, kind: str, wanted: str) -> bytes:
    data = get(url)
    if hashlib.new(kind, data).hexdigest() != wanted:
        sys.exit(f"{url}: not the file its archive describes")
    return data


def debian(name: str, version: str) -> dict[str, bytes]:
    about = json.loads(get(f"{DEBIAN}/mr/package/{quote(name)}/{quote(version)}/srcfiles?fileinfo=1"))["fileinfo"]
    files = {places[0]["name"]: checked(f"{DEBIAN}/file/{sha1}", "sha1", sha1) for sha1, places in about.items()}
    descriptions = [data.decode() for file, data in files.items() if file.endswith(".dsc")]
    if len(descriptions) != 1:
        sys.exit(f"{name} {version}: {len(descriptions)} descriptions")
    section = re.search(r"^Checksums-Sha256:\n((?: .*\n)+)", descriptions[0], re.MULTILINE)[1]
    wanted = {file: sha256 for sha256, _, file in map(str.split, section.splitlines())}
    if missing := wanted.keys() - files.keys():
        sys.exit(f"{name} {version}: the archive doesn't have {', '.join(sorted(missing))}")
    for file, sha256 in wanted.items():
        if hashlib.sha256(files[file]).hexdigest() != sha256:
            sys.exit(f"{name} {version}: {file} isn't the file the package describes")
    return files


def pypi(name: str, version: str) -> dict[str, bytes]:
    about = json.loads(get(f"https://pypi.org/pypi/{quote(name)}/{quote(version)}/json"))["urls"]
    files = {f["filename"]: checked(f["url"], "sha256", f["digests"]["sha256"])
             for f in about if f["packagetype"] == "sdist"}
    return files or sys.exit(f"{name} {version}: no source package")


def crates(name: str, version: str) -> dict[str, bytes]:
    low = name.lower()
    folder = {1: "1", 2: "2", 3: f"3/{low[:1]}"}.get(len(low), f"{low[:2]}/{low[2:4]}")
    lines = map(json.loads, get(f"https://index.crates.io/{folder}/{quote(low)}").splitlines())
    sha256 = next((line["cksum"] for line in lines if line["vers"] == version), None)
    if not sha256:
        sys.exit(f"{name} {version}: crates.io doesn't have it")
    file = f"{name}-{version}.crate"
    return {file: checked(f"https://static.crates.io/crates/{quote(name)}/{quote(file)}", "sha256", sha256)}


def main():
    folder, lists = Path(sys.argv[1]), sys.argv[2:]
    wanted = sorted({line for path in lists for line in Path(path).read_text().splitlines()})
    if not wanted:
        sys.exit("nothing is listed")
    size = 0
    for line in wanted:
        archive, name, version = line.split(" ")
        for file, data in {"debian": debian, "pypi": pypi, "crates": crates}[archive](name, version).items():
            place = folder / archive / file
            place.parent.mkdir(parents=True, exist_ok=True)
            place.write_bytes(data)
            size += len(data)
        print(line, flush=True)
    print(f"{len(wanted)} source packages, {size // 2**20} MiB")


if __name__ == "__main__":
    main()
