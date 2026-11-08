import json
import time
from dataclasses import dataclass

from redis.asyncio import Redis

from ..core.config import settings
from ..core.redis import key


@dataclass(frozen=True)
class ConversationBatch:
    channel: str
    conversation: str
    messages: list[dict]


class ConversationQueue:
    """Buffers inbound messages per conversation and releases them together once the person stops typing.

    Each new message bumps the conversation's version and schedules a job `debounce` seconds later; only the job
    carrying the latest version drains the buffer, so bursts like "hola" / "busco casa" / "en Luque" become one turn.
    """

    def __init__(self, redis: Redis, debounce_seconds: float = settings.message_debounce_seconds):
        self.redis, self.debounce = redis, debounce_seconds

    async def push(self, channel: str, conversation: str, message: dict, now: float | None = None) -> int:
        buffer, version_key = key("buf", channel, conversation), key("ver", channel, conversation)
        async with self.redis.pipeline(transaction=True) as pipe:
            pipe.rpush(buffer, json.dumps(message, ensure_ascii=False))
            pipe.expire(buffer, 3600)
            pipe.incr(version_key)
            pipe.expire(version_key, 3600)
            _, _, version, _ = await pipe.execute()
        due_at = (now if now is not None else time.time()) + self.debounce
        await self.redis.zadd(key("due"), {f"{channel}|{conversation}|{version}": due_at})
        return version

    async def take_due(self, now: float | None = None) -> list[ConversationBatch]:
        members = await self.redis.zrangebyscore(key("due"), 0, now if now is not None else time.time())
        batches = []
        for member in members:
            if not await self.redis.zrem(key("due"), member):
                continue  # another worker claimed it
            channel, conversation, version = member.split("|")
            if await self.redis.get(key("ver", channel, conversation)) != version:
                continue  # a newer message rescheduled this conversation
            buffer = key("buf", channel, conversation)
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.lrange(buffer, 0, -1)
                pipe.delete(buffer)
                raw, _ = await pipe.execute()
            if raw:
                batches.append(ConversationBatch(channel, conversation, [json.loads(item) for item in raw]))
        return batches
