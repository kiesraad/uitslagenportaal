from django.db.models import QuerySet
from rest_framework import viewsets
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from election.models import Contest, VoteCount
from election.utils import visibility_cutoff
from mainsite.models import RegionCategory
from mainsite.serializers import CandidateSummarySerializer
from mainsite.utils.eml_type import EmlType
from mainsite.views import CachedReadMixin
from party.models import Candidate, Party
from party.serializers import PartyDetailSerializer, PartyListSerializer
from region.models import Region


def _resolve_party(party_slug: str, election_slug: str, cutoff) -> Party:
    try:
        return Party.objects.select_related("election__election_config").get(
            slug=party_slug,
            election__slug=election_slug,
            election__election_config__date__gte=cutoff,
        )
    except Party.DoesNotExist:
        raise NotFound({"party": "Party not found for this election."})


def _build_matrix_response(
    *,
    party: Party,
    region: Region,
    children: list[Region],
    region_key: str,
    eml_type: str,
    candidate_qs: QuerySet[Candidate],
) -> Response:
    candidates = list(candidate_qs.order_by("position"))

    def person_key(candidate: Candidate) -> tuple:
        # One person has a candidate record per contest (per kieskring at TK); the name ties them together.
        return (candidate.initials, candidate.first_name, candidate.name_prefix, candidate.last_name)

    vote_counts = VoteCount.objects.filter(
        party=party,
        region__in=[region, *children],
        eml_type=eml_type,
    ).select_related("candidate")
    votes_by_candidate_and_region = {
        (person_key(vote_count.candidate), vote_count.region_id): vote_count.valid_votes
        for vote_count in vote_counts
        if vote_count.result_level == VoteCount.RESULT_LEVEL_CANDIDATE
    }
    party_votes_by_region = {
        vote_count.region_id: vote_count.valid_votes
        for vote_count in vote_counts
        if vote_count.result_level == VoteCount.RESULT_LEVEL_PARTY
    }

    rows = []
    for candidate in candidates:
        rows.append(
            {
                "candidate": CandidateSummarySerializer(candidate).data,
                "total": votes_by_candidate_and_region.get((person_key(candidate), region.id)),
                "votes": {
                    child.slug: votes_by_candidate_and_region.get((person_key(candidate), child.id))
                    for child in children
                },
            }
        )

    return Response(
        {
            "party": {"registered_name": party.registered_name, "slug": party.slug},
            region_key: {"region_name": region.region_name, "slug": region.slug},
            "columns": [{"slug": child.slug, "region_name": child.region_name} for child in children],
            "rows": rows,
            "totals": {
                "total": party_votes_by_region.get(region.id),
                "votes": {child.slug: party_votes_by_region.get(child.id) for child in children},
            },
        }
    )


class CSBPartyResultMatrixView(CachedReadMixin, APIView):
    def get(self, request):
        return self.cached(request, self._matrix)

    def _matrix(self, request):
        election_slug = request.query_params.get("election")
        party_slug = request.query_params.get("party")
        csb_slug = request.query_params.get("csb")

        if not election_slug:
            raise ValidationError({"election": "This query parameter is required."})
        if not party_slug:
            raise ValidationError({"party": "This query parameter is required."})
        if not csb_slug:
            raise ValidationError({"csb": "This query parameter is required."})
        # Expired elections are hidden everywhere
        cutoff = visibility_cutoff()

        party = _resolve_party(party_slug, election_slug, cutoff)

        try:
            csb = Region.objects.get(
                slug=csb_slug, election=party.election, region_category=party.election.election_config.csb_type
            )
        except Region.DoesNotExist:
            raise NotFound({"csb": "CSB not found for this election."})

        # As in the 510d importer: with several kieskringen (TK, PS) the CSB counts per kieskring.
        kieskringen = Region.objects.filter(parent=csb, region_category=RegionCategory.KIESKRING)
        if kieskringen.count() > 1:
            children = list(kieskringen.order_by("region_name"))
        else:
            children = list(
                Region.objects.filter(
                    election=csb.election,
                    region_category=RegionCategory.GEMEENTE,
                    csb=csb,
                ).order_by("region_name")
            )

        # A candidate has a record per contest (per kieskring at TK); only one carries the CSB total.
        candidate_qs = party.candidates.filter(
            vote_counts__region=csb,
            vote_counts__eml_type=EmlType.EML_510d,
            vote_counts__result_level=VoteCount.RESULT_LEVEL_CANDIDATE,
        )

        return _build_matrix_response(
            party=party,
            region=csb,
            children=children,
            region_key="csb",
            eml_type=EmlType.EML_510d,
            candidate_qs=candidate_qs,
        )


class HSBPartyResultMatrixView(CachedReadMixin, APIView):
    def get(self, request):
        return self.cached(request, self._matrix)

    def _matrix(self, request):
        election_slug = request.query_params.get("election")
        party_slug = request.query_params.get("party")
        hsb_slug = request.query_params.get("hsb")

        if not election_slug:
            raise ValidationError({"election": "This query parameter is required."})
        if not party_slug:
            raise ValidationError({"party": "This query parameter is required."})
        if not hsb_slug:
            raise ValidationError({"hsb": "This query parameter is required."})
        # Expired elections are hidden everywhere
        cutoff = visibility_cutoff()

        party = _resolve_party(party_slug, election_slug, cutoff)

        try:
            kieskring = Region.objects.get(
                slug=hsb_slug,
                region_category=RegionCategory.KIESKRING,
                election__slug=election_slug,
                election__election_config__date__gte=cutoff,
            )
        except Region.DoesNotExist:
            raise NotFound({"hsb": "Kieskring not found for this election."})

        gemeentes = list(
            Region.objects.filter(
                election=kieskring.election,
                region_category=RegionCategory.GEMEENTE,
                parent=kieskring,
            ).order_by("region_name")
        )
        contest = Contest.objects.filter(election=kieskring.election, name=kieskring.region_name).first()

        return _build_matrix_response(
            party=party,
            region=kieskring,
            children=gemeentes,
            region_key="hsb",
            eml_type=EmlType.EML_510c,
            candidate_qs=party.candidates.filter(contest=contest) if contest else party.candidates.all(),
        )


class PartyViewSet(CachedReadMixin, viewsets.ReadOnlyModelViewSet):
    queryset = Party.objects.all()

    def get_queryset(self):
        queryset = super().get_queryset().filter(election__election_config__date__gte=visibility_cutoff())
        if self.action == "retrieve":
            queryset = queryset.select_related("election")
        return queryset

    def get_serializer_class(self):
        if self.action == "retrieve":
            return PartyDetailSerializer
        return PartyListSerializer
