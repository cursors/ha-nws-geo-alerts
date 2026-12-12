# Contributing

## Running tests

Tests are split so the pure-Python logic runs without Home Assistant.

**`tests/unit`** (no Home Assistant needed; any Python 3.12 or newer, Windows included):

```
uv venv .venv --python 3.12
uv pip install --python .venv/Scripts/python.exe pytest pytest-asyncio geographiclib aioresponses
.venv/Scripts/python.exe -m pytest tests/unit -v
```

(On Linux or macOS use `.venv/bin/python`.)

**`tests/ha`** (needs the Home Assistant harness, Python 3.14.2 or newer):

```
uv venv .venv-ha --python 3.14
uv pip install --python .venv-ha/bin/python -r requirements_test.txt
.venv-ha/bin/python -m pytest tests -v
```

The harness imports `fcntl`, so it does not run on native Windows. Use Linux, WSL, or CI,
which is authoritative for `tests/ha`. Do not install `requirements_test.txt` into the
unit-test venv: the plugin auto-loads and would then require Home Assistant for every run.

## CI

Required checks, all in `ci.yml`:

- `tests`: the whole suite against the harness-pinned HA 2026.10.4.
- `hassfest`.
- `hacs`: `hacs/action` validates the repository for HACS (brands check ignored: there is no
  entry in home-assistant/brands).
- `import-smoke`: installs `homeassistant==2026.12.0` on Python 3.14 (no test harness) and
  imports every Home Assistant-facing module of the integration (`config_flow`, `coordinator`,
  `entity`, `sensor`, `binary_sensor`, `diagnostics`, `zones`). It catches imports removed or
  renamed in the release the integration targets, which the harness cannot install yet.

`ha-next.yml` ("HA next (manual)") forces HA 2026.12.0 over the harness to catch breakage early.
It runs only on manual dispatch (`workflow_dispatch`) and currently fails at harness startup
("httpx was already imported; call alias_httpx()") because no pytest-homeassistant-custom-component
release targets HA 2026.12 yet. Run it manually when a release appears.

Runs superseded by a newer push to the same ref are cancelled (`concurrency` in `ci.yml`).
