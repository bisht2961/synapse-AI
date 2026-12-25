from app.retrieval.context import build_context, input_tokens


def chunk(i, text, **kwargs):
    return dict(dict(document_id="d", version_id="v", page_number=1, ordinal=i,
                     filename="guide", score=i / 10, text=text), **kwargs)


def test_bridge_in_source_order_with_best_rank_and_score():
    rows = [chunk(2, "C D"), chunk(8, "other"), chunk(0, "A B"), chunk(1, "B C")]
    assert build_context("q", rows, 4) == [
        chunk(0, "A B C D", end_ordinal=2, score=0.2), chunk(8, "other", end_ordinal=8)]


def test_duplicates_backfill_and_boundaries():
    rows = [chunk(0, "a b"), chunk(7, " a  b "), chunk(1, "b c", page_number=2),
            chunk(2, "c d", page_number=2, version_id="other")]
    assert [r["text"] for r in build_context("q", rows, 3)] == ["a b", "b c", "c d"]


def test_budget_includes_metadata_and_skips_oversized_hits():
    small = chunk(0, "short")
    budget = input_tokens("q", [small])
    large = chunk(3, "short", filename="long " * 100)
    assert build_context("q", [large, small], 1, budget) == [dict(small, end_ordinal=0)]
    assert build_context("q", [small], 1, budget - 1) == []


def test_offline_budget_counts_utf8_bytes(monkeypatch):
    monkeypatch.setattr("app.retrieval.context._encoder", lambda: None)
    assert input_tokens("\u20ac", []) - input_tokens("", []) == 3
