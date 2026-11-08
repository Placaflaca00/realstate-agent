"""The trained ranker (RECOMMENDER.md, phase 5): learns from the decision log which pairs turn out well, to order the
candidates instead of the hand-set weights.

What it learns from (`recommendation_log`, each row with the snapshot of what the decision used then):
- an agent's 👍 / 👎 on a pair, and what a client did with a message: answered, asked for photos or a visit (good) or
  no answer, opted out, blocked (bad). These are the real labels;
- the judge's own verdict on every judged pair (suggested = good; weak or rejected = bad), counted at
  `ranker_judge_weight` of a real label: there are many more of them, and they teach it what the judge would say
  before paying for the judgment.

What it reads: the same numbers the hand-set score uses (taste, dislike, behaviour, price, place), the phase 5 ones
(similar clients, the photos' style), and what is known of the client and the listing (how many notes, how far over
the budget, how many photos…). Never the judge's score: it orders pairs *before* the judge sees them.

How it is trusted: two kinds of model are tried (a linear one and small boosted trees, whose taste/dislike/price…
can only push in the sensible direction), the better one by cross-validation is kept, and it is tested on the newest
quarter of the cases, which it did not learn from. It replaces the hand weights only when, there, it orders the real
labels clearly better than they do (`ranker_min_gain` in AUC, on at least `ranker_min_test` cases with both kinds).
Otherwise it stays in the shadow: it scores every pair and is measured, but nothing uses its order. An active ranker
that no longer beats the hand weights on newer cases is retired, and the hand weights come back."""
import asyncio
import io
import logging
import math
import pickle
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

import numpy as np
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..core.config import settings
from ..models import Match, RankerModel, RecommendationLog
from .learning import NEGATIVE_OUTCOMES, POSITIVE_OUTCOMES

logger = logging.getLogger(__name__)

FEATURES = ("taste", "dislike", "behaviour", "price", "place", "crowd", "crowd_support", "also_liked", "style", "look",
            "notes", "musts", "dealbreakers", "engaged", "budget_ratio", "photos", "amenities", "bedrooms",
            "listing_days")
# Which way each one may push in the boosted trees (1 up, −1 down, 0 either): with few labels, a model must not learn
# that a worse price or more dislike makes a pair better.
DIRECTION = {"taste": 1, "dislike": -1, "behaviour": 1, "price": 1, "place": 1, "crowd": 1, "also_liked": 1,
             "style": 1, "look": 1}
NAMES = {"taste": "gusto (sus notas contra la propiedad)", "dislike": "lo que no le gusta", "behaviour":
         "parecido con lo que miró", "price": "precio dentro del presupuesto", "place": "zona que busca", "crowd":
         "clientes con gustos parecidos", "crowd_support": "cuántos clientes parecidos la vieron", "also_liked":
         "a quienes les gustó lo mismo", "style": "estilo de las fotos", "look": "fotos contra sus notas", "notes":
         "notas del cliente", "musts": "imprescindibles", "dealbreakers": "excluyentes", "engaged":
         "propiedades que miró", "budget_ratio": "precio sobre presupuesto", "photos": "fotos de la propiedad",
         "amenities": "comodidades", "bedrooms": "dormitorios", "listing_days": "días publicada"}
KINDS = ("lineal", "arboles")
HOLDOUT = 0.25
LIVE = ("candidate", "suggested", "weak", "rejected")  # matches whose order still matters


@dataclass
class Example:
    features: dict
    label: int
    weight: float
    human: bool
    at: datetime
    lead_id: UUID


def label_of(row: RecommendationLog) -> tuple[int, float, bool] | None:
    """(label, weight, from a person) for a log row, or None when nothing is known yet."""
    if row.stage == "judged" and row.agent_label:
        return (1 if row.agent_label == "up" else 0), 1.0, True
    if row.stage == "sent" and row.outcome in POSITIVE_OUTCOMES:
        return 1, 1.0, True
    if row.stage == "sent" and row.outcome in NEGATIVE_OUTCOMES:
        return 0, 1.0, True
    status = (row.features or {}).get("status")
    if row.stage == "judged" and row.judge_input is not None and status in ("suggested", "weak", "rejected"):
        return (1 if status == "suggested" else 0), settings.ranker_judge_weight, False
    return None


async def load_examples(session: AsyncSession, tenant_id: UUID) -> list[Example]:
    rows = await session.scalars(select(RecommendationLog).where(RecommendationLog.tenant_id == tenant_id)
                                 .order_by(RecommendationLog.created_at))
    found = []
    for row in rows:
        known = label_of(row)
        if known is not None and "taste" in (row.features or {}):  # decisions made with the code's score
            found.append(Example(row.features, *known, row.labeled_at or row.created_at, row.lead_id))
    return found


def number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) \
        else math.nan


def matrix(rows: list[dict], names: tuple[str, ...] | list[str] = FEATURES) -> np.ndarray:
    return np.array([[number(row.get(name)) for name in names] for row in rows], dtype=np.float64).reshape(-1, len(names))


def hand_score(features: dict) -> float:
    """The hand-set score from a snapshot, with today's weights: what the ranker must beat."""
    def part(name: str) -> float:
        value = number(features.get(name))
        return 0.0 if math.isnan(value) else value
    return (settings.match_weight_taste * part("taste") - settings.match_weight_dislike * part("dislike")
            + settings.match_weight_behaviour * part("behaviour") + settings.match_weight_price * part("price")
            + settings.match_weight_place * part("place") + settings.match_weight_crowd * part("crowd")
            + settings.match_weight_style * part("style"))


def auc(scores: list[float], labels: list[int]) -> float | None:
    """How often a good case scores above a bad one (0.5 = chance, 1 = always); None without both kinds."""
    if len(set(labels)) < 2:
        return None
    from sklearn.metrics import roc_auc_score

    return float(roc_auc_score(labels, scores))


def usable(examples: list[Example]) -> list[str]:
    """The inputs that vary among these cases: one that is always unknown or always the same (no similar clients yet,
    no photo model) teaches nothing, and the boosted trees cannot even be fitted with a column that is all unknown."""
    names = []
    for name in FEATURES:
        values = {value for value in (number(e.features.get(name)) for e in examples) if not math.isnan(value)}
        if len(values) >= 2:
            names.append(name)
    return names


def build(kind: str, rows: int, names: list[str]):
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.impute import SimpleImputer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler

    if kind == "lineal":
        return make_pipeline(SimpleImputer(strategy="median", add_indicator=True, keep_empty_features=True),
                             StandardScaler(), LogisticRegression(C=0.5, max_iter=2000))
    return HistGradientBoostingClassifier(max_depth=3, learning_rate=0.05, max_iter=150, l2_regularization=1.0,
                                          min_samples_leaf=max(5, rows // 20), early_stopping=False,
                                          monotonic_cst=[DIRECTION.get(name, 0) for name in names], random_state=0)


def scores(model, rows: list[dict], names: tuple[str, ...] | list[str] = FEATURES) -> list[float]:
    return model.predict_proba(matrix(rows, names))[:, 1].tolist() if rows else []


def cross_validated(kind: str, examples: list[Example], names: list[str]) -> float | None:
    """AUC over 3 folds that keep each client's cases together (a model must work for clients it has not seen)."""
    from sklearn.model_selection import GroupKFold

    groups = [str(e.lead_id) for e in examples]
    folds = min(3, len(set(groups)))
    if folds < 2:
        return None
    predicted, labels = [], []
    for train, test in GroupKFold(n_splits=folds).split(examples, groups=groups):
        fit_on = [examples[i] for i in train]
        if len({e.label for e in fit_on}) < 2:
            continue
        model = build(kind, len(fit_on), names).fit(matrix([e.features for e in fit_on], names),
                                                    [e.label for e in fit_on], **_weights(kind, fit_on))
        predicted += scores(model, [examples[i].features for i in test], names)
        labels += [examples[i].label for i in test]
    return auc(predicted, labels)


def _weights(kind: str, examples: list[Example]) -> dict:
    weights = np.array([e.weight for e in examples])
    return {"logisticregression__sample_weight": weights} if kind == "lineal" else {"sample_weight": weights}


@dataclass
class Trained:
    kind: str
    model: object               # fitted on every case: the one stored
    features: list[str]         # its inputs, in order
    metrics: dict
    passes: bool
    reason: str
    holdout: list[Example] = field(default_factory=list)


def judge_holdout(model, holdout: list[Example], names=FEATURES) -> dict:
    """The model and the hand weights on the held-out cases: on the real labels, and on all of them."""
    human = [e for e in holdout if e.human]
    return {
        "test_cases": len(holdout), "test_human": len(human), "test_human_good": sum(e.label for e in human),
        "auc_model_human": auc(scores(model, [e.features for e in human], names), [e.label for e in human]),
        "auc_hand_human": auc([hand_score(e.features) for e in human], [e.label for e in human]),
        "auc_model_all": auc(scores(model, [e.features for e in holdout], names), [e.label for e in holdout]),
        "auc_hand_all": auc([hand_score(e.features) for e in holdout], [e.label for e in holdout]),
    }


def verdict(test: dict) -> tuple[bool, str]:
    """Whether a model may replace the hand weights, and why (in the agents' words, for the panel)."""
    good, human = test["test_human_good"], test["test_human"]
    missing = max(settings.ranker_min_test - human, 0)
    short = max(settings.ranker_min_class - good, 0) + max(settings.ranker_min_class - (human - good), 0)
    if missing or short:
        need = max(missing, short)
        return False, (f"En sombra: para probarlo faltan unos {need} casos más con 👍/👎 de un asesor o con la "
                       f"respuesta de un cliente (hay {human} en la prueba, {good} buenos).")
    model, hand = test["auc_model_human"], test["auc_hand_human"]
    if model is None or hand is None or model - hand < settings.ranker_min_gain:
        return False, (f"En sombra: todavía no ordena mejor que los pesos a mano ({_pct(model)} contra "
                       f"{_pct(hand)} con los casos más nuevos).")
    return True, f"Activo: ordena mejor que los pesos a mano ({_pct(model)} contra {_pct(hand)} con los casos más nuevos)."


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def importance(model, holdout: list[Example], names: list[str]) -> list[dict]:
    """What weighs most in its order, for the panel: how much the held-out AUC drops when each input is shuffled."""
    if len({e.label for e in holdout}) < 2:
        return []
    from sklearn.inspection import permutation_importance

    result = permutation_importance(model, matrix([e.features for e in holdout], names), [e.label for e in holdout],
                                    scoring="roc_auc", n_repeats=5, random_state=0)
    ranked = sorted(zip(names, result.importances_mean, strict=True), key=lambda item: -item[1])
    return [{"feature": name, "name": NAMES[name], "weight": round(float(value), 3)}
            for name, value in ranked[:6] if value > 0.001]


def fit(examples: list[Example]) -> Trained | None:
    """Trains, tests on the newest quarter, decides. None when there are too few cases or only one kind."""
    if len(examples) < settings.ranker_min_rows or len({e.label for e in examples}) < 2:
        return None
    examples = sorted(examples, key=lambda e: e.at)
    cut = int(len(examples) * (1 - HOLDOUT))
    train, holdout = examples[:cut], examples[cut:]
    names = usable(train)
    if len({e.label for e in train}) < 2 or not names:
        return None
    chosen = {kind: cross_validated(kind, train, names) for kind in KINDS}
    kind = max(KINDS, key=lambda k: -1 if chosen[k] is None else chosen[k])
    tested = build(kind, len(train), names).fit(matrix([e.features for e in train], names), [e.label for e in train],
                                                **_weights(kind, train))
    test = judge_holdout(tested, holdout, names)
    passes, reason = verdict(test)
    final = build(kind, len(examples), names).fit(matrix([e.features for e in examples], names),
                                                  [e.label for e in examples], **_weights(kind, examples))
    metrics = {"cases": len(examples), "human": sum(e.human for e in examples),
               "good": sum(e.label for e in examples), "cross_validated": {k: v and round(v, 3) for k, v in chosen.items()},
               **{key: round(value, 3) if isinstance(value, float) else value for key, value in test.items()},
               "importance": importance(tested, holdout, names)}
    return Trained(kind, final, names, metrics, passes, reason, holdout)


# ---------- stored models ----------

def library() -> str:
    import sklearn

    return f"scikit-learn {sklearn.__version__}"


@dataclass
class Loaded:
    row: RankerModel
    model: object

    @property
    def active(self) -> bool:
        return self.row.status == "active"

    def score(self, rows: list[dict]) -> list[float]:
        return scores(self.model, rows, self.row.features)


_cache: dict[UUID, Loaded] = {}


def load(row: RankerModel) -> Loaded | None:
    """The stored model, or None when it was saved by another scikit-learn version (retrained instead)."""
    if row.id in _cache:
        return _cache[row.id]
    if row.library != library():
        logger.warning("ranker %s was trained with %s, not %s: not used", row.version, row.library, library())
        return None
    loaded = Loaded(row, pickle.load(io.BytesIO(row.blob)))  # written only by this process (see RankerModel)
    _cache[row.id] = loaded
    return loaded


async def serving(session: AsyncSession, tenant_id: UUID) -> Loaded | None:
    """The model that scores pairs: the active one, else the newest one in the shadow."""
    row = await session.scalar(select(RankerModel).where(RankerModel.tenant_id == tenant_id,
                                                         RankerModel.status.in_(("active", "shadow")))
                               .order_by((RankerModel.status == "active").desc(), RankerModel.version.desc()).limit(1))
    return load(row) if row is not None and settings.ranker_enabled else None


async def is_active(session: AsyncSession, tenant_id: UUID) -> bool:
    return settings.ranker_enabled and bool(await session.scalar(select(func.count()).select_from(RankerModel).where(
        RankerModel.tenant_id == tenant_id, RankerModel.status == "active")))


def order(active: bool) -> tuple:
    """How candidates are ordered: by the ranker when one is active, else by the hand-set score."""
    return (Match.rank_score.desc().nulls_last(), Match.code_score.desc()) if active else (Match.code_score.desc(),)


async def rescore(session: AsyncSession, tenant_id: UUID, loaded: Loaded) -> int:
    """Scores every live match again with this model, from the features kept when it was matched."""
    matches = [m for m in await session.scalars(select(Match).where(Match.tenant_id == tenant_id,
                                                                    Match.status.in_(LIVE)))
               if (m.details or {}).get("features")]
    for match, value in zip(matches, loaded.score([m.details["features"] for m in matches]), strict=True):
        match.rank_score, match.rank_model = round(value, 4), loaded.row.version
    return len(matches)


async def train(session: AsyncSession, tenant_id: UUID, now: datetime) -> RankerModel | None:
    """Trains a new version from the decision log and decides what orders the candidates from now on. None when there
    are too few cases yet."""
    examples = await load_examples(session, tenant_id)
    trained = await asyncio.to_thread(fit, examples)
    if trained is None:
        return None
    active = await session.scalar(select(RankerModel).where(RankerModel.tenant_id == tenant_id,
                                                            RankerModel.status == "active"))
    version = (await session.scalar(select(func.max(RankerModel.version)).where(
        RankerModel.tenant_id == tenant_id)) or 0) + 1
    buffer = io.BytesIO()
    pickle.dump(trained.model, buffer)
    row = RankerModel(tenant_id=tenant_id, version=version, status="active" if trained.passes else "shadow",
                      kind=trained.kind, features=trained.features, metrics=trained.metrics, reason=trained.reason,
                      library=library(), blob=buffer.getvalue(), trained_at=now,
                      activated_at=now if trained.passes else None)
    if active is not None:
        keep, why = _still_better(active, trained)
        if trained.passes or not keep:
            active.status, active.retired_at = "retired", now
            active.reason = (f"Reemplazado por la versión {version}." if trained.passes else why)
        elif keep:
            row.reason += f" Sigue activa la versión {active.version}."
    for old in await session.scalars(select(RankerModel).where(RankerModel.tenant_id == tenant_id,
                                                               RankerModel.status == "shadow")):
        old.status, old.retired_at = "retired", now  # one shadow at a time: the newest
    session.add(row)
    await session.flush()
    loaded = await serving(session, tenant_id)
    if loaded is not None:
        await rescore(session, tenant_id, loaded)
    await session.commit()
    logger.info("ranker v%s (%s): %s", version, trained.kind, trained.reason)
    return row


def _still_better(active: RankerModel, trained: Trained) -> tuple[bool, str]:
    """Whether the active model still beats the hand weights on the newest cases. Kept when there are too few of them
    to tell."""
    loaded = load(active)
    if loaded is None:
        return False, "Retirado: fue entrenado con otra versión de scikit-learn."
    test = judge_holdout(loaded.model, trained.holdout, active.features)
    passes, _ = verdict(test)
    if passes:
        return True, ""
    if test["test_human"] < settings.ranker_min_test:
        return True, ""
    return False, (f"Retirado: con los casos más nuevos ya no ordena mejor que los pesos a mano "
                   f"({_pct(test['auc_model_human'])} contra {_pct(test['auc_hand_human'])}).")


async def due(session: AsyncSession, tenant_id: UUID, now: datetime) -> bool:
    """Time to train again: no model yet, or a day since the last one and enough new labels since."""
    last = await session.scalar(select(func.max(RankerModel.trained_at)).where(RankerModel.tenant_id == tenant_id))
    if last is None:
        return True
    if now - last < timedelta(hours=settings.ranker_retrain_hours):
        return False
    new = await session.scalar(select(func.count()).select_from(RecommendationLog).where(
        RecommendationLog.tenant_id == tenant_id,
        func.coalesce(RecommendationLog.labeled_at, RecommendationLog.created_at) > last)) or 0
    return new >= settings.ranker_retrain_labels


def summary(row: RankerModel | None) -> dict | None:
    if row is None:
        return None
    return {"version": row.version, "status": row.status, "kind": row.kind, "reason": row.reason,
            "trained_at": row.trained_at.isoformat(), "metrics": row.metrics}
