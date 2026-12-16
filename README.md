<h1 align="center">MiniMim</h1>
<p align="center">
  <img src="logo.png" alt="MiniMim" width="300">
</p>


<p align="center">
  <b>Triagem de logs na ponta.</b><br>
  Um agente leve que lê, filtra e só envia o que importa.
</p>

<h3 align="center">⚡ ~43.600 logs/s · 45.384 logs entregues em 1,04 s</h3>

<p align="center">
  <sub>Carga inicial com lotes de 1000, do agente até o RabbitMQ. <a href="#desempenho">Como foi medido</a></sub>
</p>

<p align="center">
  <a href="https://github.com/Theo-Panella/MiniMim/actions/workflows/codeql.yml"><img alt="CodeQL" src="https://img.shields.io/github/actions/workflow/status/Theo-Panella/MiniMim/codeql.yml?branch=main&label=CodeQL"></a>
  <a href="https://github.com/Theo-Panella/MiniMim/actions/workflows/test.yml"><img alt="Testes" src="https://img.shields.io/github/actions/workflow/status/Theo-Panella/MiniMim/test.yml?branch=main&label=testes"></a>
  <a href="LICENSE"><img alt="Licença" src="https://img.shields.io/github/license/Theo-Panella/MiniMim"></a>
  <a href="https://github.com/Theo-Panella/MiniMim/commits"><img alt="Último commit" src="https://img.shields.io/github/last-commit/Theo-Panella/MiniMim/dev?label=%C3%BAltimo%20commit"></a>
  <img alt="Docker" src="https://img.shields.io/badge/docker-ready-2496ED">
</p>

---

## Por que o MiniMim?

Mandar todo o log de todas as máquinas para um servidor central é caro: consome rede, armazenamento e processamento, e a maior parte do que chega é ruído.

O MiniMim inverte a lógica. Ele roda **no próprio endpoint**, acompanha seus arquivos de log em tempo real e decide localmente o que é relevante, com regras de regex que você define por serviço. Só as linhas que casam com alguma regra seguem para a API central, em lotes.

- **Leve:** um processo Python, sem banco de dados e sem dependências pesadas.
- **Configurável:** uma seção no `filter.yaml` por serviço, com regras ordenadas por especificidade.
- **Resiliente:** retoma de onde parou entre execuções, trata truncamento de arquivo e guarda localmente os lotes que a API não recebeu, para reenviar depois.
- **Fácil de começar:** um tutorial interativo monta toda a configuração para você.

> Os logs de amostra vêm do projeto [loghub](https://github.com/logpai/loghub.git).

---

## Como funciona

```
 arquivos de log ──► watchdog ──► pré-filtro (regex) ──► lote de 1000 ──► API central
   (por serviço)    linhas novas   regra mais específica   POST /         (LogRelay)
                                   vence                       │
                                                               └─ falhou? salva em API_SS.json
                                                                  e reenvia com `minicli -sta`
```

1. Na inicialização, o `.env` é carregado e validado, o `filter.yaml` é lido e o índice de posições (`STATE_FILE`) é restaurado. As regras de cada serviço são compiladas e ordenadas por `especificidade` (maior primeiro).
2. O [watchdog](https://pypi.org/project/watchdog/) observa cada diretório de `LOG_PATH`. A cada modificação, o agente lê só as linhas novas, a partir da última posição lida.
3. Cada linha nova é comparada com as regras do serviço deduzido do nome da pasta. O primeiro match, o mais específico, vence. Se a regra tiver `extracao`, os campos da linha são extraídos nesse momento (veja [Regras](#regras)).
4. As linhas que casam são enviadas à API em lotes de 1000 (com despacho do que sobrar na observação contínua). O ponteiro de leitura só é gravado, de forma atômica, depois que o lote é entregue à API ou salvo em `API_SS.json` para reenvio. Se o processo cair no meio de um arquivo, as linhas ainda não confirmadas são lidas de novo na próxima execução.

> O nome de cada pasta de log precisa bater com a seção do `filter.yaml` (ex.: `Apache/` ↔ `Apache:`). É assim que o agente escolhe as regras certas para cada arquivo.

### Regras

Cada regra do `filter.yaml` tem um nome único e três campos:

| Campo | Para que serve |
|---|---|
| `padrao` | Regex que decide se a linha é enviada. Escreva **sem grupos de captura** |
| `extracao` | Opcional. Regex com grupos nomeados `(?P<nome>...)`, que só roda nas linhas que passaram no `padrao` |
| `especificidade` | Ordem de teste: quanto maior, mais cedo a regra é testada |

```yaml
Apache:
  forbidden:
    padrao: '^\[[^\]]+\] \[error\] \[client [^\]]+\] Directory index forbidden by rule: \S'
    extracao: '^\[(?P<ts>[^\]]+)\] \[(?P<level>[^\]]+)\] \[client (?P<ip>[^\]]+)\] Directory index forbidden by rule: (?P<path>\S+)'
    especificidade: 3
  erro-generico:
    padrao: '^\[[^\]]+\] \[error\] \S'
    extracao: '^\[(?P<ts>[^\]]+)\] \[(?P<level>[^\]]+)\] (?P<msg>.+)'
    especificidade: 1
```

Cada log do lote vai como `[linha, serviço, regra, campos]`. Em `campos` fica o dicionário dos grupos nomeados (ex.: `{"ts": ..., "level": "error", "ip": ..., "path": ...}`). Ele fica vazio quando a regra não tem `extracao`. Se a linha passar no `padrao` mas não casar com a `extracao`, ela é enviada com `campos` vazio e o agente registra um aviso no log.

Separar filtro e extração deixa a filtragem barata: a maioria das linhas é descartada pelo `padrao`, e só as aceitas pagam o custo dos grupos. Para manter o `padrao` rápido, evite `.*` e use classes específicas (`[^\]]+`, `\S`, `\d+`). Também escape `.`, `(` e `)` quando forem literais.

O tutorial (`minicli -t`) cria só `padrao` e `especificidade`. A `extracao` é adicionada direto no `filter.yaml`.

---

## Estrutura

```
MiniMim/
├── minicli.py                 # CLI: tutorial, carga inicial e observação
├── MiniMim.py                 # agente principal: watchdog + pré-filtro
├── cliente_logrelay.py        # envio ao LogRelay: token JWT + assinatura HMAC
├── api.py                     # API de teste (Flask), recebe os POSTs do agente
├── Configuration_Files/
│   ├── filter.yaml            # regras de filtragem, uma seção por serviço
│   └── filestate.json         # índice de leitura por arquivo
├── Log_paths/                 # logs de amostra, uma pasta por serviço (não versionado)
├── tests/                     # testes com pytest (rodam no GitHub Actions)
├── escreve_log_teste.py       # gera linhas de log continuamente, para teste
├── compose.yml / dockerfile   # execução em containers
├── .env.example               # modelo de configuração
└── .env                       # configuração local (não versionado)
```

---

## Começando

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 1. Configure

O jeito mais rápido é o tutorial interativo, que monta o `.env` e o `filter.yaml` por perguntas:

```bash
python minicli.py -t
```

Se preferir, copie o `.env.example` e edite:

```dotenv
LOG_PATH = /caminho/para/Apache/,/caminho/para/Openssh/
CONFIGURATION_FILE = Configuration_Files/filter.yaml
STATE_DIR = Configuration_Files/
STATE_FILE = Configuration_Files/filestate.json
API_URL = http://127.0.0.1:8000
API_FILE_PATH = Configuration_Files/
API_SS_FILE = API_SS.json
API_KEY = sua-chave-secreta
API_USER = usuario-criado-no-LogRelay
API_PASSWORD = senha-do-usuario
```

| Variável | Para que serve |
|---|---|
| `LOG_PATH` | Lista de diretórios de log, separados por vírgula (um por serviço) |
| `CONFIGURATION_FILE` | Caminho do `filter.yaml` |
| `STATE_FILE` | Arquivo onde o índice de leitura é gravado |
| `STATE_DIR` | Diretório do `STATE_FILE`, usado para a gravação atômica (arquivo temporário + troca) |
| `API_URL` | Endereço do centralizador ([LogRelay](https://github.com/Theo-Panella/LogRelay.git) ou o `api.py` de teste) |
| `API_FILE_PATH` / `API_SS_FILE` | Onde ficam os lotes que falharam o envio, pendentes de reenvio |
| `API_KEY` | Chave compartilhada com a API, usada para assinar cada lote |
| `API_USER` / `API_PASSWORD` | Usuário e senha do LogRelay, trocados por um token JWT |

#### Autenticação

Cada lote enviado (na coleta e no reenvio com `-sta`) leva dois comprovantes, como o [LogRelay](https://github.com/Theo-Panella/LogRelay.git) exige:

- **Token JWT** no header `Authorization: Bearer`. O agente pede o token em `POST /token` com `API_USER` e `API_PASSWORD`, reaproveita o mesmo token entre os lotes e pede outro quando o LogRelay o recusa (vencido ou revogado).
- **Assinatura HMAC-SHA256** do corpo JSON + `TimeStamp`, calculada com a `API_KEY` e enviada no header `Signature`. Use em `API_KEY` a mesma `SECRET_KEY` configurada no LogRelay; a chave padrão do tutorial e do `.env.example` serve só para teste.

O usuário é criado no LogRelay (`python -m app.usuarios criar <nome>`). Para gravar ou trocar usuário e senha no `.env` sem refazer o tutorial:

```bash
python minicli.py -ac
```

Se o LogRelay recusar a senha, os lotes são salvos em `API_SS.json`; corrija com `-ac` e reenvie com `-sta`. A senha fica em texto puro no `.env`, então proteja esse arquivo.

O código do envio fica em `cliente_logrelay.py`.

### 2. Suba a API

A API precisa estar de pé antes da coleta. A recomendação é usar o [LogRelay](https://github.com/Theo-Panella/LogRelay.git), que valida a assinatura dos lotes. Para testes locais há o `api.py`. O `gunicorn` só roda em Linux (ele importa `fcntl`), então no Windows use o `waitress`:

```bash
waitress-serve --host=127.0.0.1 --port=8000 api:app   # Windows
gunicorn --bind 127.0.0.1:8000 api:app                # Linux
```

> O `api.py` é só um receptor de teste: o `POST /token` entrega um token falso para qualquer usuário e senha, o header `Signature` e o token são ignorados, e ele apenas imprime o que recebe.

### 3. Colete

```bash
python minicli.py -l     # carga inicial: lê o que já existe nos logs
python minicli.py -o     # observação contínua (Ctrl+C encerra)
```

### Comandos

| Comando | O que faz |
|---|---|
| `minicli.py -t` | Tutorial interativo de configuração |
| `minicli.py -l` | Carga inicial dos arquivos nos diretórios do `.env` |
| `minicli.py -o` | Observação contínua dos diretórios de log |
| `minicli.py -c` | Limpa o ponteiro de leitura |
| `minicli.py -sta` | Reenvia à API os lotes que falharam e ficaram salvos localmente |
| `minicli.py -ac` | Grava no `.env` o usuário e a senha do LogRelay |

Um clone novo não tem logs de amostra (`*.log` está no `.gitignore`). O `escreve_log_teste.py` cria `Log_paths/Openssh/OpenSSH_2k.log` e gera linhas continuamente nele, ótimo para ver o watchdog reagir (rode da raiz do projeto).

Para rodar os testes: `pip install -r requirements-dev.txt` e `pytest`, da raiz do projeto.

---

## Docker

```bash
docker compose up -d --build
```

Sobe só o serviço **`agent`**, na rede `public`. Ele sobe com `sleep infinity` e não coleta nada sozinho; a coleta é disparada com `docker compose exec`.

A API não faz parte do compose. A recomendação é subir o [LogRelay](https://github.com/Theo-Panella/LogRelay.git) à parte e apontar o `API_URL` para ele. Se quiser usar o `api.py` de teste dentro do compose, descomente o bloco `api` no `compose.yml`: ele sobe com `gunicorn` na porta `8000`, e as redes que ele referencia precisam existir em `networks`.

O `.env` **não** é gerado dentro do container, e o `compose.yml` falha se ele não existir no host. Rode o tutorial no host antes de subir, ou renomeie `.env.example` para `.env`:

```bash
python minicli.py -t
```

Depois ajuste os caminhos que precisam apontar para o filesystem do container (prefixo `/app/`). O `.env.example` já traz um modelo:

```dotenv
LOG_PATH = /app/Log_paths/Apache,/app/Log_paths/Openssh
CONFIGURATION_FILE = /app/Configuration_Files/filter.yaml
API_URL = http://api:8000          # troque pelo endereço do LogRelay
API_FILE_PATH = /app/Configuration_Files/
API_KEY = sua-chave-secreta        # a mesma chave configurada na API
API_USER = usuario-criado-no-LogRelay
API_PASSWORD = senha-do-usuario
```

Antes de subir, **monte os logs no serviço `agent`**. No `compose.yml`, em `agent > volumes`, descomente a linha de exemplo e troque `[caminho_original]` pela pasta de logs do host:

```yaml
    volumes:
      - ./Configuration_Files:/app/Configuration_Files:rw
      - ./Log_paths:/app/Log_paths:ro      # linha que você descomenta e ajusta
```

O destino dentro do container (`/app/Log_paths`) precisa bater com os caminhos do `LOG_PATH` no `.env`. Sem essa montagem o agente não enxerga nenhum log e a coleta termina sem enviar nada.

Com tudo no ar, dispare a coleta:

```bash
docker compose exec agent minicli -l     # carga inicial
docker compose exec agent minicli -o     # observação contínua (Ctrl+C encerra)
docker compose exec agent minicli -sta   # reenvia lotes pendentes
docker compose exec agent minicli -c     # limpa o ponteiro de leitura
```

`Configuration_Files/` é montado do host em `/app/Configuration_Files` (leitura e escrita), então o `filter.yaml`, o `filestate.json` e os lotes pendentes em `API_SS.json` sobrevivem a `down` e `--build`.

## Desempenho

Carga inicial com lotes de 1000: 45.384 logs Apache (aceitos de ~78 mil linhas, em 40 arquivos, por 5 regras com extração de campos), enviados em 46 lotes. Mediana de cinco rodadas, com autenticação por token JWT e assinatura HMAC.

| Medida | Resultado |
|---|---|
| Throughput | **~43.600 logs/s** |
| Tempo total, do início da leitura ao último log no RabbitMQ | **1,04 s** (faixa: 1,01 a 1,52 s) |

Medido com MiniMim, [LogRelay](https://github.com/Theo-Panella/LogRelay.git) e RabbitMQ 4.4.1 em containers próprios para o teste, no mesmo Docker (Python 3.14, host com i5-13500), com o índice de leitura no volume `Configuration_Files/`. Um script chamou as mesmas funções da carga inicial (`minicli -l`), e um consumidor temporário no RabbitMQ registrou a chegada dos logs. Os números não incluem a inicialização do processo.


## Uso de IA

Usei o [Claude Code](https://claude.com/claude-code) como par de programação em algumas frentes. O visual do minicli.py foi feito por ele, e as contribuições em código estão marcadas com `Co-Authored-By` no histórico.


## Roadmap

- [x] Envio da linha classificada para uma API central
- [x] Tornar o endpoint da API configurável pelo `.env`
- [x] Unificar as duas entradas num único CLI (`minicli.py`)
- [x] Oferecer uma limpeza do índice de leitura pelo CLI
- [x] Envio por batch de 100 logs
- [x] Tratar observabilidade de menos de 100 logs
- [x] Fazer disparo correto dos logs faltantes
- [x] Validar variáveis de ambiente na inicialização
- [x] Tratar truncamento do arquivo de log, reiniciando a leitura do zero
- [x] Fazer a tratativa de logs com API fora do ar
- [x] Tratar rotação, com o arquivo renomeado ou recriado
- [x] Implementar Autenticação de API
- [x] Autenticar no LogRelay com token JWT (`POST /token`), renovando o token quando ele vence

### Correções pendentes

Levantadas em revisão do código, em ordem de severidade.

**Críticas**

- [X] Corrigir o `compose.yml`: rede única entre `agent` e `api`, bind em `0.0.0.0`, comando do agente e montagem dos diretórios de log
- [X] Gravar o `filestate.json` de forma atômica e tolerar o arquivo corrompido na leitura, para um `Ctrl+C` não impedir a próxima execução
- [X] Validar as variáveis de ambiente dentro do `MiniMim.py`, e não só pelo CLI
- [X] O ponteiro só é gravado depois que o lote foi entregue à API ou salvo localmente para reenvio

**Altas**

- [X] Não persistir a posição de leitura quando o `pre_filtro` levanta exceção
- [x] Não avançar o ponteiro de um serviço que ainda não tem regras no `filter.yaml`
- [X] Tratar arquivos tmp de filestate que sobram ao interromper `minicli -l`
- [X] Respeitar o lote de 100 no `--observe`, sem despachar a cada evento multilinha
- [ ] Rotação: copytruncate e reuso de inode (fingerprint no índice)
- [X] Validar a `API_KEY` na inicialização do `MiniMim.py`: sem ela, o primeiro envio quebra e o lote não é salvo para reenvio
- [ ] Enviar para a API fora do lock, para não travar a thread do watchdog por até 5s
- [x] Adicionar base de codigo com pytest para pipeline de verificação no githubActions