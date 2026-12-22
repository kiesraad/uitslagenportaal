import { useParams } from "react-router";
import type { MunicipalityStatus } from "../api.ts";
import { FilterBar } from "../components/FilterBar.tsx";
import { Page } from "../components/Page.tsx";
import { PvStatusCells } from "../components/PvStatusLabel.tsx";
import { QueryState } from "../components/QueryState.tsx";
import { ScrapeInfo } from "../components/ScrapeInfo.tsx";
import { Table } from "../components/Table.tsx";
import { matchesSearch, useTableFilters } from "../filters.ts";
import { formatNumber } from "../labels.ts";
import { useMunicipalityStatus } from "../queries.ts";

export function PollingStationsPage() {
   const { electionSlug = "", municipalityId = "" } = useParams();
   const { data: municipality, error } = useMunicipalityStatus(electionSlug, municipalityId);

   if (!municipality) {
      return (
         <Page key="loading" title="Stembureaus">
            <QueryState error={error} />
         </Page>
      );
   }
   return (
      <Page key="loaded" title={`Stembureaus in ${municipality.name}`}>
         <PollingStations municipality={municipality} />
      </Page>
   );
}

function PollingStations({ municipality }: { municipality: MunicipalityStatus }) {
   const filters = useTableFilters();
   const stations = municipality.polling_stations;
   const missing = stations.filter((station) => !station.has_pv).length;
   const shown = stations.filter(
      (station) =>
         (!filters.onlyMissing || !station.has_pv) &&
         matchesSearch(filters.search, station.number, station.name, station.postal_code),
   );

   return (
      <>
         <p>
            {municipality.election_label}
            {municipality.csb_name && `, ${municipality.csb_name}`}.{" "}
            <strong>
               {formatNumber(missing)} van {formatNumber(stations.length)} zonder PV.
            </strong>{" "}
            Laatste scrape: <ScrapeInfo scrape={municipality.scrape} name={municipality.name} />
         </p>
         <FilterBar
            filters={filters}
            searchLabel="Zoek op nummer, naam of postcode"
            shown={shown.length}
            total={stations.length}
         />
         <Table
            caption={`Stembureaus in ${municipality.name}`}
            columns={["Nummer", "Naam", "Postcode", "PV", "Modellen"]}
         >
            {shown.map((station) => (
               <tr key={station.id}>
                  <td className="tabular-nums">{station.number ?? "–"}</td>
                  <th scope="row">{station.name}</th>
                  <td className="whitespace-nowrap">{station.postal_code ?? "–"}</td>
                  <PvStatusCells status={station} />
               </tr>
            ))}
         </Table>
      </>
   );
}
