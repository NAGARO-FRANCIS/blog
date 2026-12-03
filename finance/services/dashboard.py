from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db.models import Count, F, Q, Sum
from django.db.models.functions import TruncMonth
from django.utils import timezone

from finance.models import (
    AbonnementPayant,
    Commission,
    Depense,
    EnvironmentChoices,
    Revenu,
    Remboursement,
    RemboursementEcritureComptable,
    TransactionFinanciere,
)


ZERO = Decimal('0.00')
TRANSACTION_HISTORY_STATUSES = (
    TransactionFinanciere.Status.CONFIRMED,
    TransactionFinanciere.Status.REFUNDED,
)
ACQUIRED_REVENUE_STATUSES = (
    Revenu.Status.ACQUIRED,
    Revenu.Status.COLLECTED,
    Revenu.Status.REFUNDED,
)
COLLECTED_REVENUE_STATUSES = (
    Revenu.Status.COLLECTED,
    Revenu.Status.REFUNDED,
)
ENVIRONMENTS = (EnvironmentChoices.TEST, EnvironmentChoices.LIVE)


def available_currencies():
    currencies = set()
    for model in (
        TransactionFinanciere,
        Revenu,
        Commission,
        Remboursement,
        RemboursementEcritureComptable,
        Depense,
        AbonnementPayant,
    ):
        currencies.update(
            model.objects.exclude(currency='')
            .values_list('currency', flat=True)
            .distinct()
        )
    return tuple(sorted(currencies))


def _period_dates(period, start_date=None, end_date=None, today=None):
    today = today or timezone.localdate()
    if period == 'today':
        return today, today
    if period == 'week':
        return today - timedelta(days=today.weekday()), today
    if period == 'month':
        return today.replace(day=1), today
    if period == 'year':
        return today.replace(month=1, day=1), today
    if period == 'custom':
        if not isinstance(start_date, date) or not isinstance(end_date, date):
            raise ValueError('Custom periods require valid start and end dates.')
        if start_date > end_date:
            raise ValueError('The start date must not be after the end date.')
        return start_date, end_date
    raise ValueError('Unsupported dashboard period.')


def _datetime_window(start_date, end_date):
    current_timezone = timezone.get_current_timezone()
    start_at = timezone.make_aware(
        datetime.combine(start_date, time.min),
        current_timezone,
    )
    end_at = timezone.make_aware(
        datetime.combine(end_date + timedelta(days=1), time.min),
        current_timezone,
    )
    return start_at, end_at


def _sum_by_groups(queryset, amount_field, *group_fields):
    rows = queryset.values(*group_fields).annotate(total=Sum(amount_field))
    return {
        tuple(row[field] for field in group_fields): row['total'] or ZERO
        for row in rows
    }


def _month_starts(start_date, end_date):
    month = start_date.replace(day=1)
    last_month = end_date.replace(day=1)
    months = []
    while month <= last_month:
        months.append(month)
        if month.month == 12:
            month = month.replace(year=month.year + 1, month=1)
        else:
            month = month.replace(month=month.month + 1)
    return months


def _percent(part, total):
    if total <= ZERO:
        return 0
    return int(
        (part * Decimal('100') / total).quantize(
            Decimal('1'),
            rounding=ROUND_HALF_UP,
        )
    )


def _monthly_transaction_rows(queryset, currency, environment, months):
    rows = (
        queryset.filter(currency=currency, environment=environment)
        .annotate(month=TruncMonth('confirmed_at'))
        .values('month')
        .annotate(
            gross=Sum('gross_amount'),
            platform=Sum('ivoire_connect_amount'),
            partner=Sum('partner_amount'),
        )
        .order_by('month')
    )
    by_month = {
        (row['month'].year, row['month'].month): row
        for row in rows
    }
    values = [
        {
            'month': month,
            'gross': by_month.get((month.year, month.month), {}).get('gross') or ZERO,
            'platform': by_month.get((month.year, month.month), {}).get('platform') or ZERO,
            'partner': by_month.get((month.year, month.month), {}).get('partner') or ZERO,
        }
        for month in months
    ]
    max_gross = max((row['gross'] for row in values), default=ZERO)
    for row in values:
        row['bar_percent'] = _percent(row['gross'], max_gross)
        row['platform_percent'] = _percent(row['platform'], row['gross'])
        row['partner_percent'] = max(0, 100 - row['platform_percent'])
    return values


def build_finance_dashboard(
    *,
    period='month',
    start_date=None,
    end_date=None,
    environment='all',
    currency='',
    transaction_status='',
    today=None,
):
    """Return read-only financial aggregates, always separated by currency and environment."""
    if environment not in ('all', *ENVIRONMENTS):
        raise ValueError('Unsupported financial environment.')
    if transaction_status and transaction_status not in TransactionFinanciere.Status.values:
        raise ValueError('Unsupported transaction status.')
    if currency and currency not in available_currencies():
        raise ValueError('Unsupported currency.')

    start_date, end_date = _period_dates(
        period,
        start_date=start_date,
        end_date=end_date,
        today=today,
    )
    start_at, end_at = _datetime_window(start_date, end_date)

    transactions = TransactionFinanciere.objects.filter(
        status__in=TRANSACTION_HISTORY_STATUSES,
        confirmed_at__gte=start_at,
        confirmed_at__lt=end_at,
    ).exclude(source=TransactionFinanciere.Source.REFUND)
    commissions = Commission.objects.filter(
        payment__financial_transaction__status__in=TRANSACTION_HISTORY_STATUSES,
        payment__financial_transaction__confirmed_at__gte=start_at,
        payment__financial_transaction__confirmed_at__lt=end_at,
        environment=F('payment__financial_transaction__environment'),
        currency=F('payment__financial_transaction__currency'),
    ).exclude(
        payment__financial_transaction__source=TransactionFinanciere.Source.REFUND,
    )
    revenues = Revenu.objects.filter(
        transaction__status__in=TRANSACTION_HISTORY_STATUSES,
        environment=F('transaction__environment'),
        currency=F('transaction__currency'),
    ).exclude(transaction__source=TransactionFinanciere.Source.REFUND)
    refund_entries = RemboursementEcritureComptable.objects.filter(
        refund__status=Remboursement.Status.SUCCEEDED,
        refund__verified_at__isnull=False,
        refund__provider_reference__gt='',
        created_at__gte=start_at,
        created_at__lt=end_at,
        transaction__environment=F('refund__environment'),
        currency=F('transaction__currency'),
    )
    pending_refunds = Remboursement.objects.filter(
        status=Remboursement.Status.PENDING,
        environment=F('transaction__environment'),
        currency=F('transaction__currency'),
    )

    if environment != 'all':
        transactions = transactions.filter(environment=environment)
        revenues = revenues.filter(environment=environment)
        refund_entries = refund_entries.filter(transaction__environment=environment)
        pending_refunds = pending_refunds.filter(transaction__environment=environment)
        commissions = commissions.filter(environment=environment)
    if currency:
        transactions = transactions.filter(currency=currency)
        revenues = revenues.filter(currency=currency)
        refund_entries = refund_entries.filter(currency=currency)
        pending_refunds = pending_refunds.filter(currency=currency)
        commissions = commissions.filter(currency=currency)

    transaction_totals = {
        (row['environment'], row['currency']): row
        for row in transactions.values('environment', 'currency').annotate(
            gross=Sum('gross_amount'),
            partner=Sum('partner_amount'),
            count=Count('pk'),
        )
    }
    commission_totals = _sum_by_groups(
        commissions,
        'commission_amount',
        'environment',
        'currency',
    )
    commission_source_totals = {
        (
            row['environment'],
            row['currency'],
            row['payment__financial_transaction__source'],
        ): row['amount'] or ZERO
        for row in commissions.values(
            'environment',
            'currency',
            'payment__financial_transaction__source',
        ).annotate(amount=Sum('commission_amount'))
    }
    revenue_totals = {
        (row['environment'], row['currency']): row
        for row in revenues.values('environment', 'currency').annotate(
            acquired=Sum(
                'amount',
                filter=Q(
                    status__in=ACQUIRED_REVENUE_STATUSES,
                    acquired_at__gte=start_at,
                    acquired_at__lt=end_at,
                ),
            ),
            collected=Sum(
                'amount',
                filter=Q(
                    status__in=COLLECTED_REVENUE_STATUSES,
                    collected_at__gte=start_at,
                    collected_at__lt=end_at,
                ),
            ),
        )
    }
    refund_totals = {
        (row['transaction__environment'], row['currency']): row
        for row in refund_entries.values(
            'transaction__environment',
            'currency',
        ).annotate(
            amount=Sum('amount'),
            platform=Sum('ivoire_connect_amount'),
            partner=Sum('partner_amount'),
        )
    }
    pending_totals = _sum_by_groups(
        pending_refunds,
        'amount',
        'transaction__environment',
        'currency',
    )
    unknown_environment_transactions = TransactionFinanciere.objects.filter(
        status__in=TRANSACTION_HISTORY_STATUSES,
        confirmed_at__gte=start_at,
        confirmed_at__lt=end_at,
    ).exclude(
        source=TransactionFinanciere.Source.REFUND,
    ).exclude(
        environment__in=ENVIRONMENTS,
    )
    if currency:
        unknown_environment_transactions = unknown_environment_transactions.filter(
            currency=currency,
        )
    unknown_environment_totals = [
        {
            'environment': row['environment'] or '—',
            'currency': row['currency'],
            'gross': row['gross'] or ZERO,
            'count': row['count'],
        }
        for row in unknown_environment_transactions.values(
            'environment',
            'currency',
        ).annotate(
            gross=Sum('gross_amount'),
            count=Count('pk'),
        ).order_by('environment', 'currency')
    ]

    keys = (
        set(transaction_totals)
        | set(commission_totals)
        | set(revenue_totals)
        | set(refund_totals)
        | set(pending_totals)
    )
    keys = {key for key in keys if key[0] in ENVIRONMENTS}
    if currency:
        selected_environments = ENVIRONMENTS if environment == 'all' else (environment,)
        keys.update((item, currency) for item in selected_environments)
    if environment != 'all':
        keys = {key for key in keys if key[0] == environment}

    months = _month_starts(start_date, end_date)
    summaries = []
    for selected_environment, selected_currency in sorted(keys):
        transaction_totals_for_key = transaction_totals.get(
            (selected_environment, selected_currency),
            {},
        )
        revenue_totals_for_key = revenue_totals.get(
            (selected_environment, selected_currency),
            {},
        )
        refund_totals_for_key = refund_totals.get(
            (selected_environment, selected_currency),
            {},
        )
        summaries.append({
            'environment': selected_environment,
            'environment_label': (
                'Production'
                if selected_environment == EnvironmentChoices.LIVE
                else 'Test'
            ),
            'currency': selected_currency,
            'gross_transaction_volume': transaction_totals_for_key.get('gross') or ZERO,
            'transaction_count': transaction_totals_for_key.get('count') or 0,
            'acquired_revenue': revenue_totals_for_key.get('acquired') or ZERO,
            'collected_revenue': revenue_totals_for_key.get('collected') or ZERO,
            'platform_commissions': commission_totals.get(
                (selected_environment, selected_currency),
                ZERO,
            ),
            'commission_breakdown': [
                {
                    'source': source or '',
                    'amount': amount,
                }
                for (commission_environment, commission_currency, source), amount
                in sorted(
                    commission_source_totals.items(),
                    key=lambda item: (
                        item[0][0],
                        item[0][1],
                        item[0][2] or '',
                    ),
                )
                if (
                    commission_environment == selected_environment
                    and commission_currency == selected_currency
                )
            ],
            'partner_share': transaction_totals_for_key.get('partner') or ZERO,
            'accounted_refunds': refund_totals_for_key.get('amount') or ZERO,
            'platform_refunds': refund_totals_for_key.get('platform') or ZERO,
            'partner_refunds': refund_totals_for_key.get('partner') or ZERO,
            'pending_refunds': pending_totals.get(
                (selected_environment, selected_currency),
                ZERO,
            ),
            'monthly_transactions': _monthly_transaction_rows(
                transactions,
                selected_currency,
                selected_environment,
                months,
            ),
        })

    expenses = Depense.objects.filter(
        status=Depense.Status.VALIDATED,
        expense_date__range=(start_date, end_date),
    )
    if currency:
        expenses = expenses.filter(currency=currency)
    unclassified_expenses = [
        {'currency': row['currency'], 'amount': row['total'] or ZERO}
        for row in expenses.values('currency').annotate(total=Sum('amount')).order_by('currency')
    ]

    latest_transactions = TransactionFinanciere.objects.filter(
        created_at__gte=start_at,
        created_at__lt=end_at,
    ).exclude(source=TransactionFinanciere.Source.REFUND)
    if environment != 'all':
        latest_transactions = latest_transactions.filter(environment=environment)
    if currency:
        latest_transactions = latest_transactions.filter(currency=currency)
    if transaction_status:
        latest_transactions = latest_transactions.filter(status=transaction_status)
    latest_transactions = latest_transactions.order_by('-created_at')[:20]

    return {
        'start_date': start_date,
        'end_date': end_date,
        'summaries': summaries,
        'unclassified_expenses': unclassified_expenses,
        'unknown_environment_transactions': unknown_environment_totals,
        'latest_transactions': latest_transactions,
        'environment_filter': environment,
        'currency_filter': currency,
        'transaction_status_filter': transaction_status,
        'transaction_status_choices': TransactionFinanciere.Status.choices,
    }
