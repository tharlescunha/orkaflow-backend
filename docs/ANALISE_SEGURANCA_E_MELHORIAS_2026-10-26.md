# OrkaFlow — análise de segurança, confiabilidade e visual (26/10/2026)

Varredura completa dos três projetos (backend, worker e frontend) com o objetivo que você pediu: **o orquestrador mais seguro possível e que não dê erro**. Tudo que está marcado com ✔ eu conferi linha a linha no código; o restante veio das varreduras por área e foi lido com o contexto do projeto.

Resumo honesto: a base é boa. O claim de task é atômico, o worker tem supervisor, retry e mascaramento de segredos, o front não tem XSS nem `any`, e não encontrei SQL cru nem `shell=True`. **O risco grande está em autorização**: quase tudo que é protegido hoje depende só de "estar logado" ou de "ter um token de máquina", e os dois são fáceis demais de obter.

---

## 1. O que corrigir primeiro (bloco crítico)

Estes seis itens, juntos, significam que hoje **qualquer pessoa na rede da empresa consegue ler todas as senhas do cofre de credenciais**. A ordem abaixo é a ordem de correção.

### 1.1 ✔ Registro de máquina é público e sequestra runners pelo nome — CRÍTICO
`backend/app/api/v1/worker_registration.py:13` e `services/worker_service.py:338-359, 376-384, 442`.
`POST /api/v1/worker/registration/` não pede nada. Se o nome já existe, ele **reaproveita o runner, gera um token novo, reativa e devolve o token em texto**. O painel e o MCP listam os nomes das máquinas. Resultado: qualquer host da rede vira "SRVPMW01RPA14", a máquina de verdade perde o acesso e o invasor passa a receber tasks, parâmetros e credenciais.
**Correção:** exigir um segredo de registro (`WORKER_REGISTRATION_KEY` no `.env`, digitado no `configurar_worker.bat`) e, para re-registrar um runner que já existe, exigir o token atual dele ou aprovação no painel. O teste `test_register_is_upsert_by_name` precisa mudar junto.

### 1.2 ✔ Qualquer máquina resolve qualquer credencial — CRÍTICO
`backend/app/services/worker_service.py:1079-1105`.
A rota `/worker/credentials/{id}/resolve` só confere uuid+token do runner e devolve **todos os itens descriptografados** de qualquer credencial ativa. Não confere se a credencial é de uma automação daquela máquina.
**Correção:** só liberar se o runner tem uma task em execução cujo parâmetro aponta para a credencial (`resolved_from_credential_item_id`), ou vincular credencial a automação/bot e exigir `automation_has_runner_link`. Devolver só as chaves pedidas.

### 1.3 ✔ Perfis e permissões existem, mas não protegem nada — CRÍTICO
`backend/app/api/deps.py:102` (`require_permission` tem zero usos). Só `users`, `profiles`, `env-variables`, `notifications` e tokens de terceiros usam `require_admin`.
Qualquer usuário logado, inclusive um "viewer", consegue: **revelar segredos de credenciais** (`GET /credentials/{id}/items/{item_id}/reveal`), apagar bots e versões, trocar a URL do Git de um bot, parar tasks, alterar máquinas e agendamentos. E nada disso gera auditoria: a tabela `audit_logs` existe e nenhum service escreve nela.
**Correção:** aplicar `require_permission("modulo","acao")` em cada router (pode ser no `APIRouter(dependencies=[...])`), tratar `reveal` como permissão própria (`credentials:reveal`) e gravar auditoria com usuário, IP e item. No front, filtrar menu e rotas por `user.profile.permissions` (hoje o menu mostra tudo para todos — `frontend/src/components/layout/app-sidebar.tsx`).

### 1.4 ✔ Token da máquina em texto puro, legível por qualquer usuário local — CRÍTICO
`worker/app/core/config_models.py:48`, `installer/runner_registration.py:246`; ACL de `C:\OrkaFlow\config` deixa `Usuários autenticados` ler e alterar.
Só os JWT passam por DPAPI (`security.py:72`), e ainda em escopo `LOCAL_MACHINE`. Com o token, qualquer processo da máquina (inclusive um robô) chama todas as rotas `/worker/*`, e pelo item 1.2 lê o cofre inteiro.
**Correção:** proteger `runner_token` com DPAPI em escopo `CurrentUser`; no setup rodar `icacls C:\OrkaFlow\config /inheritance:r /grant:r "%USERNAME%:(OI)(CI)F" "SYSTEM:(OI)(CI)F" "Administradores:(OI)(CI)F"`; no backend, mover uuid/token para header em vez do corpo.

### 1.5 ✔ Segredos vazam pela API comum (e pelo MCP) — ALTO
- `backend/app/schemas/task.py:12`: `TaskParameterRead.parameter_value` volta em claro mesmo com `is_secret=True`, via `GET /tasks/{id}/parameters`. O MCP só bloqueia `/reveal`, então `chamar_api` entrega isso à IA.
- `backend/app/schemas/bot.py:15`: `BotRead.source_url` devolve a URL do Git **com o token dentro** para qualquer usuário e para a IA. Já existe `_strip_credentials` em `bot_version_service.py:370`.
- `frontend/src/pages/credentials/credential-edit-page.tsx:76-90`: a tela de editar credencial chama `/reveal` para **todos** os itens ao abrir, sem o usuário pedir.
**Correção:** mascarar `parameter_value` quando `is_secret`; aplicar `_strip_credentials` no `source_url` de saída; bloquear `/parameters` no MCP; no front, revelar só ao clicar no "olho" e enviar no PUT apenas valores digitados.

### 1.6 ✔ Robô executa qualquer arquivo que o backend mandar — ALTO
`worker/app/runtime/task_executor.py:169` (`Path(local_path) / bot.entrypoint`), `sync/bot_installer.py:214-225, 507`.
`entrypoint`, `requirements_file` e `repository_url` chegam sem validação: `..\..\x.py` ou caminho absoluto executa qualquer coisa como **administrador** (padrão do setup), com o ambiente inteiro do worker e lendo o `runner.json`. Como pelo item 1.3 qualquer logado edita o bot, um usuário comum vira administrador de todas as máquinas. O campo `checksum` é recebido e nunca verificado.
**Correção:** validar que `(bot_dir / entrypoint).resolve()` está dentro de `bot_dir`; allowlist de hosts Git; verificar commit/checksum depois do checkout; `pip install` com `--require-hashes` quando possível; decidir se o worker precisa mesmo rodar como admin (se precisar, pelo menos não repassar o `os.environ` inteiro ao robô).

---

## 2. Segurança — demais pontos (por ordem)

| # | Onde | Problema | Correção |
|---|---|---|---|
| 2.1 ✔ | `backend/app/api/v1/auth.py:18`, `schemas/user.py:52` | Login sem limite de tentativas; senha mínima 6 sem regra; `security.py` solto na raiz imprime o hash de "admin"; não há rota para o usuário trocar a própria senha (a tela Perfil usa `PUT /users/{id}`, que exige admin → **usuário comum recebe 403 ao salvar o perfil**) | Rate limit por IP+login (5/min) ou lockout progressivo; mínimo 10–12 caracteres; rota `PUT /auth/me` só com nome/e-mail/senha; apagar `security.py` da raiz |
| 2.2 | `worker/app/sync/bot_sync.py:118`, `bot_installer.py:243, 255` | PAT do Git gravado em `bots_registry.json` e em `.git/config` de cada bot, legível pelo robô e por qualquer usuário | Remote sem credencial; injetar o token por `git -c http.extraheader=...` ou `GIT_ASKPASS` via `env` do subprocess |
| 2.3 | `worker/app/runtime/task_executor.py:1286-1340, 1151, 816-858` | `task_<id>.json` com credenciais resolvidas sobrevive 2 dias se o worker cair; senhas vindas de `resolve_credential` **não entram no masker** (um `print(dados_acesso)` manda a senha do SAP para o log do painel) | Alimentar o `SecretMasker` com os valores das credenciais; apagar `tmp/task_*` órfãos na partida; não gravar `raw_task` no arquivo |
| 2.4 | `backend/app/api/v1/worker_sync.py:33-48` | Qualquer runner cria e **ativa** versão de qualquer bot (`created_by=1` fixo) | Exigir vínculo runner↔automação do bot; não ativar automaticamente |
| 2.5 | `backend/app/core/security.py:88-91` | Chave Fernet das credenciais derivada do `JWT_SECRET_KEY`: trocar o segredo do JWT (o que se faz após vazamento) inutiliza todas as credenciais | `CREDENTIALS_ENCRYPTION_KEY` separada, com `MultiFernet` para rotação |
| 2.6 | `backend/app/core/security.py:30-67`, `auth.py:40` | Refresh reutilizável por 7 dias, sem rotação nem revogação; logout não invalida nada (`logoutRequest` existe no front e nem é chamado) | `jti` + denylist (ou rotação one-time) e invalidar no logout |
| 2.7 | `frontend/src/store/auth-store.ts:19-27` | Access e refresh tokens em `localStorage` | Access só em memória; refresh em cookie `HttpOnly; SameSite=Strict` |
| 2.8 | `worker/app/runtime/task_executor.py:195`, `screenshot_reporter.py:94` | Print da tela inteira a cada 10 s em **toda** task, inclusive background, numa máquina onde pode ter gente trabalhando; sem limite de tamanho no backend (`schemas/worker.py:65`) | Capturar só em foreground (ou flag por bot), JPEG reduzido, `max_length` no schema, avisar na tela de setup |
| 2.9 | `backend/app/services/git_repo_service.py:112-127` | `source_url` vai cru para o `git` (aceita `file://` e caminhos locais → lê qualquer repositório do servidor) | Validar `^https?://` ou `ssh://`, `--` antes da URL, `-c protocol.file.allow=never` |
| 2.10 | `backend/app/core/security.py:80-83` | Comparação do token de runner com `==` (não constant-time) | `hmac.compare_digest` |
| 2.11 | `worker/app/installer/setup_window.py:27` | Tudo em HTTP por padrão: senha do painel, JWT, token de runner e credenciais em claro na LAN | HTTPS com CA interna e `ca_bundle` configurável |
| 2.12 | `backend/app/api/v1/worker_parameters.py:11` | URL de auto-atualização do worker hardcoded num repositório pessoal do GitHub | Configuração no servidor com commit fixado |
| 2.13 | `backend/app/main.py:38`, `health.py:46` | Sem headers de segurança; `/health` público expõe ambiente, pid e erros | Middleware de headers; `/health` público só com `status` |
| 2.14 | `backend/app/mcp/api_bridge.py` | Bloqueio por lista negra (rota nova fica liberada); batch JSON-RPC sem limite | Lista branca por tag; limitar lote a 20 |
| 2.15 | `backend/requirements.txt`; `frontend/package.json` | `python-jose`+`ecdsa` (CVE de timing aberta), `passlib` sem manutenção; no front `npm audit` acusa 25 vulnerabilidades (react-router com open redirect) e 6 dependências instaladas sem uso | `pyjwt[crypto]`, `bcrypt` direto; `npm audit fix`, react-router ≥ 7.18; remover `zod`, `react-hook-form`, `date-fns`, `tw-animate-css`, `@fontsource-variable/geist` ou passar a usar |
| 2.16 | `frontend/src/pages/integration/mcp-tab.tsx:153` | Campo do token é `type="text"` | `type="password"` com botão mostrar |

---

## 3. Confiabilidade — "nunca dar erro"

### Backend
| # | Onde | Problema | Correção |
|---|---|---|---|
| 3.1 ✔ | `services/watchdog_service.py:79-85` × `worker_service.py:994` | **Corrida na finalização:** o watchdog seta `TIMEOUT` pelo ORM sem `WHERE status IN (...)`; se o worker finaliza ao mesmo tempo, o último commit vence. Task `FINISHED` pode virar `TIMEOUT` (e disparar gatilhos de sucesso numa task que depois "falhou") | `UPDATE ... WHERE id=? AND status IN EXECUTING` + `rowcount`, como o `claim_task` já faz |
| 3.2 | `services/dispatch_service.py:416-515`, `task_repository.py:568-637` | Dispatcher segura `UPDLOCK/HOLDLOCK` em até 500 tasks numa transação só, bloqueando claim e criação de task; considera runners removidos como elegíveis | Commit por lote de 20; filtrar `deleted_at IS NULL` |
| 3.3 | `services/runner_service.py:364-390` | `runners/overview` faz 4 queries por máquina (mesmo padrão que travou as versões no Azure) e compara data sem `as_aware` (500 se vier sem fuso) | Agregações com `GROUP BY`; normalizar datas |
| 3.4 | `bot_version_repository.py:15`, automations, schedules, env-variables | Listas sem paginação | `skip/limit` padrão em todos os `list` |
| 3.5 | `api/v1/health.py:62` | Um serviço de fundo "stale" devolve **503 na API inteira** → App Service reinicia uma API saudável | `/health/live` (processo) e `/health/ready` (banco); workers como informação com 200 |
| 3.6 | `services/git_repo_service.py:22,96` | `git` com timeout 120 s dentro de rota síncrona; esgota o threadpool (40) e trava até o heartbeat das máquinas | Timeout 30 s, fila própria, cache de alguns minutos |
| 3.7 | `worker_service.py:409-434` | Registro rotaciona o token antes de terminar; se `create_config` falha, a máquina fica sem token válido | Uma transação só com rollback |
| 3.8 | `main.py:55-63`, `worker_sync.py:38-40` | Seed de permissões engole erro de banco e a API sobe sem permissões; `except Exception → 401` esconde erro de banco como "não autorizado" | Falhar rápido no startup; capturar só o que se espera |
| 3.9 | `config.py:20-21` | `APP_DEBUG=True` e `APP_ENV=development` por padrão; `JWT_SECRET_KEY` sem tamanho mínimo | Defaults de produção; validar ≥ 32 bytes |
| 3.10 | `models/base.py`, migrations | Confirmar se as colunas no SQL Server são `DATETIMEOFFSET`: o código já se defende de datas sem fuso (`task_rules.py:53`), sinal de que o banco devolve naive em algum lugar | Padronizar e usar um `TypeDecorator` que sempre devolve aware |
| 3.11 | `task_events.py:43` | Falta índice `task_logs(task_id, event_code, created_at)` para o `has_log` chamado a cada ciclo do watchdog | Migration só com o índice |

### Worker
| # | Onde | Problema | Correção |
|---|---|---|---|
| 3.12 ✔ | `runtime/task_executor.py:249-261`, `main.py:276` | **Robô órfão:** o robô abre em `CREATE_NEW_CONSOLE` sem Job Object. Se o worker morre (janela fechada, exceção, Gerenciador de Tarefas), o robô continua no SAP; na volta, `release_startup_locks` **finaliza no backend** uma task que ainda está rodando, e a próxima pode começar em paralelo → lançamento duplicado | Job Object com `KILL_ON_JOB_CLOSE`; gravar `running_tasks.json` (task→pid) e matar os PIDs na partida antes de liberar os locks |
| 3.13 | `installer/runner_registration.py:114-158` | Depois de reboot (Windows Update, queda de energia) **nada relança o worker**; só existe o atalho na área de trabalho | `schtasks /SC ONLOGON` no setup + tarefa de 5 min que relança se o supervisor sumiu |
| 3.14 | `sync/bot_installer.py:239-252, 539-560` | Clone interrompido (timeout 300 s, rede lenta) deixa pasta sem `.git` e a instalação falha para sempre, com backoff até 120 min | Clonar em pasta temporária e `os.replace` no fim; remover pasta inválida e reclonar; timeout maior para clone/pip |
| 3.15 | `sync/bot_installer.py:101-103` | Dois bots com o mesmo nome compartilham pasta e venv; o remote fica alternando e os dois ficam "precisa reinstalar" para sempre | `folder = nome_<bot_id>` com migração da pasta antiga |
| 3.16 | `runtime/task_executor.py:788-804`, `bot_sync.py:115` | Versão fixada (Release) por task não é honrada quando difere da que o sync devolveu: a task falha com "Bot não encontrado" | `/tasks/next` trazer `commit_hash` da versão e o worker fazer checkout dela |
| 3.17 | `runtime/main.py:345-350`, `http_client.py:115-137` | Backend fora: sem backoff, até 3 min travado por ciclo e um traceback completo a cada 10 s no log | Backoff 10 s → 60 s → 300 s; `connect_timeout` 5 s separado do `read_timeout`; traceback só na primeira falha |
| 3.18 | `runtime/task_executor.py:1549-1630` | Logs do robô vão **um POST por linha**; fila de 2000 descarta; `finish_task` é enviado antes de drenar os logs | Lote (como `runner-logs` já faz com 500), drenar antes de finalizar, excedente em disco |
| 3.19 | `iniciar_worker.bat:94-141` | Worker estável nunca se atualiza (só atualiza quando o python morre); se o `pip install` falha, entra em crash-loop sem mensagem útil | Checar `origin/main` a cada N min e sair com código próprio quando ocioso; não aplicar `reset --hard` se o pip falhar |
| 3.20 | `core/logging_config.py:17-38`, `bot_sync.py:200` | Limpeza de disco só na partida; `critical_api_failures.jsonl` sem rotação; bots desvinculados nunca são apagados | Rodar limpeza na thread de sync; `RotatingFileHandler`; apagar bots `linked=False` após N dias |
| 3.21 | `runtime/cleanup.py:184-193` | `taskkill /IM sap*` como admin derruba o SAP de **todas** as sessões, inclusive de uma pessoa via RDP | Filtrar por sessão (`/FI "SESSION eq ..."`) |

### Frontend
| # | Onde | Problema | Correção |
|---|---|---|---|
| 3.22 | `src/app/router/index.tsx` | Sem `errorElement` nem rota `*`: erro de render ou URL errada mostra "Unexpected Application Error!" do react-router (você mesmo viu isso hoje) | `AppErrorPage` com "voltar ao painel" e `NotFoundPage` |
| 3.23 | `src/app/providers/auth-provider.tsx:191` | Tela azul-escura vazia por até 20 s enquanto valida a sessão | Splash "Conectando…" e aviso após 3 s |
| 3.24 | `app-sidebar.tsx:396` (`hidden md:flex`) | **No celular não existe navegação**: o botão do header só colapsa | Abaixo de `md`, abrir a sidebar como `Sheet` (componente já existe) |
| 3.25 | 26 erros `set-state-in-effect` | Não é só lint: forms de edição (user, bot, automation, schedule, repository, runner-config, profile) **sobrescrevem o que o usuário está digitando** quando a query refaz fetch ao focar a janela; reset de página em efeito dá fetch duplicado; contadores de 1 s re-renderizam a tela inteira | Montar o form só quando `data` chega; resetar página no handler do filtro; um hook `useRefreshCountdown` |
| 3.26 | `dashboard-page.tsx:153-165`, `use-system-health.ts` | Polling que não para em aba oculta; health consultado por sidebar **e** banner (4 queries a cada 20 s em toda tela) | `refetchIntervalInBackground: false` no `queryClient`; um único hook compartilhado |
| 3.27 | `task-create-page.tsx:418-462`, `automation-form`, `schedule-form` | Validação só no submit, erro por toast, JSON inválido descoberto na hora de enviar | Validar inline (zod já está instalado) e desabilitar "Criar" enquanto inválido |
| 3.28 | `index.html:2`, 125× `outline-none` | `lang="en"` num app em português; foco de teclado invisível; inputs do login sem `label` | `lang="pt-BR"`, `focus-visible:ring-2` nos componentes base, `aria-label` nos botões de ícone |
| 3.29 | `login-page.tsx:208-221, :40` | "Lembrar acesso" e "Esqueci minha senha" não fazem nada; login manda para `/dashboard` mas `/` manda para `/automations/health` | Remover os controles mortos; decidir a home |

---

## 4. Visual e UX (o que melhorar na tela)

Priorizado pelo que mais muda a percepção do painel com menos esforço.

### 4.1 Um só sistema visual
Hoje convivem dois estilos: 44 telas "quadradas" (`border-slate-200`, inputs `h-10` sem raio, botão primário `bg-slate-950`) e três telas "arredondadas" (Perfil, Guia do Bot e Login com `rounded-3xl`, `h-12 rounded-xl`, `bg-blue-600`, `h1 text-3xl`). Contei 7 raios diferentes em uso.
**Como ficaria:** manter a linguagem quadrada/industrial que já é maioria, com `rounded-md` só em badges e inputs; criar `Button`, `Input`, `Card`, `PageHeader` e `DataTable` em `components/ui` e usar em todas as telas (o `button.tsx` do shadcn existe e é importado **uma vez**). Aplicar primeiro em Perfil, Guia do Bot e Login.

### 4.2 Menu mais curto e com destinos de verdade
São 20 itens em 6 grupos. "Nova Task" é uma ação, "Guia do Bot" é documentação, "Perfil" já está no menu do usuário, Runners/Runner Config e Bots/Versões são duas telas da mesma coisa, e o rodapé diz "Produção" fixo até em homologação.
**Como ficaria:**
```
Operação      Health · Tasks · Erros · Logs
Automação     Automações · Agendamentos · Bots (aba Versões) · Repositórios
Máquinas      Runners (abas Config e Guia de instalação)
Configuração  Variáveis · Credenciais · Notificações · Integração (abas MCP/API)
Admin         Usuários · Perfis          ← só para quem tem permissão
```
Botão "+ Nova task" dentro de Tasks e "Executar agora" no card de cada automação (90% dos casos). "Ambiente" vindo do `/health`.

### 4.3 Feedback e confirmação iguais em todo lugar
19 páginas têm seu próprio `ToastState` (faixa colorida no topo, 8 s), enquanto existe o toast global; a parada forçada, a ação mais destrutiva do sistema, usa `window.confirm` nativo; há 8 modais de confirmação copiados.
**Como ficaria:** apagar os 19 toasts locais; um `ConfirmDialog` (`title`, `description`, `tone="danger"`, `isPending`) para tudo; parada forçada exige digitar o id da task.

### 4.4 Telas que mais precisam de redesenho
- **Nova Task** (1273 linhas): coluna única com repositório → automação → runner → JSON → credenciais. Fazer em 2 colunas com o resumo fixo à direita, JSON com validação inline e toggle "usar padrão da automação".
- **Dashboard** (1091 linhas): 4 cards e 4 abas de **tabelas**, nenhum gráfico. `recharts` só é usado no detalhe do runner, e lá as barras de sucesso e erro estão **na mesma cor** (sem `fill`). Colocar: barras empilhadas sucesso/erro por dia, linha de duração média e "top 5 automações com erro".
- **Detalhe da Task:** já ficou melhor hoje; o próximo passo é logs ocupando a largura e metadados numa coluna lateral.
- **Login:** 100 linhas de divs decorativos e texto de marketing num sistema interno; card `rounded-[34px]` com `h2 text-5xl`. Fundo escuro simples, logo, card compacto, botão na cor primária do app.
- **Health:** bom conceito; trocar o seletor `sm/md/lg` por "compacto/normal" persistido.

### 4.5 Tabelas, tipografia, cores
- Nenhuma tabela ordena por coluna; densidades diferentes (`py-2` a `py-4`); `StatusBadge` com `min-w-[132px]` alarga colunas. Um `DataTable` comum resolve.
- Fonte Inter vem do Google Fonts (falha sem internet: é painel interno) e a Geist instalada não é usada. Self-host uma delas.
- Sem tokens de cor: as cores de status estão em 4 arquivos diferentes; sem dark mode (pedido comum para equipe que fica com a tela aberta o dia todo). CSS vars `--color-success/danger/running/queued` e um `statusTone()` único deixam o dark mode a uma troca de valores.
- O mesmo erro aparece de 4 formas (banner vermelho, badge no menu, Health, dashboard). Nas telas de detalhe, ID e datas vêm antes do que importa.
- Estados vazios sem ação ("Nenhum token ativo."): ícone + frase + botão primário.

---

## 5. Qualidade de código (para facilitar tudo acima)

- **Front:** `formatDateTime` definido **27 vezes** (com variações), `ToastState` 19×, `ActionsDropdown` 4×, `ConfirmModal` 8×; 10 páginas com mais de 800 linhas (35.790 linhas em 20 telas). Criar `lib/format.ts` e `components/common/{confirm-dialog, actions-dropdown, form-field, info-item, page-header, data-table}`. Meta: nenhuma página acima de 400 linhas. `App.tsx` retorna `null` e não é usado; `README.md` ainda é o template do Vite.
- **Backend:** `worker_service.py` com 1151 linhas mistura auth, registro, claim, logs, credenciais e telemetria (separar em 3 services); parse de `runtime_parameters_json` repetido em 3 lugares; listas de status abertos repetidas em 4 lugares (centralizar em `task_rules`); rotas chamando método privado `_authenticate_runner`.
- **Worker:** três handlers quase idênticos em `execute_task`; kill de árvore em 3 lugares; detecção de HTTP por `"HTTP 404" in str(exc)` (dar `status_code` à exceção); código morto (`check_nssm`, `bootstrap.py` importa função que não existe, `_send_output_logs`, `WORKER_CONFIG_FILE`).
- **Testes que faltam (os mais importantes):** backend — `require_permission`, `/reveal`, `resolve_credential_for_runner`, registro como vetor de sequestro, `request_stop/force_stop/cancel`, scheduler com cron/timezone, nada roda contra SQL Server (os hints de lock nunca são exercitados); worker — `execute_task` ponta a ponta com API falsa, credenciais no payload, clone falho, `AsyncTaskLogSender` drenando; front — nenhum teste.
- Sem CI em nenhum dos três (sem `pip-audit`, `npm audit`, lint ou testes automáticos no push).

---

## 6. Roteiro sugerido

**Semana 1 — fechar o cofre (backend + worker, sem mexer no visual):**
1. Segredo de registro + re-registro exige token atual (1.1).
2. `resolve_credential` só para credenciais da task em execução (1.2).
3. `require_permission` em todos os routers + auditoria no `reveal` (1.3) e menu/rotas por permissão no front.
4. Mascarar `parameter_value` secreto, `source_url` sem token, bloquear `/parameters` no MCP (1.5).
5. Rate limit no login, senha mínima 10, rota de troca de senha, apagar `security.py` (2.1).
6. Worker: DPAPI CurrentUser + `icacls` no token (1.4); validar `entrypoint`/`requirements`/host do Git (1.6); masker com credenciais e limpeza de `tmp` na partida (2.3).

**Semana 2 — não dar erro:**
7. `UPDATE` condicional no watchdog e no `finish_task` (3.1).
8. Job Object + pidfile no worker (3.12); `schtasks ONLOGON` (3.13); clone em pasta temporária (3.14); pasta por `bot_id` (3.15).
9. `/health/live` e `/health/ready` (3.5); overview de runners em 3 queries e paginação nas listas (3.3, 3.4).
10. Front: `errorElement` + 404 + splash (3.22, 3.23), sidebar mobile (3.24), corrigir os 26 `set-state-in-effect` (3.25).

**Semana 3 — visual:**
11. `lib/format.ts` + componentes comuns + `ConfirmDialog` (5, 4.3).
12. Tokens de cor, fonte self-hosted, uma linguagem de raio aplicada em Perfil, Guia e Login (4.1, 4.5).
13. Menu novo (4.2); Dashboard com gráficos e Nova Task em 2 colunas (4.4).

**Depois:** refresh com rotação/revogação e tokens fora do `localStorage` (2.6, 2.7), chave Fernet separada com rotação (2.5), HTTPS na LAN (2.11), CI com lint + testes + `pip-audit`/`npm audit`, dark mode.
