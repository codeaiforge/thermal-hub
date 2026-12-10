# Contributing to ThermalHub

Thanks for helping! Bug reports, hardware reports, documentation and code are all welcome.

## Reporting hardware

The most valuable contribution is a report from hardware we haven't seen. Open a
[Hardware support](https://github.com/codeaiforge/thermal-hub/issues/new?template=hardware_support.yml)
issue with the output of:

```bash
sudo -u thermalhub thermalhub --diagnose
liquidctl list --verbose
sensors
```

## Development setup

```bash
git clone https://github.com/codeaiforge/thermal-hub.git && cd thermal-hub
make dev     # .venv with pytest, ruff, pyyaml
make check   # everything CI runs, except package builds
make demo    # dashboard with simulated hardware: http://localhost:8777/?demo
```

Run the service from the source tree against real hardware (stop the installed one first):

```bash
sudo systemctl stop thermalhub
sudo PYTHONPATH=src .venv/bin/python -m thermalhub --config /etc/thermalhub/config.json -v
```

## Guidelines

* **Safety first.** Any change that writes to hardware must keep the guarantees in
  [docs/architecture.md](docs/architecture.md#safety): floors, monotonic curves, 100 % on a lost
  sensor, and hand-back on stop. Add a test for each new write path.
* **No new runtime dependencies** without discussion; the service must stay small.
* Python: `ruff check` and `ruff format` (configured in `pyproject.toml`). Shell: `shellcheck`.
* The dashboard is a single dependency-free HTML file; keep it that way.
* Keep the demo mode in `index.html` in step with new API fields.
* A new endpoint or field goes in `docs/api.md` (its table row) and in the schemas in
  `scripts/openapi.py`; then `make openapi`. The tests fail on a route without a row, a field the
  service returns that no schema lists, or a stale `docs/openapi.json`. Once 1.0 is out, read
  [Versions and stability](docs/api.md#versions-and-stability) before renaming or removing anything.
* Update `CHANGELOG.md` under *Unreleased*.

## Pull requests

1. Fork, create a branch from `main`, keep the change focused.
2. `make check` must pass.
3. Describe what you changed, how you tested it and on which hardware.

By contributing you agree that your contribution is licensed under the
[GPL-3.0-or-later](LICENSE).

## Releasing (maintainers)

1. Update the version in `pyproject.toml` and `src/thermalhub/__init__.py`, and move *Unreleased*
   to a new section in `CHANGELOG.md`.
2. Write the release notes in `docs/releases/vX.Y.Z.md`, following the previous release's file.
3. Commit, then create a signed tag (`git tag -s vX.Y.Z`) and push `main` before the tag.
4. The *Release* workflow checks the versions and the notes file, builds and install-tests the
   packages, publishes the GitHub release with those notes and updates the live demo.
