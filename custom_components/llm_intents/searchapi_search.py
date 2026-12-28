"""SearchApi web search tool."""

import logging
from http import HTTPStatus
from typing import Any

from aiohttp import ClientError, ClientTimeout
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .base_web_search import SearchWebTool
from .const import (
    CONF_PROVIDER_API_KEYS,
    CONF_SEARCHAPI_COUNTRY_CODE,
    CONF_SEARCHAPI_NUM_RESULTS,
    PROVIDER_SEARCHAPI,
)

_LOGGER = logging.getLogger(__name__)

SEARCHAPI_SEARCH_URL = "https://www.searchapi.io/api/v1/search"
# Covers the whole request, including reading the body.
SEARCHAPI_TIMEOUT_SECONDS = 8
# SearchApi reports a search without results through its "error" field.
SEARCHAPI_NO_RESULTS = "Google didn't return any results."
GOOGLE_REDIRECT_PREFIX = "https://www.google.com/goto?"


class SearchApiSearchTool(SearchWebTool):
    """Tool for searching Google via SearchApi."""

    async def async_search(
        self,
        query: str,
        **kwargs: Any,
    ) -> list:
        """Call the tool."""
        provider_keys = self.config.get(CONF_PROVIDER_API_KEYS) or {}
        api_key = (provider_keys.get(PROVIDER_SEARCHAPI) or "").strip()
        num_results = int(self.config.get(CONF_SEARCHAPI_NUM_RESULTS, 5))
        country_code = self.config.get(CONF_SEARCHAPI_COUNTRY_CODE)

        if not api_key:
            error_msg = "SearchApi API key not configured"
            raise RuntimeError(error_msg)
        if not (api_key.isascii() and api_key.isprintable()):
            error_msg = "SearchApi API key contains invalid characters"
            raise RuntimeError(error_msg)

        params = {"engine": "google", "q": query}
        if country_code:
            params["gl"] = country_code

        session = async_get_clientsession(self.hass)
        try:
            async with session.get(
                SEARCHAPI_SEARCH_URL,
                headers={
                    "Accept": "application/json",
                    "Authorization": f"Bearer {api_key}",
                },
                params=params,
                timeout=ClientTimeout(total=SEARCHAPI_TIMEOUT_SECONDS),
            ) as resp:
                if resp.status != HTTPStatus.OK:
                    error_msg = (
                        f"Web search received a HTTP {resp.status} error from SearchApi"
                    )
                    if resp.status == HTTPStatus.UNAUTHORIZED:
                        error_msg += ", check the configured API key"
                    raise RuntimeError(error_msg)
                response_content = await resp.json()
        except TimeoutError:
            error_msg = f"SearchApi did not answer in {SEARCHAPI_TIMEOUT_SECONDS}s"
            raise RuntimeError(error_msg) from None
        except ClientError as err:
            error_msg = f"Could not read a reply from SearchApi ({type(err).__name__})"
            raise RuntimeError(error_msg) from None
        except ValueError:
            error_msg = "SearchApi returned a reply that is not valid JSON"
            raise RuntimeError(error_msg) from None

        return await self._parse_results(response_content, num_results)

    async def _parse_results(self, response_content: Any, num_results: int) -> list:
        """Keep only the text fields the LLM needs, or raise on a failed search."""
        if not isinstance(response_content, dict):
            response_content = {}
        metadata = response_content.get("search_metadata")
        status = metadata.get("status") if isinstance(metadata, dict) else None
        error = response_content.get("error")
        if status != "Success" or error not in (None, "", SEARCHAPI_NO_RESULTS):
            error_msg = "SearchApi answered HTTP 200, but the search did not succeed"
            raise RuntimeError(error_msg)

        sources = response_content.get("organic_results") or []
        results = []
        for source in sources if isinstance(sources, list) else [sources]:
            url = source.get("link") if isinstance(source, dict) else None
            if not url or not isinstance(url, str):
                continue

            title = str(source.get("title") or url)
            domain = source.get("domain")
            # Google often returns a redirect link that hides the site, so name
            # the site in the title for the LLM to be able to cite it.
            if domain and url.startswith(GOOGLE_REDIRECT_PREFIX):
                title = f"{title} ({domain})"
            result = {
                "title": title,
                "content": await self.cleanup_text(str(source.get("snippet") or "")),
                "url": url,
            }
            if source.get("date"):
                result["date"] = str(source["date"])
            results.append(result)

        if sources and not results:
            error_msg = "SearchApi returned results in an unexpected format"
            raise RuntimeError(error_msg)
        return results[:num_results]
