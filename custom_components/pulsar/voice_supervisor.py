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
_APP_SUFFIX = "_pulsar_alisa"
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


async def async_installed_app(client: SupervisorClient) -> InstalledAddonComplete | None:
    from aiohasupervisor.exceptions import SupervisorError

    try:
        installed = await client.addons.list()
        if not any(app.slug.endswith(_APP_SUFFIX) for app in installed):
            return None
        repository = await _async_find_repository(client)
        if repository is None:
            return None
        slug = f"{repository.slug}{_APP_SUFFIX}"
        if not any(app.slug == slug for app in installed):
            return None
        app = await client.addons.addon_info(slug)
        _check_app(app, slug, repository.slug)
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


async def _async_install_source(
    hass: HomeAssistant, client: SupervisorClient
) -> Repository:
    from aiohasupervisor.exceptions import SupervisorError

    try:
        return await _async_find_repository(client) or await _async_add_repository(
            hass, client
        )
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("repository") from err


async def async_ensure_app(
    hass: HomeAssistant, client: SupervisorClient, stage: Callable[[str], None]
) -> InstalledAddonComplete:
    from aiohasupervisor.exceptions import SupervisorError

    app = await async_installed_app(client)
    if app is None:
        repository = (await _async_install_source(hass, client)).slug
        slug = f"{repository}{_APP_SUFFIX}"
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
                    return app
                if app.state in {"stopped", "error"} and may_start:
                    may_start = False
                    await client.addons.start_addon(slug)
                elif app.state == "startup":
                    await asyncio.sleep(_POLL_INTERVAL)
                else:
                    raise VoiceError("starting")
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("starting") from err


async def async_uninstall_app(
    client: SupervisorClient,
    slug: str,
    confirm: Callable[[InstalledAddonComplete], None],
) -> None:
    from aiohasupervisor.exceptions import SupervisorError
    from aiohasupervisor.models.addons import AddonsUninstall

    app = await async_installed_app(client)
    if not app or app.slug != slug:
        raise VoiceError("conflict")
    confirm(app)
    try:
        await client.addons.uninstall_addon(slug, AddonsUninstall(remove_config=True))
    except (SupervisorError, TimeoutError) as err:
        raise VoiceError("removing") from err
