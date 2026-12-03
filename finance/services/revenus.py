from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from finance.models import Commission, Revenu, TransactionFinanciere


class RevenueConsistencyError(ValueError):
    """An existing revenue does not match the confirmed transaction."""


def _revenue_source(transaction_record):
    if transaction_record.source == 'reservation':
        return Revenu.Source.RESERVATION
    if transaction_record.source == 'subscription':
        return Revenu.Source.SUBSCRIPTION
    return Revenu.Source.OTHER


def _find_existing_revenue(transaction_id, commission_id):
    query = Q(transaction_id=transaction_id)
    if commission_id is not None:
        query |= Q(commission_id=commission_id)
    matches = list(
        Revenu.objects.select_for_update()
        .filter(query)
        .order_by('pk')[:2]
    )
    if len(matches) > 1:
        raise RevenueConsistencyError(
            'Multiple revenues match the transaction or commission.'
        )
    return matches[0] if matches else None


def _assert_revenue_matches(revenue, expected):
    if any(
        getattr(revenue, field) != value
        for field, value in expected.items()
    ):
        raise RevenueConsistencyError(
            'Existing revenue does not match the transaction reference, '
            'commission, amount, currency, or environment.'
        )


@transaction.atomic
def ensure_revenue_for_confirmed_transaction(*, transaction_record, commission=None):
    """Return the unique live revenue for a confirmed transaction."""
    supplied_reference = transaction_record.reference
    transaction_record = (
        TransactionFinanciere.objects.select_for_update()
        .get(pk=transaction_record.pk)
    )
    if transaction_record.reference != supplied_reference:
        raise RevenueConsistencyError(
            'Financial transaction reference changed during revenue creation.'
        )
    if transaction_record.environment == 'test':
        return None
    if transaction_record.status != 'confirmed':
        return None

    if commission is None and transaction_record.source == 'reservation':
        if transaction_record.payment_id:
            commission = (
                Commission.objects.select_for_update()
                .filter(payment_id=transaction_record.payment_id)
                .first()
            )
    elif commission is not None:
        commission = Commission.objects.select_for_update().get(pk=commission.pk)

    if commission is not None and (
        (
            transaction_record.payment_id
            and commission.payment_id != transaction_record.payment_id
        )
        or (
            transaction_record.reservation_id
            and commission.reservation_id != transaction_record.reservation_id
        )
        or commission.gross_amount != transaction_record.gross_amount
        or commission.commission_amount != transaction_record.ivoire_connect_amount
        or commission.partner_amount != transaction_record.partner_amount
        or commission.currency != transaction_record.currency
        or commission.environment != transaction_record.environment
    ):
        raise RevenueConsistencyError(
            'Commission does not match the financial transaction.'
        )

    amount = (
        commission.commission_amount
        if commission is not None
        else transaction_record.ivoire_connect_amount
    )
    expected = {
        'transaction_id': transaction_record.pk,
        'commission_id': commission.pk if commission is not None else None,
        'paid_subscription_id': None,
        'source': _revenue_source(transaction_record),
        'amount': amount,
        'currency': transaction_record.currency,
        'environment': transaction_record.environment,
    }
    existing = _find_existing_revenue(
        transaction_record.pk,
        expected['commission_id'],
    )
    if existing:
        _assert_revenue_matches(existing, expected)
        return existing

    now = timezone.now()
    try:
        with transaction.atomic():
            return Revenu.objects.create(
                transaction=transaction_record,
                commission=commission,
                source=expected['source'],
                amount=amount,
                currency=transaction_record.currency,
                status=Revenu.Status.COLLECTED,
                environment=transaction_record.environment,
                acquired_at=now,
                collected_at=now,
            )
    except IntegrityError:
        existing = _find_existing_revenue(
            transaction_record.pk,
            expected['commission_id'],
        )
        if existing is None:
            raise
        _assert_revenue_matches(existing, expected)
        return existing
