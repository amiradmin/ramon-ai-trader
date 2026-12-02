#!/usr/bin/env bash
set -euo pipefail
PROJECT_DIR="${RAMON_PROJECT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}"
cd "$PROJECT_DIR"
OUT_DIR="${RAMON_EXPORT_DIR:-$PROJECT_DIR/exports}"
umask 077
mkdir -p "$OUT_DIR"
# Serialize exports so concurrent runs cannot allocate the same version.
exec 9>"$OUT_DIR/.ramon-export.lock"
flock -x 9
VERSION=$(python3 - "$OUT_DIR" <<'PY'
import pathlib, re, sys
versions = []
for p in pathlib.Path(sys.argv[1]).glob('ramon-market-data-v*.json.gz'):
    m = re.fullmatch(r'ramon-market-data-v(\d+)(?:-\d{8}T\d{6}Z)?\.json\.gz', p.name)
    if m:
        versions.append(int(m.group(1)))
print(max(versions, default=0) + 1)
PY
)
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT="$OUT_DIR/ramon-market-data-v$VERSION-$STAMP.json.gz"
REVISION=$(git rev-parse HEAD 2>/dev/null || printf unknown)
TMP=$(mktemp "$OUT_DIR/.ramon-export.XXXXXX")
trap 'rm -f "$TMP" "$TMP.gz"' EXIT
# Start infrastructure only, never the trading workers or Django web server.
docker compose up -d --wait timescaledb redis >&2
export_script=$(cat <<'PY'
import json, sys
from datetime import datetime, timezone
from django.apps import apps
from django.db import connection, transaction
from django.core.serializers.json import DjangoJSONEncoder
result = {'exported_at': datetime.now(timezone.utc).isoformat(), 'purpose': 'Manual gold trading research', 'datasets': {}, 'errors': {}}
with transaction.atomic():
    with connection.cursor() as cursor:
        cursor.execute('SET TRANSACTION READ ONLY')
    for model in apps.get_models():
        fields = {f.name: f for f in model._meta.concrete_fields}
        lower = {n.lower(): n for n in fields}
        if not {'open', 'high', 'low', 'close'}.issubset(lower):
            continue
        selected = [n for n, f in fields.items() if not f.is_relation]
        key = model._meta.label
        try:
            with transaction.atomic():
                rows = list(model.objects.values(*selected))
            result['datasets'][key] = {'count': len(rows), 'fields': selected, 'rows': rows}
            print(f'Exported {key}: {len(rows)} rows', file=sys.stderr)
        except Exception as exc:
            result['errors'][key] = str(exc)
            print(f'Skipped {key}: {exc}', file=sys.stderr)
if not any(d['count'] for d in result['datasets'].values()):
    raise SystemExit('No OHLC rows found; export aborted.')
print('RAMON_EXPORT_BEGIN')
print(json.dumps(result, cls=DjangoJSONEncoder))
PY
)
docker compose run --rm --no-deps -T --entrypoint python \
    -e 'PGOPTIONS=-c default_transaction_read_only=on' \
    -e RAMON_EA_COMMAND_CREATION_ENABLED=0 \
    -e RAMON_EA_COMMAND_EXECUTION_ENABLED=0 \
    -e RAMON_SCALP_EXECUTION_ENABLED=0 \
    -e RAMON_REAL_EXECUTION_ENABLED=0 \
    django manage.py shell -c "$export_script" > "$TMP"
python3 - "$TMP" "$VERSION" "$REVISION" <<'PY'
import json, sys, pathlib
p = pathlib.Path(sys.argv[1])
s = p.read_text()
marker = 'RAMON_EXPORT_BEGIN\n'
if marker not in s:
    raise SystemExit('Export marker missing; no output saved.')
data = json.loads(s.split(marker, 1)[1])
if not any(d['count'] for d in data['datasets'].values()):
    raise SystemExit('Empty export.')
data['export_version'] = int(sys.argv[2])
data['schema_version'] = 1
data['git_revision'] = sys.argv[3]
p.write_text(json.dumps(data, ensure_ascii=False))
if data['errors']:
    print('WARNING: some datasets were skipped:', ', '.join(data['errors']), file=sys.stderr)
PY
gzip -f "$TMP"
ln "$TMP.gz" "$OUT"
rm -f "$TMP.gz"
printf '\nExport saved: %s\n' "$OUT"
ls -lh "$OUT"
