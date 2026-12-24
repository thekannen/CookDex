# Third-party licenses

CookDex is licensed under the [AGPL-3.0](LICENSE). It bundles the third-party software below, which keeps its own license. Tools used only to build or test it (the `dev` extra in `pyproject.toml` and `devDependencies` in `web/package.json`) aren't shipped, so they aren't listed. Each release's review adds any dependency that is new or changed (see [docs/RELEASE.md](docs/RELEASE.md), R5).

## Fonts

The web app bundles these fonts through [Fontsource](https://fontsource.org). They are licensed under the [SIL Open Font License, Version 1.1](https://openfontlicense.org/open-font-license-official-text/) (OFL-1.1), which allows bundling them with software under any license, as long as the fonts keep their copyright notice and license. Each package's `LICENSE` file, shipped in `node_modules` and copied by the build, holds the full text.

| Font | Package | Version | License | Copyright |
|---|---|---|---|---|
| Inter | `@fontsource-variable/inter` | 5.3.2 | OFL-1.1 | Copyright 2016 The Inter Project Authors ([rsms/inter](https://github.com/rsms/inter)) |
| Bricolage Grotesque | `@fontsource/bricolage-grotesque` | 5.3.2 | OFL-1.1 | Copyright 2022 The Bricolage Grotesque Project Authors ([ateliertriay/bricolage](https://github.com/ateliertriay/bricolage)) |
| Cascadia Code | `@fontsource/cascadia-code` | 5.3.1 | OFL-1.1 | Copyright Microsoft Corporation ([microsoft/cascadia-code](https://github.com/microsoft/cascadia-code)). Fontsource's package names "Google Inc." in its license file; Microsoft is the upstream author. |

## Python packages

The direct runtime dependencies in `pyproject.toml`, including the `db` extra, which the Docker image installs. Each brings its own dependencies, which aren't listed here. `pyproject.toml` mostly sets minimum versions, so an image may ship newer ones; the version shown is the one the license was read from. Each installed package's metadata and license files hold the details.

| Package | Version | License |
|---|---|---|
| `apscheduler` | 3.11.4 | MIT |
| `beautifulsoup4` | 4.15.0 | MIT |
| `cryptography` | 51.0.1 | Apache-2.0 OR BSD-3-Clause |
| `fastapi` | 0.168.4 | MIT |
| `ingredient-parser-nlp` | 2.10.0 | MIT |
| `json-repair` | 0.64.10 | MIT |
| `langdetect` | 1.0.9 | Apache-2.0 (its license and notice files; the package metadata also says MIT) |
| `lark` | 1.3.1 | MIT |
| `lxml` | 6.2.1 | BSD-3-Clause |
| `paramiko` (`db` extra) | 5.1.0 | LGPL-2.1 |
| `psycopg2-binary` (`db` extra) | 2.9.13 | LGPL-3.0-or-later, with an OpenSSL linking exception |
| `pydantic` | 2.14.4 | MIT |
| `python-dotenv` | 1.2.4 | BSD-3-Clause |
| `python-slugify` | 9.2.1 | MIT |
| `PyYAML` | 6.0.5 | MIT |
| `rapidfuzz` | 3.14.7 | MIT |
| `recipe-scrapers` | 15.14.0 | MIT |
| `requests` | 2.34.2 | Apache-2.0 |
| `sshtunnel` (`db` extra) | 0.5.1 | MIT |
| `starlette` | 1.11.2 | BSD-3-Clause |
| `text-unidecode` | 1.3 | Dual: Artistic License, or GPL version 2 or later |
| `titlecase` | 2.4.1 | MIT |
| `tzdata` | 2026.6 | Apache-2.0 |
| `tzlocal` | 5.4.5 | MIT |
| `urllib3` | 2.8.1 | MIT |
| `uvicorn` | 0.58.0 | BSD-3-Clause |
| `w3lib` | 2.6.0 | BSD-3-Clause |

Two of these are LGPL: `psycopg2-binary` and `paramiko`. Both are used only for the direct database connection. `text-unidecode` lets you choose between the Artistic License and the GPL.

## Web packages

The `dependencies` in `web/package.json`, other than the fonts above. The version shown is the one the license was read from.

| Package | Version | License |
|---|---|---|
| `@radix-ui/react-dialog` | 1.3.6 | MIT |
| `@tanstack/react-query` | 5.108.9 | MIT |
| `date-fns` | 4.4.0 | MIT |
| `react` | 18.3.1 | MIT |
| `react-dom` | 18.3.1 | MIT |
| `wouter` | 3.13.0 | Unlicense |

## Bundled assets

- **"Download on the App Store" badge** (`web/src/assets/app-store-badge-black.svg`): Apple's artwork, used under [Apple's marketing guidelines](https://developer.apple.com/app-store/marketing/guidelines/). It is not open-licensed.
- **Forked icons and CookDex branding** (`web/src/assets/forked-icon-*.png`, `branding/`, `web/public/`): the maintainer's own.
