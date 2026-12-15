"""Results as messages. Each result of a search goes as its own message: its main photos (services/photo_sets.py) with
its card under them; the question comes after all of them. A result is a building (a project, with its typologies that
match the search) or a listing of no building. A building the client opens goes the same way: its photos and card, its
map pin, then one message per typology. The code decides what each message says and shows; each channel shows it its
own way: Telegram the photos as an album, WhatsApp only the first one (channels/whatsapp.py)."""
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from ..ai.schemas import SearchFilters
from ..models import Property
from ..services.photo_sets import asked_sets, main_photos, section_photos, showing
from ..services.units import project_of
from .facts import Pin, building, card, pin
from .texts import texts as r


@dataclass(frozen=True)
class Card:
    """One message: up to 3 photos (URLs, the main one first) with `text` under them, or `text` alone."""

    text: str
    photos: tuple[str, ...] = ()


@dataclass
class Option:
    """One result: a building with its typologies that match (cheapest or closest first), or a listing of no building."""

    props: list[Property]

    @property
    def project(self):
        return project_of(self.props[0]) if self.props[0].project_id else None

    @property
    def code(self) -> str:  # what stands for it in DialogueState.listed
        return self.props[0].reference_code

    @property
    def name(self) -> str:
        return self.project.name if self.project else self.props[0].title


def group(found: list[Property]) -> list[Option]:
    """The results, a building once, where its first typology was found."""
    options: dict = {}
    for prop in found:
        options.setdefault(prop.project_id or prop.id, Option([])).props.append(prop)
    return list(options.values())


def wanted_sets(filters: SearchFilters | None) -> list[str]:
    """The photo sets of what the client looks for: "con piscina" shows the pool (with the building first)."""
    return asked_sets(" ".join(filters.must_have)) if filters and filters.must_have else []


def urls(photos) -> tuple[str, ...]:
    return tuple(m.url for m in photos)


async def result_cards(session: AsyncSession, options: list[Option], start: int, distances: dict[str, list[str]],
                       filters: SearchFilters | None) -> list[Card]:
    """A message per result, numbered from `start`."""
    wanted = wanted_sets(filters)
    amenities = filters.must_have if filters else []
    buildings = await section_photos(session, project_ids=[o.project.id for o in options if o.project])
    own = await section_photos(session, property_ids=[o.props[0].id for o in options])
    cards = []
    for number, option in enumerate(options, start=start):
        if option.project:
            item = building(option.props, distances.get(option.code), amenities)
            text, photos, of_building = r.building_lines(item, number), buildings.get(option.project.id), True
        else:
            text, photos, of_building = r.listing_option(number, card(option.props[0], distances.get(option.code))), None, False
        photos = photos or own.get(option.props[0].id, [])  # a building whose photos are all its typologies'
        cards.append(Card(text, urls(showing(main_photos(photos, of_building), photos, wanted))))
    return cards


async def building_cards(session: AsyncSession, props: list[Property], page: list[Property],
                         filters: SearchFilters | None) -> list[Card | Pin]:
    """A building the client opened: its photos and card, its map pin, then its first typologies (`page`)."""
    project = project_of(props[0])
    photos = (await section_photos(session, project_ids=[project.id])).get(project.id, [])
    item = building(props, wanted=filters.must_have if filters else [])
    cards: list[Card | Pin] = [Card(r.building_lines(item, opened=True),
                                    urls(showing(main_photos(photos, True), photos, wanted_sets(filters))))]
    if where := pin(props, project.name):
        cards.append(where)
    return cards + await typology_cards(session, page, 1, project.name)


async def typology_cards(session: AsyncSession, page: list[Property], start: int, building_name: str) -> list[Card]:
    own = await section_photos(session, property_ids=[p.id for p in page])
    return [Card(r.typology_card(number, card(prop), building_name), urls(main_photos(own.get(prop.id, []), False)))
            for number, prop in enumerate(page, start=start)]


def headlines(cards: list) -> str:
    """What the cards were, one line each ("1. **Aires Los Lapachos**"): the chat history the AI rereads."""
    return "\n".join(c.text.split("\n", 1)[0] for c in cards if isinstance(c, Card))
