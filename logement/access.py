from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404

from accounts.models import Profile
from .models import Etablissement, EmployeEtablissement, Logement


OWNER_ROLE = 'proprietaire'

ROLE_PERMISSIONS = {
    OWNER_ROLE: {
        'manage_team',
        'view_reservations',
        'update_reservations',
        'view_calendar',
        'manage_calendar',
        'view_payments',
        'confirm_cash_payment',
        'refund_payment',
        'view_clients',
        'view_statistics',
        'view_reviews',
    },
    'gerant': {
        'view_reservations',
        'update_reservations',
        'view_calendar',
        'manage_calendar',
        'view_payments',
        'confirm_cash_payment',
        'view_clients',
        'view_statistics',
        'view_reviews',
    },
    'receptionniste': {
        'view_reservations',
        'update_reservations',
        'view_calendar',
        'view_clients',
        'view_payments',
        'confirm_cash_payment',
    },
}


def get_establishment_access(user):
    if not user.is_authenticated:
        return None, None
    if user.is_staff:
        return None, None

    establishment = Etablissement.objects.filter(proprietaire=user).first()
    if establishment:
        return establishment, OWNER_ROLE

    assignment = (
        EmployeEtablissement.objects
        .select_related('etablissement')
        .filter(user=user)
        .first()
    )
    if assignment:
        return assignment.etablissement, assignment.role

    try:
        profile = user.profile
    except Profile.DoesNotExist:
        profile = None
    if profile and profile.account_type in ('hotel', 'residence'):
        return None, OWNER_ROLE

    if Logement.objects.filter(
        proprietaire=user,
        account_type__in=('hotel', 'residence'),
    ).exists():
        return None, OWNER_ROLE

    return None, None


def ensure_owner_establishment(user):
    establishment = Etablissement.objects.filter(proprietaire=user).first()
    if establishment:
        return establishment

    try:
        profile = user.profile
    except Profile.DoesNotExist:
        return None
    if profile.account_type not in ('hotel', 'residence'):
        return None

    professional_profile = profile._professional_profile()
    name = (
        professional_profile.establishment_name
        if professional_profile and professional_profile.establishment_name
        else user.get_full_name() or user.username
    )
    city = (
        professional_profile.establishment_city
        if professional_profile and professional_profile.establishment_city
        else profile.ville
    )
    return Etablissement.objects.get_or_create(
        proprietaire=user,
        defaults={
            'nom': name,
            'type_etablissement': profile.account_type,
            'ville': city,
        },
    )[0]


def require_establishment_permission(user, permission):
    establishment, role = get_establishment_access(user)
    if role is None:
        raise Http404
    if permission not in ROLE_PERMISSIONS.get(role, set()):
        raise PermissionDenied
    return establishment, role


def accessible_professional_logements(user, establishment=None, role=None):
    if establishment is None and role is None:
        establishment, role = get_establishment_access(user)

    if role == OWNER_ROLE:
        logements = Logement.objects.filter(
            account_type__in=('hotel', 'residence'),
        )
        if establishment:
            return logements.filter(
                Q(proprietaire=establishment.proprietaire)
                | Q(etablissement=establishment)
            ).distinct()
        return logements.filter(proprietaire=user)

    if establishment and role in ROLE_PERMISSIONS:
        return Logement.objects.filter(
            etablissement=establishment,
            account_type__in=('hotel', 'residence'),
        )

    return Logement.objects.none()
