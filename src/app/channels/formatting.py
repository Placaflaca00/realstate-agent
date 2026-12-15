"""Bold in replies. The code marks what matters with **double asterisks** (a listing's name, its price); each channel
shows it its own way: Telegram as HTML <b>, plain text without the marks. Prices, areas and the advisor's name are
made bold on their own as well, also in what the AI wrote, so the key data stands out in every message."""
import html
import re

from ..core.config import settings

MARKED = re.compile(r"\*\*(.+?)\*\*", re.DOTALL)
PRICE = r"(?:[Dd]esde )?(?:USD|Gs\.|R\$) ?\d{1,3}(?:\.\d{3})*(?:,\d+)?(?: / m[eê]s)?"
AREA = r"\b\d+(?:,\d+)?(?: a \d+(?:,\d+)?)? m²"


def plain(text: str) -> str:
    """The text without the marks (a channel without bold, or Telegram refusing the HTML)."""
    return MARKED.sub(r"\1", text).replace("**", "")


def _auto(segment: str) -> str:
    names = [re.escape(html.escape(settings.advisor_name, quote=False))] if settings.advisor_name else []
    pattern = re.compile("|".join([PRICE, AREA, *names]))
    return pattern.sub(lambda m: f"<b>{m.group(0)}</b>", html.escape(segment.replace("**", ""), quote=False))


def telegram_html(text: str) -> str:
    """For Telegram's parse_mode=HTML: everything escaped, the marked parts and the key data in <b>."""
    parts, last = [], 0
    for match in MARKED.finditer(text):
        parts.append(_auto(text[last:match.start()]))
        parts.append(f"<b>{html.escape(match.group(1), quote=False)}</b>")
        last = match.end()
    parts.append(_auto(text[last:]))
    return "".join(parts)


def _auto_whatsapp(segment: str) -> str:
    names = [re.escape(settings.advisor_name)] if settings.advisor_name else []
    pattern = re.compile("|".join([PRICE, AREA, *names]))
    return pattern.sub(lambda m: f"*{m.group(0)}*", segment.replace("**", ""))


def whatsapp_text(text: str) -> str:
    """For WhatsApp, whose bold is *one asterisk*: the marked parts and the key data in it."""
    parts, last = [], 0
    for match in MARKED.finditer(text):
        parts.append(_auto_whatsapp(text[last:match.start()]))
        parts.append(f"*{match.group(1)}*")
        last = match.end()
    parts.append(_auto_whatsapp(text[last:]))
    return "".join(parts)
