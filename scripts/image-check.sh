#!/bin/sh
# The Python checks inside the built image (H11-4; the `tests` service of compose.ci.yaml runs
# this). The package under test is the one installed in the image: src/ is kept off the import
# path, and the script fails if `literate` would come from the checkout. The dev tools (the `dev`
# extra of pyproject.toml, at their pinned versions) are added to this container only.
set -eu

cd /work
python - <<'PY' > /tmp/dev-requirements.txt
import tomllib

with open("pyproject.toml", "rb") as file:
    print("\n".join(tomllib.load(file)["project"]["optional-dependencies"]["dev"]))
PY
pip install -q -r /tmp/dev-requirements.txt

where=$(python -c 'import literate, literate_server; print(literate.__file__); print(literate_server.__file__)')
case "$where" in
  */work/*) echo "image-check: literate would be imported from the checkout, not the image: $where" >&2; exit 1 ;;
esac
echo "image-check: testing the package installed in the image:"
echo "$where"

# every cache goes to /tmp: the checkout is mounted read-only
export RUFF_CACHE_DIR=/tmp/ruff-cache MYPY_CACHE_DIR=/tmp/mypy-cache
ruff format --check src tests
ruff check src tests
mypy src
# -o pythonpath= : pyproject.toml puts src/ first for a checkout; here the image's package is used.
# Two tests are about a checkout and cannot hold in the image; `make check` runs them:
#   - the web folder's default is the checkout's web/dist (the image sets LITERATE_WEB_DIR);
#   - no .env file is tracked by git (the image has no git).
pytest -o pythonpath= -o cache_dir=/tmp/pytest-cache \
  --deselect tests/server/test_web.py::test_the_web_dir_defaults_to_the_checkouts_build \
  --deselect tests/test_hygiene.py::test_no_env_file_is_tracked \
  "$@"
