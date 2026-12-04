.PHONY: install install-dev test test-big demo demo-extract api clean

install:
	pip install -e .

install-dev:
	pip install -e . -r requirements.txt

test:
	python3 -m pytest tests/ -q

test-big:
	ML_SCALE=big python3 -m pytest tests/test_scale.py tests/test_stateful.py

demo:
	python3 demo.py

demo-extract:
	python3 demo_extract.py

api:
	uvicorn api.main:app --reload

clean:
	find . -name __pycache__ -type d -exec rm -rf {} +
	rm -rf .pytest_cache .hypothesis *.egg-info memory.db
