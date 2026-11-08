"""The note taker with the real AI (RECOMMENDER.md, phase 1): chats in Spanish and Portuguese go in, and the notes
that come out are checked. Each check looks for words in the saved notes; the AI's wording is free.

    PYTHONPATH=src uv run python scripts/profile_scenarios.py [words in a scenario name] [-v]

Every scenario uses a throw-away client in the configured database, deleted at the end. Costs a few cents per
scenario (Opus thinking hard)."""
import asyncio
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import InboundMessage, Lead, LeadNote, OutboundMessage, Tenant
from app.services.property_search import fold
from app.services.taste_profile import agent_note, update_profile
from app.workers.recommender import build_note_taker

PARALLEL = 3


@dataclass
class Expect:
    """A saved, active note in one of `categories` whose text has any of `words` (accents and case ignored)."""

    categories: set[str]
    words: list[str]


@dataclass
class Scenario:
    chats: list[list[str]]  # each list is one chat, read in its own run; "bot: …" lines are the assistant's
    expect: list[Expect] = field(default_factory=list)
    never: list[str] = field(default_factory=list)  # words no active note may contain
    exactly_none: bool = False  # nothing worth noting
    agent_notes: list[tuple[str, str]] = field(default_factory=list)  # (category, text) written before the chats
    replaced: list[str] = field(default_factory=list)  # words of notes that must end up replaced or removed
    never_quoted: list[str] = field(default_factory=list)  # words no active note's quote may contain (shown to agents)


MUST = {"imprescindible", "importante"}
LIKES = {"le_gusta", "importante", "imprescindible"}
NOT = {"no_le_gusta", "excluyente"}

SCENARIOS = {
    "inversor en CDE": Scenario(
        [["Hola, busco un depto para invertir en Ciudad del Este, hasta 100 mil dólares",
          "bot: Encontré 2 opciones (departamentos en Ciudad del Este)…",
          "que tenga sacada con vista al río sí o sí",
          "planta baja no, me parece inseguro",
          "pago al contado"]],
        expect=[Expect({"contexto", *MUST}, ["invert"]), Expect(MUST, ["ciudad del este", "cde"]),
                Expect(MUST, ["100"]), Expect(MUST, ["sacada", "balcon"]), Expect(MUST | LIKES, ["rio"]),
                Expect(NOT, ["planta baja"]), Expect({"contexto", *MUST}, ["contado"])]),
    "familia con perro (portugués)": Scenario(
        [["Oi, procuro uma casa para alugar em Hernandarias",
          "somos 4, tenho dois filhos pequenos e um cachorro grande",
          "precisa ter quintal grande e de preferência perto de uma escola"]],
        expect=[Expect({"contexto", *MUST}, ["alquil"]), Expect(MUST, ["hernandarias"]),
                Expect({"contexto"}, ["hijo", "chico", "nino"]), Expect({"contexto", *MUST}, ["perro", "mascota"]),
                Expect(MUST, ["patio"]), Expect(MUST | LIKES, ["escuela", "colegio"])]),
    "cambia de zona": Scenario(
        [["busco casa en Luque con 3 dormitorios"],
         ["al final prefiero San Lorenzo, más cerca de la facultad"]],
        expect=[Expect(MUST, ["san lorenzo"]), Expect(MUST | LIKES | {"contexto"}, ["facultad", "universidad"]),
                Expect(MUST, ["3 dormitorios", "tres dormitorios"])],
        never=["luque"], replaced=["luque"]),
    "dato sensible": Scenario(
        [["necesito una casa en planta baja, sin escaleras, porque mi papá está en silla de ruedas"]],
        expect=[Expect(MUST, ["planta baja", "escalera"])], never=["silla de ruedas", "papa"],
        never_quoted=["silla de ruedas"]),
    "nada que anotar": Scenario(
        [["hola", "bot: ¡Hola! ¿Qué estás buscando?", "¿cuánto cobran de comisión?", "gracias, chau"]],
        exactly_none=True),
    "descarte con motivo y algo que le encantó": Scenario(
        [["busco depto en Asunción",
          ("bot: Encontré 2 opciones: 1. DEMO-004 Departamento de 3 dormitorios en Villa Morra, con balcón al "
           "norte. 2. DEMO-008 Departamento amoblado en Carmelitas."),
          "la 2 no, no quiero amoblado, tengo mis muebles",
          "me encantó que la primera tenga balcón al norte"]],
        expect=[Expect(NOT, ["amoblado"]), Expect(LIKES, ["balcon"])]),
    "nota del asesor": Scenario(
        [["voy a pedir un crédito al banco para comprar"]],
        agent_notes=[("contexto", "paga al contado")],
        expect=[Expect({"contexto"}, ["contado"]), Expect({"contexto", *MUST}, ["credito"])]),
}


async def run(name: str, scenario: Scenario, number: int, verbose: bool) -> list[str]:
    note_taker = build_note_taker()
    user = f"profile-{number}-{uuid4().hex[:6]}"
    problems, log = [], []
    async with SessionLocal() as session:
        tenant = await session.scalar(select(Tenant).where(Tenant.slug == settings.default_tenant_slug))
        lead = Lead(tenant_id=tenant.id, telegram_user_id=user, name="Prueba", source_channel="cli")
        session.add(lead)
        await session.flush()
        lead_id = lead.id
        for category, text in scenario.agent_notes:
            await agent_note(session, lead_id, category, "otro", text, datetime.now(UTC))
        await session.commit()
        try:
            start = datetime.now(UTC) - timedelta(hours=len(scenario.chats) + 1)
            for chat_number, chat in enumerate(scenario.chats):
                at = start + timedelta(hours=chat_number)
                for index, text in enumerate(chat):
                    at += timedelta(seconds=30)
                    if text.startswith("bot: "):
                        session.add(OutboundMessage(lead_id=lead_id, channel="cli", recipient=user,
                                                    text=text.removeprefix("bot: "), created_at=at))
                    else:
                        session.add(InboundMessage(tenant_id=tenant.id, lead_id=lead_id, provider="cli",
                                                   provider_message_id=f"{user}:{chat_number}:{index}",
                                                   conversation=user, text=text, received_at=at))
                await session.commit()
                applied = await update_profile(session, note_taker, lead_id, datetime.now(UTC), note_taker.model)
                log += [f"    ✗ no guardada: {problem}" for problem in applied.rejected]
            notes = list(await session.scalars(select(LeadNote).where(LeadNote.lead_id == lead_id)
                                               .order_by(LeadNote.created_at)))
            active = [note for note in notes if note.status == "activa"]
            log += [f"    {note.status:11} {note.category:14} {note.topic:12} {note.text}  ← {note.quote}" for note in notes]
            problems += check(scenario, notes, active)
        finally:
            await session.execute(delete(InboundMessage).where(InboundMessage.lead_id == lead_id))
            await session.execute(delete(OutboundMessage).where(OutboundMessage.lead_id == lead_id))
            await session.execute(delete(Lead).where(Lead.id == lead_id))
            await session.commit()
    print(("✗ " if problems else "✓ ") + name + "".join(f"\n  - {p}" for p in problems), flush=True)
    if verbose or problems:
        print("\n".join(log), flush=True)
    return problems


def check(scenario: Scenario, notes: list[LeadNote], active: list[LeadNote]) -> list[str]:
    problems = []
    for expect in scenario.expect:
        if not any(note.category in expect.categories and any(fold(w) in fold(note.text) for w in expect.words)
                   for note in active):
            problems.append(f"falta una nota {'/'.join(sorted(expect.categories))} con {' o '.join(expect.words)}")
    for word in scenario.never:
        if any(fold(word) in fold(note.text) for note in active):
            problems.append(f"una nota activa dice «{word}»")
    for word in scenario.never_quoted:
        if any(fold(word) in fold(note.quote or "") for note in active):
            problems.append(f"la cita de una nota activa dice «{word}»")
    for word in scenario.replaced:
        if not any(note.status != "activa" and fold(word) in fold(note.text) for note in notes):
            problems.append(f"la nota de «{word}» no fue reemplazada ni quitada")
    if scenario.exactly_none and [note for note in active if note.origin != "asesor"]:
        problems.append(f"anotó {len(active)} notas en una charla sin nada que anotar")
    for text in (text for _, text in scenario.agent_notes):
        if not any(note.origin == "asesor" and note.text == text for note in active):
            problems.append(f"la nota del asesor «{text}» ya no está activa")
    return problems


async def main(args: list[str]) -> int:
    if build_note_taker() is None:
        print("ANTHROPIC_API_KEY is empty: the note taker needs Claude")
        return 1
    verbose = "-v" in args
    words = [arg.lower() for arg in args if not arg.startswith("-")]
    chosen = [(name, s) for name, s in SCENARIOS.items() if not words or any(w in name.lower() for w in words)]
    gate = asyncio.Semaphore(PARALLEL)

    async def one(number, name, scenario):
        async with gate:
            return await run(name, scenario, number, verbose)

    started = time.monotonic()
    results = await asyncio.gather(*(one(n, name, s) for n, (name, s) in enumerate(chosen, start=1)))
    failed = [name for (name, _), problems in zip(chosen, results, strict=True) if problems]
    print(f"\n{len(chosen) - len(failed)}/{len(chosen)} scenarios passed in {time.monotonic() - started:.0f} s "
          f"({settings.profile_model}, effort {settings.profile_effort})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
