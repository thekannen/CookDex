# Third-party licenses

CookDex is licensed under the [AGPL-3.0](LICENSE). It bundles the third-party software below, which keeps its own license. Each release's review adds any dependency that is new or changed (see [docs/RELEASE.md](docs/RELEASE.md), R5).

## Fonts

The web app bundles these fonts through [Fontsource](https://fontsource.org). They are licensed under the [SIL Open Font License, Version 1.1](https://openfontlicense.org/open-font-license-official-text/) (OFL-1.1), which allows bundling them with software under any license, as long as the fonts keep their copyright notice and license. Each package's `LICENSE` file, shipped in `node_modules` and copied by the build, holds the full text.

| Font | Package | Version | License | Copyright |
|---|---|---|---|---|
| Inter | `@fontsource-variable/inter` | 5.3.0 | OFL-1.1 | Copyright 2016 The Inter Project Authors ([rsms/inter](https://github.com/rsms/inter)) |
| Bricolage Grotesque | `@fontsource/bricolage-grotesque` | 5.3.0 | OFL-1.1 | Copyright 2022 The Bricolage Grotesque Project Authors ([ateliertriay/bricolage](https://github.com/ateliertriay/bricolage)) |
| Cascadia Code | `@fontsource/cascadia-code` | 5.3.0 | OFL-1.1 | Copyright Microsoft Corporation ([microsoft/cascadia-code](https://github.com/microsoft/cascadia-code)). Fontsource's package names "Google Inc." in its license file; Microsoft is the upstream author. |
