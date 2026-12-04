import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Profile


class Command(BaseCommand):
    help = "Crée le compte administrateur initial sur Render."

    def handle(self, *args, **options):
        username = os.environ.get("BOOTSTRAP_ADMIN_USERNAME")
        email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL")
        password = os.environ.get("BOOTSTRAP_ADMIN_PASSWORD")

        if not all([username, email, password]):
            self.stdout.write("Configuration initiale absente. Aucune action.")
            return

        if len(password) < 12:
            raise CommandError("Le mot de passe doit contenir au moins 12 caractères.")

        User = get_user_model()

        with transaction.atomic():
            user = User.objects.filter(username__iexact=username).first()

            if user is None:
                user = User.objects.create_superuser(
                    username=username,
                    email=email,
                    password=password,
                )
                self.stdout.write(self.style.SUCCESS("Compte administrateur créé."))
            else:
                if not user.is_superuser:
                    raise CommandError(
                        "Ce nom d'utilisateur existe déjà et n'est pas administrateur."
                    )

                if user.email.lower() != email.lower():
                    raise CommandError(
                        "L'adresse e-mail du compte existant est différente."
                    )

                self.stdout.write("Le compte administrateur existe déjà.")

            Profile.objects.get_or_create(
                user=user,
                defaults={
                    "ville": "Non renseignée",
                    "telephone": "",
                },
            )

        self.stdout.write(self.style.SUCCESS("Initialisation terminée."))