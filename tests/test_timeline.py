import json

from readfellow import app, cli


def query(capsys, *args):
    assert cli.main([*args, "--collection", "books", "--json"]) == 0
    return json.loads(capsys.readouterr().out)


def test_timeline_aliases_citations_and_progress(alias_book, capsys):
    config, source, *_ = alias_book
    app.analyze(config, "books")
    args = ["--min-importance", "1"]
    result = query(capsys, "timeline", " 铁拳 ", *args)
    assert result["name"] == "铁拳"
    assert result["names"] == ["向山", "山", "山·赵"]
    assert [
        (m["ordinal"], m["title"], m["line_start"], m["line_end"], m["source_path"])
        for m in result["moments"]
    ] == [
        (1, "第一章 启程", 2, 2, str(source)),
        (2, "第二章 重逢", 7, 7, str(source)),
        (3, "第三章 来信", 10, 10, str(source)),
    ]
    args += ["--max-line", "7"]
    visible = query(capsys, "timeline", "向山", *args)
    assert visible["names"] == []
    assert [m["ordinal"] for m in visible["moments"]] == [1]
    for name in ("铁拳", "山·赵", "查无此人"):
        hidden = query(capsys, "timeline", name, *args)
        assert hidden == {
            "name": name,
            "progress": visible["progress"],
            "names": [],
            "moments": [],
            "omitted": 0,
            "next_chapters": None,
        }


def test_timeline_filters_and_line_order(notebook, capsys, moment):
    config, _, _, second, _ = notebook
    second["moments"] = [
        moment("尤基点头", kind="抉择"),
        moment("老罗就是罗明", kind="抉择"),
        moment("尤基点头", importance=2),
    ]
    app.analyze(config, "books")

    def lines(*filters):
        return [
            m["line_start"]
            for m in query(capsys, "timeline", "尤基", *filters)["moments"]
        ]

    assert lines() == [2, 4, 5]
    assert lines("--kind", "抉择") == [4, 5]
    assert lines("--chapters", "2", "--min-importance", "2") == [4, 5, 5]


def test_timeline_omitted_chapters(notebook, capsys):
    config, _, first, _, _ = notebook
    first["moments"] *= 41
    app.analyze(config, "books")
    result = query(capsys, "timeline", "尤基")
    assert [m["ordinal"] for m in result["moments"]] == [1] * 40
    assert result["omitted"] == 2
    assert result["next_chapters"] == [1, 2]


def test_find_aliases_counts_overlapping_terms(alias_book, capsys):
    config, *_ = alias_book
    app.analyze(config, "books")
    result = query(capsys, "find", " 铁拳 ", "--aliases")
    assert result["terms"] == [
        {"term": "铁拳", "lines": 1},
        {"term": "向山", "lines": 3},
        {"term": "山", "lines": 4},
        {"term": "山·赵", "lines": 1},
    ]
    assert result["total_lines"] == 4
    assert [h["number"] for h in result["hits"]] == [2, 6, 7, 10]
    literal = query(capsys, "find", "铁拳")
    assert literal["terms"] == []
    assert literal["total_lines"] == 1
    assert [h["number"] for h in literal["hits"]] == [6]
