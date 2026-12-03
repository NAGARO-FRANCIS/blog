from decimal import Decimal, ROUND_HALF_UP

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from finance.forms import FinanceDashboardFilterForm
from finance.models import (
    AbonnementPayant,
    Commission,
    Depense,
    JournalAuditFinancier,
    Remboursement,
    TransactionFinanciere,
)
from finance.services.dashboard import build_finance_dashboard

from .access import require_finance_access


def _dashboard_page(request, *, default_period='month'):
    grant = require_finance_access(request)
    filters = request.GET.copy()
    filters.setdefault('period', default_period)
    filters.setdefault('environment', 'all')
    filters.setdefault('currency', '')
    filters.setdefault('transaction_status', '')
    form = FinanceDashboardFilterForm(filters)
    if not form.is_valid():
        return render(
            request,
            'financepanel/dashboard.html',
            {
                'filter_form': form,
                'summaries': [],
                'unclassified_expenses': [],
                'unknown_environment_transactions': [],
                'latest_transactions': [],
                'finance_access': grant,
                'invalid_filters': True,
                'data_coverage_warning': True,
            },
            status=400,
        )

    cleaned = form.cleaned_data
    dashboard_data = build_finance_dashboard(
        period=cleaned['period'],
        start_date=cleaned['start_date'],
        end_date=cleaned['end_date'],
        environment=cleaned['environment'] or 'all',
        currency=cleaned['currency'],
        transaction_status=cleaned['transaction_status'],
    )
    for summary in dashboard_data['summaries']:
        total_commissions = summary['platform_commissions']
        for item in summary['commission_breakdown']:
            item['label'] = dict(TransactionFinanciere.Source.choices).get(
                item['source'],
                'Source inconnue',
            )
            item['percent'] = (
                int(
                    (
                        item['amount'] * Decimal('100') / total_commissions
                    ).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
                )
                if total_commissions > Decimal('0')
                else 0
            )
    return render(
        request,
        'financepanel/dashboard.html',
        {
            'filter_form': form,
            'finance_access': grant,
            'invalid_filters': False,
            'data_coverage_warning': True,
            **dashboard_data,
        },
    )


@login_required
@require_GET
def dashboard(request):
    return _dashboard_page(request)


def _money(amount, currency):
    return f'{amount:.2f} {currency}'


def _date(value):
    if value is None:
        return '—'
    return value.strftime('%d/%m/%Y')


def _datetime(value):
    if value is None:
        return '—'
    return timezone.localtime(value).strftime('%d/%m/%Y %H:%M')


def _render_table(
    request,
    *,
    title,
    description,
    headers,
    queryset,
    row_builder,
    empty_message,
    owner_only=True,
):
    grant = require_finance_access(request, owner_only=owner_only)
    page_obj = Paginator(queryset, 50).get_page(request.GET.get('page'))
    rows = [row_builder(item) for item in page_obj.object_list]
    return render(
        request,
        'financepanel/table.html',
        {
            'finance_access': grant,
            'title': title,
            'description': description,
            'headers': headers,
            'rows': rows,
            'page_obj': page_obj,
            'empty_message': empty_message,
        },
    )


@login_required
@require_GET
def transactions(request):
    queryset = TransactionFinanciere.objects.order_by('-created_at')
    status = request.GET.get('status', '')
    environment = request.GET.get('environment', '')
    currency = request.GET.get('currency', '')
    if status in TransactionFinanciere.Status.values:
        queryset = queryset.filter(status=status)
    if environment in ('test', 'live'):
        queryset = queryset.filter(environment=environment)
    if currency:
        queryset = queryset.filter(currency=currency[:3])
    return _render_table(
        request,
        title='Transactions',
        description='Écritures du grand livre, séparées par devise et environnement.',
        headers=('Référence', 'Source', 'Volume brut', 'Part plateforme', 'Part partenaire', 'Devise', 'Statut', 'Environnement', 'Confirmée le'),
        queryset=queryset,
        row_builder=lambda item: (
            str(item.reference),
            item.get_source_display(),
            _money(item.gross_amount, item.currency),
            _money(item.ivoire_connect_amount, item.currency),
            _money(item.partner_amount, item.currency),
            item.currency,
            item.get_status_display(),
            item.get_environment_display() or 'Inconnu',
            _datetime(item.confirmed_at),
        ),
        empty_message='Aucune transaction du grand livre.',
    )


@login_required
@require_GET
def commissions(request):
    queryset = Commission.objects.select_related('payment__financial_transaction').order_by('-created_at')
    return _render_table(
        request,
        title='Commissions',
        description='Montants et taux enregistrés; aucun taux historique n’est recalculé.',
        headers=('Référence', 'Taux enregistré', 'Commission', 'Part partenaire', 'Devise', 'Statut', 'Environnement', 'Calculée le'),
        queryset=queryset,
        row_builder=lambda item: (
            str(item.reference),
            f'{item.rate:.4f} %',
            _money(item.commission_amount, item.currency),
            _money(item.partner_amount, item.currency),
            item.currency,
            item.get_status_display(),
            item.get_environment_display(),
            _datetime(item.calculated_at),
        ),
        empty_message='Aucune commission enregistrée.',
    )


@login_required
@require_GET
def subscriptions(request):
    queryset = AbonnementPayant.objects.select_related(
        'plan',
        'transaction',
    ).order_by('-created_at')
    return _render_table(
        request,
        title='Abonnements commerciaux',
        description='Abonnements payants du modèle Finance; les abonnements sociaux sont exclus.',
        headers=('Référence', 'Offre', 'Montant facturé', 'Devise', 'Statut', 'Environnement', 'Début', 'Fin'),
        queryset=queryset,
        row_builder=lambda item: (
            str(item.reference),
            item.plan.code,
            _money(item.charged_amount, item.currency),
            item.currency,
            item.get_status_display(),
            item.transaction.get_environment_display() if item.transaction_id else 'Inconnu',
            _datetime(item.starts_at),
            _datetime(item.ends_at),
        ),
        empty_message='Aucun abonnement commercial enregistré.',
    )


@login_required
@require_GET
def services(request):
    service_sources = (
        TransactionFinanciere.Source.PREMIUM,
        TransactionFinanciere.Source.SPONSORED_LISTING,
        TransactionFinanciere.Source.ADVERTISING,
    )
    queryset = TransactionFinanciere.objects.filter(
        source__in=service_sources,
    ).order_by('-created_at')
    return _render_table(
        request,
        title='Services premium',
        description='Services premium, annonces sponsorisées et publicité présents au grand livre.',
        headers=('Référence', 'Service', 'Volume brut', 'Part plateforme', 'Devise', 'Statut', 'Environnement', 'Créée le'),
        queryset=queryset,
        row_builder=lambda item: (
            str(item.reference),
            item.get_source_display(),
            _money(item.gross_amount, item.currency),
            _money(item.ivoire_connect_amount, item.currency),
            item.currency,
            item.get_status_display(),
            item.get_environment_display(),
            _datetime(item.created_at),
        ),
        empty_message='Aucune transaction de service enregistrée.',
    )


@login_required
@require_GET
def refunds(request):
    queryset = Remboursement.objects.select_related('transaction').order_by('-created_at')
    return _render_table(
        request,
        title='Remboursements',
        description='Les demandes en attente sont distinctes des remboursements vérifiés et comptabilisés.',
        headers=('Référence', 'Transaction initiale', 'Montant', 'Devise', 'Statut', 'Environnement', 'Demandé le', 'Vérifié le'),
        queryset=queryset,
        row_builder=lambda item: (
            str(item.reference),
            str(item.transaction.reference),
            _money(item.amount, item.currency),
            item.currency,
            item.get_status_display(),
            item.get_environment_display(),
            _datetime(item.created_at),
            _datetime(item.verified_at),
        ),
        empty_message='Aucun remboursement enregistré.',
    )


@login_required
@require_GET
def expenses(request):
    queryset = Depense.objects.order_by('-expense_date', '-created_at')
    return _render_table(
        request,
        title='Dépenses',
        description='Les dépenses ne possèdent pas de classification test/production; elles restent hors des totaux par environnement.',
        headers=('Référence', 'Catégorie', 'Montant', 'Devise', 'Statut', 'Date', 'Validée le'),
        queryset=queryset,
        row_builder=lambda item: (
            str(item.reference),
            item.get_category_display(),
            _money(item.amount, item.currency),
            item.currency,
            item.get_status_display(),
            _date(item.expense_date),
            _datetime(item.validated_at),
        ),
        empty_message='Aucune dépense enregistrée.',
    )


@login_required
@require_GET
def reports(request):
    return _dashboard_page(request, default_period='year')


@login_required
@require_GET
def treasury(request):
    grant = require_finance_access(request, owner_only=True)
    return render(
        request,
        'financepanel/unavailable.html',
        {
            'finance_access': grant,
            'title': 'Trésorerie',
            'message': (
                'Aucun compte de trésorerie, rapprochement bancaire ou solde '
                'disponible ne permet de calculer la trésorerie réelle.'
            ),
        },
    )


@login_required
@require_GET
def history(request):
    queryset = JournalAuditFinancier.objects.filter(
        Q(producer='financepanel.access')
        | Q(content_type__app_label='finance')
    ).order_by('-recorded_at')
    return _render_table(
        request,
        title='Historique des opérations',
        description='Journal financier append-only; les identifiants personnels des acteurs ne sont pas affichés.',
        headers=('Référence objet', 'Événement', 'Statut précédent', 'Nouveau statut', 'Origine', 'Producteur', 'Enregistré le'),
        queryset=queryset,
        row_builder=lambda item: (
            item.object_reference or item.object_id,
            item.get_event_type_display(),
            item.previous_status or '—',
            item.new_status or '—',
            item.get_source_display(),
            item.producer,
            _datetime(item.recorded_at),
        ),
        empty_message='Aucun événement financier enregistré.',
    )
