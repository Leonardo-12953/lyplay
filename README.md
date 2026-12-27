# LYPlay

**Versão v1.3.0 — edição privada (hospedagem local via Cloudflare Tunnel)**

App web para assistir animes, séries e filmes **sem anúncio**, usando os sites do
`links.txt` como origem dos vídeos. O player usa HLS no navegador, com **hls.js
local** quando o aparelho não toca `.m3u8` direto no `<video>`; **não há DLNA/UPnP
e o FFmpeg não é necessário**.

Diferente da versão local antiga, esta edição exige login: identidade vem somente da
sessão (cookie HttpOnly), com perfis **administrador** e **convidado**. Progresso,
favoritos e preferências ficam no servidor, separados por conta.

---

## 1. Instalação local (computador)

Sem dependências externas — apenas Python 3:

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
python3 server.py                  # ou ./start.sh
```

Abra **http://localhost:8000**. Se a porta estiver ocupada, o servidor tenta 8001, 8002…

Por padrão o servidor escuta apenas em **127.0.0.1** (este computador). Para abrir
na rede local, TV ou celular, use o bind explícito e restrinja a porta 8000 ao
firewall — nunca encaminhe essa porta no roteador:

```bash
LYPLAY_BIND=0.0.0.0 python3 server.py
```

O startup imprime um aviso claro sempre que o bind não for loopback.

Se você já tem um `links.txt` com seu catálogo, ele **nunca é sobrescrito** pela
instalação. Para importar um catálogo de outro caminho:

```bash
python3 server.py migrate-links --from /caminho/privado/links.txt
```

O comando só copia quando ainda não existe links no destino, faz backup antes e
não imprime o conteúdo dos links.

### Conta administrativa inicial

O pacote **não contém** `links.txt`, `users.json` nem senhas. Antes do primeiro login,
crie o administrador `leonardo` com senha interativa (nunca digitada no código):

```bash
python3 server.py setup-admin
# confirma a senha duas vezes (mínimo de 10 caracteres)
```

Se precisar redefinir depois:

```bash
python3 server.py reset-password leonardo
```

Os convidados são criados depois no painel **⚙ Administração** (somente admin).

> O Installer antigo (`./install.sh`) continua funcionando, mas agora copia só o código.
> Ele preserva `links.txt`, `users.json`, `sessions.json` e `state/` já existentes.

---

## 2. Hospedagem privada em VPS

### 2.1 Dependências

```bash
sudo apt update
sudo apt install python3 python3-venv nginx
python3 -m venv /opt/lyplay/venv
/opt/lyplay/venv/bin/pip install -r /opt/lyplay/requirements.txt
```

O `requirements.txt` só adiciona **Gunicorn**; todo o resto é biblioteca padrão.

### 2.2 Diretório de dados

Tudo que é privado fica fora do código, em `/var/lib/lyplay` (configurável):

```bash
sudo mkdir -p /var/lib/lyplay/state
sudo chown -R lyplay:lyplay /var/lib/lyplay
sudo chmod 700 /var/lib/lyplay
```

Conteúdo:

| Arquivo | Finalidade |
| --- | --- |
| `links.txt` | Lista compartilhada de URLs `/detail/` |
| `users.json` | Contas, hashes scrypt, bloqueios |
| `sessions.json` | Sessões ativas e tokens CSRF |
| `cast_secret` | Segredo local que assina os tokens temporários de mídia do Chromecast |
| `state/<usuario>.json` | Progresso, favoritos e preferências por conta |
| `state.json` | Estado legado (migrado uma vez para `leonardo`) |
| `backups/` | Cópias de segurança criadas antes da migração do catálogo |
| `import/` | (opcional) cópia temporária do `links.txt` a ser importado |

Crie o admin **no servidor**, com a mesma CLI interativa:

```bash
cd /opt/lyplay
sudo -u lyplay env LYPLAY_DATA_DIR=/var/lib/lyplay /opt/lyplay/venv/bin/python server.py setup-admin
```

Depois coloque os links iniciais em `/var/lib/lyplay/links.txt` (um por linha)
ou adicione pelo painel do administrador.

### 2.3 Variáveis de ambiente

Copie `.env.example` e ajuste. **Não versionar o `.env`** — ele pode conter apenas
configuração, mas mesmo assim deve ficar fora do Git.

Variáveis principais:

| Variável | Uso recomendado em VPS |
| --- | --- |
| `LYPLAY_DATA_DIR` | `/var/lib/lyplay` |
| `LYPLAY_BIND` | `127.0.0.1` (padrão seguro; Nginx na frente). Use `0.0.0.0` só para LAN/TV com firewall |
| `PORT` | `8000` |
| `LYPLAY_COOKIE_SECURE` | `auto` (usa o esquema do WSGI, definido pelo proxy) ou `1` |
| `LYPLAY_TRUSTED_PROXIES` | `127.0.0.1,::1` — IPs cujo `X-Forwarded-For` é aceito |
| `LYPLAY_ALLOWED_ORIGINS` | `https://lyplay.seu-dominio.com` |
| `LYPLAY_SESSION_TTL` | `86400` (24 h) |
| `LYPLAY_SCRYPT_N` | `16384` (padrão; aumente se o VPS tiver memória) |
| `LYPLAY_SCRYPT_MAXMEM` | `67108864` (64 MB; acompanhe um `N` maior) |
| `LYPLAY_ALLOW_HTTP` | `0` (somente HTTPS nos sites de origem) |
| `LYPLAY_ALLOWED_HOSTS` | hosts extras permitidos no proxy de mídia |
| `LYPLAY_ALLOW_PRIVATE_HOSTS` | `0` (bloqueia SSRF/metadados) |
| `LYPLAY_LINKS_SOURCE` | origem alternativa para `migrate-links` (equivale a `--from`) |
| `LYPLAY_BACKUP_DIR` | onde guardar backups pré-migração (padrão: `<dados>/backups`) |
| `LYPLAY_CACHE_METADATA_BYTES` | orçamento de metadados/páginas (padrão `33554432`, 32 MiB) |
| `LYPLAY_CACHE_MEDIA_BYTES` | orçamento de mídia/HLS (padrão `134217728`, 128 MiB) |
| `LYPLAY_CACHE_IMAGES_BYTES` | orçamento de imagens (padrão `67108864`, 64 MiB) |
| `LYPLAY_CACHE_PLAYLISTS_BYTES` | orçamento de playlists (padrão `16777216`, 16 MiB) |

### 2.4 Gunicorn (WSGI)

O adaptador `wsgi.py` reaproveita o servidor existente; não foi necessário reescrever
o player nem o proxy HLS.

```bash
cd /opt/lyplay
LYPLAY_DATA_DIR=/var/lib/lyplay \
LYPLAY_TRUSTED_PROXIES=127.0.0.1,::1 \
/opt/lyplay/venv/bin/gunicorn --workers 2 --threads 8 \
  --bind 127.0.0.1:8000 --forwarded-allow-ips=127.0.0.1 \
  --access-logfile /var/log/lyplay/access.log \
  --error-logfile /var/log/lyplay/error.log wsgi:application
```

`--forwarded-allow-ips` faz o Gunicorn aceitar `X-Forwarded-Proto` **somente** do Nginx.
Sem isso, o cliente consegue forjar `https` e enganar a lógica do cookie `Secure`.
`LYPLAY_TRUSTED_PROXIES` controla de quais IPs o `X-Forwarded-For` é aceito para
rate limit; os demais valores são ignorados.

Sessões em disco + `flock` permitem mais de um worker sem perder escritas.

### 2.5 systemd

`/etc/systemd/system/lyplay.service`:

```ini
[Unit]
Description=LYPlay - player privado
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=lyplay
Group=lyplay
WorkingDirectory=/opt/lyplay
Environment=LYPLAY_DATA_DIR=/var/lib/lyplay
Environment=LYPLAY_BIND=127.0.0.1
Environment=LYPLAY_TRUSTED_PROXIES=127.0.0.1,::1
Environment=LYPLAY_COOKIE_SECURE=auto
Environment=LYPLAY_ALLOWED_ORIGINS=https://lyplay.seu-dominio.com
ExecStart=/opt/lyplay/venv/bin/gunicorn --workers 2 --threads 8 --bind 127.0.0.1:8000 --forwarded-allow-ips=127.0.0.1 wsgi:application
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=/var/lib/lyplay /var/log/lyplay

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now lyplay
sudo journalctl -u lyplay -f
```

### 2.6 Nginx + HTTPS

```nginx
server {
    listen 80;
    server_name lyplay.seu-dominio.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name lyplay.seu-dominio.com;

    ssl_certificate     /etc/letsencrypt/live/lyplay.seu-dominio.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/lyplay.seu-dominio.com/privkey.pem;

    client_max_body_size 2m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_http_version 1.1;
        proxy_read_timeout 300s;   # segmentos HLS podem demorar
    }
}
```

Use Certbot para o certificado. O `Host` enviado ao Gunicorn deve ser o mesmo domínio
permitido em `LYPLAY_ALLOWED_ORIGINS`.

### 2.7 Migração segura do catálogo (links.txt)

O `links.txt` atual do computador **não entra no pacote nem no Git**. Na primeira
implantação, coloque uma cópia em local legível pelo usuário do serviço e rode a
migração **antes** de iniciar o Gunicorn:

```bash
sudo install -d -o lyplay -g lyplay -m 700 /var/lib/lyplay/import
sudo install -o lyplay -g lyplay -m 600 /caminho/privado/links.txt /var/lib/lyplay/import/links.txt
sudo -u lyplay env LYPLAY_DATA_DIR=/var/lib/lyplay \
  /opt/lyplay/venv/bin/python /opt/lyplay/server.py \
  migrate-links --from /var/lib/lyplay/import/links.txt
```

Regras garantidas pelo comando:

- **nunca sobrescreve** `/var/lib/lyplay/links.txt` se ele já existir;
- **nunca cria** arquivo vazio — se a origem não existir, falha sem alterar nada;
- gera backup da origem em `/var/lib/lyplay/backups/` antes de copiar;
- copia **byte a byte**: sem deduplicar, reordenar, normalizar quebras de linha
  ou alterar qualquer link;
- verifica a integridade da cópia antes de concluir;
- não imprime o conteúdo dos links (apenas contagem de entradas e caminhos).

Também é possível definir `LYPLAY_LINKS_SOURCE` no ambiente em vez de `--from`.
Se o destino já existir, o comando apenas informa que nada foi alterado — para
substituir o catálogo, faça isso manualmente, com backup e autorização.

### 2.8 Firewall recomendado (VPS)

O LYPlay **não altera o firewall**. As regras abaixo são apenas documentação para
uma VPS; aplique-as conscientemente quando a implantação estiver pronta:

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp        # SSH (ajuste a porta se necessário)
sudo ufw allow 80/tcp        # redirecionamento HTTP -> HTTPS
sudo ufw allow 443/tcp       # Nginx/HTTPS
sudo ufw enable
```

Com Nginx na frente, mantenha `LYPLAY_BIND=127.0.0.1` e o Gunicorn em
`--bind 127.0.0.1:8000`. A porta 8000 fica fechada para a rede pelo `deny incoming`
padrão; não é necessário criar uma regra de `allow` para ela.

Para acesso de TV/celular na **mesma LAN**, abra a 8000 somente para a sub-rede
local (sem criar uma regra global de `deny` que poderia conflitar com esta):

```bash
sudo ufw allow from 192.168.0.0/16 to any port 8000 proto tcp
```

Nunca faça port-forward da 8000 no roteador. O acesso remoto deve passar pelo
Nginx com HTTPS, e não diretamente pelo servidor Python.

### 2.9 Caches com orçamento de memória

O `server.py` mantém caches separados por finalidade. Cada um tem um teto
aproximado em bytes, política LRU e TTL por entrada:

| Cache | Conteúdo | Padrão |
| --- | --- | ---: |
| Metadados | páginas, busca, episódios e detalhes | 32 MiB |
| Mídia | segmentos `.ts`, `.mp4` e respostas HLS | 128 MiB |
| Imagens | capas e pôsteres | 64 MiB |
| Playlists | mapa segmento → playlist (renovação de token `hdntl`) | 16 MiB |

A contabilização é uma **estimativa consistente**, não a memória real do processo:
bytes/strings usam o conteúdo, estruturas simples são somadas até a profundidade 4
e cada entrada tem um overhead fixo. Entradas maiores que metade do orçamento do
cache são servidas, mas não ficam armazenadas.

Ajuste os valores no systemd/ambiente conforme a RAM da VPS. Valores inválidos ou
menores que 1 KiB voltam ao padrão. Reduzir o orçamento não quebra a reprodução:
o dado é buscado de novo na origem, e o cache nunca guarda credenciais nem URLs
completas em logs.

> **Atenção:** os orçamentos valem **por processo**. Com
> `gunicorn --workers 2` o limite teórico dos caches dobra (até ~480 MiB no total).
> Se a VPS tiver pouca RAM, use um worker ou reduza as variáveis acima.

### 2.10 Manutenção personalizada (Nginx)

O Nginx serve uma página estática própria quando o Gunicorn está fora ou quando
a manutenção é ativada manualmente. Ela não depende do Python, do banco de dados
nem de autenticação.

Arquivos:

- `maintenance.html` no repositório (HTML único, CSS inline e logo em base64).
- `/var/www/lyplay-maintenance/maintenance.html` na VPS.
- `/etc/nginx/lyplay-maintenance-enabled` — arquivo de controle; enquanto existir,
  o Nginx responde `503` com a página personalizada.

Ativar manutenção programada:

```bash
sudo touch /etc/nginx/lyplay-maintenance-enabled
```

Desativar:

```bash
sudo rm -f /etc/nginx/lyplay-maintenance-enabled
```

Não é preciso recarregar o Nginx: a existência do arquivo é verificada por
requisição. Somente root/sudo cria ou remove o arquivo — nenhum visitante ou
convidado consegue alternar o estado.

Procedimento seguro de atualização:

```bash
ssh lyplay-vps
cd /home/lyplayadmin/lyplay

sudo touch /etc/nginx/lyplay-maintenance-enabled
git pull --ff-only
[ -n "$(git diff --name-only HEAD@{1} HEAD -- requirements.txt)" ] && \
  .venv/bin/pip install -r requirements.txt
sudo install -m 644 maintenance.html /var/www/lyplay-maintenance/maintenance.html
sudo systemctl restart lyplay
sleep 2
curl -fsS http://127.0.0.1:8000/ >/dev/null
sudo nginx -t && sudo systemctl reload nginx
sudo rm -f /etc/nginx/lyplay-maintenance-enabled
```

O bloco do Nginx mantém intactos HTTPS/Certbot, o redirect 80 → 443, o proxy
reverso, os cabeçalhos `X-Forwarded-*`, `proxy_buffering off` e os timeouts de
3600s. Erros `502`, `503` e `504` passam a usar a página personalizada.

---

## 3. Como usar

### Administrador

- Criar contas, bloquear/desbloquear, redefinir senha, mudar papel e ver status em **⚙ Administração**.
- Editar a lista completa em **🔗 Links** (campo “Salvar e atualizar biblioteca”).
- Ver URLs brutas apenas no editor administrativo e via `GET /api/links`.
- Trocar própria senha em **👤 → 🔑 Trocar senha** (isso encerra todas as sessões, inclusive a atual).

### Convidado

- Login, busca, Explorar, favoritos, histórico/progresso e preferências.
- Adicionar links um a um em **🔗 Links → Adicionar link rapidamente** (append; deduplicado).
- **Não** vê o editor completo, não lê URLs brutas e não acessa administração.
- Não pode editar/substituir `links.txt` nem alterar outras contas.

### Abas e player

- **Início**, **Animes**, **Séries**, **Filmes**, **Favoritos**, **Explorar**.
- **🇧🇷 PT** filtra áudio dublado em português; preferência salva no aparelho.
- **📱 Celular / 🖥 Desktop** alterna o layout e salva a escolha neste navegador.
- Player HLS com qualidades, legendas, ⏮/⏭, próximo automático, tela cheia e atalhos
  (Espaço, ←/→, N, P, F, Esc).
- Compatível com TVs e navegadores antigos: o frontend evita sintaxe moderna
  (`?.`, `??`, `catch {}`), há uma versão transpilada `static/app.compat.js`
  para Chromium 53+ (TVs LG 2018/2019) e o player usa **hls.js** local
  (`static/hls.min.js`, Apache-2.0) quando o aparelho não toca `.m3u8` direto no
  `<video>`. O proxy `/media` também aceita `Range`, necessário para TVs e para
  adiantar/voltar. Ao editar `static/app.js`, regenere a versão antiga com:
  `npx esbuild static/app.js --target=chrome53 --outfile=static/app.compat.js`.
- “Continuar assistindo” sincroniza o minuto exato entre aparelhos da mesma conta.

### Transmitir para Chromecast

- O botão **📺 Cast** aparece no player quando o navegador (Chrome/Edge) carrega o
  SDK oficial do Google Cast em uma página **HTTPS** e há um receptor na rede.
- Usa o **Default Media Receiver** oficial (`CC1AD845`), sem app receptor próprio.
  Funciona com **Chromecast externo**, **Google TV** e TVs **Android TV**.
- A TV Samsung integrada (ex.: UN50AU8000) **não** possui Google Cast. Nesse caso,
  conecte um Chromecast externo à HDMI e selecione essa entrada na TV.
- O receptor não tem o cookie de sessão do LYPlay. Por isso o servidor emite um
  **token de mídia assinado e de curta duração** (6 h) para `/media`; esse token
  não abre `/api/*`, `/image` nem as telas. O proxy `/media` envia cabeçalhos CORS
  para o receptor buscar o HLS.
- O painel permite conectar, pausar/retomar, avançar/voltar 10 s, arrastar a barra
  de progresso e encerrar a transmissão. O progresso continua sendo salvo na conta.
- Limitações: o receptor precisa alcançar a URL pública em HTTPS; o formato do HLS
  precisa ser compatível (H.264/AAC é o caso mais seguro; HEVC/H.265 e áudio AC-3
  podem falhar); legendas e troca automática de episódio não são transmitidas; ao
  trocar de episódio ou fechar o player a sessão de Cast é encerrada.
- TVs antigas que usam `static/app.compat.js` continuam com o player normal, mas
  sem o botão de Cast (a versão compatível não é regenerada automaticamente).

### Layout e dispositivos

Na primeira visita, o LYPlay escolhe o layout pela largura da área de visualização:
**celular** (< 720 px), **tablet** (720–1023 px) ou **desktop** (≥ 1024 px), sem
User-Agent e sem exigir escolha manual. Ao usar o botão 📱/🖥, a preferência é
guardada somente no navegador (`localStorage`, chave `lyplay:layout`) e passa a
valer mais que a detecção automática: sobrevive a recarregar, fechar o navegador,
logout/login e mudanças de orientação. Limpar os dados do navegador volta ao modo
automático. Nada disso é enviado ao servidor nem misturado com a conta.

---

## 4. Segurança

- **401/403 no backend**: nenhuma rota `/api/` confia em `?user=` ou `X-LYPlay-User`.
- **Sessão**: cookie `HttpOnly`, `SameSite=Strict`, `Secure` quando HTTPS; CSRF em todas
  as escritas; logout e troca de senha invalidam sessões.
- **Senhas**: scrypt (memory-hard, via stdlib), nunca em texto puro nem no Git.
- **Anti-enumeração/bloqueio**: mensagem única para usuário inexistente/senha errada,
  hash fictício, limites por IP e bloqueio temporário após falhas.
- **SSRF**: allowlist de hosts dos links + hosts aprendidos nas páginas; bloqueio de
  loopback, privados, link-local, metadados, redirecionamentos e portas fora 80/443.
- **XSS/path traversal**: escape no frontend e validação de caminho estático no backend.
- **Rate limit** em login, API, estado, reload, mídia e imagens.
- **CORS**: as APIs continuam restritas à mesma origem; somente `/media` responde
  `Access-Control-Allow-Origin: *`, com sessão ou token de mídia, para o Chromecast
  buscar playlists/segmentos. O token de mídia não acessa `/api/*` nem `/image`.
- **Bind**: padrão `127.0.0.1`; `LYPLAY_BIND=0.0.0.0` exige configuração explícita
  e firewall. O startup avisa quando o servidor não está restrito ao loopback.
- **Conexões**: timeout ocioso de 60 s, backlog de 128 conexões e threads daemon,
  reduzindo acúmulo de conexões penduradas (slowloris) e recusas em rajada.

---

## 5. Backup e restore

```bash
# backup (pare o servico ou use flock; o app ja escreve de forma atomica)
sudo tar -czf /root/lyplay-$(date +%F).tar.gz \
  -C /var/lib/lyplay links.txt users.json sessions.json cast_secret state state.json \
  backups import 2>/dev/null || true

# restore
sudo systemctl stop lyplay
sudo tar -xzf /root/lyplay-AAAA-MM-DD.tar.gz -C /var/lib/lyplay
sudo chown -R lyplay:lyplay /var/lib/lyplay
sudo systemctl start lyplay
```

Guarde o backup em local seguro: ele contém contas e histórico.

---

## 6. Testes

```bash
python3 -m unittest discover -s tests -v
python3 -m py_compile server.py auth.py bytecache.py netguard.py storage.py diagnostics.py wsgi.py
```

Os testes usam um diretório temporário e não fazem requisições externas. Eles
também cobrem a migração do catálogo: cópia integral, backup prévio e recusa em
sobrescrever um `links.txt` existente.

---

## 7. Remoção do DLNA

Foram removidos: rotas SSDP/SOAP, `/tv/`, `/api/network`, `/api/devices`, `tv_worker`,
botão/modal no player, CSS, docs e referências no instalador. O FFmpeg não era usado por
outra função e não é mais necessário. O diretório legado `tv_cache/` foi preservado no
disco, mas não é usado — apague-o somente se quiser.

---

## 8. Estado legado

`state.json` e `state/leonardo.json`, `state/yasmin.json`, `state/casal.json` foram
preservados. O progresso antigo de `state.json` é migrado uma única vez para a conta
`leonardo`. Yasmin e Casal **não** são recriadas automaticamente: crie convidados pelo
painel admin e importe/adequa o estado se quiser.

`links.txt` foi removido do Git e dos pacotes, mas o histórico existente não foi reescrito.
A migração para a VPS usa **sempre o arquivo local atual** (`--from`), nunca a
versão antiga do Git; nada é buscado do repositório.
