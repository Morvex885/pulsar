"""Сверка порядка двух активных фраз со слотами Assist в ESPHome."""

from dataclasses import replace

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_RESTORED
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .speaker_api import stations


async def _check(hass: HomeAssistant, device: str, runtime, client) -> None:
    from homeassistant.components import assist_satellite

    # После очереди событий станция могла отключиться, сменить запись или клиент.
    row = stations(hass).get(device)
    if not row or not row["available"] or row["runtime"] is not runtime or runtime.client is not client:
        return
    component = hass.data.get(assist_satellite.DATA_COMPONENT)
    entity = component.get_entity(row["satellite_id"]) if component else None
    selector = getattr(entity, "get_wake_word_entity", None)
    if not callable(selector):
        return
    config = entity.async_get_configuration()
    active = config.active_wake_words
    if config.max_active_wake_words != 2 or len(active) != 2 or active[0] == active[1]:
        return
    # Нельзя угадывать отсутствующий слот, включать или отключать модели.
    # Меняем только порядок тех же двух слов при точном обратном соответствии.
    labels = {word.id: word.wake_word for word in config.available_wake_words}
    if labels.get(active[0]) == labels.get(active[1]):
        return
    for index, word in enumerate(reversed(active)):
        if not (entity_id := selector(index)) or not (state := hass.states.get(entity_id)):
            return
        if state.attributes.get(ATTR_RESTORED) or state.state != labels.get(word):
            return

    from aioesphomeapi import APIConnectionError

    try:
        await entity.async_set_configuration(replace(config, active_wake_words=active[::-1]))
    except (APIConnectionError, HomeAssistantError, TimeoutError):
        # При восстановлении связи станция снова отдаст конфигурацию.
        return


class WakeWords:
    """По одной подписке на доступную станцию из инвентаря Pulsar."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self._watched = {}

    @callback
    def watch(self, devices: dict[str, dict]) -> None:
        for device, (runtime, remove) in list(self._watched.items()):
            row = devices.get(device)
            if not row or not row["available"] or row["runtime"] is not runtime:
                remove()
                del self._watched[device]
        for device, row in devices.items():
            if device in self._watched or not row["available"]:
                continue
            runtime = row["runtime"]
            register = getattr(
                runtime, "async_register_assist_satellite_config_updated_callback", None,
            )
            if callable(register):
                self._watched[device] = runtime, self._subscribe(device, runtime, register)

    def _subscribe(self, device, runtime, register):
        task = None

        @callback
        def changed(config=None):
            nonlocal task
            if config is not None and len(config.active_wake_words) != 2:
                return
            # Дождаться обновления обоих селекторов, не зациклиться на собственном ответе.
            if task is None or task.done():
                task = self.entry.async_create_background_task(
                    self.hass, _check(self.hass, device, runtime, runtime.client),
                    "Pulsar Assist wake words", eager_start=False,
                )

        unsubscribe = register(changed)
        changed()

        def remove():
            unsubscribe()
            task.cancel()

        return remove
