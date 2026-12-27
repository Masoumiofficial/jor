"""Reference-data repository: provinces, cities, interest tags."""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from dating_bot.repositories import reference_data
from dating_bot.repositories.models import City, CityAdjacency, InterestTag, Province


class ReferenceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def seed(self) -> None:
        """Idempotent upsert of the bundled reference data."""
        for order, (code, name_fa, name_en) in enumerate(reference_data.PROVINCES):
            province = await self.session.get(Province, code)
            if province is None:
                self.session.add(Province(code=code, name_fa=name_fa, name_en=name_en, sort_order=order))
            else:
                province.name_fa, province.name_en, province.sort_order = name_fa, name_en, order

        await self.session.flush()
        existing_cities = {
            (c.province_code, c.name_fa)
            for c in (await self.session.scalars(select(City))).all()
        }
        for code, _fa, _en in reference_data.PROVINCES:
            for city_name in reference_data.CITIES_BY_PROVINCE.get(code, []):
                if (code, city_name) not in existing_cities:
                    self.session.add(
                        City(
                            province_code=code,
                            name_fa=city_name,
                            is_outside_iran=(code == "outside_iran"),
                        )
                    )

        for code, label_fa, label_en, category in reference_data.INTEREST_TAGS:
            tag = await self.session.get(InterestTag, code)
            if tag is None:
                self.session.add(
                    InterestTag(code=code, label_fa=label_fa, label_en=label_en, category=category)
                )
            else:
                tag.label_fa, tag.label_en, tag.category, tag.is_active = label_fa, label_en, category, True
        await self.session.flush()

    async def list_provinces(self) -> list[Province]:
        result = await self.session.scalars(select(Province).order_by(Province.sort_order))
        return list(result.all())

    async def get_province(self, code: str) -> Province | None:
        return await self.session.get(Province, code)

    async def list_cities(
        self, province_code: str, *, offset: int = 0, limit: int = 8
    ) -> tuple[list[City], int]:
        total = (
            await self.session.scalar(
                select(func.count()).select_from(City).where(City.province_code == province_code)
            )
        ) or 0
        result = await self.session.scalars(
            select(City)
            .where(City.province_code == province_code)
            .order_by(City.id)
            .offset(offset)
            .limit(limit)
        )
        return list(result.all()), int(total)

    async def get_city(self, city_id: int) -> City | None:
        return await self.session.get(City, city_id)

    async def seed_adjacencies(self) -> None:
        """Idempotent insert of curated neighbouring-city pairs."""
        cities = (await self.session.scalars(select(City))).all()
        by_name = {(c.province_code, c.name_fa): c.id for c in cities}
        existing = {
            (row.city_a_id, row.city_b_id)
            for row in (await self.session.scalars(select(CityAdjacency))).all()
        }
        for left, right in reference_data.CITY_ADJACENCY_PAIRS:
            a = by_name.get(left)
            b = by_name.get(right)
            if a is None or b is None:
                continue
            pair = (min(a, b), max(a, b))
            if pair not in existing:
                self.session.add(CityAdjacency(city_a_id=pair[0], city_b_id=pair[1]))
        await self.session.flush()

    async def list_adjacent_pairs(self) -> set[tuple[int, int]]:
        rows = (await self.session.scalars(select(CityAdjacency))).all()
        return {(row.city_a_id, row.city_b_id) for row in rows}

    async def find_city(self, province_code: str, name_fa: str) -> City | None:
        result = await self.session.scalars(
            select(City).where(City.province_code == province_code, City.name_fa == name_fa)
        )
        return result.first()

    async def list_tags(self) -> list[InterestTag]:
        result = await self.session.scalars(
            select(InterestTag).where(InterestTag.is_active.is_(True)).order_by(InterestTag.code)
        )
        return list(result.all())

    async def tags_exist(self, codes: list[str]) -> bool:
        if not codes:
            return True
        found = (
            await self.session.scalars(
                select(InterestTag.code).where(InterestTag.code.in_(codes), InterestTag.is_active.is_(True))
            )
        ).all()
        return set(found) == set(codes)
