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

With a wrong setting the panel stays off and IceTune's log names it; apps aren't affected.

### Behind a reverse proxy

1. Send the host name to `http://127.0.0.1:8741`. The proxy must pass on the `Host` header unchanged and set
   `X-Forwarded-Proto`. Caddy does both by itself; for nginx: `proxy_set_header Host $http_host;` and
   `proxy_set_header X-Forwarded-Proto $scheme;`.
2. Set `ICETUNE_ADMIN_NAMES` to the host name.
3. Open the page once. IceTune's log then says whose word it ignored, which is the proxy's address as IceTune sees it
   (often the Docker network's gateway). Set `ICETUNE_ADMIN_PROXY` to it.

Until step 3 is done, signing in is refused, because the browser says `https` and IceTune saw `http`.

## How it is protected

- **Codes** have 80 random bits and are used up by the first correct entry. Ten wrong ones a minute are answered, from
  everybody together. The right one always works, so nobody can lock you out.
- **Codes, sessions and tokens** are kept as hashes only. An app's token is shown once, when it is made.
- **The cookie** can't be read by scripts, is never sent from other websites, and over HTTPS only goes over HTTPS.
- **Every change** must come from the panel's own page (`Origin`), and every request must use one of its own host names
  (`Host`), so that a foreign web page can't reach it through your browser.
- **Apps' tokens** don't open the panel, and a panel session doesn't open the client API.
- **Secret settings** of connectors are never shown again, only that they are set. They lie in `config.db` on the data
  volume, readable by IceTune's user; the vault comes later.
- **The log** on the panel lists sign-ins and every change, from the terminal too, without secrets. It keeps the last
  1,000 lines. Of wrong codes it lists one an hour, so that nobody can push the other lines out.

## Changes

What you change on the panel counts at once; a changed connector starts again. Connectors changed with
`python -m icetune instance` count after a restart. An id can't be changed: it is part of what apps know items by.
Removing a connector leaves its files, and adding it again under the same id brings its items back.
