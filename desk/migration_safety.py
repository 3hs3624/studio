"""Rolling-upgrade safety check for schema migrations (ADR-048).

During a rolling upgrade the old release keeps serving requests after `migrate` has run for the new
release. A migration is safe for that window only when the old code still works against the new schema
("expand" step). Anything that removes, renames or narrows what the old code uses ("contract" step) must
ship one release later, after every old instance is gone.

check() walks the desk migrations newer than BASELINE and reports each operation that is not safe for the
window, or that locks a busy table on PostgreSQL. A migration acknowledges its findings with a class
attribute that says why it is safe or how it is staged:

    class Migration(migrations.Migration):
        upgrade_ack = 'contract: column unused since release 1.4 (expand in 0061)'

Acknowledged findings are still listed, so the release note can carry them.
"""
from dataclasses import dataclass

from django.db import connection, migrations
from django.db.migrations.loader import MigrationLoader

APP = 'desk'
# Migrations up to this number predate the policy and were applied with stop-the-world upgrades.
BASELINE = 57
ACK_MIN = 10

BREAKING = 'BREAKING'   # old code fails against the new schema
LOCKING = 'LOCKING'     # blocks writes on an existing table while it runs (PostgreSQL)
UNKNOWN = 'UNKNOWN'     # custom SQL or Python: a person must judge it


@dataclass
class Finding:
    migration: str
    index: int
    level: str
    operation: str
    reason: str
    ack: str = ''

    def line(self):
        mark = 'ACK ' if self.ack else ''
        tail = f'  [ack: {self.ack}]' if self.ack else ''
        return f'{mark}{self.level:<8} {self.migration} #{self.index} {self.operation}: {self.reason}{tail}'


def _db_shape(field):
    """The parts of a field that the database sees; choices, help text and labels do not count."""
    params = field.db_parameters(connection)
    return {
        'type': params.get('type'), 'null': field.null, 'unique': getattr(field, '_unique', False),
        'db_index': field.db_index, 'pk': field.primary_key, 'column': field.column,
        'db_default': repr(getattr(field, 'db_default', None)),
        'fk_target': field.remote_field.model._meta.label_lower if field.is_relation and field.remote_field else None,
    }


def _model_field(state, app, model_name, name):
    model = state.apps.get_model(app, model_name)
    return model._meta.get_field(name)


def _required_without_db_default(field):
    if field.many_to_many or field.null:
        return False
    from django.db.models.fields import NOT_PROVIDED
    return getattr(field, 'db_default', NOT_PROVIDED) is NOT_PROVIDED


def classify(operation, state, app=APP, new_models=()):
    """Return a list of (level, reason) for one operation applied to `state` (the schema before it).

    `new_models` are the models created earlier in the same migration: nobody uses them yet, so indexes,
    constraints and fields added to them neither lock a busy table nor break old code.
    """
    op = operation
    name = type(op).__name__
    target = (getattr(op, 'model_name', None) or getattr(op, 'name', '') or '').lower()
    if target in new_models and not isinstance(op, (migrations.RunSQL, migrations.RunPython)):
        return []
    if isinstance(op, (migrations.CreateModel, migrations.AlterModelOptions, migrations.AlterModelManagers)):
        return []
    if name in ('AddIndexConcurrently', 'RemoveIndexConcurrently'):
        return []
    if isinstance(op, migrations.AddField):
        if _required_without_db_default(op.field):
            return [(BREAKING, f'{op.model_name}.{op.name} is NOT NULL without db_default; old code inserts rows without it')]
        if op.field.unique or op.field.db_index or op.field.is_relation:
            return [(LOCKING, f'{op.model_name}.{op.name} builds an index or foreign key on an existing table')]
        return []
    if isinstance(op, migrations.RemoveField):
        return [(BREAKING, f'{op.model_name}.{op.name} is removed while old code still reads or writes it')]
    if isinstance(op, migrations.RenameField):
        return [(BREAKING, f'{op.model_name}.{op.old_name} is renamed; old code uses the old name')]
    if isinstance(op, (migrations.DeleteModel, migrations.RenameModel, migrations.AlterModelTable)):
        return [(BREAKING, f'{name} changes a table that old code still uses')]
    if isinstance(op, migrations.AlterField):
        try:
            before = _db_shape(_model_field(state, app, op.model_name, op.name))
        except LookupError:
            return [(UNKNOWN, f'{op.model_name}.{op.name} not found in the previous state')]
        after_state = state.clone()
        op.state_forwards(app, after_state)
        after = _db_shape(_model_field(after_state, app, op.model_name, op.name))
        if after == before:
            return []
        changed = sorted(k for k in before if before[k] != after.get(k))
        if changed == ['null'] and after['null']:
            return []  # NOT NULL -> NULL only relaxes
        if changed == ['db_index'] and not after['db_index']:
            return []  # dropping an index does not break old code
        return [(BREAKING, f'{op.model_name}.{op.name} changes {", ".join(changed)}')]
    if isinstance(op, (migrations.AddIndex, migrations.AddConstraint, migrations.AlterUniqueTogether,
                       migrations.AlterIndexTogether)):
        return [(LOCKING, f'{name} on {op.model_name if hasattr(op, "model_name") else op.name} '
                          'blocks writes while it builds; use AddIndexConcurrently on PostgreSQL or plan a window')]
    if isinstance(op, (migrations.RemoveIndex, migrations.RemoveConstraint)):
        return []
    if isinstance(op, (migrations.RunSQL, migrations.RunPython)):
        return [(UNKNOWN, f'{name} runs custom code; check that old code keeps working')]
    if isinstance(op, migrations.SeparateDatabaseAndState):
        return [(UNKNOWN, 'SeparateDatabaseAndState needs a manual review')]
    return [(UNKNOWN, f'{name} is not classified')]


def _number(name):
    head = name.split('_', 1)[0]
    return int(head) if head.isdigit() else 0


def check(baseline=BASELINE, loader=None):
    """Return the findings of every desk migration after `baseline`, in order."""
    loader = loader or MigrationLoader(None, ignore_no_migrations=True)
    keys = sorted((k for k in loader.disk_migrations if k[0] == APP and _number(k[1]) > baseline), key=lambda k: k[1])
    out = []
    for key in keys:
        migration = loader.disk_migrations[key]
        ack = (getattr(migration, 'upgrade_ack', '') or '').strip()
        parents = [p for p in loader.graph.node_map[key].parents]
        state = loader.project_state([(p.key[0], p.key[1]) for p in parents], at_end=True) if parents else loader.project_state()
        new_models = set()
        for index, op in enumerate(migration.operations, 1):
            if isinstance(op, migrations.CreateModel):
                new_models.add(op.name.lower())
            for level, reason in classify(op, state, new_models=new_models):
                out.append(Finding(key[1], index, level, type(op).__name__, reason, ack if len(ack) >= ACK_MIN else ''))
            op.state_forwards(APP, state)
    return out
