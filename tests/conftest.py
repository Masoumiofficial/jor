from __future__ import annotations

import base64

import pytest
import pytest_asyncio

from dating_bot.infrastructure.config import Settings
from dating_bot.infrastructure.database import create_all_tables, dispose_engine, make_session_factory
from dating_bot.infrastructure.storage import LocalObjectStorage
from dating_bot.repositories.reference import ReferenceRepository
from dating_bot.shared.locales import LocaleLoader


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        app_env="test",
        bot_token="test-token",
        database_url="sqlite+aiosqlite://",
        field_encryption_kek=base64.b64encode(b"k" * 32).decode(),
        blind_index_pepper="test-pepper-please-rotate",
        storage_provider="local",
        local_storage_path=str(tmp_path / "storage"),
    )


@pytest.fixture()
def loader() -> LocaleLoader:
    return LocaleLoader(default_locale="fa")


@pytest_asyncio.fixture()
async def session_factory(settings: Settings):
    factory = make_session_factory(settings.database_url)
    await create_all_tables(factory)
    async with factory() as session:
        repository = ReferenceRepository(session)
        await repository.seed()
        await repository.seed_adjacencies()
        await session.commit()
    yield factory
    await dispose_engine(factory)


@pytest_asyncio.fixture()
async def session(session_factory):
    async with session_factory() as db_session:
        yield db_session


@pytest.fixture()
def photos_storage(settings: Settings) -> LocalObjectStorage:
    return LocalObjectStorage(settings.local_storage_path + "/photos")  # type: ignore[arg-type]


@pytest.fixture()
def evidence_storage(settings: Settings) -> LocalObjectStorage:
    return LocalObjectStorage(settings.local_storage_path + "/evidence")  # type: ignore[arg-type]
