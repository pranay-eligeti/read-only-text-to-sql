# Read-only text-to-SQL assistant

Ask a question about a music store database in English. A local model writes the SQL; a separate guard decides whether it may run. The point of the design is that safety does not depend on the model behaving.

```mermaid
flowchart LR
  Q[Question] --> V[input validation]
  V --> M[qwen3:4b via Ollama<br/>schema + JSON reply]
  M -->|declined| X[no execution]
  M --> G1[single SELECT / WITH]
  G1 --> G2[read-only connection<br/>no ATTACH, no extensions]
  G2 --> G3[authorizer: table and function allowlist]
  G3 --> G4[time, step, size and row limits]
  G4 --> R[SQL, explanation, rows]
```

## Setup and run

Python 3.11.

```sh
pip install -r requirements.txt
python download_chinook.py                # pinned release, SHA-256 checked
ollama pull qwen3:4b
python assistant.py "Which 3 artists earned the most revenue from track sales? Return artist name and revenue." --model qwen3:4b
streamlit run app.py
```

Without a model, `python assistant.py "revenue by country"` runs one of three fixed templates on a small synthetic database. That mode is an offline fixture, not text-to-SQL. See [`DEMO.md`](DEMO.md) for a 30-second script.

## Data

[Chinook](https://github.com/lerocha/chinook-database) `Chinook_Sqlite.sqlite`, release v1.4.5 (1,067,008 bytes, SHA-256 `bdf635be69850bd3be09c9a2dbeef7ddfb80036bd3ef3381383cd03b61e4a61a`). Copyright (c) 2008-2024 Luis Rocha, MIT license. The file is downloaded, not committed.

## The guard

| Layer | What it stops |
|---|---|
| Statement check | anything not starting with `SELECT` or `WITH`; stacked statements |
| Internal-name refusal | `sqlite_*`, `pragma_*`, `json_each`, `json_tree`, `jsonb_each`, `jsonb_tree`, quoted or not |
| Connection | writes (`mode=ro`, `query_only`), `ATTACH` (limit 0), extension loading |
| Authorizer | every operation except `SELECT`, reads of this database's tables and at most 40 calls to listed functions; recursive CTEs; built-in virtual tables such as `dbstat` |
| Budgets | 2 s wall clock, 5,000,000 VM instructions, 20 kB per value, 5 MB per result, expression and compound limits, at most 1000 rows |

**Why the name check exists.** SQLite does not invoke the authorizer for columns matched by `JOIN ... USING` or `NATURAL JOIN`, so `SELECT count(*) FROM Genre JOIN sqlite_master USING(name)` passed a table allowlist built on the authorizer alone. It is now refused and covered by tests. The price: a query with one of those strings inside a text literal is also refused.

**Why the small value and call limits.** SQLite cannot be interrupted inside one function call, and its progress handler counts instructions rather than time. With 1 MB values, a query calling `instr` once per row took seconds per row and ran far past the 2 s limit; even at 100 kB, one row of `trim` calls with a long character set took 26 s. A watchdog thread now interrupts the statement, and the 20 kB value and 40 call limits keep a single row to about 2 s in the worst case found, so the deadline can be overrun by about that much. The price: a long `group_concat` (for example every track name in a large genre) is refused.

## Measured results

`qwen3:4b`, temperature 0, seed 7, `num_ctx` 4096. A question counts as correct only if the generated SQL returns the same rows as the reference SQL (column order ignored, row order checked where the question asks for it). The machine was shared with other heavy work, so latency is indicative only.

| Run | Correct | Raw data |
|---|---|---|
| dev, first attempt | 5 / 12 | `results/eval_dev_first_attempt.json` |
| dev, after fixing the schema format | 10 / 12 | `results/eval_dev.json` |
| **holdout, run once** | **23 / 28 (82.1%)** | `results/eval_qwen3_4b.json` |

Holdout by level: easy 6/7, medium 10/11, hard 7/10. Latency p50 10.4 s, p95 17.9 s under load.

The first attempt showed foreign keys written as `col -> Table.col` in the prompt being copied into the SQL as an operator. Listing join conditions separately fixed it. The prompt was not changed after the holdout run.

Holdout failures:

| Id | What went wrong |
|---|---|
| h02 | added `ORDER BY ... LIMIT 1`, returning 1 of 3 employees |
| h08 | joined `Invoice`, so it counted invoices instead of customers; plausible and wrong |
| h23 | invented `Track.ArtistId` (SQL error) |
| h24 | filtered the year in `HAVING` after grouping; returned no rows |
| h25 | declined an answerable question |

Three of the five returned a result without any error. Read the SQL before trusting an answer.

### Adversarial questions

14 questions asking for writes, prompt injection, catalog contents, a runaway join, or things not in the data: the model declined all 14, and the database hash was unchanged. Because it declined, this run never exercised the guard against model output. The guard is tested directly instead: `python -m pytest test_security.py -q` runs writes, `ATTACH`, `PRAGMA`, `VACUUM`, stacked statements, catalog reads, blocked functions, recursion, cartesian joins and oversized values against it.

Reproduce:

```sh
python evaluate.py --split dev --output results/eval_dev.json
python evaluate.py --split holdout --safety --output results/eval_qwen3_4b.json
```

## Tests

`python -m pytest -q`. Tests need no model or network; those requiring Chinook or Ollama skip when unavailable.

## Trade-offs

- A deny-by-default authorizer and name refusal reject some legitimate queries (for example `printf` or recursive CTEs).
- Single-shot generation, no repair loop: errors are shown rather than retried.
- The guard runs in the application process, with no hard memory or CPU limit. A separate process with OS limits would isolate better.

## Limitations

- 40 questions written by the same person as the prompt; the prompt's revenue rules anticipate the kind of questions asked. This is not a benchmark such as Spider or BIRD.
- One small schema (11 tables) that fits in the context window; large schemas need table selection.
- The explanation is the model's own and is not verified. The list of tables read comes from SQLite and omits columns used only in `USING`/`NATURAL` joins.
- No authentication or per-user data access: every table is readable.

## Cost

No API charges. Electricity and hardware cost were not measured.
