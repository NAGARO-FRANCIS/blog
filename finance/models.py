import uuid

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


class EnvironmentChoices(models.TextChoices):
    TEST = 'test', 'Test'
    LIVE = 'live', 'Real'


class PlanAbonnement(models.Model):
    class Audience(models.TextChoices):
        OWNER = 'owner', 'Owner'
        AGENCY = 'agency', 'Agency'
        HOTEL = 'hotel', 'Hotel'
        RESIDENCE = 'residence', 'Residence'
        STUDENT = 'student', 'Student'
        USER = 'user', 'User'

    class BillingPeriod(models.TextChoices):
        MONTHLY = 'monthly', 'Monthly'
        QUARTERLY = 'quarterly', 'Quarterly'
        YEARLY = 'yearly', 'Yearly'
        CUSTOM = 'custom', 'Custom'

    name = models.CharField(max_length=100)
    code = models.CharField(max_length=50, unique=True)
    audience = models.CharField(max_length=20, choices=Audience.choices)
    price = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='XOF')
    billing_period = models.CharField(max_length=20, choices=BillingPeriod.choices)
    duration_days = models.PositiveIntegerField(default=30)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['audience', 'price', 'name']
        indexes = [
            models.Index(fields=['audience', 'is_active'], name='finance_plan_aud_act_idx'),
            models.Index(fields=['code', 'is_active'], name='finance_plan_code_act_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(price__gte=0),
                name='finance_plan_price_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(duration_days__gt=0),
                name='finance_plan_duration_positive',
            ),
        ]

    def __str__(self):
        return f'{self.name} ({self.code})'


class TransactionFinanciere(models.Model):
    class Source(models.TextChoices):
        RESERVATION = 'reservation', 'Reservation'
        SUBSCRIPTION = 'subscription', 'Subscription'
        SPONSORED_LISTING = 'sponsored_listing', 'Sponsored listing'
        PREMIUM = 'premium', 'Premium'
        ADVERTISING = 'advertising', 'Advertising'
        PARTNERSHIP = 'partnership', 'Partnership'
        REFUND = 'refund', 'Refund'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        CONFIRMED = 'confirmed', 'Confirmed'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'
        REFUNDED = 'refunded', 'Refunded'

    class PaymentMethod(models.TextChoices):
        MOBILE_MONEY = 'mobile_money', 'Mobile money'
        SASPAY = 'saspay', 'SasPay'
        CINETPAY = 'cinetpay', 'CinetPay'
        STRIPE = 'stripe', 'Stripe'
        BANK_TRANSFER = 'bank_transfer', 'Bank transfer'
        CASH = 'cash', 'Cash'
        OTHER = 'other', 'Other'

    reference = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    idempotency_key = models.CharField(max_length=255, unique=True, null=True, blank=True)
    provider_reference = models.CharField(max_length=255, unique=True, null=True, blank=True)
    source = models.CharField(max_length=30, choices=Source.choices)
    gross_amount = models.DecimalField(max_digits=14, decimal_places=2)
    ivoire_connect_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    partner_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    currency = models.CharField(max_length=3, default='XOF')
    payment_method = models.CharField(max_length=30, choices=PaymentMethod.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    environment = models.CharField(
        max_length=10,
        choices=EnvironmentChoices.choices,
        default=EnvironmentChoices.TEST,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='financial_transactions',
        null=True,
        blank=True,
    )
    payment = models.OneToOneField(
        'logement.Paiement',
        on_delete=models.SET_NULL,
        related_name='financial_transaction',
        null=True,
        blank=True,
    )
    reservation = models.ForeignKey(
        'logement.Reservation',
        on_delete=models.SET_NULL,
        related_name='financial_transactions',
        null=True,
        blank=True,
    )
    provider_created_at = models.DateTimeField(null=True, blank=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        permissions = [
            (
                'access_ivoire_finance',
                'Can access the Ivoire Finance control center',
            ),
            (
                'manage_ivoire_finance_access',
                'Can manage Ivoire Finance access grants',
            ),
        ]
        indexes = [
            models.Index(fields=['status', 'environment', 'created_at'], name='finance_tx_status_env_dt_idx'),
            models.Index(fields=['source', 'status', 'created_at'], name='finance_tx_src_status_dt_idx'),
            models.Index(fields=['user', 'created_at'], name='finance_tx_user_dt_idx'),
            models.Index(fields=['payment', 'status'], name='finance_tx_payment_status_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(gross_amount__gte=0)
                    & Q(ivoire_connect_amount__gte=0)
                    & Q(partner_amount__gte=0)
                ),
                name='finance_transaction_amounts_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(gross_amount=F('ivoire_connect_amount') + F('partner_amount')),
                name='finance_transaction_amount_partition',
            ),
        ]

    def __str__(self):
        return f'{self.reference} - {self.gross_amount} {self.currency}'


class AbonnementPayant(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACTIVE = 'active', 'Active'
        EXPIRED = 'expired', 'Expired'
        CANCELLED = 'cancelled', 'Cancelled'

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='paid_subscriptions',
    )
    plan = models.ForeignKey(
        PlanAbonnement,
        on_delete=models.PROTECT,
        related_name='paid_subscriptions',
    )
    transaction = models.OneToOneField(
        TransactionFinanciere,
        on_delete=models.SET_NULL,
        related_name='paid_subscription',
        null=True,
        blank=True,
    )
    reference = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    charged_amount = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, default='XOF')
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    cancelled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-starts_at']
        indexes = [
            models.Index(fields=['status', 'ends_at'], name='finance_paid_status_end_idx'),
            models.Index(fields=['user', 'status', 'ends_at'], name='finance_paid_user_status_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(charged_amount__gte=0),
                name='finance_paidsub_amount_nonnegative',
            ),
            models.CheckConstraint(
                condition=Q(ends_at__gt=models.F('starts_at')),
                name='finance_paidsub_period_valid',
            ),
            models.UniqueConstraint(
                fields=['user', 'plan'],
                condition=Q(status='active'),
                name='finance_paidsub_one_active_per_plan',
            ),
        ]

    @property
    def is_current(self):
        now = timezone.now()
        return self.status == self.Status.ACTIVE and self.starts_at <= now < self.ends_at

    def __str__(self):
        return f'{self.reference} - {self.user} - {self.plan.code}'


class Commission(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACQUIRED = 'acquired', 'Acquired'
        COLLECTED = 'collected', 'Collected'
        CANCELLED = 'cancelled', 'Cancelled'
        REFUNDED = 'refunded', 'Refunded'

    reservation = models.OneToOneField(
        'logement.Reservation',
        on_delete=models.PROTECT,
        related_name='finance_commission',
    )
    payment = models.OneToOneField(
        'logement.Paiement',
        on_delete=models.PROTECT,
        related_name='finance_commission',
        null=True,
        blank=True,
    )
    gross_amount = models.DecimalField(max_digits=14, decimal_places=2)
    rate = models.DecimalField(
        max_digits=7,
        decimal_places=4,
        help_text='Commission rate stored as a percentage.',
    )
    commission_amount = models.DecimalField(max_digits=14, decimal_places=2)
    partner_amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='XOF')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    environment = models.CharField(
        max_length=10,
        choices=EnvironmentChoices.choices,
        default=EnvironmentChoices.TEST,
    )
    reference = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    calculated_at = models.DateTimeField(auto_now_add=True)
    acquired_at = models.DateTimeField(null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'environment', 'created_at'], name='finance_comm_status_env_dt_idx'),
            models.Index(fields=['reservation', 'status'], name='finance_comm_res_status_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(gross_amount__gte=0)
                    & Q(rate__gte=0)
                    & Q(rate__lte=100)
                    & Q(commission_amount__gte=0)
                    & Q(partner_amount__gte=0)
                ),
                name='finance_commission_amounts_valid',
            ),
            models.CheckConstraint(
                condition=Q(gross_amount=F('commission_amount') + F('partner_amount')),
                name='finance_commission_partition',
            ),
        ]

    def __str__(self):
        return f'{self.reference} - {self.commission_amount} {self.currency}'


class Revenu(models.Model):
    class Source(models.TextChoices):
        RESERVATION = 'reservation', 'Reservation'
        SUBSCRIPTION = 'subscription', 'Subscription'
        SPONSORED_LISTING = 'sponsored_listing', 'Sponsored listing'
        PREMIUM = 'premium', 'Premium'
        ADVERTISING = 'advertising', 'Advertising'
        PARTNERSHIP = 'partnership', 'Partnership'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACQUIRED = 'acquired', 'Acquired'
        COLLECTED = 'collected', 'Collected'
        CANCELLED = 'cancelled', 'Cancelled'
        REFUNDED = 'refunded', 'Refunded'

    reference = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    transaction = models.OneToOneField(
        TransactionFinanciere,
        on_delete=models.PROTECT,
        related_name='revenue',
    )
    commission = models.OneToOneField(
        Commission,
        on_delete=models.PROTECT,
        related_name='revenue',
        null=True,
        blank=True,
    )
    paid_subscription = models.OneToOneField(
        AbonnementPayant,
        on_delete=models.PROTECT,
        related_name='revenue',
        null=True,
        blank=True,
    )
    source = models.CharField(max_length=30, choices=Source.choices)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='XOF')
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    environment = models.CharField(
        max_length=10,
        choices=EnvironmentChoices.choices,
        default=EnvironmentChoices.TEST,
    )
    acquired_at = models.DateTimeField(null=True, blank=True)
    collected_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'environment', 'acquired_at'], name='finance_rev_status_env_acq_idx'),
            models.Index(fields=['source', 'status', 'acquired_at'], name='finance_rev_src_status_acq_idx'),
            models.Index(fields=['status', 'collected_at'], name='finance_rev_status_col_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gte=0),
                name='finance_revenue_amount_nonnegative',
            ),
        ]

    def __str__(self):
        return f'{self.reference} - {self.amount} {self.currency}'


class JournalAuditFinancier(models.Model):
    """Append-only financial event record.

    Keep ``changes`` limited to approved, non-sensitive business fields. Database
    triggers installed by the migration reject ordinary UPDATE and DELETE
    statements; SQLite file access and privileged PostgreSQL roles remain outside
    that guarantee.
    """

    class EventType(models.TextChoices):
        CREATED = 'created', 'Created'
        STATUS_CHANGED = 'status_changed', 'Status changed'
        ACCOUNTING_ADJUSTMENT_CREATED = (
            'accounting_adjustment_created',
            'Accounting adjustment created',
        )
        PROVIDER_RESULT = 'provider_result', 'Provider result'
        OPERATION_RECORDED = 'operation_recorded', 'Operation recorded'

    class Source(models.TextChoices):
        USER = 'user', 'User'
        SERVICE = 'service', 'Service'
        SYSTEM = 'system', 'System'
        PROVIDER = 'provider', 'Provider'
        IMPORT = 'import', 'Import'

    class ActorType(models.TextChoices):
        USER = 'user', 'User'
        SERVICE = 'service', 'Service'
        SYSTEM = 'system', 'System'
        PROVIDER = 'provider', 'Provider'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    correlation_id = models.UUIDField(default=uuid.uuid4, db_index=True)
    causation_id = models.UUIDField(null=True, blank=True, db_index=True)
    content_type = models.ForeignKey(
        ContentType,
        on_delete=models.PROTECT,
        related_name='financial_audit_events',
    )
    object_id = models.CharField(max_length=64)
    content_object = GenericForeignKey('content_type', 'object_id')
    object_reference = models.CharField(max_length=255, blank=True)
    event_type = models.CharField(max_length=40, choices=EventType.choices)
    previous_status = models.CharField(max_length=32, blank=True)
    new_status = models.CharField(max_length=32, blank=True)
    source = models.CharField(max_length=16, choices=Source.choices)
    producer = models.CharField(max_length=100)
    actor_type = models.CharField(max_length=16, choices=ActorType.choices)
    actor_reference = models.CharField(max_length=255, blank=True)
    idempotency_key = models.CharField(max_length=255, null=True, blank=True)
    reason = models.TextField(blank=True)
    changes = models.JSONField(default=dict, blank=True)
    occurred_at = models.DateTimeField(null=True, blank=True)
    recorded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['recorded_at', 'id']
        indexes = [
            models.Index(
                fields=['correlation_id', 'recorded_at'],
                name='finance_audit_corr_dt_idx',
            ),
            models.Index(
                fields=['content_type', 'object_id', 'recorded_at'],
                name='finance_audit_object_dt_idx',
            ),
            models.Index(
                fields=['causation_id'],
                name='finance_audit_causation_idx',
            ),
            models.Index(
                fields=['event_type', 'recorded_at'],
                name='finance_audit_event_dt_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=[
                    'producer',
                    'idempotency_key',
                    'content_type',
                    'object_id',
                    'event_type',
                ],
                condition=Q(idempotency_key__isnull=False),
                name='finance_audit_event_dedupe_uniq',
            ),
            models.CheckConstraint(
                condition=Q(event_type__in=[
                    'created',
                    'status_changed',
                    'accounting_adjustment_created',
                    'provider_result',
                    'operation_recorded',
                ]),
                name='finance_audit_event_type_valid',
            ),
            models.CheckConstraint(
                condition=Q(source__in=[
                    'user',
                    'service',
                    'system',
                    'provider',
                    'import',
                ]),
                name='finance_audit_source_valid',
            ),
            models.CheckConstraint(
                condition=Q(actor_type__in=[
                    'user',
                    'service',
                    'system',
                    'provider',
                ]),
                name='finance_audit_actor_type_valid',
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(actor_type='user')
                    | Q(actor_reference__gt='')
                ),
                name='finance_audit_user_actor_required',
            ),
            models.CheckConstraint(
                condition=(
                    Q(idempotency_key__isnull=True)
                    | ~Q(idempotency_key='')
                ),
                name='finance_audit_idempotency_nonempty',
            ),
            models.CheckConstraint(
                condition=(
                    ~Q(event_type='status_changed')
                    | (
                        Q(previous_status__gt='')
                        & Q(new_status__gt='')
                    )
                ),
                name='finance_audit_status_values_required',
            ),
        ]

    def __str__(self):
        return f'{self.event_type}: {self.object_reference or self.object_id}'


class Remboursement(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        SUCCEEDED = 'succeeded', 'Succeeded'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'

    reference = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    idempotency_key = models.CharField(max_length=255, unique=True)
    payment = models.ForeignKey(
        'logement.Paiement',
        on_delete=models.PROTECT,
        related_name='refunds',
    )
    transaction = models.ForeignKey(
        TransactionFinanciere,
        on_delete=models.PROTECT,
        related_name='refunds',
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    environment = models.CharField(
        max_length=10,
        choices=EnvironmentChoices.choices,
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='refunds_requested',
        null=True,
        blank=True,
    )
    reason = models.TextField(blank=True)
    provider_reference = models.CharField(
        max_length=255,
        unique=True,
        null=True,
        blank=True,
    )
    submitted_at = models.DateTimeField(null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(
                fields=['payment', 'status', 'created_at'],
                name='finance_refund_pay_status_idx',
            ),
            models.Index(
                fields=['transaction', 'status'],
                name='finance_refund_tx_status_idx',
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name='finance_refund_amount_positive',
            ),
        ]

    def __str__(self):
        return f'{self.reference} - {self.amount} {self.currency} ({self.status})'


class RemboursementHistorique(models.Model):
    class EventType(models.TextChoices):
        CREATED = 'created', 'Created'
        SUBMITTED = 'submitted', 'Submitted'
        STATUS_CHANGED = 'status_changed', 'Status changed'
        PROVIDER_RESULT = 'provider_result', 'Provider result'

    class Source(models.TextChoices):
        SYSTEM = 'system', 'System'
        PROVIDER = 'provider', 'Provider'
        USER = 'user', 'User'

    refund = models.ForeignKey(
        Remboursement,
        on_delete=models.PROTECT,
        related_name='history',
    )
    previous_status = models.CharField(
        max_length=20,
        choices=Remboursement.Status.choices,
        blank=True,
    )
    status = models.CharField(
        max_length=20,
        choices=Remboursement.Status.choices,
    )
    event_type = models.CharField(max_length=20, choices=EventType.choices)
    source = models.CharField(max_length=20, choices=Source.choices)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        related_name='refund_status_changes',
        null=True,
        blank=True,
    )
    provider_reference = models.CharField(max_length=255, blank=True)
    note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'pk']
        indexes = [
            models.Index(
                fields=['refund', 'created_at'],
                name='finance_ref_hist_date_idx',
            ),
        ]

    def __str__(self):
        return f'{self.refund.reference}: {self.previous_status} -> {self.status}'


class RemboursementEcritureComptable(models.Model):
    """Append-only reversal magnitudes allocated from the original frozen split."""

    refund = models.OneToOneField(
        Remboursement,
        on_delete=models.PROTECT,
        related_name='accounting_entry',
    )
    transaction = models.ForeignKey(
        TransactionFinanciere,
        on_delete=models.PROTECT,
        related_name='refund_adjustments',
    )
    revenue = models.ForeignKey(
        Revenu,
        on_delete=models.PROTECT,
        related_name='refund_adjustments',
        null=True,
        blank=True,
    )
    commission = models.ForeignKey(
        Commission,
        on_delete=models.PROTECT,
        related_name='refund_adjustments',
        null=True,
        blank=True,
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    ivoire_connect_amount = models.DecimalField(max_digits=14, decimal_places=2)
    partner_amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'pk']
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(amount__gt=0)
                    & Q(ivoire_connect_amount__gte=0)
                    & Q(partner_amount__gte=0)
                ),
                name='finance_ref_entry_positive',
            ),
            models.CheckConstraint(
                condition=Q(
                    amount=F('ivoire_connect_amount') + F('partner_amount')
                ),
                name='finance_ref_entry_split',
            ),
        ]

    def __str__(self):
        return f'{self.refund.reference} - {self.amount} {self.currency}'


class Depense(models.Model):
    class Category(models.TextChoices):
        HOSTING = 'hosting', 'Hosting'
        DOMAIN = 'domain', 'Domain name'
        MARKETING = 'marketing', 'Advertising and marketing'
        MAINTENANCE = 'maintenance', 'IT maintenance'
        DEVELOPMENT = 'development', 'Development'
        PROVIDERS = 'providers', 'Providers'
        TRANSACTION_FEES = 'transaction_fees', 'Transaction fees'
        OTHER = 'other', 'Other'

    class Status(models.TextChoices):
        RECORDED = 'recorded', 'Recorded'
        VALIDATED = 'validated', 'Validated'
        CANCELLED = 'cancelled', 'Cancelled'

    reference = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default='XOF')
    category = models.CharField(max_length=30, choices=Category.choices)
    expense_date = models.DateField()
    description = models.TextField()
    supporting_document = models.FileField(
        upload_to='finance/expenses/%Y/%m/',
        null=True,
        blank=True,
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RECORDED)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='financial_expenses_created',
    )
    validated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='financial_expenses_validated',
        null=True,
        blank=True,
    )
    validated_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-expense_date', '-created_at']
        indexes = [
            models.Index(fields=['status', 'expense_date'], name='finance_exp_status_date_idx'),
            models.Index(fields=['category', 'expense_date'], name='finance_exp_cat_date_idx'),
            models.Index(fields=['created_by', 'expense_date'], name='finance_exp_creator_date_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gte=0),
                name='finance_expense_amount_nonnegative',
            ),
        ]
