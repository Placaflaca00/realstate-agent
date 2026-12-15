import json

from pydantic import BaseModel, Field
from redis.asyncio import Redis

from ..ai.schemas import SearchFilters, SellerInfo
from ..core.config import settings
from ..core.redis import key


class ZoneOption(BaseModel):
    """A zone listed in an overview: what the client sees, and the search it means if they pick it."""

    label: str
    cities: list[str] = Field(default_factory=list)
    neighborhoods: list[str] = Field(default_factory=list)


class BuildingOption(BaseModel):
    """A building among the results: its typologies that matched, the first of which stands for it in `listed`."""

    project: str  # the project's id
    name: str
    codes: list[str] = Field(default_factory=list)


class DialogueState(BaseModel):
    """Where the conversation stands, kept by the code (never by the AI). Only references are stored here, never facts
    such as prices or availability: those are read from the database again on every turn."""

    filters: SearchFilters | None = None    # the current search, merged turn by turn
    listed: list[str] = Field(default_factory=list)  # the results of the last search, in order: one code each
    shown: int = 0                           # how many of `listed` were already shown ("ver más" continues)
    total: int = 0                           # how many results there are in all (`listed` keeps up to 30)
    buildings: list[BuildingOption] = Field(default_factory=list)  # the results that are buildings
    building: str | None = None              # the building opened (its project id): its typologies are listed apart
    building_name: str | None = None
    typologies: list[str] = Field(default_factory=list)  # the opened building's typologies, in order
    typologies_shown: int = 0
    offered_zones: list[ZoneOption] = Field(default_factory=list)  # zones of the last overview, in the order shown
    warned: list[str] = Field(default_factory=list)  # listings already flagged as in a zone/type the client avoids
    current: str | None = None               # the listing being talked about
    # What the bot asked: ofrecer_asesor | elegir_horario | elegir_propiedad | vendedor | ofrecer_zonas | elegir_zona
    # | ver_descartadas | ofrecer_mas | ofrecer_parecidas | lista_precios | brochure (Captaciones, brochure mode)
    pending: str | None = None
    choosing_for: str | None = None          # when the bot asked "¿de cuál?": what the client wanted (fotos, descartar…)
    choosing_question: str | None = None     # ... and their question, if it was one
    open_question: tuple[str, str] | None = None  # (code, question) the data did not answer: offered to an agent
    similar_to: str | None = None            # listing no longer available, if the client says yes to similar ones
    offered_slots: list[str] = Field(default_factory=list)  # visit times offered (ISO), in the order shown
    visit_for: str | None = None             # listing those times are for
    misses: int = 0                          # searches in a row without what the client asked for
    agent_offered: bool = False
    not_understood: int = 0
    seller: SellerInfo = Field(default_factory=SellerInfo)
    seller_asked: list[str] = Field(default_factory=list)  # seller questions already asked (each is asked once)
    brochure_offer: str | None = None        # the brochure offer the bot asked its price list (or brochure) for
    project_field: str | None = None         # brochure, step 2: what of its project the bot asked (checklist key)
    bot_turns: int = 0                       # replies sent in this session (0 = the next reply opens the chat)

    def option(self, code: str | None) -> BuildingOption | None:
        """The building a result's code stands for (None: a listing of no building, or not a result)."""
        return next((b for b in self.buildings if b.codes and b.codes[0] == code), None)

    def in_view(self) -> tuple[list[str], int]:
        """The list the client is looking at, and how much of it they saw: the opened building's typologies, or the
        results. "La 2" and "ver más" are about it."""
        return (self.typologies, self.typologies_shown) if self.building else (self.listed, self.shown)

    def expand(self, codes: list[str]) -> list[str]:
        """The listings these codes are: a building's code is all its typologies found."""
        return list(dict.fromkeys(c for code in codes for c in self.codes_of(code)))

    def codes_of(self, code: str) -> list[str]:
        """A result's listings: a building's typologies found, or the listing itself."""
        option = self.option(code)
        return option.codes if option else [code]

    def last_page(self, size: int) -> list[str]:
        """The listings on the last page the client saw."""
        codes, shown = self.in_view()
        return self.expand(codes[max(shown - size, 0):shown])

    def seen(self) -> list[str]:
        """Every listing the client saw in the current list."""
        codes, shown = self.in_view()
        return self.expand(codes[:shown])

    def forget_results(self) -> None:
        self.listed, self.shown, self.total, self.current, self.buildings = [], 0, 0, None, []
        self.close_building()

    def close_building(self) -> None:
        self.building, self.building_name, self.typologies, self.typologies_shown = None, None, [], 0


class ConversationHistory:
    """Per conversation, in Redis: the recent chat text (only used to understand references like "la primera") and the
    dialogue state. Both expire after a day of silence."""

    def __init__(self, redis: Redis, max_messages: int = settings.conversation_history_messages,
                 ttl_seconds: int = settings.lead_conversation_ttl_seconds):
        self.redis, self.max_messages, self.ttl = redis, max_messages, ttl_seconds

    async def get(self, channel: str, conversation: str) -> list[dict]:
        raw = await self.redis.lrange(key("hist", channel, conversation), 0, -1)
        return [json.loads(item) for item in raw]

    async def append(self, channel: str, conversation: str, *messages: dict) -> None:
        name = key("hist", channel, conversation)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.rpush(name, *(json.dumps(message, ensure_ascii=False) for message in messages))
            pipe.ltrim(name, -self.max_messages, -1)
            pipe.expire(name, self.ttl)
            await pipe.execute()

    async def clear(self, channel: str, conversation: str) -> None:
        await self.redis.delete(key("hist", channel, conversation), key("state", channel, conversation))

    async def state(self, channel: str, conversation: str) -> DialogueState | None:
        raw = await self.redis.get(key("state", channel, conversation))
        return DialogueState.model_validate_json(raw) if raw else None

    async def save_state(self, channel: str, conversation: str, state: DialogueState) -> None:
        await self.redis.set(key("state", channel, conversation), state.model_dump_json(), ex=self.ttl)
