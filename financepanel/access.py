from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.utils import timezone

from finance.models import JournalAuditFinancier, TransactionFinanciere

from .models import FinanceAccessGrant


ACCESS_PERMISSION = 'finance.access_ivoire_finance'
MANAGE_ACCESS_PERMISSION = 'finance.manage_ivoire_finance_access'


def active_access_for(user, *, for_update=False):
    if not user.is_authenticated or not user.is_active:
        return None
    grants = FinanceAccessGrant.objects.filter(
        target_user=user,
        revoked_at__isnull=True,
    )
    if for_update:
        grants = grants.select_for_update()
    return grants.first()


def has_finance_access(user, *, role=None):
    grant = active_access_for(user)
    if grant is None or not user.has_perm(ACCESS_PERMISSION):
        return False
    return role is None or grant.role == role


def require_finance_access(request, *, owner_only=False):
    grant = active_access_for(request.user)
    if grant is None or not request.user.has_perm(ACCESS_PERMISSION):
        raise PermissionDenied
    if owner_only and grant.role != FinanceAccessGrant.Role.OWNER:
        raise PermissionDenied
    return grant


def _actor_can_manage(actor):
    if not actor.is_authenticated or not actor.is_active:
        return False
    if actor.is_superuser:
        return True
    grant = active_access_for(actor, for_update=True)
    return (
        grant is not None
        and grant.role == FinanceAccessGrant.Role.OWNER
        and actor.has_perm(MANAGE_ACCESS_PERMISSION)
    )


def _grant_permissions(user, role):
    content_type = ContentType.objects.get_for_model(TransactionFinanciere)
    permissions = [
        Permission.objects.get(
            content_type=content_type,
            codename='access_ivoire_finance',
        )
    ]
    if role == FinanceAccessGrant.Role.OWNER:
        permissions.append(
            Permission.objects.get(
                content_type=content_type,
                codename='manage_ivoire_finance_access',
            )
        )
    user.user_permissions.add(*permissions)


def _remove_grant_permissions(user):
    content_type = ContentType.objects.get_for_model(TransactionFinanciere)
    permissions = Permission.objects.filter(
        content_type=content_type,
        codename__in=(
            'access_ivoire_finance',
            'manage_ivoire_finance_access',
        ),
    )
    user.user_permissions.remove(*permissions)


def _record_access_event(grant, actor, action, reason):
    content_type = ContentType.objects.get_for_model(grant)
    JournalAuditFinancier.objects.create(
        content_type=content_type,
        object_id=str(grant.pk),
        object_reference=f'ivoire-finance-access:{grant.pk}',
        event_type=JournalAuditFinancier.EventType.OPERATION_RECORDED,
        source=JournalAuditFinancier.Source.USER,
        producer='financepanel.access',
        actor_type=JournalAuditFinancier.ActorType.USER,
        actor_reference=str(actor.pk),
        idempotency_key=f'ivoire-finance-access:{grant.pk}:{action}',
        reason=reason,
        changes={
            'action': action,
            'role': grant.role,
            'target_user_id': grant.target_user_id,
        },
        occurred_at=timezone.now(),
    )


@transaction.atomic
def grant_finance_access(*, target_user, actor, role, reason):
    if not _actor_can_manage(actor):
        raise PermissionDenied('Only an explicitly authorized finance owner can manage access.')
    if not target_user.is_active:
        raise ValidationError('Finance access cannot be granted to an inactive account.')
    try:
        role = FinanceAccessGrant.Role(role)
    except ValueError as exc:
        raise ValidationError('Unsupported Ivoire Finance role.') from exc
    reason = reason.strip()
    if not reason:
        raise ValidationError('A reason is required to grant access.')

    existing = FinanceAccessGrant.objects.select_for_update().filter(
        target_user=target_user,
        revoked_at__isnull=True,
    ).first()
    if existing is not None:
        if existing.role != role:
            raise ValidationError('Revoke the current grant before changing its role.')
        _grant_permissions(target_user, role)
        return existing

    grant = FinanceAccessGrant.objects.create(
        target_user=target_user,
        role=role,
        granted_by=actor,
        grant_reason=reason,
    )
    _grant_permissions(target_user, role)
    _record_access_event(grant, actor, 'access_granted', reason)
    return grant


@transaction.atomic
def revoke_finance_access(*, target_user, actor, reason):
    if not _actor_can_manage(actor):
        raise PermissionDenied('Only an explicitly authorized finance owner can manage access.')
    reason = reason.strip()
    if not reason:
        raise ValidationError('A reason is required to revoke access.')

    grant = FinanceAccessGrant.objects.select_for_update().filter(
        target_user=target_user,
        revoked_at__isnull=True,
    ).first()
    if grant is None:
        raise ValidationError('The account has no active Ivoire Finance access.')
    if grant.role == FinanceAccessGrant.Role.OWNER and not actor.is_superuser:
        raise PermissionDenied('Only a platform administrator can revoke the owner grant.')

    grant.revoked_by = actor
    grant.revoked_at = timezone.now()
    grant.revoke_reason = reason
    grant.save(update_fields=['revoked_by', 'revoked_at', 'revoke_reason'])
    _remove_grant_permissions(target_user)
    _record_access_event(grant, actor, 'access_revoked', reason)
    return grant
