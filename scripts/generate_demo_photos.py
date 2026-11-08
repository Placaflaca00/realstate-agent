"""Draws illustration "photos" for the demo listings into src/app/web/photos (2 per listing).

They replace the browser-drawn placeholders, so the website, the bot and photo matching use the same files.
Swap them for real photos with the same names (DEMO-001.jpg, DEMO-001-2.jpg) whenever you have them."""
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from seed_demo import LISTINGS

OUT = Path(__file__).resolve().parents[1] / "src" / "app" / "web" / "photos"
W, H = 1200, 900


def shade(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    return tuple(max(0, min(255, int(c * factor))) for c in rgb)


def sky(draw: ImageDraw.ImageDraw, rng: random.Random, horizon: int) -> None:
    top = (rng.randint(60, 140), rng.randint(120, 190), rng.randint(200, 255))
    bottom = (rng.randint(190, 240), rng.randint(210, 240), rng.randint(225, 255))
    for y in range(horizon):
        t = y / max(horizon, 1)
        draw.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom, strict=True)))
    if rng.random() < 0.8:
        x, y, r = rng.randint(80, W - 80), rng.randint(60, horizon // 2), rng.randint(35, 70)
        draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, rng.randint(200, 240), rng.randint(90, 160)))
    for _ in range(rng.randint(1, 4)):
        x, y = rng.randint(0, W), rng.randint(30, horizon - 60)
        for dx in (0, 50, 100):
            draw.ellipse([x + dx, y, x + dx + 120, y + 55], fill=(250, 250, 252))


def tree(draw: ImageDraw.ImageDraw, rng: random.Random, x: int, base: int, size: int) -> None:
    draw.rectangle([x - size // 10, base - size, x + size // 10, base], fill=(110, 80, 50))
    green = (rng.randint(30, 70), rng.randint(100, 150), rng.randint(40, 80))
    draw.ellipse([x - size // 2, base - size * 2, x + size // 2, base - size // 2], fill=green)


def ground(draw, rng, horizon, color) -> None:
    draw.rectangle([0, horizon, W, H], fill=color)
    # Scattered stones and flowers: unique detail per image, like the texture real photos naturally have.
    for _ in range(rng.randint(120, 200)):
        x, y, r = rng.randint(0, W), rng.randint(horizon + 5, H - 50), rng.randint(3, 11)
        fill = (rng.randint(60, 255), rng.randint(60, 255), rng.randint(60, 255))
        if rng.random() < 0.5:
            draw.ellipse([x - r, y - r, x + r, y + r], fill=fill)
        else:
            draw.polygon([(x, y - r), (x + r, y + r), (x - r, y + r)], fill=fill)
    for _ in range(rng.randint(3, 7)):
        tree(draw, rng, rng.randint(0, W), rng.randint(horizon + 10, horizon + 120), rng.randint(60, 140))


def house(draw, rng, horizon, floors: int, wide: bool) -> None:
    width = rng.randint(520, 700) if wide else rng.randint(360, 480)
    x0 = rng.randint(80, W - width - 80)
    floor_h = rng.randint(150, 190)
    y1 = horizon + rng.randint(140, 220)
    y0 = y1 - floor_h * floors
    wall = rng.choice([(250, 244, 230), (238, 226, 205), (225, 232, 238), (240, 220, 200)])
    draw.rectangle([x0, y0, x0 + width, y1], fill=wall, outline=shade(wall, 0.7), width=3)
    roof = rng.choice([(170, 70, 50), (120, 60, 45), (90, 90, 95), (150, 95, 60)])
    draw.polygon([(x0 - 40, y0), (x0 + width // 2, y0 - rng.randint(110, 170)), (x0 + width + 40, y0)], fill=roof)
    for floor in range(floors):
        for i in range(rng.randint(2, 4)):
            wx = x0 + 40 + i * (width - 80) // 4
            wy = y1 - floor_h * (floor + 1) + 40
            draw.rectangle([wx, wy, wx + 60, wy + 55], fill=(110, 150, 190), outline=(80, 80, 80), width=2)
    door_x = x0 + width // 2 - 30
    draw.rectangle([door_x, y1 - 110, door_x + 60, y1], fill=(110, 75, 45))


def apartment(draw, rng, horizon) -> None:
    for _ in range(rng.randint(2, 3)):
        width, height = rng.randint(220, 340), rng.randint(450, 700)
        x0 = rng.randint(40, W - width - 40)
        color = (rng.randint(170, 240), rng.randint(170, 240), rng.randint(170, 240))
        draw.rectangle([x0, horizon + 150 - height, x0 + width, horizon + 150], fill=color, outline=shade(color, 0.7), width=3)
        # Window size, spacing and shape differ per building so two apartment listings never share the same grid.
        step, size = rng.randint(55, 95), rng.randint(25, 45)
        for row in range(height // step):
            for col in range(width // step):
                wx, wy = x0 + 15 + col * step + rng.randint(-4, 4), horizon + 150 - height + 20 + row * step
                window = (rng.randint(60, 160), rng.randint(100, 190), rng.randint(140, 220))
                if rng.random() < 0.5:
                    draw.rectangle([wx, wy, wx + size, wy + int(size * rng.uniform(0.8, 1.5))], fill=window)
                else:
                    draw.ellipse([wx, wy, wx + size, wy + size], fill=window)


def land(draw, rng, horizon) -> None:
    for i in range(rng.randint(5, 9)):
        y = horizon + 40 + i * rng.randint(45, 70)
        draw.line([(0, y + rng.randint(-30, 30)), (W, y + rng.randint(-60, 60))], fill=(255, 255, 255), width=3)
    if rng.random() < 0.7:
        draw.rectangle([0, horizon + 60, rng.randint(100, 900), horizon + 66], fill=(200, 190, 170))
    for _ in range(rng.randint(4, 9)):
        x = rng.randint(0, W)
        draw.line([(x, horizon + 30), (x, horizon + 110)], fill=(120, 90, 60), width=6)


def pool(draw, rng) -> None:
    x0, y0 = rng.randint(100, 600), rng.randint(600, 700)
    draw.rounded_rectangle([x0, y0, x0 + rng.randint(300, 480), y0 + rng.randint(120, 170)], radius=25,
                           fill=(70, 170, 210), outline=(240, 240, 240), width=10)


def lake(draw, rng, horizon) -> None:
    draw.rectangle([0, horizon, W, horizon + rng.randint(90, 160)], fill=(70, 120, 160))
    for _ in range(12):
        x, y = rng.randint(0, W), rng.randint(horizon + 10, horizon + 80)
        draw.line([(x, y), (x + 40, y)], fill=(200, 220, 235), width=2)


def draw_listing(listing: dict, view: int) -> Image.Image:
    rng = random.Random(f"{listing['reference_code']}-{view}")
    image = Image.new("RGB", (W, H))
    draw = ImageDraw.Draw(image)
    horizon = rng.randint(330, 450)
    kind = listing["property_type"]
    sky(draw, rng, horizon)
    green = (rng.randint(90, 150), rng.randint(150, 200), rng.randint(70, 110))
    ground(draw, rng, horizon, green if kind != "terreno" else (rng.randint(170, 210), rng.randint(160, 190), rng.randint(110, 140)))
    if "lago" in (listing.get("location_reference") or "").lower() and view == 2:
        lake(draw, rng, horizon)
    if kind == "terreno":
        land(draw, rng, horizon)
    elif kind == "departamento":
        apartment(draw, rng, horizon)
    else:
        house(draw, rng, horizon, floors=2 if kind in {"duplex", "casa"} and rng.random() < 0.5 else 1,
              wide=kind in {"quinta", "casa"})
        if "piscina" in listing.get("amenities", []) and view == 2:
            pool(draw, rng)
    draw.rectangle([0, H - 44, W, H], fill=(20, 26, 36))
    draw.text((18, H - 34), f"Ilustración de demostración · {listing['reference_code']} · {listing['city']}",
              fill=(235, 235, 235), font=ImageFont.load_default(size=22))
    return image


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    for listing in LISTINGS:
        for view in (1, 2):
            name = f"{listing['reference_code']}.jpg" if view == 1 else f"{listing['reference_code']}-2.jpg"
            draw_listing(listing, view).save(OUT / name, quality=88)
    print(f"{len(LISTINGS) * 2} demo photos written to {OUT}")


if __name__ == "__main__":
    main()
