from django.db import transaction
from django.utils import timezone

from finance.models import Revenu


@transaction.atomic
def ensure_revenue_for_confirmed_transaction(*, transaction_record, commission=None):
    """Return the unique live revenue for a confirmed transaction."""
    if transaction_record.environment == 'test':
        return None
    if transaction_record.status != 'confirmed':
        return None

    existing = (
        Revenu.objects.select_for_update()
        .filter(transaction=transaction_record)
        .first()
    )
    if existing:
        return existing

    if commission is None and transaction_record.source == 'reservation':
        commission = getattr(transaction_record.payment, 'finance_commission', None)

    amount = (
        commission.commission_amount
        if commission is not None
        else transaction_record.ivoire_connect_amount
    )
    now = timezone.now()
    return Revenu.objects.create(
        transaction=transaction_record,
        commission=commission,
        source=(
            Revenu.Source.RESERVATION
            if transaction_record.source == 'reservation'
            else Revenu.Source.SUBSCRIPTION
            if transaction_record.source == 'subscription'
            else Revenu.Source.OTHER
        ),
        amount=amount,
        currency=transaction_record.currency,
        status=Revenu.Status.COLLECTED,
        environment=transaction_record.environment,
        acquired_at=now,
        collected_at=now,
    )
