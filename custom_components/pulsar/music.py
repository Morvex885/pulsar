"""Воспроизведение через штатные действия Music Assistant."""

from homeassistant.components import conversation
from homeassistant.components.homeassistant.const import DATA_EXPOSED_ENTITIES
from homeassistant.components.media_player.const import (
    ATTR_MEDIA_CONTENT_ID,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.const import ATTR_SUPPORTED_FEATURES, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError

from .sentences import async_action, async_can_read

MA = "music_assistant"
MEDIA = "media_player"
ASSIST = "assist_satellite"

_SEEK_STATES = (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED, MediaPlayerState.IDLE)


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

    async def _current_queue(self, player: str, context: Context) -> dict:
        try:
            return await self.queue(player, context)
        except HomeAssistantError as exc:
            # В HA 2026.12 отсутствие очереди — отдельная ошибка get_queue.
            if exc.translation_key != "no_active_queue":
                raise
            return {}

    def _exposed(self, entity_id: str) -> bool:
        exposure = self.hass.data.get(DATA_EXPOSED_ENTITIES)
        return bool(exposure and exposure.async_get_should_expose(conversation.DOMAIN, entity_id))

    async def _can_access(self, player: str, context: Context) -> bool:
        return await async_can_read(self.hass, context, player) and self._exposed(player)

    def _seek_error(self, state: State | None) -> str | None:
        if not state or state.state not in _SEEK_STATES:
            return "no_track"
        if not state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) & MediaPlayerEntityFeature.SEEK:
            return "no_seek"
        if not state.attributes.get("active_queue") or not state.attributes.get(ATTR_MEDIA_CONTENT_ID):
            return "no_track"
        return None

    async def restart(self, before: State, queue: dict, context: Context) -> str:
        player = before.entity_id
        after = self.state(player)
        if error := self._seek_error(after):
            return error
        queue_id = before.attributes["active_queue"]
        uri = before.attributes[ATTR_MEDIA_CONTENT_ID]
        current = queue.get("current_item") or {}
        media = current.get("media_item") or {}
        # При синхронизации queue_id принадлежит общей очереди, а не выбранной колонке.
        # Не перематываем, если за время чтения сменился источник или трек.
        if (
            after.attributes.get("active_queue") != queue_id
            or after.attributes.get(ATTR_MEDIA_CONTENT_ID) != uri
            or queue.get("queue_id") != queue_id
            or queue.get("active") is not True
            or queue.get("current_index") is None
            or not current.get("queue_item_id")
            or media.get("media_type") != MediaType.TRACK
            or media.get("uri") != uri
        ):
            return "no_track"
        if (current.get("duration") or 0) <= 0:
            return "no_seek"

        await self.call(MEDIA, "media_seek", context, entity_id=player, seek_position=0)
        return "done"

    async def start(self, player, uri, context, *, username: str | None = None):
        data = {"entity_id": player, "media_id": uri, "enqueue": "replace"}
        if username is not None:
            data["username"] = username
        await self.call(MA, "play_media", context, **data)
