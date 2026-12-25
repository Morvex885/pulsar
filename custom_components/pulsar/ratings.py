"""Лайк относится к доказуемо текущему треку одной очереди MA."""

import asyncio
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from time import monotonic
from typing import TYPE_CHECKING

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components.conversation import ConversationInput
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util.dt import parse_datetime, utcnow

from .const import entity_id
from .sentences import async_can_read
from .speaker_api import SpeakerError, active_station, current_profile
from .speaker_tokens import loaded_mass, supports_personal

if TYPE_CHECKING:
    from .music_setup import MusicSetup

DEDUP_SECONDS = 2.5
QUEUE_USERID_SCHEMA = 133


@dataclass(slots=True)
class RatingStation:
    player_id: str | None
    player: str | None
    config_entry: str | None
    ma_id: str | None
    event: str | None
    actions: dict[str, str]
    satellite_id: str | None = None


@dataclass(frozen=True, slots=True)
class _Playback:
    uri: str
    queue_id: str | None
    item_id: str | None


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
            playback = self._playing(target)
            self.busy = True
            self.until = now + DEDUP_SECONDS
            self.entry.async_create_background_task(
                self.hass,
                self.handle(stations, target, binding, playback, event.context),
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

    async def handle(self, stations, target, binding, playback, context):
        try:
            liked = False
            if playback and self.music.current():
                with suppress(HomeAssistantError, TimeoutError):
                    async with asyncio.timeout(10):
                        liked = await self.favorite(stations, target, binding, playback, context)
            source = entity_id(self.hass, binding)
            if not source or not self.music.current():
                return
            target = next(
                (row for row in self.music.rating_stations() if row.event == source), None
            )
            if target is None:
                return
            await self.result(target, liked, context)
        finally:
            self.busy = False

    async def personal(self, user_input: ConversationInput) -> bool:
        """Без распознанного голоса или личной привязки действует обычный «Лайк»."""
        if not self.music.current() or not self.music.options.get("like"):
            return False
        satellite, device, context = (
            user_input.satellite_id, user_input.device_id, user_input.context
        )
        if not satellite:
            return False
        if self.busy or monotonic() < self.until:
            return False
        stations = self.music.rating_stations()
        target = next((row for row in stations if row.satellite_id == satellite), None)
        playback = self._playing(target)
        self.busy = True
        self.until = monotonic() + DEDUP_SECONDS
        try:
            if not playback:
                return False
            speakers = self.entry.runtime_data["speakers"]
            # Завершённый за время распознавания отзыв неотличим от отсутствия привязки.
            revision = speakers.tokens.revision
            liked = False
            with suppress(HomeAssistantError, TimeoutError, SpeakerError):
                async with asyncio.timeout(10):
                    if not await self.can_control(target, context):
                        return False
                    voice = await current_profile(self.hass, satellite, device, context, require_active=True)
                    if not self.music.current() or speakers.tokens.revision != revision:
                        return False
                    key = voice["profile_id"] if voice else None
                    if key and not speakers.allows(key, device, satellite):
                        return False

                    async def authorized():
                        if not await self.can_control(target, context):
                            return False
                        return (
                            speakers.tokens.revision == revision
                            and active_station(self.hass, satellite, device, context) is not None
                            and (not key or (
                                speakers.allows(key, device, satellite)
                                and speakers.profiles[key]["revision"] == voice["revision"]
                            ))
                        )

                    liked = await self.favorite(
                        stations, target, None, playback, context,
                        profile_id=key if key and not speakers.tokens.unlinked(key) else None,
                        authorized=authorized,
                    )
            if target in self.music.rating_stations():
                await self.result(target, liked, context)
            return liked
        finally:
            self.busy = False

    async def can_control(self, target, context):
        if not await async_can_read(self.hass, context, target.satellite_id):
            return False
        if context.user_id is None:
            return True
        user = await self.hass.auth.async_get_user(context.user_id)
        return bool(user and user.is_active and user.permissions.check_entity(target.player, POLICY_CONTROL))

    def _playing(self, row):
        player = self.music.state(row.player) if row and row.player else None
        if not player or player.state != "playing":
            return None
        attrs = player.attributes
        if not (uri := attrs.get("media_content_id")):
            return None
        queue_id = attrs.get("active_queue")
        item_id = attrs.get("queue_item_id")
        if not item_id and queue_id:
            # HA публикует active_queue, но не её позицию. Берём позицию из
            # того же кэша клиента MA, которым пользуется плеер HA, без RPC.
            mass = loaded_mass(self.hass, row.config_entry)
            queues = getattr(mass, "player_queues", None)
            if queues is not None and (queue := queues.get(queue_id)) and queue.current_item:
                item_id = queue.current_item.queue_item_id
        # Без позиции нельзя выбрать личный аккаунт по владельцу трека:
        # до первого ответа MA тот же URI может начаться от другого пользователя.
        return _Playback(uri, queue_id, item_id)

    async def result(self, target, liked, context):
        await self.feedback(
            target, "led_show", context, effect="",
            color="#00FF44" if liked else "#FFAA00", seconds=2,
        )
        if liked:
            await self.feedback(target, "clock_show_face", context, face="Love", seconds=2)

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

    async def favorite(
        self, stations, target, binding, playback, context, *, profile_id=None, authorized=None,
    ):
        from music_assistant_client.exceptions import MusicAssistantClientException
        from music_assistant_models.errors import MusicAssistantError

        uri, active_queue = playback.uri, playback.queue_id

        def still_playing(item_id):
            current = self._playing(target)
            return (
                current is not None and current.uri == uri and current.queue_id == active_queue
                and (not item_id or not current.item_id or current.item_id == item_id)
            )

        if not self.music.current() or not still_playing(playback.item_id):
            return False
        queue = await self.music.queue(target.player, context)
        if (
            self.queue_uri(queue) != uri
            or not (initial := self.queue_identity(target, queue))
            or (playback.item_id and initial[2] != playback.item_id)
            or (active_queue and (queue_id := queue.get("queue_id")) and active_queue != queue_id)
            or not still_playing(initial[2])
        ):
            return False
        leader = self.leader(stations, initial)
        if not leader or not leader.player:
            return False
        playing = self.playing(stations)
        if target.player not in playing:
            return False
        server = leader.config_entry
        mass = loaded_mass(self.hass, server)
        if mass is None:
            return False
        speakers = self.entry.runtime_data.get("speakers")
        tokens = speakers.tokens if speakers is not None else None

        def fresh():
            if (
                not self.music.current()
                or not still_playing(initial[2])
                or loaded_mass(self.hass, server) is not mass
                or (binding is not None and entity_id(self.hass, binding) != target.event)
            ):
                return False
            current = self.music.rating_stations()
            return (
                target in current
                and self.leader(current, initial) == leader
                and self.playing(current) == playing
            )

        def account_for(profile_id):
            if tokens is None or (profile := speakers.profiles.get(profile_id)) is None:
                return None
            return tokens.for_profile(profile_id, profile["music"], server, mass)

        # Соседи могут играть только одну и ту же групповую очередь. Ведущего
        # и ведомого перечитываем последними: оба могли сменить очередь.
        checks = [row for row in stations if row.player in playing and row not in (target, leader)]
        checks.append(leader)
        if target is not leader:
            checks.append(target)

        async def recheck(*, check_owner=False, userid=None):
            for row in checks:
                queue = await self.music.queue(row.player, context)
                if initial != self.queue_identity(row, queue) or self.queue_uri(queue) != uri:
                    return False
            if check_owner and await owner() != userid:
                return False
            if authorized is not None and not await authorized():
                return False
            return fresh()

        async def owner():
            # HA теряет userid при декодировании. Запрашиваем сырую очередь
            # самой станции: ведущий мог продолжить играть после её выхода из группы.
            if not target.ma_id:
                raise SpeakerError("stale")
            queue = await mass.send_command(
                "player_queues/get_active_queue", require_schema=QUEUE_USERID_SCHEMA,
                player_id=target.ma_id,
            )
            if (
                not queue
                or not queue.get("queue_id")
                or self.queue_identity(target, queue) != initial
                or self.queue_uri(queue) != uri
            ):
                raise SpeakerError("stale")
            return queue["current_item"].get("userid")

        try:
            personal = profile_id is not None
            personal_write = supports_personal(mass)
            info = getattr(mass, "server_info", None)
            # В 2.11.0rc13 уже можно читать userid, но личная запись разрешена
            # только на стабильной версии.
            if info is None or info.schema_version < QUEUE_USERID_SCHEMA:
                if personal or personal_write or (tokens is not None and tokens.has_for_server(server)):
                    return False
                if not await recheck():
                    return False
                await mass.music.add_item_to_favorites(uri)
                return True

            if personal and not personal_write:
                return False
            userid = await owner()
            if not personal:
                ha_user = await mass.auth.get_current_user() if userid is not None else None
                if userid is None or userid == ha_user.user_id:
                    if not await recheck(check_owner=True, userid=userid):
                        return False
                    await mass.music.add_item_to_favorites(uri)
                    return True
                if (
                    not playback.item_id or not personal_write or tokens is None
                    or (profile_id := tokens.profile_for_user(mass, userid)) is None
                ):
                    return False
            account = account_for(profile_id)
            if account is None or not fresh() or (not personal and account.user_id != userid):
                return False

            # Кнопка favorite_now_playing выбрала бы трек заново уже на сервере MA.
            async with tokens.verified_client(account) as client:
                if not await recheck(check_owner=True, userid=userid) or account_for(profile_id) is not account:
                    return False
                await client.music.add_item_to_favorites(uri)
        except (MusicAssistantClientException, MusicAssistantError, OSError, SpeakerError):
            return False
        return True

    @staticmethod
    def queue_uri(queue):
        return ((queue.get("current_item") or {}).get("media_item") or {}).get("uri")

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
