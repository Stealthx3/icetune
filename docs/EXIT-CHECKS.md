# Exit checks

What each milestone's exit check showed, and on which commit. All runs are in the lab guests (`docs/LAB.md`).

## F1, 1 January 2027

Commit `7ad858bffdb7b481ed9fad263c19efdaf38e30a1`, on Debian 13 with Debian's own Docker and Compose. A second guest had only
browsers. Accepted by the coordinating session; the owner may veto.

| Shown | Result |
| --- | --- |
| The image is built in the guest and passes the image test, with the player in Chromium: token, list, track, station | 144 of 144 checks |
| After a restart with nobody signed in, IceTune is back with its connector, token, ids and sounds | yes |
| The panel from the second guest | refused before `ICETUNE_ADMIN_ADDRESS` is set, open after it; the client API stays closed |
| Signing in there by keyboard alone | yes |
| The whole panel there over HTTP, in Chromium | 20 of 21; the one was the browser's complaint about a header that is now sent over HTTPS only |
| The panel behind nginx in its own container, over HTTPS | refused before `ICETUNE_ADMIN_PROXY` is set; then 21 of 21 in Chromium and Firefox ESR |
| The player in Firefox ESR | 12 of 12, with a sound device |

The runs behind the proxy and in Firefox used a second image from the same checkout, built without the commit's label.
Not covered: ARM hardware, rootless Docker, Podman, Safari, and Firefox's own error console.
