"""Лайк относится к доказуемо текущему треку одной очереди MA."""

import asyncio
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.dt import parse_datetime, utcnow

from .const import entity_id, entry_for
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
    favorite_button: str | None
    event: str | None
    actions: dict[str, str]


def timestamp(state):
    if state is None or state.attributes.get("restored"):
        return None
    stamp = parse_datetime(state.state)
    return stamp if stamp and stamp.tzinfo is not None else None


class Ratings:
    def __init__(self, music: "MusicSetup", entry: ConfigEntry):
        self.music = music
        self.hass = music.hass
        self.entry = entry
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
            now = asyncio.get_running_loop().time()
            if self.busy or now < self.until:
                return
            self.busy = True
            self.until = now + DEDUP_SECONDS
            self.entry.async_create_background_task(
                self.hass,
                self.handle(state.entity_id, event.context),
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

    async def handle(self, source, context):
        try:
            stations = self.music.rating_stations()
            target = next((row for row in stations if row.event == source), None)
            if target is None:
                return
            liked = False
            with suppress(HomeAssistantError, TimeoutError):
                liked = await self.press(stations, target, context)
            if not liked:
                # После запроса к MA источник или его сервисы могли измениться.
                target = next(
                    (row for row in self.music.rating_stations() if row.event == source),
                    None,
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

    async def press(self, stations, target, context):
        """True только после фактического вызова связанной кнопки."""
        state = self.music.state(target.player)
        if not state or state.state != "playing":
            return False
        initial = self.queue_identity(
            target, await self.music.queue(target.player, context)
        )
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
        # get_queue и button.press не атомарны. Наблюдаемая смена трека до нажатия — отказ.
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
        if self.playing(stations) != playing:
            return False
        button = entry_for(self.hass, leader.favorite_button)
        player = entry_for(self.hass, leader.player_id)
        if (
            not button
            or not player
            or button.disabled
            or not player.device_id
            or button.device_id != player.device_id
            or button.platform != MA
            or button.translation_key != "favorite_now_playing"
        ):
            return False
        state = self.hass.states.get(button.entity_id)
        if not state or state.state == STATE_UNAVAILABLE:
            return False
        await self.music.call("button", "press", context, entity_id=button.entity_id)
        return True

    def playing(self, stations):
        return {
            row.player
            for row in stations
            if (state := self.music.state(row.player)) and state.state == "playing"
        }

    async def feedback(self, row, action, context, **data):
        if self.music.options.get("feedback") and (name := row.actions.get(action)):
            with suppress(HomeAssistantError, TimeoutError):
                await self.music.call("esphome", name, context, **data)
