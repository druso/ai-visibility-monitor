"""A waiting line in front of slow work that a stranger can ask for: so many at once, so many waiting, and whoever comes
next is told to try again. The work runs in worker threads of its own, never in those of the MCP tools."""
from contextlib import asynccontextmanager, contextmanager

import anyio
import anyio.to_thread


class Busy(RuntimeError):
    """The line is full: try again shortly."""


class Line:
    def __init__(self, at_once, waiting):
        self.places, self.taken = at_once + waiting, 0
        self._threads = anyio.CapacityLimiter(at_once)

    @contextmanager
    def place(self):
        """A place in the line for as long as the block runs. Raises Busy when there is none."""
        if self.taken >= self.places:
            raise Busy
        self.taken += 1
        try:
            yield
        finally:
            self.taken -= 1

    @asynccontextmanager
    async def turn(self):
        """A place in the line, then the block runs once its turn comes. For work that awaits; run() is for a function
        that blocks. Raises Busy."""
        with self.place():
            async with self._threads:
                yield

    async def run(self, fn, *args):
        """fn(*args) in one of the line's threads, once one is free."""
        return await anyio.to_thread.run_sync(fn, *args, limiter=self._threads)
