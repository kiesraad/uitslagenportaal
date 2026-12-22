import { Link } from "react-router";
import type { ElectionStatus, Level } from "../api.ts";
import { formatNumber, LEVEL_LABELS } from "../labels.ts";
import { FoundMeter } from "./FoundMeter.tsx";

type Count = { level: Level; total: number; missing: number };

export function countLevels(status: ElectionStatus): Count[] {
   const regionCounts = (["csb", "hsb", "gsb"] as const).map((level) => ({
      level,
      total: status[level].length,
      missing: status[level].filter((row) => !row.has_pv).length,
   }));
   const stationCount = {
      level: "sb" as const,
      total: status.gsb.reduce((sum, row) => sum + row.polling_stations.total, 0),
      missing: status.gsb.reduce((sum, row) => sum + row.polling_stations.missing, 0),
   };
   // Not every election has hoofdstembureaus.
   return [...regionCounts, stationCount].filter(({ level, total }) => level !== "hsb" || total > 0);
}

/** Per level how many PVs are missing; each tile opens the table of its level. */
export function LevelTiles({ counts, selected }: { counts: Count[]; selected: Level }) {
   return (
      <nav aria-label="Niveau">
         <ul className="grid grid-cols-[repeat(auto-fit,minmax(14rem,1fr))] gap-4">
            {counts.map(({ level, total, missing }) => (
               <li key={level}>
                  <Link
                     to={{ search: `?niveau=${level}` }}
                     aria-current={level === selected ? "page" : undefined}
                     className="block h-full rounded-sm border-2 border-blue-100 bg-blue-50 p-4 text-gray-900 no-underline hover:border-blue-200 aria-[current=page]:border-blue-500 aria-[current=page]:bg-white"
                  >
                     <span className="block font-semibold">
                        {LEVEL_LABELS[level].plural} ({LEVEL_LABELS[level].short})
                     </span>{" "}
                     <span className="mt-1 block text-3xl font-bold">{formatNumber(missing)}</span>{" "}
                     <span className="block text-gray-600">van {formatNumber(total)} zonder PV</span>
                     <FoundMeter found={total - missing} total={total} className="mt-3" />
                  </Link>
               </li>
            ))}
         </ul>
      </nav>
   );
}
