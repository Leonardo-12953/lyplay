# LYPlay

**Versão v1.3.0 — edição privada (hospedagem local via Cloudflare Tunnel)**

App web para assistir animes, séries e filmes **sem anúncio**, usando os sites do
`links.txt` como origem dos vídeos. O player usa HLS no navegador, com **hls.js
local** quando o aparelho não toca `.m3u8` direto no `<video>`; **não há DLNA/UPnP
e o FFmpeg não é necessário**.

Diferente da versão local antiga, esta edição exige login: identidade vem somente da
sessão (cookie HttpOnly), com perfis **administrador** e **convidado**. Progresso,
favoritos e preferências ficam no servidor, separados por conta.

## Novidades da v1.3.0

- **Playback resiliente:** o `netguard` tenta os IPs resolvidos do site de origem em sequência, com timeout curto por tentativa (mantendo validação SSRF e pinning em cada salto); a biblioteca é servida de cache persistente em disco, atualizada em segundo plano e o play/cast sempre busca a fonte fresca do episódio.
- **Biblioteca só PT-BR:** variantes de outros idiomas não são mais buscadas nem exibidas.
- **Temporadas agrupadas:** um card por obra, com seletor T1, T2, T3… no modal abrindo na temporada do seu progresso (ou na T1) e selo com o total real de temporadas.
- **Busca por temporada:** `Dexter T3` ou `Dexter Temporada 3` encontra o card único e abre já na temporada pedida; a busca normal pelo nome da obra continua igual.
- **Hospedagem atual:** o projeto está no ar em https://lyplay.com.br, rodando no PC do dono e exposto por túnel nomeado da Cloudflare — sem VPS e sem porta aberta no roteador (detalhes na seção 2).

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

## 2. Hospedagem atual: PC local + Cloudflare Tunnel

O LYPlay está no ar em **https://lyplay.com.br**, rodando **no PC do dono** — sem VPS e sem porta aberta no roteador:

- o app roda como serviço `lyplay.service` do systemd do usuário, com Gunicorn escutando apenas em `127.0.0.1:8000`;
- um **túnel nomeado da Cloudflare** (`cloudflared`) conecta o domínio público ao Gunicorn em loopback;
- o PC precisa estar ligado e com internet para o app ficar disponível.

Credenciais do túnel, `.env` e dados ficam fora do Git e fora deste repositório.

### 2.1 Dependências

- Python 3 e o ambiente virtual do projeto (o `requirements.txt` só adiciona **Gunicorn**; todo o resto é biblioteca padrão);
- `cloudflared` instalado no PC (pelo gerenciador de pacotes ou binário em diretório do usuário).

O login do `cloudflared` é uma autorização no navegador, na conta Cloudflare do dono — nunca compartilhe senha/token no chat nem versione os arquivos gerados em `~/.cloudflared/` (certificado e credencial do túnel).

### 2.2 Diretório de dados

Tudo que é privado fica fora do código, no diretório configurado por `LYPLAY_DATA_DIR` (permissões restritas ao dono, ex.: `700`):

| Arquivo | Finalidade |
| --- | --- |
| `links.txt` | Lista compartilhada de URLs `/detail/` |
| `users.json` | Contas, hashes scrypt, bloqueios |
| `sessions.json` | Sessões ativas e tokens CSRF |
| `cast_secret` | Segredo local que assina os tokens temporários de mídia do Chromecast |
| `state/<usuario>.json` | Progresso, favoritos e preferências por conta |
| `state.json` | Estado legado (migrado uma vez para `leonardo`) |
| `library-cache.json` | Biblioteca agrupada já montada (serve `/api/library` na hora; é regenerável) |
| `backups/` | Cópias de segurança criadas antes da migração do catálogo |
| `import/` | (opcional) cópia temporária do `links.txt` a ser importado |

Crie o admin **no próprio PC**, com a CLI interativa e o mesmo diretório de dados do serviço:

```bash
LYPLAY_DATA_DIR=<dir-de-dados> python3 server.py setup-admin
```

Depois coloque os links iniciais em `<dir-de-dados>/links.txt` (um por linha) ou adicione pelo painel do administrador.

### 2.3 Variáveis de ambiente

Copie `.env.example` e ajuste. **Não versione o `.env`** — ele pode conter apenas configuração, mas mesmo assim deve ficar fora do Git. O app não lê `.env` automaticamente: exporte as variáveis no shell ou carregue via `EnvironmentFile` do systemd (seção 2.5).

Variáveis principais no uso atual (túnel em loopback):

| Variável | Uso recomendado (túnel local) |
| --- | --- |
| `LYPLAY_DATA_DIR` | diretório privado fora do código (seção 2.2) |
| `LYPLAY_BIND` | `127.0.0.1` (o túnel conecta em loopback) |
| `PORT` | `8000` |
| `LYPLAY_COOKIE_SECURE` | `auto` (HTTPS vem do túnel) ou `1`; `0` só para teste HTTP puro em localhost |
| `LYPLAY_TRUSTED_PROXIES` | `127.0.0.1,::1` — IPs cujo `X-Forwarded-For` é aceito (o `cloudflared` local) |
| `LYPLAY_ALLOWED_ORIGINS` | `https://lyplay.com.br` |
| `LYPLAY_SESSION_TTL` | `86400` (24 h) |
| `LYPLAY_SCRYPT_N` | `16384` (padrão; aumente se a máquina tiver memória) |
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

O adaptador `wsgi.py` reaproveita o servidor existente; não foi necessário reescrever o player nem o proxy HLS.

```bash
cd <pasta-do-projeto>
LYPLAY_DATA_DIR=<dir-de-dados> \
LYPLAY_TRUSTED_PROXIES=127.0.0.1,::1 \
<venv>/bin/gunicorn --workers 2 --threads 8 \
  --bind 127.0.0.1:8000 --forwarded-allow-ips=127.0.0.1 \
  wsgi:application
```

`--forwarded-allow-ips` faz o Gunicorn aceitar `X-Forwarded-Proto` **somente** do proxy confiável em loopback (o túnel local). Sem isso, o cliente consegue forjar `https` e enganar a lógica do cookie `Secure`. `LYPLAY_TRUSTED_PROXIES` controla de quais IPs o `X-Forwarded-For` é aceito para rate limit; os demais valores são ignorados.

Sessões em disco + `flock` permitem mais de um worker sem perder escritas.

### 2.5 systemd do usuário

O serviço roda no systemd **do usuário** (não precisa de root). Exemplo em `~/.config/systemd/user/lyplay.service` — ajuste os caminhos absolutos para o seu PC:

```ini
[Unit]
Description=LYPlay - servidor privado de midia (local)
After=network.target

[Service]
Type=simple
WorkingDirectory=<pasta-do-projeto>
EnvironmentFile=<pasta-do-projeto>/.env
ExecStart=<venv>/bin/gunicorn --workers 2 --threads 8 --bind 127.0.0.1:8000 --forwarded-allow-ips=127.0.0.1 wsgi:application
Restart=on-failure
RestartSec=5
UMask=0077
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now lyplay
systemctl --user status lyplay
journalctl --user -u lyplay -f
```

Para os serviços subirem na inicialização antes do login, habilite o *linger* uma vez: `loginctl enable-linger $USER`.

### 2.6 Túnel nomeado da Cloudflare

1. O domínio precisa estar ativo na Cloudflare (nameservers do registrador apontando para a Cloudflare).
2. Faça login uma vez, autorizando a sua conta no navegador:
   ```bash
   cloudflared tunnel login
   ```
3. Crie o túnel nomeado e a config local (os arquivos de credencial ficam em `~/.cloudflared/`, fora do Git, com permissões restritas). Exemplo de config:
   ```yaml
   tunnel: <id-do-tunel>
   credentials-file: <arquivo-de-credencial-do-tunel>
   protocol: http2
   ingress:
     - hostname: lyplay.com.br
       service: http://127.0.0.1:8000
     - service: http_status:404
   ```
4. Crie a rota DNS do hostname para o túnel (`cloudflared tunnel route dns <nome-do-tunel> lyplay.com.br`).
5. Publique o túnel com um serviço do systemd do usuário, por exemplo `cloudflared-lyplay.service` com `ExecStart=<cloudflared> tunnel --config <config.yml> run <nome-do-tunel>`, `Restart=on-failure` e habilitado; com o *linger* ativo (2.5), ele volta sozinho a cada boot.

Não é preciso abrir porta no roteador nem usar Nginx/Certbot nesta implantação: o túnel faz conexões de saída para a Cloudflare e termina o HTTPS no domínio. O túnel rápido (`trycloudflare.com`) serve só para testes temporários — a URL muda a cada reinício e não deve ser usado como endereço permanente.

### 2.7 Migração segura do catálogo (links.txt)

O `links.txt` atual do computador **não entra no pacote nem no Git**. Na primeira implantação, coloque uma cópia em local legível pelo usuário do serviço e rode a migração **antes** de iniciar o Gunicorn:

```bash
install -d -m 700 <dir-de-dados>/import
install -m 600 /caminho/privado/links.txt <dir-de-dados>/import/links.txt
LYPLAY_DATA_DIR=<dir-de-dados> python3 <pasta-do-projeto>/server.py migrate-links --from <dir-de-dados>/import/links.txt
```

Regras garantidas pelo comando:

- **nunca sobrescreve** `<dir-de-dados>/links.txt` se ele já existir;
- **nunca cria** arquivo vazio — se a origem não existir, falha sem alterar nada;
- gera backup da origem em `<dir-de-dados>/backups/` antes de copiar;
- copia **byte a byte**: sem deduplicar, reordenar, normalizar quebras de linha ou alterar qualquer link;
- verifica a integridade da cópia antes de concluir;
- não imprime o conteúdo dos links (apenas contagem de entradas e caminhos).

Também é possível definir `LYPLAY_LINKS_SOURCE` no ambiente em vez de `--from`. Se o destino já existir, o comando apenas informa que nada foi alterado — para substituir o catálogo, faça isso manualmente, com backup e autorização.

### 2.8 Rede, portas e manutenção

- Mantenha `LYPLAY_BIND=127.0.0.1` e o Gunicorn em `--bind 127.0.0.1:8000`: a porta 8000 não precisa (e não deve) ser aberta no roteador. O acesso remoto passa pelo túnel nomeado, não diretamente pelo servidor Python.
- Para acesso de TV/celular na **mesma LAN**, use o bind explícito da seção 1 e restrinja a porta 8000 ao firewall local. Nunca encaminhe a 8000 para a internet.
- Não há Nginx nem página de manutenção nesta implantação: para manutenção, pare os serviços do usuário (`systemctl --user stop lyplay cloudflared-lyplay`) e volte a ligá-los depois; enquanto estiverem parados, a Cloudflare mostra a própria página de erro. O arquivo `maintenance.html` continua no repositório para implantações que usem Nginx.

### 2.9 Caches

O `server.py` mantém caches em memória separados por finalidade. Cada um tem um teto aproximado em bytes, política LRU e TTL por entrada:

| Cache | Conteúdo | Padrão |
| --- | --- | ---: |
| Metadados | páginas, busca, episódios e detalhes | 32 MiB |
| Mídia | segmentos `.ts`, `.mp4` e respostas HLS | 128 MiB |
| Imagens | capas e pôsteres | 64 MiB |
| Playlists | mapa segmento → playlist (renovação de token `hdntl`) | 16 MiB |

A contabilização é uma **estimativa consistente**, não a memória real do processo: bytes/strings usam o conteúdo, estruturas simples são somadas até a profundidade 4 e cada entrada tem um overhead fixo. Entradas maiores que metade do orçamento do cache são servidas, mas não ficam armazenadas.

Além desses, a **biblioteca agrupada** (títulos/metadados) tem cache persistente em `<dir-de-dados>/library-cache.json`: `/api/library` responde dele na hora e a atualização acontece em segundo plano quando ele fica velho; se a atualização falhar, a última biblioteca boa é mantida. Esse cache nunca guarda fontes de mídia — o play e o cast sempre buscam o episódio frescos na origem.

Ajuste os valores no ambiente conforme a RAM da máquina. Valores inválidos ou menores que 1 KiB voltam ao padrão. Reduzir o orçamento não quebra a reprodução: o dado é buscado de novo na origem, e o cache nunca guarda credenciais nem URLs completas em logs.

> **Atenção:** os orçamentos em memória valem **por processo**. Com `gunicorn --workers 2` o limite teórico dobra (até ~480 MiB no total). Se a máquina tiver pouca RAM, use um worker ou reduza as variáveis acima.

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
- Séries/animes aparecem como **um card por obra**: o modal tem seletor T1, T2, T3… que troca a lista de episódios na hora, abre na temporada do seu progresso (ou na T1) e a busca aceita o nome da obra com a temporada (ex.: `Dexter T3`).
- **🇧🇷 PT** filtra áudio dublado em português; preferência salva no aparelho. Na v1.3.0 a biblioteca já vem só com PT-BR, então o filtro é redundante, mas continua disponível.
- **📱 Celular / 🖥 Desktop** alterna o layout e salva a escolha neste navegador.
- Player HLS com qualidades, legendas, ⏮/⏭, próximo automático, tela cheia e atalhos
  (Espaço, ←/→, N, P, F, Esc).
- Compatível com TVs e navegadores antigos: o frontend evita sintaxe moderna
  (`?.`, `??`, `catch {}`), há uma versão transpilada `static/app.compat.js`
  para Chromium 53+ (TVs LG 2018/2019) e o player usa **hls.js** local
  (`static/hls.min.js`, Apache-2.0) quando o aparelho não toca `.m3u8` direto no
  `<video>`. O proxy `/media` também aceita `Range`, necessário para TVs e para
  adiantar/voltar. **Manutenção do front:** até haver Node/esbuild disponível, o `static/app.compat.js` é editado à mão no mesmo estilo transpilado (sem sintaxe nova); quando houver Node, regenere a versão antiga com:
  `npx esbuild static/app.js --target=chrome53 --outfile=static/app.compat.js`.
  Ao mudar qualquer JS, bumpe também a versão dos scripts no `static/index.html` (`?v=...`): a Cloudflare pode manter `app.js`/`app.compat.js` em cache por horas e uma aba já aberta não pega o front novo sem recarregar.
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
- TVs/navegadores antigos que usam `static/app.compat.js` continuam com o player normal, mas
  sem o botão de Cast (a versão compatível é mantida à mão e não inclui o Cast).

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
  Em cada salto, as tentativas fixam um IP já validado (pinning de Host/SNI) e usam timeout curto por tentativa.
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
# backup (pare o servico do usuario ou use flock; o app ja escreve de forma atomica)
tar -czf ~/lyplay-$(date +%F).tar.gz \
  -C <LYPLAY_DATA_DIR> links.txt users.json sessions.json cast_secret state state.json \
  backups import library-cache.json 2>/dev/null || true

# restore
systemctl --user stop lyplay
tar -xzf ~/lyplay-AAAA-MM-DD.tar.gz -C <LYPLAY_DATA_DIR>
systemctl --user start lyplay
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
A migração do catálogo usa **sempre o arquivo local atual** (`--from`), nunca a
versão antiga do Git; nada é buscado do repositório.
