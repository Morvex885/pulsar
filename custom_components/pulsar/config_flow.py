"""Одна запись на дом, независимо от количества обнаруженных спутников."""

import probatio as p
from homeassistant.config_entries import ConfigFlow
from homeassistant.loader import async_get_integration

from .const import DOMAIN, NAME, NOTIFIED_VERSION


class PulsarConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1
    MINOR_VERSION = 2

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self.async_step_confirm(user_input)

    async def async_step_zeroconf(self, discovery_info):
        if discovery_info.properties.get("project_name") != "pulsar.satellite":
            return self.async_abort(reason="not_pulsar")
        return await self.async_step_user()

    async def async_step_confirm(self, user_input=None):
        if user_input is None:
            return self.async_show_form(step_id="confirm", data_schema=p.Schema({}))
        version = (await async_get_integration(self.hass, DOMAIN)).version
        return self.async_create_entry(
            title=NAME, data={NOTIFIED_VERSION: version}, options={}
        )
