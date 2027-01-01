# SPDX-License-Identifier: GPL-3.0-or-later
"""The panel's addresses. Only its own page uses them; they aren't part of the client API and can change at any time."""
import asyncio
import json
import logging
import sqlite3
import time
from pathlib import Path

from aiohttp import web

import icetune
from icetune.admin.reach import PLAIN, Reach
from icetune.admin.store import LIFE, Admins
from icetune.api.server import MAX_BODY, add_headers, shown_status
from icetune.api.store import SCOPES, Config, Register
from icetune.runner.launcher import INSTANCE
from icetune.runtime import settings
from icetune.runtime.results import clean
from icetune.runtime.supervisor import Supervisor, built_in

logger = logging.getLogger("icetune.admin")

WEB = Path(__file__).parent / "web"
PAGE = {"/": ("index.html", "text/html"), "/panel.js": ("panel.js", "text/javascript"),
        "/panel.css": ("panel.css", "text/css")}
WRONG_CODES, WINDOW = 10, 60  # wrong codes in so many seconds, from everybody together
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                               "img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer", "Cross-Origin-Resource-Policy": "same-origin",
}
HTTPS_HEADERS = {"Cross-Origin-Opener-Policy": "same-origin"}  # over HTTP browsers ignore it, and say so
clock = time.monotonic
KEY = "X-IceTune-Key"
FULL = ("IceTune's register is full of entries that apps have opened, so connectors can add no new ones. What is "
        "there goes on working.")
USED = ("“{}” was used before with this connector. With the same id, what apps saved from it works again. That is "
        "right for the same source. For another one, such as another server, take a new id.")
FINISH = 2  # seconds for changes that are under way when IceTune ends
SECURE = web.RequestKey("secure", bool)  # whether the browser used HTTPS


class Refused(Exception):
    def __init__(self, status: int, text: str, fields: dict | None = None, **more):
        """`fields` says what is wrong with single ones, so that the page can show it there."""
        super().__init__(text)
        self.status, self.answer = status, {"error": text} | ({"fields": fields} if fields else {}) | more


def unfit(fields: dict[str, str]) -> Refused:
    return Refused(400, "; ".join(f"{name.removeprefix('settings.')}: {wrong}" for name, wrong in fields.items()),
                   fields)


def text(data: dict, name: str, most: int = 100) -> str:
    value = data.get(name)
    if not isinstance(value, str) or not (value := clean(value)) or len(value) > most:
        raise unfit({name: f"must be 1 to {most} characters"})
    return value


def networked(manifest) -> bool:
    return bool(manifest and (manifest.hosts or manifest.open_hosts))


def sends(manifest) -> dict | None:
    """What to know before adding a connector that may return any address."""
    if not manifest.open_hosts or not manifest.open_hosts.content:
        return None
    secret = any(s["type"] in ("secret", "url") for s in manifest.data.get("settings", []))
    text = "This connector can make IceTune contact any public server, and so send anything it knows to anybody"
    return {"text": text + (", its secrets included." if secret else "."), "loud": secret}


# The first that fits: most browsers also name the ones they descend from.
BROWSERS = (("Edg", "Edge"), ("OPR/", "Opera"), ("Firefox/", "Firefox"), ("FxiOS/", "Firefox"), ("Chrome/", "Chrome"),
            ("CriOS/", "Chrome"), ("Safari/", "Safari"))
SYSTEMS = (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"), ("Windows", "Windows"), ("Mac OS", "macOS"),
           ("CrOS", "ChromeOS"), ("Linux", "Linux"))


def browser_name(agent: str) -> str:
    """Enough to tell one's own browsers apart."""
    def first(names):
        return next((name for mark, name in names if mark in agent), None)

    return " on ".join(filter(None, (first(BROWSERS), first(SYSTEMS)))) or clean(agent)[:60] or "unknown browser"


class Panel:
    def __init__(self, config: Config, supervisor: Supervisor, reach: Reach, register: Register):
        self.config, self.supervisor, self.reach, self.register = config, supervisor, reach, register
        self.admins = Admins(config)
        self.connectors = built_in()
        self.changing = asyncio.Lock()  # one change to the instances at a time
        self.wrong = []  # when wrong codes were entered
        self.tasks = set()

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self.guard], client_max_size=MAX_BODY)
        for path, (file, kind) in PAGE.items():
            app.router.add_get(path, self.page((WEB / file).read_text(encoding="utf-8"), kind))
        add = app.router.add_route
        add("POST", "/api/sign-in", self.sign_in)
        for method, path, handler in (
            ("GET", "/api/state", self.state),
            ("POST", "/api/codes", self.new_code),
            ("DELETE", "/api/sessions", self.end_others),
            ("DELETE", "/api/sessions/{id}", self.end_session),
            ("POST", "/api/clients", self.add_client),
            ("DELETE", "/api/clients/{id}", self.remove_client),
            ("POST", "/api/instances", self.add_instance),
            ("PUT", "/api/instances/{id}", self.change_instance),
            ("DELETE", "/api/instances/{id}", self.remove_instance),
        ):
            add(method, path, self.signed_in(handler))
        app.on_cleanup.append(self.finish)
        return app

    async def whole(self, change):
        """A change to the instances is in the database and in what runs. It goes on to its end even if nobody waits
        for the answer any more."""
        task = asyncio.create_task(change)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return await asyncio.shield(task)

    async def finish(self, _app):
        if self.tasks:
            await asyncio.wait(self.tasks, timeout=FINISH)

    # Who may ask

    @web.middleware
    async def guard(self, request, handler):
        """Nothing behind this is reached through a foreign name or from a foreign web page."""
        try:
            scheme, host = self.reach.origin(request)
            request[SECURE] = scheme == "https"
            if not self.reach.answers_to(host):
                raise Refused(421, "The panel doesn't answer to this address. If it is yours, add its host name to "
                                   "ICETUNE_ADMIN_NAMES (docs/ADMIN.md).")
            if request.method not in ("GET", "HEAD") and request.headers.getall("Origin", []) != [f"{scheme}://{host}"]:
                raise Refused(403, "This request didn't come from the panel's own page. Behind a reverse proxy, check "
                                   "ICETUNE_ADMIN_PROXY and the headers it sends (docs/ADMIN.md).")
            response = await handler(request)
        except Refused as err:
            response = web.json_response(err.answer, status=err.status)
        except web.HTTPException as err:
            response = web.json_response({"error": err.reason}, status=err.status)
            if "Allow" in err.headers:
                response.headers["Allow"] = err.headers["Allow"]
        except ConnectionError:
            raise
        except Exception:
            route = request.match_info.route.resource
            logger.exception("a fault at %s %s", request.method, route and route.canonical)
            response = web.json_response({"error": "A fault in IceTune; see its log."}, status=500)
        response.headers.update(HEADERS | (HTTPS_HEADERS if request.get(SECURE) else {}))
        return add_headers(response)

    @staticmethod
    def cookie(request) -> str:
        """The prefix makes browsers refuse the cookie from anyone but this host over HTTPS."""
        return "__Host-icetune_admin" if request[SECURE] else "icetune_admin"

    def signed_in(self, handler):
        """`handler(request)` for signed-in browsers. What it reads or changes, it does through `as_session`."""
        async def check(request):
            await self.as_session(request, lambda _: None)
            return await handler(request)

        return check

    async def as_session(self, request, job):
        """job(session), in one piece with the look at whether the session is still there: it may have ended since the
        request began, and one held back on purpose mustn't outlive it. Both run on the database's thread."""
        cookie, key = request.cookies.get(self.cookie(request), ""), request.headers.get(KEY, "")
        use = "poll" not in request.query

        def checked():
            session = self.admins.session(cookie, key, use=use)
            if not session:
                raise Refused(401, "Sign in first.")
            return job(session)

        return await self.config.ask(checked)

    async def body(self, request) -> dict:
        if request.content_type != "application/json":
            raise Refused(415, "The body must be JSON.")
        try:
            data = json.loads(await request.read())
        except (ValueError, RecursionError, web.RequestPayloadError):
            data = None
        if not isinstance(data, dict):
            raise Refused(400, "The body must be a JSON object.")
        return data

    def page(self, content: str, kind: str):
        async def show(_request):
            return web.Response(text=content, content_type=kind, charset="utf-8")

        return show

    # Signing in

    async def sign_in(self, request):
        """The right code always works, so that nobody can lock the administrator out with wrong ones. What keeps
        strangers from guessing is its 80 random bits; the limit keeps their work and the log small."""
        data = await self.body(request)
        code = data.get("code")
        browser = browser_name(request.headers.get("User-Agent", ""))
        made = None
        if isinstance(code, str) and len(code) <= 100:
            made = await self.config.ask(self.admins.sign_in, code, browser)
        if not made:
            now = clock()
            self.wrong = [at for at in self.wrong if now - at < WINDOW]
            if len(self.wrong) >= WRONG_CODES:
                raise Refused(429, "Too many wrong codes. Only the right one is answered now.")
            self.wrong.append(now)
            await self.config.ask(self.admins.note_wrong_code)
            raise Refused(403, "That code is wrong, used or older than 15 minutes.")
        cookie, key = made
        response = web.json_response({"key": key})
        response.set_cookie(self.cookie(request), cookie, max_age=LIFE, httponly=True, samesite="Strict",
                            secure=request[SECURE], path="/")
        return response

    async def new_code(self, request):
        return web.json_response({"code": await self.as_session(request, lambda s: self.admins.new_code(s.id))})

    async def end_session(self, request):
        id = request.match_info["id"]

        def end(session):
            if not self.admins.end(session.id if id == "mine" else id, session.id):
                raise Refused(404, "This session has ended already.")
            return id in ("mine", session.id)

        mine = await self.as_session(request, end)
        response = web.json_response({})
        if mine:
            response.del_cookie(self.cookie(request), path="/", secure=request[SECURE], httponly=True,
                                samesite="Strict")
        return response

    async def end_others(self, request):
        return web.json_response({"ended": await self.as_session(request, lambda s: self.admins.end_all(s.id))})

    # What is there

    async def state(self, request):
        mine, instances, clients, sessions, log = await self.as_session(request, lambda session: (
            session.id, self.config.instances(), self.config.clients(), self.admins.sessions(), self.admins.log()))
        kept = {wanted.id: wanted for wanted in instances}
        own, reaching = self.supervisor.gateway.own, self.reaching()
        return web.json_response({
            "version": icetune.__version__,
            "warning": None if request[SECURE] or self.reach.local else PLAIN,
            "network": own.warning() if reaching else None,
            "home": own.home() if reaching else [],
            "register": FULL if self.register.full else None,
            "runner": "ok" if self.supervisor.launcher else "failed",
            "scopes": SCOPES,
            "clients": [{"id": c.id, "name": c.name, "scopes": c.scopes} for c in clients],
            "connectors": [{"id": m.id, "name": m.name, "summary": m.data.get("summary", ""), "multiple": m.multiple,
                            "settings": m.data.get("settings", []), "sends": sends(m)}
                           for m in self.connectors.values()],
            "instances": [self.shown(name, self.supervisor.instances.get(name), kept.get(name))
                          for name in dict.fromkeys([*kept, *self.supervisor.instances])],
            "sessions": [{"id": s.id, "browser": s.browser, "method": s.method, "created": s.created, "used": s.used,
                          "mine": s.id == mine} for s in sessions],
            "log": log,
        })

    def reaching(self) -> bool:
        """Whether any instance may use the network."""
        return any(networked(instance.manifest) for instance in self.supervisor.instances.values())

    def shown(self, name, instance, kept) -> dict:
        """Without secrets: only which of them are set, and of an address that holds one the rest. What the terminal
        changed counts after a restart, so an instance can be only running or only in the settings."""
        connector = kept.connector if kept else instance.connector
        manifest, values = self.connectors.get(connector), dict(kept.settings) if kept else {}
        secret = settings.hidden(manifest, values) if manifest else dict.fromkeys(values)
        old = settings.old(manifest, values) if manifest else []
        title = kept and kept.name or (instance.title if instance else manifest.name if manifest else connector)
        if not instance:
            problem = "Added from the terminal. It runs when IceTune starts again, or when you save it here."
        elif not kept:
            problem = "It was removed from the terminal, and runs until IceTune starts again or you remove it here."
        else:
            problem = instance.problem or instance.refusal
            if not problem and networked(manifest) and (why := self.supervisor.gateway.own.cut_off()):
                problem = f"It reaches nothing. {why}"
        return {"id": name, "name": title, "connector": connector, "problem": problem,
                "note": instance.note if instance else None,
                "status": shown_status(instance) if instance else "disabled", "known": bool(kept and manifest),
                "settings": {k: v for k, v in values.items() if k not in secret},
                "secrets": sorted(secret.keys() - old), "old": old,
                "addresses": {k: address for k, address in secret.items() if address}}

    # Apps

    async def add_client(self, request):
        """The only answer that ever holds the token."""
        data = await self.body(request)
        name, scopes = text(data, "name"), data.get("scopes")
        if not isinstance(scopes, list) or not scopes or not all(s in SCOPES for s in scopes if isinstance(s, str)) \
                or not all(isinstance(s, str) for s in scopes):
            raise unfit({"scopes": "choose at least one"})

        def add(session):
            client, token = self.config.add_client(name, scopes)
            self.admins.note(session.id, "added an app", f"{name} ({', '.join(client.scopes)})")
            return {"id": client.id, "token": token}

        return web.json_response(await self.as_session(request, add))

    async def remove_client(self, request):
        id = request.match_info["id"]

        def remove(session):
            client = self.config.client(id)
            if not client or not self.config.remove_client(id):
                raise Refused(404, "This app was removed already.")
            self.admins.note(session.id, "removed an app", client.name)

        await self.as_session(request, remove)
        self.config.shut_out(id)
        return web.json_response({})

    # Connector instances

    def wanted(self, data: dict, manifest, before: dict, refused=lambda: None) -> tuple[str | None, dict]:
        """Name and settings as the form sends them. An empty field counts as not set. A secret that isn't sent stays as
        it was; one sent empty is removed. The same goes for an address with a secret in it. When an address changes,
        the secrets have to be entered again: a stolen session could otherwise have them sent to a place of its own.
        `refused` is called when they are missing. Settings that the connector no longer has are left out."""
        values = data.get("settings")
        if not isinstance(values, dict):
            raise unfit({"settings": "must be an object"})
        hidden = settings.hidden(manifest, before)
        kept = {key: before[key] for key in hidden.keys() - settings.old(manifest, before) if key not in values}
        entered = {key: value for key, value in values.items() if value not in (None, "")}
        values = entered | kept
        try:
            settings.resolve(manifest, values)
        except settings.SettingsError as err:
            raise unfit({f"settings.{key}": wrong for key, _, wrong in (
                problem.partition(": ") for problem in err.problems)}) from None
        again = [key for key in kept if hidden[key] is None]
        if again and (labels := settings.moved(manifest, before, values, entered)):
            refused()
            raise unfit({f"settings.{key}": f"enter it again together with {' and '.join(f'“{n}”' for n in labels)}. "
                         "Otherwise somebody with a stolen sign-in could send it elsewhere" for key in again})
        return text(data, "name") if data.get("name") else None, values

    async def add_instance(self, request):
        data = await self.body(request)
        id, manifest = data.get("id"), self.connectors.get(str(data.get("connector")))
        if not isinstance(id, str) or not INSTANCE.fullmatch(id):
            raise unfit({"id": "must be 1 to 64 of a-z, 0-9 and hyphens"})
        if not manifest:
            raise unfit({"connector": "there is no such connector"})

        def add(session):
            if not manifest.multiple and any(i.connector == manifest.id for i in self.config.instances()):
                raise Refused(409, f"{manifest.name} can be set up only once.")
            name, values = self.wanted(data, manifest, {})
            if id in self.supervisor.instances:
                raise Refused(409, "That id is taken.", {"id": "is taken"})
            if not data.get("again") and self.config.used_before(id, manifest.id):
                raise Refused(409, USED.format(id), before={"free": self.config.free_id(id)})
            try:
                self.config.add_instance(id, manifest.id, name, values)
            except sqlite3.IntegrityError:
                raise Refused(409, "That id is taken.", {"id": "is taken"}) from None
            self.admins.note(session.id, "added a connector", f"{id} ({manifest.id})")
            return name, values

        async def change():
            async with self.changing:
                name, values = await self.as_session(request, add)
                self.supervisor.add(id, manifest, values).title = name or manifest.name

        await self.whole(change())
        return web.json_response({})

    async def change_instance(self, request):
        data, id = await self.body(request), request.match_info["id"]

        def save(session):
            kept = next((found for found in self.config.instances() if found.id == id), None)
            if not kept:
                raise Refused(404, "This connector was removed already.")
            manifest = self.connectors.get(kept.connector)
            if not manifest:
                raise Refused(409, "This version of IceTune doesn't have its connector.")
            name, values = self.wanted(data, manifest, kept.settings, lambda: self.admins.note_again(
                session.id, "tried to change an address without its secrets", id))
            self.config.change_instance(id, name, values)
            self.admins.note(session.id, "changed a connector", id)
            return manifest, name, values

        async def change():
            async with self.changing:
                manifest, name, values = await self.as_session(request, save)
                await self.supervisor.replace(id, manifest, values, name or manifest.name)

        await self.whole(change())
        return web.json_response({})

    async def remove_instance(self, request):
        id = request.match_info["id"]

        def remove(session):
            if not self.config.remove_instance(id) and id not in self.supervisor.instances:
                raise Refused(404, "This connector was removed already.")
            self.admins.note(session.id, "removed a connector", id)

        async def change():
            async with self.changing:
                await self.as_session(request, remove)
                if id in self.supervisor.instances:
                    await self.supervisor.remove(id)

        await self.whole(change())
        return web.json_response({})
