import json
import socket
from types import SimpleNamespace
from typing import ClassVar

import pytest

from readfellow import app, cli
from readfellow.config import PathConfig, ReadFellowConfig


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def block_connect(self, address):
        raise RuntimeError(f"测试必须离线：禁止连接 {address!r}")

    monkeypatch.setattr(socket.socket, "connect", block_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", block_connect)


@pytest.fixture
def embedder(monkeypatch):
    class Embedder:
        batches: ClassVar[list[list[str]]] = []
        queries: ClassVar[list[str]] = []
        settings: ClassVar[list[dict[str, str]]] = []

        def __init__(self, **settings):
            self.settings.append(settings)

        def embed_one(self, text):
            self.queries.append(text)
            return [1.0, 0.0]

        def embed(self, texts):
            self.batches.append(texts)
            return [[1.0, 0.0] if "第一章" in text else [0.0, 1.0] for text in texts]

    monkeypatch.setattr(app, "OllamaEmbedder", Embedder)
    return Embedder


@pytest.fixture
def book(tmp_path, embedder):
    config = ReadFellowConfig(paths=PathConfig(library_dir=tmp_path / "library"))
    source = tmp_path / "novel.txt"
    source.write_text(
        "第一章 开始\n尤基修好了机器。\n第二章 之后\n尤基发现了秘密。\n",
        encoding="utf-8",
    )
    return config, source


@pytest.fixture
def readable_book(book):
    config, source = book
    app.index_document(config, source, "books")
    app.set_progress(config, "books")
    return book


@pytest.fixture
def alias_book(book, monkeypatch):
    config, source = book
    source.write_text(
        "第一章 启程\n向山提灯。\n阿杰·周留在屋里。\n周关上门。\n"
        "第二章 重逢\n铁拳本名向山。\n“向山”的山。\n众人散去。\n"
        "第三章 来信\n山·赵署了名。\n来信很短。",
        encoding="utf-8",
        newline="\r\n",
    )
    app.index_document(config, source, "books")
    app.set_progress(config, "books")
    config.analysis.backend = "openai"
    judged = []
    rejected = set()

    def generate(prompt, schema):
        fields = schema["properties"]
        if "same" in fields:
            judged.append(prompt)
            return json.dumps(
                {
                    "same": not any(name in prompt for name in rejected),
                    "reason": "按引文判定。",
                }
            )
        if "summary" in fields:
            return json.dumps({"summary": "本章结束。", "characters": [], "tags": []})
        identities = []
        if "第一章 启程" in prompt:
            names = ["向山", "阿杰·周", "周"]
            evidence = "向山提灯。"
        elif "第二章 重逢" in prompt:
            names = ["山"]
            evidence = "“向山”的山。"
            identities = [
                {"alias": "铁拳", "name": "向山", "evidence": "铁拳本名向山。"}
            ]
        else:
            names = ["山·赵"]
            evidence = "山·赵署了名。"
        moment = {
            "characters": names,
            "kind": "其他",
            "description": "众人在场。",
            "trait": "",
            "importance": 1,
            "evidence": evidence,
        }
        return json.dumps({"moments": [moment], "identities": identities})

    monkeypatch.setattr(
        app,
        "OpenAICompatGenerator",
        lambda **kw: SimpleNamespace(generate_json=generate),
    )
    monkeypatch.setattr(cli, "load_config", lambda *a, **kw: config)
    return config, source, judged, rejected


@pytest.fixture
def moment():
    def make_moment(evidence, **changes):
        return {
            "characters": ["尤基"],
            "kind": "成长",
            "description": "他学会了修理。",
            "trait": "",
            "importance": 3,
            "evidence": evidence,
            **changes,
        }

    return make_moment


@pytest.fixture
def notebook(book, monkeypatch, moment):
    config, source = book
    source.write_bytes(
        "第一章 开始\r\n尤基修机器。\r\n第二章 重逢\r\n老罗就是罗明。\r\n尤基点头。\r\n第三章 告别\r\n众人离开。".encode()
    )
    app.index_document(config, source, "books")
    app.set_progress(config, "books")
    config.analysis.backend = "openai"
    first = {"moments": [moment("尤基修机器")], "identities": []}
    second = {
        "moments": [moment("老罗就是罗明。\n尤基点头")],
        "identities": [{"alias": "老罗", "name": "罗明", "evidence": "老罗就是罗明"}],
    }
    calls = []

    def generate(prompt, schema):
        if "summary" in schema["properties"]:
            return json.dumps({"summary": "本章结束。", "characters": [], "tags": []})
        if "same" in schema["properties"]:
            return json.dumps({"same": True, "reason": "原文明确说明了真名。"})
        calls.append(prompt)
        if "第一章 开始" in prompt:
            return json.dumps(first)
        if "第二章 重逢" in prompt:
            return json.dumps(second)
        return json.dumps({"moments": [], "identities": []})

    monkeypatch.setattr(
        app,
        "OpenAICompatGenerator",
        lambda **kw: SimpleNamespace(generate_json=generate),
    )
    monkeypatch.setattr(cli, "load_config", lambda *a, **kw: config)
    return config, source, first, second, calls
