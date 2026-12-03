from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .models import (
    AbonnementPayant,
    PlanAbonnement,
    Revenu,
    TransactionFinanciere,
)


class FinanceModelTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='finance-user',
            password='test-password',
        )

    def create_plan(self, code='OWNER_MONTHLY'):
        return PlanAbonnement.objects.create(
            name='Owner Monthly',
            code=code,
            audience=PlanAbonnement.Audience.OWNER,
            price=Decimal('15000.00'),
            currency='XOF',
            billing_period=PlanAbonnement.BillingPeriod.MONTHLY,
            duration_days=30,
        )

    def create_transaction(self, **overrides):
        values = {
            'source': TransactionFinanciere.Source.SUBSCRIPTION,
            'gross_amount': Decimal('15000.00'),
            'ivoire_connect_amount': Decimal('15000.00'),
            'partner_amount': Decimal('0.00'),
            'currency': 'XOF',
            'payment_method': TransactionFinanciere.PaymentMethod.SASPAY,
            'status': TransactionFinanciere.Status.CONFIRMED,
            'environment': 'live',
            'user': self.user,
        }
        values.update(overrides)
        return TransactionFinanciere.objects.create(**values)

    def test_transaction_amount_partition_is_enforced(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                TransactionFinanciere.objects.create(
                    source=TransactionFinanciere.Source.OTHER,
                    gross_amount=Decimal('10000.00'),
                    ivoire_connect_amount=Decimal('6000.00'),
                    partner_amount=Decimal('3000.00'),
                    currency='XOF',
                    payment_method=TransactionFinanciere.PaymentMethod.OTHER,
                    environment='live',
                )

    def test_duplicate_revenue_for_transaction_is_forbidden(self):
        financial_transaction = self.create_transaction()
        Revenu.objects.create(
            transaction=financial_transaction,
            source=Revenu.Source.SUBSCRIPTION,
            amount=Decimal('15000.00'),
            currency='XOF',
            status=Revenu.Status.ACQUIRED,
            environment='live',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Revenu.objects.create(
                    transaction=financial_transaction,
                    source=Revenu.Source.SUBSCRIPTION,
                    amount=Decimal('15000.00'),
                    currency='XOF',
                    status=Revenu.Status.ACQUIRED,
                    environment='live',
                )

    def test_only_one_active_paid_subscription_per_user_and_plan(self):
        plan = self.create_plan()
        now = timezone.now()
        AbonnementPayant.objects.create(
            user=self.user,
            plan=plan,
            status=AbonnementPayant.Status.ACTIVE,
            charged_amount=Decimal('15000.00'),
            currency='XOF',
            starts_at=now,
            ends_at=now + timedelta(days=30),
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                AbonnementPayant.objects.create(
                    user=self.user,
                    plan=plan,
                    status=AbonnementPayant.Status.ACTIVE,
                    charged_amount=Decimal('15000.00'),
                    currency='XOF',
                    starts_at=now + timedelta(days=31),
                    ends_at=now + timedelta(days=61),
                )
