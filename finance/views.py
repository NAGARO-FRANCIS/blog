from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.http import require_GET

from finance.forms import FinanceDashboardFilterForm
from finance.services.dashboard import build_finance_dashboard


FINANCE_DASHBOARD_PERMISSION = 'finance.view_transactionfinanciere'


@require_GET
@login_required
def dashboard(request):
    if not request.user.is_staff or not request.user.has_perm(
        FINANCE_DASHBOARD_PERMISSION
    ):
        raise PermissionDenied

    default_environment = (
        'live' if settings.DJANGO_ENV == 'production' else 'test'
    )
    filters = request.GET.copy()
    filters.setdefault('period', 'month')
    filters.setdefault('environment', default_environment)
    filters.setdefault('currency', '')
    filters.setdefault('transaction_status', '')
    form = FinanceDashboardFilterForm(filters)
    if not form.is_valid():
        return render(
            request,
            'adminpanel/finance_dashboard.html',
            {
                'filter_form': form,
                'summaries': [],
                'unclassified_expenses': [],
                'unknown_environment_transactions': [],
                'latest_transactions': [],
                'invalid_filters': True,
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
    context = {
        'filter_form': form,
        'invalid_filters': False,
        **dashboard_data,
    }
    return render(request, 'adminpanel/finance_dashboard.html', context)
