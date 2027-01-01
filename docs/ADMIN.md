# The admin panel

For IceTune's administrator: a token for each app, and the connectors with their settings and state. It has a port of its
own, 8741, so that a reverse proxy for the client API doesn't expose it. It loads nothing from other hosts.

## Sign in

There is no password. Get a code on the server:

```bash
docker compose exec icetune python -m icetune admin code
```

It works once, for 15 minutes, and a new one replaces it. The command also says where the panel can be reached right now.
The browser then stays signed in for 30 days after its last use, and for 90 days at most. For another device, either run
the command again or press **Code for another device**.

Safari can sign you out sooner: it deletes what a page has stored, such as this panel's key, after seven days of use
without a visit to the page ([WebKit's rule](https://webkit.org/tracking-prevention/)). Then get a new code.

Sign out single browsers, or all others, on the panel. To sign out all of them from the terminal:

```bash
docker compose exec icetune python -m icetune admin end-sessions
```

Whoever can run commands on the server can get in, and controls IceTune anyway.

## Where it can be reached

At first only on the server itself: `http://127.0.0.1:8741`. **One setting opens it to your home network:**
`ICETUNE_ADMIN_ADDRESS`, the server's own address there. Put it in a file `.env` beside `compose.yaml`, and run
`docker compose up -d`.

**Without HTTPS, somebody listening in that network could take over a session,** and with it make tokens and change
connectors. The better way is a reverse proxy with HTTPS on the server, with `ICETUNE_ADMIN_ADDRESS` left as it is.

| Setting | Default | |
| --- | --- | --- |
| `ICETUNE_ADMIN_ADDRESS` | `127.0.0.1` | The address on which Docker publishes the panel. One address of this server; neither one that stands for all of them (`0.0.0.0`) nor a public one |
| `ICETUNE_ADMIN_PORT` | `8741` | The port there |
| `ICETUNE_ADMIN_NAMES` | none | Further host names the panel answers to, separated by commas, such as `icetune.example.com`. Names only, without `https://` or a port |
| `ICETUNE_ADMIN_PROXY` | none | Your reverse proxy's address, as IceTune sees it. Only its word counts on whether the browser used HTTPS |

`ICETUNE_OWN_NETWORKS`, your home's public address, isn't about the panel, but the panel warns until it is set and a connector
uses the network: [EGRESS.md](EGRESS.md).

With a setting that can't be right, such as `0.0.0.0`, the panel stays off and IceTune's log names it; apps aren't
affected.

**An address that this server doesn't have stops everything, the music too.** Docker publishes the panel and the client
API for the same container, and doesn't start it if it can't publish one of them. There are two cases:

- **The address is wrong,** after a typing mistake or because your router gave the server another one. Correct
  `ICETUNE_ADMIN_ADDRESS` in `.env` or take the line out. A fixed address for the server in your router prevents this.
- **The address is right, but the network wasn't up yet** when Docker started. A fixed address doesn't help here; starting
  again does.

In both cases, run this:

```bash
docker compose up -d
```

### Behind a reverse proxy

1. Send the host name to `http://127.0.0.1:8741`. The proxy must pass on the `Host` header unchanged and set
   `X-Forwarded-Proto`. Caddy does both by itself; for nginx: `proxy_set_header Host $http_host;` and
   `proxy_set_header X-Forwarded-Proto $scheme;`.
2. Set `ICETUNE_ADMIN_NAMES` to the host name.
3. Open the page once. IceTune's log then says whose word it ignored, which is the proxy's address as IceTune sees it
   (often the Docker network's gateway). Set `ICETUNE_ADMIN_PROXY` to it.

**If the proxy runs in a container of its own,** it can't reach the server's `127.0.0.1`. Put both on one Docker network,
send the host name to `http://icetune:8741` instead, and give the proxy a fixed address there, so that
`ICETUNE_ADMIN_PROXY` stays right. Take a high one: Docker hands out the lowest first, so a low one may already be
IceTune's, and the proxy then doesn't start ("Address already in use"). In Compose, for example:

```yaml
services:
  icetune:
    networks: [default, front]
  proxy:
    networks:
      front:
        ipv4_address: 192.0.2.200
networks:
  front:
    ipam:
      config:
        - subnet: 192.0.2.0/24  # an example; any range that your network does not use
```

Until step 3 is done, signing in is refused, because the browser says `https` and IceTune saw `http`.

## How it is protected

- **Codes** have 80 random bits and are used up by the first correct entry. Ten wrong ones a minute are answered, from
  everybody together. The right one always works, so nobody can lock you out.
- **Ending a session** also ends the code that browser made, and stops a change it has begun.
- **Codes, sessions and tokens** are kept as hashes only. An app's token is shown once, when it is made.
- **The cookie** can't be read by scripts, is never sent from other websites, and over HTTPS only goes over HTTPS.
- **A key beside the cookie:** browsers send cookies to every port of a server, so over plain HTTP its other services get
  this one, too. The page therefore keeps a second key that only its own port can read, and only both together count.
- **Every change** must come from the panel's own page (`Origin`), and every request must use one of its own host names
  (`Host`), so that a foreign web page can't reach it through your browser.
- **Apps' tokens** don't open the panel, and a panel session doesn't open the client API.
- **Secret settings** of connectors are never shown again, only that they are set. An address with a password or key in it
  counts as one: the panel shows it without the user name and password, the values after `?` and parts that look random,
  such as `https://…@radio.example.com/list.m3u?token=…`. IceTune also keeps these out of its log. In the path it takes for
  a key whatever mixes letters and digits, 8 digits or more, and long or oddly capitalised words. It can't recognise one that
  looks like an ordinary word, such as a pass phrase.
- **Settings that a connector no longer has,** as after an update, are hidden too, because one may have been a secret. The
  panel names them, and saving the connector removes them. After going back to an older version, they have to be entered
  again.
- **When an address of a connector is changed,** its secrets have to be entered again. Otherwise somebody with a stolen
  session could have them sent to a place of their own. For a hidden address this holds even when the same one is entered, so
  that nobody can find it out by trying. The log counts such tries.
- **Secret settings** lie in `config.db` on the data
  volume, readable by IceTune's user; the vault comes later. **Backups of `data` contain them,** so keep those safe.
- **After an update, the first start can take minutes** if IceTune's tables have changed. The log says every 5 seconds how far
  it is, and Docker shows "starting" for up to 10 minutes. Let it finish: if it is ended half-way, nothing is lost, but it begins
  again.
- **It needs room:** the data folder must have three times the databases' size free. If that is missing, IceTune says how much
  it needs and how much there is, and changes nothing. If a change fails, it waits longer before each new try, up to an hour; a
  restart tries at once.
- **Measured** for tables version 3, with a register of 1,000,000 entries:

  | | |
  | --- | --- |
  | Time | 1 minute, or 3 minutes on a disk with 40 MB/s |
  | After being killed in the middle | once more, without the copying: 1.5 minutes on that disk |
  | Most room needed while it changes | 1.5 GB |
  | The register before and after | 652 MB and 809 MB, and the copy of 652 MB |
  | Memory | 45 MB of IceTune's own |

- **Before an update changes a database,** IceTune keeps a copy of each one beside it, such as `config.db.version-2`, before it
  changes the first. To go back to the older IceTune, stop it, put the copies in the place of the files, and delete the ones
  ending in `-wal` and `-shm`. What you added since is then gone, and **what you removed since is back:** apps that you
  removed and browsers that you signed out work again. Remove them again right away.
- **Delete these copies yourself** once you are sure that you won't go back, such as after two weeks without trouble. IceTune
  never does. They hold the secrets of their time, and together they can be as large as the databases were.
- **The log** on the panel lists sign-ins and every change, from the terminal too, without secrets. It keeps the last
  1,000 lines and shows the newest 100. Wrong codes are one line with their number, so nobody can push the others out.
  Those refused by the limit aren't counted.

## Changes

What you change on the panel counts at once; a changed connector starts again. Connectors changed with
`python -m icetune instance` count after a restart. An id can't be changed: it is part of what apps know items by.
Removing a connector leaves its files, and adding it again under the same id brings its items back.
