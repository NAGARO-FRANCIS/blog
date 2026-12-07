import hashlib
import importlib
import io
import json
import os
import re
from smtplib import SMTPException
import tempfile
from unittest import mock
from datetime import date, timedelta

from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ValidationError
from django.core import mail
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from PIL import Image

from .forms import ProfileEditForm, SignUpForm
from .models import (
    DocumentVerification,
    Notification,
    Profile,
    ProfessionalProfile,
    ProfileVerification,
    Subscription,
    VerificationLog,
)
from .notification_service import notify_user
from .views import get_file_hash
from .sms import normalize_phone_number, send_sms
from logement.models import Etablissement


class AccountSecurityMiddlewareTests(TestCase):
    def setUp(self):
        cache.clear()

        def tearDown(self):
            cache.clear()
    @override_settings(ACCOUNT_RATE_LIMITS={'login': (2, 60), 'signup': (2, 60)})
    def test_login_and_signup_posts_are_rate_limited(self):
        # 1. Vérifier la limitation des tentatives de connexion
        login_url = reverse('accounts:login')

        for _ in range(2):
            response = self.client.post(login_url, {})
            self.assertEqual(response.status_code, 200)

        limited_login = self.client.post(login_url, {})
        self.assertEqual(limited_login.status_code, 429)
        self.assertEqual(limited_login['Retry-After'], '60')

        # 2. Vérifier que les étapes intermédiaires d'inscription
        # ne consomment pas les tentatives autorisées.
        signup_url = reverse('accounts:inscription')

        for _ in range(3):
            response = self.client.post(signup_url, {})
            self.assertEqual(response.status_code, 200)

        # 3. Vérifier la limitation sur le formulaire final.
        signup_final_url = '/accounts/inscription/individu/formulaire/'

        for _ in range(2):
            response = self.client.post(signup_final_url, {})
            self.assertEqual(response.status_code, 302)

        # 4. La troisième tentative doit être bloquée.
        limited_signup = self.client.post(signup_final_url, {})
        self.assertEqual(limited_signup.status_code, 429)
        self.assertEqual(limited_signup['Retry-After'], '60')


    def test_login_form_is_protected_by_csrf_and_security_headers_are_set(self):
        csrf_client = Client(enforce_csrf_checks=True)
        response = csrf_client.get(reverse('accounts:login'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(response['Referrer-Policy'], 'strict-origin-when-cross-origin')
        self.assertEqual(response['Cross-Origin-Opener-Policy'], 'same-origin')
        self.assertEqual(
            csrf_client.post(reverse('accounts:login'), {}).status_code,
            403,
        )

    @override_settings(ACCOUNT_RATE_LIMITS={
        'login': (10, 60),
        'signup': (10, 60),
        'email_verification': (2, 60),
        'email_verification_resend': (3, 60),
    })
    def test_email_verification_code_attempts_are_rate_limited(self):
        verification_url = reverse('accounts:verify_activation_code')

        for _ in range(2):
            response = self.client.post(verification_url, {'code': '000000'})
            self.assertEqual(response.status_code, 302)

        limited_response = self.client.post(
            verification_url,
            {'code': '000000'},
        )

        self.assertEqual(limited_response.status_code, 429)
        self.assertEqual(limited_response['Retry-After'], '60')


class ProfileEditFormTests(TestCase):
    def test_profile_edit_page_renders_for_authenticated_user(self):
        user = User.objects.create_user(
            username='profile_edit_test',
            email='profile.edit@example.com',
            password='StrongPassword123!',
        )
        self.client.force_login(user)

        response = self.client.get(reverse('accounts:edit_profil'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'profile.edit@example.com')

    def test_profile_email_can_remain_unchanged(self):
        user = User.objects.create_user(
            username='profile_email_unchanged',
            email='profile.unchanged@example.com',
            password='StrongPassword123!',
        )

        form = ProfileEditForm(
            data={
                'first_name': 'Test',
                'last_name': 'User',
                'email': user.email,
                'telephone': '+22501020304',
                'ville': 'Abidjan',
                'profession': 'Développeur',
            },
            instance=user.profile,
            user=user,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_profile_email_rejects_another_users_email(self):
        user = User.objects.create_user(
            username='profile_email_owner',
            email='profile.owner@example.com',
            password='StrongPassword123!',
        )
        other_user = User.objects.create_user(
            username='profile_email_other',
            email='profile.other@example.com',
            password='StrongPassword123!',
        )

        form = ProfileEditForm(
            data={
                'first_name': 'Test',
                'last_name': 'User',
                'email': other_user.email,
                'telephone': '+22501020304',
                'ville': 'Abidjan',
                'profession': 'Développeur',
            },
            instance=user.profile,
            user=user,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('email', form.errors)


class AccountSettingsPageTests(TestCase):
    def test_settings_page_links_to_real_account_controls(self):
        user = User.objects.create_user(
            username='account_settings_test',
            email='account.settings@example.com',
            password='StrongPassword123!',
        )
        self.client.force_login(user)

        response = self.client.get(reverse('accounts:settings'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('accounts:edit_profil'))
        self.assertContains(response, reverse('accounts:password_change'))
        self.assertContains(response, reverse('set_language'))
        self.assertContains(response, 'account.settings@example.com')

    def test_settings_page_requires_authentication(self):
        response = self.client.get(reverse('accounts:settings'))

        self.assertRedirects(
            response,
            f'{reverse("accounts:login")}?next={reverse("accounts:settings")}',
        )


class ProfilePersistenceTests(TestCase):
    def test_saving_user_does_not_overwrite_profile_changes_from_a_stale_instance(self):
        user = User.objects.create_user(
            username='profile_persistence_test',
            password='StrongPassword123!',
        )
        stale_profile = user.profile
        current_profile = Profile.objects.get(user=user)
        current_profile.verified = True
        current_profile.verification_status = 'verified'
        current_profile.save(update_fields=['verified', 'verification_status'])

        user.last_login = timezone.now()
        user.save(update_fields=['last_login'])

        current_profile.refresh_from_db()
        self.assertTrue(current_profile.verified)
        self.assertEqual(current_profile.verification_status, 'verified')
        self.assertFalse(stale_profile.verified)


class PublicLanguageSelectionTests(TestCase):
    def test_anonymous_visitor_can_select_english_from_the_public_header(self):
        response = self.client.get(reverse('accounts:login'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="language-select"')
        self.assertContains(response, '<option value="en"')

    def test_anonymous_visitor_language_change_returns_to_current_page(self):
        response = self.client.post(
            reverse('set_language'),
            {'language': 'en', 'next': reverse('accounts:login')},
        )

        self.assertRedirects(response, reverse('accounts:login'))
        self.assertEqual(response.cookies['django_language'].value, 'en')

    def test_authenticated_language_preference_is_saved_and_isolated_per_account(self):
        english_user = User.objects.create_user(
            username='english_language_user',
            password='StrongPassword123!',
        )
        french_user = User.objects.create_user(
            username='french_language_user',
            password='StrongPassword123!',
        )
        english_client = Client()
        english_client.force_login(english_user)
        language_response = english_client.post(
            reverse('set_language'),
            {'language': 'en', 'next': reverse('accounts:login')},
        )

        self.assertEqual(language_response.cookies['django_language']['max-age'], 0)
        english_user.profile.refresh_from_db()
        self.assertEqual(english_user.profile.preferred_language, 'en')

        french_client = Client()
        french_client.force_login(french_user)
        english_response = english_client.get(reverse('accounts:login'))
        french_response = french_client.get(reverse('accounts:login'))

        self.assertEqual(english_response['Content-Language'], 'en')
        self.assertEqual(french_response['Content-Language'], 'fr')


class AccountActivationTests(TestCase):
    def setUp(self):
        super().setUp()
        # Isoler les compteurs anti-abus entre les tests.
        cache.clear()

    def test_signup_birth_date_is_limited_to_today(self):
        form = SignUpForm()
        birth_date_field = form.fields['date_naissance']
        today = timezone.localdate()

        self.assertEqual(birth_date_field.widget.attrs['max'], today.isoformat())
        self.assertEqual(birth_date_field.clean(today), today)
        with self.assertRaises(ValidationError):
            birth_date_field.clean(today + timedelta(days=1))

    @override_settings(
        DEBUG=True,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    @mock.patch('accounts.notification_service.send_sms')
    def test_individual_signup_creates_inactive_user_and_sends_activation_email(self, send_sms_mock):
        administrator = User.objects.create_user(
            username='signup_admin',
            email='admin@example.com',
            password='StrongPassword123!',
            is_staff=True,
        )
        session = self.client.session
        session['account_type'] = 'individu'
        session['individu_role'] = 'touriste'
        session.save()

        image_bytes = io.BytesIO()
        Image.new('RGB', (10, 10), (80, 120, 160)).save(image_bytes, format='JPEG')

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(reverse('accounts:inscription_individu_form'), {
                'first_name': 'Nagaro',
                'last_name': 'Touriste',
                'email': 'nagaro@example.com',
                'username': 'nagaro_touriste',
                'telephone': '+22501020304',
                'ville': 'Abidjan',
                'quartier': 'Plateaux',
                'date_naissance': '1990-01-01',
                'sexe': 'M',
                'profession': 'Développeur',
                'photo_profil': SimpleUploadedFile(
                    'touriste.jpg',
                    image_bytes.getvalue(),
                    content_type='image/jpeg',
                ),
                'type_piece_identite': 'cni',
                'numero_piece_identite': 'CI123456789',
                'password1': 'StrongPassword123!',
                'password2': 'StrongPassword123!',
            })

        self.assertEqual(response.status_code, 302)
        self.assertFalse(response.wsgi_request.user.is_authenticated)
        self.assertEqual(len(mail.outbox), 2)
        self.assertRegex(mail.outbox[0].body, r'(?<!\d)\d{6}(?!\d)')
        self.assertIn('nouvelle inscription', mail.outbox[1].subject.lower())
        created_user = User.objects.get(username='nagaro_touriste')
        self.assertFalse(created_user.is_active)
        self.assertFalse(created_user.profile.email_verified)
        self.assertEqual(
            self.client.session['pending_user_id'],
            created_user.pk,
        )
        send_sms_mock.assert_not_called()
        notification = Notification.objects.get(
            recipient=administrator,
            notification_type='system',
            title='Nouvelle inscription',
        )
        self.assertIn('Nagaro Touriste', notification.message)
        self.assertIn('Touriste', notification.message)
        self.assertEqual(
            created_user.profile.telephone,
            '+22501020304',
        )

        self.assertTrue(
            created_user.profile.photo_profil.name
        )

    @override_settings(
        DEBUG=True,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    @mock.patch('accounts.notification_service.send_sms')
    def test_professional_signup_sends_activation_email(self, send_sms_mock):
        administrator = User.objects.create_user(
            username='professional_signup_admin',
            email='professional-admin@example.com',
            password='StrongPassword123!',
            is_staff=True,
        )
        image_bytes = io.BytesIO()
        Image.new('RGB', (10, 10), (80, 120, 160)).save(image_bytes, format='JPEG')
        session = self.client.session
        session['account_type'] = 'hotel'
        session.save()

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse('accounts:inscription_hotel'),
                {
                    'first_name': 'Gestionnaire',
                    'last_name': 'Test',
                    'email': 'hotel.manager@example.com',
                    'username': 'hotel_manager_test',
                    'telephone': '+2250701020304',
                    'password1': 'StrongPassword123!',
                    'password2': 'StrongPassword123!',
                    'photo_profil': SimpleUploadedFile(
                        'manager.jpg',
                        image_bytes.getvalue(),
                        content_type='image/jpeg',
                    ),
                    'establishment_name': 'Hôtel test',
                    'siret_or_rccm': 'CI-HOTEL-TEST-1',
                    'legal_phone': '+2250705060708',
                    'establishment_address': 'Plateaux',
                    'establishment_city': 'Abidjan',
                    'number_of_rooms': '5',
                    'type_piece_identite': 'cni',
                    'numero_piece_identite': 'CI-HOTEL-ID-1',
                    'legal_document': SimpleUploadedFile(
                        'legal.pdf',
                        b'%PDF-1.4 test document',
                        content_type='application/pdf',
                    ),
                    'establishment_photo': SimpleUploadedFile(
                        'hotel.jpg',
                        image_bytes.getvalue(),
                        content_type='image/jpeg',
                    ),
                },
            )

        self.assertEqual(response.status_code, 302)
        hotel_owner = User.objects.get(username='hotel_manager_test')
        self.assertEqual(hotel_owner.profile.telephone, '+2250701020304')
        self.assertTrue(hotel_owner.profile.photo_profil.name)
        self.assertTrue(hotel_owner.profile.professional_profile.establishment_photo.name)
        etablissement = Etablissement.objects.get(proprietaire=hotel_owner)
        self.assertEqual(etablissement.nom, 'Hôtel test')
        self.assertEqual(etablissement.type_etablissement, 'hotel')
        self.assertEqual(etablissement.ville, 'Abidjan')
        notification = Notification.objects.get(
            recipient=administrator,
            notification_type='system',
            title='Nouvelle inscription',
        )
        self.assertIn('Hôtel test', notification.message)
        self.assertTrue(any('nouvelle inscription' in message.subject.lower() for message in mail.outbox))
        activation_email = next(
            message for message in mail.outbox
            if 'vérification' in message.subject.lower()
        )
        self.assertRegex(activation_email.body, r'(?<!\d)\d{6}(?!\d)')
        self.assertFalse(hotel_owner.is_active)
        self.assertFalse(hotel_owner.profile.email_verified)
        send_sms_mock.assert_not_called()

    @override_settings(
        DEBUG=True,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    @mock.patch('accounts.notification_service.send_sms')
    def test_residence_signup_notifies_administrator(self, send_sms_mock):
        administrator = User.objects.create_user(
            username='residence_signup_admin',
            email='residence-admin@example.com',
            password='StrongPassword123!',
            is_staff=True,
        )
        image_bytes = io.BytesIO()
        Image.new('RGB', (10, 10), (80, 120, 160)).save(image_bytes, format='JPEG')
        session = self.client.session
        session['account_type'] = 'residence'
        session.save()

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse('accounts:inscription_residence'),
                {
                    'first_name': 'Gestionnaire',
                    'last_name': 'Residence',
                    'email': 'residence.manager@example.com',
                    'username': 'residence_manager_test',
                    'telephone': '+2250701020305',
                    'password1': 'StrongPassword123!',
                    'password2': 'StrongPassword123!',
                    'photo_profil': SimpleUploadedFile(
                        'manager-residence.jpg',
                        image_bytes.getvalue(),
                        content_type='image/jpeg',
                    ),
                    'establishment_name': 'Résidence test',
                    'siret_or_rccm': 'CI-RESIDENCE-TEST-1',
                    'legal_phone': '+2250705060709',
                    'establishment_address': 'Cocody',
                    'establishment_city': 'Abidjan',
                    'number_of_rooms': '5',
                    'type_piece_identite': 'cni',
                    'numero_piece_identite': 'CI-RESIDENCE-ID-1',
                    'legal_document': SimpleUploadedFile(
                        'legal.pdf',
                        b'%PDF-1.4 test document',
                        content_type='application/pdf',
                    ),
                    'establishment_photo': SimpleUploadedFile(
                        'residence.jpg',
                        image_bytes.getvalue(),
                        content_type='image/jpeg',
                    ),
                },
            )

        self.assertEqual(response.status_code, 302)
        residence_owner = User.objects.get(username='residence_manager_test')
        self.assertTrue(residence_owner.profile.photo_profil.name)
        self.assertTrue(residence_owner.profile.professional_profile.establishment_photo.name)
        notification = Notification.objects.get(
            recipient=administrator,
            notification_type='system',
            title='Nouvelle inscription',
        )
        self.assertIn('Résidence test', notification.message)
        self.assertTrue(any('nouvelle inscription' in message.subject.lower() for message in mail.outbox))
        activation_email = next(
            message for message in mail.outbox
            if 'vérification' in message.subject.lower()
        )
        self.assertRegex(activation_email.body, r'(?<!\d)\d{6}(?!\d)')
        self.assertFalse(residence_owner.is_active)
        self.assertFalse(residence_owner.profile.email_verified)
        send_sms_mock.assert_not_called()

    def test_smtp_backend_is_used_when_smtp_env_is_configured(self):
        with mock.patch.dict(os.environ, {
            'EMAIL_BACKEND': '',
            'EMAIL_HOST': 'smtp.gmail.com',
            'EMAIL_HOST_USER': 'user@example.com',
            'EMAIL_HOST_PASSWORD': ' abcd efgh ijkl mnop ',
            'EMAIL_PORT': '587',
            'EMAIL_USE_TLS': 'True',
            'DEFAULT_FROM_EMAIL': 'user@example.com',
        }, clear=False):
            settings_module = importlib.import_module('ivoire.settings')
            reloaded_settings = importlib.reload(settings_module)

        self.assertEqual(
            reloaded_settings.EMAIL_BACKEND,
            'django.core.mail.backends.smtp.EmailBackend'
        )
        self.assertEqual(reloaded_settings.EMAIL_HOST_PASSWORD, 'abcdefghijklmnop')

    def test_notification_smtp_errors_are_not_silenced(self):
        recipient = User.objects.create_user(
            username='email_error_test',
            email='email.error@example.com',
            password='StrongPassword123!',
        )

        with mock.patch(
            'accounts.notification_service.send_mail',
            side_effect=SMTPException('SMTP authentication failed'),
        ):
            notification = notify_user(
                recipient,
                'system',
                'Test',
                'Test message',
                email_subject='Test email',
            )
            self.assertIsNotNone(notification)

    def test_password_reset_done_page_shows_resend_button_after_submit(self):
        user = User.objects.create_user(
            username='reset_test',
            email='reset.test@example.com',
            password='StrongPassword123!'
        )

        response = self.client.post(reverse('accounts:password_reset'), {'email': user.email}, follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.session['password_reset_email'], user.email)
        self.assertContains(response, 'Recevoir un nouveau lien')

    def test_password_reset_confirm_redirects_to_complete_page(self):
        user = User.objects.create_user(
            username='reset_confirm_test',
            email='reset.confirm@example.com',
            password='StrongPassword123!'
        )
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)

        initial_response = self.client.get(
            reverse('accounts:password_reset_confirm', kwargs={'uidb64': uidb64, 'token': token}),
            follow=True,
        )
        self.assertEqual(initial_response.status_code, 200)

        response = self.client.post(
            reverse(
                'accounts:password_reset_confirm',
                kwargs={'uidb64': uidb64, 'token': 'set-password'},
            ),
            {'new_password1': 'NewStrongPassword456!', 'new_password2': 'NewStrongPassword456!'},
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertRedirects(response, reverse('accounts:password_reset_complete'))
        user.refresh_from_db()
        self.assertTrue(user.check_password('NewStrongPassword456!'))
        self.assertTrue(self.client.login(
            username=user.email,
            password='NewStrongPassword456!',
        ))
        self.assertIsNotNone(authenticate(
            username=user.username.upper(),
            password='NewStrongPassword456!',
        ))

    def test_profile_page_renders_with_verification_state(self):
        viewer = User.objects.create_user(
            username='viewer_test',
            email='viewer.test@example.com',
            password='StrongPassword123!'
        )
        target_user = User.objects.create_user(
            username='target_test',
            email='target.test@example.com',
            password='StrongPassword123!'
        )

        ProfileVerification.objects.create(verifier=viewer, verified_profile=target_user.profile)

        self.client.force_login(viewer)
        response = self.client.get(reverse('accounts:profil'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'vérification')

    def test_verified_professional_profile_does_not_claim_publication_is_allowed_before_establishment_review(self):
        user = User.objects.create_user(
            username='verified_residence_profile',
            email='verified.residence.profile@example.com',
            password='StrongPassword123!',
        )
        profile = user.profile
        profile.account_type = 'residence'
        profile.verified = True
        profile.verification_status = 'verified'
        profile.save(update_fields=['account_type', 'verified', 'verification_status'])
        ProfessionalProfile.objects.create(
            profile=profile,
            establishment_type='residence',
            establishment_name='Résidence test',
            siret_or_rccm='CI-TEST-VERIFIED-RESIDENCE',
            legal_representative='Responsable test',
            legal_phone='+22501020304',
            establishment_address='Adresse test',
            establishment_city='Abidjan',
            number_of_rooms=1,
            legal_document='legal/test.pdf',
            establishment_photo='facade/test.jpg',
        )
        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file='identity.jpg',
                status='verified',
            )
        self.client.force_login(user)

        response = self.client.get(reverse('accounts:profil'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Identité vérifiée — publication indisponible')
        self.assertContains(response, 'Vos pièces d’établissement sont en attente')
        self.assertContains(response, 'La vérification de l’identité ne valide pas automatiquement')
        self.assertContains(response, reverse('accounts:verification_docs'))
        self.assertNotContains(response, 'Vous pouvez publier des annonces sans restriction')

        professional_profile = profile.professional_profile
        professional_profile.is_verified = True
        professional_profile.save(update_fields=['is_verified'])
        response = self.client.get(reverse('accounts:profil'))

        self.assertContains(response, 'Vous pouvez publier des annonces sans restriction')

    def test_residence_dashboard_renders_without_professional_profile(self):
        from logement.models import Logement

        user = User.objects.create_user(
            username='residence_without_professional_profile',
            email='residence.dashboard@example.com',
            password='StrongPassword123!',
        )
        user.profile.account_type = 'residence'
        user.profile.save(update_fields=['account_type'])
        listing = Logement.objects.create(
            titre='Résidence affichée sur le dashboard',
            description='Description test',
            ville='Abidjan',
            account_type='residence',
            proprietaire=user,
        )
        self.client.force_login(user)

        response = self.client.get(reverse('accounts:dashboard_residence'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Ma Résidence')
        self.assertContains(response, 'Mes annonces')
        self.assertContains(response, listing.titre)
        self.assertContains(response, reverse('logement:mes_logements'))
        for route_name in (
            'logement:calendrier_reservations',
            'logement:mes_paiements',
            'logement:statistiques',
            'logement:avis_clients',
        ):
            self.assertContains(response, reverse(route_name))

    def test_professional_dashboards_show_verified_establishment_status(self):
        for account_type, dashboard_url in (
            ('hotel', 'accounts:dashboard_hotel'),
            ('residence', 'accounts:dashboard_residence'),
        ):
            with self.subTest(account_type=account_type):
                user = User.objects.create_user(
                    username=f'{account_type}_verified_dashboard',
                    email=f'{account_type}.verified.dashboard@example.com',
                    password='StrongPassword123!',
                )
                profile = user.profile
                profile.account_type = account_type
                profile.save(update_fields=['account_type'])
                ProfessionalProfile.objects.create(
                    profile=profile,
                    establishment_type=account_type,
                    establishment_name=f'Établissement {account_type}',
                    siret_or_rccm=f'CI-TEST-{account_type}',
                    legal_representative='Responsable test',
                    legal_phone='+22501020304',
                    establishment_address='Adresse test',
                    establishment_city='Abidjan',
                    number_of_rooms=1,
                    legal_document='legal/test.pdf',
                    establishment_photo='facade/test.jpg',
                    is_verified=True,
                )
                self.client.force_login(user)

                response = self.client.get(reverse(dashboard_url))

                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'Compte vérifié')
                profile_link = f'href="{reverse("accounts:profil")}"'.encode()
                reservations_link = f'href="{reverse("logement:mes_reservations")}"'.encode()
                self.assertLess(
                    response.content.index(profile_link),
                    response.content.index(reservations_link),
                )
                self.client.logout()

    def test_profile_page_for_other_user_shows_follow_button(self):
        owner = User.objects.create_user(
            username='owner_follow_test',
            email='owner.follow@example.com',
            password='StrongPassword123!'
        )
        viewer = User.objects.create_user(
            username='viewer_follow_test',
            email='viewer.follow@example.com',
            password='StrongPassword123!'
        )

        self.client.force_login(viewer)
        response = self.client.get(reverse('accounts:profil_user', args=[owner.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Suivre ce profil')
        self.assertContains(response, 'Recevez ses nouvelles annonces')

    def test_other_users_see_public_profile_fields_but_not_private_information(self):
        owner = User.objects.create_user(
            username='public_profile_owner',
            email='private.owner@example.com',
            password='StrongPassword123!',
            first_name='Aminata',
            last_name='Koné',
        )
        profile = owner.profile
        profile.telephone = '+22501020304'
        profile.ville = 'Abidjan'
        profile.quartier = 'Cocody secret'
        profile.profession = 'Architecte'
        profile.date_naissance = date(1990, 4, 12)
        profile.sexe = 'F'
        profile.save()
        viewer = User.objects.create_user(
            username='public_profile_viewer',
            email='viewer.public@example.com',
            password='StrongPassword123!',
        )
        self.client.force_login(viewer)

        response = self.client.get(reverse('accounts:profil_user', args=[owner.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aminata')
        self.assertContains(response, 'Architecte')
        self.assertContains(response, 'Abidjan')
        self.assertNotContains(response, 'private.owner@example.com')
        self.assertNotContains(response, '+22501020304')
        self.assertNotContains(response, 'Cocody secret')
        self.assertNotContains(response, '12/04/1990')
        self.assertNotContains(response, 'Féminin')
        self.assertNotContains(response, 'Vues du profil')
        self.assertNotContains(response, 'Favoris')

    def test_profile_directory_searches_public_fields_without_searching_email(self):
        owner = User.objects.create_user(
            username='directory_owner',
            email='directory.private@example.com',
            password='StrongPassword123!',
            first_name='Koffi',
            last_name='Yao',
        )
        owner.profile.ville = 'Abidjan'
        owner.profile.profession = 'Menuisier'
        owner.profile.save()
        viewer = User.objects.create_user(
            username='directory_viewer',
            email='directory.viewer@example.com',
            password='StrongPassword123!',
        )
        self.client.force_login(viewer)

        response = self.client.get(reverse('accounts:rechercher_profils'), {'q': 'Menuisier'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Koffi Yao')
        self.assertContains(response, reverse('accounts:profil_user', args=[owner.id]))
        self.assertNotContains(response, 'directory.private@example.com')

        response = self.client.get(
            reverse('accounts:rechercher_profils'),
            {'q': 'directory.private@example.com'},
        )
        self.assertNotContains(response, 'Koffi Yao')

    def test_subscribe_creates_subscription_and_notification(self):
        creator = User.objects.create_user(
            username='creator_test',
            email='creator.test@example.com',
            password='StrongPassword123!'
        )
        subscriber = User.objects.create_user(
            username='subscriber_test',
            email='subscriber.test@example.com',
            password='StrongPassword123!'
        )

        self.client.force_login(subscriber)
        response = self.client.post(reverse('accounts:subscribe', args=[creator.id]))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Subscription.objects.filter(subscriber=subscriber, creator=creator, is_active=True).exists())
        self.assertTrue(Notification.objects.filter(recipient=creator, notification_type='subscription').exists())

    def test_mark_notification_as_read_updates_state(self):
        recipient = User.objects.create_user(
            username='reader_test',
            email='reader.test@example.com',
            password='StrongPassword123!'
        )
        notification = Notification.objects.create(
            recipient=recipient,
            notification_type='system',
            title='Test',
            message='Bonjour'
        )

        self.client.force_login(recipient)
        response = self.client.post(reverse('accounts:mark_notification_as_read', args=[notification.id]))

        self.assertEqual(response.status_code, 200)
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)

    def test_open_listing_from_notification_marks_it_read_and_redirects(self):
        recipient = User.objects.create_user(
            username='listing_notification_reader',
            email='listing.notification.reader@example.com',
            password='StrongPassword123!',
        )
        notification = Notification.objects.create(
            recipient=recipient,
            notification_type='new_listing',
            title='Nouvelle annonce',
            message='Une annonce est disponible',
            related_listing_id=123,
        )
        self.client.force_login(recipient)

        response = self.client.post(
            reverse('accounts:open_notification_listing', args=[notification.id])
        )

        self.assertRedirects(
            response,
            reverse('logement:detail_logement', args=[123]),
            fetch_redirect_response=False,
        )
        notification.refresh_from_db()
        self.assertTrue(notification.is_read)
        self.assertIsNotNone(notification.read_at)

    def test_cannot_open_another_users_notification_listing(self):
        recipient = User.objects.create_user(
            username='listing_notification_owner',
            email='listing.notification.owner@example.com',
            password='StrongPassword123!',
        )
        other_user = User.objects.create_user(
            username='listing_notification_other',
            email='listing.notification.other@example.com',
            password='StrongPassword123!',
        )
        notification = Notification.objects.create(
            recipient=recipient,
            notification_type='new_listing',
            title='Nouvelle annonce',
            message='Une annonce est disponible',
            related_listing_id=123,
        )
        self.client.force_login(other_user)

        response = self.client.post(
            reverse('accounts:open_notification_listing', args=[notification.id])
        )

        self.assertEqual(response.status_code, 404)
        notification.refresh_from_db()
        self.assertFalse(notification.is_read)

    def test_authentication_does_not_activate_pending_account_with_valid_credentials(self):
        user = User.objects.create_user(
            username='thales_test',
            email='thales.test@example.com',
            password='StrongPassword123!'
        )
        user.is_active = False
        user.save(update_fields=['is_active'])

        profile = user.profile
        profile.activation_token = 'pending-token'
        profile.activation_token_created_at = timezone.now()
        profile.save(update_fields=['activation_token', 'activation_token_created_at'])
        authenticated_user = authenticate(username='thales_test', password='StrongPassword123!')

        self.assertIsNone(authenticated_user)
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_email_activation_alone_activates_account(self):
        user = User.objects.create_user(
            username='email_only_test',
            email='email.only@example.com',
            password='StrongPassword123!',
        )
        user.is_active = False
        user.save(update_fields=['is_active'])
        profile = user.profile
        profile.activation_token = 'email-token'
        profile.activation_token_created_at = timezone.now()
        profile.save(update_fields=['activation_token', 'activation_token_created_at'])
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))

        response = self.client.get(reverse(
            'accounts:activate_account',
            kwargs={'uidb64': uidb64, 'token': 'email-token'},
        ))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Votre adresse email a été vérifiée')
        user.refresh_from_db()
        profile.refresh_from_db()
        self.assertTrue(profile.email_verified)
        self.assertTrue(user.is_active)

    @override_settings(
        DEBUG=True,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    def test_pending_user_can_resend_activation_email(self):
        user = User.objects.create_user(
            username='resend_activation_test',
            email='resend.activation@example.com',
            password='StrongPassword123!',
            is_active=False,
        )

        response = self.client.post(
            reverse('accounts:resend_activation'),
            {'email': user.email},
        )

        self.assertRedirects(response, reverse('accounts:inscription_pending'))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('vérification', mail.outbox[0].subject.lower())
        self.assertRegex(mail.outbox[0].body, r'(?<!\d)\d{6}(?!\d)')
        user.profile.refresh_from_db()
        self.assertTrue(user.profile.activation_token)
        self.assertEqual(self.client.session['pending_user_id'], user.pk)

    @override_settings(
        DEBUG=True,
        EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
    )
    def test_correct_email_code_activates_signs_in_and_redirects_to_dashboard(self):
        user = User.objects.create_user(
            username='email_code_test',
            email='email.code@example.com',
            password='StrongPassword123!',
            is_active=False,
        )

        self.client.post(
            reverse('accounts:resend_activation'),
            {'email': user.email},
        )
        pending_response = self.client.get(
            reverse('accounts:inscription_pending')
        )
        self.assertContains(pending_response, 'activation_code')
        self.assertContains(pending_response, user.email)

        match = re.search(r'(?<!\d)\d{6}(?!\d)', mail.outbox[0].body)
        self.assertIsNotNone(match)
        code = match.group()

        user.profile.refresh_from_db()
        self.assertNotEqual(user.profile.activation_token, code)

        response = self.client.post(
            reverse('accounts:verify_activation_code'),
            {'code': code},
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('accounts:dashboard'))
        user.refresh_from_db()
        user.profile.refresh_from_db()
        self.assertTrue(user.is_active)
        self.assertTrue(user.profile.email_verified)
        self.assertEqual(user.profile.activation_token, '')
        self.assertEqual(
            self.client.session['_auth_user_id'],
            str(user.pk),
        )

        dashboard_response = self.client.get(reverse('accounts:dashboard'))
        self.assertRedirects(
            dashboard_response,
            reverse('accounts:dashboard_individu'),
        )

    def test_incorrect_email_code_does_not_activate_account(self):
        user = User.objects.create_user(
            username='incorrect_email_code_test',
            email='incorrect.email.code@example.com',
            password='StrongPassword123!',
            is_active=False,
        )
        user.profile.activation_token = hashlib.sha256(
            b'123456'
        ).hexdigest()
        user.profile.activation_token_created_at = timezone.now()
        user.profile.save(update_fields=[
            'activation_token',
            'activation_token_created_at',
        ])
        session = self.client.session
        session['pending_user_id'] = user.pk
        session.save()

        response = self.client.post(
            reverse('accounts:verify_activation_code'),
            {'code': '654321'},
        )

        self.assertRedirects(response, reverse('accounts:inscription_pending'))
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertFalse(user.profile.email_verified)

    @override_settings(ACCOUNT_VERIFICATION_CODE_MINUTES=10)
    def test_expired_email_code_cannot_activate_account(self):
        user = User.objects.create_user(
            username='expired_email_code_test',
            email='expired.email.code@example.com',
            password='StrongPassword123!',
            is_active=False,
        )
        user.profile.activation_token = hashlib.sha256(
            b'123456'
        ).hexdigest()
        user.profile.activation_token_created_at = timezone.now() - timedelta(minutes=11)
        user.profile.save(update_fields=[
            'activation_token',
            'activation_token_created_at',
        ])
        session = self.client.session
        session['pending_user_id'] = user.pk
        session.save()

        response = self.client.post(
            reverse('accounts:verify_activation_code'),
            {'code': '123456'},
        )

        self.assertRedirects(response, reverse('accounts:inscription_pending'))
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertFalse(user.profile.email_verified)

    def test_legacy_phone_verification_endpoints_are_removed(self):
        response = self.client.get('/accounts/inscription/verify-phone/')
        self.assertEqual(response.status_code, 404)

        response = self.client.post('/accounts/inscription/resend-phone-code/', {})
        self.assertEqual(response.status_code, 404)

    @override_settings(DEBUG=False, SMS_BACKEND='console')
    def test_console_sms_backend_is_disabled_in_production(self):
        self.assertFalse(send_sms('+22501020304', 'Code de test'))

    def test_normalize_ivoirian_local_phone_number(self):
        self.assertEqual(
            normalize_phone_number('0103280809'),
            '+2250103280809',
        )

    def test_normalize_phone_number_with_spaces(self):
        self.assertEqual(
            normalize_phone_number('+225 01 02 03 04'),
            '+22501020304',
        )

    def test_normalize_phone_number_preserves_international_format(self):
        self.assertEqual(
            normalize_phone_number('+22501020304'),
            '+22501020304',
        )

    def test_normalize_phone_number_rejects_invalid_number(self):
        with self.assertRaises(ValueError):
            normalize_phone_number('12345')

    @override_settings(
        DEBUG=False,
        SMS_BACKEND='zavudev',
        ZAVUDEV_API_KEY='test-api-key',
        ZAVUDEV_SENDER_ID='test-sender-id',
    )
    @mock.patch('accounts.sms.urlopen')
    def test_zavudev_sms_uses_server_credentials_and_documented_payload(self, urlopen_mock):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = (
            b'{"message":{"id":"msg_123"}}'
        )
        urlopen_mock.return_value = response

        self.assertTrue(send_sms('+22501020304', 'Votre code : 123456'))

        request = urlopen_mock.call_args.args[0]

        self.assertEqual(
            request.full_url,
            'https://api.zavu.dev/v1/messages',
        )

        headers = {
            name.lower(): value
            for name, value in request.header_items()
        }

        self.assertEqual(
            headers['authorization'],
            'Bearer test-api-key',
        )
        self.assertEqual(
            headers['content-type'],
            'application/json',
        )
        self.assertNotIn('zavu-sender', headers),
        self.assertEqual(
            json.loads(request.data),
            {
                'to': '+22501020304',
                'text': 'Votre code : 123456',
                'channel': 'sms_oneway',
            },
        )

    @override_settings(
        DEBUG=False,
        SMS_BACKEND='zavudev',
        ZAVUDEV_API_KEY='',
        ZAVUDEV_SENDER_ID='test-sender-id',
    )
    @mock.patch('accounts.sms.urlopen')
    def test_zavudev_sms_fails_without_api_key(self, urlopen_mock):
        self.assertFalse(
            send_sms('+22501020304', 'Code de test')
        )
        urlopen_mock.assert_not_called()
class ProfessionalDashboardConsistencyTests(TestCase):
    def test_dashboard_uses_live_stay_payment_and_review_data(self):
        from logement.models import AvisLogement, Logement, Paiement, Reservation

        owner = User.objects.create_user(
            username='hotel_dashboard_owner',
            email='hotel.dashboard.owner@example.com',
            password='StrongPassword123!',
        )
        owner.profile.account_type = 'hotel'
        owner.profile.save(update_fields=['account_type'])
        guest = User.objects.create_user(
            username='hotel_dashboard_guest',
            email='hotel.dashboard.guest@example.com',
            first_name='Aminata',
            last_name='Diallo',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Hôtel dashboard',
            description='Chambres de test',
            ville='Abidjan',
            account_type='hotel',
            unites_totales=2,
            proprietaire=owner,
        )
        today = timezone.localdate()
        reservation = Reservation.objects.create(
            logement=logement,
            client_user=guest,
            client_nom='Aminata Diallo',
            client_email=guest.email,
            client_telephone='+2250700000000',
            date_arrivee=today - timedelta(days=1),
            date_depart=today + timedelta(days=1),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=25000,
            nombre_nuits=2,
            prix_total=50000,
            montant_final=50000,
            statut='checked_in',
        )
        reservation.unites.set(logement.unites.filter(numero='1'))
        Paiement.objects.create(
            reservation=reservation,
            montant=25000,
            methode='cash',
            statut='completed',
            completed_at=timezone.now(),
        )
        AvisLogement.objects.create(
            logement=logement,
            reservation=reservation,
            auteur=guest,
            note_logement=5,
            note_proprietaire=5,
            commentaire='Excellent séjour.',
        )
        self.client.force_login(owner)

        response = self.client.get(reverse('accounts:dashboard_hotel'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['nb_chambres'], 2)
        self.assertEqual(response.context['chambres_disponibles'], 1)
        self.assertEqual(response.context['nb_clients_actifs'], 1)
        self.assertEqual(response.context['taux_occupation'], 50)
        self.assertEqual(response.context['revenu_mois'], 25000)
        self.assertEqual(response.context['note_moyenne'], 5)
        self.assertEqual(response.context['nb_avis'], 1)
        self.assertEqual(response.context['recent_reservations'][0].pk, reservation.pk)
        self.assertEqual(response.context['mes_annonces'][0].pk, logement.pk)
        self.assertContains(response, 'Aminata Diallo')
        self.assertContains(response, 'Mes annonces')
        self.assertContains(response, logement.titre)
        self.assertContains(response, reverse('logement:mes_logements'))
        self.assertContains(response, 'En séjour')
        self.assertContains(response, reverse('logement:mes_paiements'))
        self.assertContains(response, reverse('logement:statistiques'))
        self.assertContains(response, reverse('logement:avis_clients'))


class DocumentUploadSecurityTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='document_upload_test',
            password='StrongPassword123!',
        )
        self.client.force_login(self.user)

    def make_image_upload(self, name='identity.jpg', color=(20, 80, 140)):
        image_bytes = io.BytesIO()
        Image.new('RGB', (10, 10), color=color).save(image_bytes, format='JPEG')
        return SimpleUploadedFile(name, image_bytes.getvalue(), content_type='image/jpeg')

    def test_own_document_can_be_resubmitted_for_replacement(self):
        replacement = self.make_image_upload('recto.jpg', color=(200, 50, 80))

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            first = self.client.post(
                reverse('accounts:upload_document'),
                {'document_type': 'id_front', 'document_file': replacement},
            )

            replacement = self.make_image_upload('recto-remplace.jpg', color=(200, 50, 80))
            second = self.client.post(
                reverse('accounts:upload_document'),
                {'document_type': 'id_front', 'document_file': replacement},
            )

        self.assertRedirects(first, reverse('accounts:verification_docs'))
        self.assertRedirects(second, reverse('accounts:verification_docs'))
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.verification_status, 'pending')
        self.assertFalse(self.user.profile.verified)
        self.assertEqual(
            DocumentVerification.objects.filter(
                profile=self.user.profile,
                document_type='id_front',
            ).count(),
            1,
        )

    def test_reused_file_across_accounts_is_logged_without_rejecting_the_upload(self):
        other_user = User.objects.create_user(
            username='other_document_owner',
            password='StrongPassword123!',
        )
        uploaded_bytes = self.make_image_upload('recto-partage.jpg', color=(90, 150, 210))
        file_hash = get_file_hash(uploaded_bytes)
        DocumentVerification.objects.create(
            profile=other_user.profile,
            document_type='id_front',
            document_file='existing.jpg',
            file_hash=file_hash,
            status='pending',
        )

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse('accounts:upload_document'),
                {
                    'document_type': 'id_front',
                    'document_file': self.make_image_upload(
                        'recto-courant.jpg',
                        color=(90, 150, 210),
                    ),
                },
            )

        self.assertRedirects(response, reverse('accounts:verification_docs'))
        self.assertTrue(
            DocumentVerification.objects.filter(
                profile=self.user.profile,
                document_type='id_front',
            ).exists()
        )
        self.assertTrue(
            VerificationLog.objects.filter(
                profile=self.user.profile,
                action='document_uploaded',
            ).exists()
        )

    def test_forged_image_content_type_is_rejected(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse('accounts:upload_document'),
                {
                    'document_type': 'id_front',
                    'document_file': SimpleUploadedFile(
                        'fake.jpg',
                        b'not an image',
                        content_type='image/jpeg',
                    ),
                },
            )

        self.assertRedirects(response, reverse('accounts:verification_docs'))
        self.assertFalse(DocumentVerification.objects.filter(profile=self.user.profile).exists())
        self.user.profile.refresh_from_db()
        self.assertFalse(self.user.profile.verified)

    def test_uploaded_documents_remain_pending_until_reviewed(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            for index, document_type in enumerate(('id_front', 'id_back', 'selfie')):
                response = self.client.post(
                    reverse('accounts:upload_document'),
                    {
                        'document_type': document_type,
                        'document_file': self.make_image_upload(
                            f'{document_type}.jpg',
                            color=(20 + index * 50, 80, 140),
                        ),
                    },
                )
                expected_url = (
                    reverse('accounts:verification_pending')
                    if index == 2
                    else reverse('accounts:verification_docs')
                )
                self.assertRedirects(response, expected_url)

        self.assertEqual(
            DocumentVerification.objects.filter(profile=self.user.profile, status='pending').count(),
            3,
        )
        self.user.profile.refresh_from_db()
        self.assertEqual(self.user.profile.verification_status, 'pending')
        self.assertFalse(self.user.profile.verified)

    def test_ajax_upload_returns_success_after_file_is_saved(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse('accounts:upload_document'),
                {
                    'document_type': 'id_front',
                    'document_file': self.make_image_upload('ajax-front.jpg'),
                },
                HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()['success'])
        self.assertTrue(
            DocumentVerification.objects.filter(
                profile=self.user.profile,
                document_type='id_front',
                status='pending',
            ).exists()
        )

    def test_complete_identity_upload_shows_waiting_for_manual_review_message(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            for index, document_type in enumerate(('id_front', 'id_back', 'selfie')):
                response = self.client.post(
                    reverse('accounts:upload_document'),
                    {
                        'document_type': document_type,
                        'document_file': self.make_image_upload(
                            f'{document_type}.jpg',
                            color=(30 + index * 60, 80, 140),
                        ),
                    },
                    follow=index == 2,
                )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Vos documents sont en cours d’analyse')
        self.assertContains(response, 'au minimum 30 minutes')
        self.assertContains(response, 'Vous recevrez une notification et un e-mail')

    def test_final_ajax_upload_redirects_to_polished_confirmation_page(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            for index, document_type in enumerate(('id_front', 'id_back', 'selfie')):
                response = self.client.post(
                    reverse('accounts:upload_document'),
                    {
                        'document_type': document_type,
                        'document_file': self.make_image_upload(
                            f'ajax-{document_type}.jpg',
                            color=(30 + index * 60, 80, 140),
                        ),
                    },
                    HTTP_X_REQUESTED_WITH='XMLHttpRequest',
                )
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.json()['success'])

        self.assertEqual(
            response.json()['redirect_url'],
            reverse('accounts:verification_pending'),
        )
        confirmation = self.client.get(response.json()['redirect_url'])
        self.assertEqual(confirmation.status_code, 200)
        self.assertContains(confirmation, 'Dossier reçu')
        self.assertContains(confirmation, 'au minimum 30 minutes')

    def test_verification_page_shows_existing_document_review_statuses(self):
        DocumentVerification.objects.create(
            profile=self.user.profile,
            document_type='id_front',
            document_file='identity-front.jpg',
            status='verified',
        )
        DocumentVerification.objects.create(
            profile=self.user.profile,
            document_type='selfie',
            document_file='identity-selfie.jpg',
            status='pending',
        )

        response = self.client.get(reverse('accounts:verification_docs'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['document_statuses'],
            {'id_front': 'verified', 'selfie': 'pending'},
        )
        front_document_url = reverse(
            'accounts:identity_document_file',
            args=['id_front'],
        )
        self.assertContains(response, f'id="preview-id_front" src="{front_document_url}"')
        self.assertContains(response, 'id="placeholder-id_front" style="display:none"')
        self.assertContains(response, 'id="upload-progress-id_front"')
        self.assertContains(response, 'id="upload-bar-id_front"')
        self.assertContains(response, 'document-statuses')

    def test_identity_document_preview_is_only_served_to_its_owner(self):
        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            DocumentVerification.objects.create(
                profile=self.user.profile,
                document_type='id_front',
                document_file=self.make_image_upload('private-front.jpg'),
                status='pending',
            )

            response = self.client.get(
                reverse('accounts:identity_document_file', args=['id_front']),
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Content-Type'], 'image/jpeg')
            self.assertEqual(response['Cache-Control'], 'private, no-store')
            response.close()

            other_user = User.objects.create_user(
                username='another_document_viewer',
                password='StrongPassword123!',
            )
            other_client = self.client_class()
            other_client.force_login(other_user)
            other_response = other_client.get(
                reverse('accounts:identity_document_file', args=['id_front']),
            )
            self.assertEqual(other_response.status_code, 404)
            other_response.close()

    def test_flagged_profile_can_upload_missing_documents_to_resume_review(self):
        profile = self.user.profile
        profile.verification_status = 'flagged'
        profile.save(update_fields=['verification_status'])

        page_response = self.client.get(reverse('accounts:verification_docs'))
        self.assertEqual(page_response.status_code, 200)
        self.assertContains(page_response, 'file-id_back')
        self.assertContains(page_response, 'file-selfie')
        self.assertContains(page_response, 'vous pouvez compléter votre dossier')

        with tempfile.TemporaryDirectory() as media_root, override_settings(MEDIA_ROOT=media_root):
            response = self.client.post(
                reverse('accounts:upload_document'),
                {
                    'document_type': 'id_back',
                    'document_file': self.make_image_upload('id-back.jpg', color=(220, 40, 100)),
                },
            )

        self.assertRedirects(response, reverse('accounts:verification_docs'))
        profile.refresh_from_db()
        self.assertEqual(profile.verification_status, 'pending')
        self.assertFalse(profile.verified)
        self.assertTrue(
            DocumentVerification.objects.filter(
                profile=profile,
                document_type='id_back',
                status='pending',
            ).exists()
        )

    def test_publication_requires_all_three_identity_documents_to_be_approved(self):
        profile = self.user.profile
        profile.verification_status = 'verified'
        profile.verified = True
        profile.save(update_fields=['verification_status', 'verified'])

        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file='identity.jpg',
                status='verified',
            )

        profile.refresh_from_db()
        self.assertTrue(profile.can_publish)

        DocumentVerification.objects.filter(
            profile=profile,
            document_type='id_back',
        ).update(status='pending')
        self.assertFalse(profile.can_publish)

    def test_tourist_cannot_publish_even_after_identity_verification(self):
        profile = self.user.profile
        profile.account_type = 'individu'
        profile.role = 'touriste'
        profile.verification_status = 'verified'
        profile.verified = True
        profile.save(update_fields=['account_type', 'role', 'verification_status', 'verified'])
        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file='identity.jpg',
                status='verified',
            )

        self.assertFalse(profile.can_publish)
        self.assertIn('Touriste', profile.publication_block_reason)

    def test_professional_publication_also_requires_establishment_review(self):
        profile = self.user.profile
        profile.account_type = 'hotel'
        profile.verification_status = 'verified'
        profile.verified = True
        profile.save(update_fields=['account_type', 'verified', 'verification_status'])
        ProfessionalProfile.objects.create(
            profile=profile,
            establishment_type='hotel',
            establishment_name='Hôtel test',
            siret_or_rccm='CI-TEST-123',
            legal_representative='Responsable test',
            legal_phone='+22501020304',
            establishment_address='Adresse test',
            establishment_city='Abidjan',
            number_of_rooms=1,
            legal_document='legal.pdf',
            establishment_photo='facade.jpg',
        )
        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file='identity.jpg',
                status='verified',
            )

        self.assertFalse(profile.can_publish)
        profile.professional_profile.is_verified = True
        profile.professional_profile.save(update_fields=['is_verified'])
        self.assertTrue(profile.can_publish)