# Tests

## Layers

- **Layer 1 — API client (`test_api.py`).** Exercises the vendored
  `infinitude` client with **no Home Assistant dependency**. Fixtures are served
  by a real in-process `aiohttp` test server (`conftest.py`), so the suite is not
  coupled to aiohttp's internal mocking API.
- **Layer 2 — Home Assistant integration (`ha/`).** Uses
  [`pytest-homeassistant`](https://github.com/home-assistant/core/tree/dev/packages/pytest-homeassistant),
  published by Home Assistant core with every release, to drive the config flow
  and entity platforms. It is **skipped automatically** when Home Assistant
  isn't installed (so Layer 1 can run in a minimal env) via `collect_ignore`
  in the parent `conftest.py`. With Home Assistant installed but the harness
  missing, collection fails rather than skipping.

## Running

```bash
scripts/setup     # install Layer 1 test deps
scripts/test      # run pytest (Layer 2 is skipped unless HA is installed)
scripts/lint      # ruff check .

# To also run Layer 2 locally (installs the latest Home Assistant release):
pip install -r requirements.dev.txt
pytest
```

Both layers target Python 3.14. CI also runs Layer 2 against the newest Home
Assistant pre-release, as a non-blocking job.

## Fixtures (`fixtures/`)

The committed fixtures are **synthetic and PII-free** — generated to match the
shape of a real Carrier v1.7 system, with fabricated serials/MAC/PIN, a fixed
`-05:00` timezone, a canonical weekly schedule, and generic zone names. No data
from any real home is committed.

- `status.json`, `config.json`, `energy.json`, `profile.json` — happy-path
  baseline (raw, pre-`_simplify_json` form, with the real endpoint wrappers).
- `config_no_schedule.json` — every program period disabled (repro for the
  `_update_activities` day-walk loop, issue #42).

**Never commit real captures.** If you capture from a live system for reference,
put the raw files under `fixtures/raw/` (git-ignored) and only commit
synthetic/anonymized derivatives.

## Regression repros

Known open bugs are encoded as `xfail(strict=True)` tests so they document the
defect and will flip to a hard failure (prompting removal of the `xfail`) the
moment the bug is fixed:

| Test | Issue |
|------|-------|
| `test_compare_data_handles_type_change` | #18 — `_compare_data` calls `.keys()` on a non-dict |

## Future: end-to-end against a real Infinitude

Upstream `nebulous/infinitude` ships a `Dockerfile` + `docker-compose.yaml` that
run the server **hardware-free** (no `SERIAL_TTY`; `EMULATE_SAM`), seeded via its
`state/` dir (e.g. the public `t/systems17.raw` v1.7 sample). A compose service
can provide a full HA → Infinitude loop with no thermostat — and regenerate the
baseline fixtures above from public sample data.
