"""Токены личных аккаунтов MA не входят в реестр профилей или его снимки."""

import asyncio
import errno
import logging
import socket
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from ipaddress import IPv6Address, ip_address, ip_network

from aiohttp import ClientError, ClientSession, TCPConnector
from aiohttp.abc import AbstractResolver
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from packaging.version import InvalidVersion, Version
from yarl import URL

from .music import MA
from .speaker_api import SpeakerError

MIN_VERSION = Version("2.11.0")
MIN_SCHEMA = 101
_PRIVATE_MA_TRACE = ContextVar("pulsar_private_ma_trace", default=False)
_TRUSTED_MA_NETWORKS = tuple(
    ip_network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")
)


class _MAResolver(AbstractResolver):
    def __init__(self, connector):
        self._connector = connector

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        records = await self._connector.async_resolve_host(host)
        return [
            dict(record, port=port) for record in records
            if family in (socket.AF_UNSPEC, record["family"])
        ]

    async def close(self):
        # Резолвером (включая mDNS и DNS Supervisor) владеет HA.
        pass


def _private_ma_socket(addr_info):
    family, kind, proto, _, addr = addr_info
    ip = ip_address(addr[0])
    if isinstance(ip, IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    # Проверяем адрес именно этого соединения, а не отдельный ответ DNS:
    # имя MA, в том числе имя приложения Supervisor, не доказывает локальность.
    if not ip.is_loopback and not any(ip in network for network in _TRUSTED_MA_NETWORKS):
        raise OSError(errno.EACCES, "Music Assistant requires TLS outside private networks")
    return socket.socket(family, kind, proto)


class _PrivateWebSocket:
    def __init__(self, session):
        self._session = session

    def ws_connect(self, url, **kwargs):
        # Личный запрос ограничен 10 с. Heartbeat MA через 55 с не нужен,
        # а aiohttp может запланировать его заново при получении ответа на CLOSE.
        kwargs["heartbeat"] = None
        kwargs["max_msg_size"] = 4 * 1024 * 1024
        return self._session.ws_connect(url, **kwargs)


@asynccontextmanager
async def _private_ma_session(hass, url):
    try:
        base = URL(url)
        scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(base.scheme)
        if not scheme or base.user is not None or base.query_string or base.fragment:
            raise ValueError
        origin = base.with_scheme(scheme).origin()
    except ValueError:
        raise SpeakerError("unavailable") from None

    async def check_handshake(request, handler):
        # MA 1.8.1 меняет "http" во всей строке, а aiohttp.ws_connect
        # по умолчанию следует редиректам. Не доверяем ни одному новому адресу.
        if request.url.origin() != origin or (scheme == "wss" and request.ssl is not True):
            raise ClientError("Unexpected Music Assistant transport")
        response = await handler(request)
        if 300 <= response.status < 400:
            response.close()
            raise ClientError("Unexpected Music Assistant redirect")
        return response

    ha_connector = async_get_clientsession(hass).connector
    local = scheme == "ws"
    connector = (
        TCPConnector(resolver=_MAResolver(ha_connector), socket_factory=_private_ma_socket)
        if local else ha_connector
    )
    async with ClientSession(
        connector=connector, connector_owner=local, middlewares=(check_handshake,),
    ) as session:
        yield _PrivateWebSocket(session)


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
        self.revision = 0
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
        self._publish(accounts)

    def _publish(self, accounts) -> None:
        self._accounts = accounts
        self.revision += 1

    def close(self) -> None:
        self._closed = True

    @property
    def uncertain(self) -> bool:
        return self._store.uncertain

    def revoke(self, ids: frozenset[str]) -> None:
        if self._revoked != ids:
            self._revoked = ids
            self.revision += 1

    def linked(self, profile_id: str) -> bool:
        return (
            not self._closed
            and not self.uncertain
            and self._accounts is not None
            and profile_id in self._accounts
            and profile_id not in self._revoked
        )

    def unlinked(self, profile_id: str) -> bool:
        # Отзыв или ошибка хранилища — не разрешение записать лайк другому пользователю.
        return (
            not self._closed and not self.uncertain and self._accounts is not None
            and profile_id not in self._accounts and profile_id not in self._revoked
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
            async with asyncio.timeout(10), self._connect(url, token, server_id) as client:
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
            lambda: self._publish(accounts),
        )

    @asynccontextmanager
    async def _connect(self, url, token, server_id):
        from music_assistant_client import MusicAssistantClient
        from music_assistant_client.exceptions import CannotConnect

        class BoundClient(MusicAssistantClient):
            async def send_command(self, command, *args, **kwargs):
                # MA объявляет server_id до auth внутри __aenter__. По прежнему URL
                # уже мог запуститься другой экземпляр: не отдаём ему токен.
                if command == "auth" and (
                    not supports_personal(self) or self.server_info.server_id != server_id
                ):
                    raise CannotConnect("Unexpected Music Assistant server")
                return await super().send_command(command, *args, **kwargs)

        # Клиент 1.8.1 выводит полный auth-кадр в DEBUG. Не меняем уровни логгеров
        # HA и отключаем трассировку кадров только у этого приватного запроса.
        logger = logging.getLogger("music_assistant_client.connection")

        def keep_other_traces(record):
            return record.levelno != logging.DEBUG or not _PRIVATE_MA_TRACE.get()

        async with _private_ma_session(self.hass, url) as session:
            client = BoundClient(url, session, token=token)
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
        async with self._connect(account.server_url, account.token, account.server_id) as client:
            if not supports_personal(client) or client.server_info.server_id != account.server_id:
                raise SpeakerError("unavailable")
            user = await client.auth.get_current_user()
            if not user.enabled or (user.user_id, user.username) != (account.user_id, account.username):
                raise SpeakerError("unavailable")
            yield client
