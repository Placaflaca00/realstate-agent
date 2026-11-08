"""Calibration (RECOMMENDER.md, phase 4, level 2): with the labels gathered so far, how well do the code score and the
judge's score separate what agents and clients liked from what they did not, which weights would separate it best,
and from which judge score messages get answered. Nothing is changed: it prints the settings to put in .env.

Labels: an agent's 👍 (1) / 👎 (0) on a judged pair, and what a client did with a message: answered, asked for photos
or a visit (1); no answer, opted out, blocked (0).

    PYTHONPATH=src uv run python scripts/calibrate_matching.py"""
import asyncio

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import RecommendationLog
from app.services.learning import NEGATIVE_OUTCOMES, POSITIVE_OUTCOMES

PARTS = ("taste", "dislike", "behaviour", "price", "place", "crowd", "style")
SIGN = {"dislike": -1}
MIN_LABELS = 20
STEPS = [round(0.05 * n, 2) for n in range(13)]  # 0 … 0.60
PASSES = 3


def label_of(row: RecommendationLog) -> int | None:
    if row.stage == "judged" and row.agent_label:
        return 1 if row.agent_label == "up" else 0
    if row.stage == "sent" and row.outcome in POSITIVE_OUTCOMES:
        return 1
    if row.stage == "sent" and row.outcome in NEGATIVE_OUTCOMES:
        return 0
    return None


def auc(scored: list[tuple[float, int]]) -> float | None:
    """How often a liked case scores above a disliked one (0.5 = no better than chance, 1 = always)."""
    positives = sum(label for _, label in scored)
    negatives = len(scored) - positives
    if not positives or not negatives:
        return None
    ranked = sorted(scored, key=lambda item: item[0])
    rank_sum, position = 0.0, 0
    while position < len(ranked):  # ties share their average rank
        end = position
        while end + 1 < len(ranked) and ranked[end + 1][0] == ranked[position][0]:
            end += 1
        average = (position + end) / 2 + 1
        rank_sum += average * sum(label for _, label in ranked[position:end + 1])
        position = end + 1
    return (rank_sum - positives * (positives + 1) / 2) / (positives * negatives)


def code_score(features: dict, weights: dict) -> float:
    return sum(SIGN.get(part, 1) * weights[part] * (features.get(part) or 0) for part in PARTS)


async def main() -> None:
    async with SessionLocal() as session:
        rows = list(await session.scalars(select(RecommendationLog)))
    cases = [(row.features, label) for row in rows if (label := label_of(row)) is not None
             and "taste" in row.features]  # crowd and style are 0 in decisions made before phase 5
    print(f"Casos con resultado: {len(cases)} ({sum(label for _, label in cases)} positivos)")
    if len(cases) < MIN_LABELS:
        print(f"Faltan datos: hacen falta al menos {MIN_LABELS} para calibrar sin aprenderse casos sueltos de memoria.")
        return
    current = {part: getattr(settings, f"match_weight_{part}") for part in PARTS}
    now_auc = auc([(code_score(f, current), label) for f, label in cases])
    if now_auc is None:
        print("Faltan datos: hacen falta casos que salieron bien y casos que salieron mal.")
        return
    judge_auc = auc([(f["judge_score"], label) for f, label in cases if f.get("judge_score") is not None])
    print(f"Separación del puntaje del código hoy: {now_auc:.2f}  ·  del juez: {judge_auc if judge_auc is None else round(judge_auc, 2)}"
          "  (0,5 = como tirar una moneda; 1 = perfecto)")

    # One weight at a time, every step, a few passes (all combinations of 7 weights would take hours).
    best, best_auc = dict(current), now_auc
    for _ in range(PASSES):
        for part in PARTS:
            for step in STEPS:
                weights = best | {part: step}
                score = auc([(code_score(f, weights), label) for f, label in cases])
                if score is not None and score > best_auc + 0.005:  # only clearly better: a hair is noise
                    best, best_auc = weights, score
    if best == current or best_auc < now_auc + 0.01:
        print("Los pesos actuales están bien: ningún cambio separa claramente mejor.")
    else:
        print(f"Con estos pesos separaría {best_auc:.2f} (hoy {now_auc:.2f}):")
        for part in PARTS:
            print(f"  MATCH_WEIGHT_{part.upper()}={best[part]}")

    print("\nRespuesta según el puntaje del juez (mensajes enviados):")
    sent = [(f.get("judge_score"), label) for f, label in cases if f.get("kind") and f.get("judge_score") is not None]
    for low, high in ((0, 50), (50, 70), (70, 85), (85, 101)):
        bucket = [label for score, label in sent if low <= score < high]
        share = f"{sum(bucket) / len(bucket):.0%}" if bucket else "—"
        print(f"  {low}–{min(high, 100)}: {len(bucket)} enviados, {share} con respuesta")
    print("Si los de 70–84 se responden casi como los de 85 o más, se puede bajar el puntaje mínimo en Oportunidades → Reglas.")


if __name__ == "__main__":
    asyncio.run(main())
