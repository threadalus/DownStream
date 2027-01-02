"""One reader serves every open live stream."""

import asyncio

from downstream.web import live


class Readings:
    def __init__(self):
        self.value, self.count = "a", 0

    async def __call__(self):
        self.count += 1
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


async def test_ten_pages_cost_one_reading_a_tick_and_each_hears_a_change_once():
    readings = Readings()
    feed = live.Feed(readings, 0.01)
    heard = []

    async def page():
        with feed.listen() as wait:
            await feed.read()
            seen = [feed.latest]
            while feed.ticks < 20:
                await wait(20)
                if feed.latest != seen[-1]:
                    seen.append(feed.latest)
            heard.append(seen)

    pages = [asyncio.create_task(page()) for _ in range(10)]
    while feed.ticks < 5:
        await asyncio.sleep(0.005)
    readings.value = "b"
    await asyncio.gather(*pages)
    assert heard == [["a", "b"]] * 10
    assert readings.count <= 10 + 21  # one for each page that opened, then one a tick for all ten
    count = readings.count
    await asyncio.sleep(0.05)
    assert readings.count == count  # no page open: nothing is read


async def test_a_page_with_nothing_new_sleeps_until_its_own_tick():
    feed = live.Feed(Readings(), 0.001)
    with feed.listen() as wait:
        await feed.read()
        await wait(feed.ticks)  # the first reading woke it
        woken = feed.ticks + 15
        await wait(woken)
        assert feed.ticks == woken


async def test_a_failed_reading_reaches_every_page_and_the_next_page_starts_again():
    readings = Readings()
    feed = live.Feed(readings, 0.005)

    async def page():
        with feed.listen() as wait:
            await feed.read()
            while True:
                await wait(10_000)

    pages = [asyncio.create_task(page()) for _ in range(3)]
    while feed.ticks < 2:
        await asyncio.sleep(0.005)
    readings.value = OSError("state.db")
    assert [type(r) for r in await asyncio.gather(*pages, return_exceptions=True)] == [OSError] * 3
    readings.value = "back"
    with feed.listen() as wait:
        assert await feed.read() == "back"
        await wait(feed.ticks + 2)


async def test_a_slow_reading_never_replaces_a_newer_one():
    gates = [asyncio.Event(), asyncio.Event()]
    order = iter(enumerate(gates))

    async def read():
        number, gate = next(order)
        await gate.wait()
        return number

    feed = live.Feed(read, 60)
    slow, quick = asyncio.create_task(feed.read()), asyncio.create_task(feed.read())
    await asyncio.sleep(0)
    gates[1].set()
    assert await quick == 1
    gates[0].set()
    assert await slow == 1 == feed.latest
