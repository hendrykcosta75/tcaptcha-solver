<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/licen%C3%A7a-MIT-22c55e" alt="Licença MIT"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Playwright-1.65-2EAD33?logo=playwright&logoColor=white" alt="Playwright">
  <img src="https://img.shields.io/badge/OpenCV-4-0971B4?logo=opencv&logoColor=white" alt="OpenCV">
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white" alt="Docker">
  <img src="https://img.shields.io/badge/tcaptcha-slider-n%C3%ADvel%201-f59e0b" alt="TCaptcha slider nível 1">
  <img src="https://img.shields.io/badge/status-testado-22c55e" alt="Status: testado">
</p>

# tcaptcha-solver

Serviço local **self-hosted** que resolve desafios **slider do Tencent TCaptcha**
(equipe `Nível 1`) e devolve **cookies de sessão + payload do captcha**
(`errorCode`/`ticket`) via HTTP — qualquer linguagem pode consumir.

Feito para automatizar o fluxo **da sua própria conta** (login, busca de
processos, etc.) com cadência humana. Não é um serviço SaaS multi-tenant nem
um solver genérico multi-vendor.

```
agente / cliente (qualquer linguagem)
    │  POST /solve {url}
    ▼
FastAPI :8765  ──►  Playwright + OpenCV  ──►  site com TCaptcha
    │
    └──► { session_id, cookie_header, captcha: {errorCode, ticket, …} }
```

## Como funciona

1. Playwright abre a `url` pedida e dispara `captchaShow()` se o popup não
   estiver visível
2. Captura a imagem de fundo do popup (via CSS `background-image`, sem
   contaminação da peça)
3. **OpenCV** localiza o gap (detecção de cutout + borda brilhante da peça,
   com fallbacks de threshold)
4. **Drag humano** via CDP: pre-moves, jitter, ease-out, overshoot, correção
5. Escuta a resposta de `cap_union_new_verify` — sucesso = `errorCode: "0"`
   (+ `ticket`/`randstr`); em rejeição, repete o desafio (até 3 rounds)
6. Cookies do contexto Playwright + payload do captcha são devolvidos ao
   cliente

O `tdc.js` (fingerprint) e o PoW rodam **dentro do browser** — não há
reverse-engineering do protocolo.

## Instalação

```bash
git clone https://github.com/hendrykcosta75/tcaptcha-solver.git
cd tcaptcha-solver
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
playwright install chromium
cp .env.example .env   # opcional: defina TCAPTCHA_TARGET_URL
```

## Docker

```bash
docker compose up --build
# serviço em http://127.0.0.1:8765
```

## Uso

### 1. Subir o serviço

```bash
tcaptcha-solver
# ou: uvicorn tcaptcha_solver.api:app --host 127.0.0.1 --port 8765
```

### 2. Resolver o captcha e obter cookies

```bash
curl -s http://127.0.0.1:8765/solve \
  -H 'content-type: application/json' \
  -d '{"url": "https://example.com/pagina-com-captcha"}'
```

- `url` é opcional se `TCAPTCHA_TARGET_URL` estiver definido no `.env`
- `trigger` (default `true`) chama `captchaShow()` se o popup ainda não
  estiver aberto; use `false` quando a própria navegação já abriu o captcha

Resposta:

```json
{
  "session_id": "…",
  "ok": true,
  "cookie_header": "JSESSIONID=…; …",
  "captcha": { "errorCode": "0", "ticket": "…", "randstr": "@…" },
  "expires_at": 1767130000.0,
  "rounds": 1,
  "elapsed_ms": 8421.0
}
```

### 3. Cliente de exemplo (qualquer linguagem)

```python
# Python — scripts/harness.py
from harness import TCaptchaClient

c = TCaptchaClient("http://127.0.0.1:8765")
result = c.solve("https://example.com/pagina-com-captcha")
# use result["cookie_header"] nas suas requisições HTTP
```

```javascript
// Node / browser
const r = await fetch("http://127.0.0.1:8765/solve", {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify({ url: "https://example.com/pagina-com-captcha" }),
});
const { cookie_header, captcha, expires_at } = await r.json();
```

### Endpoints

| Método | Rota | Uso |
|--------|------|-----|
| GET | `/health` | browser pool + nº de sessões |
| POST | `/solve` | resolve o captcha, devolve cookies + payload |
| GET | `/session/{id}` | sessão ainda válida? |
| GET | `/session/{id}/cookies` | refetch dos cookies |
| DELETE | `/session/{id}` | descartar sessão |
| GET | `/docs` | Swagger UI |

### Uso em qualquer aba

Se você já dirige uma aba Playwright do próprio site, use o solver
in-process — os cookies ficam no mesmo contexto:

```python
from tcaptcha_solver.solver import TCaptchaSolver

solver = TCaptchaSolver()
await solver.start()
ctx = await solver.new_context()
page = await ctx.new_page()
await page.goto(url)
result = await solver.solve_captcha(page)
# result.payload → {errorCode: "0", ticket, randstr}
```

### Para agentes de IA

O serviço foi desenhado para **agentes usarem sem saber Python** — o contrato
é só HTTP. Três formas, da mais fácil à mais integrada:

**1. Qualquer agente com `curl`/`fetch` (recomendado)** — suba o serviço uma
vez e trate como uma tool:

```bash
docker compose up -d        # ou: tcaptcha-solver

curl -s http://127.0.0.1:8765/solve \
  -H 'content-type: application/json' \
  -d '{"url": "https://example.com/pagina"}'
# → { "ok": true, "cookie_header": "…", "captcha": {"errorCode": "0", …} }
```

Incorpore esta instrução no system prompt / tool description do agente:

> Para resolver o captcha de `example.com`, chame
> `POST http://127.0.0.1:8765/solve` com `{"url": "<página>"}` e use o campo
> `cookie_header` como header `Cookie` nas próximas requisições. Se `ok` for
> `false`, espere 45 s e tente de novo. Consulte `GET /health` para saber se
> o serviço está de pé. Contrato completo em `GET /docs` (Swagger).

**2. Agente que já dirige um browser (Playwright/CDP)** — chame o solver
in-process na aba que ele já tem aberta (seção "Uso em qualquer aba" acima);
os cookies ficam no mesmo contexto, sem passar por HTTP.

**3. Agente contribuindo com o código** — o [`AGENTS.md`](AGENTS.md) na raiz
é lido automaticamente por Claude Code, Codex, Cursor e afins: tem comandos,
arquitetura, armadilhas conhecidas e a definição de pronto.

Observações para quem automatiza:
- Cadência de **45 s entre resoluções**: o serviço espera esse intervalo
  antes de resolver (as chamadas são serializadas, não precisa de lock do
  seu lado). `422` só significa que o captcha falhou de verdade.
- `GET /docs` documenta cada campo da resposta (`rounds`, `elapsed_ms`,
  `expires_at`); `GET /session/{id}/cookies` re-serva os cookies enquanto a
  sessão estiver viva (TTL 25 min).

## MCP (server local)

O projeto também roda como **MCP server** (stdio) expondo uma tool de dados —
é o contrato que os agentes leem:

| Tool | Params | Retorna |
|------|--------|---------|
| `fetch_page` | `url` | `{ok, url, title, text, chars, elapsed_ms}` |
| `login` | `url`, `username`, `password` (opcionais) | `{ok, message, credentials_source, elapsed_ms}` |

`login(username, password)` usa os params quando passados (os dois juntos ou
nenhum); sem params, cai no `TCAPTCHA_LOGIN_USER` / `TCAPTCHA_LOGIN_PASS` do
`.env` local (`credentials_source` diz qual fonte foi usada). `url` cai no
`TCAPTCHA_TARGET_URL` — preferível passar explícito, já que o processo MCP
só lê o `.env` se o cwd dele for o do projeto. Para **uso real**, coloque as
credenciais no `.env` e chame `login` sem params de credencial (a senha não
aparece em transcript nem log); params ficam para testes com contas dummy.
A senha nunca é retornada nem aparece em log. Erros de uso voltam `{ok: false, error: "..."}` visíveis ao
chamador (o SDK MCP esconde mensagens de exceções). `fetch_page` reusa a
sessão logada entre chamadas.

Registro em qualquer cliente MCP (Claude Desktop, opencode, etc.):

```json
{
  "mcpServers": {
    "tcaptcha-solver": { "command": "tcaptcha-mcp" }
  }
}
```

- A sessão de browser fica viva entre chamadas do mesmo processo: o primeiro
  `fetch_page` custa ~12 s (preparação da sessão); os seguintes ~1 s.
- Logs vão para o stderr (stdout é o canal MCP).

## Configuração (env)

Prefixo `TCAPTCHA_` — ver `src/tcaptcha_solver/config.py` e `.env.example`:

| Variável | Default | Nota |
|----------|---------|------|
| `TCAPTCHA_TARGET_URL` | (vazio) | página default do `POST /solve` |
| `TCAPTCHA_HOST` / `TCAPTCHA_PORT` | `127.0.0.1` / `8765` | |
| `TCAPTCHA_HEADLESS` | `true` | `false` para depurar |
| `TCAPTCHA_SESSION_TTL_SECONDS` | `1500` | 25 min |
| `TCAPTCHA_MIN_SECONDS_BETWEEN_SOLVES` | `45` | cadência entre resoluções |

## Testes

```bash
pytest -q
ruff check src tests scripts
mypy src/tcaptcha_solver
python scripts/test_solve.py   # dry-run ao vivo (usa TCAPTCHA_TARGET_URL)
```

## Limitações

- Focado no slider **Nível 1** do TCaptcha (o mais comum)
- A página precisa expor `captchaShow()` (ou você abre o popup antes e chama
  com `trigger=false`)
- Rate-limit embutido: o solver nunca resolve em rajada

## Escopo e uso responsável

- Use apenas com **contas que são suas**, com cadência humana.
- Respeite os Termos de Serviço do site alvo.
- Não é um solver genérico multi-vendor nem scraping em massa.
- Não contorna `tdc.js`/PoW fora do browser.

## Licença

[MIT](LICENSE)
