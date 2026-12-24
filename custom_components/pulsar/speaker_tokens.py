"""Токены личных аккаунтов MA не входят в реестр профилей или его снимки."""

import asyncio
import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from packaging.version import InvalidVersion, Version

from .music import MA
from .speaker_api import SpeakerError

MIN_VERSION = Version("2.11.0")
MIN_SCHEMA = 101
_PRIVATE_MA_TRACE = ContextVar("pulsar_private_ma_trace", default=False)


def loaded_mass(hass, entry_id):
    if entry_id and (entry := hass.config_entries.async_get_entry(entry_id)):
        if entry.domain == MA and entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data.mass
    return None


def supports_personal(mass) -> bool:
    info = getattr(mass, "server_info", None)
    if info is None or info.schema_version < MIN_SCHEMA:
        return False
    try:
        return Version(info.server_version) >= MIN_VERSION
    except InvalidVersion:
        return False


@dataclass(frozen=True, slots=True)
class _Account:
    server: str
    server_id: str
    server_url: str
    username: str
    user_id: str
    token: str = field(repr=False)

    def matches(self, server, mass, music) -> bool:
        return (
            (self.server, self.username) == (music.get("server"), music.get("username"))
            and self.server == server
            and supports_personal(mass)
            and self.server_id == mass.server_info.server_id
            and self.server_url == mass.server_url
        )


class SpeakerTokens:
    def __init__(self, hass):
        # Реестр создаёт этот класс; Store общий для двух защищённых файлов.
        from .speakers import SpeakerStore

        self.hass = hass
        self._store = SpeakerStore(hass, "pulsar.speaker_tokens")
        self._accounts: dict[str, _Account] | None = None
        self._revoked: frozenset[str] = frozenset()
        self._closed = False

    async def load(self, revoked: frozenset[str] = frozenset()) -> None:
        data = await self._store.async_load()
        accounts = {}
        owners = set()
        try:
            for profile_id, values in ({} if data is None else data).items():
                account = _Account(**values)
                if not all(isinstance(value, str) and value for value in values.values()):
                    raise ValueError
                owner = account.server_id, account.user_id
                if owner in owners:
                    raise ValueError
                accounts[profile_id] = account
                owners.add(owner)
        except (AttributeError, TypeError, ValueError):
            raise SpeakerError("storage") from None
        self._revoked = revoked
        self._accounts = accounts

    def close(self) -> None:
        self._closed = True

    @property
    def uncertain(self) -> bool:
        return self._store.uncertain

    def revoke(self, ids: frozenset[str]) -> None:
        self._revoked = ids

    def linked(self, profile_id: str) -> bool:
        return (
            not self._closed
            and not self.uncertain
            and self._accounts is not None
            and profile_id in self._accounts
            and profile_id not in self._revoked
        )

    def has_for_server(self, server) -> bool:
        # После ошибки чтения нельзя считать, что личных пользователей нет.
        return self._closed or self.uncertain or self._accounts is None or any(
            row.server == server for row in self._accounts.values()
        )

    def for_profile(self, profile_id, music, server, mass):
        if self.linked(profile_id):
            account = self._accounts[profile_id]
            if account.matches(server, mass, music):
                return account
        return None

    def profile_for_user(self, mass, user_id) -> str | None:
        if not self._closed and not self.uncertain and self._accounts is not None:
            return next((
                profile_id for profile_id, account in self._accounts.items()
                if profile_id not in self._revoked
                and (account.server_id, account.user_id) == (mass.server_info.server_id, user_id)
            ), None)
        return None

    async def remove_many(self, ids: frozenset[str]) -> None:
        accounts = self._loaded()
        if ids & accounts.keys():
            await self._save({key: row for key, row in accounts.items() if key not in ids})

    async def prepare(self, music: dict, token: str):
        if not token or token != token.strip():
            raise SpeakerError("invalid")

        from music_assistant_client.exceptions import MusicAssistantClientException
        from music_assistant_models.errors import (
            AuthenticationFailed, AuthenticationRequired, InsufficientPermissions,
            InvalidToken, MusicAssistantError,
        )

        server, username = music.get("server"), music.get("username")
        if not server or not username:
            raise SpeakerError("invalid")
        if (mass := loaded_mass(self.hass, server)) is None:
            raise SpeakerError("unavailable")
        if not supports_personal(mass):
            raise SpeakerError("invalid")
        server_id, url = mass.server_info.server_id, mass.server_url
        try:
            async with asyncio.timeout(10), self._connect(url, token) as client:
                if not supports_personal(client) or client.server_info.server_id != server_id:
                    raise SpeakerError("invalid")
                user = await client.auth.get_current_user()
        except (AuthenticationFailed, AuthenticationRequired, InsufficientPermissions, InvalidToken):
            raise SpeakerError("invalid") from None
        except (MusicAssistantClientException, MusicAssistantError, OSError, TimeoutError):
            raise SpeakerError("unavailable") from None
        if not user.enabled or user.username != username or not user.user_id:
            raise SpeakerError("invalid")
        return _Account(server, server_id, url, username, user.user_id, token), mass

    def validate_binding(self, profile_id: str, music: dict, binding) -> None:
        account, mass = binding
        server = account.server
        if loaded_mass(self.hass, server) is not mass or not account.matches(server, mass, music):
            raise SpeakerError("stale")
        if any(
            key != profile_id and (row.server_id, row.user_id) == (account.server_id, account.user_id)
            for key, row in self._loaded().items()
        ):
            raise SpeakerError("conflict")

    async def replace(self, profile_id: str, music: dict, binding) -> None:
        self.validate_binding(profile_id, music, binding)
        account, _ = binding
        await self._save({**self._loaded(), profile_id: account})

    def _loaded(self):
        if self._closed:
            raise SpeakerError("unavailable")
        if self.uncertain or self._accounts is None:
            raise SpeakerError("storage")
        return self._accounts

    async def _save(self, accounts):
        await self._store.commit(
            {key: asdict(value) for key, value in accounts.items()},
            lambda: setattr(self, "_accounts", accounts),
        )

    @asynccontextmanager
    async def _connect(self, url, token):
        from music_assistant_client import MusicAssistantClient

        # Клиент 1.8.1 выводит полный auth-кадр в DEBUG. Не меняем уровни логгеров
        # HA и отключаем трассировку кадров только у этого приватного запроса.
        logger = logging.getLogger("music_assistant_client.connection")

        def keep_other_traces(record):
            return record.levelno != logging.DEBUG or not _PRIVATE_MA_TRACE.get()

        client = MusicAssistantClient(url, async_get_clientsession(self.hass), token=token)
        logger.addFilter(keep_other_traces)
        marker = _PRIVATE_MA_TRACE.set(True)
        entered = False
        try:
            async with client:
                entered = True
                yield client
        finally:
            try:
                # __aexit__ не вызывается при ошибке или таймауте в __aenter__.
                if not entered:
                    await client.disconnect()
            finally:
                _PRIVATE_MA_TRACE.reset(marker)
                logger.removeFilter(keep_other_traces)

    @asynccontextmanager
    async def verified_client(self, account):
        async with self._connect(account.server_url, account.token) as client:
            if not supports_personal(client) or client.server_info.server_id != account.server_id:
                raise SpeakerError("unavailable")
            user = await client.auth.get_current_user()
            if not user.enabled or (user.user_id, user.username) != (account.user_id, account.username):
                raise SpeakerError("unavailable")
            yield client
