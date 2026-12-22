import type { Level, Scrape } from "./api.ts";

export const LEVEL_LABELS: Record<Level, { short: string; plural: string }> = {
   csb: { short: "CSB", plural: "Centrale stembureaus" },
   hsb: { short: "HSB", plural: "Hoofdstembureaus" },
   gsb: { short: "GSB", plural: "Gemeentelijke stembureaus" },
   sb: { short: "SB", plural: "Stembureaus" },
};

const MODEL_LABELS: Record<string, string> = {
   "N10-1": "N 10-1",
   "N10-2": "N 10-2",
   "NA31-1": "Na 31-1",
   "NA31-2": "Na 31-2",
   "NA31-2-B1": "Na 31-2 Bijlage 1",
   O7: "O 7",
   "P22-1": "P 22-1",
   "P22-2": "P 22-2",
   "NA14-1": "Na 14-1 (corrigendum)",
   "NA14-2": "Na 14-2 (corrigendum)",
   "NA14-2-B1": "Na 14-2 Bijlage 1 (corrigendum)",
   "P1F-1": "P 1f-1 (corrigendum)",
};

export function modelLabel(code: string): string {
   return MODEL_LABELS[code] ?? code;
}

const SCRAPE_STATUS_LABELS: Record<NonNullable<Scrape["status"]>, string> = {
   queued: "In de wachtrij",
   running: "Bezig",
   ok: "Gelukt",
   "no-pvs-found": "Geen PV's gevonden",
   gone: "Website niet gevonden",
   blocked: "Geblokkeerd door website",
   error: "Mislukt",
};

export function scrapeLabel(scrape: Scrape): string {
   if (scrape.disabled) return "Uitgeschakeld";
   return scrape.status ? SCRAPE_STATUS_LABELS[scrape.status] : "Nog niet gescrapet";
}

const numberFormat = new Intl.NumberFormat("nl-NL");
const dateFormat = new Intl.DateTimeFormat("nl-NL", { dateStyle: "long", timeZone: "Europe/Amsterdam" });
const dateTimeFormat = new Intl.DateTimeFormat("nl-NL", {
   dateStyle: "short",
   timeStyle: "short",
   timeZone: "Europe/Amsterdam",
});

export const formatNumber = (value: number) => numberFormat.format(value);
/** Rounded down, so that 100% means complete; a first PV shows as "< 1%" rather than 0%. */
export function formatShare(part: number, total: number): string {
   const percentage = Math.floor((part / total) * 100);
   return part > 0 && percentage === 0 ? "< 1%" : `${percentage}%`;
}

export const formatDate = (value: string) => dateFormat.format(new Date(value));
export const formatDateTime = (value: string) => dateTimeFormat.format(new Date(value));
