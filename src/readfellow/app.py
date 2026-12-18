from __future__ import annotations

import re
import time
import unicodedata
from bisect import bisect_right
from collections import defaultdict, deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import cache
from pathlib import Path, PureWindowsPath
from typing import Any, Literal

from . import analysis
from .chunking import (
    CHUNKER_VERSION,
    chunk_document,
    read_chapters,
    sha256_file,
    sha256_text,
)
from .config import ReadFellowConfig
from .derivation import JsonGenerator, generate_with_retry
from .library import SqliteChunkStore
from .models import (
    AliasEntry,
    AliasesResult,
    ChapterBoundary,
    ChapterHits,
    ChapterMoments,
    ChapterSummary,
    CheckedQuote,
    Citation,
    CitationRange,
    CitationResult,
    DerivationSettings,
    Evidence,
    EvidenceMatch,
    FindResult,
    IdentityEntry,
    IdentityLink,
    IndexManifest,
    LineHit,
    LinkDecision,
    LinkEvidence,
    LinkSource,
    Moment,
    MomentEntry,
    MomentKind,
    NoteConfig,
    NotesChapter,
    NotesResult,
    PlanRead,
    ProgressFilter,
    QuoteStatus,
    ReaderState,
    ReadLine,
    ReadResult,
    TermCount,
    TimelineMoment,
    TimelineResult,
    TocEntry,
    TocResult,
)
from .ollama import OllamaEmbedder
from .openai_compat import GenerationRejected, OpenAICompatGenerator
from .progress import AmbiguousChapter, build_progress_filter, line_limit_for_chapter

RRF_K = 60
FAN_OUT_MULTIPLIER = 10
READ_CHAR_LIMIT = 12000
PLAN_CHAR_LIMIT = 32000
PLAN_MIN_HITS = 5
TIMELINE_LIMIT = 40
ChannelMode = Literal["vector", "fts"]


@dataclass(frozen=True)
class ProgressLimit:
    max_chapter: str | None = None
    max_line: int | None = None
    max_chunk_index: int | None = None


@dataclass(frozen=True)
class IndexDocumentOptions:
    chunk_chars: int | None = None
    overlap_chars: int | None = None
    batch_size: int | None = None
    limit: int = 0
    rebuild: bool = False
    optimize: bool = True


@dataclass(frozen=True)
class IndexProgressEvent:
    stage: str
    model: str = ""
    processed: int = 0
    total: int = 0
    inserted: int = 0
    skipped: int = 0
    rate: float = 0.0
    skipped_existing: bool = False


@dataclass(frozen=True)
class IndexDocumentResult:
    collection: str
    chunk_count: int
    inserted: int
    skipped: int
    collection_path: Path


@dataclass(frozen=True)
class SearchResult:
    progress: ProgressFilter
    evidence: list[Evidence]


@dataclass(frozen=True)
class FetchChunkResult:
    progress: ProgressFilter
    status: Literal["found", "not_found", "outside_progress"]
    evidence: Evidence | None


@dataclass(frozen=True)
class ChannelStatus:
    mode: ChannelMode
    candidates: int


@dataclass(frozen=True)
class HybridSearchResult:
    progress: ProgressFilter
    channels: list[ChannelStatus]
    evidence: list[Evidence]


@dataclass(frozen=True)
class IndexReport:
    expected_doc_count: int
    stored_doc_count: int

    @property
    def is_complete(self) -> bool:
        return self.stored_doc_count == self.expected_doc_count


@dataclass(frozen=True)
class MomentCounts:
    chapters: int
    hidden: int
    unanchored: int
    name_rejected: int


@dataclass(frozen=True)
class CollectionStatus:
    collection: str
    manifest: IndexManifest
    chapter_count: int
    source_error: str | None
    index: IndexReport
    summaries: tuple[int, int] | None
    moments: MomentCounts | None
    links: tuple[int, int] | None


def _library_path(config: ReadFellowConfig, collection: str) -> Path:
    return config.paths.library_dir / f"{collection}.db"


def index_document(
    config: ReadFellowConfig,
    source: Path,
    collection: str,
    *,
    options: IndexDocumentOptions | None = None,
    on_progress: Callable[[IndexProgressEvent], None] | None = None,
) -> IndexDocumentResult:
    options = options or IndexDocumentOptions()
    chunk_chars = options.chunk_chars or config.indexing.chunk_chars
    overlap_chars = (
        config.indexing.overlap_chars
        if options.overlap_chars is None
        else options.overlap_chars
    )
    batch_size = options.batch_size or config.indexing.batch_size

    relative_source = _relative_source_path(source)
    chunks = chunk_document(
        source,
        source_path=relative_source,
        target_chars=chunk_chars,
        overlap_chars=overlap_chars,
    )
    if options.limit:
        chunks = chunks[: options.limit]
    if not chunks:
        raise ValueError("no chunks produced")

    chapters = read_chapters(source)
    embedder = OllamaEmbedder(
        base_url=config.ollama.base_url,
        model=config.ollama.embedding_model,
        keep_alive=config.ollama.keep_alive,
    )
    _emit(
        on_progress,
        IndexProgressEvent(stage="probe", model=config.ollama.embedding_model),
    )
    probe_vector = embedder.embed_one("embedding dimension probe")
    dimension = len(probe_vector)

    path = _library_path(config, collection)
    with SqliteChunkStore.open(path, write=True, rebuild=options.rebuild) as store:
        manifest = IndexManifest(
            source_hash=chunks[0].source_hash,
            source_path=relative_source,
            model=config.ollama.embedding_model,
            embedding_dimension=dimension,
            chunk_count=len(chunks),
            chunk_chars=chunk_chars,
            overlap_chars=overlap_chars,
            chunker_version=CHUNKER_VERSION,
        )
        store.prepare(manifest, chapters)

        start = time.monotonic()
        inserted = 0
        skipped = 0
        for offset in range(0, len(chunks), batch_size):
            batch = chunks[offset : offset + batch_size]
            outcome = store.upsert(
                batch,
                model=config.ollama.embedding_model,
                embed=embedder.embed,
            )
            inserted += outcome.written
            skipped += outcome.skipped
            elapsed = time.monotonic() - start
            _emit(
                on_progress,
                IndexProgressEvent(
                    stage="batch",
                    processed=offset + len(batch),
                    total=len(chunks),
                    inserted=inserted,
                    skipped=skipped,
                    rate=inserted / elapsed if elapsed else 0,
                    skipped_existing=outcome.written == 0,
                ),
            )

        if options.optimize:
            _emit(on_progress, IndexProgressEvent(stage="optimize"))
        store.commit(optimize=options.optimize)
        return IndexDocumentResult(
            collection=collection,
            chunk_count=len(chunks),
            inserted=inserted,
            skipped=skipped,
            collection_path=path,
        )


@dataclass(frozen=True)
class _Book:
    store: SqliteChunkStore
    manifest: IndexManifest
    chapters: list[ChapterBoundary]
    source_error: str | None


@contextmanager
def _open_book(
    config: ReadFellowConfig,
    collection: str,
    *,
    report_errors: bool = False,
    write: bool = False,
) -> Iterator[_Book]:
    path = _library_path(config, collection)
    if write and not path.is_file():
        raise FileNotFoundError(
            f"collection does not exist: {path}; run the index command first"
        )
    with SqliteChunkStore.open(path, write=write) as store:
        manifest = store.manifest()
        if manifest is None:
            raise RuntimeError(
                f"collection has no book: {path}; run the index command first"
            )
        chapters = store.chapters()
        error = None
        source = Path(manifest.source_path)
        if manifest.chunker_version != CHUNKER_VERSION:
            error = (
                f"chunk metadata was produced by chunker version {manifest.chunker_version} "
                f"(current {CHUNKER_VERSION}); run index --rebuild"
            )
        else:
            try:
                current_hash = sha256_file(source)
            except FileNotFoundError:
                pass
            except OSError as exc:
                if not report_errors:
                    raise
                error = str(exc)
            else:
                if current_hash != manifest.source_hash:
                    error = "chunk metadata is stale (source file hash changed); run index --rebuild"
        if error and not report_errors:
            raise RuntimeError(error)
        yield _Book(store, manifest, chapters, error)


def set_progress(
    config: ReadFellowConfig,
    collection: str,
    *,
    chapter: str | None = None,
    line: int | None = None,
) -> ReaderState:
    if chapter is not None and line is not None:
        raise ValueError("choose one progress limit")
    with _open_book(config, collection, write=True) as book:
        limit = build_progress_filter(
            chapters=book.chapters,
            source=book.manifest.source_path,
            max_chapter=chapter,
            max_line=line,
        )
        kind = (
            "chapter" if chapter is not None else "line" if line is not None else "all"
        )
        value = str(line) if line is not None else chapter
        return book.store.save_progress(
            kind, value, limit.max_line_end, book.manifest.source_hash
        )


def _current_progress(book: _Book) -> ReaderState:
    state = book.store.reader_state()
    if state is None:
        raise ValueError("reading progress is unset; run progress set")
    if state.source_hash != book.manifest.source_hash:
        raise ValueError("reading progress is stale; run progress set again")
    return state


def show_progress(config: ReadFellowConfig, collection: str) -> ReaderState:
    with _open_book(config, collection) as book:
        return _current_progress(book)


@dataclass(frozen=True)
class _IndexedBook(_Book):
    progress: ProgressFilter

    def chapter_line_limit(self) -> int | None:
        end = self.progress.max_line_end
        if self.progress.max_chunk_index is not None:
            chunk_end = self.store.chunk_line_limit(self.progress.max_chunk_index)
            return chunk_end if end is None else min(end, chunk_end)
        return end


@contextmanager
def _read_collection(
    config: ReadFellowConfig, collection: str, progress: ProgressLimit | None = None
) -> Iterator[_IndexedBook]:
    with _open_book(config, collection) as book:
        state = _current_progress(book)
        request = progress or ProgressLimit()
        chapters = book.chapters
        if request.max_line is None and request.max_chapter is None:
            request = replace(
                request,
                max_chapter=state.value if state.kind == "chapter" else None,
                max_line=state.line_limit if state.kind == "line" else None,
            )
        elif state.line_limit is not None:
            message = "requested limit exceeds saved progress; use progress set to read further"
            if request.max_line is not None and request.max_line > state.line_limit:
                raise ValueError(message)
            if request.max_chapter is not None:
                # Resolve against the whole book, but keep later titles out of diagnostics.
                try:
                    chapter_limit, _ = line_limit_for_chapter(
                        chapters, request.max_chapter, source=book.manifest.source_path
                    )
                except AmbiguousChapter as exc:
                    if any(c.line_end > state.line_limit for c in exc.candidates):
                        raise ValueError(
                            "chapter is ambiguous; use --max-line within saved progress"
                        ) from None
                    raise
                if chapter_limit > state.line_limit:
                    raise ValueError(message)
        limit = build_progress_filter(
            chapters=chapters, source=book.manifest.source_path, **asdict(request)
        )
        yield _IndexedBook(
            book.store, book.manifest, chapters, book.source_error, limit
        )


def _visible_chapters(
    book: _IndexedBook,
    end: int | None,
    ordinals: tuple[int, int] | None = None,
    start: int = 1,
) -> Iterator[tuple[ChapterBoundary, list[str]]]:
    for chapter in book.store.chapter_texts(end, ordinals, start):
        assert chapter.text is not None
        lines = chapter.text.splitlines()
        if end is not None:
            lines = lines[: end - chapter.line_start + 1]
        yield chapter, lines


def table_of_contents(
    config: ReadFellowConfig,
    collection: str,
    *,
    chapters: tuple[int, int] | None = None,
    progress: ProgressLimit | None = None,
) -> TocResult:
    with _read_collection(config, collection, progress) as book:
        entries = []
        cap = book.chapter_line_limit()
        notes = book.store.notes(
            ChapterSummary, ordinals=chapters, visible_only=True, end=cap
        )
        for chapter, lines in _visible_chapters(book, cap, chapters):
            note = notes.get(chapter.content_hash)
            end = chapter.line_start + len(lines) - 1
            entries.append(
                TocEntry(
                    ordinal=chapter.ordinal,
                    reference=chapter.reference,
                    title=chapter.title,
                    line_start=chapter.line_start,
                    line_end=end,
                    characters=sum(len("".join(line.split())) for line in lines),
                    partial=end < chapter.line_end,
                    summary=note.summary if note and end >= chapter.line_end else None,
                    tags=note.tags if note and end >= chapter.line_end else [],
                )
            )
        return TocResult(progress=book.progress.description, chapters=entries)


def read_passage(
    config: ReadFellowConfig,
    collection: str,
    *,
    chapters: list[tuple[int, int]] | None = None,
    lines: list[tuple[int, int]] | tuple[int, int] | None = None,
    progress: ProgressLimit | None = None,
) -> ReadResult:
    if (chapters is None) == (lines is None):
        raise ValueError("choose --chapters or --lines")
    with _read_collection(config, collection, progress) as book:
        if lines is None:
            assert chapters is not None
            lines = []
            for first, last in chapters:
                selected = [c for c in book.chapters if first <= c.ordinal <= last]
                if not selected:
                    raise ValueError("no chapters in requested range")
                lines.append((selected[0].line_start, selected[-1].line_end))
        elif isinstance(lines, tuple):
            lines = [lines]

        ranges: list[tuple[int, int]] = []
        for first, last in sorted(lines):
            if ranges and first <= ranges[-1][1] + 1:
                start, end = ranges[-1]
                ranges[-1] = (start, max(end, last))
            else:
                ranges.append((first, last))

        cap = book.chapter_line_limit()
        clipped_at = None
        if cap is not None and ranges and ranges[-1][1] > cap:
            clipped_at = cap
            ranges = [(a, min(b, cap)) for a, b in ranges if a <= cap]
        if not ranges:
            raise ValueError("requested range is outside reading progress")
        result = ReadResult(
            progress=book.progress.description,
            lines=[],
            clipped_at=clipped_at,
            truncated=False,
        )
        remaining = READ_CHAR_LIMIT
        for i, (first, end) in enumerate(ranges):
            for chapter, texts in _visible_chapters(book, end, start=first):
                for number, text in enumerate(texts, chapter.line_start):
                    if number < first:
                        continue
                    row = ReadLine(number=number, text=text)
                    size = row.output_chars()
                    if size > remaining:
                        room = remaining - (size - len(text))
                        if room >= 0:
                            result.lines.append(
                                ReadLine(number=number, text=text[:room])
                            )
                        result.truncated = True
                        result.next_lines = [(number, end), *ranges[i + 1 :]]
                        return result
                    result.lines.append(row)
                    remaining -= size
        if not result.lines:
            raise ValueError("no chapter text in requested range")
        return result


def _visible_notes(
    book: _IndexedBook, chapters: tuple[int, int] | None
) -> Iterator[tuple[ChapterBoundary, ChapterMoments | None]]:
    cap = book.chapter_line_limit()
    notes = book.store.notes(
        ChapterMoments, ordinals=chapters, visible_only=True, end=cap
    )
    for c in book.chapters:
        if chapters and not chapters[0] <= c.ordinal <= chapters[1]:
            continue
        if cap is not None and c.line_end > cap:
            continue
        yield c, notes.get(c.content_hash)


def _note_entries(
    chapter: ChapterBoundary, note: ChapterMoments, source_path: str
) -> Iterator[MomentEntry | IdentityEntry]:
    for item in [*note.moments, *note.identities]:
        if isinstance(item, Moment) and item.hidden:
            continue
        fields = item.model_dump(exclude={"hidden"})
        fields.update(
            source_path=source_path,
            line_start=chapter.line_start + item.line_start - 1,
            line_end=chapter.line_start + item.line_end - 1,
        )
        if isinstance(item, Moment):
            yield MomentEntry(**fields)
        else:
            yield IdentityEntry(**fields)


def read_notes(
    config: ReadFellowConfig,
    collection: str,
    *,
    chapters: tuple[int, int],
    progress: ProgressLimit | None = None,
) -> NotesResult:
    with _read_collection(config, collection, progress) as book:
        result = NotesResult(
            progress=book.progress.description, chapters=[], truncated=False
        )
        remaining = READ_CHAR_LIMIT
        for c, note in _visible_notes(book, chapters):
            chapter = NotesChapter(
                ordinal=c.ordinal,
                reference=c.reference,
                title=c.title,
                line_start=c.line_start,
                line_end=c.line_end,
                moments=[],
                identities=[],
            )
            items = (
                list(_note_entries(c, note, book.manifest.source_path)) if note else []
            )
            size = len(chapter.heading()) + 1 + (0 if items else len("no notes\n"))
            if size > remaining:
                result.truncated = True
                break
            remaining -= size
            for entry in items:
                size = len(entry.rendered()) + 1
                if size > remaining:
                    result.truncated = True
                    break
                remaining -= size
                if isinstance(entry, MomentEntry):
                    chapter.moments.append(entry)
                else:
                    chapter.identities.append(entry)
            if not items or chapter.moments or chapter.identities:
                result.chapters.append(chapter)
            if result.truncated:
                break
        return result


def _alias_component(
    book: _IndexedBook, name: str
) -> tuple[set[str], list[IdentityLink]]:
    neighbors = defaultdict(set)
    earliest = {}
    for link in book.store.visible_links(book.chapter_line_limit()):
        neighbors[link.alias].add(link.name)
        neighbors[link.name].add(link.alias)
        earliest.setdefault(frozenset((link.alias, link.name)), link)

    seen = {name}
    queue = deque([name])
    while queue:
        new = neighbors[queue.popleft()] - seen
        seen.update(new)
        queue.extend(new)

    return seen, [link for link in earliest.values() if link.alias in seen]


def aliases(
    config: ReadFellowConfig,
    name: str,
    collection: str,
    *,
    progress: ProgressLimit | None = None,
) -> AliasesResult:
    name = name.strip()
    with _read_collection(config, collection, progress) as book:
        chapters = {chapter.ordinal: chapter for chapter in book.chapters}
        _, links = _alias_component(book, name)
        return AliasesResult(
            progress=book.progress.description,
            name=name,
            links=[
                AliasEntry(
                    **link.model_dump(
                        exclude={"source", "content_hash", "same", "reason"}
                    ),
                    title=chapters[link.ordinal].title,
                    source_path=book.manifest.source_path,
                )
                for link in links
            ],
        )


def timeline(
    config: ReadFellowConfig,
    name: str,
    collection: str,
    *,
    kind: MomentKind | None = None,
    min_importance: int = 3,
    chapters: tuple[int, int] | None = None,
    progress: ProgressLimit | None = None,
) -> TimelineResult:
    if not 1 <= min_importance <= 5:
        raise ValueError("min_importance must be between 1 and 5")
    name = name.strip()
    with _read_collection(config, collection, progress) as book:
        names, _ = _alias_component(book, name)
        moments = []
        omitted = 0
        next_chapters = None
        for chapter, note in _visible_notes(book, chapters):
            if not note:
                continue
            entries = _note_entries(chapter, note, book.manifest.source_path)
            for entry in sorted(
                (e for e in entries if isinstance(e, MomentEntry)),
                key=lambda m: m.line_start,
            ):
                if (
                    entry.importance < min_importance
                    or (kind and kind != entry.kind)
                    or names.isdisjoint(entry.characters)
                ):
                    continue
                if len(moments) == TIMELINE_LIMIT:
                    omitted += 1
                    first = next_chapters[0] if next_chapters else chapter.ordinal
                    next_chapters = (first, chapter.ordinal)
                else:
                    moments.append(
                        TimelineMoment(
                            **entry.model_dump(),
                            ordinal=chapter.ordinal,
                            title=chapter.title,
                        )
                    )
        return TimelineResult(
            progress=book.progress.description,
            name=name,
            names=sorted(names - {name}),
            moments=moments,
            omitted=omitted,
            next_chapters=next_chapters,
        )


@dataclass
class _PlanCandidate:
    count: int
    chars: int
    parts: list[PlanRead]


def _reading_plan(candidates: list[_PlanCandidate]) -> list[PlanRead]:
    remaining = PLAN_CHAR_LIMIT
    selected = []
    for chapter in sorted(
        candidates, key=lambda c: (-c.count, c.parts[0].first_ordinal)
    ):
        if chapter.chars <= remaining:
            selected.extend(chapter.parts)
            remaining -= chapter.chars

    plan: list[PlanRead] = []
    for part in sorted(selected, key=lambda p: p.line_start):
        if (
            plan
            and plan[-1].line_end + 1 == part.line_start
            and plan[-1].chars + part.chars <= READ_CHAR_LIMIT
        ):
            previous = plan[-1]
            previous.line_end = part.line_end
            previous.last_ordinal = part.last_ordinal
            previous.chars += part.chars
        else:
            plan.append(part)
    return plan


_LINE_RANGE = r"\d+(?:[ \t]*-[ \t]*\d+)?"
_RANGE_SEPARATOR = r"[ \t]*[,，、;；][ \t]*"
_PATH_CHAR = r"[\w./\\·-]"
_CITATION = re.compile(
    rf"(?<!{_PATH_CHAR})(?P<path>(?:[A-Za-z]:)?{_PATH_CHAR}+\.txt)[:：][ \t]*"
    rf"(?P<ranges>{_LINE_RANGE}(?:{_RANGE_SEPARATOR}{_LINE_RANGE})*)"
)
_QUOTE_PAIRS = {"“": "”", "「": "」", "『": "』"}


def _bare_text(text: str) -> str:
    return "".join(
        char
        for char in text
        if not char.isspace() and not unicodedata.category(char).startswith("P")
    )


def _parse_citations(
    answer: str, filename: str, end: int
) -> Iterator[tuple[int, Citation]]:
    for match in _CITATION.finditer(answer):
        path = match["path"]
        local = PureWindowsPath(path).name == filename
        ranges = []
        for part in re.split(_RANGE_SEPARATOR, match["ranges"]):
            first, _, last = part.partition("-")
            start, stop = int(first), int(last or first)
            if not local:
                status = "other_source"
            elif start > stop:
                status = "invalid"
            elif stop > end:
                status = "outside_progress"
            else:
                status = "ok"
            ranges.append(CitationRange(line_start=start, line_end=stop, status=status))
        yield match.start(), Citation(source_path=path, ranges=ranges)


def _quote_spans(answer: str) -> Iterator[tuple[int, str]]:
    closing = []
    for index, char in enumerate(answer):
        if char in _QUOTE_PAIRS:
            if not closing:
                start = index + 1
            closing.append(_QUOTE_PAIRS[char])
        elif closing and char == closing[-1]:
            closing.pop()
            if not closing:
                yield index + 1, answer[start:index]


def _quote_status(
    hits: list[list[int]],
    nearby: list[tuple[int, int]],
    all_ranges: list[tuple[int, int]],
) -> QuoteStatus:
    def covered(ranges: list[tuple[int, int]]) -> bool:
        return all(
            any(first <= line <= last for line in lines for first, last in ranges)
            for lines in hits
        )

    if not hits:
        return "skipped"
    if not all(hits):
        return "not_found"
    if covered(nearby):
        return "ok"
    if covered(all_ranges):
        return "other_citation"
    return "uncited"


def check_citations(
    config: ReadFellowConfig, answer: str, collection: str, *, min_chars: int = 6
) -> CitationResult:
    if min_chars < 1:
        raise ValueError("--min-chars must be positive")
    with _read_collection(config, collection) as book:
        cap = book.chapter_line_limit()
        end = book.chapters[-1].line_end if book.chapters else 0
        if cap is not None:
            end = min(end, cap)
        filename = PureWindowsPath(book.manifest.source_path).name
        result = CitationResult(
            progress=book.progress.description, quotes=[], citations=[]
        )
        local = {}
        for position, citation in _parse_citations(answer, filename, end):
            result.citations.append(citation)
            if citation.ranges[0].status != "other_source":
                local[position] = [(r.line_start, r.line_end) for r in citation.ranges]
        all_ranges = list(
            dict.fromkeys(pair for ranges in local.values() for pair in ranges)
        )

        quotes = []
        matches: dict[str, list[int]] = {}
        for after, text in _quote_spans(answer):
            parts = (_bare_text(part) for part in text.split("…"))
            fragments = [part for part in parts if len(part) >= min_chars]
            quotes.append((after, text, fragments))
            for fragment in fragments:
                matches[fragment] = []

        if matches:
            for chapter, lines in _visible_chapters(book, cap):
                for number, line in enumerate(lines, chapter.line_start):
                    bare = _bare_text(line)
                    for fragment, found in matches.items():
                        if fragment in bare:
                            found.append(number)

        for after, text, fragments in quotes:
            position = next((p for p in local if p >= after), None)
            nearby = all_ranges
            if position is not None and not re.search(
                r"\n\s*\n", answer[after:position]
            ):
                nearby = local[position]
            hits = [matches[part] for part in fragments]
            result.quotes.append(
                CheckedQuote(
                    text=text,
                    fragments=fragments,
                    status=_quote_status(hits, nearby, all_ranges),
                    nearby_ranges=nearby,
                    found_lines=[lines[:5] for lines in hits],
                )
            )
        return result


def find_text(
    config: ReadFellowConfig,
    query: str,
    collection: str,
    *,
    chapters: tuple[int, int] | None = None,
    expand_aliases: bool = False,
    limit: int = 50,
    progress: ProgressLimit | None = None,
) -> FindResult:
    if expand_aliases:
        query = query.strip()
    if not query or limit < 0:
        raise ValueError("find requires a nonempty term and a nonnegative limit")
    with _read_collection(config, collection, progress) as book:
        terms = [query]
        if expand_aliases:
            names, _ = _alias_component(book, query)
            terms.extend(sorted(names - {query}))
        term_counts = dict.fromkeys(terms, 0)
        counts = []
        candidates = []
        hits = []
        cap = book.chapter_line_limit()
        notes = book.store.notes(
            ChapterSummary, ordinals=chapters, visible_only=True, end=cap
        )
        for chapter, texts in _visible_chapters(book, cap, chapters):
            count = 0
            chapter_chars = 0
            parts: list[PlanRead] = []
            for number, text in enumerate(texts, chapter.line_start):
                if chapters is None:
                    size = ReadLine(number=number, text=text).output_chars()
                    chapter_chars += size
                    if not parts or parts[-1].chars + size > READ_CHAR_LIMIT:
                        parts.append(
                            PlanRead(
                                line_start=number,
                                line_end=number,
                                first_ordinal=chapter.ordinal,
                                last_ordinal=chapter.ordinal,
                                chars=size,
                            )
                        )
                    else:
                        parts[-1].line_end = number
                        parts[-1].chars += size
                earliest = None
                for term in terms:
                    offset = text.find(term)
                    if offset >= 0:
                        term_counts[term] += 1
                        if earliest is None or offset < earliest[0]:
                            earliest = (offset, term)
                if earliest is None:
                    continue
                count += 1
                if len(hits) < limit:
                    offset, matched = earliest
                    hits.append(
                        LineHit(
                            number=number,
                            ordinal=chapter.ordinal,
                            title=chapter.title,
                            snippet=text[
                                max(0, offset - 60) : offset + len(matched) + 60
                            ],
                        )
                    )
            if count:
                if parts:
                    candidates.append(_PlanCandidate(count, chapter_chars, parts))
                note = (
                    notes.get(chapter.content_hash)
                    if cap is None or chapter.line_end <= cap
                    else None
                )
                counts.append(
                    ChapterHits(
                        ordinal=chapter.ordinal,
                        title=chapter.title,
                        count=count,
                        summary=note.summary if note else None,
                    )
                )
        return FindResult(
            progress=book.progress.description,
            total_lines=sum(c.count for c in counts),
            total_chapters=len(counts),
            chapters=counts,
            hits=hits,
            plan=_reading_plan(candidates)
            if any(c.count >= PLAN_MIN_HITS for c in candidates)
            else [],
            terms=[TermCount(term=t, lines=n) for t, n in term_counts.items()]
            if expand_aliases
            else [],
        )


class CharacterOutsideChapter(ValueError):
    pass


def _first_appearance(chapters: list[ChapterBoundary]) -> Callable[[str], int]:
    # Normalize the stored line endings once. Keep offsets for source line lookup.
    starts = []
    line_numbers = []
    lines = []
    offset = 0
    for chapter in chapters:
        assert chapter.text is not None
        for n, line in enumerate(chapter.text.splitlines(), chapter.line_start):
            starts.append(offset)
            line_numbers.append(n)
            lines.append(line)
            offset += len(line) + 1
    text = "\n".join(lines)

    @cache
    def first_line(name: str) -> int:
        pos = text.find(name) if "\n" not in name else -1
        if pos < 0:
            return chapters[-1].line_end + 1
        return line_numbers[bisect_right(starts, pos) - 1]

    return first_line


@dataclass(frozen=True)
class AnalyzeProgress:
    written: int
    total: int
    ordinal: int


@dataclass(frozen=True)
class AnalyzeRound:
    chapters: int
    cached: int
    written: int
    failures: dict[int, str]


@dataclass(frozen=True)
class LinkRound:
    candidates: int
    cached: int
    judged: int
    failures: list[tuple[int, str]]
    accepted: int


@dataclass(frozen=True)
class AnalyzeResult:
    summary: AnalyzeRound
    moments: AnalyzeRound
    links: LinkRound
    spoiler: int
    hidden: int


def _on_generation_retry(attempt: int, exc: Exception) -> None:
    if isinstance(exc, GenerationRejected):
        raise exc


def _generate_note(
    kind: str,
    generator: JsonGenerator,
    chapter: ChapterBoundary,
    first_line: Callable[[str], int],
    retries: int,
) -> ChapterSummary | ChapterMoments:
    def parse(raw: str) -> ChapterSummary | ChapterMoments:
        if kind == "moments":
            return analysis.parse_moments(raw, chapter, first_line)
        note = analysis.parse_summary(raw)
        if any(first_line(name) > chapter.line_end for name in note.characters):
            raise CharacterOutsideChapter("character appears after chapter end")
        return note

    prompt, schema = (
        (analysis.SUMMARY_PROMPT, analysis.SUMMARY_SCHEMA)
        if kind == "summary"
        else (analysis.MOMENTS_PROMPT, analysis.MOMENTS_SCHEMA)
    )
    return generate_with_retry(
        generator,
        prompt.format(title=chapter.title, text=chapter.text),
        parse,
        schema=schema,
        retries=retries,
        label=kind,
        on_retry=_on_generation_retry,
    )


def _generation_config(
    config: ReadFellowConfig, store: SqliteChunkStore, kind: str
) -> tuple[int, DerivationSettings]:
    cloud = config.openai
    version, schema, tokens = {
        "summary": (
            analysis.SUMMARY_PROMPT_VERSION,
            analysis.SUMMARY_SCHEMA_VERSION,
            config.analysis.num_predict,
        ),
        "moments": (
            analysis.MOMENTS_PROMPT_VERSION,
            analysis.MOMENTS_SCHEMA_VERSION,
            analysis.MOMENTS_MAX_TOKENS,
        ),
        "links": (
            analysis.LINKS_PROMPT_VERSION,
            analysis.LINKS_SCHEMA_VERSION,
            analysis.LINKS_MAX_TOKENS,
        ),
    }[kind]
    settings = DerivationSettings(num_predict=tokens)
    fingerprint = NoteConfig(
        prompt_version=version,
        schema_version=schema,
        model=cloud.generation_model,
        base_url=cloud.base_url,
        response_format=cloud.response_format,
        reasoning_effort=cloud.reasoning_effort,
        temperature=settings.temperature,
        top_p=settings.top_p,
        max_tokens=settings.num_predict,
    )
    return store.activate_config(kind, fingerprint), settings


def _generate_pending[Item, Result](
    config: ReadFellowConfig,
    settings: DerivationSettings,
    pending: list[Item],
    generate: Callable[[JsonGenerator, Item], Result],
    write: Callable[[Item, Result], None],
    ordinal: Callable[[Item], int],
    on_progress: Callable[[AnalyzeProgress], None] | None,
) -> list[tuple[Item, str]]:
    if not pending:
        return []
    cloud = config.openai
    generator = OpenAICompatGenerator(
        base_url=cloud.base_url,
        model=cloud.generation_model,
        response_format=cloud.response_format,
        settings=settings,
        requests_per_minute=cloud.requests_per_minute,
        api_key_env=cloud.api_key_env,
        reasoning_effort=cloud.reasoning_effort,
    )
    failures = []
    written = 0
    pool = ThreadPoolExecutor(config.analysis.concurrency)
    try:
        futures = {pool.submit(generate, generator, item): item for item in pending}
        for future in as_completed(futures):
            item = futures[future]
            try:
                result = future.result()
            except RuntimeError as exc:
                cause = exc.__cause__ if type(exc) is RuntimeError else exc
                reason = (
                    "character appears after chapter end"
                    if isinstance(cause, CharacterOutsideChapter)
                    else type(cause or exc).__name__
                )
                failures.append((item, reason))
                continue
            write(item, result)
            written += 1
            if on_progress:
                on_progress(AnalyzeProgress(written, len(pending), ordinal(item)))
    finally:
        pool.shutdown(cancel_futures=True)
    return failures


def _analyze_round(
    config: ReadFellowConfig,
    store: SqliteChunkStore,
    selected: list[ChapterBoundary],
    kind: str,
    first_line: Callable[[str], int],
    on_progress: Callable[[AnalyzeProgress], None] | None,
) -> AnalyzeRound:
    config_id, settings = _generation_config(config, store, kind)
    cached = store.cached_note_hashes(config_id)
    pending = [c for c in selected if c.content_hash not in cached]
    failures = _generate_pending(
        config,
        settings,
        pending,
        lambda generator, c: _generate_note(
            kind, generator, c, first_line, config.analysis.retries
        ),
        lambda c, note: store.write_note(config_id, c.content_hash, note),
        lambda c: c.ordinal,
        on_progress,
    )
    return AnalyzeRound(
        len(selected),
        len(selected) - len(pending),
        len(pending) - len(failures),
        {chapter.ordinal: reason for chapter, reason in failures},
    )


def _moment_names(note: ChapterMoments) -> set[str]:
    names = {name for moment in note.moments for name in moment.characters}
    names.update(
        name for identity in note.identities for name in (identity.alias, identity.name)
    )
    return {name.strip() for name in names if name.strip()}


@dataclass(frozen=True)
class _LinkCandidate:
    evidence: LinkEvidence
    prompt: str
    input_hash: str


def _link_candidates(
    notes: dict[str, ChapterMoments], chapters: list[ChapterBoundary]
) -> list[_LinkCandidate]:
    names = sorted({name for note in notes.values() for name in _moment_names(note)})
    contained = [
        (short, long)
        for long in names
        for short in names
        if short != long and short in long
    ]
    given_names = {long: long.split("·")[0].strip() for long in names if "·" in long}
    given_names = {long: short for long, short in given_names.items() if short in names}
    counts = defaultdict(int)
    seen = set()
    candidates = []

    def scan_chapter(chapter: ChapterBoundary, note: ChapterMoments) -> None:
        assert chapter.text is not None
        lines = chapter.text.splitlines()

        def add(
            alias: str, name: str, source: LinkSource, first: int, last: int, quote: str
        ) -> None:
            start = chapter.line_start + first
            key = (frozenset((alias, name)), start)
            if key in seen:
                return
            seen.add(key)
            evidence = LinkEvidence(
                alias=alias,
                name=name,
                source=source,
                ordinal=chapter.ordinal,
                content_hash=chapter.content_hash,
                line_start=start,
                line_end=chapter.line_start + last,
                evidence=quote,
            )
            context = "\n".join(lines[max(0, first - 2) : last + 3])
            prompt = analysis.LINKS_PROMPT.format(a=alias, b=name, context=context)
            candidates.append(_LinkCandidate(evidence, prompt, sha256_text(prompt)))

        for item in note.identities:
            add(
                item.alias,
                item.name,
                "identity",
                item.line_start - 1,
                item.line_end - 1,
                item.evidence,
            )
        for index, line in enumerate(lines):
            for short, long in contained:
                pair = (short, long)
                if (
                    counts[pair] < 3
                    and long in line
                    and short in line.replace(long, "")
                ):
                    counts[pair] += 1
                    add(short, long, "contains", index, index, line.strip())
            for long in list(given_names):
                if long in line:
                    add(
                        given_names.pop(long),
                        long,
                        "given_name",
                        index,
                        index,
                        line.strip(),
                    )

    for chapter in sorted(chapters, key=lambda c: c.ordinal):
        if chapter.content_hash in notes:
            scan_chapter(chapter, notes[chapter.content_hash])
    return sorted(candidates, key=lambda item: item.evidence.line_start)


def _judge_links(
    config: ReadFellowConfig,
    store: SqliteChunkStore,
    candidates: list[_LinkCandidate],
    on_progress: Callable[[AnalyzeProgress], None] | None,
) -> tuple[int, dict[str, LinkEvidence], LinkRound]:
    config_id, settings = _generation_config(config, store, "links")
    cached = store.cached_link_hashes(config_id)
    # Identical model inputs share a verdict. Cite the earliest occurrence.
    unique: dict[str, _LinkCandidate] = {}
    for candidate in candidates:
        unique.setdefault(candidate.input_hash, candidate)
    pending = [c for key, c in unique.items() if key not in cached]

    def generate(generator: JsonGenerator, candidate: _LinkCandidate) -> LinkDecision:
        return generate_with_retry(
            generator,
            candidate.prompt,
            LinkDecision.model_validate_json,
            schema=analysis.LINKS_SCHEMA,
            retries=config.analysis.retries,
            label="links",
            on_retry=_on_generation_retry,
        )

    def write(candidate: _LinkCandidate, decision: LinkDecision) -> None:
        link = IdentityLink(**candidate.evidence.model_dump(), **decision.model_dump())
        store.write_link(config_id, candidate.input_hash, link)

    failures = _generate_pending(
        config,
        settings,
        pending,
        generate,
        write,
        lambda c: c.evidence.ordinal,
        on_progress,
    )
    errors = {candidate.input_hash: reason for candidate, reason in failures}
    failed_candidates = [
        (c.evidence.ordinal, errors[c.input_hash])
        for c in candidates
        if c.input_hash in errors
    ]
    judged = len(pending) - len(failures)
    return (
        config_id,
        {key: c.evidence for key, c in unique.items()},
        LinkRound(
            len(candidates),
            len(candidates) - judged - len(failed_candidates),
            judged,
            failed_candidates,
            0,
        ),
    )


def analyze(
    config: ReadFellowConfig,
    collection: str,
    *,
    chapters: tuple[int, int] | None = None,
    on_progress: Callable[[AnalyzeProgress], None] | None = None,
) -> AnalyzeResult:
    with _open_book(config, collection, write=True) as book:
        if config.analysis.backend != "openai":
            raise ValueError("analyze requires the openai backend")
        texts = list(book.store.chapter_texts(None, None))
        selected = [
            c
            for c in texts
            if chapters is None or chapters[0] <= c.ordinal <= chapters[1]
        ]
        first_line = _first_appearance(texts)
        summary = _analyze_round(
            config, book.store, selected, "summary", first_line, on_progress
        )
        moments = _analyze_round(
            config, book.store, selected, "moments", first_line, on_progress
        )
        candidate_notes = book.store.notes(ChapterMoments)
        candidates = _link_candidates(candidate_notes, texts)
        link_config, current_links, links = _judge_links(
            config, book.store, candidates, on_progress
        )
        with book.store.summary_scan():
            if book.store.manifest() != book.manifest:
                raise RuntimeError("book changed during analyze; run analyze again")
            summaries = book.store.notes(ChapterSummary)
            notes = book.store.notes(ChapterMoments)
            if (
                notes != candidate_notes
                and _link_candidates(notes, texts) != candidates
            ):
                raise RuntimeError("moments changed during analyze; run analyze again")
            accepted = book.store.publish_links(link_config, current_links)
            links = replace(
                links, accepted=sum(c.input_hash in accepted for c in candidates)
            )
            names = {name for note in summaries.values() for name in note.characters}
            for note in notes.values():
                names.update(_moment_names(note))

            # Identical chapters share a cache row. Scan it at the earliest occurrence.
            flags = {}
            scanned = set()
            for c in texts:
                key = c.content_hash
                if key in scanned:
                    continue
                scanned.add(key)
                future_names = [name for name in names if first_line(name) > c.line_end]
                if key in summaries:
                    flags[key] = any(
                        name in summaries[key].summary for name in future_names
                    )
                if key in notes:
                    for moment in notes[key].moments:
                        moment.hidden = any(
                            name in moment.description or name in moment.trait
                            for name in future_names
                        )
            book.store.set_spoilers("summary", flags)
            book.store.set_spoilers("moments", dict.fromkeys(notes, False), notes)
            spoilers = sum(flags.get(c.content_hash, False) for c in texts)
            hidden = sum(
                m.hidden
                for c in texts
                if c.content_hash in notes
                for m in notes[c.content_hash].moments
            )
        return AnalyzeResult(summary, moments, links, spoilers, hidden)


def collection_status(config: ReadFellowConfig, collection: str) -> CollectionStatus:
    with _open_book(config, collection, report_errors=True) as book:
        moments = None
        counts = book.store.note_counts("moments")
        if counts is not None:
            notes = book.store.notes(ChapterMoments)
            current = [
                notes[c.content_hash] for c in book.chapters if c.content_hash in notes
            ]
            moments = MomentCounts(
                counts[0],
                sum(m.hidden for n in current for m in n.moments),
                sum(n.unanchored_count for n in current),
                sum(n.name_rejected_count for n in current),
            )
        return CollectionStatus(
            collection,
            book.manifest,
            len(book.chapters),
            book.source_error,
            IndexReport(book.manifest.chunk_count, book.store.chunk_count()),
            book.store.note_counts("summary"),
            moments,
            book.store.link_counts(),
        )


def _query_vector(
    config: ReadFellowConfig, manifest: IndexManifest, query: str
) -> list[float]:
    embedder = OllamaEmbedder(
        base_url=config.ollama.base_url,
        model=manifest.model,
        keep_alive=config.ollama.keep_alive,
    )
    return embedder.embed_one(query)


def semantic_search(
    config: ReadFellowConfig,
    query: str,
    collection: str,
    *,
    top_k: int | None = None,
    progress: ProgressLimit | None = None,
) -> SearchResult:
    with _read_collection(config, collection, progress) as book:
        store = book.store
        vector = _query_vector(config, book.manifest, query)
        return SearchResult(
            progress=book.progress,
            evidence=store.search_vector(
                vector,
                top_k=top_k or config.search.top_k,
                progress=book.progress,
            ),
        )


def fts_search(
    config: ReadFellowConfig,
    query: str,
    collection: str,
    *,
    top_k: int | None = None,
    progress: ProgressLimit | None = None,
) -> SearchResult:
    with _read_collection(config, collection, progress) as book:
        store = book.store
        return SearchResult(
            progress=book.progress,
            evidence=store.search_fts(
                query,
                top_k=top_k or config.search.top_k,
                progress=book.progress,
            ),
        )


def fetch_chunk(
    config: ReadFellowConfig,
    chunk_id: str,
    collection: str,
    *,
    progress: ProgressLimit | None = None,
) -> FetchChunkResult:
    with _read_collection(config, collection, progress) as book:
        store = book.store
        evidence = store.fetch(chunk_id)
        if evidence is None:
            return FetchChunkResult(
                progress=book.progress,
                status="not_found",
                evidence=None,
            )
        if not book.progress.allows(evidence):
            return FetchChunkResult(
                progress=book.progress,
                status="outside_progress",
                evidence=None,
            )
        return FetchChunkResult(
            progress=book.progress,
            status="found",
            evidence=evidence,
        )


def hybrid_search(
    config: ReadFellowConfig,
    query: str,
    collection: str,
    *,
    top_k: int | None = None,
    progress: ProgressLimit | None = None,
) -> HybridSearchResult:
    with _read_collection(config, collection, progress) as book:
        store = book.store
        limit = top_k or config.search.top_k
        fan_out = limit * FAN_OUT_MULTIPLIER
        vector = _query_vector(config, book.manifest, query)
        channels: list[tuple[ChannelMode, list[Evidence]]] = [
            (
                "vector",
                store.search_vector(vector, top_k=fan_out, progress=book.progress),
            ),
            ("fts", store.search_fts(query, top_k=fan_out, progress=book.progress)),
        ]
        evidence = _fuse_channels(channels)[:limit]
        return HybridSearchResult(
            progress=book.progress,
            channels=[
                ChannelStatus(mode=mode, candidates=len(items))
                for mode, items in channels
            ],
            evidence=evidence,
        )


def _relative_source_path(source: Path) -> str:
    try:
        return str(source.resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return str(source.resolve())


def _fuse_channels(
    channels: list[tuple[ChannelMode, list[Evidence]]],
) -> list[Evidence]:
    scores: defaultdict[str, float] = defaultdict(float)
    matches: defaultdict[str, list[EvidenceMatch]] = defaultdict(list)
    docs: dict[str, Evidence] = {}

    for mode, items in channels:
        for rank, item in enumerate(items, start=1):
            scores[item.chunk_id] += 1.0 / (RRF_K + rank)
            matches[item.chunk_id].append(EvidenceMatch(mode=mode, rank=rank))
            docs.setdefault(item.chunk_id, item)

    fused = [
        docs[chunk_id].model_copy(
            update={
                "retrieval_mode": "hybrid",
                "score": score,
                "matches": matches[chunk_id],
            }
        )
        for chunk_id, score in scores.items()
    ]
    fused.sort(key=lambda item: (-(item.score or 0.0), item.chunk_index))
    return fused


def _emit(
    callback: Callable[[Any], None] | None,
    event: Any,
) -> None:
    if callback is not None:
        callback(event)
