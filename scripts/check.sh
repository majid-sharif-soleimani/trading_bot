#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
ruff check .
ruff format --check .
mypy
pytest
