"""Whole conversations against the real AI, the real database and Redis, checked automatically. Run it after changing a
prompt or a dialogue rule, instead of testing by hand in Telegram.

    PYTHONPATH=src uv run python scripts/scenarios.py              # every scenario
    PYTHONPATH=src uv run python scripts/scenarios.py country      # only those whose name contains "country"
    PYTHONPATH=src uv run python scripts/scenarios.py -v           # also print every reply

Each scenario is a new client (its own lead, deleted at the end). There is no calendar here, so a visit request goes to
an agent as a handoff and no event is created; nobody is notified either (notifying is the Telegram worker's job).
Checks look at what the code decided (which reply, which listing codes), not at the AI's wording. They assume the test
data of backups/2026-10-27-datos-de-prueba (scripts/restore_data.sh): the demo listings of scripts/seed_demo.py plus
PROP-001..005, with PROP-004 and PROP-005 en pozo. Update them if the listings change."""
import asyncio
import re
import sys
import time
from dataclasses import dataclass, field

from sqlalchemy import delete, select

from app.ai.providers import build_llm_provider
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.redis import create_redis
from app.models import Handoff, InboundMessage, Lead, LeadSearchCriteria, PropertyInterest, Tenant, Visit
from app.services.conversation import ConversationService
from app.services.google_maps import GoogleMapsClient
from app.services.history import ConversationHistory

CODE = re.compile(r"\b(?:PROP|DEMO)-\d{3}\b")
COUNTRY = {"PROP-001", "PROP-002"}
PARALLEL = 6


@dataclass
class T:
    """One client message and what must be true about the bot's answer."""

    text: str
    plan: str | set[str] | None = None  # the reply the code chose (TurnResult.plan)
    has: set[str] = field(default_factory=set)  # listing codes that must be in the reply
    lacks: set[str] = field(default_factory=set)  # listing codes that must not be in the reply
    says: list[str] = field(default_factory=list)  # text that must be in the reply (lowercase, accents as written)
    not_says: list[str] = field(default_factory=list)
    photos_of: str | None = None  # photos of this listing must be sent


SCENARIOS: dict[str, list[T]] = {
    "country: no quiero más country club (Mohammed, 17/10)": [
        T("Me gustar retomar la busqueda del country club a ver que opciones tenes", "resultados", has=COUNTRY),
        T("a ver la imagen de Prop-002", "fotos", photos_of="PROP-002"),
        T("no quiero mas country club que otras opciones de cuidades tenes", {"panorama", "resultados"}, lacks=COUNTRY,
          not_says=["country club):", "country club, "]),
        T("Mostrame fotos del prop 002.", "fotos", photos_of="PROP-002", says=["ojo"]),
    ],
    "country: fuera del country en la misma ciudad": [
        T("casas en venta en Hernandarias pero fuera del country", {"alternativas", "solo_en_descartadas", "resultados"},
          lacks=COUNTRY),
    ],
    "country: lo descarta y después lo vuelve a pedir": [
        T("busco casa para comprar", "resultados"),
        T("no me muestres nada del country club", "resultados", lacks=COUNTRY),
        T("bueno, mostrame igual las del country", "resultados", has=COUNTRY),
    ],
    "zonas: qué zonas tenés y elige por número": [
        T("hola, en qué zonas tienen propiedades?", "panorama", says=["ciudad del este", "hernandarias", "asunción"]),
        T("2", "resultados"),
    ],
    "zonas: ciudades con casas en venta y elige por nombre": [
        T("en qué ciudades tenés casas en venta?", "panorama", lacks={"DEMO-004", "PROP-004"}),
        T("Encarnación", "resultados", has={"DEMO-007"}),
    ],
    "zonas: barrios dentro de una ciudad": [
        T("qué barrios tenés en Asunción?", "panorama", says=["villa morra", "carmelitas"]),
    ],
    "panorama: tipos y después terrenos": [
        T("qué tipo de propiedades manejan?", "panorama", says=["casas", "terrenos", "departamentos"]),
        T("terrenos", "resultados", has={"DEMO-003", "DEMO-006", "DEMO-009"}),
    ],
    "panorama: precios": [
        T("qué precios manejan más o menos?", "panorama", says=["usd 44.100"]),
    ],
    "panorama: cuántas tienen": [
        T("cuantas propiedades tienen en venta?", "panorama", says=["12 opciones", "1 opción en pozo"]),
    ],
    "excluir tipo: CDE que no sea departamento": [
        T("busco algo para comprar en ciudad del este que no sea departamento", "resultados", has={"PROP-003"},
          lacks={"PROP-004"}),
    ],
    "excluir ciudad con presupuesto": [
        T("algo para comprar hasta 200 mil dolares fuera de asuncion", "resultados", lacks={"DEMO-004", "DEMO-008"},
          says=["4 opciones", "1 opción en pozo"]),
    ],
    "orden: la casa más barata": [
        T("cual es la casa mas barata que tenes para comprar?", "resultados", has={"DEMO-005"}),
    ],
    "más barato: después de ver casas caras": [
        T("casas en venta en Hernandarias o Ciudad del Este", "resultados", has={"PROP-003"}),
        T("no tenés algo más barato?", {"alternativas", "resultados", "sin_resultados"},
          lacks={"PROP-001", "PROP-002", "PROP-003"}),
    ],
    "más dormitorios: de una de 2 a una más grande": [
        T("contame de la DEMO-005", "detalle", has={"DEMO-005"}),
        T("me gusta pero necesito una casa con más piezas", {"resultados", "alternativas"}, lacks={"DEMO-005"}),
    ],
    "descartar: la primera no me gusta": [
        T("casas en el paraná country club", "resultados", has=COUNTRY),
        T("la primera no me gusta", "descartada"),
        T("mostrame de nuevo las casas del country", "resultados"),
    ],
    "de cuál: fotos de la segunda": [
        T("casas en el paraná country club", "resultados", has=COUNTRY),
        T("mandame fotos", "elegir_propiedad"),
        T("2", "fotos"),
    ],
    "moneda: presupuesto en guaraníes para casas en dólares": [
        T("busco casa para comprar hasta 900 millones", {"otra_moneda", "resultados"}),
    ],
    "comodidades: con pileta": [
        T("casa con pileta en san bernardino", "resultados", has={"DEMO-001"}),
    ],
    "superficie: terreno grande": [
        T("busco un terreno de por lo menos una hectárea", "resultados", has={"DEMO-006", "DEMO-009"},
          lacks={"DEMO-003"}),
    ],
    "zona como barrio: Villa Morra": [
        T("tenés algo en villa morra?", "resultados", has={"DEMO-004"}),
    ],
    "zona sin propiedades: Pilar": [
        T("casas en Pilar", {"sin_resultados", "alternativas"}),
    ],
    # ---------- From the catalog of what clients ask (research, 17/10) ----------
    "barrio cerrado: nada de countries": [
        T("busco casa para comprar, nada de barrio cerrado que las expensas son una locura", "resultados", lacks=COUNTRY),
    ],
    "región: algo en Central": [
        T("tienen casas o duplex para comprar en Central?", "resultados", has={"DEMO-005"},
          lacks={"DEMO-001", "DEMO-004", "PROP-003"}),
    ],
    "región: el interior": [
        T("trabajan en el interior?", "panorama", says=["ciudad del este", "encarnación"], not_says=["luque:", "1. asunción"]),
    ],
    "sin X: casa sin pileta": [
        T("casa en venta sin pileta, tengo criaturas chiquitas", "resultados", lacks={"DEMO-001", "DEMO-007", "PROP-001"}),
    ],
    "operación: de comprar a alquilar suelta el presupuesto": [
        T("casa para comprar hasta 150 mil dolares", "resultados", has={"DEMO-005"}),
        T("y en alquiler?", {"sin_resultados", "alternativas", "resultados"}, not_says=["150.000"]),
    ],
    "comparar: cuál me recomendás": [
        T("que tenes en ciudad del este?", "resultados", has={"PROP-003", "PROP-004"}),
        T("cuál me recomendás?", "comparacion", has={"PROP-003", "PROP-004"}),
    ],
    "parecidas: otra como la DEMO-001": [
        T("tenés otra parecida a la DEMO-001?", "parecidas", has={"DEMO-007"}),
    ],
    "parecidas: la que ya no está": [
        T("PROP-005", "no_disponible"),
        T("sí", "parecidas", has={"PROP-004"}),
    ],
    "descartar: ninguna me gusta": [
        T("busco algo para comprar", "resultados"),
        T("no me gustó ninguna", "descartada"),
    ],
    "consulta: comisión y robot": [
        T("cuánto cobran de comisión?", {"consulta_asesor", "consulta"}),
        T("sos un robot?", "consulta", says=["asistente"]),
    ],
    "pregunta sin dato: título": [
        T("la PROP-003 tiene título?", "respuesta_pregunta", says=["asesor?"]),
        T("sí", "asesor"),
    ],
    "dos pedidos: fotos y mascotas": [
        T("pasame fotos de la PROP-002 y decime si acepta mascotas", "fotos", photos_of="PROP-002", says=["mascota"]),
    ],
    "dos pedidos: búsqueda y financiación": [
        T("busco casa en Luque, y tienen financiación?", "resultados", has={"DEMO-005"}, says=["asesor"]),
    ],
    "más grande: después de ver casas": [
        T("casas para comprar hasta 300 mil", "resultados"),
        T("algo más grande", {"resultados", "sin_resultados", "alternativas"}, says=["m² construidos o más"]),
    ],
    "presupuesto: puedo estirar un poco": [
        T("casa para comprar hasta 100 mil dolares", {"sin_resultados", "alternativas"}),
        T("puedo estirar un poco", {"resultados", "alternativas", "sin_resultados"}, says=["usd 120.000"]),
    ],
    "presupuesto aproximado": [
        T("una casa para comprar por unos 110 mil dolares", "resultados", has={"DEMO-005"}),
    ],
    "palos: depto en alquiler": [
        T("dpto en alquiler en Asunción hasta 7 palos", "resultados", has={"DEMO-008"}),
    ],
    "guaraní: mboýpa": [
        T("contame de la PROP-004", "detalle", has={"PROP-004"}),
        T("mboýpa?", "respuesta_pregunta", says=["44.100"]),
    ],
    "otro idioma: inglés": [
        T("hi, any apartment for rent in Asuncion?", "resultados", has={"DEMO-008"}),
    ],
    "portugués: saludo, alquiler, fotos y gracias": [
        T("Oi, tudo bem?", "bienvenida", says=["oi", "imóveis"]),
        T("procuro um apartamento para alugar em Asunción", "resultados", has={"DEMO-008"}, says=["encontrei"]),
        T("me manda as fotos", "fotos", photos_of="DEMO-008", says=["aqui estão as fotos"]),
        T("obrigado!", "de_nada", says=["de nada", "você gostaria que"]),
        T("pode sim", "permiso_si", says=["combinado", "não quero mais mensagens"]),
    ],
    "permiso: busca, se despide y acepta": [
        T("busco casa en Luque para comprar", "resultados", has={"DEMO-005"}),
        T("gracias, lo voy a pensar", "de_nada", says=["te gustaría que", "pare cuando quieras"]),
        T("dale, avisame nomás", "permiso_si", says=["no me escriban más"]),
        T("gracias!", "de_nada", not_says=["te gustaría que"]),
    ],
    "permiso: no gracias": [
        T("tenés terrenos en Ypacaraí?", "resultados", has={"DEMO-003"}),
        T("ok gracias", "de_nada", says=["te gustaría que"]),
        T("no, gracias", "permiso_no", says=["no te voy a escribir"]),
    ],
    "permiso: no me escriban más": [
        T("busco departamento en alquiler en Asunción", "resultados", has={"DEMO-008"}),
        T("ya alquilé otro, por favor no me escriban más", "no_escribir_mas", says=["no te voy a escribir más"]),
    ],
    "portugués: casa em condomínio fechado": [
        T("vocês têm casa em condomínio fechado para comprar?", "resultados", has=COUNTRY,
          says=["condomínios fechados"]),
    ],
    "portugués: quartos y piscina": [
        T("quero comprar uma casa com 3 quartos e piscina em San Bernardino", "resultados", has={"DEMO-001"},
          says=["3 quartos"]),
        T("tem churrasqueira?", "respuesta_pregunta", not_says=["¿"]),
    ],
    "portugués: pregunta sobre cuál": [
        T("quero comprar uma casa com 3 quartos e piscina", "resultados", says=["3 quartos ou mais"]),
        # "Which one?" or "which of them have one?": both are fair readings of the list just shown
        T("tem churrasqueira?", {"elegir_propiedad", "resultados"}, not_says=["¿", "¿De cuál"]),
    ],
    "portugués: detalle y visita": [
        T("me fala da DEMO-005", "detalle", has={"DEMO-005"}, says=["preço"]),
        T("quero visitar no sábado às 10", {"visita_a_coordinar", "visita_reservada", "elegir_horario"},
          says=["corretor"], not_says=["asesor"]),
    ],
    "portugués: reais sem cotação": [
        T("quero comprar uma casa até 600 mil reais", {"resultados", "pedir_datos"}, says=["não em reais"]),
    ],
    "portugués: na planta para investir": [
        T("tem algo na planta para investir em Ciudad del Este?", "resultados", has={"PROP-004"},
          lacks={"PROP-003"}, says=["na planta", "entrega em junho de 2028"]),
    ],
    "portugués y vuelve al español": [
        T("Oi", "bienvenida", says=["oi"]),
        T("perdón, mejor en español: busco casa en Luque", "resultados", has={"DEMO-005"}, says=["encontré"]),
    ],
    "inversión: en pozo y después terminados": [
        T("tenés departamentos en pozo?", "resultados", has={"PROP-004"}, lacks={"DEMO-004", "DEMO-008"},
          says=["en pozo", "entrega en junio de 2028"]),
        T("y terminados, para mudarme ya?", "resultados", has={"DEMO-004"}, lacks={"PROP-004"}),
    ],
    "inversión: comprar en CDE no lo muestra como venta": [
        T("busco departamento para comprar en Ciudad del Este", {"alternativas", "sin_resultados"},
          says=["en pozo"]),
        T("y para invertir?", "resultados", has={"PROP-004"}),
    ],
    "inversión: busco algo para invertir": [
        T("quiero invertir en un departamento, qué tenés?", "resultados", has={"PROP-004", "DEMO-004"},
          lacks={"DEMO-008"}),
    ],
    "vocabulario: 2 ambientes en Asunción": [
        T("busco un depto de 2 ambientes en Asunción", "resultados", has={"DEMO-004", "DEMO-008"}),
    ],
    "vocabulario: monoambiente": [
        T("tenés algún monoambiente en Asunción?", {"alternativas", "sin_resultados"}, says=["monoambientes"]),
    ],
    "audio largo con autocorrección": [
        T("eh hola buenas mirá te cuento estoy buscando o sea una casita para comprar en Luque o capaz San Lorenzo que "
          "tenga este tres piezas no dos está bien y el presupuesto es unos ciento veinte mil dólares", "resultados",
          has={"DEMO-005"}),
    ],
}


def check(turn: T, result) -> list[str]:
    found = set(CODE.findall(result.text))  # the reply, each result's card and the question after them
    problems = []
    plans = {turn.plan} if isinstance(turn.plan, str) else turn.plan
    if plans and result.plan not in plans:
        problems.append(f"plan {result.plan!r}, expected {sorted(plans)}")
    if missing := turn.has - found:
        problems.append(f"missing {sorted(missing)}")
    if extra := turn.lacks & found:
        problems.append(f"should not show {sorted(extra)}")
    text = result.text.lower()
    problems += [f"does not say {s!r}" for s in turn.says if s.lower() not in text]
    problems += [f"says {s!r}" for s in turn.not_says if s.lower() in text]
    if turn.photos_of and not any(turn.photos_of in url for url in result.photos):
        problems.append(f"no photos of {turn.photos_of}")
    return problems


async def run(service: ConversationService, name: str, turns: list[T], number: int, verbose: bool) -> list[str]:
    user = f"scenario-{number}"
    await service.history.clear("cli", user)
    log, failures = [], []
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        try:
            for index, turn in enumerate(turns, start=1):
                result = await service.handle(session, tenant, channel="cli", conversation=user, user_ref=user, name=None,
                                              texts=[turn.text], provider_message_ids=[f"{user}:{index}:{time.time()}"])
                problems = check(turn, result)
                mark = "✗" if problems else "✓"
                log.append(f"  {mark} {turn.text!r} -> {result.intent}/{result.plan}" + (f"  ({'; '.join(problems)})" if problems else ""))
                if verbose or problems:
                    log.append("      " + result.text.replace("\n", "\n      "))
                failures += [f"turn {index}: {p}" for p in problems]
        finally:
            await forget(session, user)
            await service.history.clear("cli", user)
    print(("✗ " if failures else "✓ ") + name + "\n" + "\n".join(log), flush=True)
    return failures


async def forget(session, user: str) -> None:
    """The scenario's client and everything it left in the database."""
    lead_ids = select(Lead.id).where(Lead.telegram_user_id == user)
    for model in (Handoff, Visit, InboundMessage, PropertyInterest, LeadSearchCriteria):
        await session.execute(delete(model).where(model.lead_id.in_(lead_ids)))
    await session.execute(delete(Lead).where(Lead.telegram_user_id == user))
    await session.commit()


async def main(args: list[str]) -> int:
    verbose = "-v" in args
    words = [arg.lower() for arg in args if not arg.startswith("-")]
    chosen = [(name, turns) for name, turns in SCENARIOS.items() if not words or any(w in name.lower() for w in words)]
    redis = create_redis()
    service = ConversationService(build_llm_provider(), GoogleMapsClient.from_settings(), ConversationHistory(redis))
    gate = asyncio.Semaphore(PARALLEL)

    async def one(number: int, name: str, turns: list[T]) -> list[str]:
        async with gate:
            return await run(service, name, turns, number, verbose)

    started = time.monotonic()
    results = await asyncio.gather(*(one(n, name, turns) for n, (name, turns) in enumerate(chosen, start=1)))
    await redis.aclose()
    failed = [name for (name, _), failures in zip(chosen, results, strict=True) if failures]
    print(f"\n{len(chosen) - len(failed)}/{len(chosen)} scenarios passed in {time.monotonic() - started:.0f} s")
    for name in failed:
        print(f"  ✗ {name}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
