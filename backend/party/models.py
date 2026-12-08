from django.db import models

from mainsite.models import BaseModel
from mainsite.utils.utils import name_to_slug


class Party(BaseModel):
    election = models.ForeignKey(
        "election.Election",
        on_delete=models.CASCADE,
        related_name="parties",
    )
    registered_name = models.CharField(max_length=255)
    list_number = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["list_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["election", "registered_name"],
                name="unique_registered_name_per_election",
            ),
            models.UniqueConstraint(
                fields=["election", "list_number"],
                name="unique_list_number_per_election",
            ),
        ]

    # This slug is not unique, as it is used in combination with election
    # and the region type to retrieve it as opposed to only using the slug
    slug = models.SlugField(unique=False, db_index=True)

    @staticmethod
    def slug_for(registered_name: str) -> str:
        return name_to_slug(registered_name)[:49]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = self.slug_for(self.registered_name)
        super().save(*args, **kwargs)


class Candidate(BaseModel):
    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["contest", "party", "position"],
                name="unique_position_per_contest_and_party",
            ),
        ]

    contest = models.ForeignKey(
        "election.Contest",
        on_delete=models.CASCADE,
        related_name="candidates",
    )
    party = models.ForeignKey(
        "party.Party",
        on_delete=models.CASCADE,
        related_name="candidates",
    )
    identifier = models.PositiveIntegerField()
    position = models.PositiveIntegerField()
    initials = models.CharField(max_length=64, blank=True)
    first_name = models.CharField(max_length=255, null=True, blank=True)
    name_prefix = models.CharField(max_length=128, null=True, blank=True)
    last_name = models.CharField(max_length=255)
