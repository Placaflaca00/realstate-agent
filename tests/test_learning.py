"""Measure and learn (RECOMMENDER.md, phase 4): the decision log with snapshots and labels, agents' 👍/👎, the judge's
examples, exploration, the AI's cost and budget, night batches, and the panel's Resultados."""
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from test_matching import FakeJudge, judged_setup, matched

from app.ai.providers import AnthropicProvider
from app.ai.schemas import Judgment
from app.core.config import settings
from app.models import AiUsage, JudgeBatch, LeadNote, Match, Opportunity, Property, RecommendationLog
from app.services import judge_batch, metrics, outreach, usage
from app.services.judge import judge_context, judge_match
from app.services.learning import examples, label_match

NOW = datetime(2026, 11, 10, 15, 0, tzinfo=UTC)
KEY = {"X-API-Key": "test-key"}


# ---------- what the AI costs ----------

def test_usage_is_read_from_both_providers_and_priced_at_list_prices():
    assert usage.tokens({"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 5000,
                         "cache_creation_input_tokens": 100}) == (1000, 200, 5000, 100)
    assert usage.tokens({"prompt_tokens": 50, "completion_tokens": 7}) == (50, 7, 0, 0)
    assert usage.cost("claude-opus-5-5", 1_000_000, 100_000) == pytest.approx(4 + 2)
    assert usage.cost("claude-opus-5-5", 1_000_000, 100_000, batch=True) == pytest.approx(3)
    assert usage.cost("claude-haiku-5-5", 0, 0, cache_read=1_000_000) == pytest.approx(0.01)
    assert usage.cost("openai/gpt-oss-120b", 10, 10) is None  # no price loaded: counted, not priced


async def test_every_call_is_recorded_and_the_background_budget_is_checked(engine, session, monkeypatch):
    factory = async_sessionmaker(engine, expire_on_commit=False)
    await usage.Meter("juez", factory)("claude-opus-5-5", {"input_tokens": 500_000, "output_tokens": 100_000})
    await usage.Meter("chat", factory)("claude-haiku-5-5", {"input_tokens": 1_000_000, "output_tokens": 0})
    await usage.Meter("juez", factory)("claude-opus-5-5", {"input_tokens": 500_000}, batch=True)
    monkeypatch.setattr(settings, "recommender_daily_budget_usd", 5.0)

    rows = list(await session.scalars(select(AiUsage).order_by(AiUsage.created_at)))
    over, spent = await usage.background_over_budget(session, datetime.now(UTC))

    assert [(r.purpose, r.cost_usd, r.batch) for r in rows] == [("juez", 4.0, False), ("chat", 0.1, False),
                                                                ("juez", 1.0, True)]
    assert (over, spent) == (True, 5.0)  # the chat does not count against the background budget
    monkeypatch.setattr(settings, "recommender_daily_budget_usd", 0)
    assert (await usage.background_over_budget(session, datetime.now(UTC)))[0] is False  # 0 = no limit


async def test_providers_report_what_each_answered_call_used():
    seen = []

    async def meter(model, used, batch=False):
        seen.append((model, used))

    def answer(request):
        return httpx.Response(200, json={"content": [{"type": "text", "text": '{"intent": "saludo"}'}],
                                         "usage": {"input_tokens": 10, "output_tokens": 3}})

    from app.ai.schemas import Understanding

    llm = AnthropicProvider("k", "claude-haiku-5-5", http=httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    llm.meter = meter
    await llm.structured("sistema", {}, [{"role": "user", "content": "hola"}], Understanding)
    assert seen == [("claude-haiku-5-5", {"input_tokens": 10, "output_tokens": 3})]


# ---------- the decision log and agents' 👍/👎 ----------

async def test_each_judgment_is_logged_with_a_snapshot_and_what_the_judge_saw(session, tenant):
    match, _ = await judged_setup(session, tenant)

    await judge_match(session, FakeJudge(), match, NOW)
    await session.commit()

    row = await session.scalar(select(RecommendationLog).where(RecommendationLog.match_id == match.id))
    assert row.stage == "judged" and row.judge_input["propiedad"]["codigo"] == "LAGO-1"
    assert row.features["judge_score"] == 75 and row.features["type"] == "casa"
    assert row.features["imprescindible_si"] == 1 and row.features["notes"] == 3
    assert {"taste", "dislike", "behaviour", "price", "place"} <= set(row.features)


async def test_a_thumbs_down_with_a_reason_becomes_a_note_and_a_label(session, tenant):
    match, lead = await judged_setup(session, tenant)
    await judge_match(session, FakeJudge(), match, NOW)
    others = [m for m in (await matched(session, lead)).values() if m.id != match.id]

    await label_match(session, match, "down", "le queda lejos del trabajo", NOW)
    await label_match(session, others[0], "up", None, NOW)
    await session.commit()

    assert (match.status, match.agent_label) == ("dismissed", "down")
    note = await session.scalar(select(LeadNote).where(LeadNote.origin == "asesor"))
    assert (note.category, note.text) == ("no_le_gusta", "le queda lejos del trabajo (sobre LAGO-1)")
    labels = {row.match_id: (row.agent_label, row.agent_reason)
              for row in await session.scalars(select(RecommendationLog))}
    assert labels[match.id] == ("down", "le queda lejos del trabajo")
    assert labels[others[0].id] == ("up", None)  # rated before the judge saw it: logged anyway


async def test_the_judge_is_shown_the_agents_decisions_on_other_clients(session, tenant):
    from test_matching import a_client

    match, lead = await judged_setup(session, tenant)
    await judge_match(session, FakeJudge(), match, NOW)
    await label_match(session, match, "down", "muy cara para lo que busca", NOW)
    other = await a_client(session, tenant, [("piscina",)], user="20")
    prop = await session.get(Property, match.property_id)
    session.add(Match(tenant_id=tenant.id, lead_id=other.id, property_id=prop.id, status="candidate", details={},
                      profile_version=1, listing_version="x"))
    await session.commit()
    their_match = (await matched(session, other))["LAGO-1"]

    shown = await examples(session, tenant.id, other.id, "casa")
    context, _, _ = await judge_context(session, their_match)
    own = await examples(session, tenant.id, lead.id, "casa")

    assert shown == [{"cliente": "", "propiedad": "LAGO-1 Casa con vista al lago (casa, San Bernardino, USD 150.000)",
                      "asesor": "no le sirve", "motivo": "muy cara para lo que busca"}]
    assert context["ejemplos_de_la_inmobiliaria"] == shown
    assert own == []  # a client's own pairs are not examples for them


# ---------- messages: 👍, exploration, snapshots and outcomes ----------

async def test_an_agents_thumbs_up_lets_a_weak_match_be_offered_and_exploration_tries_the_second(session, tenant):
    match, lead = await judged_setup(session, tenant)
    found = await matched(session, lead)
    weak = found["CIUD-1"]
    weak.status, weak.judge_score = "weak", 40
    match.status, match.judge_score = "suggested", 95
    await session.commit()

    best = await outreach.similar(session, lead.id, [], 85, chance=lambda: 0.99)
    await label_match(session, weak, "up", None, NOW)
    approved_first = await outreach.similar(session, lead.id, [], 85, chance=lambda: 0.99)
    explored = await outreach.similar(session, lead.id, [], 85, chance=lambda: 0.0)

    assert best.listing.reference_code == "LAGO-1"
    assert approved_first.listing.reference_code == "CIUD-1"  # an agent's 👍 goes first
    assert explored.listing.reference_code == "LAGO-1" and explored.facts["explore"] is True


async def test_a_sent_message_is_logged_and_its_outcome_labels_it(session, tenant):
    match, lead = await judged_setup(session, tenant)
    lead.marketing_consent, lead.telegram_user_id = "opted_in", "77"
    lead.last_contact_at = NOW - timedelta(days=40)
    match.status, match.judge_score = "suggested", 90
    await session.commit()
    draft = await outreach.best_draft(session, lead, await outreach.settings_of(session, tenant.id), NOW)
    opportunity = await outreach.create(session, lead, draft, NOW)
    opportunity.status, opportunity.sent_by = "queued", "panel"
    await session.commit()

    class Sender:
        channel = "telegram"

        async def send(self, lead, text):
            return "sent"

    await outreach.send_queued(session, Sender(), tenant.id, NOW)
    await outreach.record_answer(session, opportunity, "fotos", NOW + timedelta(days=1))
    await session.commit()

    row = await session.scalar(select(RecommendationLog).where(RecommendationLog.stage == "sent"))
    assert (row.opportunity_id, row.outcome) == (opportunity.id, "pidio_fotos")
    assert row.features["kind"] == "parecida" and row.features["days_quiet"] == 40
    assert row.features["judge_score"] == 90 and row.features["status"] == "suggested"  # as it was when sent


# ---------- night batches ----------

async def test_night_judgments_go_in_one_batch_and_come_back_unless_the_match_changed(session, tenant, monkeypatch):
    monkeypatch.setattr(settings, "judge_per_client", 5)
    await judged_setup(session, tenant)
    calls = []

    def api(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        if request.method == "POST":
            body = json.loads(request.content)
            api.ids = [r["custom_id"] for r in body["requests"]]
            assert body["requests"][0]["params"]["model"] == "claude-opus-test"
            return httpx.Response(200, json={"id": "msgbatch_1", "processing_status": "in_progress"})
        if request.url.path.endswith("/results"):
            verdict = {"veredictos": [{"nota": "n1", "cumple": "si", "prueba": "titulo"}], "puntaje": 88}
            lines = [{"custom_id": custom_id, "result": {"type": "succeeded", "message": {
                "content": [{"type": "text", "text": json.dumps(verdict)}],
                "usage": {"input_tokens": 1000, "output_tokens": 100}}}} for custom_id in api.ids[:-1]]
            lines.append({"custom_id": api.ids[-1], "result": {"type": "errored"}})
            return httpx.Response(200, text="\n".join(json.dumps(line) for line in lines))
        return httpx.Response(200, json={"processing_status": "ended",
                                         "results_url": "https://api.anthropic.com/v1/messages/batches/msgbatch_1/results"})

    judge = AnthropicProvider("k", "claude-opus-test", http=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    metered = []

    async def meter(model, used, batch=False):
        metered.append(batch)

    judge.meter = meter
    batch = await judge_batch.submit(session, judge, tenant.id, NOW)
    again = await judge_batch.submit(session, judge, tenant.id, NOW)  # those are waiting: not sent twice
    first, *middle, last = [await session.get(Match, UUID(batch.requests[cid]["match_id"])) for cid in api.ids]
    first.listing_version = "changed"  # the listing changed while its judgment waited
    await session.commit()
    judged = await judge_batch.collect(session, judge, tenant.id, NOW)

    assert len(api.ids) == 4 and again is None
    assert (await session.scalar(select(JudgeBatch))).status == "ended"
    assert judged == 2 and metered == [True, True, True]  # the errored one cost nothing
    assert [m.judge_score for m in middle] == [88, 88]
    assert first.judge_score is None  # not given a verdict for the old version: judged again
    assert (last.status, last.judge_score) == ("candidate", None)  # errored: tried again


async def test_a_verdict_that_cannot_be_saved_does_not_keep_its_batch_open_nor_count_its_cost_twice(
        session, tenant, monkeypatch):
    monkeypatch.setattr(settings, "judge_per_client", 5)
    await judged_setup(session, tenant)
    tenant_id = tenant.id

    def api(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            api.ids = [r["custom_id"] for r in json.loads(request.content)["requests"]]
            return httpx.Response(200, json={"id": "msgbatch_2", "processing_status": "in_progress"})
        if request.url.path.endswith("/results"):
            verdict = {"veredictos": [{"nota": "n1", "cumple": "si", "prueba": "titulo"}], "puntaje": 88}
            return httpx.Response(200, text="\n".join(json.dumps({"custom_id": custom_id, "result": {
                "type": "succeeded", "message": {"content": [{"type": "text", "text": json.dumps(verdict)}],
                                                 "usage": {"input_tokens": 1000, "output_tokens": 100}}}})
                for custom_id in api.ids))
        return httpx.Response(200, json={"processing_status": "ended"})

    judge = AnthropicProvider("k", "claude-opus-test", http=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    metered = []

    async def meter(model, used, batch=False):
        metered.append(batch)

    judge.meter = meter
    await judge_batch.submit(session, judge, tenant_id, NOW)
    save, saves = judge_batch.save_judgment, []

    async def refused_once(*args, **kwargs):
        saves.append(1)
        if len(saves) == 1:
            raise RuntimeError("the database refused this verdict")
        await save(*args, **kwargs)

    monkeypatch.setattr(judge_batch, "save_judgment", refused_once)
    judged = await judge_batch.collect(session, judge, tenant_id, NOW)
    next_minute = await judge_batch.collect(session, judge, tenant_id, NOW + timedelta(minutes=1))

    assert len(api.ids) >= 2 and judged == len(api.ids) - 1 and next_minute == 0
    assert len(metered) == len(api.ids)  # each verdict's cost counted once: the budget is not filled with repeats
    assert await session.scalar(select(JudgeBatch.status)) == "ended"


def test_batch_hours_follow_the_agencys_clock(monkeypatch):
    monkeypatch.setattr(settings, "judge_batch_start_hour", 0)
    monkeypatch.setattr(settings, "judge_batch_end_hour", 6)
    assert judge_batch.in_batch_hours(datetime(2026, 11, 10, 5, 0, tzinfo=UTC))  # 02:00 in Asunción
    assert not judge_batch.in_batch_hours(datetime(2026, 11, 10, 15, 0, tzinfo=UTC))  # 12:00


# ---------- Resultados ----------

async def test_results_count_messages_agents_and_cost(client, session, tenant, monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    _, lead = await judged_setup(session, tenant)
    now = datetime.now(UTC)

    def message(outcome, kind="parecida", explore=False):
        session.add(Opportunity(tenant_id=tenant.id, lead_id=lead.id, kind=kind, text="x", status="sent",
                                facts={"explore": True} if explore else {}, created_by="sistema", edited=False,
                                created_at=now, sent_at=now - timedelta(days=1), sent_by="automatico",
                                outcome=outcome))

    message("pidio_visita")
    message("sin_respuesta", explore=True)
    message("respondio", kind="recordatorio")
    message(None)
    session.add_all([
        RecommendationLog(tenant_id=tenant.id, lead_id=lead.id, stage="judged", features={"judge_score": 90},
                          agent_label="up", labeled_at=now),
        RecommendationLog(tenant_id=tenant.id, lead_id=lead.id, stage="judged", features={"judge_score": 40},
                          agent_label="down", labeled_at=now),
        AiUsage(purpose="juez", model="claude-opus-5-5", cost_usd=1.5),
        AiUsage(purpose="chat", model="claude-haiku-5-5", cost_usd=0.25),
    ])
    await session.commit()

    result = (await client.get("/api/v1/admin/metrics?days=30", headers=KEY)).json()

    m = result["messages"]
    assert (m["sent"], m["automatic"], m["answer_rate"], m["visit_rate"]) == (4, 4, round(2 / 3, 3), round(1 / 3, 3))
    assert m["by_kind"]["parecida"] == {"sent": 3, "answered": 1, "answer_rate": 0.5}
    assert m["explored"] == {"sent": 1, "answered": 0}
    assert result["agents"] | {} == {"up": 1, "down": 1, "up_rate_judge_high": 1.0, "up_rate_judge_low": 0.0,
                                     "judge_bar": 85}
    assert result["cost"]["by_purpose"] == {"juez": 1.5, "chat": 0.25} and result["cost"]["background_today"] == 1.5


async def test_agents_rate_from_the_panel_and_a_dismissed_message_counts_as_a_thumbs_down(client, session, tenant,
                                                                                         monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    match, lead = await judged_setup(session, tenant)
    others = [m for m in (await matched(session, lead)).values() if m.id != match.id]
    opportunity = Opportunity(tenant_id=tenant.id, lead_id=lead.id, kind="parecida", match_id=others[0].id,
                              property_id=others[0].property_id, text="x", facts={}, status="pending",
                              created_by="sistema", edited=False, created_at=NOW)
    session.add(opportunity)
    await session.commit()

    up = (await client.post(f"/api/v1/admin/matches/{match.id}/feedback", headers=KEY, json={"label": "up"})).json()
    dismissed = await client.post(f"/api/v1/admin/opportunities/{opportunity.id}/dismiss", headers=KEY,
                                  json={"reason": "ya compró en otro lado"})

    assert (up["agent_label"], up["status"]) == ("up", "candidate")
    assert dismissed.json() == {"status": "dismissed"}
    await session.refresh(others[0])
    assert (others[0].agent_label, others[0].status) == ("down", "dismissed")
    assert await session.scalar(select(LeadNote.text).where(LeadNote.origin == "asesor")) == \
        f"ya compró en otro lado (sobre {(await session.get(Property, others[0].property_id)).reference_code})"
    bad = await client.post(f"/api/v1/admin/matches/{match.id}/feedback", headers=KEY, json={"label": "meh"})
    assert bad.status_code == 422


def test_the_judges_decision_in_the_exam_follows_the_systems_rules(monkeypatch):
    import sys

    sys.path.insert(0, "scripts")
    from judge_exam import says_yes

    monkeypatch.setattr(settings, "judge_min_score", 70)
    context = {"cliente": {"notas": [{"id": "n1", "categoria": "imprescindible"}, {"id": "n2", "categoria": "le_gusta"}]}}
    assert says_yes(Judgment(puntaje=80, veredictos=[{"nota": "n2", "cumple": "no"}]), context)
    assert not says_yes(Judgment(puntaje=95, veredictos=[{"nota": "n1", "cumple": "no"}]), context)  # a must failed
    assert not says_yes(Judgment(puntaje=60), context)


def test_metrics_rates_are_none_without_data():
    assert metrics.rate(0, 0) is None and metrics.rate(1, 4) == 0.25
