#!/usr/bin/env bash
# Instala o LYPlay para iniciar automaticamente quando o usuario fizer login.
# Pode rodar quantas vezes quiser: atualiza e reinstala o servico.
set -e

DIR="$(cd "$(dirname "$0")" && pwd)"
SERVICE="$HOME/.config/systemd/user/lyplay.service"
AUTOSTART="$HOME/.config/autostart/lyplay.desktop"

mkdir -p "$(dirname "$SERVICE")" "$(dirname "$AUTOSTART")"

cat > "$SERVICE" <<EOF
[Unit]
Description=LYPlay - player privado de animes e filmes
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$DIR
# Padrao seguro: so este computador. Para LAN/TV, troque para 0.0.0.0
# e restrinja a porta 8000 no firewall.
Environment=LYPLAY_BIND=127.0.0.1
ExecStart=/usr/bin/python3 -u $DIR/server.py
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
Comment=Player local de animes e filmes
Exec=/usr/bin/python3 -u $DIR/server.py
Path=$DIR
Terminal=false
X-GNOME-Autostart-enabled=true
NoDisplay=true
EOF

if command -v systemctl >/dev/null 2>&1 && systemctl --user is-system-running >/dev/null 2>&1; then
  systemctl --user daemon-reload
  systemctl --user enable lyplay.service
  systemctl --user restart lyplay.service
  echo "Servico instalado e ativo."
  echo "Endereco: $(systemctl --user show lyplay.service -p ExecMainPID --value >/dev/null && echo http://localhost:8000)"
  echo "Status: systemctl --user status lyplay.service"
else
  echo "Systemd usuario indisponivel; ativado via ~/.config/autostart/lyplay.desktop"
fi

chmod +x "$DIR/start.sh"
echo "Pronto: o LYPlay vai subir sozinho no proximo login."
