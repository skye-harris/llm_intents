"""Tests for the WebRouter web search tool."""

import sys
import types
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from homeassistant.core import HomeAssistant

from custom_components.llm_intents.const import CONF_WEBROUTER_NUM_RESULTS, DOMAIN
from custom_components.llm_intents.webrouter_search import (
    _ROUTER_KEY,
    WEBROUTER_TIMEOUT,
    WebRouterSearchTool,
    _async_get_router,
)


class _FakeRouter:
    """Stand-in for web_router.AsyncWebRouter that records its calls."""

    instances: ClassVar[list["_FakeRouter"]] = []

    def __init__(self, **kwargs: Any) -> None:
        self.init_kwargs = kwargs
        self.searches: list[tuple[str, dict]] = []
        self.results: list = []
        self.error: Exception | None = None
        self.closed = False
        _FakeRouter.instances.append(self)

    async def search(self, query: str, **kwargs: Any) -> SimpleNamespace:
        self.searches.append((query, kwargs))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(provider="fake", results=self.results)

    async def aclose(self) -> None:
        self.closed = True


def _result(
    url: str, title: str = "", description: str = "", content: str = ""
) -> SimpleNamespace:
    return SimpleNamespace(
        url=url, title=title, description=description, content=content
    )


@pytest.fixture
def fake_web_router(monkeypatch: pytest.MonkeyPatch) -> type[_FakeRouter]:
    """Install a fake web_router module."""
    _FakeRouter.instances = []
    module = types.ModuleType("web_router")
    module.AsyncWebRouter = _FakeRouter  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "web_router", module)
    return _FakeRouter


@pytest.fixture
def tool(hass: HomeAssistant) -> WebRouterSearchTool:
    """Create a WebRouterSearchTool instance."""
    return WebRouterSearchTool({CONF_WEBROUTER_NUM_RESULTS: 2}, hass)


def _prime(hass: HomeAssistant, fake: type[_FakeRouter], results: list) -> None:
    """Build the shared router up front and give it results."""
    router = fake()
    router.results = results
    hass.data.setdefault(DOMAIN, {})[_ROUTER_KEY] = router


async def test_webrouter_search_is_keyless(
    hass: HomeAssistant,
    tool: WebRouterSearchTool,
    fake_web_router: type[_FakeRouter],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The router never reads provider keys from the environment."""
    monkeypatch.setenv("TAVILY_API_KEY", "fake")
    monkeypatch.setenv("NIMBLE_API_KEY", "fake")
    await tool.async_search("home assistant")

    router = fake_web_router.instances[0]
    assert router.init_kwargs == {"use_environment": False}
    assert router.searches == [
        (
            "home assistant",
            {"max_results": 2, "timeout": WEBROUTER_TIMEOUT, "data_apis": False},
        )
    ]


async def test_webrouter_search_maps_results(
    hass: HomeAssistant,
    tool: WebRouterSearchTool,
    fake_web_router: type[_FakeRouter],
) -> None:
    """Results map onto title/content/url, skip missing URLs and are capped."""
    _prime(
        hass,
        fake_web_router,
        [
            _result("https://a.example", "A", description="<b>about</b>  a"),
            _result("", "no url", description="dropped"),
            _result("https://b.example", content="x" * 900),
            _result("https://c.example", "C", description="over the cap"),
        ],
    )
    results = await tool.async_search("q")

    assert results == [
        {"title": "A", "content": "about a", "url": "https://a.example"},
        {"title": "", "content": "x" * 500, "url": "https://b.example"},
    ]


async def test_webrouter_router_is_shared(
    hass: HomeAssistant,
    tool: WebRouterSearchTool,
    fake_web_router: type[_FakeRouter],
) -> None:
    """One router serves every search, so provider cooldowns carry over."""
    other = WebRouterSearchTool({CONF_WEBROUTER_NUM_RESULTS: 2}, hass)
    await tool.async_search("one")
    await other.async_search("two")

    assert len(fake_web_router.instances) == 1
    assert [q for q, _ in fake_web_router.instances[0].searches] == ["one", "two"]


async def test_webrouter_router_closed_on_stop(
    hass: HomeAssistant,
    tool: WebRouterSearchTool,
    fake_web_router: type[_FakeRouter],
) -> None:
    """The shared router is closed when Home Assistant stops."""
    await tool.async_search("q")
    await hass.async_stop(force=True)

    assert fake_web_router.instances[0].closed


async def test_webrouter_error_becomes_tool_error(
    hass: HomeAssistant,
    tool: WebRouterSearchTool,
    fake_web_router: type[_FakeRouter],
) -> None:
    """A failed search is reported like any other provider failure."""
    _prime(hass, fake_web_router, [])
    fake_web_router.instances[0].error = RuntimeError("all providers failed")

    with pytest.raises(RuntimeError, match="all providers failed"):
        await tool.async_search("q")


async def test_webrouter_real_router_ignores_env_keys(
    hass: HomeAssistant,
    tool: WebRouterSearchTool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the real package, the shared router is built keyless."""
    pytest.importorskip("web_router")
    monkeypatch.setenv("TAVILY_API_KEY", "fake")
    monkeypatch.setenv("NIMBLE_API_KEY", "fake")
    router = await _async_get_router(hass)
    try:
        assert router.use_environment is False
    finally:
        await router.aclose()
