"""Выбор и установка приложения Алисы через Supervisor."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from aiohasupervisor import SupervisorClient
    from aiohasupervisor.models.addons import InstalledAddonComplete, Repository
    from homeassistant.core import HomeAssistant

_REPOSITORY_URL = "https://github.com/Morvex885/pulsar"
_REPOSITORY_KEY = _REPOSITORY_URL.casefold()
_LOCAL_SLUG = "local_pulsar_alisa"
_VOICES_URL = "https://github.com/Morvex885/pulsar-voices"
_INSTALL_TIMEOUT = 15 * 60
_START_TIMEOUT = 120
_POLL_INTERVAL = 2


class VoiceError(Exception):
    """Код ошибки для перевода в панели."""


async def async_client(hass: HomeAssistant) -> SupervisorClient:
    if "hassio" not in hass.config.components:
        raise VoiceError("no_supervisor")

    try:
        from aiohasupervisor.exceptions import SupervisorError
        from homeassistant.components.hassio.handler import get_supervisor_client
    except ImportError as err:
        raise VoiceError("no_supervisor") from err

    try:
        client = get_supervisor_client(hass)
    except KeyError as err:
        raise VoiceError("no_supervisor") from err

    try:
        info = await client.supervisor.info()
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("no_supervisor") from err
    if info.arch not in {"amd64", "aarch64"}:
        raise VoiceError("unsupported_arch")
    return client


async def _async_find_repository(client: SupervisorClient) -> Repository | None:
    match = None
    for repository in await client.store.repositories_list():
        source = repository.source.casefold().rstrip("/").removesuffix(".git")
        if source != _REPOSITORY_KEY:
            continue
        if match is not None:
            raise VoiceError("conflict")
        match = repository
    return match


async def _async_add_repository(
    hass: HomeAssistant, client: SupervisorClient
) -> Repository:
    from homeassistant.components.hassio.handler import (
        HassioAPIError,
        get_supervisor_passthrough_client,
    )

    try:
        await get_supervisor_passthrough_client(hass).send_command(
            "/store/repositories", payload={"repository": _REPOSITORY_URL}, timeout=120
        )
    except (HassioAPIError, TimeoutError) as err:
        # После таймаута или параллельной установки репозиторий уже может быть доступен.
        if (repository := await _async_find_repository(client)) is None:
            raise VoiceError("repository") from err
        return repository

    if (repository := await _async_find_repository(client)) is None:
        raise VoiceError("repository")
    return repository


def _check_app(app, slug: str, repository: str) -> None:
    if app.slug != slug or app.repository != repository:
        raise VoiceError("conflict")
    if repository == "local" and (
        slug != _LOCAL_SLUG or app.url != _VOICES_URL or app.build
    ):
        raise VoiceError("conflict")


async def async_installed_app(client: SupervisorClient) -> InstalledAddonComplete | None:
    from aiohasupervisor.exceptions import SupervisorError

    try:
        candidates = [
            app for app in await client.addons.list()
            if app.slug.endswith("_pulsar_alisa")
        ]
        if not candidates:
            return None
        sources = {_LOCAL_SLUG: "local"}
        if any(app.slug != _LOCAL_SLUG for app in candidates):
            if repository := await _async_find_repository(client):
                sources[f"{repository.slug}_pulsar_alisa"] = repository.slug
        matches = [app for app in candidates if app.slug in sources]
        if len(matches) > 1:
            raise VoiceError("conflict")
        if not matches:
            return None
        slug = matches[0].slug
        app = await client.addons.addon_info(slug)
        _check_app(app, slug, sources[slug])
        return app
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("repository") from err


async def _async_install_app(
    client: SupervisorClient, slug: str, repository: str
) -> None:
    from aiohasupervisor.exceptions import (
        AppAlreadyInstalledError,
        AppNotFoundError,
        SupervisorError,
        SupervisorNotFoundError,
    )

    async def needs_install() -> bool:
        app = await client.store.addon_info(slug)
        _check_app(app, slug, repository)
        if app.installed:
            return False
        await client.store.addon_availability(slug)
        return True

    try:
        try:
            install = await needs_install()
        except (AppNotFoundError, SupervisorNotFoundError):
            await client.store.reload()
            install = await needs_install()
        if install:
            async with asyncio.timeout(_INSTALL_TIMEOUT):
                await client.store.install_addon(slug)
    except AppAlreadyInstalledError:
        # При гонке проверим принадлежность приложения перед запуском.
        return
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("installing") from err


async def _async_install_source(hass: HomeAssistant, client: SupervisorClient) -> tuple[str, str]:
    from aiohasupervisor.exceptions import (
        AppNotFoundError,
        SupervisorError,
        SupervisorNotFoundError,
    )

    try:
        # Локальная карточка Supervisor может быть установлена до публикации каталога.
        try:
            local = await client.store.addon_info(_LOCAL_SLUG)
        except (AppNotFoundError, SupervisorNotFoundError):
            repository = await _async_find_repository(client)
            if repository is None:
                repository = await _async_add_repository(hass, client)
            return f"{repository.slug}_pulsar_alisa", repository.slug
        _check_app(local, _LOCAL_SLUG, "local")
        return _LOCAL_SLUG, "local"
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("repository") from err


async def async_ensure_app(
    hass: HomeAssistant, client: SupervisorClient, stage: Callable[[str], None]
) -> str:
    from aiohasupervisor.exceptions import SupervisorError

    app = await async_installed_app(client)
    if app is None:
        slug, repository = await _async_install_source(hass, client)
        stage("installing")
        await _async_install_app(client, slug, repository)
    else:
        slug, repository = app.slug, app.repository
    stage("starting")
    try:
        async with asyncio.timeout(_START_TIMEOUT):
            may_start = True
            while True:
                app = await client.addons.addon_info(slug)
                _check_app(app, slug, repository)
                if app.state == "started" and app.hostname:
                    return app.hostname
                if app.state == "stopped" and may_start:
                    await client.addons.start_addon(slug)
                elif app.state == "startup":
                    await asyncio.sleep(_POLL_INTERVAL)
                else:
                    raise VoiceError("starting")
                may_start = False
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("starting") from err


async def async_uninstall_app(client: SupervisorClient, slug: str) -> None:
    from aiohasupervisor.exceptions import SupervisorError
    from aiohasupervisor.models.addons import AddonsUninstall

    app = await async_installed_app(client)
    if not app or app.slug != slug:
        raise VoiceError("conflict")
    try:
        await client.addons.uninstall_addon(slug, AddonsUninstall(remove_config=True))
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("removing") from err
