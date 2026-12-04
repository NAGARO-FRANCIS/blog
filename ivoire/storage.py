from urllib.parse import quote

from django.conf import settings
from storages.backends.s3 import S3Storage


class PrivateR2Storage(S3Storage):
    def url(self, name):
        return f'{settings.MEDIA_URL}{quote(name, safe="/")}'
