# LYPlay

**Versão v1.0.1**

App web local para assistir animes, séries e filmes **sem anúncio**, usando os sites do
`links.txt` como origem dos links de vídeo. O progresso (episódio + minuto exato) fica salvo
no **servidor**, então todos os aparelhos da casa veem a mesma continuidade.

## Instalação

### Pelo pacote (Release)

Baixe `lyplay-v1.0.1.tar.gz` (ou `.zip`) na aba **Releases**, extraia e rode:

```bash
tar -xzf lyplay-v1.0.1.tar.gz
cd lyplay-v1.0.1
./install.sh
```

O instalador coloca o app em `~/.local/share/lyplay`, cria o serviço do usuário, o atalho
**LYPlay** no menu e já inicia tudo. Seus links, perfis/progresso e cache da TV são
**preservados** — pode rodar de novo para atualizar sem perder nada.

### Pelo código-fonte

```bash
git clone https://github.com/Leonardo-12953/lyplay.git
cd lyplay
./install.sh
```

Se quiser instalar no próprio diretório onde já está o projeto (sem copiar para outro lugar):

```bash
./install_autostart.sh
```

Depois é só abrir:

**http://localhost:8000**

Para rodar manualmente sem serviço:

```bash
python3 server.py     # ou ./start.sh
```

Se a porta 8000 estiver ocupada, o servidor escolhe 8001, 8002... e mostra no terminal.

Para controlar o serviço:

```bash
systemctl --user status lyplay.service
systemctl --user stop lyplay.service
systemctl --user start lyplay.service
systemctl --user disable lyplay.service   # remove do boot
```

Para gerar um pacote novo depois de alterar o código: `./package.sh`.

## Adicionando links

Você tem **três formas**:

1. **Mais fácil:** clique em **🔗 Links**, cole a URL no campo **“Adicionar link rapidamente”** e
   aperte **Enter** (ou **➕ Adicionar**). O link entra no `links.txt`, a biblioteca atualiza na hora
   e o campo já limpa para você colar o próximo. Serve para um ou vários links de uma vez.
2. Ainda no modal **🔗 Links**, edite a lista completa no caixa abaixo e clique em
   **“Salvar e atualizar biblioteca”**.
3. Edite o arquivo `links.txt` (um link `/detail/` por linha) e clique em **⟳** no app.

Os links ficam salvos e são carregados automaticamente a cada reinício.

## Abas

- **Início**: tudo.
- **Animes**: títulos marcados como "Animação" pelos sites.
- **Séries**: dramas e séries (Beauty in Black, Meu Demônio Favorito etc.).
- **Filmes**, **Favoritos** e **Explorar**.
- Botão **🇧🇷 PT** no topo: filtra só os títulos com **áudio dublado em português**
  (o campo de idiomas do site mistura áudio e legenda, então o filtro usa o nome original
  `[Português Dublado]` / a variante `Áudio PT`). A preferência fica salva no aparelho.
- Botão **📱 Celular** ao lado do PT: liga o **modo compacto** manualmente. As abas passam
  para duas linhas, a busca ocupa a largura toda e o player/modal ficam mais enxutos.
  Ele **não é automático nem salvo**: o PC e a TV continuam com o layout de sempre e,
  ao recarregar a página, o modo volta a desligado (basta clicar de novo no celular).

## Usuários: Leonardo, Yasmin e Casal

Não tem login nem senha: no topo do app tem o botão **👤 Leonardo ▾**. Clique para trocar
para **Yasmin** ou **Casal** (o perfil usado quando vocês assistem juntos). Cada aba do
navegador guarda seu próprio usuário (`sessionStorage`), então dá para abrir três abas —
uma com cada perfil — no mesmo PC sem misturar nada. Usuários novos herdam o último
escolhido (`localStorage`).

Cada usuário tem seu próprio arquivo no servidor:

```text
state/leonardo.json
state/yasmin.json
state/casal.json
```

Lá ficam o progresso, o histórico de episódios assistidos, os favoritos e as preferências
(qualidade, legenda, próximo automático). Então "Continuar assistindo" e os favoritos são
**por pessoa**, mas continuam sincronizados entre PC, celular e TV do mesmo usuário.
O antigo `state.json` foi migrado para o Leonardo e fica guardado como backup.

Já a biblioteca, os links, as capas e o cache de vídeo (`tv_cache/`) são **compartilhados**:
um episódio convertido pelo Leonardo serve para a Yasmin na hora, sem duplicar arquivo.

As capas passam por `/image` (proxy local) porque os sites bloqueiam imagens carregadas
diretamente de outro domínio.

## Explorar

A aba **Explorar** busca um título nos sites cadastrados e na sua biblioteca. Os resultados
podem ser adicionados com um clique. Cada site também tem um botão para abrir a busca dele
em outra aba — se encontrar algo lá, copie a URL do título e cole em **🔗 Links**.

> Nota: a busca interna desses sites estar vazia no momento (o backend deles parece
> desativado). Por isso o app combina busca local + tentativa nos sites + importação de
> qualquer link colado. As temporadas e versões de áudio encontradas nas páginas dos seus
> links são adicionadas automaticamente à biblioteca.

## Transmitir para a TV / assistir no celular

Dentro do player, clique em **📺 TV**:

- O app procura aparelhos **DLNA/UPnP** (Smart TVs, boxes, Chromecast com DLNA) na mesma rede
  e manda o vídeo que está tocando. Use **⏹ Parar transmissão** para devolver o controle.
- As TVs em geral **não tocam HLS** (formato dos sites da lista). Antes de transmitir, o servidor
  converte o episódio para **MP4 720p** com `ffmpeg` (sem perder qualidade) e mostra o progresso
  no modal. O arquivo fica em cache em `tv_cache/` (limite de 5 GB, os mais antigos são apagados),
  então episódios já preparados transmitem na hora. Se a TV estiver tocando com o mesmo usuário,
  a transmissão nova para a atual automaticamente (algumas TVs recusam trocar de vídeo durante
  a reprodução).
- **A TV tem dono:** a sessão fica ligada ao usuário que transmitiu. Se a Yasmin tentar usar uma
  TV que está com o Leonardo, aparece **“A TV está com Leonardo. Assumir?”**. O modal também mostra
  quem está no controle. **⏹ Parar transmissão** só funciona para o dono da sessão.
- **Próximo episódio automático na TV:** com a opção **“Próximo automático”** ligada (padrão),
  o servidor acompanha a TV e, quando o episódio termina, prepara e manda o próximo sozinho —
  inclusive trocando de temporada. O episódio anterior é marcado como assistido no progresso
  **desse usuário**. Se você parar no meio, a sequência é cancelada (não avança sem você querer).
  Use **⏹ Parar transmissão** para encerrar a sessão; filmes não entram nessa fila.
- Não encontrou nada? Marque **“Não achou sua TV? Ver manual”** e cole o endereço
  `http://.../description.xml` do aparelho.
- **Plano B (sempre funciona):** no mesmo modal aparece o endereço da sua máquina na rede,
  tipo `http://192.168.0.109:8000`. Abra isso no navegador do celular ou da TV (mesma Wi-Fi)
  e use o LYPlay normalmente. O botão **Copiar** facilita.

> DLNA funciona bem para vídeo, mas HLS (`.m3u8`) depende do suporte da TV — algumas só tocam
> o formato `video/mp4`. Se a TV não tocar, use o endereço do navegador (Plano B), que sempre
> funciona porque o player roda no aparelho.

## Recursos

- Player HLS sem anúncio, com qualidade (720p/540p/360p), legendas (português primeiro) e próximo episódio automático (no navegador e também na TV via DLNA).
- Botões **⏮ / ⏭** no topo do player para ir ao episódio anterior ou pular os créditos finais
  (o ⏭ marca o episódio atual como assistido). Funcionam também entre temporadas.
- Botão flutuante **⏭ Próximo** sobre o vídeo: aparece automaticamente quando faltam **60 segundos**
  e mostra a contagem regressiva. Continua visível em tela cheia (**⛶** / tecla **F**).
- **Continuar assistindo**: retoma do segundo exato em **qualquer aparelho da casa**, com barra de progresso nos cards,
  separado por usuário. Episódios já concluídos saem dessa lista (mas continuam marcados como assistidos na grade).
- A lista de episódios rola dentro do próprio painel: o vídeo e o cabeçalho ficam fixos na tela
  enquanto você procura um episódio, inclusive no celular.
- Favoritos e preferências (qualidade, legenda, próximo automático) salvos no servidor, por usuário.
- Capas dos títulos via proxy local (sem erro de hotlink).
- Atalhos: Espaço (pausar), ←/→ (10s), **N** (próximo), **P** (anterior), F (tela cheia), Esc (fechar).
- Proxy local que renova os tokens dos segmentos quando expiram.

Sem banco de dados externo, sem login, sem anúncio: tudo roda na sua máquina.
