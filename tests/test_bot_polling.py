import asyncio

from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.redis import key
from app.workers import telegram_bot

UPDATE = {"update_id": 10, "message": {"message_id": 1, "chat": {"id": 7, "type": "private"}, "from": {"id": 7}, "text": "hola"}}


class FakeTelegram:
    async def get_updates(self, offset, timeout=25):
        await asyncio.sleep(0)
        return [UPDATE] if offset <= 10 else []


class FlakyQueue:
    """First push fails like the Pi's Redis dropping the connection; later pushes succeed."""

    def __init__(self):
        self.failures_left, self.pushed = 1, []

    async def push(self, channel, conversation, message):
        if self.failures_left:
            self.failures_left -= 1
            raise RedisConnectionError("Connection reset by peer")
        self.pushed.append((channel, conversation, message["text"]))


async def test_polling_survives_a_redis_drop_without_losing_the_message(redis, monkeypatch):
    real_sleep = asyncio.sleep
    monkeypatch.setattr(telegram_bot.asyncio, "sleep", lambda _seconds: real_sleep(0))
    queue = FlakyQueue()

    task = asyncio.create_task(telegram_bot.poll(FakeTelegram(), queue, redis))
    for _ in range(200):
        if queue.pushed:
            break
        await real_sleep(0.005)
    task.cancel()

    assert queue.pushed == [("telegram", "7", "hola")]
    assert await redis.get(key("telegram", "offset")) == "11"


class DownQueue:
    """The Pi's Redis unreachable for a while: every read of the queue fails, then it comes back."""

    def __init__(self, failures):
        self.failures_left, self.reads = failures, 0

    async def take_due(self):
        self.reads += 1
        if self.failures_left:
            self.failures_left -= 1
            raise RedisConnectionError("Error 60 connecting to 100.64.0.2:6379. Operation timed out.")
        return []


async def test_while_redis_is_down_the_worker_waits_and_logs_one_line_not_a_traceback(monkeypatch, caplog):
    real_sleep, waits = asyncio.sleep, []

    async def sleep(seconds):
        waits.append(seconds)
        await real_sleep(0)

    monkeypatch.setattr(telegram_bot.asyncio, "sleep", sleep)
    queue = DownQueue(failures=3)

    task = asyncio.create_task(telegram_bot.work(None, queue))
    for _ in range(200):
        if queue.reads > 3:
            break
        await real_sleep(0.005)
    task.cancel()

    down = [record for record in caplog.records if record.name == "telegram_bot"]
    assert len(down) == 3 and all(record.levelname == "WARNING" and not record.exc_info for record in down)
    assert waits[:2] == [3, 0.5]  # it waits before reading again
