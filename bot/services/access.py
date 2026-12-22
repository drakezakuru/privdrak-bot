"""Access management: invites, ownership, kicks and reconciliation."""

from __future__ import annotations

import asyncio
import html
import logging

from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.types import (
    ChatJoinRequest,
    ChatMemberUpdated,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
)

from .. import repo, ui
from ..config import Config
from ..db import Database
from ..domain import (
    format_until,
    is_in_chat_status,
    now_ts,
    origin_for_join,
    should_kick,
)
from ..i18n import t, user_lang
from .notify import notify_admins

log = logging.getLogger(__name__)

ACCESS_LINK_KEY = "access_join_link"

_PROVIDER_LABELS = {
    "tribute": "Tribute",
    "tribute_link": "Tribute (ссылка)",
    "cryptobot": "CryptoBot",
    "lolz": "Lolz",
    "xrocket": "xRocket",
    "stars": "Telegram Stars",
    "manual": "ручная выдача",
}


class AccessService:
    def __init__(self, *, config: Config, db: Database, bot: Bot) -> None:
        self.config = config
        self.db = db
        self.bot = bot
        self._link_lock = asyncio.Lock()

    async def member_state(self, user_id: int) -> tuple[str, bool]:
        try:
            member = await self.bot.get_chat_member(self.config.channel_id, user_id)
        except TelegramBadRequest as exc:
            text = str(exc).lower()
            if "user not found" in text or "participant" in text:
                return "left", False
            raise
        return member.status, bool(getattr(member, "is_member", False))

    async def is_in_chat(self, user_id: int) -> bool:
        status, is_member = await self.member_state(user_id)
        return is_in_chat_status(status) or (status == "restricted" and is_member)

    async def check_bot_rights(self) -> None:
        try:
            member = await self.bot.get_chat_member(self.config.channel_id, self.bot.id)
        except TelegramBadRequest as exc:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Не могу проверить права в канале {self.config.channel_id}: {exc}",
            )
            return

        missing = []
        if member.status not in {"creator", "administrator"}:
            missing.append("бот не админ канала")
        else:
            if not getattr(member, "can_invite_users", False):
                missing.append("нет права «Приглашать пользователей»")
            if not getattr(member, "can_restrict_members", False):
                missing.append("нет права «Блокировать пользователей»")

        if missing:
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                "⚠️ Права бота в канале:\n- " + "\n- ".join(missing),
            )

        try:
            await self.ensure_join_link()
        except TelegramBadRequest as exc:
            log.exception("cannot create join-request link")
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Не удалось создать join-request ссылку: {exc}",
            )

    async def ensure_join_link(self) -> str:
        """One permanent join-request link; access is approved per user on request."""
        async with self._link_lock:
            link = await repo.get_setting(self.db, ACCESS_LINK_KEY)
            if link:
                return link
            created = await self.bot.create_chat_invite_link(
                chat_id=self.config.channel_id,
                name="access",
                creates_join_request=True,
            )
            await repo.set_setting(self.db, ACCESS_LINK_KEY, created.invite_link)
            log.info("created permanent join-request link")
            return created.invite_link

    async def create_invite_link(self, user_id: int) -> str:
        link = await self.bot.create_chat_invite_link(
            chat_id=self.config.channel_id,
            name=f"u{user_id}"[:32],
            member_limit=1,
            expire_date=now_ts() + self.config.invite_ttl_seconds,
        )
        await repo.add_invite_link(self.db, link=link.invite_link, user_id=user_id)
        return link.invite_link

    async def _lang(self, user_id: int) -> str:
        user = await repo.get_user(self.db, user_id)
        return user_lang(user) if user else "ru"

    async def _welcome_once(self, user) -> None:
        user_id = int(user.id)
        member = await repo.get_member(self.db, user_id)
        if member is not None and member["welcomed_at"]:
            return
        await repo.mark_welcomed(self.db, user_id=user_id)
        lang = await self._lang(user_id)
        text = t(lang, "welcome_rules")
        terms_url = getattr(self.config, "terms_url", "")
        if terms_url:
            text += t(lang, "welcome_rules_terms", terms=terms_url)
        await self._safe_send(user_id, text)

    async def _notify_unknown_join(self, user, reason: str) -> None:
        user_id = int(user.id)
        until = await repo.access_until(self.db, user_id)
        paid = until > now_ts()
        if paid:
            # Paid through the bot but joined via a link we do not recognize:
            # manage them like a bot subscriber so expiry kicks work.
            await repo.set_member_origin(self.db, user_id=user_id, origin="bot")
        member = await repo.get_member(self.db, user_id)
        if (
            member is not None
            and member["last_join_notice_at"]
            and now_ts() - int(member["last_join_notice_at"]) < 86_400
        ):
            return
        name = html.escape(
            str(getattr(user, "full_name", "") or getattr(user, "id", "—"))
        )
        username = (
            "@" + html.escape(str(user.username)) if user.username else "без username"
        )
        await repo.mark_join_notified(self.db, user_id=user_id)
        if paid:
            entitlements = await repo.entitlements_for_user(self.db, user_id)
            source = str(entitlements[0]["source"]) if entitlements else ""
            provider = _PROVIDER_LABELS.get(source, source or "—")
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                "💰 <b>Оплаченный участник зашёл в канал</b>\n\n"
                f"👤 {name} · {username}\n"
                f"🆔 <code>{user_id}</code>\n"
                f"💳 {provider}\n"
                f"📅 Доступ до {format_until(until)}",
            )
            return
        await notify_admins(
            self.bot,
            self.config.admin_ids,
            "⚠️ <b>Зашёл по внешней ссылке без подписки</b>\n\n"
            f"👤 {name} · {username}\n"
            f"🆔 <code>{user_id}</code>\n"
            f"🔗 {reason}",
        )

    async def send_invite(
        self, user_id: int, *, force: bool = False, reason: str = "access"
    ) -> bool:
        try:
            in_chat = await self.is_in_chat(user_id)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter) as exc:
            log.warning("cannot check chat membership for %s: %s", user_id, exc)
            in_chat = False

        lang = await self._lang(user_id)
        if in_chat:
            await self._safe_send(
                user_id,
                t(
                    lang,
                    "invite_in_chat",
                    until=format_until(await repo.access_until(self.db, user_id)),
                ),
            )
            return True

        member = await repo.get_member(self.db, user_id)
        if not force and member is not None and member["last_invite_sent_at"]:
            elapsed = now_ts() - int(member["last_invite_sent_at"])
            if elapsed < self.config.reinvite_cooldown_seconds:
                log.info("invite cooldown for %s, skipping", user_id)
                return False

        try:
            status, _ = await self.member_state(user_id)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter) as exc:
            log.warning("cannot check member state for %s: %s", user_id, exc)
            status = "unknown"
        if status == "kicked":
            if member is None or not member["kicked_by_bot"]:
                log.info(
                    "not unbanning %s: kicked by admin or another bot", user_id
                )
                return False
            try:
                await self.bot.unban_chat_member(
                    self.config.channel_id, user_id, only_if_banned=True
                )
                await repo.clear_bot_kick(self.db, user_id=user_id)
            except TelegramBadRequest:
                log.exception("cannot unban %s before inviting", user_id)

        try:
            link = await self.ensure_join_link()
        except TelegramBadRequest as exc:
            log.exception("cannot create join-request link for %s", user_id)
            await notify_admins(
                self.bot,
                self.config.admin_ids,
                f"⚠️ Не удалось создать join-request ссылку: {exc}",
            )
            return False

        text = t(
            lang,
            "invite_body",
            until=format_until(await repo.access_until(self.db, user_id)),
        )
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=t(lang, "invite_button"), url=link, style="success")]
            ]
        )
        sent = await self._safe_send(user_id, text, keyboard)
        if sent:
            await repo.mark_invite_sent(self.db, user_id=user_id)
            log.info("join-request link sent to %s (%s)", user_id, reason)
        return sent

    async def _safe_send(
        self,
        user_id: int,
        text: str,
        keyboard=None,
        *,
        buy_button: bool = False,
        lang: str = "ru",
    ) -> bool:
        try:
            await ui.render_and_send(
                self.bot,
                user_id,
                text,
                keyboard,
                db=self.db,
                buy_button=buy_button,
                lang=lang,
            )
            return True
        except TelegramForbiddenError:
            log.warning("user %s blocked the bot", user_id)
            return False
        except TelegramRetryAfter as exc:
            log.warning("rate limited while messaging %s: %s", user_id, exc.retry_after)
            return False
        except TelegramBadRequest as exc:
            log.warning("cannot message %s: %s", user_id, exc)
            return False

    async def kick(self, user_id: int, *, reason: str) -> bool:
        try:
            status, _ = await self.member_state(user_id)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter) as exc:
            log.warning("cannot check member state for kick %s: %s", user_id, exc)
            return False
        if status in {"creator", "administrator"}:
            log.warning("refusing to kick admin %s", user_id)
            return False
        if status in {"left", "kicked"}:
            await repo.set_member_presence(self.db, user_id=user_id, in_chat=False)
            await repo.mark_access_revoked(self.db, user_id=user_id)
            return False

        try:
            await self.bot.ban_chat_member(
                chat_id=self.config.channel_id,
                user_id=user_id,
                until_date=now_ts() + 600,
                revoke_messages=False,
            )
            await self.bot.unban_chat_member(
                chat_id=self.config.channel_id,
                user_id=user_id,
                only_if_banned=True,
            )
            await repo.set_member_presence(self.db, user_id=user_id, in_chat=False)
            await repo.mark_access_revoked(self.db, user_id=user_id)
            log.info("kicked %s (%s)", user_id, reason)
            return True
        except TelegramRetryAfter as exc:
            log.warning("rate limited while kicking %s, retry after %s", user_id, exc.retry_after)
            return False
        except TelegramForbiddenError as exc:
            log.warning("no rights to kick %s: %s", user_id, exc)
            return False
        except TelegramBadRequest as exc:
            log.warning("cannot kick %s: %s", user_id, exc)
            return False

    async def grant_manual(self, user_id: int, days: int, admin_id: int) -> int:
        await repo.upsert_user(self.db, user_id, None, None)
        await repo.set_member_origin(self.db, user_id=user_id, origin="bot")
        row = await repo.create_manual_entitlement(
            self.db, user_id=user_id, days=days, admin_id=admin_id
        )
        ends_at = int(row["ends_at"])
        try:
            in_chat = await self.is_in_chat(user_id)
        except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter):
            in_chat = False
        if in_chat:
            lang = await self._lang(user_id)
            await self._safe_send(
                user_id,
                t(
                    lang,
                    "grant_manual",
                    days=days,
                    until=format_until(ends_at),
                ),
            )
        else:
            await self.send_invite(
                user_id, force=True, reason=f"manual grant by {admin_id}"
            )
        return ends_at

    async def revoke_user(self, user_id: int) -> bool:
        await repo.revoke_user_entitlements(self.db, user_id)
        member = await repo.get_member(self.db, user_id)
        origin = member["origin"] if member is not None else "unknown"
        if origin == "bot" and await repo.access_until(self.db, user_id) <= now_ts():
            return await self.kick(user_id, reason="manual revoke")
        return False

    async def handle_chat_member(self, event: ChatMemberUpdated) -> None:
        if event.chat.id != self.config.channel_id:
            return

        new = event.new_chat_member
        user = new.user
        status = new.status
        is_member = bool(getattr(new, "is_member", False))

        if is_in_chat_status(status) or (status == "restricted" and is_member):
            link = event.invite_link
            link_str = link.invite_link if link is not None else None
            creator_id = link.creator.id if link is not None and link.creator else None

            # Approved join requests belong to the bot only when the invite
            # link was created by this bot. External/Tribute links stay external.
            if getattr(event, "via_join_request", False):
                if creator_id != self.bot.id:
                    origin = "external" if creator_id is not None else "unknown"
                    await repo.upsert_member_join(
                        self.db, user_id=user.id, origin=origin, invite_link=link_str
                    )
                    if origin == "unknown":
                        await self._notify_unknown_join(
                            user, "join-request по ссылке, которую создал не бот."
                        )
                    await self._welcome_once(user)
                    return
                access_until = await repo.access_until(self.db, user.id)
                origin = "bot" if access_until > now_ts() else "unknown"
                await repo.upsert_member_join(
                    self.db, user_id=user.id, origin=origin, invite_link=link_str
                )
                if origin == "unknown":
                    await self._notify_unknown_join(
                        user, "зашёл по ссылке бота, но активной подписки нет."
                    )
                else:
                    await self._welcome_once(user)
                return

            owner_id = (
                await repo.get_invite_owner(self.db, link_str) if link_str else None
            )
            decision = origin_for_join(
                bot_id=self.bot.id,
                creator_id=creator_id,
                link_owner_id=owner_id,
                joining_user_id=user.id,
            )

            if decision.kick:
                if link_str:
                    try:
                        await self.bot.revoke_chat_invite_link(
                            self.config.channel_id, link_str
                        )
                    except TelegramBadRequest:
                        log.exception("cannot revoke leaked link")
                if await repo.access_until(self.db, user.id) > now_ts():
                    # The link leaked, but this user has paid access of their own.
                    await repo.upsert_member_join(
                        self.db, user_id=user.id, origin="bot", invite_link=link_str
                    )
                    await notify_admins(
                        self.bot,
                        self.config.admin_ids,
                        f"ℹ️ Ссылка утекла, но {user.id} имеет активный доступ — оставлен.",
                    )
                    return
                await self.kick(user.id, reason="leaked invite link")
                await notify_admins(
                    self.bot,
                    self.config.admin_ids,
                    f"⚠️ Ссылка утекла: {user.id} зашёл по чужому инвайту, кикнут.",
                )
                return

            await repo.upsert_member_join(
                self.db, user_id=user.id, origin=decision.origin, invite_link=link_str
            )
            if link_str:
                await repo.mark_link_used(self.db, link_str)

            if decision.origin == "unknown":
                await self._notify_unknown_join(
                    user,
                    "ссылка не от бота (Tribute, админская или ручная) — бот не трогает участника.",
                )
            await self._welcome_once(user)
            return

        if status in {"left", "kicked"}:
            await repo.set_member_presence(self.db, user_id=user.id, in_chat=False)
            access_until = await repo.access_until(self.db, user.id)
            kicked_by_other = (
                status == "kicked"
                and event.from_user is not None
                and event.from_user.id != user.id
            )
            if kicked_by_other and access_until > now_ts():
                actor_id = event.from_user.id if event.from_user else None
                if actor_id == self.bot.id:
                    return
                if actor_id is not None and actor_id in self.config.admin_ids:
                    log.info(
                        "admin kick for %s, not repairing access", user.id
                    )
                    return
                log.info("repairing access for %s after external kick", user.id)
                await self.send_invite(user.id, force=False, reason="repair after kick")

    async def handle_join_request(self, event: ChatJoinRequest) -> None:
        if event.chat.id != self.config.channel_id:
            return

        link = event.invite_link
        creator_id = link.creator.id if link is not None and link.creator else None
        if creator_id != self.bot.id:
            # Tribute or an admin link: their flow, not ours.
            return

        user_id = event.from_user.id
        if await repo.access_until(self.db, user_id) > now_ts():
            try:
                await self.bot.approve_chat_join_request(
                    self.config.channel_id, user_id
                )
                await repo.set_member_origin(self.db, user_id=user_id, origin="bot")
                await repo.set_member_presence(
                    self.db, user_id=user_id, in_chat=True
                )
                log.info("join request approved for %s", user_id)
            except TelegramBadRequest as exc:
                log.warning("cannot approve join request for %s: %s", user_id, exc)
            return

        await self._safe_send(
            user_id,
            t(await self._lang(user_id), "join_rejected"),
        )
        try:
            await self.bot.decline_chat_join_request(
                self.config.channel_id, user_id
            )
        except TelegramBadRequest as exc:
            log.warning("cannot decline join request for %s: %s", user_id, exc)

    async def reconcile(self) -> None:
        rows = await repo.list_active_access(self.db)
        now = now_ts()
        for row in rows:
            user_id = int(row["user_id"])
            access_until = int(row["access_until"])
            origin = str(row["origin"])
            revoked_at = row["access_revoked_at"]

            try:
                in_chat = await self.is_in_chat(user_id)
            except (TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter) as exc:
                log.warning("cannot check member %s: %s", user_id, exc)
                continue
            except Exception:  # noqa: BLE001 - one bad user must not stop the pass
                log.exception("cannot check member %s", user_id)
                continue

            try:
                if in_chat and not bool(row["in_chat"]):
                    await repo.set_member_presence(
                        self.db, user_id=user_id, in_chat=True
                    )
                elif not in_chat and bool(row["in_chat"]):
                    await repo.set_member_presence(
                        self.db, user_id=user_id, in_chat=False
                    )
                if access_until > now:
                    if revoked_at:
                        await repo.clear_access_revoked(self.db, user_id=user_id)
                    if not in_chat:
                        await self.send_invite(user_id, force=False, reason="reconcile")
                elif not revoked_at and should_kick(
                    origin=origin,
                    access_until=access_until,
                    now=now,
                    grace_seconds=self.config.grace_seconds,
                ):
                    await self.kick(user_id, reason="expired")
            except Exception:  # noqa: BLE001 - one bad user must not stop the pass
                log.exception("reconcile failed for %s", user_id)

            await asyncio.sleep(0.05)

        await self.send_reminders()

    async def send_reminders(self) -> None:
        if not self.config.reminder_days:
            return
        horizon = max(self.config.reminder_days) * 86_400
        rows = await repo.reminder_candidates(self.db, horizon_seconds=horizon)
        now = now_ts()

        for row in rows:
            user_id = int(row["user_id"])
            ends_at = int(row["ends_at"])
            # A later stacked entitlement means this is not the real expiry yet.
            if await repo.access_until(self.db, user_id) > ends_at:
                continue
            days_left = (ends_at - now) / 86_400
            for threshold in sorted(self.config.reminder_days, reverse=True):
                if days_left > threshold:
                    continue
                field = "reminder_3d_sent" if threshold >= 2 else "reminder_1d_sent"
                if row[field]:
                    continue
                lang = await self._lang(user_id)
                text = t(
                    lang,
                    "expiry_reminder",
                    until=format_until(int(row["ends_at"])),
                )
                if await self._safe_send(
                    int(row["user_id"]), text, buy_button=True, lang=lang
                ):
                    await repo.mark_reminder_sent(
                        self.db, int(row["id"]), field
                    )
                break
