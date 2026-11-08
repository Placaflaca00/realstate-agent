from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import ExponentialBackoff
from redis.exceptions import ConnectionError, TimeoutError

from .config import settings


def create_redis() -> Redis:
    # Redis lives on the Raspberry Pi over Tailscale; connections drop when the Mac sleeps or the network changes.
    return Redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=10, socket_keepalive=True,
                          health_check_interval=30, retry=Retry(ExponentialBackoff(cap=10, base=0.5), retries=5),
                          retry_on_error=[ConnectionError, TimeoutError])


def key(*parts: object) -> str:
    return ":".join([settings.redis_prefix, *(str(part) for part in parts)])
