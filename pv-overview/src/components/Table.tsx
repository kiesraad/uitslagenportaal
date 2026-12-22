import type { ReactNode } from "react";

type Props = { caption: string; columns: string[]; children: ReactNode };

/** A data table; the caption names it for screen readers and for the region that scrolls on narrow screens. */
export function Table({ caption, columns, children }: Props) {
   return (
      // biome-ignore lint/a11y/noNoninteractiveTabindex: a scrollable region has to be reachable by keyboard
      <section aria-label={caption} tabIndex={0} className="overflow-x-auto">
         <table className="w-full border-collapse">
            <caption className="sr-only">{caption}</caption>
            <thead className="border-b-2 border-blue-900">
               <tr>
                  {columns.map((column) => (
                     <th key={column} scope="col">
                        {column}
                     </th>
                  ))}
               </tr>
            </thead>
            <tbody className="[&>tr:nth-child(odd)]:bg-blue-50">{children}</tbody>
         </table>
      </section>
   );
}
