#!/bin/sh
# The Python checks inside the built image (H11-4; the `tests` service of compose.ci.yaml runs
# this). pytest tests the package installed in the image: src/ is kept off the import path, and the
# script fails if `literate` would come from the checkout. ruff and mypy read the checkout's src/
# (they check source text), with the image's Python. The dev tools (the `dev` extra of
# pyproject.toml, at their pinned versions) are added to this container only, as root; everything
# else runs as the image's own user, `literate`, as the server does.
set -eu

cd /work
if [ "$(id -u)" = 0 ]; then
  python - <<'PY' > /tmp/dev-requirements.txt
import tomllib

with open("pyproject.toml", "rb") as file:
    print("\n".join(tomllib.load(file)["project"]["optional-dependencies"]["dev"]))
PY
  pip install -q -r /tmp/dev-requirements.txt
  exec runuser -u literate -- sh "$0" "$@"
fi

where=$(python -c 'import literate, literate_server; print(literate.__file__); print(literate_server.__file__)')
case "$where" in
  */work/*) echo "image-check: literate would be imported from the checkout, not the image: $where" >&2; exit 1 ;;
esac
echo "image-check: testing the package installed in the image:"
echo "$where"

# every cache goes to /tmp: the checkout is mounted read-only, and a __pycache__ in it was written
# on the host, with the host's paths in it
export RUFF_CACHE_DIR=/tmp/ruff-cache MYPY_CACHE_DIR=/tmp/mypy-cache PYTHONPYCACHEPREFIX=/tmp/pycache
ruff format --check src tests
ruff check src tests
mypy src
# the OCR test on the real tesseract must run here, not skip: the image is where it is used
export LITERATE_REQUIRE_OCR=1
# -o pythonpath= : pyproject.toml puts src/ first for a checkout; here the image's package is used.
# Two tests are about a checkout and cannot hold in the image; `make check` runs them:
#   - the web folder's default is the checkout's web/dist (the image sets LITERATE_WEB_DIR);
#   - no .env file is tracked by git (the image has no git).
pytest -o pythonpath= -o cache_dir=/tmp/pytest-cache \
  --deselect tests/server/test_web.py::test_the_web_dir_defaults_to_the_checkouts_build \
  --deselect tests/test_hygiene.py::test_no_env_file_is_tracked \
  "$@"
