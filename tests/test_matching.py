"""Matches between clients and listings (RECOMMENDER.md, phase 2): note vectors, hard rules, the code's score, both
directions, versions, the AI judge's verdicts checked by code, and the panel."""
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.embeddings import HashingEmbedder
from app.ai.providers import LLMError
from app.ai.schemas import Judgment, SearchFilters
from app.core.config import settings
from app.models import (
    Lead,
    LeadNote,
    LeadNoteEmbedding,
    LeadProfile,
    LeadSearchCriteria,
    LeadSignal,
    ListingMatchState,
    Match,
    Property,
    PropertyInterest,
    PropertyMedia,
)
from app.services import judge as judge_module
from app.services.judge import apply_judgment, judge_context, judge_pending
from app.services.listing_vectors import sync_listings
from app.services.matching import (
    behaviour_fit,
    combine,
    hard_filters,
    match_lead,
    match_listing,
    place_fit,
    price_fit,
    run_matching,
    scaled,
    sync_note_vectors,
)
from app.services.usage import Backoff

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
KEY = {"X-API-Key": "test-key"}


@pytest.fixture(autouse=True)
def plain_similarities(monkeypatch):
    """Word-count vectors in tests: similarities are used as they are (0 counts 0, 1 counts 1)."""
    monkeypatch.setattr(settings, "match_sim_floor", 0.0)
    monkeypatch.setattr(settings, "match_sim_ceiling", 1.0)
    monkeypatch.setattr(settings, "usd_to_pyg", 0)


class Recording(HashingEmbedder):
    def __init__(self):
        super().__init__(256)
        self.calls: list[tuple[str, list[str]]] = []

    async def embed(self, texts, kind="document"):
        self.calls.append((kind, list(texts)))
        return await super().embed(texts, kind)


def listing(tenant, code, **fields) -> Property:
    data = {"tenant_id": tenant.id, "reference_code": code, "slug": code.lower(), "title": "Casa",
            "operation": "venta", "status": "disponible", "property_type": "casa", "price": 150_000,
            "currency": "USD", "city": "San Bernardino", "bedrooms": 3, "description": "", "amenities": []}
    return Property(**(data | fields))


def note(lead, text, category="le_gusta", topic="exterior") -> LeadNote:
    return LeadNote(lead_id=lead.id, category=category, topic=topic, text=text, origin="dijo", confidence=0.9,
                    status="activa", times_confirmed=1, created_at=NOW, last_confirmed_at=NOW)


async def a_client(session, tenant, notes: list[tuple], criteria: dict | None = None, user="9") -> Lead:
    lead = Lead(tenant_id=tenant.id, telegram_user_id=user, name="Ana", source_channel="telegram")
    session.add(lead)
    await session.flush()
    session.add(LeadProfile(lead_id=lead.id, summary="", notes_since_reflection=0, version=1))
    session.add_all(note(lead, *args) for args in notes)
    if criteria is not None:
        session.add(LeadSearchCriteria(lead_id=lead.id, is_active=True, **criteria))
    await session.commit()
    return lead


async def catalog(session, tenant) -> dict[str, Property]:
    props = {
        "LAGO": listing(tenant, "LAGO-1", title="Casa con vista al lago", description="Piscina y quincho con parrilla.",
                        amenities=["piscina", "quincho"]),
        "CIUDAD": listing(tenant, "CIUD-1", title="Casa en el centro", city="Asunción",
                          description="Cerca de oficinas y shoppings.", amenities=["cochera"]),
        "CARA": listing(tenant, "CARA-1", title="Casa con piscina y vista al lago", price=300_000,
                        description="Piscina enorme.", amenities=["piscina"]),
        "POZO": listing(tenant, "POZO-1", title="Departamento con piscina en pozo", property_type="departamento",
                        stage="en_pozo", description="Piscina en la terraza.", amenities=["piscina"]),
    }
    session.add_all(props.values())
    await session.commit()
    return props


# ---------- the score, in code ----------

def test_similarities_are_rescaled_between_what_unrelated_and_matching_texts_score(monkeypatch):
    monkeypatch.setattr(settings, "match_sim_floor", 0.40)
    monkeypatch.setattr(settings, "match_sim_ceiling", 0.60)
    assert (scaled(0.35), scaled(0.50), scaled(0.7)) == (0.0, pytest.approx(0.5), 1.0)


def test_the_score_weighs_notes_by_importance_leaves_budget_to_code_and_subtracts_dislikes():
    lead = Lead(id=uuid4())
    must, likes, budget, dislike = (note(lead, "vista al lago", "imprescindible"), note(lead, "quincho"),
                                    note(lead, "hasta USD 100.000", "imprescindible", "presupuesto"),
                                    note(lead, "nada de planta baja", "excluyente", "ambientes"))
    notes = {uuid4(): n for n in (must, likes, budget, dislike)}
    ids = list(notes)
    similarities = {ids[0]: (0.9, "foto:1"), ids[1]: (0.3, "comodidades"), ids[2]: (0.0, "datos"),
                    ids[3]: (0.5, "descripcion")}

    score = combine(similarities, notes, behaviour_fit=0.0, price=1.0, place=1.0)

    assert score.taste == pytest.approx((3 * 0.9 + 1 * 0.3) / 4)  # the budget note is not a similarity
    assert score.dislike == 0.5
    assert score.total == pytest.approx(0.40 * 0.75 - 0.25 * 0.5 + 0.10 + 0.10)
    assert score.notes[0] == {"note_id": str(ids[0]), "text": "vista al lago", "category": "imprescindible",
                              "similarity": 0.9, "piece": "foto:1"}


def test_price_place_and_behaviour_fit():
    prop = listing(Lead(tenant_id=uuid4()), "X-1", price=110_000, city="Luque", neighborhood=None)
    budget = SearchFilters(max_price=100_000, currency="USD", cities=["Luque"])
    assert price_fit(prop, budget) == pytest.approx(0.5)  # 10% over: halfway to zero at 20%
    assert price_fit(prop, None) == 1.0 and price_fit(prop, SearchFilters(max_price=200_000)) == 1.0
    assert price_fit(prop, SearchFilters(max_price=900_000_000, currency="PYG")) == 0.5  # no exchange rate
    assert place_fit(prop, budget) == 1.0 and place_fit(prop, SearchFilters(cities=["Central"])) == 1.0  # region
    assert place_fit(prop, SearchFilters(cities=["Encarnación"])) == 0.0 and place_fit(prop, None) == 1.0
    liked, disliked = uuid4(), uuid4()
    vectors = {liked: [1.0, 0.0], disliked: [0.0, 1.0]}
    assert behaviour_fit([1.0, 0.0], {liked: 3.0, disliked: -2.0}, vectors) == pytest.approx(3 / 5)
    assert behaviour_fit([1.0, 0.0], {}, vectors) == 0.0


def test_hard_rules_keep_operation_type_exclusions_and_the_budget_with_a_margin():
    wanted = SearchFilters(operation="venta", property_types=["casa"], cities=["Luque"], max_price=100_000,
                           min_bedrooms=3, exclude_zones=["Asunción"], must_have=["piscina"], currency="USD")
    hard = hard_filters(wanted)
    assert (hard.operation, hard.property_types, hard.exclude_zones, hard.max_price) == (
        "venta", ["casa"], ["Asunción"], 115_000)
    assert hard.cities == [] and hard.min_bedrooms is None and hard.must_have == []  # these weigh in the score
    assert hard_filters(None) == SearchFilters()


# ---------- notes as vectors ----------

async def test_notes_are_embedded_once_as_tastes_and_dropped_when_removed(session, tenant):
    lead = await a_client(session, tenant, [("piscina",), ("vista al lago",)])
    embedder = Recording()

    first = await sync_note_vectors(session, embedder, tenant.id)
    again = await sync_note_vectors(session, embedder, tenant.id)
    pool = await session.scalar(select(LeadNote).where(LeadNote.text == "piscina"))
    pool.status = "quitada"
    await session.commit()
    await sync_note_vectors(session, embedder, tenant.id)

    assert (first, again) == (2, 0)
    assert embedder.calls[0][0] == "query"
    rows = list(await session.scalars(select(LeadNoteEmbedding)))
    assert len(rows) == 1 and rows[0].lead_id == lead.id


# ---------- matching ----------

async def matched(session, lead) -> dict[str, Match]:
    rows = await session.execute(select(Match, Property.reference_code).join(Property, Property.id == Match.property_id)
                                 .where(Match.lead_id == lead.id))
    return {code: match for match, code in rows}


async def prepare(session, tenant, embedder, notes, criteria=None):
    props = await catalog(session, tenant)
    lead = await a_client(session, tenant, notes, criteria)
    await sync_listings(session, embedder, tenant.id)
    await sync_note_vectors(session, embedder, tenant.id)
    return props, lead


async def test_a_client_is_matched_with_what_their_search_allows_best_taste_first(session, tenant):
    embedder = HashingEmbedder(256)
    _, lead = await prepare(session, tenant, embedder, [("piscina y quincho con parrilla",), ("vista al lago",)],
                                {"operation": "venta", "property_types": ["casa"], "max_price": 200_000})

    written = await match_lead(session, embedder, lead.id, NOW)
    await session.commit()

    found = await matched(session, lead)
    assert written == 2 and set(found) == {"LAGO-1", "CIUD-1"}  # over budget + 15% and en pozo (buying) are out
    assert found["LAGO-1"].code_score > found["CIUD-1"].code_score
    assert found["LAGO-1"].status == "candidate" and found["LAGO-1"].profile_version == 1
    assert found["LAGO-1"].details["notes"][0]["text"] == "piscina y quincho con parrilla"
    assert set(found["LAGO-1"].details["parts"]) == {"taste", "dislike", "behaviour", "price", "place", "crowd",
                                                     "style"}


async def test_listings_they_know_or_discarded_are_not_offered_and_what_they_liked_pulls(session, tenant):
    embedder = HashingEmbedder(256)
    props, lead = await prepare(session, tenant, embedder, [("piscina",)], {"operation": "inversion"})
    session.add(LeadSignal(lead_id=lead.id, property_id=props["LAGO"].id, kind="visita", created_at=NOW))
    session.add(PropertyInterest(lead_id=lead.id, property_id=props["CIUDAD"].id, status="descartada"))
    session.add(listing(tenant, "VIST-1", title="Casa con piscina ya vista"))
    await session.commit()
    seen = await session.scalar(select(Property).where(Property.reference_code == "VIST-1"))
    session.add(PropertyInterest(lead_id=lead.id, property_id=seen.id, status="vista"))  # seen before signals existed
    await session.commit()
    await sync_listings(session, embedder, tenant.id)

    await match_lead(session, embedder, lead.id, NOW)
    await session.commit()

    found = await matched(session, lead)
    assert set(found) == {"CARA-1", "POZO-1"}  # investing: en pozo too; the visited, seen and discarded ones are out
    assert found["CARA-1"].details["parts"]["behaviour"] > found["POZO-1"].details["parts"]["behaviour"]


async def test_a_judgment_is_kept_until_the_client_or_the_listing_changes(session, tenant):
    embedder = HashingEmbedder(256)
    props, lead = await prepare(session, tenant, embedder, [("piscina",)], {})
    await match_lead(session, embedder, lead.id, NOW)
    found = await matched(session, lead)
    lake, city = found["LAGO-1"], found["CIUD-1"]
    lake.status, lake.judge_score, lake.judge_version = "suggested", 90, 1
    city.status = "dismissed"
    await session.commit()

    await match_lead(session, embedder, lead.id, NOW)  # nothing changed
    assert (lake.status, lake.judge_score) == ("suggested", 90)
    props["LAGO"].description = "Ahora con quincho nuevo."
    await sync_listings(session, embedder, tenant.id)
    await match_lead(session, embedder, lead.id, NOW)  # the listing changed: judged again

    assert (lake.status, lake.judge_score, lake.judge_version) == ("candidate", None, None)
    assert city.status == "dismissed"  # an agent's decision stays


async def test_a_listing_that_changes_is_matched_to_every_client_and_expires_when_sold(session, tenant):
    embedder = HashingEmbedder(256)
    props, lead = await prepare(session, tenant, embedder, [("piscina",)], {})
    other = await a_client(session, tenant, [("cochera",)], user="10")
    await sync_note_vectors(session, embedder, tenant.id)

    written = await match_listing(session, embedder, props["LAGO"], NOW)
    props["LAGO"].status = "vendida"
    await match_listing(session, embedder, props["LAGO"], NOW)
    await session.commit()

    assert written == 2
    statuses = {m.lead_id: m.status for m in await session.scalars(select(Match))}
    assert statuses == {lead.id: "expired", other.id: "expired"}


async def test_a_run_matches_changed_clients_then_changed_listings_once(session, tenant):
    embedder = HashingEmbedder(256)
    _, lead = await prepare(session, tenant, embedder, [("piscina",)], {})

    first = await run_matching(session, embedder, tenant.id, NOW)
    second = await run_matching(session, embedder, tenant.id, NOW)
    session.add(listing(tenant, "NUEV-1", title="Casa nueva con piscina"))
    await session.commit()
    await sync_listings(session, embedder, tenant.id)
    third = await run_matching(session, embedder, tenant.id, NOW)

    assert (first.clients, first.matches) == (1, 4) and first.listings == 4  # the client's matches are not redone
    assert (second.clients, second.listings, second.matches) == (0, 0, 0)
    assert (third.clients, third.listings, third.matches) == (0, 1, 1)
    assert (await session.get(LeadProfile, lead.id)).matched_version == 1
    assert len(list(await session.scalars(select(ListingMatchState)))) == 5


# ---------- the AI judge, checked by code ----------

async def judged_setup(session, tenant):
    embedder = HashingEmbedder(256)
    props, lead = await prepare(session, tenant, embedder,
                                [("vista al lago", "imprescindible", "vista"), ("quincho",),
                                 ("nada de planta baja", "excluyente", "ambientes")], {})
    session.add(PropertyMedia(property_id=props["LAGO"].id, url="/photos/l.jpg", description="Vista: lago desde el living"))
    await session.commit()
    await match_lead(session, embedder, lead.id, NOW)
    await session.commit()
    match = (await matched(session, lead))["LAGO-1"]
    return match, lead


async def test_the_judge_sees_the_listing_data_and_photos_and_may_only_cite_them(session, tenant):
    match, _ = await judged_setup(session, tenant)

    context, labels, proofs = await judge_context(session, match)

    assert [n["texto"] for n in context["cliente"]["notas"]] == ["vista al lago", "quincho", "nada de planta baja"]
    assert context["propiedad"]["fotos"] == [{"id": "foto1", "descripcion": "Vista: lago desde el living"}]
    assert "descripcion" not in context["propiedad"]["datos"] and context["propiedad"]["datos"]["precio"] == "USD 150.000"
    assert {"foto1", "descripcion", "titulo", "comodidades", "precio"} <= proofs and "foto2" not in proofs
    assert list(labels) == ["n1", "n2", "n3"]


async def test_verdicts_without_proof_become_unknown_and_a_dealbreaker_rejects(session, tenant, monkeypatch):
    match, _ = await judged_setup(session, tenant)
    context, labels, proofs = await judge_context(session, match)
    judgment = Judgment(veredictos=[
        {"nota": "n1", "cumple": "si", "prueba": "foto1", "detalle": "lago desde el living"},
        {"nota": "n2", "cumple": "si", "prueba": "foto7"},           # a photo it does not have
        {"nota": "n9", "cumple": "si", "prueba": "titulo"},          # a note that does not exist
    ], puntaje=88, para_cliente="Tiene vista al lago, como buscabas", para_asesor="Vista al lago confirmada en foto.")

    apply_judgment(match, judgment, labels, proofs, context, NOW)

    assert [(v["text"], v["meets"]) for v in match.verdicts] == [("vista al lago", "si"), ("quincho", "no_se"),
                                                                 ("nada de planta baja", "no_se")]
    assert (match.status, match.judge_score, match.judge_version) == ("suggested", 88, judge_module.JUDGE_VERSION)
    assert match.for_client == "Tiene vista al lago, como buscabas"

    vetoed = Judgment(veredictos=[{"nota": "n3", "cumple": "no", "prueba": "descripcion"}], puntaje=80,
                      para_cliente="Te va a encantar, son 3 dormitorios", para_asesor="Está a 2 km del lago y sale 99.000.")
    apply_judgment(match, vetoed, labels, proofs, context, NOW)

    assert (match.status, match.judge_score) == ("rejected", 30)  # a dealbreaker it fails, whatever the score
    assert match.for_client is None  # a number in the client's line: dropped
    assert match.for_agent == "No cumple: nada de planta baja. Sin datos: vista al lago; quincho."  # "2 km", "99.000"
    monkeypatch.setattr(settings, "judge_min_score", 90)
    apply_judgment(match, Judgment(puntaje=85), labels, proofs, context, NOW)
    assert match.status == "weak"


class FakeJudge:
    def __init__(self):
        self.seen = []

    async def structured(self, system, context, history, schema):
        self.seen.append(context["propiedad"]["codigo"])
        return Judgment(veredictos=[{"nota": "n1", "cumple": "si", "prueba": "titulo"}], puntaje=75)


async def test_only_each_clients_best_pairs_are_judged_and_once(session, tenant, monkeypatch):
    _, lead = await judged_setup(session, tenant)
    monkeypatch.setattr(settings, "judge_per_client", 1)
    monkeypatch.setattr(settings, "judge_per_listing", 0)
    llm = FakeJudge()

    first = await judge_pending(session, llm, tenant.id, NOW)
    again = await judge_pending(session, llm, tenant.id, NOW)

    best = max((await matched(session, lead)).values(), key=lambda m: m.code_score)
    assert (first, again) == (1, 0) and len(llm.seen) == 1
    assert best.status == "suggested" and best.judge_score == 75


class FailsOnce(FakeJudge):
    """The judge failing on its first pair (no valid answer after its attempts, each one paid), then answering."""

    async def structured(self, system, context, history, schema):
        if not self.seen:
            self.seen.append(context["propiedad"]["codigo"])
            raise LLMError("no valid answer after 3 attempts (invalid object)")
        return await super().structured(system, context, history, schema)


async def test_a_pair_that_fails_does_not_stop_the_others_and_waits_before_it_is_paid_again(session, tenant,
                                                                                            monkeypatch):
    await judged_setup(session, tenant)
    tenant_id = tenant.id
    monkeypatch.setattr(settings, "judge_per_client", 5)
    llm, backoff = FailsOnce(), Backoff()

    first = await judge_pending(session, llm, tenant_id, NOW, backoff=backoff)
    calls = len(llm.seen)
    next_minute = await judge_pending(session, llm, tenant_id, NOW + timedelta(minutes=1), backoff=backoff)
    calls_by_then = len(llm.seen)
    later = await judge_pending(session, llm, tenant_id, NOW + timedelta(minutes=11), backoff=backoff)

    assert calls >= 2 and first == calls - 1  # the pairs after the failing one were judged
    assert next_minute == 0 and calls_by_then == calls  # the failing pair was not paid for again a minute later
    assert later == 1 and llm.seen[-1] == llm.seen[0] and not backoff.failures


class LongClientLine(FakeJudge):
    async def structured(self, system, context, history, schema):
        judgment = await super().structured(system, context, history, schema)
        return judgment.model_copy(update={"para_cliente": "Tiene la vista al lago y el quincho que buscás. " * 8})


async def test_a_client_line_too_long_for_the_message_is_dropped_not_cut(session, tenant):
    match, _ = await judged_setup(session, tenant)

    judged = await judge_pending(session, LongClientLine(), tenant.id, NOW)  # the database keeps up to 300 characters

    assert judged >= 1 and match.status == "suggested" and match.judge_score == 75
    assert match.for_client is None and match.for_agent


# ---------- the panel ----------

async def test_agents_see_matches_both_ways_and_can_dismiss_one(client, session, tenant, monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    match, lead = await judged_setup(session, tenant)
    match.status, match.judge_score, match.for_agent = "suggested", 91, "Vista al lago en la foto 1."
    await session.commit()

    for_client = (await client.get(f"/api/v1/admin/leads/{lead.id}/matches", headers=KEY)).json()
    for_listing = (await client.get(f"/api/v1/admin/properties/{match.property_id}/matches", headers=KEY)).json()
    dismissed = await client.post(f"/api/v1/admin/matches/{match.id}/dismiss", headers=KEY)
    after = (await client.get(f"/api/v1/admin/leads/{lead.id}/matches", headers=KEY)).json()

    assert for_client[0]["property"]["code"] == "LAGO-1" and for_client[0]["judge_score"] == 91
    assert for_listing[0]["lead"] == {"id": str(lead.id), "name": "Ana", "phone": None, "consent": "unknown",
                                      "language": "es"}
    assert dismissed.json()["status"] == "dismissed"
    assert "LAGO-1" not in [m["property"]["code"] for m in after]



async def test_a_listing_shown_in_a_list_and_then_looked_at_counts_as_seen(session, tenant):
    from app.dialogue.records import mark_interest

    props = await catalog(session, tenant)
    lead = await a_client(session, tenant, [("piscina",)])
    await mark_interest(session, lead, [props["LAGO"], props["CIUDAD"]], "sugerida")
    session.add(PropertyInterest(lead_id=lead.id, property_id=props["CARA"].id, status="descartada"))
    await session.flush()
    await mark_interest(session, lead, [props["LAGO"], props["CARA"]], "vista")
    await mark_interest(session, lead, [props["LAGO"]], "sugerida")  # shown again later: still seen

    statuses = dict((await session.execute(select(Property.reference_code, PropertyInterest.status)
                                           .join(Property, Property.id == PropertyInterest.property_id))).all())
    assert statuses == {"LAGO-1": "vista", "CIUD-1": "sugerida", "CARA-1": "descartada"}
