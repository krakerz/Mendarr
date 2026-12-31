import pytest

from mendarr.worker import pagestate

NAVIGATING = "Page.content: Unable to retrieve content because the page is navigating and changing the content."


class FakePage:
    url = "https://example.org/"

    def __init__(self, *results):
        self.results = list(results)
        self.calls = 0

    async def title(self):
        return "title"

    async def content(self):
        self.calls += 1
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    async def wait_for_load_state(self, state, timeout=None):
        pass


class FakeContext:
    async def cookies(self, urls):
        return []


class FakeTracker:
    def status(self):
        return 200

    async def headers(self):
        return {}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    async def sleep(_delay):
        pass

    monkeypatch.setattr(pagestate.asyncio, "sleep", sleep)


async def snap(page):
    return await pagestate.snapshot(page, FakeContext(), FakeTracker())


async def test_content_retried_after_navigating_error():
    page = FakePage(Exception(NAVIGATING), "<html>ok</html>")
    assert (await snap(page)).html == "<html>ok</html>"
    assert page.calls == 2


async def test_content_other_error_raised_at_once():
    page = FakePage(Exception("Target closed"), "<html>ok</html>")
    with pytest.raises(Exception, match="Target closed"):
        await snap(page)
    assert page.calls == 1


async def test_content_gives_up_after_three_navigating_errors():
    page = FakePage(*[Exception(NAVIGATING) for _ in range(pagestate.CONTENT_TRIES)])
    with pytest.raises(Exception, match="page is navigating"):
        await snap(page)
    assert page.calls == 3
