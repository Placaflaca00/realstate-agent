import json
from typing import get_args

import httpx
import pytest

from app.ai.providers import JSON_REMINDER, AnthropicProvider, GroqProvider, LLMError, LLMNotConfigured
from app.ai.schemas import (
    AdvisorReason,
    Intent,
    PlaceKind,
    PropertyType,
    SearchField,
    SearchFilters,
    SellerInfo,
    Understanding,
)
from app.dialogue.understanding import PROMPT as UNDERSTAND_PROMPT

SYSTEM = "Completá el formulario."


def reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": content}}]})


def provider(*responses: httpx.Response) -> tuple[GroqProvider, list[dict]]:
    sent: list[dict] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return queue.pop(0)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return GroqProvider("gsk_test", "openai/gpt-oss-120b", http=http), sent


async def test_returns_the_validated_form_and_sends_instruction_context_and_json_mode():
    llm, sent = provider(reply('{"intent": "buscar", "filtros": {"cities": ["Luque"]}}'))

    understanding = await llm.structured(SYSTEM, {"cliente": {"nombre": "Ana"}},
                                         [{"role": "user", "content": "casas en Luque"}], Understanding)

    assert understanding.intent == "buscar" and understanding.filtros.cities == ["Luque"]
    body = sent[0]
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["content"] == SYSTEM
    assert '"nombre": "Ana"' in body["messages"][1]["content"]
    assert body["messages"][-1] == {"role": "user", "content": "casas en Luque"}


async def test_invalid_form_is_retried_with_the_validation_error():
    llm, sent = provider(reply('{"intent": "buscar", "filtros": {"property_types": ["house"]}}'),
                         reply('{"intent": "buscar", "filtros": {"property_types": ["casa"]}}'))

    understanding = await llm.structured(SYSTEM, {}, [{"role": "user", "content": "busco casa"}], Understanding)

    assert understanding.filtros.property_types == ["casa"]
    feedback = sent[1]["messages"][-1]["content"]
    assert "property_types" in feedback and "JSON corregido" in feedback


async def test_rate_limit_waits_for_retry_after_then_succeeds(monkeypatch):
    waits = []

    async def fake_sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr("app.ai.providers.asyncio.sleep", fake_sleep)
    llm, sent = provider(httpx.Response(429, headers={"retry-after": "7"}, json={"error": {"message": "TPM"}}),
                         reply('{"intent": "saludo"}'))
    llm.reasoning_effort = "low"

    assert (await llm.structured(SYSTEM, {}, [], Understanding)).intent == "saludo"
    assert waits == [7.0]
    assert sent[0]["reasoning_effort"] == "low"


async def test_answer_outside_json_is_retried_with_a_reminder_not_the_invented_text():
    invented = "La casa queda a una cuadra del Club Náutico"
    llm, sent = provider(
        httpx.Response(400, json={"error": {"code": "json_validate_failed", "failed_generation": invented}}),
        reply('{"intent": "pregunta_propiedad", "pregunta": "qué hay cerca"}'))

    understanding = await llm.structured(SYSTEM, {}, [{"role": "user", "content": "¿al lado de qué queda?"}], Understanding)

    assert understanding.intent == "pregunta_propiedad"
    assert sent[1]["messages"][-1]["content"] == JSON_REMINDER
    assert invented not in json.dumps(sent[1], ensure_ascii=False)


def tool_call_error(generation: str) -> httpx.Response:
    return httpx.Response(400, json={"error": {"code": "tool_use_failed", "failed_generation": generation}})


async def test_form_wrapped_as_a_tool_call_is_recovered():
    call = json.dumps({"name": "commentary", "arguments": {"intent": "fotos", "codigo": "DEMO-001"}})
    llm, sent = provider(tool_call_error(call))
    assert (await llm.structured(SYSTEM, {}, [], Understanding)).codigo == "DEMO-001"
    assert len(sent) == 1


async def test_tool_call_without_a_form_is_retried_with_a_reminder():
    call = json.dumps({"name": "show_property", "arguments": {"property_reference": "DEMO-001"}})
    llm, sent = provider(tool_call_error(call), reply('{"intent": "ver_propiedad", "codigo": "DEMO-001"}'))
    assert (await llm.structured(SYSTEM, {}, [], Understanding)).intent == "ver_propiedad"
    assert sent[1]["messages"][-1]["content"] == JSON_REMINDER


async def test_rate_limited_model_falls_back_to_the_smaller_one_immediately():
    llm, sent = provider(httpx.Response(429, headers={"retry-after": "18"}, json={"error": {"message": "TPM"}}),
                         reply('{"intent": "saludo"}'))
    llm.fallback_model = "openai/gpt-oss-20b"

    assert (await llm.structured(SYSTEM, {}, [], Understanding)).intent == "saludo"
    assert [body["model"] for body in sent] == ["openai/gpt-oss-120b", "openai/gpt-oss-20b"]


async def test_switching_to_the_fallback_model_does_not_use_up_an_attempt():
    llm, sent = provider(httpx.Response(429, json={"error": {"message": "TPM"}}),
                         reply("not json"), reply("not json"), reply('{"intent": "saludo"}'))
    llm.fallback_model = "openai/gpt-oss-20b"
    assert (await llm.structured(SYSTEM, {}, [], Understanding)).intent == "saludo"
    assert len(sent) == 4


def test_missing_near_distance_falls_back_to_the_default():
    understanding = Understanding.model_validate({"intent": "buscar", "filtros": {
        "near": [{"name": "Paseo La Galería", "kind": "shopping", "max_distance_m": None}]}})
    assert understanding.filtros.near[0].max_distance_m == 2000


def test_the_understanding_form_has_no_field_for_a_reply():
    """The AI cannot answer the client: there is nowhere to put an answer."""
    assert not {"response", "respuesta", "texto", "reply"} & set(Understanding.model_fields)


def test_prompt_documents_every_field_and_allowed_value():
    for field in Understanding.model_fields:
        assert f'"{field}"' in UNDERSTAND_PROMPT, field
    for model in (SearchFilters, SellerInfo):
        for field in model.model_fields:
            assert f'"{field}"' in UNDERSTAND_PROMPT, field
    for literal in (Intent, PropertyType, PlaceKind, SearchField, AdvisorReason):
        for value in get_args(literal):
            assert f'"{value}"' in UNDERSTAND_PROMPT, value


async def test_auth_error_is_raised_immediately():
    llm, sent = provider(httpx.Response(401, json={"error": {"message": "Invalid API Key"}}))
    with pytest.raises(LLMError, match="401"):
        await llm.structured(SYSTEM, {}, [], Understanding)
    assert len(sent) == 1


async def test_gives_up_after_max_attempts():
    llm, _ = provider(*[reply("not json")] * 3)
    with pytest.raises(LLMError, match="3 attempts"):
        await llm.structured(SYSTEM, {}, [], Understanding)


async def test_missing_key():
    with pytest.raises(LLMNotConfigured):
        await GroqProvider("", "m").structured(SYSTEM, {}, [], Understanding)


def claude(*responses: httpx.Response) -> tuple[AnthropicProvider, list[dict]]:
    sent: list[dict] = []
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "sk-ant-test"
        sent.append(json.loads(request.content))
        return queue.pop(0)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return AnthropicProvider("sk-ant-test", "claude-haiku-5-5", http=http), sent


def claude_reply(text: str) -> httpx.Response:
    return httpx.Response(200, json={"content": [{"type": "text", "text": text}]})


async def test_claude_gets_cached_instruction_context_and_alternating_turns():
    llm, sent = claude(claude_reply('```json\n{"intent": "buscar"}\n```'))

    understanding = await llm.structured(SYSTEM, {"cliente": {"nombre": "Ana"}},
                                         [{"role": "assistant", "content": "Bienvenido"}, {"role": "user", "content": "hola"},
                                          {"role": "user", "content": "busco casa"}], Understanding)

    assert understanding.intent == "buscar"
    body = sent[0]
    assert body["system"][0] == {"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}
    assert '"nombre": "Ana"' in body["system"][1]["text"]
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]
    assert body["messages"][-1]["content"] == "hola\nbusco casa"
    assert "temperature" not in body  # current Claude models reject it


async def test_claude_overloaded_is_retried_and_invalid_json_gets_feedback(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr("app.ai.providers.asyncio.sleep", no_sleep)
    llm, sent = claude(httpx.Response(529, json={"type": "error"}), claude_reply("Claro, te busco casas."),
                       claude_reply('{"intent": "buscar"}'))

    assert (await llm.structured(SYSTEM, {}, [{"role": "user", "content": "hola"}], Understanding)).intent == "buscar"
    assert "formato" in sent[2]["messages"][-1]["content"]


async def test_claude_without_key_is_not_configured():
    with pytest.raises(LLMNotConfigured):
        await AnthropicProvider("", "claude-haiku-5-5").structured(SYSTEM, {}, [], Understanding)


async def test_a_dropped_connection_or_broken_tls_read_is_retried_then_reported(monkeypatch):
    """Seen live: ssl.SSLError "bad record mac" (an OSError httpx does not wrap) crashed the whole turn."""
    import ssl

    async def no_sleep(_):
        return None

    monkeypatch.setattr("app.ai.providers.asyncio.sleep", no_sleep)
    failures = [ssl.SSLError("bad record mac"), httpx.ConnectError("down")]

    def handler(request: httpx.Request) -> httpx.Response:
        if failures:
            raise failures.pop(0)
        return claude_reply('{"intent": "buscar"}')

    llm = AnthropicProvider("sk-ant-test", "claude-haiku-5-5", http=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    assert (await llm.structured(SYSTEM, {}, [{"role": "user", "content": "hola"}], Understanding)).intent == "buscar"

    def always_down(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    down = GroqProvider("gsk-test", "openai/gpt-oss-120b", http=httpx.AsyncClient(transport=httpx.MockTransport(always_down)))
    with pytest.raises(LLMError, match="network ReadTimeout"):  # the turn answers with an apology, not a crash
        await down.structured(SYSTEM, {}, [{"role": "user", "content": "hola"}], Understanding)


async def test_the_note_taker_can_ask_the_model_to_think_harder():
    llm, sent = claude(claude_reply('{"intent": "buscar"}'))
    llm.effort = "high"

    await llm.structured(SYSTEM, {}, [{"role": "user", "content": "hola"}], Understanding)

    assert sent[0]["output_config"] == {"effort": "high"}
    plain, sent_plain = claude(claude_reply('{"intent": "buscar"}'))
    await plain.structured(SYSTEM, {}, [{"role": "user", "content": "hola"}], Understanding)
    assert "output_config" not in sent_plain[0]  # the chat keeps the model's default
