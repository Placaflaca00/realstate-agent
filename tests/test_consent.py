"""Permission for recommendations (RECOMMENDER.md): asked once, at a natural pause, kept with the client's words; "no me
escriban más" opts out at any time."""
from sqlalchemy import select
from test_conversation import ScriptedLLM, make_service, seed, talk

from app.dialogue import replies, replies_pt
from app.models import Lead

SEARCH = {"intent": "buscar", "filtros": {"operation": "venta", "property_types": ["casa"], "cities": ["San Bernardino"]}}


async def lead_of(session, user="555") -> Lead:
    lead = await session.scalar(select(Lead).where(Lead.telegram_user_id == user))
    await session.refresh(lead)
    return lead


async def test_after_a_search_the_goodbye_asks_once_and_a_yes_is_kept_with_its_words(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(SEARCH), maps, redis)

    await talk(service, session, tenant, "busco casa en San Bernardino para comprar")
    bye = await talk(service, session, tenant, "gracias!")
    yes = await talk(service, session, tenant, "dale")
    bye_again = await talk(service, session, tenant, "gracias")

    assert bye.plan == "de_nada" and bye.reply.endswith(replies.ASK_RECOMMENDATIONS)
    assert yes.plan == "permiso_si" and yes.reply == replies.RECOMMENDATIONS_YES
    assert replies.ASK_RECOMMENDATIONS not in bye_again.reply  # asked once per client, ever
    lead = await lead_of(session)
    assert lead.marketing_consent == "opted_in" and lead.consent_evidence == "dale"
    assert lead.consent_asked_at is not None and lead.consent_at >= lead.consent_asked_at


async def test_a_no_is_kept_and_never_asked_again(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(SEARCH), maps, redis)

    await talk(service, session, tenant, "busco casa en San Bernardino para comprar")
    await talk(service, session, tenant, "gracias")
    no = await talk(service, session, tenant, "no gracias")

    assert no.plan == "permiso_no" and no.reply == replies.RECOMMENDATIONS_NO
    lead = await lead_of(session)
    assert lead.marketing_consent == "opted_out" and lead.consent_evidence == "no gracias"


async def test_not_asked_before_the_client_looked_for_anything_nor_twice_when_ignored(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(SEARCH), maps, redis)

    early = await talk(service, session, tenant, "gracias")
    await talk(service, session, tenant, "busco casa en San Bernardino para comprar")
    asked = await talk(service, session, tenant, "gracias")
    ignored = await talk(service, session, tenant, "hola")  # answers something else: the question is dropped
    later = await talk(service, session, tenant, "gracias")

    assert replies.ASK_RECOMMENDATIONS not in early.reply
    assert asked.reply.endswith(replies.ASK_RECOMMENDATIONS)
    assert ignored.plan != "permiso_si" and replies.ASK_RECOMMENDATIONS not in later.reply
    assert (await lead_of(session)).marketing_consent == "unknown"  # no answer is not a yes


async def test_no_me_escriban_mas_opts_out_even_after_a_yes(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM(SEARCH, {"intent": "no_escribir_mas"}), maps, redis)

    await talk(service, session, tenant, "busco casa en San Bernardino para comprar")
    await talk(service, session, tenant, "gracias")
    await talk(service, session, tenant, "sí")
    stop = await talk(service, session, tenant, "mejor no me escriban más, ya compré")

    assert stop.plan == "no_escribir_mas" and stop.reply == replies.WONT_WRITE_AGAIN
    lead = await lead_of(session)
    assert lead.marketing_consent == "opted_out" and lead.consent_evidence == "mejor no me escriban más, ya compré"


async def test_a_brazilian_client_is_asked_in_portuguese(session, tenant, maps, redis):
    await seed(session, tenant)
    service = make_service(ScriptedLLM({**SEARCH, "idioma": "pt"}), maps, redis)

    await talk(service, session, tenant, "quero comprar uma casa em San Bernardino")
    bye = await talk(service, session, tenant, "obrigado!")
    yes = await talk(service, session, tenant, "sim")

    assert bye.reply.endswith(replies_pt.ASK_RECOMMENDATIONS)
    assert yes.reply == replies_pt.RECOMMENDATIONS_YES
    assert (await lead_of(session)).marketing_consent == "opted_in"
