"""Object storage abstraction (local filesystem for dev, S3 for production)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

from dating_bot.infrastructure.config import Settings


class ObjectStorage(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> str: ...
    async def get(self, key: str) -> bytes: ...
    async def delete(self, key: str) -> None: ...
    async def exists(self, key: str) -> bool: ...


class LocalObjectStorage:
    def __init__(self, base_path: Path) -> None:
        self._base = Path(base_path)

    def _resolve(self, key: str) -> Path:
        target = (self._base / key).resolve()
        base = self._base.resolve()
        if not str(target).startswith(str(base) + "/") and target != base:
            raise ValueError("object key escapes storage root")
        return target

    async def put(self, key: str, data: bytes, content_type: str) -> str:
        def _write() -> str:
            path = self._resolve(key)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
            return key

        return await asyncio.to_thread(_write)

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(lambda: self._resolve(key).read_bytes())

    async def delete(self, key: str) -> None:
        def _delete() -> None:
            path = self._resolve(key)
            if path.is_file():
                path.unlink()

        await asyncio.to_thread(_delete)

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(lambda: self._resolve(key).is_file())


class S3ObjectStorage:
    """Thin S3 adapter over boto3 (sync client called in a thread)."""

    def __init__(self, settings: Settings, bucket: str) -> None:
        self._bucket = bucket
        self._settings = settings
        self._client = None  # built lazily so tests never need boto3 creds

    def _get_client(self):
        if self._client is None:
            import boto3

            self._client = boto3.client(
                "s3",
                endpoint_url=self._settings.s3_endpoint_url or None,
                aws_access_key_id=self._settings.s3_access_key_id or None,
                aws_secret_access_key=self._settings.s3_secret_access_key or None,
                region_name=self._settings.s3_region,
            )
        return self._client

    async def put(self, key: str, data: bytes, content_type: str) -> str:
        client = self._get_client()
        await asyncio.to_thread(
            lambda: client.put_object(Bucket=self._bucket, Key=key, Body=data, ContentType=content_type)
        )
        return key

    async def get(self, key: str) -> bytes:
        client = self._get_client()
        resp = await asyncio.to_thread(lambda: client.get_object(Bucket=self._bucket, Key=key))
        return resp["Body"].read()

    async def delete(self, key: str) -> None:
        client = self._get_client()
        await asyncio.to_thread(lambda: client.delete_object(Bucket=self._bucket, Key=key))

    async def exists(self, key: str) -> bool:
        client = self._get_client()

        def _head() -> bool:
            try:
                client.head_object(Bucket=self._bucket, Key=key)
                return True
            except client.exceptions.ClientError:
                return False

        return await asyncio.to_thread(_head)


def make_storage(settings: Settings, kind: str) -> ObjectStorage:
    """kind is 'photos' or 'evidence'."""
    if settings.storage_provider == "s3":
        bucket = (
            settings.s3_bucket_photos
            if kind == "photos"
            else settings.s3_bucket_media
            if kind == "media"
            else settings.s3_bucket_evidence
        )
        return S3ObjectStorage(settings, bucket)
    return LocalObjectStorage(Path(settings.local_storage_path) / kind)
