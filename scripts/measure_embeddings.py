"""Chooses the embedding model by measuring it on our own data (RECOMMENDER.md, phase 0): no public benchmark covers
real-estate tastes in Spanish and Portuguese.

Each taste in scripts/embedding_eval.json is searched among the listings of a database (the test data), and the
ranking is compared with the listings that truly match it, judged by hand. Two ways of comparing are measured:
"piezas" (each listing split into facts, description, amenities and photos; a listing scores its best piece, as the
recommender does) and "junto" (one vector of the whole listing text).

    # the test data in its own database, so the real one is not touched:
    createdb -h /tmp -U postgres -O realestate realestate_eval
    pg_restore -h /tmp -U postgres -d realestate_eval backups/2026-10-27-datos-de-prueba/realestate.dump
    DATABASE_URL=postgresql+asyncpg://realestate:realestate@localhost:5432/realestate_eval uv run alembic upgrade head
    PYTHONPATH=src uv run python scripts/measure_embeddings.py \\
        --database-url postgresql+asyncpg://realestate:realestate@localhost:5432/realestate_eval \\
        --describe-photos-from backups/2026-10-27-datos-de-prueba/photos \\
        --models hashing local:Qwen/Qwen3-Embedding-0.6B local:BAAI/bge-m3 voyage:voyage-4"""
import argparse
import asyncio
import json
import math
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.ai.embeddings import Embedder, HashingEmbedder, LocalEmbedder, VoyageEmbedder, cosine
from app.ai.vision import PhotoDescriber
from app.core.config import settings
from app.models import Property, PropertyMedia, Tenant
from app.services.listing_vectors import describe_photos, listing_chunks

EVAL_FILE = Path(__file__).with_name("embedding_eval.json")


def build(spec: str, dimensions: int) -> Embedder | None:
    provider, _, model = spec.partition(":")
    if provider == "hashing":
        return HashingEmbedder(dimensions)
    if provider == "local":
        return LocalEmbedder(model, dimensions)
    if provider == "voyage":
        if not settings.voyage_api_key:
            print(f"skipped {spec}: VOYAGE_API_KEY is empty")
            return None
        return VoyageEmbedder(settings.voyage_api_key, model or "voyage-4", dimensions, settings.voyage_base_url)
    raise SystemExit(f"unknown model {spec!r}: use hashing, local:<hugging face id> or voyage:<model>")


def metrics(ranking: list[str], relevant: set[str]) -> dict[str, float]:
    first = next((i for i, code in enumerate(ranking, start=1) if code in relevant), None)
    gains = sum(1 / math.log2(i + 1) for i, code in enumerate(ranking[:5], start=1) if code in relevant)
    ideal = sum(1 / math.log2(i + 1) for i in range(1, min(len(relevant), 5) + 1))
    return {"acierto@1": float(ranking[0] in relevant), "mrr": 1 / first if first else 0.0,
            "ndcg@5": gains / ideal, "recall@5": len(set(ranking[:5]) & relevant) / len(relevant)}


def mean(rows: list[dict[str, float]]) -> dict[str, float]:
    return {key: sum(row[key] for row in rows) / len(rows) for key in rows[0]}


async def load(url: str, photos_from: Path | None) -> dict[str, dict[str, str]]:
    engine = create_async_engine(url)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        if photos_from:
            describer = PhotoDescriber.from_settings()
            if describer is None:
                raise SystemExit("--describe-photos-from needs ANTHROPIC_API_KEY")
            for tenant_id in list(await session.scalars(select(Tenant.id))):
                while done := await describe_photos(session, describer, tenant_id, limit=20, photos_dir=photos_from):
                    print(f"described {done} photos")
        props = list(await session.scalars(select(Property).order_by(Property.reference_code)))
        photos: dict = {}
        for photo in await session.scalars(select(PropertyMedia).where(PropertyMedia.description.is_not(None))
                                           .order_by(PropertyMedia.sort_order)):
            photos.setdefault(photo.property_id, []).append(photo)
        listings = {prop.reference_code: listing_chunks(prop, photos.get(prop.id, [])) for prop in props}
    await engine.dispose()
    return listings


async def measure(embedder: Embedder, listings: dict[str, dict[str, str]], queries: list[dict]) -> dict:
    started = time.perf_counter()
    pieces = [(code, content) for code, chunks in listings.items() for content in chunks.values()]
    piece_vectors = await embedder.embed([content for _, content in pieces], "document")
    joined_codes = list(listings)
    joined_vectors = await embedder.embed([" ".join(listings[code].values()) for code in joined_codes], "document")
    query_vectors = await embedder.embed([query["text"] for query in queries], "query")
    seconds = time.perf_counter() - started

    results: dict[str, dict[str, list]] = {"piezas": {"es": [], "pt": []}, "junto": {"es": [], "pt": []}}
    misses = []
    for query, vector in zip(queries, query_vectors, strict=True):
        best: dict[str, float] = {}
        for (code, _), piece in zip(pieces, piece_vectors, strict=True):
            best[code] = max(best.get(code, -1.0), cosine(vector, piece))
        by_pieces = sorted(best, key=best.get, reverse=True)
        by_joined = [code for _, code in sorted(((cosine(vector, v), code) for code, v in
                                                 zip(joined_codes, joined_vectors, strict=True)), reverse=True)]
        relevant = set(query["relevant"])
        results["piezas"][query["lang"]].append(metrics(by_pieces, relevant))
        results["junto"][query["lang"]].append(metrics(by_joined, relevant))
        if by_pieces[0] not in relevant:
            misses.append(f"{query['lang']} «{query['text']}» → {by_pieces[0]} (esperaba {', '.join(query['relevant'])})")
    return {"seconds": seconds, "pieces": len(pieces), "results": results, "misses": misses}


def report(rows: dict[str, dict], queries: int, listings: int, pieces: int) -> str:
    lines = [(f"{queries} gustos (mitad en español, mitad en portugués) contra {listings} propiedades ({pieces} piezas "
              "de texto, con las fotos descritas). Cada número es un promedio de 0 a 1; más es mejor."), "",
             "| modelo | forma | acierto@1 ES | acierto@1 PT | MRR ES | MRR PT | nDCG@5 | recall@5 | segundos |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, row in rows.items():
        for strategy in ("piezas", "junto"):
            es, pt = mean(row["results"][strategy]["es"]), mean(row["results"][strategy]["pt"])
            both = mean(row["results"][strategy]["es"] + row["results"][strategy]["pt"])
            lines.append(f"| {name} | {strategy} | {es['acierto@1']:.2f} | {pt['acierto@1']:.2f} | {es['mrr']:.2f} | "
                         f"{pt['mrr']:.2f} | {both['ndcg@5']:.2f} | {both['recall@5']:.2f} | {row['seconds']:.0f} |")
    for name, row in rows.items():
        lines += ["", f"Primeras sugerencias equivocadas de {name} (piezas):"]
        lines += [f"- {miss}" for miss in row["misses"]] or ["- ninguna"]
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", required=True)
    parser.add_argument("--models", nargs="+", default=["hashing"])
    parser.add_argument("--dimensions", type=int, default=1024)
    parser.add_argument("--describe-photos-from", type=Path)
    parser.add_argument("--out", type=Path, help="also write the report to this file")
    args = parser.parse_args()

    queries = json.loads(EVAL_FILE.read_text(encoding="utf-8"))["queries"]
    listings = await load(args.database_url, args.describe_photos_from)
    rows = {}
    for spec in args.models:
        embedder = build(spec, args.dimensions)
        if embedder is None:
            continue
        print(f"measuring {spec}…", flush=True)
        rows[spec] = await measure(embedder, listings, queries)
    pieces = next(iter(rows.values()))["pieces"] if rows else 0
    text = report(rows, len(queries), len(listings), pieces)
    print("\n" + text)
    if args.out:
        args.out.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    asyncio.run(main())
