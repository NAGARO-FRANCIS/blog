from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('logement', '0025_merge_cashier_into_receptionist'),
    ]

    operations = [
        migrations.AlterField(
            model_name='paiement',
            name='methode',
            field=models.CharField(
                choices=[
                    ('mobile_money', '📱 Mobile Money (Orange, MOUV, Moov, Wave)'),
                    ('mouv', '🟠 MOUV (ancien)'),
                    ('orange', '🟠 Orange Money (ancien)'),
                    ('wave', '🔵 Wave (ancien)'),
                    ('saspay', '💳 SasPay (Mobile Money et carte)'),
                    ('stripe', '💳 Carte bancaire (Stripe)'),
                    ('virement', '🏦 Virement bancaire'),
                    ('cash', '💵 Paiement sur place'),
                ],
                default='stripe',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='paiement',
            name='saspay_checkout_session_id',
            field=models.CharField(
                blank=True,
                help_text='Identifiant de la session checkout SasPay',
                max_length=255,
                null=True,
                unique=True,
            ),
        ),
        migrations.AddField(
            model_name='paiement',
            name='saspay_checkout_url',
            field=models.URLField(
                blank=True,
                help_text='URL de la session checkout hébergée par SasPay',
                max_length=2048,
            ),
        ),
    ]
