"""Client taste profiles (RECOMMENDER.md, phase 1): behaviour signals recorded in the chat, the note taker's changes
checked by code before saving, the profile summary, and what agents do with notes in the panel."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from test_conversation import ScriptedLLM, make_service, seed, talk

from app.ai.embeddings import LocalEmbedder
from app.ai.providers import LLMError
from app.ai.schemas import NotesUpdate
from app.core.config import settings
from app.models import InboundMessage, Lead, LeadNote, LeadProfile, LeadSignal, OutboundMessage, Property
from app.services.taste_profile import (
    Line,
    apply_changes,
    behaviour,
    leads_to_update,
    summary,
    transcript,
    update_profile,
)

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
KEY = {"X-API-Key": "test-key"}


class NoteTaker:
    """Stands in for the note taker: returns the queued changes and keeps what it was shown."""

    def __init__(self, *updates):
        self.updates, self.contexts = list(updates), []

    async def structured(self, system, context, history, schema):
        assert schema is NotesUpdate
        self.contexts.append(context)
        item = self.updates.pop(0)
        if isinstance(item, Exception):
            raise item
        return NotesUpdate.model_validate(item)


async def a_lead(session, tenant, user="77") -> Lead:
    lead = Lead(tenant_id=tenant.id, telegram_user_id=user, name="Ana", source_channel="telegram")
    session.add(lead)
    await session.flush()
    return lead


def said(session, tenant, lead, text, at, number=[0]) -> InboundMessage:  # noqa: B006 - a counter for unique ids
    number[0] += 1
    message = InboundMessage(tenant_id=tenant.id, lead_id=lead.id, provider="telegram", conversation="c",
                             provider_message_id=f"m{number[0]}", text=text, received_at=at)
    session.add(message)
    return message


def answered(session, lead, text, at) -> None:
    session.add(OutboundMessage(lead_id=lead.id, channel="telegram", recipient="c", text=text, created_at=at))


def lines(*texts: str) -> list[Line]:
    return [Line(n, "cliente", NOW - timedelta(minutes=60 - n), text) for n, text in enumerate(texts, start=1)]


def note(lead, text="sacada con vista al río", category="imprescindible", topic="exterior", origin="dijo") -> LeadNote:
    return LeadNote(lead_id=lead.id, category=category, topic=topic, text=text, origin=origin, confidence=0.9,
                    status="activa", times_confirmed=1, created_at=NOW, last_confirmed_at=NOW)


# ---------- signals recorded by the chat ----------

async def test_what_a_client_does_with_listings_is_recorded_each_time(session, tenant, maps, redis):
    await seed(session, tenant)
    llm = ScriptedLLM({"intent": "buscar", "filtros": {"operation": "venta", "cities": ["San Bernardino"]}},
                      {"intent": "ver_propiedad", "posicion": 1},
                      {"intent": "pregunta_propiedad", "pregunta": "¿tiene muelle?"},
                      {"intent": "descartar", "posicion": 2})
    service = make_service(llm, maps, redis)

    for text in ("busco casa en San Bernardino", "la primera", "¿tiene muelle?", "la segunda no, muy chica"):
        await talk(service, session, tenant, text)

    rows = (await session.execute(select(Property.reference_code, LeadSignal.kind, LeadSignal.detail)
                                  .join(Property, Property.id == LeadSignal.property_id)
                                  .order_by(LeadSignal.created_at, Property.reference_code))).all()
    shown, first, question, discarded = rows[:2], rows[2], rows[3], rows[4]
    assert {(code, kind) for code, kind, _ in shown} == {("DEMO-001", "mostrada"), ("DEMO-002", "mostrada")}
    assert (first.kind, question.kind, discarded.kind) == ("detalle", "pregunta", "descartada")
    assert question.reference_code == first.reference_code != discarded.reference_code  # "la primera", "la segunda"
    assert question.detail == "¿tiene muelle?" and discarded.detail == "la segunda no, muy chica"
    assert len(rows) == 5


async def test_behaviour_weighs_visits_and_returns_and_forgets_slowly(session, tenant):
    await seed(session, tenant)
    lead = await a_lead(session, tenant)
    props = {p.reference_code: p for p in await session.scalars(select(Property))}

    def signal(code, kind, days_ago=0, detail=None):
        session.add(LeadSignal(lead_id=lead.id, property_id=props[code].id, kind=kind, detail=detail,
                               created_at=NOW - timedelta(days=days_ago)))

    signal("DEMO-001", "mostrada")
    signal("DEMO-001", "fotos")
    signal("DEMO-001", "visita")
    signal("DEMO-001", "detalle")
    signal("DEMO-002", "mostrada")                      # only seen in a list: says nothing
    signal("DEMO-003", "descartada", detail="muy lejos")
    signal("DEMO-003", "detalle", days_ago=60)          # half its weight after 60 days
    await session.commit()

    found = await behaviour(session, lead.id, NOW)

    assert [item.code for item in found] == ["DEMO-001", "DEMO-003"]
    first, discarded = found
    assert first.weight == 2 + 3 + 1 + 2  # photos, visit, details, and came back (2+ engagements)
    assert first.counts == {"mostrada": 1, "fotos": 1, "visita": 1, "detalle": 1} and first.number == 1
    assert discarded.weight == -2 + 0.5 and discarded.details == ["muy lejos"]
    assert "Precio: USD 150.000" in discarded.facts


# ---------- what the note taker reads ----------

async def test_the_transcript_mixes_both_sides_in_order_and_reads_a_backlog_in_parts(session, tenant):
    lead = await a_lead(session, tenant)
    start = NOW - timedelta(hours=2)
    said(session, tenant, lead, "busco depto en CDE", start)
    answered(session, lead, "Encontré 3 opciones", start + timedelta(seconds=5))
    said(session, tenant, lead, "la 2 me gusta", start + timedelta(minutes=1))
    answered(session, lead, "Te paso fotos", start + timedelta(minutes=1, seconds=5))
    said(session, tenant, lead, "gracias", start + timedelta(minutes=30))
    await session.commit()

    everything = await transcript(session, lead.id, None)
    first_part = await transcript(session, lead.id, None, batch=2)
    after = await transcript(session, lead.id, start + timedelta(minutes=1))

    assert [(line.number, line.role, line.text) for line in everything] == [
        (1, "cliente", "busco depto en CDE"), (2, "asistente", "Encontré 3 opciones"), (3, "cliente", "la 2 me gusta"),
        (4, "asistente", "Te paso fotos"), (5, "cliente", "gracias")]
    assert [line.text for line in first_part] == ["busco depto en CDE", "Encontré 3 opciones", "la 2 me gusta",
                                                  "Te paso fotos"]
    assert [line.text for line in after] == ["Te paso fotos", "gracias"]
    assert everything[0].message_id is not None and everything[1].message_id is None


# ---------- code checks every change ----------

async def test_a_note_is_saved_only_with_the_clients_own_words(session, tenant):
    lead = await a_lead(session, tenant)
    transcript_lines = lines("Quiero que tenga SACADA con vista al rio sí o sí", "y cochera")
    transcript_lines.insert(1, Line(9, "asistente", NOW, "¿Querés piscina también?"))
    update = NotesUpdate(cambios=[
        {"accion": "agregar", "categoria": "imprescindible", "tema": "exterior", "texto": "sacada con vista al río",
         "cita": "sacada con vista al río sí o sí", "mensaje": 1, "confianza": 0.95},   # accents and case ignored
        {"accion": "agregar", "categoria": "le_gusta", "tema": "exterior", "texto": "piscina",
         "cita": "piscina también", "mensaje": 9},                                        # the assistant said it
        {"accion": "agregar", "categoria": "le_gusta", "tema": "estilo", "texto": "estilo moderno",
         "cita": "me gustan las casas modernas", "mensaje": 2},                           # never said
        {"accion": "agregar", "categoria": "importante", "tema": "ambientes", "texto": "cochera"},  # no proof
    ])

    applied = apply_changes(session, lead.id, update, transcript_lines, [], {}, NOW)
    await session.flush()

    saved = list(await session.scalars(select(LeadNote)))
    assert [(n.text, n.origin, n.quote) for n in saved] == [
        ("sacada con vista al río", "dijo", "sacada con vista al río sí o sí")]
    assert applied.added == 1 and len(applied.rejected) == 3
    assert "no está en los mensajes del cliente" in applied.rejected[0]
    assert "sin una cita" in applied.rejected[2]


async def test_conclusions_need_a_signal_or_notes_and_are_less_sure(session, tenant):
    from app.services.taste_profile import ListingBehaviour

    lead = await a_lead(session, tenant)
    pool = note(lead, "piscina", "le_gusta")
    session.add(pool)
    await session.flush()
    signals = [ListingBehaviour(1, "DEMO-001", "Casa con vista al lago", "", {"fotos": 2, "visita": 1}, [], NOW, 7.0)]
    update = NotesUpdate(cambios=[
        {"accion": "agregar", "categoria": "le_gusta", "tema": "vista", "texto": "vista al lago", "origen": "deducido",
         "senal": 1, "confianza": 0.9},
        {"accion": "agregar", "categoria": "importante", "tema": "exterior", "texto": "valora el espacio exterior",
         "origen": "deducido", "basada_en": ["n1"], "confianza": 0.6},
        {"accion": "agregar", "categoria": "le_gusta", "tema": "zona", "texto": "zona tranquila", "origen": "deducido",
         "senal": 7},
    ])

    applied = apply_changes(session, lead.id, update, lines("hola"), signals, {"n1": pool}, NOW)
    await session.flush()

    view, outdoor = [n for n in await session.scalars(select(LeadNote).order_by(LeadNote.created_at)) if n is not pool]
    assert (view.origin, view.confidence, view.quote) == ("deducido", 0.7, "Señal: DEMO-001: fotos ×2, visita")
    assert outdoor.quote == "Concluido de: piscina"
    assert applied.rejected == ["agregar «zona tranquila»: no existe la señal 7"]


async def test_reinforce_replace_and_remove_and_agents_notes_are_never_touched(session, tenant):
    lead = await a_lead(session, tenant)
    zone, garage, agents = note(lead, "en Ciudad del Este", topic="zona"), note(lead, "cochera", topic="ambientes"), \
        note(lead, "paga al contado", "contexto", "financiacion", origin="asesor")
    session.add_all([zone, garage, agents])
    await session.flush()
    labels = {"n1": zone, "n2": garage, "n3": agents}
    said_lines = lines("al final prefiero Hernandarias", "ya no necesito cochera", "sí, al contado", "cochera no")
    update = NotesUpdate(cambios=[
        {"accion": "reemplazar", "nota": "n1", "texto": "en Hernandarias", "cita": "prefiero Hernandarias", "mensaje": 1},
        {"accion": "quitar", "nota": "n2", "cita": "ya no necesito cochera", "mensaje": 2},
        {"accion": "reforzar", "nota": "n3", "cita": "al contado", "mensaje": 3},
        {"accion": "quitar", "nota": "n3", "cita": "al contado", "mensaje": 3},
        {"accion": "quitar", "nota": "n2", "origen": "deducido", "basada_en": ["n1"]},
    ])

    applied = apply_changes(session, lead.id, update, said_lines, [], labels, NOW)
    await session.flush()

    new_zone = await session.get(LeadNote, zone.replaced_by_id)
    assert (zone.status, new_zone.text, new_zone.category, new_zone.topic) == (
        "reemplazada", "en Hernandarias", "imprescindible", "zona")  # category and topic kept from the old note
    assert garage.status == "quitada"
    assert agents.status == "activa" and agents.times_confirmed == 2
    assert (applied.replaced, applied.removed, applied.reinforced) == (1, 1, 1)
    assert applied.rejected == ["quitar «n3»: las notas del asesor no las cambia el anotador",
                                "quitar «n2»: no existe la nota activa n2"]


async def test_the_same_note_twice_is_reinforced_and_sensitive_data_is_never_noted(session, tenant):
    lead = await a_lead(session, tenant)
    view = note(lead)
    session.add(view)
    await session.flush()
    update = NotesUpdate(cambios=[
        {"accion": "agregar", "categoria": "imprescindible", "tema": "exterior", "texto": "Sacada con vista al rio",
         "cita": "vista al río", "mensaje": 1},
        {"accion": "agregar", "categoria": "contexto", "tema": "familia", "texto": "la mamá usa silla de ruedas",
         "cita": "mi mamá usa silla de ruedas", "mensaje": 2},
        {"accion": "agregar", "categoria": "imprescindible", "tema": "ambientes", "texto": "planta baja sin escaleras",
         "cita": "necesito planta baja porque mi mamá usa silla de ruedas", "mensaje": 2},  # the quote tells why
        {"accion": "agregar", "categoria": "imprescindible", "tema": "ambientes", "texto": "planta baja sin escaleras",
         "cita": "necesito planta baja", "mensaje": 2},
    ])

    applied = apply_changes(session, lead.id, update,
                            lines("con vista al río", "necesito planta baja porque mi mamá usa silla de ruedas"), [],
                            {"n1": view}, NOW)
    await session.flush()

    assert view.times_confirmed == 2 and applied.reinforced == 1
    texts = [n.text for n in await session.scalars(select(LeadNote).where(LeadNote.id != view.id))]
    assert texts == ["planta baja sin escaleras"]  # the need, never the health detail
    saved = await session.scalar(select(LeadNote).where(LeadNote.id != view.id))
    assert saved.quote == "necesito planta baja"
    assert len(applied.rejected) == 2 and all("dato sensible" in problem for problem in applied.rejected)


def test_the_summary_is_written_by_code_from_the_active_notes():
    lead = Lead(id=None)
    notes = [note(lead, "en Ciudad del Este", topic="zona"), note(lead, "hasta USD 100.000", topic="presupuesto"),
             note(lead, "piscina", "le_gusta"), note(lead, "planta baja", "excluyente", "ambientes"),
             note(lead, "compra para invertir", "contexto", "proposito")]
    notes[1].confidence = 1.0
    gone = note(lead, "cochera", "le_gusta")
    gone.status = "quitada"

    assert summary([*notes, gone]) == ("Imprescindible: hasta USD 100.000; en Ciudad del Este.\n"
                                       "Le gusta: piscina.\nDescarta: planta baja.\nContexto: compra para invertir.")


# ---------- running it ----------

async def test_the_note_taker_reads_each_message_once_and_keeps_the_profile(session, tenant):
    lead = await a_lead(session, tenant)
    said(session, tenant, lead, "busco depto para invertir en CDE", NOW - timedelta(hours=2))
    answered(session, lead, "Encontré 2 opciones", NOW - timedelta(hours=2) + timedelta(seconds=5))
    await session.commit()
    llm = NoteTaker({"cambios": [{"accion": "agregar", "categoria": "contexto", "tema": "proposito",
                                  "texto": "compra para invertir", "cita": "para invertir", "mensaje": 1}]},
                    {"cambios": []})

    first = await update_profile(session, llm, lead.id, NOW, "claude-opus-test")
    nothing_new = await update_profile(session, llm, lead.id, NOW)
    said(session, tenant, lead, "y que tenga sacada", NOW - timedelta(minutes=50))
    await session.commit()
    later = await update_profile(session, llm, lead.id, NOW)

    profile = await session.get(LeadProfile, lead.id)
    assert first.added == 1 and nothing_new is None and later is not None
    assert len(llm.contexts) == 2  # nothing new: no AI call
    assert [m["texto"] for m in llm.contexts[0]["conversacion"]] == ["busco depto para invertir en CDE",
                                                                     "Encontré 2 opciones"]
    # only what is new, after the bot's last reply (what the new message answers)
    assert [m["texto"] for m in llm.contexts[1]["conversacion"]] == ["Encontré 2 opciones", "y que tenga sacada"]
    assert llm.contexts[1]["notas_actuales"][0] | {"cita": None} == {
        "id": "n1", "categoria": "contexto", "tema": "proposito", "texto": "compra para invertir", "cita": None,
        "origen": "dijo"}
    assert profile.summary == "Contexto: compra para invertir."
    assert profile.processed_until == NOW - timedelta(minutes=50) and profile.version == 1
    assert profile.model == "claude-opus-test" and profile.notes_since_reflection == 1


async def test_a_failing_note_taker_saves_nothing_and_reads_the_same_messages_again(session, tenant):
    lead = await a_lead(session, tenant)
    said(session, tenant, lead, "busco casa con patio", NOW - timedelta(hours=1))
    await session.commit()
    llm = NoteTaker(LLMError("down"), {"cambios": []})

    lead_id = lead.id
    with pytest.raises(LLMError):
        await update_profile(session, llm, lead_id, NOW)
    await session.rollback()
    await update_profile(session, llm, lead_id, NOW)

    assert [m["texto"] for m in llm.contexts[1]["conversacion"]] == ["busco casa con patio"]


async def test_after_ten_new_notes_it_is_asked_for_conclusions(session, tenant):
    lead = await a_lead(session, tenant)
    session.add(LeadProfile(lead_id=lead.id, summary="", notes_since_reflection=10, version=3))
    said(session, tenant, lead, "hola", NOW - timedelta(hours=1))
    await session.commit()
    llm = NoteTaker({"cambios": []})

    await update_profile(session, llm, lead.id, NOW)

    assert llm.contexts[0]["reflexionar"] is True
    assert (await session.get(LeadProfile, lead.id)).notes_since_reflection == 0


async def test_chats_are_read_when_they_ended_or_got_long(session, tenant):
    ended, talking, long_chat, read = [await a_lead(session, tenant, user) for user in ("1", "2", "3", "4")]
    said(session, tenant, ended, "gracias", NOW - timedelta(minutes=50))
    said(session, tenant, talking, "y en Luque?", NOW - timedelta(minutes=5))
    for minute in range(40):
        said(session, tenant, long_chat, f"mensaje {minute}", NOW - timedelta(minutes=40 - minute))
    said(session, tenant, read, "hola", NOW - timedelta(hours=3))
    session.add(LeadProfile(lead_id=read.id, summary="", processed_until=NOW - timedelta(hours=3),
                            notes_since_reflection=0, version=0))
    await session.commit()

    due = await leads_to_update(session, NOW, quiet_minutes=45, max_unprocessed=40, limit=10)
    failed_a_moment_ago = await leads_to_update(session, NOW, quiet_minutes=45, max_unprocessed=40, limit=10,
                                                skip={ended.id})

    assert set(due) == {ended.id, long_chat.id}
    assert failed_a_moment_ago == [long_chat.id]  # it waits, and does not hold back the others


# ---------- agents in the panel ----------

async def test_agents_see_add_correct_and_remove_notes(client, session, tenant, monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    lead = await a_lead(session, tenant)
    lead.marketing_consent, lead.consent_at, lead.consent_evidence = "opted_in", NOW, "dale"
    await session.commit()
    base = f"/api/v1/admin/leads/{lead.id}"

    added = (await client.post(f"{base}/notes", json={"category": "contexto", "text": "paga al contado"},
                               headers=KEY)).json()
    corrected = (await client.put(f"/api/v1/admin/notes/{added['id']}",
                                  json={"category": "contexto", "text": "paga al contado, sin crédito"},
                                  headers=KEY)).json()
    other = (await client.post(f"{base}/notes", json={"category": "le_gusta", "text": "piscina"}, headers=KEY)).json()
    removed = await client.delete(f"/api/v1/admin/notes/{other['id']}", headers=KEY)
    profile = (await client.get(f"{base}/profile", headers=KEY)).json()

    assert added["origin"] == "asesor" and added["confidence"] == 1.0
    assert removed.status_code == 204
    assert [n["text"] for n in profile["notes"]] == ["paga al contado, sin crédito"]
    assert {(n["text"], n["status"]) for n in profile["history"]} == {("paga al contado", "reemplazada"),
                                                                       ("piscina", "quitada")}
    assert profile["summary"] == "Contexto: paga al contado, sin crédito."
    assert profile["lead"]["consent"] == "opted_in" and profile["lead"]["consent_evidence"] == "dale"
    assert corrected["text"] == "paga al contado, sin crédito"
    assert (await client.delete(f"/api/v1/admin/notes/{other['id']}", headers=KEY)).status_code == 404
    assert (await client.post(f"{base}/notes", json={"category": "gusto", "text": "x y"}, headers=KEY)).status_code == 422


def test_the_local_model_leaves_memory_after_a_while_without_work():
    embedder = LocalEmbedder("Qwen/Qwen3-Embedding-0.6B")
    assert embedder.release_if_idle(600) is False  # never loaded
    embedder._model, embedder._last_used = object(), 0.0
    assert embedder.release_if_idle(600) is True and embedder._model is None
    import time
    embedder._model, embedder._last_used = object(), time.monotonic()
    assert embedder.release_if_idle(600) is False  # worked just now


async def test_a_note_that_joins_several_things_carries_a_quote_for_each(session, tenant):
    lead = await a_lead(session, tenant)
    said_lines = lines("Del Pro 002. Quiero ver imágenes, por favor.", "Bueno, voy a agendar para el martes")
    update = NotesUpdate(cambios=[
        {"accion": "agregar", "categoria": "le_gusta", "tema": "otro", "origen": "deducido",
         "texto": "muy interesado en PROP-002: pidió fotos y quiso visitarla", "cita": "Quiero ver imágenes",
         "mensaje": 1, "mas_citas": ["voy a agendar para el martes"]},
        {"accion": "agregar", "categoria": "le_gusta", "tema": "otro", "origen": "deducido",
         "texto": "quiere visitar la PROP-002 con su esposa", "cita": "Quiero ver imágenes", "mensaje": 1,
         "mas_citas": ["voy con mi esposa"]},
    ])

    applied = apply_changes(session, lead.id, update, said_lines, [], {}, NOW)
    await session.flush()

    saved = await session.scalar(select(LeadNote))
    assert saved.quote == "Quiero ver imágenes … voy a agendar para el martes"
    assert applied.rejected == [("agregar «quiere visitar la PROP-002 con su esposa»: "
                                 "la cita «voy con mi esposa» no está en los mensajes del cliente")]
