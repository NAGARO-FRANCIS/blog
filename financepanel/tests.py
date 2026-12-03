from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from finance.models import JournalAuditFinancier, TransactionFinanciere

from .access import grant_finance_access, revoke_finance_access
from .models import FinanceAccessGrant


class FinancePanelAccessTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.bootstrap = user_model.objects.create_superuser(
            username='finance-bootstrap',
            email='finance-bootstrap@example.test',
            password='strong-test-password',
        )
        self.owner = user_model.objects.create_user(
            username='platform-owner',
            email='owner@example.test',
            password='strong-test-password',
        )
        self.collaborator = user_model.objects.create_user(
            username='finance-collaborator',
            email='collaborator@example.test',
            password='strong-test-password',
            is_staff=True,
        )
        self.dashboard_url = reverse('financepanel:dashboard')

    def test_anonymous_user_is_redirected(self):
        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 302)

    def test_staff_and_superuser_without_explicit_grant_are_denied(self):
        staff_user = get_user_model().objects.create_user(
            username='ordinary-staff',
            password='strong-test-password',
            is_staff=True,
        )
        for user in (staff_user, self.bootstrap):
            with self.subTest(user=user.username):
                self.client.force_login(user)
                response = self.client.get(self.dashboard_url)
                self.assertEqual(response.status_code, 403)

    def test_finance_permission_without_explicit_grant_is_denied(self):
        permission = Permission.objects.get(
            content_type__app_label='finance',
            codename='access_ivoire_finance',
        )
        self.owner.user_permissions.add(permission)
        self.client.force_login(self.owner)

        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 403)

    def test_explicit_owner_grant_allows_non_staff_and_legacy_route(self):
        self.assertFalse(self.owner.is_staff)
        grant_finance_access(
            target_user=self.owner,
            actor=self.bootstrap,
            role=FinanceAccessGrant.Role.OWNER,
            reason='Owner access explicitly approved.',
        )
        self.client.force_login(self.owner)

        dashboard_response = self.client.get(self.dashboard_url)
        legacy_response = self.client.get(reverse('adminpanel:finance'))

        self.assertEqual(dashboard_response.status_code, 200)
        self.assertContains(dashboard_response, 'IVOIRE')
        self.assertEqual(legacy_response.status_code, 200)

    def test_owner_access_command_requires_an_explicit_target_and_reason(self):
        output = StringIO()
        call_command(
            'set_ivoire_finance_access',
            'grant',
            target_user_id=self.owner.pk,
            actor_user_id=self.bootstrap.pk,
            role=FinanceAccessGrant.Role.OWNER,
            reason='Verified platform owner.',
            stdout=output,
        )

        grant = FinanceAccessGrant.objects.get(target_user=self.owner)
        self.assertEqual(grant.role, FinanceAccessGrant.Role.OWNER)
        self.assertIn(f'user id {self.owner.pk}', output.getvalue())

        with self.assertRaises(CommandError):
            call_command(
                'set_ivoire_finance_access',
                'grant',
                target_user_id=self.collaborator.pk,
                actor_user_id=self.bootstrap.pk,
                reason='No role provided.',
                stdout=StringIO(),
            )

    def test_collaborator_can_only_open_dashboard(self):
        grant_finance_access(
            target_user=self.collaborator,
            actor=self.bootstrap,
            role=FinanceAccessGrant.Role.COLLABORATOR,
            reason='Limited dashboard access.',
        )
        self.client.force_login(self.collaborator)

        dashboard_response = self.client.get(self.dashboard_url)
        transactions_response = self.client.get(
            reverse('financepanel:transactions'),
        )

        self.assertEqual(dashboard_response.status_code, 200)
        self.assertEqual(transactions_response.status_code, 403)

    def test_revocation_is_immediate_and_logged(self):
        grant = grant_finance_access(
            target_user=self.collaborator,
            actor=self.bootstrap,
            role=FinanceAccessGrant.Role.COLLABORATOR,
            reason='Initial limited access.',
        )
        revoke_finance_access(
            target_user=self.collaborator,
            actor=self.bootstrap,
            reason='Access no longer required.',
        )

        self.client.force_login(self.collaborator)
        response = self.client.get(self.dashboard_url)

        self.assertEqual(response.status_code, 403)
        grant.refresh_from_db()
        self.assertIsNotNone(grant.revoked_at)
        self.assertEqual(
            JournalAuditFinancier.objects.filter(
                producer='financepanel.access',
                object_id=str(grant.pk),
            ).count(),
            2,
        )

    def test_dashboard_and_transaction_table_do_not_expose_customer_data(self):
        grant_finance_access(
            target_user=self.owner,
            actor=self.bootstrap,
            role=FinanceAccessGrant.Role.OWNER,
            reason='Owner dashboard access.',
        )
        customer = get_user_model().objects.create_user(
            username='private-finance-customer',
            email='private-finance-customer@example.test',
            password='strong-test-password',
        )
        transaction = TransactionFinanciere.objects.create(
            source=TransactionFinanciere.Source.OTHER,
            gross_amount=Decimal('500.00'),
            ivoire_connect_amount=Decimal('100.00'),
            partner_amount=Decimal('400.00'),
            currency='XOF',
            payment_method=TransactionFinanciere.PaymentMethod.OTHER,
            status=TransactionFinanciere.Status.CONFIRMED,
            environment='live',
            confirmed_at=timezone.now(),
            user=customer,
        )
        self.client.force_login(self.owner)

        dashboard_response = self.client.get(
            self.dashboard_url,
            {'period': 'today', 'environment': 'live', 'currency': 'XOF'},
        )
        table_response = self.client.get(reverse('financepanel:transactions'))

        self.assertEqual(dashboard_response.status_code, 200)
        self.assertEqual(table_response.status_code, 200)
        for response in (dashboard_response, table_response):
            self.assertNotContains(response, customer.username)
            self.assertNotContains(response, customer.email)
        self.assertContains(table_response, str(transaction.reference))

    def test_currencies_and_environments_remain_visibly_separate(self):
        grant_finance_access(
            target_user=self.owner,
            actor=self.bootstrap,
            role=FinanceAccessGrant.Role.OWNER,
            reason='Owner dashboard access.',
        )
        for environment, currency, amount in (
            ('live', 'XOF', Decimal('250.00')),
            ('test', 'USD', Decimal('90.00')),
        ):
            TransactionFinanciere.objects.create(
                source=TransactionFinanciere.Source.OTHER,
                gross_amount=amount,
                ivoire_connect_amount=amount,
                partner_amount=Decimal('0.00'),
                currency=currency,
                payment_method=TransactionFinanciere.PaymentMethod.OTHER,
                status=TransactionFinanciere.Status.CONFIRMED,
                environment=environment,
                confirmed_at=timezone.now(),
            )
        self.client.force_login(self.owner)

        response = self.client.get(
            self.dashboard_url,
            {'period': 'today', 'environment': 'all'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Production · XOF')
        self.assertContains(response, 'Test · USD')
