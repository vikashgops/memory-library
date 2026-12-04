# Contributing

1. `python3 -m venv .venv && source .venv/bin/activate`
2. `pip install -e . -r requirements.txt`
3. `make test` must pass before you open a pull request.
4. Slow tier: `ML_SCALE=big python3 -m pytest tests/test_scale.py tests/test_stateful.py`

Rules of the project:

- The core engine (`memorylib/`) stays standard-library only.
- Every behaviour change comes with a test.
- Corrections never overwrite history; add a new version instead.
