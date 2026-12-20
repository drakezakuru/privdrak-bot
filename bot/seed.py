"""Seed the default plans: uv run python -m bot.seed."""

from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv

from . import repo
from .db import Database

DEFAULT_PLANS = [
    {
        "code": "monthly",
        "title": "1 месяц",
        "days": 30,
        "period": "monthly",
        "price": 49_900,
        "currency": "rub",
    },
    {
        "code": "quarterly",
        "title": "3 месяца",
        "days": 90,
        "period": "quarterly",
        "price": 99_900,
        "currency": "rub",
    },
    {
        "code": "yearly",
        "title": "12 месяцев",
        "days": 365,
        "period": "yearly",
        "price": 198_900,
        "currency": "rub",
    },
]


async def main() -> None:
    load_dotenv()
    path = os.getenv("DB_PATH", "data/bot.db").strip() or "data/bot.db"
    db = Database(path)
    await db.connect()
    try:
        for plan in DEFAULT_PLANS:
            await repo.add_plan(db, **plan)
            print(
                f"plan {plan['code']}: {plan['title']} "
                f"{plan['price'] / 100:.2f} {plan['currency']} / {plan['days']} days"
            )
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
