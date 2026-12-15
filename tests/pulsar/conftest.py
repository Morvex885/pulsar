"""Поднять штатные компоненты до загрузки навыков."""

import pytest
from homeassistant.setup import async_setup_component


@pytest.fixture(autouse=True)
async def ha_core(hass):
    assert await async_setup_component(hass, "homeassistant", {})
