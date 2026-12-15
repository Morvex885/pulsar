"""Чтение ответов внешних поставщиков погоды и курсов."""

from aiohttp import ClientResponse
from homeassistant.util.json import json_loads

_MAX_BYTES = 1024 * 1024


async def read_json(response: ClientResponse):
    # Content-Length может отсутствовать или описывать сжатое тело.
    data = bytearray()
    async for chunk in response.content.iter_chunked(65536):
        if len(data) + len(chunk) > _MAX_BYTES:
            raise ValueError("JSON response too large")
        data.extend(chunk)
    return json_loads(data)
