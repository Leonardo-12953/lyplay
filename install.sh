#!/usr/bin/env bash
# Instalador do LYPlay (v1.1+): versao privada, com login.
# Preserva links.txt, contas, sessoes e progresso (state/) ja existentes.
# Nunca copia links.txt/users.json/sessions.json do pacote e nunca cria um
# catalogo vazio: a migracao so acontece se o destino ainda nao existir, com backup.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(tr -d '[:space:]' < "$SRC/VERSION" 2>/dev/null || echo 'desconhecida')"
DEST="${LYPLAY_DIR:-$HOME/.local/share/lyplay}"
PY="$(command -v python3 || true)"

if [ -z "$PY" ]; then
  echo "Erro: python3 nao encontrado. Instale o Python 3 e tente de novo." >&2
  exit 1
fi

echo "Instalando LYPlay v${VERSION} em: $DEST"
mkdir -p "$DEST/static" "$DEST/state"

# --- codigo da aplicacao (sempre atualizado) ---
cp -f "$SRC/server.py" "$SRC/auth.py" "$SRC/netguard.py" "$SRC/storage.py" \
      "$SRC/bytecache.py" "$SRC/diagnostics.py" \
      "$SRC/wsgi.py" "$SRC/requirements.txt" "$SRC/.env.example" \
      "$SRC/README.md" "$SRC/VERSION" "$SRC/start.sh" "$SRC/install.sh" \
      "$SRC/install_autostart.sh" "$DEST/"
cp -f "$SRC/static/app.js" "$SRC/static/app.compat.js" \
      "$SRC/static/hls.min.js" "$SRC/static/hls.LICENSE.txt" \
      "$SRC/static/favicon.ico" "$SRC/static/favicon.png" \
      "$SRC/static/index.html" "$SRC/static/style.css" "$DEST/static/"
chmod +x "$DEST/start.sh" "$DEST/install.sh" "$DEST/install_autostart.sh" 2>/dev/null || true

# --- dados do usuario (nunca sobrescritos) ---
# O pacote nao contem links.txt/users.json/sessions.json. NUNCA criamos um
# links.txt vazio: se houver catalogo local, ele e migrado com backup e somente
# quando o destino ainda nao tiver arquivo (LYPLAY_DATA_DIR e respeitado).
if [ -f "$SRC/links.txt" ]; then
  "$PY" "$DEST/server.py" migrate-links --from "$SRC/links.txt" || {
    echo "Falha na migracao segura do catalogo; instalacao abortada." >&2
    exit 1
  }
fi

# Se estiver instalando em cima da pasta antiga do projeto, aproveita o progresso.
if [ -d "$SRC/state" ]; then
  cp -an "$SRC/state/." "$DEST/state/" 2>/dev/null || true
fi
# Migra tambem o progresso e, se houver, o catalogo de uma instalacao anterior.
OLD_DIR="$(systemctl --user show lyplay.service -p WorkingDirectory --value 2>/dev/null || true)"
if [ -n "$OLD_DIR" ] && [ "$OLD_DIR" != "$DEST" ] && [ -d "$OLD_DIR/state" ]; then
  cp -an "$OLD_DIR/state/." "$DEST/state/" 2>/dev/null || true
fi
if [ -n "$OLD_DIR" ] && [ "$OLD_DIR" != "$DEST" ] && [ -f "$OLD_DIR/links.txt" ]; then
  if ! "$PY" "$DEST/server.py" migrate-links --from "$OLD_DIR/links.txt"; then
    echo "AVISO: nao foi possivel migrar o catalogo da instalacao anterior." >&2
  fi
fi

# --- servico do usuario ---
SERVICE="$HOME/.config/systemd/user/lyplay.service"
AUTOSTART="$HOME/.config/autostart/lyplay.desktop"
APPS="$HOME/.local/share/applications/lyplay.desktop"
mkdir -p "$(dirname "$SERVICE")" "$(dirname "$AUTOSTART")" "$(dirname "$APPS")"

cat > "$SERVICE" <<EOF
[Unit]
Description=LYPlay - player privado de animes e filmes
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$DEST
# Padrao seguro: so este computador. Para LAN/TV, troque para 0.0.0.0
# e restrinja a porta 8000 no firewall.
Environment=LYPLAY_BIND=127.0.0.1
ExecStart=$PY -u $DEST/server.py
Restart=on-failure
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=default.target
EOF

cat > "$AUTOSTART" <<EOF
[Desktop Entry]
Type=Application
Name=LYPlay
Comment=Player local de animes, series e filmes
Exec=$PY -u $DEST/server.py
Path=$DEST
Terminal=false
X-GNOME-Autostart-enabled=true
NoDisplay=true
EOF

cat > "$APPS" <<EOF
[Desktop Entry]
Type=Application
Name=LYPlay
Comment=Abrir o LYPlay no navegador
Exec=xdg-open http://localhost:8000
Icon=video-x-generic
Terminal=false
Categories=Video;
EOF

if command -v update-desktop-database >/dev/null 2>&1; then
  update-desktop-database "$HOME/.local/share/applications" >/dev/null 2>&1 || true
fi

if command -v systemctl >/dev/null 2>&1 && systemctl --user is-system-running >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable lyplay.service
  systemctl --user restart lyplay.service
  echo "Servico instalado e ativo."
else
  echo "Systemd de usuario indisponivel; o app vai subir via autostart no proximo login."
fi

echo "Pronto! Abra: http://localhost:8000"
if [ ! -f "$DEST/users.json" ]; then
  echo "Primeiro acesso: crie o administrador com senha interativa:"
  echo "  cd $DEST && python3 server.py setup-admin"
fi
echo "Seus dados ficam em: $DEST (links em links.txt, contas em users.json, progresso em state/)"
