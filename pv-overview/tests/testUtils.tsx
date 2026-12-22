import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";
import { routes } from "../src/App.tsx";
import type { MunicipalityRow, PollingStationRow, RegionRow } from "../src/api.ts";

/** Renders the app at a path, with the backend's responses by URL; any other URL gives a 404. */
export function renderApp(path: string, responses: Record<string, unknown>) {
   vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
         url in responses ? Response.json(responses[url]) : new Response(null, { status: 404 }),
      ),
   );
   const router = createMemoryRouter(routes, { initialEntries: [path] });
   const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
   render(
      <QueryClientProvider client={queryClient}>
         <RouterProvider router={router} />
      </QueryClientProvider>,
   );
   return router;
}

export function regionRow(row: Partial<RegionRow> & { id: number; name: string }): RegionRow {
   return { csb_name: null, has_pv: false, models: [], scrape: null, ...row };
}

export function municipalityRow(row: Partial<MunicipalityRow> & { id: number; name: string }): MunicipalityRow {
   return { ...regionRow(row), hsb_name: null, polling_stations: { total: 0, missing: 0 }, ...row };
}

export function stationRow(row: Partial<PollingStationRow> & { id: number; name: string }): PollingStationRow {
   return { number: row.id, postal_code: null, has_pv: false, models: [], ...row };
}
