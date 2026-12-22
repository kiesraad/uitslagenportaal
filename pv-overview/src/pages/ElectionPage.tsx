import { useParams, useSearchParams } from "react-router";
import type { ElectionStatus, Level, RegionRow } from "../api.ts";
import { FilterBar } from "../components/FilterBar.tsx";
import { countLevels, LevelTiles } from "../components/LevelTiles.tsx";
import { Page } from "../components/Page.tsx";
import { QueryState } from "../components/QueryState.tsx";
import { MunicipalityTable, RegionTable } from "../components/RegionTable.tsx";
import { matchesSearch, useTableFilters } from "../filters.ts";
import { LEVEL_LABELS } from "../labels.ts";
import { useElectionStatus } from "../queries.ts";

export function ElectionPage() {
   const { electionSlug = "" } = useParams();
   const { data: status, error } = useElectionStatus(electionSlug);

   // Keyed, so the focus moves to the heading once the title is known.
   if (!status) {
      return (
         <Page key="loading" title="Verkiezing">
            <QueryState error={error} />
         </Page>
      );
   }
   return (
      <Page key="loaded" title={status.label}>
         <ElectionOverview status={status} />
      </Page>
   );
}

function ElectionOverview({ status }: { status: ElectionStatus }) {
   const [params] = useSearchParams();
   const filters = useTableFilters();
   const counts = countLevels(status);
   const level: Level = counts.find((count) => count.level === params.get("niveau"))?.level ?? "gsb";
   const caption = LEVEL_LABELS[level].plural;

   function filterRows<Row extends RegionRow & { hsb_name?: string | null }>(
      rows: Row[],
      isMissing: (row: Row) => boolean,
   ) {
      return rows.filter(
         (row) =>
            (!filters.onlyMissing || isMissing(row)) &&
            matchesSearch(filters.search, row.name, row.csb_name, row.hsb_name ?? null),
      );
   }

   function filterBar(shown: number, total: number) {
      const searchLabel = level === "gsb" || level === "sb" ? "Zoek een gemeente" : "Zoek op naam";
      return <FilterBar filters={filters} searchLabel={searchLabel} shown={shown} total={total} />;
   }

   let table: React.ReactNode;
   if (level === "csb" || level === "hsb") {
      const rows = filterRows(status[level], (row) => !row.has_pv);
      table = (
         <>
            {filterBar(rows.length, status[level].length)}
            <RegionTable caption={caption} rows={rows} level={level} />
         </>
      );
   } else {
      const isStationLevel = level === "sb";
      const rows = filterRows(status.gsb, (row) => (isStationLevel ? row.polling_stations.missing > 0 : !row.has_pv));
      if (isStationLevel) rows.sort((a, b) => b.polling_stations.missing - a.polling_stations.missing);
      table = (
         <>
            {filterBar(rows.length, status.gsb.length)}
            <MunicipalityTable
               caption={isStationLevel ? "Stembureaus per gemeente" : caption}
               rows={rows}
               electionSlug={status.slug}
               showOwnPv={!isStationLevel}
            />
         </>
      );
   }

   return (
      <>
         <LevelTiles counts={counts} selected={level} />
         <h2>{level === "sb" ? "Stembureaus per gemeente, meeste zonder PV eerst" : caption}</h2>
         {table}
      </>
   );
}
