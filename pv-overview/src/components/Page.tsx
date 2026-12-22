import { type ReactNode, useEffect, useRef } from "react";
import { useNavigationType } from "react-router";

type Props = { title: string; children: ReactNode };

/** Page content with its title; after a navigation the focus moves to the h1, so screen readers announce the page. */
export function Page({ title, children }: Props) {
   const headingRef = useRef<HTMLHeadingElement>(null);
   // POP is also the first page load, which the browser announces itself.
   const navigated = useNavigationType() !== "POP";

   // biome-ignore lint/correctness/useExhaustiveDependencies: only when the page appears, not when a filter changes the URL
   useEffect(() => {
      if (navigated) headingRef.current?.focus();
   }, []);

   return (
      <>
         <title>{`${title} - pv-overview`}</title>
         <h1 ref={headingRef} tabIndex={-1}>
            {title}
         </h1>
         {children}
      </>
   );
}
