"""Step 1 of a turn: what does the client want? Obvious messages are read by code; the rest by the AI, which can only
fill in the Understanding form (it has no field for a reply, so it cannot answer from memory)."""
import logging
import re
from pathlib import Path

from ..ai.providers import LLMProvider
from ..ai.schemas import Understanding
from ..services.property_search import fold
from .facts import code_in_text, has_criteria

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
# Asking for the catalog (the website) and nothing else: "dame el catálogo", "quiero ver el catálogo", "pasame nomás el
# link", "¿tenés página web?", "quero ver o catálogo". Read on folded text (no accents). "El catálogo de Lapachos" is not.
_HELLO = (r"(hola|holis|buenas( tardes| noches)?|buen dia|buenos dias|oi|ola|bom dia|boa (tarde|noite))"
          r"(\W+(que tal|como (estas|andas|va)|todo bien|tudo bem))?")
_JUST = r"(nomas|solo|solamente|entonces|ya|de nuevo|denuevo|otra vez|de vuelta|so|de novo|novamente)"
CATALOG = re.compile(
    rf"^\W*({_HELLO}\W+)?({_JUST}\s+)?"
    r"((quiero|quisiera|queria|me gustaria|puedo|podes|podrias|puedes|necesito|quero|queria|gostaria de|preciso|posso|pode)"
    r"(\s+(ver|tener|mirar|recibir|darme|mandarme|pasarme|enviarme|mostrarme|compartirme|me (dar|mandar|passar|enviar|mostrar)))?"
    r"|dame|mostrame|muestrame|pasame|mandame|enviame|compartime|pasa|manda|envia|ver|a ver"
    r"|me (das|darias|pasas|mandas|envias|mostras|compartis|da|de|manda|mande|passa|passe|mostra|mostre|envia|envie)"
    r"|tenes|tienen|tienes|tem|voces? tem|hay|donde (veo|esta|vejo|fica))?\s*"
    rf"({_JUST}\s+)?(el |la |un |una |tu |su |todo el |o |a |um |uma |do |da |seu |sua )?"
    r"(catalogo|pagina( web)?|sitio( web)?|site|web|link|enlace)"
    r"( (completo|de (las |los |os )?(propiedades|imoveis)|web|con todo))?"
    rf"(\W+({_JUST}|por favor|porfa|porfavor|pf|pls|gracias|obrigad[oa]))*\W*$")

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
    # After results ("¿Cuál te interesa? Decime el número", maybe "¿querés ver más?") a number is one of them.
    if (choice := CHOICE.match(clean)) and asked in {"elegir_horario", "elegir_propiedad", "elegir_zona", "ofrecer_mas",
                                                     "ofrecer_zonas"}:
        number = int(choice.group(2))
        if asked == "elegir_horario":
            return Understanding(intent="agendar_visita", opcion_horario=number)
        if asked == "elegir_zona":
            return Understanding(intent="buscar", opcion_zona=number)
        intent = choosing_for if asked == "elegir_propiedad" and choosing_for in CHOOSING_FOR else "ver_propiedad"
        return Understanding(intent=intent, posicion=number, pregunta=question if intent == "pregunta_propiedad" else None)
    if GREETING.match(clean) or GREETING_PT.match(clean):
        return Understanding(intent="saludo")
    if CATALOG.match(fold(clean)):
        return Understanding(intent="consulta", tema="sitio_web")
    if THANKS.match(clean) or THANKS_PT.match(clean):
        return Understanding(intent="agradecimiento")
    code = code_in_text(clean)
    if code and len(clean) <= len(code) + 6:  # the message is just a code ("PROP 002", "prop-2?")
        return Understanding(intent="ver_propiedad", codigo=code)
    return None


# What may go around a building's name in a message that only names it ("el de Lapachos", "y la torre 47th?").
NAME_FILLER = re.compile(r"\b(y|el|la|los|las|lo|de|del|en|ese|esa|edificio|torre|proyecto|me interesa|quiero ver|"
                         r"mostrame|ver|o|a|do|da|predio|quero ver|me mostra)\b|[^\w\s]")
# Words of a building's name that do not tell it apart ("Torre", "Plaza"): naming it takes one of the others.
GENERIC_NAME_WORDS = {"torre", "tower", "edificio", "building", "plaza", "residencial", "residence", "residential",
                      "aires", "condominio", "park", "parque", "the", "los", "las", "del"}


def names_building(name: str, text: str) -> bool:
    """The client's words (folded) name this building: one of its own words ("lapachos", "boqueron", "47th" or "47")."""
    for word in re.findall(r"[a-z0-9]+", fold(name)):
        if word in GENERIC_NAME_WORDS or (len(word) < 4 and not any(ch.isdigit() for ch in word)):
            continue
        number = re.match(r"\d+", word)
        forms = [word, number.group()] if number and number.group() != word else [word]
        if re.search(rf"\b({'|'.join(map(re.escape, forms))})\b", text):
            return True
    return False


def named_option(text: str, context: dict) -> Understanding | None:
    """A short message that only names one building of the last results ("Lapachos", "el de Boquerón"): open it, by
    its position; with a building open, another one ("¿y el 47th Tower?") by its name (the policy finds it).
    The rest of the message must be filler: "fotos de Lapachos" or "¿Lapachos tiene cochera?" go to the AI."""
    words = NAME_FILLER.sub(" ", fold(text)).split()
    if not words or len(text) > 40:
        return None

    def named(name: str) -> bool:
        return all(re.search(rf"\b{re.escape(word)}", fold(name)) for word in words)

    found = [item["posicion"] for item in context.get("ultima_lista", []) if item.get("edificio") and named(item["edificio"])]
    # The policy finds another one by its name (DialogueManager._named_building): it must take the same words.
    others = [name for name in context.get("otros_edificios", []) if named(name) and names_building(name, fold(text))]
    if len(found) + len(others) != 1:
        return None
    return Understanding(intent="ver_propiedad", posicion=found[0] if found else None)


class Interpreter:
    def __init__(self, llm: LLMProvider | None):
        self.llm = llm

    async def read(self, text: str, asked: str | None, context: dict, history: list[dict],
                   choosing_for: str | None = None, question: str | None = None) -> Understanding:
        """Raises LLMError when the AI is needed and fails."""
        if quick := shortcut(text, asked, choosing_for, question):
            return quick
        if named := named_option(text, context):
            return named
        recent = [*history[-HISTORY_MESSAGES:], {"role": "user", "content": text}]
        understanding = await self.llm.structured(PROMPT, context, recent, Understanding)
        if code := code_in_text(text):
            understanding.codigo = code  # a code the client typed beats any guess
        if (understanding.intent in {"buscar", "panorama"} and not has_criteria(understanding.filtros)
                and re.search(r"\bcatalogo\b", fold(text))):
            # They asked for the catalog in other words and said nothing to search by: they get it, not questions.
            understanding = Understanding(intent="consulta", tema="sitio_web", idioma=understanding.idioma)
        return understanding
