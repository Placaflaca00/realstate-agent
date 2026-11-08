"""The judge's exam (RECOMMENDER.md, phase 4): before changing the judge's prompt or model, check it against what the
agents decided. Every pair an agent rated 👍/👎 is replayed with exactly what the judge saw then
(`recommendation_log.judge_input`), and the new verdict is compared with the agent's and with the one given at the time.

    PYTHONPATH=src uv run python scripts/judge_exam.py [--limit 50] [--model claude-opus-5-5] [--effort high]

Costs one judge call per labeled pair."""
import argparse
import asyncio

from sqlalchemy import select

from app.ai.providers import AnthropicProvider, LLMError
from app.ai.schemas import Judgment
from app.core.config import settings
from app.core.db import SessionLocal
from app.models import RecommendationLog
from app.services.judge import ASK, PROMPT, VETO

PARALLEL = 3


def says_yes(judgment: Judgment, context: dict) -> bool:
    """The judge's decision as the system would take it: no must-have or dealbreaker failed, and score at the bar."""
    categories = {note["id"]: note["categoria"] for note in context["cliente"]["notas"]}
    vetoed = any(categories.get(v.nota) in VETO and v.cumple == "no" for v in judgment.veredictos)
    return not vetoed and judgment.puntaje >= settings.judge_min_score


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--model", default=settings.judge_model)
    parser.add_argument("--effort", default=settings.judge_effort)
    args = parser.parse_args()
    async with SessionLocal() as session:
        rows = list(await session.scalars(select(RecommendationLog).where(
            RecommendationLog.stage == "judged", RecommendationLog.agent_label.is_not(None),
            RecommendationLog.judge_input.is_not(None)).order_by(RecommendationLog.labeled_at.desc()).limit(args.limit)))
    if not rows:
        print("Todavía no hay parejas con 👍/👎 de un asesor: el examen necesita algunas.")
        return
    judge = AnthropicProvider(settings.anthropic_api_key, args.model, settings.anthropic_base_url, max_tokens=16000,
                              effort=args.effort)
    gate = asyncio.Semaphore(PARALLEL)

    async def replay(row: RecommendationLog):
        async with gate:
            try:
                return row, await judge.structured(PROMPT, row.judge_input, ASK, Judgment)
            except LLMError as error:
                print(f"  ! {row.id}: {error}")
                return row, None

    results = [result for result in await asyncio.gather(*(replay(row) for row in rows)) if result[1] is not None]
    now_right = then_right = 0
    print(f"Examen del juez: {len(results)} parejas con opinión de un asesor ({args.model}, effort {args.effort})\n")
    for row, judgment in results:
        agent = row.agent_label == "up"
        now = says_yes(judgment, row.judge_input)
        then = row.features.get("status") == "suggested" or (row.features.get("judge_score") or 0) >= settings.judge_min_score
        now_right += now == agent
        then_right += then == agent
        if now != agent:
            listing = row.judge_input["propiedad"]
            print(f"✗ {listing['codigo']} {listing['titulo'][:50]}: asesor {'👍' if agent else '👎'} "
                  f"«{row.agent_reason or ''}», juez ahora {judgment.puntaje}/100")
            print(f"    {judgment.para_asesor[:200]}")
    print(f"\nCoincide con los asesores: ahora {now_right}/{len(results)} ({now_right / len(results):.0%}); "
          f"en su momento {then_right}/{len(results)} ({then_right / len(results):.0%}).")
    print("Si ahora coincide menos, no cambies el prompt o el modelo todavía.")


if __name__ == "__main__":
    asyncio.run(main())
