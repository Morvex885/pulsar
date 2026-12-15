"""Воспроизведение через штатные действия Music Assistant."""

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError

from .sentences import async_action

MA = "music_assistant"
MEDIA = "media_player"
ASSIST = "assist_satellite"


class Music:
    def __init__(self, hass: HomeAssistant):
        self.hass = hass

    def state(self, entity: str | None) -> State | None:
        state = self.hass.states.get(entity) if entity else None
        return (
            state
            if state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
            else None
        )

    async def call(self, domain, service, context, *, response=False, **data):
        return await async_action(
            self.hass, domain, service, data, context, response=response
        )

    async def queue(self, player, context):
        result = await self.call(
            MA, "get_queue", context, response=True, entity_id=player
        )
        return (result or {}).get(player) or {}

    async def resume(self, player, context) -> bool:
        try:
            queue = await self.queue(player, context)
        except HomeAssistantError as exc:
            # В HA 2026.12 отсутствие очереди — отдельная ошибка get_queue.
            if exc.translation_key != "no_active_queue":
                raise
            return False
        if not queue.get("current_item"):
            return False
        await self.call(MEDIA, "media_play", context, entity_id=player)
        return True

    async def start(self, player, uri, context):
        await self.call(
            MA, "play_media", context, entity_id=player, media_id=uri, enqueue="replace"
        )
