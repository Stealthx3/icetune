#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Writes the image's third-party notice from what is really installed: every Debian package, Python, every Python
package and what is compiled into those. Runs inside the image while it is built (Dockerfile) and fails if anything has
no licence text.

  notices.py TEXTS OUTPUT     TEXTS is the repository's licenses folder
"""
import importlib.metadata
import json
import platform
import subprocess
import sys
from pathlib import Path

DOC, COMMON = Path("/usr/share/doc"), Path("/usr/share/common-licenses")
INTRO = """\
THIRD-PARTY NOTICES FOR THE ICETUNE IMAGE

IceTune itself is free software under the GNU General Public License, version 3 or later. Its licence is in
/usr/share/licenses/icetune/LICENSE, its source at https://github.com/Stealthx3/icetune.

The image also holds the software listed here, each part under its own licence. The list was made from the image's
content when it was built. The full texts follow the list. Where the source of each part is:

- Debian packages: https://snapshot.debian.org/package/SOURCE/VERSION/ with the source package and version listed
- Python: https://www.python.org/ftp/python/VERSION/
- Python packages: https://pypi.org/project/NAME/VERSION/#files. That includes publicsuffixlist, whose list of public
  suffixes is under the Mozilla Public License 2.0 and is used unchanged
- Rust crates: https://crates.io/crates/NAME/VERSION
"""


class Notice:
    def __init__(self):
        self.parts, self.texts, self.missing = [], {}, []

    def add(self, group: str, name: str, version: str, files: list[Path], note: str = ""):
        """One part and its licence texts. Parts with the same text share it."""
        found = [f.read_text(encoding="utf-8", errors="replace").strip() for f in files if f.is_file()]
        if not any(found):
            self.missing.append(f"{group}: {name} {version}")
        label = f"{name} {version}".strip()
        self.parts.append((group, label + (f" ({note})" if note else "")))
        for text in filter(None, found):
            self.texts.setdefault(text, []).append(label)

    def write(self, out: Path):
        if self.missing:
            sys.exit("no licence text for:\n  " + "\n  ".join(self.missing))
        lines, group = [INTRO], None
        for of, label in self.parts:
            if of != group:
                lines += ["", of.upper(), ""]
                group = of
            lines.append(f"  {label}")
        for text, labels in self.texts.items():
            lines += ["", "=" * 100, *labels, "=" * 100, "", text]
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"{len(self.parts)} parts, {len(self.texts)} texts, {out.stat().st_size // 1024} KiB")


def debian(notice: Notice):
    fields = "${Package}\t${Version}\t${source:Package}\t${source:Version}\t${db:Status-Status}\n"
    listed = subprocess.run(["dpkg-query", "-W", "-f", fields], check=True, capture_output=True, text=True).stdout
    for line in sorted(listed.splitlines()):
        name, version, source, source_version, status = line.split("\t")
        if status == "installed":
            notice.add("Debian packages", name, version, [DOC / name / "copyright"],
                       f"source: {source} {source_version}")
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
        meta = dist.metadata
        notice.add("Python packages", dist.name, dist.version, licences,
                   meta.get("License-Expression") or meta.get("License") or "")
        for file in files:
            if file.name.endswith(".cyclonedx.json"):
                for part in json.loads(file.read_text())["components"]:
                    notice.add(f"Compiled into {dist.name}", part["name"], part["version"],
                               [texts / "rust" / f"{part['name']}-{part['version']}.txt"])
                notice.add(f"Compiled into {dist.name}", "Rust's standard library", "", [texts / "rust/std.txt"])
            elif any(p.endswith(".libs") for p in file.parts) and ".so" in file.name:
                notice.add(f"Shipped inside {dist.name}", file.name, "", [])  # a library nobody has looked at yet
    from yaml import _yaml

    notice.add("Compiled into PyYAML", "libyaml", _yaml.get_version_string(), [texts / "libyaml.txt"])


def main():
    texts, out = map(Path, sys.argv[1:])
    notice = Notice()
    debian(notice)
    python(notice, texts)
    python_packages(notice, texts)
    notice.write(out)


if __name__ == "__main__":
    main()
