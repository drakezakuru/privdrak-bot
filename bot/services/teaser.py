"""Pre-private teaser channel: sanitized key/abuse notifications and daily motivation digest."""

from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import shutil
import tempfile
from datetime import UTC, datetime
from urllib.parse import quote

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from .. import repo, ui
from ..config import Config
from ..db import Database
from ..domain import format_money, now_ts
from .llm import HermesClient

log = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_URL_RE = re.compile(r"https?://[^\s)]+|www\.[^\s)]+", re.IGNORECASE)
_BARE_URL_RE = re.compile(
    r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"(?:com|ru|org|net|io|ai|chat|me|dev|app|co|xyz|info|site|online|store|shop|tech|pro|cloud|tg|"
    r"cc|tv|biz|name|live|space|website|fun|top|icu|vip|club|ink|link|click|page|blog|wiki|zone)\b"
    r"(?:/[^\s]*)?",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(
    r"\+\d[\d\s()-]{9,}\d"
    r"|(?<!\d)[78][\s(-]*\d{3}[\s)-]*\d{3}[\s-]*\d{2}[\s-]*\d{2}(?!\d)"
)
_CARD_DETAILS_RE = re.compile(
    r"(?i)\b(?:cvv2?|cvc2?|pan|card\s*number|номер\s*карты|bin|бин|exp(?:iry)?)\b\s*[:=—-]?\s*\S+"
)
_CARD_PAN_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_EXPIRY_RE = re.compile(r"\b(?:0[1-9]|1[0-2])/\d{2,4}\b")
_CRED_RE = re.compile(
    r"(?i)\b(?:пароль|password|passwd|pwd|логин|login|почта|email|e-mail)\s*(?:[:=—-]\s*)?\S+"
)
_NAME_RE = re.compile(r"\b[А-ЯЁ][а-яё]{1,30}\s+[А-ЯЁ][а-яё]{1,30}\b")
_ID_RE = re.compile(r"\b\d{6,}\b")
_SPACED_NUM_RE = re.compile(r"\b\d{1,3}(?:[ \u00a0]\d{3}){1,}\b")
_ABUSE_RE = re.compile(r"(?i)\b(?:cvv2?|cvc2?|pan|bins?|bibs?|autoreg|carding)\b")
_TOKEN_RE = re.compile(
    r"\b(?:sk|pk|rk|ghp|gho|ghu|ghs|ghr|gsk|hf|pplx|r8|csk|fw|nvapi|tvly)[-_][A-Za-z0-9_-]{8,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{16,}\b"
    r"|\bxai-[A-Za-z0-9]{12,}\b"
    r"|\bAIza[0-9A-Za-z_-]{16,}\b",
    re.IGNORECASE,
)
_BARE_KEY_PREFIX_RE = re.compile(r"\bsk-[A-Za-z0-9_-]*", re.IGNORECASE)
_LONG_RE = re.compile(r"\b[A-Za-z0-9_\-]{18,}\b")
_MENTION_RE = re.compile(r"@[A-Za-z0-9_]{3,}")
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_HEX_RE = re.compile(r"\b[0-9a-fA-F]{24,}\b")

_KEY_WORDS = (
    "ключ",
    "key",
    "токен",
    "token",
    "аккаунт",
    "account",
    "лиценз",
    "license",
    "раздач",
    "дроп",
    "drop",
    "cookie",
    "куки",
    "промо",
    "promo",
    "триал",
    "trial",
)
_ABUSE_WORDS = (
    "абуз",
    "abuse",
    "бан",
    "ban",
    "жалоб",
    "complaint",
    "refund",
    "возврат",
    "схем",
    "триал",
    "trial",
    "промокод",
)
_STRONG_KEY_MARKERS = (
    "endpoint",
    "base url",
    "api key",
    "key:",
    "working",
    "баланс",
    "balance",
    "модели",
    "models",
    "сканер",
    "пробы",
    "проверено",
)
_STRONG_ABUSE_WORDS = (
    "автогер",
    "авторег",
    "авторегистрац",
    "кардинг",
    "номер карты",
    "card number",
    "срок действия",
    "преавторизация",
)
_TOP_MODEL_RE = re.compile(
    r"\b(?:GPT[-\s]?\d+(?:\.\d+)?|ChatGPT|Claude(?:\s+\d+(?:\.\d+)?)?|"
    r"Gemini(?:\s+\d+(?:\.\d+)?)?|Grok(?:\s+\d+(?:\.\d+)?)?|"
    r"DeepSeek(?:\s+[A-Za-z0-9.]+)?|Kimi(?:\s+[A-Za-z0-9.]+)?|"
    r"Qwen(?:\s+[\d.]+)?|Llama(?:\s+[\d.]+)?|Mistral|"
    r"Haiku(?:\s+\d+(?:\.\d+)?)?|Sonnet(?:\s+\d+(?:\.\d+)?)?|"
    r"Opus(?:\s+\d+(?:\.\d+)?)?|o[134](?:-mini)?)\b",
    re.IGNORECASE,
)
_GENERIC_MODEL_COUNT_RE = re.compile(r"\b\d+\s+модел\w*", re.IGNORECASE)
_FREEBIE_RE = re.compile(r"(?i)\b(?:kaggle|tpu|colab|notebook)\b")
_SERVICE_RE = re.compile(
    r"(?i)\b(?:Selora|Kaggle|CometAPI|CodeGateway|DashScope|doubleword|OpenRouter)\b"
)
_KEY_LABELS = ("Модели", "Статус", "Срок", "Баланс")
_ABUSE_LABELS = ("Модели", "Цена", "Бонус", "Лимит")
_ABUSE_LABELS_NO_AUTOREG = ("Модели", "Цена", "Бонус", "Лимит")
_TRIAL_LABELS = ("Модели", "Цена", "Доступ", "Лимит")
_AUTOREG_RE = re.compile(r"(?i)авторег|autoreg")
_NEGATED_AUTOREG_RE = re.compile(r"(?i)(?:без|не)\s+авторег|no\s+autoreg")
_TRIAL_RE = re.compile(r"(?i)триал|trial")
_MANUAL_RE = re.compile(r"(?i)вручную|manual")


def _has_autoreg(text: str) -> bool:
    if _NEGATED_AUTOREG_RE.search(text):
        return False
    return bool(_AUTOREG_RE.search(text))


def _is_manual_trial(text: str) -> bool:
    return bool(_TRIAL_RE.search(text) and _MANUAL_RE.search(text)) and not _has_autoreg(text)


def _strip_service_names(text: str) -> str:
    return re.sub(r"[ \t]{2,}", " ", _SERVICE_RE.sub("", text)).strip(" ·,:-")


def _manual_trial_fields(summary: str) -> list[tuple[str, str]]:
    parts = [part.strip() for part in summary.split("·") if part.strip()]
    models = [part for part in parts if _TOP_MODEL_RE.search(part)]
    rest = [part for part in parts if part not in models]
    fields: list[tuple[str, str]] = []
    if models:
        fields.append(("Модели", " / ".join(models)))
    access = next((part for part in rest if _MANUAL_RE.search(part)), None)
    if access:
        fields.append(("Доступ", access))
    for part in rest:
        if part == access or _TRIAL_RE.search(part):
            continue
        fields.append(("Детали", part))
    return fields or [("Детали", summary)]


def classify(text: str) -> str | None:
    lowered = (text or "").lower()
    if _ABUSE_RE.search(text) or any(
        word in lowered for word in _STRONG_ABUSE_WORDS
    ):
        return "abuse"
    if any(word in lowered for word in _ABUSE_WORDS) and len(text) >= 12:
        return "abuse"
    if _FREEBIE_RE.search(text) or (
        "gpu" in lowered and ("бесплат" in lowered or "free" in lowered)
    ):
        return "abuse"
    if any(marker in lowered for marker in _STRONG_KEY_MARKERS):
        return "key"
    if any(word in lowered for word in _KEY_WORDS) and (
        _TOKEN_RE.search(text) or len(text) >= 40
    ):
        # Short chatter like "теперь греем их ключи" is not a key drop.
        return "key"
    return None


def _ensure_top_models(summary: str, source: str, max_chars: int) -> str:
    """Keep concrete model names even if the LLM replaced them with "N моделей"."""
    if not summary or not source:
        return summary
    names: list[str] = []
    seen: set[str] = set()
    for match in _TOP_MODEL_RE.finditer(source):
        name = re.sub(r"\s+", " ", match.group(0)).strip(" .,;:—-")
        key = name.lower()
        if name and key not in seen:
            seen.add(key)
            names.append(name)
    if not names:
        return summary
    missing = [name for name in names if name.lower() not in summary.lower()]
    if not missing:
        return summary

    generic = _GENERIC_MODEL_COUNT_RE.search(summary)
    if generic:
        for count in (3, 2, 1):
            candidate = (
                summary[: generic.start()]
                + " / ".join(missing[:count])
                + summary[generic.end() :]
            )
            if len(candidate) <= max_chars:
                return candidate
    for count in (2, 1):
        candidate = " / ".join(missing[:count]) + " · " + summary
        if len(candidate) <= max_chars:
            return candidate

    # Last resort: the model name matters more than the tail of the summary.
    candidate = missing[0] + " · " + summary
    if len(candidate) > max_chars:
        cut = candidate[: max_chars - 1].rstrip()
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        candidate = cut.rstrip(" ,;:—-") + "…"
    return candidate


def _rich_value_text(value) -> str:
    """Flatten strings from RichMessage blocks (paragraphs, lists, tables, buttons)."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return "\n".join(
            part for part in (_rich_value_text(item) for item in value) if part
        )
    if isinstance(value, dict):
        parts = [
            _rich_value_text(value[key])
            for key in ("text", "caption", "label", "summary", "expression")
            if key in value
        ]
        parts.extend(
            _rich_value_text(value[key])
            for key in ("blocks", "items", "cells", "buttons")
            if key in value
        )
        return "\n".join(part for part in parts if part)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return _rich_value_text(dump(exclude_none=True))
    text = getattr(value, "text", None)
    return text if isinstance(text, str) else ""


def rich_message_text(message) -> str:
    """Text from Telegram RichMessage posts (sendRichMessage), not text/caption."""
    rich = getattr(message, "rich_message", None)
    if rich is None and isinstance(message, dict):
        rich = message.get("rich_message")
    if rich is None:
        return ""
    return _rich_value_text(rich).strip()


def sanitize(text: str, limit: int = 1000) -> str:
    """Hide emails, URLs, phones, tokens, mentions, IPs and long strings."""
    if not text:
        return ""
    clean = _EMAIL_RE.sub("•••", text)
    clean = _URL_RE.sub("•••", clean)
    clean = _BARE_URL_RE.sub("•••", clean)
    clean = _CARD_DETAILS_RE.sub("•••", clean)
    clean = _CARD_PAN_RE.sub("•••", clean)
    clean = _EXPIRY_RE.sub("•••", clean)
    clean = _PHONE_RE.sub("•••", clean)
    clean = _TOKEN_RE.sub("•••", clean)
    clean = _BARE_KEY_PREFIX_RE.sub("•••", clean)
    clean = _HEX_RE.sub("•••", clean)
    clean = _LONG_RE.sub("•••", clean)
    clean = _MENTION_RE.sub("•••", clean)
    clean = _IP_RE.sub("•••", clean)
    clean = _CRED_RE.sub("•••", clean)
    clean = _NAME_RE.sub("•••", clean)
    clean = _ID_RE.sub("•••", clean)
    clean = _SPACED_NUM_RE.sub("•••", clean)
    lines = []
    for line in clean.splitlines():
        line = re.sub(r"[ \t]+", " ", line).strip()
        if line:
            lines.append(line)
    clean = "\n".join(lines)
    if len(clean) > limit:
        clean = clean[: limit - 1].rstrip() + "…"
    return clean


class TeaserService:
    def __init__(
        self,
        *,
        config: Config,
        db: Database,
        bot: Bot,
        llm: HermesClient | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self.bot = bot
        self.llm = llm
        self._ocr_missing_logged = False

    @property
    def configured(self) -> bool:
        return bool(self.config.teaser_channel_id)

    async def is_enabled(self) -> bool:
        if not self.config.teaser_channel_id:
            return False
        raw = await repo.get_setting(self.db, "teaser_enabled")
        if raw is None:
            return self.config.teaser_enabled
        return raw == "1"

    async def llm_enabled(self) -> bool:
        if self.llm is None:
            return False
        raw = await repo.get_setting(self.db, "teaser_llm_enabled")
        if raw is None:
            return bool(getattr(self.config, "teaser_llm_enabled", True))
        return raw == "1"

    async def _summary(self, text: str, kind: str = "key") -> str:
        """One-line teaser: Hermes if available, otherwise a short sanitized preview."""
        max_chars = int(getattr(self.config, "teaser_summary_chars", 100))
        max_chars = max(20, min(1000, max_chars))
        if await self.llm_enabled():
            sanitized = sanitize(text, limit=4000)
            summary = await self.llm.summarize_teaser(
                sanitized, max_chars=max_chars, kind=kind
            )
            if summary:
                summary = sanitize(summary, limit=max_chars)
                summary = _strip_service_names(summary)
                if summary:
                    summary = _ensure_top_models(summary, text, max_chars)
                    return sanitize(summary, limit=max_chars)
        summary = _strip_service_names(sanitize(text, limit=max_chars))
        return summary or "Данные скрыты — детали в приватном канале."

    def _buy_markup(self) -> InlineKeyboardMarkup | None:
        if not self.config.bot_username:
            return None
        url = f"https://t.me/{self.config.bot_username}?start=teaser"
        rows = [
            [
                InlineKeyboardButton(
                    text="💳 Купить доступ",
                    url=url,
                    style="success",
                )
            ]
        ]
        public_url = getattr(self.config, "teaser_public_url", "")
        if public_url:
            share = (
                "https://t.me/share/url?url="
                + quote(public_url, safe="")
                + "&text="
                + quote("Закрытый клуб по цифровым сервисам — подборки и доступ", safe="")
            )
            rows.append(
                [
                    InlineKeyboardButton(
                        text="📤 Поделиться",
                        url=share,
                        style="primary",
                    )
                ]
            )
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def handle_channel_post(self, message) -> None:
        await self.handle_source_message(message)

    async def handle_group_message(self, message) -> None:
        await self.handle_source_message(message)

    async def _ocr_image(self, message) -> str:
        """Read text from a screenshot/photo when the caption is empty or unhelpful."""
        if not getattr(self.config, "teaser_ocr_enabled", True):
            return ""
        photo = getattr(message, "photo", None)
        document = getattr(message, "document", None)
        file = None
        if photo:
            file = photo[-1]
        elif document:
            mime = (getattr(document, "mime_type", "") or "").lower()
            name = (getattr(document, "file_name", "") or "").lower()
            if mime.startswith("image/") or name.endswith(
                (".png", ".jpg", ".jpeg", ".webp", ".bmp")
            ):
                file = document
        if file is None:
            return ""

        binary = shutil.which("tesseract")
        if not binary:
            if not self._ocr_missing_logged:
                log.warning(
                    "tesseract is not installed: screenshot teasers will be skipped"
                )
                self._ocr_missing_logged = True
            return ""

        with tempfile.TemporaryDirectory(prefix="teaser-ocr-") as tmp:
            path = os.path.join(tmp, "source")
            try:
                await self.bot.download(file, destination=path)
            except Exception:  # noqa: BLE001 - a bad image must not break the bot
                log.exception("cannot download teaser image")
                return ""
            langs = getattr(self.config, "teaser_ocr_langs", "rus+eng") or "rus+eng"
            try:
                proc = await asyncio.create_subprocess_exec(
                    binary,
                    path,
                    "stdout",
                    "-l",
                    langs,
                    "--psm",
                    "3",
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
            except OSError as exc:
                log.warning("cannot start tesseract: %s", exc)
                return ""
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=25)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                log.warning("tesseract timed out")
                return ""
            if proc.returncode != 0:
                detail = (err or b"")[:300].decode("utf-8", "ignore")
                log.warning("tesseract failed: %s", detail)
                return ""
            return (out or b"").decode("utf-8", "ignore").strip()

    async def _extract_text(self, message) -> str:
        """Text/caption first; OCR the image when the caption has no key/abuse markers."""
        base = (
            getattr(message, "text", None)
            or getattr(message, "caption", None)
            or ""
        ).strip()
        rich = rich_message_text(message)
        if rich and rich not in base:
            base = f"{base}\n{rich}".strip() if base else rich
        if base and classify(base) is not None and len(base) >= 12:
            return base
        ocr = await self._ocr_image(message)
        if not ocr:
            return base
        return f"{base}\n{ocr}".strip() if base else ocr

    async def _publish(
        self,
        text: str,
        kind: str,
        *,
        source_chat_id: int | None = None,
        source_message_id: int | None = None,
    ) -> bool:
        preview = await self._summary(text, kind)
        inserted = await repo.add_teaser_event(
            self.db,
            kind=kind,
            preview=preview,
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
        )
        if source_message_id is not None and not inserted:
            log.info(
                "teaser duplicate: chat=%s msg=%s",
                source_chat_id,
                source_message_id,
            )
            return False

        title = (
            "🔑 <b>Выдан новый ключ</b>"
            if kind == "key"
            else "🧩 <b>Новый разбор</b>"
        )
        post = (
            f"{title}\n\n"
            f"<i>{html.escape(preview, quote=False)}</i>\n\n"
            "🔒 Полные данные и детали — в приватном канале."
        )
        try:
            await ui.render_and_send(
                self.bot,
                self.config.teaser_channel_id,
                post,
                self._buy_markup(),
                db=self.db,
            )
        except Exception:  # noqa: BLE001 - teaser must never break the bot
            log.exception("cannot post teaser event")
            return False
        return True

    def _draft_fields(
        self, summary: str, kind: str, *, manual_trial: bool = False
    ) -> list[tuple[str, str]]:
        if kind == "abuse" and manual_trial:
            return _manual_trial_fields(summary)
        parts = [part.strip() for part in summary.split("·") if part.strip()]
        if kind == "abuse":
            if re.search(r"(?i)авторег|autoreg", summary):
                labels = _ABUSE_LABELS
            elif re.search(r"(?i)триал|trial", summary):
                labels = _TRIAL_LABELS
            else:
                labels = _ABUSE_LABELS_NO_AUTOREG
        else:
            labels = _KEY_LABELS
        return [
            (labels[index] if index < len(labels) else "Детали", part)
            for index, part in enumerate(parts)
        ]

    async def _llm_draft_fields(
        self, text: str, kind: str
    ) -> dict[str, str] | None:
        if self.llm is None or not await self.llm_enabled():
            return None
        method = getattr(self.llm, "draft_labels", None)
        if method is None:
            return None
        labels = await method(sanitize(text, limit=4000), kind=kind)
        if not labels:
            return None
        cleaned: dict[str, str] = {}
        for label, value in labels.items():
            cleaned_value = _strip_service_names(value)
            if cleaned_value.lower() in {
                "нет данных",
                "нет",
                "—",
                "-",
            }:
                continue
            if cleaned_value:
                cleaned[label] = cleaned_value
        if kind == "abuse":
            if (
                "Цена" not in cleaned
                and "Бонус" in cleaned
                and "бесплат" in cleaned["Бонус"].lower()
            ):
                cleaned["Цена"] = cleaned.pop("Бонус")
            cleaned = {
                label: value
                for label, value in cleaned.items()
                if not (
                    label == "Бонус"
                    and re.search(r"(?i)github|oauth", value)
                )
            }
        return cleaned or None

    def _labels_to_fields(
        self, labels: dict[str, str], kind: str, manual_trial: bool
    ) -> list[tuple[str, str]]:
        if kind == "key":
            order = _KEY_LABELS
        else:
            is_trial = manual_trial or "Доступ" in labels
            order = ("Модели", "Доступ") if is_trial else _ABUSE_LABELS
        return [(label, labels[label]) for label in order if labels.get(label)]

    async def _draft_text(self, text: str, kind: str) -> str:
        manual_trial = kind == "abuse" and _is_manual_trial(text)
        labels = await self._llm_draft_fields(text, kind)
        fields = (
            self._labels_to_fields(labels, kind, manual_trial) if labels else []
        )
        summary = ""
        if not fields:
            summary = await self._summary(text, kind)
            if manual_trial:
                summary = re.sub(r"(?i)\bавторег\w*|\bautoreg\w*", "", summary)
                summary = re.sub(r"\s*·\s*·\s*", " · ", summary).strip(" ·")
            fields = self._draft_fields(
                summary, kind, manual_trial=manual_trial
            )
        if kind == "key":
            title = "🔑 <b>Новый ключ в приватке</b>"
            intro = "<b>Что внутри:</b>"
            footer = "🔒 Endpoint, сам ключ и полные детали — в приватном канале."
        else:
            title = "🧩 <b>Новый разбор в приватке</b>"
            intro = "<b>Что дают:</b>"
            if manual_trial or (labels and labels.get("Доступ")):
                footer = "🔒 Полные данные и детали — в приватном канале."
            else:
                footer = "🔒 Полные данные и детали — в приватном канале."
        lines = [title, ""]
        if fields:
            lines.append(intro)
            for label, value in fields:
                lines.append(f"• <b>{label}:</b> {html.escape(value, quote=False)}")
            lines.append("")
        else:
            lines.append(f"<i>{html.escape(summary, quote=False)}</i>")
            lines.append("")
        lines.append(footer)
        username = getattr(self.config, "bot_username", "").lstrip("@")
        if username:
            lines.append("")
            lines.append(
                f'💳 <a href="https://t.me/{username}?start=teaser">'
                "Купить доступ в приватку</a>"
            )
        return "\n".join(lines)

    def approval_markup(self, draft_id: int) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="✅ Опубликовать",
                        callback_data=f"teaser:approve:{draft_id}",
                        style="success",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="✏️ Исправить",
                        callback_data=f"teaser:edit:{draft_id}",
                        style="primary",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="🔄 Перегенерировать",
                        callback_data=f"teaser:regen:{draft_id}",
                        style="primary",
                    )
                ],
                [
                    InlineKeyboardButton(
                        text="❌ Пропустить",
                        callback_data=f"teaser:skip:{draft_id}",
                        style="danger",
                    )
                ],
            ]
        )

    async def submit_for_approval(
        self,
        text: str,
        kind: str,
        *,
        source_chat_id: int | None = None,
        source_message_id: int | None = None,
    ) -> bool:
        draft_text = await self._draft_text(text, kind)
        draft_id = await repo.add_teaser_draft(
            self.db,
            kind=kind,
            text=draft_text,
            source_text=sanitize(text, limit=4000),
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
        )
        if draft_id is None:
            log.info(
                "teaser draft duplicate: chat=%s msg=%s",
                source_chat_id,
                source_message_id,
            )
            return False

        delivered = 0
        enabled, pack = await ui.get_ui_prefs(self.db)
        preview = ui.apply_premium_emoji(
            f"🧩 <b>Тизер на одобрение</b>\n\n{draft_text}",
            enabled=enabled,
            pack=pack,
        )
        for admin_id in sorted(self.config.admin_ids):
            try:
                await self.bot.send_message(
                    admin_id,
                    preview,
                    reply_markup=self.approval_markup(draft_id),
                    parse_mode="HTML",
                )
                delivered += 1
            except Exception:  # noqa: BLE001 - one admin must not block others
                log.exception("cannot send teaser draft %s to admin %s", draft_id, admin_id)
        if delivered == 0:
            log.error("no admin received teaser draft %s", draft_id)
        return delivered > 0

    async def publish_draft(self, draft_id: int, approved_by: int) -> bool:
        draft = await repo.get_teaser_draft(self.db, draft_id)
        if draft is None or draft["status"] != "pending":
            return False
        try:
            await ui.render_and_send(
                self.bot,
                self.config.teaser_channel_id,
                draft["text"],
                self._buy_markup(),
                db=self.db,
            )
        except Exception:  # noqa: BLE001 - keep the draft pending for a retry
            log.exception("cannot publish teaser draft %s", draft_id)
            return False
        await repo.set_teaser_draft_status(
            self.db, draft_id, "approved", approved_by=approved_by
        )
        await repo.add_teaser_event(
            self.db,
            kind=draft["kind"],
            preview=sanitize(draft["text"], limit=200),
            source_chat_id=draft["source_chat_id"],
            source_message_id=draft["source_message_id"],
        )
        return True

    async def skip_draft(self, draft_id: int) -> bool:
        draft = await repo.get_teaser_draft(self.db, draft_id)
        if draft is None or draft["status"] != "pending":
            return False
        await repo.set_teaser_draft_status(self.db, draft_id, "skipped")
        return True

    async def regenerate_draft(self, draft_id: int) -> str | None:
        draft = await repo.get_teaser_draft(self.db, draft_id)
        if draft is None or draft["status"] != "pending":
            return None
        source = draft["source_text"] or draft["text"]
        new_text = await self._draft_text(source, draft["kind"])
        await repo.update_teaser_draft_text(self.db, draft_id, new_text)
        return new_text

    async def revise_draft(self, draft_id: int, instruction: str) -> str | None:
        """Apply a free-form edit instruction to the current draft via the LLM."""
        draft = await repo.get_teaser_draft(self.db, draft_id)
        if draft is None or draft["status"] != "pending":
            return None
        if self.llm is None or not await self.llm_enabled():
            return None
        method = getattr(self.llm, "revise_draft", None)
        if method is None:
            return None
        try:
            new_text = await method(draft["text"], instruction)
        except Exception:  # noqa: BLE001 - keep the draft unchanged on LLM failure
            log.exception("cannot revise teaser draft %s", draft_id)
            return None
        if not new_text:
            return None
        new_text = _strip_service_names(new_text)
        if not new_text:
            return None
        await repo.update_teaser_draft_text(self.db, draft_id, new_text)
        return new_text

    async def handle_source_message(self, message) -> None:
        if not await self.is_enabled():
            return
        if message.chat.id != self.config.teaser_source_id:
            return
        thread_id = getattr(message, "message_thread_id", None)
        text = await self._extract_text(message)
        kind = classify(text)
        log.info(
            "teaser source: chat=%s thread=%s msg=%s text_len=%s kind=%s "
            "photo=%s document=%s rich=%s group=%s edited=%s",
            message.chat.id,
            thread_id,
            getattr(message, "message_id", None),
            len(text),
            kind,
            bool(getattr(message, "photo", None)),
            bool(getattr(message, "document", None)),
            bool(getattr(message, "rich_message", None)),
            getattr(message, "media_group_id", None),
            bool(getattr(message, "edit_date", None)),
        )
        configured_thread = getattr(self.config, "teaser_source_thread_id", None)
        if (
            configured_thread
            and thread_id != configured_thread
            and kind != "abuse"
        ):
            log.info(
                "teaser thread skip: got %s, expected %s",
                thread_id,
                configured_thread,
            )
            return
        if kind is None:
            log.info("teaser skip: no key/abuse text after OCR")
            return
        if getattr(self.config, "teaser_approval", False):
            await self.submit_for_approval(
                text,
                kind,
                source_chat_id=message.chat.id,
                source_message_id=getattr(message, "message_id", None),
            )
            return
        await self._publish(
            text,
            kind,
            source_chat_id=message.chat.id,
            source_message_id=getattr(message, "message_id", None),
        )

    async def ingest_message(self, message) -> bool:
        """Admin fallback: re-read a source post (including its screenshot) on demand."""
        if not await self.is_enabled():
            raise RuntimeError("teaser channel is not configured or disabled")
        text = await self._extract_text(message)
        kind = classify(text)
        if kind is None:
            return False
        source_chat_id = getattr(message.chat, "id", None)
        source_message_id = getattr(message, "message_id", None)
        if source_chat_id is not None and source_message_id is not None:
            # Explicit /ingest means "reprocess from scratch", including a
            # previously approved draft or a wrong key/abuse classification.
            await repo.delete_teaser_draft_by_source(
                self.db,
                source_chat_id=source_chat_id,
                source_message_id=source_message_id,
            )
            await repo.delete_teaser_event_by_source(
                self.db,
                source_chat_id=source_chat_id,
                source_message_id=source_message_id,
            )
        if getattr(self.config, "teaser_approval", False):
            return await self.submit_for_approval(
                text,
                kind,
                source_chat_id=source_chat_id,
                source_message_id=source_message_id,
            )
        return await self._publish(
            text,
            kind,
            source_chat_id=source_chat_id,
            source_message_id=source_message_id,
        )

    async def daily_digest(self) -> str | None:
        if not await self.is_enabled():
            return None
        counts = await repo.teaser_counts_since(self.db, now_ts() - 86_400)
        keys = counts.get("key", 0)
        abuses = counts.get("abuse", 0)
        balance_raw = await repo.get_setting(self.db, "teaser_balance")
        try:
            balance = format_money(int(float(balance_raw) * 100), "usd") if balance_raw else "—"
        except (TypeError, ValueError):
            balance = "—"
        text = (
            "📊 <b>Итоги дня в приватке</b>\n\n"
            f"🔑 Ключей выдано: <b>{keys}</b>\n"
            f"🧩 Разборов: <b>{abuses}</b>\n"
            f"💰 Баланс клуба: <b>{balance}</b>\n\n"
            "🚀 Хочешь так же? Заходи в приватку."
        )
        try:
            await ui.render_and_send(
                self.bot,
                self.config.teaser_channel_id,
                text,
                self._buy_markup(),
                db=self.db,
            )
        except Exception:  # noqa: BLE001
            log.exception("cannot post teaser digest")
        return text

    async def maybe_daily_digest(self) -> None:
        """Post the motivation digest at most once per UTC day."""
        if not await self.is_enabled():
            return
        today = datetime.now(UTC).date().isoformat()
        last = await repo.get_setting(self.db, "teaser_last_digest")
        if last == today:
            return
        await self.daily_digest()
        await repo.set_setting(self.db, "teaser_last_digest", today)

    async def set_balance(self, value_usd: float) -> None:
        await repo.set_setting(self.db, "teaser_balance", f"{value_usd:.2f}")

    async def send_test(self, kind: str) -> None:
        if not await self.is_enabled():
            raise RuntimeError("teaser channel is not configured or disabled")
        sample = "ключ sk-test-1234567890abcdef для user@example.com" if kind == "key" else "пробный разбор · 3 модели · $2 · лимит 1 млн токенов"
        await self._publish(sample, kind)
