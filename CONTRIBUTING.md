# Contributing to CookDex

Thanks for your interest in contributing! CookDex is open source under the [AGPL-3.0 license](LICENSE).

## Getting Started

1. Fork the repository and clone your fork
2. Follow [Local Dev](docs/LOCAL_DEV.md) to set up your environment
3. Create a branch for your change: `git checkout -b my-feature`
4. Make your changes
5. Run the test suite: `python -m pytest`
6. Run the lint and security gate: `python -m ruff check src tests` and
   `python -m bandit -r src -ll -b .bandit-baseline.json`
7. Build the frontend: `cd web && npm run build`
8. Run the web tests: `npm --prefix web test`
9. Push and open a pull request

CI runs `pytest` on Ubuntu and Windows across Python 3.11 and 3.12. Its other
checks run on Ubuntu, with Python 3.12 where they use Python: lint and security,
the direct database tests, packaging, the Docker image build, and the frontend
build, web tests and UI smoke test. So `pytest` passing locally does not
guarantee a green build.

## Development Setup

```bash
pip install -e ".[dev]"
cd web && npm install && cd ..
```

See [docs/LOCAL_DEV.md](docs/LOCAL_DEV.md) for detailed instructions including Vite dev server setup for hot reloading.

## Project Structure

| Directory | Contents |
|---|---|
| `src/cookdex/` | Python backend — tasks, API client, DB client |
| `src/cookdex/webui_server/` | FastAPI web server, routers, state store |
| `web/src/` | React frontend — `App.jsx` shell plus `pages/`, `features/` and `components/` |
| `web/src/features/` | Newer UI built per feature, with its data hooks next to its components |
| `web/src/styles/` | CSS (no preprocessor): `tokens.css`, shared base and shell files, then one file per feature, loaded in order by `index.css` |
| `tests/` | pytest test suite |

## Guidelines

- **Tests**: All changes should pass the existing test suite. Add tests for new functionality.
- **Frontend libraries**: Use a well-maintained library when it does real work (for example TanStack Query for server data and Radix primitives for dialogs and menus). Keep the gzipped bundle lean, and prefer small, unstyled primitives over full component kits.
- **CSS**: Styles live in `web/src/styles/`, one file per feature plus shared base and shell files. Use the tokens in `tokens.css` (colors like `--accent`, and scales like `--radius`, `--text-sm`, `--space-3`) instead of raw values. Many class names are shared across features (the review sheet, job cards), so all CSS loads up front; a new file must be added to `index.css`.
- **Server data**: Fetch it with TanStack Query (`useQuery`), and after a change invalidate the key it affects (for example `["runs"]`) instead of reloading. Pages other than the Library are lazy-loaded from `App.jsx`.
- **Task results**: Report what a task did with `cookdex.reporting.emit_summary(dict)`, not a hand-printed `[summary]` line. It still writes that log line, and it also stores the result with the run, where the web UI reads it from `GET /api/v1/runs/{id}/result`.
- **New jobs**: Register a task with the `lane` and `writes` it needs (see `webui_server/lanes.py`). The defaults, the heavy lane and writes to everything, are always safe: the run goes one at a time like every job did before 2026.10.2. Only short changes belong in the light lane, which can run beside a long job when their writes don't overlap. Send Mealie requests through `MealieApiClient` so they count toward the shared limit on requests to Mealie (`mealie_slots.py`, `MEALIE_MAX_PARALLEL_REQUESTS`).
- **Security**: Never log secrets. Use parameterized SQL. Validate user input at system boundaries.
- **Keep it simple**: Prefer the minimum change that solves the problem. Don't add abstractions for hypothetical future needs.

## User Docs

User docs live at [knownframe.com/cookdex/docs](https://knownframe.com/cookdex/docs/), which the maintainer updates. If a change alters what users see or do, say in the pull request which docs page needs a matching update. The files in `docs/` other than LOCAL_DEV, PROVIDERS, API and RELEASE are pointers to that site; don't add user docs back here. The app's Help page and job sheets link to those pages instead of carrying their own copy, so new help text goes on the site, not into `web/src/constants.js`.

## Reporting Issues

- **Bugs**: Use the [bug report template](https://github.com/thekannen/CookDex/issues/new?template=bug_report.md)
- **Features**: Use the [feature request template](https://github.com/thekannen/CookDex/issues/new?template=feature_request.md)
- **Security**: See [SECURITY.md](SECURITY.md) for responsible disclosure
