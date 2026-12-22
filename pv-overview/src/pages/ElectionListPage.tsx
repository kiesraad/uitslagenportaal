import { Link } from "react-router";
import type { Election } from "../api.ts";
import { FoundMeter } from "../components/FoundMeter.tsx";
import { Page } from "../components/Page.tsx";
import { QueryState } from "../components/QueryState.tsx";
import { formatDate, formatNumber, formatShare } from "../labels.ts";
import { useElections } from "../queries.ts";

export function ElectionListPage() {
   const { data: elections, error } = useElections();

   return (
      <Page title="Ontbrekende processen-verbaal">
         <p>Kies een verkiezing om te zien van welke stembureaus nog geen proces-verbaal (PV) gevonden is.</p>
         {!elections && <QueryState error={error} />}
         {elections?.length === 0 && <p>Er zijn geen verkiezingen.</p>}
         {elections && elections.length > 0 && (
            <ul className="max-w-4xl divide-y divide-blue-200 border-y border-blue-200">
               {elections.map((election) => (
                  <li key={election.slug} className="grid items-center gap-x-8 gap-y-2 py-4 sm:grid-cols-2">
                     <div>
                        <Link to={`/${election.slug}`} className="font-semibold">
                           {election.label}
                        </Link>
                        <p className="text-gray-600">{formatDate(election.date)}</p>
                     </div>
                     <PvProgress pvs={election.pvs} />
                  </li>
               ))}
            </ul>
         )}
      </Page>
   );
}

/** How many of an election's PVs are found, over all levels together. */
function PvProgress({ pvs: { total, found } }: Pick<Election, "pvs">) {
   if (total === 0) return <p className="text-gray-600">Nog geen stembureaus geïmporteerd</p>;
   return (
      <div>
         <p className="flex flex-wrap justify-between gap-x-4 tabular-nums">
            <strong>{formatShare(found, total)}</strong>{" "}
            <span className="text-gray-600">
               {formatNumber(found)} van {formatNumber(total)} PV's gevonden
            </span>
         </p>
         <FoundMeter found={found} total={total} className="mt-1" />
      </div>
   );
}
