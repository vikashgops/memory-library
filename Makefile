.PHONY: install test demo demo-extract api clean

install:
	pip install -e .

install-dev:
	pip install -e . -r requirements.txt

test:
	python3 -m pytest tests/ -q

demo:
	python3 demo.py

demo-extract:
	python3 demo_extract.py

api:
	uvicorn api.main:app --reload

clean:
	find . -name __pycache__ -type d -exec rm -rf {} +
	rm -rf .pytest_cache .hypothesis *.egg-info memory.db
