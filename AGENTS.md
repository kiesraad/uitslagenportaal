# AGENTS.md

Instructions for AI agents working in this repository.

## What this is

Uitslagenportaal: a portal that publishes Dutch election results. The backend imports
EML files (the official XML count files) into Postgres and exposes them through a REST
API; the React frontend renders them.

Docs and comments are a mix of Dutch and English. Domain terms stay Dutch
(`kieskring`, `stembureau`, `gemeente`, CSB/HSB/GSB); code identifiers are English.

The Kiesraad models (processen-verbaal such as N 10-1, Na 31-2, O 7, and their bijlagen) are listed at
<https://www.rijksoverheid.nl/themas/overheid-en-democratie/verkiezingen/verkiezingentoolkit/modellen>.
Each model links to its Kiesraad publication page, which describes the model and what each bijlage contains.
[pv-models.md](docs/pv-models.md) summarises the models and which of them the PV classifier supports.

Write English in British English with Oxford spelling, in prose, comments, docstrings
and identifiers alike.

**Read [docs/ai-policy.md](docs/ai-policy.md) before generating code.** The project bans
"vibe-coding": a developer must fully understand every committed line. Prefer small,
reviewable, explainable changes over large generated blocks, and stay inside existing
patterns.

## Version control

Never run `git commit`, `git push`, or anything else that rewrites history or publishes
work — not even when a change looks finished. Leave everything in the working tree and say
what changed; the developer reviews it and commits it themselves, because they carry
responsibility for every line that lands. Ask first if you think a commit is needed.

## Claude Code: auto mode

If the auto mode classifier cannot be reached, don't skip the commands it blocks and carry on
without them. Stop and ask the developer to switch to accept-edits mode (Shift+Tab), then
continue there.

## Comments

Comments are short and functional: aim for a single line, and keep docstrings to a summary
line plus at most one short paragraph. State the conclusion, not the argument behind it. A
comment earns its place only by adding what the code cannot say itself — an EML quirk, a
domain rule, a non-obvious trade-off, a reason for doing it the awkward way.

- Keep a note next to the code it explains, not in a related file that merely mentions it.
- When changing code, reassess its existing comments as a whole and rewrite them to fit,
  rather than appending to them. Comments that only ever grow stop being read.
- Write from the perspective of the application as a whole. Do not narrate the session that
  produced it: no "changed to…", "used to be…", "as requested", or references to a review
  remark or an earlier implementation. If a comment would read as stale a month from now,
  leave it out.
- Document a Python constant or class attribute with a docstring on the line after it, not a
  `#` comment, so IDEs show it.

## Naming

A name says what a thing is or does without its module or call site to explain it.

- **Functions and methods** are a verb phrase for what they do (`normalise_crop`,
  `render_attention_grid`), or a noun phrase for the value they return (`frame_counts`,
  `text_log_probability`), not a bare generic word (`pad`, `grid`, `predict`).
  Conventional names stay: `main`, `get_args`, `forward`, `read`, `save`/`load`.
- **Classes** are a noun phrase specific enough out of context (`ResidualBlock`,
  `WidthSortedBatchSampler`, not `Block`).
- **Constants** are `UPPER_SNAKE_CASE`, naming the quantity and not only its context
  (`CROP_HEIGHT`, not `HEIGHT`; `ROW_BELOW_HEIGHT_RANGE`, not `BELOW`):
  - `MIN_`/`MAX_` for a limit, with the unit in the name when it is not obvious
    (`MAX_ROTATION_DEGREES`);
  - `_CHANCE` for a probability that something happens, `_SHARE` for a fraction of a whole,
    `_BAND` for a `(start, end)` share of a crop or page (`BODY_BAND`), and `_RANGE` for a
    `(low, high)` that a value is drawn from;
  - a collection in the plural (`OCR_MODELS`, `HEIGHT_POOLINGS`).

## Progress

Scripts, DVC stages, management commands and Celery tasks that can run for more than a minute report their progress
as they go: a line every so many items, flushed or logged, with the count done and the total (`3000 of 21500 pages`).
A long run that stays silent until it ends cannot be told apart from one that hangs.

## Layout

```
backend/    Django 6 + DRF, Python 3.13+, managed with uv
frontend/   React 19 + TypeScript + Vite + Tailwind 4
.docker/    nginx reverse proxy config, postgres init
docker-compose.yml  full stack: db, redis, backend, celery, frontend, proxy, object storage; ml (DVC) on its own profile
ml/         DVC pipeline and scripts for the PV OCR models; deps are the backend's `ml` group
```

### Backend apps (`backend/`)

| App          | Contents                                                                                                       |
|--------------|----------------------------------------------------------------------------------------------------------------|
| `mainsite`   | Django project: settings, root urls, `BaseModel`, `EmlType` enum, management commands                          |
| `election`   | `ElectionConfig`, `Election`, `Contest`, `VoteCount`, `VoterTurnoutCount`, `TimelineDate`, `ElectionDocument`       |
| `region`     | `Region` — self-referencing tree (CSB → HSB/kieskring → gemeente → stembureau)                                 |
| `party`      | `Party`, `Candidate`                                                                                           |
| `file_import` | EML parsing/import, the GitHub ingress importer, `ImportedCommit`, and the Celery tasks         |

Each app follows Django convention: `models.py`, `serializers.py`, `views.py`, `urls.py`,
`tests/`. API routes are mounted under `/api/` in `mainsite/urls.py`.

EML import lives in `file_import/utils/`: `election_importer.py` orchestrates (parallel,
via `ProcessPoolExecutor`), and per-type importers subclass `EMLBaseImporter`
(110a definition, 230b candidate lists, 510b/510d counts). Uploaded and generated files
go to S3-compatible storage through Django's `default_storage`.

### Background jobs

Celery (app in `mainsite/celery.py`, tasks in `<app>/tasks.py`) runs with Redis backend.
Celery Beat is used for periodic tasks, and tasks are scheduled in `tasks.py`. The `celery` compose service
runs worker and beat together (`celery -A mainsite worker --beat`) under `watchfiles`
for autoreload. Put new tasks in `<app>/tasks.py` — the app autodiscovers them.

### Frontend (`frontend/src`)

`api/` (fetch client, endpoints, generated-by-hand types) · `hooks/queries.ts`
(TanStack Query) · `pages/` (routed screens) · `components/` (shared + per-page folders) ·
`utils/`. Import with the `@/` alias for `src/`. Styling is Tailwind utility classes.

React Router runs in framework mode with `ssr: false`: `routes.ts` lists the routes, `root.tsx`
holds the document, the providers and the root loader, and each page module exports a
`clientLoader`. The build is static files in `frontend/build/client/`.

## Tooling

Everything runs in Docker Compose; `backend-scripts` is the one-off command service.

```bash
docker compose up -d --build                                   # full stack, http://localhost:8080
docker compose run --rm backend-scripts python manage.py migrate
docker compose run --rm backend-scripts python manage.py reset_and_import   # wipe + seed + import backend/.data/*.xml
docker compose run --rm backend-scripts ruff format
docker compose run --rm frontend npm run lint
```

Outside Docker: backend uses **uv** (`uv sync`, `uv add <pkg>`, `uv run <cmd>`) and needs a
`backend/.env` with `DB_*`; frontend uses **npm** (`npm install`, `npm run dev`).

Lint/format is **ruff** (line length 120, rules `E,F,I`, migrations excluded) for the
backend and **biome** (`npm run lint`, `npm run format`) for the frontend. Run them before
finishing a change.

See [development.md](docs/development.md) for management commands, object-storage variables, and
the election visibility/deletion rules.

## Translations

See the Internationalisation section in [development.md](docs/development.md) for the setup,
marking text for translations and translation rules.

There is no global i18n instance: one instance exists per locale, provided by `LocaleProvider`.
Translate through `useLingui()` (`@lingui/react/macro`) or an `i18n` passed in as a parameter.
From `@lingui/core/macro` import only `msg`; its `t`, `plural` and `select` used on their own, and
`i18n` imported from `@lingui/core`, read the global instance and render in the wrong language.

When working on translations, use the Lingui agent skills (`lingui:lingui-best-practices`,
`lingui:find-unwrapped-strings`). Lingui also publishes context files and an MCP server:
<https://lingui.dev/ai-tools>.

Process in short:

```bash
cd frontend
npm run i18n:extract-clean    # or: docker compose run --rm frontend npm run i18n:extract-clean
```

Extraction adds new entries to both catalogues, drops ones no longer used, and reports how
many English messages are still missing. Fill each empty `msgstr` in the `en` catalogue and
re-run extraction until it reports `Missing 0`.

## Accessibility

The bar is WCAG 2.1 AA. Axe checks it in CI (`backend/playwright_tests/test_axe.py`, rules in
`axe.py`); give a new kind of page a scan there. Axe cannot see behaviour, so also check a change
with NVDA (Dutch voice, automatic language switching on): Tab, `H` for headings, `K` for links,
`Ctrl+Alt+arrows` in tables.

- **Structure.** Each page has one `h1` inside `LayoutMain`'s `<main>`; `RouteFocus` moves focus
  there after navigation. Headings never skip a level: pick the right level and keep the look with
  the `.h2`–`.h4` classes. The heading styles in `index.css` sit in Tailwind's base and components
  layers, so a utility overrides them (`font-sans`).
- **Titles.** Pass a unique `title` to `LayoutMain` (or `HtmlHead`) naming the region and party.
- **Semantics before ARIA.** Lists are `ul`/`ol`; a data table gets a `<caption>` and
  `th scope="col"`/`scope="row"`. A list that reads well as one line per row stays a list
  (`VotesList`). Every `nav` gets a translated `aria-label`; the link to the current page gets
  `aria-current="page"`.
- **Hidden text.** Use `sr-only` for text only screen readers need. Grid items have no whitespace
  between them, so screen readers glue their texts together; separate a number from a name with
  `<span className="sr-only">&nbsp;</span>`.
- **Decoration.** FontAwesome icons are hidden already; hide decorative characters (`›`, `>`) with
  `aria-hidden="true"` and give decorative images `alt=""`. Don't repeat an image's alt text in
  an `aria-label` on its link.
- **Links and buttons.** A `target="_blank"` link says so: `ExternalLinkIcon` or `NewWindowHint`
  (`elements/ExternalLinkIcon.tsx`). `Button` with `disabled` renders a disabled `<button>`, also
  when it has an `href`; don't use `aria-disabled` on an anchor.
- **Dynamic content.** Loading text is `role="status"`, errors are `role="alert"`. A status
  region whose text updates is rendered from the start, or the update is not announced.
  `SearchAutocomplete` is the reference: a searchbox with a suggestion listbox and a status
  region announcing the result count.
- **Focus and zoom.** Never remove an outline without a `:focus-visible` replacement. A
  horizontally scrollable region is focusable and named (`PartyVoteMatrixTable`). Rows with text
  use `min-h-*`, not a fixed height. Spinners get `motion-reduce:animate-none`.
- **Tests.** Query by role and accessible name (`getByRole("link", { name: … })`), so a test
  fails when the name a screen reader hears changes.

## Testing

Backend: **pytest + pytest-django**, tests in `<app>/tests/test_*.py`.

```bash
docker compose run --rm backend-scripts pytest            # or: uv run pytest
docker compose run --rm backend-scripts pytest election/tests/test_views.py::test_name
```

- Mark anything touching the database with `@pytest.mark.django_db`.
- Build data with the `factory-boy` factories in `<app>/tests/factories.py` — extend those
  rather than hand-building model instances.
- The root `conftest.py` swaps in `InMemoryStorage` for every test, so tests never hit the
  real storage backend.
- Test Celery tasks by calling the task function directly and patching `.delay` on the
  ones it fans out to (see `file_import/tests/test_tasks.py`); no worker or broker runs.
- Unit tests do not read the XML fixture files in `mainsite/tests/fixtures/eml/`. Build
  the EML input in code with the real `pyeml_bindings` dataclasses, as the importer tests
  do — they are about what the importer writes, not about parsing XML. The fixtures are
  for integration tests that run a whole import (`mainsite/tests/test_election_importer.py`,
  `test_eml_type_api.py`); use them there, or when explicitly asked to.

Frontend: **vitest + Testing Library** (jsdom), tests in `frontend/tests/`, mirroring the
`src/` structure.

```bash
docker compose run --rm frontend npm run test    # or: npm run test
```

Stub `fetch` with `vi.stubGlobal`; wrap components in `QueryClientProvider` and
`MemoryRouter` as the existing tests do.

## PV test set (OCR)

[ml/data/README.md](ml/data/README.md) describes the OCR test set; [pv-ocr.md](docs/pv-ocr.md) how to generate
handwritten test PVs and set up DVC.

## CI

`.github/workflows/backend-ci.yml`: ruff check + format check, `pytest` against Postgres 16, and
`makemigrations --check --dry-run`.
`.github/workflows/frontend-ci.yml`: `biome ci`, vitest, `npm run i18n:check` and
`npm run build` (`react-router typegen`, `tsc -b` and `react-router build`).
`.github/workflows/playwright.yml`: the browser tests, against a throwaway stack.
`.github/workflows/helm-ci.yml`: `helm lint` plus `helm template` piped through
`kubeconform`, for the application chart against `values.yaml` and for the
`service-accounts` and `monitoring` charts, the combination that actually gets deployed, and for the optional
`mlops` chart.

All four run on PRs — the backend, frontend and Helm suites filtered by path, Playwright on
every PR — and the first two check that generated files are in step with the source, so
regenerate them as part of the change: `makemigrations` after a model change,
`npm run i18n:extract-clean` after a message change. A missing migration or a stale
catalogue fails CI. PRs target `dev`.

`.github/workflows/branch-ci-cd.yml` runs on pushes to `dev` and `main`. It calls all four
workflows above in full — path filters apply to a workflow's own triggers, not to a call —
and publishes the frontend and backend images to ghcr.io only once every one of them passes.
`publish-docker-image.yml` is the reusable workflow that builds and pushes one image, and
returns the digest it pushed. On `dev` only, a final `deploy` job then upgrades the Helm
release with those digests; see [docs/deployments.md](docs/deployments.md).

`.github/workflows/deploy-token-check.yml` is on a schedule rather than on PRs: on the first of each month it reads the
expiry out of each environment's `K8S_DEPLOY_TOKEN` and, under 90 days, opens and then monthly comments on a
`renew-deploy-token` issue.
