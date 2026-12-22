import { ApiError } from "../api.ts";

/** What to show while a page's data is loading or when it failed to load. */
export function QueryState({ error }: { error: Error | null }) {
   if (!error) return <p role="status">Gegevens laden…</p>;
   if (error instanceof ApiError && error.status === 404) {
      return <p role="alert">Niet gevonden. Deze verkiezing of gemeente bestaat niet.</p>;
   }
   return <p role="alert">De gegevens konden niet worden geladen. Probeer het later opnieuw.</p>;
}
