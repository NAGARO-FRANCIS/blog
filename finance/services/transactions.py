from django.conf import settings
from django.db import transaction
from django.utils import timezone

from logement.models import Paiement
from logement.saspay_paiement import SasPayVerificationProof
from finance.models import Commission, Revenu, TransactionFinanciere

from .revenus import ensure_revenue_for_confirmed_transaction


class FinancialAccountingError(Exception):
    pass


def payment_environment(paiement):
    if paiement.methode == 'saspay':
        api_key = getattr(settings, 'SASPAY_API_KEY', '').strip()
        if api_key.startswith('sk_live_'):
            return 'live'
        if api_key.startswith('sk_test_'):
            return 'test'
    return 'test' if getattr(settings, 'DEBUG', False) else 'live'


@transaction.atomic
def account_existing_payment(paiement_id, *, proof=None, commission_rate=None):
    """Account an existing Paiement only from a SasPay verification proof."""
    if not isinstance(proof, SasPayVerificationProof):
        raise FinancialAccountingError(
            'A SasPay verification proof is required.'
        )
    if proof.status != 'SUCCESS':
        return None

    paiement = (
        Paiement.objects.select_for_update()
        .select_related('reservation', 'reservation__logement')
        .get(pk=paiement_id)
    )
    if proof.paiement_id != paiement.pk:
        raise FinancialAccountingError('SasPay proof payment ID is inconsistent.')
    if proof.reservation_id != paiement.reservation_id:
        raise FinancialAccountingError('SasPay proof reservation ID is inconsistent.')
    if proof.session_id != paiement.saspay_checkout_session_id:
        raise FinancialAccountingError('SasPay proof session ID is inconsistent.')
    if proof.amount != paiement.montant:
        raise FinancialAccountingError('SasPay proof amount is inconsistent.')
    if proof.currency != 'XOF':
        raise FinancialAccountingError('SasPay proof currency is inconsistent.')
    if proof.environment not in ('test', 'live'):
        raise FinancialAccountingError('SasPay proof environment is inconsistent.')
    if proof.environment != payment_environment(paiement):
        raise FinancialAccountingError(
            'SasPay proof environment differs from the configured API key.'
        )
    if paiement.statut == 'failed':
        return None
    if paiement.statut not in ('completed', 'refunded'):
        return None

    environment = payment_environment(paiement)
    idempotency_key = f'payment:{paiement.pk}:confirmed'

    existing = (
        TransactionFinanciere.objects.select_for_update()
        .filter(payment=paiement)
        .first()
    )
    commission = Commission.objects.filter(payment=paiement).first()
    if existing:
        if existing.idempotency_key != idempotency_key:
            existing.idempotency_key = idempotency_key
            existing.save(update_fields=['idempotency_key', 'updated_at'])
    else:
        gross_amount = paiement.montant
        ivoire_amount = gross_amount
        partner_amount = 0

        if paiement.reservation_id:
            if commission_rate is None:
                raise FinancialAccountingError(
                    'A commission rate must be supplied explicitly for reservation accounting.'
                )
            from .commissions import calculate_reservation_commission
            commission = calculate_reservation_commission(
                paiement=paiement,
                commission_rate=commission_rate,
                environment=environment,
            )
            ivoire_amount = commission.commission_amount
            partner_amount = commission.partner_amount

        existing = TransactionFinanciere.objects.create(
            idempotency_key=idempotency_key,
            provider_reference=(
                paiement.saspay_checkout_session_id
                or paiement.transaction_id
                or str(paiement.pk)
            ),
            source=(
                'reservation'
                if paiement.reservation_id
                else 'other'
            ),
            gross_amount=gross_amount,
            ivoire_connect_amount=ivoire_amount,
            partner_amount=partner_amount,
            currency='XOF',
            payment_method=payment_method(paiement),
            status=(
                TransactionFinanciere.Status.REFUNDED
                if paiement.statut == 'refunded'
                else TransactionFinanciere.Status.CONFIRMED
            ),
            environment=environment,
            user=(
                paiement.reservation.client_user
                if paiement.reservation_id
                else None
            ),
            payment=paiement,
            reservation=paiement.reservation if paiement.reservation_id else None,
            confirmed_at=(
                (paiement.completed_at or timezone.now())
                if paiement.statut == 'completed'
                else None
            ),
        )

    if paiement.statut == 'refunded':
        existing.status = TransactionFinanciere.Status.REFUNDED
        existing.save(update_fields=['status', 'updated_at'])
        return refund_transaction(existing)

    if environment == 'test':
        return existing

    ensure_revenue_for_confirmed_transaction(
        transaction_record=existing,
        commission=commission,
    )
    return existing


@transaction.atomic
def refund_transaction(transaction_record):
    transaction_record = (
        TransactionFinanciere.objects.select_for_update()
        .select_related('revenue')
        .get(pk=transaction_record.pk)
    )
    transaction_record.status = TransactionFinanciere.Status.REFUNDED
    transaction_record.save(update_fields=['status', 'updated_at'])

    revenue = getattr(transaction_record, 'revenue', None)
    if revenue:
        revenue.status = Revenu.Status.REFUNDED
        revenue.save(update_fields=['status', 'updated_at'])

    commission = Commission.objects.filter(payment=transaction_record.payment).first()
    if commission:
        commission.status = Commission.Status.REFUNDED
        commission.save(update_fields=['status', 'updated_at'])
    return transaction_record


def payment_method(paiement):
    if paiement.methode == 'saspay':
        return 'saspay'
    if paiement.methode == 'cash':
        return 'cash'
    if paiement.methode in ('mobile_money', 'mouv', 'orange', 'wave'):
        return 'mobile_money'
    if paiement.methode == 'stripe':
        return 'stripe'
    if paiement.methode == 'virement':
        return 'bank_transfer'
    return 'other'


def verify_and_account_saspay_payment(paiement_id, *, commission_rate=None):
    """Verify a SasPay payment with the provider before local accounting."""
    from logement.saspay_paiement import appliquer_statut, verifier_saspay

    paiement = (
        Paiement.objects.select_related('reservation')
        .get(pk=paiement_id)
    )
    proof = verifier_saspay(paiement)
    if proof.status == 'SUCCESS':
        appliquer_statut(paiement.pk, 'SUCCESS')
    elif proof.status == 'FAILED':
        appliquer_statut(paiement.pk, 'FAILED')
    if proof.status != 'SUCCESS':
        return None
    return account_existing_payment(
        paiement.pk,
        proof=proof,
        commission_rate=commission_rate,
    )
