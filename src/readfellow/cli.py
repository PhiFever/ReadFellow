from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from itertools import batched, groupby
from pathlib import Path
from typing import get_args

from . import app
from .app import (
    AnalyzeProgress,
    ChannelStatus,
    IndexDocumentOptions,
    IndexProgressEvent,
    IndexReport,
    ProgressLimit,
    aliases,
    analyze,
    check_citations,
    collection_status,
    find_text,
    fts_search,
    hybrid_search,
    index_document,
    read_notes,
    read_passage,
    semantic_search,
    set_progress,
    show_progress,
    table_of_contents,
    timeline,
)
from .app import (
    fetch_chunk as fetch_chunk_workflow,
)
from .config import CONFIG_FILE, ReadFellowConfig, load_config
from .models import Evidence, MomentKind, ProgressFilter, QuoteStatus

CHAPTER_DETAIL_LIMIT = 150
READ_RANGE_FORMAT = "A[-B][,C[-D]...]"


def valid_collection_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_-]", "_", value.strip())
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    if len(normalized) < 2:
        raise argparse.ArgumentTypeError(
            "collection name must contain at least two letters, numbers, underscores, or hyphens"
        )
    return normalized


def build_parser(config: ReadFellowConfig) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="readfellow")
    parser.add_argument("--config", type=Path, default=CONFIG_FILE)
    parser.add_argument("--library-dir", type=Path, default=config.paths.library_dir)
    parser.add_argument("--ollama-url", default=config.ollama.base_url)
    parser.add_argument("--model", default=config.ollama.embedding_model)
    parser.add_argument("--keep-alive", default=config.ollama.keep_alive)

    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_collection(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--collection",
            type=valid_collection_name,
            default=config.indexing.default_collection,
        )

    index = subparsers.add_parser("index", help="chunk and index a UTF-8 text document")
    index.add_argument("source", type=Path)
    add_collection(index)
    index.add_argument("--chunk-chars", type=int, default=config.indexing.chunk_chars)
    index.add_argument(
        "--overlap-chars", type=int, default=config.indexing.overlap_chars
    )
    index.add_argument("--batch-size", type=int, default=config.indexing.batch_size)
    index.add_argument(
        "--limit", type=int, default=0, help="index only the first N chunks"
    )
    index.add_argument("--rebuild", action="store_true")
    index.add_argument(
        "--no-optimize",
        action="store_true",
        help="skip final FTS5 optimization",
    )

    search = subparsers.add_parser("search", help="semantic vector search")
    search.add_argument("query")
    add_collection(search)
    search.add_argument("--top-k", type=int, default=config.search.top_k)
    add_progress_args(search)

    fts = subparsers.add_parser(
        "fts", help="Chinese full-text search using jieba and SQLite FTS5"
    )
    fts.add_argument("query")
    add_collection(fts)
    fts.add_argument("--top-k", type=int, default=config.search.top_k)
    add_progress_args(fts)

    hybrid = subparsers.add_parser(
        "hybrid",
        help="fuse vector and FTS retrieval into one ranked evidence list",
    )
    hybrid.add_argument("query")
    add_collection(hybrid)
    hybrid.add_argument("--top-k", type=int, default=config.search.top_k)
    add_progress_args(hybrid)

    fetch = subparsers.add_parser("fetch", help="fetch one stored chunk by id")
    fetch.add_argument("chunk_id")
    add_collection(fetch)
    add_progress_args(fetch)

    status = subparsers.add_parser(
        "status",
        help="report what a collection holds and what a rebuild would do to it",
    )
    add_collection(status)

    progress = subparsers.add_parser(
        "progress", help="set or show saved reading progress"
    )
    actions = progress.add_subparsers(dest="action", required=True)
    set_cmd = actions.add_parser(
        "set",
        help="save the current reading boundary",
        description="Choose exactly one of chapter, --line N, or --all.",
    )
    selection = set_cmd.add_mutually_exclusive_group(required=True)
    selection.add_argument("chapter", nargs="?", help="in-book chapter N or V:N")
    selection.add_argument(
        "--line", type=int, metavar="N", help="read through source line N"
    )
    selection.add_argument(
        "--all", action="store_true", help="mark the whole book as read"
    )
    add_collection(set_cmd)
    add_collection(actions.add_parser("show", help="show the saved reading boundary"))

    toc = subparsers.add_parser("toc", help="list chapters within progress")
    read = subparsers.add_parser("read", help="read numbered source lines")
    cite = subparsers.add_parser("cite", help="check quotes and cited source lines")
    add_collection(cite)
    cite.add_argument("--file", type=Path, help="UTF-8 answer file (default: stdin)")
    cite.add_argument(
        "--min-chars", type=int, default=6, help="minimum fragment length (default 6)"
    )
    cite.add_argument("--json", action="store_true", help="print one JSON object")
    notes = subparsers.add_parser("notes", help="read chapter moments and identities")
    alias_cmd = subparsers.add_parser(
        "aliases", help="list confirmed aliases within progress"
    )
    alias_cmd.add_argument("name", help="character name to look up")
    timeline_cmd = subparsers.add_parser(
        "timeline", help="list a character's chapter moments"
    )
    timeline_cmd.add_argument("name", help="character name to look up")
    timeline_cmd.add_argument("--kind", choices=get_args(MomentKind))
    timeline_cmd.add_argument(
        "--min-importance", type=int, choices=range(1, 6), default=3
    )
    ranges = read.add_mutually_exclusive_group(required=True)
    ranges.add_argument(
        "--chapters",
        type=read_ranges,
        metavar=READ_RANGE_FORMAT,
        help="inclusive toc ordinals",
    )
    ranges.add_argument(
        "--lines",
        type=read_ranges,
        metavar=READ_RANGE_FORMAT,
        help="inclusive source lines",
    )
    find = subparsers.add_parser(
        "find", help="find lines containing an exact substring"
    )
    find.add_argument(
        "--aliases", action="store_true", help="include confirmed aliases"
    )
    find.add_argument("term", help="case-sensitive substring")
    analyze_cmd = subparsers.add_parser(
        "analyze", help="generate and cache summaries and chapter notes"
    )
    add_collection(analyze_cmd)
    for cmd in (analyze_cmd, find, toc, notes, timeline_cmd):
        cmd.add_argument(
            "--chapters",
            type=number_range,
            required=cmd is notes,
            metavar="A[-B]",
            help="inclusive toc ordinals",
        )
    find.add_argument(
        "--limit", type=int, default=50, help="maximum example lines (default 50)"
    )
    for cmd in (toc, read, find, notes, alias_cmd, timeline_cmd):
        add_collection(cmd)
        add_progress_args(cmd)
        cmd.add_argument("--json", action="store_true", help="print one JSON object")

    return parser


def number_range(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"(\d+)(?:-(\d+))?", value)
    if match:
        first, last = int(match[1]), int(match[2] or match[1])
        if 1 <= first <= last:
            return first, last
    raise argparse.ArgumentTypeError("expected N or A-B with 1 <= A <= B")


def read_ranges(value: str) -> list[tuple[int, int]]:
    try:
        return [number_range(part) for part in value.split(",")]
    except argparse.ArgumentTypeError:
        raise argparse.ArgumentTypeError(
            f"expected {READ_RANGE_FORMAT} without spaces, with 1 <= A <= B in each range"
        ) from None


def add_progress_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--max-chapter",
        type=str,
        help="read through this in-book chapter: N or VOLUME:N (such as 2:50)",
    )
    parser.add_argument(
        "--max-line",
        type=int,
        help="read through this source line",
    )
    parser.add_argument(
        "--max-chunk-index",
        type=int,
        help="limit reading to chunks through this zero-based index",
    )


def command_index(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    if not args.source.is_file():
        print(f"source file not found: {args.source}", file=sys.stderr)
        return 2

    result = index_document(
        config,
        args.source,
        args.collection,
        options=IndexDocumentOptions(
            chunk_chars=args.chunk_chars,
            overlap_chars=args.overlap_chars,
            batch_size=args.batch_size,
            limit=args.limit,
            rebuild=args.rebuild,
            optimize=not args.no_optimize,
        ),
        on_progress=print_index_progress,
    )
    print(
        f"done: collection={result.collection}, chunks={result.chunk_count}, "
        f"inserted={result.inserted}, skipped={result.skipped}"
    )
    return 0


def command_search(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    result = semantic_search(
        config,
        args.query,
        args.collection,
        top_k=args.top_k,
        progress=progress_limit_from_args(args),
    )
    print_progress(result.progress)
    print_evidence(result.evidence)
    return 0


def command_fts(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    result = fts_search(
        config,
        args.query,
        args.collection,
        top_k=args.top_k,
        progress=progress_limit_from_args(args),
    )
    print_progress(result.progress)
    print_evidence(result.evidence)
    return 0


def command_hybrid(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    result = hybrid_search(
        config,
        args.query,
        args.collection,
        top_k=args.top_k,
        progress=progress_limit_from_args(args),
    )
    print_progress(result.progress)
    print_channels(result.channels)
    print_evidence(result.evidence)
    return 0


def command_fetch(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    result = fetch_chunk_workflow(
        config,
        args.chunk_id,
        args.collection,
        progress=progress_limit_from_args(args),
    )
    if result.status == "not_found":
        print(f"chunk not found: {args.chunk_id}", file=sys.stderr)
        return 1
    if result.status == "outside_progress":
        print_progress(result.progress)
        print(
            f"chunk {args.chunk_id} is outside the configured reading progress",
            file=sys.stderr,
        )
        return 1

    if result.evidence is None:
        raise RuntimeError(f"fetch returned no evidence for {args.chunk_id}")
    print_progress(result.progress)
    print_evidence([result.evidence], full_text=True)
    return 0


def command_progress(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    if args.action == "set":
        state = set_progress(
            config, args.collection, chapter=args.chapter, line=args.line
        )
    else:
        state = show_progress(config, args.collection)
    boundary = (
        "all (whole book read)"
        if state.kind == "all"
        else f"{state.kind} {state.value} (through line {state.line_limit})"
    )
    print(f"progress: {boundary}\nset at: {state.set_at} UTC")
    return 0


def command_cite(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    answer = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
    result = check_citations(config, answer, args.collection, min_chars=args.min_chars)
    problems = [q for q in result.quotes if q.status not in ("ok", "skipped")]
    bad_ranges = [
        (citation.source_path, r)
        for citation in result.citations
        for r in citation.ranges
        if r.status in ("invalid", "outside_progress")
    ]
    if args.json:
        print(json.dumps(result.model_dump(), ensure_ascii=False))
    else:
        counts = Counter(q.status for q in result.quotes)
        summary = ", ".join(f"{counts[s]} {s}" for s in get_args(QuoteStatus))
        print(
            f"{len(result.quotes)} quotes: {summary}; "
            f"{len(result.citations)} citations, {len(bad_ranges)} range problems"
        )
        for quote in problems:
            text = re.sub(r"[\r\n\t]", " ", quote.text)
            if len(text) > 60:
                text = text[:60] + "…"
            if quote.status == "not_found":
                detail = ",".join(f"{a}-{b}" for a, b in quote.nearby_ranges) or "-"
            else:
                detail = "; ".join(
                    ",".join(map(str, lines)) for lines in quote.found_lines
                )
            print(f"{quote.status}\t{text}\t{detail}")
        for path, r in bad_ranges:
            print(f"{r.status}\t{path}\t{r.line_start}-{r.line_end}")
    return 3 if problems or bad_ranges else 0


def command_reading(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    progress = progress_limit_from_args(args)
    if args.command == "toc":
        result = table_of_contents(
            config, args.collection, chapters=args.chapters, progress=progress
        )
        if not args.json:
            compact = len(result.chapters) > CHAPTER_DETAIL_LIMIT
            if compact:
                first = result.chapters[0].ordinal
                print(
                    f"use --chapters {first}-{first + CHAPTER_DETAIL_LIMIT - 1} "
                    f"(at most {CHAPTER_DETAIL_LIMIT} chapters) for volume, chapter, "
                    "line range, character count and summary",
                    file=sys.stderr,
                )
            for c in result.chapters:
                partial = " (unfinished)" if c.partial else ""
                if compact:
                    print(f"{c.ordinal}\t{c.title}{partial}")
                    continue
                suffix = f"\t{c.summary}\t{','.join(c.tags)}" if c.summary else ""
                print(
                    f"{c.ordinal}\t{c.reference}\t{c.title}\t{c.line_start}-{c.line_end}\t{c.characters}{partial}{suffix}"
                )
    elif args.command == "read":
        result = read_passage(
            config,
            args.collection,
            chapters=args.chapters,
            lines=args.lines,
            progress=progress,
        )
        if result.clipped_at is not None:
            print(f"clipped to line {result.clipped_at}", file=sys.stderr)
        if not args.json:
            previous = None
            for row in result.lines:
                if previous is not None and row.number != previous + 1:
                    print("…")
                print(row.numbered())
                previous = row.number
    elif args.command == "aliases":
        result = aliases(config, args.name, args.collection, progress=progress)
        if not args.json:
            print(result.name if result.links else f"{result.name}: no aliases")
            for link in result.links:
                print(
                    f"{link.alias} = {link.name}\t{link.ordinal}\t{link.title}\t{link.citation().lstrip()}"
                )
    elif args.command == "timeline":
        result = timeline(
            config,
            args.name,
            args.collection,
            chapters=args.chapters,
            kind=args.kind,
            min_importance=args.min_importance,
            progress=progress,
        )
        if not args.json:
            heading = result.name
            if result.names:
                heading += " = " + "、".join(result.names)
            print(heading if result.moments else heading + ": no moments")
            for (ordinal, title), entries in groupby(
                result.moments, key=lambda m: (m.ordinal, m.title)
            ):
                print(f"{ordinal}\t{title}")
                for entry in entries:
                    print(entry.rendered())
            if result.next_chapters:
                first, last = result.next_chapters
                print(
                    f"{result.omitted} more not shown; use --chapters {first}-{last}",
                    file=sys.stderr,
                )
    elif args.command == "notes":
        result = read_notes(
            config, args.collection, chapters=args.chapters, progress=progress
        )
        if not args.json:
            for chapter in result.chapters:
                print(chapter.heading())
                if not chapter.moments and not chapter.identities:
                    print("no notes")
                for entry in [*chapter.moments, *chapter.identities]:
                    print(entry.rendered())
    else:
        result = find_text(
            config,
            args.term,
            args.collection,
            chapters=args.chapters,
            limit=args.limit,
            expand_aliases=args.aliases,
            progress=progress,
        )
        if not args.json:
            print(
                f"{result.total_lines} matching lines in {result.total_chapters} chapters"
            )
            if result.total_lines == 0:
                print(
                    "no line contains this exact text; find does not match synonyms or themes, "
                    "so search a name or a word the book itself uses",
                    file=sys.stderr,
                )
            for term in result.terms:
                print(f"{term.term}\t{term.lines}")
            if result.total_chapters > CHAPTER_DETAIL_LIMIT:
                first = result.chapters[0].ordinal
                for group in batched(result.chapters, 20):
                    print(" ".join(f"{c.ordinal}:{c.count}" for c in group))
                print(
                    f"chapters listed as ordinal:count; use --chapters {first}-{first + CHAPTER_DETAIL_LIMIT - 1} "
                    "for titles and summaries",
                    file=sys.stderr,
                )
            else:
                for chapter in result.chapters:
                    suffix = f"\t{chapter.summary}" if chapter.summary else ""
                    print(
                        f"{chapter.ordinal}\t{chapter.title}\t{chapter.count}{suffix}"
                    )
            shown_hits = result.hits if args.chapters is not None else []
            if result.plan:
                ordinals = {
                    ordinal
                    for part in result.plan
                    for ordinal in range(part.first_ordinal, part.last_ordinal + 1)
                }
                print(
                    f"reading plan: the {len(ordinals)} chapters with the most matching lines "
                    f"that fit in {app.PLAN_CHAR_LIMIT} characters, in book order"
                )
                for part in result.plan:
                    label = (
                        f"chapter {part.first_ordinal}"
                        if part.first_ordinal == part.last_ordinal
                        else f"chapters {part.first_ordinal}-{part.last_ordinal}"
                    )
                    print(
                        f"read --lines {part.line_start}-{part.line_end}\t{label}\t{part.chars} characters"
                    )
            for hit in shown_hits:
                print(f"{hit.number}\t{hit.ordinal}\t{hit.title}\t{hit.snippet}")
            omitted = result.total_lines - len(shown_hits)
            if omitted:
                if result.plan:
                    hint = "read the plan above in order before searching other terms"
                else:
                    first = (
                        shown_hits[-1].ordinal
                        if shown_hits
                        else result.chapters[0].ordinal
                    )
                    last = result.chapters[-1].ordinal
                    action = (
                        "to list them"
                        if args.chapters is None
                        else "or a larger --limit"
                    )
                    hint = f"use --chapters {first}-{last} {action}"
                print(
                    f"{omitted} matching lines not shown; {hint}",
                    file=sys.stderr,
                )
    if args.command in ("read", "notes") and result.truncated:
        hint = "narrow the range"
        if args.command == "read":
            ranges = ",".join(f"{first}-{last}" for first, last in result.next_lines)
            hint = f"continue with --lines {ranges}"
        print(f"{app.READ_CHAR_LIMIT} character limit reached; {hint}", file=sys.stderr)
    if args.json:
        print(json.dumps(result.model_dump(), ensure_ascii=False))
    elif result.progress:
        print(f"progress limit: {result.progress}", file=sys.stderr)
    return 0


def command_analyze(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    def progress(event: AnalyzeProgress) -> None:
        print(f"[{event.written}/{event.total}] {event.ordinal}", file=sys.stderr)

    result = analyze(
        config, args.collection, chapters=args.chapters, on_progress=progress
    )
    rounds = (
        ("summary", result.summary, "spoiler", result.spoiler),
        ("moments", result.moments, "hidden", result.hidden),
    )
    for kind, stats, label, count in rounds:
        print(
            f"{kind}  chapters {stats.chapters}  cached {stats.cached}  written {stats.written}  failed {len(stats.failures)}  {label} {count}"
        )
    links = result.links
    print(
        f"links  candidates {links.candidates}  cached {links.cached}  judged {links.judged}  failed {len(links.failures)}  accepted {links.accepted}"
    )
    for kind, stats, _, _ in rounds:
        for ordinal, reason in sorted(stats.failures.items()):
            print(f"{kind}\t{ordinal}\t{reason}")
    for ordinal, reason in sorted(links.failures):
        print(f"links\t{ordinal}\t{reason}")
    return int(
        bool(result.summary.failures or result.moments.failures or links.failures)
    )


def command_status(args: argparse.Namespace, config: ReadFellowConfig) -> int:
    status = collection_status(config, args.collection)
    manifest = status.manifest
    print(f"collection:  {status.collection}")
    print(f"source:      {manifest.source_path}")
    print(
        f"chunks:      {manifest.chunk_count} @ {manifest.chunk_chars} chars, "
        f"overlap {manifest.overlap_chars}"
    )
    print(f"chapters:    {status.chapter_count}")
    print(f"embedding:   {manifest.model}, dim {manifest.embedding_dimension}")
    if status.summaries is None:
        print("summaries: none")
    else:
        count, spoilers = status.summaries
        print(
            f"summaries: {count}/{status.chapter_count}, pending {status.chapter_count - count}, spoiler {spoilers}"
        )
    moments = status.moments
    if moments is None:
        print("moments: none")
    else:
        print(
            f"moments: {moments.chapters}/{status.chapter_count}, pending {status.chapter_count - moments.chapters}, hidden {moments.hidden}, unanchored {moments.unanchored}, name-rejected {moments.name_rejected}"
        )
    if status.links is None:
        print("links: none")
    else:
        candidates, accepted = status.links
        print(f"links: candidates {candidates}, accepted {accepted}")
    if status.source_error is not None:
        print(f"  ⚠ {status.source_error}")

    print()
    print_index_status(status.index)
    return 0


def print_index_status(report: IndexReport) -> None:
    counts = f"{report.stored_doc_count}/{report.expected_doc_count} docs"
    print(f"index:       {counts}")
    if report.stored_doc_count < report.expected_doc_count:
        print(
            "  ⚠ the collection holds less than the metadata promises; "
            "re-run index to finish it"
        )


def print_index_progress(event: IndexProgressEvent) -> None:
    if event.stage == "probe":
        print(f"probing embedding dimension with {event.model} ...", flush=True)
        return
    if event.stage == "optimize":
        print("optimizing collection ...", flush=True)
        return
    if event.stage == "batch" and event.skipped_existing:
        print(
            f"[{event.processed:>5}/{event.total}] skipped existing chunks",
            flush=True,
        )
        return
    if event.stage == "batch":
        print(
            f"[{event.processed:>5}/{event.total}] indexed {event.inserted}, "
            f"skipped {event.skipped}, {event.rate:.2f} chunks/s",
            flush=True,
        )


def print_evidence(items: list[Evidence], *, full_text: bool = False) -> None:
    if not items:
        print("no results")
        return
    for index, evidence in enumerate(items, start=1):
        chapter = evidence.chapter or "(no chapter)"
        score = f" score={evidence.score:.6f}" if evidence.score is not None else ""
        print(
            f"\n[{index}] id={evidence.chunk_id}{score} "
            f"{evidence.source_path}:{evidence.line_start}-{evidence.line_end}"
        )
        if evidence.matches:
            print(
                "matched: "
                + ", ".join(f"{match.mode}#{match.rank}" for match in evidence.matches)
            )
        print(f"chapter: {chapter}")
        text = evidence.text.rstrip()
        if not full_text:
            text = re.sub(r"\s+", " ", text)[:260]
        print(text)


def progress_limit_from_args(args: argparse.Namespace) -> ProgressLimit:
    return ProgressLimit(
        max_chapter=getattr(args, "max_chapter", None),
        max_line=getattr(args, "max_line", None),
        max_chunk_index=getattr(args, "max_chunk_index", None),
    )


def print_progress(progress: ProgressFilter) -> None:
    if progress.description:
        print(f"progress limit: {progress.description}", file=sys.stderr)


def print_channels(channels: list[ChannelStatus]) -> None:
    parts = [f"{channel.mode}={channel.candidates}" for channel in channels]
    print("channels: " + ", ".join(parts), file=sys.stderr)


def config_path_from_argv(argv: list[str] | None) -> Path:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--config", type=Path, default=CONFIG_FILE)
    args, _ = parser.parse_known_args(argv)
    return args.config


def apply_global_overrides(
    config: ReadFellowConfig,
    args: argparse.Namespace,
) -> ReadFellowConfig:
    effective = config.model_copy(deep=True)
    effective.paths.library_dir = args.library_dir
    effective.ollama.base_url = args.ollama_url
    effective.ollama.embedding_model = args.model
    effective.ollama.keep_alive = args.keep_alive
    return effective


def main(argv: list[str] | None = None) -> int:
    config_path = config_path_from_argv(argv)
    try:
        config = load_config(config_path, missing_ok=config_path == CONFIG_FILE)
    except Exception as exc:  # noqa: BLE001
        print(f"error loading config: {exc}", file=sys.stderr)
        return 1

    parser = build_parser(config)
    args = parser.parse_args(argv)
    config = apply_global_overrides(config, args)
    try:
        if args.command == "analyze":
            return command_analyze(args, config)
        if args.command == "progress":
            return command_progress(args, config)
        if args.command == "cite":
            return command_cite(args, config)
        if args.command in ("toc", "read", "find", "notes", "aliases", "timeline"):
            return command_reading(args, config)
        if args.command == "index":
            return command_index(args, config)
        if args.command == "search":
            return command_search(args, config)
        if args.command == "fts":
            return command_fts(args, config)
        if args.command == "hybrid":
            return command_hybrid(args, config)
        if args.command == "fetch":
            return command_fetch(args, config)
        if args.command == "status":
            return command_status(args, config)
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
