from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


class ConfigError(RuntimeError):
    pass


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ConfigError(f"{name} is required")
    return value


def _int(name: str, default: int | None = None) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        if default is None:
            raise ConfigError(f"{name} is required")
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def _int_set(name: str) -> frozenset[int]:
    raw = os.getenv(name, "").strip()
    if not raw:
        raise ConfigError(f"{name} is required")
    try:
        return frozenset(int(part.strip()) for part in raw.split(",") if part.strip())
    except ValueError as exc:
        raise ConfigError(f"{name} must be a comma-separated list of user ids") from exc


def _int_tuple(name: str, default: str) -> tuple[int, ...]:
    raw = os.getenv(name, default).strip()
    return tuple(int(part.strip()) for part in raw.split(",") if part.strip())


def _str_tuple(name: str, default: str) -> tuple[str, ...]:
    raw = os.getenv(name, default).strip()
    return tuple(part.strip() for part in raw.split(",") if part.strip())


def _float_optional(name: str) -> float | None:
    raw = os.getenv(name, "").strip().replace(",", ".")
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a positive number")
    return value


def _text(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip() or default


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _int_optional(name: str) -> int | None:
    raw = os.getenv(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def _float_default(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip().replace(",", ".")
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value <= 0:
        raise ConfigError(f"{name} must be a positive number")
    return value


@dataclass(frozen=True, slots=True)
class Config:
    bot_token: str
    bot_username: str
    admin_ids: frozenset[int]
    channel_id: int
    tribute_api_key: str
    tribute_base_url: str
    tribute_shop_id: int | None
    tribute_subscription_url: str
    cryptopay_token: str
    cryptopay_api_url: str
    cryptopay_asset: str
    cryptopay_rub_per_usdt: float | None
    lolz_token: str
    lolz_merchant_id: str
    lolz_merchant_secret: str
    lolz_api_url: str
    xrocket_token: str
    xrocket_webhook_secret: str
    xrocket_api_url: str
    stars_enabled: bool
    stars_per_usd: float
    stars_markup_percent: int
    privacy_url: str
    terms_url: str
    privacy_url_en: str
    terms_url_en: str
    support_url: str
    manual_crypto_address: str
    manual_crypto_networks: str
    manual_crypto_wallets: str
    teaser_enabled: bool
    teaser_channel_id: int | None
    teaser_source_channel_id: int | None
    teaser_source_thread_id: int | None
    teaser_llm_enabled: bool
    teaser_summary_chars: int
    teaser_public_url: str
    teaser_ocr_enabled: bool
    teaser_ocr_langs: str
    teaser_approval: bool
    key_offer_enabled: bool
    key_offer_title: str
    key_offer_desc: str
    key_offer_price: str
    key_offer_currency: str
    key_offer_payments: str
    hermes_url: str
    hermes_models: tuple[str, ...]
    hermes_api_key: str
    hermes_timeout: float
    bitget_api_key: str
    bitget_api_secret: str
    bitget_passphrase: str
    public_base_url: str
    tg_webhook_secret: str
    host: str
    port: int
    db_path: str
    currency: str
    grace_hours: int
    invite_ttl_hours: int
    reminder_days: tuple[int, ...]
    reinvite_cooldown_minutes: int
    reconcile_minutes: int
    crypto_request_ttl_minutes: int
    referral_milestone_count: int
    first_purchase_discount_percent: int
    first_purchase_plan: str
    first_purchase_discounts: str
    revenue_channel: str
    revenue_post_hour: int
    revenue_tribute_rub: str
    revenue_members: str
    log_level: str

    @classmethod
    def load(cls, *, env_file: str | None = ".env") -> Config:
        if env_file:
            load_dotenv(env_file, override=False)

        public_base_url = _required("PUBLIC_BASE_URL").rstrip("/")
        if not public_base_url.startswith("https://"):
            raise ConfigError("PUBLIC_BASE_URL must be an https:// URL (Telegram requires HTTPS)")

        channel_id = _int("CHANNEL_ID")
        if not str(channel_id).startswith("-100"):
            raise ConfigError("CHANNEL_ID must be a channel id starting with -100")

        shop_raw = os.getenv("TRIBUTE_SHOP_ID", "").strip()
        shop_id = int(shop_raw) if shop_raw else None

        db_path = os.getenv("DB_PATH", "data/bot.db").strip() or "data/bot.db"
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

        currency = os.getenv("DEFAULT_CURRENCY", "rub").strip().lower()
        if currency not in {"rub", "eur", "usd"}:
            raise ConfigError("DEFAULT_CURRENCY must be rub, eur or usd")

        config = cls(
            bot_token=_required("BOT_TOKEN"),
            bot_username=_text("BOT_USERNAME").lstrip("@"),
            admin_ids=_int_set("ADMIN_IDS"),
            channel_id=channel_id,
            tribute_api_key=_text("TRIBUTE_API_KEY"),
            tribute_base_url=_text("TRIBUTE_BASE_URL", "https://tribute.tg/api/v1").rstrip("/"),
            tribute_shop_id=shop_id,
            tribute_subscription_url=_text("TRIBUTE_SUBSCRIPTION_URL"),
            cryptopay_token=_text("CRYPTOPAY_TOKEN"),
            cryptopay_api_url=_text("CRYPTOPAY_API_URL", "https://pay.crypt.bot/api").rstrip("/"),
            cryptopay_asset=_text("CRYPTOPAY_ASSET", "USDT").upper(),
            cryptopay_rub_per_usdt=_float_optional("CRYPTOPAY_RUB_PER_USDT"),
            lolz_token=_text("LOLZ_TOKEN"),
            lolz_merchant_id=_text("LOLZ_MERCHANT_ID"),
            lolz_merchant_secret=_text("LOLZ_MERCHANT_SECRET"),
            lolz_api_url=_text("LOLZ_API_URL", "https://api.lzt.market").rstrip("/"),
            xrocket_token=_text("XROCKET_TOKEN") or _text("XROCKET_JWT"),
            xrocket_webhook_secret=_text("XROCKET_WEBHOOK_SECRET"),
            xrocket_api_url=_text(
                "XROCKET_API_URL", "https://pay.api.xrocket.exchange"
            ).rstrip("/"),
            stars_enabled=_bool("STARS_ENABLED", False),
            stars_per_usd=_float_default("STARS_PER_USD", 80.0),
            stars_markup_percent=_int("STARS_MARKUP_PERCENT", 25),
            privacy_url=_text(
                "PRIVACY_URL",
                "https://example.com/privacy",
            ),
            terms_url=_text(
                "TERMS_URL",
                "https://example.com/terms",
            ),
            privacy_url_en=_text("PRIVACY_URL_EN"),
            terms_url_en=_text("TERMS_URL_EN"),
            support_url=_text("SUPPORT_URL", "https://t.me/your_support"),
            manual_crypto_address=_text("MANUAL_CRYPTO_ADDRESS"),
            manual_crypto_networks=_text(
                "MANUAL_CRYPTO_NETWORKS", "USDT-TRC20 / TON / BEP-20"
            ),
            manual_crypto_wallets=_text("MANUAL_CRYPTO_WALLETS"),
            teaser_enabled=_bool("TEASER_ENABLED", True),
            teaser_channel_id=_int_optional("TEASER_CHANNEL_ID"),
            teaser_source_channel_id=_int_optional("TEASER_SOURCE_CHANNEL_ID"),
            teaser_source_thread_id=_int_optional("TEASER_SOURCE_THREAD_ID"),
            teaser_llm_enabled=_bool("TEASER_LLM_ENABLED", True),
            teaser_summary_chars=_int("TEASER_SUMMARY_CHARS", 100),
            teaser_public_url=_text("TEASER_PUBLIC_URL"),
            teaser_ocr_enabled=_bool("TEASER_OCR_ENABLED", True),
            teaser_ocr_langs=_text("TEASER_OCR_LANGS", "rus+eng"),
            teaser_approval=_bool("TEASER_APPROVAL", True),
            key_offer_enabled=_bool("KEY_OFFER_ENABLED", False),
            key_offer_title=_text("KEY_OFFER_TITLE", "Azure GPT API"),
            key_offer_desc=_text(
                "KEY_OFFER_DESC",
                "Azure OpenAI API key with a $180 balance. GPT models.",
            ),
            key_offer_price=_text("KEY_OFFER_PRICE", "20"),
            key_offer_currency=_text("KEY_OFFER_CURRENCY", "USD"),
            key_offer_payments=_text(
                "KEY_OFFER_PAYMENTS",
                "Telegram Stars · CryptoBot · Lolz",
            ),
            hermes_url=_text("HERMES_URL"),
            hermes_models=_str_tuple(
                "HERMES_MODELS",
                "upstage/solar-mini4:free,"
                "reflection/beam-1.0-501b-a23b:free,"
                "meituan/longcat-2.5:free",
            ),
            hermes_api_key=_text("HERMES_API_KEY"),
            hermes_timeout=_float_default("HERMES_TIMEOUT", 12.0),
            bitget_api_key=_text("BITGET_API_KEY"),
            bitget_api_secret=_text("BITGET_API_SECRET"),
            bitget_passphrase=_text("BITGET_PASSPHRASE"),
            public_base_url=public_base_url,
            tg_webhook_secret=_required("TG_WEBHOOK_SECRET"),
            host=_text("HOST", "0.0.0.0"),
            port=_int("PORT", 8080),
            db_path=db_path,
            currency=currency,
            grace_hours=_int("GRACE_HOURS", 24),
            invite_ttl_hours=_int("INVITE_TTL_HOURS", 48),
            reminder_days=_int_tuple("REMINDER_DAYS", "3,1"),
            reinvite_cooldown_minutes=_int("REINVITE_COOLDOWN_MINUTES", 15),
            reconcile_minutes=_int("RECONCILE_MINUTES", 10),
            crypto_request_ttl_minutes=_int("CRYPTO_REQUEST_TTL_MINUTES", 60),
            referral_milestone_count=_int("REFERRAL_MILESTONE_COUNT", 2),
            first_purchase_discount_percent=_int(
                "FIRST_PURCHASE_DISCOUNT_PERCENT", 20
            ),
            first_purchase_plan=_text("FIRST_PURCHASE_PLAN", "quarterly"),
            first_purchase_discounts=_text(
                "FIRST_PURCHASE_DISCOUNTS", "quarterly=20,yearly=40"
            ),
            revenue_channel=_text("REVENUE_CHANNEL", ""),
            revenue_post_hour=_int("REVENUE_POST_HOUR", 10),
            revenue_tribute_rub=_text("REVENUE_TRIBUTE_RUB", "0"),
            revenue_members=_text("REVENUE_MEMBERS", "0"),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        )
        if not config.enabled_providers:
            raise ConfigError(
                "At least one payment provider is required: TRIBUTE_API_KEY, "
                "CRYPTOPAY_TOKEN, the LOLZ_* pair or XROCKET_*"
            )
        if (
            len(config.tg_webhook_secret) < 16
            or config.tg_webhook_secret.lower() in {"change-me", "changeme"}
        ):
            raise ConfigError(
                "TG_WEBHOOK_SECRET must be a random string of at least 16 characters"
            )
        return config

    @property
    def tribute_enabled(self) -> bool:
        return bool(self.tribute_api_key)

    @property
    def teaser_active(self) -> bool:
        return bool(self.teaser_enabled and self.teaser_channel_id)

    @property
    def teaser_source_id(self) -> int:
        return self.teaser_source_channel_id or self.channel_id

    @property
    def cryptopay_enabled(self) -> bool:
        return bool(self.cryptopay_token)

    @property
    def lolz_enabled(self) -> bool:
        return bool(self.lolz_token and self.lolz_merchant_id and self.lolz_merchant_secret)

    @property
    def xrocket_enabled(self) -> bool:
        return bool(self.xrocket_token and self.xrocket_webhook_secret)

    @property
    def bitget_enabled(self) -> bool:
        return bool(
            self.bitget_api_key
            and self.bitget_api_secret
            and self.bitget_passphrase
        )

    @property
    def enabled_providers(self) -> tuple[str, ...]:
        providers = []
        if self.tribute_enabled:
            providers.append("tribute")
        if self.tribute_subscription_url:
            providers.append("tribute_link")
        if self.cryptopay_enabled:
            providers.append("cryptobot")
        if self.lolz_enabled:
            providers.append("lolz")
        if self.xrocket_enabled:
            providers.append("xrocket")
        if self.stars_enabled:
            providers.append("stars")
        return tuple(providers)

    @property
    def tg_webhook_url(self) -> str:
        return f"{self.public_base_url}/tg/webhook"

    @property
    def tribute_webhook_url(self) -> str:
        return f"{self.public_base_url}/tribute/webhook"

    @property
    def cryptobot_webhook_url(self) -> str:
        return f"{self.public_base_url}/cryptobot/webhook"

    @property
    def lolz_webhook_url(self) -> str:
        return f"{self.public_base_url}/lolz/webhook"

    @property
    def xrocket_webhook_url(self) -> str:
        return f"{self.public_base_url}/xrocket/webhook"

    @property
    def grace_seconds(self) -> int:
        return self.grace_hours * 3600

    @property
    def invite_ttl_seconds(self) -> int:
        return self.invite_ttl_hours * 3600

    @property
    def reinvite_cooldown_seconds(self) -> int:
        return self.reinvite_cooldown_minutes * 60
