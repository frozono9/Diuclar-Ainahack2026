#!/bin/sh
# Install the locked runtime and build the local catalogue from public open-data sources.
set -eu
cd "$(dirname "$0")/.."
uv sync --locked --extra voz
uv run --locked --extra voz python -m gencat.snapshot "$@"
uv run --locked --extra voz python -m gencat.catalog
