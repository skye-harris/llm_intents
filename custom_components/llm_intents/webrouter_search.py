"""WebRouter web search tool."""

import asyncio
import importlib
import logging
from typing import Any

from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant

from .base_web_search import SearchWebTool
from .const import CONF_WEBROUTER_NUM_RESULTS, DOMAIN

_LOGGER = logging.getLogger(__name__)

WEBROUTER_TIMEOUT = 10.0
WEBROUTER_MAX_CONTENT = 500

_ROUTER_KEY = "webrouter_router"
_LOCK_KEY = "webrouter_lock"


async def _async_get_router(hass: HomeAssistant) -> Any:
    """
    Return the shared keyless WebRouter, building it on first use.

    One router is kept for Home Assistant's lifetime, so WebRouter's
    per-provider cooldowns carry across searches. It is closed on shutdown.
    """
    data = hass.data.setdefault(DOMAIN, {})
    lock = data.setdefault(_LOCK_KEY, asyncio.Lock())
    async with lock:
        router = data.get(_ROUTER_KEY)
        if router is None:
            module = await hass.async_add_import_executor_job(
                importlib.import_module, "web_router"
            )
            # use_environment=False: provider API keys in the environment are
            # never read, so every search stays keyless.
            router = module.AsyncWebRouter(use_environment=False)
            data[_ROUTER_KEY] = router

            async def _async_close(_event: Event) -> None:
                await router.aclose()

            hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _async_close)
        return router


class WebRouterSearchTool(SearchWebTool):
    """Keyless web search through WebRouter."""

    async def async_search(
        self,
        query: str,
        **kwargs: Any,
    ) -> list:
        """Call the tool."""
        num_results = int(self.config.get(CONF_WEBROUTER_NUM_RESULTS, 5))
        router = await _async_get_router(self.hass)
        response = await router.search(
            query,
            max_results=num_results,
            timeout=WEBROUTER_TIMEOUT,
            data_apis=False,
        )

        results = []
        for result in response.results:
            if not result.url:
                continue
            content = (
                result.description or (result.content or "")[:WEBROUTER_MAX_CONTENT]
            )
            results.append(
                {
                    "title": result.title or "",
                    "content": await self.cleanup_text(content),
                    "url": result.url,
                }
            )
            if len(results) >= num_results:
                break
        return results
