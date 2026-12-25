import logging
import math
from functools import cache
from threading import Lock

CANDIDATE_LIMIT = 20
_model_lock = Lock()
logger = logging.getLogger(__name__)


@cache
def _load_model():
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    return TextCrossEncoder("Xenova/ms-marco-MiniLM-L-6-v2", threads=2)


def rerank(question: str, rows: list[dict], limit: int) -> list[dict]:
    """Rank query-passage pairs, preserving dense order on ties or inference failure."""
    if len(rows) < 2:
        return rows[:limit]
    try:
        with _model_lock:
            model = _load_model()
        scores = list(model.rerank(question, [row["text"] for row in rows], batch_size=8))
        if len(scores) != len(rows) or not all(map(math.isfinite, scores)):
            raise ValueError("Invalid cross-encoder scores")
    except Exception:
        logger.warning("Cross-encoder unavailable, using dense ranking", exc_info=True)
        return rows[:limit]

    ranked = sorted(zip(scores, rows), key=lambda pair: pair[0], reverse=True)
    return [row for _, row in ranked[:limit]]
