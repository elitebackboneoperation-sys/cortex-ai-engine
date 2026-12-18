#!/usr/bin/env bash
# Buat tarball paket deployment STB dari repo CortexCam.
# Jalankan di Mini PC:  bash deploy/stb/build-package.sh [folder-keluaran]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT="${1:-$ROOT/dist}"
NAME="cortexcam-stb-edge.tar.gz"
STAGE="$(mktemp -d)"

mkdir -p "$STAGE/core" "$STAGE/config"
cp "$ROOT/edge_ingest_client.py" "$STAGE/"
cp "$ROOT/core/ingest_auth.py" "$STAGE/core/"
: > "$STAGE/core/__init__.py"
cp "$ROOT/deploy/stb/endpoints.stb.json" "$STAGE/endpoints.stb.json"
cp "$ROOT/deploy/stb/install-stb.sh" "$STAGE/"
cp "$ROOT/deploy/stb/cortexcam-ingest.service" "$STAGE/"
cp "$ROOT/deploy/stb/cortexcam-go2rtc.service" "$STAGE/"
cp "$ROOT/deploy/stb/go2rtc.yaml.tpl" "$STAGE/"
cp "$ROOT/deploy/stb/.env.stb.example" "$STAGE/"
cp "$ROOT/deploy/stb/check_stb_readiness.py" "$STAGE/"
if [[ -f "$ROOT/deploy/stb/README.md" ]]; then cp "$ROOT/deploy/stb/README.md" "$STAGE/"; fi

# Bersihkan data internal owner: paket STB hanya boleh berisi endpoint publik + template.
python3 - "$STAGE/endpoints.stb.json" <<'PY'
import json, sys
p = sys.argv[1]
d = json.load(open(p, encoding="utf-8"))
d["ingest"] = {"target_url": d["ingest"]["target_url"], "token_env": "CORTEX_INGEST_TOKEN"}
json.dump(d, open(p, "w", encoding="utf-8"), indent=2)
PY

mkdir -p "$OUT"
tar -czf "$OUT/$NAME" -C "$STAGE" .
rm -rf "$STAGE"
echo "Paket siap: $OUT/$NAME"
tar -tzf "$OUT/$NAME" | sort
