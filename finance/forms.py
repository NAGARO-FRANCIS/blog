from django import forms

from finance.models import TransactionFinanciere
from finance.services.dashboard import available_currencies


class FinanceDashboardFilterForm(forms.Form):
    PERIOD_CHOICES = (
        ('today', "Aujourd'hui"),
        ('week', 'Cette semaine'),
        ('month', 'Ce mois'),
        ('year', 'Cette année'),
        ('custom', 'Période personnalisée'),
    )
    ENVIRONMENT_CHOICES = (
        ('all', 'Tous — affichés séparément'),
        ('live', 'Production'),
        ('test', 'Test'),
    )

    period = forms.ChoiceField(
        choices=PERIOD_CHOICES,
        required=False,
        label='Période',
    )
    start_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
        label='Du',
    )
    end_date = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={'type': 'date'}),
        label='Au',
    )
    environment = forms.ChoiceField(
        choices=ENVIRONMENT_CHOICES,
        required=False,
        label='Environnement du grand livre',
    )
    currency = forms.ChoiceField(
        choices=(),
        required=False,
        label='Devise',
    )
    transaction_status = forms.ChoiceField(
        choices=(('', 'Tous les statuts'),)
        + tuple(TransactionFinanciere.Status.choices),
        required=False,
        label='Statut des transactions',
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        currencies = available_currencies()
        self.fields['currency'].choices = (
            ('', 'Toutes les devises — affichées séparément'),
            *((currency, currency) for currency in currencies),
        )

    def clean_period(self):
        return self.cleaned_data.get('period') or 'month'

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get('period') == 'custom':
            start_date = cleaned_data.get('start_date')
            end_date = cleaned_data.get('end_date')
            if not start_date:
                self.add_error('start_date', 'Indiquez le début de la période.')
            if not end_date:
                self.add_error('end_date', 'Indiquez la fin de la période.')
            if start_date and end_date and start_date > end_date:
                self.add_error('end_date', 'La date de fin doit suivre la date de début.')
        return cleaned_data
