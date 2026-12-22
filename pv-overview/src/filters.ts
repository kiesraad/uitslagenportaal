import { useSearchParams } from "react-router";

function searchKey(text: string): string {
   return text
      .normalize("NFD")
      .replace(/\p{Diacritic}/gu, "")
      .toLowerCase();
}

/** Whether any of the texts contains the search, ignoring case and accents. */
export function matchesSearch(search: string, ...texts: (string | number | null)[]): boolean {
   const key = searchKey(search.trim());
   return texts.some((text) => text !== null && searchKey(String(text)).includes(key));
}

/** The table filters, kept in the URL so they survive going to a gemeente and back, and can be shared. */
export function useTableFilters() {
   const [params, setParams] = useSearchParams();

   function setParam(name: string, value: string) {
      setParams(
         (current) => {
            if (value) current.set(name, value);
            else current.delete(name);
            return current;
         },
         { replace: true },
      );
   }

   return {
      search: params.get("zoek") ?? "",
      onlyMissing: params.has("ontbrekend"),
      setSearch: (search: string) => setParam("zoek", search),
      setOnlyMissing: (onlyMissing: boolean) => setParam("ontbrekend", onlyMissing ? "1" : ""),
   };
}

export type TableFilters = ReturnType<typeof useTableFilters>;
