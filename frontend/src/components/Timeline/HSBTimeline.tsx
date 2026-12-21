import { Trans } from "@lingui/react/macro";
import { Timeline, type TimelineContextProps } from "@/components/Timeline/Timeline.tsx";
import {
   CorrectionTimelineEntry,
   CsbCheckTimelineEntry,
   CsbResultPublishTimelineEntry,
   GSBVoteCountTimelineEntry,
   HSBVoteCountTimelineEntry,
   SBVoteCountTimelineEntry,
   VotingDayTimelineEntry,
} from "@/components/Timeline/TimelineEntry.tsx";

type Props = Omit<TimelineContextProps, "variant">;

export function HSBTimeline({ dates, ...timelineProps }: Props) {
   return (
      <div id="results-timeline">
         <h2 className="mb-4.5">
            <Trans>Hoe zijn de resultaten tot stand gekomen?</Trans>
         </h2>
         <Timeline dates={dates} {...timelineProps}>
            <CsbResultPublishTimelineEntry />
            <CsbCheckTimelineEntry />
            <CorrectionTimelineEntry />
            <HSBVoteCountTimelineEntry />
            <GSBVoteCountTimelineEntry />
            <SBVoteCountTimelineEntry />
            <VotingDayTimelineEntry />
         </Timeline>
      </div>
   );
}
