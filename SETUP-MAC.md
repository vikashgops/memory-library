# Setup on a Mac (Apple Silicon, 8 GB RAM)

Everything runs locally. No paid services, no cloud account, no Docker.

## 1. Requirements

- Python 3.10 or newer. Check with:

  ```bash
  python3 --version
  ```

  If `python3` is missing or older than 3.10, install a current one -
  the official installer from python.org is the simplest option
  (Homebrew users: `brew install python@3.13`).

## 2. Clone and install

```bash
git clone https://github.com/vikashgops/memory-library.git
cd memory-library
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Dependencies are small (FastAPI, uvicorn, python-multipart, pypdf,
python-docx, pytest, hypothesis, httpx). The engine itself is
standard-library only. The optional UI regression test also needs
`pip install playwright && playwright install chromium` - without it,
that one test file skips itself.

## 3. Verify the install

```bash
python3 -m pytest tests/ -q
```

Expected: **200 passed, 1 skipped** (the skip is the optional Playwright
UI regression file; with `playwright` + its chromium installed it is
**243 passed**). This is the full correctness suite - it takes a few
seconds.

## 4. Run the demos

```bash
python3 demo.py           # the full narrated incident story, end to end
python3 demo_extract.py   # document -> verified candidate facts -> human confirm
python3 demo_real.py      # REAL public data: USGS quakes + GitHub Status
                          # (needs internet; free feeds, no API key)
```

## 5. Run the UI

Two databases to try. Pick either - the server keeps all its state in
whichever db you point it at (`MEMORY_DB`, default `memory.db`).

### Option A: synthetic incident scenario (fictional data)

```bash
python3 seed_demo.py      # loads a FICTIONAL incident scenario into memory.db
uvicorn api.main:app --reload
# open http://127.0.0.1:8000/  (state lives in memory.db)
```

`seed_demo.py` never deletes silently: if `memory.db` already exists it
asks before recreating it (or use `--db other.db` to seed a separate
file, then start the server with `MEMORY_DB=other.db uvicorn ...`).

This scenario is synthetic: a fictional incident, no real company or
customer data. Try in the chat (these answers come from that fictional
scenario):

- `current version payment api` (tolerant matching - and two sources
  disagree, so the engine lists both candidates instead of guessing)
- `history of status of payments-api` (both clocks at work: each
  version shows when it was true vs when the system learned it)
- `search port 8080` (lexical search: verbatim tokens, no semantics)
- resolve the open conflict with the **keep this** button

### Option B: real public data (ships pre-loaded)

The zip ships `real_memory.db`: the same UI pre-loaded with REAL public
data (a GitHub Status incident's full investigating -> resolved
timeline and a day of USGS earthquakes), including two real derived
conclusions - the incident's latest status and the strongest event in
the captured feed (max magnitude over all 197 events) - each with a
live proof tree you can expand by clicking it. Serve it with:

```bash
MEMORY_DB=real_memory.db uvicorn api.main:app --port 8001
# open http://127.0.0.1:8001/  (state lives in real_memory.db)
```

Try in the chat (these answers come from the real captured data):

- `current incident_status incident with webhooks` -> `resolved`, with
  the fact's provenance
- `history of incident_status of incident with webhooks` -> the real
  investigating -> monitoring -> resolved timeline, each version with
  its true-from vs learned timestamps
- `search monitoring` (lexical search over the real captured sources)
- click a conclusion to expand its proof tree down to the GitHub
  Status / USGS source quotes

The shipped db was built from the captured feeds under
`memorylib/connectors/fixtures/` (real data, fetched 2026-11-11 ~20:30Z).
To reproduce it exactly:

```bash
python3 demo_real.py --db real_memory.db \
  --file memorylib/connectors/fixtures/usgs_all_day_2026-11-11T2030Z.json \
  --incident-file memorylib/connectors/fixtures/github_incidents_2026-11-11T2053Z.json \
  --incident 1h2wbly1y72t
```

Re-running it (or running `python3 demo_real.py` for a live refresh)
is safe: unchanged data adds no facts, no sources and no duplicate
conclusions - revisions become corrections.

### In either option

- use the **Import document** panel with any PDF: its pages stage as
  review candidates (exactly that import's own facts, never inherited
  ones); nothing reaches main until you check a candidate and confirm

## 6. Optional: local LLM extraction (Ollama)

The extraction pipeline can use a local model instead of the rule-based
extractor:

```bash
brew install ollama
ollama serve            # in a separate terminal, if not auto-started
ollama pull qwen3:4b    # downloads the model (several GB - check your disk)
```

Then in Python:

```python
from memorylib.extract import OllamaExtractor, suggest_facts
result = suggest_facts(lib, source_id, OllamaExtractor(model="qwen3:4b"))
```

Note: this path is implemented but was **not validated against a live
model** in the build environment - the deterministic RuleBasedExtractor
is the tested path. The model only *suggests* candidates; every candidate
still must quote the source verbatim and be confirmed by a human before
it becomes a fact.

## Notes

- All state lives in the SQLite db the server was started with -
  `MEMORY_DB=<file>`, default `memory.db`. The reset below applies to
  the SYNTHETIC demo db only: run `python3 seed_demo.py --yes`
  (recreates `memory.db`) or delete `memory.db` yourself. To reset the
  real-data db instead, rebuild it with the `demo_real.py` command in
  section 5.
- The API server has **no authentication** - keep it on localhost.
- Purge (`purge_source`) is a logical, irreversible deletion inside the
  database file, not a forensic erase; do not treat backups or copies
  of the database file as covered.
