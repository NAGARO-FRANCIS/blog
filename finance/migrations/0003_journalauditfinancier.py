import uuid

from django.db import migrations, models
import django.db.models.deletion


def install_append_only_triggers(apps, schema_editor):
    table_name = apps.get_model(
        'finance',
        'JournalAuditFinancier',
    )._meta.db_table
    table = schema_editor.quote_name(table_name)
    vendor = schema_editor.connection.vendor

    if vendor == 'sqlite':
        schema_editor.execute(
            f'''
            CREATE TRIGGER finance_journal_audit_no_update
            BEFORE UPDATE ON {table}
            BEGIN
                SELECT RAISE(ABORT, 'financial audit journal is append-only');
            END
            '''
        )
        schema_editor.execute(
            f'''
            CREATE TRIGGER finance_journal_audit_no_delete
            BEFORE DELETE ON {table}
            BEGIN
                SELECT RAISE(ABORT, 'financial audit journal is append-only');
            END
            '''
        )
        return

    if vendor == 'postgresql':
        schema_editor.execute(
            '''
            CREATE OR REPLACE FUNCTION finance_journal_audit_append_only_fn()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'financial audit journal is append-only';
            END;
            $$
            '''
        )
        schema_editor.execute(
            f'''
            CREATE TRIGGER finance_journal_audit_no_update
            BEFORE UPDATE ON {table}
            FOR EACH ROW
            EXECUTE FUNCTION finance_journal_audit_append_only_fn()
            '''
        )
        schema_editor.execute(
            f'''
            CREATE TRIGGER finance_journal_audit_no_delete
            BEFORE DELETE ON {table}
            FOR EACH ROW
            EXECUTE FUNCTION finance_journal_audit_append_only_fn()
            '''
        )
        return

    raise RuntimeError(
        f'Append-only audit triggers are not implemented for {vendor}.'
    )


def remove_append_only_triggers(apps, schema_editor):
    table_name = apps.get_model(
        'finance',
        'JournalAuditFinancier',
    )._meta.db_table
    table = schema_editor.quote_name(table_name)
    vendor = schema_editor.connection.vendor

    if vendor == 'sqlite':
        schema_editor.execute(
            'DROP TRIGGER IF EXISTS finance_journal_audit_no_update'
        )
        schema_editor.execute(
            'DROP TRIGGER IF EXISTS finance_journal_audit_no_delete'
        )
        return

    if vendor == 'postgresql':
        schema_editor.execute(
            f'DROP TRIGGER IF EXISTS finance_journal_audit_no_update ON {table}'
        )
        schema_editor.execute(
            f'DROP TRIGGER IF EXISTS finance_journal_audit_no_delete ON {table}'
        )
        schema_editor.execute(
            'DROP FUNCTION IF EXISTS finance_journal_audit_append_only_fn()'
        )
        return

    raise RuntimeError(
        f'Append-only audit triggers are not implemented for {vendor}.'
    )


class Migration(migrations.Migration):

    dependencies = [
        ('contenttypes', '0002_remove_content_type_name'),
        ('finance', '0002_remboursement_remboursementecriturecomptable_and_more'),
    ]

    operations = [
        migrations.CreateModel(
            name='JournalAuditFinancier',
            fields=[
                (
                    'id',
                    models.UUIDField(
                        default=uuid.uuid4,
                        editable=False,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    'correlation_id',
                    models.UUIDField(db_index=True, default=uuid.uuid4),
                ),
                (
                    'causation_id',
                    models.UUIDField(blank=True, db_index=True, null=True),
                ),
                ('object_id', models.CharField(max_length=64)),
                ('object_reference', models.CharField(blank=True, max_length=255)),
                (
                    'event_type',
                    models.CharField(
                        choices=[
                            ('created', 'Created'),
                            ('status_changed', 'Status changed'),
                            (
                                'accounting_adjustment_created',
                                'Accounting adjustment created',
                            ),
                            ('provider_result', 'Provider result'),
                            ('operation_recorded', 'Operation recorded'),
                        ],
                        max_length=40,
                    ),
                ),
                ('previous_status', models.CharField(blank=True, max_length=32)),
                ('new_status', models.CharField(blank=True, max_length=32)),
                (
                    'source',
                    models.CharField(
                        choices=[
                            ('user', 'User'),
                            ('service', 'Service'),
                            ('system', 'System'),
                            ('provider', 'Provider'),
                            ('import', 'Import'),
                        ],
                        max_length=16,
                    ),
                ),
                ('producer', models.CharField(max_length=100)),
                (
                    'actor_type',
                    models.CharField(
                        choices=[
                            ('user', 'User'),
                            ('service', 'Service'),
                            ('system', 'System'),
                            ('provider', 'Provider'),
                        ],
                        max_length=16,
                    ),
                ),
                ('actor_reference', models.CharField(blank=True, max_length=255)),
                (
                    'idempotency_key',
                    models.CharField(blank=True, max_length=255, null=True),
                ),
                ('reason', models.TextField(blank=True)),
                ('changes', models.JSONField(blank=True, default=dict)),
                ('occurred_at', models.DateTimeField(blank=True, null=True)),
                ('recorded_at', models.DateTimeField(auto_now_add=True)),
                (
                    'content_type',
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name='financial_audit_events',
                        to='contenttypes.contenttype',
                    ),
                ),
            ],
            options={
                'ordering': ['recorded_at', 'id'],
                'indexes': [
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
                ],
                'constraints': [
                    models.UniqueConstraint(
                        condition=models.Q(('idempotency_key__isnull', False)),
                        fields=(
                            'producer',
                            'idempotency_key',
                            'content_type',
                            'object_id',
                            'event_type',
                        ),
                        name='finance_audit_event_dedupe_uniq',
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                'event_type__in',
                                [
                                    'created',
                                    'status_changed',
                                    'accounting_adjustment_created',
                                    'provider_result',
                                    'operation_recorded',
                                ],
                            )
                        ),
                        name='finance_audit_event_type_valid',
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                'source__in',
                                ['user', 'service', 'system', 'provider', 'import'],
                            )
                        ),
                        name='finance_audit_source_valid',
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ('actor_type__in', ['user', 'service', 'system', 'provider'])
                        ),
                        name='finance_audit_actor_type_valid',
                    ),
                    models.CheckConstraint(
                        condition=(
                            ~models.Q(actor_type='user')
                            | models.Q(actor_reference__gt='')
                        ),
                        name='finance_audit_user_actor_required',
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(idempotency_key__isnull=True)
                            | ~models.Q(idempotency_key='')
                        ),
                        name='finance_audit_idempotency_nonempty',
                    ),
                    models.CheckConstraint(
                        condition=(
                            ~models.Q(event_type='status_changed')
                            | (
                                models.Q(previous_status__gt='')
                                & models.Q(new_status__gt='')
                            )
                        ),
                        name='finance_audit_status_values_required',
                    ),
                ],
            },
        ),
        migrations.RunPython(
            install_append_only_triggers,
            remove_append_only_triggers,
        ),
    ]
