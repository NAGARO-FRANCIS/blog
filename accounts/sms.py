import json
import logging
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
import re
from django.conf import settings


logger = logging.getLogger(__name__)

ZAVUDEV_MESSAGES_URL = 'https://api.zavu.dev/v1/messages'

def normalize_phone_number(phone_number: str) -> str:
    """
    Convertit un numéro ivoirien local en format international E.164.
    Ne modifie jamais le numéro enregistré en base de données.
    """
    if not phone_number:
        raise ValueError("Numéro de téléphone vide.")

    phone = re.sub(r'[\s().-]', '', str(phone_number))

    if phone.startswith('00'):
        phone = '+' + phone[2:]
    elif phone.startswith('225'):
        phone = '+' + phone
    elif len(phone) == 10 and phone.isdigit():
        phone = '+225' + phone

    if not re.fullmatch(r'\+[1-9]\d{7,14}', phone):
        raise ValueError("Format de numéro de téléphone invalide.")

    return phone

def send_sms(phone_number: str, message: str) -> bool:

    backend = getattr(settings, 'SMS_BACKEND', 'console')

    # Mode console : développement local uniquement
    if backend in ('', 'console'):
        if settings.DEBUG:
            logger.info('[SMS -> %s] %s', phone_number, message)
            return True

        logger.error('SMS console backend is disabled outside DEBUG.')
        return False

    # Vérification du fournisseur
    if backend != 'zavudev':
        logger.error('Unsupported SMS backend: %s', backend)
        return False

    # Vérification de la clé API
    api_key = getattr(settings, 'ZAVUDEV_API_KEY', '')

    if not api_key:
        logger.error('Zavudev SMS backend requires ZAVUDEV_API_KEY.')
        return False

    try:
        phone_number = normalize_phone_number(phone_number)
    except ValueError as exc:
        logger.error('Invalid SMS recipient: %s', exc)
        return False


    # Vérification de l'identifiant de l'expéditeur
    # Préparation de la requête
    payload = json.dumps({
        'to': phone_number,
        'text': message,
        'channel': 'sms_oneway',
    }).encode('utf-8')

    request = Request(
        ZAVUDEV_MESSAGES_URL,
        data=payload,
       headers={
    'Authorization': f'Bearer {api_key}',
    'Content-Type': 'application/json',
},
        method='POST',
    )

    # Envoi du SMS
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode('utf-8'))

    except HTTPError as exc:
        try:
            error_body = exc.read().decode('utf-8')
            error_data = json.loads(error_body)

            if isinstance(error_data, dict):
                detail = (
                    error_data.get('message')
                    or error_data.get('error')
                    or error_data.get('detail')
                    or error_data.get('code')
                    or 'Erreur non précisée'
                )
            else:
                detail = 'Réponse inattendue du fournisseur'

        except (UnicodeDecodeError, json.JSONDecodeError):
            detail = 'Réponse illisible du fournisseur'

        logger.error(
            'Zavudev HTTP %s : %s',
            exc.code,
            str(detail)[:500],
        )
        return False

    except (URLError, TimeoutError) as exc:
        logger.error('Could not reach Zavudev SMS API: %s', exc)
        return False

    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.error('Zavudev SMS API returned an invalid JSON response.')
        return False

    # Vérification de la réponse
    if not isinstance(result, dict):
        logger.error('Zavudev SMS API returned an unexpected response.')
        return False

    message_result = result.get('message')

    if not isinstance(message_result, dict) or not message_result.get('id'):

        error = result.get('error')

        error_code = (
            error.get('code')
            if isinstance(error, dict)
            else result.get('code')
        )

        logger.error(
            'Zavudev did not confirm SMS acceptance%s.',
            f' (code: {error_code})' if error_code else '',
        )

        return False

    logger.info('Zavudev accepted SMS request successfully.')

    return True