"""Render docs/BENCHMARKS.md from a bench JSON file:  python scripts/render_benchmarks.py out/bench_100k.json"""
import json
import sys
from pathlib import Path

from neri.bench import render_markdown

src = Path(sys.argv[1] if len(sys.argv) > 1 else "out/bench_100k.json")
base = Path(sys.argv[2]) if len(sys.argv) > 2 else None
dst = Path(__file__).resolve().parents[1] / "docs" / "BENCHMARKS.md"
dst.write_text(render_markdown(json.loads(src.read_text()), json.loads(base.read_text()) if base else None) + "\n", encoding="utf-8")
print(f"wrote {dst}")
