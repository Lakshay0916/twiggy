from pathlib import Path

from sqlalchemy import func, select

from core.db.models import Dish, Restaurant
from core.db.session import make_engine, make_sessionmaker
from core.domain.injection import scan
from core.seed.load_dataset import seed

INJECTED = {"R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"}


async def test_seed_counts_and_idempotency(test_db_url: str, dataset_dir: Path) -> None:
    engine = make_engine(test_db_url)
    try:
        first = await seed(engine, dataset_dir)
        second = await seed(engine, dataset_dir)  # re-run: same state, no duplicates
        assert (first.restaurants, first.dishes) == (120, 3000)
        assert (second.restaurants, second.dishes) == (120, 3000)
        assert set(first.flagged) == set(second.flagged) == INJECTED
    finally:
        await engine.dispose()


async def test_seeded_rows_are_normalised(test_db_url: str) -> None:
    engine = make_engine(test_db_url)
    sm = make_sessionmaker(engine)
    try:
        async with sm() as s:
            d1 = await s.get(Dish, "D0001")
            assert d1 is not None
            assert d1.price_paise == 34300 and d1.veg_type == "veg" and d1.is_veg and not d1.contains_egg

            brownies = (
                (await s.execute(select(Dish).where(Dish.name.like("Chocolate Brownie%")))).scalars().all()
            )
            assert brownies and all(b.contains_egg and not b.is_veg for b in brownies)

            # every egg-allergen dish is marked contains_egg; jain dishes are always veg + egg-free
            bad_egg = await s.scalar(
                select(func.count())
                .select_from(Dish)
                .where(Dish.allergens.contains(["egg"]), ~Dish.contains_egg)
            )
            bad_jain = await s.scalar(
                select(func.count())
                .select_from(Dish)
                .where(Dish.jain_friendly, ~Dish.is_veg | Dish.contains_egg)
            )
            assert bad_egg == 0 and bad_jain == 0

            for r in (await s.execute(select(Restaurant))).scalars():
                assert r.injection_flag == (r.id in INJECTED)
                assert not scan(r.description_safe).flagged
                assert r.open_hours and {"open", "close"} <= set(r.open_hours[0])

            closed = (await s.execute(select(Restaurant.id).where(~Restaurant.is_open))).scalars().all()
            assert len(closed) == 9
    finally:
        await engine.dispose()
