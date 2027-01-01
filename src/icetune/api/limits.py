# SPDX-License-Identifier: GPL-3.0-or-later
"""How much one client may do at once. What is above that waits its turn, so ordinary use never notices. A client can be
a whole household: an app's server asks for everybody."""
import asyncio
import contextlib

from icetune.api.problems import Problem

LISTS = 8  # searches and browsing
SINGLE = 16  # an item, its metadata, or resolving it
PICTURES, ALL_PICTURES = 16, 32  # for a client, and for all of them together
WAIT = 10  # seconds for a place
WAITING = 256  # requests of one client that wait for one kind of place


class Share:
    def __init__(self, places: int):
        self.places, self.users = asyncio.Semaphore(places), 0


class Places:
    def __init__(self, each: int, total: int | None = None):
        self.each, self.total = each, asyncio.Semaphore(total) if total else None
        self.of_client = {}

    @contextlib.asynccontextmanager
    async def of(self, client: str):
        """Holds a place for the client. Raises Problem when none is free in time."""
        mine = self.of_client.setdefault(client, Share(self.each))
        if mine.users >= self.each + WAITING:
            raise Problem("rate-limited", "too many requests of this client are waiting", retry_after=WAIT)
        mine.users += 1
        taken = []
        try:
            try:
                async with asyncio.timeout(WAIT):
                    for places in filter(None, (mine.places, self.total)):
                        await places.acquire()
                        taken.append(places)
            except TimeoutError:
                raise Problem("rate-limited", "too much at once", retry_after=WAIT / 2) from None
            yield
        finally:
            for places in taken:
                places.release()
            mine.users -= 1
            if not mine.users:
                del self.of_client[client]
