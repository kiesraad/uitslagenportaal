export type Level = "csb" | "hsb" | "gsb" | "sb";

export type Election = {
   slug: string;
   label: string;
   date: string;
   /** The PVs of all levels together. */
   pvs: { total: number; found: number };
};

export type Scrape = {
   website: string;
   disabled: boolean;
   /** Null when the website was never scraped. */
   status: "queued" | "running" | "ok" | "no-pvs-found" | "gone" | "blocked" | "error" | null;
   finished_at: string | null;
};

export type PvStatus = {
   has_pv: boolean;
   /** Form codes, e.g. NA31-2-B1; includes corrigenda, which do not make `has_pv` true. */
   models: string[];
};

export type RegionRow = PvStatus & {
   id: number;
   name: string;
   csb_name: string | null;
   scrape: Scrape | null;
};

export type MunicipalityRow = RegionRow & {
   hsb_name: string | null;
   polling_stations: { total: number; missing: number };
};

export type ElectionStatus = {
   slug: string;
   label: string;
   csb: RegionRow[];
   hsb: RegionRow[];
   gsb: MunicipalityRow[];
};

export type PollingStationRow = PvStatus & {
   id: number;
   number: number | null;
   name: string;
   postal_code: string | null;
};

export type MunicipalityStatus = {
   name: string;
   csb_name: string | null;
   election_label: string;
   scrape: Scrape | null;
   polling_stations: PollingStationRow[];
};

export class ApiError extends Error {
   readonly status: number;

   constructor(status: number) {
      super(`Request failed with status ${status}`);
      this.status = status;
   }
}

async function get<T>(path: string): Promise<T> {
   const response = await fetch(path);
   if (!response.ok) throw new ApiError(response.status);
   return response.json() as Promise<T>;
}

export function getElections() {
   return get<Election[]>("/internal/pv-overview/");
}

export function getElectionStatus(slug: string) {
   return get<ElectionStatus>(`/internal/pv-overview/${encodeURIComponent(slug)}/`);
}

export function getMunicipalityStatus(slug: string, municipalityId: string) {
   return get<MunicipalityStatus>(
      `/internal/pv-overview/${encodeURIComponent(slug)}/polling-stations/${encodeURIComponent(municipalityId)}/`,
   );
}
