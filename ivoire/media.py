from mimetypes import guess_type

from accounts.models import ProfessionalProfile
from django.core.files.storage import default_storage
from django.http import FileResponse, Http404, HttpResponseForbidden
from django.views.decorators.http import require_GET
from messagerie.models import Message


_PUBLIC_MEDIA_PREFIXES = (
    'profiles/',
    'profile_covers/',
    'logements/',
    'colocations/',
)
_PRIVATE_MEDIA_PREFIXES = (
    'documents/',
    'professional_docs/',
    'verification_docs/',
)


def _file_response(path, *, private):
    try:
        file_handle = default_storage.open(path, 'rb')
    except FileNotFoundError as error:
        raise Http404('Fichier introuvable.') from error

    response = FileResponse(
        file_handle,
        content_type=guess_type(path)[0] or 'application/octet-stream',
    )
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = (
        'private, no-store' if private else 'public, max-age=3600'
    )
    return response


@require_GET
def media_file(request, path):
    if (
        not path
        or '\\' in path
        or path.startswith('/')
        or any(part in ('', '.', '..') for part in path.split('/'))
    ):
        raise Http404('Chemin de fichier invalide.')

    if path.startswith(_PRIVATE_MEDIA_PREFIXES):
        raise Http404('Fichier privé introuvable.')

    if path.startswith(_PUBLIC_MEDIA_PREFIXES):
        return _file_response(path, private=False)

    if path.startswith('professional_photos/'):
        if not request.user.is_authenticated:
            return HttpResponseForbidden()
        professional_photos = ProfessionalProfile.objects.filter(
            establishment_photo=path,
        )
        if not request.user.is_staff:
            professional_photos = professional_photos.filter(
                profile__user=request.user,
            )
        if not professional_photos.exists():
            raise Http404('Fichier introuvable.')
        return _file_response(path, private=True)

    if path.startswith('messages/'):
        if not request.user.is_authenticated:
            return HttpResponseForbidden()
        if not Message.objects.filter(
            attachment=path,
            conversation__participants=request.user,
        ).exists():
            raise Http404('Fichier introuvable.')
        return _file_response(path, private=True)

    raise Http404('Fichier introuvable.')
