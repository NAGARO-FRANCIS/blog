from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management.base import BaseCommand, CommandError

from financepanel.access import grant_finance_access, revoke_finance_access
from financepanel.models import FinanceAccessGrant


class Command(BaseCommand):
    help = (
        'Explicitly grant or revoke Ivoire Finance access. '
        'The actor must be a superuser for initial setup or an authorized owner.'
    )

    def add_arguments(self, parser):
        parser.add_argument('action', choices=('grant', 'revoke'))
        parser.add_argument('--target-user-id', required=True, type=int)
        parser.add_argument('--actor-user-id', required=True, type=int)
        parser.add_argument('--reason', required=True)
        parser.add_argument(
            '--role',
            choices=FinanceAccessGrant.Role.values,
            help='Required with grant; ignored with revoke.',
        )

    def handle(self, *_args, **options):
        if options['action'] == 'grant' and not options['role']:
            raise CommandError('--role is required when action is grant.')

        user_model = get_user_model()
        try:
            target_user = user_model.objects.get(pk=options['target_user_id'])
            actor = user_model.objects.get(pk=options['actor_user_id'])
        except user_model.DoesNotExist as exc:
            raise CommandError('The target or actor user does not exist.') from exc

        try:
            if options['action'] == 'grant':
                grant = grant_finance_access(
                    target_user=target_user,
                    actor=actor,
                    role=options['role'],
                    reason=options['reason'],
                )
                action = 'granted'
            else:
                grant = revoke_finance_access(
                    target_user=target_user,
                    actor=actor,
                    reason=options['reason'],
                )
                action = 'revoked'
        except (PermissionDenied, ValidationError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f'Ivoire Finance access {action} for user id {grant.target_user_id} '
                f'with role {grant.role}.'
            )
        )
