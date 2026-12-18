import json
import re

import pytest

from readfellow import app
from readfellow.cli import main


def test_cli_fts_then_fetch_prints_persisted_source_evidence(book, capsys):
    config, source = book
    args = ["--library-dir", str(config.paths.library_dir)]
    assert main([*args, "index", str(source), "--collection", "books"]) == 0
    assert main([*args, "progress", "set", "--all", "--collection", "books"]) == 0
    capsys.readouterr()
    limit = ["--collection", "books", "--max-chapter", "1:1"]

    for command, query in (("fts", '"尤基"-:'), ("search", "修理"), ("hybrid", "尤基")):
        assert main([*args, command, query, *limit]) == 0
        output = capsys.readouterr().out
        assert f"{source}:1-2" in output
        assert "尤基修好了机器" in output
        assert "秘密" not in output
        assert output.count("id=") == 1
        if command == "fts":
            chunk_id = re.search(r"id=(\S+)", output)[1]

    assert main([*args, "fetch", chunk_id, *limit]) == 0
    output = capsys.readouterr().out
    assert "第一章 开始\n尤基修好了机器。" in output
    assert f"{source}:1-2" in output


def test_cli_fts_refuses_after_source_is_edited(book, capsys):
    config, source = book
    args = ["--library-dir", str(config.paths.library_dir)]
    assert main([*args, "index", str(source)]) == 0
    assert main([*args, "progress", "set", "1:1"]) == 0
    source.write_text(
        "卷首语\n" * 30 + source.read_text(encoding="utf-8"), encoding="utf-8"
    )
    query = [*args, "fts", "尤基", "--max-chapter", "1:1"]
    assert main(query) != 0
    output = capsys.readouterr()
    assert "source file hash changed" in output.err
    assert "秘密" not in output.out
    assert main([*args, "status"]) == 0
    output = capsys.readouterr().out
    assert "index:       2/2 docs" in output
    assert "⚠ chunk metadata" in output

    source.unlink()
    assert main(query) == 0
    output = capsys.readouterr().out
    assert "尤基修好了机器" in output
    assert "秘密" not in output


@pytest.fixture
def indexed_cli(book):
    config, source = book
    app.index_document(config, source, "books")

    def run(*args):
        return main(
            [
                "--library-dir",
                str(config.paths.library_dir),
                *args,
                "--collection",
                "books",
            ]
        )

    return run


def test_read_commands_require_saved_progress(indexed_cli, capsys):
    for args in (
        ["toc"],
        ["read", "--lines", "1"],
        ["find", "尤基"],
        ["fts", "尤基"],
        ["search", "尤基"],
        ["hybrid", "尤基"],
        ["fetch", "id"],
    ):
        assert indexed_cli(*args) != 0
        output = capsys.readouterr()
        assert "progress set" in output.err
        assert output.out == ""


def test_read_clips_at_saved_line(indexed_cli, capsys):
    assert indexed_cli("progress", "set", "--line", "3") == 0
    capsys.readouterr()
    assert indexed_cli("read", "--chapters", "2") == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == ["     3\t第二章 之后"]
    assert "clipped to line 3" in output.err
    assert indexed_cli("read", "--lines", "1,4") == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == ["     1\t第一章 开始"]
    assert "clipped to line 3" in output.err


def test_read_multiple_ranges(indexed_cli, capsys, monkeypatch):
    assert indexed_cli("progress", "set", "--all") == 0
    capsys.readouterr()
    assert indexed_cli("read", "--lines", "4,1") == 0
    assert capsys.readouterr().out.splitlines() == [
        "     1\t第一章 开始",
        "…",
        "     4\t尤基发现了秘密。",
    ]
    assert indexed_cli("read", "--lines", "1-2,2-3") == 0
    assert capsys.readouterr().out.splitlines() == [
        "     1\t第一章 开始",
        "     2\t尤基修好了机器。",
        "     3\t第二章 之后",
    ]

    monkeypatch.setattr(app, "READ_CHAR_LIMIT", 26)
    assert indexed_cli("read", "--lines", "1-2,4", "--json") == 0
    output = capsys.readouterr()
    result = json.loads(output.out)
    assert result["lines"][-1] == {"number": 2, "text": "尤基修好"}
    assert result["next_lines"] == [[2, 2], [4, 4]]
    assert "continue with --lines 2-2,4-4" in output.err


def test_find_counts_only_visible_matching_lines(indexed_cli, capsys):
    assert indexed_cli("progress", "set", "--line", "3") == 0
    capsys.readouterr()
    assert indexed_cli("find", "尤基", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert (result["total_lines"], result["total_chapters"]) == (1, 1)
    assert [c["count"] for c in result["chapters"]] == [1]
    assert [h["snippet"] for h in result["hits"]] == ["尤基修好了机器。"]


def test_one_time_limit_cannot_extend_saved_progress(indexed_cli, capsys):
    assert indexed_cli("progress", "set", "1:1") == 0
    for flag, value in (("--max-line", "3"), ("--max-chapter", "1:2")):
        assert indexed_cli("toc", flag, value) != 0
        assert "progress set" in capsys.readouterr().err


def test_rebuild_preserves_and_invalidates_progress(book, indexed_cli, capsys):
    config, source = book
    assert indexed_cli("progress", "set", "--all") == 0
    source.write_text(source.read_text(encoding="utf-8") + "尾声\n", encoding="utf-8")
    app.index_document(
        config, source, "books", options=app.IndexDocumentOptions(rebuild=True)
    )
    assert indexed_cli("toc") != 0
    err = capsys.readouterr().err
    assert "progress is stale" in err and "progress set" in err


def test_find_no_matches_suggests_searching_book_words(indexed_cli, capsys):
    assert indexed_cli("progress", "set", "--all") == 0
    capsys.readouterr()
    assert indexed_cli("find", "美式") == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == ["0 matching lines in 0 chapters"]
    assert (
        "no line contains this exact text; find does not match synonyms or themes, "
        "so search a name or a word the book itself uses" in output.err
    )


def test_find_sparse_matches_prints_only_chapter_counts(indexed_cli, capsys):
    assert indexed_cli("progress", "set", "--all") == 0
    capsys.readouterr()
    assert indexed_cli("find", "尤基") == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == [
        "2 matching lines in 2 chapters",
        "1\t第一章 开始\t1",
        "2\t第二章 之后\t1",
    ]
    assert "2 matching lines not shown; use --chapters 1-2 to list them" in output.err


def test_compact_find_keeps_all_counts_and_reports_omitted_lines(
    indexed_cli, capsys, monkeypatch
):
    monkeypatch.setattr(app, "PLAN_MIN_HITS", 1)
    monkeypatch.setattr("readfellow.cli.CHAPTER_DETAIL_LIMIT", 1)
    assert indexed_cli("progress", "set", "--all") == 0
    capsys.readouterr()
    assert indexed_cli("find", "尤基") == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == [
        "2 matching lines in 2 chapters",
        "1:1 2:1",
        "reading plan: the 2 chapters with the most matching lines that fit in 32000 characters, in book order",
        "read --lines 1-4\tchapters 1-2\t60 characters",
    ]
    assert "ordinal:count" in output.err
    assert (
        "2 matching lines not shown; read the plan above in order before searching other terms"
        in output.err
    )


def test_find_skips_large_chapter_and_plans_visible_part_of_next(
    indexed_cli, capsys, monkeypatch
):
    monkeypatch.setattr(app, "PLAN_MIN_HITS", 1)
    monkeypatch.setattr(app, "PLAN_CHAR_LIMIT", 14)
    assert indexed_cli("progress", "set", "--line", "3") == 0
    capsys.readouterr()
    assert indexed_cli("find", "章", "--json") == 0
    result = json.loads(capsys.readouterr().out)
    assert result["plan"] == [
        {
            "line_start": 3,
            "line_end": 3,
            "first_ordinal": 2,
            "last_ordinal": 2,
            "chars": 14,
        }
    ]
    assert [hit["number"] for hit in result["hits"]] == [1, 3]


def test_find_splits_chapter_at_read_limit(indexed_cli, capsys, monkeypatch):
    monkeypatch.setattr(app, "PLAN_MIN_HITS", 1)
    monkeypatch.setattr(app, "READ_CHAR_LIMIT", 16)
    assert indexed_cli("progress", "set", "--all") == 0
    capsys.readouterr()
    assert indexed_cli("find", "开始") == 0
    output = capsys.readouterr().out
    assert output.splitlines()[-2:] == [
        "read --lines 1-1\tchapter 1\t14 characters",
        "read --lines 2-2\tchapter 1\t16 characters",
    ]
    assert "the 1 chapters" in output


def test_find_chapter_range_prints_examples(indexed_cli, capsys):
    assert indexed_cli("progress", "set", "--all") == 0
    capsys.readouterr()
    assert indexed_cli("find", "尤基", "--chapters", "1") == 0
    assert capsys.readouterr().out.splitlines() == [
        "1 matching lines in 1 chapters",
        "1\t第一章 开始\t1",
        "2\t1\t第一章 开始\t尤基修好了机器。",
    ]


def test_compact_toc_preserves_partial_chapter(indexed_cli, capsys, monkeypatch):
    monkeypatch.setattr("readfellow.cli.CHAPTER_DETAIL_LIMIT", 1)
    assert indexed_cli("progress", "set", "--line", "3") == 0
    capsys.readouterr()
    assert indexed_cli("toc", "--chapters", "1-2") == 0
    output = capsys.readouterr()
    assert output.out.splitlines() == ["1\t第一章 开始", "2\t第二章 之后 (unfinished)"]
    assert "--chapters 1-1" in output.err


def test_read_resumes_partial_line_within_progress(indexed_cli, capsys, monkeypatch):
    monkeypatch.setattr(app, "READ_CHAR_LIMIT", 26)
    assert indexed_cli("progress", "set", "--line", "3") == 0
    capsys.readouterr()
    assert indexed_cli("read", "--chapters", "1-2", "--json") == 0
    output = capsys.readouterr()
    first = json.loads(output.out)
    assert first["lines"][-1] == {"number": 2, "text": "尤基修好"}
    assert first["next_lines"] == [[2, 3]]
    assert "26 character limit reached; continue with --lines 2-3" in output.err
    assert indexed_cli("read", "--lines", "2-3", "--json") == 0
    second = json.loads(capsys.readouterr().out)
    assert second["lines"][0] == {"number": 2, "text": "尤基修好了机器。"}
    assert second["next_lines"] == [[3, 3]]
    assert indexed_cli("read", "--lines", "3-3", "--json") == 0
    last = json.loads(capsys.readouterr().out)
    assert last["lines"] == [{"number": 3, "text": "第二章 之后"}]
    assert last["next_lines"] is None
