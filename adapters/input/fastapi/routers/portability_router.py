from __future__ import annotations

from collections.abc import AsyncIterator
import hashlib
from pathlib import Path
import tempfile
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse

from application.portability import (
    MealPlannerPortabilityService,
    PortabilityValidationError,
)

_MAX_BYTES = 512 * 1024 * 1024
_MAX_LINES = 100_000


class PortabilityRouter:
    def __init__(self, service: MealPlannerPortabilityService) -> None:
        self._service = service
        self.router = APIRouter(prefix="/v1/portability", tags=["portability"])
        self.router.add_api_route("/export", self.export_portability, methods=["GET"])
        self.router.add_api_route(
            "/imports/{import_id}/dry-run",
            self.dry_run_import,
            methods=["POST"],
        )
        self.router.add_api_route(
            "/imports/{import_id}/apply",
            self.apply_import,
            methods=["POST"],
        )

    async def export_portability(self) -> StreamingResponse:
        count = await self._service.object_count()
        return StreamingResponse(
            self._service.export_lines(expected_count=count),
            media_type="application/x-ndjson",
            headers={
                "X-Rekipe-Schema-Version": self._service.schema_version,
                "X-Rekipe-Object-Count": str(count),
                "Cache-Control": "no-store",
            },
        )

    async def dry_run_import(self, request: Request, import_id: UUID) -> dict:
        del import_id
        path: Path | None = None
        try:
            path, checksum = await _spool_verified(request)
            return await self._service.validate(
                _file_lines(path),
                expected_sha256=checksum,
            )
        except PortabilityValidationError as exc:
            raise _invalid(exc) from exc
        finally:
            if path is not None:
                path.unlink(missing_ok=True)

    async def apply_import(self, request: Request, import_id: UUID) -> dict:
        del import_id
        path: Path | None = None
        try:
            path, checksum = await _spool_verified(request)
            await self._service.validate(
                _file_lines(path),
                expected_sha256=checksum,
            )
            return await self._service.apply(
                None,
                expected_sha256=checksum,
                strategy=request.headers.get("X-Rekipe-Collision-Strategy", ""),
                source_path=path,
            )
        except PortabilityValidationError as exc:
            raise _invalid(exc) from exc
        finally:
            if path is not None:
                path.unlink(missing_ok=True)


async def _spool_verified(request: Request) -> tuple[Path, str]:
    if (
        request.headers.get("content-type", "").split(";", 1)[0]
        != "application/x-ndjson"
    ):
        raise HTTPException(
            status_code=415,
            detail={"code": "unsupported_media_type"},
        )
    expected = _required_checksum(request)
    handle, raw_path = tempfile.mkstemp(prefix="rekipe-portability-", suffix=".ndjson")
    path = Path(raw_path)
    digest = hashlib.sha256()
    total = 0
    lines = 0
    last_byte = b""
    try:
        with open(handle, "wb", closefd=True) as output:
            async for chunk in request.stream():
                total += len(chunk)
                if total > _MAX_BYTES:
                    raise PortabilityValidationError(
                        "content_too_large",
                        "Flux trop volumineux",
                    )
                digest.update(chunk)
                lines += chunk.count(b"\n")
                if lines > _MAX_LINES:
                    raise PortabilityValidationError(
                        "too_many_objects",
                        "Trop d'objets",
                    )
                if chunk:
                    last_byte = chunk[-1:]
                output.write(chunk)
        if total and last_byte != b"\n":
            lines += 1
        if lines > _MAX_LINES:
            raise PortabilityValidationError("too_many_objects", "Trop d'objets")
        if digest.hexdigest() != expected:
            raise PortabilityValidationError(
                "content_checksum_invalid",
                "Checksum invalide",
            )
        return path, expected
    except BaseException:
        path.unlink(missing_ok=True)
        raise


async def _file_lines(path: Path) -> AsyncIterator[bytes]:
    with path.open("rb") as source:
        while line := source.readline():
            if not line.strip():
                raise PortabilityValidationError(
                    "invalid_ndjson",
                    "Les lignes vides sont interdites",
                )
            yield line


def _required_checksum(request: Request) -> str:
    checksum = request.headers.get("X-Rekipe-Content-Sha256", "")
    try:
        if len(checksum) != 64:
            raise ValueError
        bytes.fromhex(checksum)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail={"code": "content_checksum_required"},
        ) from exc
    return checksum


def _invalid(exc: PortabilityValidationError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"code": exc.code, "message": exc.message},
    )
