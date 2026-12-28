from __future__ import annotations

import asyncio
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters.input.fastapi.routers import portability_router


@pytest.mark.parametrize("error", [asyncio.CancelledError, RuntimeError])
async def test_interrupted_upload_removes_partial_spool(tmp_path: Path, monkeypatch, error) -> None:
    original = portability_router.tempfile.mkstemp
    monkeypatch.setattr(portability_router.tempfile, "mkstemp", lambda **kw: original(dir=tmp_path, **kw))

    async def stream():
        yield b"private partial data"
        raise error()

    request = SimpleNamespace(headers={"content-type": "application/x-ndjson", "X-Rekipe-Content-Sha256": "0" * 64}, stream=stream)
    with pytest.raises(error):
        await portability_router._spool_verified(request)
    assert list(tmp_path.iterdir()) == []


async def test_completed_upload_remains_available_to_caller(tmp_path: Path, monkeypatch) -> None:
    original = portability_router.tempfile.mkstemp
    monkeypatch.setattr(portability_router.tempfile, "mkstemp", lambda **kw: original(dir=tmp_path, **kw))
    body = b"{}\n"

    async def stream():
        yield body

    digest = sha256(body).hexdigest()
    request = SimpleNamespace(headers={"content-type": "application/x-ndjson", "X-Rekipe-Content-Sha256": digest}, stream=stream)
    path, checksum = await portability_router._spool_verified(request)
    assert path.read_bytes() == body and checksum == digest
    path.unlink()
