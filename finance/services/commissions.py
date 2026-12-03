from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction

from finance.models import Commission


@transaction.atomic
def calculate_reservation_commission(*, paiement, commission_rate, environment):
    """Create one immutable commission for a reservation using a supplied frozen rate."""
    existing = (
        Commission.objects.select_for_update()
        .filter(reservation=paiement.reservation)
        .first()
    )
    if existing:
        return existing

    if commission_rate is None:
        raise ValueError('A commission rate is required.')
    gross_amount = paiement.reservation.montant_final
    if paiement.montant != gross_amount:
        raise ValueError('Payment amount differs from reservation amount.')

    commission_amount = (
        gross_amount * commission_rate / Decimal('100')
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    partner_amount = gross_amount - commission_amount

    return Commission.objects.create(
        reservation=paiement.reservation,
        payment=paiement,
        gross_amount=gross_amount,
        rate=commission_rate,
        commission_amount=commission_amount,
        partner_amount=partner_amount,
        currency='XOF',
        status=Commission.Status.PENDING,
        environment=environment,
    )
