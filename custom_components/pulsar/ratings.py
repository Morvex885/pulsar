"""Лайк относится к доказуемо текущему треку одной очереди MA."""

import asyncio
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.dt import parse_datetime, utcnow

from .const import entity_id
from .music import MA

if TYPE_CHECKING:
    from .music_setup import MusicSetup

DEDUP_SECONDS = 2.5


@dataclass(slots=True)
class RatingStation:
    player_id: str | None
    player: str | None
    config_entry: str | None
    ma_id: str | None
    event: str | None
    actions: dict[str, str]


def timestamp(state):
    if state is None or state.attributes.get("restored"):
        return None
    stamp = parse_datetime(state.state)
    return stamp if stamp and stamp.tzinfo is not None else None


class Ratings:
    def __init__(self, music: "MusicSetup"):
        self.music = music
        self.hass = music.hass
        self.entry = music.entry
        self.busy = False
        self.until = 0.0

    def subscribe(self, bindings: Callable[[], Iterable[str]]) -> None:
        now = utcnow()
        # HA публикует время event с точностью до миллисекунд.
        started = now.replace(microsecond=now.microsecond // 1000 * 1000)
        last = {}
        bound = {}
        unsubscribe = None

        @callback
        def received(event):
            state = event.data["new_state"]
            if not (stamp := timestamp(state)):
                return
            binding = bound.get(event.data["entity_id"])
            if (
                binding is None
                or stamp < started
                or (binding in last and stamp <= last[binding])
            ):
                return
            last[binding] = stamp
            if state.attributes.get("event_type") != "like":
                return
            now = monotonic()
            if self.busy or now < self.until or not self.music.current():
                return
            stations = self.music.rating_stations()
            target = next((row for row in stations if row.event == state.entity_id), None)
            if target is None:
                return
            player = self.music.state(target.player)
            uri = player.attributes.get("media_content_id") if player and player.state == "playing" else None
            self.busy = True
            self.until = now + DEDUP_SECONDS
            self.entry.async_create_background_task(
                self.hass,
                self.handle(stations, target, binding, uri, event.context),
                f"Pulsar like from {state.entity_id}",
            )

        @callback
        def track():
            nonlocal unsubscribe, bound
            current = {
                entity: binding
                for binding in bindings()
                if (entity := entity_id(self.hass, binding))
            }
            if current == bound:
                return
            if unsubscribe is not None:
                unsubscribe()
            bound = current
            for entity, binding in bound.items():
                if stamp := timestamp(self.hass.states.get(entity)):
                    last[binding] = max(last.get(binding, stamp), stamp)
            unsubscribe = (
                async_track_state_change_event(self.hass, list(bound), received)
                if bound
                else None
            )

        @callback
        def registry_changed(event):
            if event.data["entity_id"].startswith(("event.", "assist_satellite.")):
                track()

        @callback
        def config_changed(_change, entry):
            if entry.domain == "esphome":
                track()

        @callback
        def device_changed(_event):
            track()

        @callback
        def cleanup():
            if unsubscribe is not None:
                unsubscribe()

        self.entry.async_on_unload(cleanup)
        self.entry.async_on_unload(
            self.hass.bus.async_listen(
                er.EVENT_ENTITY_REGISTRY_UPDATED, registry_changed
            )
        )
        self.entry.async_on_unload(
            self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, device_changed)
        )
        self.entry.async_on_unload(
            async_dispatcher_connect(self.hass, SIGNAL_CONFIG_ENTRY_CHANGED, config_changed)
        )
        track()

    async def handle(self, stations, target, binding, uri, context):
        try:
            liked = False
            if uri and self.music.current():
                with suppress(HomeAssistantError, TimeoutError):
                    liked = await self.favorite(stations, target, binding, uri, context)
            source = entity_id(self.hass, binding)
            if not source or not self.music.current():
                return
            target = next(
                (row for row in self.music.rating_stations() if row.event == source), None
            )
            if target is None:
                return
            await self.feedback(
                target, "led_show", context, effect="",
                color="#00FF44" if liked else "#FFAA00", seconds=2,
            )
            if liked:
                await self.feedback(target, "clock_show_face", context, face="Love", seconds=2)
        finally:
            self.busy = False

    def queue_identity(self, row, queue):
        state = self.music.state(row.player)
        item = queue.get("current_item") or {}
        if (
            not state
            or state.state != "playing"
            or (item.get("media_item") or {}).get("media_type") != "track"
        ):
            return None
        item_id = item.get("queue_item_id")
        if not item_id:
            return None
        if queue_id := queue.get("queue_id"):
            return row.config_entry, queue_id, item_id
        # Старый ответ без queue_id: группа должна называть своего ведущего и этот плеер.
        members = tuple(state.attributes.get("group_members") or ())
        if members and row.player in members:
            return row.config_entry, members, item_id
        return None

    @staticmethod
    def leader(stations, identity):
        entry_id, key, _ = identity
        if isinstance(key, tuple):
            return next(
                (
                    row
                    for row in stations
                    if row.player == key[0] and row.config_entry == entry_id
                ),
                None,
            )
        return next(
            (
                row
                for row in stations
                if row.ma_id == key and row.config_entry == entry_id
            ),
            None,
        )

    async def favorite(self, stations, target, binding, uri, context):
        queue = await self.music.queue(target.player, context)
        item = (queue.get("current_item") or {}).get("media_item") or {}
        if item.get("uri") != uri:
            return False
        initial = self.queue_identity(target, queue)
        if (
            not initial
            or not (leader := self.leader(stations, initial))
            or not leader.player
        ):
            return False
        playing = self.playing(stations)
        if target.player not in playing:
            return False
        for row in stations:
            if row.player in playing and row is not target and row is not leader:
                current = self.queue_identity(
                    row, await self.music.queue(row.player, context)
                )
                if initial != current:
                    return False
        # Пока проверяли группу, ведущий мог сменить трек.
        latest = self.queue_identity(
            leader, await self.music.queue(leader.player, context)
        )
        if initial != latest:
            return False
        # Ведомый мог перейти на свою очередь, не переставая играть.
        if target is not leader and initial != self.queue_identity(
            target, await self.music.queue(target.player, context)
        ):
            return False
        # Ответ очереди может отставать от состояния целевого плеера в HA.
        player = self.music.state(target.player)
        if not player or player.attributes.get("media_content_id") != uri:
            return False
        current = self.music.rating_stations()
        if (
            not self.music.current()
            or entity_id(self.hass, binding) != target.event
            or target not in current
            or self.leader(current, initial) != leader
            or self.playing(current) != playing
        ):
            return False
        server = self.hass.config_entries.async_get_entry(leader.config_entry)
        if not server or server.domain != MA or server.state is not ConfigEntryState.LOADED:
            return False

        from music_assistant_client.exceptions import MusicAssistantClientException
        from music_assistant_models.errors import MusicAssistantError

        # Кнопка favorite_now_playing выбрала бы трек заново уже на сервере MA.
        try:
            async with asyncio.timeout(10):
                await server.runtime_data.mass.music.add_item_to_favorites(uri)
        except (MusicAssistantClientException, MusicAssistantError, OSError):
            return False
        return True

    def playing(self, stations):
        return {
            row.player
            for row in stations
            if (state := self.music.state(row.player)) and state.state == "playing"
        }

    async def feedback(self, row, action, context, **data):
        if self.music.current() and self.music.options.get("feedback") and (name := row.actions.get(action)):
            with suppress(HomeAssistantError, TimeoutError):
                await self.music.call("esphome", name, context, **data)
