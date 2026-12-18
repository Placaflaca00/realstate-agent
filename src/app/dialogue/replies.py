"""Every reply the bot can send, written by people, filled with data from the database. These texts are always correct;
the AI may only reword them (see writer.py), and if its wording changes a fact, this text is sent instead.

The same replies in Brazilian Portuguese are in replies_pt.py, with the same names: a change here goes there too
(tests/test_language.py checks that both have every name)."""
from ..ai.schemas import SearchFilters
from ..core.config import settings
from ..services.property_search import GATED, InventoryRow, fold

TYPE_PLURAL = {"casa": "casas", "departamento": "departamentos", "duplex": "dúplex", "terreno": "terrenos",
               "local": "locales", "oficina": "oficinas", "deposito": "depósitos", "quinta": "quintas",
               "estancia": "estancias"}
TYPE_SINGULAR = {"casa": "una casa", "departamento": "un departamento", "duplex": "un dúplex", "terreno": "un terreno",
                 "local": "un local", "oficina": "una oficina", "deposito": "un depósito", "quinta": "una quinta",
                 "estancia": "una estancia"}
OPERATION = {"venta": "en venta", "alquiler": "en alquiler", "alquiler_temporal": "en alquiler temporal",
             "inversion": "para invertir", "en_pozo": "en pozo"}
SORTED = {"precio_menor": "de la más barata a la más cara", "precio_mayor": "de la más cara a la más barata",
          "mas_grande": "de la más grande a la más chica", "mas_dormitorios": "las de más dormitorios primero",
          "recientes": "las más nuevas primero"}
PLACE_KIND = {"lago": "un lago", "rio": "un río", "arroyo": "un arroyo", "parque": "un parque", "playa": "una playa",
              "escuela": "una escuela", "universidad": "una universidad", "hospital": "un hospital",
              "shopping": "un shopping", "supermercado": "un supermercado", "avenida": "una avenida"}

WEEKDAY_NAMES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

APOLOGY = "Perdón, tuve un problema técnico. ¿Me repetís tu último mensaje en un ratito?"
OFF_TOPIC = "Solo te puedo ayudar con propiedades: comprar, alquilar o vender. ¿Buscás algo en particular?"
NOT_UNDERSTOOD = ("Perdón, no te entendí bien. ¿Me contás qué buscás? Por ejemplo: «casa para comprar en Luque hasta "
                  "USD 150.000».")
ASK_SEARCH_DETAILS = ("¡Dale! Para buscarte opciones contame: ¿querés comprar, alquilar o invertir?, ¿en qué zona? y, si "
                      "tenés, tu presupuesto.")
OFFER_AGENT = ("Si querés, le paso tu búsqueda a un asesor: a veces tienen propiedades que todavía no están publicadas. "
               "¿Querés que te contacte uno?")
AGENT_COMING = "¡Listo! Le paso tu consulta a un asesor y te va a escribir por acá. Mientras tanto, si querés, seguimos viendo opciones."
AGENT_ALREADY = "Ya le avisé a un asesor y te va a escribir por acá. Mientras tanto, si querés, seguimos viendo opciones."
KEEP_SEARCHING = "Dale, seguimos nosotros. ¿Querés cambiar la zona, el presupuesto o el tipo de propiedad?"
NO_MORE = "Esas son todas las opciones que tengo con esa búsqueda. ¿Querés que cambiemos algún criterio?"
MORE_THAN_LISTED = ("Ya te mostré {shown} de las {total} opciones. Para ver las demás, afinemos la búsqueda: ¿qué zona, "
                    "tipo de propiedad o presupuesto preferís? Si querés, también te digo en qué zonas están.")
WHICH_ZONE = "¿De cuál de estas zonas te muestro las opciones?\n{zones}\nRespondeme con el número o el nombre."
ZONE_DECLINED = "Dale. ¿Querés que busquemos por otro criterio, como el tipo de propiedad o el presupuesto?"
EXCLUDED_DECLINED = "Dale, no te las muestro. ¿Querés que cambiemos otro criterio, como el tipo o el presupuesto?"
SIMILAR_NONE = "Por ahora no tengo otras parecidas a {title} ({code}). ¿Querés que busquemos con otros criterios?"
CONSULT_TO_AGENT = ("Sobre {topic}: te lo confirma un asesor. Ya le pasé tu consulta y te va a escribir por acá. Mientras "
                    "tanto, si querés, seguimos viendo opciones.")
TOPICS = {"comision": "la comisión", "requisitos_alquiler": "los requisitos para alquilar",
          "proceso_compra": "cómo es el proceso de compra", "documentos": "los documentos", "reserva": "la reserva",
          "gastos": "los gastos", "formas_pago": "las formas de pago", "financiacion": "la financiación",
          "permuta": "la permuta", "horario": "el horario de atención", "oficina": "dónde estamos",
          "contacto": "cómo contactarnos", "otro": "tu consulta"}
OPINION_TO_AGENT = ("No te puedo dar una opinión sobre eso, pero un asesor que conoce bien la zona te puede orientar. Ya le "
                    "pasé tu consulta y te va a escribir por acá.")
BOT_IDENTITY = ("Soy el asistente virtual de {agency}: te ayudo a buscar propiedades, te paso fotos y datos, y coordino "
                "visitas. Si preferís hablar con una persona, decime y te paso con un asesor.")
WEBSITE = ("Acá tenés todo el catálogo: {url} ✨\n\nMirá con calma y, si alguna te gusta, decime cuál y te paso el "
           "precio, más fotos o coordinamos una visita.")
ASK_ADVISOR_QUESTION = "¿Querés que se lo consulte a un asesor?"
DISCARDED_ALL = "Listo, no te vuelvo a ofrecer esas {count}."
COMPARE_FOOTER = ("Si me decís qué te importa más (precio, tamaño o zona), te muestro las que mejor encajan. ¿O querés ver "
                  "fotos o coordinar una visita de alguna?")
WHICH_TO_COMPARE = "¿Cuáles querés comparar? Decime los números de la lista o los códigos."
ASK_BUDGET = "¿Hasta cuánto querés gastar, más o menos? Así te muestro opciones que te sirvan."
ASK_BEDROOMS = "¿Cuántos dormitorios necesitás, como mínimo?"
DISCARDED = "Listo, no te vuelvo a ofrecer {title} ({code})."
SHOW_OTHERS = "¿Te muestro otras opciones de la búsqueda?"
CHANGE_SOMETHING = "¿Querés que busquemos algo distinto, o cambiamos algún criterio?"
CURRENCY_NAME = {"USD": "dólares", "PYG": "guaraníes"}
MONEY_SIGN = {"USD": "USD", "PYG": "Gs.", "BRL": "R$"}
ASK_OTHER_CURRENCY = ("Por ahora no tengo {search}. Las que coinciden con lo demás están publicadas en {other} "
                      "({options}). ¿Me decís tu presupuesto en {other}?")
OTHER_CURRENCY_TOO = "También tengo {options} publicadas en {other}: si querés verlas, decime tu presupuesto en {other}."
ALSO_EN_POZO = ("También tengo {options} en pozo, para invertir (todavía no se pueden habitar). Si te interesan, decime "
                "«en pozo».")
ALSO_EXCLUDED = ("Además, en lo que me dijiste que no querías ({names}) tengo {options} con lo que pedís. Si querés, "
                 "te las muestro igual.")
AVOIDED_ZONE = "Ojo: {code} queda en {zone}, que me dijiste que preferías evitar."
AVOIDED_TYPE = "Ojo: {code} es {kind}, y me dijiste que no buscabas ese tipo de propiedad."
YOU_ARE_WELCOME = "¡De nada{name}! Cualquier cosa, escribime por acá."
ANYTHING_ELSE = "Perfecto. ¿Te ayudo con algo más?"
# Asked once per client (RECOMMENDATIONS in RECOMMENDER.md): their answer is kept with their words as proof.
ASK_RECOMMENDATIONS = ("¿Te gustaría que, si más adelante entra una propiedad que vaya con lo que buscás, te la mande? "
                       "Sería una sola, de vez en cuando, y me podés pedir que pare cuando quieras.")
RECOMMENDATIONS_YES = ("¡Listo! Si entra algo que vaya con lo que buscás, te escribo. Si en algún momento preferís que "
                       "no, decime «no me escriban más».")
RECOMMENDATIONS_NO = "Perfecto, no te voy a escribir por mi cuenta. Cualquier cosa, escribime por acá."
WONT_WRITE_AGAIN = ("Listo, no te voy a escribir más por mi cuenta. Si necesitás algo, escribime cuando quieras y te "
                    "ayudo.")
# Messages to clients who went quiet (RECOMMENDER.md, phase 3). Every blank is filled by code with checked facts; the
# footer (how to stop) is always added when it is sent.
UNIT_WORD = "unidad"  # "…, unidad 14A" in a message about one unit of a project
OUTREACH_PRICE_DROP = ("¡Hola{name}! 👋 Te escribo porque la {code} ({title}) que viste el {seen} bajó de precio: ahora "
                       "está a {price} (antes {before}). ¿Querés que coordinemos una visita?")
OUTREACH_SIMILAR_CHEAPER = ("¡Hola{name}! 👋 Entró una propiedad que me hizo acordar a vos: {title} ({code}). Tiene lo "
                            "que te gustó de la {ref_code} ({shared}) y cuesta {difference} menos. ¿Querés que te pase "
                            "las fotos?")
OUTREACH_SIMILAR_TO = ("¡Hola{name}! 👋 Entró una propiedad parecida a la {ref_code} que te gustó: {title} ({code}), "
                       "{price}. {why}¿Querés que te pase las fotos?")
OUTREACH_SIMILAR = ("¡Hola{name}! 👋 Entró una propiedad que va con lo que buscás: {title} ({code}), {price}. {why}¿Querés "
                    "que te pase las fotos?")
OUTREACH_REMINDER_LISTING = ("¡Hola{name}! 👋 ¿Seguís buscando {search}? La {code} ({title}) que te gustó sigue "
                             "disponible. ¿Querés que coordinemos una visita?")
OUTREACH_REMINDER_LIKED = ("¡Hola{name}! 👋 La {code} ({title}) que te gustó sigue disponible. ¿Querés que coordinemos "
                           "una visita?")
OUTREACH_REMINDER = ("¡Hola{name}! 👋 ¿Seguís buscando {search}? Si cambió algo (zona, presupuesto o tipo de "
                     "propiedad), contame y te busco opciones nuevas.")
OUTREACH_REMINDER_GENERIC = ("¡Hola{name}! 👋 ¿Cómo va la búsqueda? Si querés, contame qué estás buscando ahora y te "
                             "muestro opciones nuevas.")
OUTREACH_FOOTER = "Si preferís que no te escriba más, decime «no me escriban más»."
BEDROOMS = {1: "1 dormitorio", "many": "{count} dormitorios"}
IN_CITY = "en {city}"
WHAT_NEXT_GENERIC = "¡Dale! Contame qué estás buscando: comprar, alquilar o invertir, zona y presupuesto."
WHAT_NEXT_LISTING = "¡Dale! ¿Querés que coordinemos una visita a {title}, o te paso fotos o más datos?"
WHICH_PROPERTY = "¿De qué propiedad? Pasame el código (por ejemplo PROP-001) o contame qué buscás y te muestro opciones."
UNKNOWN_CODE = "No encontré ninguna propiedad con el código {code}. ¿Me lo revisás?"
NOT_AVAILABLE = "{title} ({code}) ya no está disponible. ¿Querés que te busque algo parecido?"
PHOTOS = "Te paso las fotos de {title} ({code})."
NO_PHOTOS = "{title} ({code}) todavía no tiene fotos cargadas. Si querés, un asesor te las manda o coordinamos una visita."
QUESTION_FALLBACK = "Sobre {title} ({code}) tengo estos datos:\n{lines}"
VISIT_BOOKED = "¡Listo! Te pre-reservé la visita a {title} ({code}) para el {when}. Un asesor te va a escribir para confirmarla."
VISIT_BY_AGENT = "Le paso tu pedido de visita a {title} ({code}) a un asesor{when}. Te va a escribir por acá para coordinar el día y la hora."
SLOT_REASONS = {
    "ocupado": "El {when} ya está ocupado.",
    "fuera_de_horario": "Las visitas son de {days}, de {start}:00 a {end}:00.",
    "muy_pronto": "Necesito al menos {notice} horas de anticipación para coordinarla.",
    "sin_horario": "",
}
SLOTS = "Para visitar {title} ({code}) tengo estos horarios libres:\n{slots}\n¿Cuál te queda mejor? Respondeme con el número."
WHICH_SLOT = "¿Cuál de estos horarios te queda mejor?\n{slots}\nRespondeme con el número, o decime otro día y hora."
SLOT_DECLINED = "Sin problema. Decime qué día y hora te queda mejor y lo consulto en la agenda."
SELLER_QUESTIONS = {
    "operacion": "¡Qué bueno! ¿La querés vender o poner en alquiler?",
    "tipo": "¿Qué tipo de propiedad es? (casa, departamento, terreno, quinta…)",
    "zona": "¿En qué ciudad y barrio está?",
    "dormitorios": "¿Cuántos dormitorios tiene?",
    "m2": "¿Cuántos m² tiene, más o menos (terreno o construidos)?",
    "precio": "¿Tenés un precio en mente? Si todavía no, decime «no sé» y lo ve {advisor}.",
}
SELLER_DONE = "¡Gracias! Anoté: {summary}. Se lo paso a {advisor} para que lo revise, y te aviso por acá apenas me responda."
# Brochure mode (Captaciones): a project's brochure and/or price list in PDF, read by the code and the AI.
ASK_FOR_BROCHURE = "¡Dale! Mandame el brochure en PDF por acá (y la lista de precios, si la tenés aparte)."
BROCHURE_DONE = "¡Gracias! Recibí {what}. Se lo paso a {advisor} para que lo revise, y te aviso por acá apenas me responda."
BROCHURE_ADDED = "¡Gracias! Le sumo {what} a lo que ya le pasé a {advisor}. Te aviso por acá apenas me responda."
BROCHURE_NO_PRICES = ("Recibí {what} 👍 No encontré los precios. ¿Tenés la lista de precios? Si es otro PDF, mandámelo "
                      "por acá; si no la tenés, decime «no tengo».")
BROCHURE_SOME_PRICES = ("Recibí {what} 👍 Trae algún precio suelto, pero no la lista. ¿Tenés la lista de precios? Si es "
                        "otro PDF, mandámelo por acá; si no la tenés, decime «no tengo».")
PRICE_LIST_ONLY = ("Recibí {what} 👍 ¿Tenés también el brochure (fotos y descripción del proyecto)? Mandámelo por acá; si "
                   "no lo tenés, decime «no tengo».")
PDF_TOO_HEAVY = ("Recibí tu PDF 👍 No lo pude abrir yo, pero se lo paso así a {advisor}. Si la lista "
                 "de precios está en otro PDF, mandámela también. Te aviso por acá apenas me responda.")
PDF_NOT_BROCHURE = ("Recibí tu PDF, pero parece {what}, no un brochure. Si querés que {advisor} venda una propiedad o un "
                    "proyecto tuyo, mandame su brochure en PDF.")
PDF_NOT_BROCHURE_TOO = "El PDF «{name}» parece {what}, no un brochure, así que ese no se lo pasé."
PDF_LOCKED = "Tu PDF tiene contraseña y no lo puedo abrir. ¿Me lo mandás sin contraseña?"
PDF_BROKEN = "No pude abrir ese PDF. ¿Me lo mandás de nuevo?"
NOT_A_PDF = "Por ahora leo los brochures en PDF. ¿Me lo mandás en PDF?"
SEND_PRICE_LIST = "¡Dale! Mandame la lista de precios por acá cuando la tengas."
SEND_BROCHURE = "¡Dale! Mandame el brochure por acá cuando lo tengas."
WITHOUT_IT = "Perfecto, se lo paso así a {advisor}. Te aviso por acá apenas me responda."
# Brochure, step 2: the bot reads the whole project and asks the sender what it still needs, one thing at a time.
SEVERAL_PROJECTS_READING = ("¡Gracias! Recibí {count} proyectos: {what} 👍 Los estoy leyendo para pasárselos completos "
                            "a {advisor}, cada uno por separado. En un ratito te escribo si me falta algún dato, de a "
                            "un proyecto por vez.")
BROCHURE_READING = ("¡Gracias! Recibí {what} 👍 Lo estoy leyendo para pasárselo completo a {advisor}. En un ratito te "
                    "escribo si me falta algún dato.")
WITHOUT_IT_READING = ("Perfecto 👍 Lo leo para pasárselo completo a {advisor}. En un ratito te escribo si me falta "
                      "algún dato.")
DRAFT_INTRO = "Ya leí {project} 👍 Para que {advisor} lo pueda publicar me {missing}. "
DRAFT_NOTED = "Anotado ✅ "
DRAFT_AGAIN = "Perdón, no te entendí 🙏 "
DRAFT_SKIPPED = "No hay problema, eso lo completa {advisor}. "
DRAFT_DONE = "¡Listo, ya tengo todo! 🙌 Se lo paso a {advisor} y te aviso por acá apenas lo vea."
DRAFT_SENT = "Listo, ya se lo pasé a {advisor} 👍 Te aviso por acá apenas lo vea."
DRAFT_REMINDER = "\n\nPor cierto, para {project} me falta saber: {question}"
PROJECT_QUESTIONS = {
    "nombre": "¿Cómo se llama el proyecto?",
    "desarrolladora": "¿Qué desarrolladora o constructora lo hace?",
    "ciudad": "¿En qué ciudad está?",
    "barrio": "¿En qué barrio queda?",
    "ubicacion": "¿Dónde queda exactamente? Mandame la ubicación (📎 → Ubicación) o la dirección (calle y esquina).",
    "etapa": "¿Está en pozo o en construcción, o ya está terminado?",
    "entrega": "¿Para cuándo es la entrega? Mes y año, por ejemplo «junio 2028».",
    "forma_pago": "¿Cuál es la forma de pago? Por ejemplo «30% de entrega y 36 cuotas».",
    "vigencia": "¿Hasta cuándo valen estos precios? Una fecha, o «no vencen».",
    "precio": "¿Desde cuánto se vende «{typology}»?",
    "tipo": "¿«{typology}» es un departamento, una oficina, un local…?",
    "dormitorios": "¿Cuántos dormitorios tiene «{typology}»?",
    "banos": "¿Cuántos baños tiene «{typology}»?",
    "m2": "¿Cuántos m² tiene «{typology}»?",
}


def draft_missing(count: int) -> str:
    """ "falta 1 dato", "faltan 3 datos" """
    return "falta 1 dato" if count == 1 else f"faltan {count} datos"
# A new client who already asked something: thanked before the answer (the advisor's signature goes at the end).
FIRST_CONTACT_OPENING = "¡Hola{name}! Gracias por contactarme ✨ "
GENERIC_PLACE = ("Para buscar cerca de {kinds} necesito el nombre del lugar (por ejemplo «cerca del Lago Ypacaraí»). "
                 "También puedo buscar por ciudad o barrio.")
PLACE_NOT_FOUND = "No encontré «{names}» en el mapa. ¿Me lo escribís de otra forma, o me decís la ciudad?"
MAPS_ERROR = "No pude ubicar ese lugar en el mapa en este momento. ¿Probamos con la ciudad o el barrio?"
PHOTO_NOT_OURS = ("Esa propiedad no la tenemos publicada. Contame qué buscás (comprar o alquilar, zona y presupuesto) y "
                  "te busco opciones.")
PHOTO_SIMILAR = ("Esa propiedad no la tenemos publicada, pero tengo estas parecidas:\n{lines}\n"
                 "¿Querés ver fotos o más datos de alguna?")
HELLO_AGAIN = "¡Hola! 😊 Acá estoy para lo que necesites. ¿En qué te ayudo?"
YOUR_SEARCH = "tu búsqueda"
EVERYTHING_PUBLISHED = "propiedades publicadas"
SIMILAR_INTRO = "Parecidas a {title} ({code}), {search}:"
DAY_FULL = "El {weekday} {day} no tengo horarios libres."
VISIT_PREFERRED = " (preferís el {when})"
ASK_BUDGET_IN_DOLLARS = ("Los precios están en dólares o en guaraníes, no en reales: si me decís tu presupuesto en dólares, "
                         "lo tengo en cuenta.")
FROM_REAIS = "Tomé R$ {reais} como unos USD {dollars} (cotación de la inmobiliaria: R$ {rate} por dólar)."


def name_suffix(name: str | None) -> str:
    first = (name or "").split()[0] if name and name.strip() else ""
    return f", {first}" if first else ""


def greeting(name: str | None, returning: bool = False) -> str:
    """Before the first reply of a chat: always warm, whatever was asked."""
    return f"¡Hola de nuevo{name_suffix(name)}! 😊 ¡Qué alegría leerte otra vez! " if returning else \
        f"¡Hola{name_suffix(name)}! "


def first_contact(name: str | None, from_web: bool = False) -> str:
    """Someone who starts a chat by saying hello (a new client, or one with no chat going on): the advisor's own
    welcome, as they wrote it."""
    where = " desde la web" if from_web else ""
    return (f"¡Hola{name_suffix(name)}! Gracias por contactarme{where} ✨ Va a ser un gusto ayudarte en tu consulta "
            "inmobiliaria.\n\nSi buscás una propiedad, contame qué tenés en mente (zona, presupuesto, para vivir o para "
            "invertir) y te muestro opciones. Si te gustaría vender la tuya, mandame toda la info y en breve te respondo.")


def signature(with_website: bool) -> str:
    """Under a new client's first reply: the advisor, and the website unless they came from it."""
    lines = [settings.advisor_name or settings.agency_name] + ([settings.advisor_title] if settings.advisor_title else [])
    if with_website:
        lines.append(f"🏠 Todas las propiedades: {settings.public_website_url}")
    return "\n".join(lines)


def advisor() -> str:
    """How the bot names the advisor to clients."""
    return settings.advisor_short_name or "un asesor"


def amenity(word: str) -> str:
    """An amenity as the agency wrote it (Portuguese translates the known ones)."""
    return word


def describe_search(filters: SearchFilters, exclusions: bool = True) -> str:
    """ "casas en venta en Luque con 3 dormitorios o más, hasta USD 150.000". `exclusions`: also say what the client
    does not want ("fuera de Paraná Country Club"); left out when it changed nothing in a search with its own zone."""
    plural = TYPE_PLURAL | ({"departamento": "monoambientes"} if filters.max_bedrooms == 0 else {})
    kinds = " o ".join(plural[kind] for kind in filters.property_types) or (
        "monoambientes" if filters.max_bedrooms == 0 else "propiedades")
    parts = [kinds]
    if filters.stage == "en_pozo":
        parts.append(OPERATION["en_pozo"])  # "en pozo" already says it is to invest
    elif filters.operation:
        parts.append(OPERATION[filters.operation])
    if filters.stage == "terminada":
        parts.append("con entrega inmediata")
    zones = [*filters.neighborhoods, *filters.cities]
    if zones:
        parts.append("en " + " o ".join(zone_name(zone) for zone in zones))
    named = [place.name for place in filters.near if place.name]
    if named:
        parts.append("cerca de " + " y ".join(named))
    if exclusions and filters.exclude_zones:
        parts.append("fuera de " + " y ".join(zone_name(zone) for zone in filters.exclude_zones))
    extras = []
    if exclusions and filters.exclude_property_types:
        extras.append("que no sean " + " ni ".join(TYPE_PLURAL[kind] for kind in filters.exclude_property_types))
    if filters.min_bedrooms:
        extras.append(f"con {filters.min_bedrooms} dormitorio{'s' if filters.min_bedrooms > 1 else ''} o más")
    if filters.max_bedrooms:
        extras.append(f"de hasta {filters.max_bedrooms} dormitorio{'s' if filters.max_bedrooms > 1 else ''}")
    if filters.min_bathrooms:
        extras.append(f"con {filters.min_bathrooms} baño{'s' if filters.min_bathrooms > 1 else ''} o más")
    if filters.min_built_m2:
        extras.append(f"de {_amount(filters.min_built_m2)} m² construidos o más")
    if filters.min_land_m2:
        extras.append(f"con terreno de {_amount(filters.min_land_m2)} m² o más")
    if filters.must_have:
        extras.append("con " + " y ".join(filters.must_have))
    if filters.must_not_have:
        extras.append("sin " + " ni ".join(filters.must_not_have))
    money = "Gs." if filters.currency == "PYG" else "USD"
    if filters.min_price is not None and filters.max_price is not None:
        extras.append(f"entre {money} {_amount(filters.min_price)} y {money} {_amount(filters.max_price)}")
    elif filters.max_price is not None and filters.below_price:
        extras.append(f"de menos de {money} {_amount(filters.max_price)}")
    elif filters.max_price is not None:
        extras.append(f"hasta {money} {_amount(filters.max_price)}")
    elif filters.min_price is not None:
        extras.append(f"desde {money} {_amount(filters.min_price)}")
    if (filters.max_price or filters.min_price) and settings.usd_to_pyg > 0:
        extras[-1] += f" (unos {_converted(filters.max_price or filters.min_price, filters.currency)})"
    return " ".join(parts) + (", " + ", ".join(extras) if extras else "")


def _converted(amount: int, currency: str) -> str:
    """The budget in the other currency, rounded: what the search also compared against (settings.usd_to_pyg)."""
    if currency == "USD":
        return f"Gs. {_amount(int(round(amount * settings.usd_to_pyg, -6)))}"
    return f"USD {_amount(int(round(amount / settings.usd_to_pyg, -3)))}"


def zone_name(zone: str) -> str:
    """A zone as written in a sentence: "barrios cerrados" for gated communities in general."""
    return "barrios cerrados" if fold(zone) in GATED else zone


def excluded_names(filters: SearchFilters) -> str:
    """ "Paraná Country Club y departamentos": what the client said they do not want, for a sentence."""
    names = [*(zone_name(zone) for zone in filters.exclude_zones),
             *(TYPE_PLURAL[kind] for kind in filters.exclude_property_types)]
    return ", ".join(names[:-1]) + " y " + names[-1] if len(names) > 1 else (names[0] if names else "")


def _amount(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def pozo(item: dict) -> str | None:
    """ "en pozo, entrega en diciembre de 2029" for a listing not built yet; None for the others."""
    if not item.get("en_pozo"):
        return None
    return f"en pozo, entrega en {item['entrega']}" if item.get("entrega") else "en pozo"


def listing_line(number: int, item: dict) -> str:
    parts = [f"{item['codigo']} – {item['titulo']}", item["precio"]]
    if stage := pozo(item):
        parts.append(stage)
    if item.get("dormitorios"):
        parts.append(f"{item['dormitorios']} dorm.")
    place = item.get("referencia_ubicacion") or ", ".join(p for p in (item.get("barrio"), item.get("ciudad")) if p)
    if place:
        parts.append(place)
    parts += item.get("distancias", [])
    return f"{number}. " + ", ".join(parts)


def results(items: list[dict], total: int, search: str, start: int = 1, sort: str | None = None,
            offer_zones: bool = False, intro: str | None = None) -> str:
    lines = "\n".join(listing_line(start + i, item) for i, item in enumerate(items))
    order = f", {SORTED[sort]}" if sort in SORTED and total > 1 else ""
    if intro:
        pass
    elif start > 1:
        intro = "Estas son más opciones:"
    elif total == 1:
        intro = f"Encontré 1 opción ({search}):"
    elif total <= len(items):
        intro = f"Encontré {total} opciones ({search}){order}:"
    else:
        intro = f"Encontré {total} opciones ({search}). Te muestro las primeras {len(items)}{order}:"
    more = start - 1 + len(items) < total
    footer = "¿Querés ver fotos o más datos de alguna, o coordinamos una visita?"
    if more:
        footer += " Si querés ver otras, decime «ver más»"
        footer += f", o te digo en qué zonas están las {total}." if offer_zones else "."
    return f"{intro}\n{lines}\n{footer}"


def alternatives(items: list[dict], search: str) -> str:
    lines = "\n".join(listing_line(i, item) for i, item in enumerate(items, start=1))
    return (f"No encontré {search}, pero en esa zona tengo:\n{lines}\n"
            "¿Te interesa alguna, o cambiamos algún criterio?")


def options(count: int) -> str:
    return "1 opción" if count == 1 else f"{count} opciones"


def only_excluded(search: str, filters: SearchFilters, count: int) -> str:
    """Nothing found, but there is something in what the client ruled out: say so instead of a plain "no"."""
    return (f"Por ahora no tengo {search}. Con esa búsqueda solo tengo {options(count)} en lo que me dijiste que no "
            f"querías ({excluded_names(filters)}). ¿Querés verlas igual, o cambiamos algún criterio?")


RELAXED = {"precio": "con otro presupuesto", "tipo": "de otro tipo de propiedad", "zona": "en otras zonas",
           "dormitorios": "con menos dormitorios", "banos": "con menos baños", "superficie": "con menos metros",
           "comodidades": "sin pedir {amenities}", "mas_dormitorios": "con más dormitorios",
           "en_pozo": "en pozo, para invertir (todavía no se pueden habitar)"}


def no_results_but(search: str, filters: SearchFilters, relaxed: list[tuple[str, int]]) -> str:
    """Nothing matches everything; what changing one criterion would give, counted in the database."""
    amenities = " ni ".join(filters.must_have) or "esas comodidades"
    if filters.max_bedrooms is not None and not filters.min_bedrooms:  # a monoambiente: the others have more
        relaxed = [("mas_dormitorios" if name == "dormitorios" else name, count) for name, count in relaxed]
    parts = [f"{options(count)} {RELAXED[name].format(amenities=amenities)}" for name, count in relaxed[:3]]
    joined = ", ".join(parts[:-1]) + " y " + parts[-1] if len(parts) > 1 else parts[0]
    return f"Por ahora no tengo {search}. Sí tengo {joined}. ¿Qué cambiamos?"


def compare(items: list[dict]) -> str:
    """Listings side by side, only with the data each one has."""
    blocks = []
    for number, item in enumerate(items, start=1):
        facts = [item["precio"]]
        if stage := pozo(item):
            facts.append(stage)
        if item.get("dormitorios"):
            facts.append(f"{item['dormitorios']} dorm.")
        if item.get("banos"):
            facts.append(_count(item["banos"], "baño", "baños"))
        if item.get("construido"):
            facts.append(f"{item['construido']} construidos")
        if item.get("terreno"):
            facts.append(f"terreno de {item['terreno']}")
        place = ", ".join(p for p in (item.get("barrio"), item.get("ciudad")) if p)
        block = f"{number}. {item['codigo']} – {item['titulo']}\n• " + " · ".join(facts)
        if place:
            block += f"\n• {place}"
        if item.get("comodidades"):
            block += "\n• Tiene: " + ", ".join(item["comodidades"])
        if item.get("expensas"):
            block += f"\n• Expensas: {item['expensas']}"
        blocks.append(block)
    return "Te las comparo con los datos que tengo:\n\n" + "\n\n".join(blocks) + "\n\n" + COMPARE_FOOTER


def no_results(filters: SearchFilters, search: str) -> str:
    ideas = []
    if filters.max_price is not None or filters.min_price is not None:
        ideas.append("otro presupuesto")
    if filters.min_bedrooms:
        ideas.append("menos dormitorios")
    if filters.max_bedrooms is not None:
        ideas.append("más dormitorios")
    if filters.min_bathrooms:
        ideas.append("menos baños")
    if filters.min_built_m2 or filters.min_land_m2:
        ideas.append("menos metros")
    if filters.property_types:
        ideas.append("otro tipo de propiedad")
    if filters.cities or filters.neighborhoods or filters.near:
        ideas.append("otra zona")
    if not ideas:
        return f"Por ahora no tengo {search}. ¿Querés que busquemos algo distinto?"
    joined = ", ".join(ideas[:-1]) + (" u " if ideas[-1].startswith("o") else " o ") + ideas[-1] if len(ideas) > 1 else ideas[0]
    return f"Por ahora no tengo {search}. Podemos probar con {joined}. ¿Qué cambiamos?"


def _location(item: dict) -> str:
    """ "Luque, a unos 10 minutos del aeropuerto": the agency's reference, plus the neighborhood and city it does not
    already name (not "… del aeropuerto (Luque)")."""
    reference = item.get("referencia_ubicacion")
    parts = [p for p in (item.get("barrio"), item.get("ciudad")) if p and not (reference and fold(p) in fold(reference))]
    place = ", ".join(parts)
    return f"{reference} ({place})" if reference and place else reference or place


# ---------- a listing's card: short, the important part in **bold** (each channel shows it its way) ----------

DETAIL_NEXT = ("Si querés saber algo puntual (formas de pago, cocheras, terminaciones…), preguntame. ¿Te mando las fotos o "
               "coordinamos una visita?")
SHOWN_AMENITIES = 5


def _price_line(item: dict) -> str:
    price = item["precio"][:1].upper() + item["precio"][1:]
    return f"💰 **{price}**" + (f" · {pozo(item)}" if pozo(item) else "")


def _size_line(item: dict) -> str | None:
    parts = [f"**{item['construido']}**" if item.get("construido") else None,
             f"terreno de **{item['terreno']}**" if item.get("terreno") else None,
             _count(item["dormitorios"], "dormitorio", "dormitorios") if item.get("dormitorios") else None,
             _count(item["banos"], "baño", "baños") if item.get("banos") else None]
    parts = [part for part in parts if part]
    return "📐 " + " · ".join(parts) if parts else None


def _floors(floors: str) -> str:
    """ "el piso 4", "los pisos 5, 7, 9", "los pisos del 5 al 21" """
    return f"los pisos {floors}" if "," in floors or "al" in floors else f"el piso {floors}"


def _units_left(item: dict) -> str | None:
    units = item.get("unidades") or {}
    if units.get("por_piso") and units.get("pisos"):
        return f"🔑 Hay en {_floors(units['pisos'])} (un asesor te confirma cuáles quedan)"
    left = units.get("disponibles", item.get("unidades_disponibles"))
    if not left:
        return None
    floors = units.get("pisos")
    where = f" (piso{'s' if floors and (',' in floors or 'al' in floors) else ''} {floors})" if floors else ""
    return f"🔑 {'Queda' if left == 1 else 'Quedan'} **{_count(left, 'unidad', 'unidades')}**{where}"


def card_lines(item: dict) -> list[str]:
    """Price, size, place and units left: what a client needs to decide whether to go on."""
    place = item.get("direccion") or _location(item)
    lines = [_price_line(item), _size_line(item), f"📍 {place}" if place else None, _units_left(item)]
    return [line for line in lines if line]


def detail(item: dict) -> str:
    """ "Más datos": a short card. The rest (payment plan, parking, the full description) is answered when asked."""
    lines = [f"**{item['titulo']}** ({item['codigo']})", "", *card_lines(item)]
    if item.get("plan_de_pago"):
        lines.append("💳 Con plan de pago en cuotas")
    if item.get("expensas"):
        lines.append(f"🧾 Expensas: {item['expensas']}")
    if item.get("amoblado"):
        lines.append("🛋️ Amoblado")
    if item.get("mascotas"):
        lines.append("🐾 Acepta mascotas")
    amenities = [amenity(a) for a in item.get("comodidades", []) if "aparte" not in a]
    if amenities:
        shown = ", ".join(amenities[:SHOWN_AMENITIES])
        lines.append(f"✨ {shown[:1].upper()}{shown[1:]}" + (" y más" if len(amenities) > SHOWN_AMENITIES else ""))
    if item.get("mismo_edificio"):
        lines.append("🏢 En el mismo edificio: " + ", ".join(item["mismo_edificio"]))
    if (item.get("unidades") or {}).get("aviso"):
        lines.append(f"⚠️ {item['unidades']['aviso']}")
    return "\n".join(lines) + "\n\n" + DETAIL_NEXT


def units_line(units: dict) -> str:
    """ "Quedan 9 unidades: pisos del 12 al 22, 28 m², de USD 53.043 a USD 61.558" """
    count = units.get("disponibles", 0)
    head = "Queda 1 unidad" if count == 1 else f"Quedan {count} unidades"
    if units.get("por_piso"):
        head = "Hay por piso (un asesor te confirma cuáles quedan)"
    parts = [f"piso{'s' if ',' in units['pisos'] or 'al' in units['pisos'] else ''} {units['pisos']}"
             if units.get("pisos") else None, units.get("superficies"),
             f"de {units['precios']}" if units.get("precios") and " a " in units["precios"] else units.get("precios")]
    parts = [part for part in parts if part]
    return head + (": " + ", ".join(parts) if parts else "")


def project_lines(item: dict) -> list[str]:
    """A project's typology: its units, the project, the payment plan, what is sold apart, the price list."""
    lines = []
    if item.get("unidades"):
        lines.append("• " + units_line(item["unidades"]))
    if item.get("proyecto"):
        lines.append(f"• Proyecto: {item['proyecto']}" + (f", de {item['desarrolladora']}" if item.get("desarrolladora") else ""))
    if item.get("obra"):
        lines.append(f"• Obra: {item['obra']}")
    if item.get("plan_de_pago"):
        lines.append("• Forma de pago: " + ", ".join(item["plan_de_pago"]))
    if item.get("aparte"):
        lines.append("• Aparte: " + "; ".join(item["aparte"]))
    if item.get("lista_de_precios"):
        lines.append(f"• Lista de precios: {item['lista_de_precios']}")
    if (item.get("unidades") or {}).get("aviso"):
        lines.append("• " + item["unidades"]["aviso"])
    return lines


def payment_plan(item: dict) -> str:
    """How a project's typology is paid, from the project's plan and one unit as an example."""
    lines = [f"Así se paga {item['titulo']} ({item['codigo']}):"] + [f"• {part}" for part in item.get("plan_de_pago", [])]
    if item.get("condiciones"):
        lines.append("Condiciones: " + "; ".join(item["condiciones"]) + ".")
    example = next((line for line in (item.get("unidades") or {}).get("lista", []) if "(" in line), None)
    if example:
        which = "" if item["unidades"].get("por_piso") else "la unidad "
        lines.append(f"Por ejemplo, {which}{example}.")
    if (item.get("unidades") or {}).get("aviso"):
        lines.append(item["unidades"]["aviso"])
    return "\n".join(lines) + "\n\n¿Querés el plan de otra unidad, ver fotos o coordinamos una visita?"


def introduce(item: dict, name: str | None, from_photo: bool) -> str:
    place = item.get("referencia_ubicacion") or ", ".join(p for p in (item.get("barrio"), item.get("ciudad")) if p)
    rooms = f", {_count(item['dormitorios'], 'dormitorio', 'dormitorios')}" if item.get("dormitorios") else ""
    stage = f", {pozo(item)}" if pozo(item) else ""
    summary = f"{item['titulo']} ({item['codigo']}): {item['precio']}{stage}{rooms}" + (f", {place}" if place else "")
    if from_photo:
        return f"¡Reconocí la propiedad de tu foto! Es {summary}. ¿Querés ver más fotos, más datos o coordinamos una visita?"
    # A new client from the website's button: straight to the listing they tapped.
    return listing_from_web(item, f"¡Hola{name_suffix(name)}! Gracias por escribirme ✨\n👀 Estás viendo")


NEXT_STEP = "¿Querés que te mande las fotos, más datos o coordinamos una visita?"
OVER_BUDGET = "Ojo: está por encima de lo que me dijiste (hasta {budget}). Si querés, te muestro opciones dentro de ese presupuesto."


def listing_from_web(item: dict, head: str, after: str = "") -> str:
    """A listing tapped on the website, as a card: what they are looking at, then the key data."""
    return "\n".join([f"{head} **{item['titulo']}** ({item['codigo']})", "", *card_lines(item)]) + after + f"\n\n{NEXT_STEP}"


def introduce_again(item: dict, seen_before: bool) -> str:
    """The same chat (they wrote a little while ago) and now a listing from the website: no greeting, straight to it."""
    return listing_from_web(item, "¡Es la que estábamos viendo! 👌\n👀" if seen_before else "¡Buena elección! 👌\n👀 Estás viendo")


def introduce_back(item: dict, name: str | None, returning: dict | None) -> str:
    """A client who wrote to us before (hours or days ago) and comes back with a listing from the website."""
    visits = (returning or {}).get("visitas_pendientes") or []
    reminder = (f"\n\nTe recuerdo tu visita a {visits[0]['titulo']} ({visits[0]['codigo']}) el {visits[0]['cuando']}."
                if visits else "")
    return listing_from_web(item, f"¡Hola de nuevo{name_suffix(name)}! 😊 Qué bueno que volviste.\n👀 Estás viendo", reminder)


def welcome_back(name: str | None, facts: dict, search: str | None) -> str:
    """A client who comes back after a pause and says hello: a warm welcome, where they left off (the last listing they
    opened, else their search), the catalog for anything else, and the advisor ready to help."""
    text = f"¡Hola de nuevo{name_suffix(name)}! 😊 ¡Qué alegría leerte otra vez!"
    seen = facts.get("propiedades_vistas", [])
    available = [item for item in seen if item["disponible"] and item.get("mirada")]  # one they opened
    gone = [item for item in seen if not item["disponible"]]
    if available:
        item = available[0]
        text += (f"\n\nLa última vez ({facts['ultima_vez']}) te quedaste viendo **{item['titulo']}** ({item['codigo']}). "
                 "¿Querés que sigamos con esa?")
    elif search:
        text += f"\n\nLa última vez ({facts['ultima_vez']}) buscabas {search}. ¿Seguimos con eso?"
    if gone:
        text += "\n\n" + " ".join(f"{item['titulo']} ({item['codigo']}) ya no está disponible." for item in gone[:2])
    for visit in facts.get("visitas_pendientes", [])[:2]:
        state = "confirmada" if visit["confirmada"] else "pendiente de confirmación"
        text += f"\n\nTenés una visita a {visit['titulo']} ({visit['codigo']}) el {visit['cuando']} ({state})."
    url = settings.public_website_url
    text += (f"\n\nSi preferís ver otra cosa, acá tenés todo el catálogo: {url}" if available or search else
             f"\n\nAcá tenés todo el catálogo, por si querés mirar: {url}")
    helper = f"{settings.advisor_short_name} está" if settings.advisor_short_name else "Estoy"
    return text + f"\n\n{helper} para ayudarte en lo que necesites ✨"


def which_property(items: list[tuple[str | None, str]]) -> str:
    """`items`: (code, title); a building has no code of its own."""
    lines = "\n".join(f"{number}. {code} – {title}" if code else f"{number}. {title}"
                      for number, (code, title) in enumerate(items, start=1))
    return f"¿De cuál me hablás?\n{lines}\nDecime el número o el código."


def fact_bullets(item: dict) -> list[str]:
    """Every datum of a listing, one per line: what a question the AI could not answer falls back to."""
    lines = [f"• Precio: {item['precio']}"]
    if item.get("en_pozo"):
        lines.append("• En pozo" + (f": entrega prevista en {item['entrega']}" if item.get("entrega") else " (todavía en construcción)"))
    rooms = [_count(item["dormitorios"], "dormitorio", "dormitorios") if item.get("dormitorios") else None,
             _count(item["banos"], "baño", "baños") if item.get("banos") else None]
    if any(rooms):
        lines.append("• " + " · ".join(r for r in rooms if r))
    sizes = [f"{item['construido']} construidos" if item.get("construido") else None,
             f"terreno de {item['terreno']}" if item.get("terreno") else None]
    if any(sizes):
        lines.append("• " + " · ".join(s for s in sizes if s))
    if item.get("direccion"):
        lines.append(f"• Dirección: {item['direccion']}")
    elif location := _location(item):
        lines.append(f"• Ubicación: {location}")
    if item.get("comodidades"):
        lines.append("• Tiene: " + ", ".join(item["comodidades"]))
    if item.get("expensas"):
        lines.append(f"• Expensas: {item['expensas']}")
    for key, label in (("amoblado", "Amoblado"), ("mascotas", "Acepta mascotas")):
        if item.get(key) is not None:
            lines.append(f"• {label}: {'sí' if item[key] else 'no'}")
    return lines + project_lines(item)


def question_fallback(item: dict) -> str:
    return QUESTION_FALLBACK.format(title=item["titulo"], code=item["codigo"], lines="\n".join(fact_bullets(item)))


def slots_list(slots: list[str]) -> str:
    return "\n".join(f"{number}. {slot}" for number, slot in enumerate(slots, start=1))


def documents_said(kinds: list[str], project: str | None) -> str:
    """ "el brochure de Boquerón Plaza y su lista de precios", "la lista de precios", "tu PDF". """
    of = f" de {project}" if project else ""
    if "brochure_con_precios" in kinds or {"brochure", "lista_precios"} <= set(kinds):
        return f"el brochure{of}, con su lista de precios" if "brochure_con_precios" in kinds else (
            f"el brochure{of} y {'sus listas' if kinds.count('lista_precios') > 1 else 'su lista'} de precios")
    if "brochure" in kinds:
        return f"el brochure{of}"
    if "lista_precios" in kinds:
        return f"la lista de precios{of}"
    return "tu PDF"


def seller_summary(info: dict) -> str:
    parts = []
    if info.get("tipo"):
        parts.append(TYPE_SINGULAR.get(info["tipo"], info["tipo"]))
    if info.get("operacion"):
        parts.append("para vender" if info["operacion"] == "venta" else "para alquilar")
    zone = ", ".join(p for p in (info.get("barrio"), info.get("ciudad")) if p)
    if zone:
        parts.append(f"en {zone}")
    if info.get("dormitorios"):
        parts.append(_count(info["dormitorios"], "dormitorio", "dormitorios"))
    if info.get("m2"):
        parts.append(f"{_amount(int(info['m2']))} m²")
    if info.get("precio"):
        parts.append(f"precio pretendido {MONEY_SIGN.get(info.get('moneda'), 'USD')} {_amount(info['precio'])}")
    return ", ".join(parts) or "tu propiedad"


# ---------- Overview: where the listings are, which types, which prices ----------

def _money(price: int, currency: str) -> str:
    return f"{'Gs.' if currency == 'PYG' else 'USD'} {_amount(price)}"


def _per_operation(rows: list[InventoryRow]) -> list[tuple[str, str, int, int, int]]:
    """(operation, currency, count, lowest, highest) for each operation and currency in the rows, most listings first."""
    totals: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        entry = totals.setdefault((row.operation, row.currency), [0, row.min_price, row.max_price])
        entry[0] += row.count
        entry[1], entry[2] = min(entry[1], row.min_price), max(entry[2], row.max_price)
    ordered = sorted(totals.items(), key=lambda item: (-item[1][0], list(OPERATION).index(item[0][0]), item[0][1]))
    return [(operation, currency, count, low, high) for (operation, currency), (count, low, high) in ordered]


def _price_from(operation: str, currency: str, low: int, high: int) -> str:
    """ "USD 280.000" for one price, "desde USD 44.100" for several; rents say it is per month."""
    text = _money(low, currency) if low == high else f"desde {_money(low, currency)}"
    return text if operation in ("venta", "en_pozo") else f"{text} / mes"


def _group_line(label: str, count: int, rows: list[InventoryRow], one_operation: bool) -> str:
    """ "Luque: 2, desde USD 95.000"; when sales and rents are mixed, "Asunción: 1 en venta (USD 160.000); 1 en
    alquiler (Gs. 6.500.000 / mes)"."""
    prices = [(operation, cnt, _price_from(operation, currency, low, high))
              for operation, currency, cnt, low, high in _per_operation(rows)]
    if one_operation:
        return f"{label}: {count}, " + "; ".join(price for _, _, price in prices)
    return f"{label}: " + "; ".join(f"{cnt} {OPERATION[operation]} ({price})" for operation, cnt, price in prices)


def zone_label(group) -> str:
    return group.key + (f" ({', '.join(group.details[:3])}{', …' if len(group.details) > 3 else ''})"
                        if group.details else "")


MAX_OVERVIEW_LINES = 10


def overview(result, search: str | None) -> str:
    """`result` is a facts.Overview with at least one listing. `search`: the search described, or None when the client
    has not said anything yet (the whole inventory)."""
    what = f"({search})" if search else "publicadas"
    one_operation = len({row.operation for group in result.groups for row in group.rows}) == 1
    groups = result.groups[:MAX_OVERVIEW_LINES]
    rest = len(result.groups) - len(groups)
    if result.by == "precio":
        lines = []
        for operation, currency, count, low, high in _per_operation([row for g in result.groups for row in g.rows]):
            span = _money(low, currency) if low == high else f"de {_money(low, currency)} a {_money(high, currency)}"
            lines.append(f"• {OPERATION[operation].capitalize()}: {options(count)}, {span}"
                         + ("" if operation in ("venta", "en_pozo") else " por mes"))
        return (f"Estos son los precios de lo que tengo {what}:\n" + "\n".join(lines)
                + "\n¿Cuál es tu presupuesto? Así te muestro las que te sirven.")
    if result.by == "tipo":
        lines = ["• " + _group_line(TYPE_PLURAL.get(group.key, group.key).capitalize(), group.count, group.rows,
                                    one_operation) for group in groups]
        intro = f"Tengo {options(result.total)} {what}:" if search else f"Tengo {options(result.total)} publicadas:"
        return intro + "\n" + "\n".join(lines) + "\n¿Qué tipo de propiedad te interesa?"
    lines = [f"{number}. " + _group_line(zone_label(group), group.count, group.rows, one_operation)
             for number, group in enumerate(groups, start=1)]
    if rest:
        lines.append(f"…y {rest} zona{'s' if rest > 1 else ''} más.")
    if len(result.groups) == 1:
        group, them = result.groups[0], "la" if result.total == 1 else "las"
        per = _per_operation(group.rows)
        if len({operation for operation, *_ in per}) == 1:
            prices = "; ".join(_price_from(op, cur, low, high) for op, cur, _, low, high in per)
        else:
            prices = "; ".join(f"{cnt} {OPERATION[op]} ({_price_from(op, cur, low, high)})" for op, cur, cnt, low, high in per)
        return f"Tengo {options(result.total)} {what}, en {zone_label(group)}: {prices}. ¿Querés que te {them} muestre?"
    intro = f"Tengo {options(result.total)} {what}, en estas zonas:"
    return intro + "\n" + "\n".join(lines) + "\n¿De qué zona te muestro las opciones? Respondeme con el número o el nombre."


def zones_list(labels: list[str]) -> str:
    return "\n".join(f"{number}. {label}" for number, label in enumerate(labels, start=1))


# ---------- results as messages: each option its own message, its photos with its card (dialogue/cards.py) ----------

def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " y " + words[-1]


def building_rooms(item: dict) -> str | None:
    """ "Monoambientes, 1 y 2 dormitorios", "3 dormitorios", "1 dormitorio y oficinas": what a building offers."""
    rooms = item.get("dormitorios", [])
    parts = ["monoambientes"] if 0 in rooms else []
    if numbers := [str(n) for n in rooms if n]:
        parts.append(_and(numbers) + (" dormitorio" if numbers == ["1"] else " dormitorios"))
    parts += [TYPE_PLURAL[kind] for kind in item.get("tipos", []) if kind not in ("departamento", "duplex")]
    if not parts:
        return None
    text = ", ".join(parts)
    return text[:1].upper() + text[1:]


def _amenities_line(item: dict) -> str | None:
    amenities = [amenity(a) for a in item.get("comodidades", []) if "aparte" not in a]
    if not amenities:
        return None
    shown = ", ".join(amenities[:SHOWN_AMENITIES])
    return f"✨ {shown[:1].upper()}{shown[1:]}" + (" y más" if len(amenities) > SHOWN_AMENITIES else "")


def _place_line(item: dict) -> str | None:
    place = item.get("direccion") or _location(item)
    parts = [part for part in (place, *item.get("distancias", [])) if part]
    return "📍 " + " · ".join(parts) if parts else None


def building_lines(item: dict, number: int | None = None, opened: bool = False) -> str:
    """A building's card: what it has and from what price. `opened`: the one the client asked to see, with who builds
    it, its works and its payment plan."""
    name = f"**{item['edificio']}**"
    head = f"{number}. {name}" if number else name
    if opened and item.get("desarrolladora"):
        head += f", de {item['desarrolladora']}"
    lines = [head, _price_line(item)]
    if rooms := building_rooms(item):
        lines.append(f"🏠 {rooms}" + (f" · **{item['superficies']}**" if item.get("superficies") else ""))
    lines += [_place_line(item)]
    if opened and item.get("obra"):
        lines.append(f"🏗️ Obra: {item['obra']}")
    if opened and item.get("plan_de_pago"):
        lines.append("💳 Con plan de pago en cuotas")
    if item.get("unidades_disponibles"):
        left = item["unidades_disponibles"]
        lines.append(f"🔑 {'Queda' if left == 1 else 'Quedan'} **{_count(left, 'unidad', 'unidades')}**")
    lines.append(_amenities_line(item))
    return "\n".join(line for line in lines if line)


def listing_option(number: int, item: dict) -> str:
    """A listing of no building among the results: its card, numbered."""
    place = _place_line(item)
    lines = [f"{number}. **{item['titulo']}** ({item['codigo']})", _price_line(item), _size_line(item), place,
             _units_left(item), _amenities_line(item)]
    return "\n".join(line for line in lines if line)


def typology_card(number: int, item: dict, building_name: str) -> str:
    """One typology of the building the client opened: what it is, its price, its size, what is left."""
    title = item["titulo"].replace(f" en {building_name}", "")
    price = item["precio"][:1].upper() + item["precio"][1:]
    lines = [f"{number}. **{title}** ({item['codigo']})", f"💰 **{price}**", _size_line(item), _units_left(item)]
    return "\n".join(line for line in lines if line)


def results_intro(total: int, shown: int, search: str, start: int = 1, sort: str | None = None,
                  buildings: bool = False) -> str:
    one, many = ("edificio", "edificios") if buildings else ("opción", "opciones")
    order = f", {SORTED[sort]}" if sort in SORTED and total > 1 and not buildings else ""
    if start > 1:
        return "Estos son más edificios:" if buildings else "Estas son más opciones:"
    if total == 1:
        return f"Encontré 1 {one} ({search}):"
    if total <= shown:
        return f"Encontré {total} {many} ({search}){order}:"
    first = "los primeros" if buildings else "las primeras"
    return f"Encontré {total} {many} ({search}). Te muestro {first} {shown}{order}:"


def results_closing(left: int, total: int, buildings: bool, offer_zones: bool = False) -> str:
    text = ("¿Cuál te interesa? Decime el número y te muestro qué tiene, con fotos y la ubicación." if buildings else
            "¿Querés ver fotos o más datos de alguna, o coordinamos una visita? Decime el número.")
    if offer_zones:
        return text + f" Si querés ver otras, decime «ver más», o te digo en qué zonas están las {total}."
    if left:
        text += f" Hay {left} más: ¿querés ver más?"
    return text


BUILDING_INTRO = "Te muestro **{name}**:"
OTHER_RESULTS = "Esas son todas las opciones de **{name}**. Estas son otras de tu búsqueda:"


def building_closing(left: int) -> str:
    text = "¿Querés fotos o más datos de alguna, o coordinamos una visita? Decime el número."
    if left == 1:
        return text + " Tiene 1 opción más: ¿querés verla?"
    return text + (f" Tiene {left} opciones más: ¿querés verlas?" if left else "")


SET_NAMES = {"fachada": "la fachada", "piscina": "la piscina", "quincho": "el quincho y la parrilla",
             "amenities": "los amenities", "vista": "la vista", "balcón": "el balcón", "patio": "el patio",
             "jardín": "el jardín", "living": "el living", "comedor": "el comedor", "cocina": "la cocina",
             "dormitorio": "los dormitorios", "baño": "los baños", "plano": "los planos", "otro": "lo demás"}
BUILDING_PHOTOS = "Te paso las fotos de **{name}**."
PHOTOS_OF = "Te paso las fotos {of_what} de **{name}**."
NO_PHOTOS_OF = ("Todavía no tengo fotos {of_what} de **{name}**, aunque su ficha dice que tiene. ¿Querés que le pida a "
                "{advisor} que te las mande?")
NOT_IN_LISTING = "En la ficha de **{name}** no figura {what}, así que no tengo fotos. ¿Querés que se lo pregunte a {advisor}?"
NO_PHOTOS_OF_ROOM = "Todavía no tengo fotos {of_what} de **{name}**. ¿Querés que le pida a {advisor} que te las mande?"


def set_names(sets: list[str]) -> str:
    return _and([SET_NAMES[key] for key in sets])


def of_sets(sets: list[str]) -> str:
    """ "de la piscina", "del quincho y la parrilla" """
    names = set_names(sets)
    return "del " + names[3:] if names.startswith("el ") else "de " + names


MORE_OF_BUILDING = "Estas son más opciones de **{name}**:"
OTHERS_LEFT = " Tu búsqueda tiene {count} opciones más: ¿querés verlas?"
OTHER_LEFT = " Tu búsqueda tiene 1 opción más: ¿querés verla?"
DISCARDED_BUILDING = "Listo, no te vuelvo a ofrecer **{name}**."
ALTERNATIVES_INTRO = "No encontré {search}, pero en esa zona tengo:"
ONLY_EN_POZO = "Con entrega inmediata no tengo {search}: lo que tengo está en pozo (todavía en obra)."
ALTERNATIVES_CLOSING = "¿Te interesa alguna, o cambiamos algún criterio?"
PHOTO_SIMILAR_INTRO = "Esa propiedad no la tenemos publicada, pero tengo estas parecidas:"
PHOTO_SIMILAR_CLOSING = "¿Querés ver fotos o más datos de alguna? Decime el número."


def and_list(parts: list[str]) -> str:
    """ "a, b y c"; "a y b, y c" when a part has its own "y". """
    last = ", y " if any(" y " in part for part in parts) else " y "
    return ", ".join(parts[:-1]) + last + parts[-1] if len(parts) > 1 else (parts[0] if parts else "")
