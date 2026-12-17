"""A text-to-song adapter for the ACE Music V1 Flash HTTP service."""
import asyncio
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from ..router import Route
from .speech import has_audio

MODEL = "ACE-Music-V1-Flash"
MAX_SECONDS = 240
MAX_BYTES = 32 * 1024 * 1024
MAX_REQUEST_BYTES = 64 * 1024
MAX_JSON_BYTES = 256 * 1024
POLL_SECONDS = 1


class MusicFailed(Exception):
    """The music service did not return a complete, usable song."""


class MusicUnavailable(Exception):
    """The music service is not ready or is over capacity."""


def configured():
    """An explicit Labs opt-in and administrator-set URL, never a URL from the request."""
    url = os.getenv("OPENVOICE_MUSIC_URL", "").rstrip("/")
    if os.getenv("OPENVOICE_LABS") != "1" or url in ("", "none"):
        return None
    try:
        target = urlsplit(url)
        httpx.URL(url)
    except (ValueError, httpx.InvalidURL):
        raise ValueError("OPENVOICE_MUSIC_URL is not a valid base URL.") from None
    route = Route(url, MODEL, os.getenv("OPENVOICE_MUSIC_KEY", ""))
    if (not target.hostname or target.username is not None or target.password is not None
            or "?" in url or "#" in url or any(c.isspace() for c in url)
            or "\\" in url or target.scheme not in ("http", "https")):
        raise ValueError("OPENVOICE_MUSIC_URL must be an HTTP(S) base URL without credentials, query or fragment.")
    if not route.local and target.scheme != "https":
        raise ValueError("OPENVOICE_MUSIC_URL must use HTTPS off this device.")
    return route


async def _read(client, route, method, path, limit, **kwargs):
    headers = {"Accept-Encoding": "identity"}
    if route.key:
        headers["Authorization"] = f"Bearer {route.key}"
    # Do not inherit TTS/LLM keys, even if their configured origin is the same. Never follow redirects.
    async with client.stream(method, route.url + path, auth=None, headers=headers,
                             follow_redirects=False, timeout=MAX_SECONDS, **kwargs) as response:
        if response.status_code in (429, 503):
            raise MusicUnavailable
        if not 200 <= response.status_code < 300:
            raise MusicFailed
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise MusicFailed
        data = bytearray()
        async for chunk in response.aiter_bytes():
            if len(data) + len(chunk) > limit:
                raise MusicFailed
            data.extend(chunk)
    return data


async def _session(client, route, method, path, **kwargs):
    data = await _read(client, route, method, path, MAX_JSON_BYTES, **kwargs)
    try:
        info = json.loads(data)
    except (ValueError, RecursionError):
        raise MusicFailed from None
    if not isinstance(info, dict):
        raise MusicFailed
    return info


async def synthesize(client, route, options):
    """Submit once, poll to completion, then return one WAV. Do not retry job creation."""
    async with asyncio.timeout(MAX_SECONDS):
        info = await _session(client, route, "POST", "/api/sessions", json=options)
        ident = info.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", ident):
            raise MusicFailed
        path = f"/api/sessions/{ident}"
        while (state := info.get("status")) != "complete":
            if state not in ("created", "queued", "running"):
                raise MusicFailed
            await asyncio.sleep(POLL_SECONDS)
            info = await _session(client, route, "GET", path)
        audio = await _read(client, route, "GET", path + "/wav", MAX_BYTES)
        if not has_audio(audio):
            raise MusicFailed
        # Unlike a live stream, an exported WAV must contain all its declared RIFF bytes.
        if int.from_bytes(audio[4:8], "little") != len(audio) - 8:
            raise MusicFailed
        return bytes(audio)
