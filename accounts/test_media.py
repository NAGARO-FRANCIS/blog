from io import BytesIO
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase, override_settings

from ivoire.storage import PrivateR2Storage
from messagerie.models import Conversation, Message


class MediaAccessTests(TestCase):
    @override_settings(MEDIA_URL='/media/')
    def test_r2_storage_urls_remain_on_the_django_media_route(self):
        storage = PrivateR2Storage()

        self.assertEqual(
            storage.url('verification_docs/2026/01/id front.pdf'),
            '/media/verification_docs/2026/01/id%20front.pdf',
        )

    @mock.patch('ivoire.media.default_storage.open')
    def test_identity_documents_are_not_served_by_generic_media_route(self, storage_open):
        response = self.client.get('/media/verification_docs/2026/01/id.pdf')

        self.assertEqual(response.status_code, 404)
        storage_open.assert_not_called()

    @mock.patch('ivoire.media.default_storage.open')
    def test_public_listing_media_is_served_through_django(self, storage_open):
        storage_open.return_value = BytesIO(b'public image')

        response = self.client.get('/media/logements/2026/01/listing.jpg')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b''.join(response.streaming_content), b'public image')
        self.assertEqual(response['X-Content-Type-Options'], 'nosniff')

    @mock.patch('ivoire.media.default_storage.open')
    def test_message_attachments_require_conversation_membership(self, storage_open):
        participant = User.objects.create_user(
            username='media_participant',
            password='StrongPassword123!',
        )
        outsider = User.objects.create_user(
            username='media_outsider',
            password='StrongPassword123!',
        )
        conversation = Conversation.objects.create()
        conversation.participants.add(participant)
        attachment = 'messages/2026/01/attachment.pdf'
        Message.objects.create(
            conversation=conversation,
            expediteur=participant,
            contenu='Attached',
            attachment=attachment,
        )
        url = f'/media/{attachment}'

        self.assertEqual(self.client.get(url).status_code, 403)

        self.client.force_login(outsider)
        self.assertEqual(self.client.get(url).status_code, 404)
        storage_open.assert_not_called()

        self.client.force_login(participant)
        storage_open.return_value = BytesIO(b'private attachment')
        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            b''.join(response.streaming_content),
            b'private attachment',
        )
        self.assertEqual(response['Cache-Control'], 'private, no-store')
