type Props = { found: number; total: number; className?: string };

/** Bar with the share of PVs found. Decorative: show the numbers next to it as text. */
export function FoundMeter({ found, total, className = "" }: Props) {
   return (
      <span aria-hidden="true" className={`block h-2 overflow-hidden rounded-sm bg-blue-200 ${className}`}>
         <span className="block h-full bg-blue-500" style={{ width: `${total ? (found / total) * 100 : 0}%` }} />
      </span>
   );
}
