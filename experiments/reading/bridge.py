"""从已读源行出发，离线查找其他章节的相关块。"""

import argparse
import json
import sys
from bisect import bisect_right
from operator import attrgetter

import numpy as np

from readfellow import app, library
from readfellow.cli import valid_collection_name
from readfellow.config import load_config


def other_chapters(search, query, book, seed_ordinal):
    top_k = 30
    while True:
        hits = search(query, top_k=top_k, progress=book.progress)
        seen = {seed_ordinal}
        blocks = []
        for hit in hits:
            pos = bisect_right(
                book.chapters, hit.line_start, key=attrgetter("line_start")
            )
            if not pos:
                continue
            ordinal = book.chapters[pos - 1].ordinal
            if ordinal in seen:
                continue
            seen.add(ordinal)
            blocks.append(
                {
                    "ordinal": ordinal,
                    "line_start": hit.line_start,
                    "line_end": hit.line_end,
                }
            )
            if len(blocks) == 3:
                return blocks
        if len(hits) < top_k:
            return blocks
        top_k *= 2


def bridge(book, line, toc):
    limits, values = library._limits(book.progress)
    row = book.store._db.execute(
        f"""SELECT chapter_ordinal AS ordinal, line_start, line_end, embedding
            FROM chunks WHERE ? BETWEEN line_start AND line_end {limits}
            ORDER BY chunk_index LIMIT 1""",
        [line, *values],
    ).fetchone()
    if row is None or row["ordinal"] is None:
        return {"line": line, "seed": None, "vector": [], "fts": [], "neighbors": []}

    seed = dict(row)
    vector = np.frombuffer(seed.pop("embedding"), dtype="<f4").tolist()
    ordinal = seed["ordinal"]
    _, lines = next(app._visible_chapters(book, line, (ordinal, ordinal), line))
    return {
        "line": line,
        "seed": seed,
        "vector": other_chapters(book.store.search_vector, vector, book, ordinal),
        "fts": other_chapters(book.store.search_fts, lines[-1], book, ordinal),
        "neighbors": [
            {"ordinal": c.ordinal, "title": c.title, "summary": c.summary or ""}
            for c in toc
            if abs(c.ordinal - ordinal) == 1
        ],
    }


def main():
    config = load_config()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("lines", type=int, nargs="+")
    parser.add_argument(
        "--collection",
        type=valid_collection_name,
        default=config.indexing.default_collection,
    )
    parser.add_argument("--max-line", type=int)
    args = parser.parse_args()
    progress = app.ProgressLimit(max_line=args.max_line)
    with app._read_collection(config, args.collection, progress) as book:
        toc = app.table_of_contents(config, args.collection, progress=progress).chapters
        for line in args.lines:
            result = bridge(book, line, toc)
            sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
