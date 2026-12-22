import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter } from "react-router";
import { RouterProvider } from "react-router/dom";
import { routes } from "./App.tsx";
import { ApiError } from "./api.ts";
import "./index.css";

const queryClient = new QueryClient({
   defaultOptions: {
      queries: {
         staleTime: 60_000,
         retry: (failures, error) => failures < 2 && !(error instanceof ApiError && error.status < 500),
      },
   },
});

createRoot(document.getElementById("root") as HTMLElement).render(
   <StrictMode>
      <QueryClientProvider client={queryClient}>
         <RouterProvider router={createBrowserRouter(routes)} />
      </QueryClientProvider>
   </StrictMode>,
);
