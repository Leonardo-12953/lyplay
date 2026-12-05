#!/usr/bin/env bash
# Gera o pacote instalavel do LYPlay sem dados pessoais.
# Uso: ./package.sh  -> cria lyplay-vX.Y.Z.tar.gz e .zip na pasta do projeto.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(tr -d '[:space:]' < "$ROOT/VERSION")"
NAME="lyplay-v${VERSION}"
STAGE="${TMPDIR:-/tmp}/${NAME}-$$"

# Whitelist: nada de links.txt, users.json, sessions.json, state/, state.json,
# tv_cache/ ou arquivos de teste entra no pacote publicado.
FILES=(
  server.py
  auth.py
  netguard.py
  storage.py
  bytecache.py
  diagnostics.py
  wsgi.py
  static/app.js
  static/app.compat.js
  static/hls.min.js
  static/hls.LICENSE.txt
  static/favicon.ico
  static/favicon.png
  static/index.html
  static/style.css
  README.md
  VERSION
  requirements.txt
  .env.example
  install.sh
  install_autostart.sh
  start.sh
  package.sh
)

rm -rf "$STAGE"
mkdir -p "$STAGE/$NAME"
for f in "${FILES[@]}"; do
  mkdir -p "$STAGE/$NAME/$(dirname "$f")"
  cp "$ROOT/$f" "$STAGE/$NAME/$f"
done

tar -czf "$ROOT/$NAME.tar.gz" -C "$STAGE" "$NAME"

python3 - "$STAGE" "$NAME" "$ROOT/$NAME.zip" <<'PY'
import os, sys, zipfile
stage, name, out = sys.argv[1], sys.argv[2], sys.argv[3]
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for base, _, files in os.walk(os.path.join(stage, name)):
        for f in sorted(files):
            p = os.path.join(base, f)
            z.write(p, os.path.relpath(p, stage))
PY

rm -rf "$STAGE"
echo "Pacotes gerados:"
echo "  $ROOT/$NAME.tar.gz"
echo "  $ROOT/$NAME.zip"
