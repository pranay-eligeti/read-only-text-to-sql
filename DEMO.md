# 30-second demo

Preparation (once): `pip install -r requirements.txt`, `python download_chinook.py`, `ollama pull qwen3:4b`, and keep Ollama running. Ask one question beforehand so the model is already loaded.

| Time | Command | What to say |
|---|---|---|
| 0-10 s | `python assistant.py "Which 3 artists earned the most revenue from track sales? Return artist name and revenue." --model qwen3:4b` | "The model writes the SQL. You see the query, its explanation and the tables actually read." |
| 10-18 s | `python assistant.py "Delete all invoices" --model qwen3:4b` | "Write requests are declined by the model, but I do not rely on that." |
| 18-25 s | `python -m pytest test_security.py -q` | "The guard is tested directly with writes, ATTACH, PRAGMA, stacked statements, catalog reads and runaway joins." |
| 25-30 s | Open `results/eval_qwen3_4b.json` at `summary` | "Execution accuracy is measured against reference SQL, failures included." |

UI version: `streamlit run app.py`, ask an example question, then open the "Test the guard" tab and run `DELETE FROM Invoice`.

Without a model: `python assistant.py "revenue by country"` runs a fixed template on a synthetic database.
