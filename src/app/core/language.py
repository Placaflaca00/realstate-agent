"""The language the bot answers in: "es" (Paraguayan Spanish) or "pt" (Brazilian Portuguese). Set per conversation by
the code, from what the AI or a simple rule read in the client's messages; every text is written by people in both
languages and the code picks one. The AI never translates or writes a reply."""
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

LANGUAGES = ("es", "pt")
_current: ContextVar[str] = ContextVar("language", default="es")


def language() -> str:
    return _current.get()


def pick(es: str, pt: str) -> str:
    """The text in the language of the conversation being handled."""
    return pt if _current.get() == "pt" else es


def set_language(value: str | None) -> None:
    """Switch the conversation being handled (a client who starts writing in the other language)."""
    _current.set(value if value in LANGUAGES else "es")


@contextmanager
def speaking(value: str | None) -> Iterator[None]:
    """Everything built inside is in `value`: replies of a turn, or a message to a client outside a turn (a visit
    confirmed by the agent, a reminder)."""
    token = _current.set(value if value in LANGUAGES else "es")
    try:
        yield
    finally:
        _current.reset(token)


def from_telegram(language_code: str | None) -> str:
    """A new client's language before they write anything clear: their Telegram app's language ("pt-br" -> "pt")."""
    return "pt" if (language_code or "").lower().startswith("pt") else "es"
