import asyncio
import json
from dataclasses import asdict, dataclass

import httpx

from .formatting import plain, telegram_html

API_URL = "https://api.telegram.org"
MAX_DOWNLOAD_BYTES = 8 * 1024 * 1024
MAX_RETRY_WAIT = 10  # seconds: "too many requests" asking to wait longer than this fails instead


class TelegramError(Exception):
    pass


@dataclass(frozen=True)
class TelegramMessage:
    update_id: int
    chat_id: str
    message_id: int
    user_id: str
    name: str | None
    text: str | None  # None for photos without caption, voice notes, stickers...
    photo_file_id: str | None = None
    photo_size: int | None = None
    contact_phone: str | None = None  # only set when the user shared their OWN number
    voice_file_id: str | None = None  # voice note or audio file
    voice_seconds: int | None = None
    language_code: str | None = None  # the language of the sender's Telegram app ("es", "pt-br")
    document_file_id: str | None = None  # a file sent as a document (a brochure in PDF, a Word, a spreadsheet…)
    document_name: str | None = None
    document_mime: str | None = None
    document_size: int | None = None
    latitude: float | None = None  # a location pin they sent (📎 → Ubicación)
    longitude: float | None = None
    reply_to: int | None = None  # the message they replied to (an advisor answering a client's question)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class TelegramCallback:
    """A button press on an inline keyboard."""

    id: str
    user_id: str
    chat_id: str | None
    message_id: int | None
    data: str


def parse_callback(update: dict) -> TelegramCallback | None:
    query = update.get("callback_query")
    if not query or not query.get("data"):
        return None
    message = query.get("message") or {}
    return TelegramCallback(id=query["id"], user_id=str(query["from"]["id"]),
                            chat_id=str(message["chat"]["id"]) if message.get("chat") else None,
                            message_id=message.get("message_id"), data=query["data"])


def parse_update(update: dict) -> TelegramMessage | None:
    message = update.get("message")
    if not message or message.get("chat", {}).get("type") != "private":
        return None  # edits, channel posts and group chats are ignored
    sender = message.get("from", {})
    name = " ".join(part for part in (sender.get("first_name"), sender.get("last_name")) if part) or None
    sizes = message.get("photo") or []  # Telegram sends several resolutions; the last one is the largest
    largest = max(sizes, key=lambda size: size.get("width", 0) * size.get("height", 0)) if sizes else {}
    contact = message.get("contact") or {}
    # A forwarded contact card has someone else's user_id: only accept the sender's own number.
    own_phone = contact.get("phone_number") if contact and str(contact.get("user_id")) == str(sender.get("id")) else None
    voice = message.get("voice") or message.get("audio") or {}
    document = message.get("document") or {}
    location = message.get("location") or {}
    return TelegramMessage(
        update_id=update["update_id"],
        chat_id=str(message["chat"]["id"]),
        message_id=message["message_id"],
        user_id=str(sender.get("id", message["chat"]["id"])),
        name=name,
        text=(message.get("text") or message.get("caption") or "").strip() or None,
        photo_file_id=largest.get("file_id"),
        photo_size=largest.get("file_size"),
        contact_phone=own_phone,
        voice_file_id=voice.get("file_id"),
        voice_seconds=voice.get("duration"),
        language_code=sender.get("language_code"),
        document_file_id=document.get("file_id"),
        document_name=document.get("file_name"),
        document_mime=document.get("mime_type"),
        document_size=document.get("file_size"),
        latitude=location.get("latitude"),
        longitude=location.get("longitude"),
        reply_to=(message.get("reply_to_message") or {}).get("message_id"),
    )


PHOTO_ID = "photo:"  # a photo's file id kept with a document's (a price list sent as a photo): sent on as a photo


def file_ids(sent) -> list[str]:
    """The file id of each photo in what Telegram returned (a message, or an album's messages)."""
    messages = sent if isinstance(sent, list) else [sent]
    return [m["photo"][-1]["file_id"] for m in messages if isinstance(m, dict) and m.get("photo")]


class TelegramClient:
    def __init__(self, token: str, http: httpx.AsyncClient | None = None, base_url: str = API_URL):
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not configured")
        self.base = f"{base_url}/bot{token}"
        self.files = f"{base_url}/file/bot{token}"
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(10, read=40))

    async def _call(self, method: str, files: dict | None = None, _again: bool = True, **params) -> dict | list | bool:
        if files:
            data = {key: json.dumps(value) if isinstance(value, list | dict) else str(value) for key, value in params.items()}
            response = await self.http.post(f"{self.base}/{method}", data=data, files=files)
        else:
            response = await self.http.post(f"{self.base}/{method}", json=params)
        body = response.json()
        wait = (body.get("parameters") or {}).get("retry_after", 0)
        if body.get("error_code") == 429 and _again and wait <= MAX_RETRY_WAIT:
            # Several messages in a row (a page of results): Telegram asks to slow down, once.
            await asyncio.sleep(wait)
            return await self._call(method, files, False, **params)
        if not body.get("ok"):
            raise TelegramError(f"{method} failed: {body.get('error_code')} {body.get('description')}")
        return body["result"]

    async def get_updates(self, offset: int, timeout: int = 25) -> list[dict]:
        return await self._call("getUpdates", offset=offset, timeout=timeout, allowed_updates=["message", "callback_query"])

    async def _rich(self, method: str, field: str, text: str, limit: int, files: dict | None = None, **params):
        """Sends `text` (in `field`) with its bold (channels/formatting.py). If Telegram refuses the HTML, the same
        text goes without it: a message is never lost for its formatting."""
        try:
            return await self._call(method, files=files, **params, **{field: telegram_html(text)[:limit]}, parse_mode="HTML")
        except TelegramError as error:
            if "parse" not in str(error).lower():
                raise
            return await self._call(method, files=files, **params, **{field: plain(text)[:limit]})

    async def send_message(self, chat_id: str, text: str, buttons: list[tuple[str, str]] | None = None) -> dict:
        """`buttons` are (label, callback_data) pairs, one per row."""
        params: dict = {"chat_id": chat_id}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": label, "callback_data": data}] for label, data in buttons]}
        return await self._rich("sendMessage", "text", text, 4096, **params)

    async def ask_for_reply(self, chat_id: str, text: str, placeholder: str = "") -> dict:
        """A message whose answer Telegram opens as a reply to it (the advisor answering a client's question)."""
        markup = {"force_reply": True} | ({"input_field_placeholder": placeholder[:64]} if placeholder else {})
        return await self._rich("sendMessage", "text", text, 4096, chat_id=chat_id, reply_markup=markup)

    async def ask_for_contact(self, chat_id: str, text: str, button: str = "📱 Compartir mi número") -> dict:
        """Shows Telegram's native 'share my phone number' button; nothing is shared unless the user taps it."""
        keyboard = {"keyboard": [[{"text": button, "request_contact": True}]],
                    "one_time_keyboard": True, "resize_keyboard": True}
        return await self._rich("sendMessage", "text", text, 4096, chat_id=chat_id, reply_markup=keyboard)

    async def send_and_hide_keyboard(self, chat_id: str, text: str) -> dict:
        return await self._rich("sendMessage", "text", text, 4096, chat_id=chat_id, reply_markup={"remove_keyboard": True})

    async def delete_message(self, chat_id: str, message_id: int) -> None:
        """A bot may delete what a client sent it in a private chat (the "/start" of a website button)."""
        await self._call("deleteMessage", chat_id=chat_id, message_id=message_id)

    async def answer_callback(self, callback_id: str, text: str) -> None:
        await self._call("answerCallbackQuery", callback_query_id=callback_id, text=text[:200])

    async def edit_message(self, chat_id: str, message_id: int, text: str) -> None:
        """Replaces the text and removes the buttons, so a confirmation can't be pressed twice."""
        await self._rich("editMessageText", "text", text, 4096, chat_id=chat_id, message_id=message_id)

    async def send_typing(self, chat_id: str) -> None:
        await self._call("sendChatAction", chat_id=chat_id, action="typing")

    async def send_photos(self, chat_id: str, photos: list[tuple[str, bytes | str]], caption: str | None = None
                          ) -> list[str]:
        """1-10 photos, each (filename, bytes) to upload or (filename, file id) one Telegram already has; several go as
        one album, with `caption` under them. Returns the file id of each photo sent, to send it again without
        uploading it."""
        photos = photos[:10]
        if not photos:
            return []
        files = {f"p{i}": (name, content) for i, (name, content) in enumerate(photos) if isinstance(content, bytes)}
        if len(photos) == 1:
            name, content = photos[0]
            upload, params = ({"photo": (name, content)}, {}) if files else (None, {"photo": content})
            if caption:
                sent = await self._rich("sendPhoto", "caption", caption, 1024, files=upload, chat_id=chat_id, **params)
            else:
                sent = await self._call("sendPhoto", files=upload, chat_id=chat_id, **params)
            return file_ids(sent)
        media = [{"type": "photo", "media": content if isinstance(content, str) else f"attach://p{i}"}
                 for i, (_, content) in enumerate(photos)]
        if caption:
            media[0]["caption"], media[0]["parse_mode"] = telegram_html(caption)[:1024], "HTML"
        try:
            sent = await self._call("sendMediaGroup", files=files or None, chat_id=chat_id, media=media)
        except TelegramError as error:
            if not caption or "parse" not in str(error).lower():
                raise
            media[0]["caption"] = plain(caption)[:1024]
            del media[0]["parse_mode"]
            sent = await self._call("sendMediaGroup", files=files or None, chat_id=chat_id, media=media)
        return file_ids(sent)

    async def send_venue(self, chat_id: str, latitude: float, longitude: float, title: str, address: str) -> dict:
        """A map pin with its name and address under it."""
        return await self._call("sendVenue", chat_id=chat_id, latitude=latitude, longitude=longitude, title=title[:256],
                                address=address[:256])

    async def send_document(self, chat_id: str, file_id: str, caption: str | None = None) -> dict:
        """A file Telegram already has (one a client sent), sent on by its id: nothing is downloaded or uploaded, so
        it works for files of any size. A photo's id comes as "photo:<id>" (a price list sent as a photo)."""
        method, params = ("sendPhoto", {"chat_id": chat_id, "photo": file_id.removeprefix(PHOTO_ID)}) \
            if file_id.startswith(PHOTO_ID) else ("sendDocument", {"chat_id": chat_id, "document": file_id})
        if caption:
            return await self._rich(method, "caption", caption, 1024, **params)
        return await self._call(method, **params)

    async def copy_message(self, chat_id: str, from_chat_id: str, message_id: int) -> dict:
        """The same message (a photo, a PDF, an audio) in another chat, without "forwarded from"."""
        return await self._call("copyMessage", chat_id=chat_id, from_chat_id=from_chat_id, message_id=message_id)

    async def download_photo(self, file_id: str) -> bytes:
        return await self.download_file(file_id)

    async def download_file(self, file_id: str, max_bytes: int = MAX_DOWNLOAD_BYTES) -> bytes:
        info = await self._call("getFile", file_id=file_id)
        if info.get("file_size", 0) > max_bytes:
            raise TelegramError("file too large")
        response = await self.http.get(f"{self.files}/{info['file_path']}")
        if response.status_code != 200 or len(response.content) > max_bytes:
            raise TelegramError(f"download failed ({response.status_code})")
        return response.content

    async def webhook_url(self) -> str:
        return (await self._call("getWebhookInfo")).get("url", "")
