#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Writes the image's third-party notice from what is really installed: every Debian package, Python, every Python
package and what is compiled into those. Runs inside the image while it is built (Dockerfile) and fails if anything has
no licence text.

  notices.py TEXTS FOLDER VERSION COMMIT

TEXTS is the repository's licenses folder. FOLDER gets THIRD-PARTY-NOTICES.txt and SOURCES.txt, the list that
scripts/sources.py collects the source packages for a release from.
"""
import importlib.metadata
import json
import platform
import re
import subprocess
import sys
from pathlib import Path

import icetune

DOC, COMMON = Path("/usr/share/doc"), Path("/usr/share/common-licenses")
COPYLEFT = re.compile("GPL|MPL|EPL|EUPL|CDDL|OSL|Mozilla|General Public", re.IGNORECASE)
INTRO = """\
THIRD-PARTY NOTICES FOR THE ICETUNE IMAGE

IceTune itself is free software under the GNU General Public License, version 3 or later. Its licence is in
/usr/share/licenses/icetune/LICENSE, its source at https://github.com/Stealthx3/icetune.

Version: {version}
Commit:  {commit}

The image also holds the software listed here, each part under its own licence. The list was made from the image's
content when it was built. The full texts follow the list. Where the source of each part is:

- Debian packages: https://snapshot.debian.org/package/SOURCE/VERSION/ with the source package and version listed
- Python: https://www.python.org/ftp/python/VERSION/
- Python packages: https://pypi.org/project/NAME/VERSION/#files. That includes publicsuffixlist, whose list of public
  suffixes is under the Mozilla Public License 2.0 and is used unchanged
- Rust crates: https://crates.io/crates/NAME/VERSION
"""


def copyleft(licence: str) -> bool:
    """Whether a licence asks for the source, or may: without a word about it, the source is collected, too."""
    return not licence.strip() or bool(COPYLEFT.search(licence))


def crate_licence(part: dict) -> str:
    """What a CycloneDX list says about one crate."""
    given = (entry.get("expression") or entry.get("license", {}).get("id") or entry.get("license", {}).get("name")
             for entry in part.get("licenses") or [])
    return " AND ".join(filter(None, given))


class Notice:
    def __init__(self):
        self.parts, self.texts, self.missing, self.sources = [], {}, [], set()

    def add(self, group: str, name: str, version: str, files: list[Path], note: str = ""):
        """One part and its licence texts. Parts with the same text share it."""
        found = [f.read_text(encoding="utf-8", errors="replace").strip() for f in files if f.is_file()]
        if not any(found):
            self.missing.append(f"{group}: {name} {version}")
        label = f"{name} {version}".strip()
        self.parts.append((group, label + (f" ({note})" if note else "")))
        for text in filter(None, found):
            self.texts.setdefault(text, []).append(label)

    def write(self, folder: Path, version: str, commit: str):
        if self.missing:
            sys.exit("no licence text for:\n  " + "\n  ".join(self.missing))
        lines, group, out = [INTRO.format(version=version, commit=commit)], None, folder / "THIRD-PARTY-NOTICES.txt"
        order = list(dict.fromkeys(of for of, _ in self.parts))
        for of, label in sorted(self.parts, key=lambda part: order.index(part[0])):
            if of != group:
                lines += ["", of.upper(), ""]
                group = of
            lines.append(f"  {label}")
        for text, labels in self.texts.items():
            lines += ["", "=" * 100, *labels, "=" * 100, "", text]
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        (folder / "SOURCES.txt").write_text("".join(f"{line}\n" for line in sorted(self.sources)), encoding="utf-8")
        print(f"{len(self.parts)} parts, {len(self.texts)} texts, {out.stat().st_size // 1024} KiB")


def debian(notice: Notice, texts: Path):
    fields = "\t".join(("${Package}", "${Version}", "${source:Package}", "${source:Version}", "${db:Status-Status}",
                        "${Built-Using}", "${Static-Built-Using}")) + "\n"
    listed = subprocess.run(["dpkg-query", "-W", "-f", fields], check=True, capture_output=True, text=True).stdout
    for line in sorted(listed.splitlines()):
        name, version, source, source_version, status, *inside = line.split("\t")
        if status != "installed":
            continue
        notice.add("Debian packages", name, version, [DOC / name / "copyright"], f"source: {source} {source_version}")
        notice.sources.add(f"debian {source} {source_version}")
        for part in filter(None, (p.strip() for field in inside for p in field.split(","))):
            # What Debian says it compiled in from another source package, as "name (= version)". Its text has to be put
            # into licenses/debian by hand, because the package doesn't bring it along.
            found = re.fullmatch(r"(\S+) \(= (\S+)\)", part)
            other, other_version = found.groups() if found else (part, "")
            notice.add(f"Compiled into {name}", other, other_version,
                       [texts / "debian" / f"{other}-{other_version.replace(':', '%3a')}.txt"])
            notice.sources.add(f"debian {other} {other_version}")
    for file in sorted(COMMON.iterdir()):
        if not file.is_symlink():
            notice.add("Licences that Debian's packages refer to", file.name, "", [file])


def python(notice: Notice, texts: Path):
    version = platform.python_version()
    notice.add("Python", "Python", version, [texts / f"python-{version}.rst"])


def python_packages(notice: Notice, texts: Path):
    for dist in sorted(importlib.metadata.distributions(), key=lambda d: d.name.lower()):
        root = Path(str(dist.locate_file("")))
        files = [root / f for f in dist.files or []]
        licences = [f for f in files if "licenses" in f.parts and f.parent != root]
        licence = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        notice.add("Python packages", dist.name, dist.version, licences, licence)
        if copyleft(licence):
            notice.sources.add(f"pypi {dist.name} {dist.version}")
        for file in files:
            if file.name.endswith(".cyclonedx.json"):
                for part in json.loads(file.read_text())["components"]:
                    own, text = crate_licence(part), texts / "rust" / f"{part['name']}-{part['version']}.txt"
                    notice.add(f"Compiled into {dist.name}", part["name"], part["version"], [text], own)
                    if copyleft(own):
                        notice.sources.add(f"crates {part['name']} {part['version']}")
                notice.add(f"Compiled into {dist.name}", "Rust's standard library", "", [texts / "rust/std.txt"])
            elif any(p.endswith(".libs") for p in file.parts) and ".so" in file.name:
                notice.add(f"Shipped inside {dist.name}", file.name, "", [])  # a library nobody has looked at yet
    from yaml import _yaml

    notice.add("Compiled into PyYAML", "libyaml", _yaml.get_version_string(), [texts / "libyaml.txt"])


def main():
    texts, folder, version, commit = Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:]
    if version != icetune.__version__:
        sys.exit(f"the Dockerfile says version {version}, IceTune's code {icetune.__version__}")
    notice = Notice()
    debian(notice, texts)
    python(notice, texts)
    python_packages(notice, texts)
    notice.write(folder, version, commit)


if __name__ == "__main__":
    main()
