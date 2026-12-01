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
