"""Réception des webhooks SasPay : signature vérifiée, statut confirmé par l'API."""

import hashlib
import hmac
import json
import logging
import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.http import HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .models import Paiement
from .saspay_paiement import SasPayError, verifier_statut

log = logging.getLogger(__name__)


def _signature_valide(raw_body, signature, timestamp, secret):
    try:
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except (TypeError, ValueError):
        return False

    signed = f'{timestamp}.'.encode() + raw_body
    attendu = hmac.new(
        secret.encode(),
        signed,
        hashlib.sha256,
    ).hexdigest()

    return hmac.compare_digest(attendu, signature or '')


def _trouver_paiement(data):
    metadata = data.get('metadata')

    if isinstance(metadata, dict) and metadata.get('paiement_id'):
        try:
            paiement = Paiement.objects.filter(
                pk=int(metadata['paiement_id'])
            ).first()

            if paiement:
                return paiement

        except (TypeError, ValueError):
            pass

    for cle in (
        'checkout_session_id',
        'checkout_session',
        'session_id',
        'id',
    ):
        valeur = data.get(cle)

        if isinstance(valeur, str) and valeur:
            try:
                paiement = Paiement.objects.filter(
                    saspay_checkout_session_id=valeur
                ).first()

            except (ValidationError, ValueError):
                continue

            if paiement:
                return paiement

    return None


@csrf_exempt
@require_POST
def saspay_webhook(request):

    secret = getattr(settings, 'SASPAY_WEBHOOK_SECRET', '')

    if not secret:
        log.error('WEBHOOK_DIAGNOSTIC : secret serveur absent')
        return HttpResponse(status=503)

    signature = request.headers.get('X-Webhook-Signature', '')
    timestamp = request.headers.get('X-Webhook-Timestamp', '')

    if not timestamp:
        log.warning('WEBHOOK_DIAGNOSTIC : horodatage absent')
        return HttpResponse(status=400)

    try:
        timestamp_int = int(timestamp)
    except (TypeError, ValueError):
        log.warning('WEBHOOK_DIAGNOSTIC : horodatage invalide')
        return HttpResponse(status=400)

    if abs(time.time() - timestamp_int) > 300:
        log.warning('WEBHOOK_DIAGNOSTIC : horodatage hors délai')
        return HttpResponse(status=400)

    if not signature:
        log.warning('WEBHOOK_DIAGNOSTIC : signature absente')
        return HttpResponse(status=400)

    if not _signature_valide(
        request.body,
        signature,
        timestamp,
        secret,
    ):
        log.warning('WEBHOOK_DIAGNOSTIC : signature incorrecte')
        return HttpResponse(status=400)

    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        log.warning('WEBHOOK_DIAGNOSTIC : JSON invalide')
        return HttpResponse(status=400)

    if not isinstance(payload, dict):
        log.warning('WEBHOOK_DIAGNOSTIC : format JSON inattendu')
        return HttpResponse(status=400)

    event = payload.get('event')
    data = payload.get('data')

    if not isinstance(data, dict):
        data = {}

    if event in ('transaction.success', 'transaction.failed'):

        paiement = _trouver_paiement(data)

        if paiement is None:
            log.warning(
                'Webhook SasPay %s : paiement local introuvable',
                event,
            )

        else:
            try:
                verifier_statut(paiement)

            except SasPayError:
                log.exception(
                    'Vérification SasPay impossible (paiement %s)',
                    paiement.pk,
                )
                return HttpResponse(status=503)

    log.info('WEBHOOK_DIAGNOSTIC : événement reçu et traité')

    return HttpResponse(status=200)