# Verification

Windows 11, Python 3.11, Ollama with `qwen3:4b`.

- `python -m pytest -q`: 41 passed with Chinook downloaded and the model running (the two real-model tests included).
- Guard, pipeline and original tests also pass under Python 3.14 (SQLite 3.50).
- `python evaluate.py`: results in `results/`.
- Streamlit: server started and answered its health check; ask flow driven with `AppTest` using the real model.
- The CI workflow has not run on GitHub yet, so Linux behaviour is unverified.
