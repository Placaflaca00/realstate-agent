"""Which client chats an agent is handling personally (the bot stays silent and forwards), and who was asked for their phone."""
from redis.asyncio import Redis

from ..core.redis import key

HANDOVER_SECONDS = 24 * 3600


class Handover:
    def __init__(self, redis: Redis, ttl_seconds: int = HANDOVER_SECONDS):
        self.redis, self.ttl = redis, ttl_seconds

    async def start(self, channel: str, chat: str, agent_chat: str) -> None:
        await self.redis.set(key("handover", channel, chat), agent_chat, ex=self.ttl)
        await self.redis.delete(key("handover_notice", channel, chat))

    async def agent_for(self, channel: str, chat: str) -> str | None:
        return await self.redis.get(key("handover", channel, chat))

    async def end(self, channel: str, chat: str) -> None:
        await self.redis.delete(key("handover", channel, chat), key("handover_notice", channel, chat))

    async def first_forward(self, channel: str, chat: str) -> bool:
        """True only for the first forwarded message of a handover, so the client is told once."""
        return bool(await self.redis.set(key("handover_notice", channel, chat), "1", ex=self.ttl, nx=True))

    async def await_contact(self, channel: str, chat: str, visit_id: str) -> None:
        await self.redis.set(key("await_contact", channel, chat), visit_id, ex=self.ttl)

    async def pop_awaited_contact(self, channel: str, chat: str) -> str | None:
        name = key("await_contact", channel, chat)
        visit_id = await self.redis.get(name)
        await self.redis.delete(name)
        return visit_id
