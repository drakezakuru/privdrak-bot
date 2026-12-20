"""Short teaser summaries through the local Hermes OpenAI-compatible bridge."""

from __future__ import annotations

import asyncio
import logging
import re

import aiohttp

log = logging.getLogger(__name__)

_SYSTEM = (
    "Ты — редактор тизер-канала о приватке с ключами. "
    "Сделай из поста одну строку на русском, строго не длиннее {max_chars} символов. "
    "Формат строго: <модели> · <статус> · <срок> · <баланс>. "
    "Поля, которых нет в посте, пропусти. Не называй сервис/источник "
    "(Selora, CodeGateway, DashScope и т.п.) — только модели и факты. "
    "Если моделей несколько, перечисли 2–3 главные; если есть число моделей, "
    "можешь добавить «N моделей». Не выдумывай. "
    "Без ключей, ссылок, email, имён, карт, CVV, BIN. "
    "Верни только строку, без кавычек и переводов строк. "
    "Пример: «Claude Opus/Sonnet/Haiku · working · 2 недели · баланс не отдаётся»."
)
_ABUSE_SYSTEM = (
    "Ты — редактор тизер-канала о приватке с цифровыми сервисами. "
    "Сделай из поста о сервисе/находке одну строку на русском, строго не длиннее "
    "{max_chars} символов. Формат строго: <инструмент> · <модели> · <цена> · "
    "<бонус> · <лимит>. Поля, которых нет, пропусти. "
    "Если это обычный фри-триал — формат: "
    "<модели> · <цена/триал> · <вручную/как забрать>; пиши «вручную». "
    "Если доступ триальный — пиши «триал», "
    "а не срок в неделях. Не называй сервис/источник (Selora, CodeGateway и т.п.). "
    "Если перечислены модели (Opus 5.5, GPT-5.5, Claude 4.5, Gemini 3, Grok 4, "
    "Haiku) — назови 2–3 топовые; не заменяй их фразой «100 моделей». "
    "Не указывай сайт, BIN, номера карт, CVV, срок действия, ключи, ссылки, "
    "email, имена. Без выдумок. Верни только строку, без кавычек и переводов строк. "
    "Пример: «инструмент · Opus 5.5 · $2 · бонус за пополнение · "
    "1–2 млн токенов Haiku»."
)
_LEAD_RE = re.compile(r"^(?:тизер|заголовок|строка)\s*[:\-—]\s*", re.IGNORECASE)
_BULLET_RE = re.compile(r"^[-*•]+\s*")
_SPACES_RE = re.compile(r"\s+")
_KEY_DRAFT_SYSTEM = (
    "Ты — редактор тизер-канала о приватке с ключами. "
    "Верни только строки в формате «Поле: значение», каждое с новой строки:\n"
    "Модели: ...\n"
    "Статус: ...\n"
    "Срок: ...\n"
    "Баланс: ...\n"
    "Не называй сервис/источник (Selora, Kaggle, CometAPI, CodeGateway, "
    "DashScope). Модели перечисляй одним полем через / или запятую. "
    "Поля без данных пропусти. Без ключей, ссылок, email, имён, карт, CVV, BIN. "
    "Без выдумок. Не добавляй пояснений."
)
_ABUSE_DRAFT_SYSTEM = (
    "Ты — редактор тизер-канала о приватке с цифровыми сервисами. "
    "Верни только строки в формате «Поле: значение», каждое с новой строки:\n"
    "Инструмент: краткое описание сервиса\n"
    "Модели: ...\n"
    "Цена: ...\n"
    "Бонус: ...\n"
    "Лимит: ...\n"
    "Если это обычный фри-триал вручную — вместо Цены "
    "напиши «Доступ: вручную». Не называй сервис/источник (Selora, Kaggle, "
    "CometAPI, CodeGateway). Модели перечисляй одним полем через / или запятую. "
    "Поля без данных пропусти. Без ключей, ссылок, email, имён, карт, CVV, BIN. "
    "Без выдумок. Не добавляй пояснений."
)
_REVISE_SYSTEM = (
    "Ты — редактор готового тизер-поста в Telegram. "
    "Тебе дают текущий HTML-пост и правку. Верни только итоговый HTML-пост, "
    "без пояснений, markdown-обёрток и кавычек. Сохрани структуру: заголовок, "
    "блок «Что дают» или «Что внутри», ссылку на покупку. Примени правку точно. "
    "Не добавляй название сервиса/источника, ключи, ссылки, email, имена, "
    "карты, BIN, CVV. Не выдумывай факты. Если просят убрать поле — убери его. "
    "Если просят изменить формулировку — измени только её."
)
_LABEL_RE = re.compile(r"^\s*([A-Za-zА-Яа-яЁё ]+?)\s*:\s*(.+?)\s*$")
_LABEL_MAP = {
    "модели": "Модели",
    "статус": "Статус",
    "срок": "Срок",
    "баланс": "Баланс",
    "инструмент": "Инструмент",
    "цена": "Цена",
    "бонус": "Бонус",
    "лимит": "Лимит",
    "доступ": "Доступ",
}


def parse_draft_labels(answer: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in str(answer or "").splitlines():
        match = _LABEL_RE.match(line)
        if not match:
            continue
        label = _LABEL_MAP.get(match.group(1).strip().lower())
        if label is None:
            continue
        value = _SPACES_RE.sub(" ", match.group(2)).strip()
        if not value:
            continue
        nested = _LABEL_RE.match(value)
        if nested:
            nested_label = _LABEL_MAP.get(nested.group(1).strip().lower())
            nested_value = _SPACES_RE.sub(" ", nested.group(2)).strip()
            if nested_label and nested_value:
                fields.setdefault(nested_label, nested_value)
                continue
        if value.lower() in {"нет данных", "нет", "—", "-"}:
            continue
        fields[label] = value
    return fields


def clean_answer(answer: str, max_chars: int) -> str:
    """First non-empty line, no markdown/quotes, hard-capped at max_chars."""
    if not answer:
        return ""
    line = ""
    for candidate in str(answer).splitlines():
        candidate = candidate.strip().strip("`\"'«»“”").strip()
        if candidate:
            line = candidate
            break
    if not line:
        return ""
    line = _LEAD_RE.sub("", line)
    line = _BULLET_RE.sub("", line)
    line = _SPACES_RE.sub(" ", line).strip()
    if len(line) > max_chars:
        cut = line[: max_chars - 1]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        line = cut.rstrip(" ,;:—-") + "…"
    return line


def strip_code_fences(text: str) -> str:
    value = (text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    return value.strip()


class HermesClient:
    """Tiny client for the local pool bridge; falls back to the next model."""

    def __init__(
        self,
        *,
        url: str,
        models: tuple[str, ...],
        api_key: str = "",
        timeout: float = 12.0,
        max_concurrent: int = 2,
    ) -> None:
        self.url = url.rstrip("/")
        self.models = tuple(model.strip() for model in models if model.strip())
        self.api_key = api_key
        self.timeout = timeout
        self._sem = asyncio.Semaphore(max(1, max_concurrent))

    @property
    def available(self) -> bool:
        return bool(self.url and self.models)

    async def summarize_teaser(
        self, text: str, *, max_chars: int = 100, kind: str = "key"
    ) -> str | None:
        if not self.available or not text.strip():
            return None
        template = _ABUSE_SYSTEM if kind == "abuse" else _SYSTEM
        system = template.format(max_chars=max_chars)
        async with self._sem:
            for model in self.models:
                try:
                    answer = await self._chat(model, system, text)
                except Exception as exc:  # noqa: BLE001 - one model must not break the teaser
                    log.warning("hermes model %s failed: %s", model, exc)
                    continue
                summary = clean_answer(answer, max_chars)
                if summary:
                    return summary
        return None

    async def draft_labels(
        self, text: str, *, kind: str = "key"
    ) -> dict[str, str] | None:
        if not self.available or not text.strip():
            return None
        system = _ABUSE_DRAFT_SYSTEM if kind == "abuse" else _KEY_DRAFT_SYSTEM
        async with self._sem:
            for model in self.models:
                try:
                    answer = await self._chat(model, system, text)
                except Exception as exc:  # noqa: BLE001 - one model must not break the draft
                    log.warning("hermes draft model %s failed: %s", model, exc)
                    continue
                fields = parse_draft_labels(answer)
                if fields:
                    return fields
        return None

    async def revise_draft(self, current_text: str, instruction: str) -> str | None:
        if not self.available or not current_text.strip() or not instruction.strip():
            return None
        user = (
            f"Текущий пост:\n{current_text[:6000]}\n\n"
            f"Правка:\n{instruction[:1000]}"
        )
        async with self._sem:
            for model in self.models:
                try:
                    answer = await self._chat(
                        model, _REVISE_SYSTEM, user, max_tokens=700
                    )
                except Exception as exc:  # noqa: BLE001 - one model must not break the revision
                    log.warning("hermes revise model %s failed: %s", model, exc)
                    continue
                revised = strip_code_fences(answer)
                if revised:
                    return revised[:6000]
        return None

    async def _chat(
        self, model: str, system: str, text: str, *, max_tokens: int = 200
    ) -> str:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": "Пост:\n" + text[:8000]},
            ],
            "max_tokens": max_tokens,
            "temperature": 0.3,
            "top_p": 0.9,
        }
        timeout = aiohttp.ClientTimeout(
            total=self.timeout, connect=5, sock_read=self.timeout
        )
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.post(
                self.url + "/v1/chat/completions",
                json=payload,
                headers=headers,
            ) as response,
        ):
            if response.status != 200:
                body = (await response.text())[:200]
                raise RuntimeError(f"HTTP {response.status}: {body}")
            data = await response.json(content_type=None)
        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices:
            return ""
        message = choices[0].get("message") or {}
        content = message.get("content")
        return content if isinstance(content, str) else ""
