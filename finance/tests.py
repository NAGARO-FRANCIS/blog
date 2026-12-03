import uuid
from datetime import timedelta
from decimal import Decimal
from queue import Queue
from threading import Barrier, Thread
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.db import (
    DatabaseError,
    IntegrityError,
    close_old_connections,
    connection,
    transaction,
)
from django.test import (
    TestCase,
    TransactionTestCase,
    override_settings,
    skipUnlessDBFeature,
)
from django.urls import reverse
from django.utils import timezone

from .models import (
    AbonnementPayant,
    Commission,
    Depense,
    JournalAuditFinancier,
    PlanAbonnement,
    Remboursement,
    RemboursementEcritureComptable,
    RemboursementHistorique,
    Revenu,
    TransactionFinanciere,
)
from logement.saspay_paiement import SasPayVerificationProof
from .services.transactions import (
    FinancialAccountingError,
    account_existing_payment,
)
from .services.commissions import (
    CommissionConsistencyError,
    calculate_reservation_commission,
)
from .services.revenus import (
    RevenueConsistencyError,
    ensure_revenue_for_confirmed_transaction,
)
from .services.dashboard import build_finance_dashboard
from .services.refunds import (
    RefundAmountError,
    RefundIdempotencyConflict,
    RefundProofError,
    RefundStateError,
    RefundTransactionError,
    RefundVerificationProof,
    cancel_refund,
    mark_refund_submitted,
    record_verified_refund_result,
    refund_balance,
    request_refund,
)
from logement.models import Logement, Paiement, Reservation


class FinanceModelTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='finance-user',
            password='test-password',
        )


class JournalAuditFinancierModelTestCase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='audit-user',
            password='test-password',
        )
        self.content_type = ContentType.objects.get_for_model(self.user)
        self.correlation_id = uuid.uuid4()

    def create_event(self, **overrides):
        values = {
            'correlation_id': self.correlation_id,
            'content_type': self.content_type,
            'object_id': str(self.user.pk),
            'object_reference': 'audit-user-reference',
            'event_type': JournalAuditFinancier.EventType.STATUS_CHANGED,
            'previous_status': 'pending',
            'new_status': 'confirmed',
            'source': JournalAuditFinancier.Source.SERVICE,
            'producer': 'finance.tests',
            'actor_type': JournalAuditFinancier.ActorType.USER,
            'actor_reference': str(self.user.pk),
        }
        values.update(overrides)
        return JournalAuditFinancier.objects.create(**values)

    def test_generic_object_and_correlation_references_are_resolvable(self):
        causation_id = uuid.uuid4()
        event = self.create_event(causation_id=causation_id)

        self.assertEqual(event.content_object, self.user)
        self.assertEqual(event.correlation_id, self.correlation_id)
        self.assertEqual(event.causation_id, causation_id)
        self.assertEqual(event.actor_reference, str(self.user.pk))

    def test_idempotency_constraint_rejects_duplicate_event(self):
        self.create_event(idempotency_key='same-operation')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_event(idempotency_key='same-operation')

    def test_event_type_and_status_requirements_are_database_constraints(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_event(event_type='unlisted_event')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_event(previous_status='', new_status='')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_event(actor_reference='')

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                self.create_event(idempotency_key='')

    def test_database_rejects_queryset_update_and_delete(self):
        event = self.create_event()

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                JournalAuditFinancier.objects.filter(pk=event.pk).update(
                    reason='changed'
                )

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                JournalAuditFinancier.objects.filter(pk=event.pk).delete()

    def test_database_rejects_raw_sql_update(self):
        event = self.create_event()
        table = connection.ops.quote_name(
            JournalAuditFinancier._meta.db_table
        )
        id_column = connection.ops.quote_name(
            JournalAuditFinancier._meta.pk.column
        )
        reason_column = connection.ops.quote_name(
            JournalAuditFinancier._meta.get_field('reason').column
        )
        event_id = JournalAuditFinancier._meta.pk.get_db_prep_value(
            event.pk,
            connection,
        )

        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        f'UPDATE {table} SET {reason_column} = %s '
                        f'WHERE {id_column} = %s',
                        ['changed', event_id],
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

    def test_commission_collision_returns_matching_existing_commission(self):
        existing = calculate_reservation_commission(
            paiement=self.payment,
            commission_rate=Decimal('10'),
            environment='live',
        )

        with (
            mock.patch(
                'finance.services.commissions._find_existing_commission',
                side_effect=[None, existing],
            ),
            mock.patch(
                'finance.services.commissions.Commission.objects.create',
                side_effect=IntegrityError('simulated unique collision'),
            ),
        ):
            recovered = calculate_reservation_commission(
                paiement=self.payment,
                commission_rate=Decimal('10'),
                environment='live',
            )

        self.assertEqual(recovered.pk, existing.pk)
        self.assertEqual(recovered.reference, existing.reference)
        self.assertEqual(
            Commission.objects.filter(reservation=self.reservation).count(),
            1,
        )

    def test_commission_rejects_repeated_request_with_different_rate(self):
        calculate_reservation_commission(
            paiement=self.payment,
            commission_rate=Decimal('10'),
            environment='live',
        )

        with self.assertRaises(CommissionConsistencyError):
            calculate_reservation_commission(
                paiement=self.payment,
                commission_rate=Decimal('12'),
                environment='live',
            )

    def test_revenue_collision_returns_matching_existing_revenue(self):
        financial_transaction = self.create_transaction()
        existing = ensure_revenue_for_confirmed_transaction(
            transaction_record=financial_transaction,
        )

        with (
            mock.patch(
                'finance.services.revenus._find_existing_revenue',
                side_effect=[None, existing],
            ),
            mock.patch(
                'finance.services.revenus.Revenu.objects.create',
                side_effect=IntegrityError('simulated unique collision'),
            ),
        ):
            recovered = ensure_revenue_for_confirmed_transaction(
                transaction_record=financial_transaction,
            )

        self.assertEqual(recovered.pk, existing.pk)
        self.assertEqual(recovered.reference, existing.reference)
        self.assertEqual(
            Revenu.objects.filter(transaction=financial_transaction).count(),
            1,
        )

    def test_revenue_rejects_existing_amount_mismatch(self):
        financial_transaction = self.create_transaction()
        Revenu.objects.create(
            transaction=financial_transaction,
            source=Revenu.Source.SUBSCRIPTION,
            amount=Decimal('14999.00'),
            currency='XOF',
            status=Revenu.Status.COLLECTED,
            environment='live',
        )

        with self.assertRaises(RevenueConsistencyError):
            ensure_revenue_for_confirmed_transaction(
                transaction_record=financial_transaction,
            )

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


class ConcurrentAccountingCreationTestCase(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='concurrent-accounting-user',
            password='test-password',
        )
        self.logement = Logement.objects.create(
            titre='Concurrent accounting residence',
            description='Test residence',
            ville='Abidjan',
            account_type='residence',
            proprietaire=self.user,
        )
        self.reservation = Reservation.objects.create(
            logement=self.logement,
            client_user=self.user,
            client_nom='Concurrent User',
            client_email='concurrent@example.com',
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
        )
        self.financial_transaction = TransactionFinanciere.objects.create(
            source=TransactionFinanciere.Source.RESERVATION,
            gross_amount=Decimal('100000.00'),
            ivoire_connect_amount=Decimal('10000.00'),
            partner_amount=Decimal('90000.00'),
            currency='XOF',
            payment_method=TransactionFinanciere.PaymentMethod.SASPAY,
            status=TransactionFinanciere.Status.CONFIRMED,
            environment='live',
            user=self.user,
            payment=self.payment,
            reservation=self.reservation,
            confirmed_at=timezone.now(),
        )

    def _assert_two_calls_return_same_row(self, operation, model):
        barrier = Barrier(2)
        results = Queue()

        def run_operation():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                results.put(operation().pk)
            except Exception as exc:
                results.put(exc)
            finally:
                close_old_connections()

        threads = [Thread(target=run_operation) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        outcomes = [results.get_nowait(), results.get_nowait()]
        errors = [outcome for outcome in outcomes if isinstance(outcome, Exception)]
        self.assertEqual(errors, [])
        self.assertEqual(outcomes[0], outcomes[1])
        self.assertEqual(model.objects.count(), 1)

    @skipUnlessDBFeature('has_select_for_update')
    def test_simultaneous_commission_creation_returns_one_commission(self):
        def create_commission():
            payment = Paiement.objects.select_related('reservation').get(
                pk=self.payment.pk,
            )
            return calculate_reservation_commission(
                paiement=payment,
                commission_rate=Decimal('10'),
                environment='live',
            )

        self._assert_two_calls_return_same_row(create_commission, Commission)

    @skipUnlessDBFeature('has_select_for_update')
    def test_simultaneous_revenue_creation_returns_one_revenue(self):
        calculate_reservation_commission(
            paiement=self.payment,
            commission_rate=Decimal('10'),
            environment='live',
        )

        def create_revenue():
            financial_transaction = TransactionFinanciere.objects.get(
                pk=self.financial_transaction.pk,
            )
            return ensure_revenue_for_confirmed_transaction(
                transaction_record=financial_transaction,
            )

        self._assert_two_calls_return_same_row(create_revenue, Revenu)


class RefundFixtureMixin:
    def create_refund_fixture(self):
        self.user = get_user_model().objects.create_user(
            username=f'refund-user-{self.id()}',
            password='test-password',
        )
        self.logement = Logement.objects.create(
            titre='Refund test residence',
            description='Test residence',
            ville='Abidjan',
            account_type='residence',
            proprietaire=self.user,
        )
        self.reservation = Reservation.objects.create(
            logement=self.logement,
            client_user=self.user,
            client_nom='Refund User',
            client_email='refund@example.com',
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
            saspay_checkout_session_id=(
                f'{self.reservation.pk:08d}-c29c-4f75-91bc-5f829b88813c'
            ),
        )
        proof = SasPayVerificationProof(
            session_id=self.payment.saspay_checkout_session_id,
            transaction_id='transaction-test',
            transaction_reference='reference-test',
            status='SUCCESS',
            amount=self.payment.montant,
            currency='XOF',
            reservation_id=self.reservation.pk,
            paiement_id=self.payment.pk,
            environment='live',
            verified_at=timezone.now(),
        )
        self.financial_transaction = account_existing_payment(
            self.payment.pk,
            proof=proof,
            commission_rate=Decimal('10'),
        )
        self.commission = Commission.objects.get(payment=self.payment)
        self.revenue = Revenu.objects.get(transaction=self.financial_transaction)

    def make_refund_proof(
        self,
        refund,
        *,
        result='succeeded',
        reference=None,
        **overrides,
    ):
        values = {
            'result': result,
            'provider_reference': reference or f'provider-{refund.reference}',
            'refund_reference': str(refund.reference),
            'payment_id': refund.payment_id,
            'transaction_reference': str(refund.transaction.reference),
            'original_provider_reference': refund.transaction.provider_reference,
            'amount': refund.amount,
            'currency': refund.currency,
            'environment': refund.environment,
            'verified_at': timezone.now(),
        }
        values.update(overrides)
        return RefundVerificationProof(**values)

    def submit_and_record(self, refund, *, result='succeeded'):
        mark_refund_submitted(refund.pk)
        proof = self.make_refund_proof(refund, result=result)
        with mock.patch(
            'finance.services.refunds._verify_refund_with_provider',
            return_value=proof,
        ):
            return record_verified_refund_result(refund.pk)


@override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
class FinanceDashboardServiceTestCase(RefundFixtureMixin, TestCase):
    def setUp(self):
        self.create_refund_fixture()

    def _summary(self, **filters):
        data = build_finance_dashboard(
            period='today',
            environment='live',
            currency='XOF',
            **filters,
        )
        return data['summaries'][0]

    def _create_transaction(
        self,
        *,
        gross='1000.00',
        platform='100.00',
        partner='900.00',
        currency='XOF',
        environment='live',
        status=TransactionFinanciere.Status.CONFIRMED,
        confirmed_at=None,
        user=None,
    ):
        return TransactionFinanciere.objects.create(
            source=TransactionFinanciere.Source.OTHER,
            gross_amount=Decimal(gross),
            ivoire_connect_amount=Decimal(platform),
            partner_amount=Decimal(partner),
            currency=currency,
            payment_method=TransactionFinanciere.PaymentMethod.OTHER,
            status=status,
            environment=environment,
            confirmed_at=confirmed_at or timezone.now(),
            user=user,
        )

    def test_confirmed_transaction_volume_is_not_double_counted(self):
        summary = self._summary()

        self.assertEqual(
            summary['gross_transaction_volume'],
            Decimal('100000.00'),
        )
        self.assertEqual(summary['transaction_count'], 1)

    def test_acquired_and_collected_revenue_are_separate_ledger_totals(self):
        summary = self._summary()

        self.assertEqual(summary['acquired_revenue'], Decimal('10000.00'))
        self.assertEqual(summary['collected_revenue'], Decimal('10000.00'))

    def test_commission_and_partner_share_use_the_stored_original_split(self):
        summary = self._summary()

        self.assertEqual(summary['platform_commissions'], Decimal('10000.00'))
        self.assertEqual(summary['partner_share'], Decimal('90000.00'))

    def test_pending_refunds_are_not_counted_as_accounted_refunds(self):
        refund = request_refund(
            payment_id=self.payment.pk,
            amount=Decimal('20000.00'),
            idempotency_key='dashboard-pending-refund',
            requested_by=self.user,
        )
        Remboursement.objects.filter(pk=refund.pk).update(
            created_at=timezone.now() - timedelta(days=40),
        )

        summary = self._summary()

        self.assertEqual(summary['pending_refunds'], Decimal('20000.00'))
        self.assertEqual(summary['accounted_refunds'], Decimal('0.00'))

        self.submit_and_record(refund)
        summary = self._summary()
        self.assertEqual(summary['pending_refunds'], Decimal('0.00'))
        self.assertEqual(summary['accounted_refunds'], Decimal('20000.00'))
        self.assertEqual(summary['platform_refunds'], Decimal('2000.00'))
        self.assertEqual(summary['partner_refunds'], Decimal('18000.00'))

    def test_currencies_and_environments_are_returned_as_separate_summaries(self):
        self._create_transaction(
            gross='500.00',
            platform='50.00',
            partner='450.00',
            currency='USD',
        )
        self._create_transaction(
            gross='700.00',
            platform='70.00',
            partner='630.00',
            currency='XOF',
            environment='test',
        )

        data = build_finance_dashboard(period='today', environment='all')
        summary_keys = {
            (summary['environment'], summary['currency'])
            for summary in data['summaries']
        }

        self.assertIn(('live', 'XOF'), summary_keys)
        self.assertIn(('live', 'USD'), summary_keys)
        self.assertIn(('test', 'XOF'), summary_keys)
        self.assertEqual(len(summary_keys), 3)

    def test_unknown_environment_is_not_mixed_into_test_or_production(self):
        self._create_transaction(
            gross='900.00',
            platform='90.00',
            partner='810.00',
            environment='unclassified',
        )

        data = build_finance_dashboard(period='today', environment='all')

        self.assertNotIn(
            ('unclassified', 'XOF'),
            {
                (summary['environment'], summary['currency'])
                for summary in data['summaries']
            },
        )
        self.assertEqual(
            data['unknown_environment_transactions'],
            [{
                'environment': 'unclassified',
                'currency': 'XOF',
                'gross': Decimal('900.00'),
                'count': 1,
            }],
        )

    def test_custom_period_excludes_transactions_outside_the_range(self):
        self._create_transaction(
            gross='3000.00',
            platform='300.00',
            partner='2700.00',
            confirmed_at=timezone.now() - timedelta(days=40),
        )
        start_date = timezone.localdate() - timedelta(days=7)
        end_date = timezone.localdate()

        data = build_finance_dashboard(
            period='custom',
            start_date=start_date,
            end_date=end_date,
            environment='live',
            currency='XOF',
        )

        self.assertEqual(data['summaries'][0]['gross_transaction_volume'], Decimal('100000.00'))

    def test_validated_expenses_are_separate_from_environment_totals(self):
        Depense.objects.create(
            amount=Decimal('5000.00'),
            currency='XOF',
            category=Depense.Category.HOSTING,
            expense_date=timezone.localdate(),
            description='Validated hosting expense',
            status=Depense.Status.VALIDATED,
            created_by=self.user,
            validated_by=self.user,
            validated_at=timezone.now(),
        )
        Depense.objects.create(
            amount=Decimal('9000.00'),
            currency='XOF',
            category=Depense.Category.DOMAIN,
            expense_date=timezone.localdate(),
            description='Cancelled hosting expense',
            status=Depense.Status.CANCELLED,
            created_by=self.user,
        )

        data = build_finance_dashboard(
            period='today',
            environment='live',
            currency='XOF',
        )

        self.assertEqual(
            data['unclassified_expenses'],
            [{'currency': 'XOF', 'amount': Decimal('5000.00')}],
        )
        self.assertNotIn('expenses', data['summaries'][0])


class FinanceDashboardAccessTestCase(TestCase):
    def setUp(self):
        self.url = reverse('adminpanel:finance')
        self.permission = Permission.objects.get(
            content_type__app_label='finance',
            codename='view_transactionfinanciere',
        )

    def test_anonymous_user_is_redirected(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)

    def test_regular_user_is_denied_even_with_finance_permission(self):
        user = get_user_model().objects.create_user(
            username='finance-ordinary-user',
            password='test-password',
        )
        user.user_permissions.add(self.permission)
        self.client.force_login(user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)

    def test_staff_without_finance_permission_is_denied(self):
        staff_user = get_user_model().objects.create_user(
            username='finance-staff-without-permission',
            password='test-password',
            is_staff=True,
        )
        self.client.force_login(staff_user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 403)

    def test_finance_permission_allows_staff_to_open_dashboard(self):
        staff_user = get_user_model().objects.create_user(
            username='finance-authorized-staff',
            password='test-password',
            is_staff=True,
        )
        staff_user.user_permissions.add(self.permission)
        self.client.force_login(staff_user)

        response = self.client.get(
            self.url,
            {'period': 'today', 'environment': 'live'},
        )

        self.assertEqual(response.status_code, 200)

    @override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
    def test_finance_table_does_not_render_customer_personal_data(self):
        customer = get_user_model().objects.create_user(
            username='private-customer',
            email='private-customer@example.test',
            password='test-password',
        )
        staff_user = get_user_model().objects.create_user(
            username='finance-private-data-reviewer',
            password='test-password',
            is_staff=True,
        )
        staff_user.user_permissions.add(self.permission)
        self._create_dashboard_transaction(customer)
        self.client.force_login(staff_user)

        response = self.client.get(
            self.url,
            {'period': 'today', 'environment': 'live', 'currency': 'XOF'},
        )

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, customer.email)
        self.assertNotContains(response, customer.username)

    def _create_dashboard_transaction(self, customer):
        TransactionFinanciere.objects.create(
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


@override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
class RefundServiceTestCase(RefundFixtureMixin, TestCase):
    def setUp(self):
        self.create_refund_fixture()

    def create_refund(self, amount, key='refund-1'):
        return request_refund(
            payment_id=self.payment.pk,
            amount=Decimal(amount),
            idempotency_key=key,
            requested_by=self.user,
            reason='Reservation cancellation',
        )

    def test_total_refund_reserves_amount_until_provider_success(self):
        refund = self.create_refund('100000.00')

        pending_balance = refund_balance(self.payment.pk)
        self.assertEqual(pending_balance.refunded_amount, Decimal('0.00'))
        self.assertEqual(pending_balance.pending_amount, Decimal('100000.00'))
        self.assertEqual(pending_balance.available_amount, Decimal('0.00'))

        self.submit_and_record(refund)
        final_balance = refund_balance(self.payment.pk)
        self.assertEqual(final_balance.refunded_amount, Decimal('100000.00'))
        self.assertEqual(final_balance.pending_amount, Decimal('0.00'))
        self.assertEqual(final_balance.available_amount, Decimal('0.00'))
        self.assertEqual(
            refund.accounting_entry.amount,
            Decimal('100000.00'),
        )
        self.assertEqual(
            refund.accounting_entry.ivoire_connect_amount,
            Decimal('10000.00'),
        )
        self.assertEqual(
            refund.accounting_entry.partner_amount,
            Decimal('90000.00'),
        )

    def test_partial_refunds_can_be_successive_and_use_frozen_proportions(self):
        first = self.create_refund('25000.00', key='refund-part-1')
        self.submit_and_record(first)
        self.assertEqual(
            refund_balance(self.payment.pk).available_amount,
            Decimal('75000.00'),
        )

        second = self.create_refund('75000.00', key='refund-part-2')
        self.submit_and_record(second)

        first_entry = first.accounting_entry
        second_entry = second.accounting_entry
        self.assertEqual(first_entry.ivoire_connect_amount, Decimal('2500.00'))
        self.assertEqual(first_entry.partner_amount, Decimal('22500.00'))
        self.assertEqual(second_entry.ivoire_connect_amount, Decimal('7500.00'))
        self.assertEqual(second_entry.partner_amount, Decimal('67500.00'))
        self.assertEqual(refund_balance(self.payment.pk).refunded_amount, Decimal('100000.00'))

    def test_pending_refund_counts_against_available_amount(self):
        self.create_refund('60000.00', key='refund-hold-1')

        with self.assertRaises(RefundAmountError):
            self.create_refund('40000.01', key='refund-over-available')

        exact_remainder = self.create_refund('40000.00', key='refund-hold-2')
        self.assertEqual(exact_remainder.status, Remboursement.Status.PENDING)
        self.assertEqual(refund_balance(self.payment.pk).available_amount, Decimal('0.00'))

    def test_idempotent_double_submission_returns_same_refund(self):
        first = self.create_refund('12500.00', key='same-key')
        second = self.create_refund('12500.00', key='same-key')

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Remboursement.objects.count(), 1)
        self.assertEqual(RemboursementHistorique.objects.filter(refund=first).count(), 1)

        with self.assertRaises(RefundIdempotencyConflict):
            self.create_refund('12500.01', key='same-key')

    def test_amount_must_be_decimal_and_have_maximum_two_places(self):
        with self.assertRaises(RefundAmountError):
            request_refund(
                payment_id=self.payment.pk,
                amount=125.50,
                idempotency_key='float-amount',
            )
        with self.assertRaises(RefundAmountError):
            self.create_refund('1.001', key='excess-precision')

    def test_provider_result_requires_submission_and_matching_proof(self):
        refund = self.create_refund('1000.00')
        fabricated_proof = self.make_refund_proof(refund)

        with self.assertRaises(RefundProofError):
            record_verified_refund_result(refund.pk)
        with self.assertRaises(TypeError):
            record_verified_refund_result(refund.pk, proof=fabricated_proof)
        self.assertEqual(refund_balance(self.payment.pk).refunded_amount, Decimal('0.00'))

        mark_refund_submitted(refund.pk)
        with self.assertRaises(RefundProofError):
            record_verified_refund_result(refund.pk)
        invalid_proofs = (
            {'refund_reference': 'wrong-refund'},
            {'payment_id': refund.payment_id + 1},
            {'transaction_reference': 'wrong-transaction'},
            {'original_provider_reference': 'wrong-original-provider-reference'},
            {'amount': Decimal('999.00')},
            {'currency': 'EUR'},
            {'environment': 'test'},
            {'provider_reference': ''},
            {'verified_at': None},
            {'result': 'pending'},
        )
        for overrides in invalid_proofs:
            with self.subTest(overrides=overrides):
                proof = self.make_refund_proof(refund, **overrides)
                with mock.patch(
                    'finance.services.refunds._verify_refund_with_provider',
                    return_value=proof,
                ):
                    with self.assertRaises(RefundProofError):
                        record_verified_refund_result(refund.pk)

        refund.refresh_from_db()
        self.assertEqual(refund.status, Remboursement.Status.PENDING)
        self.assertFalse(
            RemboursementEcritureComptable.objects.filter(refund=refund).exists()
        )

    def test_failed_and_cancelled_refunds_release_reserved_balance(self):
        failed = self.create_refund('30000.00', key='refund-failed')
        failed = self.submit_and_record(failed, result='failed')
        self.assertEqual(failed.status, Remboursement.Status.FAILED)
        self.assertEqual(refund_balance(self.payment.pk).available_amount, Decimal('100000.00'))

        cancelled = self.create_refund('40000.00', key='refund-cancelled')
        cancel_refund(cancelled.pk, actor=self.user, note='Cancelled before dispatch')
        cancelled.refresh_from_db()
        self.assertEqual(cancelled.status, Remboursement.Status.CANCELLED)
        self.assertEqual(refund_balance(self.payment.pk).available_amount, Decimal('100000.00'))
        self.assertEqual(
            list(cancelled.history.values_list('event_type', flat=True)),
            [
                RemboursementHistorique.EventType.CREATED,
                RemboursementHistorique.EventType.STATUS_CHANGED,
            ],
        )

    def test_submitted_refund_cannot_be_cancelled_locally(self):
        refund = self.create_refund('30000.00')
        mark_refund_submitted(refund.pk)

        with self.assertRaises(RefundStateError):
            cancel_refund(refund.pk)

    def test_accounting_corrections_preserve_original_transaction_commission_and_revenue(self):
        original_transaction = self.financial_transaction
        original_commission_amount = self.commission.commission_amount
        original_partner_amount = self.commission.partner_amount
        original_revenue_amount = self.revenue.amount
        original_revenue_status = self.revenue.status

        refund = self.create_refund('25000.00')
        self.submit_and_record(refund)

        original_transaction.refresh_from_db()
        self.commission.refresh_from_db()
        self.revenue.refresh_from_db()
        adjustment = RemboursementEcritureComptable.objects.get(refund=refund)
        self.assertEqual(original_transaction.status, TransactionFinanciere.Status.CONFIRMED)
        self.assertEqual(original_transaction.gross_amount, Decimal('100000.00'))
        self.assertEqual(self.commission.commission_amount, original_commission_amount)
        self.assertEqual(self.commission.partner_amount, original_partner_amount)
        self.assertEqual(self.revenue.amount, original_revenue_amount)
        self.assertEqual(self.revenue.status, original_revenue_status)
        self.assertEqual(adjustment.transaction, original_transaction)
        self.assertEqual(adjustment.revenue, self.revenue)
        self.assertEqual(adjustment.commission, self.commission)
        self.assertEqual(
            RemboursementEcritureComptable.objects.filter(
                transaction=original_transaction
            ).count(),
            1,
        )

    def test_unconfirmed_payment_cannot_be_refunded(self):
        self.payment.statut = 'pending'
        self.payment.save(update_fields=['statut'])

        with self.assertRaises(RefundTransactionError):
            self.create_refund('100.00', key='unconfirmed-payment')


@override_settings(SASPAY_API_KEY='sk_live_example', DEBUG=False)
class ConcurrentRefundRequestTestCase(RefundFixtureMixin, TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.create_refund_fixture()

    @skipUnlessDBFeature('has_select_for_update')
    def test_concurrent_requests_cannot_reserve_more_than_paid_amount(self):
        barrier = Barrier(2)
        outcomes = Queue()

        def request_from_thread(key):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                request_refund(
                    payment_id=self.payment.pk,
                    amount=Decimal('60000.00'),
                    idempotency_key=key,
                )
                outcomes.put('created')
            except RefundAmountError:
                outcomes.put('rejected')
            except Exception as exc:
                outcomes.put(exc)
            finally:
                close_old_connections()

        threads = [
            Thread(target=request_from_thread, args=('concurrent-a',)),
            Thread(target=request_from_thread, args=('concurrent-b',)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=20)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        results = [outcomes.get_nowait(), outcomes.get_nowait()]
        unexpected = [result for result in results if isinstance(result, Exception)]
        self.assertEqual(unexpected, [])
        self.assertCountEqual(results, ['created', 'rejected'])
        self.assertEqual(
            refund_balance(self.payment.pk).pending_amount,
            Decimal('60000.00'),
        )
