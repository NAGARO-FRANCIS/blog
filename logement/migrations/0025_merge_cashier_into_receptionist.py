from django.db import migrations, models


def merge_cashier_roles(apps, schema_editor):
    EmployeEtablissement = apps.get_model('logement', 'EmployeEtablissement')
    InvitationEmployeEtablissement = apps.get_model(
        'logement',
        'InvitationEmployeEtablissement',
    )

    EmployeEtablissement.objects.filter(role='caissier').update(role='receptionniste')
    InvitationEmployeEtablissement.objects.filter(role='caissier').update(
        role='receptionniste'
    )


def reverse_cashier_roles(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ('logement', '0024_invitationemployeetablissement'),
    ]

    operations = [
        migrations.RunPython(merge_cashier_roles, reverse_cashier_roles),
        migrations.AlterField(
            model_name='employeetablissement',
            name='role',
            field=models.CharField(
                choices=[
                    ('gerant', 'Gérant'),
                    ('receptionniste', 'Réceptionniste'),
                ],
                max_length=20,
            ),
        ),
        migrations.AlterField(
            model_name='invitationemployeetablissement',
            name='role',
            field=models.CharField(
                choices=[
                    ('gerant', 'Gérant'),
                    ('receptionniste', 'Réceptionniste'),
                ],
                max_length=20,
            ),
        ),
    ]
