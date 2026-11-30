import json

from readfellow import app, cli


def query(capsys, name):
    assert cli.main(["aliases", name, "--collection", "books", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_aliases_cite_all_three_sources_and_resume(alias_book, capsys):
    config, source, judged, _ = alias_book
    result = app.analyze(config, "books")
    assert (result.links.candidates, result.links.judged, result.links.accepted) == (
        3,
        3,
        3,
    )
    assert len(judged) == 3
    assert all("向山提灯。" not in p and "阿杰·周留在屋里。" not in p for p in judged)
    links = query(capsys, " 铁拳 ")["links"]
    expected = [
        ("铁拳", "向山", 2, "第二章 重逢", 6, "铁拳本名向山。"),
        ("山", "向山", 2, "第二章 重逢", 7, "“向山”的山。"),
        ("山", "山·赵", 3, "第三章 来信", 10, "山·赵署了名。"),
    ]
    assert links == [
        {
            "alias": a,
            "name": b,
            "ordinal": n,
            "title": title,
            "source_path": str(source),
            "line_start": line,
            "line_end": line,
            "evidence": quote,
        }
        for a, b, n, title, line, quote in expected
    ]
    judged.clear()
    again = app.analyze(config, "books", chapters=(1, 1))
    assert (again.links.cached, again.links.judged) == (3, 0)
    assert judged == []


def test_aliases_hide_future_and_partial_chapters(alias_book, capsys):
    config, *_ = alias_book
    app.analyze(config, "books")
    for limit in (8, 10):
        app.set_progress(config, "books", line=limit)
        hidden = query(capsys, "山·赵")
        missing = query(capsys, "不存在的人")
        assert hidden.pop("name") == "山·赵"
        assert missing.pop("name") == "不存在的人"
        assert hidden == missing
        assert hidden["links"] == []
        assert len(query(capsys, "铁拳")["links"]) == 2


def test_rejected_alias_does_not_connect(alias_book, capsys):
    config, _, _, rejected = alias_book
    rejected.add("山·赵")
    result = app.analyze(config, "books")
    assert (result.links.judged, result.links.accepted) == (3, 2)
    assert query(capsys, "山·赵")["links"] == []
    assert len(query(capsys, "山")["links"]) == 2
