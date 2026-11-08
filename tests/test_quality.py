"""The quality report: every turn kept with what the code saw go wrong in it, listed in the panel until it is marked
fixed (and again if it comes back)."""
import json
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select
from test_conversation import ScriptedLLM, make_service

from app.ai.providers import AnthropicProvider
from app.core.config import settings
from app.models import ConversationTurn, JudgeBatch
from app.services import judge, quality, turn_review
from app.services.quality import signals_of

KEY = {"X-API-Key": "test-key"}


def signals(**fields) -> list[str]:
    turn = {"client_text": "hola", "previous": None, "plan": "saludo", "intent": "saludo", "written": "ia",
            "unanswered": False, "seconds": 2.0} | fields
    return signals_of(**turn)


def test_the_code_sees_what_went_wrong_in_a_turn():
    assert signals() == []
    assert signals(plan="error") == ["ia_fallo"] and signals(written="plantilla: la IA no respondió") == ["ia_fallo"]
    assert signals(plan="sin_resultados", intent="buscar") == ["sin_resultados"]
    assert signals(plan="no_entendido", intent="no_entendido") == ["no_entendio"]
    assert signals(unanswered=True) == ["sin_dato"]
    assert signals(client_text="¿Tiene cochera?", previous="tiene cochera") == ["repite"]
    assert signals(client_text="ok", previous="ok") == []  # a short "ok" twice is not repeating a request
    for complaint in ("no me entendés", "ya te dije que en Luque", "no sirve este bot", "não me entende"):
        assert signals(client_text=complaint) == ["queja"], complaint
    assert signals(intent="hablar_con_asesor", plan="asesor") == ["pide_persona"]
    assert signals(seconds=31) == ["lenta"]
    assert signals(plan="borrador_enviado") == ["pdf_no_leido"]


async def say(service, session, tenant, text, number):
    return await service.handle(session, tenant, channel="telegram", conversation="77", user_ref="77", name="Moha",
                                texts=[text], provider_message_ids=[f"77:{number}"])


async def test_every_turn_is_kept_and_the_panel_lists_the_problems_until_fixed(client, session, tenant, maps, redis,
                                                                               monkeypatch):
    monkeypatch.setattr(settings, "panel_api_key", "test-key")
    confused = {"intent": "no_entendido"}
    service = make_service(ScriptedLLM(confused, confused), maps, redis)
    await say(service, session, tenant, "hola", 1)  # a greeting: read by code, nothing wrong
    await say(service, session, tenant, "asdf qwerty", 2)
    await say(service, session, tenant, "asdf qwerty", 3)
    turns = list(await session.scalars(select(ConversationTurn).order_by(ConversationTurn.created_at)))
    assert [t.client_text for t in turns] == ["hola", "asdf qwerty", "asdf qwerty"]
    assert turns[0].reply and turns[2].signals == ["no_entendio", "repite"]

    report = (await client.get("/api/v1/admin/quality", headers=KEY)).json()
    assert report["turns"] == 3 and report["with_signals"] == 2
    assert {s["key"]: s["open"] for s in report["signals"]} == {"no_entendio": 2, "repite": 1}
    assert report["items"][0]["client_text"] == "asdf qwerty" and report["items"][0]["lead"]["name"] == "Moha"

    fixed = await client.post("/api/v1/admin/quality/resolve", json={"signal": "no_entendio"}, headers=KEY)
    assert fixed.json() == {"marked": 2}
    report = (await client.get("/api/v1/admin/quality", headers=KEY)).json()
    assert {s["key"]: (s["open"], s["total"]) for s in report["signals"]} == {"no_entendio": (0, 2), "repite": (1, 1)}
    await say(make_service(ScriptedLLM(confused), maps, redis), session, tenant, "zzz", 4)  # it comes back
    report = (await client.get("/api/v1/admin/quality", headers=KEY)).json()
    assert {s["key"]: s["open"] for s in report["signals"]}["no_entendio"] == 1

    chat = (await client.get(f"/api/v1/admin/leads/{turns[0].lead_id}/chat", headers=KEY)).json()
    assert [t["client_text"] for t in chat["turns"]] == ["hola", "asdf qwerty", "asdf qwerty", "zzz"]
    assert (await client.post("/api/v1/admin/quality/resolve", json={"signal": "x"}, headers=KEY)).status_code == 422


async def test_the_night_reviewer_judges_each_turn_with_the_clients_next_message(session, tenant, maps, redis):
    confused = {"intent": "no_entendido"}
    service = make_service(ScriptedLLM(confused, confused), maps, redis)
    await say(service, session, tenant, "hola", 1)
    await say(service, session, tenant, "busco algo en Luque", 2)
    await say(service, session, tenant, "no me entendés, en Luque te dije", 3)
    turns = list(await session.scalars(select(ConversationTurn).order_by(ConversationTurn.created_at)))
    now = datetime.now(UTC) + timedelta(hours=3)  # the turns are old enough: their next message had time to come

    context = await turn_review.context_of(session, turns[1])
    assert context["cliente"] == "busco algo en Luque"
    assert context["mensaje_siguiente_del_cliente"] == "no me entendés, en Luque te dije"
    assert [t["cliente"] for t in context["turnos_anteriores"]] == ["hola"]

    def api(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content)
            api.sent = [r["custom_id"] for r in body["requests"]]
            assert body["requests"][0]["params"]["model"] == "claude-haiku-5-5"
            return httpx.Response(200, json={"id": "msgbatch_r1", "processing_status": "in_progress"})
        if request.url.path.endswith("/results"):
            verdicts = [{"veredicto": "bien", "categoria": "ninguna", "motivo": ""},
                        {"veredicto": "mala", "categoria": "el_cliente_corrigio", "motivo": "No entendió la zona."},
                        {"veredicto": "dudosa", "categoria": "algo_nuevo", "motivo": "Puede faltar contexto."}]
            lines = [{"custom_id": custom_id, "result": {"type": "succeeded", "message": {
                "content": [{"type": "text", "text": json.dumps(verdict)}],
                "usage": {"input_tokens": 1200, "output_tokens": 60}}}}
                for custom_id, verdict in zip(api.sent, verdicts, strict=True)]
            return httpx.Response(200, text="\n".join(json.dumps(line) for line in lines))
        return httpx.Response(200, json={"processing_status": "ended"})

    reviewer = AnthropicProvider("k", "claude-haiku-5-5", http=httpx.AsyncClient(transport=httpx.MockTransport(api)))
    metered = []

    async def meter(model, used, batch=False):
        metered.append(batch)

    reviewer.meter = meter
    assert await turn_review.review_step(session, reviewer, tenant.id, now, night=True) == 0  # sent, not back yet
    assert len(api.sent) == 3
    assert await turn_review.submit(session, reviewer, tenant.id, now) is None  # once a night, never twice
    assert await judge.in_open_batches(session, tenant.id) == set()  # the judge does not read the reviewer's batches
    assert await turn_review.review_step(session, reviewer, tenant.id, now, night=False) == 3
    assert metered == [True, True, True]
    assert (await session.scalar(select(JudgeBatch))).status == "ended"
    for turn in turns:
        await session.refresh(turn)
    assert [t.review["veredicto"] for t in turns] == ["bien", "mala", "dudosa"]
    assert turns[2].review["categoria"] == "otra"  # a category it made up is kept as "otra"

    report = await quality.report(session, tenant.id, now)
    assert report["reviews"] == {"bien": 1, "mala": 1, "dudosa": 1}
    flagged = {item["client_text"]: [s["key"] for s in item["signals"]] for item in report["items"]}
    assert flagged["busco algo en Luque"] == ["no_entendio", "revision"]
