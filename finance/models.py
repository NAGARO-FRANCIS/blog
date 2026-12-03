import uuid

from django.conf import settings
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
