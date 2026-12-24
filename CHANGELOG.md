# Changelog

All notable changes to CookDex are documented here.

## [Unreleased]

## [2026.12.6] - 2026-12-24

"Leave as is" that lasts, and clearer database tunnel errors: published as `latest` and `v2026.12.6`. Upgrading needs nothing from you.

### Fixed

- **The "Leave as is" list keeps itself up to date** — recipes that are no longer in Mealie drop off it after a cleanup or its preview (for choices made from this version on), and one saved without a "last changed" time gets one, so it's checked again after you edit it (#225).
- **"Leave as is" survives CookDex's own edits** — tagging a recipe, tidying its yield or parsing its ingredients no longer puts it back up for review. Your own edits in Mealie still do (#225).
- **Clearer reasons when the database tunnel doesn't work** — CookDex now says when the SSH host doesn't allow forwarding, when nothing answers on the database port, when the host's key is of a new type, and when the host is refusing connections for a while after failed logins (#240).
- **A Mealie host that's switched off is noticed in 10 seconds**, not over a minute, when connecting over SSH (#240).
- **The tunnel setup script checks that forwarding works**, so it no longer reports success on a host that has it turned off (#240).
- **A master key you set yourself keeps working after updates** — cryptography 51 reads some keys differently, such as those from `openssl rand -base64 32`, which would have left saved secrets unreadable. CookDex now reads them the same way whatever the version. Keys CookDex made for itself were never affected.

### Internal

- RapidFuzz 4, used to spot near-duplicate foods and match parsed ingredients to Mealie's. It finds the same matches as before.
- One CI job tests the exact package versions the Docker image installs, and web app tests no longer write run logs into the repo (#241).
- Minor and patch updates to the Python and web packages, including FastAPI, Starlette, uvicorn, urllib3 (GHSA-rhw4-jf8v-p749), Radix and Vite.
- cryptography 51, used to encrypt saved secrets and make the self-signed certificate.

## [2026.12.6-beta.1] - 2026-12-24

Published as `beta` and `v2026.12.6-beta.1` only. The same changes as 2026.12.6 above.

## [2026.12.5] - 2026-12-22

Connect Mealie by signing in: published as `latest` and `v2026.12.5`. Upgrading needs nothing from you.

### Added

- **Connect Mealie by signing in** — setup and Settings can take your Mealie username and password instead of an API token. CookDex signs in once, makes itself an API key named CookDex, and keeps only the key: the password is never stored or logged. Signing in again replaces the key it made. If the account can't do everything CookDex needs, it says so. Pasting a token still works, and is the way to connect when Mealie only allows single sign-on (#190).

### Changed

- **Database connections over SSH use paramiko 5** — it no longer supports some old, weak SSH methods, so an SSH server that offers only those can't be used. The security advisory that applied to the older version (PYSEC-2026-2858) no longer does (#240).
- **Clearer reasons when an SSH connection fails** — a changed host key, a refused login and a server that can't be reached now each say so, including on a first connection.
- **Main pages are links** — the pages in the sidebar can be opened in a new tab, and screen readers announce them as links.
- **Approval reasons are visible** — on Back Up Mealie, an editor sees why a button is off as text, not only when hovering over it.

### Fixed

- **A run no longer shows "succeeded" for a moment before it turns out to have failed.**
- **Units `T` and `t` stay apart** — importing units treated them as one, and Organize suggested merging them. Longer names still ignore case. When a file has `g` and Mealie has `G`, the import leaves it out and says so.
- **The taxonomy audit reads accents and other alphabets** — it dropped every letter outside a–z, so all Cyrillic tags looked alike, and "Crème" and "Creme" didn't.
- **"Leave as is" clicks at the same moment both count**, and two Organize runs at once keep each other's notes about cookbook filters.
- **Discover's "Added N" counts only sources it really added.**
- **Rejected requests no longer repeat what was sent**, which could include a password.
- **Settings are saved all together or not at all**, so a save that fails can't leave a key with the wrong address.
- **The settings API can put a setting back to its default** by sending an empty value.
- **A slug repair that succeeds another way isn't marked as failed.**

### Internal

- Every job's preview is now tested to write nothing to Mealie, and the browser smoke test checks that the previews it starts succeed (#239).
- The run log and job option code moved out of the classic Tasks page (#237).

## [2026.12.5-beta.1] - 2026-12-22

Published as `beta` and `v2026.12.5-beta.1` only. The same changes as 2026.12.5 above.

## [2026.12.4] - 2026-12-12

Works with Mealie 3.33: published as `latest` and `v2026.12.4`. Upgrading needs nothing from you.

### Changed

- **Works with Mealie 3.33** — Certified against Mealie v3.33.0: reviewed the release and the changes to Mealie's API and database, then ran all 21 non-AI job scenarios, as previews and as live runs, on API and direct-database (PostgreSQL) connections, on a library upgraded from 3.32 as an existing install would be. Mealie 3.33 removes nothing CookDex uses and changes nothing in its database. A recipe's "last made" date can now be cleared in Mealie; duplicate cleanup handles recipes without one. A step's duration and its ingredient links survive a live ingredient parse, a recipe deleted through a database connection still takes its meal plan entries with it, and a restored recipe keeps its owner. Link ingredients needs no change: Mealie 3.33 parses the same way as 3.32, and all 529 test lines matched Mealie 3.33's own parser. The note shown for an untested Mealie version now starts after 3.33.

## [2026.12.3] - 2026-12-09

Fixes live runs on Mealie 3.32 libraries where nothing was saved: published as `latest` and `v2026.12.3`. Upgrading needs nothing from you.

### Fixed

- **Live runs saved nothing on some Mealie 3.32 libraries** — Mealie 3.32 can write the same "last changed" time two ways (`+00:00` in the recipe list, `Z` for a single recipe). CookDex compared them as text, so a live Tag & Categorize, AI categorize or Link ingredients run skipped every recipe as "changed in Mealie during the run". CookDex now compares the times themselves. Recipes you chose to leave as is stay that way, and cached recipe text is still reused. Thanks to @jgkelly for the report and diagnosis (#253).
- **Automations refuse a gap under 5 minutes when saved** — an automation that was switched off could be saved to run every few minutes. It couldn't be switched on, but its card still read "Every 4 minutes". Saving now asks for 5 minutes or more, on or off.
- **A schedule that can't be restored says so plainly** — when CookDex starts and can't set up a schedule for an unexpected reason, the Automations page now says it couldn't be restored and points to the server log, instead of showing the raw error.
- **Clearer wording** — the automation builder no longer says an owner approves "once": approval is needed again after an editor changes the steps or settings. The direct-database error for a changed SSH host key names the "Find and save over SSH" button, not the old Detect button. The "every N hours" field has an accessible name for screen readers.

## [2026.12.2] - 2026-12-02

Works with Mealie 3.32: published as `latest` and `v2026.12.2`. Upgrading needs nothing from you.

### Changed

- **Works with Mealie 3.32** — Certified against Mealie v3.32.0: reviewed the release and the changes to Mealie's API and database, then ran all 21 non-AI job scenarios, as previews and as live runs, on API and direct-database (PostgreSQL) connections, on a library upgraded from 3.31 as an existing install would be. Mealie 3.32 removes nothing CookDex uses. Its database adds a meal plan order and an AI setting, and a recipe deleted through a database connection still takes its meal plan entries with it. A step's duration and its ingredient links survive a live ingredient parse, and a restored recipe keeps its owner. Imports in Mealie 3.32 also keep the tools a recipe page lists, so recipes added with Discover can now come with tools. The note shown for an untested Mealie version now starts after 3.32.
- **Link ingredients follows Mealie 3.32** — CookDex reads ingredients with the same library version as Mealie 3.32 (ingredient-parser-nlp 2.10.0), and a second measurement such as "(2 tbsp)" now counts toward how sure a line's note is, as in Mealie 3.32. In tests, all 1,040 lines matched Mealie 3.32's own parser. On Mealie 3.31 and older, how sure CookDex is about a line can differ a little from Mealie's own parser, and so can a few food names: in the same test, 44 lines, mostly page text like "Seattle, WA - Oct 5", differed from 3.31.

## [2026.12.1] - 2026-12-01

The stable release of everything in the 2026.12.1 betas: published as `latest` and `v2026.12.1`. It adds no new features. Coming from 2026.11.4, it brings the fixes from a review of the whole app:

- **Recipes are safer during cleanups.** Duplicates are only recipes from the same web page, units that differ only by case stay apart, the ingredient parser keeps every line, and nothing is sent to Mealie twice after a slow answer.
- **Edits made in Mealie during a long run aren't overwritten.** The parser, the rule tagger, the AI tagger and the junk filter check a recipe again just before they save or delete it.
- **Restoring a deleted recipe brings back its attached files,** can't make a second copy, and lists what can't come back.
- **Approval belongs to an automation's exact steps.** An editor can no longer run different steps under an automation an owner approved.
- **Direct database mode is safer and says what went wrong.** CookDex checks the Mealie host's SSH key and keeps the trusted key when the container is recreated. Detect no longer sends the database password to the browser, the SSH key is no longer copied into the container's `/tmp`, and a job that can't use the database says why instead of quietly using Mealie's API.
- **Settings refuse values jobs can't use,** and connection tests say why they failed.
- **An automation says and keeps how often it runs.** The Automations page shows the real interval, such as "Every 5 minutes", and saving an automation no longer changes its timing unless you change it.
- **The web app** recovers from an expired session, asks before "Run now" changes Mealie, and meets contrast guidelines for warnings and keyboard focus.

**Upgrading needs nothing from you.** What CookDex does by itself on the first start, and where it tells you:

- `MEALIE_BASE_URL` and `MEALIE_API_TOKEN` in a compose file are saved in Settings as the Mealie address and API key. Settings says so, and that the old lines can go.
- An automation made from an old Data Maintenance schedule is changed so it no longer deletes, renames or merges. It stays on and approved, with a note on the Automations page.
- A schedule set to run more often than every 5 minutes is slowed to 5 minutes and stays on, with a note. An automation that only backs up keeps running.
- Direct database mode trusts the Mealie host's SSH key on the first database connection and prints its fingerprint in that run's log.

**What changes from now on:**

- An automation needs an owner's approval again whenever its steps or settings change, and a backup started by an editor needs an owner's approval.
- Detect, now "Find and save over SSH", saves what it finds straight away.
- A run capped to a few recipes (the parser's, the AI tagger's or re-import's "at most") takes them in name order, not newest first.

**Only if you run jobs from the command line:** a job previews unless given `--apply` or `DRY_RUN=false`, and says so when it previews by default. The old variable names aren't read there; use `MEALIE_URL` and `MEALIE_API_KEY`.

The beta notes below have the details. Before release, the betas went through a four-part review (security, data integrity, correctness and tests), and they were tested against a 12,194-recipe Mealie library, including the upgrade from 2026.11.4 with Direct database mode and a backup automation in place.

## [2026.12.1-beta.5] - 2026-11-30

The fifth 2026.12.1 beta: published as `beta` and `v2026.12.1-beta.5` only; `latest` stays on 2026.11.4. It fixes how the Automations page shows and saves an automation that runs more often than hourly, found while testing the upgrade from 2026.11.4.

### Fixed
- **An automation says how often it really runs** — One that runs more often than hourly, or every so many minutes, read as "Every hour" or a rounded number of hours. It now reads "Every 5 minutes", "Every 90 minutes" or "Every 2 days", as it runs.
- **Editing an automation keeps when it runs** — Saving an automation stored the timing the form showed, so a 5-, 30- or 90-minute one became hourly or every 2 hours, one every 2 days became every 23 hours, and every other one started its count again from the save, even when only its name or steps changed. The form now offers "Keep every 5 minutes" (and so on) for an interval it doesn't list, and a save that leaves the timing alone keeps it exactly. Switching such an automation back on starts it one interval from then, not an hour.
- **One note in Settings for what CookDex took from the compose file** — The notes about settings copied from the compose file and about the old Mealie names are now one note with one "Got it".
- **The startup log names the old Mealie variables once** — It was printed and logged as a warning, so the console showed it twice. The log file still has it.

## [2026.12.1-beta.4] - 2026-11-29

The fourth 2026.12.1 beta: published as `beta` and `v2026.12.1-beta.4` only; `latest` stays on 2026.11.4. It carries everything in 2026.12.1-beta.3, whose image was never published because its build hung, and fixes that build. The app itself is unchanged from beta.3.

### Fixed
- **The ARM64 image builds again** — The image's web files are now built once, on the build machine's own platform, rather than under emulation for each platform. The ARM64 build hung there after the Node base image changed.

## [2026.12.1-beta.3] - 2026-11-29

The third 2026.12.1 beta: published as `beta` and `v2026.12.1-beta.3` only; `latest` stays on 2026.11.4. It makes the upgrade from 2026.11.4 work without anyone having to change a setting or approve something again.

### Fixed
Upgrading from 2026.11.4 needs nothing from you:
- **The old Mealie variable names are saved in Settings** — An install that still sets `MEALIE_BASE_URL` or `MEALIE_API_TOKEN` in its compose file gets them saved once, under `MEALIE_URL` and `MEALIE_API_KEY` (the token encrypted), unless the new name is already set. The startup log and Settings say so, and that the old line can go. The old names are still not read when a job runs.
- **A Data Maintenance automation CookDex repaired keeps its approval** — An automation made from an old Data Maintenance schedule is changed so it no longer deletes, renames or merges. It does less than before, so it stays approved. On the 2026.12.1 betas the repair withdrew the approval; it is given back once where the database shows the repair did it and nobody has changed or decided on the automation since. The Automations page notes what CookDex changed until an owner dismisses it or edits the automation.
- **A schedule set to run more often than every 5 minutes is slowed, not switched off** — Older versions allowed any interval on the schedules page. It now runs every 5 minutes and stays on, with a note on the automation. New ones under 5 minutes are still refused.
- **A schedule with no start time keeps running** — Older versions let a schedule leave its start time out; turning it into an automation switched it off. It now counts from its last run, or when it was made, as before, and stays on. A new automation still needs a start time.
- **`DRY_RUN=false` still writes from the command line** — A job run as a module previews unless given `--apply`; an explicitly set `DRY_RUN=false` (or 0, no, off) now writes too, as it did in 2026.11.4. `DRY_RUN=true` and `--dry-run` still keep a preview. A job that previews only because it was given neither says so at the start and the end. Jobs started from the web app are unchanged.

## [2026.12.1-beta.2] - 2026-11-29

The second 2026.12.1 beta: published as `beta` and `v2026.12.1-beta.2` only; `latest` stays on 2026.11.4. It brings the follow-ups from testing the first beta against a real Mealie library, mostly in Direct database mode and Settings.

### Security
- **Detect no longer sends the database password to the browser** — In 2026.11.4 and the 2026.12.1 beta, Detect (Settings, Direct database) answered with the whole connection string, password included, and the page held it until it was saved. Detect, now "Find and save over SSH", saves what it finds straight away, on the server and encrypted like any other key, with the SSH host, user and key it came through. It replaces a connection string saved before, and says so when it does. It shows only the host, port, database, user and whether a password was found. Use Test connection afterwards to check it.
- **The SSH key is no longer copied into the container's `/tmp`** — The container copied the mounted key to `/tmp/.ssh-app` so CookDex could read it. A key CookDex can read is now used where it is mounted; one it can't (owned by root, mode 600) is kept in memory only (`/dev/shm`), gone when the container stops. A copy left in `/tmp/.ssh-app` by an earlier version is removed at startup.

- **A request can't slip past the size limit** by sending a chunked body with a small `Content-Length` as well.
- **A trusted host showing a different kind of SSH key is refused,** like a changed key, instead of the new key being added.
- **The image's HTML parser is up to date** — `soupsieve` 4.1.3 instead of 2.10, which had three advisories. CI now also checks every package the image installs.

### Fixed
- **Backup automations keep running after the upgrade** — A backup didn't need approval in 2026.11.4, so an automation or schedule that only backs up never got one, and since a backup now counts as a change every scheduled run was skipped. On the first start of this version, enabled automations whose only approval-gated steps are backups are approved once. Anything that changes recipes or tags still needs an owner.
- **The AI tagger leaves a recipe edited during the run alone** — It read each recipe again just before saving and skips one that changed, as the rule tagger does, instead of putting back the lists it read at the start.
- **Detect in Docker says what went wrong** — the image has no `ssh` program, so a refused login read "key not found or path not allowed". A Mealie on SQLite no longer gets a useless connection string saved over yours; Detect saves nothing and says why.
- **Back Up Mealie can't be started by an editor without approval** — Run now and Save automation are switched off with the reason, instead of failing with "forbidden".
- **Yields with a size per serving are read** — "4 servings (1 cup each)", "Makes 8 (4 oz) burgers" and "2 dozen (1 tbsp each)" become a servings count instead of being left for review. "One 9-inch pie" is still left for review.
- **Edits made in Mealie during a run are kept** by the junk filter (a recipe changed since it was checked isn't deleted) and when cookbook filters are repointed after a merge (each cookbook is read again first).
- **The rule tagger and slug repair honour `DRY_RUN=true`** when run from the command line, and the rule tagger no longer reports its own saved change as "changed in Mealie" after a save that timed out.
- **Settings** — An infinite Discover crawl delay is refused; Ollama's "no limit" (-1) and "decide yourself" (0) values are accepted. The OpenAI connection test fails on a redirect instead of passing. The reason a job couldn't use the database clears when you change a database setting or Test connection works.
- **Discover tries a page again when its download stalls** instead of rejecting it for good, and reads a page that names a character set Python doesn't know.
- **Database mode doesn't stop or slow down silently** — Since the 2026.12.1 beta the database tunnel refused a host until Detect had been run, so an install set up with 2026.11.4 lost database mode on upgrading. The tunnel now trusts the host on first connect, as Detect always has. A job that can't use the database for any reason now says why under "Worth a look" and in Settings, Direct database, instead of quietly using Mealie's API.
- **Test DB and Detect say why a connection was refused** — the host key changed, the key file can't be read, the login was refused, or the host didn't answer, instead of an error's class name or "SSH connection failed".
- **Settings refuse values jobs can't use** — A language or yes/no value outside its list, a number setting that isn't a number or is out of range (like Requests to Mealie at once), and an address that isn't http or https with a host name are refused when saved. Values saved earlier keep working. Pasted keys are trimmed when saved through the API too, not only on the Settings page.
- **The Automations page says when an automation's approval was withdrawn,** so its scheduled runs are skipped, and how to approve it again.
- **A parser preview capped to a few recipes counts only those** in "Parsed", and a parsed line keeps its original text as written ("1 ½ cups milk" stayed "1 ½", not "1 1/2").
- **A Discover preview leaves out recipes Mealie already has,** as a live run does. When it can't read Mealie's list it says the preview may include some.
- **The recipe list is read from Mealie in a stable order** (by web address, so roughly by name), so no recipe is missed between pages. A run capped to a few recipes (the parser's, the AI tagger's or re-import's "at most") now takes them in that order rather than the order Mealie picked, which was often newest first. Later capped runs still reach the rest: recipes a run finished drop out of the next one.
- **Discarding staged changes on Organize asks first.**
- **A trusted SSH host key is kept when the container is recreated** — Detect and the database tunnel kept trusted host keys in `/tmp` inside the image, so a recreated container forgot them and the next Detect trusted whatever key the host showed. They are now kept in `known_hosts` next to `state.db` (`/app/cache/webui`), readable only by CookDex. Nothing to do after upgrading: the first database connection trusts the host's key, records it and says so in that run's log with its fingerprint; after that a different key is refused. Outside Docker, keys already in your own `~/.ssh/known_hosts` still count, and CookDex never writes there.
- **The database tunnel setup script works on macOS and with a key that has no `.pub`** — It makes the missing public key from the private key, and edits `compose.yaml` without GNU-only `sed -i`.
- **Load models for OpenAI lists the models your key can use,** newest included, instead of a fixed list that offered `o4-mini` and `o3-mini`. A model the key can't use now says so instead of "Request failed with HTTP 404."
- The Discover "At most" choice has its own name for screen readers, and Recently deleted now says a restored recipe gets its attached files back too.

### Added
- **A note when Mealie is older or newer than the tested range** (3.21 to 3.31), in the connection test and at the top of each page for owners until they dismiss it. It comes back once for each new Mealie version.
- **A hint when `MEALIE_BASE_URL` or `MEALIE_API_TOKEN` is still set** — at startup and in the Mealie connection test, saying to use `MEALIE_URL` and `MEALIE_API_KEY`. They are still not read.

### Changed
- The Docker image installs exact Python package versions from `constraints.txt`, so rebuilding a release gets the same packages.
- The unused `configs/taxonomy` files moved to `docs/archive/taxonomy`.

## [2026.12.1-beta.1] - 2026-11-28

The first 2026.12.1 beta: published as `beta` and `v2026.12.1-beta.1` only; `latest` stays on 2026.11.4. It brings the fixes from a whole-repo review of security, data safety, correctness, tests and upkeep. It hasn't been tested against a real Mealie library yet; that is what this beta is for.

**Before you upgrade:**
- `MEALIE_BASE_URL` and `MEALIE_API_TOKEN` are no longer read. Use `MEALIE_URL` and `MEALIE_API_KEY`, or the Settings page.
- An automation needs an owner's approval again whenever its steps or settings change. An automation that was made from an old Data Maintenance schedule has its approval withdrawn once, so an owner can check what it does.
- Plain schedules can run at most every 5 minutes, and a backup started by an editor needs an owner's approval.
- Jobs run from the command line preview unless given `--apply`. The web app is unchanged.

### Fixed: keeping recipes safe
- **An old schedule can't start deleting on its own** — A Data Maintenance schedule that only parsed and tagged became an automation that also deleted duplicates, renamed and merged. It now does only what the schedule did.
- **Duplicates are only recipes from the same web page** — Recipes whose source was the same plain text, like "Grandma", or the same page with a different `#section`, were treated as copies. A recipe Mealie lists twice is no longer both the copy kept and the one deleted.
- **Units that differ only by case stay apart** — `T` (tablespoon) and `t` (teaspoon) were merged as duplicates.
- **The ingredient parser keeps every line** — Short lines like "To serve: lime wedges" were dropped as headers. A real header becomes the next ingredient's section title. Lines with ½ and other fraction characters parse again.
- **Nothing is sent to Mealie twice** — A slow or failed answer made CookDex repeat a create, import or merge, which could duplicate a recipe or report a merge that worked as failed.
- **Edits made in Mealie during a long run aren't overwritten** — The parser and rule tagger check the recipe again just before saving.
- **Cookbooks keep working after a merge** — A cookbook's filter is repointed straight after each merge, and a run that was stopped in between finishes the job next time.
- **Restoring a deleted recipe** — A failed restore no longer leaves a stub recipe, a retried one can't make a second copy, and a recipe's own files are now kept with it. The restore screen lists what can't come back, such as comments and ratings.
- **Cleanup is more careful** — Recipes in other languages go to review instead of being deleted as "not a recipe". Names keep "Make-Ahead", hyphens and trailing numbers like "French 75". Yields like "One 9-inch pie" or "500 ml" are left for review instead of becoming a servings count, and "1 1/2 dozen" is 18.
- **Re-import leaves a recipe alone when the page gives much less than the recipe has,** skips recipes you chose to leave as they are, and no longer marks an empty page as done.
- **Discover stops when it can't check for duplicates** instead of importing anyway, and looks past the first 1,000 pages of a large site.
- **A preview automation skips steps that can't be previewed** (a backup, a restore) and says so.

### Fixed: sign-in, approvals and settings
- **Automations only start from the Automations page** — An editor could run or schedule different steps under an automation an owner had already approved. Approval now belongs to the automation's exact steps.
- **A saved key only goes to the address it was saved for** — in the debug report, the connection tests, and a settings save that was rejected halfway.
- **Sign-in attempts are counted before the password is checked,** so parallel guesses can't get past the limit.
- **The database tunnel checks the Mealie host's key,** and the setup script now makes a key limited to the database port for a user of its own instead of root.
- Requests over 2 MB are refused, HTTPS installs send a strict-transport header, and the key files are created private from the start.

### Fixed: the web app
- **Cancelling the approval prompt no longer locks the Automations page.**
- **"Run now" on an automation that changes Mealie asks first,** and a finished run that changed Mealie no longer reads "Nothing in Mealie has changed yet."
- **An expired session shows the sign-in screen** instead of repeating errors, and a page that fails to load offers Reload instead of going blank.
- **Tools no longer shows hidden jobs.** Organize's "Delete all unused" and "Merge all suggested" act only on the rows you can see.
- **The classic Tasks page** no longer lists or deletes the schedules behind automations, labels runs correctly, and shows a long log whole.
- **Re-categorize All shows what it removes.** It replaces a recipe's tags, categories and tools, and the preview now lists the ones that would go.
- **Accessibility** — The forced password reset and the phone menu are proper dialogs, every setting has a label, warning and success text and the keyboard focus ring meet contrast guidelines, and danger buttons are visible in the light theme.
- Settings no longer swaps a model name you typed, shows why models couldn't be loaded, and trims pasted keys. Copy buttons work without HTTPS.

### Changed
- **The Library keeps its findings** after a narrower preview, such as a names-only cleanup.
- **Removed:** three API routes no page used (`GET /metrics/quality`, and updating or seeding Discover sources through Settings), about 690 lines of unused styles, and four old scripts, now in `docs/archive/scripts/`.
- **For contributors:** the image builds with `npm ci`; CI checks dependency advisories; third-party licenses are listed in `THIRD_PARTY_LICENSES.md`; `docs/API.md` lists every route and a test keeps it that way.

## [2026.11.4] - 2026-11-28

The stable release of everything in the 2026.11.4 betas: published as `latest` and `v2026.11.4`. Coming from 2026.11.3, it brings:

- **Discover, checked against each site's terms.** The suggested sources are refreshed: 125 sites across nine cuisine groups, each checked against its terms of use, with the ones that ban automated access taken off. A banner offers the new suggestions and lists your sources that are no longer suggested. Nothing changes until you choose. (#209)
- **Discover asks an owner to accept its responsible-use terms.** A banner on every page links to them until an owner does. The acceptance is tied to the exact wording and can't be edited by hand.
- **Adding sources works on more sites, and says why it failed.** Sources that point at one section of a site, like a recipes section, stay in that section. (#209)
- **Leave as is.** Recipes a cleanup flags but can't act on, like a page Mealie won't delete or a name that would match another recipe, can be left alone so they stop coming back after every scan.
- **Runs that need attention say so.** A run that finished but didn't fully succeed shows "Needs attention" with the reason, and one that logged errors shows as failed. (#218)
- **Tag & Categorize accepts an AI answer about a single recipe.** Thanks to Gen-X-Jim for the report and fix. (#218)
- **The AI helper works with Gemini, OpenRouter and other OpenAI-compatible services,** picked from a list. (#222)
- **Cleanups keep recipes safe:** a recipe Mealie refuses to delete is skipped instead of failing the job, and a delete that times out keeps its copy in Recently deleted.
- **A redrawn CookDex logo** and an app that follows the brand style guide.

**Before you upgrade:** scheduled Discover runs, and automations with a Discover step, are skipped until an owner accepts the terms on the Discover page.

The beta notes below have the details. Before release, the betas went through a four-part review (security, data integrity, correctness and tests), and the release candidate was tested against a 12,194-recipe Mealie library, with the library scan, cleanup and Discover run as previews and then live.

### Changed since 2026.11.4-beta.5
- **Every page says when Discover has terms to accept** — Until an owner accepts Discover's responsible-use terms, a banner on every other page links to them. Owners see "Review the terms"; editors see that an owner has to accept them.
- **The terms acceptance can't be edited by hand** — Accepting records a fingerprint of the exact wording shown and is signed with CookDex's master key. If the wording changes, or the saved acceptance is changed by hand, an owner has to accept again. An acceptance from an earlier beta needs accepting once more.
- **Small fixes from testing** — On a narrow screen a run's details keep the title readable, a review that "Leave as is" has emptied closes itself, and the warning for one unclassified recipe reads correctly.

## [2026.11.4-beta.5] - 2026-11-28

The fifth 2026.11.4 beta, and the release candidate: published as `beta` and `v2026.11.4-beta.5` only; `latest` stays on 2026.11.3. It brings the fixes from the release review, makes it clear the AI helper works with Gemini and other OpenAI-compatible services, and keeps "Leave as is" and recipe copies safe in every cleanup.

### Fixed
- **"Leave as is" holds everywhere** — A recipe left as is could still be renamed by applying an older review, or removed as a duplicate, and a long list of them could stop every job from starting. Now every cleanup leaves those recipes alone, however long the list.
- **A delete that times out keeps its copy** — If Mealie answered a delete with an error but finished it anyway, the saved copy in Recently deleted could be thrown away too. CookDex now checks whether the recipe is really still there before dropping its copy, and keeps the copy when it can't tell.
- **Sources for one section of a site stay in that section** — If none of the pages CookDex read from a site's sitemap were under the source's section, Discover crawled the whole site instead. It now reads the sitemaps named for that section and visits nothing outside it. The suggested Nosher source finds its recipes this way.
- **Runs that recovered aren't marked failed** — An AI answer that couldn't be read but was retried, or a backup that couldn't trim older ones before a change, no longer marks the run as failed. A run that wrote no results is now checked too.
- **The AI service picker resets** — After saving or discarding, Settings shows the service that's actually saved, and switching service clears the model list.
- **Safer outside requests** — Adding a source doesn't wait on a site's retry delay, robots.txt and sitemap downloads are size-limited, and the AI connection test doesn't follow redirects.

### Changed
- **The AI helper shows it works with Gemini and other compatible services** — "OpenAI or compatible" now has a Service choice: OpenAI, Google Gemini, OpenRouter, or another service with an OpenAI-compatible API. Picking one fills in its address and links to where to get a key. The key and model settings no longer assume OpenAI, and testing a service without a model chosen asks you to pick one instead of failing on OpenAI's default model. (#222)

## [2026.11.4-beta.4] - 2026-11-26

The fourth 2026.11.4 beta: published as `beta` and `v2026.11.4-beta.4` only; `latest` stays on 2026.11.3. Tag & Categorize accepts an AI answer about a single recipe, and a run that finished but needs attention now shows a warning instead of looking fully done. Thanks to Gen-X-Jim for the report and fix (#218).

### Changed
- **Runs that need attention say so** — A run that finished but didn't fully succeed now shows "Finished with a warning", with the reason, in Recent activity, the run's details, Tools and the notice when it ends. That covers warnings in its log, changes it skipped or couldn't make, and recipes the AI couldn't classify. A run that logged errors shows as failed, even if the job itself exited cleanly. Before, all of these showed as finished. (#218)

### Fixed
- **Tag & Categorize accepts an AI answer about one recipe** — Asked about a single recipe, models such as OpenAI's gpt-4o-mini and gpt-4.1-mini often answer with that recipe's entry on its own instead of a list holding it. CookDex treated that as unreadable, retried four more times, and left the recipe unclassified. It now reads it like any other answer. Thanks to Gen-X-Jim for tracking this down. (#218)

## [2026.11.4-beta.3] - 2026-11-24

The third 2026.11.4 beta: published as `beta` and `v2026.11.4-beta.3` only; `latest` stays on 2026.11.3. Recipes a cleanup flags but can't act on can be left as they are, so they stop coming back after every scan, and Organize no longer offers to delete tags a cookbook uses.

### Added
- **Leave as is** — In a cleanup review, "Leave as is" (or "Leave all as is" for a whole list) tells CookDex to stop flagging a recipe: a page Mealie won't delete, or a name that can't be cleaned up without matching another recipe. The Library stops listing it, and cleanups skip it, including scheduled ones, until the recipe changes in Mealie. "N recipes left as is", beside Needs attention, lists them, with Check again to bring any back. Before, those recipes came back after every scan.

### Fixed
- **Tags, categories and tools a cookbook uses aren't offered as unused** — Organize listed a tag with no recipes as unused, and "Delete all unused" included it, even when a cookbook's filter used it. Applying then skipped it, because Mealie won't delete it. It now shows which cookbook uses it, stays out of the unused list, and its Delete button explains why it's unavailable.

## [2026.11.4-beta.2] - 2026-11-24

The second 2026.11.4 beta: published as `beta` and `v2026.11.4-beta.2` only; `latest` stays on 2026.11.3. Discover is clearly locked until its terms are accepted, adding a source explains why it failed, and a recipe Mealie can't delete no longer stops a cleanup.

### Changed
- **Discover is clearly locked until its terms are accepted** — The responsible-use terms now float over the Discover page, and everything under them is dimmed and can't be used until an owner accepts. Before, the run controls just disappeared, which was easy to miss.

### Fixed
- **Adding a source says why it failed** — Instead of "Site is not reachable: HTTP 403", it explains what the site's answer means: the site refused CookDex and may block automated visitors, nothing was found at that address, the site asked CookDex to slow down, or it took too long to answer. (#209)
- **Discover groups with sources switched on can be collapsed** — A group opens on its own when a source in it is on, but clicking its name now closes it, too.
- **One recipe Mealie can't delete no longer stops the cleanup** — Mealie sometimes refuses to delete a recipe because of leftover rows in its own database, answering with a confusing "Recipe already exists" (a known Mealie bug, [mealie#6890](https://github.com/mealie-recipes/mealie/issues/6890)). The junk filter and duplicate finder now skip that recipe with a plain explanation, count it under "Not Deleted", and carry on. Before, the job failed, and the rest of the data maintenance pipeline stopped with it.

## [2026.11.4-beta.1] - 2026-11-24

The first 2026.11.4 beta: published as `beta` and `v2026.11.4-beta.1` only; `latest` stays on 2026.11.3. Discover gets a refreshed list of 125 suggested sources, checked against each site's terms of use, and asks an owner to accept its responsible-use terms before it runs. Adding a source and finding sitemaps work on more sites, and the CookDex logo is redrawn.

**Before you upgrade:** scheduled Discover runs, and automations with a Discover step, are skipped until an owner accepts the terms on the Discover page.

### Changed
- **A refreshed list of suggested sources, checked against each site's terms** — We read the terms of use of every suggested site. 15 ban automated access, including Serious Eats, Bon Appétit, Food & Wine, Simply Recipes and King Arthur Baking, and 3 couldn't be read, so they're no longer suggested. 6 more were gone or refuse CookDex, and Woks of Life moved to a new address. 65 new sites were added, with new European, Vegan & Gluten-Free and Southern & Soul groups and many more cuisines in the others. There are now 125 suggestions, and each records what its terms say and when they were checked.
- **Discover shows when the suggestions change** — A banner lists the new suggestions and any of your sources that aren't suggested any more, with the reason. Nothing changes until you choose: new sources are added switched off, and you pick which old ones to remove. You can also dismiss it and keep everything.
- **Discover asks an owner to accept its responsible-use terms first** — You choose which sites Discover visits, so following their terms is up to you. Until an owner accepts this on the Discover page, Discover's previews, imports, schedules and automation steps don't run. Scheduled runs are skipped with a note saying why.
- **A sharper CookDex logo** — The chef's-hat-and-book logo is redrawn as a clean vector, so it stays crisp at any size and in both themes. The sidebar, sign-in, and setup screens use it instead of the old blurred image, and the browser tab icon, home-screen icon, and favicon are new. The full brand kit (logo files, colors, type, and usage notes) lives in `branding/`.
- **Brand fonts and colors throughout** — Page titles use the brand's display font, and the app now ships its own copy of Inter and Cascadia Code instead of relying on fonts installed on your computer. Badges, the run log, warning banners, and the Preview/Live switch use the brand palette, and buttons, small orange text, and icons use a darker orange so their text is easier to read.

### Fixed
- **Adding a source no longer fails on sites that block unknown clients** — The check when you add a source now sends the same CookDex request headers as Discover itself, so sites such as Just One Cookbook (HTTP 403) and King Arthur Baking (HTTP 406) can be added. It also finds a site's sitemap the same way Discover does. (#209)
- **Sources that point at a section of a site, such as King Arthur Baking's /recipes, find their recipes** — Discover looked for robots.txt and the sitemap under /recipes instead of at the site's root, so it reported no accessible sitemap. It now reads them from the root and keeps only the pages under that section. (#209)
- **Smitten Kitchen finds its recipes** — When a site's robots.txt lists a Google News sitemap first, Discover read that and found nothing, since a news sitemap lists only the last few days of posts. It now tries the site's full sitemaps first. (#209)

## [2026.11.3] - 2026-11-21

The stable release of everything in the 2026.11.3 betas: published as `latest` and `v2026.11.3`. Coming from 2026.11.2, it brings:

- **Works with Mealie 3.30 and 3.31**, and library scans with a database connection work again on 3.31. (#196)
- **Tag & Categorize: apply a reviewed AI preview without paying the AI again**, and AI answers are reused for recipes that haven't changed. (#193)
- **Tag & Categorize works with AI providers that dropped JSON mode**, such as Infomaniak AI Services. (#199)
- **Select all and Select none** on every review checkbox list.
- **Forked, the companion iOS app**, gets a proper card on the About page.

The beta notes below have the details. Before release it was tested against a 12,000-recipe Mealie library, with every library job run as a preview and then live, and against a Mealie 3.31 library upgraded from 3.30 with a database connection.

## [2026.11.3-beta.5] - 2026-11-20

The fifth 2026.11.3 beta: published as `beta` and `v2026.11.3-beta.5` only; `latest` stays on 2026.11.2. Review lists get Select all and Select none.

### Changed
- **Select all on review lists** — Every list of checkboxes in a review now has Select all and Select none: recipes to remove, names to clean up, recipes to tag or categorize, and the items in a starter set. Before, only the AI's tag and categorize list had it, so ticking 17 renames that each matched another recipe meant 17 clicks.

## [2026.11.3-beta.4] - 2026-11-20

The fourth 2026.11.3 beta: published as `beta` and `v2026.11.3-beta.4` only; `latest` stays on 2026.11.2. The About page shows Forked, Knownframe's iOS app for Mealie, properly.

### Changed
- **About: Forked, the companion app** — The About page's text-only Forked note is now a full card with the app icon, the App Store badge and a QR code to scan from a computer. It says how CookDex's cleanup shows up in Forked: tags and categories drive its filters and smart cookbooks, parsed ingredients combine on its shopping list, and servings scale its recipes. The images are part of CookDex, so the page still makes no request beyond those listed under Privacy. The last step of first-time setup mentions Forked once.

## [2026.11.3-beta.3] - 2026-11-20

The third 2026.11.3 beta: published as `beta` and `v2026.11.3-beta.3` only; `latest` stays on 2026.11.2. Tag & Categorize works with AI providers that no longer take JSON mode.

### Fixed
- **Tag & Categorize works with AI providers that dropped JSON mode** — CookDex asks an OpenAI-compatible provider for JSON with `response_format: json_object`. Some providers, such as Infomaniak AI Services, now refuse that and accept only structured output, so the AI step failed even though the AI test in Settings passed. When a provider turns the format down, CookDex now asks with structured output instead, and if that's refused too, with no format (the prompt already asks for JSON only). It notes the switch in the run log and keeps using the format that worked for the rest of the run. Providers that accept JSON mode, including OpenAI, work as before. (#199)

## [2026.11.3-beta.2] - 2026-11-19

The second 2026.11.3 beta: published as `beta` and `v2026.11.3-beta.2` only; `latest` stays on 2026.11.2. Works with Mealie 3.30 and 3.31, and library scans with a database connection work again on Mealie 3.31.

### Fixed
- **Library scans with a database connection on Mealie 3.31** — Mealie 3.31 removed the recipe "cook time" column (it moved those times into the perform time, which Mealie shows as Cook Time). The library scan's quality step still asked the database for it, so a scan with a database connection failed with "column r.cook_time does not exist". It now reads the column only where it exists, and moved times count as before. Scans without a database connection weren't affected. (#196)

### Changed
- **Works with Mealie 3.30 and 3.31** — Recertified against Mealie v3.30.0 and v3.31.0: reviewed the releases and the changes to Mealie's API and database, then ran all 21 non-AI job scenarios, as previews and as live runs, on API and direct-database (PostgreSQL) connections. For 3.31 that ran on a library upgraded from 3.30 with old cook times in it, as an existing install would be. A step's duration and its ingredient links survive a live ingredient parse. Mealie 3.30 requires the "can organize" permission to add, change, merge or delete units, tools and labels, as it already did for foods and tags; if your CookDex API token belongs to a user without it, those changes fail with a permission error. Mealie 3.31 no longer returns a recipe's separate cook time, and new recipes no longer get Mealie's "1 Cup Flour" placeholder ingredient and step, which CookDex already ignored.
- **Link ingredients follows Mealie 3.31** — CookDex reads ingredients with the same library version as Mealie 3.31 (ingredient-parser-nlp 2.9.2) and matches foods the same way as Mealie 3.30 and 3.31. In tests, every line matched the Mealie parser of the same version: 851 of 851 on 3.30 and 810 of 810 on 3.31. On older Mealie, CookDex reads lines the 3.30 way, so a few food names can differ from what that Mealie's own parser gives; in the same test, 54 unusual lines like "1 clove yellow onions" differed from 3.29, and common ones like "1-2 cloves garlic" didn't. A split like "white" + "wine" now becomes the food "white wine" when you have one, even if "wine" also exists.

## [2026.11.3-beta.1] - 2026-11-18

The first 2026.11.3 beta: published as `beta` and `v2026.11.3-beta.1` only; `latest` stays on 2026.11.2. Tag & Categorize can apply an AI preview without paying for the AI twice.

### Added
- **Tag & Categorize: apply a preview without paying for it twice** — After an AI preview, Review changes lists each recipe and what it would get. Untick any you don't want and apply: CookDex writes the suggestions from the preview and doesn't ask the AI again. Each recipe is checked first. One that was deleted, edited, or filled in since the preview is skipped and listed with the reason, and anything added to a recipe in the meantime is kept. Applying a review writes only the AI's suggestions; with **Both**, run **Rules Only** to add rule matches. Previews can be applied for 30 days. (#193)

### Changed
- **Tag & Categorize: AI answers are reused** — CookDex keeps what the AI suggested for each recipe. A later run, including Apply Now after a preview, reuses those answers for recipes whose name, description and ingredients haven't changed, as long as your categories, tags, tools and AI model are the same. Anything else is asked again. The run summary counts them as "Suggestions Reused".

### Fixed
- **Tag & Categorize: readable AI summary** — The run sheet showed the AI step's raw counters (Recipes Processed, Cached Skipped and so on) instead of its summary. It now says what the AI added or would add, with tiles for categories, tags and tools, plus reused answers and recipes skipped because they changed since the preview.

## [2026.11.2] - 2026-11-15

A security release: first-time setup now asks for a setup code from the CookDex log, and saved keys only go to the address they were saved with. Update soon, especially if CookDex can be reached from outside your home network.

### Security
- **First-time setup now needs a setup code** — Until the first account existed, anyone who could reach CookDex could create the owner account before you did. CookDex now prints a one-time setup code (like `XXXX-XXXX-XXXX`) in its log when it starts with no accounts, and the setup page asks for it. Find it in the Logs tab of Docker Desktop, Portainer or Unraid, or with `docker compose logs cookdex`. Opening the setup page prints it again at the bottom of the log. The code changes on every restart. Setting `WEB_BOOTSTRAP_PASSWORD` still creates the owner without the setup page, and installs that already have an account aren't affected.
- **Saved keys stay with their address** — A saved Mealie API key, OpenAI key or database password is now only sent to the address it was saved with. If you change the Mealie URL, OpenAI base URL or database host without entering a new key, CookDex forgets the old key and Settings asks for the new one. Connection tests of a different address need the key typed in.

### Fixed
- **Ingredient Parser: a failing AI no longer marks recipes for review** — When Mealie's AI parser failed, for example on a provider's rate limit, recipes got the "Parser: Needs Review" tag as if the AI had read them and wasn't sure, and later runs could skip them. They're now left untagged and tried again next run, and the run summary counts them as "AI Didn't Answer". After 5 failed AI requests in a row, the run stops asking the AI and carries on, leaving recipes that needed it for next time. If Mealie has no AI set up, the run doesn't ask it at all, which saves a failed request per unsure recipe, and those recipes go to review as before. Telling "no AI" from "AI failed" needs a token that can manage your Mealie group; with any other token on current Mealie, only rate limits and outages are retried. Recipes tagged by this before the update stay tagged: run **Link ingredients** with **Bypass Cache** to try them again.

## [2026.11.1] - 2026-11-06

Built from r/Mealie feedback. The Library page lists the recipes missing servings or a category so you can fix them in Mealie, and the Ingredient Parser can give counted items like "1 onion" a unit such as `whole`.

### Added
- **Library: see which recipes are missing something** — The "missing servings" card on the Library page has a See recipes button, and the "no category" card a See which button next to Suggest. Each opens the full list from your last scan, with a search box and a link that opens each recipe in Mealie so you can fix it there. The Health Check now saves every recipe missing each detail, not only the worst 20, so run a new scan once to see the lists. Recipe links need the scan to find your Mealie group; when it can't, the list shows names only.
- **Ingredient Parser: unit for counted items** — A new advanced option, "Unit for counted items", gives lines with an amount and a food but no unit ("1 onion", "3 eggs") the unit you type, for example `whole`. CookDex uses your Mealie unit with that name, plural or abbreviation, and creates it on a live run if there isn't one; a preview only says it would. Lines with no amount, like "salt", and lines that already have a unit are left alone. Blank, the default, keeps today's behaviour. The run summary counts how many lines got the unit. (#183)

### Fixed
- **"Requests to Mealie at once" is used right after the host starts** — For about 15 seconds after the machine running CookDex booted, the web UI ignored this setting and fell back to the environment value. It's read from the first request now.

## [2026.10.6] - 2026-10-28

Built from r/Mealie feedback. Discover can import only recipes a site tags a certain way, like vegan or gluten free, and AI jobs reach Ollama again when its address is entered without `/api`.

### Added
- **Discover: import only recipes tagged a certain way** — Discover has a new "tagged" field next to "At most", and the Import from your sources job has the same choice as "Only recipes tagged". Enter words like `vegan, gluten free` and only recipes the site itself tags with one of them are imported. CookDex reads the tags from the recipe data on the page (its diet, category, cuisine and keywords), so "GlutenFreeDiet", "Gluten-Free" and "gluten free" all match, and words match whole ("vegan" matches "vegan desserts", not "veganish"). Recipes with no tags at all are skipped while the field is filled in. Discover already opens each page to check it's a real recipe, so the check adds no requests; what it saves is the import into Mealie for every recipe that doesn't match. A skipped page isn't marked as rejected, so a later run with other tags, or none, can still bring it in. The run summary counts them as "Without your tags". (#177)

### Fixed
- **Ollama: "404 page not found" on every batch** — AI jobs sent their requests to the Ollama address plus `/generate`, so they worked only when the address ended in `/api`. Settings suggests the server address without it (`http://host.docker.internal:11434`), and Test Ollama added `/api` on its own, so the test passed and then every job stopped on its first batch with "non-retryable HTTP 404". Jobs and the test now read the address the same way, so `http://host:11434`, `http://host:11434/api` and `http://host:11434/api/tags` all work. When Ollama does answer 404, the message now says whether the address is wrong or the model isn't on the server, with the `ollama pull` command for it. (#178)
- **Chatty AI replies** — A reply that wraps its JSON in a sentence and a code fence, which some local servers allow when they ignore the answer format (Liquid AI's LFM2 models on some llama.cpp builds, for example), is still read. This already worked; a test now keeps it that way. (#179)

## [2026.10.5] - 2026-10-21

A small hardening release: Recently deleted double-checks that a deleted recipe's saved copy is inside its own folder before restoring or clearing it.

### Security
- **Recently deleted stays in its own folder** — Restoring or clearing a deleted recipe's copy now also checks that the copy's folder really is inside CookDex's copies folder, so a folder that points elsewhere (a symlink, say) is refused. Ids were already limited to letters, digits, dashes and underscores; this adds a second check. Found by CodeQL.

## [2026.10.4] - 2026-10-21

Built from r/Mealie feedback. Every recipe CookDex removes as junk or as a duplicate is kept for 30 days in the Library's new Recently deleted tab, where any one of them can be restored. The junk filter now reads what a page says, so it catches about, contact, privacy and trip pages, with a choice of how sure it should be before deleting.

### Added
- **Recently deleted: restore recipes the junk filter removed** — Before the junk filter deletes a recipe, CookDex now saves a full copy in its data folder, next to state.db: the recipe, its photo, why it was deleted, when, and which run did it. The copy is checked before the delete is sent; if it can't be saved, the recipe stays in Mealie and the run says why. The new Library, Recently deleted tab lists these recipes with a Restore button for each, and Delete now to drop a copy early. Restoring is a quick job, so it doesn't wait behind long ones unless they change recipes. It uses Mealie's own recipe zip import, which brings back ingredients, steps, photo, tags, categories and tools; if Mealie won't take the zip, CookDex makes the recipe again from the saved copy and links its tags, categories, tools, foods and units by name. A restored recipe's web address and id may change. Copies are kept for 30 days by default ("Keep deleted recipes for (days)" under Settings, Updates and runs), and the page shows how much space they take. Works with Mealie 3.21 through 3.29. A full Mealie backup before applying is still offered and still recommended, since renames and other changes aren't kept this way. (#168)
- **Removed duplicates are kept too** — The duplicate finder now saves a copy of each duplicate before deleting it, the same way the junk filter does, so a duplicate removed by mistake (say, the copy with your edits) can be restored from Library, Recently deleted. It shows there as "Duplicate of 'Chili', which was kept". If the copy can't be saved, the duplicate stays in Mealie, and that includes recipes the API can't delete that the database connection would otherwise remove. (#170)
- **Junk filter strength, and about and trip pages** — The junk filter now reads what a page says, not just its title and address. About, contact, privacy and other site pages, trip write-ups, life updates and other articles are recognized by having no amounts, no cooking steps and no servings or times, by reading like prose, and by the words they use. "Our Week in Tuscany" or "Meet Jenn" are found even though no word in the address gives them away. A new "How sure before deleting a page" choice on Clean up the recipe list, and in automation steps, decides what happens to them. Cautious, the default, works as before: only pages with no ingredients and no steps are deleted, and everything else that looks off waits for you to decide. Balanced also deletes site pages and articles with nothing of a recipe in them. Strong also deletes those with a little recipe-like text, and how-to, roundup and similar pages with almost no recipe in them. Every page the junk filter deletes is kept in Recently deleted, so any of them can be restored. Real recipes are kept at every level, including ones with places or trips in the name ("Tuscan Chicken", "Paris-Brest", "Road Trip Trail Mix"), very short ones, and ones whose steps are written as a story. Tested against 90 about, contact, trip and story pages and 97 tricky real recipes, two-thirds of them written by someone who hadn't seen the rules: Strong deleted 88 of the pages, Balanced 65, and neither deleted a single real recipe. That holds for pages as Mealie stores them, too: Mealie gives a recipe it imported without ingredients a "1 Cup Flour" ingredient (and, without steps, a step about markdown), which the junk filter now recognizes as Mealie's placeholder rather than part of the page. Only that exact placeholder, standing alone, is ignored; a real recipe's "1 cup flour" still counts. The first scan after updating opens every recipe again, as the scan cache now keeps more about each one; later scans only open recipes that changed. (#167)

## [2026.10.3] - 2026-10-21

Follow-ups to 2026.10.2. Recipes that swap names now rename safely, lines with inch marks (`1"`) no longer trip up ingredient parsing, unsure recipes can skip Mealie's slower parsers, and the web UI's own reads count toward the limit on requests to Mealie.

### Added
- **Send unsure recipes straight to review** — Link ingredients has a new "Ask Mealie's parsers when unsure" option under More options, in the job sheet and in automation steps. It's on by default, which works as before: when CookDex isn't sure how to read a recipe, it asks Mealie's other parsers first. Turned off, those recipes go straight to review and Mealie gets no parse requests at all. Each of those requests is slow on a large library and rarely helps.

### Fixed
- **Recipes that swap names** — Two recipes whose cleaned-up names are each other's current names (for example, after you edit names in the review) were skipped on every run. Now one moves to a temporary name for a moment, the other takes its new name, then the first takes its own. Three or more that pass names around in a circle work the same way. If any step fails, they're all put back as they were, and the run says so; if even that fails, it says which recipe still has the temporary name. A rename that waits on another one, such as "Banana Bread Recipe" → "Banana Bread" while "Banana Bread" is renamed to something else, now happens in the same run instead of the next one. (#127)
- **"Names could be cleaner" no longer sticks around** — Cleaned-up names that another recipe already has were counted in that finding, but none of them can be applied as they are, so after a cleanup it kept showing the same number. The finding now counts only names that can be applied. The others get their own: "17 cleaned-up names would match another recipe. These are often the same dish imported twice." It opens just those, where you can give one a name of its own before applying. (#127)
- **Inch marks in ingredient lines** — A line like `1 1" piece fresh ginger` or `2 2x1" strips lemon zest` made Mealie 3.28's parser fail the whole recipe, so the recipe skipped to the next parser or to review. CookDex now writes a `"` after a number as "inch" before any parser reads the line, and the recipe keeps the line as written. Quoted words, as in `2 cups "00" flour`, are left alone.
- **Pages count toward the limit on requests to Mealie** — CookDex's own reads for its pages (Organize's lists, Foods especially, the overview, and the connection and status checks) now share "Requests to Mealie at once" with running jobs, instead of adding to them. They try the two slots kept for quick changes first, so a page normally doesn't wait at all. If every slot is busy, a request waits at most 2 seconds and then goes ahead anyway, so a page is never stuck behind a long job. Showing older saved lists instead could offer to change entries that are already gone. (#151)

## [2026.10.2] - 2026-10-21

Faster and gentler on Mealie, and ready for Mealie 3.29. Linking ingredients happens in CookDex instead of Mealie, so it takes a fraction of a second per recipe instead of several. Quick Organize changes no longer wait behind a long job, any job can be stopped from where you see it, and CookDex works with Mealie 3.29 as well as 3.21–3.28. The image is about 35 MB larger to download because of the ingredient-parsing library.

### Security
- **No error details from the OpenAI-compatible address check** — Settings' Test OpenAI answers a rejected address with a fixed message instead of passing the validation error's text back to the browser. Found by CodeQL.

### Added
- **Unused labels in Organize** — Labels have the same "Unused (N)" filter and "Delete all unused" button as tags, foods and units, where unused means no food has the label. As with foods and units, nothing is offered for bulk removal while no food uses any label yet, for example on a fresh library or right after adding a starter set.
- **Skip the backup when applying Organize changes** — The apply sheet in Organize has a "Back up Mealie first" checkbox, ticked by default, for when you've just made a backup and don't want to wait for another. It shows when CookDex last made a backup ("Last backup CookDex made: 2 hours ago"), read from CookDex's own records, so showing it doesn't ask Mealie anything. Changes that only add entries or remove unused ones still skip the backup without asking. This works for tags, categories, tools, cookbooks, foods, units and labels, merges included.
- **Quick changes don't wait behind long jobs** — Organize's quick changes (deleting tags, categories, tools and other entries no recipe uses, and adding new ones) now run while a long job such as the ingredient parser is going, instead of waiting hours for it to finish. They still wait when they'd touch what the long job is changing: with the parser running, deleting an unused tag goes straight through, but deleting "Parser: Needs Review" waits. Long jobs still run one at a time, and Organize changes that make a backup first count as long jobs.
- **Waiting runs say what they're waiting for** — A run that hasn't started says why, such as "Waiting for Ingredient Parser (142 of 4,397) to finish", in run details, Recent activity, the Library's scan progress and apply banner, and Organize. Organize's waiting changes have a Cancel button; canceling before they start changes nothing and keeps them staged.
- **One limit on requests to Mealie** — All running jobs together send Mealie at most 8 requests at a time, the most one long job sent on its own before, with 2 of those kept for quick changes. Settings → Updates and runs → More → "Requests to Mealie at once" changes the limit; lower it if Mealie slows down while jobs run.
- **Stop a running job from the new pages** — Run details, the Library's scan progress ("Stop scan") and Discover's import banner each have a Stop button. Before, the classic Tasks view was the only place to stop a job. It asks once first, since a job stopped part-way keeps the changes it already made. A stopped run now says "Stopped while running. Changes it made before then stay." instead of "Canceled while running."
- **Theme follows your device** — The sidebar's theme button cycles System, Light and Dark, and shows which one is on. System is the default: it follows your device's light or dark setting and switches when the device does. Your choice is remembered in this browser, and if you'd already picked Light or Dark, that stays.
- **Readable technical output in run details** — Run details have a "Technical output" link at the top that opens the job's log. The log updates while the job runs, and shows the same stage cards and summary tables as the classic Tasks view, with "Raw text" for the plain log. Before, it only showed after a job finished, as unformatted text at the bottom of the sheet.
- **Faster Organize on Mealie 3.29** — On Mealie 3.29 or newer, Organize reads how many recipes use each tool and food straight from Mealie instead of counting them one by one, so Tools and Foods open faster, and Foods shows recipe counts and the "Unused" filter even on libraries with thousands of foods. Label merges use Mealie's own merge, which also moves shopping list items to the kept label. Mealie 3.28 and older work as before.
- **Link ingredients is much faster and much lighter on Mealie** — The ingredient parser now reads ingredient lines in CookDex, with the same library and the same food and unit matching Mealie's own parser uses, instead of sending every recipe to Mealie. Mealie reloads its whole food list for every parse request, which took about 8 seconds a recipe on a large library; reading in CookDex takes a few hundredths of a second, after loading foods and units once per run. It follows Mealie 3.29's parser: on a 271-recipe test library it gave the same quantity, unit, food and note as Mealie 3.29 on all 2,786 lines. It works with Mealie 3.28 too, where it reads lines the 3.29 way: a second measurement like the "(42g)" in "3 tablespoons (42g) water" stays in the note, and lines with inch marks like `1" piece ginger`, which Mealie 3.28's parser can't read, parse. Recipes it isn't sure about still go to Mealie's other parsers. It's on by default; "Read ingredients in CookDex" under the job's More options turns it off. The Docker image grows by about 35 MB to download (about 150 MB on disk) for the parsing library.

### Fixed
- **A running job no longer says "Applied changes"** — Activity lists and run details say "Applying changes" while a live job runs or waits, and "Live run" for one that failed or was stopped, since only some of its changes may have gone through.
- **Works with Mealie 3.29** — Mealie 3.29 stores recipe times as seconds and clears the old text for every time it can read, so on 3.29 CookDex saw most recipes as having no time. The library score, the duplicate cleanup and direct-database scans now count a time in either form, so a 3.29 library scores the same as before its upgrade. Mealie 3.21 to 3.28 work as they did. CookDex checks which fields and database columns are there; it doesn't assume a version.
- **Re-imports on Mealie 3.29** — A re-import on 3.29 writes times as seconds and clears the text, as Mealie's own importer does, so a new time no longer sits next to an older one. Older Mealie gets text as before. On every version, a page's cook time now also fills the perform time, which Mealie shows as the cook time, as its own importer does; before, a re-import left the old one there.
- **Tool merges on Mealie 3.29** use Mealie's new merge route. Older Mealie still moves recipes one by one, as before.
- **Organize no longer offers to delete what a shopping list uses (Mealie 3.29)** — Mealie won't delete a food or label that a shopping list item still uses. On Mealie 3.29 or newer, the "Unused" filters for foods, labels and tools follow Mealie's own list of what's unused, so a food or label that's only on a shopping list isn't offered for removal; it shows "Only on a shopping list" instead. Before deleting, CookDex asks Mealie again and leaves anything still in use alone.
- **Cookbooks with time or "has no value" filters** — Mealie 3.29's cookbook editor can filter by total time and by whether a field has a value. CookDex now reads these filters, so such a cookbook no longer stops unused tags, categories, tools or foods from being deleted ("A cookbook filter couldn't be checked"). Organize shows them as written and leaves them unchanged.
- **Deleting an unused label no longer forces a backup** — Removing a label no food uses is treated like other unused deletes: no backup first. When applied, it's checked again, and a label that foods started using since is left alone ("3 foods use it now"). Label merges and other changes still offer the "Back up Mealie first" checkbox. The same check now says "1 recipe uses it now", not "1 recipe use it now".
- **New and running jobs show up in activity lists within seconds** — The run list behind the classic Tasks view and the app's run notices refreshed every 5 minutes, so a job started from Organize or by an automation could be missing from the classic view for minutes. Run lists now refresh every 3 seconds while a job is queued or running, every 30 seconds otherwise, and when you switch back to the tab. Starting a job from Organize, the Library, Discover, a review sheet, Tools or Automations refreshes them right away.
- **Cookbook rule pills** — In Organize → Cookbooks, the tag, category and tool pills in a cookbook's rule had almost no padding on the right, so their text nearly touched the border. They now have even padding, the same height, and a little more space between them, and they wrap cleanly on a phone. Pills in the cookbook editor keep a tighter right edge for their ✕ button.
- **Organize stops when Mealie doesn't answer** — If Mealie stops answering partway through, Organize stops there instead of trying each remaining change and waiting out its timeout. The changes it didn't try stay staged, and quick changes retry once rather than three times, so a busy Mealie gets less load.
- **Stop during a backup** — Stopping a job while its Mealie backup runs now ends the backup and the job doesn't start. Before, the backup carried on and the job started after it.
- **Ingredient parser when Mealie doesn't answer** — If Mealie's parser timed out or was unreachable, the recipe was treated as a low-confidence parse: it got the "Parser: Needs Review" tag and later runs skipped it. Now it counts as a failure, gets no tag, and is tried again next run. After 5 recipes in a row without an answer, the run stops instead of adding load to a struggling Mealie. An ordinary error from one parser strategy, such as Mealie's OpenAI parser being off, still counts as before.

## [2026.10.1] - 2026-10-20

The stable release of everything in the 2026.9.2 betas: published as `latest` and `v2026.10.1`. If you ran a beta, this adds the changes below. If you're coming from 2026.9.1, read the beta notes too, starting with beta.2's: the container now always starts the web UI, and source installs need Python 3.11 or newer. Before updating, it was tested against a 12,000-recipe Mealie library, with every job run as a preview and then live.

### Added
- **OpenAI-compatible endpoints in Settings** — Settings → AI → More has an "OpenAI-compatible address" for LiteLLM, OpenRouter, vLLM, LM Studio and other gateways that speak OpenAI's API. Test and Load models now call that address (they always went to api.openai.com before, so a correct gateway setup failed the test), and Load models lists every model the gateway offers. Setting `OPENAI_BASE_URL` on the container works too: jobs started from the web UI used to ignore it. (#140)
- **Help links to the docs site** — The Help page gives a short intro per topic and links to https://knownframe.com/cookdex/docs/, and each job in Tools links to its section. About links to the docs too. (#143)

### Fixed
- **Discover stops retrying a page that always times out** — A URL that makes Mealie time out on every try, while Mealie answers everything else, now uses up its retry attempts and is set aside, instead of costing an import on every run. Connection errors and 502/503/504 still don't count against a URL. (#127)
- **Renames that would repeat another recipe's name** — Mealie won't give two recipes the same name, even with a different address, so a live name cleanup from Tools or an automation failed the whole job on them ("Recipe already exists"). They're now skipped, the run details say which recipe already has the name, and the rest go through. Of two renames that want the same new name, the first is applied. (#127)
- **Longer wait for Mealie backups** — "Wait for a Mealie backup" now defaults to 30 minutes, up from 15. A 12,000-recipe library took just over 14 minutes, too close to the old limit. If you saved 15 yourself, it stays at 15.
- **"Missing servings" no longer offers a fix that can't help** — The Library counted recipes with no servings at all and offered "Fill in", but the yield job can only fix servings and yield text that disagree, so it changed almost none of them. The finding now says to set servings in Mealie and has no button.
- **Backup summary** — The nightly backup's summary says "Keeps up to 7" rather than "Kept: 7", which read as a count of backups kept.
- **No sign-in screen flash** — Opening or reloading CookDex while signed in no longer shows the sign-in form for a moment before the app appears.
- **All-caps names in any language** — The name cleanup spots shouted titles like "EINFACHER APFELKUCHEN" or "ПРОСТОЙ БОРЩ", not only ones in A–Z. (#127)
- **Security update** — `source-map-js` in the web UI's build tools is updated for a denial-of-service advisory.

## [2026.9.2-beta.5] - 2026-10-19

The fifth beta: published as `beta` and `v2026.9.2-beta.5` only; `latest` stays on 2026.9.1. Large libraries can wait longer for Mealie's backup, and the review sheet can skip it.

### Added
- **Skip the backup from the review sheet** — Applying a reviewed preview has a "Back up Mealie first" checkbox, on by default, for when you've made your own backup or Mealie's takes too long.
- **How long to wait for a Mealie backup** — Settings → Updates and runs → "Wait for a Mealie backup (minutes)", 15 by default and up to 240, for large libraries whose backups took longer than CookDex waited. When a backup times out, the run says so in plain words, and points at a reverse proxy when that's what gave up (a 502 or 504).

## [2026.9.2-beta.4] - 2026-10-17

The fourth beta: published as `beta` and `v2026.9.2-beta.4` only; `latest` stays on 2026.9.1. Ollama works with reasoning models, and tags, categories and tools older CookDex wrote on SQLite are repaired.

### Fixed
- **Ollama with reasoning models** — CookDex asks Ollama not to think (`"think": false`), so models like qwen3 or deepseek-r1 answer with just the JSON instead of a long reasoning block first. Any `<think>` block that still comes back is dropped before reading the answer, and a server too old to know the option is asked again without it.
- **Tags, categories and tools older CookDex created on SQLite** — CookDex 2026.9.1 wrote their ids with hyphens, which Mealie can't read on SQLite, so categorizing could fail with "already exists". The next rule-tagging run through the database rewrites them (and every link to them) into the form Mealie uses; a preview reports how many it would fix. PostgreSQL wasn't affected.

## [2026.9.2-beta.3] - 2026-10-16

The third beta: published as `beta` and `v2026.9.2-beta.3` only; `latest` stays on 2026.9.1. Fixes from testing beta.2 on a real library.

### Changed
- **"Run several jobs in a row" is retired** — Automations do the same with your own order, settings per step and a schedule. It's gone from Tools, Help and the automation builder; schedules and automations that already use it keep running.
- **Discover's limits, in plain words** — "New recipes per run" (default 25, so each batch stays easy to look over) is the one setting shown; "From one site, at most" moved under more settings. 0 now means no limit for both (it used to mean nothing per site), and an automation step with no limit says so instead of "up to 0".
- **Language names** — The recipe language setting lists languages by name (German, not `de`), in your browser's language.

### Fixed
- **Pilot action safeguards** — Organize rejects batches that remove a merge target, keeps unused entries referenced by cookbook filters, and retains unapplied changes after a failed or canceled run. Backup and cookbook failures remain visible even when individual changes succeeded.
- **Recipe address repairs** — Failed repairs now fail the job. API repairs restore names using stable recipe IDs and verify the final response; parallel repairs skip addresses still held by another recipe. Address and servings repairs now back up first by default.
- **Tool merges on Mealie 3.28** — When no tool-merge route exists, CookDex moves and verifies recipe references through the recipe API before deleting the old tool. Failed moves leave the source tool available for retry.
- **More truthful task outcomes** — Rule-tagging write failures now fail the job, and inaccessible sitemaps are reported as Discover errors rather than successful empty scans. Onboarding explains which changes skip backups.
- **Removing unused tags no longer seems stuck** — Every Organize apply made a full Mealie backup first, which takes minutes on a large library, while the page only showed a spinner and forgot the run on reload. Changes that only remove unused items or add new ones now skip the backup (and are re-checked, so one that gained recipes since is left alone). When a backup does run, the page says so, and reloading shows changes still being applied.
- **Cookbook filter values with backslashes** — A tag or category name ending in `\` could end the filter's quotes early; values are now escaped fully, and quotes and backslashes survive editing a cookbook again.
- **Automation problems in plain words** — An automation using a job or setting CookDex doesn't have now says so instead of showing an internal key name.

## [2026.9.2-beta.2] - 2026-09-28

The second beta: published as `beta` and `v2026.9.2-beta.2` only; `latest` stays on 2026.9.1. It adds numbered state.db migrations, hashed session tokens, automations at a local time that follows daylight saving, a smaller image, a faster first load, and a pass over failure paths so jobs that fail say so. The container now always starts the web UI: if your compose file sets `TASK=` or `RUN_MODE=loop`, those are ignored. Python 3.11 or newer is needed for source installs.

### Security
- **Session tokens are stored hashed** — state.db keeps only a SHA-256 of each sign-in token, so a copy of the database can't be used to sign in. Existing sign-ins carry over (a migration hashes them). (#82)
- **Clearer key storage** — INSTALL explains that the generated encryption key sits next to the data it protects, and how to keep it elsewhere with `MO_WEBUI_MASTER_KEY` or `MO_WEBUI_MASTER_KEY_FILE`. A key that isn't a Fernet key now logs a warning instead of being quietly hashed. (#82)
- **No internals in errors** — Any error a route doesn't handle is logged in full and answered with a plain 500, not only `RuntimeError`. (#82)

### Changed
- **Automations follow daylight saving** — Daily and weekly automations run at a time of day in a time zone (the one of whoever sets them up), instead of every 24 hours or 7 days from a UTC starting point, so a 3:00 AM backup stays at 3:00 AM after the clocks change. Existing ones are converted on start using the container's `TZ`, keeping their current time. (#91)
- **Numbered database migrations** — state.db changes are numbered migrations recorded in SQLite's `user_version`, each applied once in its own transaction, so a failed step leaves the database at the last good version. The first is the schema as it was, so existing databases upgrade in place. (#79)
- **One place for schedules** — Schedules live only in the `schedules` table; the scheduler rebuilds them in memory at start instead of keeping its own copy in state.db (dropped by a migration), and SQLAlchemy is no longer a dependency. A schedule set to run if missed now really does run once at start when it came due while CookDex was down. (#79)
- **One way to find state.db** — The web server and jobs resolve its location the same way (`WEB_STATE_DB_PATH`, or `cache/webui/state.db`). (#79)
- **Python 3.11 or newer** — The floor matches the image's Python; CI stops testing 3.9, and the `eval_type_backport` shim is gone. (#83)
- **Smaller, faster-starting image** — The image carries only the built web UI, not its source, and the entrypoint only fixes folder ownership when a folder isn't already CookDex's, instead of walking every file on each start. (#83)

- **Every Mealie request goes through one client** — Discover's importer and the Settings connection test no longer make their own HTTP calls, so they share the client's timeouts and error handling. Discover imports through the provider layer (`import_recipe_url`, `recipe_source_urls`), the next step toward backends other than Mealie. (#81)

- **Faster first load** — Pages other than the Library load when first opened, so the first download is about 110 KB gzipped instead of 153 KB. Shared data (tasks, runs, schedules, people) is fetched with TanStack Query instead of a whole-app copy in sessionStorage, so a run started anywhere refreshes the lists that show it. (#80)
- **CSS in files by feature** — `styles.css` is split into `web/src/styles/`: a `tokens.css` layer (colors plus corner, type and spacing scales, now used for common values), shared base and shell files, and one file per feature. (#80)

### Fixed (failure paths)
- **Jobs on Windows hosts** — Jobs write their output as UTF-8 whatever the host's locale, so one printing an arrow or a name like `İskender` no longer crashes on a Windows source install.
- **Failures no longer exit 0** — Tag and categorize, backups (including backups it couldn't delete while pruning), the ingredient parser, taxonomy merges whose cookbooks couldn't be checked, and Discover now exit nonzero when work failed, so automations and the data-maintenance pipeline report them. Recipes that only need review still count as success. A backup made before a change isn't blocked by a failed prune. (#66)
- **Categorizer** — Odd provider replies (a null message, items that aren't objects, numeric slugs) no longer crash a batch. A batch that does crash is counted, and a network error on one recipe's update no longer ends the batch. (#66)
- **Ingredient parser never drops lines** — If Mealie's parser returns fewer results than lines, or a blank result for a real line, the recipe goes to review instead of being saved with ingredients missing. One malformed result no longer stops the run. Previews no longer double-count. (#66)
- **Name repair never drops letters** — Fixing garbled text (`CafÃ©`) no longer turns real names like `PÃO DE QUEIJO` or `MÂCHE` into `Po` or `McHe`. Accented capitals count as deliberate casing, Unicode forms are normalized, and renames within one run no longer race for each other's slugs. (#66)
- **Discover** — A Mealie outage ends the run after 5 failed imports in a row, instead of working through every site and using up recipes' retries. It's checked once before crawling. Retries count toward the import limits, and retry the address as found instead of a shortened form. Failed sitemap fetches aren't cached for a week, gzipped sitemaps are read, and a site that blocks or keeps failing is left for the run instead of having every page rejected. (#66)
- **Tool merges** — One request with the payload Mealie takes, falling back to the older route only when the route is missing, instead of up to 12 guesses that hid the real error. (#66)

### Fixed (direct database)
- **SQLite ids** — Mealie stores ids on SQLite as 32 hex characters, but slug repair, reimport and yield updates used the API's dashed ids, which matched nothing while still being counted as done. Ids are now converted, and an update that changes no row counts as failed. New tags, tools and categories get ids in the same format. (#65)
- **One failure no longer undoes a PostgreSQL batch** — On PostgreSQL a failed statement aborted the whole transaction, so after one bad yield update the rest failed and the final commit quietly rolled back rows already reported as updated; a failed reimport slug fix did the same to every later one. Each change now runs in a savepoint. (#65)
- **Deduplicator fallback from threads** — The database fallback shared one connection across four worker threads: on SQLite every call failed, on PostgreSQL one thread's rollback could undo another's delete. Calls now take turns. (#65)
- **Slug collisions are checked per group** — Slug repair treated a slug used in another group as taken, and reimport could try a slug another recipe already had. (#65)
- **Tags match Mealie's slugs** — Rule tagging looked tags up by its own slug form, so `Crème Brûlée` (Mealie's `creme-brulee`) was added again as a second tag. It now matches Mealie's slugs and names. (#65)

### Removed
- **`TASK=` and `RUN_MODE=loop` container modes** — The container always starts the web UI; run tasks from Tools or set them up as automations. A leftover `TASK` is ignored with a warning. The deprecated `plugin-server` command and the per-provider `recipe_categorizer_*` modules are gone too. (#83)

### Fixed
- **A beta no longer lands on `latest`** — The image metadata step added `latest` to every tag push by default, so 2026.9.2-beta.1 briefly became `latest`; `latest` was put back on 2026.9.1 and the workflow now decides it explicitly. Pull requests build the image too, and the publish workflow also runs the linter and the web UI tests. (#83)

## [2026.9.2-beta.1] - 2026-09-28

A beta: published as the `beta` and `v2026.9.2-beta.1` image tags only, so `latest` stays on 2026.9.1. Back up CookDex's data folder before trying it; the first start moves settings from the environment into CookDex, Discover's data into its own file, and schedules into automations.

A redesign around five places: Library, Organize, Discover, Automations and Settings. Changes to Mealie are shown or confirmed before they happen, Organize and the review sheet back up before they write, and Backup First is on by default for live runs.

### Added
- **Library home** — Replaces the Overview. A library score built from four fixable parts (categorized, tagged, ingredients linked, servings set) and a "Needs attention" list of findings, each with real examples and one action: review, merge, parse or fill in. Scan again runs only read-only checks, and fixes applied from the Library trigger a fresh scan so stale findings are never shown. (#86)
- **Organize** — Edits Mealie directly instead of a copy of the taxonomy. Tags, categories and tools show recipe counts, suggested merges and unused entries. Cookbooks show how many recipes match and their filter in words, with a filter builder, a live preview and "Missing tag" warnings. Food labels, foods and units get merges (the old name is kept as an alias so new recipes still parse), plurals, aliases and label assignment. Changes are staged, reviewed together and applied in one run with a backup first, and each is re-checked against Mealie before it's applied. (#87, #93)
- **Starter sets** — A new or sparse library is offered sets of meal types, cuisines, diets, main ingredients, occasions, kitchen tools and grocery aisles. Items the library already has, including plural and punctuation variants, are left out. (#93)
- **Taxonomy import and export** — Organize exports the whole taxonomy as one JSON file whose sections match `configs/taxonomy`, with cookbook filters written by name so they work on another server. Importing a bundle or single section files only adds and updates, and everything is staged for review first. Export warns about cookbook filters that point at deleted tags or categories, and importing names can repair them. (#93)
- **Review before you apply** — Clean Recipe Library previews open a review sheet: non-recipes and duplicates pre-selected, borderline entries for you to decide, new names editable. Only approved items that still qualify are changed, and the sheet reports what was done, kept or skipped. Previews also summarize their results in a sentence. (#85)
- **First-run setup** — New owners connect Mealie (tested before saving), scan the library and see the results in three steps. (#85)
- **Discover** — Replaces Recipe Sources. Sources are grouped by cuisine, show what each contributed, and can be previewed or imported from the page. "Check sources that are on" finds unreachable ones. (#88)
- **Automations** — Three routines, each a switch and a local time: nightly Mealie backup (keeps 7), a weekly read-only library check, and a weekly import of up to 10–100 new recipes. Routines that change Mealie need an owner's approval. Run history says whether a run was automatic or manual, a preview or applied, and why it failed or was skipped. (#90)
- **Structured run results** — Jobs record their results with the run (`GET /runs/{id}/result`), so result views survive log rotation. (#78)
- **Provider layer** — Groundwork for supporting recipe managers besides Mealie, starting with Tandoor. Organize runs through it, and tasks a backend can't run are marked unavailable. See `docs/PROVIDERS.md`. (#81)

### Changed
- **Beta releases** — A version like `v2026.9.2-beta.1` is published as its own image tag and as `beta`, and never moves `latest`. The update notice still only offers stable releases, and a beta install is told when its final release is out.
- **Library fixes happen on the Library** — Suggest, Parse and Fill in open their job right there, preview it, and apply it from the result, instead of sending you to another page. (#107)
- **Organize's tabs are grouped** as Recipes (tags, categories, tools, cookbooks) and Ingredients (foods, units, labels).
- **First run** — The setup page says what CookDex does, the sign-in name box starts empty (typing no longer produced names like "adminowner"), and the last setup step starts the Library's own scan and shows it there. A library with no recipes gets its own page pointing to Discover and starter sets instead of a score of 0. Empty Foods and Units offer Mealie's standard lists for your language, which ingredient linking needs. When there are no categories yet, the Library suggests a starter set instead of a tagging run with nothing to match.
- **Plain language** — Help is organized around the pages (Getting started, one guide per page, the jobs in Tools, questions, and what to do when something's wrong), with no "Dry Run" left. About says what Discover and the AI helper send where. The theme follows the system until you pick one. Messages that pointed to the Tasks page point to Tools.
- **Automations feed the Library** — The weekly check automation's results show up in the Library like a scan's, and an automation's cleanup preview can be reviewed and applied from its run details.
- **Automations are workflows** — An automation is now a list of steps, each a job with its own settings, plus settings for the whole run (preview or apply, back up first, stop when a step fails) and a trigger (only when you run it, every day, every week, every few hours, or once). Each automation says what it will do in one sentence, shows its steps as a chain, and has Preview now, Run now and an on/off switch. It runs as one job, with each step's progress and results shown in turn. Four ready-made automations ship switched off: nightly backup, weekly library check, weekly organizing of new recipes (preview), and weekly import. Schedules made before, including the old routines and any made in the classic view later, become automations with the same timing, options and approval. Approval to change Mealie on its own is given per automation, by an owner; an editor who changes what an approved automation does withdraws it.
- **Tools** — The Tasks page is replaced by Tools: jobs grouped by what you want to get done, in plain words, each with the one or two choices most people need and every other option under More options. Jobs preview first; applying is one step further and asks about a backup. Run automatically turns a job into an automation. The old page is still there as the classic view.
- **Readable run details** — Runs open in a details view that leads with a sentence ("20.6% of 12,169 recipes are complete. What's most often missing: cooking times.") and the numbers that matter, lists warnings and errors in plain words (grouped when the same thing happened many times), shows live progress while running, and offers Apply these changes after a preview. The raw log, options and exit code are under Technical details, with copy and download. Tools, Automations and the Library's recent activity all use it.
- **People** — Adding a person asks for a name and a role, makes a temporary password, and shows the sign-in details to send them, with Copy all. New password does the same for someone who's locked out. Roles are explained in plain words, each person shows when they last signed in, and you can change your own password.
- **Settings are set in CookDex, not the compose file** — Settings is grouped by what you're setting up (Mealie, AI helper, faster database access, recipe sources, updates and runs), each with a status, plain descriptions and one Save button that counts your changes. The compose file only needs container settings (port, base path, HTTPS, headless bootstrap), listed on the page. On first start, Mealie, AI and database values an older `.env` still sets are copied into Settings once (secrets encrypted), and the page says which lines can go. `.env.example` now lists only container settings.
- **One database connection string, used automatically** — The optional database connection is one `postgresql://…` or `sqlite://…` string instead of seven fields, with Test connection reporting the recipe count and Find it over SSH filling it in. The per-task **Use Direct DB** switches are gone: jobs use the database whenever it's saved and fall back to the API, with a note in the log, when it can't be reached. Older `MEALIE_DB_TYPE` / `MEALIE_PG_*` settings still work and are combined into the new one on first start.
- **Rule tagging without the database** — Ingredient and tool rules now also run through Mealie's API, so both paths tag the same way. They read each recipe's foods and steps once and remember them, so later runs only open recipes that changed. Changes are worked out first and each recipe is saved once with only what it gained, several at a time; a save Mealie rejects is retried once from a fresh copy. On a 12,169-recipe test library, tagging 10,053 recipes through the API went from about 17 minutes to 11 (with the database: 7 seconds), and a preview takes 4.5 seconds after the first run.
- **Slug repair without the database** — Repair Recipe Slugs fixes recipes through Mealie's API (Mealie makes a new slug when a name changes), or in one transaction when the database is connected. Recipes whose slug another recipe already has are skipped and listed, and previews say what would change instead of logging it as done.
- **Scan progress and speed** — While the Library scans, it shows each step and how far along it is (for example "Checking recipes for pages that aren't recipes · 4,000 of 12,169"). The check for pages that aren't recipes opens recipes 8 at a time, and remembers what it found. The next scan only opens recipes that changed since.
- **Navigation** — The sidebar shows Library, Organize, Discover, Automations and Settings. Users moved to Settings › People, About to Help › About, and Tasks is reached from "All activity" and "All tools". Old links redirect. The URL is now the only source of truth for the page, so the root always opens the Library and each page opens at the top. (#80, #95)
- **Live runs ask first** — Run Live shows what will happen and whether a backup is made, and Backup First is on by default for runs that write. An owner's confirmed manual run no longer unlocks the task's unattended-run policy; owners grant and revoke that explicitly. Installs that already ran a live task keep the policy on for it, with a Revoke note in the task panel. (#68)
- **Recipe sources are opt-in** — New installs start with every suggested source switched off, and each run imports at most 25 new recipes by default (`--max-total`). Existing installs keep their choices. (#88)
- **Settings and notices** — Settings fields follow the order people fill them in, env var names are behind a toggle, and the AI section offers "Off (rules only)". Notices are toasts colored by tone, and errors stay until dismissed. (#85)
- **Name cleanup** — Catches more SEO noise, such as "| The Best Recipe!", "(Seriously!)", shouted words, "recipe video" tails and copy numbers like `banana-bread-2`. Every rename is reviewed before it's applied. (#85)
- **One Mealie client** — Rule-based tagging, AI tagging and cookbook updates share the main client's authentication, retries and pagination. (#92)

### Fixed
- **Applying an ingredient preview did nothing** — A preview marked recipes as planned in the parser's scan cache, and the real run then skipped them as if already done ("Linked the ingredients of 0 recipes" after a preview of 3). Real runs now parse what a preview planned, and a second preview still counts it.
- **Confirmations behind open sheets** — A confirmation raised from run details or the automation builder (Apply these changes, approving an automation) appeared but couldn't be clicked. It now stacks above the sheet.
- **"Nothing needs attention" without a report** — If the scan's report file is gone (for example a `reports` folder that wasn't kept), the Library asks for a new scan instead of showing an all-clear.
- **Discover imports broke the server on bind mounts and network shares** — The import job opened the web server's state.db in WAL mode from a second process. WAL's shared memory isn't reliable across processes on Docker Desktop bind mounts, NAS and SMB shares, so the server could start answering "database disk image is malformed" until restarted, and a finished import was recorded as failed. Discover's own data (sources, what was imported or rejected, the retry queue and sitemap cache) now lives in `dredger.db` next to state.db, using SQLite's ordinary rollback journal, and the job no longer touches state.db. Existing sources and history are copied over on first start. Checked with a live import on a Docker Desktop bind mount while Discover was reloaded throughout. (#102)
- **Duplicate review kept the copy with the worse name** — The copy that stays was picked by the longest name, so "THE BEST Chocolate Chip Cookies (Seriously!)" beat "Chocolate Chip Cookies". It's now the most complete copy (description, image, times, servings, tags, categories, tools, rating), and it takes the cleanest name in its group, shown in the review ("Keeps the more complete copy, renamed 'Chocolate Chip Cookies'") and applied after its duplicate is removed. Name cleanup also repairs double-encoded names like "CafÃ© Latte". (#105)
- **Mealie being down looked like an empty library** — Each request waited up to 60 seconds to connect and retried three times, so Organize sat on "Loading" for minutes and then could show "no tags". Connecting now gives up after 5 seconds (one retry), pages show an error with Try again instead of an empty state, and a notice on every page says when CookDex can't reach Mealie. Connection problems name the address tried and, inside Docker, explain that localhost means CookDex itself. (#104)
- **Stale pages after sign-in changes** — Data loaded before a forced password change is reloaded afterwards, and signing in or out clears what the previous session loaded. "Password reset required." is no longer shown as an error during that step. (#104)
- **"Delete all unused" on a fresh library** — Standard foods, units or starter tags that no recipe uses yet are no longer offered for bulk removal.
- **Testing the database connection changed the server's environment** — Test connection set the database variables on the running server while it checked, so a task starting at the same moment could pick up an unsaved draft. The test now builds its own connection.
- **AI tagging suggested no categories** — The AI only ever saw recipe names, because the prompt read ingredients from a field Mealie doesn't send. It was also told to leave categories empty when unsure. On a real library, 20 uncategorized recipes got 0 categories. With the real ingredients, a short description and a clearer rule, they got 16. Tag & Categorize can also try the AI on a few recipes first ("Try on at Most"), and fill in only missing categories, tags or tools. The Library's "no category" finding uses the categories-only setting.
- **Ingredient links on the Library** — Without Direct DB, the quality audit counted every recipe as having unlinked ingredients, because Mealie's recipe list doesn't include ingredients. It now asks Mealie which recipes have linked ingredients. On a 12,169-recipe library, Ingredients linked went from 0% to the actual 82%.
- **Name cleanups that clash** — A suggested name that another recipe already has, or that two renames would share, is now flagged in the review and left unticked. If you apply one anyway, it gets a free slug (`plum-jam-2`) instead of colliding.
- **Which spelling a merge keeps** — When usage counts aren't available (for example with more than 1,500 foods), merge suggestions keep the clean, singular spelling: `salt` over `Salt +`, `anchovy` over `anchovies`.
- **Tool recipe counts** — Mealie reports `recipeCount: 0` for every tool, so Organize showed all tools as unused and offered "Delete all unused" for tools used by thousands of recipes. Tool counts now come from Mealie's recipe filter.
- **Backup pruning only touches CookDex's own backups** — The nightly routine and the Mealie Backup task's `keep` used to delete any Mealie backup beyond the newest N, sorted by file name, including backups made by hand, uploaded ones, and the restore points taken before each change. CookDex now records the backups it creates and prunes only those, by date. Restore points taken before a change are kept separately (newest 10). Backups that existed before this version are left alone. (#103)
- **Test Mealie** — A URL missing `/api` no longer "validates" against Mealie's web page, and `/api` is added automatically wherever the URL is used. Success names the Mealie version and user. (#69)
- **Stale screens** — Refresh, sign-in, setup and saving Settings load fresh data; the cache no longer renews its own lifetime. The five-minute auto-refresh no longer loads as a signed-out user and empties the People list. (#70, #94)
- **Tag & Categorize without AI** — A provider counts as ready only with credentials. Without one, the method defaults to Rules and the AI step is skipped with a message instead of a traceback. (#71)
- **Results find you** — The run you start is selected, and the finish notice says whether it was a preview or applied changes. (#74)
- **Restart recovery** — Runs left running or queued by a restart are closed out on startup. (#75)
- **Server stalls** — Slow calls such as a hung Mealie connection test no longer freeze every other request, including the health check Docker uses. (#77)
- **Schedules re-check approval** — Revoking a task's unattended-run approval now stops live schedules created earlier; a blocked run is recorded with the reason. A schedule whose task no longer exists is turned off with a reason instead of being skipped silently on every tick. (#89, #93)
- **Bad task options** — Invalid options return 422 with the reason instead of a 500. (#87)

### Removed
- **Taxonomy Editor, Refresh Taxonomy and Cookbook Sync** — Organize now edits tags, categories, tools, cookbooks, labels, foods and units directly in Mealie, with starter sets and JSON import/export, so CookDex no longer keeps its own copy of the taxonomy. On upgrade, whatever that copy held (and any unpublished editor draft) is saved to `reports/retired-managed-taxonomy-<time>.json`, which Organize can import. Schedules that used either task are turned off with a note saying why, and the `labels`, `tools`, `taxonomy` and `cookbooks` maintenance stages are skipped with a message. Rule-based tagging and the units cleanup now read Mealie's current tags, categories, tools and unit aliases. (#93)

## [2026.9.1] - 2026-09-26

### Added
- **Update notice** — Optional server-side release checks run on startup and cache results for 24 hours. A newer stable CalVer release appears in a banner dismissible per version and on About. Disable Check for Updates in Settings to prevent requests. Privacy text documents the request and its network metadata. (#64)

### Fixed
- **Retained taxonomy links** — Replace mode preserves IDs and recipe links for entries still in the source config. Missing entries are created before unwanted entries are deleted, and failed creation prevents destructive cleanup. (#53)
- **Conservative junk cleanup** — Suspicious titles no longer authorize deletion. Only records missing both meaningful ingredients and usable instructions qualify; ambiguous matches appear as review candidates in the report. Failed inspections now fail the job. (#52)
- **Direct DB group scope** — Jobs resolve the authenticated API user's group and verify it against the connected database, failing closed on mismatch. DB delete lookups also include that group. (#60)
- **Durable reimport resume** — A separate, atomically replaced completion checkpoint survives interrupted reports, repeated resumes, and previews. Completed recipes are filtered before the per-run limit. (#55)
- **Dedup keeper choice** — Copy suffixes, including numbered copies, are penalized like numeric duplicate suffixes so their longer titles do not win. (#57)
- **Dredger import limits** — Source duplicates and HTTP 409 responses are marked known without consuming the new-import budget. Running imports are drained when a site aborts so their results are recorded. (#58)
- **Read-only DB initialization** — Opening a Direct DB client no longer creates or commits schema indexes. (#61)
- **Build/version separation** — Ordinary web builds no longer increment the release version. The explicit version command synchronizes VERSION, package.json, and both root package-lock version fields. (#59)

### Changed
- **Shared job transport and failure handling** — Taxonomy sync and audit reuse shared pagination and retry sessions; food/unit merges use their explicit contracts. Taxonomy and cookbook write failures produce failing job status. Remaining PostgreSQL and broader job review work is split into #65 and #66. (#62)

## [2026.9.0] - 2026-09-26

### Added
- **Merge duplicate tags and categories** — `cleanup-duplicates` has new targets: Tags & Categories, Tags only, and Categories only. They merge near-duplicates through Mealie's native merge routes (Mealie v3.25+) instead of only reporting or deleting them. Names count as duplicates only when they differ by case, spacing, punctuation, accents, `&` vs `and`, or a plural ending whose singular also exists. Recipes move to the most-used spelling. Mealie doesn't update cookbook filters that point at the removed entry, so CookDex repoints those cookbooks too. Older Mealie servers are detected and skipped with a warning. (#45)
- **Rating and food-label cookbook filters** — Cookbook filters and the cookbook editor support `rating` comparisons (for example `rating >= 4`) and food labels (`recipeIngredient.food.label.name`, resolved to IDs at sync time). Out-of-range ratings are rejected, and a filter Mealie refuses now says which Mealie version it needs. (#46)

### Fixed
- **Ingredient parsing keeps per-line metadata** — Replacing unparsed ingredient lines no longer drops step-to-ingredient links, section titles, or recipe-specific substitutions (Mealie v3.26+). A title on a dropped header line moves to the next ingredient. A recipe whose linked or substituted line would be dropped goes to review instead of being patched. (#47)
- **Ingredient parsing no longer writes during dry runs** — New foods the parser proposes used to be created in Mealie as soon as a recipe was parsed, even in a dry run and even when the recipe was then sent to review. They are now created only right before a recipe is actually patched, and only once per run however many recipes share them. A dry run lists the foods it would create, and a recipe whose new food can't be created goes to review instead of being saved without it. (#51)
- **Reimport CLI required no `--apply`** — Running `python -m cookdex.recipe_reimporter` directly could write to Mealie without `--apply`. It now previews unless `--apply` is passed, and `DRY_RUN=true` still forces a preview. Web UI runs are unchanged. (#54)
- **Cleanup jobs reported success after failed writes** — Dedup, junk filter, name normalizer, reimport, yield normalizer, food/unit cleanup, label/tool sync, and tag/category merges now exit nonzero when their report records any failed operation, including partial failures. Data maintenance therefore stops at a failed cleanup stage unless `continue_on_error` is on. (#56)
- **Default cookbooks matched nothing** — The shipped `cookbooks.json` stored tag and category IDs from one specific Mealie instance, so every cookbook seeded from it came out empty everywhere else. It now uses names, which cookbook sync resolves against the connected Mealie. Existing installs still holding the old default filters are rewritten on startup; filters you have edited are left alone. **Initialize from Mealie** now stores organizer and label filters by name too. (#48)
- **Direct DB delete no longer edits other recipes** — Deleting a recipe through Direct DB used to remove the ingredient line from every recipe that used it as a sub-recipe. It now clears the link and keeps the line, filling an empty note with the deleted recipe's name. It also clears `users.owned_recipes_id`, which could block the delete on PostgreSQL. (#49)
- **Direct DB recipe delete on Mealie v3.26+** — The `clean-recipes` Direct DB fallback now clears ingredient substitutions (`recipes_ingredients_substitutions`), step-linked notes (`recipe_note_ref_link`), and step-linked ingredients (`recipe_ingredient_ref_link`) before their parent rows. Mealie declares these foreign keys without `ON DELETE CASCADE`, so on PostgreSQL a recipe using any of them could not be deleted. Tables missing from older Mealie versions are skipped, and a failed delete now rolls back completely and reports the error instead of silently continuing with a partial delete.

### Changed
- **Mealie v3.28.0 recertification** — Reviewed the v3.22.0–v3.28.0 releases, diffed the v3.21.0 and v3.28.0 OpenAPI specs and database schemas, and passed all 26 non-AI dry-run scenarios (including Direct DB) plus the 23 API scenarios in apply mode against the immutable v3.28.0 image. Ingredient substitutions and step-linked notes (new in v3.26) survive CookDex's recipe, food, and unit writes. None of the removed endpoints (`GET /auth/refresh`, `POST /groups/seeders/labels`, `POST /recipes/create/image`) were used by CookDex.
- **One compose file** — Removed `docker-compose.yml`, which duplicated `compose.ghcr.yml` with hardcoded port and refresh-mode values. `scripts/docker/update.sh` now uses `compose.ghcr.yml`, so `WEB_BIND_PORT` and `TAXONOMY_REFRESH_MODE` set in `.env` are honored there too.
- **Single dependency list** — Removed `requirements.txt`, which had drifted from `pyproject.toml` (it was missing `python-slugify`). The Dockerfile and Ubuntu installer now install from `pyproject.toml` only.
- **Repository housekeeping** — Removed agent planning notes under `docs/superpowers/`, renamed `AGENTS.MD` to `AGENTS.md`, and expanded `.dockerignore` so tests, docs, caches, and local runtime output stay out of the Docker build context.
- **`latest` now means the latest release** — Pushes to `main` publish `edge` and a `sha-` tag instead of moving `latest`, so `latest` changes only when a `v*` release is tagged. Use `COOKDEX_TAG=edge` to follow `main`.
- **Container image retention** — A weekly workflow deletes untagged images and all but the 20 newest `sha-` builds from GHCR. Releases, `latest`, and `edge` are never touched.
- **Web UI tests in CI** — Added `npm test` and a CI step to run `web/tests`, which existed but were never run.

## [2026.7.2] - 2026-07-26

### Security
- **PostCSS advisory** — Updated the transitive PostCSS dependency to 8.5.23, clearing a high-severity path-traversal advisory in the web build toolchain (arbitrary `.map` file disclosure through `sourceMappingURL` auto-loading).

### Fixed
- **About page card layout** — Project Links now sits directly below the CookDex details card in an independent desktop column instead of being pushed down by the taller Privacy & Data card.
- **Node version mismatch in the build toolchain** — Vite 8 requires Node `^20.19 || >=22.12`, but the documentation advertised Node 18, CI pinned the bare major `20` (which resolved to 20.18 and built with a version warning), and the Dockerfile build stage used `node:20-alpine`. The requirement is now declared once in `web/package.json` and CI, the Dockerfile, and the docs are checked against it by tests.
- **Live compatibility QA** — The Mealie dry-run pipeline now removes a retired `skip_ai` option and only injects `dry_run` into tasks that support it, restoring complete validation coverage instead of failing during task construction.

### Changed
- **Responsive layout coverage** — The About page now has a browser-level geometry regression test for the compact three-column desktop layout and the overflow-free single-column layout.
- **Mealie v3.21.0 recertification** — Pulled the immutable v3.21.0 image, reviewed the API surface and intervening releases, and passed all 25 non-AI CookDex compatibility scenarios.
- **Forked cross-promotion** — The About page and README now introduce [Forked](https://apps.apple.com/us/app/forked-recipes/id6760947117), Knownframe's native Mealie companion for recipe discovery, meal planning, and shopping lists.
- **Dark-mode screenshots** — Refreshed all five README product screenshots from the current CookDex interface at 1920×1080.
- **Contributor documentation** — `CONTRIBUTING.md` and `docs/LOCAL_DEV.md` now cover the ruff and bandit gate added in 2026.7.1; previously they described `pytest` alone, so a contributor could pass locally and fail CI.
- **Settings reference** — Documented `TAXONOMY_REFRESH_MODE`, `AI_BATCH_HEARTBEAT_SECONDS`, `OLLAMA_REQUEST_TIMEOUT`, and `OLLAMA_NUM_THREAD`, which appeared in no documentation, along with the 500-run history retention introduced in 2026.7.1.
- **README** — Added a requirements section and concrete before/after examples generated from the name normalizer rather than written by hand, and promoted recipe dredging from a bullet to a section describing what it actually verifies.
- **Security policy** — `SECURITY.md` no longer promises a response time.

## [2026.7.1] - 2026-07-25

### Security
- **Environment key injection through settings** — `PUT /settings` now rejects any key the environment catalog does not declare, and stored settings and secrets are filtered against the catalog before they are exported to task subprocesses. Previously the `settings` and `secrets` halves of the payload were unvalidated, so a saved key such as `PATH`, `PYTHONPATH`, or `LD_PRELOAD` was injected into the next task run's environment. Secret-backed keys sent through `settings` are also refused so they cannot be stored unencrypted.
- **Task option allowlists enforced server-side** — Option `choices` were previously sent to the UI for rendering but never checked on the server, leaving the API and saved schedules free to submit any value. They are now enforced when the execution is built, and the undocumented `config_file` passthrough that handed an arbitrary filesystem path to `rule_tagger --config` has been removed.
- **Login username enumeration** — A failed login now performs the same password-hash work whether or not the account exists, so response timing no longer distinguishes valid usernames.
- **Login rate limiting behind a proxy** — Attempts are tracked per username as well as per client IP, with a much larger IP allowance. Behind a reverse proxy every request shares the proxy's address, so a handful of failures previously locked out every user; a targeted lockout now follows the account being guessed while the IP bucket still caps credential stuffing. Idle buckets are swept instead of accumulating for the process lifetime.
- **SSH host key changes surfaced** — A changed host key during Mealie DB detection is no longer swallowed by a catch-all that silently retried over the `ssh` binary; it is reported to the caller as its own error.
- **Dredger site validation detail hardening** — Recipe source URL checks now return a generic validation failure instead of exposing hostname resolution results or the internal address rule that blocked the request.
- **Cache headers on API responses** — Authenticated JSON responses now carry `Cache-Control: private, no-cache` so they cannot be retained by a shared cache.

### Changed
- **Session cleanup moved off the request path** — Expired sessions were purged on every authenticated request, taking a global write lock and scanning the table each time. The sweep now runs on a periodic scheduler job; session lifetime is still enforced per request.
- **Run history retention** — Run rows are pruned to the most recent 500 by the same periodic job. Log files already rotated, so the table previously grew without bound and kept rows whose logs were long gone.
- **Database indexes** — Added indexes for session lookups by username and expiry and for the run history listing.
- **Settings API split** — SSH execution and Mealie DB credential detection moved out of `routers/settings_api.py` into `webui_server/db_detect.py`, roughly halving the router module.

### Fixed
- **Run history ordering** — Runs were ordered by `created_at` alone. That column comes from a wall clock whose resolution is coarse on some platforms, so runs created in quick succession can share a timestamp and the newest-N selection became arbitrary among them; with fully tied timestamps, pruning kept the oldest runs and deleted the newest. Ordering now breaks ties on `rowid`, which follows insertion order.
- **Corrupt password hashes** — `verify_password` now returns `False` for a malformed stored hash instead of raising on the base64 decode.
- **Invalid AI provider values** — The provider option now offers the values the categorizer actually accepts (`chatgpt`, `anthropic`, `ollama`). `openai` was previously accepted by the web UI and then rejected by the CLI mid-run.
- **Dead progress-throttle state in the ingredient parser** — Removed leftover timestamp bookkeeping from a time-based progress throttle that is now count-based.

### Performance
- **Logo assets** — The two branding images were 1536×1024 PNGs of about 2 MB each, together 91% of the web UI payload. Converted to WebP at the same resolution: 4084 KB → 130 KB (−97%), with a mean per-channel difference of 0.07/255 at the sizes they actually render. The PNG originals remain in `branding/`.
- **Response compression** — Added gzip for API and static responses. JavaScript and CSS previously transferred uncompressed at 419 KB; they now transfer at about 118 KB.
- **Immutable caching for build assets** — Vite emits content-hashed filenames, so `/assets/*` is now served with a one-year immutable `Cache-Control` and no longer costs a revalidation round-trip per file on repeat loads.
- **Database connection reuse** — `StateStore` opened a new SQLite connection and re-applied its PRAGMAs for every operation, which measured 0.253 ms against 0.0007 ms on a reused connection. One dashboard load made 41 connections; it now makes none beyond the first per thread, and the local request set dropped from 18.8 ms to 10.8 ms on an empty database.
- **Overview metrics** — The eight Mealie collections are now fetched concurrently instead of one after another, and the seven that are only needed as totals are counted through the pagination envelope's `total` rather than downloaded in full (servers that omit the field fall back to a full pass). Against a stub server at 150 ms latency the fetch went from 1273 ms to 167 ms.
- **Count queries for `/about/meta`** — Counts were computed by materializing rows: 500 full run records, every user, and every schedule — the last also probing the scheduler once per schedule. All are now `COUNT(*)`.
- **Config file listing** — The taxonomy collection probe ran one query per collection; it is now a single grouped query.
- **Dredger known-URL checks** — The scan loop queried the database once per candidate URL, opening a connection each time. Because a known URL skips the network entirely, re-scanning an already-crawled sitemap was purely database-bound. The known set is now loaded once per site: 286 ms → 0.6 ms per 1000 URLs.
- **Quality audit recipe query** — The five `LEFT JOIN`s produced a cartesian intermediate before aggregating (29,364 rows for 400 recipes). Each relation is now aggregated before it is joined back, for identical results about 9× faster.
- **Mealie connection pool** — The HTTP adapter used urllib3's default of 10 pooled connections while task pools and the metrics fetch can exceed that, forcing a fresh handshake per request. The pool is now sized explicitly.

### Added
- **Lint and security scanning in CI** — Ruff (scoped to defect-catching rules) and Bandit (baselined so it fails only on newly introduced findings) now run on every push and pull request.
- **Python 3.9 in the test matrix** — `requires-python` declares 3.9 as the floor but CI only exercised 3.11 and 3.12.

## [2026.6.1] - 2026-06-21

### Security
- **Web dependency security alerts** — Updated Vite to 7.3.5 and pinned the transitive esbuild dependency to 0.28.1, clearing the current npm audit findings for the web UI toolchain.

### Changed
- **Mealie v3.19.2 recertification** — Pulled the latest Mealie `mealie-next` branch through v3.19.2, reviewed the CookDex API compatibility surface, and updated the README compatibility badge to Mealie v3.19.2.

## [2026.5.3] - 2026-05-17

### Changed
- **Mealie v3.17 recertification** — Reviewed Mealie releases v3.15.0 through v3.17.0 and updated the README compatibility badge to Mealie v3.17.
- **Current Mealie API payloads** — Food creation now uses the current `POST /foods` schema before falling back to the legacy `groupId` payload, and food/unit merges use the documented v3 payloads directly.

## [2026.5.2] - 2026-05-02

### Changed
- **Library-backed parsing cleanup** — Replaced several hardcoded parsing and normalization paths with established library helpers across recipe URL handling, cookbook filters, recipe naming, re-imports, yield normalization, taxonomy workspace checks, and web utility formatting.

### Fixed
- **Parser edge-case coverage** — Added focused regression tests around categorizer JSON recovery, URL canonicalization, cookbook matching, settings detection, taxonomy workspace validation, recipe re-imports, and maintenance cleanup helpers.

## [2026.5.1] - 2026-05-02

### Fixed
- **Docker recipe source defaults** — Recipe Sources now loads packaged default sites from `COOKDEX_ROOT` before falling back to module-relative paths, restoring default site loading and `recipe-dredger` setup for Docker installs.

## [2026.4.2] - 2026-04-25

### Security
- **Dredger SSRF protection** — Sitemap URLs, recipe candidates, and redirect targets are now validated before crawler and verifier requests, blocking private, link-local, metadata, and non-HTTP targets.
- **Forced password reset enforcement** — Password changes revoke existing sessions for the target user, and accounts with pending forced resets are blocked from non-reset endpoints server-side.
- **Ollama validation detail hardening** — Settings connection tests now return a generic validation failure instead of exposing hostname resolution or validation exception details.

### Fixed
- **Dredger dry-run isolation** — Preview runs no longer persist imported, rejected, or retry state, preventing dry runs from causing later live imports to skip recipes.
- **Backup pruning safety** — Backup pruning now requires dangerous-task approval and validates retention with `keep >= 1`.
- **Release helper** — `scripts/release.sh` now works when run without optional bump arguments.
- **Web UI QA smoke** — The local smoke test keeps the backup retention default intact when exercising the task options flow.
- **Ollama settings test** — Invalid Ollama URLs now return a validation failure instead of raising from the settings API.
- **Ollama categorizer recovery** — JSON recovery handles Ollama-style responses more reliably.
- **Favicon safe area** — Browser, PWA, and app icons were regenerated with safer padding so the CookDex mark is no longer clipped.

### Changed
- **Local-first UI loading** — Tasks, activity, schedules, settings, config, users, quality, about, and health data now load before slower live Mealie overview metrics refresh in the background.
- **Dashboard and task activity polish** — The Overview page now uses the refreshed dashboard treatment, and task rows include clearer log access that scrolls directly to the selected run output.
- **Ollama categorizer progress visibility** — Long-running local model categorization now reports progress more clearly, with additional Ollama tuning settings for context, output size, and batch size.
- **Documentation refresh** — The README is now onboarding-focused, technical docs and in-app Help Center content were checked against current behavior, and static documentation accuracy tests were added.
- **Web dependency refresh** — PostCSS was updated through the Dependabot npm group.

## [2026.4.1] - 2026-04-07

### Security
- **Role-based access control** — Users now have `owner` or `editor` roles; owner-only routes (users, settings, debug) are enforced server-side with atomic last-owner protections
- **Session cookie TTL** — Login cookies now set `Max-Age`/`Expires` matching `WEB_SESSION_TTL_SECONDS` so sessions survive browser restarts

### Fixed
- **Schedule validation** — Invalid schedule inputs rejected with 422 before DB writes; legacy broken schedules surface `validation_error` instead of silently failing
- **Backup timeout** — Mealie backup POST timeout increased from 2min to 15min, pre-command timeout from 5min to 20min, to support large datasets

### Changed
- Mealie badge updated to v3.14

## [2026.3.63] - 2026-03-25

### Security
- **SSRF fix** — Starter pack import endpoint now validates URLs through `_validate_service_url`, blocking private IPs, cloud metadata endpoints, and non-HTTP schemes
- **Prompt injection hardening** — Recipe names, slugs, and ingredients are sanitized before AI prompt interpolation (strips control chars, role markers, and common injection phrases)
- **Identified User-Agent** — Dredger crawler now sends `CookDex/{version}` with repo link instead of anonymous `python-requests` default
- **Rate limit floor** — Hard minimum 1s crawl delay that cannot be bypassed by configuration

### Changed
- Default site list moved from hardcoded Python to `configs/default_sites.json` — cleaner data/code separation

## [2026.3.62] - 2026-03-24

### Fixed
- **Runaway task prevention** — AI categorizer now aborts immediately when provider is unavailable (rate-limit/quota exhausted) instead of retrying indefinitely for days
- Rate-limit retries reduced from 15 to 5 per API call; raises `ProviderUnavailableError` on exhaustion
- Consecutive batch failure circuit breaker — 3 failures in a row aborts the run
- **4-hour max run duration** enforced on all tasks (configurable via `MAX_RUN_DURATION_SECONDS` in Settings)

### Changed
- Default ingredient parser confidence threshold lowered from 80% to 70% — dramatically reduces expensive OpenAI parser fallbacks
- Categorizer batch size increased from 20 to 50 — fewer API calls, better cost amortization
- Categorizer prompts compacted to comma-separated taxonomy lists — reduces token usage per request

## [2026.3.61] - 2026-03-22

### Added
- **Privacy & Data** card on About page — shows telemetry, analytics, credential storage, and network access at a glance with detailed explanations
- **Privacy** section in README — documents data handling, credential storage, AI provider disclosure, and cookie usage
- **Bad scrape detection** in junk filter — catches recipes where the scraper produced garbled data:
  - Char-by-char HTML steps (scraper iterated an HTML string character by character, producing hundreds of single-char steps)
  - Collapsed ingredients (entire ingredient list jammed into a single note field as unparsed text)
- "Bad scrapes" option in junk filter reason dropdown (UI and CLI `--reason bad_scrape`)
- Mealie-to-Tandoor migration script (`scripts/migrate_mealie_to_tandoor.py`) — direct API-to-API recipe transfer with image support, resumability, and Unicode-safe output

## [2026.3.59] - 2026-03-22

### Added
- **Direct DB setup wizard** (`scripts/setup-db-tunnel.sh`) — interactive script that handles SSH key generation, copying, volume mounting, settings configuration, and container restart in one command
- Wizard writes SSH settings directly into CookDex's state database — no manual field entry needed
- "Merge Defaults" button on Recipe Sources — adds new curated sites from updates without removing existing sites
- Site add validation — checks reachability and requires a sitemap before adding; shows "Validating..." state during check

### Fixed
- SSH key validation now searches `/app/.ssh/` and `/tmp/.ssh-app/` in addition to `~/.ssh/`, and checks read permission — fixes "key not found" and permission errors in Docker
- SSH known_hosts path falls back to `/tmp/.ssh-app/` when `~/.ssh/` doesn't exist — fixes paramiko failure when `HOME=/nonexistent` (app user in Docker)
- Test DB now uses draft values from the UI like all other connection tests — no need to Apply Changes before testing
- Default SSH Key Path changed from `~/.ssh/cookdex_mealie` to `/app/.ssh/cookdex_mealie` to match the documented container mount path
- Tasks without a dry run option (e.g. Health Check) now show "Run" instead of misleading "Preview Run"

### Removed
- Removed 5 unreachable seed recipe sites (hard Cloudflare blocks / 406 rejections)

### Changed
- Renamed "Region" to "Group" throughout Recipe Sources — allows organizing sites by any category (e.g. Vegan, Budget, Keto), not just cuisine region; existing databases auto-migrate on startup
- Rewrote Direct DB docs — leads with setup wizard, then manual steps as fallback
- Removed misleading `pip install 'cookdex[db]'` from docs (dependencies are included in Docker image)
- Updated in-app help guides to match new wizard-first setup flow

## [2026.3.45] - 2026-03-21

### Added
- **Mealie Backup** task — create and prune Mealie backups via the admin API, with optional retention limit
- **Backup First** option on destructive tasks (Data Maintenance, Clean Recipes, Ingredient Parser, Tag & Categorize, Re-import, Cleanup Duplicates) — creates a Mealie backup before the task runs; hidden in dry-run mode
- Pre-command support in task runner — tasks can now run prerequisite commands (e.g. backup) before the main task, with automatic abort on failure
- Mealie server capabilities detection — connection test now probes `/about` for server version and feature flags
- `get_about()` method on `MealieApiClient` for querying Mealie server info
- Unit standardization fields (`standardUnit`, `standardQuantity`) supported in unit creation and alias metadata
- Mealie compatibility badge in README (validated against Mealie v3.13.1)
- Connection test response now includes `capabilities` object with `version` and `enableOpenaiTranscription`
- Health/debug report includes Mealie server capabilities alongside connection status

### Changed
- `_test_mealie_connection` returns server capabilities (version, transcription support) alongside connection status
- Settings test endpoint (`POST /settings/test/mealie`) returns `capabilities` when connection succeeds
## [2026.3.44] - 2026-03-21

### Security
- Subprocess env isolation — tasks receive only essential system vars + catalog vars, no longer inherit full parent env
- Added CSP, X-Frame-Options, X-Content-Type-Options, and Referrer-Policy security headers
- Debug endpoint no longer exposes internal Mealie/Ollama URLs — reports `set`/`not set` only
- Health endpoint no longer exposes app version or base path to unauthenticated callers
- SSH host validation tightened — removed `%` from allowed chars to prevent config injection
- SSH username and container name validation require alphanumeric first character to block flag injection
- SSRF protection extended to block Azure (168.63.129.16) and Alibaba Cloud (100.100.100.200) metadata IPs
- Auto-generated encryption key now stored in `.secrets/` subdirectory, separated from state database

### Accessibility (WCAG 2.1 AA)
- Added `:focus-visible` outlines on all interactive elements (buttons, inputs, nav items, toggles)
- Added `@media (prefers-reduced-motion: reduce)` to disable all animations
- Added `.sr-only` utility class for screen reader content
- Replaced `title` with `aria-label` on all icon-only buttons across Tasks, Users, Recipe Sources, and Recipe Organization pages
- Added `aria-label` to all search, filter, and unlabeled form inputs
- Added `scope="col"` to all table headers; empty header columns given sr-only labels
- Error/warning banners now use `role="alert"` and notice banners use `role="status"` for screen reader announcements
- Task badges (AI, DB) use `role="img"` with `aria-label` instead of title-only
- Improved disabled button contrast with explicit background/color instead of opacity-only

### Changed
- Replaced "Description" with "Ingredients Parsed" in gold medallion quality dimensions — all 6 dimensions are now actionable by the pipeline

## [2026.3.43] - 2026-03-21

### Changed
- Replaced "Description" with "Ingredients Parsed" in gold medallion quality dimensions — all 6 dimensions are now actionable by the pipeline

## [2026.3.42] - 2026-03-20

### Changed
- Split monolithic `App.jsx` (4925 lines) into 8 page components — App.jsx is now a 1160-line shell handling auth, routing, and shared state
- Extracted task log parser and renderers into `taskLogUtils.jsx`

### Docs
- Added missing `slug-repair` and `reimport-recipes` tasks to README, TASKS.md, and DIRECT_DB.md
- Fixed `tag-categorize` method default (`ai` → `both`) and added `recat` option in TASKS.md
- Fixed `ingredient-parse` confidence default (`75` → `80`) and added `max_recipes`/`no_cache` options in TASKS.md
- Added dredger-sites API endpoints to TASKS.md

## [2026.3.41] - 2026-03-20

### Added
- `--no-cache` flag for ingredient parser to bypass scan cache and reprocess all unparsed recipes
- "Bypass Cache" toggle in Tasks UI for ingredient parser
- Concurrent recipe prefetch (8 workers) for significantly faster parser runs

### Fixed
- Ingredient parser was sending `strategy` instead of `parser` to Mealie API — brute force and OpenAI fallbacks were never actually used
- Recipes fetched from list endpoint were missing ingredient data, causing all recipes to be skipped as "empty"

## [2026.3.40] - 2026-03-17

### Added
- UI screenshots in README (overview, tasks, recipe sources, taxonomy, settings)
- Credit to original Recipe Dredger author (D0rk4ce) in Recipe Sources UI

### Fixed
- Overview page cookbooks count showing 0 — added cookbook fetch to overview metrics API

## [2026.3] - 2026-03-15

### Added
- **Recipe Dredger** — discover and import recipes from curated sites via sitemap crawling, with language filtering and parallel workers
- **Mobile-friendly UI** — touch targets, responsive tables, adaptive polling, hamburger menu navigation
- **URL-based routing** — pages reflect in the browser URL (`/cookdex/tasks`, `/cookdex/settings`, etc.) with back/forward support
- **ETag caching** — backend returns `304 Not Modified` for unchanged API responses; frontend skips re-parsing
- **SQLite metrics cache** — dashboard overview loads from cache (~100ms) instead of live Mealie API calls (~60s), invalidated after task runs
- **Workspace draft reset** — "Initialize from Mealie" and "Import Starter Pack" now reconcile the workspace draft automatically
- **Junk detection** — filters failed scrapes, GUIDs, and empty-ingredient recipes before import
- **DB indexes** — automatic index creation on Mealie tags/tools/categories tables for faster lookups
- **Slug repair task** — detect and fix slug mismatches between API and database
- **Recipe reimporter** — re-scrape recipes from their original source URLs with parallel workers

### Changed
- AI provider settings (OpenAI, Anthropic, Ollama) are now hidden when their provider is not selected
- Run polling adapts to activity: 5s when tasks are active, 30s when idle (was fixed 3s)
- Log polling increased from 1.5s to 3s with proper cleanup of stale closures
- Settings/taxonomy saves no longer trigger a full data reload — only the changed data is refreshed
- Taxonomy content is lazy-loaded when navigating to pages that need it
- Ingredient parser reuses bulk-fetched recipe data instead of re-fetching each recipe individually
- Deduplicator deletes recipes in parallel (4 workers) instead of sequentially
- Hover effects wrapped in `@media (hover: hover)` to prevent sticky states on touch devices
- Overview stats grid uses 4 → 2 → 1 column progression across breakpoints
- Docker volumes simplified: `./configs` mount removed (taxonomy data lives in SQLite)

### Removed
- 920 lines of dead code from the old recipe organization editor
- Unused `configs/config.json` (no code referenced it)
- `configs.defaults` backup layer from Dockerfile
- Unused `PROVIDER` environment variable from docker-compose

### Fixed
- Log viewer maximized mode was pushed off-screen on mobile by sidebar offset
- Ingredient parser was re-fetching every recipe individually after already bulk-fetching all of them
- Taxonomy workspace showed phantom diffs after importing from Mealie or starter pack
- Dredger live mode had double `/api` prefix causing 404 on all Mealie calls

### Security
- SSRF protection hardened with DNS resolution and private IP blocking
- SSH subprocess args passed via temp config file instead of CLI to prevent injection
- CodeQL alerts resolved for command injection and path traversal

## [2026.2] - 2026-02-28

### Added
- Web UI with task runner, scheduler, and settings management
- Multi-user authentication with password complexity enforcement
- Encrypted secret storage (Fernet cipher with auto-generated key)
- Taxonomy workspace with draft/validate/publish workflow
- Quality audit with gold/silver/bronze scoring
- Data maintenance pipeline (14-stage sequential processing)
- Ingredient parser with NLP + AI fallback and confidence thresholds
- Tag categorizer with rule-based and AI-powered classification
- Direct database access for bulk operations (PostgreSQL + SQLite + SSH tunnel)
