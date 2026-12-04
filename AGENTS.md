# AGENTS.md

Guia para agentes de IA trabalhando neste repositório.

## O que é

Serviço local **self-hosted** que resolve desafios slider do **Tencent TCaptcha**
(Nível 1) com Playwright + OpenCV + drag humano via CDP, expondo uma API HTTP
(`POST /solve`) que devolve cookies de sessão e o payload de verify.

Stack: Python 3.11+, FastAPI, Playwright (Chromium), OpenCV, pydantic-settings.
Ruff (line-length 100), mypy (strict=false), pytest + pytest-asyncio.

## Comandos

```bash
source .venv/bin/activate          # sempre ativar o venv

ruff check src tests scripts       # lint
ruff check --fix src tests scripts # autofix (ordem de imports etc.)
mypy src/tcaptcha_solver           # typecheck
pytest -q                          # 15 testes unitários (sintéticos, offline)

# e2e ao vivo (rate-limited: 45s entre runs, requer o alvo):
TCAPTCHA_TARGET_URL="https://…" python scripts/test_solve.py

tcaptcha-solver                    # sobe a API em 127.0.0.1:8765
tcaptcha-mcp                       # MCP server (stdio, tool fetch_page)
docker compose up --build          # alternativa Docker
```

Rodar **os três checks** (ruff, mypy, pytest) antes de considerar pronto.

## Arquitetura

| Arquivo | Papel |
|---------|-------|
| `src/tcaptcha_solver/solver.py` | `TCaptchaSolver` — browser, trigger do popup, geometria (`_JS_LAYOUT`), fluxo completo de `_solve_slider` |
| `src/tcaptcha_solver/gap_solver.py` | OpenCV: `_detect_cutout` (fallbacks de threshold 0.55/0.42/0.68), `measure_border`, `piece_visual_left` |
| `src/tcaptcha_solver/human_drag.py` | arraste humano via CDP (pre-moves, jitter, ease-out, overshoot) |
| `src/tcaptcha_solver/api.py` | FastAPI: `/solve`, `/session/*`, `/health`; um context Playwright por chamada |
| `src/tcaptcha_solver/config.py` | Settings `TCAPTCHA_*` (lê `.env`) |
| `src/tcaptcha_solver/mcp_server.py` | MCP server (stdio): `fetch_page(url)` e `login(url?, username?, password?)` (sem params → fallback `.env`; senha nunca retornada/logada); erros de uso **retornados** como `{ok:false, error}`; sessão persistente entre chamadas |
| `scripts/test_solve.py` | dry-run e2e com debug em `artifacts/solve_test/` |
| `scripts/harness.py` | cliente Python de exemplo da API |

Fluxo do solve: abrir popup (`captchaShow()`) → esperar iframe `#tcaptcha_iframe_dy`
pronto → baixar bg via CSS `background-image` (não screenshot) → `solve_gap` →
`measure_border` + `piece_visual_left` para start/target → `human_drag` →
sucesso = resposta de `cap_union_new_verify` com `errorCode: "0"`.

## Regras do repositório

- **Nunca identificar o site alvo.** O repo é genérico: zero de URLs, nomes ou
  contextos de sites específicos em código, docs, commits ou mensagens. A URL
  alvo vive só em `.env` (`TCAPTCHA_TARGET_URL`), que é gitignored.
- Nunca commitar `.env`, `artifacts/`, cookies, tickets ou credenciais.
- Commits separados por alteração, mensagem em inglês, estilo:
  `fix(docker): …`, `feat: …`, `chore: …`.
- Prefixo de env é `TCAPTCHA_`; não introduzir config hardcoded de site.

## Armadilhas (lidas antes de mexer)

1. **`device_scale_factor=2` é obrigatório** no contexto (solver.py,
   `new_context`). Em displays HiDPI o iframe cross-origin do TCaptcha calcula
   `width=device-width` como `físicos / dpr_emulado` — com dpr=1 o layout vira
   720×720 dentro do popup de 360×360 e o slider fica clipado (unreachable).
2. **Nunca referenciar variáveis Python dentro de JS de init script/evaluate**
   sem interpolar: um `settings.locale` vazado como JS puro lança
   `ReferenceError: settings is not defined` dentro do getter de
   `navigator.languages`, que mata o loader do TCaptcha e o popup nunca abre.
   Use placeholder (`__LANGS__`) + `.replace()` no servidor.
3. **`captchaShow()` cedo demais falha em silêncio.** Usar `_show_captcha()`
   (espera `captchaShow` + `document.readyState === 'complete'` com piso de
   2s). Se o popup não nascer, `_solve_slider` re-triggera até 3×.
4. **Sucesso só via XHR `cap_union_new_verify`** (`errorCode: "0"`). O hook
   `callbackCaptchaTencent` NUNCA dispara (a página captura a ref original) —
   não reinstalar callbacks.
5. **`measure_border` retorna 0** (bug conhecido do inset do contorno vs borda
   real do cutout). O config passa assim mesmo; não "consertar" sem revalidar
   e2e — start = `piece_visual_left` (A/B diff ~35px), target = core escuro.
6. **WAF do alvo é rate-limited**: 403/502 intermitentes em assets após muitas
   runs seguidas. Não é bug do solver — cooldown de 1–3 min. UA real é
   obrigatório (HeadlessChrome é bloqueado).
7. **Código interno do solver é genérico**, mas os seletores
   (`.tc-slider-normal`, `#slideBg`, `.tc-fg-item`, `#captcha_close`) e o
   endpoint `cap_union_new_verify` são do TCaptcha padrão da Tencent — vale
   para qualquer site que use o widget, não é específico de site nenhum.
8. **O fluxo de login é 100% JS**: o `input[type=submit]` do form é
   `display:none`, o `form.onsubmit` retorna `false`, e o botão visível é um
   `<a href="javascript:submeter(...)">` → valida → `captchaShow()` →
   verify → `onSubmit(token)` → `form.submit()`. Clicar no input escondido
   não faz nada. Além disso o outcome só pode ser avaliado com
   `readyState === 'complete'` — durante a navegação o DOM sem form parece
   um login OK (falso positivo já acontecido). Falha = volta pro form **sem
   mensagem de erro visível**. **Testes: só dummy** (usuário inexistente,
passado como params). **Uso real: só `.env`** (`TCAPTCHA_LOGIN_USER/PASS`) e
chamar `login` sem params de credencial (`credentials_source: "config"`) —
assim a senha real nunca entra em transcript de agente, log ou commit.
Falhas de login são contadas no servidor; params de credencial vêm sempre
juntos (os dois ou nenhum).
9. **Exceções lançadas dentro de tools MCP viram `Error executing tool <nome>`
   sem a mensagem** (o SDK v2 embrulha tudo em `UnexpectedToolError`; o
   traceback original só aparece no stderr do server — `claude --debug`).
   Por isso erros de uso são **retornados** como `{ok:false, error:"..."}` —
   mantenham esse padrão ao adicionar tools. E o processo MCP só lê o `.env`
   se o cwd for o do projeto: prefira passar `url` explícito nas tools.

## Testes

- `tests/test_gap_solver.py`: desafios sintéticos gerados com OpenCV (seed
  fixa), casos de borda, `measure_border`, `piece_visual_left`, map do slider.
- E2E ao vivo não roda em CI (precisa de site real + cadência de 45s).
- Ao alterar detecção/arraste: rodar `scripts/test_solve.py` ao vivo **2×
  seguidas** (a 1ª run pode esbarrar no rate-limit do WAF).

## Definições de pronto

- [ ] `ruff check` + `mypy` + `pytest -q` verdes
- [ ] E2E ao vivo 2/2 `ok=True` quando houve mudança em solver/gap/drag
- [ ] Grep: nenhum nome/URL de site alvo no tree nem nas mensagens de commit
