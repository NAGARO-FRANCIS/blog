import json
import logging
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings


logger = logging.getLogger(__name__)
ZAVUDEV_MESSAGES_URL = 'https://api.zavu.dev/v1/messages'


def send_sms(phone_number: str, message: str) -> bool:
    backend = getattr(settings, 'SMS_BACKEND', 'console')
    if backend in ('', 'console'):
        if settings.DEBUG:
            logger.info('[SMS -> %s] %s', phone_number, message)
            return True
        logger.error('SMS console backend is disabled outside DEBUG.')
        return False

    if backend != 'zavudev':
        logger.error('Unsupported SMS backend: %s', backend)
        return False

    api_key = getattr(settings, 'ZAVUDEV_API_KEY', '')
    if not api_key:
        logger.error('Zavudev SMS backend requires ZAVUDEV_API_KEY.')
        return False

    payload = json.dumps({
        'to': phone_number,
        'text': message,
        'channel': 'sms',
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

    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode('utf-8'))
    except HTTPError as exc:
        logger.error('Zavudev rejected SMS request with HTTP status %s.', exc.code)
        return False
    except (URLError, TimeoutError) as exc:
        logger.error('Could not reach Zavudev SMS API: %s', exc)
        return False
    except (UnicodeDecodeError, json.JSONDecodeError):
        logger.error('Zavudev SMS API returned an invalid JSON response.')
        return False

    if not isinstance(result, dict):
        logger.error('Zavudev SMS API returned an unexpected response.')
        return False

    message_result = result.get('message')
    if not isinstance(message_result, dict) or not message_result.get('id'):
        error = result.get('error')
        error_code = error.get('code') if isinstance(error, dict) else result.get('code')
        logger.error(
            'Zavudev did not confirm SMS acceptance%s.',
            f' (code: {error_code})' if error_code else '',
        )
        return False

    return True
