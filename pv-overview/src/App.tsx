import { Link, Outlet, type RouteObject, useParams } from "react-router";
import { Page } from "./components/Page.tsx";
import { ElectionListPage } from "./pages/ElectionListPage.tsx";
import { ElectionPage } from "./pages/ElectionPage.tsx";
import { PollingStationsPage } from "./pages/PollingStationsPage.tsx";
import { useElections } from "./queries.ts";

function Layout() {
   return (
      <>
         <header className="bg-blue-900">
            <div className="mx-auto max-w-7xl px-6 py-4">
               <Link to="/" className="block w-fit focus-visible:outline-white">
                  <img src="/kiesraad_logo.png" alt="Kiesraad, naar home" className="h-8" />
               </Link>
            </div>
         </header>
         <main className="mx-auto flex max-w-7xl flex-col gap-6 px-6 py-8">
            <ElectionLink />
            <Outlet />
         </main>
      </>
   );
}

/** On a gemeente's page, the way back to its election; the logo leads to the homepage. */
function ElectionLink() {
   const { electionSlug, municipalityId } = useParams();
   const { data: elections } = useElections();
   if (!electionSlug || !municipalityId) return null;
   const label = elections?.find((election) => election.slug === electionSlug)?.label ?? electionSlug;
   return (
      <nav aria-label="Terug">
         <Link to={`/${electionSlug}`}>
            <span aria-hidden="true">‹ </span>
            {label}
         </Link>
      </nav>
   );
}

function NotFoundPage() {
   return (
      <Page title="Pagina niet gevonden">
         <p>
            <Link to="/">Naar de verkiezingen</Link>
         </p>
      </Page>
   );
}

export const routes: RouteObject[] = [
   {
      Component: Layout,
      children: [
         { index: true, Component: ElectionListPage },
         { path: ":electionSlug", Component: ElectionPage },
         { path: ":electionSlug/gsb/:municipalityId", Component: PollingStationsPage },
         { path: "*", Component: NotFoundPage },
      ],
   },
];
