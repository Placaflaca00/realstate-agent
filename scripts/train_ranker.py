"""Trains the ranker now and shows what it learned (RECOMMENDER.md, phase 5). The worker does this by itself once a
day when there are new labels; this is for looking at it, or for training right after loading many labels.

    PYTHONPATH=src uv run python scripts/train_ranker.py            # trains, saves, and decides what orders
    PYTHONPATH=src uv run python scripts/train_ranker.py --dry-run  # trains and shows, saves nothing

It only takes over from the hand weights if, on the newest quarter of the cases (which it does not learn from), it
orders the agents' 👍/👎 and the clients' answers clearly better than they do."""
import argparse
import asyncio
from datetime import UTC, datetime

from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models import Tenant
from app.services import ranker


def show(metrics: dict, reason: str, kind: str) -> None:
    print(f"  casos: {metrics['cases']} ({metrics['human']} de asesores o clientes, {metrics['good']} buenos)")
    print(f"  modelo elegido: {kind} (validación cruzada: {metrics['cross_validated']})")
    print(f"  prueba con los {metrics['test_cases']} casos más nuevos ({metrics['test_human']} de personas):")
    print(f"    con 👍/👎 y respuestas: modelo {metrics['auc_model_human']}  ·  pesos a mano {metrics['auc_hand_human']}")
    print(f"    con todos (también el juez): modelo {metrics['auc_model_all']}  ·  pesos a mano {metrics['auc_hand_all']}")
    if metrics["importance"]:
        print("  lo que más pesa: " + ", ".join(f"{i['name']} ({i['weight']})" for i in metrics["importance"]))
    print(f"  → {reason}")


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    async with SessionLocal() as session:
        for tenant in list(await session.scalars(select(Tenant))):
            examples = await ranker.load_examples(session, tenant.id)
            human = sum(e.human for e in examples)
            print(f"{tenant.name}: {len(examples)} decisiones con resultado ({human} de asesores o clientes)")
            if args.dry_run:
                trained = await asyncio.to_thread(ranker.fit, examples)
                if trained is None:
                    print(f"  Faltan datos: hacen falta al menos {settings.ranker_min_rows}, con buenos y malos.")
                    continue
                show(trained.metrics, trained.reason, trained.kind)
                continue
            row = await ranker.train(session, tenant.id, datetime.now(UTC))
            if row is None:
                print(f"  Faltan datos: hacen falta al menos {settings.ranker_min_rows}, con buenos y malos.")
                continue
            print(f"  versión {row.version} guardada ({row.status})")
            show(row.metrics, row.reason, row.kind)


if __name__ == "__main__":
    asyncio.run(main())
