import { screen } from "@testing-library/react";
import type { ReactElement } from "react";
import { describe, expect, it } from "vitest";
import type { ElectionDocument, Region, RegionSummary, TimelineVariant } from "@/api/types";
import { Timeline } from "@/components/Timeline/Timeline";
import type { TimelineEntryProps } from "@/components/Timeline/TimelineEntry";
import {
   CorrectionTimelineEntry,
   CsbCheckTimelineEntry,
   CsbResultPublishTimelineEntry,
   GSBVoteCountTimelineEntry,
   HSBVoteCountTimelineEntry,
   MunicipalityRecountTimelineEntry,
   SBVoteCountTimelineEntry,
   VotingDayTimelineEntry,
} from "@/components/Timeline/TimelineEntry";
import { renderWithProviders } from "../../testUtils";

function summary(overrides: Partial<RegionSummary>): RegionSummary {
   return {
      id: 1,
      election_id: 1,
      parent_id: 0,
      region_number: "1",
      region_category: "GEMEENTE",
      region_name: "Utrecht",
      slug: "utrecht",
      ...overrides,
   };
}

function region(overrides: Partial<Region>): Region {
   return {
      region_name: "Utrecht",
      slug: "utrecht",
      vote_counts: [],
      region_category: "GEMEENTE",
      results_available_at: null,
      has_hsb: false,
      hsb: null,
      is_csb: false,
      csb: null,
      ...overrides,
   } as Region;
}

type Context = {
   variant?: TimelineVariant;
   region?: Region;
   municipality?: Region;
   documents?: ElectionDocument[];
   locale?: "nl" | "en";
};

function renderEntry(entry: ReactElement<TimelineEntryProps>, { locale, ...timelineProps }: Context = {}) {
   return renderWithProviders(
      <Timeline dates={[]} {...timelineProps}>
         {entry}
         {null}
      </Timeline>,
      { locale },
   );
}

describe("VotingDayTimelineEntry", () => {
   it("has a title and body", () => {
      renderEntry(<VotingDayTimelineEntry />);

      expect(screen.getByRole("heading", { level: 3, name: /^Dag van stemming/ })).toBeInTheDocument();
      expect(screen.getByText(/^Stembureaus zijn open de gehele dag/)).toBeInTheDocument();
   });

   it("is done on the election day once a count is in", () => {
      renderEntry(<VotingDayTimelineEntry />, {
         region: region({ eml_dates: { voting_day: "2026-03-18T08:00:00+01:00" } }),
      });

      expect(screen.getByRole("heading", { level: 3, name: "Dag van stemming, afgerond" })).toBeInTheDocument();
      expect(screen.getByText("18 maart")).toBeInTheDocument();
   });

   it("is translated", () => {
      renderEntry(<VotingDayTimelineEntry />, { locale: "en" });

      expect(screen.getByRole("heading", { level: 3, name: /^Polling day/ })).toBeInTheDocument();
      expect(screen.getByText(/^Polling stations are open all day/)).toBeInTheDocument();
   });
});

describe("SBVoteCountTimelineEntry", () => {
   it.each<[TimelineVariant, string, RegExp]>([
      ["CSO", "Sneltelling in de stembureaus", /tellen de stembureaus alleen de stemmen per lijst/],
      ["DSO", "Telling in de stembureaus", /telt het stembureau de stemmen per lijst én per kandidaat/],
      ["DEFAULT", "Telling in de stembureaus", /Na het sluiten van de stembussen tellen de leden van het stembureau/],
   ])("has the %s title and body", (variant, title, body) => {
      renderEntry(<SBVoteCountTimelineEntry />, { variant });

      expect(screen.getByRole("heading", { level: 3, name: new RegExp(`^${title}`) })).toBeInTheDocument();
      expect(screen.getByText(body)).toBeInTheDocument();
   });

   it("falls back to the default texts without a variant", () => {
      renderEntry(<SBVoteCountTimelineEntry />);

      expect(screen.getByRole("heading", { level: 3, name: /^Telling in de stembureaus/ })).toBeInTheDocument();
   });
});

describe("GSBVoteCountTimelineEntry", () => {
   it("attaches the 510b document only", () => {
      const documents = [
         { file_type: "EML510b", url: "/api/documents/9/download/" },
         { file_type: "EML510d", url: "/api/documents/10/download/" },
      ] as ElectionDocument[];
      renderEntry(<GSBVoteCountTimelineEntry />, { documents });

      expect(screen.getByRole("link", { name: /^EML_NL tellingbestand 510b/ })).toHaveAttribute(
         "href",
         "/api/documents/9/download/",
      );
      expect(screen.queryByRole("link", { name: /^EML_NL tellingbestand 510d/ })).not.toBeInTheDocument();
   });
});

describe("CsbCheckTimelineEntry", () => {
   it("attaches the 510d and 520 documents only", () => {
      const documents = [
         { file_type: "EML520", url: "/api/documents/11/download/" },
         { file_type: "EML510d", url: "/api/documents/10/download/" },
         { file_type: "EML510c", url: "/api/documents/12/download/" },
      ] as ElectionDocument[];
      renderEntry(<CsbCheckTimelineEntry />, { documents });

      expect(screen.getByRole("link", { name: /^EML_NL resultaatbestand 520/ })).toHaveAttribute(
         "href",
         "/api/documents/11/download/",
      );
      expect(screen.getByRole("link", { name: /^EML_NL tellingbestand 510d/ })).toHaveAttribute(
         "href",
         "/api/documents/10/download/",
      );
      expect(screen.queryByRole("link", { name: /^EML_NL tellingbestand 510c/ })).not.toBeInTheDocument();
   });
});

describe("CSB name in the timeline", () => {
   it("defaults to the Centraal Stembureau without a region", () => {
      renderEntry(<CsbResultPublishTimelineEntry />);

      expect(
         screen.getByRole("heading", { level: 3, name: /^Het Centraal Stembureau publiceert de uitslag/ }),
      ).toBeInTheDocument();
   });

   it("names the gemeente, capitalised, for a gemeente CSB", () => {
      renderEntry(<CsbCheckTimelineEntry />, { region: region({ csb: summary({ region_name: "Utrecht" }) }) });

      expect(screen.getByText(/^Gemeente Utrecht controleert de telresultaten/)).toBeInTheDocument();
   });

   it("uses the region itself when it is the CSB", () => {
      renderEntry(<CsbResultPublishTimelineEntry />, {
         region: region({ region_name: "Delfland", region_category: "WATERSCHAP", is_csb: true }),
      });

      expect(
         screen.getByRole("heading", { level: 3, name: /^Waterschap Delfland publiceert de uitslag/ }),
      ).toBeInTheDocument();
   });

   it("uses De Kiesraad for a STAAT CSB", () => {
      renderEntry(<CsbCheckTimelineEntry />, { region: region({ csb: summary({ region_category: "STAAT" }) }) });

      expect(screen.getByText(/^De Kiesraad controleert de telresultaten/)).toBeInTheDocument();
   });

   it("translates the name", () => {
      renderEntry(<CsbResultPublishTimelineEntry />, {
         region: region({ csb: summary({ region_name: "Utrecht" }) }),
         locale: "en",
      });

      expect(
         screen.getByRole("heading", { level: 3, name: /^The municipality of Utrecht publishes the results/ }),
      ).toBeInTheDocument();
   });
});

describe("CorrectionTimelineEntry", () => {
   it("is hidden without a correction", () => {
      renderEntry(<CorrectionTimelineEntry />, { region: region({ correction_date: null }) });

      expect(screen.queryByRole("heading", { level: 3 })).not.toBeInTheDocument();
   });

   it("lists every correction PV", () => {
      const documents = [
         { file_type: "PDF_NA14-2", url: "/api/documents/1/download/" },
         { file_type: "PDF_NA14-2", url: "/api/documents/2/download/" },
         { file_type: "PDF_NA31-2", url: "/api/documents/3/download/" },
      ] as ElectionDocument[];
      renderEntry(<CorrectionTimelineEntry />, {
         region: region({ correction_date: "2026-03-18T10:00:00+01:00" }),
         documents,
      });

      expect(
         screen.getByRole("heading", { level: 3, name: /^Onderzoek, hertelling en gecorrigeerde resultaten/ }),
      ).toBeInTheDocument();
      expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
         "/api/documents/1/download/",
         "/api/documents/2/download/",
      ]);
   });
});

const correctionBijlage = /^Bijlage 1 bij corrigendum proces-verbaal gemeentelijk stembureau/;

describe("CorrectionTimelineEntry on a stembureau", () => {
   it("lists only the stembureau's correction PVs", () => {
      const documents = [
         { file_type: "PDF_NA14-1", url: "/api/documents/1/download/" },
         { file_type: "PDF_NA14-2", url: "/api/documents/2/download/" },
         { file_type: "PDF_NA14-2-B1", url: "/api/documents/3/download/" },
      ] as ElectionDocument[];
      renderEntry(<CorrectionTimelineEntry />, {
         region: region({ region_category: "STEMBUREAU", correction_date: null }),
         municipality: region({ correction_date: "2026-03-18T10:00:00+01:00" }),
         documents,
      });

      expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
         "/api/documents/1/download/",
         "/api/documents/3/download/",
      ]);
   });

   it("shows the bijlage of the gemeente's corrigendum", () => {
      const documents = [{ file_type: "PDF_NA14-2-B1", url: "/api/documents/3/download/" }] as ElectionDocument[];
      renderEntry(<CorrectionTimelineEntry />, {
         region: region({ region_category: "STEMBUREAU", correction_date: null }),
         municipality: region({ correction_date: "2026-03-18T10:00:00+01:00" }),
         documents,
      });

      expect(screen.getByRole("link", { name: correctionBijlage })).toHaveAttribute(
         "href",
         "/api/documents/3/download/",
      );
   });
});

describe("CorrectionTimelineEntry on a gemeente", () => {
   it("leaves out the bijlage of the corrigendum", () => {
      const documents = [
         { file_type: "PDF_NA14-2", url: "/api/documents/2/download/" },
         { file_type: "PDF_NA14-2-B1", url: "/api/documents/3/download/" },
      ] as ElectionDocument[];
      renderEntry(<CorrectionTimelineEntry />, {
         region: region({ correction_date: "2026-03-18T10:00:00+01:00" }),
         documents,
      });

      expect(screen.getByRole("link", { name: /^Corrigendum proces-verbaal gemeentelijk stembureau/ })).toHaveAttribute(
         "href",
         "/api/documents/2/download/",
      );
      expect(screen.queryByRole("link", { name: correctionBijlage })).not.toBeInTheDocument();
   });
});

describe("CorrectionTimelineEntry on a kieskring", () => {
   it("lists only the kieskring's correction PV", () => {
      const documents = [
         { file_type: "PDF_P1F-1", url: "/api/documents/1/download/" },
         { file_type: "PDF_NA14-2", url: "/api/documents/2/download/" },
      ] as ElectionDocument[];
      renderEntry(<CorrectionTimelineEntry />, {
         region: region({ region_category: "KIESKRING", correction_date: "2026-03-18T10:00:00+01:00" }),
         documents,
      });

      expect(screen.getAllByRole("link").map((link) => link.getAttribute("href"))).toEqual([
         "/api/documents/1/download/",
      ]);
   });
});

describe("MunicipalityRecountTimelineEntry", () => {
   it("is hidden without a corrected count", () => {
      renderEntry(<MunicipalityRecountTimelineEntry />, { region: region({ correction_date: null }) });

      expect(screen.queryByRole("heading", { level: 3 })).not.toBeInTheDocument();
   });

   it("is shown with a corrected count", () => {
      renderEntry(<MunicipalityRecountTimelineEntry />, {
         region: region({ correction_date: "2026-03-19T10:00:00+01:00" }),
      });

      expect(screen.getByRole("heading", { level: 3, name: /^Nieuwe gemeentelijke optelling/ })).toBeInTheDocument();
      expect(screen.getByText(/zijn van papier overgetypt/)).toBeInTheDocument();
   });

   it("follows the gemeente on a stembureau page", () => {
      renderEntry(<MunicipalityRecountTimelineEntry />, {
         region: region({ region_category: "STEMBUREAU", correction_date: null }),
         municipality: region({ correction_date: "2026-03-19T10:00:00+01:00" }),
      });

      expect(screen.getByRole("heading", { level: 3, name: /^Nieuwe gemeentelijke optelling/ })).toBeInTheDocument();
   });
});

describe("HSBVoteCountTimelineEntry", () => {
   it("is hidden without a region", () => {
      renderEntry(<HSBVoteCountTimelineEntry />);

      expect(screen.queryByRole("heading", { level: 3 })).not.toBeInTheDocument();
   });

   it("is hidden when the region has no HSB in the counting hierarchy", () => {
      renderEntry(<HSBVoteCountTimelineEntry />, {
         region: region({ has_hsb: false, hsb: summary({ region_category: "KIESKRING", region_name: "Noord" }) }),
      });

      expect(screen.queryByRole("heading", { level: 3 })).not.toBeInTheDocument();
   });

   it("names the HSB of a region that has one", () => {
      renderEntry(<HSBVoteCountTimelineEntry />, {
         region: region({ has_hsb: true, hsb: summary({ region_category: "KIESKRING", region_name: "Noord" }) }),
      });

      expect(screen.getByRole("heading", { level: 3, name: /^Optelling kieskring Noord/ })).toBeInTheDocument();
      expect(screen.getByText(/alle gemeenten in Kieskring Noord/)).toBeInTheDocument();
   });

   it("is shown for a kieskring itself", () => {
      renderEntry(<HSBVoteCountTimelineEntry />, {
         region: region({ region_name: "Zuid", region_category: "KIESKRING", has_hsb: false }),
      });

      expect(screen.getByRole("heading", { level: 3, name: /^Optelling kieskring Zuid/ })).toBeInTheDocument();
   });
});

describe("dates from the EMLs", () => {
   it("shows the region's EML dates", () => {
      renderEntry(<GSBVoteCountTimelineEntry />, {
         region: region({ eml_dates: { municipality_vote_count: "2026-03-19T14:30:00+01:00" } }),
      });

      expect(screen.getByRole("heading", { level: 3, name: /afgerond$/ })).toBeInTheDocument();
      expect(screen.getByText("19 maart")).toBeInTheDocument();
   });

   it("marks a correction done on the day its EML is created", () => {
      renderEntry(<CorrectionTimelineEntry />, { region: region({ correction_date: new Date().toISOString() }) });

      expect(screen.getByRole("heading", { level: 3, name: /afgerond$/ })).toBeInTheDocument();
   });
});
