"""SasPay hosted checkout and authoritative payment-status verification."""
import json
from dataclasses import dataclass
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import Paiement, Reservation


class SasPayError(Exception):
    """Base error for SasPay configuration and API failures."""


class SasPayNotConfigured(SasPayError):
    """The SasPay API key is missing or disallowed in the current environment."""


class SasPayAPIError(SasPayError):
    """SasPay returned an invalid response or an unsuccessful HTTP status."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class SasPayAmbiguousResponse(SasPayError):
    """SasPay returned incomplete or internally inconsistent verification data."""


@dataclass(frozen=True)
class SasPayVerificationProof:
    session_id: str
    transaction_id: str | None
    transaction_reference: str | None
    status: str
    amount: Decimal
    currency: str
    reservation_id: int
    paiement_id: int
    environment: str
    verified_at: object


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _request(method, path, payload=None):
    if not getattr(settings, 'SASPAY_ENABLED', False):
        raise SasPayNotConfigured('SasPay is disabled in this environment')

    api_key = getattr(settings, 'SASPAY_API_KEY', '').strip()
    if not api_key:
        raise SasPayNotConfigured('SASPAY_API_KEY is not configured')

    configured = getattr(settings, 'SASPAY_API_BASE_URL', '').strip()
    if api_key.startswith('sk_live_'):
        if settings.DEBUG:
            raise SasPayNotConfigured(
                'Live SasPay credentials are not allowed when DEBUG=True'
            )
        if settings.DJANGO_ENV != 'production':
            raise SasPayNotConfigured(
                'Live SasPay credentials are allowed only in production'
            )
    elif api_key.startswith('sk_test_'):
        if settings.DJANGO_ENV == 'production':
            raise SasPayNotConfigured(
                'Test SasPay credentials are not allowed in production'
            )
    else:
        raise SasPayAPIError('SasPay API key prefix is invalid')

    base_url = 'https://api.saspay.me/api/v1'
    if configured.rstrip('/') != base_url:
        raise SasPayAPIError(
            'SASPAY_API_BASE_URL must be https://api.saspay.me/api/v1',
            status_code=401,
        )

    body = json.dumps(payload).encode('utf-8') if payload is not None else None
    request = Request(
        f'{base_url}{path}',
        data=body,
        headers={
            'Authorization': f'Bearer {api_key}',
            'Content-Type': 'application/json',
            'Accept': 'application/json',
        },
        method=method,
    )

    try:
        with build_opener(_NoRedirect).open(request, timeout=15) as response:
            response_body = response.read()
    except HTTPError as exc:
        error_body = exc.read().decode('utf-8', errors='replace')
        print(f'SasPay HTTP {exc.code} ({base_url}{path}): {error_body}')
        raise SasPayAPIError(
            f'SasPay returned HTTP {exc.code}: {error_body}',
            status_code=exc.code,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise SasPayAPIError('Unable to reach SasPay') from exc

    try:
        result = json.loads(response_body)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise SasPayAPIError('SasPay returned invalid JSON') from exc

    if not isinstance(result, dict):
        raise SasPayAPIError('SasPay returned an invalid response')
    if result.get('success') is False:
        raise SasPayAPIError('SasPay rejected the request')

    data = result.get('data')
    return data if isinstance(data, dict) else result


def initier_paiement(paiement, return_url):
    """Create and persist one hosted SasPay checkout session for this payment."""
    if paiement.saspay_checkout_session_id and paiement.statut != 'failed':
        if not paiement.saspay_checkout_url:
            raise SasPayAPIError('Stored SasPay session has no checkout URL')
        return paiement.saspay_checkout_url

    reservation = paiement.reservation
    payload = {
        'amount': format(paiement.montant, '.2f'),
        'currency': 'XOF',
        'country': 'CI',
        'description': f'Reservation {reservation.pk} - {reservation.logement.titre}',
        'customer_email': reservation.client_email,
        'customer_name': reservation.client_nom,
        'customer_phone': reservation.client_telephone,
        'return_url': return_url,
        'metadata': {
            'reservation_id': reservation.pk,
            'paiement_id': paiement.pk,
        },
    }
    data = _request('POST', '/checkout-sessions/', payload)
    session_id = data.get('id')
    checkout_url = data.get('checkout_url')
    if not isinstance(session_id, str) or not isinstance(checkout_url, str):
        raise SasPayAPIError('SasPay checkout response is incomplete')
    try:
        UUID(session_id)
    except (ValueError, TypeError) as exc:
        raise SasPayAPIError('SasPay returned an invalid checkout session ID') from exc
    parsed_url = urlsplit(checkout_url)
    if parsed_url.scheme != 'https' or not parsed_url.netloc:
        raise SasPayAPIError('SasPay returned an invalid checkout URL')

    paiement.saspay_checkout_session_id = session_id
    paiement.saspay_checkout_url = checkout_url
    paiement.save(update_fields=[
        'saspay_checkout_session_id',
        'saspay_checkout_url',
    ])
    return checkout_url


@transaction.atomic
def appliquer_statut(paiement_id, transaction_status):
    """Apply a verified provider status idempotently."""
    reservation_id = Paiement.objects.values_list(
        'reservation_id',
        flat=True,
    ).get(pk=paiement_id)
    reservation = Reservation.objects.select_for_update().get(pk=reservation_id)
    paiement = Paiement.objects.select_for_update().get(pk=paiement_id)

    if paiement.statut in ('completed', 'refunded'):
        return paiement

    if transaction_status == 'SUCCESS':
        paiement.statut = 'completed'
        paiement.completed_at = timezone.now()
        paiement.save(update_fields=['statut', 'completed_at'])
        reservation.paye = True
        update_fields = ['paye', 'updated_at']
        if reservation.statut != 'cancelled':
            reservation.statut = 'confirmed'
            update_fields.append('statut')
        reservation.save(update_fields=update_fields)
    elif transaction_status == 'FAILED' and paiement.statut == 'pending':
        paiement.statut = 'failed'
        paiement.save(update_fields=['statut'])

    return paiement


def verifier_statut(paiement):
    """Fetch SasPay's current session status before updating local payment state."""
    if not paiement.saspay_checkout_session_id:
        raise SasPayAPIError('No SasPay checkout session is stored')

    proof = verifier_saspay(paiement)
    if proof.status == 'SUCCESS':
        return appliquer_statut(paiement.pk, 'SUCCESS')
    if proof.status == 'FAILED':
        return appliquer_statut(paiement.pk, 'FAILED')
    if proof.status == 'PENDING':
        return paiement
    return paiement


def verifier_saspay(paiement):
    """Verify session status and detail, and return an accounting-safe proof."""
    data = _request(
        'GET',
        f'/checkout-sessions/{paiement.saspay_checkout_session_id}/status/',
    )
    if data.get('id') != paiement.saspay_checkout_session_id:
        raise SasPayAPIError('SasPay checkout session ID did not match')

    detail = _request(
        'GET',
        f'/checkout-sessions/{paiement.saspay_checkout_session_id}/',
    )
    if detail.get('id') != paiement.saspay_checkout_session_id:
        raise SasPayAmbiguousResponse(
            'SasPay session detail ID did not match the status response'
        )

    session_status = data.get('status')
    detail_session_status = detail.get('status')
    transaction_status = data.get('transaction_status')
    if session_status not in ('PAID', 'PENDING', 'EXPIRED', 'CANCELLED'):
        raise SasPayAmbiguousResponse('Unknown SasPay session status')
    if detail_session_status not in ('PAID', 'PENDING', 'EXPIRED', 'CANCELLED'):
        raise SasPayAmbiguousResponse('Unknown SasPay detail session status')
    if detail_session_status != session_status:
        raise SasPayAmbiguousResponse(
            'SasPay status and detail responses are inconsistent'
        )

    if session_status == 'PAID':
        if transaction_status != 'SUCCESS':
            raise SasPayAmbiguousResponse(
                'Paid session has no documented successful transaction status'
            )
        verified_status = 'SUCCESS'
    elif session_status == 'PENDING':
        if transaction_status not in ('PENDING', None):
            raise SasPayAmbiguousResponse(
                'Pending session has an inconsistent transaction status'
            )
        verified_status = 'PENDING'
    elif session_status in ('EXPIRED', 'CANCELLED'):
        if transaction_status == 'SUCCESS':
            raise SasPayAmbiguousResponse(
                'Cancelled or expired session conflicts with a successful transaction'
            )
        verified_status = 'FAILED'
    else:
        raise SasPayAmbiguousResponse('SasPay verification is ambiguous')

    detail_amount = detail.get('amount')
    detail_currency = detail.get('currency')
    metadata = detail.get('metadata')
    if not isinstance(detail_amount, str):
        raise SasPayAmbiguousResponse('SasPay did not return a session amount')
    if not isinstance(detail_currency, str) or not detail_currency:
        raise SasPayAmbiguousResponse('SasPay did not return a session currency')
    if not isinstance(metadata, dict):
        raise SasPayAmbiguousResponse('SasPay did not return session metadata')

    try:
        provider_amount = Decimal(detail_amount)
        local_amount = Decimal(format(paiement.montant, '.2f'))
    except (ArithmeticError, ValueError):
        raise SasPayAmbiguousResponse('SasPay returned an invalid amount')

    if provider_amount != local_amount:
        raise SasPayAmbiguousResponse(
            'SasPay confirmed amount differs from the local reservation payment'
        )
    if detail_currency != 'XOF':
        raise SasPayAmbiguousResponse('SasPay session currency was unexpected')

    try:
        provider_paiement_id = int(metadata.get('paiement_id'))
        provider_reservation_id = int(metadata.get('reservation_id'))
    except (TypeError, ValueError):
        raise SasPayAmbiguousResponse(
            'SasPay session metadata does not contain local identifiers'
        )
    if provider_paiement_id != paiement.pk:
        raise SasPayAmbiguousResponse(
            'SasPay paiement_id metadata differs from the local payment'
        )
    if provider_reservation_id != paiement.reservation_id:
        raise SasPayAmbiguousResponse(
            'SasPay reservation_id metadata differs from the local reservation'
        )

    api_key = getattr(settings, 'SASPAY_API_KEY', '').strip()
    if api_key.startswith('sk_test_'):
        environment = 'test'
    elif api_key.startswith('sk_live_'):
        environment = 'live'
    else:
        raise SasPayAPIError('SasPay API key prefix is invalid')

    return SasPayVerificationProof(
        session_id=paiement.saspay_checkout_session_id,
        transaction_id=data.get('transaction_id'),
        transaction_reference=data.get('transaction_reference'),
        status=verified_status,
        amount=provider_amount,
        currency=detail_currency,
        reservation_id=paiement.reservation_id,
        paiement_id=paiement.pk,
        environment=environment,
        verified_at=timezone.now(),
    )