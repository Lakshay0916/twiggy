"""Idempotent dataset seed.

    python -m core.seed.load_dataset            # uses DATABASE_URL / DATASET_DIR
    python -m core.seed.load_dataset --download # fetch the zip first if missing

Re-running yields the same state (INSERT ... ON CONFLICT DO UPDATE on the dataset ids).
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from core.config import get_settings
from core.db.models import Dish, Restaurant
from core.db.session import make_engine
from core.seed.normalize import RawDish, RawRestaurant, dish_row, restaurant_row

log = logging.getLogger("twiggy.seed")


@dataclass
class SeedReport:
    restaurants: int
    dishes: int
    flagged: list[str]


def download_dataset(url: str, dataset_dir: Path) -> None:
    """Download and safely extract the dataset zip (no path traversal, data files only)."""
    resp = httpx.get(url, follow_redirects=True, timeout=60)
    resp.raise_for_status()
    target_root = dataset_dir.parent
    target_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        for member in zf.infolist():
            p = PurePosixPath(member.filename)
            if member.is_dir() or p.is_absolute() or ".." in p.parts:
                continue
            if p.suffix.lower() not in (".json", ".csv", ".md"):
                continue
            out = target_root.joinpath(*p.parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(zf.read(member))


def load_raw(dataset_dir: Path) -> tuple[list[RawRestaurant], list[RawDish]]:
    restaurants = [
        RawRestaurant.model_validate(r)
        for r in json.loads((dataset_dir / "restaurants.json").read_text(encoding="utf-8"))
    ]
    dishes = [
        RawDish.model_validate(d)
        for d in json.loads((dataset_dir / "dishes.json").read_text(encoding="utf-8"))
    ]
    rest_ids = {r.id for r in restaurants}
    if len(rest_ids) != len(restaurants):
        raise ValueError("duplicate restaurant ids")
    if len({d.id for d in dishes}) != len(dishes):
        raise ValueError("duplicate dish ids")
    orphans = [d.id for d in dishes if d.restaurant_id not in rest_ids]
    if orphans:
        raise ValueError(f"dishes reference unknown restaurants: {orphans[:5]}")
    return restaurants, dishes


async def seed(engine: AsyncEngine, dataset_dir: Path) -> SeedReport:
    restaurants, dishes = load_raw(dataset_dir)
    r_rows = [restaurant_row(r) for r in restaurants]
    d_rows = [dish_row(d) for d in dishes]

    async with engine.begin() as conn:
        stmt = insert(Restaurant).values(r_rows)
        await conn.execute(
            stmt.on_conflict_do_update(
                index_elements=[Restaurant.id],
                set_={c: stmt.excluded[c] for c in r_rows[0] if c != "id"},
            )
        )
        for i in range(0, len(d_rows), 1000):
            chunk = d_rows[i : i + 1000]
            dstmt = insert(Dish).values(chunk)
            await conn.execute(
                dstmt.on_conflict_do_update(
                    index_elements=[Dish.id],
                    set_={c: dstmt.excluded[c] for c in chunk[0] if c != "id"},
                )
            )
        n_r = (await conn.execute(select(func.count()).select_from(Restaurant))).scalar_one()
        n_d = (await conn.execute(select(func.count()).select_from(Dish))).scalar_one()
        flagged = list(
            (
                await conn.execute(
                    select(Restaurant.id).where(Restaurant.injection_flag).order_by(Restaurant.id)
                )
            )
            .scalars()
            .all()
        )
    return SeedReport(restaurants=n_r, dishes=n_d, flagged=flagged)


async def _main(download: bool) -> None:
    settings = get_settings()
    dataset_dir = Path(settings.dataset_dir)
    if not (dataset_dir / "restaurants.json").exists():
        if not download:
            raise SystemExit(f"dataset not found in {dataset_dir}; run `make data` or pass --download")
        download_dataset(settings.dataset_url, dataset_dir)
    engine = make_engine(settings.database_url)
    try:
        report = await seed(engine, dataset_dir)
    finally:
        await engine.dispose()
    print(f"restaurants={report.restaurants} dishes={report.dishes} injection_flagged={report.flagged}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the Twiggy catalogue")
    parser.add_argument("--download", action="store_true", help="download the dataset if missing")
    asyncio.run(_main(parser.parse_args().download))


if __name__ == "__main__":
    main()
