# Working on Rebalancing Tool

- Start with [the user guide](docs/USER_GUIDE.md) and [the developer guide](docs/DEVELOPMENT.md). Validate changes in demo mode with fixture data.
- Install with `python -m pip install -e '.[dev]'` and run `python -m pytest -q` with Node.js on PATH. The static frontend is tested by Python tests that invoke Node.js.
- For a running demo, use `rebalance --targets targets.example.yaml ui --demo --no-browser`. For a read-only CLI test, use `rebalance --targets targets.example.yaml plan --demo`.
- Keep `.env.example` blank and use only fictional fixtures in source, tests, screenshots, and bug reports. The operator puts issued KIS credentials in their local `.env`. Never ask for secrets or account numbers in chat, issues, or commit messages.
- Do not submit, amend, or cancel orders on a real or KIS paper account while developing or testing. The browser demo's broker is offline and can exercise order flows with virtual balances.
- Keep order confirmation, origin checks, CSRF checks, and idempotency behavior in place. Broker-specific changes should include a test using a fake provider or client.
- The GitHub Pages build is a browser demo. The KIS-connected app runs on the user's own machine. Build Pages assets with `python demo-site/build.py --site dist/pages`.
