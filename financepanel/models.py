from django.conf import settings
from django.db import models
from django.db.models import Q


class FinanceAccessGrant(models.Model):
    class Role(models.TextChoices):
        OWNER = 'owner', 'Propriétaire de la plateforme'
        COLLABORATOR = 'collaborator', 'Collaborateur financier'

    target_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='ivoire_finance_access_grants',
    )
    role = models.CharField(max_length=20, choices=Role.choices)
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='ivoire_finance_grants_made',
        null=True,
        blank=True,
    )
    granted_at = models.DateTimeField(auto_now_add=True)
    grant_reason = models.TextField()
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='ivoire_finance_grants_revoked',
        null=True,
        blank=True,
    )
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoke_reason = models.TextField(blank=True)

    class Meta:
        ordering = ['-granted_at', '-pk']
        constraints = [
            models.UniqueConstraint(
                fields=['target_user'],
                condition=Q(revoked_at__isnull=True),
                name='fpanel_access_active_user_uniq',
            ),
            models.UniqueConstraint(
                fields=['role'],
                condition=Q(
                    role='owner',
                    revoked_at__isnull=True,
                ),
                name='fpanel_one_active_owner_uniq',
            ),
            models.CheckConstraint(
                condition=Q(role__in=('owner', 'collaborator')),
                name='fpanel_access_role_valid',
            ),
            models.CheckConstraint(
                condition=~Q(grant_reason=''),
                name='fpanel_access_grant_reason_nonempty',
            ),
            models.CheckConstraint(
                condition=(
                    (
                        Q(revoked_at__isnull=True)
                        & Q(revoked_by__isnull=True)
                        & Q(revoke_reason='')
                    )
                    | (
                        Q(revoked_at__isnull=False)
                        & Q(revoked_by__isnull=False)
                        & Q(revoke_reason__gt='')
                    )
                ),
                name='fpanel_access_revocation_complete',
            ),
        ]

    def __str__(self):
        return f'{self.get_role_display()} access for user {self.target_user_id}'
