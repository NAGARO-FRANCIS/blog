import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ('logement', '0023_employeetablissement'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='InvitationEmployeEtablissement',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(max_length=254)),
                ('role', models.CharField(choices=[('gerant', 'Gérant'), ('receptionniste', 'Réceptionniste'), ('caissier', 'Caissier')], max_length=20)),
                ('token', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('expires_at', models.DateTimeField()),
                ('accepted_at', models.DateTimeField(blank=True, null=True)),
                ('revoked_at', models.DateTimeField(blank=True, null=True)),
                ('etablissement', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='invitations_employes', to='logement.etablissement')),
                ('invited_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='invitations_employes_envoyees', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'Invitation d’employé',
                'verbose_name_plural': 'Invitations d’employés',
                'ordering': ['-created_at'],
            },
        ),
        migrations.AddConstraint(
            model_name='invitationemployeetablissement',
            constraint=models.UniqueConstraint(
                condition=Q(('accepted_at__isnull', True), ('revoked_at__isnull', True)),
                fields=('email',),
                name='unique_pending_staff_email',
            ),
        ),
    ]
