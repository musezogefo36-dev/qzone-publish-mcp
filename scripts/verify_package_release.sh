#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EVIDENCE="$ROOT/work/product_closure/evidence"
mkdir -p "$ROOT/.cache" "$EVIDENCE"
WORK="$(mktemp -d "$ROOT/.cache/qzone-release.XXXXXX")"

cleanup() {
  /usr/bin/python3 -c 'import shutil,sys; shutil.rmtree(sys.argv[1], ignore_errors=True)' "$WORK"
}
trap cleanup EXIT INT TERM

mkdir -p "$WORK/tmp" "$WORK/pip-cache" "$WORK/xdg-cache" "$WORK/pycache" \
  "$WORK/cwd" "$WORK/src_copy" "$WORK/dist_out" "$WORK/content-installed" \
  "$WORK/content-harness"
export TMPDIR="$WORK/tmp" TEMP="$WORK/tmp" TMP="$WORK/tmp"
export PIP_CACHE_DIR="$WORK/pip-cache" XDG_CACHE_HOME="$WORK/xdg-cache"
export PIP_DISABLE_PIP_VERSION_CHECK=1
export PYTHONDONTWRITEBYTECODE=1 PYTHONPYCACHEPREFIX="$WORK/pycache"

run_checked() {
  local label="$1"
  shift
  local log="$EVIDENCE/$label.log"
  set +e
  "$@" >"$log" 2>&1
  local rc=$?
  set -e
  cat "$log"
  printf '[%s rc=%s]\n' "$label" "$rc"
  if ((rc != 0)); then
    exit "$rc"
  fi
}

run_json() {
  local label="$1"
  shift
  local output="$EVIDENCE/$label.json"
  local stderr="$EVIDENCE/$label.stderr"
  set +e
  "$@" >"$output" 2>"$stderr"
  local rc=$?
  set -e
  if [[ -s "$output" ]]; then cat "$output"; fi
  if [[ -s "$stderr" ]]; then cat "$stderr" >&2; fi
  printf '[%s rc=%s]\n' "$label" "$rc"
  if ((rc != 0)); then
    exit "$rc"
  fi
}

cp "$ROOT/pyproject.toml" "$ROOT/README.md" "$ROOT/MANIFEST.in" "$ROOT/LICENSE" "$WORK/src_copy/"
cp -R "$ROOT/src" "$ROOT/tests" "$ROOT/examples" "$ROOT/scripts" "$WORK/src_copy/"
/usr/bin/python3 - "$WORK/src_copy" <<'PY'
import pathlib, shutil, sys
copy = pathlib.Path(sys.argv[1])
for path in list(copy.rglob('__pycache__')) + list(copy.rglob('*.egg-info')):
    shutil.rmtree(path)
PY

run_checked build_wheel \
  /usr/bin/python3 -m pip wheel "$WORK/src_copy" --no-deps --no-build-isolation \
  --no-index -w "$WORK/dist_out"

build_sdist() {
  (
    cd "$WORK/src_copy"
    DIST_OUT="$WORK/dist_out" /usr/bin/python3 - <<'PY'
import os
from setuptools.build_meta import build_sdist
print(build_sdist(os.environ['DIST_OUT']))
PY
  )
}
run_checked build_sdist build_sdist

WHEEL="$(find "$WORK/dist_out" -maxdepth 1 -name 'qzone_publish_mcp-*.whl' -print -quit)"
SDIST="$(find "$WORK/dist_out" -maxdepth 1 -name 'qzone_publish_mcp-*.tar.gz' -print -quit)"
[[ -f "$WHEEL" && -f "$SDIST" ]]

run_json member_hashes \
  /usr/bin/python3 - "$ROOT" "$WHEEL" "$SDIST" <<'PY'
import hashlib, json, pathlib, sys, tarfile, zipfile
root = pathlib.Path(sys.argv[1])
wheel, sdist = map(pathlib.Path, sys.argv[2:])
rows = []
for source_path in sorted((root / 'src' / 'qzone_mcp').glob('*.py')):
    name = source_path.name
    source = source_path.read_bytes()
    with zipfile.ZipFile(wheel) as archive:
        wheel_bytes = archive.read('qzone_mcp/' + name)
        wheel_names = set(archive.namelist())
    with tarfile.open(sdist, 'r:gz') as archive:
        member = next(
            item for item in archive.getmembers()
            if item.name.endswith('/src/qzone_mcp/' + name)
        )
        sdist_bytes = archive.extractfile(member).read()
        sdist_names = {item.name for item in archive.getmembers()}
    hashes = {
        'src': hashlib.sha256(source).hexdigest(),
        'wheel': hashlib.sha256(wheel_bytes).hexdigest(),
        'sdist': hashlib.sha256(sdist_bytes).hexdigest(),
    }
    assert len(set(hashes.values())) == 1, (name, hashes)
    rows.append({'member': name, **hashes, 'match': True})
assert 'qzone_mcp/content_document.py' in wheel_names
assert any(name.endswith('/src/qzone_mcp/content_document.py') for name in sdist_names)
assert any(name.endswith('/tests/stdio_harness.py') for name in sdist_names)
print(json.dumps(rows, ensure_ascii=False, indent=2))
PY

mkdir -p "$ROOT/dist"
cp "$WHEEL" "$SDIST" "$ROOT/dist/"
WHEEL="$ROOT/dist/$(basename "$WHEEL")"
SDIST="$ROOT/dist/$(basename "$SDIST")"

set +e
sha256sum "$WHEEL" "$SDIST" >"$EVIDENCE/artifact_sha256.txt"
hash_rc=$?
set -e
cat "$EVIDENCE/artifact_sha256.txt"
printf '[artifact_sha256 rc=%s]\n' "$hash_rc"
if ((hash_rc != 0)); then exit "$hash_rc"; fi

run_checked create_fresh_venv /usr/bin/python3 -m venv "$WORK/venv"
run_checked standard_wheel_install \
  "$WORK/venv/bin/python" -m pip install "$WHEEL"

run_json installed_packages \
  "$WORK/venv/bin/python" -m pip list --format=json

run_json installed_module_hash \
  "$WORK/venv/bin/python" - "$ROOT" <<'PY'
import hashlib, json, pathlib, sys
import qzone_mcp
import qzone_mcp.content_adapter as adapter
import qzone_mcp.content_document as document
import qzone_mcp.content_model as model
root = pathlib.Path(sys.argv[1])
rows = []
for name, module in (
    ('content_model.py', model),
    ('content_adapter.py', adapter),
    ('content_document.py', document),
):
    installed = pathlib.Path(module.__file__).read_bytes()
    source = (root / 'src' / 'qzone_mcp' / name).read_bytes()
    row = {
        'member': name,
        'installed_path': module.__file__,
        'installed_sha256': hashlib.sha256(installed).hexdigest(),
        'src_sha256': hashlib.sha256(source).hexdigest(),
    }
    assert row['installed_sha256'] == row['src_sha256'], row
    rows.append(row)
print(json.dumps({'package_path': qzone_mcp.__file__, 'members': rows}, indent=2))
PY

run_json capabilities "$WORK/venv/bin/qzone-mcp" capabilities

run_json validate_capabilities \
  "$WORK/venv/bin/python" - "$EVIDENCE/capabilities.json" <<'PY'
import json, sys
payload = json.load(open(sys.argv[1], encoding='utf-8'))
assert payload['ok'] is True
assert payload['capabilities']['text_publish']['status'] == 'verified'
assert payload['capabilities']['image_publish']['status'] == 'verified'
video = payload['capabilities']['video_publish']
assert video['status'] == 'frozen'
assert video['tool'] is None
assert video['state'] == 'FROZEN'
assert video['error_code'] == 'VIDEO_PUBLISH_FROZEN'
assert payload['security']['video_write_exposed_as_mcp_tool'] is False
rendered = str(payload)
assert 'FROZEN_AUTH_BLOCKED' not in rendered
assert '请先登录' not in rendered
print(json.dumps({
    'ok': payload['ok'],
    'text_publish': payload['capabilities']['text_publish']['status'],
    'image_publish': payload['capabilities']['image_publish']['status'],
    'video_publish': video['status'],
    'video_tool': video['tool'],
    'video_state': video['state'],
    'video_error_code': video['error_code'],
    'network_mode': 'offline',
}))
PY

run_json mcp_installed \
  "$WORK/venv/bin/python" "$ROOT/scripts/verify_mcp_stdio.py" \
  --mode installed --command "$WORK/venv/bin/qzone-mcp" --arg serve \
  --cwd "$WORK/cwd" --content-root "$WORK/content-installed"

CALLS_FILE="$WORK/runtime-calls.jsonl"
run_json mcp_harness \
  "$WORK/venv/bin/python" "$ROOT/scripts/verify_mcp_stdio.py" \
  --mode harness --command "$WORK/venv/bin/python" \
  --arg "$ROOT/tests/stdio_harness.py" \
  --arg=--content-root --arg "$WORK/content-harness" \
  --arg=--calls-file --arg "$CALLS_FILE" \
  --cwd "$WORK/cwd" --content-root "$WORK/content-harness" \
  --calls-file "$CALLS_FILE"

/usr/bin/python3 - "$EVIDENCE" "$WHEEL" "$SDIST" <<'PY'
import json, pathlib, sys
evidence = pathlib.Path(sys.argv[1])
summary = {
    'ok': True,
    'artifacts': sys.argv[2:],
    'artifact_hashes': (evidence / 'artifact_sha256.txt').read_text().splitlines(),
    'member_hashes': json.loads((evidence / 'member_hashes.json').read_text()),
    'fresh_venv_standard_install': True,
    'install_network_mode': 'offline_workspace_dependencies',
    'dependency_source': str(pathlib.Path(sys.argv[1]).parents[2] / '.venv'),
    'capabilities': json.loads((evidence / 'capabilities.json').read_text()),
    'mcp_installed': json.loads((evidence / 'mcp_installed.json').read_text()),
    'mcp_harness': json.loads((evidence / 'mcp_harness.json').read_text()),
}
(evidence / 'summary.json').write_text(
    json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8'
)
print('[summary ok=true]')
PY

echo DONE
