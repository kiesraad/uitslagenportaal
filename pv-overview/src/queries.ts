import { useQuery } from "@tanstack/react-query";
import { getElectionStatus, getElections, getMunicipalityStatus } from "./api.ts";

export function useElections() {
   return useQuery({ queryKey: ["elections"], queryFn: getElections });
}

export function useElectionStatus(slug: string) {
   return useQuery({ queryKey: ["election-status", slug], queryFn: () => getElectionStatus(slug) });
}

export function useMunicipalityStatus(slug: string, municipalityId: string) {
   return useQuery({
      queryKey: ["municipality-status", slug, municipalityId],
      queryFn: () => getMunicipalityStatus(slug, municipalityId),
   });
}
