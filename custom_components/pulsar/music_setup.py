"""Независимые музыкальные команды и определение плеера у микрофона."""

from collections import defaultdict
from collections.abc import Iterable
import re

from homeassistant.components.media_player import MediaPlayerEntityFeature
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import entry_for, normalize
from .language import PACKS, language_code
from .music import ASSIST, MA, MEDIA, Music
from .music_mcp import loaded_servers
from .ratings import RatingStation, Ratings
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


def _device_macs(device: dr.DeviceEntry | None) -> set[str]:
    return {
        mac
        for kind, value in (device.connections if device else ())
        if kind == dr.CONNECTION_NETWORK_MAC and (mac := _mac(value))
    }


def _is_player(item: er.RegistryEntry) -> bool:
    return item.domain == MEDIA and item.platform == MA and not item.disabled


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
        self.buttons = defaultdict(list)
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
                elif (
                    item.domain == "button" and item.platform == MA
                    and item.translation_key == "favorite_now_playing"
                ):
                    self.buttons[item.device_id].append(item)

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
            return bool(pulsar), None, {}
        (sat, runtime), = pulsar
        event = _rating_event(sat, self.events.get(device_id, ()))
        actions = (
            _satellite_actions(self.hass, sat, runtime, self.services)
            if _satellite_available(self.hass.states.get(sat.entity_id), runtime) else {}
        )
        return True, event, actions

    def button(self, item):
        buttons = self.buttons.get(item.device_id, ())
        if len(buttons) == 1:
            button = buttons[0]
            state = self.hass.states.get(button.entity_id)
            if state is not None and state.state != STATE_UNAVAILABLE:
                return button.id
        return None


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
        pulsar, event, actions = inventory.controls(device.id, satellites)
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
            "button": bool(player and inventory.button(inventory.players[player][0])),
            "led": "led_show" in actions,
            "clock": "clock_show_face" in actions,
        })
        if pulsar and not event and (version := _like_update(hass, device.id, satellites)):
            speakers[-1]["like_update"] = version
    return speakers


class MusicSetup(Music):
    def __init__(self, hass: HomeAssistant, options: dict):
        super().__init__(hass)
        self.options = options

    def subscribe(self, entry: ConfigEntry) -> None:
        if self.options.get("like"):
            Ratings(self, entry).subscribe(self._rating_bindings)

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

    def shortcuts(self) -> dict[str, dict[str, list[str]]]:
        return {
            language: {
                name: phrases for name, phrases in pack.MUSIC_PHRASES.items()
                if self.options.get(name) and (name != "everywhere" or self.options.get("default"))
            }
            for language, pack in PACKS.items()
        }

    def rating_stations(self) -> list[RatingStation]:
        inventory = _Inventory(self.hass)
        sources = defaultdict(list)
        stations = []
        for device, satellites, _, result in inventory.sources():
            _, event, actions = inventory.controls(device.id, satellites)
            if player := result["player"]:
                sources[player].append((event, actions))
            elif event:
                # Известный источник отказа может дать отклик даже без плеера.
                stations.append(RatingStation(None, None, None, None, None, event.entity_id, actions))
        for item, device in inventory.players.values():
            matches = sources.get(item.id, ())
            if len(matches) > 1:
                # Событие не выбирает плеер, но известная станция может показать отказ.
                stations.extend(
                    RatingStation(None, None, None, None, None, event.entity_id, actions)
                    for event, actions in matches if event
                )
            event, actions = matches[0] if len(matches) == 1 else (None, {})
            stations.append(RatingStation(
                item.id, item.entity_id, item.config_entry_id, _player_id(item, device),
                inventory.button(item), event.entity_id if event else None, actions,
            ))
        return stations

    async def async_shortcut(self, trigger: dict, context: Context) -> str:
        replies = PACKS[language_code(trigger.get("language"), trigger.get("phrase_language", "ru"))].MUSIC_REPLIES
        group = trigger["id"]
        target = self.options.get("default" if group == "everywhere" else group)
        if group in ("default", "everywhere") and target in ("wave", "favorites"):
            target = self.options.get(target)
        if not target:
            return replies["not_configured"]

        if group == "everywhere":
            player = entry_for(self.hass, self.options.get("everywhere"))
            status = group_status(self.hass, player)
            if status == "no_group":
                return replies["group_missing"]
        else:
            resolution = self._from_trigger(trigger)
            status = resolution["status"]
            player = entry_for(self.hass, resolution["player"])
        if status != "ready":
            return replies[status]
        assert player is not None

        try:
            if target == "resume":
                state = self.state(player.entity_id)
                if not state.attributes.get("supported_features", 0) & MediaPlayerEntityFeature.PLAY:
                    return replies["unavailable"]
                if not await self.resume(player.entity_id, context):
                    return replies["empty_queue"]
            else:
                servers = loaded_servers(self.hass)
                if len(servers) != 1 or servers[0].entry_id != player.config_entry_id:
                    return replies["single_server"]
                await self.start(player.entity_id, target, context)
        except (HomeAssistantError, TimeoutError):
            return replies["failed"]
        return replies["done"]

    def _from_trigger(self, trigger):
        device_id = trigger["device_id"]
        mic_id = trigger["user_input"].get("device_id")
        if satellite_id := trigger["satellite_id"]:
            satellite = entry_for(self.hass, satellite_id)
            if not satellite or not _is_satellite(satellite):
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
