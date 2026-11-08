"""Files over the Bot API's 20 MB: a developer's brochure is often 35–45 MB. The same bot downloads them through
Telegram's own protocol (MTProto, with Telethon), which allows up to 2 GB; nothing changes for the sender. It needs an
app id from my.telegram.org (TELEGRAM_API_ID / TELEGRAM_API_HASH). Without it, those files reach the advisor unread.

It only downloads: it never sends, and it gets no updates (the bot keeps polling the Bot API as always). The message is
looked up by its id, the same one the Bot API gave, so no other id has to be kept."""
import asyncio
import logging
from pathlib import Path

from telethon import TelegramClient as MTProtoClient
from telethon.errors import RPCError

from ..core.config import settings

logger = logging.getLogger(__name__)
logging.getLogger("telethon").setLevel(logging.WARNING)

ROOT = Path(__file__).resolve().parents[3]
DOWNLOAD_SECONDS = 300


class LargeFileError(Exception):
    """The file could not be downloaded (not found, too large, Telegram refused it, the network failed)."""


class LargeFiles:
    def __init__(self, api_id: int, api_hash: str, bot_token: str, session: Path):
        self.api_id, self.api_hash, self.bot_token, self.session = api_id, api_hash, bot_token, session
        self.client: MTProtoClient | None = None
        self.lock = asyncio.Lock()  # one download at a time: each one is held in memory until it is stored

    @classmethod
    def from_settings(cls) -> "LargeFiles | None":
        if not (settings.telegram_api_id.strip().isdigit() and settings.telegram_api_hash.strip()
                and settings.telegram_bot_token):
            return None
        session = Path(settings.telegram_session)
        return cls(int(settings.telegram_api_id), settings.telegram_api_hash.strip(), settings.telegram_bot_token,
                   session if session.is_absolute() else ROOT / session)

    async def _connected(self) -> MTProtoClient:
        if self.client is None or not self.client.is_connected():
            self.session.parent.mkdir(parents=True, exist_ok=True)
            self.client = MTProtoClient(str(self.session), self.api_id, self.api_hash, receive_updates=False)
            await self.client.start(bot_token=self.bot_token)  # logs in once; the session file keeps it
        return self.client

    async def download(self, chat_id: str, message_id: int, max_bytes: int) -> bytes:
        async with self.lock:
            try:
                async with asyncio.timeout(DOWNLOAD_SECONDS):
                    client = await self._connected()
                    message = (await client.get_messages(None, ids=[message_id]))[0]
                    if message is None or str(message.chat_id) != str(chat_id) or message.document is None:
                        raise LargeFileError(f"message {message_id} of chat {chat_id} has no file")
                    if message.document.size > max_bytes:
                        raise LargeFileError(f"file of {message.document.size} bytes")
                    data = await client.download_media(message, file=bytes)
            except (RPCError, OSError, TimeoutError, ValueError) as error:
                raise LargeFileError(f"{type(error).__name__}: {error}") from error
        if not data or len(data) > max_bytes:
            raise LargeFileError("empty or too large")
        return data

    async def close(self) -> None:
        if self.client is not None:
            await self.client.disconnect()
