"""Firecrawl web search tool."""

import logging
from http import HTTPStatus
from typing import Any

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .base_web_search import SearchWebTool
from .const import (
    CONF_FIRECRAWL_NUM_RESULTS,
    CONF_PROVIDER_API_KEYS,
    PROVIDER_FIRECRAWL,
)

_LOGGER = logging.getLogger(__name__)

FIRECRAWL_SEARCH_URL = "https://api.firecrawl.dev/v2/search"


class FirecrawlSearchTool(SearchWebTool):
    """Firecrawl web search tool. A key is optional."""

    async def async_search(
        self,
        query: str,
        **kwargs: Any,
    ) -> list:
        """Call the tool."""
        provider_keys = self.config.get(CONF_PROVIDER_API_KEYS) or {}
        api_key = (provider_keys.get(PROVIDER_FIRECRAWL) or "").strip()
        num_results = int(self.config.get(CONF_FIRECRAWL_NUM_RESULTS, 5))

        session = async_get_clientsession(self.hass)
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        async with session.post(
            FIRECRAWL_SEARCH_URL,
            headers=headers,
            json={"query": query, "limit": num_results},
            # Do not follow redirects with the Authorization header attached.
            allow_redirects=False,
        ) as resp:
            if resp.status != HTTPStatus.OK:
                error_msg = (
                    f"Web search received a HTTP {resp.status} error from Firecrawl"
                )
                raise RuntimeError(error_msg)

            response_content = await resp.json()
            data = response_content.get("data") or {}
            items = data.get("web", []) if isinstance(data, dict) else data
            results = []
            for result in items[0:num_results]:
                content = result.get("description") or ""
                content = await self.cleanup_text(content)
                results.append(
                    {
                        "title": result.get("title", ""),
                        "content": content,
                        "url": result.get("url"),
                    }
                )
            return results
