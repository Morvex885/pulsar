"""Независимые музыкальные команды и определение плеера у микрофона."""

from collections import defaultdict
from collections.abc import Iterable
from functools import partial
from itertools import chain
import re

from hassil.string_matcher import BREAK_WORDS_TABLE
from hassil.util import fold_case, normalize_for_matching
from homeassistant.components import conversation
from homeassistant.components.homeassistant import exposed_entities
from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.helpers.event import async_track_state_added_domain, async_track_state_removed_domain

from .const import entry_for, normalize
from .language import PACKS, language_code
from .music import ASSIST, MA, MEDIA, Music
from .music_mcp import loaded_servers
from .ratings import RatingStation, Ratings
from .sentences import register
from .speaker_api import current_profile
from .settings import (
    _esphome_service_index,
    _is_pulsar,
    _mac,
    _player_mac,
    _runtime,
    _satellite_actions,
    _satellite_available,
    is_group,
)


_MUSIC_SLOTS = ("wave", "favorites", "default")
_PERSONAL_MUSIC_FIELDS = (*_MUSIC_SLOTS, "username")


def _device_macs(device: dr.DeviceEntry | None) -> set[str]:
    return {
        mac
        for kind, value in (device.connections if device else ())
        if kind == dr.CONNECTION_NETWORK_MAC and (mac := _mac(value))
    }


def _is_player(item: er.RegistryEntry) -> bool:
    # В HA дисплеи MA тоже относятся к media_player, но не управляют очередью.
    return (
        item.domain == MEDIA and item.platform == MA and not item.disabled
        and not item.unique_id.startswith("dashboard:")
    )


def _is_satellite(item: er.RegistryEntry) -> bool:
    return item.domain == ASSIST and not item.disabled


def _is_rating_event(item: er.RegistryEntry) -> bool:
    return (
        item.domain == "event"
        and item.platform == "esphome"
        and not item.disabled
        and {"like", "dislike"}.issubset((item.capabilities or {}).get("event_types", ()))
    )


def _player_id(item: er.RegistryEntry, device: dr.DeviceEntry | None) -> str | None:
    ids = [value for kind, value in device.identifiers if kind == MA] if device else []
    return item.unique_id if ids == [item.unique_id] and item.unique_id else None


def _player_status(
    hass: HomeAssistant, item: er.RegistryEntry, device: dr.DeviceEntry | None
) -> str:
    state = hass.states.get(item.entity_id)
    entry = (
        hass.config_entries.async_get_entry(item.config_entry_id)
        if item.config_entry_id else None
    )
    if (
        entry is None
        or entry.domain != MA
        or entry.state is not ConfigEntryState.LOADED
        or state is None
        or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN)
        or not state.attributes.get("supported_features", 0) & MediaPlayerEntityFeature.PLAY_MEDIA
    ):
        return "unavailable"
    return "ready" if _player_id(item, device) else "invalid_player"


def group_status(hass: HomeAssistant, item: er.RegistryEntry | None) -> str:
    if item is None or not _is_player(item) or not is_group(hass, item):
        return "no_group"
    device = dr.async_get(hass).async_get(item.device_id) if item.device_id else None
    return _player_status(hass, item, device)


def _known_group(hass: HomeAssistant, item: er.RegistryEntry) -> bool:
    if is_group(hass, item):
        return True
    # Недоступный плеер может ещё быть известен клиенту MA как группа.
    runtime = _runtime(hass, item)
    players = getattr(getattr(runtime, "mass", None), "players", None)
    player = players.get(item.unique_id) if players is not None else None
    return getattr(player, "type", None) == "group"


def _area_for(item: er.RegistryEntry, device: dr.DeviceEntry | None) -> str | None:
    return item.area_id or (device.area_id if device else None)


def _speaker_area(hass, device, satellites):
    if not device or device.disabled or not satellites:
        return "no_device", None
    areas = {item.area_id for item in satellites if item.area_id}
    if device.area_id:
        areas.add(device.area_id)
    if len(areas) > 1:
        return "area_conflict", None
    if areas and (area := ar.async_get(hass).async_get_area(next(iter(areas)))):
        return None, area
    return "no_area", None


def _resolution(status, candidates=None, player=None, reason=None):
    return {
        "status": status,
        "candidates": candidates if candidates is not None else [],
        "player": player,
        "reason": reason,
    }


def _choose_player(hass, device, players):
    candidates = [(item, dev) for item, dev in players if not _known_group(hass, item)]
    ids = [item.id for item, _ in candidates]
    if not candidates:
        return _resolution("no_player")
    name = normalize(device.name or "")
    matches = [
        (item, dev) for item, dev in candidates
        if name and dev and normalize(dev.name or "") == name
    ]
    if len(matches) == 1:
        (item, player_device), reason = matches[0], "name"
    elif len(candidates) == 1:
        (item, player_device), reason = candidates[0], "area"
    else:
        return _resolution("ambiguous", ids)
    if mic_macs := _device_macs(device):
        mac = _player_mac(hass, item)
        player_macs = {mac} if mac else _device_macs(player_device)
        if player_macs and mic_macs.isdisjoint(player_macs):
            return _resolution("conflict", ids)
    status = _player_status(hass, item, player_device)
    if status != "ready":
        return _resolution(status, ids)
    return _resolution(status, ids, item.id, reason)


def resolve_player(hass: HomeAssistant, device_id: str | None) -> dict:
    """Связать микрофон с плеером без сохранённых пар и сетевых запросов."""
    devices = dr.async_get(hass)
    if not device_id or not (device := devices.async_get(device_id)):
        return _resolution("no_device")
    registry = er.async_get(hass)
    satellites = [
        item for item in er.async_entries_for_device(registry, device.id)
        if _is_satellite(item)
    ]
    problem, area = _speaker_area(hass, device, satellites)
    if problem:
        return _resolution(problem)

    def candidates():
        for item in registry.entities.values():
            if _is_player(item):
                dev = devices.async_get(item.device_id) if item.device_id else None
                if _area_for(item, dev) == area.id:
                    yield item, dev

    return _choose_player(hass, device, candidates())


def _pulsar_satellites(hass, satellites):
    return [
        (item, runtime)
        for item in satellites
        if item.platform == "esphome" and _is_pulsar(runtime := _runtime(hass, item))
    ]


def _rating_event(satellite, events):
    if len(events) == 1 and events[0].config_entry_id == satellite.config_entry_id:
        return events[0]
    return None


class _Inventory:
    def __init__(self, hass):
        self.hass = hass
        self.devices = dr.async_get(hass)
        self.players = {}
        self.by_area = defaultdict(list)
        self.satellites = defaultdict(list)
        self.events = defaultdict(list)
        self.services = _esphome_service_index(hass)
        for item in er.async_get(hass).entities.values():
            if _is_player(item):
                device = self.devices.async_get(item.device_id) if item.device_id else None
                self.players[item.id] = item, device
                self.by_area[_area_for(item, device)].append((item, device))
            elif item.device_id and not item.disabled:
                if _is_satellite(item):
                    self.satellites[item.device_id].append(item)
                elif _is_rating_event(item):
                    self.events[item.device_id].append(item)

    def sources(self):
        for device_id, satellites in self.satellites.items():
            device = self.devices.async_get(device_id)
            if not device:
                continue
            problem, area = _speaker_area(self.hass, device, satellites)
            result = (
                _resolution(problem) if problem else
                _choose_player(self.hass, device, self.by_area.get(area.id, ()))
            )
            yield device, satellites, area, result

    def controls(self, device_id, satellites):
        pulsar = _pulsar_satellites(self.hass, satellites)
        if len(pulsar) != 1:
            return bool(pulsar), None, None, {}
        (sat, runtime), = pulsar
        event = _rating_event(sat, self.events.get(device_id, ()))
        actions = (
            _satellite_actions(self.hass, sat, runtime, self.services)
            if _satellite_available(self.hass.states.get(sat.entity_id), runtime) else {}
        )
        return True, sat.entity_id, event, actions


def _like_update(hass, device_id, satellites):
    # До v0.7.2 включительно были только события кнопок. В сборках с
    # перенесённой поддержкой лайка доверяем реестру, а не номеру версии.
    pulsar = _pulsar_satellites(hass, satellites)
    if len(pulsar) != 1:
        return None
    _, runtime = pulsar[0]
    version = (getattr(runtime.device_info, "project_version", "") or "").removeprefix("v")
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        return None
    if tuple(map(int, version.split("."))) > (0, 7, 2):
        return None
    for item in er.async_entries_for_device(
        er.async_get(hass), device_id, include_disabled_entities=True
    ):
        if item.domain == "event" and item.platform == "esphome" and "like" in (
            item.capabilities or {}
        ).get("event_types", ()):
            return None
    return version


def speakers(hass: HomeAssistant) -> list[dict]:
    inventory = _Inventory(hass)
    rows = list(inventory.sources())
    counts = defaultdict(int)
    for _, _, _, result in rows:
        if player := result["player"]:
            counts[player] += 1
    speakers = []
    for device, satellites, area, result in rows:
        pulsar, _, event, actions = inventory.controls(device.id, satellites)
        player = result["player"]
        if player and counts[player] != 1:
            event = None
        state = hass.states.get(event.entity_id) if event else None
        speakers.append({
            "device_id": device.id,
            "name": device.name_by_user or device.name or satellites[0].entity_id,
            "area": area.name if area else "",
            **result,
            "pulsar": pulsar,
            "event": bool(state and state.state != STATE_UNAVAILABLE),
            "led": "led_show" in actions,
            "clock": "clock_show_face" in actions,
        })
        if pulsar and not event and (version := _like_update(hass, device.id, satellites)):
            speakers[-1]["like_update"] = version
    return speakers


def _target_key(name: str) -> str:
    # Hassil при несовпадении разбивает слова по дефису и подчёркиванию.
    return fold_case(name.translate(BREAK_WORDS_TABLE))


class MusicSetup(Music):
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry):
        super().__init__(hass)
        self.entry = entry
        self.options = entry.options["music_setup"]
        self.ratings = Ratings(self)
        self._refresh_targets = None

    def current(self) -> bool:
        return (
            self.entry.state is ConfigEntryState.LOADED
            and self.entry.runtime_data.get("music_setup") is self
            and self.entry.runtime_data["options"] is self.entry.options
        )

    def subscribe(self, skills) -> None:
        self._subscribe_targets(skills)
        if self.options.get("like"):
            self.ratings.subscribe(self._rating_bindings)

    @callback
    def refresh_profiles(self) -> None:
        if self._refresh_targets:
            self._refresh_targets()

    def _players(self):
        for item in er.async_get(self.hass).entities.values():
            if _is_player(item) and not _known_group(self.hass, item):
                yield item

    def _target_names(self, item):
        for alias in er.async_get_entity_aliases(self.hass, item):
            yield "name", alias
        area_id = er.async_get_effective_area_id(self.hass, item)
        if area_id and (area := ar.async_get(self.hass).async_get_area(area_id)):
            for name in (area.name, *area.aliases):
                yield "area_name", name

    def _spellings(self, item):
        for kind, name in self._target_names(item):
            if not name.isprintable() or not (literal := normalize_for_matching(name).text):
                continue
            yield literal, kind, name
            if not fold_case(literal).startswith("the "):
                yield f"the {literal}", kind, name

    def _target_skills(self, targets, shortcuts):
        # HA превращает списки в wildcard: неизвестная цель поглотила бы запрос к поиску.
        for spelling in targets:
            target = _target_key(spelling)
            literal = re.sub(r"([\\()\[\]{}<>|;])", r"\\\1", spelling)
            routes = {}
            for language, groups in shortcuts.items():
                pack = PACKS[language]
                suffix = pack.MUSIC_TARGET.format(target=literal)
                # Резервируем только предлог групповой команды, даже без настроенной группы.
                reserved = pack.MUSIC_DEFAULT_TARGETS.get(target)
                default = reserved.format(target=literal) if reserved else suffix
                routes[language] = {
                    group: [
                        f"{phrase} {default if group == 'default' else suffix}" for phrase in phrases
                    ]
                    for group, phrases in groups.items() if group != "everywhere"
                }
            yield routes, partial(self.async_shortcut, target=target)

    def _subscribe_targets(self, skills) -> None:
        entry = self.entry
        hass = self.hass
        registered = None
        remove = pending = None

        def refresh():
            nonlocal registered, remove, pending
            pending = None
            names = {
                spelling for item in self._players() if self._exposed(item.entity_id)
                for spelling, _, _ in self._spellings(item)
            }
            shortcuts = self.shortcuts()
            if (names, shortcuts) == registered:
                return
            if remove:
                remove()
            registered = names, shortcuts
            # Приоритет над «{q} в рублях» зависит от актуальных имён колонок.
            remove = register(hass, entry, chain(
                [(shortcuts, self.async_shortcut)], self._target_skills(names, shortcuts), skills
            ))

        @callback
        def schedule(event=None):
            nonlocal pending
            if event and event.event_type == er.EVENT_ENTITY_REGISTRY_UPDATED:
                if not event.data["entity_id"].startswith(f"{MEDIA}."):
                    return
            if pending is None:
                pending = hass.loop.call_soon(refresh)

        def cleanup():
            self._refresh_targets = None
            if pending:
                pending.cancel()
            if remove:
                remove()

        for event in (ar.EVENT_AREA_REGISTRY_UPDATED, dr.EVENT_DEVICE_REGISTRY_UPDATED,
                      er.EVENT_ENTITY_REGISTRY_UPDATED):
            entry.async_on_unload(hass.bus.async_listen(event, schedule))
        for track in (async_track_state_added_domain, async_track_state_removed_domain):
            entry.async_on_unload(track(hass, MEDIA, schedule))
        entry.async_on_unload(
            exposed_entities.async_listen_entity_updates(hass, conversation.DOMAIN, schedule)
        )
        entry.async_on_unload(cleanup)
        self._refresh_targets = schedule
        refresh()

    def _named_player(self, target: str) -> dict:
        # Не исключаем скрытые или временно недоступные колонки для снятия неоднозначности.
        matches = set()
        ids = set()
        states = []
        for item in self._players():
            if state := self.hass.states.get(item.entity_id):
                states.append(state)
            for spelling, kind, name in self._spellings(item):
                if _target_key(spelling) == target:
                    matches.add((kind, name))
                    ids.add(item.entity_id)
        if not states or not matches:
            return _resolution("unclear_target")
        matched = set()
        for kind, name in matches:
            result = intent.async_match_targets(
                self.hass,
                intent.MatchTargetsConstraints(
                    domains={MEDIA}, allow_duplicate_names=True, **{kind: name}
                ),
                states=states,
            )
            matched.update(state.entity_id for state in result.states)
        if len(ids) != 1 or matched != ids:
            return _resolution("unclear_target")
        entity_id = ids.pop()
        if not self._exposed(entity_id):
            return _resolution("unavailable")
        item = er.async_get(self.hass).async_get(entity_id)
        device = dr.async_get(self.hass).async_get(item.device_id) if item.device_id else None
        status = _player_status(self.hass, item, device)
        return _resolution(status, player=item.id if status == "ready" else None)

    def _rating_bindings(self) -> Iterable[str]:
        registry = er.async_get(self.hass)
        devices = dr.async_get(self.hass)
        checked = set()
        for item in registry.entities.values():
            if not item.device_id or item.device_id in checked or not _is_rating_event(item):
                continue
            checked.add(item.device_id)
            device = devices.async_get(item.device_id)
            if not device or device.disabled:
                continue
            items = er.async_entries_for_device(registry, device.id)
            pulsar = _pulsar_satellites(self.hass, (entry for entry in items if _is_satellite(entry)))
            if len(pulsar) != 1:
                continue
            events = [entry for entry in items if _is_rating_event(entry)]
            if event := _rating_event(pulsar[0][0], events):
                yield event.id

    def _profiles(self) -> dict:
        registry = self.entry.runtime_data.get("speakers")
        return registry.profiles if registry is not None else {}

    def shortcuts(self) -> dict[str, dict[str, list[str]]]:
        slots = {"restart"}
        profiles = self._profiles().values()
        for key in _MUSIC_SLOTS:
            if self.options.get(key) or any(
                profile.get("music", {}).get(key) for profile in profiles
            ):
                slots.add(key)
        if "default" in slots and self.options.get("everywhere"):
            slots.add("everywhere")
        return {
            language: {
                name: phrases for name, phrases in pack.MUSIC_PHRASES.items() if name in slots
            }
            for language, pack in PACKS.items()
        }

    def _source(self, group: str, profile_id: str | None) -> tuple[
        str | None, str | None, str | None, str | None
    ]:
        music = self._profiles().get(profile_id, {}).get("music", {}) if profile_id else {}
        key = "default" if group == "everywhere" else group
        if key == "default" and (default := music.get(key) or self.options.get(key)) in (
            "wave", "favorites",
        ):
            key = default
        settings = music if music.get(key) else self.options
        return (
            settings.get(key), settings.get(f"{key}_server"),
            music.get("username"), music.get("server"),
        )

    def _playback_binding(self, trigger, destination):
        status, player = destination
        runtime = _runtime(self.hass, player) if player else None
        satellite = entry_for(self.hass, trigger["satellite_id"])
        return status, player, runtime, satellite

    def _same_playback_binding(self, trigger, target, binding):
        current = self._playback_binding(trigger, self._destination(trigger, target, resume=False))
        return current[:2] == binding[:2] and current[2] is binding[2] and current[3] == binding[3]

    def rating_stations(self) -> list[RatingStation]:
        inventory = _Inventory(self.hass)
        sources = defaultdict(list)
        stations = []
        for device, satellites, _, result in inventory.sources():
            _, satellite, event, actions = inventory.controls(device.id, satellites)
            event_id = event.entity_id if event else None
            if player := result["player"]:
                sources[player].append((satellite, event_id, actions))
            elif event_id or satellite:
                # Известный источник отказа может дать отклик даже без плеера.
                stations.append(RatingStation(
                    None, None, None, None, event_id, actions, satellite_id=satellite,
                ))
        for item, device in inventory.players.values():
            matches = sources.get(item.id, ())
            if len(matches) > 1:
                # Не выбираем плеер при неоднозначной привязке, но сохраняем отклик станции.
                stations.extend(
                    RatingStation(None, None, None, None, event_id, actions, satellite_id=satellite)
                    for satellite, event_id, actions in matches if event_id or satellite
                )
            satellite, event_id, actions = matches[0] if len(matches) == 1 else (None, None, {})
            stations.append(RatingStation(
                item.id, item.entity_id, item.config_entry_id, _player_id(item, device),
                event_id, actions, satellite_id=satellite,
            ))
        return stations

    async def async_shortcut(
        self, trigger: dict, context: Context, *, target: str | None = None
    ) -> str:
        phrase_language = language_code(trigger.get("phrase_language"), "ru")
        replies = PACKS[language_code(trigger.get("language"), phrase_language)].MUSIC_REPLIES
        group = trigger["id"]
        restart = group == "restart"
        profile_id = None
        binding = None
        satellite = trigger["satellite_id"]
        device = trigger["user_input"].get("device_id") or trigger["device_id"]
        if not restart and (satellite or device) and any(
            any(profile.get("music", {}).get(key) for key in _PERSONAL_MUSIC_FIELDS)
            for profile in self._profiles().values()
        ):
            binding = self._playback_binding(
                trigger, self._destination(trigger, target, resume=False)
            )
            profile = await current_profile(self.hass, satellite, device, context)
            if not self.current() or not self._same_playback_binding(trigger, target, binding):
                return replies["unavailable"]
            speakers = self.entry.runtime_data.get("speakers")
            if profile and speakers and speakers.allows(profile["profile_id"], device, satellite):
                profile_id = profile["profile_id"]

        selection = self._source(group, profile_id)
        source, source_server, username, account_server = selection
        if not restart and not source:
            return replies["not_configured" if profile_id in self._profiles() else "speaker_retry"]

        resume = source == "resume"
        if binding is None:
            status, player = self._destination(trigger, target, resume=resume)
        elif resume:
            status, player = self._destination(trigger, target, resume=True)
        else:
            status, player = binding[:2]
        if status != "ready":
            return replies[status]
        assert player is not None

        try:
            check_access = restart or target is not None
            if not (restart or resume) and check_access and binding is None:
                binding = self._playback_binding(trigger, (status, player))
            if check_access and not await self._can_access(player.entity_id, context):
                return replies["unavailable"]
            if restart or resume:
                before = self.state(player.entity_id)
                if restart and (error := self._seek_error(before)):
                    return replies[error]
                runtime = _runtime(self.hass, player)
                satellite = entry_for(self.hass, trigger["satellite_id"])
                queue = await self._current_queue(player.entity_id, context)
                # Пока читали очередь, права или владелец entity_id могли измениться.
                if (
                    (check_access and not await self._can_access(player.entity_id, context))
                    or not self.current()
                    or self._destination(trigger, target, resume=resume) != ("ready", player)
                    or _runtime(self.hass, player) is not runtime
                    or entry_for(self.hass, trigger["satellite_id"]) != satellite
                    or (profile_id and (
                        not speakers.allows(profile_id, device, trigger["satellite_id"])
                        or self._source(group, profile_id)[0] != source
                    ))
                ):
                    return replies["unavailable"]
                if restart:
                    return replies[await self.restart(before, queue, context)]
                if not queue.get("current_item"):
                    return replies["empty_queue"]
                await self.call(MEDIA, "media_play", context, entity_id=player.entity_id)
            else:
                if check_access and (
                    not self.current()
                    or not self._same_playback_binding(trigger, target, binding)
                    or (profile_id and not speakers.allows(profile_id, device, satellite))
                    or self._source(group, profile_id) != selection
                ):
                    return replies["unavailable"]
                servers = loaded_servers(self.hass)
                if len(servers) != 1 or servers[0].entry_id != player.config_entry_id:
                    return replies["single_server"]
                if source_server != player.config_entry_id or (
                    username and account_server != player.config_entry_id
                ):
                    return replies["reselect_playlist"]
                await self.start(player.entity_id, source, context, username=username)
        except (HomeAssistantError, TimeoutError):
            return replies["failed"]
        return replies["done"]

    def _destination(self, trigger, target, *, resume):
        if trigger["id"] == "everywhere":
            player = entry_for(self.hass, self.options.get("everywhere"))
            status = group_status(self.hass, player)
            if status == "no_group":
                return "group_missing", None
        else:
            resolution = self._named_player(target) if target else self._from_trigger(trigger)
            status = resolution["status"]
            player = entry_for(self.hass, resolution["player"])
        if status == "ready" and resume:
            state = self.state(player.entity_id)
            if not state.attributes.get("supported_features", 0) & MediaPlayerEntityFeature.PLAY:
                return "unavailable", None
        return status, player

    def _from_trigger(self, trigger):
        device_id = trigger["device_id"]
        mic_id = trigger["user_input"].get("device_id")
        if satellite_id := trigger["satellite_id"]:
            satellite = entry_for(self.hass, satellite_id)
            if not satellite or not _is_satellite(satellite) or satellite.device_id != device_id:
                return _resolution("no_device")
            if mic_id and mic_id != device_id:
                devices = dr.async_get(self.hass)
                mic = devices.async_get(mic_id)
                if not mic or mic.disabled:
                    return _resolution("no_device")
                if not mic.area_id:
                    return _resolution("no_area")
                sat_device = devices.async_get(device_id) if device_id else None
                problem, area = _speaker_area(self.hass, sat_device, [satellite])
                if problem:
                    return _resolution(problem)
                if area.id != mic.area_id:
                    return _resolution("area_conflict")
        return resolve_player(self.hass, device_id)
