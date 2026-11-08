"""Step 1 of a turn: what does the client want? Obvious messages are read by code; the rest by the AI, which can only
fill in the Understanding form (it has no field for a reply, so it cannot answer from memory)."""
import logging
import re
from pathlib import Path

from ..ai.providers import LLMProvider
from ..ai.schemas import Understanding
from .facts import code_in_text

logger = logging.getLogger(__name__)

PROMPT = (Path(__file__).resolve().parents[1] / "ai" / "prompts" / "understand.md").read_text(encoding="utf-8")
HISTORY_MESSAGES = 6

_GREETING_WORDS = r"(hola|holaa+|buenas|buen d[ií]a|buenos d[ií]as|buenas tardes|buenas noches|hey|qu[eé] tal|c[oó]mo (est[aá]s|and[aá]s|va))"
GREETING = re.compile(rf"^\W*{_GREETING_WORDS}([\s,.!¡¿?]+{_GREETING_WORDS})*\W*$", re.IGNORECASE)
_THANKS_WORDS = r"(muchas gracias|mil gracias|gracias|chau|adi[oó]s|nos vemos|hasta luego|buenísimo|genial)"
THANKS = re.compile(rf"^\W*{_THANKS_WORDS}([\s,.!]+{_THANKS_WORDS})*\W*$", re.IGNORECASE)
# Only a plain yes/no: "sí, pero en Luque" is a new request, not an answer.
_YES = (r"(s[ií]+|sip|dale|ok(ey)?|okay|bueno|claro|por favor|de una|perfecto|obvio|me parece bien|porfa|est[aá] bien|ya|"
        r"listo|joya|sale|vamos|de acuerdo|👍)")
YES = re.compile(rf"^\W*{_YES}([\s,.!]+{_YES})*\W*$", re.IGNORECASE)
NO = re.compile(r"^\W*(no|nop|nope|nah|nah[aá]niri|no gracias|no, gracias|por ahora no|todav[ií]a no|mejor no)\W*$",
                re.IGNORECASE)
# "no tengo", "no la tenemos todavía", "não tenho": the price list (or brochure) the bot asked for.
NO_HAVE = re.compile(r"^\W*(no[\s,.!]+)?(no|n[aã]o)\s+(la |lo |las |los |a |o )?"
                     r"(tengo|tenemos|hay|tiene|tienen|tenho|temos|tem)\b[\w\s,.!áéíóúãõç]{0,40}$", re.IGNORECASE)
CHOICE = re.compile(r"^\W*(la |el |opci[oó]n |n[uú]mero |a |o |op[cç][aã]o )?(\d{1,2})\W*$", re.IGNORECASE)
# The same plain messages in Portuguese. Words only Portuguese uses also say the client writes in it.
_GREETING_PT = r"(oi+|ol[aá]|bom dia|boa tarde|boa noite|tudo bem|tudo bom|e a[ií])"
GREETING_PT = re.compile(rf"^\W*{_GREETING_PT}([\s,.!?]+{_GREETING_PT})*\W*$", re.IGNORECASE)
_THANKS_PT = r"(muito obrigad[oa]|obrigad[oa]|obg|valeu|tchau|at[eé] logo|at[eé] mais)"
THANKS_PT = re.compile(rf"^\W*{_THANKS_PT}([\s,.!]+{_THANKS_PT})*\W*$", re.IGNORECASE)
_YES_PT = r"(sim|pode ser|pode|beleza|blz|isso|com certeza|quero|por favor|fechado|combinado|t[aá] bom|ok|claro|👍)"
YES_PT = re.compile(rf"^\W*{_YES_PT}([\s,.!]+{_YES_PT})*\W*$", re.IGNORECASE)
NO_PT = re.compile(r"^\W*(n[aã]o|n[aã]o,? obrigad[oa]|agora n[aã]o|ainda n[aã]o|melhor n[aã]o)\W*$", re.IGNORECASE)
PORTUGUESE_ONLY = re.compile(r"\b(oi+|ol[aá]|bom dia|boa tarde|boa noite|tudo|obrigad[oa]|obg|valeu|tchau|sim|"
                             r"pode|beleza|blz|isso|quero|fechado|combinado|t[aá] bom|n[aã]o|agora|ainda|at[eé]|"
                             r"op[cç][aã]o)\b", re.IGNORECASE)


CHOOSING_FOR = {"ver_propiedad", "fotos", "descartar", "pregunta_propiedad", "agendar_visita"}


def shortcut(text: str, asked: str | None, choosing_for: str | None = None, question: str | None = None) -> Understanding | None:
    """Messages whose meaning does not need an AI. Faster, free, and cannot be misread. `asked` is what the bot asked
    in its previous message (see DialogueState.pending); when it asked which listing, `choosing_for` is what the client
    wanted to do with it ("fotos" -> "2" means photos of the second one) and `question` their question, if any."""
    clean = text.strip()
    understood = _plain(clean, asked, choosing_for, question)
    if understood and PORTUGUESE_ONLY.search(clean):
        understood.idioma = "pt"  # "sim", "obrigado", "oi": replies switch to Portuguese
    return understood


def _plain(clean: str, asked: str | None, choosing_for: str | None, question: str | None) -> Understanding | None:
    if asked in {"ofrecer_asesor", "elegir_horario", "elegir_propiedad", "ofrecer_zonas", "elegir_zona",
                 "ver_descartadas", "ofrecer_mas", "ofrecer_parecidas", "permiso_recomendaciones", "ofrecer_fotos",
                 "ofrecer_visita", "lista_precios", "brochure"} and (
            YES.match(clean) or YES_PT.match(clean)):
        return Understanding(intent="afirmacion")
    if asked and (NO.match(clean) or NO_PT.match(clean)):
        return Understanding(intent="negacion")
    if asked in {"lista_precios", "brochure"} and NO_HAVE.match(clean):
        return Understanding(intent="negacion")
    if (choice := CHOICE.match(clean)) and asked in {"elegir_horario", "elegir_propiedad", "elegir_zona"}:
        number = int(choice.group(2))
        if asked == "elegir_horario":
            return Understanding(intent="agendar_visita", opcion_horario=number)
        if asked == "elegir_zona":
            return Understanding(intent="buscar", opcion_zona=number)
        intent = choosing_for if choosing_for in CHOOSING_FOR else "ver_propiedad"
        return Understanding(intent=intent, posicion=number, pregunta=question if intent == "pregunta_propiedad" else None)
    if GREETING.match(clean) or GREETING_PT.match(clean):
        return Understanding(intent="saludo")
    if THANKS.match(clean) or THANKS_PT.match(clean):
        return Understanding(intent="agradecimiento")
    code = code_in_text(clean)
    if code and len(clean) <= len(code) + 6:  # the message is just a code ("PROP 002", "prop-2?")
        return Understanding(intent="ver_propiedad", codigo=code)
    return None


class Interpreter:
    def __init__(self, llm: LLMProvider | None):
        self.llm = llm

    async def read(self, text: str, asked: str | None, context: dict, history: list[dict],
                   choosing_for: str | None = None, question: str | None = None) -> Understanding:
        """Raises LLMError when the AI is needed and fails."""
        if quick := shortcut(text, asked, choosing_for, question):
            return quick
        recent = [*history[-HISTORY_MESSAGES:], {"role": "user", "content": text}]
        understanding = await self.llm.structured(PROMPT, context, recent, Understanding)
        if code := code_in_text(text):
            understanding.codigo = code  # a code the client typed beats any guess
        return understanding
