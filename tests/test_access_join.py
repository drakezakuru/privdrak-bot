from __future__ import annotations

from types import SimpleNamespace

import pytest

from bot import repo
from bot.db import Database
from bot.services.access import AccessService


class FakeBot:
    id = 999

    def __init__(self) -> None:
        self.created_links = 0
        self.approved: list[int] = []
        self.declined: list[int] = []
        self.messages: list[tuple[int, str]] = []

    async def create_chat_invite_link(self, **_: object):
        self.created_links += 1
        return SimpleNamespace(invite_link=f"https://t.me/+access{self.created_links}")

    async def approve_chat_join_request(self, chat_id: int, user_id: int) -> None:
        self.approved.append(user_id)

    async def decline_chat_join_request(self, chat_id: int, user_id: int) -> None:
        self.declined.append(user_id)

    async def send_message(self, chat_id: int, text: str, **_: object) -> None:
        self.messages.append((chat_id, text))

    async def get_chat_member(self, chat_id: int, user_id: int):
        return SimpleNamespace(status="left", is_member=False)

    async def unban_chat_member(self, chat_id: int, user_id: int, **_: object) -> None:
        return None


def make_config() -> SimpleNamespace:
    return SimpleNamespace(
        channel_id=-100123,
        admin_ids=frozenset(),
        invite_ttl_hours=48,
        reinvite_cooldown_seconds=900,
        grace_seconds=0,
    )


@pytest.fixture
async def db(tmp_path):
    database = Database(tmp_path / "access.db")
    await database.connect()
    yield database
    await database.close()


async def test_join_link_is_created_once_and_reused(db: Database) -> None:
    bot = FakeBot()
    service = AccessService(config=make_config(), db=db, bot=bot)

    first = await service.ensure_join_link()
    second = await service.ensure_join_link()

    assert first == second
    assert bot.created_links == 1


async def test_join_request_approved_with_access(db: Database) -> None:
    await repo.upsert_user(db, 42, None, None)
    await repo.create_manual_entitlement(db, user_id=42, days=30, admin_id=1)

    bot = FakeBot()
    service = AccessService(config=make_config(), db=db, bot=bot)
    event = SimpleNamespace(
        chat=SimpleNamespace(id=-100123),
        from_user=SimpleNamespace(id=42),
        invite_link=SimpleNamespace(creator=SimpleNamespace(id=bot.id)),
    )
    await service.handle_join_request(event)

    assert bot.approved == [42]
    member = await repo.get_member(db, 42)
    assert member is not None and member["origin"] == "bot"


async def test_join_request_declined_without_access(db: Database) -> None:
    await repo.upsert_user(db, 42, None, None)

    bot = FakeBot()
    service = AccessService(config=make_config(), db=db, bot=bot)
    event = SimpleNamespace(
        chat=SimpleNamespace(id=-100123),
        from_user=SimpleNamespace(id=42),
        invite_link=SimpleNamespace(creator=SimpleNamespace(id=bot.id)),
    )
    await service.handle_join_request(event)

    assert bot.declined == [42]
    assert bot.messages and "подписка" in bot.messages[0][1].lower()


@pytest.mark.parametrize(('creator_id', 'origin'), [(FakeBot.id, 'bot'), (123, 'external')])
async def test_join_via_request_uses_link_creator(db: Database, creator_id: int, origin: str) -> None:
    await repo.upsert_user(db, 42, None, None)
    await repo.create_manual_entitlement(db, user_id=42, days=30, admin_id=1)

    bot = FakeBot()
    service = AccessService(config=make_config(), db=db, bot=bot)
    event = SimpleNamespace(
        chat=SimpleNamespace(id=-100123),
        via_join_request=True,
        invite_link=SimpleNamespace(
            invite_link="https://t.me/+access1", creator=SimpleNamespace(id=creator_id)
        ),
        new_chat_member=SimpleNamespace(
            user=SimpleNamespace(id=42), status="member", is_member=True
        ),
    )
    await service.handle_chat_member(event)

    member = await repo.get_member(db, 42)
    assert member is not None
    assert member["origin"] == origin
    assert member["in_chat"] == 1
