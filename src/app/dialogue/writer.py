"""Step 4 of a turn: the reply. The code already wrote a correct reply from a template; the AI may reword it to sound
natural. The rewording is checked against the template and the data, and if it changes any fact, promises something,
apologizes for earlier messages, or drops a listing, the template is sent instead."""
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..ai.providers import LLMError, LLMProvider
from ..ai.schemas import WrittenReply
from ..core.language import language
from .texts import texts

logger = logging.getLogger(__name__)

PROMPT = (Path(__file__).resolve().parents[1] / "ai" / "prompts" / "write.md").read_text(encoding="utf-8")

CODE = re.compile(r"\b[A-Z]{2,}-\d{2,}\b")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
URL = re.compile(r"https?://\S+")
# Phrases the AI must not add on its own, in Spanish and Portuguese: each one was seen live, or would mislead.
NOT_ON_ITS_OWN = {
    "promesa": re.compile(r"\b(dame un (segundo|momento)|un momento|ya (te )?(busco|consulto|reviso|aviso|confirmo)|"
                          r"voy a (buscar|consultar|revisar|averiguar|verificar|chequear|ver)|"
                          r"d[eé]jame (buscar|ver|consultar|revisar)|en breve|enseguida|te (aviso|confirmo) |"
                          r"um (momento|minuto|segundo)|j[aá] (te )?(busco|consulto|verifico|aviso|confirmo)|"
                          r"vou (buscar|consultar|verificar|checar|ver|perguntar)|deixa eu|em breve|te (aviso|confirmo) )",
                          re.IGNORECASE),
    "disculpa": re.compile(r"\b(me equivoqu[eé]|correg|corrijo|disculp|perd[oó]n|no (lo|la|los|las) tom(es|en) en cuenta|"
                           r"me enganei|corrig|desculp|perd[aã]o)", re.IGNORECASE),
    "estado": re.compile(r"\b(vendid[ao]s?|interesad[ao]s|otros? clientes?|se vendi[oó]|interessad[ao]s|"
                         r"outros? clientes?|foi vendid[ao])\b", re.IGNORECASE),
    # prices are copied, never spelled
    "monto_en_letras": re.compile(r"\b(mil|mill[oó]n(es)?|lucas?|milh[aã]o|milh[oõ]es)\b", re.IGNORECASE),
}
# "dos opciones" is fine when the data says 2 options; "cinco dormitorios" is not when it says 4.
WORD_NUMBERS = {"dos": "2", "tres": "3", "cuatro": "4", "cinco": "5", "seis": "6", "siete": "7", "ocho": "8",
                "nueve": "9", "diez": "10", "once": "11", "doce": "12", "quince": "15", "veinte": "20", "treinta": "30",
                "cuarenta": "40", "cincuenta": "50", "cien": "100",
                "dois": "2", "duas": "2", "três": "3", "quatro": "4", "sete": "7", "oito": "8", "nove": "9",
                "dez": "10", "onze": "11", "doze": "12", "quinze": "15", "vinte": "20", "trinta": "30",
                "quarenta": "40", "cinquenta": "50", "cem": "100"}
WORD = re.compile(r"[a-záéíóúñãõâêôçà]+", re.IGNORECASE)


@dataclass
class Draft:
    """A reply decided by the code: `text` is final and correct; `facts` are the database data it was built from."""

    kind: str
    text: str
    facts: dict = field(default_factory=dict)
    rephrase: bool = True       # the AI may reword it
    must_keep: list[str] = field(default_factory=list)  # codes that must still be in a reworded reply
    question: str | None = None  # for kind "respuesta_pregunta": the AI answers it from `facts`
    note: str | None = None      # added after the reply as is, never reworded: a reminder the client must read
    unanswered: bool = False     # set by the writer: the data does not answer `question` (an agent is offered)


def numbers(text: str) -> set[str]:
    """ "USD 1.200.000", "09:00" and "13/10" -> {"1200000", "9", "0", "13", "10"} (separators and leading zeros removed)."""
    found = set()
    for token in NUMBER.findall(text):
        found.add(re.sub(r"[.,]", "", token).lstrip("0") or "0")
        for part in re.split(r"[.,]", token):  # "70,5" may be written "70.5", and "1.411,73" partially
            found.add(part.lstrip("0") or "0")
    return found


def problems(candidate: str, draft: Draft) -> list[str]:
    """Why a reworded reply cannot be sent (empty list = it can)."""
    issues = []
    reference = draft.text + "\n" + json.dumps(draft.facts, ensure_ascii=False, default=str)
    if not candidate.strip():
        return ["vacía"]
    if len(candidate) > max(len(draft.text) * 1.6 + 200, 500):
        issues.append("demasiado larga")
    invented_codes = set(CODE.findall(candidate)) - set(CODE.findall(reference))
    if invented_codes:
        issues.append(f"códigos que no están en los datos: {sorted(invented_codes)}")
    missing = [code for code in draft.must_keep if code not in candidate]
    if missing:
        issues.append(f"faltan propiedades: {missing}")
    reference_numbers = numbers(reference)
    invented_numbers = numbers(candidate) - reference_numbers
    if invented_numbers:
        issues.append(f"números que no están en los datos: {sorted(invented_numbers)}")
    reference_words = {word.lower() for word in WORD.findall(reference)}
    spelled = {word.lower() for word in WORD.findall(candidate) if word.lower() in WORD_NUMBERS}
    invented_words = sorted(w for w in spelled if WORD_NUMBERS[w] not in reference_numbers and w not in reference_words)
    if invented_words:
        issues.append(f"números en letras que no están en los datos: {invented_words}")
    if set(URL.findall(candidate)) - set(URL.findall(reference)):
        issues.append("enlaces nuevos")
    for name, pattern in NOT_ON_ITS_OWN.items():
        if pattern.search(candidate) and not pattern.search(draft.text):
            issues.append(name)
    return issues


class Writer:
    def __init__(self, llm: LLMProvider | None, enabled: bool = True):
        self.llm, self.enabled = llm, enabled

    async def write(self, draft: Draft, client_message: str, opening: bool) -> tuple[str, str]:
        """Returns (text to send, how it was written: "ia" | "plantilla" | "plantilla: <reason>")."""
        text, how = await self._write(draft, client_message, opening)
        if draft.question and how != "ia":
            draft.unanswered = True  # the template only lists the data: whether it answers is not known
        if draft.note:
            text += ("\n\n" if "\n" in text else " ") + draft.note
        if draft.unanswered:
            text += "\n\n" + texts.ASK_ADVISOR_QUESTION  # the code offers it; the AI may not promise it
        return text, how

    async def _write(self, draft: Draft, client_message: str, opening: bool) -> tuple[str, str]:
        if not (self.enabled and self.llm and draft.rephrase):
            return draft.text, "plantilla"
        if language() == "pt" and not draft.question:
            # The Portuguese replies are sent as written: the AI only answers a question about a listing's data.
            return draft.text, "plantilla"
        context = {"tipo": draft.kind, "respuesta_base": draft.text, "datos": draft.facts,
                   "mensaje_cliente": client_message[:500], "es_inicio": opening, "idioma": language()}
        if draft.question:
            context["pregunta"] = draft.question
        try:
            written = await self.llm.structured(PROMPT, context, [{"role": "user", "content": "Escribí la respuesta."}],
                                                WrittenReply)
        except LLMError:
            logger.warning("writer failed; sending the template", exc_info=True)
            return draft.text, "plantilla: la IA no respondió"
        found = problems(written.texto, draft)
        if found:
            logger.info("writer rejected (%s): %r", "; ".join(found), written.texto[:300])
            return draft.text, "plantilla: " + "; ".join(found)
        draft.unanswered = bool(draft.question and written.sin_dato)
        return written.texto.strip(), "ia"
