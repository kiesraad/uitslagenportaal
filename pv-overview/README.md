# pv-overview

Internal dashboard that shows which CSBs, HSBs, GSBs and SBs have no proces-verbaal (PV) in the Uitslagenportaal yet.
It reads the PVs that were scraped and imported, through the backend. It stands apart from the public frontend and is
meant to be removed once it is no longer needed.

## Running

```bash
docker compose --profile pv-overview up -d --build
```

Open <http://localhost:8090>. The local login is `pv-overview` / `password`; set `PV_OVERVIEW_USERNAME` and
`PV_OVERVIEW_PASSWORD` to change it. The container does not start without both.

Every election in the database is listed, also when the portal no longer shows it.

## When a PV counts as found

| Level | At least one of                   | Shown, but not enough      |
| ----- | --------------------------------- | -------------------------- |
| CSB   | P 22-1, P 22-2                    |                            |
| HSB   | O 7                               | P 1f-1                     |
| GSB   | Na 31-1, Na 31-2                  | Na 14-2                    |
| SB    | N 10-1, N 10-2, Na 31-2 Bijlage 1 | Na 14-1, Na 14-2 Bijlage 1 |

The rules are in `backend/pv_overview/pv_status.py`. The progress bar of an election on the homepage counts all levels
together, so the stembureaus weigh most.

"Niet gevonden" does not prove that a PV was not published. The scraper is best-effort, and a PV that could not be
classified or imported is missing here too. The last scrape result next to a region tells whether its website could be
read at all.

## Development

With the container running, which passes the data on from the backend:

```bash
npm install
npm run dev      # http://localhost:5174, with hot reload
npm run lint
npm run test
npm run build
```

CI does not run these for this folder; the tests of the backend part do run in CI.

The backend part is the Django app `backend/pv_overview/`, without models. Its URLs are under `/internal/` rather than
`/api/`, so the public proxy does not pass them on and the data is only available behind this login.

## Removing it

1. Delete `pv-overview/` and `backend/pv_overview/`.
2. Delete the `pv-overview` service from `docker-compose.yml`.
3. Delete the `pv_overview` line from `backend/mainsite/settings.py` and from `backend/mainsite/urls.py`.

There are no migrations or tables to clean up.
