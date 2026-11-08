"""Cheap checks that run before (and after) the AI, so spam, trolling and loops cost nothing.

Every turn the AI answers costs money (Groq tokens now; per-message fees on WhatsApp later). These limits decide
when the bot stops calling the AI for a conversation and, after the first notice, simply stays silent."""
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime

from redis.asyncio import Redis

from ..core.config import settings
from ..core.language import pick
from ..core.redis import key

TOO_FAST = "Estás enviando muchos mensajes seguidos. Esperá un minuto y seguimos."
DAILY_LIMIT = "Por hoy llegamos al límite de mensajes con el asistente. Mañana seguimos con gusto."
BUSY = "En este momento tenemos mucha demanda. Dejanos tu consulta y un asesor te responde a la brevedad."
TOO_MANY_IMAGES = "Por hoy ya recibí varias fotos. Si buscás una propiedad nuestra, mandame su código o contame qué buscás."
TOO_MANY_AUDIOS = "Por hoy ya recibí muchos audios. ¿Me escribís lo que necesitás?"
TOO_MANY_DOCUMENTS = "Por hoy ya recibí varios PDF. Si tenés más, mandámelos mañana y se los paso a la asesora."
MUTED = ("Solo puedo ayudarte con propiedades: comprar, alquilar, vender o agendar una visita. "
         "Cuando quieras hablar de eso, escribime de nuevo.")
# The same notices for clients who write in Portuguese (core.language picks one).
TOO_FAST_PT = "Você está enviando muitas mensagens seguidas. Espere um minuto e seguimos."
DAILY_LIMIT_PT = "Por hoje chegamos ao limite de mensagens com o assistente. Amanhã seguimos com prazer."
BUSY_PT = "Neste momento estamos com muita demanda. Deixe sua consulta e um corretor te responde o quanto antes."
TOO_MANY_IMAGES_PT = ("Por hoje já recebi várias fotos. Se você procura um imóvel nosso, me mande o código ou me conte o "
                      "que procura.")
TOO_MANY_AUDIOS_PT = "Por hoje já recebi muitos áudios. Pode me escrever o que você precisa?"
TOO_MANY_DOCUMENTS_PT = "Por hoje já recebi vários PDFs. Se tiver mais, me mande amanhã e eu passo para a corretora."
MUTED_PT = ("Só posso te ajudar com imóveis: comprar, alugar, vender ou agendar uma visita. Quando quiser falar disso, "
            "me escreva de novo.")


@dataclass(frozen=True)
class GuardResult:
    allowed: bool
    reply: str | None = None  # None while blocked means: stay silent (the notice was already sent once)


class Guardrails:
    def __init__(self, redis: Redis, *, max_chars: int = settings.guard_max_message_chars,
                 per_minute: int = settings.guard_turns_per_minute, per_day: int = settings.guard_turns_per_day,
                 strikes: int = settings.guard_off_topic_strikes, mute_seconds: int = settings.guard_mute_seconds,
                 global_per_day: int = settings.guard_global_turns_per_day,
                 images_per_day: int = settings.guard_images_per_day):
        self.redis, self.max_chars, self.images_per_day = redis, max_chars, images_per_day
        self.per_minute, self.per_day, self.strikes = per_minute, per_day, strikes
        self.mute_seconds, self.global_per_day = mute_seconds, global_per_day

    def clip(self, text: str) -> str:
        return text if len(text) <= self.max_chars else text[: self.max_chars] + " […]"

    async def before_turn(self, channel: str, conversation: str, text: str) -> GuardResult:
        if await self.redis.exists(key("guard", "mute", channel, conversation)):
            return GuardResult(False)

        # Same text again within a minute ("hola", "hola", "hola"): answered already, ignore.
        digest = hashlib.sha256(text.strip().casefold().encode()).hexdigest()[:16]
        last_key = key("guard", "last", channel, conversation)
        if await self.redis.get(last_key) == digest:
            return GuardResult(False)
        await self.redis.set(last_key, digest, ex=60)

        minute = await self._count(key("guard", "min", channel, conversation), 60)
        if minute > self.per_minute:
            return GuardResult(False, pick(TOO_FAST, TOO_FAST_PT) if minute == self.per_minute + 1 else None)
        today = datetime.now(UTC).strftime("%Y%m%d")
        day = await self._count(key("guard", "day", today, channel, conversation), 86400)
        if day > self.per_day:
            return GuardResult(False, pick(DAILY_LIMIT, DAILY_LIMIT_PT) if day == self.per_day + 1 else None)
        if await self._count(key("guard", "global", today), 86400) > self.global_per_day:
            return GuardResult(False, pick(BUSY, BUSY_PT))
        return GuardResult(True)

    async def allow_image(self, channel: str, conversation: str) -> GuardResult:
        today = datetime.now(UTC).strftime("%Y%m%d")
        count = await self._count(key("guard", "img", today, channel, conversation), 86400)
        if count > self.images_per_day:
            return GuardResult(False, pick(TOO_MANY_IMAGES, TOO_MANY_IMAGES_PT) if count == self.images_per_day + 1 else None)
        return GuardResult(True)

    async def allow_audio(self, channel: str, conversation: str) -> GuardResult:
        today = datetime.now(UTC).strftime("%Y%m%d")
        count = await self._count(key("guard", "audio", today, channel, conversation), 86400)
        if count > settings.guard_audios_per_day:
            return GuardResult(False, pick(TOO_MANY_AUDIOS, TOO_MANY_AUDIOS_PT) if count == settings.guard_audios_per_day + 1
                               else None)
        return GuardResult(True)

    async def allow_document(self, channel: str, conversation: str) -> GuardResult:
        """PDFs a day: each one is read by the AI once (Captaciones, brochure mode)."""
        today = datetime.now(UTC).strftime("%Y%m%d")
        count = await self._count(key("guard", "doc", today, channel, conversation), 86400)
        if count > settings.guard_documents_per_day:
            return GuardResult(False, pick(TOO_MANY_DOCUMENTS, TOO_MANY_DOCUMENTS_PT)
                               if count == settings.guard_documents_per_day + 1 else None)
        return GuardResult(True)

    async def off_topic(self, channel: str, conversation: str) -> bool:
        """Count an off-topic/trolling turn. Returns True when this strike mutes the conversation."""
        strikes = await self._count(key("guard", "strikes", channel, conversation), 86400)
        if strikes >= self.strikes:
            await self.redis.set(key("guard", "mute", channel, conversation), "1", ex=self.mute_seconds)
            await self.redis.delete(key("guard", "strikes", channel, conversation))
            return True
        return False

    async def _count(self, name: str, ttl: int) -> int:
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.incr(name)
            pipe.expire(name, ttl, nx=True)
            value, _ = await pipe.execute()
        return value
