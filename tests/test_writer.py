from app.ai.providers import LLMError
from app.dialogue.writer import Draft, Writer, numbers, problems

RESULTS = Draft(
    "resultados",
    "Encontré 2 opciones (casas en venta en Paraná Country Club):\n"
    "1. PROP-002 – Residencia moderna, USD 1.200.000, 5 dorm., Dentro del Paraná Country Club\n"
    "2. PROP-001 – Residencia con quincho, USD 790.000, 8 dorm., Dentro del Paraná Country Club\n"
    "¿Querés ver fotos o más datos de alguna, o coordinamos una visita?",
    facts={"propiedades": [{"codigo": "PROP-002", "precio": "USD 1.200.000", "dormitorios": 5},
                           {"codigo": "PROP-001", "precio": "USD 790.000", "dormitorios": 8}]},
    must_keep=["PROP-002", "PROP-001"])


class Rewording:
    def __init__(self, text=None, error=None):
        self.text, self.error, self.calls = text, error, []

    async def structured(self, system, context, history, schema):
        self.calls.append(context)
        if self.error:
            raise self.error
        return schema.model_validate({"texto": self.text})


def test_numbers_are_compared_without_separators_or_leading_zeros():
    assert {"1200000", "9", "0", "13", "10"} <= numbers("USD 1.200.000 el martes 13/10 a las 09:00")


def test_a_faithful_rewording_passes():
    good = ("¡Tengo dos casas en el Paraná Country Club! PROP-002, residencia moderna de 5 dormitorios por USD 1.200.000, "
            "y PROP-001, con quincho y 8 dormitorios, a USD 790.000. ¿Querés fotos o coordinamos una visita?")
    assert problems(good, RESULTS) == []


def test_changed_prices_dropped_or_invented_listings_are_caught():
    assert any("750000" in p for p in problems(RESULTS.text.replace("790.000", "750.000"), RESULTS))
    assert "faltan propiedades: ['PROP-001']" in problems("Tengo PROP-002 por USD 1.200.000.", RESULTS)
    assert any("PROP-009" in p for p in problems(RESULTS.text + " También PROP-009.", RESULTS))
    assert any("letras" in p for p in problems(RESULTS.text.replace("5 dorm.", "seis dormitorios"), RESULTS))
    assert "monto_en_letras" in problems(RESULTS.text.replace("USD 790.000", "790 mil dólares"), RESULTS)


def test_promises_apologies_and_status_talk_are_caught():
    """All three were seen live: "dame un segundo que busco", "perdón, me equivoqué antes", reasons for unavailability."""
    assert "promesa" in problems("Dame un segundo que busco. " + RESULTS.text, RESULTS)
    assert "disculpa" in problems("Perdón, me equivoqué antes. " + RESULTS.text, RESULTS)
    assert "estado" in problems(RESULTS.text + " Ojo, hay otros interesados.", RESULTS)
    assert "enlaces nuevos" in problems(RESULTS.text + " Mirá https://otra-web.com", RESULTS)


async def test_the_writer_sends_the_ai_wording_only_when_it_passes():
    good = ("PROP-002: residencia moderna, 5 dorm., USD 1.200.000. PROP-001: con quincho, 8 dorm., USD 790.000. "
            "¿Querés fotos o coordinamos una visita?")
    text, how = await Writer(Rewording(good)).write(RESULTS, "qué tenés en el country?", opening=False)
    assert (text, how) == (good, "ia")

    text, how = await Writer(Rewording("Tengo PROP-002 por USD 999.000.")).write(RESULTS, "?", opening=False)
    assert text == RESULTS.text and how.startswith("plantilla: ")

    text, how = await Writer(Rewording(error=LLMError("529"))).write(RESULTS, "?", opening=False)
    assert text == RESULTS.text and how == "plantilla: la IA no respondió"


async def test_templates_that_must_stay_exact_are_never_sent_to_the_ai():
    ai = Rewording("cualquier cosa")
    slots = Draft("elegir_horario", "Tengo estos horarios libres:\n1. martes 20/10 a las 09:00", rephrase=False)
    assert await Writer(ai).write(slots, "a qué hora?", opening=False) == (slots.text, "plantilla")
    assert await Writer(ai, enabled=False).write(RESULTS, "?", opening=False) == (RESULTS.text, "plantilla")
    assert ai.calls == []


async def test_question_answers_get_the_question_and_only_the_listing_data():
    draft = Draft("respuesta_pregunta", "Sobre Casa (DEMO-001) tengo estos datos:\n• Tiene: piscina",
                  facts={"propiedad": {"codigo": "DEMO-001", "comodidades": ["piscina"]}}, question="¿tiene piscina?")
    ai = Rewording("Sí, la casa DEMO-001 tiene piscina. ¿Querés coordinar una visita?")

    text, how = await Writer(ai).write(draft, "¿tiene piscina?", opening=False)

    assert how == "ia" and text.startswith("Sí, la casa DEMO-001 tiene piscina")
    assert ai.calls[0]["pregunta"] == "¿tiene piscina?" and ai.calls[0]["datos"] == draft.facts
