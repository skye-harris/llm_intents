"""SpecStream web search tool."""

import logging
from http import HTTPStatus
from typing import Any

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .base_web_search import SearchWebTool
from .const import (
    CONF_PROVIDER_API_KEYS,
    CONF_SPECSTREAM_MAX_HIGHLIGHTS,
    CONF_SPECSTREAM_NUM_RESULTS,
    PROVIDER_SPECSTREAM,
)

_LOGGER = logging.getLogger(__name__)

SPECSTREAM_SEARCH_URL = "https://api.specstream.ai/v1/web-search"


class SpecStreamSearchTool(SearchWebTool):
    """Tool for searching the web via the SpecStream web search API."""

    async def async_search(
        self,
        query: str,
        **kwargs: Any,
    ) -> list:
        """Call the tool."""
        provider_keys = self.config.get(CONF_PROVIDER_API_KEYS) or {}
        api_key = (provider_keys.get(PROVIDER_SPECSTREAM) or "").strip()
        num_results = int(self.config.get(CONF_SPECSTREAM_NUM_RESULTS, 5))
        max_highlights = max(
            1, min(4, int(self.config.get(CONF_SPECSTREAM_MAX_HIGHLIGHTS, 2)))
        )

        if not api_key:
            error_msg = "SpecStream API key not configured"
            raise RuntimeError(error_msg)

        session = async_get_clientsession(self.hass)
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        # passages=true returns the best passages read from each page, which
        # are sent to the model in place of the shorter snippet.
        params = {
            "q": query,
            "num": str(num_results),
            "speed": "fast",
            "passages": "true",
        }

        async with session.get(
            SPECSTREAM_SEARCH_URL,
            headers=headers,
            params=params,
        ) as resp:
            if resp.status != HTTPStatus.OK:
                error_msg = (
                    f"Web search received a HTTP {resp.status} error from SpecStream"
                )
                raise RuntimeError(error_msg)

            # The reply is an envelope: the search results are under "data".
            response_content = await resp.json()
            data = response_content.get("data") or {}
            results = []
            for source in (data.get("sources") or [])[0:num_results]:
                raw_highlights = [
                    str(text) for text in (source.get("highlights") or []) if text
                ][:max_highlights]
                cleaned_highlights = [
                    cleaned
                    for text in raw_highlights
                    if (cleaned := await self.cleanup_text(text))
                ]
                if cleaned_highlights:
                    content = "\n\n".join(cleaned_highlights)
                else:
                    content = await self.cleanup_text(source.get("snippet") or "")
                results.append(
                    {
                        "title": source.get("title", ""),
                        "content": content,
                        "url": source.get("url"),
                    }
                )
            return results
