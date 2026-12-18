---
name: readfellow
description: Answer questions about a ReadFellow-indexed corpus from original passages, with citations and within the user's reading progress. Use when discussing a book's content, reading chapters, searching or fetching passages, setting spoiler limits, or rebuilding an index.
disable-model-invocation: true
---

# ReadFellow

## Purpose

Use this skill to discuss a book stored in a ReadFellow library. The core rule is: the stored original text is evidence; search results are only navigation. Read the actual lines before making content claims.

Each book lives in one SQLite file, `library/<collection>.db`. It holds the chapter table, the full chapter text, the chunks, the vectors, and the saved reading progress. Every reading command reads from this file. Do not read the source files under `corpus/` directly: they bypass the progress limit.

## Commands

Run project Python commands through `uv`. Every command takes `--collection <name>` (default from `config.yaml`).

```sh
uv run readfellow progress show --collection sample        # what the user has read
uv run readfellow progress set 1:50 --collection sample    # through volume 1, chapter 50
uv run readfellow progress set --line 88000 --collection sample
uv run readfellow progress set --all --collection sample   # finished the book
uv run readfellow toc --collection sample                  # chapters within progress
uv run readfellow toc --chapters 40-80 --collection sample # a range, with chapter summaries
uv run readfellow read --chapters 12-14 --collection sample   # toc ordinals, numbered lines
uv run readfellow read --lines 9000-9400 --collection sample
uv run readfellow read --lines 5230-5260,9012-9040 --collection sample  # several passages in one call
uv run readfellow find "尤基" --collection sample --limit 20  # exact substring, per-chapter counts
uv run readfellow find "尤基" --chapters 2-40 --collection sample
uv run readfellow notes --chapters 55-65 --collection sample  # per-chapter moments and aliases
uv run readfellow aliases 向山 --collection sample  # every name linked to this one, with quotes
uv run readfellow timeline 向山 --chapters 55-65 --collection sample  # one character's moments, aliases merged
uv run readfellow find 向山 --aliases --collection sample  # also match linked names, with per-name counts
uv run readfellow search "query text" --collection sample --top-k 5
uv run readfellow hybrid "query text" --collection sample --top-k 5
uv run readfellow fetch <chunk-id> --collection sample
uv run readfellow status --collection sample
```

`toc`, `read`, `find`, `notes`, `aliases`, and `timeline` accept `--json`. `--json` is never compacted, so on a whole book `find` and `toc` return several hundred KB. Use text output there.

## Workflow

1. Run `progress show`. If progress is unset or stale, ask the user how far they have read and run `progress set` with that point. Do not set `--all` unless the user says they finished the book.
2. Run `toc` to see the chapters within progress. Chapter ranges in `read`, `find`, and `toc --chapters` use the ordinal in the first `toc` column, not the in-book chapter number, because in-book numbers repeat across volumes.
3. For names, items, and terms, run `find`. It is an exact substring match, so two-character names work, and its per-chapter counts show where to read. Without `--chapters`, it prints no example lines. When the top chapter has at least 5 matching lines, it also prints a reading plan after the counts: the chapters with the most matching lines that fit in 32000 characters, as `read --lines A-B` commands in book order. Read them all, in order, before you search other terms. You can join several of their ranges with commas into one `read --lines`. With `--chapters`, it prints up to 50 example lines from that range instead. Do not raise `--limit` to the total for a common name.
   - For a question about a character or a stretch of plot, `find` the character's name, choose chapters from the per-chapter counts and summaries, and `read` those chapters whole. `find` matches only the book's own wording: words that describe a genre, a style, or a reader's impression rarely appear in the text. When a search finds nothing, go back to names and chapters instead of trying synonyms.
   - When a chapter has a summary, `toc` and `find` print it, and `toc` also prints its plot tags, at the end of that chapter's row. Use them to choose which chapters to read, for example to find the climax of an arc. Past 150 chapters both commands switch to a compact list without summaries: `toc` prints `ordinal<TAB>title`, and `find` prints every matching chapter as `ordinal:count`. Run the command again with `--chapters A-B` (at most 150 chapters) for the stretch you care about. A summary is a model's one-line digest. It is navigation, not evidence: read the chapter before you state what happens in it.
   - `notes --chapters A-B` lists each chapter's key moments (kind, importance 1–5 within that chapter, characters, a one-line description, the trait it shows) and the aliases the text states, each with a quoted line and its `source_path:line`. Use it to pick scenes for an arc's highlights or a character's portrayal, then `read` around the cited lines. Notes are model output too: the quote is original text, the description is not. Aliases are raw per-chapter claims and are not merged across chapters.
   - `aliases <name>` lists every name connected to this one within progress, such as a nickname, a short name, or a real name. Each link shows the chapter and the quoted line that states it. Run it before `find` when a character goes by several names, then search each one, or run `find <name> --aliases` to search them together. A short name can match other words: 「约格」 also hits 「约格莫夫」. `--aliases` prints how many lines each name matches. When one name is noisy, search the others separately. A model checked each link against its quote, so it can be wrong, and generic terms such as 「医生」 may show up as names. Read the quote before you rely on a link. An empty result means no link is established within progress.
   - `timeline <name>` lists the moments of one character in chapter order, with linked names merged. It shows importance 3 and above, at most 40 entries. Narrow with `--chapters`, `--kind`, or `--min-importance`. When it prints `N more not shown; use --chapters A-B`, run it again with that range and the same filters. It covers only chapters that have notes, so `no moments` does not mean the character is absent: check with `find`.
4. Read the relevant chapters or lines with `read`. When you already know several places to check, such as chapters picked from `find` counts or lines cited by `notes`, put them in one call: `read --chapters 299,523` or `read --lines 5230-5260,9012-9040`. Passages come out in book order, and a line `…` marks each gap. Output stops at 12000 characters in total. When it prints `continue with --lines A-B` (possibly several ranges), run `read --lines` with exactly those ranges to get the rest. The first range starts at the line that was cut off.
5. For vague or thematic questions where you do not know where to look, use `search` or `hybrid`, then `fetch` or `read` the hits before relying on them.
6. Answer from the text you read. Cite `source_path:line` or a line range, and the chapter title. Label inference and interpretation separately from what the text says.

## Spoiler Control

The saved progress applies to every reading command (`toc`, `read`, `find`, `notes`, `aliases`, `timeline`, `search`, `fts`, `hybrid`, `fetch`). Text beyond it is never returned.

- `progress set V:N` means the chapter titled 第N章 in volume V. Volumes are inferred from chapter numbers restarting at 1, and plain `N` works only when that number is unique. If `progress set` reports the number as ambiguous, confirm the chapter title with the user and use the `--line` value listed for that candidate. If the chapter is not found, ask the user for the title instead of guessing a nearby number.
- `--max-chapter`, `--max-line`, and `--max-chunk-index` on a single command can only narrow the saved progress, never widen it. Asking for more is an error.
- To read further, ask the user first. Run `progress set` only after they agree.
- Do not mention that matches exist beyond the user's progress.
- After the source file changes and the book is re-indexed, saved progress becomes stale and reading commands refuse to run. Confirm the point with the user again and run `progress set`.

## Indexing Notes

- `index <source> --collection <name>` builds or resumes a library. If it is interrupted, run the same command again: it embeds only the missing chunks. `status` shows `stored/expected` chunk counts.
- Use `--limit 8` for a smoke test before a full build.
- Changing the source file, the chunk settings, or the embedding model requires `index --rebuild`. A rebuild keeps the saved progress, though a changed source makes it stale.
- `index`, `search`, and `hybrid` need the local Ollama embedding model. `progress`, `toc`, `read`, `find`, and `fetch` do not.
- `analyze --collection <name> [--chapters A-B]` generates the per-chapter summaries through the cloud model in `config.yaml`. It ignores reading progress and prints only counts. It generates the per-chapter moments and aliases for `notes` in a second pass. A third pass checks candidate alias links for `aliases` across every chapter that has notes. It skips chapters that already have notes, so an interrupted run resumes when you run it again. `status` shows the `summaries` and `moments` lines. Run it only when the user asks for it.
- `library/` is a local artifact and is ignored by git.

## Answering Rules

- Do not rely on vector scores or search snippets for factual answers. Read the lines.
- Prefer exact wording from the text for plot events, character actions, chronology, and terminology.
- Keep quotes short and cite their location.
- If the evidence is weak or contradictory, say so and read more of the surrounding text.
