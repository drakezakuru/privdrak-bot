from __future__ import annotations

import hashlib
import hmac

from bot.domain import (
    customer_id_for,
    next_entitlement_end,
    origin_for_join,
    parse_customer_id,
    should_kick,
    verify_tribute_signature,
)


def test_signature_roundtrip() -> None:
    body = b'{"name":"shop_order"}'
    signature = hmac.new(b"secret", body, hashlib.sha256).hexdigest()
    assert verify_tribute_signature("secret", body, signature)
    assert not verify_tribute_signature("secret", body, signature + "0")
    assert not verify_tribute_signature("secret", body, None)


def test_customer_id_roundtrip() -> None:
    assert customer_id_for(12345) == "tg:12345"
    assert parse_customer_id("tg:12345") == 12345
    assert parse_customer_id("user_12345") is None
    assert parse_customer_id(None) is None


def test_relative_extension_keeps_remaining_days() -> None:
    now = 1_000_000
    end = next_entitlement_end(now=now, current_end=now + 5 * 86_400, days=30)
    assert end == now + 35 * 86_400


def test_relative_extension_from_expired() -> None:
    now = 1_000_000
    end = next_entitlement_end(now=now, current_end=now - 10 * 86_400, days=30)
    assert end == now + 30 * 86_400


def test_absolute_end_wins_and_never_shrinks() -> None:
    now = 1_000_000
    tribute_end = now + 30 * 86_400
    assert next_entitlement_end(now=now, current_end=0, absolute_end=tribute_end) == tribute_end
    assert (
        next_entitlement_end(
            now=now,
            current_end=now + 60 * 86_400,
            absolute_end=tribute_end,
        )
        == now + 60 * 86_400
    )


def test_duplicate_absolute_event_is_idempotent() -> None:
    now = 1_000_000
    tribute_end = now + 30 * 86_400
    first = next_entitlement_end(now=now, current_end=0, absolute_end=tribute_end)
    second = next_entitlement_end(now=now, current_end=first, absolute_end=tribute_end)
    assert first == second


def test_origin_decision() -> None:
    bot_id = 10

    own = origin_for_join(
        bot_id=bot_id, creator_id=bot_id, link_owner_id=42, joining_user_id=42
    )
    assert own.origin == "bot" and not own.kick

    leaked = origin_for_join(
        bot_id=bot_id, creator_id=bot_id, link_owner_id=42, joining_user_id=99
    )
    assert leaked.kick and leaked.revoke_link

    external = origin_for_join(
        bot_id=bot_id, creator_id=777, link_owner_id=None, joining_user_id=42
    )
    assert external.origin == "external" and not external.kick

    unknown = origin_for_join(
        bot_id=bot_id, creator_id=None, link_owner_id=None, joining_user_id=42
    )
    assert unknown.origin == "unknown" and not unknown.kick


def test_kick_only_bot_origin_after_grace() -> None:
    now = 1_000_000
    grace = 3600
    assert should_kick(origin="bot", access_until=now - grace - 1, now=now, grace_seconds=grace)
    assert not should_kick(origin="bot", access_until=now, now=now, grace_seconds=grace)
    assert not should_kick(
        origin="external", access_until=now - grace - 1, now=now, grace_seconds=grace
    )
    assert not should_kick(
        origin="unknown", access_until=now - grace - 1, now=now, grace_seconds=grace
    )
