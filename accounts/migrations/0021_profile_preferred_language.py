from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0020_alter_verificationlog_action'),
    ]

    operations = [
        migrations.AddField(
            model_name='profile',
            name='preferred_language',
            field=models.CharField(
                choices=[('fr', 'Français'), ('en', 'English')],
                default='fr',
                max_length=5,
            ),
        ),
    ]
