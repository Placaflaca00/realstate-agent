"""Readers for the developers' price lists (PDF): every unit with its floor, typology, areas, price, status and, when
the list has it, its payment plan. scripts/import_project.py loads what they return; run one alone to look at it:

    uv run --extra import python scripts/price_lists.py lapachos "OficialData/Aires los Lapachos/...EARLY INVESTOR....pdf"

Each reader returns a list of units:
    {"code", "floor", "typology", "area_m2", "terrace_m2", "total_m2", "orientation", "price", "currency", "status",
     "payment": [{"concepto", "monto", "cantidad"}], "details": {}}
`typology` is the list's own word; the project spec maps it to a listing. A list is read as it is printed: when a new
list comes, the same reader reads it (a different layout needs its reader changed, and the check at the end says so)."""
import json
import re
import sys
from pathlib import Path

STATUS_WORDS = {"disponible": "disponible", "disponível": "disponible", "reservado": "reservada",
                "reservada": "reservada", "vendido": "vendida", "vendida": "vendida"}


def text_lines(pdf: Path) -> list[str]:
    import pymupdf  # only to read PDFs (uv run --extra import): the importer's tests feed units directly

    with pymupdf.open(pdf) as doc:
        return [line.strip() for page in doc for line in page.get_text().splitlines()]


def number(text: str) -> float:
    """'1.411,73' -> 1411.73, '85.100' -> 85100."""
    return float(text.replace(".", "").replace(",", "."))


def unit(code: str, floor: int | None, typology: str, area: float | None, price: float | None, status: str, *,
         terrace: float | None = None, total: float | None = None, orientation: str | None = None,
         payment: list | None = None, details: dict | None = None) -> dict:
    return {"code": code.upper(), "floor": floor, "typology": typology, "area_m2": area, "terrace_m2": terrace,
            "total_m2": total, "orientation": orientation, "price": round(price) if price else None, "currency": "USD",
            "status": status, "payment": payment or [], "details": details or {}}


# ---------- Aires Los Lapachos (RealPy): one table per page, sold rows covered in grey ----------

LAPACHOS_SIDES = {"Contrafrente": "Contrafrente", "Pando": "Frente a la calle Cadete Pando",
                  "Lapachos": "Frente a la Avda. Los Lapachos"}
LAPACHOS_TYPES = (("2 Dormitorios", "2 Dormitorios"), ("1 Dormitorio", "1 Dormitorio"), ("Jr", "Monoambiente Jr"))
LAPACHOS_INSTALMENTS = 46  # the header says "46 cuotas"; checked against the list below
SOLD_GREY = 0.8  # rows covered in grey are darker than this (sold: their prices are still in the text, hidden)


def background(pixels, y: float, x0: float = 500, x1: float = 542) -> float:
    """How light a row is in the Total column (page points, rendered at 100 dpi), leaving out the text's pixels."""
    scale = 100 / 72
    values = []
    for x in range(int(x0 * scale), int(x1 * scale)):
        r, g, b = pixels.pixel(x, int(y * scale))[:3]
        if r + g + b > 300:
            values.append((r + g + b) / 3 / 255)
    return sum(values) / len(values) if values else 0


def lapachos(pdf: Path) -> list[dict]:
    """Columns: unit, side, typology, m², down payment 15%, three 5% reinforcements, possession, 46 instalments, total.
    Whether a unit is for sale is what a person sees: the row's background on the rendered page."""
    import pymupdf

    units = []
    with pymupdf.open(pdf) as doc:
        if not any(f"{LAPACHOS_INSTALMENTS} cuotas" in page.get_text() for page in doc):
            raise ValueError(f"La lista de Lapachos ya no dice «{LAPACHOS_INSTALMENTS} cuotas»: revisá el lector")
        for page in doc:
            words = page.get_text("words")
            pixels = page.get_pixmap(dpi=100)
            floors = sorted((w[1], int(re.match(r"\d+", w[4]).group())) for w in words
                            if re.fullmatch(r"\d+(to|mo|vo|no)", w[4]))
            letters = [(w[1], w[3], w[4]) for w in words if re.fullmatch(r"[A-K]", w[4]) and w[0] < 75]
            for top, bottom, letter in letters:
                middle = (top + bottom) / 2
                floor = max((number for y, number in floors if y < top), default=None)
                row = sorted((w[0], w[4]) for w in words if abs((w[1] + w[3]) / 2 - middle) < 3.2)
                line = " ".join(text for _, text in row)
                area = next((number(text) for x, text in row if re.fullmatch(r"\d+(,\d)?", text) and 190 < x < 235), None)
                amounts = [int(text.replace(".", "")) for x, text in row
                           if re.fullmatch(r"\d{1,3}(\.\d{3})+|\d{3,}", text) and x > 235]
                typology = next((name for key, name in LAPACHOS_TYPES if key in line), "Monoambiente")
                side = next((name for key, name in LAPACHOS_SIDES.items() if key in line), None)
                for_sale = background(pixels, middle) > SOLD_GREY
                payment = []
                if len(amounts) == 7:
                    down, first, second, third, possession, instalment, total = amounts
                    refuerzos = ([{"concepto": "refuerzos", "monto": first, "cantidad": 3}] if first == second == third
                                 else [{"concepto": f"{n} refuerzo", "monto": amount, "cantidad": 1}
                                       for n, amount in zip(("1.er", "2.º", "3.er"), (first, second, third), strict=True)])
                    payment = [{"concepto": "entrega", "monto": down, "cantidad": 1}, *refuerzos,
                               {"concepto": "posesión", "monto": possession, "cantidad": 1},
                               {"concepto": "cuotas", "monto": instalment, "cantidad": LAPACHOS_INSTALMENTS}]
                elif for_sale:
                    raise ValueError(f"Lapachos {floor}{letter}: la fila no tiene los 7 montos ({line})")
                else:
                    total = amounts[-1] if amounts else None
                # A sold unit's price is hidden in the list: it is not kept.
                units.append(unit(f"{floor}{letter}", floor, typology, area, total if for_sale else None,
                                  "disponible" if for_sale else "vendida", orientation=side,
                                  payment=payment if for_sale else []))
    return units


# ---------- 47th Tower (Zaramo): one row per unit, floors 8 to 41 ----------

AREA = re.compile(r"\d+,\d{2}")


def tower47(pdf: Path) -> list[dict]:
    """Columns: unit, apartment m², parking m², private total, common m², total m², price (blank when sold), status.
    The typology is the unit's position on the floor (01 … 08): the brochure groups them in pairs with the same plan."""
    tokens = text_lines(pdf)
    units, i = [], 0
    while i < len(tokens):
        if re.fullmatch(r"\d{3,4}", tokens[i]) and i + 1 < len(tokens) and AREA.fullmatch(tokens[i + 1]):
            code, j, areas, price = tokens[i], i + 1, [], None
            while j < len(tokens) and tokens[j].lower() not in STATUS_WORDS:
                if AREA.fullmatch(tokens[j]):
                    areas.append(number(tokens[j]))
                elif tokens[j].startswith("$"):
                    price = number(tokens[j][1:].strip())
                j += 1
            if len(areas) == 4:  # the total is blank on one row: private total + common
                areas.append(round(areas[2] + areas[3], 2))
            if len(areas) != 5:
                raise ValueError(f"47th Tower {code}: esperaba 5 superficies y hay {areas}")
            apartment, parking, private, common, total = areas
            status = STATUS_WORDS[tokens[j].lower()]
            units.append(unit(code, int(code[:-2]), TOWER47_TYPES[code[-2:]], apartment, price, status, total=total,
                              details={"cochera m²": parking, "m² privativos con cochera": private,
                                       "m² de áreas comunes": common}))
            i = j + 1
        else:
            i += 1
    return units


TOWER47_TYPES = {"01": "Tipo 01 y 02", "02": "Tipo 01 y 02", "03": "Tipo 03 y 08", "08": "Tipo 03 y 08",
                 "04": "Tipo 04 y 07", "07": "Tipo 04 y 07", "05": "Tipo 05 y 06", "06": "Tipo 05 y 06"}


# ---------- Boquerón Plaza (Cresia): one list for apartments, one for offices; only units for sale ----------

BOQUERON_STREET_FIX = ("calle 12 de Julio", "calle 12 de Junio")  # the list's typo: the street is 12 de Junio (brochure, map)


def boqueron(pdf: Path) -> list[dict]:
    """Rows: floor, unit, typology, position, covered m², [terrace m²], total m², "USD 85.100", status. The offices
    list has no terrace column."""
    lines = [line for line in text_lines(pdf) if line]
    units, i = [], 0
    while i < len(lines) - 4:
        if re.fullmatch(r"\d{1,2}", lines[i]) and re.fullmatch(r"(OF-)?\d{3,4}", lines[i + 1]):
            floor, code, typology, position = int(lines[i]), lines[i + 1], lines[i + 2], lines[i + 3]
            j, areas = i + 4, []
            while j < len(lines) and AREA.fullmatch(lines[j]):
                areas.append(number(lines[j]))
                j += 1
            if not lines[j].startswith("USD") or len(areas) not in (2, 3):
                raise ValueError(f"Boquerón {code}: no reconozco la fila ({lines[i:j + 2]})")
            price, status = number(lines[j].removeprefix("USD").strip()), STATUS_WORDS[lines[j + 1].lower()]
            covered, terrace, total = (areas[0], None, areas[1]) if len(areas) == 2 else areas
            units.append(unit(code, floor, typology, covered, price, status, terrace=terrace, total=total,
                              orientation=position.replace(*BOQUERON_STREET_FIX)))
            i = j + 2
        else:
            i += 1
    return units


# ---------- Módena (GEXA): an Excel inventory, one row per unit; parking and storage are sold apart ----------

MODENA_STATUS = {"libre": "disponible", "reservado": "reservada", "vendido": "vendida"}
MODENA_TYPES = ("Monoambiente", "1 Dormitorio", "2 Dormitorios")
MODENA_HEADER = ("Unidad", "Tipología", "Piso", "m2 propios", "Estado", "Precio de lista", "Entrega 25%", "Cuotas (36)")
MODENA_INSTALMENTS = 36


def modena(xlsx: Path) -> list[dict]:
    """Columns: unit, typology, floor, m² propios, status, list price, down payment 25%, 36 instalments. Only the
    apartments: the parking spaces and storage rooms below them are the spec's extras. A sold or reserved unit has no
    price in the list."""
    import openpyxl

    rows = openpyxl.load_workbook(xlsx, data_only=True, read_only=True).worksheets[0].iter_rows(values_only=True)
    header = next((row for row in rows if row and row[0] == "Unidad"), None)
    if header is None or tuple(str(v).strip() for v in header[:8]) != MODENA_HEADER:
        raise ValueError(f"El inventario de Módena cambió de columnas ({header and header[:8]}): revisá el lector")
    units = []
    for code, typology, floor, area, status, price, down, instalment, *_ in rows:
        if typology not in MODENA_TYPES:
            continue
        status = MODENA_STATUS[str(status).strip().lower()]
        for_sale = status == "disponible"
        if for_sale and not (price and down and instalment):
            raise ValueError(f"Módena {code}: está libre y no tiene precio o plan en la lista")
        payment = ([{"concepto": "entrega", "monto": round(down), "cantidad": 1},
                    {"concepto": "cuotas", "monto": round(instalment), "cantidad": MODENA_INSTALMENTS}]
                   if for_sale else [])
        units.append(unit(str(code), int(floor), typology, float(area), price if for_sale else None, status,
                          payment=payment))
    return units


# ---------- Verona (AZUR Estate): one table per floor, sold and reserved rows covered by the word ----------

VERONA_HEADER = ("TIPOLOGIA", "Unidad", "Precio", "cochera", "COCHERA")
VERONA_FLOOR_ROWS = 8  # eight apartments per floor, 01 to 08


def verona(pdf: Path) -> list[dict]:
    """Columns: typology (A-D), unit, own m², total m², price, price per m², price with parking, parking price, parking
    space. A sold or reserved row has the word instead of the numbers. The list's own arithmetic is checked: own m² by
    its price per m² is the price, and the price with parking adds the parking space (two units have none left)."""
    import pymupdf

    units = []
    with pymupdf.open(pdf) as doc:
        for page in doc:
            words = page.get_text("words")
            if not set(VERONA_HEADER) <= {w[4] for w in words}:
                raise ValueError("La planilla de Verona cambió de columnas: revisá el lector")
            for code in (w for w in words if re.fullmatch(r"\d{3,4}", w[4]) and 190 < w[0] < 215):
                row = [w[4] for w in sorted(words) if abs((w[1] + w[3]) / 2 - (code[1] + code[3]) / 2) < 4 and w[0] > 160]
                typology = next((text for text in row if text in "ABCD"), None)
                status = next((STATUS_WORDS[text.lower()] for text in row if text.lower() in STATUS_WORDS), "disponible")
                space = next((text for text in row if re.fullmatch(r"(N\d|PB|SS)-\d+", text)), None)
                amounts = [number(text) for text in row if re.fullmatch(r"[\d.]+,\d{2}", text)]
                area = total = price = None
                if status == "disponible":
                    if len(amounts) not in (5, 6):
                        raise ValueError(f"Verona {code[4]}: está libre y no reconozco la fila ({row})")
                    area, total, price, per_m2, with_parking, *parking = amounts
                    if abs(area * per_m2 - price) > 1 or abs(price + sum(parking) - with_parking) > 1:
                        raise ValueError(f"Verona {code[4]}: los montos de la fila no cierran ({row})")
                    price = int(price + 0.5)  # "86.586,50" is 86.587, as their brochure rounds it
                elif amounts:
                    raise ValueError(f"Verona {code[4]}: figura {status} y trae montos ({row})")
                if typology is None:
                    raise ValueError(f"Verona {code[4]}: no tiene tipología ({row})")
                units.append(unit(code[4], int(code[4][:-2]), typology, area, price, status, total=total,
                                  details={"cochera asignada": space} if space else {}))
    for floor in {u["floor"] for u in units}:
        if sum(u["floor"] == floor for u in units) != VERONA_FLOOR_ROWS:
            raise ValueError(f"Verona, piso {floor}: esperaba {VERONA_FLOOR_ROWS} departamentos")
    return units


# ---------- Oliva Garden II and Oliva Business: one row per floor and size, without unit numbers ----------

OLIVA_PLANS = (24, 36, 48, 60)  # instalments to choose from, after a 20% down payment
OLIVA_UNITS = {28.0: 6, 35.36: 6, 54.81: 4, 57.84: 1, 61.25: 4, 86.06: 2, 87.39: 1, 90.88: 1, 95.88: 1}  # on each floor
OLIVA_FEWER_UNITS = {(4, 61.25): 2}
OLIVA_NOT_IN_THE_PLANS = {(4, 57.84), (4, 86.06)}  # priced in the list, but the floor plan of that level has none
OLIVA_SECTION = re.compile(r"MONOAMBIENTE|1 HABITACION|2 HABITACIONES|\d+,\d+ M2")


def oliva(pdf: Path) -> list[dict]:
    """Columns: level, m², price per m², total, 20%, down payment, 24, 36, 48 and 60 instalments ("47,264.0"). A sold
    row says VENDIDO instead (its text is there, in white); a row with no total is an office that level does not have.
    A row is every unit of that size on the level, and the list does not say how many are left: how many the floor plan
    draws goes in the unit's details. The list's arithmetic is checked row by row."""
    import pymupdf

    units, section = [], None
    with pymupdf.open(pdf) as doc:
        for page in doc:
            rows: dict[int, list] = {}
            for word in sorted(page.get_text("words"), key=lambda w: (w[1] + w[3]) / 2):
                middle = (word[1] + word[3]) / 2
                line = next((y for y in rows if abs(y - middle) < 3), middle)
                rows.setdefault(line, []).append(word)
            for line in rows.values():
                row = [word[4] for word in sorted(line)]
                if found := OLIVA_SECTION.match(" ".join(row)):
                    section = found[0]
                    continue
                if section is None or not re.fullmatch(r"\d{1,2}", row[0]) or len(row) < 3:
                    continue
                level, area, per_m2 = int(row[0]), float(row[1]), float(row[2].replace(",", ""))
                sold = "VENDIDO" in row
                if not sold and (len(row) < 10 or (level, area) in OLIVA_NOT_IN_THE_PLANS):
                    continue
                price, payment, details = None, [], {}
                if not sold:
                    total, down, *monthly = (float(v.replace(",", "")) for v in (row[3], *row[5:]))
                    if abs(area * per_m2 - total) > 1 or abs(total * 0.2 - down) > 1 or len(monthly) != len(OLIVA_PLANS):
                        raise ValueError(f"Oliva, nivel {level}, {area} m²: los montos de la fila no cierran ({row})")
                    price = int(total + 0.5)
                    plans = {n: int(amount + 0.5) for n, amount in zip(OLIVA_PLANS, monthly, strict=True)}
                    payment = [{"concepto": "entrega", "monto": int(down + 0.5), "cantidad": 1},
                               {"concepto": "cuotas", "monto": plans[36], "cantidad": 36}]
                    details = {f"{n} cuotas": amount for n, amount in plans.items() if n != 36}
                on_floor = OLIVA_FEWER_UNITS.get((level, area), OLIVA_UNITS[area])
                if on_floor > 1:
                    details["unidades por piso"] = on_floor
                size = f"{area:.2f}".rstrip("0").rstrip(".").replace(".", ",")
                units.append(unit(f"Piso {level} ({size} m²)", level, section, area, price,
                                  "vendida" if sold else "disponible", payment=payment, details=details))
    return units


READERS = {"lapachos": lapachos, "tower47": tower47, "boqueron": boqueron, "modena": modena, "verona": verona,
           "oliva": oliva}


if __name__ == "__main__":
    found = READERS[sys.argv[1]](Path(sys.argv[2]))
    json.dump(found, sys.stdout, ensure_ascii=False, indent=1)
    print(f"\n{len(found)} unidades, {sum(u['status'] == 'disponible' for u in found)} disponibles", file=sys.stderr)
