import type { TableFilters } from "../filters.ts";
import { formatNumber } from "../labels.ts";

type Props = { filters: TableFilters; searchLabel: string; shown: number; total: number };

export function FilterBar({ filters, searchLabel, shown, total }: Props) {
   return (
      <search className="flex flex-wrap items-end gap-x-8 gap-y-3">
         <label className="font-semibold">
            {searchLabel}
            <input
               type="search"
               value={filters.search}
               onChange={(event) => filters.setSearch(event.target.value)}
               className="mt-1 block w-72 rounded-sm border border-gray-500 px-3 py-2 font-normal"
            />
         </label>
         <label className="flex items-center gap-2 py-2">
            <input
               type="checkbox"
               checked={filters.onlyMissing}
               onChange={(event) => filters.setOnlyMissing(event.target.checked)}
               className="size-5"
            />
            Alleen ontbrekende
         </label>
         <p role="status" className="py-2 text-gray-600">
            {formatNumber(shown)} van {formatNumber(total)} getoond
         </p>
      </search>
   );
}
