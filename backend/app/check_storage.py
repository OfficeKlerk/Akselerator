"""Access to check context in the EXISTING report JSON; originals are regular files.

No new database, table, column, migrations or startup storage initialization.
"""
from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import UUID


def context(check):
    report = check.report or {}
    saved = deepcopy(report.get('_check_context', {}))
    saved.setdefault('freshness_days', deepcopy(report.get('freshness_days', {})))
    saved.setdefault('documents', deepcopy(report.get('documents', [])))
    document_ids = {d['id'] for d in saved['documents']}
    saved.setdefault('observations', [dict(field=field, value=deepcopy(o['value']), source=deepcopy(o['source']))
        for field, values in report.get('parcel', {}).get('observations', {}).items()
        for o in values if o['source'].get('document_id') in document_ids])
    return saved


def set_context(check, value):
    check.report = dict(check.report or {}, _check_context=deepcopy(value))


def _path(check_id, document_id):
    # IDs, not filenames from the client, identify a check-scoped original.
    check_key, document_key = str(UUID(check_id)), str(UUID(document_id))
    return Path(os.environ.get('DOCUMENTS_DIR', '.local-data/check-documents')).resolve() / check_key / document_key


def save_original(check_id, document_id, content):
    path = _path(check_id, document_id)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as output:
        output.write(content)
    return datetime.now(timezone.utc).isoformat()


def read_original(check_id, document_id):
    return _path(check_id, document_id).read_bytes()


def remove_uncommitted(check_id, document_id):
    _path(check_id, document_id).unlink(missing_ok=True)
