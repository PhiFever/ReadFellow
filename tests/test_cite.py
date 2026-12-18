import io
import json
import sys

import pytest

from readfellow import app
from readfellow.cli import main


@pytest.fixture
def cite(readable_book, monkeypatch, capsys):
    config, _ = readable_book

    def run(answer, *args):
        monkeypatch.setattr(sys, "stdin", io.StringIO(answer))
        code = main(
            [
                "--library-dir",
                str(config.paths.library_dir),
                "cite",
                "--collection",
                "books",
                *args,
            ]
        )
        output = capsys.readouterr().out
        return code, json.loads(output) if "--json" in args else output

    return run


def test_nearby_citation(cite):
    code, result = cite("“尤基修好了机器。”（novel.txt:2）", "--json")
    assert (code, result["quotes"][0]["status"]) == (0, "ok")


def test_not_found(cite):
    code, result = cite("「尤基没有修好机器」novel.txt:2", "--json")
    assert (code, result["quotes"][0]["status"]) == (3, "not_found")


def test_other_citation(cite):
    _, result = cite("『尤基发现了秘密』novel.txt:2\n\nnovel.txt:4", "--json")
    assert result["quotes"][0]["status"] == "other_citation"


def test_uncited_reports_line(cite):
    _, output = cite("“尤基发现了秘密”novel.txt:2")
    assert "uncited\t尤基发现了秘密\t4" in output


def test_progress_limits_quotes_and_citations(cite, readable_book):
    config, _ = readable_book
    app.set_progress(config, "books", chapter="1:1")
    _, result = cite("“尤基发现了秘密”novel.txt:4", "--json")
    assert (
        result["quotes"][0]["status"],
        result["citations"][0]["ranges"][0]["status"],
    ) == (
        "not_found",
        "outside_progress",
    )


def test_short_quote(cite):
    _, result = cite("“尤基修好了机器”", "--min-chars", "8", "--json")
    assert result["quotes"][0]["status"] == "skipped"


def test_ellipsis(cite):
    _, result = cite(
        "“尤基修好了机器……尤基发现了秘密”《books/novel.txt：2、4》", "--json"
    )
    assert result["quotes"][0]["status"] == "ok"


def test_ignores_punctuation(cite):
    code, result = cite("“尤基，修好了‘机器’”（novel.txt:2）", "--json")
    assert (code, result["quotes"][0]["status"]) == (0, "ok")
