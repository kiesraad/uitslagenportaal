import { fireEvent, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { renderApp, stationRow } from "./testUtils.tsx";

test("lists the stembureaus of a gemeente and filters on missing PVs", async () => {
   renderApp("/gr2026/gsb/10", {
      "/internal/pv-overview/": [
         { slug: "gr2026", label: "Gemeenteraad 2026", date: "2026-03-18T00:00:00Z", pvs: { total: 4, found: 1 } },
      ],
      "/internal/pv-overview/gr2026/polling-stations/10/": {
         name: "Ede",
         csb_name: null,
         election_label: "Gemeenteraad 2026",
         scrape: null,
         polling_stations: [
            stationRow({ id: 1, name: "Stadhuis", has_pv: true, models: ["N10-2", "NA31-2-B1"] }),
            stationRow({ id: 2, name: "Sporthal", postal_code: "6711 AA" }),
         ],
      },
   });

   expect(await screen.findByRole("heading", { level: 1, name: "Stembureaus in Ede" })).toBeVisible();
   expect(screen.getByText("1 van 2 zonder PV.")).toBeVisible();
   expect(screen.getByRole("row", { name: /Stadhuis/ })).toHaveTextContent("N 10-2, Na 31-2 Bijlage 1");
   expect(await screen.findByRole("link", { name: "Gemeenteraad 2026" })).toHaveAttribute("href", "/gr2026");

   fireEvent.click(screen.getByRole("checkbox", { name: "Alleen ontbrekende" }));
   expect(screen.getAllByRole("rowheader").map((header) => header.textContent)).toEqual(["Sporthal"]);
});
