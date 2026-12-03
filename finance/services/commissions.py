from decimal import Decimal, ROUND_HALF_UP

from django.db import IntegrityError, transaction
from django.db.models import Q

from finance.models import Commission
from logement.models import Paiement


class CommissionConsistencyError(ValueError):
    """An existing commission does not match the requested operation."""


def _find_existing_commission(reservation_id, payment_id):
    matches = list(
        Commission.objects.select_for_update()
        .filter(Q(reservation_id=reservation_id) | Q(payment_id=payment_id))
        .order_by('pk')[:2]
    )
    if len(matches) > 1:
        raise CommissionConsistencyError(
            'Multiple commissions match the reservation or payment.'
        )
    return matches[0] if matches else None


def _assert_commission_matches(commission, expected):
    if any(
        getattr(commission, field) != value
        for field, value in expected.items()
    ):
        raise CommissionConsistencyError(
            'Existing commission does not match the reservation, payment, '
            'rate, amount, currency, or environment.'
        )


@transaction.atomic
def calculate_reservation_commission(*, paiement, commission_rate, environment):
    """Create or return the single commission for a reservation and payment."""
    if commission_rate is None:
        raise ValueError('A commission rate is required.')

    locked_payment = (
        Paiement.objects.select_for_update()
        .select_related('reservation')
        .get(pk=paiement.pk)
    )
    reservation = locked_payment.reservation
    gross_amount = reservation.montant_final
    if locked_payment.montant != gross_amount:
        raise ValueError('Payment amount differs from reservation amount.')

    commission_amount = (
        gross_amount * commission_rate / Decimal('100')
    ).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    partner_amount = gross_amount - commission_amount
    expected = {
        'reservation_id': reservation.pk,
        'payment_id': locked_payment.pk,
        'gross_amount': gross_amount,
        'rate': commission_rate,
        'commission_amount': commission_amount,
        'partner_amount': partner_amount,
        'currency': 'XOF',
        'environment': environment,
    }

    existing = _find_existing_commission(reservation.pk, locked_payment.pk)
    if existing:
        _assert_commission_matches(existing, expected)
        return existing

    try:
        with transaction.atomic():
            return Commission.objects.create(
                reservation=reservation,
                payment=locked_payment,
                gross_amount=gross_amount,
                rate=commission_rate,
                commission_amount=commission_amount,
                partner_amount=partner_amount,
                currency='XOF',
                status=Commission.Status.PENDING,
                environment=environment,
            )
    except IntegrityError:
        existing = _find_existing_commission(reservation.pk, locked_payment.pk)
        if existing is None:
            raise
        _assert_commission_matches(existing, expected)
        return existing
