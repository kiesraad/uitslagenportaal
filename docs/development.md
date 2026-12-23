# Development

Development, testing and operational documentation for the Uitslagenportaal. See
[README.md](README.md) for the project description, and [AGENTS.md](AGENTS.md) for
instructions aimed at AI agents working in this repository.

## Development setup (Docker)

Start the full stack (database, backend, frontend and reverse proxy) with Docker Compose:

```bash
docker compose up -d --build
```

The portal is then available at http://localhost:8080.

Install plugins for `ruff` and `biome` in your IDE to use the required formatting/linting.

Tailwind classes outside a `className` attribute go in `twMerge(…)` or a `` tw`…` `` template
(`frontend/src/utils/tw.ts`). Biome sorts those already; for IDE autocompletion, tell the Tailwind CSS
plugin about both functions:

- JetBrains: *Settings › Languages & Frameworks › Style Sheets › Tailwind CSS*, add
  `"classFunctions": ["twMerge", "tw"]` to the configuration JSON.
- VS Code (Tailwind CSS IntelliSense): add `"tailwindCSS.classFunctions": ["twMerge", "tw"]` to your settings.

De backend (`backend/`) is gemaakt met Django 6 + DRF in Python 3.13, managed met uv; the frontend
(`frontend/`) is React 19 + TypeScript + Vite + Tailwind 4. See [AGENTS.md](AGENTS.md) for the
repository layout and conventions, and [CONTRIBUTING.md](CONTRIBUTING.md) for how to contribute.

### Environment variables

No `.env` file is required for Docker development. Database and backend settings are configured in `docker-compose.yml` and passed to the containers automatically (`DB_HOST=db`, etc.).

The API response cache is off by default (`API_CACHE_TIMEOUT=0`), so changes show up straight away during development;
the Helm chart turns it on through `backend.apiCacheTimeout` (600 seconds).

### Election data (`.data`)

Put EML XML fixture files on your machine in:

```
backend/.data/
```

This can be recent data, or historical election EML XML data from [data.overheid.nl](https://data.overheid.nl).This folder is mounted into the backend container at `/app/.data`.

### Object storage

Uploaded and generated files are stored in an S3-compatible bucket. Locally that is
the `object-storage` service (RustFS); in production it is Scaleway Object Storage.

- API: http://localhost:9000
- Console: http://localhost:9001 (user `uitslagenportaal`, password `password`)
- Bucket: `uitslagenportaal`, created on `docker compose up` by a `post_start` init
  container on the `backend` service. To (re)create it by hand:
  `docker compose run --rm backend-scripts python manage.py ensure_bucket`

The backend reaches the bucket at `object-storage:9000` over the compose network,
but generates public URLs pointing at `localhost:9000`, since that is the host the
browser can reach. Both are configured through `S3_*` environment variables in
`docker-compose.yml`.

#### Using the RustFS console

To browse the bucket by hand, open http://localhost:9001 and log in with the
`uitslagenportaal` / `password` credentials above. This is RustFS's own web UI, so it
speaks RustFS's XML natively.

A generic S3 GUI client (e.g. Cyberduck) can be pointed at http://localhost:9000
instead, but RustFS omits the `<Owner>` element that older S3 libraries expect on
listing responses. Cyberduck's built-in "Amazon S3" profile uses such a library and
fails with `Failed to parse XML document ... ListBucketHandler`, so the RustFS console
is the more reliable option for local dev.

When uploading files such as election_config.json files, it is advised to use an S3 GUI client. Credentials are maintained by the development team.

### First-time database setup

After the stack is running:

```bash
docker compose run --rm backend-scripts python manage.py migrate
docker compose run --rm backend-scripts python manage.py reset_and_import
```

`reset_and_import` wipes election data, seeds the election config, and imports all `*.xml` files from `backend/.data/`.

To import again without wiping (e.g. after adding files):

```bash
docker compose run --rm backend-scripts python manage.py import_election .data
```

### Importing from GitHub

On production, we import the XML files from a GitHub repo. We can test this import by generating our own
test-repo, based on the data in `.data`. Checkout the test-data repo next to this project and use 
the `build_ingress_repo` command to add branches with commits similar to the official repo (from backend folder): 
```bash
uv run manage.py build_ingress_repo --source .data/AB23 --dest ../../uitslagenportaal-test-emls/ --election-id AB2023
```
Then push the branches to the remote, and configure the repo in the `.env` file to start importing its data using
the Celery task `import_next_eml_commits`. 

### Importing election configs from object storage

In production, election configs are not seeded: they are placed by hand as JSON files in the
bucket under `election_configs/`, e.g. `election_configs/AB2023.json`. A Celery beat task
(`election.tasks.import_election_configs`) polls that folder every 5 minutes and imports any file
that is new or has changed since it was last imported.

To trigger it by hand instead of waiting for the schedule:

```bash
docker compose run --rm backend-scripts python manage.py import_election_configs
```

To write a new election config, start from the template command, which prints the expected shape
(type/description/example per field) to stdout:

```bash
docker compose run --rm backend-scripts python manage.py generate_election_config_template
```

Pass `--output` to write it to a local file instead of printing it, e.g.
`--output my_election.json`. This command is only meant to be run locally, to give an
administrator or developer a starting point to fill in by hand; it writes to the local
filesystem.

After filling in the template with real values, validate it before uploading it to the bucket:

```bash
docker compose run --rm backend-scripts python manage.py validate_election_config my_election.json
```

This checks required fields, the `category` enum, ISO 8601 datetimes and the timeline dates,
and reports every problem it finds rather than stopping at the first one. A `voting_day` timeline
date is optional: without one, the importer adds it at `election.date`.

### Importing proces-verbalen

`import_pvs` reads proces-verbaal PDFs from the `pv_import` storage. A Celery beat task
(`file_import.tasks.import_pvs`) runs that same import every 5 minutes. After a PDF is
copied into default storage, or skipped as a duplicate, it is deleted from `pv_import`.
A PDF that is unreadable or has missing or invalid metadata moves to `pv_import_failed/` at
once. Any other failure, such as a region whose EML is not imported yet, is retried after
5 minutes, 20 minutes, 1 hour, 12 hours and 24 hours before the file moves there too; a
file uploaded again under the same name starts that schedule afresh. After each sweep it queues one
zip rebuild per gemeente that received a polling-station PV (including a Na 31-2 or Na 14-2
Bijlage 1) in that sweep; the zip is stored in object storage and the download endpoint redirects to it.

| `PV_IMPORT_SOURCE` | `pv_import` is |
| --- | --- |
| `s3` (default) | The `PV_IMPORT_BUCKET` bucket (default `pvs`), on the same connection as `default` |
| `folder` | A `FileSystemStorage` on `PV_IMPORT_FOLDER` under `backend/` (default `.data`) |

To read the local folder instead of the bucket, put this in `backend/.env`, or in the
`backend` service environment in `docker-compose.yml`:

```
PV_IMPORT_SOURCE=folder
```

Identity is read from PDF Info keys. `PvElection`, `PvModel` and `PvRegionName` are required.
`PvStembureau` is required for N10-1, N10-2, NA14-1, NA14-2-B1 and NA31-2-B1 (`PvRegionName` is then the
gemeente). `PvCsb` is required for N10-1, N10-2 and NA14-1 in a waterschapsverkiezing. Subfolders are included.

```bash
docker compose run --rm backend-scripts python manage.py import_pvs
```

### One-off commands

The `backend-scripts` service can run management commands while the stack keeps running:

```bash
docker compose run --rm backend-scripts python manage.py migrate
docker compose run --rm backend-scripts python manage.py seed
```

### Common commands

- Ruff format:
  ```bash
  docker compose run --rm backend-scripts ruff format
  ```

- Biome lint:
  ```bash
  docker compose run --rm frontend npm run lint
  ```
  
- Biome format:
  ```bash
  docker compose run --rm frontend npm run format
  ```

### Election visibility and deletion

Elections disappear from the portal automatically 3 months after their
`ElectionConfig.date`. This is derived from the date at request time, so nothing
has to be run to hide an election.

Deleting the data is a separate, manual step. An election becomes eligible one
week after it turned invisible, which leaves time to back up anything worth
keeping.

`delete_expired_elections` reports what it would remove and changes nothing:

```bash
docker compose run --rm backend-scripts python manage.py delete_expired_elections
```

Add `--confirm` to actually delete. This permanently removes the election
config, its elections, regions, parties, candidates, vote counts and documents,
including the stored files in object storage. There is no undo — re-importing
from the source EML files is the only way back.

```bash
docker compose run --rm backend-scripts python manage.py delete_expired_elections --confirm
```

## Running without Docker

_Section might be removed._

Running without Docker is not adviced, since this requires a lot more manual setup. In the case of setting up object-storage, we suggest setting it up yourself or using an existing object-storage provider.

### Backend

1. Install prerequisites:

- [Python](https://www.python.org/downloads/) 3.13+
- [uv](https://docs.astral.sh/uv/getting-started/installation/)
- [PostgreSQL](https://www.postgresql.org/download/)
- [Redis](https://redis.io/downloads/)

2. Build and download development tools, from `backend/`:

```bash
uv sync
```

3. Make sure all the required files are there for debugging:

- Make a `backend/.env` file with `DB_NAME`, `DB_USER`, `DB_PASSWORD` and `DB_HOST`. Use `127.0.0.1` as DB_HOST
  instead of `localhost` to avoid a failing IPv6 connection which takes ~20s from a Windows host.
- Have a `backend/.data` folder for debug data and fill it with EML files from an election.
- For the GitHub EML ingress, optionally set `GITHUB_TOKEN` and `GITHUB_INGRESS_REPO`.
  Use a Personal Access Token (classic) with `repo` scope as `GITHUB_TOKEN`.
  If these are set, and branches are configured in the election config,
  then the Celery task will automatically start importing data from GitHub every 10 min.

4. Add new packages with `uv add <package>`.

Run the server:

```bash
uv run manage.py runserver
```

Migrate after a model change:

```bash
uv run manage.py makemigrations backend
uv run manage.py migrate backend
```

### Frontend

1. Install prerequisites:

- [Node & npm](https://nodejs.org/en/download)

2. Install dependencies and start the development server, from `frontend/`:

```bash
npm install
npm run dev
```

The frontend uses React Router in framework mode with `ssr: true` (`react-router.config.ts`).
`src/routes.ts` lists the routes, `src/root.tsx` renders the document, the providers and the root
loader. Each page module exports a `loader`, which loads its data on the server (`serverLoader` in
`src/queryClient.ts`), and a `clientLoader` for navigating in the browser. The server renders in the
language of the `lang` cookie. `npm run build` writes `build/client/` and `build/server/`, and
`npm start` serves both with Node (`server.js`), as in production; it needs `SSR_API_ORIGIN`, the
backend to render from, e.g. `SSR_API_ORIGIN=http://localhost:8080 npm start` with the compose stack
running.

## Management commands

Run these from `backend/` with `uv run manage.py <command>`, or against the running stack with
`docker compose run --rm backend-scripts python manage.py <command>`.

| Command | Description |
| --- | --- |
| `wipe_db` | Wipes all election data, keeps the super user |
| `seed` | Seeds the `ElectionConfig` |
| `import_election` | Imports all EML files in the `.data` folder |
| `import_pvs` | Imports proces-verbaal PDFs from the `pv_import` storage |
| `reset_and_import` | Wipe, seed & import in one |
| `import_next_github_commits [election identifier]` | Runs the GitHub importer for the next batch of commits |
| `import_election_configs` | Imports new/changed election_config JSON files from object storage (`election_configs/*.json`) |
| `generate_election_config_template [--output PATH]` | Prints a descriptive election_config.json template; writes to a file instead of stdout if `--output` is given |
| `validate_election_config <path>` | Validates a filled-in election_config JSON file against the shape the importer expects |
| `ensure_bucket` | (Re)creates the object storage bucket |
| `delete_expired_elections [--confirm]` | Removes elections past their retention window |

## Object storage configuration

Files are stored in an S3-compatible bucket through Django's `default_storage`
(`django-storages`). All settings default to the local RustFS container from
`docker-compose.yml`, so no configuration is needed when you run the stack with
Docker. Outside Docker, set these in `backend/.env`:

| Variable | Default | Description |
| --- | --- | --- |
| `S3_BUCKET_NAME` | `uitslagenportaal` | Bucket name |
| `S3_ENDPOINT_URL` | `http://localhost:9000` | Endpoint the backend uploads through |
| `S3_PUBLIC_DOMAIN` | `localhost:9000/uitslagenportaal` | Host used in the URLs handed to the browser |
| `S3_URL_PROTOCOL` | `http:` | Protocol for those URLs (note the trailing colon) |
| `S3_ACCESS_KEY` | `uitslagenportaal` | Access key |
| `S3_SECRET_KEY` | `password` | Secret key |
| `S3_REGION` | `nl-ams` | Region (Scaleway Amsterdam; ignored by RustFS) |
| `S3_ADDRESSING_STYLE` | `path` | `path` for RustFS, `auto` for real S3 providers |
| `PV_IMPORT_SOURCE` | `s3` | Where `import_pvs` reads PDFs: `s3` or `folder` |
| `PV_IMPORT_BUCKET` | `pvs` | Bucket read when `PV_IMPORT_SOURCE` is `s3` |
| `PV_IMPORT_FOLDER` | `.data` | Folder under `backend/` read when `PV_IMPORT_SOURCE` is `folder` |

The bucket is never public: the URLs handed to the browser are presigned and
expire after an hour, the `django-storages` default. For Scaleway, configure:

```
S3_ENDPOINT_URL=https://s3.nl-ams.scw.cloud
S3_PUBLIC_DOMAIN=<bucket>.s3.nl-ams.scw.cloud
S3_URL_PROTOCOL=https:
S3_ADDRESSING_STYLE=auto
```

Scaleway's S3 API is standards-compliant, so any generic S3 GUI client works (unlike RustFS, see above) — for example [Cyberduck](https://cyberduck.io/)
(macOS/Windows, free) or [S3 Browser](https://s3browser.com/) (Windows). Connect using
the "Amazon S3" protocol with server `s3.nl-ams.scw.cloud`, virtual-hosted-style
addressing, and the access/secret key from the Kubernetes secret or the
Scaleway console.

## Internationalisation

The interface is available in Dutch and English, using [Lingui](https://lingui.dev). Dutch is
the **source locale**: messages are written in Dutch directly in the components, and the `nl`
catalogue is generated from that source rather than translated by hand.

```bash
npm run i18n:extract         # pull new/changed messages into the catalogues
npm run i18n:extract-clean   # pull new/changed messages into the catalogues and remove unused ones
npm run i18n:check           # fails when catalogues are out of step with the source (runs in CI)
```

Catalogues live in `frontend/src/locales/{locale}/messages.po` and are compiled on import by
`@lingui/vite-plugin`, so there is no separate compile step and nothing compiled to commit.
Each locale becomes its own lazily loaded chunk; a visitor downloads only their own language.

Marking text for translation:

| Case                                                         | Use                                                                                                     |
|--------------------------------------------------------------|---------------------------------------------------------------------------------------------------------|
| Text in JSX                                                  | `<Trans>` / `<Plural>` from `@lingui/react/macro`                                                       |
| A string inside a component (`aria-label`, `title`, a prop)  | `` t`…` `` from `useLingui()` (`@lingui/react/macro`)                                                    |
| A constant outside a component (lookup maps, config objects) | `msg` from `@lingui/core/macro`, resolved in the component with `t(descriptor)` from `useLingui()`      |
| A plain function outside React (`utils/`)                    | take an `i18n: I18n` parameter and return `i18n._(msg…)`; the component passes `i18n` from `useLingui()` |
| A count-dependent message                                    | `<Plural>`, or `plural` nested in `msg`: `msg({ message: plural(n, {…}) })` — never a ternary            |

There is **no global i18n instance**. Each locale has its own instance (`getI18n(locale)` in
`frontend/src/i18n`), and `LocaleProvider` provides the one the root loader loaded. Anything that
reaches for the global instance renders in the wrong language or, on a server, in another visitor's.
So:

- From `@lingui/core/macro`, import only `msg`. Its `t`, `plural` and `select` called on their own
  translate through the global instance.
- Never import `i18n` from `@lingui/core`; get it from `useLingui()`, or pass it in, as
  `utils/format.ts` and `utils/date.ts` do.
- In tests, `activateLocale(locale)` from `tests/testUtils.tsx` loads a catalogue and returns that
  locale's instance; `renderWithProviders` takes a `locale` option.

Translation rules:

- For common election-related English translations, see https://github.com/kiesraad/abacus-documentatie/blob/main/referentie/woordenlijst-NL-EN.md.
- Translate 'De Kiesraad' with 'De Kiesraad', as it's the organizational name, not a noun.
- Leave non-UI strings alone: `reason_code` values are keys matched against the API, and route
  paths, slugs, class names and `console.*` arguments are not user-facing copy.

Numbers and dates go through `useFormatters()` in `frontend/src/utils/format.ts`, which follows the
active locale. Dates keep the `Europe/Amsterdam` zone whatever the interface language, because
election times are always Dutch local time.

The language switcher lives in the footer; the choice is stored in the `lang` cookie
(`LOCALE_COOKIE`), so a server render can read it too (`localeFromCookieHeader`), and is
deliberately not part of the URL. Loading a catalogue is the root route's `clientLoader` in
`root.tsx` (through `localeLoader`), which returns the locale `LocaleProvider` renders in; the
switcher only saves the choice and revalidates. That way a language change is router work like any
other, and the navigation progress bar covers the download.

> **When changing the build config:** the Lingui macros need a Babel pass, added in
> `vite.config.ts` via `@rolldown/plugin-babel`. `@vitejs/plugin-react` v6 removed the `babel`
> option that most Lingui guides use — wiring it that way fails silently: the build succeeds and
> the app ships untranslated. After touching the plugin setup, verify against a production build
> (`npm run build && npm start`, which serves it on port 3000; see above for `SSR_API_ORIGIN`), not the dev server.

## Playwright tests

Make sure to have the playwright Docker Compose running before running tests.
You can bring it down afterwards, and keep it running while working on tests:

```bash
docker compose -f docker-compose.yml -f docker-compose.playwright.yml up -d --build
docker compose -f docker-compose.yml -f docker-compose.playwright.yml down -v
```

Install Chromium once, then run the suite from `backend/`:

```bash
cd backend
uv run playwright install chromium
uv run pytest playwright_tests -m playwright
```

The `-m playwright` marker is required: a bare `uv run pytest` deliberately deselects
the browser tests, so `backend-ci` never tries to run them without a stack or a
browser.

Axe scans are a third suite (`-m axe`). CI runs them as their own step after
Playwright, against the same stack:

```bash
uv run pytest playwright_tests -m axe
```

Run a single module, or filter by test name:

```bash
uv run pytest playwright_tests/test_ws_election.py -m playwright
uv run pytest playwright_tests -m playwright -k "aa_en_hunze"
```

Watch the browser, or slow it down:

```bash
uv run pytest playwright_tests -m playwright --headed
uv run pytest playwright_tests -m playwright --headed --slowmo 500
```
