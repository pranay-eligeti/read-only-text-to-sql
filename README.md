# Read-only text-to-SQL assistant

Natural language to SQLite with optional local LLM; deterministic templates cover three supported demo questions. The default dataset is explicitly synthetic and Chinook-style, not the public Chinook dump. Pass an independently obtained Chinook SQLite DB with `--db PATH --model MODEL` for real-schema model mode.

```mermaid
flowchart LR
 Question --> TemplateOrLLM --> SQL
 SQL --> ReadOnlyGate --> SQLite
 SQLite --> LimitedResults
```

```sh
python assistant.py "revenue by country"
python assistant.py "count customers"
python assistant.py "average track duration"
python -m unittest -v
```

Real inference: supply `--model YOUR_INSTALLED_MODEL` and optional `--endpoint`. Inspect generated SQL before relying on results. SQLite read-only connection, query-only pragma, restrictive authorizer, instruction budget and row limit reject writes, attachment and extension loading. No outbound data except the configured model endpoint.

30-second demo: show generated query and result, then run write-blocking tests. Cost: $0 external API cost for templates; model cost depends on runtime. Limitations: templates aren't general NL-to-SQL, model may generate incorrect SQL, restricted functions/queries may fail by design, no multi-tenant authorization.
