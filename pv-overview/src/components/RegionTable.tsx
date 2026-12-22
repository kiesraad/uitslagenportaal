import { Link } from "react-router";
import type { MunicipalityRow, RegionRow } from "../api.ts";
import { formatNumber } from "../labels.ts";
import { PvStatusCells } from "./PvStatusLabel.tsx";
import { ScrapeInfo } from "./ScrapeInfo.tsx";
import { Table } from "./Table.tsx";

/** The CSBs or HSBs of an election. A kieskring has no website of its own, so HSBs come without scrape result. */
export function RegionTable({ caption, rows, level }: { caption: string; rows: RegionRow[]; level: "csb" | "hsb" }) {
   const showScrape = level === "csb";
   return (
      <Table caption={caption} columns={["Naam", "PV", "Modellen", ...(showScrape ? ["Laatste scrape"] : [])]}>
         {rows.map((row) => (
            <tr key={row.id}>
               <th scope="row">{row.name}</th>
               <PvStatusCells status={row} />
               {showScrape && (
                  <td>
                     <ScrapeInfo scrape={row.scrape} name={row.name} />
                  </td>
               )}
            </tr>
         ))}
      </Table>
   );
}

type MunicipalityTableProps = {
   caption: string;
   rows: MunicipalityRow[];
   electionSlug: string;
   /** Whether to show the PV of the GSB itself, next to those of its stembureaus. */
   showOwnPv: boolean;
};

/** The gemeenten of an election, each linking to its stembureaus. */
export function MunicipalityTable({ caption, rows, electionSlug, showOwnPv }: MunicipalityTableProps) {
   // Only an election with several CSBs or HSBs needs them to tell the gemeenten apart.
   const parentName = (row: MunicipalityRow) => row.hsb_name ?? row.csb_name;
   const showParent = rows.some((row) => parentName(row) !== null);
   return (
      <Table
         caption={caption}
         columns={[
            "Gemeente",
            ...(showParent ? ["Valt onder"] : []),
            ...(showOwnPv ? ["PV", "Modellen"] : []),
            "Stembureaus zonder PV",
            "Laatste scrape",
         ]}
      >
         {rows.map((row) => (
            <tr key={row.id}>
               <th scope="row">
                  <Link to={`/${electionSlug}/gsb/${row.id}`}>{row.name}</Link>
               </th>
               {showParent && <td>{parentName(row)}</td>}
               {showOwnPv && <PvStatusCells status={row} />}
               <td className="tabular-nums">
                  {formatNumber(row.polling_stations.missing)} van {formatNumber(row.polling_stations.total)}
               </td>
               <td>
                  <ScrapeInfo scrape={row.scrape} name={row.name} />
               </td>
            </tr>
         ))}
      </Table>
   );
}
