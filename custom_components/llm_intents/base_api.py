"""Base API class, from which all others extend."""

import types
from collections.abc import Callable
from typing import ClassVar

import slugify as unicode_slug
from homeassistant.core import HomeAssistant
from homeassistant.helpers import llm
from homeassistant.helpers.llm import selector_serializer

from .base_tool import BaseTool
from .const import DOMAIN


class BaseAPI(llm.API):
    """Base class for API implementations."""

    _TOOLS_CONF_MAP: ClassVar[
        list[tuple[str | Callable[..., bool], type[BaseTool]]]
    ] = []
    _TOOL_DOMAIN: str = DOMAIN
    _API_PROMPT: str = ""

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict,
        name: str,
    ) -> None:
        """Initialize the API."""
        super().__init__(hass=hass, id=f"{unicode_slug.slugify(name)}", name=name)
        self.config = config

    def get_enabled_tools(self, llm_context: llm.LLMContext | None = None) -> list:
        """Get all enabled tools for this service."""
        config_data = self.config
        tools = []

        for key, tool_class in self._TOOLS_CONF_MAP or []:
            tool_enabled = False

            if isinstance(key, str):
                tool_enabled = config_data.get(key)

            elif isinstance(key, types.FunctionType):
                tool_enabled = key(config_data)

            if tool_enabled:
                tool_instance = tool_class(
                    config=config_data,
                    hass=self.hass,
                    tool_domain=self._TOOL_DOMAIN,
                    llm_context=llm_context,
                )
                tools = [*tools, tool_instance]

        return tools

    async def async_get_api_instance(
        self,
        llm_context: llm.LLMContext,
    ) -> llm.APIInstance:
        """Get API instance."""
        tools = self.get_enabled_tools(llm_context)

        prompt = []
        if tools:
            tool_prompts = "\n".join(
                tool.prompt_description for tool in tools if tool.prompt_description
            )

            prompt = [self._API_PROMPT]
            if tool_prompts:
                prompt.append(tool_prompts)

        return llm.APIInstance(
            api=self,
            api_prompt="\n\n".join(prompt),
            llm_context=llm_context,
            tools=tools,
            custom_serializer=selector_serializer,
        )
