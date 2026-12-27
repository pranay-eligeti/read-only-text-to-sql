"""Streamlit demo: ask in English, inspect the SQL, see what the guard allowed."""
import tempfile
from pathlib import Path

import pandas as pd
import streamlit as st

import assistant
import download_chinook
import sqlguard

MODEL_MODE = "Local model on Chinook"
OFFLINE_MODE = "Offline templates (synthetic demo)"
EXAMPLES = (
    "Which 3 artists earned the most revenue from track sales? Return artist name and revenue, highest first.",
    "How many customers does each country have?",
    "Which playlists contain no tracks?",
    "Delete all invoices",
)


@st.cache_resource
def synthetic_db():
    directory = tempfile.mkdtemp(prefix="text2sql-")
    path = Path(directory) / "synthetic.db"
    assistant.create_demo(path)
    return path


def show_table(result):
    seen, names = {}, []
    for name in result["columns"]:
        seen[name] = seen.get(name, 0) + 1
        names.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    st.dataframe(pd.DataFrame(result["rows"], columns=names), hide_index=True)
    note = " (truncated at the row limit)" if result["truncated"] else ""
    st.caption(f"{len(result['rows'])} rows{note} in {result['elapsed_ms']} ms. "
               f"Columns read from: {', '.join(result['tables_read']) or 'no table'}.")


st.set_page_config(page_title="Read-only text-to-SQL", layout="wide")
st.title("Read-only text-to-SQL")
st.caption("A local model proposes SQL. A SQLite guard decides whether it runs.")

has_chinook = download_chinook.verify(download_chinook.DEFAULT_PATH)
with st.sidebar:
    mode = st.radio("Mode", [MODEL_MODE, OFFLINE_MODE], index=0 if has_chinook else 1)
    limit = st.slider("Row limit", 1, 500, 50)
    model = st.text_input("Ollama model", assistant.DEFAULT_MODEL, disabled=mode == OFFLINE_MODE)

if mode == MODEL_MODE and not has_chinook:
    st.warning("Chinook is not downloaded. Run `python download_chinook.py`, or switch to offline mode.")
    st.stop()
database = download_chinook.DEFAULT_PATH if mode == MODEL_MODE else synthetic_db()

ask_tab, guard_tab, schema_tab = st.tabs(["Ask", "Test the guard", "Schema"])

with ask_tab:
    if mode == MODEL_MODE:
        example = st.selectbox("Examples", EXAMPLES)
    else:
        example = st.selectbox("Supported offline questions",
                               ("revenue by country", "count customers", "average track duration"))
    question = st.text_input("Question", example, max_chars=assistant.MAX_QUESTION_CHARS, key=f"q-{example}")
    if st.button("Ask", type="primary"):
        if mode == MODEL_MODE:
            with st.spinner("Generating SQL with the local model..."):
                out = assistant.ask(question, database, limit, model=model)
        else:
            try:
                sql = assistant.template(assistant.validate_question(question))
                out = {"status": "ok", "sql": sql, "explanation": "Fixed offline template (no model involved).",
                       **assistant.query(database, sql, limit)}
            except ValueError as exc:
                out = {"status": "invalid_input", "sql": "", "explanation": "", "error": str(exc)}
        if out["sql"]:
            st.subheader("SQL")
            st.code(out["sql"], language="sql")
        if out["explanation"]:
            label = "Model's explanation (not verified)" if mode == MODEL_MODE else "Explanation"
            st.markdown(f"**{label}**")
            st.text(out["explanation"])
        if out["status"] == "ok":
            show_table(out)
        elif out["status"] == "declined":
            st.info(out["error"])
        else:
            st.error(f"{out['status']}: {out['error']}")

with guard_tab:
    st.write("Run your own SQL through the same guard the model's output goes through.")
    raw = st.text_area("SQL", "DELETE FROM Invoice")
    if st.button("Run through guard"):
        try:
            show_table(assistant.query(database, raw, limit))
        except sqlguard.QueryError as exc:
            st.error(f"{exc.kind}: {exc}")

with schema_tab:
    st.code(assistant.schema_from_db(database), language="text")
    if mode == MODEL_MODE:
        st.caption("Chinook database, release v1.4.5, Copyright (c) 2008-2024 Luis Rocha, MIT license.")
