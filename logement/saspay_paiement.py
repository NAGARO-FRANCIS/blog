"""SasPay hosted checkout and authoritative payment-status verification."""
import json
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
    """The SasPay API key is missing."""


class SasPayAPIError(SasPayError):
    """SasPay returned an invalid response or an unsuccessful HTTP status."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _request(method, path, payload=None):
    api_key = getattr(settings, 'SASPAY_API_KEY', '').strip()
    if not api_key:
        raise SasPayNotConfigured('SASPAY_API_KEY is not configured')

    configured = getattr(settings, 'SASPAY_API_BASE_URL', '').strip()
    if api_key.startswith('sk_test_'):
        base_url = 'https://sandbox-api.saspay.me/api/v1'
    elif configured:
        base_url = configured.rstrip('/')
    else:
        base_url = 'https://api.saspay.me/api/v1'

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
    if paiement.statut in ('completed', 'refunded'):
        return paiement
    if not paiement.saspay_checkout_session_id:
        raise SasPayAPIError('No SasPay checkout session is stored')

    data = _request(
        'GET',
        f'/checkout-sessions/{paiement.saspay_checkout_session_id}/status/',
    )
    if data.get('id') != paiement.saspay_checkout_session_id:
        raise SasPayAPIError('SasPay checkout session ID did not match')

    transaction_status = data.get('transaction_status')
    if transaction_status not in ('SUCCESS', 'FAILED'):
        return paiement
    return appliquer_statut(paiement.pk, transaction_status)