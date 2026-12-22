import type { Scrape } from "../api.ts";
import { formatDateTime, scrapeLabel } from "../labels.ts";

/** The result of the last scrape of a region's website, with a link to it. */
export function ScrapeInfo({ scrape, name }: { scrape: Scrape | null; name: string }) {
   if (!scrape) return <>Onbekend</>;
   return (
      <>
         {scrapeLabel(scrape)}
         {scrape.finished_at && <span className="text-gray-600"> ({formatDateTime(scrape.finished_at)})</span>}{" "}
         <a href={scrape.website} target="_blank" rel="noreferrer">
            Website<span className="sr-only"> van {name} (opent in nieuw venster)</span>
            <span aria-hidden="true"> ↗</span>
         </a>
      </>
   );
}
