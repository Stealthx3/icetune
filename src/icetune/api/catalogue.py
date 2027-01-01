# SPDX-License-Identifier: GPL-3.0-or-later
"""Search, browsing and single items, over every connector instance."""
import asyncio
import dataclasses
import logging
import secrets
import time
from collections import OrderedDict

from icetune import sdk
from icetune.api.problems import Problem
from icetune.api.store import Known, Register, Source
from icetune.runtime.channel import CallError

logger = logging.getLogger("icetune.api")

KINDS = {"track", "album", "artist", "playlist", "station", "podcast", "episode", "folder"}
EACH = 10  # seconds for each of several instances
ONLY = 20  # for an item's only source
CURSOR_LIFE = 3600
CURSORS = 200  # kept for each client; the oldest goes first
FULL = "IceTune's register is full, so new entries are missing"
ROOM = "IceTune is making room for new entries"
LEFT = "some entries have left IceTune's register; start the listing again"
clock = time.monotonic


def compact(data) -> dict:
    """Without what isn't known, at every depth."""
    def known(pairs):
        return {k: v for k, v in pairs if v not in (None, [], {})}

    return dataclasses.asdict(data, dict_factory=known)


def problem_of(err: CallError, instance: str) -> Problem:
    """What a failed call means to a client. What a source says about one item is judged by `ask`."""
    if err.kind == "rate-limited":
        return Problem("rate-limited", str(err), retry_after=err.retry_after, source=instance)
    return Problem("source-failed", str(err), source=instance)


def may(instance, capability: str, kinds=()) -> bool:
    """Whether the instance could have something for this. One whose connector is missing could."""
    about = instance.manifest
    return not about or capability in about.capabilities and (not kinds or bool(set(kinds) & about.content))


@dataclasses.dataclass(frozen=True)
class Part:
    """One instance's share of a list: entries that didn't fit into the last page, and where to go on. It holds the
    entries' ids only, because clients can leave many lists unfinished."""

    instance: str
    connector: str  # its place in the list means nothing to another one that got the same id later
    items: tuple[str, ...] = ()
    next: str | None = None
    more: bool = True  # whether the instance has to be asked again


class Cursors:
    def __init__(self):
        self.of_client = {}

    def add(self, client: str, query: tuple, parts: list[Part], errors: dict) -> str:
        """`errors` are the problem documents of the list so far, by instance."""
        mine = self.of_client.setdefault(client, OrderedDict())
        cursor = secrets.token_urlsafe(24)
        mine[cursor] = (clock() + CURSOR_LIFE, query, parts, errors)
        if len(mine) > CURSORS:
            mine.popitem(last=False)
        return cursor

    def get(self, client: str, query: tuple, cursor: str) -> tuple[list[Part], dict]:
        expires, made_for, parts, errors = self.of_client.get(client, {}).get(cursor, (0, None, None, None))
        if parts is None and any(cursor in theirs for theirs in self.of_client.values()):
            raise Problem("cursor-invalid")
        if expires <= clock():
            raise Problem("cursor-expired", "start the listing again")
        if made_for != query:
            raise Problem("cursor-invalid", "made for another query")
        return parts, errors


class Catalogue:
    def __init__(self, supervisor, register: Register):
        self.supervisor, self.register, self.cursors = supervisor, register, Cursors()
        self.tidying = None  # the task that makes room in the register

    # Items

    async def remember(self, instance: str, connector: str, items: list[sdk.Item]) -> list[Known | None]:
        """None for a new one that a full register refuses."""
        seen = []
        for item in items:
            fields = compact(item) | {"duration": item.duration}  # null there, when it isn't known
            for own in ("key", "art", "downloadable"):
                fields.pop(own, None)
            # An address isn't kept: it may hold a token. A path in the folder never begins with "/".
            art = item.art.path if isinstance(item.art, sdk.File) else f"/{item.key}" if item.art else None
            seen.append((item.key, fields, art))

        def remember():
            return self.register.remember(instance, seen, connector), self.register.over()

        known, over = await self.register.ask(remember)
        if over and (not self.tidying or self.tidying.done()):
            self.tidying = asyncio.create_task(self.make_room())
        return known

    async def make_room(self):
        """In small pieces, so that everybody else's questions get in between."""
        try:
            while await self.register.ask(self.register.make_room):
                pass
        except Exception:
            logger.exception("couldn't make room in the register")

    def sources(self, known: Known) -> list[Source]:
        """Those that may be there, in the administrator's order."""
        order = {(name, it.connector): n for n, (name, it) in enumerate(self.supervisor.instances.items())}
        return sorted((s for s in known.sources if not s.gone and (s.instance, s.connector) in order),
                      key=lambda s: order[s.instance, s.connector])

    def shown(self, known: Known, away: Source | None = None) -> dict:
        """The contract's Item. `away` is a source that can't supply it now."""
        item, sources = known.item, []
        for source in self.sources(known):
            if source == away:
                continue
            about = {"instance": source.instance, "connector": self.supervisor.instances[source.instance].connector,
                     "playable": source.item["playable"], "downloadable": False, "live": source.item["live"]}
            if format := source.item.get("format"):
                about["format"] = format
            sources.append(about)
        if art := item.get("art"):
            item["art"] = f"/api/v1/art/{art}"
        for name in ("aliases", "split_into"):
            if ids := getattr(known, name):
                item[name] = list(ids)
        return item | {"id": known.id, "playable": any(s["playable"] for s in sources), "downloadable": False,
                       "sources": sources}

    async def known(self, id: str, keep: bool = True) -> Known:
        """`keep`: whether an app that asks for it is enough for it to stay in the register."""
        known = await self.register.ask(self.register.open if keep else self.register.item, id)
        if not known:
            raise Problem("not-found", "IceTune doesn't know this item")
        if known.gone:
            raise Problem("item-gone")
        return known

    def source(self, known: Known) -> Source:
        """The one to ask. Going on to the next one when it fails comes with the choice of source (F2)."""
        if not (sources := self.sources(known)):
            raise Problem("no-source", "its connector was removed")
        return sources[0]

    async def ask(self, source: Source, call):
        """`call(instance)` for an item's source. Raises Problem."""
        instance = self.supervisor.instances.get(source.instance)
        if not instance or instance.connector != source.connector:
            raise Problem("no-source", "its connector was removed")
        try:
            return await call(instance)
        except CallError as err:
            if err.kind == "gone" and await self.register.ask(self.register.mark_gone, source.id):
                raise Problem("item-gone") from None
            if err.kind in ("gone", "not-found", "no-source"):
                raise Problem("no-source", str(err), source=source.instance) from None
            raise problem_of(err, source.instance) from None

    async def item(self, id: str) -> dict:
        known = await self.known(id)
        if not self.sources(known):
            return self.shown(known)
        source = self.source(known)
        try:
            item = await self.ask(source, lambda instance: instance.item(source.key))
        except Problem as problem:
            if problem.name == "item-gone":
                raise
            return self.shown(known, away=None if problem.name == "rate-limited" else source)
        if item.key != source.key:  # an answer about something else says nothing about this item
            return self.shown(known)
        return self.shown((await self.remember(source.instance, source.connector, [item]))[0] or known)

    async def metadata(self, id: str) -> dict:
        known = await self.known(id)
        source = self.source(known)
        found = compact(await self.ask(source, lambda instance: instance.metadata(source.key)))
        if art := known.item.get("art"):
            found["art"] = [{"url": f"/api/v1/art/{art}"}]
        return found

    # Lists

    def instance(self, id: str):
        try:
            return self.supervisor.instances[id]
        except KeyError:
            raise Problem("not-found", "no such connector instance") from None

    async def search(self, client: str, q: str, kinds: list[str], instance: str | None, limit: int, cursor):
        if instance and not may(self.instance(instance), "search"):
            raise Problem("invalid-request", "instance: it can't search")
        wanted = [k for k in kinds if k in KINDS]
        if kinds and not wanted:
            return {"items": [], "next": None, "partial": False}
        names = [name for name, it in self.supervisor.instances.items()
                 if instance in (None, name) and may(it, "search", wanted)]

        async def ask(part):
            page = await self.running(part).search(q, wanted, limit, part.next, timeout=EACH)
            return dataclasses.replace(page, items=[i for i in page.items if not wanted or i.kind in wanted])

        return await self.page(client, ("search", q, *sorted(kinds), instance), names, ask, limit, cursor, take_turns)

    async def browse(self, client: str, parent: str | None, instance: str | None, limit: int, cursor):
        if instance:
            self.instance(instance)
        if parent is None:
            names = [name for name, it in self.supervisor.instances.items()
                     if instance in (None, name) and may(it, "browse")]

            async def ask(part):
                return await self.running(part).browse(None, limit, part.next, timeout=EACH)
        else:
            known = await self.known(parent, keep=False)
            if not known.item["browsable"]:
                return {"items": [], "next": None, "partial": False}
            source = self.source(known)
            names = [source.instance]

            async def ask(part):
                page = await self.ask(source, lambda it: it.browse(source.key, limit, part.next, timeout=ONLY))
                await self.register.ask(self.register.open, parent)
                return page

        return await self.page(client, ("browse", parent, instance), names, ask, limit, cursor, one_after_another)

    def running(self, part: Part):
        instance = self.supervisor.instances.get(part.instance)
        if not instance or instance.connector != part.connector:  # removed since the list was begun
            raise CallError("unavailable", "the connector was removed")
        return instance

    async def page(self, client, query, names, ask, limit, cursor, arrange) -> dict:
        """One page of a list that several instances fill. `ask(part)` gets a Page from one of them."""
        parts, errors = self.cursors.get(client, query, cursor) if cursor else (
            [Part(name, self.supervisor.instances[name].connector) for name in names], {})
        lost = []  # what there was no room for
        errors = dict(errors)  # of the whole list: once a part is missing, the rest doesn't make it complete
        # The first page asks everyone. Later ones ask whoever's entries may be needed now and aren't here yet.
        due = {p.instance for p in (parts[:1] if cursor and arrange is one_after_another else parts)
               if p.more and len(p.items) < limit}

        async def filled(part):
            if part.instance not in due:
                return part
            try:
                page = await ask(part)
                known = await self.remember(part.instance, part.connector, page.items)
                items = tuple(k.id for k in known if k)
            except CallError as err:
                return problem_of(err, part.instance)
            except Problem as problem:
                return problem
            except Exception:  # such as a full disk; the other instances' entries may still be fine
                logger.exception("a page of %s failed", part.instance)
                return Problem("source-failed", "its entries couldn't be taken in", source=part.instance)
            if page.refused:
                errors[part.instance] = Problem(
                    "source-failed", "IceTune refused every entry on a page", source=part.instance).document
            elif None in known:
                lost.append(Problem("register-full", FULL, source=part.instance) if self.register.full else Problem(
                    "rate-limited", ROOM, source=part.instance, retry_after=5))
                errors[part.instance] = lost[-1].document
                if not items:  # asking on would show nothing either, and hide the instances that come after it
                    return Part(part.instance, part.connector, part.items, None, False)
            return Part(part.instance, part.connector, part.items + items, page.next, page.next is not None)

        answers = await asyncio.gather(*(filled(part) for part in parts))
        failed = {p.instance: a for p, a in zip(parts, answers, strict=True) if isinstance(a, Problem)}
        parts = [dataclasses.replace(p, next=None, more=False) if isinstance(a, Problem) else a
                 for p, a in zip(parts, answers, strict=True)]
        if failed and len(failed) == len(due) and not any(p.items or p.more for p in parts):
            raise worst(list(failed.values()))
        errors |= {name: problem.document for name, problem in failed.items()}
        whose = {id: p.instance for p in parts for id in p.items}
        ids, parts = arrange(parts, limit)
        parts = [p for p in parts if p.items or p.more]
        found = await self.register.ask(self.register.items, ids)
        for id, known in zip(ids, found, strict=True):
            if not known:  # it had to make room for others since the list was begun
                errors.setdefault(whose[id], Problem("source-failed", LEFT, source=whose[id]).document)
        items = [self.shown(known) for known in found if known and not known.gone]
        if not items and lost and not parts:  # an empty list would look like "nothing found"
            raise lost[0]
        if ids and not any(found) and cursor:
            raise Problem("cursor-expired", LEFT)
        page = {"items": items, "next": self.cursors.add(client, query, parts, errors) if parts else None,
                "partial": bool(errors)}
        if errors:
            page["errors"] = [{"instance": name, "problem": document} for name, document in errors.items()]
        return page


def worst(problems: list[Problem]) -> Problem:
    """The one answer when nobody could give any: wait if all of them asked for that, for the shortest time."""
    if len(problems) == 1:
        return problems[0]
    if all(p.name == "rate-limited" for p in problems):
        waits = [p.retry_after for p in problems if p.retry_after is not None]
        return Problem("rate-limited", "every source asks to wait", retry_after=min(waits, default=None))
    return Problem("source-failed", "no connector could answer")


def take_turns(parts: list[Part], limit: int) -> tuple[list[str], list[Part]]:
    left, items, turn = [list(p.items) for p in parts], [], 0
    while len(items) < limit and any(left):
        if mine := left[turn]:
            items.append(mine.pop(0))
        turn = (turn + 1) % len(left)
    rest = [dataclasses.replace(p, items=tuple(mine)) for p, mine in zip(parts, left, strict=True)]
    return items, rest[turn:] + rest[:turn]  # the next page goes on with whose turn it is


def one_after_another(parts: list[Part], limit: int) -> tuple[list[str], list[Part]]:
    items, rest = [], list(parts)
    for n, part in enumerate(parts):
        room = limit - len(items)
        items += part.items[:room]
        rest[n] = dataclasses.replace(part, items=part.items[room:])
        if rest[n].items or part.more:
            break  # the next instance's entries come after all of this one's
    return items, rest
