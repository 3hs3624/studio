"""Every organization gets its default customer, and the rows written so far belong to it (ADR-081). No other value changes."""
from contextlib import contextmanager
from importlib import import_module
from types import SimpleNamespace

from django.db import migrations

OWN = ['Ticket', 'Problem', 'ChangeRequest', 'Release', 'ChangeWorkOrder', 'ConfigurationItem', 'Asset', 'KnowledgeArticle', 'SlaContract', 'Contract', 'Feedback', 'Document', 'PurchaseRequisition', 'EntityRecord',
       'ProcessRun', 'RecordCorrection', 'RetentionHold', 'DestructionBatch', 'CIBaseline', 'Entitlement', 'ReportRun', 'Person']
SETTING = ['PolicyValue', 'PriorityRule', 'SLAPolicy', 'TimelinessPolicy', 'CabMember', 'ChangeFreeze', 'CatalogItem', 'ServiceNotice', 'IntakeChannel', 'DiscoverySource']


def guards(apps, editor, without=False):
    """The organization guards again, with the new column: a row never names a customer of another organization.
    `without` puts back those of the previous version, before the column goes."""
    gen = import_module('desk.migrations.0002_integrity_guards'); old = gen.APPEND_ONLY
    if editor.connection.vendor == 'postgresql': editor.execute('SET CONSTRAINTS ALL IMMEDIATE')  # a table with rows still to be checked refuses new triggers
    found, new = {m.__name__: m for m in apps.get_app_config('desk').get_models()}, ['Tenant', 'TenantMember']
    models_ = [found[name] for name in [*OWN, *SETTING, *([] if without else new)]]
    if without: models_ = [SimpleNamespace(__name__=m.__name__, _meta=SimpleNamespace(db_table=m._meta.db_table, fields=[f for f in m._meta.fields if f.name != 'tenant'])) for m in models_]
    try:
        gen.APPEND_ONLY = set()  # the append-only triggers stay as they are
        def install(rows, remove): gen.guards(SimpleNamespace(get_app_config=lambda name: SimpleNamespace(get_models=lambda: rows)), editor, remove)
        install(models_, False)
        if without: install([found[name] for name in new], True)
    finally: gen.APPEND_ONLY = old


@contextmanager
def writable_contracts(editor):
    """Contracts are append-only; only here their rows get the new column."""
    if editor.connection.vendor == 'postgresql':
        editor.execute('ALTER TABLE desk_contract DISABLE TRIGGER desk_contract_immutable')
        yield
        editor.execute('SET CONSTRAINTS ALL IMMEDIATE')
        editor.execute('ALTER TABLE desk_contract ENABLE TRIGGER desk_contract_immutable')
        return
    with editor.connection.cursor() as cursor:
        cursor.execute("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='desk_contract_immutable_update'")
        sql = cursor.fetchone()[0]
        cursor.execute('DROP TRIGGER desk_contract_immutable_update')
        yield
        cursor.execute(sql)


def fill(apps, editor):
    Tenant = apps.get_model('desk', 'Tenant')
    with writable_contracts(editor):
        for organization in apps.get_model('desk', 'Organization').objects.all():
            tenant = Tenant.objects.create(organization=organization, code=organization.code or 'MAIN', name=organization.name, is_default=True)
            for name in OWN: apps.get_model('desk', name).objects.filter(organization=organization, tenant__isnull=True).update(tenant=tenant)
    guards(apps, editor)


def empty(apps, editor):
    Tenant = apps.get_model('desk', 'Tenant')
    if Tenant.objects.filter(is_default=False).exists(): raise RuntimeError('기본이 아닌 고객사가 있으면 되돌릴 수 없습니다. 되돌리면 고객사 구분이 없어집니다.')
    with writable_contracts(editor):
        for name in OWN: apps.get_model('desk', name).objects.exclude(tenant__isnull=True).update(tenant=None)
    Tenant.objects.all().delete()
    guards(apps, editor, without=True)


class Migration(migrations.Migration):
    upgrade_ack = 'data: one UPDATE per table fills the new nullable column; rows the previous version writes meanwhile keep it empty, which counts as the default customer. RunPython reinstalls the organization guards'

    dependencies = [('desk', '0090_tenants')]

    operations = [migrations.RunPython(fill, empty)]
