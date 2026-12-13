"""只用于阅读实验。两种全书 find 的展示方式共用产品的查找和进度检查。"""

import sys
from bisect import bisect_left, bisect_right

from readfellow import app, cli
from readfellow.config import load_config

RADIUS = 20


def windows(numbers):
    def density(n):
        return bisect_right(numbers, n + RADIUS) - bisect_left(numbers, n - RADIUS)

    ranges = []
    for n in (numbers[0], max(numbers, key=density), numbers[-1]):
        start, end = max(1, n - RADIUS), n + RADIUS
        if ranges and start <= ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], end)
        else:
            ranges.append((start, end))
    return ranges


def main(view, argv):
    config = load_config()
    args = cli.build_parser(config).parse_args(argv)
    if args.command != "find":
        raise ValueError("expected find")
    if args.chapters or args.json or args.aliases or args.limit <= 0:
        return cli.command_reading(args, config)
    progress = cli.progress_limit_from_args(args)
    result = app.find_text(
        config, args.term, args.collection, limit=sys.maxsize, progress=progress
    )
    if not result.hits:
        return cli.command_reading(args, config)
    write = sys.stdout.write
    write(f"{result.total_lines} matching lines in {result.total_chapters} chapters\n")
    if view == "windows":
        for start, end in windows([h.number for h in result.hits]):
            passage = app.read_passage(
                config, args.collection, lines=(start, end), progress=progress
            )
            write(f"原文 {start}-{passage.lines[-1].number}\n")
            for row in passage.lines:
                write(row.numbered() + "\n")
        write("目录序号:命中行数\n")
        write(" ".join(f"{c.ordinal}:{c.count}" for c in result.chapters) + "\n")
    else:
        first = {}
        for hit in result.hits:
            first.setdefault(hit.ordinal, hit)
        write("目录序号、标题、命中行数、摘要。每章最多附一条原文片段。\n")
        for i, chapter in enumerate(result.chapters):
            write(
                f"{chapter.ordinal}\t{chapter.title}\t{chapter.count}\t{chapter.summary or ''}\n"
            )
            if i < args.limit:
                hit = first[chapter.ordinal]
                write(f"{hit.number}\t{hit.ordinal}\t{hit.title}\t{hit.snippet}\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1], sys.argv[2:]))
    except ValueError as exc:
        sys.exit(str(exc))
