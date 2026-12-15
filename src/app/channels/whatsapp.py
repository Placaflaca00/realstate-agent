"""WhatsApp (Meta's Cloud API): what a turn sends, as the API's messages. Not connected yet: the webhook and the sending
come with the agency's WhatsApp Business number. The turn is the one Telegram gets (services/conversation.py
TurnResult); only how it looks changes:
- a result's card goes as ONE image, its main photo, with the card as its caption. WhatsApp has no albums, and three
  images per result would bury the chat: fewer images read better;
- a map pin goes as a location message;
- the photos a client asks for ("mandame fotos de la pileta") go one image each, MAX_PHOTOS at most;
- no buttons: the client answers with the number or the name of a result, as on Telegram."""
from collections.abc import Callable

from ..core.config import settings
from ..dialogue.cards import Card
from ..dialogue.facts import Pin
from .formatting import plain, whatsapp_text

CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096
MAX_PHOTOS = 6


def public_link(url: str) -> str:
    """A photo's address for WhatsApp to fetch it (the API serves /photos/ on the public site)."""
    return url if url.startswith("http") else settings.public_website_url.rstrip("/") + url


def _message(to: str, kind: str, body: dict) -> dict:
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": kind, kind: body}


def text_message(to: str, text: str) -> dict:
    return _message(to, "text", {"preview_url": False, "body": whatsapp_text(text)[:TEXT_LIMIT]})


def image_message(to: str, link: str, caption: str | None = None) -> dict:
    return _message(to, "image", {"link": link} | ({"caption": whatsapp_text(caption)[:CAPTION_LIMIT]} if caption else {}))


def location_message(to: str, pin: Pin) -> dict:
    return _message(to, "location", {"latitude": pin.latitude, "longitude": pin.longitude, "name": pin.name,
                                     "address": pin.address})


def with_photo(to: str, photo: str | None, text: str, link: Callable[[str], str]) -> list[dict]:
    """A text under its photo when it fits a caption; else the photo, then the text."""
    if photo is None:
        return [text_message(to, text)]
    if len(plain(text)) <= CAPTION_LIMIT:
        return [image_message(to, link(photo), text)]
    return [image_message(to, link(photo)), text_message(to, text)]


def turn_messages(to: str, result, link: Callable[[str], str] = public_link) -> list[dict]:
    """The messages of one turn, in the order they go: the reply (under the listing's photo when it came from the
    website), one per card, the closing question, then the photos asked for."""
    messages = []
    if result.reply:
        messages += with_photo(to, result.card_photo, result.reply, link)
    for card in result.cards:
        if isinstance(card, Pin):
            messages.append(location_message(to, card))
        elif isinstance(card, Card):
            messages += with_photo(to, card.photos[0] if card.photos else None, card.text, link)
    if result.closing:
        messages.append(text_message(to, result.closing))
    messages += [image_message(to, link(url)) for url in result.photos[:MAX_PHOTOS]]
    return messages
