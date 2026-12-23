"""`waitFor(ms)` does not end before ms have passed on `time.perf_counter`.

asyncio runs a timer up to one resolution of its clock before it is due (15.6 ms on Windows), so one `asyncio.sleep` can
end early. Here the clock and the sleep are fakes: no time passes, and the sleep ends early by construction.
"""
from types import SimpleNamespace

from invisible_puppeteer import page

TICK = 0.015625


def test_wait_for_a_time_waits_again_after_a_sleep_that_ends_early(monkeypatch):
    now = [1000.0]
    slept = []

    async def ends_early(seconds, result=None):
        slept.append(seconds)
        now[0] += seconds - TICK / 4
        return result

    monkeypatch.setattr(page.time, "perf_counter", lambda: now[0])
    monkeypatch.setattr(page.time, "get_clock_info", lambda name: SimpleNamespace(resolution=TICK))
    monkeypatch.setattr(page.asyncio, "sleep", ends_early)

    waiting = page.Frame.waitFor(SimpleNamespace(), 100)
    try:
        waiting.send(None)
    except StopIteration:
        pass

    assert now[0] - 1000.0 >= 0.1
    assert slept[0] == 0.1
    assert all(seconds >= TICK for seconds in slept), "a sleep shorter than the clock's resolution spins the loop: %r" % slept
