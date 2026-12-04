from datetime import date, timedelta
from unittest import mock
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.core import mail
from django.db import OperationalError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .forms import (
    LogementHotelForm,
    LogementResidenceForm,
    RechercheLogementForm,
    ReservationForm,
)
from accounts.models import DocumentVerification, Notification, ProfessionalProfile
from .models import (
    AvisLogement,
    DisponibiliteCalendrier,
    EmployeEtablissement,
    Etablissement,
    InvitationEmployeEtablissement,
    Paiement,
    PhotoLogement,
    Reservation,
    Logement,
    VideoLogement,
)
from .views import _apply_logement_filters


class PublicationVerificationTests(TestCase):
    def test_tourist_cannot_publish_a_lodging_listing(self):
        tourist = User.objects.create_user(
            username='tourist_cannot_publish',
            password='StrongPassword123!',
        )
        tourist.profile.account_type = 'individu'
        tourist.profile.role = 'touriste'
        tourist.profile.save(update_fields=['account_type', 'role'])
        self.client.force_login(tourist)

        response = self.client.post(reverse('logement:ajouter_logement'), {})

        self.assertRedirects(response, reverse('logement:home'))
        self.assertFalse(Logement.objects.filter(proprietaire=tourist).exists())

    def test_unverified_owner_cannot_open_lodging_publication_form(self):
        owner = User.objects.create_user(
            username='unverified_lodging_owner',
            password='StrongPassword123!',
        )
        owner.profile.account_type = 'individu'
        owner.profile.role = 'proprietaire'
        owner.profile.save(update_fields=['account_type', 'role'])
        self.client.force_login(owner)

        response = self.client.post(reverse('logement:ajouter_logement'), {})

        self.assertRedirects(response, reverse('accounts:verification_docs'))
        self.assertFalse(Logement.objects.filter(proprietaire=owner).exists())

    def create_verified_residence_owner(self, establishment_verified):
        owner = User.objects.create_user(
            username=f'residence_owner_{establishment_verified}',
            password='StrongPassword123!',
        )
        profile = owner.profile
        profile.account_type = 'residence'
        profile.role = 'proprietaire'
        profile.verification_status = 'verified'
        profile.verified = True
        profile.save(update_fields=[
            'account_type',
            'role',
            'verification_status',
            'verified',
        ])
        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file=f'identity/{document_type}.jpg',
                status='verified',
            )
        ProfessionalProfile.objects.create(
            profile=profile,
            establishment_type='residence',
            establishment_name='Résidence test',
            siret_or_rccm=f'CI-TEST-{establishment_verified}',
            legal_representative='Responsable test',
            legal_phone='+22501020304',
            establishment_address='Adresse test',
            establishment_city='Abidjan',
            number_of_rooms=3,
            legal_document='legal/test.pdf',
            establishment_photo='facade/test.jpg',
            is_verified=establishment_verified,
        )
        return owner

    def test_professional_publication_explains_that_establishment_review_is_pending(self):
        owner = self.create_verified_residence_owner(establishment_verified=False)
        self.client.force_login(owner)

        response = self.client.get(reverse('logement:ajouter_logement'), follow=True)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Vos pièces d’établissement sont en attente')
        self.assertFalse(Logement.objects.filter(proprietaire=owner).exists())

    def test_professional_owner_can_open_listing_form_after_both_reviews(self):
        owner = self.create_verified_residence_owner(establishment_verified=True)
        Etablissement.objects.create(
            proprietaire=owner,
            nom='Résidence test',
            type_etablissement='residence',
            ville='Abidjan',
        )
        self.client.force_login(owner)

        response = self.client.get(reverse('logement:ajouter_logement'))

        self.assertEqual(response.status_code, 200)
        self.assertIn('etablissement_form', response.context)

    def test_owner_can_update_listing_with_existing_photo_and_video(self):
        owner = self.create_verified_residence_owner(establishment_verified=True)
        logement = Logement.objects.create(
            titre='Studio avant modification',
            description='Ancienne description',
            ville='Abidjan',
            quartier='Cocody',
            account_type='residence',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        photo = PhotoLogement.objects.create(
            logement=logement,
            alt_text='Façade',
        )
        video = VideoLogement.objects.create(
            logement=logement,
            titre='Visite',
            description='Description vidéo',
        )
        self.client.force_login(owner)

        edit_url = reverse('logement:modifier_logement', args=[logement.id])
        get_response = self.client.get(edit_url)
        self.assertContains(get_response, f'name="photos-0-id" value="{photo.id}"')
        self.assertContains(get_response, f'name="videos-0-id" value="{video.id}"')

        response = self.client.post(edit_url, {
            'titre': 'Studio après modification',
            'description': 'Nouvelle description',
            'ville': 'Abidjan',
            'quartier': 'Cocody',
            'latitude': '5.3364',
            'longitude': '-4.0267',
            'type_logement': 'studio',
            'prix_par_nuit': '12000',
            'photos-TOTAL_FORMS': '4',
            'photos-INITIAL_FORMS': '1',
            'photos-MIN_NUM_FORMS': '0',
            'photos-MAX_NUM_FORMS': '20',
            'photos-0-id': str(photo.id),
            'photos-0-logement': str(logement.id),
            'photos-0-alt_text': photo.alt_text,
            'photos-0-order': str(photo.order),
            'videos-TOTAL_FORMS': '4',
            'videos-INITIAL_FORMS': '1',
            'videos-MIN_NUM_FORMS': '0',
            'videos-MAX_NUM_FORMS': '10',
            'videos-0-id': str(video.id),
            'videos-0-logement': str(logement.id),
            'videos-0-titre': video.titre,
            'videos-0-description': video.description,
            'videos-0-order': str(video.order),
        })

        self.assertRedirects(response, reverse('logement:detail_logement', args=[logement.id]))
        logement.refresh_from_db()
        photo.refresh_from_db()
        video.refresh_from_db()
        self.assertEqual(logement.titre, 'Studio après modification')
        self.assertEqual(logement.prix_par_nuit, 12000)
        self.assertEqual(str(logement.latitude), '5.336400')
        self.assertEqual(str(logement.longitude), '-4.026700')
        self.assertEqual(photo.alt_text, 'Façade')
        self.assertEqual(video.titre, 'Visite')
        self.assertEqual(video.description, 'Description vidéo')

    def test_owner_can_publish_multiple_listings_and_find_add_button_again(self):
        owner = User.objects.create_user(
            username='multiple_listing_owner',
            password='StrongPassword123!',
        )
        profile = owner.profile
        profile.account_type = 'individu'
        profile.role = 'proprietaire'
        profile.verification_status = 'verified'
        profile.verified = True
        profile.save(update_fields=[
            'account_type',
            'role',
            'verification_status',
            'verified',
        ])
        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file=f'identity/{document_type}.jpg',
                status='verified',
            )
        self.client.force_login(owner)

        for title in ('Première annonce', 'Deuxième annonce'):
            response = self.client.post(
                reverse('logement:ajouter_logement'),
                {
                    'titre': title,
                    'description': 'Description du logement',
                    'type_logement': 'appartement',
                    'prix': '35000',
                    'ville': 'Abidjan',
                    'quartier': 'Cocody',
                    'photos-TOTAL_FORMS': '0',
                    'photos-INITIAL_FORMS': '0',
                    'photos-MIN_NUM_FORMS': '0',
                    'photos-MAX_NUM_FORMS': '1000',
                    'videos-TOTAL_FORMS': '0',
                    'videos-INITIAL_FORMS': '0',
                    'videos-MIN_NUM_FORMS': '0',
                    'videos-MAX_NUM_FORMS': '1000',
                },
            )
            self.assertRedirects(response, reverse('logement:mes_logements'))

        self.assertEqual(Logement.objects.filter(proprietaire=owner).count(), 2)
        listings_response = self.client.get(reverse('logement:mes_logements'))
        self.assertEqual(listings_response.status_code, 200)
        self.assertContains(listings_response, 'Première annonce')
        self.assertContains(listings_response, 'Deuxième annonce')
        self.assertContains(listings_response, 'Ajouter un logement')

        dashboard_response = self.client.get(reverse('accounts:dashboard_individu'))
        self.assertContains(dashboard_response, 'Publier une annonce')
        self.assertContains(dashboard_response, 'Voir toutes')


class PaymentViewTests(TestCase):
    def test_hotel_payment_page_redirects_to_confirmation(self):
        owner = User.objects.create_user(username='owner_test', email='owner@example.com', password='StrongPassword123!')
        logement = Logement.objects.create(
            titre='Villa test',
            description='Description test',
            ville='Abidjan',
            quartier='Plateaux',
            account_type='hotel',
            prix_par_nuit=10000,
            nombre_chambres=1,
            proprietaire=owner,
        )
        reservation = Reservation.objects.create(
            logement=logement,
            client_nom='Client Test',
            client_email='client@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 7, 18),
            date_depart=date(2026, 7, 20),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=2,
            prix_total=20000,
            frais_service=1000,
            frais_nettoyage_reservation=500,
            montant_final=21500,
        )
        session = self.client.session
        session['guest_reservation_ids'] = [reservation.id]
        session.save()

        response = self.client.get(reverse('logement:paiement', args=[reservation.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Paiement')

    def test_hotel_reservation_cannot_start_online_payment(self):
        owner = User.objects.create_user(username='owner_online_payment', password='StrongPassword123!')
        logement = Logement.objects.create(
            titre='Hôtel paiement sur place',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        reservation = Reservation.objects.create(
            logement=logement,
            client_nom='Client Test',
            client_email='client@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 7, 18),
            date_depart=date(2026, 7, 20),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=2,
            prix_total=20000,
            montant_final=20000,
        )
        Paiement.objects.create(
            reservation=reservation,
            montant=reservation.montant_final,
            methode='cash',
            statut='pending',
        )
        session = self.client.session
        session['guest_reservation_ids'] = [reservation.id]
        session.save()

        response = self.client.post(
            reverse('logement:paiement', args=[reservation.id]),
            {'payment_method': 'stripe'},
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(
            Paiement.objects.get(reservation=reservation).methode,
            'cash',
        )

    def test_anonymous_user_cannot_pay_another_reservations_by_id(self):
        owner = User.objects.create_user(username='owner_payment_test', password='StrongPassword123!')
        logement = Logement.objects.create(
            titre='Villa protégée',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        reservation = Reservation.objects.create(
            logement=logement,
            client_nom='Client Test',
            client_email='client@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 7, 18),
            date_depart=date(2026, 7, 20),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=2,
            prix_total=20000,
            montant_final=20000,
        )

        response = self.client.post(
            reverse('logement:paiement', args=[reservation.id]),
            {'payment_method': 'cash'},
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(reservation.__class__.objects.get(pk=reservation.pk).statut, 'pending')
        self.assertFalse(Paiement.objects.filter(reservation=reservation).exists())

    def test_anonymous_user_cannot_open_another_reservations_confirmation(self):
        owner = User.objects.create_user(username='owner_confirmation_test', password='StrongPassword123!')
        logement = Logement.objects.create(
            titre='Villa privée',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        reservation = Reservation.objects.create(
            logement=logement,
            client_nom='Client Test',
            client_email='client@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 7, 18),
            date_depart=date(2026, 7, 20),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=2,
            prix_total=20000,
            montant_final=20000,
        )

        response = self.client.get(
            reverse('logement:confirmation_reservation', args=[reservation.id])
        )

        self.assertRedirects(response, reverse('accounts:login'))


class SasPayIntegrationTests(TestCase):
    def setUp(self):
        self.customer = User.objects.create_user(
            username='saspay_customer',
            email='customer@example.com',
            password='StrongPassword123!',
        )
        owner = User.objects.create_user(
            username='saspay_owner',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Appartement SasPay',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        self.reservation = Reservation.objects.create(
            logement=logement,
            client_user=self.customer,
            client_nom='Client Test',
            client_email=self.customer.email,
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 12, 10),
            date_depart=date(2026, 12, 12),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=2,
            prix_total=20000,
            frais_service=1500,
            montant_final=21500,
        )
        self.client.force_login(self.customer)

    @override_settings(
        SASPAY_ENABLED=True,
        SASPAY_API_KEY='sk_test_example',
        SASPAY_API_BASE_URL='https://api.saspay.me/api/v1',
        APP_URL='https://ivoire.example',
    )
    @mock.patch('logement.saspay_paiement._request')
    def test_saspay_starts_hosted_checkout_with_decimal_amount(self, api_request):
        session_id = 'e3e1b06a-c29c-4f75-91bc-5f829b88813c'
        checkout_url = 'https://checkout.saspay.me/session/example'
        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='cash',
            statut='pending',
        )
        api_request.return_value = {
            'id': session_id,
            'checkout_url': checkout_url,
        }

        response = self.client.post(
            reverse('logement:paiement', args=[self.reservation.pk]),
            {'payment_method': 'saspay'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['redirect_url'], checkout_url)
        payload = api_request.call_args.args[2]
        self.assertEqual(payload['amount'], '21500.00')
        self.assertEqual(payload['currency'], 'XOF')
        self.assertEqual(
            payload['return_url'],
            f'https://ivoire.example{reverse("logement:saspay_retour", args=[self.reservation.pk])}',
        )
        paiement = Paiement.objects.get(reservation=self.reservation)
        self.assertEqual(paiement.methode, 'saspay')
        self.assertEqual(paiement.saspay_checkout_session_id, session_id)
        self.assertEqual(paiement.saspay_checkout_url, checkout_url)
        self.assertEqual(paiement.statut, 'pending')

        retry_response = self.client.post(
            reverse('logement:paiement', args=[self.reservation.pk]),
            {'payment_method': 'saspay'},
        )
        self.assertEqual(retry_response.status_code, 200)
        self.assertEqual(retry_response.json()['redirect_url'], checkout_url)
        api_request.assert_called_once()

    @override_settings(
        SASPAY_ENABLED=True,
        SASPAY_API_KEY='sk_test_example',
        SASPAY_API_BASE_URL='https://api.saspay.me/api/v1',
        APP_URL='',
    )
    @mock.patch(
        'logement.saspay_paiement._request',
        return_value={
            'id': 'e3e1b06a-c29c-4f75-91bc-5f829b88813c',
            'checkout_url': 'https://checkout.saspay.me/session/example',
        },
    )
    def test_saspay_checkout_uses_request_host_when_app_url_is_unset(self, api_request):
        response = self.client.post(
            reverse('logement:paiement', args=[self.reservation.pk]),
            {'payment_method': 'saspay'},
        )

        self.assertEqual(response.status_code, 200)
        payload = api_request.call_args.args[2]
        self.assertEqual(
            payload['return_url'],
            f'http://testserver{reverse("logement:saspay_retour", args=[self.reservation.pk])}',
        )

    @override_settings(
        SASPAY_ENABLED=True,
        DEBUG=True,
        SASPAY_API_KEY='sk_live_example',
        SASPAY_API_BASE_URL='https://api.saspay.me/api/v1',
    )
    @mock.patch('logement.saspay_paiement.build_opener')
    def test_saspay_live_key_is_rejected_when_debug_is_enabled(self, build_opener):
        from .saspay_paiement import SasPayNotConfigured, _request

        with self.assertRaisesRegex(SasPayNotConfigured, 'DEBUG=True'):
            _request('GET', '/payments/')

        build_opener.assert_not_called()

    @override_settings(
        SASPAY_ENABLED=True,
        DEBUG=False,
        SASPAY_API_KEY='sk_test_example',
        SASPAY_API_BASE_URL='',
    )
    @mock.patch('logement.saspay_paiement.build_opener')
    def test_saspay_test_key_requires_an_explicit_sandbox_url(self, build_opener):
        from .saspay_paiement import SasPayAPIError, _request

        with self.assertRaisesRegex(SasPayAPIError, 'https://api.saspay.me/api/v1'):
            _request('GET', '/payments/')

        build_opener.assert_not_called()

    @override_settings(
        SASPAY_ENABLED=True,
        DEBUG=False,
        SASPAY_API_KEY='sk_test_example',
        SASPAY_API_BASE_URL='https://api.saspay.me/api/v1',
    )
    @mock.patch('logement.saspay_paiement.build_opener')
    def test_saspay_test_key_uses_the_documented_api_url(self, build_opener):
        from .saspay_paiement import _request

        api_response = mock.MagicMock()
        api_response.__enter__.return_value.read.return_value = b'{}'
        build_opener.return_value.open.return_value = api_response
        _request('GET', '/payments/')

        build_opener.assert_called_once()

    @override_settings(
        SASPAY_ENABLED=False,
        SASPAY_API_KEY='sk_test_example',
        SASPAY_API_BASE_URL='https://api.saspay.me/api/v1',
    )
    @mock.patch('logement.saspay_paiement.build_opener')
    def test_disabled_saspay_never_contacts_provider(self, build_opener):
        from .saspay_paiement import SasPayNotConfigured, _request

        with self.assertRaisesRegex(SasPayNotConfigured, 'disabled'):
            _request('GET', '/payments/')

        build_opener.assert_not_called()

    @override_settings(SASPAY_API_KEY='sk_test_example')
    def test_return_confirms_only_after_saspay_reports_success(self):
        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='saspay',
            statut='pending',
            saspay_checkout_session_id='e3e1b06a-c29c-4f75-91bc-5f829b88813c',
            saspay_checkout_url='https://checkout.saspay.me/session/example',
        )
        with mock.patch('logement.saspay_paiement._request') as api_request:
            api_request.side_effect = [
                {
                    'id': paiement.saspay_checkout_session_id,
                    'status': 'PAID',
                    'transaction_status': 'SUCCESS',
                    'transaction_id': 'transaction-id',
                },
                {
                    'id': paiement.saspay_checkout_session_id,
                    'status': 'PAID',
                    'amount': '21500.00',
                    'currency': 'XOF',
                    'metadata': {
                        'paiement_id': paiement.pk,
                        'reservation_id': self.reservation.pk,
                    },
                },
            ]
            response = self.client.get(
                reverse('logement:saspay_retour', args=[self.reservation.pk])
            )

        self.assertRedirects(
            response,
            reverse('logement:confirmation_reservation', args=[self.reservation.pk]),
        )
        api_request.assert_any_call(
            'GET',
            f'/checkout-sessions/{paiement.saspay_checkout_session_id}/status/',
        )
        api_request.assert_any_call(
            'GET',
            f'/checkout-sessions/{paiement.saspay_checkout_session_id}/',
        )
        paiement.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(paiement.statut, 'completed')
        self.assertTrue(self.reservation.paye)
        self.assertEqual(self.reservation.statut, 'confirmed')

    @override_settings(SASPAY_API_KEY='sk_test_example')
    def test_pending_saspay_status_does_not_confirm_reservation(self):
        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='saspay',
            statut='pending',
            saspay_checkout_session_id='e3e1b06a-c29c-4f75-91bc-5f829b88813c',
            saspay_checkout_url='https://checkout.saspay.me/session/example',
        )
        with mock.patch('logement.saspay_paiement._request') as api_request:
            api_request.side_effect = [
                {
                    'id': paiement.saspay_checkout_session_id,
                    'status': 'PENDING',
                    'transaction_status': 'PENDING',
                },
                {
                    'id': paiement.saspay_checkout_session_id,
                    'status': 'PENDING',
                    'amount': '21500.00',
                    'currency': 'XOF',
                    'metadata': {
                        'paiement_id': paiement.pk,
                        'reservation_id': self.reservation.pk,
                    },
                },
            ]
            self.client.get(
                reverse('logement:saspay_retour', args=[self.reservation.pk])
            )

        paiement.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(paiement.statut, 'pending')
        self.assertFalse(self.reservation.paye)
        self.assertEqual(self.reservation.statut, 'pending')

    @override_settings(SASPAY_API_KEY='sk_test_example')
    @mock.patch('logement.saspay_paiement._request')
    def test_saspay_verification_proof_requires_matching_detail(self, api_request):
        from .saspay_paiement import (
            SasPayAmbiguousResponse,
            verifier_saspay,
        )

        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='saspay',
            statut='pending',
            saspay_checkout_session_id='e3e1b06a-c29c-4f75-91bc-5f829b88813c',
        )
        api_request.side_effect = [
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'PAID',
                'transaction_status': 'SUCCESS',
                'transaction_id': 'transaction-id',
            },
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'PAID',
                'amount': '21500.00',
                'currency': 'XOF',
                'metadata': {
                    'paiement_id': paiement.pk,
                    'reservation_id': self.reservation.pk,
                },
            },
        ]

        proof = verifier_saspay(paiement)

        self.assertEqual(proof.status, 'SUCCESS')
        self.assertEqual(proof.amount, paiement.montant)
        self.assertEqual(proof.environment, 'test')
        self.assertEqual(api_request.call_count, 2)

        api_request.reset_mock()
        api_request.side_effect = [
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'PAID',
                'transaction_status': 'SUCCESS',
                'transaction_id': 'transaction-id',
            },
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'PAID',
                'amount': '21500.00',
                'currency': 'XOF',
                'metadata': {
                    'paiement_id': paiement.pk,
                    'reservation_id': self.reservation.pk,
                },
            },
        ]
        proof_again = verifier_saspay(paiement)
        self.assertEqual(proof_again.status, 'SUCCESS')
        self.assertEqual(api_request.call_count, 2)

    @override_settings(SASPAY_API_KEY='sk_test_example')
    @mock.patch('logement.saspay_paiement._request')
    def test_saspay_verification_rejects_amount_mismatch(self, api_request):
        from .saspay_paiement import (
            SasPayAmbiguousResponse,
            verifier_saspay,
        )

        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='saspay',
            statut='pending',
            saspay_checkout_session_id='e3e1b06a-c29c-4f75-91bc-5f829b88813c',
        )
        api_request.side_effect = [
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'PAID',
                'transaction_status': 'SUCCESS',
            },
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'PAID',
                'amount': '1.00',
                'currency': 'XOF',
                'metadata': {
                    'paiement_id': paiement.pk,
                    'reservation_id': self.reservation.pk,
                },
            },
        ]

        with self.assertRaises(SasPayAmbiguousResponse):
            verifier_saspay(paiement)
        paiement.refresh_from_db()
        self.assertEqual(paiement.statut, 'pending')

    @override_settings(SASPAY_API_KEY='sk_test_example')
    @mock.patch('logement.saspay_paiement._request')
    def test_saspay_cancelled_session_is_not_successful(self, api_request):
        from .saspay_paiement import verifier_saspay

        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='saspay',
            statut='pending',
            saspay_checkout_session_id='e3e1b06a-c29c-4f75-91bc-5f829b88813c',
        )
        api_request.side_effect = [
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'CANCELLED',
                'transaction_status': None,
            },
            {
                'id': paiement.saspay_checkout_session_id,
                'status': 'CANCELLED',
                'amount': '21500.00',
                'currency': 'XOF',
                'metadata': {
                    'paiement_id': paiement.pk,
                    'reservation_id': self.reservation.pk,
                },
            },
        ]

        proof = verifier_saspay(paiement)

        self.assertEqual(proof.status, 'FAILED')


class CinetPayEnvironmentTests(TestCase):
    @override_settings(CINETPAY_ENABLED=False)
    @mock.patch('logement.cinetpay_paiement.CinetPayClient')
    def test_disabled_cinetpay_never_creates_a_client(self, client_factory):
        from .cinetpay_paiement import CinetPayNonConfigure, get_client

        with self.assertRaisesRegex(CinetPayNonConfigure, 'disabled'):
            get_client()

        client_factory.assert_not_called()

    @override_settings(DEBUG=True, CINETPAY_ENABLED=True)
    @mock.patch.dict(
        'os.environ',
        {
            'CINETPAY_API_KEY_CI': 'sk_live_example',
            'CINETPAY_API_PASSWORD_CI': 'example-password',
        },
    )
    @mock.patch('logement.cinetpay_paiement._client', None)
    @mock.patch('logement.cinetpay_paiement.CinetPayClient')
    def test_cinetpay_live_key_is_rejected_when_debug_is_enabled(self, client_factory):
        from .cinetpay_paiement import CinetPayNonConfigure, get_client

        with self.assertRaisesRegex(CinetPayNonConfigure, 'DEBUG=True'):
            get_client()

        client_factory.assert_not_called()


class ReservationSecurityTests(TestCase):
    def setUp(self):
        self.customer = self.create_verified_user(
            'verified_booking_customer',
            first_name='Client',
            last_name='Test',
            email='client@example.com',
        )
        self.client.force_login(self.customer)

    def create_verified_user(self, username, **user_fields):
        user = User.objects.create_user(
            username=username,
            password='StrongPassword123!',
            **user_fields,
        )
        profile = user.profile
        profile.verification_status = 'verified'
        profile.verified = True
        profile.save(update_fields=['verification_status', 'verified'])
        for document_type in ('id_front', 'id_back', 'selfie'):
            DocumentVerification.objects.create(
                profile=profile,
                document_type=document_type,
                document_file=f'identity/{username}_{document_type}.jpg',
                status='verified',
            )
        return user

    def test_booking_rejects_overlapping_dates_and_nonpositive_room_counts(self):
        owner = User.objects.create_user(
            username='owner_full_calendar',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Hôtel déjà réservé',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        arrival = timezone.localdate() + timedelta(days=2)
        departure = arrival + timedelta(days=2)
        Reservation.objects.create(
            logement=logement,
            client_nom='Premier client',
            client_email='first@example.com',
            client_telephone='+2250700000000',
            date_arrivee=arrival,
            date_depart=departure,
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {
                'date_arrivee': arrival.isoformat(),
                'date_depart': departure.isoformat(),
                'nombre_personnes': 1,
                'nombre_chambres': 1,
                'client_nom': 'Deuxième client',
                'client_email': 'second@example.com',
                'client_telephone': '+2250700000001',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Reservation.objects.filter(logement=logement).count(), 1)
        self.assertTrue(response.context['form'].non_field_errors())

        invalid_counts = ReservationForm(
            data={
                'date_arrivee': (timezone.localdate() + timedelta(days=3)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                'nombre_personnes': 0,
                'nombre_chambres': 0,
                'client_nom': 'Client invalide',
                'client_email': 'invalid@example.com',
                'client_telephone': '+2250700000002',
            },
            logement=logement,
        )
        self.assertFalse(invalid_counts.is_valid())
        self.assertIn('nombre_personnes', invalid_counts.errors)
        self.assertIn('nombre_chambres', invalid_counts.errors)

    def test_booking_uses_seasonal_rates_and_keeps_the_confirmed_total(self):
        owner = User.objects.create_user(
            username='owner_seasonal_rate',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Hôtel tarif saisonnier',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )
        arrival = timezone.localdate() + timedelta(days=2)
        departure = arrival + timedelta(days=2)
        DisponibiliteCalendrier.objects.create(
            logement=logement,
            date=arrival,
            prix_special=15000,
        )
        DisponibiliteCalendrier.objects.create(
            logement=logement,
            date=arrival + timedelta(days=1),
            prix_special=20000,
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {
                'date_arrivee': arrival.isoformat(),
                'date_depart': departure.isoformat(),
                'nombre_personnes': 1,
                'nombre_chambres': 1,
                'client_nom': 'Client saisonnier',
                'client_email': 'seasonal@example.com',
                'client_telephone': '+2250700000000',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        reservation = Reservation.objects.get(logement=logement)
        self.assertEqual(reservation.prix_total, 35000)
        self.assertEqual(reservation.montant_final, 35000)
        DisponibiliteCalendrier.objects.filter(logement=logement).update(prix_special=99999)
        reservation.statut = 'completed'
        reservation.save()
        reservation.refresh_from_db()
        self.assertEqual(reservation.prix_total, 35000)

    def test_booking_page_explains_remote_reservation_and_payment_on_arrival(self):
        owner = User.objects.create_user(
            username='owner_remote_booking',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Hôtel à réserver en ligne',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
        )

        response = self.client.get(
            reverse('logement:reserver_logement', args=[logement.id]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Comment se déroule votre réservation ?')
        self.assertContains(response, 'Choisissez votre mode de paiement')
        self.assertContains(response, 'règlement sur place')
        self.assertContains(response, 'identité vérifiée')

    def test_anonymous_user_cannot_create_a_reservation(self):
        self.client.logout()
        logement = Logement.objects.create(
            titre='Hôtel réservé aux comptes vérifiés',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=User.objects.create_user(
                username='owner_guest_booking',
                password='StrongPassword123!',
            ),
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {},
        )

        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?{urlencode({'next': reverse('logement:reserver_logement', args=[logement.id])})}",
        )
        self.assertFalse(Reservation.objects.filter(logement=logement).exists())

    def test_identity_documents_must_be_approved_before_reserving(self):
        unverified_user = User.objects.create_user(
            username='unverified_booking_customer',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Hôtel vérifié',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=User.objects.create_user(
                username='owner_unverified_booking',
                password='StrongPassword123!',
            ),
        )
        self.client.force_login(unverified_user)

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {},
        )

        self.assertRedirects(response, reverse('accounts:verification_docs'))
        self.assertFalse(Reservation.objects.filter(logement=logement).exists())

    def test_reservations_hotel_et_residence_proposent_paiement_en_ligne_ou_sur_place(self):
        for account_type in ('hotel', 'residence'):
            with self.subTest(account_type=account_type):
                owner = User.objects.create_user(
                    username=f'owner_{account_type}_cash',
                    password='StrongPassword123!',
                )
                logement = Logement.objects.create(
                    titre=f'Logement {account_type}',
                    description='Description test',
                    ville='Abidjan',
                    account_type=account_type,
                    prix_par_nuit=10000,
                    proprietaire=owner,
                )

                response = self.client.post(
                    reverse('logement:reserver_logement', args=[logement.id]),
                    {
                        'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                        'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                        'nombre_personnes': 1,
                        'nombre_chambres': 1,
                        'client_nom': 'Client Test',
                        'client_email': 'client@example.com',
                        'client_telephone': '+2250700000000',
                        'remarques': '',
                    },
                )

                reservation = Reservation.objects.get(logement=logement)
                self.assertRedirects(
                    response,
                    reverse('logement:paiement', args=[reservation.id]),
                )
                self.assertEqual(reservation.statut, 'confirmed')
                self.assertFalse(reservation.paye)
                paiement = Paiement.objects.get(reservation=reservation)
                self.assertEqual(paiement.methode, 'cash')
                self.assertEqual(paiement.statut, 'pending')
                self.assertEqual(paiement.montant, reservation.montant_final)

                payment_page = self.client.get(
                    reverse('logement:paiement', args=[reservation.id])
                )
                self.assertEqual(payment_page.status_code, 200)
                self.assertContains(payment_page, 'SasPay')
                self.assertContains(payment_page, "Paiement à l'arrivée")
                self.assertContains(payment_page, 'Orange Money')
                self.assertContains(payment_page, 'MTN MoMo')

                cash_response = self.client.post(
                    reverse('logement:paiement', args=[reservation.id]),
                    {'payment_method': 'cash'},
                )
                self.assertEqual(cash_response.status_code, 200)
                self.assertEqual(
                    cash_response.json()['redirect_url'],
                    reverse('logement:confirmation_reservation', args=[reservation.id]),
                )
                confirmation = self.client.get(
                    reverse('logement:confirmation_reservation', args=[reservation.id])
                )
                self.assertContains(confirmation, 'Réglez le montant total')
                self.assertContains(confirmation, 'Informations du voyageur')
                self.assertContains(confirmation, 'Client Test')
                self.assertContains(confirmation, f'RES-{reservation.id}')
                self.assertContains(confirmation, 'Imprimer la fiche')

    def test_tarif_journalier_est_obligatoire_a_la_publication_professionnelle(self):
        self.assertTrue(LogementHotelForm().fields['prix_par_nuit'].required)
        self.assertEqual(str(LogementHotelForm().fields['prix_par_nuit'].min_value), '0.01')
        residence_form = LogementResidenceForm()
        self.assertTrue(residence_form.fields['prix_par_nuit'].required)
        self.assertEqual(str(residence_form.fields['prix_par_nuit'].min_value), '0.01')
        self.assertEqual(residence_form.fields['prix_par_nuit'].label, 'Prix par jour')
        self.assertIn('latitude', residence_form.fields)
        self.assertIn('longitude', residence_form.fields)
        self.assertNotIn('prix_par_mois', residence_form.fields)
        self.assertNotIn('caution_mois', residence_form.fields)
        self.assertNotIn('frais_agence', residence_form.fields)
        self.assertNotIn('nombre_pieces', residence_form.fields)
        self.assertNotIn('unites_totales', residence_form.fields)
        self.assertEqual(residence_form.fields['duree_min_bail'].widget.input_type, 'number')
        self.assertEqual(residence_form.fields['duree_min_bail'].min_value, 1)

    def test_reservation_permet_de_choisir_une_categorie_et_applique_son_tarif(self):
        owner = User.objects.create_user(username='owner_categories', password='StrongPassword123!')
        etablissement = Etablissement.objects.create(
            proprietaire=owner,
            nom='Hôtel catégories',
            type_etablissement='hotel',
            ville='Abidjan',
        )
        logement_depart = Logement.objects.create(
            titre='Chambre simple',
            description='Chambre simple',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=owner,
            etablissement=etablissement,
        )
        logement_choisi = Logement.objects.create(
            titre='Suite familiale',
            description='Suite familiale',
            ville='Abidjan',
            account_type='hotel',
            type_logement='familiale',
            prix_par_nuit=25000,
            proprietaire=owner,
            etablissement=etablissement,
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement_depart.id]),
            {
                'categorie_logement': logement_choisi.id,
                'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                'nombre_personnes': 2,
                'nombre_chambres': 1,
                'client_nom': 'Client catégorie',
                'client_email': 'categories@example.com',
                'client_telephone': '+2250700000000',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        reservation = Reservation.objects.get()
        self.assertEqual(reservation.logement, logement_choisi)
        self.assertEqual(reservation.prix_par_nuit, 25000)
        self.assertEqual(reservation.montant_final, 50000)

    def test_reservation_hotel_utilise_le_logement_ouvert_si_aucune_categorie_n_est_choisie(self):
        owner = User.objects.create_user(username='owner_hotel_default', password='StrongPassword123!')
        etablissement = Etablissement.objects.create(
            proprietaire=owner,
            nom='Hôtel sans sélection obligatoire',
            type_etablissement='hotel',
            ville='Abidjan',
        )
        logement = Logement.objects.create(
            titre='Chambre ouverte depuis sa fiche',
            description='Chambre standard',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=18000,
            proprietaire=owner,
            etablissement=etablissement,
        )
        Logement.objects.create(
            titre='Suite dans le même hôtel',
            description='Suite',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=35000,
            proprietaire=owner,
            etablissement=etablissement,
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {
                'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                'nombre_personnes': 1,
                'nombre_chambres': 1,
                'client_nom': 'Client hôtel',
                'client_email': 'hotel@example.com',
                'client_telephone': '+2250700000000',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        reservation = Reservation.objects.get()
        self.assertEqual(reservation.logement, logement)
        self.assertEqual(reservation.prix_par_nuit, 18000)
        self.assertEqual(reservation.montant_final, 36000)

    def test_reservation_explique_quand_aucune_categorie_n_a_de_tarif(self):
        owner = User.objects.create_user(username='owner_no_daily_rate', password='StrongPassword123!')
        etablissement = Etablissement.objects.create(
            proprietaire=owner,
            nom='Résidence sans tarif journalier',
            type_etablissement='residence',
            ville='Abidjan',
        )
        logement = Logement.objects.create(
            titre='Studio mensuel',
            description='Studio',
            ville='Abidjan',
            account_type='residence',
            proprietaire=owner,
            etablissement=etablissement,
        )
        Logement.objects.create(
            titre='Appartement mensuel',
            description='Appartement',
            ville='Abidjan',
            account_type='residence',
            proprietaire=owner,
            etablissement=etablissement,
        )

        response = self.client.get(
            reverse('logement:reserver_logement', args=[logement.id])
        )
        form = response.context['form']

        self.assertEqual(response.status_code, 200)
        self.assertNotIn('categorie_logement', form.fields)
        self.assertIn('tarif journalier', form.category_message)
        self.assertContains(response, form.category_message)

    def test_reservation_preselectionne_la_categorie_choisie_parmi_tarifs_mensuels_et_journaliers(self):
        owner = User.objects.create_user(username='owner_one_daily_rate', password='StrongPassword123!')
        etablissement = Etablissement.objects.create(
            proprietaire=owner,
            nom='Résidence avec un tarif journalier',
            type_etablissement='residence',
            ville='Abidjan',
        )
        logement_depart = Logement.objects.create(
            titre='Studio mensuel',
            description='Studio',
            ville='Abidjan',
            account_type='residence',
            prix_par_mois=200000,
            proprietaire=owner,
            etablissement=etablissement,
        )
        logement_reservable = Logement.objects.create(
            titre='Appartement à la nuitée',
            description='Appartement',
            ville='Abidjan',
            account_type='residence',
            prix_par_nuit=15000,
            proprietaire=owner,
            etablissement=etablissement,
        )

        form = ReservationForm(logement=logement_depart)

        self.assertIn('categorie_logement', form.fields)
        self.assertEqual(form.initial['categorie_logement'], logement_depart.pk)
        self.assertSetEqual(
            set(form.fields['categorie_logement'].queryset.values_list('pk', flat=True)),
            {logement_depart.pk, logement_reservable.pk},
        )

    def test_reservation_residence_utilise_le_tarif_journalier_et_non_le_mensuel(self):
        owner = User.objects.create_user(username='owner_residence_daily', password='StrongPassword123!')
        logement = Logement.objects.create(
            titre='Studio en résidence',
            description='Studio',
            ville='Abidjan',
            account_type='residence',
            prix_par_nuit=12000,
            prix_par_mois=200000,
            proprietaire=owner,
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {
                'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=3)).isoformat(),
                'nombre_personnes': 1,
                'nombre_chambres': 1,
                'client_nom': 'Client résidence',
                'client_email': 'residence@example.com',
                'client_telephone': '+2250700000000',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        reservation = Reservation.objects.get(logement=logement)
        self.assertEqual(reservation.prix_par_nuit, 12000)
        self.assertEqual(reservation.montant_final, 12000)

    def test_reservation_residence_mensuelle_est_proratee_et_reservable_par_dates(self):
        owner = User.objects.create_user(username='owner_monthly_booking', password='StrongPassword123!')
        etablissement = Etablissement.objects.create(
            proprietaire=owner,
            nom='Résidence au tarif mensuel',
            type_etablissement='residence',
            ville='Abidjan',
        )
        logement_depart = Logement.objects.create(
            titre='Studio mensuel',
            description='Studio',
            ville='Abidjan',
            account_type='residence',
            prix_par_mois=200000,
            proprietaire=owner,
            etablissement=etablissement,
        )
        logement_choisi = Logement.objects.create(
            titre='Appartement mensuel',
            description='Appartement',
            ville='Abidjan',
            account_type='residence',
            prix_par_mois=300000,
            proprietaire=owner,
            etablissement=etablissement,
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement_depart.id]),
            {
                'categorie_logement': logement_choisi.id,
                'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                'nombre_personnes': 2,
                'nombre_chambres': 1,
                'client_nom': 'Client résidence mensuelle',
                'client_email': 'monthly@example.com',
                'client_telephone': '+2250700000000',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        reservation = Reservation.objects.get(logement=logement_choisi)
        self.assertEqual(str(reservation.prix_par_nuit), '10000.00')
        self.assertEqual(str(reservation.montant_final), '20000.00')

    def test_reservation_utilise_le_prix_legacy_si_prix_par_nuit_est_vide(self):
        logement = Logement.objects.create(
            titre='Annonce legacy',
            description='Description test',
            ville='Abidjan',
            quartier='Plateaux',
            account_type='hotel',
            prix=10000,
            proprietaire=User.objects.create_user(
                username='owner_legacy',
                password='StrongPassword123!',
            ),
        )

        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {
                'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                'nombre_personnes': 1,
                'nombre_chambres': 1,
                'client_nom': 'Client Legacy',
                'client_email': 'legacy@example.com',
                'client_telephone': '+2250700000000',
                'remarques': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        reservation = Reservation.objects.get(logement=logement)
        self.assertEqual(reservation.prix_par_nuit, 10000)
        self.assertEqual(reservation.montant_final, 20000)
        self.assertEqual(reservation.client_user, self.customer)

    def test_un_proprietaire_ne_peut_pas_reserver_son_propre_logement(self):
        owner = self.create_verified_user('owner_resa')
        logement = Logement.objects.create(
            titre='Villa du propriétaire',
            description='Description test',
            ville='Abidjan',
            quartier='Plateaux',
            account_type='hotel',
            prix_par_nuit=15000,
            nombre_chambres=1,
            proprietaire=owner,
        )

        self.client.login(username='owner_resa', password='StrongPassword123!')
        response = self.client.post(
            reverse('logement:reserver_logement', args=[logement.id]),
            {
                'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
                'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
                'nombre_personnes': 2,
                'nombre_chambres': 1,
                'client_nom': 'Owner Test',
                'client_email': 'owner@example.com',
                'client_telephone': '+2250700000000',
                'remarques': 'Essai interdit',
            },
            follow=True,
        )

        self.assertEqual(Reservation.objects.filter(logement=logement).count(), 0)
        self.assertContains(response, 'Vous ne pouvez pas réserver votre propre annonce')

    def test_reservations_concurrentes_sont_attribuees_a_des_chambres_distinctes(self):
        owner = User.objects.create_user(username='owner_inventory', password='StrongPassword123!')
        logement = Logement.objects.create(
            titre='Hôtel deux chambres',
            description='Description test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            unites_totales=2,
            proprietaire=owner,
        )
        url = reverse('logement:reserver_logement', args=[logement.id])
        reservation_data = {
            'date_arrivee': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'date_depart': (timezone.localdate() + timedelta(days=4)).isoformat(),
            'nombre_personnes': 1,
            'nombre_chambres': 1,
            'client_nom': 'Client Test',
            'client_email': 'client@example.com',
            'client_telephone': '+2250700000000',
            'remarques': '',
        }

        first_response = self.client.post(url, reservation_data)
        second_response = self.client.post(url, reservation_data)

        self.assertEqual(first_response.status_code, 302)
        self.assertEqual(second_response.status_code, 302)
        reservations = list(Reservation.objects.filter(logement=logement).order_by('id'))
        self.assertEqual(len(reservations), 2)
        self.assertEqual(reservations[0].unites.count(), 1)
        self.assertEqual(reservations[1].unites.count(), 1)
        self.assertNotEqual(
            reservations[0].unites.get().pk,
            reservations[1].unites.get().pk,
        )

        full_response = self.client.post(url, reservation_data)

        self.assertEqual(full_response.status_code, 200)
        self.assertContains(full_response, 'Il ne reste pas assez de chambres')
        self.assertEqual(Reservation.objects.filter(logement=logement).count(), 2)


class ReservationListViewTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username='hotel_owner',
            password='StrongPassword123!',
        )
        self.owner.profile.account_type = 'hotel'
        self.owner.profile.save()
        self.logement = Logement.objects.create(
            titre='Chambre vue mer',
            description='Chambre de test',
            ville='Abidjan',
            account_type='hotel',
            proprietaire=self.owner,
        )
        self.client_user = User.objects.create_user(
            username='reservation_client',
            first_name='Aminata',
            last_name='Diallo',
            email='aminata@example.com',
            password='StrongPassword123!',
        )
        self.reservation = Reservation.objects.create(
            logement=self.logement,
            client_user=self.client_user,
            client_nom='Aminata Diallo',
            client_email='aminata@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 10, 10),
            date_depart=date(2026, 10, 12),
            nombre_personnes=2,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=2,
            prix_total=20000,
            montant_final=20000,
            statut='confirmed',
            paye=True,
        )
        self.reservation.unites.set(self.logement.unites.filter(numero='1'))
        self.client.login(username='hotel_owner', password='StrongPassword123!')

    def test_reservations_affichent_client_chambre_sejour_et_statut(self):
        response = self.client.get(reverse('logement:mes_reservations'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aminata Diallo')
        self.assertContains(response, 'Chambre vue mer')
        self.assertContains(response, '10/10/2026')
        self.assertContains(response, '12/10/2026')
        self.assertContains(response, '1 chambre réservée')
        self.assertContains(response, 'Chambre n° 1')
        self.assertContains(response, 'Payée')

    def test_recherche_et_filtre_statut_sont_appliques(self):
        response = self.client.get(
            reverse('logement:mes_reservations'),
            {'q': 'aminata@example.com', 'statut': 'confirmed'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aminata Diallo')
        self.assertEqual(response.context['nb_reservations'], 1)

    def test_arrivee_et_depart_conservent_l_historique_et_liberent_la_chambre(self):
        url = reverse('logement:changer_statut_reservation', args=[self.reservation.pk])
        today = timezone.localdate()
        self.reservation.date_arrivee = today
        self.reservation.date_depart = today + timedelta(days=1)
        self.reservation.save(update_fields=['date_arrivee', 'date_depart', 'updated_at'])

        arrival_response = self.client.post(url, {'action': 'check_in'})

        self.assertRedirects(arrival_response, reverse('logement:mes_reservations'))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'checked_in')
        self.assertEqual(self.logement.reserved_units_for_date(today), 1)
        self.assertEqual(self.logement.available_units_for_date(today), 0)

        duplicate_arrival_response = self.client.post(url, {'action': 'check_in'})
        self.assertRedirects(duplicate_arrival_response, reverse('logement:mes_reservations'))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'checked_in')

        departure_response = self.client.post(url, {'action': 'check_out'})

        self.assertRedirects(departure_response, reverse('logement:mes_reservations'))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'completed')
        self.assertTrue(Reservation.objects.filter(pk=self.reservation.pk).exists())
        self.assertEqual(self.logement.reserved_units_for_date(today), 0)
        self.assertEqual(self.logement.available_units_for_date(today), 1)

    def test_seul_le_proprietaire_peut_cloturer_une_reservation(self):
        other_owner = User.objects.create_user(
            username='other_hotel_owner',
            password='StrongPassword123!',
        )
        self.client.force_login(other_owner)

        response = self.client.post(
            reverse('logement:changer_statut_reservation', args=[self.reservation.pk]),
            {'action': 'check_out'},
        )

        self.assertEqual(response.status_code, 404)
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'confirmed')

    def test_owner_can_cancel_upcoming_reservation_and_paid_payment_stays_for_manual_refund(self):
        today = timezone.localdate()
        self.reservation.date_arrivee = today + timedelta(days=1)
        self.reservation.date_depart = today + timedelta(days=3)
        self.reservation.save(update_fields=['date_arrivee', 'date_depart', 'updated_at'])
        payment = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='mobile_money',
            statut='completed',
        )
        response = self.client.post(
            reverse('logement:annuler_reservation', args=[self.reservation.pk]),
        )

        self.assertRedirects(response, reverse('logement:mes_reservations'))
        self.reservation.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'cancelled')
        self.assertEqual(payment.statut, 'completed')
        self.assertEqual(len(self.logement.available_units_for_period(
            self.reservation.date_arrivee,
            self.reservation.date_depart,
        )), 1)
        self.assertTrue(Notification.objects.filter(
            recipient=self.client_user,
            related_reservation_id=self.reservation.pk,
            title='Réservation annulée',
        ).exists())

    def test_client_can_cancel_reservation_and_pending_payment_is_cancelled(self):
        today = timezone.localdate()
        self.reservation.date_arrivee = today + timedelta(days=1)
        self.reservation.date_depart = today + timedelta(days=2)
        self.reservation.save(update_fields=['date_arrivee', 'date_depart', 'updated_at'])
        self.logement.politique_annulation = 'Remboursement selon les conditions convenues.'
        self.logement.save(update_fields=['politique_annulation'])
        payment = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='cash',
            statut='pending',
        )
        self.client.force_login(self.client_user)

        response = self.client.post(
            reverse('logement:annuler_reservation', args=[self.reservation.pk]),
        )

        self.assertRedirects(response, reverse(
            'logement:confirmation_reservation',
            args=[self.reservation.pk],
        ))
        self.reservation.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'cancelled')
        self.assertEqual(payment.statut, 'cancelled')
        self.assertTrue(Notification.objects.filter(
            recipient=self.owner,
            related_reservation_id=self.reservation.pk,
            title='Annulation de réservation',
        ).exists())
        confirmation = self.client.get(reverse(
            'logement:confirmation_reservation',
            args=[self.reservation.pk],
        ))
        self.assertContains(confirmation, 'Réservation annulée')
        self.assertContains(confirmation, 'Remboursement selon les conditions convenues.')
        self.assertNotContains(confirmation, 'Annuler la réservation')

        response = self.client.get(reverse('logement:mes_reservations_client'))
        self.assertContains(response, 'Annulée')
        self.assertNotContains(response, 'Annuler la réservation')

    def test_guest_can_cancel_only_reservation_in_their_session(self):
        today = timezone.localdate()
        self.reservation.client_user = None
        self.reservation.date_arrivee = today + timedelta(days=1)
        self.reservation.date_depart = today + timedelta(days=2)
        self.reservation.save(update_fields=[
            'client_user', 'date_arrivee', 'date_depart', 'updated_at',
        ])
        self.client.logout()
        session = self.client.session
        session['guest_reservation_ids'] = [str(self.reservation.pk)]
        session.save()

        response = self.client.post(
            reverse('logement:annuler_reservation', args=[self.reservation.pk]),
        )

        self.assertRedirects(response, reverse(
            'logement:confirmation_reservation',
            args=[self.reservation.pk],
        ))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'cancelled')

    def test_owner_cannot_cancel_after_arrival_or_check_in(self):
        today = timezone.localdate()
        self.reservation.date_arrivee = today - timedelta(days=1)
        self.reservation.date_depart = today + timedelta(days=1)
        self.reservation.save(update_fields=['date_arrivee', 'date_depart', 'updated_at'])

        response = self.client.post(
            reverse('logement:annuler_reservation', args=[self.reservation.pk]),
        )

        self.assertRedirects(response, reverse('logement:mes_reservations'))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'confirmed')

        self.reservation.date_arrivee = today
        self.reservation.statut = 'checked_in'
        self.reservation.save(update_fields=['date_arrivee', 'statut', 'updated_at'])
        self.client.post(reverse('logement:annuler_reservation', args=[self.reservation.pk]))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'checked_in')

    def test_owner_can_record_refund_only_after_cancellation(self):
        self.reservation.statut = 'cancelled'
        self.reservation.paye = True
        self.reservation.save(update_fields=['statut', 'paye', 'updated_at'])
        payment = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='mobile_money',
            statut='completed',
        )

        response = self.client.post(
            reverse('logement:marquer_paiement_rembourse', args=[payment.pk]),
        )

        self.assertRedirects(response, reverse('logement:mes_paiements'))
        payment.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(payment.statut, 'refunded')
        self.assertFalse(self.reservation.paye)

    def test_late_payment_confirmation_does_not_restore_cancelled_reservation(self):
        self.reservation.statut = 'cancelled'
        self.reservation.paye = False
        self.reservation.save(update_fields=['statut', 'paye', 'updated_at'])
        payment = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='mobile_money',
            statut='cancelled',
        )
        from .cinetpay_paiement import appliquer_statut

        appliquer_statut(payment.pk, 'SUCCESS')

        self.reservation.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'cancelled')
        self.assertTrue(self.reservation.paye)
        self.assertEqual(payment.statut, 'completed')

    def test_proprietaire_peut_enregistrer_un_paiement_especes_recu(self):
        self.reservation.paye = False
        self.reservation.save(update_fields=['paye'])
        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='cash',
            statut='pending',
        )
        payments_page = self.client.get(reverse('logement:mes_paiements'))
        self.assertContains(payments_page, 'Confirmer le paiement reçu')

        response = self.client.post(
            reverse('logement:confirmer_paiement_especes', args=[paiement.pk]),
        )

        self.assertRedirects(response, reverse('logement:mes_paiements'))
        paiement.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(paiement.statut, 'completed')
        self.assertIsNotNone(paiement.completed_at)
        self.assertTrue(self.reservation.paye)
        self.assertNotContains(
            self.client.get(reverse('logement:mes_paiements')),
            'Confirmer le paiement reçu',
        )

    def test_paiement_especes_reste_en_attente_si_la_base_est_verrouillee(self):
        self.reservation.paye = False
        self.reservation.save(update_fields=['paye'])
        paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=self.reservation.montant_final,
            methode='cash',
            statut='pending',
        )

        with mock.patch(
            'logement.views.Paiement.save',
            side_effect=OperationalError('database is locked'),
        ):
            response = self.client.post(
                reverse('logement:confirmer_paiement_especes', args=[paiement.pk]),
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'La base de données est temporairement occupée')
        paiement.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(paiement.statut, 'pending')
        self.assertFalse(self.reservation.paye)

    def test_arrivee_ne_peut_pas_etre_enregistree_hors_dates_du_sejour(self):
        today = timezone.localdate()
        self.reservation.date_arrivee = today + timedelta(days=2)
        self.reservation.date_depart = today + timedelta(days=3)
        self.reservation.save(update_fields=['date_arrivee', 'date_depart', 'updated_at'])

        response = self.client.post(
            reverse('logement:changer_statut_reservation', args=[self.reservation.pk]),
            {'action': 'check_in'},
        )

        self.assertRedirects(response, reverse('logement:mes_reservations'))
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'confirmed')


class ReservationCalendarTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username='calendar_owner',
            password='StrongPassword123!',
        )
        self.owner.profile.account_type = 'hotel'
        self.owner.profile.save()
        self.logement = Logement.objects.create(
            titre='Chambres du calendrier',
            description='Logement de test',
            ville='Abidjan',
            account_type='hotel',
            unites_totales=3,
            proprietaire=self.owner,
        )
        self.client.login(username='calendar_owner', password='StrongPassword123!')

    def create_reservation(self, name, arrival, departure, rooms, status='confirmed'):
        return Reservation.objects.create(
            logement=self.logement,
            client_nom=name,
            client_email=f'{name.lower().replace(" ", ".")}@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date.fromisoformat(arrival),
            date_depart=date.fromisoformat(departure),
            nombre_personnes=rooms,
            nombre_chambres=rooms,
            prix_par_nuit=10000,
            nombre_nuits=(date.fromisoformat(departure) - date.fromisoformat(arrival)).days,
            prix_total=10000,
            montant_final=10000,
            statut=status,
        )

    def test_calendrier_indique_chambres_occupees_et_reservations_par_date(self):
        confirmed = self.create_reservation('Client Confirme', '2026-10-10', '2026-10-12', 2)
        confirmed.unites.set(self.logement.unites.filter(numero__in=['1', '2']))
        pending = self.create_reservation('Client Attente', '2026-10-11', '2026-10-13', 1, 'pending')
        pending.unites.set(self.logement.unites.filter(numero='3'))
        self.create_reservation('Client Annule', '2026-10-11', '2026-10-13', 1, 'cancelled')

        response = self.client.get(
            reverse('logement:calendrier_reservations'),
            {'year': 2026, 'month': 10, 'logement': self.logement.id},
        )

        self.assertEqual(response.status_code, 200)
        days = {day['number']: day for day in response.context['days'] if day}
        self.assertEqual(days[10]['reserved_units'], 2)
        self.assertEqual(days[11]['reserved_units'], 3)
        self.assertEqual(days[11]['available_units'], 0)
        self.assertEqual(days[12]['reserved_units'], 1)
        self.assertEqual(days[13]['reserved_units'], 0)
        self.assertContains(response, 'Client Confirme')
        self.assertContains(response, 'Client Attente')
        self.assertContains(response, 'n°1')
        self.assertContains(response, 'n°2')
        self.assertContains(response, 'n°3')
        self.assertNotContains(response, 'Client Annule')

    def test_calendrier_garde_une_chambre_occupee_pendant_le_sejour(self):
        checked_in = self.create_reservation(
            'Client En Séjour',
            '2026-10-10',
            '2026-10-12',
            1,
            'checked_in',
        )
        checked_in.unites.set(self.logement.unites.filter(numero='1'))

        response = self.client.get(
            reverse('logement:calendrier_reservations'),
            {'year': 2026, 'month': 10, 'logement': self.logement.id},
        )

        self.assertEqual(response.status_code, 200)
        days = {day['number']: day for day in response.context['days'] if day}
        self.assertEqual(days[10]['reserved_units'], 1)
        self.assertEqual(days[10]['available_units'], 2)
        self.assertEqual(days[10]['label'], 'En séjour')
        self.assertContains(response, 'Client En Séjour')

    def test_proprietaire_peut_definir_un_tarif_saisonnier_sur_une_periode(self):
        response = self.client.post(
            reverse('logement:calendrier_reservations'),
            {
                'action': 'seasonal_price',
                'logement': self.logement.pk,
                'date_debut': '2026-10-10',
                'date_fin': '2026-10-12',
                'prix_special': '25000.00',
            },
        )

        self.assertRedirects(
            response,
            f"{reverse('logement:calendrier_reservations')}?year=2026&month=10&logement={self.logement.pk}",
        )
        self.assertEqual(
            DisponibiliteCalendrier.objects.filter(logement=self.logement).count(),
            3,
        )
        response = self.client.get(
            reverse('logement:calendrier_reservations'),
            {'year': 2026, 'month': 10, 'logement': self.logement.pk},
        )
        days = {day['number']: day for day in response.context['days'] if day}
        self.assertEqual(days[10]['special_price'], 25000)
        self.assertEqual(days[12]['special_price'], 25000)
        self.assertContains(response, 'Tarif saisonnier')


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class EtablissementStaffAccessTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            username='staff_owner',
            email='owner@example.com',
            password='StrongPassword123!',
        )
        self.etablissement = Etablissement.objects.create(
            proprietaire=self.owner,
            nom='Hôtel équipe',
            type_etablissement='hotel',
            ville='Abidjan',
        )
        self.logement = Logement.objects.create(
            titre='Chambre équipe',
            description='Chambre de test',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=self.owner,
            etablissement=self.etablissement,
        )
        self.reservation = Reservation.objects.create(
            logement=self.logement,
            client_nom='Client équipe',
            client_email='client-equipe@example.com',
            client_telephone='+2250700000000',
            date_arrivee=timezone.localdate(),
            date_depart=timezone.localdate() + timedelta(days=1),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=1,
            prix_total=10000,
            montant_final=10000,
            statut='confirmed',
        )
        self.paiement = Paiement.objects.create(
            reservation=self.reservation,
            montant=10000,
            methode='cash',
            statut='pending',
        )

    def create_employee(self, username, role):
        user = User.objects.create_user(
            username=username,
            email=f'{username}@example.com',
            password='StrongPassword123!',
        )
        EmployeEtablissement.objects.create(
            etablissement=self.etablissement,
            user=user,
            role=role,
        )
        return user

    def create_invitation(self, email='reception@example.com', role='receptionniste'):
        return InvitationEmployeEtablissement.objects.create(
            etablissement=self.etablissement,
            email=email,
            role=role,
            invited_by=self.owner,
            expires_at=timezone.now() + timedelta(days=7),
        )

    def test_owner_can_invite_an_employee_and_send_the_account_link(self):
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse('logement:equipe_etablissement'),
            {
                'action': 'inviter',
                'email': 'reception@example.com',
                'role': 'receptionniste',
            },
        )

        self.assertRedirects(response, reverse('logement:equipe_etablissement'))
        invitation = InvitationEmployeEtablissement.objects.get(email='reception@example.com')
        self.assertEqual(invitation.etablissement, self.etablissement)
        self.assertEqual(invitation.role, 'receptionniste')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(str(invitation.token), mail.outbox[0].body)

    def test_new_employee_creates_an_account_and_accepts_invitation(self):
        invitation = self.create_invitation()
        url = reverse('logement:accepter_invitation_employe', args=[invitation.token])
        self.assertEqual(self.client.get(url).status_code, 200)

        response = self.client.post(url, {
            'first_name': 'Nadia',
            'last_name': 'Kouassi',
            'username': 'nadia_reception',
            'ville': 'Abidjan',
            'telephone': '+2250700000000',
            'password1': 'StrongPassword123!X',
            'password2': 'StrongPassword123!X',
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('accounts:dashboard'))
        employee = User.objects.get(username='nadia_reception')
        self.assertEqual(employee.email, invitation.email)
        self.assertEqual(employee.profile.account_type, 'individu')
        self.assertEqual(employee.profile.role, 'locataire')
        assignment = EmployeEtablissement.objects.get(user=employee)
        self.assertEqual(assignment.role, 'receptionniste')
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)

    def test_existing_employee_must_be_logged_in_to_accept(self):
        employee = User.objects.create_user(
            username='existing_reception',
            email='reception@example.com',
            password='StrongPassword123!',
        )
        invitation = self.create_invitation()
        url = reverse('logement:accepter_invitation_employe', args=[invitation.token])

        response = self.client.get(url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('accounts:login'), response.url)

        self.client.force_login(employee)
        response = self.client.post(url, {'action': 'accepter'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('accounts:dashboard'))
        self.assertEqual(
            EmployeEtablissement.objects.get(user=employee).role,
            'receptionniste',
        )
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)

    def test_wrong_logged_in_user_cannot_claim_an_invitation(self):
        invitation = self.create_invitation()
        other_user = User.objects.create_user(
            username='another_user',
            email='another@example.com',
            password='StrongPassword123!',
        )
        self.client.force_login(other_user)

        response = self.client.get(
            reverse('logement:accepter_invitation_employe', args=[invitation.token]),
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(EmployeEtablissement.objects.filter(user=other_user).exists())

    def test_expired_or_revoked_invitation_cannot_be_accepted(self):
        expired = self.create_invitation()
        expired.expires_at = timezone.now() - timedelta(minutes=1)
        expired.save(update_fields=['expires_at'])
        revoked = InvitationEmployeEtablissement.objects.create(
            etablissement=self.etablissement,
            email='revoked@example.com',
            role='receptionniste',
            invited_by=self.owner,
            expires_at=timezone.now() + timedelta(days=7),
            revoked_at=timezone.now(),
        )

        for invitation in (expired, revoked):
            response = self.client.get(
                reverse('logement:accepter_invitation_employe', args=[invitation.token]),
            )
            self.assertEqual(response.status_code, 410)

    def test_owner_can_resend_and_revoke_an_invitation(self):
        invitation = self.create_invitation()
        original_token = invitation.token
        self.client.force_login(self.owner)

        response = self.client.post(
            reverse('logement:equipe_etablissement'),
            {
                'action': 'renvoyer_invitation',
                'invitation_id': invitation.pk,
            },
        )
        self.assertRedirects(response, reverse('logement:equipe_etablissement'))
        invitation.refresh_from_db()
        self.assertNotEqual(invitation.token, original_token)
        self.assertEqual(len(mail.outbox), 1)

        response = self.client.post(
            reverse('logement:equipe_etablissement'),
            {
                'action': 'annuler_invitation',
                'invitation_id': invitation.pk,
            },
        )

        self.assertRedirects(response, reverse('logement:equipe_etablissement'))
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.revoked_at)

    def test_existing_hotel_account_can_open_team_before_publishing_a_listing(self):
        owner = User.objects.create_user(username='hotel_before_listing')
        owner.profile.account_type = 'hotel'
        owner.profile.ville = 'Abidjan'
        owner.profile.save(update_fields=['account_type', 'ville'])
        self.client.force_login(owner)

        response = self.client.get(reverse('logement:equipe_etablissement'))

        self.assertEqual(response.status_code, 200)
        etablissement = Etablissement.objects.get(proprietaire=owner)
        self.assertEqual(etablissement.type_etablissement, 'hotel')
        self.assertEqual(etablissement.ville, 'Abidjan')

    def test_receptionist_can_manage_arrivals_payments_but_not_calendar_blocks(self):
        receptionist = self.create_employee('staff_reception', 'receptionniste')
        self.client.force_login(receptionist)

        reservations = self.client.get(reverse('logement:mes_reservations'))
        self.assertEqual(reservations.status_code, 200)
        self.assertContains(reservations, 'Client équipe')
        self.assertNotContains(reservations, 'Annuler la réservation')

        payment_page = self.client.get(reverse('logement:mes_paiements'))
        self.assertEqual(payment_page.status_code, 200)
        self.assertContains(payment_page, 'Confirmer le paiement reçu')

        calendar = self.client.get(reverse('logement:calendrier_reservations'))
        self.assertEqual(calendar.status_code, 200)
        self.assertFalse(calendar.context['can_manage_calendar'])
        blocked_dates = self.client.post(
            reverse('logement:calendrier_reservations'),
            {
                'logement': self.logement.pk,
                'date_debut': timezone.localdate().isoformat(),
                'date_fin': (timezone.localdate() + timedelta(days=1)).isoformat(),
                'motif': 'Maintenance',
            },
        )
        self.assertEqual(blocked_dates.status_code, 403)

        self.client.post(
            reverse('logement:changer_statut_reservation', args=[self.reservation.pk]),
            {'action': 'check_in'},
        )
        self.reservation.refresh_from_db()
        self.assertEqual(self.reservation.statut, 'checked_in')

    def test_receptionist_can_confirm_cash_but_cannot_manage_refunds(self):
        receptionist = self.create_employee('staff_reception_cashier', 'receptionniste')
        self.client.force_login(receptionist)

        payments = self.client.get(reverse('logement:mes_paiements'))
        self.assertEqual(payments.status_code, 200)
        self.assertContains(payments, 'Confirmer le paiement reçu')
        self.assertEqual(
            self.client.get(reverse('logement:mes_reservations')).status_code,
            200,
        )
        self.assertRedirects(
            self.client.get(reverse('accounts:dashboard')),
            reverse('logement:mes_reservations'),
        )

        response = self.client.post(
            reverse('logement:confirmer_paiement_especes', args=[self.paiement.pk]),
        )
        self.assertRedirects(response, reverse('logement:mes_paiements'))
        self.paiement.refresh_from_db()
        self.reservation.refresh_from_db()
        self.assertEqual(self.paiement.statut, 'completed')
        self.assertTrue(self.reservation.paye)

        self.reservation.statut = 'cancelled'
        self.reservation.save(update_fields=['statut', 'updated_at'])
        response = self.client.post(
            reverse('logement:marquer_paiement_rembourse', args=[self.paiement.pk]),
        )
        self.assertEqual(response.status_code, 403)
        self.paiement.refresh_from_db()
        self.assertEqual(self.paiement.statut, 'completed')

    def test_manager_can_view_statistics_and_is_not_allowed_to_manage_the_team(self):
        manager = self.create_employee('staff_manager', 'gerant')
        self.client.force_login(manager)

        self.assertEqual(
            self.client.get(reverse('logement:statistiques')).status_code,
            200,
        )
        self.assertRedirects(
            self.client.get(reverse('accounts:dashboard')),
            reverse('logement:mes_reservations'),
        )
        self.assertEqual(
            self.client.get(reverse('logement:equipe_etablissement')).status_code,
            403,
        )

    def test_employee_cannot_see_another_establishments_bookings(self):
        receptionist = self.create_employee('staff_isolated', 'receptionniste')
        other_owner = User.objects.create_user(username='other_staff_owner')
        other_establishment = Etablissement.objects.create(
            proprietaire=other_owner,
            nom='Autre hôtel',
            type_etablissement='hotel',
            ville='Abidjan',
        )
        other_logement = Logement.objects.create(
            titre='Chambre autre hôtel',
            description='Chambre de test',
            ville='Abidjan',
            account_type='hotel',
            proprietaire=other_owner,
            etablissement=other_establishment,
        )
        Reservation.objects.create(
            logement=other_logement,
            client_nom='Client confidentiel',
            client_email='secret@example.com',
            client_telephone='+2250700000001',
            date_arrivee=timezone.localdate(),
            date_depart=timezone.localdate() + timedelta(days=1),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=1,
            prix_total=10000,
            montant_final=10000,
            statut='confirmed',
        )
        self.client.force_login(receptionist)

        response = self.client.get(reverse('logement:mes_reservations'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Client équipe')
        self.assertNotContains(response, 'Client confidentiel')


class AvisLogementTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='owner_reviews', password='StrongPassword123!')
        self.client_user = User.objects.create_user(username='client_reviews', password='StrongPassword123!')
        self.logement = Logement.objects.create(
            titre='Appartement avis',
            description='Description',
            ville='Abidjan',
            account_type='hotel',
            prix_par_nuit=10000,
            proprietaire=self.owner,
        )

    def make_reservation(self, statut='completed', date_depart='2026-09-10'):
        return Reservation.objects.create(
            logement=self.logement,
            client_user=self.client_user,
            client_nom='Client Reviews',
            client_email='reviews@example.com',
            client_telephone='+2250700000000',
            date_arrivee=date(2026, 9, 7),
            date_depart=date.fromisoformat(date_depart),
            nombre_personnes=1,
            nombre_chambres=1,
            prix_par_nuit=10000,
            nombre_nuits=3,
            prix_total=30000,
            montant_final=30000,
            statut=statut,
        )

    def test_un_client_ayant_termine_son_sejour_peut_publier(self):
        reservation = self.make_reservation()
        self.client.login(username='client_reviews', password='StrongPassword123!')

        response = self.client.post(
            reverse('logement:ajouter_avis', args=[self.logement.id]),
            {'note_logement': 5, 'note_proprietaire': 4, 'commentaire': 'Excellent séjour.'},
        )

        self.assertRedirects(response, reverse('logement:detail_logement', args=[self.logement.id]))
        self.assertTrue(AvisLogement.objects.filter(reservation=reservation, auteur=self.client_user).exists())

    def test_un_client_avec_sejour_non_termine_ne_peut_pas_publier(self):
        self.make_reservation(statut='confirmed', date_depart='2099-09-10')
        self.client.login(username='client_reviews', password='StrongPassword123!')

        self.client.post(
            reverse('logement:ajouter_avis', args=[self.logement.id]),
            {'note_logement': 5, 'note_proprietaire': 5, 'commentaire': 'Avis interdit.'},
        )

        self.assertFalse(AvisLogement.objects.exists())

    def test_un_sejour_ne_peut_pas_recevoir_deux_avis_du_meme_client(self):
        self.make_reservation()
        self.client.login(username='client_reviews', password='StrongPassword123!')
        url = reverse('logement:ajouter_avis', args=[self.logement.id])
        review_data = {
            'note_logement': 5,
            'note_proprietaire': 4,
            'commentaire': 'Excellent séjour.',
        }

        self.client.post(url, review_data)
        self.client.post(url, review_data)

        self.assertEqual(AvisLogement.objects.count(), 1)


class RechercheLogementTests(TestCase):
    def test_detail_logement_ignore_les_medias_sans_fichier(self):
        logement = Logement.objects.create(
            titre='Annonce avec médias incomplets',
            description='Description test',
            ville='Abidjan',
        )
        PhotoLogement.objects.create(logement=logement)
        VideoLogement.objects.create(logement=logement)

        response = self.client.get(
            reverse('logement:detail_logement', args=[logement.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aucune photo disponible')

    def test_detail_logement_affiche_la_carte_et_un_lien_itineraire(self):
        owner = User.objects.create_user(
            username='geolocated_listing_owner',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Résidence géolocalisée',
            description='Description test',
            ville='Abidjan',
            quartier='Angré',
            account_type='residence',
            latitude='5.336400',
            longitude='-4.026700',
            proprietaire=owner,
        )

        response = self.client.get(
            reverse('logement:detail_logement', args=[logement.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'listing-location-map')
        self.assertContains(response, 'google.com/maps/dir/')
        self.assertContains(response, '5.3364')
        self.assertContains(response, '-4.0267')

    def test_detail_logement_sans_coordonnees_propose_une_recherche_approximative(self):
        owner = User.objects.create_user(
            username='listing_without_coordinates_owner',
            password='StrongPassword123!',
        )
        logement = Logement.objects.create(
            titre='Résidence sans coordonnées',
            description='Description test',
            ville='Abidjan',
            quartier='Cocody',
            account_type='residence',
            proprietaire=owner,
        )

        response = self.client.get(
            reverse('logement:detail_logement', args=[logement.pk]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'listing-location-map')
        self.assertContains(response, 'google.com/maps/search/')
        self.assertContains(response, 'coordonnées exactes ne sont pas encore renseignées')

    def test_accueil_affiche_une_carte_pour_les_logements_geolocalises(self):
        logement = Logement.objects.create(
            titre='Logement géolocalisé',
            description='Description test',
            ville='Abidjan',
            account_type='individu',
            latitude='5.336400',
            longitude='-4.026700',
        )

        response = self.client.get(reverse('logement:home'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['map_items'], [{
            'id': logement.id,
            'title': 'Logement géolocalisé',
            'lat': 5.3364,
            'lng': -4.0267,
            'url': f'/logement/{logement.id}/',
        }])
        self.assertContains(response, 'listing-map')
        self.assertContains(response, 'map-items-data')
        self.assertContains(response, 'leaflet@1.9.4/dist/leaflet.js')

    def test_accueil_ne_charge_que_les_annonces_de_la_page_demandee(self):
        for index in range(13):
            Logement.objects.create(
                titre=f'Annonce {index}',
                description='Description test',
                ville='Abidjan',
                account_type='individu',
            )

        first_page = self.client.get(reverse('logement:home'))
        second_page = self.client.get(reverse('logement:home'), {'page': '2'})

        self.assertEqual(len(first_page.context['annonces']), 12)
        self.assertEqual(first_page.context['total_annonces'], 13)
        self.assertEqual(len(second_page.context['annonces']), 1)
        self.assertEqual(second_page.context['page_obj'].number, 2)

    def test_liste_tous_types_limite_chaque_categorie_a_une_page(self):
        for index in range(13):
            Logement.objects.create(
                titre=f'Hôtel {index}',
                description='Description test',
                ville='Abidjan',
                account_type='hotel',
            )

        first_page = self.client.get(reverse('logement:listings_all_types'))
        second_page = self.client.get(
            reverse('logement:listings_all_types'),
            {'hotel_page': '2'},
        )

        self.assertEqual(len(first_page.context['hotels']), 12)
        self.assertEqual(first_page.context['hotel_count'], 13)
        self.assertEqual(len(second_page.context['hotels']), 1)
        self.assertEqual(second_page.context['hotel_page'].number, 2)

    def test_filtre_avance_par_commune_prix_et_equipements(self):
        matching_owner = User.objects.create_user(username='matching_establishment_owner')
        matching_establishment = Etablissement.objects.create(
            proprietaire=matching_owner,
            nom='Résidence Cocody',
            type_etablissement='residence',
            ville='Abidjan',
            commune='Cocody',
            eau=True,
            electricite=True,
        )
        matching = Logement.objects.create(
            titre='Studio proche université',
            description='Meublé et connecté',
            ville='Abidjan',
            quartier='Angré',
            account_type='residence',
            etablissement=matching_establishment,
            type_logement='studio',
            prix=150000,
            nombre_chambres=1,
            meuble=True,
            wifi=True,
        )
        other_owner = User.objects.create_user(username='other_establishment_owner')
        other_establishment = Etablissement.objects.create(
            proprietaire=other_owner,
            nom='Résidence Yopougon',
            type_etablissement='residence',
            ville='Abidjan',
            commune='Yopougon',
        )
        Logement.objects.create(
            titre='Appartement éloigné',
            description='Autre annonce',
            ville='Abidjan',
            account_type='residence',
            etablissement=other_establishment,
            type_logement='appartement',
            prix=200000,
            nombre_chambres=2,
        )

        form = RechercheLogementForm({
            'q': 'Studio',
            'commune': 'Cocody',
            'quartier': 'Angré',
            'prix_max': '150000',
            'type_logement': 'studio',
            'wifi': '1',
            'meuble': '1',
            'eau': '1',
            'electricite': '1',
        })

        self.assertTrue(form.is_valid())
        results = _apply_logement_filters(Logement.objects.all(), form.cleaned_data)
        self.assertEqual(list(results), [matching])
