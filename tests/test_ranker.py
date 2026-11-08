"""The trained ranker (RECOMMENDER.md, phase 5): what it learns from, when it may replace the hand weights, when it is
retired, how it orders what the judge sees, and the panel."""
import random
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from test_matching import NOW, FakeJudge, judged_setup, matched, prepare

from app.ai.embeddings import HashingEmbedder
from app.core.config import settings
from app.models import Match, RankerModel, RecommendationLog
from app.services import ranker
from app.services.judge import judge_match, pending
from app.services.matching import Extras, match_lead
from app.services.ranker import Example, fit, label_of

KEY = {"X-API-Key": "test-key"}


@pytest.fixture(autouse=True)
def plain(monkeypatch):
    monkeypatch.setattr(settings, "match_sim_floor", 0.0)
    monkeypatch.setattr(settings, "match_sim_ceiling", 1.0)
    monkeypatch.setattr(settings, "usd_to_pyg", 0)
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    ranker._cache.clear()


def features(rng: random.Random, style: float | None = None) -> dict:
    return {"taste": rng.random(), "dislike": rng.random() * 0.3, "behaviour": rng.random(), "price": rng.random(),
            "place": rng.choice([0.0, 1.0]), "style": rng.random() if style is None else style, "crowd": None,
            "crowd_support": 0, "notes": rng.randint(1, 8), "photos": rng.randint(0, 20)}


def cases(count: int, human: bool = True, seed: int = 0, start=NOW, inverted: bool = False) -> list[Example]:
    """Pairs whose real outcome depends on the photos' style (which the hand weights barely count), with 5% noise."""
    rng = random.Random(seed)
    found = []
    clients = [uuid4() for _ in range(max(count // 4, 3))]
    for number in range(count):
        row = features(rng)
        good = (row["style"] > 0.5) != inverted
        if rng.random() < 0.05:
            good = not good
        found.append(Example(row, int(good), 1.0 if human else settings.ranker_judge_weight, human,
                             start + timedelta(hours=number), rng.choice(clients)))
    return found


# ---------- what it learns from ----------

def test_labels_come_from_agents_and_clients_and_at_lower_weight_from_the_judge():
    def row(**fields):
        return RecommendationLog(**({"stage": "judged", "features": {}} | fields))

    assert label_of(row(agent_label="up")) == (1, 1.0, True)
    assert label_of(row(agent_label="down", judge_input={}, features={"status": "suggested"})) == (0, 1.0, True)
    assert label_of(row(stage="sent", outcome="pidio_visita")) == (1, 1.0, True)
    assert label_of(row(stage="sent", outcome="baja")) == (0, 1.0, True)
    assert label_of(row(stage="sent", outcome=None)) is None  # not known yet
    assert label_of(row(judge_input={}, features={"status": "suggested"})) == (1, 0.3, False)
    assert label_of(row(judge_input={}, features={"status": "rejected"})) == (0, 0.3, False)
    assert label_of(row(features={"status": "candidate"})) is None


# ---------- when it may replace the hand weights ----------

def test_with_few_cases_nothing_is_trained_and_with_only_the_judge_it_stays_in_the_shadow():
    assert fit(cases(10)) is None
    trained = fit(cases(200, human=False))
    assert trained is not None and not trained.passes
    assert trained.reason.startswith("En sombra: para probarlo faltan")


def test_it_takes_over_only_when_it_orders_real_outcomes_clearly_better():
    trained = fit(cases(240))

    assert trained.passes and trained.reason.startswith("Activo")
    metrics = trained.metrics
    assert metrics["auc_model_human"] >= metrics["auc_hand_human"] + settings.ranker_min_gain
    assert metrics["importance"][0]["feature"] == "style"  # it found what matters
    assert metrics["test_human"] == 60 and metrics["cases"] == 240


def test_no_better_than_the_hand_weights_means_shadow(monkeypatch):
    monkeypatch.setattr(settings, "match_weight_style", 5.0)  # the hand weights already count style heavily
    trained = fit(cases(240))
    assert not trained.passes and "todavía no ordena mejor" in trained.reason


# ---------- stored, used, retired ----------

async def labeled(session, tenant, lead, examples: list[Example]) -> None:
    session.add_all(RecommendationLog(tenant_id=tenant.id, lead_id=lead.id, stage="judged", features=e.features,
                                      agent_label="up" if e.label else "down", created_at=e.at, labeled_at=e.at)
                    for e in examples)
    await session.commit()


async def test_an_active_ranker_orders_what_the_judge_sees(session, tenant, monkeypatch):
    embedder = HashingEmbedder(256)
    _, lead = await prepare(session, tenant, embedder, [("piscina y quincho con parrilla",), ("vista al lago",)],
                            {"operation": "venta", "property_types": ["casa"], "max_price": 200_000})
    await match_lead(session, embedder, lead.id, NOW)
    await session.commit()
    found = await matched(session, lead)
    lago, city = found["LAGO-1"], found["CIUD-1"]
    lago.details = lago.details | {"features": features(random.Random(1), style=0.1) | {"taste": 0.9}}
    city.details = city.details | {"features": features(random.Random(2), style=0.9) | {"taste": 0.2}}
    await session.commit()
    monkeypatch.setattr(settings, "judge_per_client", 1)
    monkeypatch.setattr(settings, "judge_per_listing", 0)
    assert [m.id for m in await pending(session, tenant.id, 5)] == [lago.id]  # hand weights: the best taste
    await labeled(session, tenant, lead, cases(240))

    row = await ranker.train(session, tenant.id, NOW)

    assert row.status == "active" and row.version == 1 and row.library == ranker.library()
    await session.refresh(lago)
    await session.refresh(city)
    assert city.rank_score > lago.rank_score and city.rank_model == 1
    assert [m.id for m in await pending(session, tenant.id, 5)] == [city.id]  # now: what the ranker learned
    await match_lead(session, embedder, lead.id, NOW, extras=Extras(ranker=await ranker.serving(session, tenant.id)))
    await session.commit()
    await session.refresh(lago)
    assert lago.rank_model == 1 and lago.rank_score is not None  # new matching runs are scored by it too


async def test_a_ranker_that_stops_being_better_is_retired_and_the_hand_weights_come_back(session, tenant):
    _, lead = await judged_setup(session, tenant)
    await labeled(session, tenant, lead, cases(240))
    first = await ranker.train(session, tenant.id, NOW)
    assert first.status == "active"
    # Clients changed: newer outcomes now go the other way.
    await labeled(session, tenant, lead, cases(240, seed=1, start=NOW + timedelta(days=30), inverted=True))

    second = await ranker.train(session, tenant.id, NOW + timedelta(days=60))

    await session.refresh(first)
    assert second.status == "shadow" and first.status == "retired"
    assert first.reason.startswith("Retirado: con los casos más nuevos ya no ordena mejor")
    assert not await ranker.is_active(session, tenant.id)


async def test_a_model_saved_by_another_library_version_is_not_used(session, tenant):
    _, lead = await judged_setup(session, tenant)
    await labeled(session, tenant, lead, cases(240))
    row = await ranker.train(session, tenant.id, NOW)
    row.library = "scikit-learn 0.1"
    await session.commit()
    ranker._cache.clear()

    assert await ranker.serving(session, tenant.id) is None


async def test_it_is_retrained_daily_when_there_are_new_labels(session, tenant, monkeypatch):
    _, lead = await judged_setup(session, tenant)
    assert await ranker.due(session, tenant.id, NOW)  # never trained
    await labeled(session, tenant, lead, cases(240))  # labeled over the 10 days after NOW
    trained_at = NOW + timedelta(days=11)
    await ranker.train(session, tenant.id, trained_at)
    assert not await ranker.due(session, tenant.id, trained_at + timedelta(hours=2))
    assert not await ranker.due(session, tenant.id, trained_at + timedelta(hours=30))  # a day later, nothing new
    await labeled(session, tenant, lead, cases(settings.ranker_retrain_labels, seed=3,
                                               start=trained_at + timedelta(hours=1)))
    assert await ranker.due(session, tenant.id, trained_at + timedelta(hours=30))


async def test_each_judgment_keeps_the_rankers_inputs_for_the_next_training(session, tenant):
    match, _ = await judged_setup(session, tenant)

    await judge_match(session, FakeJudge(), match, NOW)
    await session.commit()

    row = await session.scalar(select(RecommendationLog).where(RecommendationLog.match_id == match.id))
    assert {"crowd_support", "budget_ratio", "photos", "listing_days", "rank_score"} <= set(row.features)
    assert row.features["photos"] == 1


# ---------- the panel ----------

async def test_the_panel_shows_what_orders_the_suggestions_and_can_train_now(client, session, tenant):
    _, lead = await judged_setup(session, tenant)

    before = (await client.get("/api/v1/admin/ranker", headers=KEY)).json()
    nothing = (await client.post("/api/v1/admin/ranker/train", headers=KEY)).json()
    await labeled(session, tenant, lead, cases(240))
    trained = (await client.post("/api/v1/admin/ranker/train", headers=KEY)).json()
    results = (await client.get("/api/v1/admin/metrics", headers=KEY)).json()

    assert before["ordering"] == "hand_weights" and before["active"] is None and before["labels"]["human"] == 0
    assert nothing["trained"] is False
    assert trained["trained"] and trained["ordering"] == "ranker" and trained["active"]["version"] == 1
    assert trained["active"]["metrics"]["importance"][0]["name"] == "estilo de las fotos"
    assert results["ranker"]["labels"]["human"] == 240
    shown = (await client.get(f"/api/v1/admin/leads/{lead.id}/matches", headers=KEY)).json()
    assert all(m["rank_score"] is not None for m in shown)
    session.expire_all()  # the panel trained it in its own session
    assert await session.scalar(select(RankerModel.status)) == "active"
    assert all(m.rank_model == 1 for m in await session.scalars(select(Match).where(Match.status == "candidate")))
