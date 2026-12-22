import type { PvStatus } from "../api.ts";
import { modelLabel } from "../labels.ts";

export function PvStatusLabel({ hasPv }: { hasPv: boolean }) {
   return (
      <span className="whitespace-nowrap">
         <span aria-hidden="true" className={`mr-2 font-bold ${hasPv ? "text-found" : "text-missing"}`}>
            {hasPv ? "✓" : "✕"}
         </span>
         {hasPv ? "Gevonden" : "Niet gevonden"}
      </span>
   );
}

/** The table cells every level shares: the status and the models found. */
export function PvStatusCells({ status }: { status: PvStatus }) {
   return (
      <>
         <td>
            <PvStatusLabel hasPv={status.has_pv} />
         </td>
         <td>{status.models.map(modelLabel).join(", ") || "–"}</td>
      </>
   );
}
