import { fireEvent, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { municipalityRow, regionRow, renderApp } from "./testUtils.tsx";

const STATUS = {
   slug: "ps2027",
   label: "Provinciale Staten 2027",
   csb: [regionRow({ id: 1, name: "Gelderland", has_pv: true, models: ["P22-1"] })],
   hsb: [regionRow({ id: 2, name: "Arnhem" }), regionRow({ id: 3, name: "Nijmegen" })],
   gsb: [
      municipalityRow({
         id: 10,
         name: "Ede",
         hsb_name: "Arnhem",
         has_pv: true,
         models: ["NA14-2", "NA31-2"],
         polling_stations: { total: 1200, missing: 3 },
         scrape: {
            website: "https://www.ede.nl",
            disabled: false,
            status: "blocked",
            finished_at: "2027-03-20T09:30:00Z",
         },
      }),
      municipalityRow({
         id: 11,
         name: "Súdwest-Fryslân",
         hsb_name: "Nijmegen",
         polling_stations: { total: 50, missing: 40 },
      }),
      municipalityRow({ id: 12, name: "Wijchen", hsb_name: "Nijmegen", polling_stations: { total: 5, missing: 0 } }),
   ],
};

function renderElection(search = "", status: unknown = STATUS) {
   return renderApp(`/ps2027${search}`, { "/internal/pv-overview/ps2027/": status });
}

function rowNames() {
   return screen.getAllByRole("rowheader").map((header) => header.textContent);
}

test("shows per level how many PVs are missing", async () => {
   renderElection();

   const levels = await screen.findByRole("navigation", { name: "Niveau" });
   expect(within(levels).getByRole("link", { name: /Centrale stembureaus.*0 van 1 zonder PV/ })).toBeVisible();
   expect(within(levels).getByRole("link", { name: /Hoofdstembureaus.*2 van 2 zonder PV/ })).toBeVisible();
   expect(within(levels).getByRole("link", { name: /Gemeentelijke stembureaus.*2 van 3 zonder PV/ })).toBeVisible();
   expect(within(levels).getByRole("link", { name: /\(SB\).*43 van 1\.255 zonder PV/ })).toBeVisible();
});

test("has no link back to the elections besides the logo", async () => {
   renderElection();

   await screen.findByRole("navigation", { name: "Niveau" });
   expect(screen.queryByRole("link", { name: "Verkiezingen" })).not.toBeInTheDocument();
   expect(screen.getByRole("link", { name: "Kiesraad, naar home" })).toBeVisible();
});

test("leaves out the HSB level when the election has none", async () => {
   renderElection("", { ...STATUS, hsb: [] });

   await screen.findByRole("navigation", { name: "Niveau" });
   expect(screen.queryByRole("link", { name: /Hoofdstembureaus/ })).not.toBeInTheDocument();
});

test("shows the PV, models, stembureaus and last scrape of a gemeente", async () => {
   renderElection();

   const row = await screen.findByRole("row", { name: /^Ede/ });
   expect(within(row).getByRole("link", { name: "Ede" })).toHaveAttribute("href", "/ps2027/gsb/10");
   expect(row).toHaveTextContent("Gevonden");
   expect(row).toHaveTextContent("Na 14-2 (corrigendum), Na 31-2");
   expect(row).toHaveTextContent("3 van 1.200");
   expect(row).toHaveTextContent("Geblokkeerd door website");
   expect(screen.getByRole("row", { name: /^Wijchen/ })).toHaveTextContent("Niet gevonden");
});

test("the stembureau level puts the gemeenten missing most first", async () => {
   renderElection("?niveau=sb");

   await screen.findByRole("table", { name: "Stembureaus per gemeente" });
   expect(rowNames()).toEqual(["Súdwest-Fryslân", "Ede", "Wijchen"]);

   fireEvent.click(screen.getByRole("checkbox", { name: "Alleen ontbrekende" }));
   expect(rowNames()).toEqual(["Súdwest-Fryslân", "Ede"]);
});

test("filters on missing PVs and on name without accents, and keeps the filters in the URL", async () => {
   const router = renderElection();

   fireEvent.click(await screen.findByRole("checkbox", { name: "Alleen ontbrekende" }));
   expect(rowNames()).toEqual(["Súdwest-Fryslân", "Wijchen"]);

   fireEvent.change(screen.getByRole("searchbox", { name: "Zoek een gemeente" }), { target: { value: "fryslan" } });
   expect(rowNames()).toEqual(["Súdwest-Fryslân"]);
   expect(screen.getByText("1 van 3 getoond")).toBeVisible();
   expect(router.state.location.search).toBe("?ontbrekend=1&zoek=fryslan");
});

test("says so when the election is unknown", async () => {
   renderApp("/onbekend", {});

   expect(await screen.findByRole("alert")).toHaveTextContent("Niet gevonden");
});
