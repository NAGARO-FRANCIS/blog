from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import (
    AbonnementPayant,
    Commission,
    PlanAbonnement,
    Revenu,
    TransactionFinanciere,
)
from logement.saspay_paiement import SasPayVerificationProof
from .services.transactions import (
    FinancialAccountingError,
    account_existing_payment,
)
from logement.models import Logement, Paiement, Reservation


class FinanceModelTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='finance-user',
            password='test-password',
        )


class FinancialAccountingServiceTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='accounting-user',
            password='test-password',
        )
        self.logement = Logement.objects.create(
            titre='Residence accounting',
            description='Test residence',
            ville='Abidjan',
            account_type='residence',
            proprietaire=self.user,
        )
        self.reservation = Reservation.objects.create(
            logement=self.logement,
            client_user=self.user,
            client_nom='Accounting User',
            client_email='accounting@example.com',
            client_telephone='+22500000000',
            date_arrivee=timezone.localdate(),
            date_depart=timezone.localdate() + timedelta(days=1),
            nombre_personnes=1,
            prix_par_nuit=Decimal('100000.00'),
            nombre_nuits=1,
            prix_total=Decimal('100000.00'),
            frais_service=Decimal('0.00'),
            frais_nettoyage_reservation=Decimal('0.00'),
            montant_final=Decimal('100000.00'),
            statut='pending',
            paye=False,
        )
        self.payment = Paiement.objects.create(
            reservation=self.reservation,
            montant=Decimal('100000.00'),
            methode='saspay',
            statut='completed',
            completed_at=timezone.now(),
            saspay_checkout_session_id='e3e1b06a-c29c-4f75-91bc-5f829b88813c',
        )

    def make_proof(self, environment='live', **overrides):
        values = {
            'session_id': self.payment.saspay_checkout_session_id or 'session-test',
            'transaction_id': 'transaction-test',
            'transaction_reference': 'reference-test',
            'status': 'SUCCESS',
            'amount': self.payment.montant,
            'currency': 'XOF',
            'reservation_id': self.reservation.pk,
            'paiement_id': self.payment.pk,
            'environment': environment,
            'verified_at': timezone.now(),
        }
        values.update(overrides)
        return SasPayVerificationProof(**values)

    @override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
    def test_confirmed_reservation_accounts_only_commission_as_revenue(self):
        financial_transaction = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(),
            commission_rate=Decimal('10'),
        )
        financial_transaction.refresh_from_db()

        commission = self.reservation.finance_commission
        revenue = Revenu.objects.get(transaction=financial_transaction)
        self.assertEqual(financial_transaction.gross_amount, Decimal('100000.00'))
        self.assertEqual(financial_transaction.ivoire_connect_amount, Decimal('10000.00'))
        self.assertEqual(financial_transaction.partner_amount, Decimal('90000.00'))
        self.assertEqual(commission.commission_amount, Decimal('10000.00'))
        self.assertEqual(commission.partner_amount, Decimal('90000.00'))
        self.assertEqual(revenue.amount, Decimal('10000.00'))
        self.assertEqual(revenue.environment, 'live')

    @override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
    def test_double_call_creates_one_transaction_and_one_revenue(self):
        first = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(),
            commission_rate=Decimal('10'),
        )
        second = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(),
            commission_rate=Decimal('10'),
        )

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(
            TransactionFinanciere.objects.filter(payment=self.payment).count(),
            1,
        )
        self.assertEqual(Revenu.objects.filter(transaction=first).count(), 1)

    @override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
    def test_failed_payment_creates_nothing(self):
        self.payment.statut = 'failed'
        self.payment.save(update_fields=['statut'])

        result = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(),
            commission_rate=Decimal('10'),
        )

        self.assertIsNone(result)
        self.assertFalse(
            TransactionFinanciere.objects.filter(payment=self.payment).exists()
        )

    @override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
    def test_refund_preserves_history_and_refunds_revenue(self):
        financial_transaction = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(),
            commission_rate=Decimal('10'),
        )
        self.payment.statut = 'refunded'
        self.payment.save(update_fields=['statut'])

        refunded = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(),
            commission_rate=Decimal('10'),
        )

        refunded.refresh_from_db()
        financial_transaction.refresh_from_db()
        revenue = Revenu.objects.get(transaction=financial_transaction)
        commission = self.reservation.finance_commission
        self.assertEqual(refunded.status, TransactionFinanciere.Status.REFUNDED)
        self.assertEqual(revenue.status, Revenu.Status.REFUNDED)
        self.assertEqual(commission.status, Commission.Status.REFUNDED)
        self.assertEqual(
            TransactionFinanciere.objects.filter(payment=self.payment).count(),
            1,
        )

    @override_settings(SASPAY_API_KEY='sk_test_example', DEBUG=True)
    def test_test_payment_does_not_create_live_revenue(self):
        financial_transaction = account_existing_payment(
            self.payment.pk,
            proof=self.make_proof(environment='test'),
            commission_rate=Decimal('10'),
        )

        self.assertEqual(financial_transaction.environment, 'test')
        self.assertFalse(
            Revenu.objects.filter(transaction=financial_transaction).exists()
        )

    def test_non_success_proof_does_not_account_payment(self):
        proof = self.make_proof(status='PENDING')

        result = account_existing_payment(
            self.payment.pk,
            proof=proof,
            commission_rate=Decimal('10'),
        )

        self.assertIsNone(result)
        self.assertFalse(
            TransactionFinanciere.objects.filter(payment=self.payment).exists()
        )

    def test_inconsistent_proof_is_rejected(self):
        proof = self.make_proof(amount=Decimal('99999.00'))

        with self.assertRaises(FinancialAccountingError):
            account_existing_payment(
                self.payment.pk,
                proof=proof,
                commission_rate=Decimal('10'),
            )

    def test_direct_call_without_proof_is_forbidden(self):
        with self.assertRaises(FinancialAccountingError):
            account_existing_payment(
                self.payment.pk,
                commission_rate=Decimal('10'),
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
