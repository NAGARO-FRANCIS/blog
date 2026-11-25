from django.conf import settings
from django.template.loader import render_to_string
from django.urls import reverse

from accounts.notification_service import safe_send_mail


def send_establishment_invitation(request, invitation):
    invitation_url = request.build_absolute_uri(reverse(
        'logement:accepter_invitation_employe',
        kwargs={'token': invitation.token},
    ))
    subject = f'Invitation à rejoindre {invitation.etablissement.nom}'
    message = (
        f'Vous êtes invité(e) à rejoindre {invitation.etablissement.nom} '
        f'en tant que {invitation.get_role_display()}.\n\n'
        f'Créez ou ouvrez votre compte avec {invitation.email} en suivant ce lien :\n'
        f'{invitation_url}\n\n'
        f'Cette invitation expire le {invitation.expires_at:%d/%m/%Y à %H:%M}.'
    )
    html_message = render_to_string(
        'logement/emails/invitation_employe.html',
        {
            'invitation': invitation,
            'invitation_url': invitation_url,
        },
    )
    if not settings.DEBUG and settings.EMAIL_BACKEND.endswith('console.EmailBackend'):
        return False
    return safe_send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [invitation.email],
        html_message=html_message,
    ) == 1
