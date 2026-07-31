# Contributing

1. Create a virtual environment and install dev dependencies:
   ```bash
   python -m venv .venv && source .venv/bin/activate
   pip install -e ".[dev]"
   ```
2. Run the test suite before opening a PR:
   ```bash
   pytest tests/unit tests/integration tests/simulation -v
   ```
3. Format and lint:
   ```bash
   black src tests
   ruff check src tests
   ```
4. Keep the layering rule: `mission` may depend on `control`, `gis`,
   `hal`, `safety`, `logging` — nothing below `mission` should import
   `mission` or `application`. Hardware access always goes through
   `hal.interfaces` Protocols, never directly through `serial`/`RPi.GPIO`/etc.
5. Use semantic commit messages (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`).
