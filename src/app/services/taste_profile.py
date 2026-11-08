"""Client taste profiles (RECOMMENDER.md, phase 1).

After a chat ends, the note taker (the most detailed AI model) reads the new messages, the client's current notes and
what they did with each listing (signals), and proposes changes: add, reinforce, replace or remove a note. Code checks
every change before saving it: a quote must really be in one of the client's messages, a signal or a note it is
concluded from must exist, agents' notes are never touched, and sensitive data is never noted. What cannot be proved
is dropped and logged. The readable summary of a profile is written by code from the notes, never by the AI."""
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.providers import LLMProvider
from ..ai.schemas import NoteChange, NotesUpdate
from ..dialogue.facts import format_price
from ..models import InboundMessage, Lead, LeadNote, LeadProfile, LeadSignal, OutboundMessage, Property
from .events import emit
from .listing_vectors import facts_text
from .property_search import fold

logger = logging.getLogger(__name__)

PROMPT = (Path(__file__).resolve().parents[1] / "ai" / "prompts" / "notes.md").read_text(encoding="utf-8")
BATCH = 60            # client messages read per run; a longer backlog is read over several runs, nothing is skipped
REFLECT_EVERY = 10    # new notes before the note taker is asked for higher-level conclusions
MAX_SIGNALS = 20      # listings shown to the note taker, by weight

# How much each thing a client does with a listing says about their taste (RECOMMENDER.md). A listing they came back
# to (two or more details/photos/questions) gets REPEATED on top. Older signals count less: half every HALF_LIFE.
SIGNAL_WEIGHTS = {"visita": 3.0, "fotos": 2.0, "parecidas": 2.0, "detalle": 1.0, "pregunta": 1.0, "web": 1.0,
                  "foto_cliente": 1.0, "mostrada": 0.0, "descartada": -2.0}
ENGAGED = {"detalle", "fotos", "pregunta", "parecidas", "web", "foto_cliente"}
REPEATED = 2.0
HALF_LIFE = timedelta(days=60)

CATEGORY_TITLES = {"imprescindible": "Imprescindible", "importante": "Importante", "le_gusta": "Le gusta",
                   "no_le_gusta": "No le gusta", "excluyente": "Descarta", "contexto": "Contexto"}
# Never noted: the AI is told so, and code drops a note whose text still mentions one of these.
SENSITIVE = re.compile(r"\b(enferm|discapac|silla de ruedas|embaraz|religi|iglesia|evangel|catolic|diabet|cancer|"
                       r"depresi|psiqui|vih|orientacion sexual|homosex|gay|lesbian|politic|etnia|raza|divorci)")
WORD = re.compile(r"[a-z0-9ñ]+")


@dataclass
class Line:
    """One message of the transcript the note taker reads, numbered for its answer."""

    number: int
    role: str  # "cliente" | "asistente"
    at: datetime
    text: str
    message_id: UUID | None = None


@dataclass
class ListingBehaviour:
    """What a client did with one listing, counted from their signals."""

    number: int
    code: str
    title: str
    facts: str
    counts: dict[str, int]
    details: list[str]  # the questions they asked, the words of a discard
    last_at: datetime
    weight: float
    property_id: UUID | None = None

    def text(self) -> str:
        done = ", ".join(f"{kind} ×{count}" if count > 1 else kind for kind, count in self.counts.items())
        return f"{self.code}: {done}"


@dataclass
class Applied:
    added: int = 0
    reinforced: int = 0
    replaced: int = 0
    removed: int = 0
    rejected: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.reinforced or self.replaced or self.removed)


def normal(text: str) -> str:
    """Accents, case and punctuation ignored, so a quote copied with a missing accent still matches."""
    return " ".join(WORD.findall(fold(text)))


# ---------- what the note taker reads ----------

async def transcript(session: AsyncSession, lead_id: UUID, since: datetime | None, batch: int = BATCH) -> list[Line]:
    """The client's messages after `since` (at most `batch`, oldest first) with the bot's replies in between. The
    bot's reply to the last message read before is shown again: it is what the next message answers."""
    inbound = select(InboundMessage).where(InboundMessage.lead_id == lead_id)
    if since:
        inbound = inbound.where(InboundMessage.received_at > since)
    messages = list(await session.scalars(inbound.order_by(InboundMessage.received_at).limit(batch + 1)))
    if not messages:
        return []
    more = len(messages) > batch
    messages = messages[:batch]
    outbound = select(OutboundMessage).where(OutboundMessage.lead_id == lead_id)
    if since:
        outbound = outbound.where(OutboundMessage.created_at > since)
    if more:  # the rest is read next run: replies only up to the last message read now
        outbound = outbound.where(OutboundMessage.created_at <= messages[-1].received_at + timedelta(minutes=2))
    replies = list(await session.scalars(outbound.order_by(OutboundMessage.created_at)))
    merged = sorted([("cliente", m.received_at, m.text, m.id) for m in messages if m.text.strip()] +
                    [("asistente", m.created_at, m.text, None) for m in replies],
                    key=lambda item: item[1])
    return [Line(number, role, at, text, message_id)
            for number, (role, at, text, message_id) in enumerate(merged, start=1)]


def _decay(at: datetime, now: datetime) -> float:
    return 0.5 ** (max((now - at).total_seconds(), 0) / HALF_LIFE.total_seconds())


async def behaviour(session: AsyncSession, lead_id: UUID, now: datetime, limit: int = MAX_SIGNALS) -> list[ListingBehaviour]:
    """What the client did with each listing (more than just seeing it in a list), heaviest first."""
    rows = await session.execute(select(LeadSignal, Property).join(Property, Property.id == LeadSignal.property_id)
                                 .where(LeadSignal.lead_id == lead_id).order_by(LeadSignal.created_at))
    grouped: dict[UUID, tuple[Property, list[LeadSignal]]] = {}
    for signal, prop in rows:
        grouped.setdefault(prop.id, (prop, []))[1].append(signal)
    listings = []
    for prop, signals in grouped.values():
        if all(signal.kind == "mostrada" for signal in signals):
            continue  # only seen in a list: says nothing yet
        counts: dict[str, int] = {}
        for signal in signals:
            counts[signal.kind] = counts.get(signal.kind, 0) + 1
        last = max(signal.created_at for signal in signals)
        weight = sum(SIGNAL_WEIGHTS[signal.kind] * _decay(signal.created_at, now) for signal in signals)
        if sum(count for kind, count in counts.items() if kind in ENGAGED) >= 2:
            weight += REPEATED * _decay(last, now)
        facts = facts_text(prop) + f" Precio: {format_price(prop.price, prop.currency, prop.operation)}."
        if prop.amenities:
            facts += " Comodidades: " + ", ".join(prop.amenities) + "."
        listings.append(ListingBehaviour(0, prop.reference_code, prop.title, facts, counts,
                                         [s.detail for s in signals if s.detail][-5:], last, round(weight, 2), prop.id))
    listings.sort(key=lambda item: abs(item.weight), reverse=True)
    for number, item in enumerate(listings[:limit], start=1):
        item.number = number
    return listings[:limit]


async def active_notes(session: AsyncSession, lead_id: UUID) -> list[LeadNote]:
    return list(await session.scalars(select(LeadNote).where(LeadNote.lead_id == lead_id, LeadNote.status == "activa")
                                      .order_by(LeadNote.created_at)))


# ---------- checking and saving what the note taker proposes ----------

def find_quote(quote: str | None, lines: list[Line], number: int | None) -> Line | None:
    """The client message that contains `quote` (the numbered one first, then any other): None if none does."""
    wanted = normal(quote or "")
    if len(wanted) < 3:
        return None
    client = [line for line in lines if line.role == "cliente"]
    for line in [line for line in client if line.number == number] + client:
        if wanted in normal(line.text):
            return line
    return None


@dataclass
class Proof:
    line: Line | None = None
    quote: str | None = None
    error: str | None = None


def prove(change: NoteChange, lines: list[Line], signals: list[ListingBehaviour], labels: dict[str, LeadNote]) -> Proof:
    """What shows this change is true, or why it cannot be saved."""
    line = find_quote(change.cita, lines, change.mensaje) if change.cita else None
    if change.cita and line is None:
        return Proof(error=f"la cita «{change.cita}» no está en los mensajes del cliente")
    # Every detail of a note must be proven: a note that joins several things carries one quote for each.
    missing = [quote for quote in change.mas_citas if find_quote(quote, lines, None) is None]
    if missing:
        return Proof(error=f"la cita «{missing[0]}» no está en los mensajes del cliente")
    quotes = " … ".join([q for q in (change.cita, *change.mas_citas) if q]) or None
    signal = next((s for s in signals if s.number == change.senal), None) if change.senal is not None else None
    if change.senal is not None and signal is None:
        return Proof(error=f"no existe la señal {change.senal}")
    if any(label not in labels for label in change.basada_en):
        return Proof(error=f"notas inexistentes en basada_en: {change.basada_en}")
    if change.origen == "dijo" and line is None:
        return Proof(error="«dijo» sin una cita del cliente")
    if line:
        return Proof(line, quotes)
    if signal:
        return Proof(None, " … ".join(filter(None, [quotes, f"Señal: {signal.text()}"])))
    if change.basada_en:
        return Proof(None, ("Concluido de: " + "; ".join(labels[label].text for label in change.basada_en))[:400])
    return Proof(error="sin cita, señal ni notas que lo prueben")


def apply_changes(session: AsyncSession, lead_id: UUID, update: NotesUpdate, lines: list[Line],
                  signals: list[ListingBehaviour], labels: dict[str, LeadNote], now: datetime) -> Applied:
    applied = Applied()
    active = list(labels.values())
    for change in update.cambios:
        problem = _apply(session, lead_id, change, lines, signals, labels, active, now, applied)
        if problem:
            applied.rejected.append(f"{change.accion} «{change.texto or change.nota}»: {problem}")
    return applied


def _apply(session: AsyncSession, lead_id: UUID, change: NoteChange, lines: list[Line], signals: list[ListingBehaviour],
           labels: dict[str, LeadNote], active: list[LeadNote], now: datetime, applied: Applied) -> str | None:
    target = labels.get(change.nota or "")
    if change.accion in {"reforzar", "reemplazar", "quitar"} and (target is None or target.status != "activa"):
        return f"no existe la nota activa {change.nota}"
    if change.accion in {"reemplazar", "quitar"} and target.origin == "asesor":
        return "las notas del asesor no las cambia el anotador"
    proof = prove(change, lines, signals, labels)
    if proof.error:
        return proof.error
    when = proof.line.at if proof.line else now
    if change.accion == "quitar":
        if proof.line is None:
            return "para quitar hace falta una cita del cliente"
        target.status = "quitada"
        applied.removed += 1
        return None
    if change.accion == "reforzar":
        _reinforce(target, change, when)
        applied.reinforced += 1
        return None
    category = change.categoria or (target.category if target else None)
    topic = change.tema or (target.topic if target else "otro")
    if not (category and change.texto):
        return "falta categoría o texto"
    if SENSITIVE.search(fold(change.texto)) or SENSITIVE.search(fold(proof.quote or "")):
        # The quote is shown in the panel too: it must quote the need, never the sensitive reason behind it.
        return "dato sensible: se anota solo la necesidad de vivienda, citando solo esa parte"
    same = next((note for note in active if note.status == "activa" and note is not target and note.topic == topic
                 and normal(note.text) == normal(change.texto)), None)
    if same:  # already noted with these words: it is said again, not new
        _reinforce(same, change, when)
        applied.reinforced += 1
        return None
    note = LeadNote(id=uuid4(), lead_id=lead_id, category=category, topic=topic, text=change.texto,
                    quote=proof.quote[:400] if proof.quote else None,
                    message_id=proof.line.message_id if proof.line else None,
                    origin="dijo" if change.origen == "dijo" else "deducido",
                    confidence=change.confianza if change.origen == "dijo" else min(change.confianza, 0.7),
                    status="activa", times_confirmed=1, created_at=now, last_confirmed_at=when)
    session.add(note)
    active.append(note)
    if change.accion == "reemplazar":
        target.status, target.replaced_by = "reemplazada", note
        applied.replaced += 1
    else:
        applied.added += 1
    return None


def _reinforce(note: LeadNote, change: NoteChange, when: datetime) -> None:
    note.times_confirmed += 1
    note.last_confirmed_at = max(note.last_confirmed_at, when)
    note.confidence = max(note.confidence, change.confianza)


def summary(notes: list[LeadNote]) -> str:
    """ "Imprescindible: en Ciudad del Este; hasta USD 100.000.\\nLe gusta: …": the active notes by category, the
    surest first. Written by code, so it says exactly what the notes say."""
    lines = []
    for category, title in CATEGORY_TITLES.items():
        texts = [note.text for note in sorted(notes, key=lambda n: (-n.confidence, n.created_at))
                 if note.category == category and note.status == "activa"]
        if texts:
            lines.append(f"{title}: {'; '.join(texts)}.")
    return "\n".join(lines)


# ---------- running it ----------

async def leads_to_update(session: AsyncSession, now: datetime, quiet_minutes: int, max_unprocessed: int,
                          limit: int, skip: set[UUID] = frozenset()) -> list[UUID]:
    """Clients with messages the note taker has not read: their chat is over (quiet for a while) or very long. `skip`:
    those whose notes failed a moment ago (they would come first again and hold back everyone else)."""
    m, p = InboundMessage, LeadProfile
    rows = await session.execute(
        select(m.lead_id).outerjoin(p, p.lead_id == m.lead_id)
        .where(m.lead_id.is_not(None), or_(p.processed_until.is_(None), m.received_at > p.processed_until))
        .where(m.lead_id.not_in(skip) if skip else True)
        .group_by(m.lead_id)
        .having(or_(func.max(m.received_at) <= now - timedelta(minutes=quiet_minutes), func.count() >= max_unprocessed))
        .order_by(func.max(m.received_at)).limit(limit))
    return [lead_id for (lead_id,) in rows]


async def profile_of(session: AsyncSession, lead_id: UUID) -> LeadProfile:
    profile = await session.get(LeadProfile, lead_id)
    if profile is None:
        profile = LeadProfile(lead_id=lead_id, summary="", notes_since_reflection=0, version=0)
        session.add(profile)
    return profile


async def refresh_summary(session: AsyncSession, lead_id: UUID) -> LeadProfile:
    """After the notes changed (note taker or agent): new summary, and a new version for phase 2's cache."""
    await session.flush()
    profile = await profile_of(session, lead_id)
    profile.summary = summary(await active_notes(session, lead_id))
    profile.version += 1
    lead = await session.get(Lead, lead_id)
    emit(session, "profile.updated", lead_id, lead.tenant_id, version=profile.version, summary=profile.summary)
    return profile


async def update_profile(session: AsyncSession, llm: LLMProvider, lead_id: UUID, now: datetime, model: str = "",
                         batch: int = BATCH) -> Applied | None:
    """Reads what the client wrote since last time and saves the proven changes. None when there was nothing to read.
    Raises LLMError when the AI fails: nothing is saved and the same messages are read again next run."""
    profile = await profile_of(session, lead_id)
    lines = await transcript(session, lead_id, profile.processed_until, batch)
    client_lines = [line for line in lines if line.role == "cliente"]
    if not client_lines:
        return None
    notes = await active_notes(session, lead_id)
    labels = {f"n{number}": note for number, note in enumerate(notes, start=1)}
    signals = await behaviour(session, lead_id, now)
    reflect = profile.notes_since_reflection >= REFLECT_EVERY
    context = {
        "hoy": f"{now:%d/%m/%Y}",
        "notas_actuales": [{"id": label, "categoria": note.category, "tema": note.topic, "texto": note.text,
                            "cita": note.quote, "origen": note.origin} for label, note in labels.items()],
        "conversacion": [{"n": line.number, "de": line.role, "fecha": f"{line.at:%d/%m %H:%M}", "texto": line.text}
                         for line in lines],
        "senales": [{"n": item.number, "codigo": item.code, "titulo": item.title, "datos": item.facts,
                     "hizo": item.counts, "detalles": item.details, "peso": item.weight} for item in signals],
        "reflexionar": reflect,
    }
    update = await llm.structured(PROMPT, context, [{"role": "user", "content": "Anotá los cambios de este cliente."}],
                                  NotesUpdate)
    applied = apply_changes(session, lead_id, update, lines, signals, labels, now)
    profile.processed_until = client_lines[-1].at
    profile.notes_since_reflection = 0 if reflect else profile.notes_since_reflection + applied.added
    profile.model = model or profile.model
    if applied.changed:
        await refresh_summary(session, lead_id)
    await session.commit()
    for problem in applied.rejected:
        logger.info("note for lead %s not saved: %s", lead_id, problem)
    return applied


# ---------- what agents do in the panel ----------

async def agent_note(session: AsyncSession, lead_id: UUID, category: str, topic: str, text: str, now: datetime,
                     replaces: LeadNote | None = None) -> LeadNote:
    """A note written by an agent: always believed (confidence 1), and never changed by the note taker."""
    note = LeadNote(id=uuid4(), lead_id=lead_id, category=category, topic=topic, text=text.strip()[:300], quote=None,
                    origin="asesor", confidence=1.0, status="activa", times_confirmed=1, created_at=now,
                    last_confirmed_at=now)
    session.add(note)
    if replaces is not None:
        replaces.status, replaces.replaced_by = "reemplazada", note
    await refresh_summary(session, lead_id)
    return note


async def agent_remove(session: AsyncSession, note: LeadNote) -> None:
    note.status = "quitada"
    await refresh_summary(session, note.lead_id)
