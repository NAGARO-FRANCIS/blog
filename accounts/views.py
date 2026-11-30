# accounts/views.py
import hashlib
import secrets
import warnings
from PIL import Image, UnidentifiedImageError
from django.conf import settings
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core.paginator import Paginator
from django.db.models import Avg, Q, Sum
from django.contrib.auth.views import (
    PasswordChangeView as DjangoPasswordChangeView,
    PasswordResetConfirmView as DjangoPasswordResetConfirmView,
    PasswordResetView as DjangoPasswordResetView,
)
from django.contrib.sites.shortcuts import get_current_site
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.http import urlsafe_base64_encode, urlsafe_base64_decode
from django.utils.encoding import force_bytes, force_str
from django.utils.translation import gettext as _
from django.views.i18n import set_language as django_set_language
from .models import Profile, DocumentVerification, VerificationLog, ProfileVerification, Subscription
from .forms import SignUpForm, ProfessionalSignUpForm, AccountTypeForm, ProfileEditForm, IndividuRoleForm
from django.contrib import messages
import logging
from django.http import FileResponse, Http404, HttpResponseRedirect, JsonResponse
from .notification_service import notify_admins_of_registration, safe_send_mail

logger = logging.getLogger(__name__)


def set_account_language(request):
    response = django_set_language(request)
    language = request.POST.get('language')
    if (
        request.method == 'POST'
        and request.user.is_authenticated
        and language in dict(settings.LANGUAGES)
    ):
        profile = Profile.objects.get(user=request.user)
        profile.preferred_language = language
        profile.save(update_fields=['preferred_language'])
        response.delete_cookie(
            settings.LANGUAGE_COOKIE_NAME,
            path=settings.LANGUAGE_COOKIE_PATH,
            domain=settings.LANGUAGE_COOKIE_DOMAIN,
            samesite=settings.LANGUAGE_COOKIE_SAMESITE,
        )
    return response


def _professional_dashboard_data(user, account_type):
    from logement.models import AvisLogement, Logement, Paiement, Reservation

    today = timezone.localdate()
    logements = list(
        Logement.objects.filter(
            proprietaire=user,
            account_type=account_type,
        ).order_by('titre')
    )
    logement_ids = [logement.pk for logement in logements]
    reservations = Reservation.objects.filter(
        logement_id__in=logement_ids,
    )
    total_rooms = sum(logement.unites_totales for logement in logements)
    reserved_today = sum(
        logement.reserved_units_for_date(today) for logement in logements
    )
    available_today = sum(
        logement.available_units_for_date(today) for logement in logements
    )
    current_guests = reservations.filter(statut='checked_in').values_list(
        'client_user_id',
        'client_email',
    )
    active_clients = {
        ('email', email.lower()) if email else ('user', user_id)
        for user_id, email in current_guests
    }

    month_start = today.replace(day=1)
    if month_start.month == 12:
        next_month = month_start.replace(year=month_start.year + 1, month=1)
    else:
        next_month = month_start.replace(month=month_start.month + 1)
    monthly_payments = Paiement.objects.filter(
        reservation__logement_id__in=logement_ids,
        statut='completed',
    ).filter(
        Q(
            completed_at__date__gte=month_start,
            completed_at__date__lt=next_month,
        ) |
        Q(
            completed_at__isnull=True,
            created_at__date__gte=month_start,
            created_at__date__lt=next_month,
        )
    )
    reviews = AvisLogement.objects.filter(
        logement_id__in=logement_ids,
        est_visible=True,
        parent__isnull=True,
        note_logement__isnull=False,
    )

    return {
        'total_properties': len(logements),
        'total_rooms': total_rooms,
        'nb_reservations': reservations.count(),
        'nb_clients_actifs': len(active_clients),
        'taux_occupation': min(round(reserved_today * 100 / total_rooms, 1), 100) if total_rooms else 0,
        'revenu_mois': monthly_payments.aggregate(total=Sum('montant'))['total'] or 0,
        'note_moyenne': reviews.aggregate(average=Avg('note_logement'))['average'] or 0,
        'nb_avis': reviews.count(),
        'available_today': available_today,
        'recent_reservations': reservations.select_related(
            'logement',
            'client_user',
        ).prefetch_related('unites').order_by('-created_at')[:5],
    }


class PasswordResetView(DjangoPasswordResetView):
    """Enregistre l'email utilisé pour permettre un nouveau lien après 30 secondes."""

    def form_valid(self, form):
        email = form.cleaned_data['email']
        self.request.session['password_reset_email'] = email
        return super().form_valid(form)


class PasswordResetConfirmView(DjangoPasswordResetConfirmView):
    """Ensure the completion redirect uses the app namespace configured for this project."""

    def get_success_url(self):
        return reverse('accounts:password_reset_complete')


class PasswordChangeView(DjangoPasswordChangeView):
    """Ensure password-change redirects use the namespaced success URL."""

    def get_success_url(self):
        return reverse('accounts:password_change_done')


def send_sms(phone_number: str, message: str):
    """Envoie un SMS; le backend console est réservé au développement."""
    backend = getattr(settings, 'SMS_BACKEND', '')
    if backend in ('', 'console') and settings.DEBUG:
        logger.info(f"[SMS -> {phone_number}] {message}")
        print(f"[SMS -> {phone_number}] {message}")
        return True

    logger.error('Aucun fournisseur SMS de production n’est configuré; message non envoyé.')
    return False


def get_file_hash(file_obj):
    """Calcule le SHA256 d'un fichier pour l'anti-fraude"""
    sha256_hash = hashlib.sha256()
    for byte_block in iter(lambda: file_obj.read(4096), b""):
        sha256_hash.update(byte_block)
    file_obj.seek(0)  # Reset file pointer
    return sha256_hash.hexdigest()


def get_client_ip(request):
    """Récupère l'adresse IP du client"""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0]
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


def send_activation_email(request, user, subject='Activation de votre compte Coloc.ai'):
    """Create a time-limited activation token and send its link by email."""
    token = secrets.token_urlsafe(32)
    profile = user.profile
    profile.activation_token = token
    profile.activation_token_created_at = timezone.now()
    profile.save(update_fields=['activation_token', 'activation_token_created_at'])

    activation_path = reverse('accounts:activate_account', kwargs={
        'uidb64': urlsafe_base64_encode(force_bytes(user.pk)),
        'token': token,
    })
    activation_link = request.build_absolute_uri(activation_path)
    message = render_to_string('accounts/emails/activation_email.html', {
        'user': user,
        'activation_link': activation_link,
        'site_name': get_current_site(request).name,
    })
    if not settings.DEBUG and settings.EMAIL_BACKEND.endswith('console.EmailBackend'):
        logger.error('Le backend email console ne peut pas vérifier une adresse en production.')
        return False
    return safe_send_mail(
        subject,
        message,
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        html_message=message,
    ) == 1


def inscription(request):
    # Étape 1: Choisir le type de compte
    account_type_form = AccountTypeForm(request.POST or None)
    if request.method == 'POST' and 'account_type' in request.POST:
        if account_type_form.is_valid():
            account_type = account_type_form.cleaned_data['account_type']
            request.session['account_type'] = account_type
            
            # Rediriger vers le formulaire spécifique
            if account_type == 'individu':
                return redirect('accounts:inscription_individu')
            elif account_type == 'residence':
                return redirect('accounts:inscription_residence')
            elif account_type == 'hotel':
                return redirect('accounts:inscription_hotel')
    
    # Afficher le formulaire de choix du type de compte
    return render(request, 'accounts/inscription.html', {'account_type_form': account_type_form})


def inscription_individu(request):
    """Étape 1 : Choix du rôle pour les individus"""
    if request.session.get('account_type') != 'individu':
        return redirect('accounts:inscription')
    
    if request.method == 'POST':
        form = IndividuRoleForm(request.POST)
        if form.is_valid():
            role = form.cleaned_data['role']
            request.session['individu_role'] = role
            return redirect('accounts:inscription_individu_form')
    else:
        form = IndividuRoleForm()

    return render(request, 'accounts/inscription_individu_role.html', {'form': form})


def inscription_individu_form(request):
    """Étape 2 : Remplir le formulaire d'inscription pour les individus"""
    if request.session.get('account_type') != 'individu' or 'individu_role' not in request.session:
        return redirect('accounts:inscription')
    
    role = request.session['individu_role']
    
    if request.method == 'POST':
        form = SignUpForm(request.POST, request.FILES)
        if form.is_valid():
            # Save user as inactive and start phone verification flow
            user = form.save(commit=True)
            user.is_active = False
            user.save(update_fields=['is_active'])

            profile = user.profile
            profile.account_type = 'individu'
            profile.role = role
            profile.verification_status = 'pending'
            profile.save(update_fields=['account_type', 'role', 'verification_status'])

            # Générer un code SMS à 6 chiffres
            code = '{:06d}'.format(secrets.randbelow(1000000))
            profile.phone_verification_code = code
            profile.phone_verification_created_at = timezone.now()
            profile.save(update_fields=['phone_verification_code', 'phone_verification_created_at'])

            sms_sent = send_sms(profile.telephone, f"Votre code Coloc.ai : {code}")
            email_sent = send_activation_email(request, user)
            if not sms_sent or not email_sent:
                messages.error(
                    request,
                    _("Votre compte est en attente. La vérification nécessite un service SMS et email correctement configuré."),
                )

            client_ip = get_client_ip(request)
            role_label = dict(Profile.ROLE_CHOICES).get(role, role)
            VerificationLog.objects.create(
                profile=profile,
                action='created',
                details=f"Inscription (Individu - {role_label}) complétée. Code SMS envoyé au {profile.telephone}",
                ip_address=client_ip
            )
            notify_admins_of_registration(user)

            # Conserver l'utilisateur en attente dans la session
            request.session['pending_user_id'] = user.pk

            # Nettoyer la session temporaire
            if 'account_type' in request.session:
                del request.session['account_type']
            if 'individu_role' in request.session:
                del request.session['individu_role']

            return redirect('accounts:verify_phone')
    else:
        form = SignUpForm()

    context = {
        'form': form,
        'role': role,
        'role_label': dict(Profile.ROLE_CHOICES).get(role, role),
    }
    return render(request, 'accounts/inscription_individu_form.html', context)


def inscription_pending(request):
    """Page affichée après une inscription réussie mais avant activation du compte."""
    return render(request, 'accounts/inscription_pending.html')


def resend_activation(request):
    """Permet à l'utilisateur de demander le renvoi de l'email d'activation."""
    if request.method == 'POST':
        email = request.POST.get('email', '').strip()
        if not email:
            messages.error(request, _("Veuillez fournir une adresse email."))
            return redirect('accounts:inscription_pending')

        try:
            user = User.objects.get(email__iexact=email)
        except User.DoesNotExist:
            messages.error(request, _("Aucun compte trouvé pour cette adresse email."))
            return redirect('accounts:inscription_pending')

        if user.is_active:
            messages.info(request, _("Ce compte est déjà activé. Vous pouvez vous connecter."))
            return redirect('accounts:login')

        if send_activation_email(request, user, 'Activation de votre compte Coloc.ai - Renvoyé'):
            messages.success(request, _("Un nouvel email d'activation a été envoyé."))
        else:
            messages.error(request, _("L'email de vérification n'a pas pu être envoyé. Réessayez plus tard."))
        return redirect('accounts:inscription_pending')

    # GET -> afficher la page avec formulaire simple
    return render(request, 'accounts/inscription_pending.html')


def activate_account(request, uidb64, token):
    """Active un compte utilisateur à partir du lien envoyé par email."""
    try:
        uid = force_str(urlsafe_base64_decode(uidb64))
        user = User.objects.get(pk=uid)
    except (TypeError, ValueError, OverflowError, User.DoesNotExist):
        user = None

    if user is not None and user.profile.activation_token == token and user.profile.activation_token_created_at:
        if timezone.now() - user.profile.activation_token_created_at > timezone.timedelta(days=settings.ACCOUNT_ACTIVATION_DAYS):
            return render(request, 'accounts/activation_expired.html')

        profile = user.profile
        profile.email_verified = True
        profile.activation_token = ''
        profile.activation_token_created_at = None
        profile.save(update_fields=[
            'email_verified',
            'activation_token',
            'activation_token_created_at',
        ])
        user.is_active = profile.phone_verified
        user.save(update_fields=['is_active'])
        return render(request, 'accounts/activation_success.html', {
            'account_activated': user.is_active,
        })

    return render(request, 'accounts/activation_invalid.html')


def verify_phone(request):
    """Vérifier le code envoyé par SMS pour activer le compte."""
    pending_id = request.session.get('pending_user_id')
    if not pending_id:
        return redirect('accounts:inscription')

    try:
        user = User.objects.get(pk=pending_id)
    except User.DoesNotExist:
        messages.error(request, _("Compte introuvable."))
        return redirect('accounts:inscription')

    profile = user.profile

    if request.method == 'POST':
        code = ''.join(request.POST.get('code', '').split())
        if not code:
            messages.error(request, _("Veuillez saisir le code reçu par SMS."))
            return render(request, 'accounts/verify_phone.html', {
                'phone': profile.telephone,
                'debug_code': profile.phone_verification_code if settings.DEBUG else '',
            })

        if not code.isdigit() or len(code) != 6:
            messages.error(request, _("Le code doit contenir exactement 6 chiffres."))
            return render(request, 'accounts/verify_phone.html', {
                'phone': profile.telephone,
                'debug_code': profile.phone_verification_code if settings.DEBUG else '',
            })

        if not profile.phone_verification_created_at:
            messages.error(request, _("Aucun code valide n'a été généré. Demandez un nouveau code."))
            return redirect('accounts:inscription_pending')

        # Vérifier expiration (15 minutes)
        if timezone.now() - profile.phone_verification_created_at > timezone.timedelta(minutes=15):
            messages.error(request, _("Le code a expiré. Demandez un nouveau code."))
            return redirect('accounts:inscription_pending')

        if code == profile.phone_verification_code:
            profile.phone_verified = True
            profile.phone_verification_code = ''
            profile.phone_verification_created_at = None
            profile.save(update_fields=['phone_verified', 'phone_verification_code', 'phone_verification_created_at'])
            user.is_active = profile.email_verified
            user.save(update_fields=['is_active'])

            # Nettoyer la session
            if 'pending_user_id' in request.session:
                del request.session['pending_user_id']

            if user.is_active:
                login(request, user)
                messages.success(request, _("Votre numéro a été vérifié et votre compte activé."))
                destination = request.session.pop('pending_post_verification_redirect', 'accounts:dashboard')
                return redirect(destination)

            messages.success(
                request,
                _("Votre numéro a été vérifié. Confirmez aussi votre adresse email pour activer le compte."),
            )
            return redirect('accounts:inscription_pending')
        else:
            messages.error(request, _("Code invalide. Vérifiez et réessayez."))

    return render(request, 'accounts/verify_phone.html', {
        'phone': profile.telephone,
        'debug_code': profile.phone_verification_code if settings.DEBUG else '',
    })


def resend_phone_code(request):
    """Renvoyer le code SMS pour un compte en attente."""
    if request.method != 'POST':
        return redirect('accounts:inscription_pending')

    pending_id = request.session.get('pending_user_id')
    if pending_id:
        try:
            user = User.objects.select_related('profile').get(pk=pending_id)
            profile = user.profile
        except User.DoesNotExist:
            user = None
    else:
        user = None

    if user is None:
        phone = request.POST.get('phone', '').strip()
        if not phone:
            messages.error(request, _("Veuillez fournir un numéro de téléphone."))
            return redirect('accounts:inscription_pending')
        profiles = Profile.objects.select_related('user').filter(telephone=phone)
        profile = profiles.first()
        if profile is None:
            messages.error(request, _("Aucun compte trouvé pour ce numéro."))
            return redirect('accounts:inscription_pending')
        if profiles.exclude(pk=profile.pk).exists():
            messages.error(
                request,
                _("Plusieurs comptes sont associés à ce numéro. Pour votre sécurité, contactez l’assistance afin de vérifier votre compte."),
            )
            return redirect('accounts:inscription_pending')
        user = profile.user

    if user.is_active:
        messages.info(request, _("Le compte lié à ce numéro est déjà activé."))
        return redirect('accounts:login')

    if profile.phone_verified:
        messages.info(request, _("Votre numéro est déjà vérifié. Confirmez votre adresse email pour activer le compte."))
        return redirect('accounts:inscription_pending')

    code = '{:06d}'.format(secrets.randbelow(1000000))
    profile.phone_verification_code = code
    profile.phone_verification_created_at = timezone.now()
    profile.save(update_fields=['phone_verification_code', 'phone_verification_created_at'])

    if send_sms(profile.telephone, f"Votre nouveau code Coloc.ai : {code}"):
        messages.success(request, _("Un nouveau code a été envoyé par SMS."))
    else:
        messages.error(request, _("Le SMS n'a pas pu être envoyé. Réessayez plus tard."))
    # Si le compte est celui en attente, mettre à jour la session
    request.session['pending_user_id'] = user.pk
    return redirect('accounts:verify_phone')


def inscription_residence(request):
    """Formulaire d'inscription pour les gestionnaires de résidence"""
    if request.session.get('account_type') != 'residence':
        return redirect('accounts:inscription')
    
    if request.method == 'POST':
        form = ProfessionalSignUpForm(request.POST, request.FILES)
        if form.is_valid():
            user = form.save(establishment_type='residence')
            user.is_active = False
            user.save(update_fields=['is_active'])
            profile = user.profile
            profile.verification_status = 'pending'
            profile.phone_verification_code = '{:06d}'.format(secrets.randbelow(1000000))
            profile.phone_verification_created_at = timezone.now()
            profile.save(update_fields=[
                'verification_status', 'phone_verification_code', 'phone_verification_created_at'
            ])
            sms_sent = send_sms(profile.telephone, f"Votre code Coloc.ai : {profile.phone_verification_code}")
            email_sent = send_activation_email(request, user)
            if not sms_sent or not email_sent:
                messages.error(
                    request,
                    _("Votre compte est en attente. La vérification nécessite un service SMS et email correctement configuré."),
                )
            
            # Créer un log de vérification pour l'inscription
            client_ip = get_client_ip(request)
            VerificationLog.objects.create(
                profile=profile,
                action='created',
                details=f"Inscription (Résidence) complétée. Établissement: {form.cleaned_data['establishment_name']}",
                ip_address=client_ip
            )
            notify_admins_of_registration(user)
            
            # Supprimer le type de compte de la session
            if 'account_type' in request.session:
                del request.session['account_type']
            request.session['pending_user_id'] = user.pk
            request.session['pending_post_verification_redirect'] = 'accounts:verification_docs'
            return redirect('accounts:verify_phone')
    else:
        form = ProfessionalSignUpForm()

    return render(request, 'accounts/inscription_residence.html', {'form': form})


def inscription_hotel(request):
    """Formulaire d'inscription pour les gestionnaires d'hôtel"""
    if request.session.get('account_type') != 'hotel':
        return redirect('accounts:inscription')
    
    if request.method == 'POST':
        form = ProfessionalSignUpForm(request.POST, request.FILES)
        if form.is_valid():
            user = form.save(establishment_type='hotel')
            user.is_active = False
            user.save(update_fields=['is_active'])
            profile = user.profile
            profile.verification_status = 'pending'
            profile.phone_verification_code = '{:06d}'.format(secrets.randbelow(1000000))
            profile.phone_verification_created_at = timezone.now()
            profile.save(update_fields=[
                'verification_status', 'phone_verification_code', 'phone_verification_created_at'
            ])
            sms_sent = send_sms(profile.telephone, f"Votre code Coloc.ai : {profile.phone_verification_code}")
            email_sent = send_activation_email(request, user)
            if not sms_sent or not email_sent:
                messages.error(
                    request,
                    _("Votre compte est en attente. La vérification nécessite un service SMS et email correctement configuré."),
                )
            
            # Créer un log de vérification pour l'inscription
            client_ip = get_client_ip(request)
            VerificationLog.objects.create(
                profile=profile,
                action='created',
                details=f"Inscription (Hôtel) complétée. Établissement: {form.cleaned_data['establishment_name']}",
                ip_address=client_ip
            )
            notify_admins_of_registration(user)
            
            # Supprimer le type de compte de la session
            if 'account_type' in request.session:
                del request.session['account_type']
            request.session['pending_user_id'] = user.pk
            request.session['pending_post_verification_redirect'] = 'accounts:verification_docs'
            return redirect('accounts:verify_phone')
    else:
        form = ProfessionalSignUpForm()

    return render(request, 'accounts/inscription_hotel.html', {'form': form})


@login_required
def verification_docs(request):
    """Page de vérification des documents"""
    profile = request.user.profile
    required_document_types = {'id_front', 'id_back', 'selfie'}
    documents = profile.documents.filter(document_type__in=required_document_types)
    documents_by_type = {document.document_type: document for document in documents}
    document_statuses = {
        document.document_type: document.status
        for document in documents
    }
    all_required_documents_uploaded = set(document_statuses) == required_document_types
    professional_profile = profile._professional_profile()
    professional_account = profile.account_type in {'hotel', 'residence'}

    context = {
        'profile': profile,
        'documents': documents,
        'documents_by_type': documents_by_type,
        'document_statuses': document_statuses,
        'all_required_documents_uploaded': all_required_documents_uploaded,
        'has_rejected_identity_document': 'rejected' in document_statuses.values(),
        'professional_account': professional_account,
        'professional_establishment_verified': bool(
            professional_profile and professional_profile.is_verified
        ),
        'verification_status': profile.verification_status,
    }
    return render(request, 'accounts/verification_docs.html', context)


@login_required
@login_required
def verification_pending(request):
    """Show the submission confirmation once all required identity documents exist."""
    profile = request.user.profile
    has_rejected_document = profile.documents.filter(
        document_type__in=('id_front', 'id_back', 'selfie'),
        status='rejected',
    ).exists()

    if profile.verification_status == 'verified':
        return redirect('accounts:profil')
    if not profile.has_required_identity_documents or has_rejected_document:
        return redirect('accounts:verification_docs')

    return render(request, 'accounts/verification_pending.html', {'profile': profile})


@login_required
def identity_document_file(request, document_type):
    """Serve a user's own identity image without exposing private media URLs."""
    document = get_object_or_404(
        DocumentVerification,
        profile=request.user.profile,
        document_type=document_type,
        document_type__in=('id_front', 'id_back', 'selfie'),
    )
    file_handle = document.document_file.open('rb')
    try:
        with Image.open(file_handle) as image:
            content_type = {
                'JPEG': 'image/jpeg',
                'PNG': 'image/png',
                'GIF': 'image/gif',
            }.get(image.format)
    except (Image.DecompressionBombError, OSError, UnidentifiedImageError) as error:
        file_handle.close()
        raise Http404('Fichier de vérification illisible.') from error

    if not content_type:
        file_handle.close()
        raise Http404('Format de document non pris en charge.')

    file_handle.seek(0)
    response = FileResponse(file_handle, content_type=content_type)
    response['X-Content-Type-Options'] = 'nosniff'
    response['Cache-Control'] = 'private, no-store'
    return response


def verify_profile(request, user_id):
    """Permet à un utilisateur de vérifier un autre profil."""
    target_user = User.objects.filter(pk=user_id).first()
    if not target_user or target_user == request.user:
        messages.error(request, _('Impossible de vérifier ce profil.'))
        return redirect('accounts:profil')

    target_profile = target_user.profile
    ProfileVerification.objects.get_or_create(verifier=request.user, verified_profile=target_profile)
    messages.success(
        request,
        _('Vous avez vérifié le profil de %(name)s.') % {
            'name': target_user.get_full_name() or target_user.username,
        },
    )
    return redirect('accounts:profil')


@login_required
def upload_document(request):
    """Upload un document pour vérification manuelle par un administrateur."""
    if request.method != 'POST':
        return redirect('accounts:verification_docs')

    is_ajax_request = request.headers.get('x-requested-with') == 'XMLHttpRequest'

    def upload_response(message, success=False, status=400, redirect_url=None):
        if is_ajax_request:
            response_data = {'success': success, 'message': str(message)}
            if redirect_url:
                response_data['redirect_url'] = redirect_url
            return JsonResponse(response_data, status=200 if success else status)
        if success:
            messages.success(request, message)
        else:
            messages.error(request, message)
        return redirect(redirect_url or 'accounts:verification_docs')
    
    profile = request.user.profile
    document_type = request.POST.get('document_type')
    document_file = request.FILES.get('document_file')
    
    if not document_type or not document_file:
        return upload_response(_('Choisissez un type de document et un fichier.'))

    allowed_document_types = {choice[0] for choice in DocumentVerification.DOCUMENT_TYPE_CHOICES}
    if document_type not in allowed_document_types:
        return upload_response(_('Type de document non valide.'))
    
    if document_file.size > 5 * 1024 * 1024:
        return upload_response(_('Le fichier dépasse la taille maximale de 5 Mo.'))

    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error', Image.DecompressionBombWarning)
            with Image.open(document_file) as uploaded_image:
                if uploaded_image.format not in {'JPEG', 'PNG', 'GIF'}:
                    return upload_response(
                        _('Format de fichier invalide. Utilisez une image JPG, PNG ou GIF.')
                    )
                if uploaded_image.width * uploaded_image.height > 25_000_000:
                    return upload_response(
                        _('Les dimensions de l’image dépassent la limite autorisée.')
                    )
                uploaded_image.verify()
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        return upload_response(_('Le fichier envoyé n’est pas une image valide.'))

    document_file.seek(0)
    # Calculer le hash du fichier
    file_hash = get_file_hash(document_file)
    
    # Autoriser le remplacement d'une pièce par son propre propriétaire.
    # La détection de réutilisation ne doit considérer que les autres comptes.
    duplicate_submission = (
        DocumentVerification.objects
        .filter(file_hash=file_hash)
        .exclude(profile=profile)
        .first()
    )
    if duplicate_submission:
        VerificationLog.objects.create(
            profile=profile,
            action='document_uploaded',
            details=(
                f"Fichier potentiellement réutilisé - Type: {document_type}; "
                f"profil initial: {duplicate_submission.profile_id}"
            ),
            ip_address=get_client_ip(request)
        )
    
    # Créer ou mettre à jour le document
    doc, created = DocumentVerification.objects.get_or_create(
        profile=profile,
        document_type=document_type
    )
    doc.document_file = document_file
    doc.file_hash = file_hash
    doc.status = 'pending'
    doc.ip_address = get_client_ip(request)
    doc.user_agent = request.META.get('HTTP_USER_AGENT', '')
    doc.verified_by = None
    doc.verified_at = None
    doc.rejection_reason = ''
    doc.save(update_fields=[
        'document_file', 'file_hash', 'status', 'ip_address', 'user_agent',
        'verified_by', 'verified_at', 'rejection_reason',
    ])

    profile.verification_status = 'pending'
    profile.verified = False
    profile.verification_date = None
    profile.save(update_fields=['verification_status', 'verified', 'verification_date'])
    
    # Créer un log
    VerificationLog.objects.create(
        profile=profile,
        action='document_uploaded',
        details=f"Document téléchargé, en attente de vérification manuelle - Type: {document_type}",
        ip_address=get_client_ip(request)
    )
    return upload_response(
        _(
            'Vos trois documents sont transmis pour analyse. Vous recevrez une notification dès que les résultats seront disponibles.'
            if profile.has_required_identity_documents
            else 'Document reçu. Continuez à déposer les pièces manquantes; la vérification commencera lorsque le dossier sera complet.'
        ),
        success=True,
        redirect_url=(
            reverse('accounts:verification_pending')
            if profile.has_required_identity_documents
            else reverse('accounts:verification_docs')
        ),
    )


@login_required
@login_required
@login_required
def dashboard(request):
    """Redirection vers le dashboard approprié selon le type de compte"""
    if request.user.is_staff:
        return redirect('adminpanel:dashboard')

    from logement.access import get_establishment_access

    _, establishment_role = get_establishment_access(request.user)
    if establishment_role in ('gerant', 'receptionniste'):
        return redirect('logement:mes_reservations')

    try:
        profile = request.user.profile
        account_type = profile.account_type
        
        if account_type == 'individu':
            return redirect('accounts:dashboard_individu')
        elif account_type == 'residence':
            return redirect('accounts:dashboard_residence')
        elif account_type == 'hotel':
            return redirect('accounts:dashboard_hotel')
        else:
            # Par défaut, rediriger vers le profil
            return redirect('accounts:profil')
    except Exception as e:
        # Si pas de profil, rediriger vers le profil
        return redirect('accounts:profil')


@login_required
def dashboard_individu(request):
    """Dashboard pour les utilisateurs individuels"""
    profile = request.user.profile
    
    # Vérifier que l'utilisateur est bien un individu
    if profile.account_type != 'individu':
        return redirect('accounts:dashboard')
    
    # Récupérer les statistiques
    try:
        nb_logements_favoris = request.user.favoris.count()
    except Exception:
        nb_logements_favoris = 0
    
    try:
        nb_messages_non_lus = request.user.conversations.count()
    except Exception:
        nb_messages_non_lus = 0
    
    # Récupérer les annonces de l'utilisateur, y compris pour les profils tourist/locataire
    try:
        from logement.models import Logement
        mes_annonces = Logement.objects.filter(proprietaire=request.user).prefetch_related('photos').order_by('-created_at')[:5]
    except Exception:
        mes_annonces = []
    
    context = {
        'profile': profile,
        'nb_logements_favoris': nb_logements_favoris,
        'nb_messages_non_lus': nb_messages_non_lus,
        'mes_annonces': mes_annonces,
    }
    return render(request, 'accounts/dashboard_individu.html', context)


@login_required
def dashboard_residence(request):
    """Dashboard pour les gestionnaires de résidence"""
    profile = request.user.profile
    
    # Vérifier que l'utilisateur est gestionnaire de résidence
    if profile.account_type != 'residence':
        return redirect('accounts:dashboard')
    
    prof_profile = profile._professional_profile()
    dashboard_data = _professional_dashboard_data(request.user, 'residence')
    context = {
        'profile': profile,
        'prof_profile': prof_profile,
        'nb_logements': dashboard_data['total_properties'],
        **dashboard_data,
    }
    context['logements_disponibles'] = dashboard_data['available_today']
    return render(request, 'accounts/dashboard_residence.html', context)


@login_required
def dashboard_hotel(request):
    """Dashboard pour les gestionnaires d'hôtel"""
    profile = request.user.profile
    
    # Vérifier que l'utilisateur est gestionnaire d'hôtel
    if profile.account_type != 'hotel':
        return redirect('accounts:dashboard')
    
    prof_profile = profile._professional_profile()
    dashboard_data = _professional_dashboard_data(request.user, 'hotel')
    context = {
        'profile': profile,
        'prof_profile': prof_profile,
        'nb_chambres': dashboard_data['total_rooms'],
        'chambres_disponibles': dashboard_data['available_today'],
        **dashboard_data,
    }
    return render(request, 'accounts/dashboard_hotel.html', context)


@login_required
def profil(request):
    """Affiche le profil de l'utilisateur connecté."""
    profile, created = Profile.objects.get_or_create(user=request.user)

    # Compteurs
    try:
        nb_annonces = request.user.logements.count()
    except Exception:
        nb_annonces = 0

    try:
        nb_favoris = request.user.favoris.count()
    except Exception:
        nb_favoris = 0

    try:
        nb_messages = request.user.messages_envoyes.count()
    except Exception:
        nb_messages = 0

    current_user_has_verified_profile = False
    if request.user.is_authenticated:
        current_user_has_verified_profile = profile.has_verified_by(request.user)

    context = {
        'profile': profile,
        'publication_block_reason': profile.publication_block_reason,
        'nb_annonces': nb_annonces,
        'nb_favoris': nb_favoris,
        'nb_messages': nb_messages,
        'current_user_has_verified_profile': current_user_has_verified_profile,
        'viewed_user': request.user,
        'is_following': False,
        'subscriber_count': 0,
    }
    return render(request, 'accounts/profil.html', context)


@login_required
def account_settings(request):
    return render(request, 'accounts/settings.html')


@login_required
def profil_user(request, user_id):
    """Affiche le profil d'un autre utilisateur avec un bouton d'abonnement visible."""
    if request.user.id == user_id:
        return redirect('accounts:profil')

    target_user = get_object_or_404(User, pk=user_id)
    profile, created = Profile.objects.get_or_create(user=target_user)

    try:
        nb_annonces = target_user.logements.count()
    except Exception:
        nb_annonces = 0

    try:
        nb_favoris = target_user.favoris.count()
    except Exception:
        nb_favoris = 0

    try:
        nb_messages = target_user.messages_envoyes.count()
    except Exception:
        nb_messages = 0

    current_user_has_verified_profile = profile.has_verified_by(request.user)
    is_following = Subscription.objects.filter(
        subscriber=request.user,
        creator=target_user,
        is_active=True
    ).exists()
    subscriber_count = Subscription.objects.filter(creator=target_user, is_active=True).count()

    context = {
        'profile': profile,
        'publication_block_reason': profile.publication_block_reason,
        'nb_annonces': nb_annonces,
        'nb_favoris': nb_favoris,
        'nb_messages': nb_messages,
        'current_user_has_verified_profile': current_user_has_verified_profile,
        'viewed_user': target_user,
        'is_following': is_following,
        'subscriber_count': subscriber_count,
    }
    return render(request, 'accounts/profil.html', context)


@login_required
def rechercher_profils(request):
    query = request.GET.get('q', '').strip()[:100]
    profiles = Profile.objects.select_related('user', 'professional_profile').filter(
        user__is_active=True,
    ).exclude(user=request.user)

    if query:
        profiles = profiles.filter(
            Q(user__first_name__icontains=query)
            | Q(user__last_name__icontains=query)
            | Q(user__username__icontains=query)
            | Q(ville__icontains=query)
            | Q(profession__icontains=query)
            | Q(role__icontains=query)
            | Q(account_type__icontains=query)
            | Q(professional_profile__establishment_name__icontains=query)
            | Q(professional_profile__establishment_city__icontains=query)
        )

    page_obj = Paginator(profiles.order_by('-date_creation'), 20).get_page(request.GET.get('page'))
    return render(request, 'accounts/rechercher_profils.html', {
        'query': query,
        'page_obj': page_obj,
        'profiles': page_obj.object_list,
    })


@login_required
def edit_profil(request):
    profile, created = Profile.objects.get_or_create(user=request.user)

    if request.method == 'POST':
        form = ProfileEditForm(request.POST, request.FILES, instance=profile, user=request.user)
        if form.is_valid():
            form.save()
            return redirect('accounts:profil')
    else:
        form = ProfileEditForm(instance=profile, user=request.user)

    return render(request, 'accounts/edit_profil.html', {'form': form, 'profile': profile})