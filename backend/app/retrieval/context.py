from functools import cache

import tiktoken

from app.providers.answers import SYSTEM_PROMPT, user_prompt

INPUT_TOKEN_BUDGET = 4096


@cache
def _encoder():
    try:
        return tiktoken.get_encoding("o200k_base")
    except Exception:
        # Offline cold start without cached vocabulary.
        return None


def input_tokens(question: str, rows: list[dict]) -> int:
    prompt = user_prompt(question, [(r["filename"], r["text"]) for r in rows])
    encoder = _encoder()
    return sum(len(encoder.encode_ordinary(part)) if encoder else len(part.encode())
               for part in (SYSTEM_PROMPT, prompt))


def _join(left: str, right: str) -> str:
    before, after = left.split(), right.split()
    for size in range(min(len(before), len(after)), 0, -1):
        if before[-size:] == after[:size]:
            return " ".join(before + after[size:])
    return left + " " + right


def _merge(selected: list[dict]) -> list[dict]:
    # Positions are reranker ranks. A run inherits its best member's priority.
    def location(row):
        return row["document_id"], row["version_id"], row["page_number"]

    positions = {(location(row), row["ordinal"]): rank for rank, row in enumerate(selected)}
    runs = []
    for rank, row in enumerate(selected):
        source, start = location(row), row["ordinal"]
        if (source, start - 1) in positions:
            continue
        best, end, text = rank, start, row["text"]
        while (source, end + 1) in positions:
            end += 1
            index = positions[source, end]
            best = min(best, index)
            text = _join(text, selected[index]["text"])
        runs.append((best, dict(row, text=text, end_ordinal=end, score=selected[best]["score"])))
    return [row for _, row in sorted(runs)]


def build_context(question: str, ranked: list[dict], limit: int,
                  budget: int = INPUT_TOKEN_BUDGET) -> list[dict]:
    """Pack complete chunks in relevance order, trying smaller hits on overflow."""
    selected, context = [], []
    seen = set()
    for row in ranked:
        if len(selected) >= limit:
            break
        text = " ".join(row["text"].split())
        if not text or text in seen:
            continue
        candidate = dict(row, text=text)
        trial = _merge([*selected, candidate])
        if input_tokens(question, trial) <= budget:
            selected.append(candidate)
            seen.add(text)
            context = trial
    return context
