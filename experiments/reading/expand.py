"""离线比较不同查询来源找回两幕原文的能力。"""

import argparse
import csv
import json
import sys
from bisect import bisect_right
from collections import defaultdict
from operator import attrgetter
from pathlib import Path
from statistics import median
from time import perf_counter
from urllib import request

import numpy as np

from readfellow import app, library
from readfellow.config import load_config
from readfellow.models import DerivationSettings
from readfellow.ollama import OllamaGenerator
from readfellow.openai_compat import OpenAICompatGenerator

DEPTH = 300
SCHEMA = {
    "type": "object",
    "properties": {"queries": {"type": "array", "items": {"type": "string"}}},
    "required": ["queries"],
    "additionalProperties": False,
}
INSTRUCTIONS = {
    "A": "请写 4 条检索查询，用来在全书中找出回答这段话所需的原文段落。",
    "B": "已经找到下面这段原文。请写 4 条检索查询，用来在全书中找出回答这段话所需、但不在这段原文里的另一处原文段落。",
}
PROMPT = """你在帮一位读者查一本长篇小说的原文。读者已读完全书。下面是读者的话。
{instruction}
要求：
- 保留人名、地名、组织名等专名。读者记错名字或只记得外号、身份时，写出你认为对的名字，同时保留读者的说法。
- 把具体事件改写成更一般的说法，不要照抄读者原句。
- 每条不超过 20 个字。
- 按与读者意图的相关性从高到低排列。
只输出 JSON：{{"queries": ["…", "…", "…", "…"]}}

读者的话：{question}"""


def normalize_case(case):
    if "questions" in case:
        return case
    a, b = case["a"]["lines"], case["b"]["lines"]
    return dict(
        case,
        questions=[case["question"]],
        far=True,
        pairs=[
            {"seed": seed[0], "target": target, "oracle": None}
            for seed, target in ((a, b), (b, a))
        ],
    )


def ordinal(book, line):
    pos = bisect_right(book.chapters, line, key=attrgetter("line_start"))
    return book.chapters[pos - 1].ordinal if pos else None


def tasks(book, case):
    name = case["case"]
    limit = book.chapter_line_limit()
    for side in ("a", "b"):
        scene = case[side]
        for line in scene["lines"]:
            if limit is not None and line > limit:
                raise ValueError(f"{name} 行 {line} 超出阅读进度")
            actual = ordinal(book, line)
            if actual != scene["ordinal"]:
                sys.stderr.write(
                    f"警告：{name} 行 {line} 标为第 {scene['ordinal']} 章，实际第 {actual} 章\n"
                )
    common = {"case": name, "far": case["far"]}
    for qi, question in enumerate(case["questions"]):
        yield dict(
            common,
            task="A",
            qi=qi,
            question=question,
            seed=None,
            target=[case["a"]["lines"], case["b"]["lines"]],
        )
    for pair in case["pairs"]:
        yield dict(common, task="B", qi=None, question=case["questions"][0], **pair)


def prompt_for(book, task):
    prompt = PROMPT.format(
        instruction=INSTRUCTIONS[task["task"]], question=task["question"]
    )
    passage = ""
    if task["task"] == "B":
        seed = task["seed"]
        chapter = ordinal(book, seed)
        limit = book.chapter_line_limit()
        end = min(seed + 15, limit) if limit is not None else seed + 15
        boundary, lines = next(
            app._visible_chapters(book, end, (chapter, chapter), seed)
        )
        passage = "\n".join(lines[max(0, seed - 15 - boundary.line_start) :])
        prompt += "\n\n已找到的原文：\n" + passage
    return prompt, len(passage)


def key(row, source):
    return row["task"], row["case"], row["qi"], row["seed"], source


def stats(values):
    return {
        "n": len(values),
        "median": median(values) if values else None,
        "max": max(values, default=None),
    }


def cold_warm(samples):
    return {
        label: stats([seconds for first, seconds in samples if first == cold])
        for label, cold in (("cold", True), ("warm", False))
    }


def ollama_api(config, endpoint, data=None):
    req = request.Request(
        config.ollama.base_url.rstrip("/") + "/api/" + endpoint,
        data=json.dumps(data).encode() if data else None,
        headers={"Content-Type": "application/json"},
    )
    with request.urlopen(req, timeout=600) as response:
        return json.load(response)


def unload(config, timing, phase):
    snapshots = timing.setdefault("ps", {})[phase] = {}
    snapshots["before"] = ollama_api(config, "ps")
    for model in (config.ollama.generation_model, config.ollama.embedding_model):
        ollama_api(config, "generate", {"model": model, "keep_alive": 0})
        snapshots["unloaded_" + model] = ollama_api(config, "ps")
    return snapshots


def cloud_generator(config, settings):
    cloud = config.openai
    generator = OpenAICompatGenerator(
        base_url=cloud.base_url,
        model=cloud.generation_model,
        response_format=cloud.response_format,
        settings=settings,
        requests_per_minute=20,
        api_key_env=cloud.api_key_env,
    )
    # generate_json 只返回正文。在这个实例上保留响应中的可选费用。
    completions = generator.client.chat.completions
    create = completions.create

    def record_cost(**kwargs):
        response = create(**kwargs)
        generator.cost = getattr(response.usage, "cost", None)
        return response

    completions.create = record_cost
    return generator


def generate(config, book, directory, items, records, timing, generators):
    settings = DerivationSettings(
        num_predict=config.analysis.num_predict, num_ctx=config.ollama.num_ctx
    )
    for source in ("local", "client"):
        pending = [task for task in items if key(task, source) not in records]
        if not pending:
            continue
        local = source == "local"
        backend = config.ollama if local else config.openai
        if local:
            generators[source] = OllamaGenerator(
                base_url=backend.base_url,
                model=backend.generation_model,
                keep_alive=backend.keep_alive,
                settings=settings,
            )
            snapshots = unload(config, timing, "generate")
        elif source not in generators:
            generators[source] = cloud_generator(config, settings)
        generator = generators[source]
        with (directory / "queries.jsonl").open("a", encoding="utf-8") as out:
            for i, task in enumerate(pending):
                prompt, chars = prompt_for(book, task)
                row = {k: task[k] for k in ("task", "case", "qi", "seed", "target")}
                row.update(
                    source=source,
                    model=generator.model,
                    prompt_chars=len(prompt),
                    passage_chars=chars,
                    queries=[],
                    cold=i == 0,
                    raw_output=None,
                    error=None,
                )
                if not local:
                    generator.cost = None
                start = perf_counter()
                try:
                    row["raw_output"] = generator.generate_json(prompt, SCHEMA)
                    queries = json.loads(row["raw_output"])["queries"]
                    if not isinstance(queries, list) or not all(
                        isinstance(q, str) and q.strip() for q in queries
                    ):
                        raise ValueError("invalid queries")
                    row["queries"] = queries[:4]
                    if len(queries) < 4:
                        row["error"] = f"仅返回 {len(queries)} 条查询"
                except Exception as exc:  # noqa: BLE001
                    # 不把第三方 HTTP 异常正文或鉴权信息写入日志。
                    row["error"] = type(exc).__name__
                row["seconds"] = perf_counter() - start
                if not local:
                    row["cost"] = generator.cost
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                out.flush()
                records[key(task, source)] = row
                sys.stderr.write(
                    f"{source} {i + 1}/{len(pending)} {row['seconds']:.3f}s {row['error'] or 'ok'}\n"
                )
                if local and i == 0:
                    snapshots["loaded"] = ollama_api(config, "ps")
        if local:
            # 空输入只加载向量模型，检查两者能否同时驻留，不参与检索计时。
            ollama_api(
                config,
                "embed",
                {
                    "model": book.manifest.model,
                    "input": [],
                    "keep_alive": backend.keep_alive,
                },
            )
            snapshots["together"] = ollama_api(config, "ps")
    for source in ("local", "client"):
        timing[source] = cold_warm(
            [
                (r["cold"], r["seconds"])
                for r in records.values()
                if r["source"] == source
            ]
        )
    costs = [r["cost"] for r in records.values() if r.get("cost") is not None]
    timing["client_cost"] = sum(map(float, costs)) if costs else None
    timing["cost_count"] = len(costs)


def logged_queries(cases):
    base = Path("metadata/sample/eval")
    logs = defaultdict(dict)
    for pattern, qi in (
        ("navigation-20261213/runs/*", 0),
        ("navigation-20261213/extra/codex-*", 2),
        ("rebuttal-20261212/runs/*", 0),
    ):
        for path in sorted(base.glob(pattern + "/tools.jsonl")):
            run = path.parent.name
            case = run.split("-")[1]
            if case not in cases:
                continue
            calls = (
                json.loads(line)["args"]
                for line in path.read_text(encoding="utf-8").splitlines()
            )
            queries = [args[1] for args in calls if args[:1] == ["find"]]
            if queries:
                logs[case, qi]["logged:" + run] = queries
    return logs


def sources(task, records, logs):
    yield "raw", [task["question"]]
    for source in ("local", "client"):
        row = records[key(task, source)]
        if row["queries"]:
            yield source, row["queries"]
    if task["task"] == "A":
        yield from logs[task["case"], task["qi"]].items()
    else:
        yield "seedvec", []
        if task["oracle"]:
            yield "oracle", [" ".join(task["oracle"])]


def seed_vector(book, seed):
    limits, values = library._limits(book.progress)
    row = book.store._db.execute(
        f"""SELECT embedding FROM chunks WHERE ? BETWEEN line_start AND line_end {limits}
            ORDER BY chunk_index LIMIT 1""",
        [seed, *values],
    ).fetchone()
    if row is None:
        raise ValueError(f"行 {seed} 没有可读的起点块")
    return np.frombuffer(row["embedding"], dtype="<f4").tolist()


def cooccur(book, words):
    limits, values = library._limits(book.progress)
    conditions = " AND ".join("instr(text, ?) > 0" for _ in words)
    rows = book.store._db.execute(
        f"SELECT id FROM chunks WHERE {conditions} {limits} ORDER BY chunk_index LIMIT ?",
        [*words, *values, DEPTH],
    )
    return [book.store.fetch(r["id"]) for r in rows]


def metrics(book, hits, target, seed=None):
    excluded = ordinal(book, seed) if seed is not None else None
    chapters = {}
    seen, covered = set(), set()
    chunk_rank = None
    n = 0
    for hit in hits:
        if hit.chunk_id in seen:
            continue
        seen.add(hit.chunk_id)
        chapter = ordinal(book, hit.line_start)
        if seed is not None and chapter == excluded:
            continue
        n += 1
        if chapter is not None:
            chapters.setdefault(chapter, len(chapters) + 1)
        for line in target:
            if hit.line_start <= line <= hit.line_end:
                if chunk_rank is None:
                    chunk_rank = n
                if n <= 6:
                    covered.add(line)
    rank = chapters.get(ordinal(book, target[0]))
    return {
        "chapter_rank": rank,
        "chunk_rank": chunk_rank,
        "hit6": int(bool(covered)),
        "lines6": len(covered),
        "ch3": int(rank is not None and rank <= 3),
    }


def score(book, task, hits):
    if task["task"] == "B":
        return metrics(book, hits, task["target"], task["seed"])
    result = {}
    for side, lines in zip(("a", "b"), task["target"]):
        for name, value in metrics(book, hits, lines).items():
            result[f"{side}_{name}"] = value
    result["both_hit6"] = result["a_hit6"] * result["b_hit6"]
    return result


def merge(lists):
    scores = defaultdict(float)
    blocks = {}
    for hits in lists:
        for rank, hit in enumerate(hits, 1):
            scores[hit.chunk_id] += 1 / (app.RRF_K + rank)
            blocks[hit.chunk_id] = hit
    return sorted(blocks.values(), key=lambda h: (-scores[h.chunk_id], h.chunk_index))[
        :DEPTH
    ]


def rankings(book, task, source, queries, vectors, searches):
    modes = defaultdict(list)

    def search(mode, fn, *args, **kwargs):
        start = perf_counter()
        hits = fn(*args, **kwargs)
        duration = perf_counter() - start
        searches[mode].append(duration)
        return hits, duration

    options = {"top_k": DEPTH, "progress": book.progress}
    if source == "seedvec":
        modes["vector"].append(
            search(
                "seedvec",
                book.store.search_vector,
                seed_vector(book, task["seed"]),
                **options,
            )
        )
    for q in queries:
        fts, ft = search("fts", book.store.search_fts, q, **options)
        vector, vt = search("vector", book.store.search_vector, vectors[q], **options)
        fused, ht = search(
            "fusion", app._fuse_channels, [("vector", vector), ("fts", fts)]
        )
        modes["fts"].append((fts, ft))
        modes["vector"].append((vector, vt))
        modes["hybrid"].append((fused[:DEPTH], ft + vt + ht))
    if source == "oracle":
        modes["cooccur"].append(search("cooccur", cooccur, book, task["oracle"]))
    for mode, results in modes.items():
        hits, seconds = results[0]
        yield mode, "first", hits, seconds
        if len(results) > 1:
            hits, duration = search("merge", merge, [r[0] for r in results])
            seconds = sum(r[1] for r in results) + duration
        yield mode, "merged", hits, seconds


def summary(rows):
    groups = defaultdict(list)
    for row in rows:
        group = (
            row["task"],
            row["far"],
            row["source"].split(":")[0],
            row["mode"],
            row["combine"],
        )
        groups[group].append(row)
    for (task, far, source, mode, combine), group in sorted(groups.items()):
        ranks = []
        for row in group:
            if task == "A":
                ranks.append(
                    max(row[p + "chapter_rank"] or DEPTH + 1 for p in ("a_", "b_"))
                )
            else:
                ranks.append(row["chapter_rank"] or DEPTH + 1)
        hit = "both_hit6" if task == "A" else "hit6"
        yield {
            "task": task,
            "far": far,
            "source": source,
            "mode": mode,
            "combine": combine,
            "n": len(group),
            "hit6": sum(r[hit] for r in group),
            "ch3": sum(r <= 3 for r in ranks),
            "chapter_rank_median": median(ranks),
            "missing_rank": DEPTH + 1,
        }


def write_csv(path, rows):
    with path.open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(
            out, fieldnames=list(dict.fromkeys(k for r in rows for k in r))
        )
        writer.writeheader()
        writer.writerows(rows)


def evaluate(config, book, directory, items, records, timing):
    logs = logged_queries({task["case"] for task in items})
    jobs = [
        (task, source, queries)
        for task in items
        for source, queries in sources(task, records, logs)
    ]
    path = directory / "embeddings.json"
    vectors = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    missing = dict.fromkeys(
        q for _, _, queries in jobs for q in queries if q not in vectors
    )
    elapsed = {}
    if missing:
        snapshots = unload(config, timing, "evaluate")
        for i, q in enumerate(missing):
            start = perf_counter()
            vectors[q] = app._query_vector(config, book.manifest, q)
            elapsed[q] = perf_counter() - start
            if i == 0:
                snapshots["loaded"] = ollama_api(config, "ps")
        path.write_text(json.dumps(vectors, ensure_ascii=False), encoding="utf-8")
        timing["embedding"] = cold_warm(
            [(i == 0, s) for i, s in enumerate(elapsed.values())]
        )
    # 在当前只读连接映射最多 128 MiB，避免每次全表检索都跨 WSL 逐页读取。
    book.store._db.execute("PRAGMA mmap_size = 134217728")
    searches = defaultdict(list)
    rows = []
    for task, source, queries in jobs:
        for mode, combine, hits, seconds in rankings(
            book, task, source, queries, vectors, searches
        ):
            used = queries[:1] if combine == "first" else queries
            embed = (
                sum(elapsed.get(q, 0) for q in dict.fromkeys(used))
                if mode in ("vector", "hybrid")
                else 0
            )
            row = {k: task[k] for k in ("task", "case", "far", "qi", "seed")}
            row.update(
                source=source,
                mode=mode,
                combine=combine,
                n_queries=len(used) or 1,
                first_query=queries[0] if queries else "",
                embed_seconds=embed,
                search_seconds=seconds,
            )
            row.update(score(book, task, hits))
            rows.append(row)
        for q in queries:
            elapsed.pop(q, None)
    write_csv(directory / "results.csv", rows)
    write_csv(directory / "summary.csv", list(summary(rows)))
    timing["search"] = {mode: stats(times) for mode, times in searches.items()}
    sys.stdout.write(
        f"{len(jobs)} 组，{len(rows)} 行结果，新增 {len(missing)} 条向量\n"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["generate", "evaluate"])
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    config = load_config()
    groups = defaultdict(list)
    for path in args.files:
        groups[path.resolve().parent].extend(
            json.loads(path.read_text(encoding="utf-8"))
        )
    generators = {}
    with app._read_collection(config, "sample", app.ProgressLimit()) as book:
        for directory, cases in groups.items():
            items = [t for case in cases for t in tasks(book, normalize_case(case))]
            records = {}
            queries = directory / "queries.jsonl"
            if queries.exists():
                for line in queries.read_text(encoding="utf-8").splitlines():
                    row = json.loads(line)
                    records[key(row, row["source"])] = row
            path = directory / "timing.json"
            timing = (
                json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            )
            if args.action == "generate":
                generate(config, book, directory, items, records, timing, generators)
            else:
                evaluate(config, book, directory, items, records, timing)
            path.write_text(
                json.dumps(timing, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )


if __name__ == "__main__":
    main()
