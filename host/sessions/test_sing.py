import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from . import sing
from .app import create_app, wav

CLIP = wav(b"\1\0" * 2400)
SONG = {"caption": "钢琴和弦", "lyrics": "[Verse]\nAn open sky", "duration": 10, "seed": 7}


@pytest.fixture
def music(monkeypatch):
    monkeypatch.setenv("OPENVOICE_LABS", "1")
    monkeypatch.setenv("OPENVOICE_MUSIC_URL", "https://music.example/ace/")
    monkeypatch.setenv("OPENVOICE_TTS_URL", "https://music.example/ace")
    monkeypatch.setenv("OPENVOICE_TTS_KEY", "speech-only")
    monkeypatch.delenv("OPENVOICE_MUSIC_KEY", raising=False)
    monkeypatch.delenv("OPENVOICE_TOKEN", raising=False)
    monkeypatch.setattr(sing, "POLL_SECONDS", 0)
    calls = []

    async def serve(request):
        calls.append((request.method, str(request.url), request.headers.get("authorization"),
                      json.loads(request.content) if request.content else None))
        return await reply(request)

    async def normal(request):
        if request.method == "POST":
            return httpx.Response(202, json={"id": "song_1", "status": "queued"})
        if request.url.path.endswith("/wav"):
            return httpx.Response(200, content=CLIP)
        return httpx.Response(200, json={"status": "complete"})

    reply = normal

    def set_reply(fn):
        nonlocal reply
        reply = fn

    return lambda: TestClient(create_app(httpx.MockTransport(serve)), base_url="http://127.0.0.1"), calls, set_reply


@pytest.mark.parametrize("key", [None, "music-only"])
def test_sing_submits_once_polls_and_downloads(music, monkeypatch, key):
    if key:
        monkeypatch.setenv("OPENVOICE_MUSIC_KEY", key)
    client, calls, _ = music
    with client() as c:
        assert c.get("/v1/capabilities").json()["sing"] == {"enabled": True, "model": sing.MODEL}
        response = c.post("/v1/sing", json=SONG)
    assert response.status_code == 200 and response.content == CLIP
    assert response.headers["content-type"] == "audio/wav" and response.headers["cache-control"] == "no-store"
    auth = f"Bearer {key}" if key else None
    base = "https://music.example/ace/api/sessions"
    assert calls == [("POST", base, auth, SONG), ("GET", base + "/song_1", auth, None),
                     ("GET", base + "/song_1/wav", auth, None)]


@pytest.mark.parametrize("labs,url", [("0", "http://music.example"), ("1", "none")])
def test_music_requires_opt_in(music, monkeypatch, labs, url):
    monkeypatch.setenv("OPENVOICE_LABS", labs)
    monkeypatch.setenv("OPENVOICE_MUSIC_URL", url)
    client, calls, _ = music
    with client() as c:
        assert c.get("/v1/capabilities").json()["sing"] == {"enabled": False, "model": None}
        assert c.post("/v1/sing", json=SONG).status_code == 409
    assert not calls


@pytest.mark.parametrize("url", ["http://music.example", "https://user:pass@music.example", "https://music.example/?key=x"])
def test_rejects_unsafe_music_settings(music, monkeypatch, url):
    monkeypatch.setenv("OPENVOICE_MUSIC_URL", url)
    with pytest.raises(ValueError, match="OPENVOICE_MUSIC_URL"):
        create_app()


def test_auth_and_bad_music_requests_never_reach_provider(music, monkeypatch):
    monkeypatch.setenv("OPENVOICE_TOKEN", "host-only")
    client, calls, _ = music
    with client() as c:
        assert c.post("/v1/sing", json=SONG).status_code == 401
        headers = {"Authorization": "Bearer host-only"}
        for bad in ({}, {"caption": "  "}, dict(SONG, duration=61), dict(SONG, url="https://other.example")):
            assert c.post("/v1/sing", json=bad, headers=headers).status_code == 400
        assert c.post("/v1/sing", content=b" " * (sing.MAX_REQUEST_BYTES + 1), headers=headers).status_code == 413
    assert not calls


@pytest.mark.parametrize("answer, audio, expected_calls, status", [
    ({"id": "../admin", "status": "complete"}, None, 1, 502),
    ({"id": "song", "status": "failed"}, None, 1, 502),
    ({"id": "song", "status": "stopped"}, None, 1, 502),
    ({"id": "song", "status": "complete"}, CLIP[:-2], 2, 502),
    ({"id": "song", "status": "complete"}, b'{"error": "no audio"}', 2, 502),
    (307, None, 1, 502),
    (503, None, 1, 503),
])
def test_music_error_is_not_partial_audio_or_a_retry(music, answer, audio, expected_calls, status):
    client, calls, set_reply = music

    async def reply(req):
        if req.method == "GET":
            return httpx.Response(200, content=audio)
        if isinstance(answer, int):
            return httpx.Response(answer, headers={"location": "https://other.example"})
        return httpx.Response(200, json=answer)
    set_reply(reply)

    with client() as c:
        assert c.post("/v1/sing", json=SONG).status_code == status
    assert len(calls) == expected_calls


def test_poll_timeout_releases_music_slot(music, monkeypatch):
    client, calls, set_reply = music
    monkeypatch.setattr(sing, "MAX_SECONDS", 0.1)

    async def reply(req):
        if req.method == "GET":
            await asyncio.sleep(1)
        return httpx.Response(200, json={"id": "slow", "status": "running"})
    set_reply(reply)
    with client() as c:
        for _ in range(2):
            assert c.post("/v1/sing", json=SONG).status_code == 503
    assert [call[0] for call in calls] == ["POST", "GET", "POST", "GET"]


@pytest.mark.parametrize("compressed", [False, True])
def test_sing_bounds_audio_body(music, monkeypatch, compressed):
    client, calls, set_reply = music
    monkeypatch.setattr(sing, "MAX_BYTES", len(CLIP) - 1 if not compressed else len(CLIP))

    async def reply(req):
        if req.method == "POST":
            return httpx.Response(200, json={"id": "song", "status": "complete"})
        headers = {"content-encoding": "gzip"} if compressed else {}

        async def chunks():
            yield CLIP[:20]
            yield CLIP[20:]
        return httpx.Response(200, content=chunks(), headers=headers)
    set_reply(reply)

    with client() as c:
        assert c.post("/v1/sing", json=SONG).status_code == 502
    assert len(calls) == 2
