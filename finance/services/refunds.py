"""Internal refund requests and verified accounting corrections.

Partial refunds use a cumulative pro-rata split from the original financial
transaction's frozen Ivoire Connect and partner amounts. Each refund reverses
the difference between the cumulative rounded target before and after it. This
preserves the original split exactly on a full refund without consulting a
current commission rate.

No provider integration is implemented here. A provider adapter must verify
the provider's authoritative refund result before constructing a
RefundVerificationProof and recording the result.
"""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from finance.models import (
    Commission,
    Remboursement,
    RemboursementEcritureComptable,
    RemboursementHistorique,
    Revenu,
    TransactionFinanciere,
)
from logement.models import Paiement


CENT = Decimal('0.01')
ZERO = Decimal('0.00')


class RefundError(Exception):
    """Base error for internal refund lifecycle failures."""


class RefundAmountError(RefundError):
    """The requested refund amount is invalid or unavailable."""


class RefundIdempotencyConflict(RefundError):
    """An idempotency key was reused for a different refund request."""


class RefundStateError(RefundError):
    """The refund is not in a state that permits the requested transition."""


class RefundProofError(RefundError):
    """A provider result is missing, inconsistent, or not verified."""


class RefundTransactionError(RefundError):
    """The original payment has no matching confirmed finance transaction."""


@dataclass(frozen=True)
class RefundBalance:
    original_amount: Decimal
    refunded_amount: Decimal
    pending_amount: Decimal
    available_amount: Decimal


@dataclass(frozen=True)
class RefundVerificationProof:
    """Normalized result returned by a trusted provider verifier."""

    result: str
    provider_reference: str
    refund_reference: str
    payment_id: int
    transaction_reference: str
    original_provider_reference: str
    amount: Decimal
    currency: str
    environment: str
    verified_at: object


def _validate_amount(amount):
    if not isinstance(amount, Decimal):
        raise RefundAmountError('Refund amounts must be Decimal values.')
    if not amount.is_finite() or amount <= ZERO:
        raise RefundAmountError('Refund amount must be a positive finite amount.')
    try:
        if amount != amount.quantize(CENT):
            raise RefundAmountError('Refund amount must have at most two decimals.')
    except InvalidOperation as exc:
        raise RefundAmountError('Refund amount has invalid precision.') from exc


def _amount_sum(queryset):
    return queryset.aggregate(total=Sum('amount'))['total'] or ZERO


def _field_sum(queryset, field_name):
    return queryset.aggregate(total=Sum(field_name))['total'] or ZERO


def refund_balance(payment_id):
    """Return succeeded, reserved-pending, and currently available amounts."""
    payment = Paiement.objects.get(pk=payment_id)
    refunds = Remboursement.objects.filter(payment_id=payment_id)
    refunded = _amount_sum(refunds.filter(status=Remboursement.Status.SUCCEEDED))
    pending = _amount_sum(refunds.filter(status=Remboursement.Status.PENDING))
    return RefundBalance(
        original_amount=payment.montant,
        refunded_amount=refunded,
        pending_amount=pending,
        available_amount=max(payment.montant - refunded - pending, ZERO),
    )


def _get_confirmed_transaction(payment):
    try:
        financial_transaction = (
            TransactionFinanciere.objects.select_for_update()
            .get(payment_id=payment.pk)
        )
    except TransactionFinanciere.DoesNotExist as exc:
        raise RefundTransactionError(
            'A confirmed financial transaction is required for this payment.'
        ) from exc

    if (
        payment.statut != 'completed'
        or financial_transaction.status != TransactionFinanciere.Status.CONFIRMED
        or financial_transaction.gross_amount != payment.montant
        or financial_transaction.confirmed_at is None
        or financial_transaction.environment not in ('test', 'live')
    ):
        raise RefundTransactionError(
            'The original payment and confirmed financial transaction do not match.'
        )
    return financial_transaction


@transaction.atomic
def request_refund(
    *,
    payment_id,
    amount,
    idempotency_key,
    requested_by=None,
    reason='',
):
    """Reserve a refund amount without contacting any payment provider."""
    _validate_amount(amount)
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise RefundIdempotencyConflict('An idempotency key is required.')
    if len(idempotency_key) > 255:
        raise RefundIdempotencyConflict('Idempotency key exceeds 255 characters.')
    if not isinstance(reason, str):
        raise ValueError('reason must be a string.')
    if requested_by is not None and not isinstance(requested_by, get_user_model()):
        raise ValueError('requested_by must be an authenticated user instance.')

    payment = Paiement.objects.select_for_update().get(pk=payment_id)

    def assert_same_request(existing):
        if (
            existing.payment_id != payment.pk
            or existing.amount != amount
            or existing.reason != reason
            or existing.requested_by_id != getattr(requested_by, 'pk', None)
        ):
            raise RefundIdempotencyConflict(
                'Idempotency key was already used for a different refund request.'
            )

    existing = (
        Remboursement.objects.select_for_update()
        .filter(idempotency_key=idempotency_key)
        .first()
    )
    if existing:
        assert_same_request(existing)
        return existing

    financial_transaction = _get_confirmed_transaction(payment)

    # Recheck after acquiring the payment lock to serialize concurrent requests.
    existing = (
        Remboursement.objects.select_for_update()
        .filter(idempotency_key=idempotency_key)
        .first()
    )
    if existing:
        assert_same_request(existing)
        return existing

    refunds = Remboursement.objects.filter(payment_id=payment.pk)
    reserved = _amount_sum(
        refunds.filter(
            status__in=(
                Remboursement.Status.PENDING,
                Remboursement.Status.SUCCEEDED,
            )
        )
    )
    if amount > payment.montant - reserved:
        raise RefundAmountError('Refund amount exceeds the available balance.')

    try:
        with transaction.atomic():
            refund = Remboursement.objects.create(
                idempotency_key=idempotency_key,
                payment=payment,
                transaction=financial_transaction,
                amount=amount,
                currency=financial_transaction.currency,
                environment=financial_transaction.environment,
                requested_by=requested_by,
                reason=reason,
            )
    except IntegrityError:
        existing = Remboursement.objects.select_for_update().filter(
            idempotency_key=idempotency_key
        ).first()
        if existing:
            assert_same_request(existing)
            return existing
        raise

    RemboursementHistorique.objects.create(
        refund=refund,
        previous_status='',
        status=refund.status,
        event_type=RemboursementHistorique.EventType.CREATED,
        source=RemboursementHistorique.Source.USER if requested_by else (
            RemboursementHistorique.Source.SYSTEM
        ),
        actor=requested_by,
        note=reason,
    )
    return refund


@transaction.atomic
def mark_refund_submitted(refund_id):
    """Record dispatch initiation; external submission is not implemented here."""
    payment_id = Remboursement.objects.values_list(
        'payment_id',
        flat=True,
    ).get(pk=refund_id)
    Paiement.objects.select_for_update().get(pk=payment_id)
    TransactionFinanciere.objects.select_for_update().get(payment_id=payment_id)
    refund = Remboursement.objects.select_for_update().get(
        pk=refund_id,
        payment_id=payment_id,
    )
    if refund.status != Remboursement.Status.PENDING:
        raise RefundStateError('Only a pending refund can be submitted.')
    if refund.submitted_at is not None:
        return refund

    refund.submitted_at = timezone.now()
    refund.save(update_fields=['submitted_at', 'updated_at'])
    RemboursementHistorique.objects.create(
        refund=refund,
        previous_status=refund.status,
        status=refund.status,
        event_type=RemboursementHistorique.EventType.SUBMITTED,
        source=RemboursementHistorique.Source.SYSTEM,
        note='Submission initiation recorded; no provider call was made.',
    )
    return refund


@transaction.atomic
def cancel_refund(refund_id, *, actor=None, note=''):
    """Cancel an unsubmitted internal request and release its reservation."""
    payment_id = Remboursement.objects.values_list(
        'payment_id',
        flat=True,
    ).get(pk=refund_id)
    Paiement.objects.select_for_update().get(pk=payment_id)
    TransactionFinanciere.objects.select_for_update().get(payment_id=payment_id)
    refund = Remboursement.objects.select_for_update().get(
        pk=refund_id,
        payment_id=payment_id,
    )
    if refund.status != Remboursement.Status.PENDING:
        raise RefundStateError('Only a pending refund can be cancelled.')
    if refund.submitted_at is not None:
        raise RefundStateError(
            'A submitted refund cannot be cancelled without provider confirmation.'
        )

    previous_status = refund.status
    refund.status = Remboursement.Status.CANCELLED
    refund.save(update_fields=['status', 'updated_at'])
    RemboursementHistorique.objects.create(
        refund=refund,
        previous_status=previous_status,
        status=refund.status,
        event_type=RemboursementHistorique.EventType.STATUS_CHANGED,
        source=RemboursementHistorique.Source.USER if actor else (
            RemboursementHistorique.Source.SYSTEM
        ),
        actor=actor,
        note=note,
    )
    return refund


def _validate_verification_proof(refund, financial_transaction, proof):
    if not isinstance(proof, RefundVerificationProof):
        raise RefundProofError(
            'A result issued by a trusted provider verifier is required.'
        )
    if proof.result not in ('succeeded', 'failed'):
        raise RefundProofError('Provider result has not been normalized as terminal.')
    if not proof.provider_reference:
        raise RefundProofError('Verified provider reference is required.')
    if (
        proof.refund_reference != str(refund.reference)
        or proof.payment_id != refund.payment_id
        or refund.transaction_id != financial_transaction.pk
        or financial_transaction.payment_id != refund.payment_id
        or proof.transaction_reference != str(financial_transaction.reference)
        or proof.original_provider_reference
        != financial_transaction.provider_reference
        or proof.amount != refund.amount
        or proof.currency != refund.currency
        or proof.environment != refund.environment
        or proof.verified_at is None
    ):
        raise RefundProofError(
            'Verified provider result does not match the refund request.'
        )


def _rounded_platform_target(total_refunded, financial_transaction):
    if total_refunded == financial_transaction.gross_amount:
        return financial_transaction.ivoire_connect_amount
    return (
        financial_transaction.ivoire_connect_amount
        * total_refunded
        / financial_transaction.gross_amount
    ).quantize(CENT, rounding=ROUND_HALF_UP)


def _create_accounting_adjustment(refund, financial_transaction, previous_refunded):
    total_refunded = previous_refunded + refund.amount
    if total_refunded > financial_transaction.gross_amount:
        raise RefundAmountError('Verified refunds exceed the original payment.')

    previous_platform_amount = _field_sum(
        RemboursementEcritureComptable.objects.filter(
            transaction=financial_transaction
        ),
        'ivoire_connect_amount',
    )
    platform_amount = (
        _rounded_platform_target(total_refunded, financial_transaction)
        - previous_platform_amount
    )
    partner_amount = refund.amount - platform_amount
    if platform_amount < ZERO or partner_amount < ZERO:
        raise RefundAmountError('Refund allocation is inconsistent with the original split.')

    revenue = Revenu.objects.filter(transaction=financial_transaction).first()
    commission = Commission.objects.filter(payment_id=refund.payment_id).first()
    RemboursementEcritureComptable.objects.create(
        refund=refund,
        transaction=financial_transaction,
        revenue=revenue,
        commission=commission,
        amount=refund.amount,
        ivoire_connect_amount=platform_amount,
        partner_amount=partner_amount,
        currency=refund.currency,
    )


def _verify_refund_with_provider(refund, financial_transaction):
    """Fail closed until a trusted provider refund verifier is implemented."""
    raise RefundProofError(
        'No trusted provider refund verification adapter is configured.'
    )


@transaction.atomic
def record_verified_refund_result(refund_id):
    """Record a terminal provider result and create one reversal entry on success.

    The result can only come from the trusted provider verifier. No verifier is
    configured in this phase, so the operation fails closed without changing
    the refund.
    """
    payment_id = Remboursement.objects.values_list(
        'payment_id',
        flat=True,
    ).get(pk=refund_id)
    Paiement.objects.select_for_update().get(pk=payment_id)
    financial_transaction = (
        TransactionFinanciere.objects.select_for_update()
        .get(payment_id=payment_id)
    )
    refund = Remboursement.objects.select_for_update().get(
        pk=refund_id,
        payment_id=payment_id,
    )
    if refund.submitted_at is None:
        raise RefundProofError('Refund submission was not recorded.')
    proof = _verify_refund_with_provider(refund, financial_transaction)
    _validate_verification_proof(refund, financial_transaction, proof)

    target_status = (
        Remboursement.Status.SUCCEEDED
        if proof.result == 'succeeded'
        else Remboursement.Status.FAILED
    )
    if refund.status == target_status:
        if refund.provider_reference != proof.provider_reference:
            raise RefundProofError(
                'Provider reference conflicts with the recorded result.'
            )
        return refund
    if refund.status != Remboursement.Status.PENDING:
        raise RefundStateError('Only a pending refund can receive a provider result.')

    previous_refunded = _amount_sum(
        Remboursement.objects.filter(
            payment_id=payment_id,
            status=Remboursement.Status.SUCCEEDED,
        )
    )
    if target_status == Remboursement.Status.SUCCEEDED:
        _create_accounting_adjustment(
            refund,
            financial_transaction,
            previous_refunded,
        )

    previous_status = refund.status
    refund.status = target_status
    refund.provider_reference = proof.provider_reference
    refund.verified_at = proof.verified_at
    refund.save(update_fields=[
        'status',
        'provider_reference',
        'verified_at',
        'updated_at',
    ])
    RemboursementHistorique.objects.create(
        refund=refund,
        previous_status=previous_status,
        status=refund.status,
        event_type=RemboursementHistorique.EventType.PROVIDER_RESULT,
        source=RemboursementHistorique.Source.PROVIDER,
        provider_reference=proof.provider_reference,
        note=f'Provider result verified: {proof.result}.',
    )
    return refund
