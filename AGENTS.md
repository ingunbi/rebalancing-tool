# Working on Rebalancing Tool

- Start with [the user guide](docs/USER_GUIDE.md) and [the developer guide](docs/DEVELOPMENT.md). Run commands from the repository root and validate changes in demo mode with fixture data.
- On macOS or Linux, create the environment with `python3 -m venv .venv`, then run `.venv/bin/python -m pip install -e '.[dev]'` and `.venv/bin/python -m pytest -q`. Node.js on PATH is needed for the frontend regression checks. On Windows, use the [PowerShell commands in the user guide](docs/USER_GUIDE.md#내-컴퓨터에-설치).
- For a running demo, use `.venv/bin/rebalance --targets targets.example.yaml ui --demo --no-browser` and check the local URL printed by the server. For a read-only CLI test, use `.venv/bin/rebalance --targets targets.example.yaml plan --demo`.
- Keep credential fields in `.env.example` blank and use only fictional fixtures in source, tests, screenshots, and bug reports. The operator puts the issued credentials in their local `.env`. If credentials have not been configured, explain the account-specific variable names and official issuance steps. Never ask for secrets or account numbers in chat, issues, or commit messages.
- Do not submit, amend, or cancel orders on a real or KIS paper account while developing or testing. The browser demo's broker is offline and can exercise order flows with virtual balances.
- Keep order confirmation, origin checks, CSRF checks, and idempotency behavior in place. Broker-specific changes should include a test using a fake provider or client.
- The GitHub Pages build is a browser demo. The KIS-connected app runs on the user's own machine. Build Pages assets with `python demo-site/build.py --site dist/pages`.
