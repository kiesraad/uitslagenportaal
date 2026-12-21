export type ElectionConfig = {
   slug: string;
   label: string;
   date: string;
   issue_report_opens_at: string;
   issue_report_deadline: string;
   csb_type: RegionCategory;
   single_csb: { region_name: string; slug: string } | null;
   has_hsb: boolean;
   timeline_dates: TimelineDate[];
   eml_dates: EmlDates;
   report_error_url: string;
   counting_info_url: string;
   voting_url: string;
};

export type ElectionConfigsResponse = ElectionConfig[];

export type TimelineVariant = "CSO" | "DSO" | "DEFAULT";

// When each step was completed according to the EMLs.
export type EmlDates = Partial<Record<TimelineDateEvent, string | null>>;

export type TimelineDateEvent =
   | "voting_day"
   | "sb_vote_count"
   | "candidate_vote_count"
   | "municipality_vote_count"
   | "electoral_district_vote_count"
   | "csb_check"
   | "csb_result_publish";

export type TimelineDateQualifier = "all_day" | "from" | "until" | "expected";

export type TimelineDate = {
   event: TimelineDateEvent;
   date: string;
   qualifier: TimelineDateQualifier;
};

export type ElectionDocumentFileType =
   | "EML110a"
   | "EML230b"
   | "EML510b"
   | "EML510c"
   | "EML510d"
   | "EML520"
   | "CSV_OSV4-3"
   | "PDF_N10-1"
   | "PDF_N10-2"
   | "PDF_NA14-1"
   | "PDF_NA31-1"
   | "PDF_NA31-2"
   | "PDF_NA31-2-B1"
   | "PDF_NA31-2-B2"
   | "PDF_NA14-2"
   | "PDF_NA14-2-B1"
   | "PDF_O7"
   | "PDF_P1F-1"
   | "PDF_P22-1"
   | "PDF_P22-2"
   | "PDF_SB-ZIP";

export type ElectionDocument = {
   name: string;
   url: string;
   type: string;
   size: string;
   description: string;
   file_type: ElectionDocumentFileType;
   correction_number: number;
   metadata: Record<string, string | number>;
   eml_created_at: string | null;
};

export type ReportingLevel = "gsb" | "hsb" | "csb" | "sb";

export type RegionCategory = "STAAT" | "WATERSCHAP" | "KIESKRING" | "GEMEENTE" | "PROVINCIE" | "STEMBUREAU";

export type VoterTurnoutCategory = "REJECTED" | "UNCOUNTED";

export type VoterTurnoutCount = {
   category: VoterTurnoutCategory;
   reason_code: string;
   votes: number;
};

export interface RegionSummary {
   id: number;
   election_id: number;
   parent_id: number;
   region_number: string;
   region_category: string;
   region_name: string;
   slug: string;
}

// A page of the proces-verbaal and what it holds, as read by the TOC task.
export type TocEntry = {
   page: number;
   content: string;
   list_number?: number;
   list_number_inferred?: boolean;
};

// The proces-verbaal shown in the viewer.
export type CertifiedDocument = {
   url: string | null;
   preview_url: string | null;
   toc: TocEntry[] | null;
   file_type: ElectionDocumentFileType;
   // The place of a corrigendum among the region's corrigenda, counted from one; null for an original.
   correction_number: number | null;
};

export type Region = {
   region_name: string;
   slug: string;
   vote_counts: VoteCounts;
   voter_turnout_counts?: VoterTurnoutCount[];
   timeline_variant?: TimelineVariant;
   correction_date?: string | null;
   eml_dates?: EmlDates;
   documents?: ElectionDocument[];
   // Every proces-verbaal of the region, best first.
   certified_documents?: CertifiedDocument[];
   // The counts or a proces-verbaal have been corrected, so the proces-verbaal may not match the counts yet.
   pv_may_differ?: boolean;
   region_category: RegionCategory;
   results_available_at: string | null;
   election_slug?: string;
   station_number?: number | null;
   postal_code?: string | null;
   has_hsb: boolean;
   hsb: RegionSummary | null;
   is_csb: boolean;
   csb: RegionSummary | null;
   // The other stembureaus with the same name and postcode: a dubbel stembureau.
   same_location_stations?: SameLocationStation[];
   has_results?: boolean;
};

export type SameLocationStation = {
   station_number: number | null;
   slug: string;
};

export type RegionResponse = Region[];

export type Party = {
   registered_name: string;
   slug: string;
   list_number: number | null;
};

export type Candidate = {
   position: number;
   initials: string;
   first_name: string | null;
   name_prefix: string | null;
   last_name: string;
};

export type VoteResultLevel = "PARTY" | "CANDIDATE";

export type VoteCount = {
   valid_votes: number;
   id: number;
   candidate: Candidate | null;
   party: Party;
   result_level: VoteResultLevel;
};

export type VoteCounts = VoteCount[];

export type PartyVoteMatrixColumn = {
   slug: string;
   region_name: string;
};

export type PartyVoteMatrixRow = {
   candidate: Candidate;
   total: number | null;
   votes: Record<string, number | null>;
};

export type PartyVoteMatrixTotals = {
   total: number | null;
   votes: Record<string, number | null>;
};

export type PartyVoteMatrix = {
   party: Party;
   csb?: Pick<Region, "region_name" | "slug">;
   hsb?: Pick<Region, "region_name" | "slug">;
   columns: PartyVoteMatrixColumn[];
   rows: PartyVoteMatrixRow[];
   totals: PartyVoteMatrixTotals;
};
