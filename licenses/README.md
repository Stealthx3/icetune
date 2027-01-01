# Licence texts that packages don't bring along

`scripts/notices.py` puts the image's third-party notice together from what is installed in the image. Most packages
ship their licence. These texts are for parts that are compiled into another package without it. Copied unchanged:

| File | For | From |
| --- | --- | --- |
| `libyaml.txt` | libyaml, compiled into PyYAML | `License` of libyaml |
| `rust/<crate>-<version>.txt` | Rust crates compiled into `rpds-py`, as its own parts list names them | the crate's package; the MIT text where there is a choice |
| `debian/<source>-<version>.txt` | what Debian says it compiled into one of its packages from another (none now) | that source package's `debian/copyright` |
| `rust/std.txt` | Rust's standard library, compiled in as well | `LICENSE-MIT` of Rust |

Python's own text isn't here: the `Dockerfile` fetches it from the CPython release, fixed by its hash.

A new version of Python or of a crate stops the image's build until its text is there.
