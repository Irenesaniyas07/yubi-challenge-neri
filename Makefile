IMAGE ?= neri:0.1.0

.PHONY: run run-export build local test bench sample clean

run: build            ## one command: build the container and run everything end to end
	docker run --rm $(IMAGE)

run-export: build     ## same, but copy artefacts (verdicts, audit log, bench) to ./out
	mkdir -p out && docker run --rm --user "$$(id -u):$$(id -g)" -v "$(CURDIR)/out:/app/out" $(IMAGE)

build:
	docker build -t $(IMAGE) .

local:                ## same pipeline without Docker (needs Python >= 3.11)
	python3 -m venv .venv && .venv/bin/pip install -q --require-hashes -r requirements.lock
	PATH="$(CURDIR)/.venv/bin:$$PATH" sh run.sh

test:
	PYTHONPATH=src python3 -m pytest

bench:               ## 100k-call benchmark (3 repeats) + lexicon-only baseline; regenerates docs/BENCHMARKS.md
	PYTHONPATH=src python3 -m neri.cli bench --n 100000 --seed 11 --repeats 3 --out out/bench_100k.json
	PYTHONPATH=src python3 -m neri.cli bench --n 100000 --seed 11 --repeats 1 --no-semantic --out out/bench_100k_lexicon_only.json
	PYTHONPATH=src python3 scripts/render_benchmarks.py out/bench_100k.json out/bench_100k_lexicon_only.json

sample:               ## regenerate data/sample_calls.json deterministically
	PYTHONPATH=src python3 scripts/build_sample.py

clean:
	rm -rf out .venv .pytest_cache .hypothesis
