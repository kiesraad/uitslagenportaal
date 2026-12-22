import { fireEvent, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { renderApp } from "./testUtils.tsx";

const ELECTIONS = "/internal/pv-overview/";

test("links to each election and moves the focus to the title of the opened page", async () => {
   renderApp("/", {
      [ELECTIONS]: [
         { slug: "gr2026", label: "Gemeenteraad 2026", date: "2026-03-18T00:00:00Z", pvs: { total: 2, found: 1 } },
      ],
      "/internal/pv-overview/gr2026/": { slug: "gr2026", label: "Gemeenteraad 2026", csb: [], hsb: [], gsb: [] },
   });

   fireEvent.click(await screen.findByRole("link", { name: "Gemeenteraad 2026" }));

   expect(await screen.findByRole("heading", { level: 1, name: "Gemeenteraad 2026" })).toHaveFocus();
});

test("the logo leads to the homepage", async () => {
   renderApp("/onbekend", {});

   expect(await screen.findByRole("link", { name: "Kiesraad, naar home" })).toHaveAttribute("href", "/");
});

test.each([
   { total: 10632, found: 17, text: "< 1% 17 van 10.632 PV's gevonden" },
   { total: 1000, found: 999, text: "99% 999 van 1.000 PV's gevonden" },
   { total: 8, found: 8, text: "100% 8 van 8 PV's gevonden" },
   { total: 8, found: 0, text: "0% 0 van 8 PV's gevonden" },
   { total: 0, found: 0, text: "Nog geen stembureaus geïmporteerd" },
])("shows the progress of an election with $found of $total PVs", async ({ text, ...pvs }) => {
   renderApp("/", { [ELECTIONS]: [{ slug: "gr2026", label: "GR 2026", date: "2026-03-18T00:00:00Z", pvs }] });

   expect(await screen.findByRole("listitem")).toHaveTextContent(text);
});

test("says so when no election is visible", async () => {
   renderApp("/", { [ELECTIONS]: [] });

   expect(await screen.findByText("Er zijn geen verkiezingen.")).toBeVisible();
});

test("reports a failing backend", async () => {
   renderApp("/", {});

   expect(await screen.findByRole("alert")).toBeVisible();
});
