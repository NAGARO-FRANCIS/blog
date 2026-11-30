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
        if abs(time.time() - int(timestamp)) > 300:  # anti-rejeu : 5 minutes
            return False
    except (TypeError, ValueError):
        return False
    signed = f'{timestamp}.'.encode() + raw_body  # corps BRUT, jamais re-sérialisé
    attendu = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return hmac.compare_digest(attendu, signature or '')


def _trouver_paiement(data):
    """Retrouve le Paiement local à partir des données de l'événement.

    À VÉRIFIER : les noms de champs de `data` ne sont pas confirmés.
    Regarde un vrai événement dans « Journal des webhooks » (tableau de bord SasPay)
    et garde seulement le champ qui existe vraiment.
    """
    metadata = data.get('metadata')
    if isinstance(metadata, dict) and metadata.get('paiement_id'):
        try:
            paiement = Paiement.objects.filter(pk=int(metadata['paiement_id'])).first()
            if paiement:
                return paiement
        except (TypeError, ValueError):
            pass

    for cle in ('checkout_session_id', 'checkout_session', 'session_id', 'id'):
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
        log.error('SASPAY_WEBHOOK_SECRET manquant')
        return HttpResponse(status=503)

    if not _signature_valide(
        request.body,
        request.headers.get('X-Webhook-Signature', ''),
        request.headers.get('X-Webhook-Timestamp', ''),
        secret,
    ):
        return HttpResponse(status=400)

    try:
        payload = json.loads(request.body)
    except ValueError:
        return HttpResponse(status=400)

    event = payload.get('event')
    data = payload.get('data') if isinstance(payload.get('data'), dict) else {}

    if event in ('transaction.success', 'transaction.failed'):
        paiement = _trouver_paiement(data)
        if paiement is None:
            log.warning('Webhook SasPay %s : paiement local introuvable', event)
        else:
            try:
                # On ne se fie pas au webhook seul : le statut est reconfirmé
                # auprès de SasPay, puis appliqué une seule fois (idempotent).
                verifier_statut(paiement)
            except SasPayError:
                log.exception('Vérification SasPay impossible (paiement %s)', paiement.pk)
                return HttpResponse(status=503)  # SasPay pourra réessayer

    # webhook.test et autres événements : simple accusé de réception
    return HttpResponse(status=200)