"""One repeated reading shared by every open stream, so ten tabs cost the server what one does."""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Generic, TypeVar

T = TypeVar("T")


class Feed(Generic[T]):
    """Reads every ``every`` seconds while anyone listens, and wakes a listener only for a change or its own next tick."""

    def __init__(self, read: Callable[[], Awaitable[T]], every: float) -> None:
        self.loop = asyncio.get_running_loop()
        self.ticks = 0
        self.latest: T | None = None
        self._read = read
        self._every = every
        self._asked = self._answered = 0
        self._listeners: dict[asyncio.Event, float] = {}
        self._task: asyncio.Task[None] | None = None
        self._error: Exception | None = None

    async def read(self) -> T | None:
        """A reading made now, or a newer one that overtook it."""
        self._asked += 1
        asked = self._asked
        reading = await self._read()
        if asked > self._answered:
            self._answered = asked
            if reading != self.latest:
                self.latest = reading
                for event in self._listeners:
                    event.set()
        return self.latest

    async def _run(self) -> None:
        try:
            while True:
                await asyncio.sleep(self._every)
                await self.read()
                self.ticks += 1
                for event, due in self._listeners.items():
                    if self.ticks >= due:
                        event.set()
        except Exception as exc:
            self._error = exc
            for event in self._listeners:
                event.set()

    @contextmanager
    def listen(self) -> Iterator[Callable[[float], Awaitable[None]]]:
        """Gives ``wait(tick)``: returns on a change or at that tick, and raises what stopped the readings."""
        event = asyncio.Event()

        async def wait(tick: float) -> None:
            self._listeners[event] = tick
            if self.ticks < tick:
                await event.wait()
            event.clear()
            if self._error is not None:
                raise self._error

        self._listeners[event] = math.inf
        if self._task is None or self._task.done():
            self._error = None
            self._task = asyncio.create_task(self._run())
        try:
            yield wait
        finally:
            del self._listeners[event]
            if not self._listeners and self._task is not None:
                self._task.cancel()
                self._task = None
