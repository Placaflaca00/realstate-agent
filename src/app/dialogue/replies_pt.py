"""The replies of replies.py in Brazilian Portuguese, for clients who write in Portuguese (many come from Brazil to
Ciudad del Este, Hernandarias and Encarnación). Same names and the same data as replies.py: only the words change.

Listing titles and descriptions stay as the agency wrote them (Spanish); amenity words the code knows are shown in
Portuguese. A change in replies.py goes here too (tests/test_language.py checks that both have every name)."""
from ..ai.schemas import SearchFilters
from ..core.config import settings
from ..services.property_search import GATED, InventoryRow, fold

TYPE_PLURAL = {"casa": "casas", "departamento": "apartamentos", "duplex": "duplex", "terreno": "terrenos",
               "local": "lojas", "oficina": "salas comerciais", "deposito": "galpões", "quinta": "chácaras",
               "estancia": "fazendas"}
TYPE_SINGULAR = {"casa": "uma casa", "departamento": "um apartamento", "duplex": "um duplex", "terreno": "um terreno",
                 "local": "uma loja", "oficina": "uma sala comercial", "deposito": "um galpão", "quinta": "uma chácara",
                 "estancia": "uma fazenda"}
OPERATION = {"venta": "à venda", "alquiler": "para alugar", "alquiler_temporal": "para temporada",
             "inversion": "para investir", "en_pozo": "na planta"}
SORTED = {"precio_menor": "do mais barato ao mais caro", "precio_mayor": "do mais caro ao mais barato",
          "mas_grande": "do maior ao menor", "mas_dormitorios": "os com mais quartos primeiro",
          "recientes": "os mais novos primeiro"}
PLACE_KIND = {"lago": "um lago", "rio": "um rio", "arroyo": "um córrego", "parque": "um parque", "playa": "uma praia",
              "escuela": "uma escola", "universidad": "uma universidade", "hospital": "um hospital",
              "shopping": "um shopping", "supermercado": "um supermercado", "avenida": "uma avenida"}
# Amenities as agencies write them (Spanish, folded) -> how a Brazilian client says them. Others are shown as written.
AMENITIES = {"piscina": "piscina", "pileta": "piscina", "quincho": "quincho (área gourmet)",
             "parrilla": "churrasqueira", "asador": "churrasqueira", "cochera": "garagem", "garage": "garagem",
             "garaje": "garagem", "estacionamiento": "estacionamento", "balcon": "sacada", "terraza": "terraço",
             "gimnasio": "academia", "amoblado": "mobiliado", "amueblado": "mobiliado", "jardin": "jardim",
             "patio": "quintal", "aire acondicionado": "ar-condicionado", "lavadero": "lavanderia",
             "seguridad": "segurança", "seguridad 24 horas": "segurança 24 horas", "sum": "salão de festas",
             "solarium": "solário", "vista al lago": "vista para o lago", "muelle": "píer", "mascotas": "animais",
             "mascota": "animais", "sauna": "sauna", "hidromasaje": "hidromassagem", "spa": "spa",
             "coworking": "coworking", "ascensor": "elevador", "porteria": "portaria", "deposito": "depósito",
             "baulera": "depósito", "dependencia de servicio": "dependência de empregada", "parque": "jardim"}

WEEKDAY_NAMES = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")

APOLOGY = "Desculpe, tive um problema técnico. Pode repetir sua última mensagem daqui a pouco?"
OFF_TOPIC = "Só posso te ajudar com imóveis: comprar, alugar ou vender. Você procura algo em especial?"
NOT_UNDERSTOOD = ("Desculpe, não entendi bem. Pode me contar o que você procura? Por exemplo: «apartamento para comprar em "
                  "Ciudad del Este até USD 150.000».")
ASK_SEARCH_DETAILS = ("Claro! Para buscar opções, me conta: você quer comprar, alugar ou investir? Em qual região? E, se "
                      "tiver, qual é o seu orçamento.")
OFFER_AGENT = ("Se quiser, passo sua busca para um corretor: às vezes eles têm imóveis que ainda não foram publicados. "
               "Quer que um corretor entre em contato?")
AGENT_COMING = ("Pronto! Passei sua consulta para um corretor, que vai te escrever por aqui. Enquanto isso, se quiser, "
                "seguimos vendo opções.")
AGENT_ALREADY = "Já avisei um corretor, que vai te escrever por aqui. Enquanto isso, se quiser, seguimos vendo opções."
KEEP_SEARCHING = "Combinado, seguimos nós. Quer mudar a região, o orçamento ou o tipo de imóvel?"
NO_MORE = "Essas são todas as opções que tenho com essa busca. Quer mudar algum critério?"
MORE_THAN_LISTED = ("Já te mostrei {shown} das {total} opções. Para ver as outras, vamos refinar a busca: qual região, "
                    "tipo de imóvel ou orçamento você prefere? Se quiser, também te digo em quais regiões elas estão.")
WHICH_ZONE = "De qual destas regiões te mostro as opções?\n{zones}\nResponda com o número ou o nome."
ZONE_DECLINED = "Combinado. Quer buscar por outro critério, como o tipo de imóvel ou o orçamento?"
EXCLUDED_DECLINED = "Combinado, não vou mostrar. Quer mudar outro critério, como o tipo ou o orçamento?"
SIMILAR_NONE = "Por enquanto não tenho outros parecidos com {title} ({code}). Quer buscar com outros critérios?"
CONSULT_TO_AGENT = ("Sobre {topic}: quem confirma é um corretor. Já passei sua consulta e ele vai te escrever por aqui. "
                    "Enquanto isso, se quiser, seguimos vendo opções.")
TOPICS = {"comision": "a comissão", "requisitos_alquiler": "os requisitos para alugar",
          "proceso_compra": "como é o processo de compra", "documentos": "os documentos", "reserva": "a reserva",
          "gastos": "os custos", "formas_pago": "as formas de pagamento", "financiacion": "o financiamento",
          "permuta": "a permuta", "horario": "o horário de atendimento", "oficina": "onde estamos",
          "contacto": "como falar com a gente", "otro": "sua consulta"}
OPINION_TO_AGENT = ("Não posso dar uma opinião sobre isso, mas um corretor que conhece bem a região pode te orientar. Já "
                    "passei sua consulta e ele vai te escrever por aqui.")
BOT_IDENTITY = ("Sou o assistente virtual da {agency}: te ajudo a buscar imóveis, envio fotos e informações e agendo "
                "visitas. Se preferir falar com uma pessoa, é só dizer que te passo para um corretor.")
WEBSITE = ("Aqui está todo o catálogo: {url} ✨\n\nOlhe com calma e, se algum te interessar, me diga qual e te passo "
           "o preço, mais fotos ou marcamos uma visita.")
ASK_ADVISOR_QUESTION = "Quer que eu pergunte a um corretor?"
DISCARDED_ALL = "Pronto, não vou te oferecer essas {count} opções de novo."
COMPARE_FOOTER = ("Se me disser o que é mais importante para você (preço, tamanho ou região), te mostro os que mais "
                  "combinam. Ou quer ver fotos ou agendar uma visita de algum?")
WHICH_TO_COMPARE = "Quais você quer comparar? Me diga os números da lista ou os códigos."
ASK_BUDGET = "Até quanto você quer gastar, mais ou menos? Assim te mostro opções que sirvam."
ASK_BEDROOMS = "Quantos quartos você precisa, no mínimo?"
DISCARDED = "Pronto, não vou te oferecer {title} ({code}) de novo."
SHOW_OTHERS = "Te mostro outras opções da busca?"
CHANGE_SOMETHING = "Quer buscar algo diferente, ou mudamos algum critério?"
CURRENCY_NAME = {"USD": "dólares", "PYG": "guaranis"}
MONEY_SIGN = {"USD": "USD", "PYG": "Gs.", "BRL": "R$"}
ASK_OTHER_CURRENCY = ("Por enquanto não tenho {search}. Os que combinam com o resto estão anunciados em {other} "
                      "({options}). Pode me dizer seu orçamento em {other}?")
OTHER_CURRENCY_TOO = "Também tenho {options} anunciadas em {other}: se quiser ver, me diga seu orçamento em {other}."
ALSO_EN_POZO = ("Também tenho {options} na planta, para investir (ainda não dá para morar). Se te interessarem, diga "
                "«na planta».")
ALSO_EXCLUDED = ("Além disso, no que você disse que não queria ({names}) tenho {options} com o que você pediu. Se quiser, "
                 "te mostro mesmo assim.")
AVOIDED_ZONE = "Atenção: {code} fica em {zone}, que você disse que preferia evitar."
AVOIDED_TYPE = "Atenção: {code} é {kind}, e você disse que não procurava esse tipo de imóvel."
YOU_ARE_WELCOME = "De nada{name}! Qualquer coisa, me escreva por aqui."
ANYTHING_ELSE = "Perfeito. Posso te ajudar com mais alguma coisa?"
ASK_RECOMMENDATIONS = ("Você gostaria que, se mais para frente entrar um imóvel que combine com o que você procura, eu "
                       "te mande? Seria um só, de vez em quando, e você pode me pedir para parar quando quiser.")
RECOMMENDATIONS_YES = ("Combinado! Se entrar algo que combine com o que você procura, eu te escrevo. Se em algum "
                       "momento preferir que não, me diga «não quero mais mensagens».")
RECOMMENDATIONS_NO = "Perfeito, não vou te escrever por conta própria. Qualquer coisa, me escreva por aqui."
WONT_WRITE_AGAIN = ("Pronto, não vou mais te escrever por conta própria. Se precisar de algo, me escreva quando quiser "
                    "e eu te ajudo.")
UNIT_WORD = "unidade"  # "…, unidade 14A" in a message about one unit of a project
OUTREACH_PRICE_DROP = ("Oi{name}! 👋 Estou te escrevendo porque o {code} ({title}) que você viu em {seen} baixou de "
                       "preço: agora está {price} (antes {before}). Quer que a gente marque uma visita?")
OUTREACH_SIMILAR_CHEAPER = ("Oi{name}! 👋 Entrou um imóvel que me fez lembrar de você: {title} ({code}). Tem o que você "
                            "gostou no {ref_code} ({shared}) e custa {difference} a menos. Quer que eu te mande as fotos?")
OUTREACH_SIMILAR_TO = ("Oi{name}! 👋 Entrou um imóvel parecido com o {ref_code} que você gostou: {title} ({code}), "
                       "{price}. {why}Quer que eu te mande as fotos?")
OUTREACH_SIMILAR = ("Oi{name}! 👋 Entrou um imóvel que combina com o que você procura: {title} ({code}), {price}. {why}Quer "
                    "que eu te mande as fotos?")
OUTREACH_REMINDER_LISTING = ("Oi{name}! 👋 Você ainda está procurando {search}? O {code} ({title}) que você gostou "
                             "continua disponível. Quer que a gente marque uma visita?")
OUTREACH_REMINDER_LIKED = ("Oi{name}! 👋 O {code} ({title}) que você gostou continua disponível. Quer que a gente "
                           "marque uma visita?")
OUTREACH_REMINDER = ("Oi{name}! 👋 Você ainda está procurando {search}? Se mudou algo (região, orçamento ou tipo de "
                     "imóvel), me conta que eu busco opções novas.")
OUTREACH_REMINDER_GENERIC = ("Oi{name}! 👋 Como está a busca? Se quiser, me conta o que você está procurando agora que "
                             "eu te mostro opções novas.")
OUTREACH_FOOTER = "Se preferir que eu não te escreva mais, me diga «não quero mais mensagens»."
BEDROOMS = {1: "1 quarto", "many": "{count} quartos"}
IN_CITY = "em {city}"
WHAT_NEXT_GENERIC = "Claro! Me conta o que você procura: comprar, alugar ou investir, região e orçamento."
WHAT_NEXT_LISTING = "Claro! Quer agendar uma visita a {title}, ou te envio fotos ou mais informações?"
WHICH_PROPERTY = "De qual imóvel? Me passe o código (por exemplo PROP-001) ou me conte o que você procura e te mostro opções."
UNKNOWN_CODE = "Não encontrei nenhum imóvel com o código {code}. Pode conferir?"
NOT_AVAILABLE = "{title} ({code}) não está mais disponível. Quer que eu busque algo parecido?"
PHOTOS = "Aqui estão as fotos de {title} ({code})."
NO_PHOTOS = "{title} ({code}) ainda não tem fotos. Se quiser, um corretor te envia ou agendamos uma visita."
QUESTION_FALLBACK = "Sobre {title} ({code}) tenho estas informações:\n{lines}"
VISIT_BOOKED = ("Pronto! Pré-reservei a visita a {title} ({code}) para {when}. Um corretor vai te escrever para "
                "confirmar.")
VISIT_BY_AGENT = ("Vou passar seu pedido de visita a {title} ({code}) para um corretor{when}. Ele vai te escrever por aqui "
                  "para combinar o dia e o horário.")
SLOT_REASONS = {
    "ocupado": "O horário de {when} já está ocupado.",
    "fuera_de_horario": "As visitas são de {days}, das {start}h às {end}h.",
    "muy_pronto": "Preciso de pelo menos {notice} horas de antecedência para agendar.",
    "sin_horario": "",
}
SLOTS = ("Para visitar {title} ({code}) tenho estes horários livres:\n{slots}\nQual fica melhor para você? Responda com "
         "o número.")
WHICH_SLOT = "Qual destes horários fica melhor para você?\n{slots}\nResponda com o número, ou me diga outro dia e horário."
SLOT_DECLINED = "Sem problema. Me diga qual dia e horário fica melhor e eu consulto a agenda."
SELLER_QUESTIONS = {
    "operacion": "Que ótimo! Você quer vender ou alugar?",
    "tipo": "Que tipo de imóvel é? (casa, apartamento, terreno, chácara…)",
    "zona": "Em qual cidade e bairro fica?",
    "dormitorios": "Quantos quartos tem?",
    "m2": "Quantos m² tem, mais ou menos (terreno ou área construída)?",
    "precio": "Você tem um preço em mente? Se ainda não, diga «não sei» e {advisor} avalia.",
}
SELLER_DONE = "Obrigado! Anotei: {summary}. Vou passar para {advisor} avaliar, e te aviso por aqui assim que me responder."
ASK_FOR_BROCHURE = "Claro! Me mande o material (brochure) em PDF por aqui (e a tabela de preços, se estiver separada)."
BROCHURE_DONE = "Obrigado! Recebi {what}. Vou passar para {advisor} avaliar, e te aviso por aqui assim que me responder."
BROCHURE_ADDED = "Obrigado! Junto {what} ao que já passei para {advisor}. Te aviso por aqui assim que me responder."
BROCHURE_NO_PRICES = ("Recebi {what} 👍 Não encontrei os preços. Você tem a tabela de preços? Se for outro PDF, me mande "
                      "por aqui; se não tiver, diga «não tenho».")
BROCHURE_SOME_PRICES = ("Recebi {what} 👍 Tem algum preço solto, mas não a tabela. Você tem a tabela de preços? Se for "
                        "outro PDF, me mande por aqui; se não tiver, diga «não tenho».")
PRICE_LIST_ONLY = ("Recebi {what} 👍 Você tem também o material do projeto (fotos e descrição)? Me mande por aqui; se não "
                   "tiver, diga «não tenho».")
PDF_TOO_HEAVY = ("Recebi seu PDF 👍 Não consegui abri-lo, mas vou passá-lo assim para {advisor}. "
                 "Se a tabela de preços estiver em outro PDF, me mande também. Te aviso por aqui assim que me responder.")
PDF_NOT_BROCHURE = ("Recebi seu PDF, mas parece {what}, não um material de venda. Se quiser que {advisor} venda um imóvel "
                    "ou projeto seu, me mande o material em PDF.")
PDF_NOT_BROCHURE_TOO = "O PDF «{name}» parece {what}, não um material de venda, então esse eu não passei."
PDF_LOCKED = "Seu PDF tem senha e não consigo abri-lo. Pode me mandar sem senha?"
PDF_BROKEN = "Não consegui abrir esse PDF. Pode me mandar de novo?"
NOT_A_PDF = "Por enquanto leio os materiais em PDF. Pode me mandar em PDF?"
SEND_PRICE_LIST = "Claro! Me mande a tabela de preços por aqui quando tiver."
SEND_BROCHURE = "Claro! Me mande o material por aqui quando tiver."
WITHOUT_IT = "Perfeito, vou passar assim para {advisor}. Te aviso por aqui assim que me responder."
SEVERAL_PROJECTS_READING = ("Obrigado! Recebi {count} projetos: {what} 👍 Estou lendo para passar completos para "
                            "{advisor}, cada um separado. Daqui a pouco te escrevo se faltar algum dado, um projeto "
                            "de cada vez.")
BROCHURE_READING = ("Obrigado! Recebi {what} 👍 Estou lendo para passar completo para {advisor}. Daqui a pouco te "
                    "escrevo se faltar algum dado.")
WITHOUT_IT_READING = "Perfeito 👍 Vou ler para passar completo para {advisor}. Daqui a pouco te escrevo se faltar algum dado."
DRAFT_INTRO = "Já li {project} 👍 Para {advisor} poder publicar, {missing}. "
DRAFT_NOTED = "Anotado ✅ "
DRAFT_AGAIN = "Desculpe, não entendi 🙏 "
DRAFT_SKIPPED = "Sem problema, isso {advisor} completa. "
DRAFT_DONE = "Pronto, já tenho tudo! 🙌 Vou passar para {advisor} e te aviso por aqui assim que ver."
DRAFT_SENT = "Pronto, já passei para {advisor} 👍 Te aviso por aqui assim que ver."
DRAFT_REMINDER = "\n\nAliás, de {project} ainda preciso saber: {question}"
PROJECT_QUESTIONS = {
    "nombre": "Qual é o nome do projeto?",
    "desarrolladora": "Qual incorporadora ou construtora faz o projeto?",
    "ciudad": "Em que cidade fica?",
    "barrio": "Em que bairro fica?",
    "ubicacion": "Onde fica exatamente? Me mande a localização (📎 → Localização) ou o endereço (rua e esquina).",
    "etapa": "Está na planta ou em construção, ou já está pronto?",
    "entrega": "Para quando é a entrega? Mês e ano, por exemplo «junho 2028».",
    "forma_pago": "Qual é a forma de pagamento? Por exemplo «30% de entrada e 36 parcelas».",
    "vigencia": "Até quando valem estes preços? Uma data, ou «não vencem».",
    "precio": "A partir de quanto se vende «{typology}»?",
    "tipo": "«{typology}» é um apartamento, um escritório, uma loja…?",
    "dormitorios": "Quantos quartos tem «{typology}»?",
    "banos": "Quantos banheiros tem «{typology}»?",
    "m2": "Quantos m² tem «{typology}»?",
}


def draft_missing(count: int) -> str:
    return "falta 1 dado" if count == 1 else f"faltam {count} dados"
FIRST_CONTACT_OPENING = "Oi{name}! Obrigado por entrar em contato ✨ "
GENERIC_PLACE = ("Para buscar perto de {kinds} preciso do nome do lugar (por exemplo «perto do Lago Ypacaraí»). Também "
                 "posso buscar por cidade ou bairro.")
PLACE_NOT_FOUND = "Não encontrei «{names}» no mapa. Pode escrever de outro jeito, ou me dizer a cidade?"
MAPS_ERROR = "Não consegui localizar esse lugar no mapa agora. Vamos tentar com a cidade ou o bairro?"
PHOTO_NOT_OURS = ("Esse imóvel não está publicado por nós. Me conta o que você procura (comprar, alugar ou investir, "
                  "região e orçamento) e te busco opções.")
PHOTO_SIMILAR = ("Esse imóvel não está publicado por nós, mas tenho estes parecidos:\n{lines}\n"
                 "Quer ver fotos ou mais informações de algum?")
HELLO_AGAIN = "Oi! 😊 Estou aqui para o que você precisar. Como posso te ajudar?"
YOUR_SEARCH = "sua busca"
EVERYTHING_PUBLISHED = "imóveis publicados"
SIMILAR_INTRO = "Parecidos com {title} ({code}), {search}:"
DAY_FULL = "Para {weekday} {day} não tenho horários livres."
VISIT_PREFERRED = " (você prefere {when})"
ASK_BUDGET_IN_DOLLARS = ("Os preços estão em dólares ou em guaranis, não em reais: se me disser seu orçamento em dólares, "
                         "eu levo em conta.")
FROM_REAIS = "Considerei R$ {reais} como uns USD {dollars} (cotação da imobiliária: R$ {rate} por dólar)."


def name_suffix(name: str | None) -> str:
    first = (name or "").split()[0] if name and name.strip() else ""
    return f", {first}" if first else ""


def greeting(name: str | None, returning: bool = False) -> str:
    return f"Oi de novo{name_suffix(name)}! 😊 Que alegria falar com você de novo! " if returning else \
        f"Oi{name_suffix(name)}! "


def first_contact(name: str | None, from_web: bool = False) -> str:
    where = " pelo site" if from_web else ""
    return (f"Oi{name_suffix(name)}! Obrigado por entrar em contato{where} ✨ Vai ser um prazer te ajudar na sua consulta "
            "imobiliária.\n\nSe você procura um imóvel, me conta o que tem em mente (região, orçamento, para morar ou "
            "investir) e te mostro opções. Se quiser vender o seu, me manda todas as informações e logo te respondo.")


def signature(with_website: bool) -> str:
    lines = [settings.advisor_name or settings.agency_name] + ([settings.advisor_title] if settings.advisor_title else [])
    if with_website:
        lines.append(f"🏠 Todos os imóveis: {settings.public_website_url}")
    return "\n".join(lines)


def advisor() -> str:
    return settings.advisor_short_name or "um corretor"


def amenity(word: str) -> str:
    """ "balcón" -> "sacada": an amenity in the client's words, when the code knows it."""
    return AMENITIES.get(fold(word), word)


def describe_search(filters: SearchFilters, exclusions: bool = True) -> str:
    """ "casas à venda em Luque com 3 quartos ou mais, até USD 150.000"."""
    plural = TYPE_PLURAL | ({"departamento": "studios"} if filters.max_bedrooms == 0 else {})
    kinds = " ou ".join(plural[kind] for kind in filters.property_types) or (
        "studios" if filters.max_bedrooms == 0 else "imóveis")
    parts = [kinds]
    if filters.stage == "en_pozo":
        parts.append(OPERATION["en_pozo"])
    elif filters.operation:
        parts.append(OPERATION[filters.operation])
    if filters.stage == "terminada":
        parts.append("prontos para morar")
    zones = [*filters.neighborhoods, *filters.cities]
    if zones:
        parts.append("em " + " ou ".join(zone_name(zone) for zone in zones))
    named = [place.name for place in filters.near if place.name]
    if named:
        parts.append("perto de " + " e ".join(named))
    if exclusions and filters.exclude_zones:
        parts.append("fora de " + " e ".join(zone_name(zone) for zone in filters.exclude_zones))
    extras = []
    if exclusions and filters.exclude_property_types:
        extras.append("que não sejam " + " nem ".join(TYPE_PLURAL[kind] for kind in filters.exclude_property_types))
    if filters.min_bedrooms:
        extras.append(f"com {filters.min_bedrooms} quarto{'s' if filters.min_bedrooms > 1 else ''} ou mais")
    if filters.max_bedrooms:
        extras.append(f"de até {filters.max_bedrooms} quarto{'s' if filters.max_bedrooms > 1 else ''}")
    if filters.min_bathrooms:
        extras.append(f"com {filters.min_bathrooms} banheiro{'s' if filters.min_bathrooms > 1 else ''} ou mais")
    if filters.min_built_m2:
        extras.append(f"de {_amount(filters.min_built_m2)} m² construídos ou mais")
    if filters.min_land_m2:
        extras.append(f"com terreno de {_amount(filters.min_land_m2)} m² ou mais")
    if filters.must_have:
        extras.append("com " + " e ".join(amenity(word) for word in filters.must_have))
    if filters.must_not_have:
        extras.append("sem " + " nem ".join(amenity(word) for word in filters.must_not_have))
    money = "Gs." if filters.currency == "PYG" else "USD"
    if filters.min_price is not None and filters.max_price is not None:
        extras.append(f"entre {money} {_amount(filters.min_price)} e {money} {_amount(filters.max_price)}")
    elif filters.max_price is not None and filters.below_price:
        extras.append(f"de menos de {money} {_amount(filters.max_price)}")
    elif filters.max_price is not None:
        extras.append(f"até {money} {_amount(filters.max_price)}")
    elif filters.min_price is not None:
        extras.append(f"a partir de {money} {_amount(filters.min_price)}")
    if (filters.max_price or filters.min_price) and settings.usd_to_pyg > 0:
        extras[-1] += f" (uns {_converted(filters.max_price or filters.min_price, filters.currency)})"
    return " ".join(parts) + (", " + ", ".join(extras) if extras else "")


def _converted(amount: int, currency: str) -> str:
    if currency == "USD":
        return f"Gs. {_amount(int(round(amount * settings.usd_to_pyg, -6)))}"
    return f"USD {_amount(int(round(amount / settings.usd_to_pyg, -3)))}"


def zone_name(zone: str) -> str:
    return "condomínios fechados" if fold(zone) in GATED else zone


def excluded_names(filters: SearchFilters) -> str:
    names = [*(zone_name(zone) for zone in filters.exclude_zones),
             *(TYPE_PLURAL[kind] for kind in filters.exclude_property_types)]
    return ", ".join(names[:-1]) + " e " + names[-1] if len(names) > 1 else (names[0] if names else "")


def _amount(value: int) -> str:
    return f"{value:,}".replace(",", ".")


def pozo(item: dict) -> str | None:
    """ "na planta, entrega em dezembro de 2029" for a listing not built yet; None for the others."""
    if not item.get("en_pozo"):
        return None
    return f"na planta, entrega em {item['entrega']}" if item.get("entrega") else "na planta"


def _count(number: int, one: str, many: str) -> str:
    return f"{number} {one if number == 1 else many}"


def _rooms(count: int) -> str:
    return _count(count, "quarto", "quartos")


def listing_line(number: int, item: dict) -> str:
    parts = [f"{item['codigo']} – {item['titulo']}", item["precio"]]
    if stage := pozo(item):
        parts.append(stage)
    if item.get("dormitorios"):
        parts.append(_rooms(item["dormitorios"]))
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
        intro = "Estas são mais opções:"
    elif total == 1:
        intro = f"Encontrei 1 opção ({search}):"
    elif total <= len(items):
        intro = f"Encontrei {total} opções ({search}){order}:"
    else:
        intro = f"Encontrei {total} opções ({search}). Te mostro as primeiras {len(items)}{order}:"
    more = start - 1 + len(items) < total
    footer = "Quer ver fotos ou mais informações de alguma, ou agendamos uma visita?"
    if more:
        footer += " Se quiser ver outras, diga «ver mais»"
        footer += f", ou te digo em quais regiões estão as {total}." if offer_zones else "."
    return f"{intro}\n{lines}\n{footer}"


def alternatives(items: list[dict], search: str) -> str:
    lines = "\n".join(listing_line(i, item) for i, item in enumerate(items, start=1))
    return (f"Não encontrei {search}, mas nessa região tenho:\n{lines}\n"
            "Alguma te interessa, ou mudamos algum critério?")


def options(count: int) -> str:
    return "1 opção" if count == 1 else f"{count} opções"


def only_excluded(search: str, filters: SearchFilters, count: int) -> str:
    return (f"Por enquanto não tenho {search}. Com essa busca só tenho {options(count)} no que você disse que não "
            f"queria ({excluded_names(filters)}). Quer ver mesmo assim, ou mudamos algum critério?")


RELAXED = {"precio": "com outro orçamento", "tipo": "de outro tipo de imóvel", "zona": "em outras regiões",
           "dormitorios": "com menos quartos", "banos": "com menos banheiros", "superficie": "com menos metros",
           "comodidades": "sem exigir {amenities}", "mas_dormitorios": "com mais quartos",
           "en_pozo": "na planta, para investir (ainda não dá para morar)"}


def no_results_but(search: str, filters: SearchFilters, relaxed: list[tuple[str, int]]) -> str:
    amenities = " nem ".join(amenity(word) for word in filters.must_have) or "essas comodidades"
    if filters.max_bedrooms is not None and not filters.min_bedrooms:
        relaxed = [("mas_dormitorios" if name == "dormitorios" else name, count) for name, count in relaxed]
    parts = [f"{options(count)} {RELAXED[name].format(amenities=amenities)}" for name, count in relaxed[:3]]
    joined = ", ".join(parts[:-1]) + " e " + parts[-1] if len(parts) > 1 else parts[0]
    return f"Por enquanto não tenho {search}. Mas tenho {joined}. O que mudamos?"


def compare(items: list[dict]) -> str:
    blocks = []
    for number, item in enumerate(items, start=1):
        facts = [item["precio"]]
        if stage := pozo(item):
            facts.append(stage)
        if item.get("dormitorios"):
            facts.append(_rooms(item["dormitorios"]))
        if item.get("banos"):
            facts.append(_count(item["banos"], "banheiro", "banheiros"))
        if item.get("construido"):
            facts.append(f"{item['construido']} construídos")
        if item.get("terreno"):
            facts.append(f"terreno de {item['terreno']}")
        place = ", ".join(p for p in (item.get("barrio"), item.get("ciudad")) if p)
        block = f"{number}. {item['codigo']} – {item['titulo']}\n• " + " · ".join(facts)
        if place:
            block += f"\n• {place}"
        if item.get("comodidades"):
            block += "\n• Tem: " + ", ".join(amenity(word) for word in item["comodidades"])
        if item.get("expensas"):
            block += f"\n• Condomínio: {item['expensas']}"
        blocks.append(block)
    return "Comparo com as informações que tenho:\n\n" + "\n\n".join(blocks) + "\n\n" + COMPARE_FOOTER


def no_results(filters: SearchFilters, search: str) -> str:
    ideas = []
    if filters.max_price is not None or filters.min_price is not None:
        ideas.append("outro orçamento")
    if filters.min_bedrooms:
        ideas.append("menos quartos")
    if filters.max_bedrooms is not None:
        ideas.append("mais quartos")
    if filters.min_bathrooms:
        ideas.append("menos banheiros")
    if filters.min_built_m2 or filters.min_land_m2:
        ideas.append("menos metros")
    if filters.property_types:
        ideas.append("outro tipo de imóvel")
    if filters.cities or filters.neighborhoods or filters.near:
        ideas.append("outra região")
    if not ideas:
        return f"Por enquanto não tenho {search}. Quer buscar algo diferente?"
    joined = ", ".join(ideas[:-1]) + " ou " + ideas[-1] if len(ideas) > 1 else ideas[0]
    return f"Por enquanto não tenho {search}. Podemos tentar com {joined}. O que mudamos?"


def _location(item: dict) -> str:
    reference = item.get("referencia_ubicacion")
    parts = [p for p in (item.get("barrio"), item.get("ciudad")) if p and not (reference and fold(p) in fold(reference))]
    place = ", ".join(parts)
    return f"{reference} ({place})" if reference and place else reference or place


DETAIL_NEXT = ("Se quiser saber algo específico (formas de pagamento, garagem, acabamentos…), me pergunte. Te mando as fotos "
               "ou agendamos uma visita?")
SHOWN_AMENITIES = 5


def _price_line(item: dict) -> str:
    price = item["precio"][:1].upper() + item["precio"][1:]
    return f"💰 **{price}**" + (f" · {pozo(item)}" if pozo(item) else "")


def _size_line(item: dict) -> str | None:
    parts = [f"**{item['construido']}**" if item.get("construido") else None,
             f"terreno de **{item['terreno']}**" if item.get("terreno") else None,
             _rooms(item["dormitorios"]) if item.get("dormitorios") else None,
             _count(item["banos"], "banheiro", "banheiros") if item.get("banos") else None]
    parts = [part for part in parts if part]
    return "📐 " + " · ".join(parts) if parts else None


def _floors(floors: str) -> str:
    """ "no andar 4", "nos andares 5, 7, 9", "nos andares do 5 ao 21" """
    if "," in floors or "al" in floors:
        return "nos andares " + floors.replace("del ", "do ").replace(" al ", " ao ")
    return f"no andar {floors}"


def _units_left(item: dict) -> str | None:
    units = item.get("unidades") or {}
    if units.get("por_piso") and units.get("pisos"):
        return f"🔑 Tem {_floors(units['pisos'])} (um assessor te confirma quais restam)"
    left = units.get("disponibles", item.get("unidades_disponibles"))
    if not left:
        return None
    floors = units.get("pisos")
    where = f" (andar{'es' if floors and (',' in floors or 'al' in floors) else ''} {floors})" if floors else ""
    return f"🔑 {'Resta' if left == 1 else 'Restam'} **{_count(left, 'unidade', 'unidades')}**{where}"


def card_lines(item: dict) -> list[str]:
    place = item.get("direccion") or _location(item)
    lines = [_price_line(item), _size_line(item), f"📍 {place}" if place else None, _units_left(item)]
    return [line for line in lines if line]


def detail(item: dict) -> str:
    lines = [f"**{item['titulo']}** ({item['codigo']})", "", *card_lines(item)]
    if item.get("plan_de_pago"):
        lines.append("💳 Com plano de pagamento em parcelas")
    if item.get("expensas"):
        lines.append(f"🧾 Condomínio: {item['expensas']}")
    if item.get("amoblado"):
        lines.append("🛋️ Mobiliado")
    if item.get("mascotas"):
        lines.append("🐾 Aceita animais")
    amenities = [amenity(a) for a in item.get("comodidades", []) if "aparte" not in a]
    if amenities:
        shown = ", ".join(amenities[:SHOWN_AMENITIES])
        lines.append(f"✨ {shown[:1].upper()}{shown[1:]}" + (" e mais" if len(amenities) > SHOWN_AMENITIES else ""))
    if item.get("mismo_edificio"):
        lines.append("🏢 No mesmo prédio: " + ", ".join(item["mismo_edificio"]))
    if (item.get("unidades") or {}).get("aviso"):
        lines.append(f"⚠️ {item['unidades']['aviso']}")
    return "\n".join(lines) + "\n\n" + DETAIL_NEXT


def units_line(units: dict) -> str:
    """ "Restam 9 unidades: andares do 12 ao 22, 28 m², de USD 53.043 a USD 61.558" """
    count = units.get("disponibles", 0)
    head = "Resta 1 unidade" if count == 1 else f"Restam {count} unidades"
    if units.get("por_piso"):
        head = "Tem por andar (um assessor te confirma quais restam)"
    floors = units.get("pisos")
    if floors:
        floors = floors.replace("del ", "do ").replace(" al ", " ao ")
    parts = [f"andar{'es' if ',' in floors or ' ao ' in floors else ''} {floors}" if floors else None,
             units.get("superficies"),
             f"de {units['precios']}" if units.get("precios") and " a " in units["precios"] else units.get("precios")]
    parts = [part for part in parts if part]
    return head + (": " + ", ".join(parts) if parts else "")


def project_lines(item: dict) -> list[str]:
    """A project's typology: its units, the project, the payment plan, what is sold apart, the price list (the
    agency's own lines stay as written; the writer puts them in Portuguese)."""
    lines = []
    if item.get("unidades"):
        lines.append("• " + units_line(item["unidades"]))
    if item.get("proyecto"):
        lines.append(f"• Empreendimento: {item['proyecto']}" + (f", da {item['desarrolladora']}" if item.get("desarrolladora") else ""))
    if item.get("obra"):
        lines.append(f"• Obra: {item['obra']}")
    if item.get("plan_de_pago"):
        lines.append("• Forma de pagamento: " + ", ".join(item["plan_de_pago"]))
    if item.get("aparte"):
        lines.append("• À parte: " + "; ".join(item["aparte"]))
    if item.get("lista_de_precios"):
        lines.append(f"• Tabela de preços: {item['lista_de_precios']}")
    if (item.get("unidades") or {}).get("aviso"):
        lines.append("• " + item["unidades"]["aviso"])
    return lines


def payment_plan(item: dict) -> str:
    lines = [f"Assim se paga {item['titulo']} ({item['codigo']}):"] + [f"• {part}" for part in item.get("plan_de_pago", [])]
    if item.get("condiciones"):
        lines.append("Condições: " + "; ".join(item["condiciones"]) + ".")
    example = next((line for line in (item.get("unidades") or {}).get("lista", []) if "(" in line), None)
    if example:
        which = "" if item["unidades"].get("por_piso") else "a unidade "
        lines.append(f"Por exemplo, {which}{example}.")
    if (item.get("unidades") or {}).get("aviso"):
        lines.append(item["unidades"]["aviso"])
    return "\n".join(lines) + "\n\nQuer o plano de outra unidade, ver fotos ou agendamos uma visita?"


def introduce(item: dict, name: str | None, from_photo: bool) -> str:
    place = item.get("referencia_ubicacion") or ", ".join(p for p in (item.get("barrio"), item.get("ciudad")) if p)
    rooms = f", {_rooms(item['dormitorios'])}" if item.get("dormitorios") else ""
    stage = f", {pozo(item)}" if pozo(item) else ""
    summary = f"{item['titulo']} ({item['codigo']}): {item['precio']}{stage}{rooms}" + (f", {place}" if place else "")
    if from_photo:
        return f"Reconheci o imóvel da sua foto! É {summary}. Quer ver mais fotos, mais informações ou agendamos uma visita?"
    return listing_from_web(item, f"Oi{name_suffix(name)}! Obrigado por me escrever ✨\n👀 Você está vendo")


NEXT_STEP = "Quer que eu te mande as fotos, mais informações ou agendamos uma visita?"
OVER_BUDGET = "Atenção: está acima do que você me disse (até {budget}). Se quiser, te mostro opções dentro desse orçamento."


def listing_from_web(item: dict, head: str, after: str = "") -> str:
    return "\n".join([f"{head} **{item['titulo']}** ({item['codigo']})", "", *card_lines(item)]) + after + f"\n\n{NEXT_STEP}"


def introduce_again(item: dict, seen_before: bool) -> str:
    return listing_from_web(item, "É o que estávamos vendo! 👌\n👀" if seen_before else "Boa escolha! 👌\n👀 Você está vendo")


def introduce_back(item: dict, name: str | None, returning: dict | None) -> str:
    visits = (returning or {}).get("visitas_pendientes") or []
    reminder = (f"\n\nLembrando da sua visita a {visits[0]['titulo']} ({visits[0]['codigo']}) em {visits[0]['cuando']}."
                if visits else "")
    return listing_from_web(item, f"Oi de novo{name_suffix(name)}! 😊 Que bom que você voltou.\n👀 Você está vendo", reminder)


def welcome_back(name: str | None, facts: dict, search: str | None) -> str:
    text = f"Oi de novo{name_suffix(name)}! 😊 Que alegria falar com você de novo!"
    seen = facts.get("propiedades_vistas", [])
    available = [item for item in seen if item["disponible"] and item.get("mirada")]  # one they opened
    gone = [item for item in seen if not item["disponible"]]
    if available:
        item = available[0]
        text += (f"\n\nDa última vez ({facts['ultima_vez']}) você ficou vendo **{item['titulo']}** ({item['codigo']}). "
                 "Quer que a gente continue com esse?")
    elif search:
        text += f"\n\nDa última vez ({facts['ultima_vez']}) você procurava {search}. Seguimos com isso?"
    if gone:
        text += "\n\n" + " ".join(f"{item['titulo']} ({item['codigo']}) não está mais disponível." for item in gone[:2])
    for visit in facts.get("visitas_pendientes", [])[:2]:
        state = "confirmada" if visit["confirmada"] else "aguardando confirmação"
        text += f"\n\nVocê tem uma visita a {visit['titulo']} ({visit['codigo']}) marcada para {visit['cuando']} ({state})."
    url = settings.public_website_url
    text += (f"\n\nSe preferir ver outra coisa, aqui está todo o catálogo: {url}" if available or search else
             f"\n\nAqui está todo o catálogo, se quiser dar uma olhada: {url}")
    helper = f"{settings.advisor_short_name} está" if settings.advisor_short_name else "Estou"
    return text + f"\n\n{helper} à disposição para te ajudar no que precisar ✨"


def which_property(items: list[tuple[str | None, str]]) -> str:
    """`items`: (code, title); a building has no code of its own."""
    lines = "\n".join(f"{number}. {code} – {title}" if code else f"{number}. {title}"
                      for number, (code, title) in enumerate(items, start=1))
    return f"De qual você está falando?\n{lines}\nMe diga o número ou o código."


def fact_bullets(item: dict) -> list[str]:
    lines = [f"• Preço: {item['precio']}"]
    if item.get("en_pozo"):
        lines.append("• Na planta" + (f": entrega prevista em {item['entrega']}" if item.get("entrega") else " (ainda em construção)"))
    rooms = [_rooms(item["dormitorios"]) if item.get("dormitorios") else None,
             _count(item["banos"], "banheiro", "banheiros") if item.get("banos") else None]
    if any(rooms):
        lines.append("• " + " · ".join(r for r in rooms if r))
    sizes = [f"{item['construido']} construídos" if item.get("construido") else None,
             f"terreno de {item['terreno']}" if item.get("terreno") else None]
    if any(sizes):
        lines.append("• " + " · ".join(s for s in sizes if s))
    if item.get("direccion"):
        lines.append(f"• Endereço: {item['direccion']}")
    elif location := _location(item):
        lines.append(f"• Localização: {location}")
    if item.get("comodidades"):
        lines.append("• Tem: " + ", ".join(amenity(a) for a in item["comodidades"]))
    if item.get("expensas"):
        lines.append(f"• Condomínio: {item['expensas']}")
    for key, label in (("amoblado", "Mobiliado"), ("mascotas", "Aceita animais")):
        if item.get(key) is not None:
            lines.append(f"• {label}: {'sim' if item[key] else 'não'}")
    return lines + project_lines(item)


def question_fallback(item: dict) -> str:
    return QUESTION_FALLBACK.format(title=item["titulo"], code=item["codigo"], lines="\n".join(fact_bullets(item)))


def slots_list(slots: list[str]) -> str:
    return "\n".join(f"{number}. {slot}" for number, slot in enumerate(slots, start=1))


def documents_said(kinds: list[str], project: str | None) -> str:
    of = f" do {project}" if project else ""
    if "brochure_con_precios" in kinds or {"brochure", "lista_precios"} <= set(kinds):
        return f"o material{of}, com a tabela de preços" if "brochure_con_precios" in kinds else (
            f"o material{of} e {'as tabelas' if kinds.count('lista_precios') > 1 else 'a tabela'} de preços")
    if "brochure" in kinds:
        return f"o material{of}"
    if "lista_precios" in kinds:
        return f"a tabela de preços{of}"
    return "seu PDF"


def seller_summary(info: dict) -> str:
    parts = []
    if info.get("tipo"):
        parts.append(TYPE_SINGULAR.get(info["tipo"], info["tipo"]))
    if info.get("operacion"):
        parts.append("para vender" if info["operacion"] == "venta" else "para alugar")
    zone = ", ".join(p for p in (info.get("barrio"), info.get("ciudad")) if p)
    if zone:
        parts.append(f"em {zone}")
    if info.get("dormitorios"):
        parts.append(_rooms(info["dormitorios"]))
    if info.get("m2"):
        parts.append(f"{_amount(int(info['m2']))} m²")
    if info.get("precio"):
        parts.append(f"preço pretendido {MONEY_SIGN.get(info.get('moneda'), 'USD')} {_amount(info['precio'])}")
    return ", ".join(parts) or "seu imóvel"


# ---------- Overview: where the listings are, which types, which prices ----------

def _money(price: int, currency: str) -> str:
    return f"{'Gs.' if currency == 'PYG' else 'USD'} {_amount(price)}"


def _per_operation(rows: list[InventoryRow]) -> list[tuple[str, str, int, int, int]]:
    totals: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        entry = totals.setdefault((row.operation, row.currency), [0, row.min_price, row.max_price])
        entry[0] += row.count
        entry[1], entry[2] = min(entry[1], row.min_price), max(entry[2], row.max_price)
    ordered = sorted(totals.items(), key=lambda item: (-item[1][0], list(OPERATION).index(item[0][0]), item[0][1]))
    return [(operation, currency, count, low, high) for (operation, currency), (count, low, high) in ordered]


def _price_from(operation: str, currency: str, low: int, high: int) -> str:
    text = _money(low, currency) if low == high else f"a partir de {_money(low, currency)}"
    return text if operation in ("venta", "en_pozo") else f"{text} / mês"


def _group_line(label: str, count: int, rows: list[InventoryRow], one_operation: bool) -> str:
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
    what = f"({search})" if search else "publicadas"
    one_operation = len({row.operation for group in result.groups for row in group.rows}) == 1
    groups = result.groups[:MAX_OVERVIEW_LINES]
    rest = len(result.groups) - len(groups)
    if result.by == "precio":
        lines = []
        for operation, currency, count, low, high in _per_operation([row for g in result.groups for row in g.rows]):
            span = _money(low, currency) if low == high else f"de {_money(low, currency)} a {_money(high, currency)}"
            lines.append(f"• {OPERATION[operation].capitalize()}: {options(count)}, {span}"
                         + ("" if operation in ("venta", "en_pozo") else " por mês"))
        return (f"Estes são os preços do que tenho {what}:\n" + "\n".join(lines)
                + "\nQual é o seu orçamento? Assim te mostro as opções que servem.")
    if result.by == "tipo":
        lines = ["• " + _group_line(TYPE_PLURAL.get(group.key, group.key).capitalize(), group.count, group.rows,
                                    one_operation) for group in groups]
        intro = f"Tenho {options(result.total)} {what}:" if search else f"Tenho {options(result.total)} publicadas:"
        return intro + "\n" + "\n".join(lines) + "\nQue tipo de imóvel te interessa?"
    lines = [f"{number}. " + _group_line(zone_label(group), group.count, group.rows, one_operation)
             for number, group in enumerate(groups, start=1)]
    if rest:
        lines.append(f"…e mais {rest} {'regiões' if rest > 1 else 'região'}.")
    if len(result.groups) == 1:
        group = result.groups[0]
        per = _per_operation(group.rows)
        if len({operation for operation, *_ in per}) == 1:
            prices = "; ".join(_price_from(op, cur, low, high) for op, cur, _, low, high in per)
        else:
            prices = "; ".join(f"{cnt} {OPERATION[op]} ({_price_from(op, cur, low, high)})" for op, cur, cnt, low, high in per)
        return f"Tenho {options(result.total)} {what}, em {zone_label(group)}: {prices}. Quer que eu te mostre?"
    intro = f"Tenho {options(result.total)} {what}, nestas regiões:"
    return intro + "\n" + "\n".join(lines) + "\nDe qual região te mostro as opções? Responda com o número ou o nome."


def zones_list(labels: list[str]) -> str:
    return "\n".join(f"{number}. {label}" for number, label in enumerate(labels, start=1))


# ---------- results as messages: each option its own message, its photos with its card (dialogue/cards.py) ----------

def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " e " + words[-1]


def building_rooms(item: dict) -> str | None:
    rooms = item.get("dormitorios", [])
    parts = ["studios"] if 0 in rooms else []
    if numbers := [str(n) for n in rooms if n]:
        parts.append(_and(numbers) + (" quarto" if numbers == ["1"] else " quartos"))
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
    return f"✨ {shown[:1].upper()}{shown[1:]}" + (" e mais" if len(amenities) > SHOWN_AMENITIES else "")


def _place_line(item: dict) -> str | None:
    place = item.get("direccion") or _location(item)
    parts = [part for part in (place, *item.get("distancias", [])) if part]
    return "📍 " + " · ".join(parts) if parts else None


def building_lines(item: dict, number: int | None = None, opened: bool = False) -> str:
    name = f"**{item['edificio']}**"
    head = f"{number}. {name}" if number else name
    if opened and item.get("desarrolladora"):
        head += f", da {item['desarrolladora']}"
    lines = [head, _price_line(item)]
    if rooms := building_rooms(item):
        lines.append(f"🏠 {rooms}" + (f" · **{item['superficies']}**" if item.get("superficies") else ""))
    lines += [_place_line(item)]
    if opened and item.get("obra"):
        lines.append(f"🏗️ Obra: {item['obra']}")
    if opened and item.get("plan_de_pago"):
        lines.append("💳 Com plano de pagamento em parcelas")
    if item.get("unidades_disponibles"):
        left = item["unidades_disponibles"]
        lines.append(f"🔑 {'Resta' if left == 1 else 'Restam'} **{_count(left, 'unidade', 'unidades')}**")
    lines.append(_amenities_line(item))
    return "\n".join(line for line in lines if line)


def listing_option(number: int, item: dict) -> str:
    place = _place_line(item)
    lines = [f"{number}. **{item['titulo']}** ({item['codigo']})", _price_line(item), _size_line(item), place,
             _units_left(item), _amenities_line(item)]
    return "\n".join(line for line in lines if line)


def typology_card(number: int, item: dict, building_name: str) -> str:
    title = item["titulo"].replace(f" en {building_name}", "")
    price = item["precio"][:1].upper() + item["precio"][1:]
    lines = [f"{number}. **{title}** ({item['codigo']})", f"💰 **{price}**", _size_line(item), _units_left(item)]
    return "\n".join(line for line in lines if line)


def results_intro(total: int, shown: int, search: str, start: int = 1, sort: str | None = None,
                  buildings: bool = False) -> str:
    one, many = ("prédio", "prédios") if buildings else ("opção", "opções")
    order = f", {SORTED[sort]}" if sort in SORTED and total > 1 and not buildings else ""
    if start > 1:
        return "Estes são mais prédios:" if buildings else "Estas são mais opções:"
    if total == 1:
        return f"Encontrei 1 {one} ({search}):"
    if total <= shown:
        return f"Encontrei {total} {many} ({search}){order}:"
    first = "os primeiros" if buildings else "as primeiras"
    return f"Encontrei {total} {many} ({search}). Te mostro {first} {shown}{order}:"


def results_closing(left: int, total: int, buildings: bool, offer_zones: bool = False) -> str:
    text = ("Qual te interessa? Me diga o número e te mostro o que ele tem, com fotos e a localização." if buildings
            else "Quer ver fotos ou mais informações de alguma, ou agendamos uma visita? Me diga o número.")
    if offer_zones:
        return text + f" Se quiser ver outras, diga «ver mais», ou te digo em quais regiões estão as {total}."
    if left:
        text += f" Tem mais {left}: quer ver mais?"
    return text


BUILDING_INTRO = "Te mostro **{name}**:"
OTHER_RESULTS = "Essas são todas as opções de **{name}**. Estas são outras da sua busca:"


def building_closing(left: int) -> str:
    text = "Quer fotos ou mais informações de alguma, ou agendamos uma visita? Me diga o número."
    if left == 1:
        return text + " Tem mais 1 opção: quer ver?"
    return text + (f" Tem mais {left} opções: quer ver?" if left else "")


SET_NAMES = {"fachada": "a fachada", "piscina": "a piscina", "quincho": "a área de churrasqueira",
             "amenities": "as áreas comuns", "vista": "a vista", "balcón": "a sacada", "patio": "o pátio",
             "jardín": "o jardim", "living": "a sala", "comedor": "a sala de jantar", "cocina": "a cozinha",
             "dormitorio": "os quartos", "baño": "os banheiros", "plano": "as plantas", "otro": "o resto"}
BUILDING_PHOTOS = "Aqui estão as fotos de **{name}**."
PHOTOS_OF = "Aqui estão as fotos {of_what} de **{name}**."
NO_PHOTOS_OF = ("Ainda não tenho fotos {of_what} de **{name}**, embora a ficha diga que tem. Quer que eu peça para "
                "{advisor} te enviar?")
NOT_IN_LISTING = "Na ficha de **{name}** não consta {what}, então não tenho fotos. Quer que eu pergunte para {advisor}?"
NO_PHOTOS_OF_ROOM = "Ainda não tenho fotos {of_what} de **{name}**. Quer que eu peça para {advisor} te enviar?"


def set_names(sets: list[str]) -> str:
    return _and([SET_NAMES[key] for key in sets])


def of_sets(sets: list[str]) -> str:
    """ "da piscina", "dos quartos" """
    return "d" + set_names(sets)


MORE_OF_BUILDING = "Estas são mais opções de **{name}**:"
OTHERS_LEFT = " Sua busca tem mais {count} opções: quer ver?"
OTHER_LEFT = " Sua busca tem mais 1 opção: quer ver?"
DISCARDED_BUILDING = "Pronto, não te ofereço mais **{name}**."
ALTERNATIVES_INTRO = "Não encontrei {search}, mas nessa região tenho:"
ONLY_EN_POZO = "Com entrega imediata não tenho {search}: o que tenho está na planta (ainda em obra)."
ALTERNATIVES_CLOSING = "Alguma te interessa, ou mudamos algum critério?"
PHOTO_SIMILAR_INTRO = "Esse imóvel não está publicado por nós, mas tenho estes parecidos:"
PHOTO_SIMILAR_CLOSING = "Quer ver fotos ou mais informações de algum? Me diga o número."


def and_list(parts: list[str]) -> str:
    """ "a, b e c"; "a e b, e c" when a part has its own "e". """
    last = ", e " if any(" e " in part for part in parts) else " e "
    return ", ".join(parts[:-1]) + last + parts[-1] if len(parts) > 1 else (parts[0] if parts else "")
