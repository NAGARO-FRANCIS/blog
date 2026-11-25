from messagerie.models import Message


def unread_messages_count(request):
    """
    Context processor pour ajouter le nombre de messages non lus à tous les templates
    """
    unread_count = 0
    if request.user.is_authenticated:
        unread_count = Message.objects.filter(
            conversation__participationconversation__user=request.user,
            conversation__participationconversation__masquee=False,
            lu=False,
        ).exclude(expediteur=request.user).count()
    
    return {
        'unread_messages_count': unread_count,
    }


def establishment_access(request):
    if not request.user.is_authenticated:
        return {
            'establishment_role': None,
            'establishment_is_owner': False,
            'establishment_can_view_reservations': False,
            'establishment_can_view_payments': False,
            'establishment_can_view_calendar': False,
            'establishment_can_view_clients': False,
            'establishment_can_view_statistics': False,
            'establishment_can_view_reviews': False,
            'establishment_can_manage_team': False,
        }

    if request.user.is_staff:
        return {
            'establishment_role': None,
            'establishment_is_owner': False,
            'establishment_can_view_reservations': False,
            'establishment_can_view_payments': False,
            'establishment_can_view_calendar': False,
            'establishment_can_view_clients': False,
            'establishment_can_view_statistics': False,
            'establishment_can_view_reviews': False,
            'establishment_can_manage_team': False,
        }

    from logement.access import (
        OWNER_ROLE,
        ROLE_PERMISSIONS,
        get_establishment_access,
    )

    _, role = get_establishment_access(request.user)
    permissions = ROLE_PERMISSIONS.get(role, set())
    return {
        'establishment_role': role,
        'establishment_is_owner': role == OWNER_ROLE,
        'establishment_can_view_reservations': 'view_reservations' in permissions,
        'establishment_can_view_payments': 'view_payments' in permissions,
        'establishment_can_view_calendar': 'view_calendar' in permissions,
        'establishment_can_view_clients': 'view_clients' in permissions,
        'establishment_can_view_statistics': 'view_statistics' in permissions,
        'establishment_can_view_reviews': 'view_reviews' in permissions,
        'establishment_can_manage_team': 'manage_team' in permissions,
    }
