from pathlib import Path

import pytest

from readfellow import app


@pytest.fixture(autouse=True)
def experiment_path(monkeypatch):
    monkeypatch.syspath_prepend(Path(__file__).resolve().parents[1])


def test_windows_cover_first_dense_and_last_hits():
    from experiments.reading import find_views

    assert find_views.windows([40, 150, 155, 159, 250]) == [
        (20, 60),
        (130, 170),
        (230, 270),
    ]
    assert find_views.windows([12, 31]) == [(1, 51)]


def test_experiment_views_obey_progress(readable_book, monkeypatch, capsys):
    from experiments.reading import bridge, find_views

    config, _ = readable_book
    monkeypatch.setattr(find_views, "load_config", lambda: config)
    for view in ("index", "windows"):
        args = ["find", "尤基", "--collection", "books", "--max-line", "2"]
        assert find_views.main(view, args) == 0
        text = capsys.readouterr().out
        assert "尤基修好了机器" in text
        assert "秘密" not in text
    progress = app.ProgressLimit(max_line=2)
    toc = app.table_of_contents(config, "books", progress=progress).chapters
    with app._read_collection(config, "books", progress) as book:
        result = bridge.bridge(book, 2, toc)
        assert result["seed"]["ordinal"] == 1
        assert not result["neighbors"] and not result["vector"] and not result["fts"]
        assert bridge.bridge(book, 4, toc)["seed"] is None


def test_expansion_ranks_exclude_seed_chapter(readable_book):
    from experiments.reading import expand

    config, _ = readable_book
    with app._read_collection(config, "books", app.ProgressLimit()) as book:
        hits = book.store.search_vector([1.0, 0.0], top_k=2, progress=book.progress)
        assert expand.metrics(book, hits, [4], seed=2) == {
            "chapter_rank": 1,
            "chunk_rank": 1,
            "hit6": 1,
            "lines6": 1,
            "ch3": 1,
        }


def test_expansion_new_case_pairs():
    from experiments.reading import expand

    case = expand.normalize_case(
        {
            "case": "test",
            "question": "哪两幕？",
            "a": {"lines": [2, 3]},
            "b": {"lines": [8, 9]},
        }
    )
    assert case["questions"] == ["哪两幕？"]
    assert case["far"] is True
    assert case["pairs"] == [
        {"seed": 2, "target": [8, 9], "oracle": None},
        {"seed": 8, "target": [2, 3], "oracle": None},
    ]
