# Regente: melhorias mapeadas depois da comparação com o Sync (04/12/2026)

Origem: treinamento "Sync na prática, Módulo 1" da T2C (26/11/2026, 34 slides), comparado com o código do Regente (backend, frontend e worker) e com medições no banco de produção em 04/12/2026.

Limites do levantamento
- O Sync foi avaliado só pelo deck. Ele pode ter recursos que os slides não mostram, e o protocolo interno entre o runner e o robô não aparece no material.
- Os achados de segurança foram conferidos por leitura de código e busca. Cada item deve ser reconfirmado antes de mexer.
- E-mail como canal de aviso foi descartado. Os alertas saem no painel e por webhook.
- Correção de uma afirmação anterior: o worker já guarda os tokens de acesso e de renovação criptografados com DPAPI (escopo da máquina). O que está em texto é o `runner_token`.

Esforço: B baixo, M médio, A alto.

## 0. Situação em 04/12/2026 (rodada de ajustes, tudo local, nada publicado)

Pronto e commitado só nos repositórios locais (backend, frontend e worker), com testes. A publicação fica para o fim, depois de revisar tudo junto.

| ID | O que ficou pronto | Observação |
|---|---|---|
| S0 | Alerta de senha sem credencial cadastrada pausa os agendamentos da automação; a retentativa não insiste | task de teste não pausa nada |
| S1 | Registro de máquina exige login de administrador | o instalador já fazia login antes; máquinas instaladas não se registram de novo |
| S2 | Entrypoint e requirements só com caminho relativo: validado no backend (criar e editar bot) e no worker (`resolve_inside`) | ler bot antigo não é validado; nenhum bot em produção tem caminho fora do padrão |
| D1 | Logs da task em lote: `POST /worker/tasks/{id}/logs/batch` e envio em lote no worker, com volta ao envio por linha se o backend for antigo | publicar o backend antes do worker; hora do robô respeitada |
| S4 (parte) | Limite de 10 senhas erradas em 10 min por IP + login (429) | revogação do refresh token ficou para depois (precisa de tabela) |
| S5 | `CREDENTIALS_ENCRYPTION_KEY` opcional para o cofre | sem a variável nada muda; com ela o valor novo usa a chave própria e o antigo continua legível |
| S6 (parte) | Cabeçalhos `nosniff` e `no-referrer`; comparação do token da máquina em tempo constante | sem X-Frame-Options e HSTS de propósito (Database Status é embutido) |
| S7 (parte) | Perfil "viewer" não altera dados nas rotas do painel; revelar segredo exige `credentials:reveal` (admin passa) e grava auditoria sem o valor | as 25 rotas restantes seguem sem permissão por módulo |
| P2 | Diagnóstico "Por que não rodou?": `GET /automations/{id}/diagnosis` e cartão na página da automação | só leitura; conferido contra o banco de produção em leitura (48 automações, 0 erros) |
| M2 (parte) | Tela congelada: o resumo do print de cada máquina é acompanhado em memória e a leitura traz `screen_frozen_seconds`; o painel avisa com 10 min ou mais | só detecta e avisa; sem migração; a contagem zera se a API reiniciar |
| — | Texto da automação sem máquina vinculada corrigido: ela não roda em nenhuma (o claim exige o vínculo) | |

Segunda rodada (04/12/2026, também só local)

| ID | O que ficou pronto | Observação |
|---|---|---|
| D2/D3 (parte) | Limpeza de prints de erro antigos (`task_errors.error_screenshot`): `GET /maintenance/screenshots/preview`, `POST /maintenance/screenshots/clear` (só administrador, com auditoria), `scripts/limpar_prints.py` (prévia por padrão, `--executar` limpa) e rotina de segundo plano | a rotina automática vem DESLIGADA: ligar com `MAINTENANCE_SCREENSHOT_RETENTION_DAYS=3` no processo dos workers. Tira só a imagem; o texto do erro fica. Lotes de 200, pausa, no máximo 5 lotes por hora no automático |
| P4 | Avisos por evento: gatilhos "Máquina offline" (5 min sem sinal de vida) e "Tela da máquina parada" (10 min com o print igual), um aviso por ocorrência, só com a regra no escopo "qualquer" (webhook; e-mail descartado) | entrega testada ponta a ponta; máquina em manutenção ou desabilitada não avisa |
| P7 | Botão "Exportar CSV" nas telas Tasks e Erros (linhas da tela, filtros respeitados; ponto e vírgula e acentos certos para o Excel) | a lista de Erros exporta a página atual (10 linhas) |

Cuidado ao ligar a limpeza de prints: a medição de tamanho no banco de produção não foi feita (ler as imagens para somar pesa no banco; a primeira tentativa não terminou em 5 minutos e foi encerrada). Rode a prévia, depois `limpar_prints.py --executar` fora do horário de pico, repetindo até zerar.

Reavaliado nesta rodada
- S3 (`runner_token` protegido) ficou de fora: o escopo de máquina do DPAPI quase não protege contra outro processo da própria máquina, e um worker antigo (rollback) não leria o formato novo, deixando a máquina sem autenticar. Fazer junto com rotação de token e restrição da pasta, testando numa máquina só.
- P3 (versão fixa): o bot já tem a versão fixada ("Release", `pinned_version_id`), que serve de rollback. Sobra só fixar por agendamento, que é opcional.
- M1 (Job Object), M3, M4, M5, P4, P5 a P7, S4 (revogação), S8 a S11: não feitos nesta rodada. M1 e M4 mexem em como todo robô é aberto e parado e pedem teste numa máquina; S4 (revogação), S8 e P4 pedem tabela nova ou migração.

---

## 1. Segurança

| ID | Melhoria | Gravidade | Esforço |
|---|---|---|---|
| S0 | Alerta de credencial sem credencial cadastrada (senha em Variáveis da automação, caso do SIGAM em 03/12): pausar o agendamento e não retentar. Hoje o backend só grava um aviso e a retentativa insiste, com risco de bloquear o usuário de serviço | Alta | B |
| S1 | Registro de máquina sem autenticação: exigir chave de registro, e para re-registrar um nome existente exigir o token atual ou aprovação no painel. Hoje quem registra o nome de uma máquina recebe token novo | Alta | B |
| S2 | Worker executa o `entrypoint` indicado pelo backend sem conferir que está dentro da pasta do robô; validar caminho, lista de hosts Git permitidos e checksum | Alta | B |
| S3 | `runner_token` em texto no arquivo de configuração da máquina: proteger com DPAPI e restringir a pasta (ACL) | Alta | B/M |
| S4 | Refresh token sem revogação (logout não invalida nada) e login sem limite de tentativas | Média | M |
| S5 | Chave que criptografa as credenciais derivada do segredo do JWT: separar, com rotação (MultiFernet) | Média | M |
| S6 | Tokens do painel em `localStorage` e ausência de headers de segurança (HSTS, nosniff) | Média | M |
| S7 | Permissões em 18 de 43 rotas (eram cerca de 5 em outubro): cobrir as 25 restantes, tratar "revelar segredo" como permissão própria e gravar auditoria completa (usuário, IP, item) | Média | M |
| S8 | Separar o banco do orquestrador do banco de negócio. Hoje as tabelas do Regente estão no mesmo banco de `tbl_Zconf_*`, `tbl_mm60` etc., o que mistura acesso, recursos e deadlocks. Usuário com o menor privilégio possível | Média | A |
| S9 | Token do Git (PAT) gravado em `.git/config` dos robôs: injetar só na hora do comando | Média | M |
| S10 | Tela para revogar ou girar o token de cada máquina (conferir se já existe) | Média | M |
| S11 | Robô com usuário dedicado de baixo privilégio e ambiente mínimo, como o Sync exige (usuário do Windows dedicado ao robô) | Média | M/A |

## 2. Desempenho

| ID | Melhoria | Medido | Esforço |
|---|---|---|---|
| D1 | Envio de logs em lote. Hoje cerca de 2 s por linha mantém a task "rodando": o Beholder trabalha 0,2 s e fica 16 s. Medir antes e depois; o ajuste anterior foi adiado por segurança | média de 69 s por execução, espera na fila: mediana 14 s, p90 21 s | M |
| D2 | Prints: menos frequentes, mais rápidos só quando alguém abre a máquina, fora do banco e com retenção de 3 dias (ver `regente-agente-manutencao-prints`) | cerca de 200 KB por máquina a cada 45 s | M |
| D3 | Retenção e limpeza de `task_logs` e anexos pelo agente de manutenção | 18 milhões de linhas, 896 MB | M |
| D4 | (Opcional) conexão contínua ou consulta longa para o worker acordar na hora. Ganho pequeno no volume atual | consulta a cada 10 a 15 s | M |

Referência de carga, últimos 7 dias do Regente: 6.547 execuções reais, 6.472 com sucesso, 72 falhas (1,1%), 124,7 h, em 2 máquinas (SRVPMW01RPA14 com 5.008 e SRVVM824 com 1.539). Sync na ALZ, pelo deck: 12.361 execuções, 90h36, 9 máquinas, 16 automações.

## 3. Produto (ideias vindas do Sync)

| ID | Melhoria | Hoje no Regente | Esforço |
|---|---|---|---|
| P1 | Itens por execução, com resultado de sucesso, erro de negócio (pede a área) e erro de aplicação (pede o técnico) | só dois contadores por task | M/A |
| P2 | Diagnóstico "Por que não rodou?" em seis perguntas: máquina online, agendamento ativo, fila, log, item, quando chamar suporte | peças soltas (motivo da espera, Health, logs) | B/M |
| P3 | Versão fixa no agendamento e rollback trocando a versão | agendamento sempre usa a versão ativa mais nova | B/M |
| P4 | Alertas de tempo (duração fora da média ± %), máquina offline e tela congelada, por painel e webhook | eventos só por status, retorno e credencial | M |
| P5 | Gatilhos de entrada: e-mail do Outlook ou arquivo do SharePoint dispara automação (já temos login Microsoft) | não existe | A |
| P6 | Fila de entrada de itens por Excel, JSON ou API | não existe; depende de P1 | A |
| P7 | Relatório de passos da execução e exportação para Excel | etapa atual e logs; nada exporta | B/M |

## 4. Máquina e worker (como o worker abre e controla o robô)

Como é hoje: o worker abre o robô com `subprocess.Popen` (console novo), lê só o stdout dele (linhas `MAESTRO {json}`) e, para parar, mata o processo. Por máquina há 1 worker, até 1 task foreground e várias em segundo plano. O Sync organiza por sessão do Windows: um usuário do launcher por sessão (portas 8400 a 8405, até 6 por máquina), cada uma com fila, agendamentos e usuário do Windows dedicados.

| ID | Melhoria | Motivo | Esforço |
|---|---|---|---|
| M1 | Job Object para matar a árvore de processos do robô e limpar órfãos na partida | em 02/12 a SRVVM824 tinha janela de console órfã do `BOT_COMPLETAR_API_FOB`; não há Job Object no código | M |
| M2 | Detectar tela congelada e sessão bloqueada (print que não muda + task sem saída). Ações em etapas: avisar, destravar o robô, reiniciar o worker e, só com opção ligada por máquina, reiniciar o Windows | SRVVM824 ficou congelada por mais de 1 hora com o sinal de vida normal | M |
| M3 | Checagem da sessão antes de executar: resolução e escala de tela (o Sync fixa 1920 × 1080), sessão desbloqueada, login automático. Falhar cedo com mensagem clara | robôs por imagem dependem de coordenadas | B/M |
| M4 | Parada graciosa: sinal que o Maestro lê, para o robô fechar a sessão do SAP ou do Citrix, em vez de só matar | evita sessão presa no sistema de destino | M |
| M5 | Várias sessões do Windows por máquina para rodar foreground em paralelo. Só vale em Windows Server com licença de sessões; as máquinas vistas usam Windows 10 e 11 | hoje 1 foreground por máquina | A, condicional |

## 5. Pendências operacionais

- Atualizar o servidor Linux (código novo do agendador, marca de teste e Health) e reiniciar os serviços.
- SRVVM824 em manutenção até a TI resolver; AUTO_COMPLETAR_API_FOB e AUTO_LIMITE_CREDITO_PROG_DIARIA estão vinculadas temporariamente à SRVPMW01RPA14 (vínculos 151 e 152); AUTO_APROVACAO_PEDIDOS_DIARIO continua só na SRVVM824 e a execução de 04/12 espera máquina desde as 05:30.
- Agendamento "Limite de credito - a cada 30 minutos" está pausado depois do erro de senha do SIGAM de 03/12. Reativar quando a senha estiver confirmada e, de preferência, depois de S0.
- Linux sem Node 20 (aviso) e MCP do orkaflow dando timeout ao abrir (troca do `npx` por `node` direto já feita no `.claude.json`).

## 6. Ordem sugerida

1. S0, S1 e S2: os três mais graves e baratos.
2. D1 (com medição) e S3.
3. M1 e M2, que respondem ao travamento da SRVVM824, com P4 para o aviso.
4. P2 e P3: ganho rápido de operação.
5. S4 a S7, depois D2 e D3 (agente de manutenção).
6. P1, S8 e o restante.

## 7. Já feito nesta fase (para contexto)

Tasks de teste/desenvolvimento (`is_test`), rótulos do Health, correção do agendador contra reposição de meses atrasados, tela Atualizações, login Microsoft, desbloqueio de credenciais e Liberar acesso, carga por hora, Database Status, e a troca do conector do MCP.

---

## Pendências anotadas em 06/12/2026 (para corrigir depois)

### S12 — Token do Azure DevOps em texto nas mensagens de erro das tasks
- **Achado:** quando o worker falha ao clonar o repositório de um bot, a mensagem de erro da task ("Falha ao clonar repositório https://usuario:TOKEN@dev.azure.com/...") guarda o endereço com o token (PAT) em texto. Vistos nas tasks 21679 (FOB MDF-e, 27/06) e 42749 (Log One, 21/10); pode haver outras com o mesmo erro.
- **Risco:** quem puder ver essas tasks (tela de Tasks, Erros, API, exportar CSV) vê o token.
- **Para corrigir:**
  1. Tharles: revogar no Azure DevOps os tokens que aparecem nessas mensagens (e gerar novos se algum repositório ainda depender deles).
  2. Worker: mascarar `://usuario:token@` antes de montar a mensagem de erro/log (bot_installer e task_executor).
  3. Backend: mascarar o mesmo padrão ao gravar `final_message`, logs e erros de task (rede de segurança para worker antigo).
  4. Limpar as mensagens antigas já gravadas (UPDATE em lotes pequenos, só onde houver `://...:...@dev.azure.com`; validar o SQL no dialeto do SQL Server antes de publicar).
- **Esforço:** pequeno (cerca de 1 a 2 h), sem migração. Publicar backend antes do worker.

---

## Rodada de 07/12/2026 (só local, nada publicado)

| ID | Situação | Observação |
|---|---|---|
| S12 | Feito | `app/core/text_masking.py` mascara `://usuario:token@` ao gravar `tasks.final_message`, `task_logs.message` e `task_errors.message/stacktrace` (cobre qualquer caminho, inclusive worker antigo). O worker também mascara a mensagem e o traceback antes de enviar. `scripts/mascarar_tokens_antigos.py` limpa as mensagens antigas (prévia por padrão; `--executar`). Mascarar não invalida o token: **revogar no Azure DevOps** os tokens já vistos |
| D3 | Feito, desligado | Retenção de `task_logs`: `GET /maintenance/task-logs/preview`, `POST /maintenance/task-logs/purge` (administrador, auditoria), `scripts/limpar_logs_antigos.py` e rotina em segundo plano DESLIGADA (`MAINTENANCE_TASK_LOGS_RETENTION_DAYS`, mínimo 30). Anda 5 tasks por lote e apaga por `task_id` (indexado). Não tem volta |
| S10 | Sem mudança | Não existe rota de girar token. Desabilitar a máquina já bloqueia o acesso; girar exige o worker receber o token novo (mesmo risco do S3). Hoje o caminho é registrar a máquina de novo como administrador |
| M3 | Parcial já existente | A checagem de sessão bloqueada já existe no worker (`BLOCK_FOREGROUND_WHEN_SESSION_LOCKED`, desligada). Falta resolução e escala de tela, que pedem uma configuração por robô |
| S9 | Adiado | Mexe em todos os comandos de Git da instalação e depende de autenticar de verdade no Azure DevOps: testar numa máquina antes |
| S7 | Adiado | Exigir permissão por módulo nas 25 rotas pode trancar operadores para fora do painel: antes precisa ver quais permissões cada perfil tem em produção |

Ajustes de 06/12 e 07/12 que mudam textos acima: tela parada agora é 15 minutos (não 10); a limpeza de prints usa lotes de 50 (não 200), com pausa de 1 s e até 20 lotes por hora no automático; aviso de máquina offline não repete depois de 6 h; a tela Runners não mostra o print de máquina offline.

### M1 — Job Object (07/12/2026, só local)
- **Feito no worker:** `app/runtime/robot_guard.py`. Cada robô entra num Job Object do Windows logo depois do `Popen`; na parada remota, no timeout e na inatividade o worker derruba o job (pega até os netos órfãos que o `taskkill /T` não acha) e o `taskkill /T` de sempre continua como reforço. O PID de cada robô vai para `RUNTIME_DIR\robots.json`; na partida o worker encerra os robôs de uma execução anterior que ainda estão vivos (mesmo PID e mesma hora de criação).
- **O que não muda:** robô que termina sozinho não é tocado; o job não tem "matar ao fechar", então reiniciar o worker não derruba robô por causa dele; qualquer falha do guarda é engolida e o worker volta ao comportamento antigo.
- **Testado com processos reais** (neto órfão que o `taskkill /T` não derruba e o job derruba). **Falta testar numa máquina** (SRVVM824 primeiro): parar uma task pelo painel e ver se a janela de console do robô fecha. Janela mínima de corrida: processos que o robô abrir nos milissegundos entre o `Popen` e a entrada no job escapam do job.
- **Publicar:** só worker (nos dois repositórios), sem mudança de backend.

## M2 — Recuperação automática de máquina travada (07/12/2026, worker, só local)

- Novo `app/runtime/auto_recovery.py`. **Desligado por padrão**: cria `config/auto_recovery.json` com `enabled=false` e `restart_windows=false`.
- O worker mede localmente há quanto tempo o print não muda (hash do print que já tira durante a task). Sem print recente (nos últimos 120 s) não afirma nada, e intervalo entre tasks zera a contagem.
- Só reinicia o Windows com as duas opções ligadas, tela igual por `frozen_minutes` (mínimo 15, padrão 30), no máximo `max_restarts_per_day` (1) e `cooldown_hours` (6) entre reinícios. Avisa o painel (evento `auto_restart`) antes e dá 120 s de carência (`shutdown /a` cancela). Grava o estado antes de reiniciar para não repetir em laço.
- Não existe etapa "reiniciar o worker": não destrava a sessão do Windows; o robô travado já cai pelo limite de inatividade e pelo Job Object (M1).
- Nunca levanta exceção no laço principal; não muda nada para as 38 automações com a opção desligada.
- Testes: `tests/test_auto_recovery.py` (13). Suíte do worker: 146 OK.
- Antes de publicar: ligar numa máquina de teste, simular tela igual e conferir o aviso e o cancelamento.

## M4 — Parada graciosa (07/12/2026, worker + Maestro, só local)

- Quando o painel pede parada, o worker cria o arquivo `task_<id>.stop` (variável `ORKAFLOW_STOP_FILE` no robô) e espera até 20 s o robô sair sozinho; depois mata como sempre (Job Object + taskkill).
- No robô: `maestro.stop_requested` (nova, Maestro 1.1.0). Ex.: `if maestro.stop_requested: fechar_sessao_sap(); break`.
- Não muda nada para o que existe: robô antigo (sem Maestro) é encerrado na hora, como hoje; robô Maestro que não consulta a propriedade só leva a carência de até 20 s ao ser parado. "Parar à força" (`forced_stop`), timeout e inatividade não esperam.
- Testes: `tests/test_graceful_stop.py` (9). Suíte do worker: 155 OK.
- Os venvs dos bots recebem o Maestro 1.1.0 pelo mecanismo de instalação já existente (cópia do pacote); conferir numa máquina antes de publicar.

## M3 — Checagem de tela antes de task foreground (07/12/2026, worker, só local)

- Novo `app/runtime/screen_check.py` + gancho em `task_executor` (só foreground). A sessão bloqueada já era avisada; faltavam resolução e escala.
- Sem configuração nenhuma: só registra no log da task "Tela da máquina: 1920x1080, escala 100%". Não avisa e não bloqueia, então as 38 automações seguem como estão.
- `config/screen_requirements.json` (criado vazio na primeira leitura, fora do git): `expected_width`, `expected_height`, `expected_scale_percent` (null = não confere) e `block`. Divergência gera aviso no log da task e evento `foreground_session_warning` (motivo `screen_mismatch`); com `block=true` a task falha cedo com mensagem clara.
- Falha técnica na leitura nunca acusa problema nem derruba a task.
- Testes: `tests/test_screen_check.py` (12).
- Antes de publicar: conferir a leitura real nas máquinas (escala vem do Windows) e só então declarar o esperado por máquina.

## S4 (revogação) — logout passa a invalidar o refresh token (07/12/2026, backend + front, só local)

- Refresh token novo leva um `jti`. Tabela nova `revoked_tokens` (migração `e4a6b8c0d2f3`, só cria tabela; nada existente muda). `POST /auth/logout` aceita `refresh_token` opcional no corpo e o revoga; `POST /auth/refresh` devolve 401 "Sessão encerrada" para token revogado. Linhas vencidas são apagadas em lote pequeno a cada logout.
- Só aquela sessão é encerrada (outros navegadores/aparelhos seguem). O access token continua valendo até expirar (curta duração).
- Compatível: logout sem corpo (cliente antigo) continua como antes; tokens emitidos antes do deploy não têm `jti` e valem até vencer; tabela ausente ou erro no banco **não derruba** login nem refresh (falha aberta, vai para o log).
- Front: o menu do usuário manda o refresh token no logout.
- Testes: `tests/test_token_revocation.py` (7). Backend 486 OK; build do front OK.
- **Ordem de publicação:** rodar a migração antes (ou junto) do backend; depois o front. Se o front sair antes do backend, o campo extra é ignorado pelo servidor antigo.

## S7 (resto), S9 e S10 — rodada de 07/12/2026

**S7 feito em modo observação (backend, só local).** As rotas de automações, bots, versões, máquinas, agendamentos, tasks, repositórios, dashboard e logs/erros de task passam por um guard de módulo (`tasks:view`, `bots:edit`...).
- Só vale para usuário **com perfil**; admin e usuário sem perfil seguem pelo papel, como hoje. Rota fora do mapa não é tocada; erro do próprio guard nunca derruba a requisição.
- Chave `ENFORCE_MODULE_PERMISSIONS` desligada por padrão: nada é barrado, cada falta é só registrada. `GET /permissions/observed-denials` (admin) mostra quem seria barrado e em quê (memória do processo, zera ao reiniciar).
- Para ligar: publicar, deixar alguns dias, ajustar os perfis conforme a lista e só então `ENFORCE_MODULE_PERMISSIONS=true` (reverter = desligar a chave).
- Testes: `tests/test_module_permissions.py` (8). Backend: suíte completa OK.

**S10 (girar token da máquina): não feito.** O desenho seguro existe (token novo pendente, entregue no heartbeat, promovido quando a máquina o usa, o antigo vale até lá), mas exige o worker gravar o token novo no arquivo de configuração e reiniciar, em todas as máquinas. Sem uma máquina de teste, um erro nessa gravação deixaria a máquina sem autenticar. Hoje o caminho continua sendo re-registrar a máquina (já gera token novo) ou desabilitá-la.

**S9 (token do Git fora do `.git/config`): não feito.** O clone usa a URL com o token (`--recursive`, então submódulos também) e todos os comandos seguintes dependem dela (`fetch`, `set-url`). Trocar por cabeçalho de autenticação por comando só se valida contra o Azure DevOps real; testar numa máquina antes. A mitigação do S12 (mascarar nas mensagens) já está feita.

## P1 — Itens por execução (07/12/2026, backend + Maestro + worker + front, só local)

- Robô: `maestro.item(ref, status, mensagem)` (Maestro 1.2.0), com status `success`, `business_error` (a área resolve) ou `system_error` (o técnico resolve). Não substitui os contadores de `success(items_processed=...)`.
- Worker: junta os itens (até 5000 por task), manda ao backend em lotes de 100 e o resto ao fim da task (também quando é parada ou erro). Se o envio falhar, recua 30 s e tenta de novo no fim; nunca derruba a task. Os itens não entram no log da task.
- Backend: tabela nova `task_items` (migração `f5b7c9d1e3a4`, só cria tabela), `POST /worker/tasks/{id}/items` e `GET /tasks/{id}/items` (resumo por resultado, filtro por status). Tabela ausente = lista vazia, a tela de detalhe não quebra.
- Front: seção "Itens processados" no detalhe da task (filtros Todos/Sucesso/Erro de negócio/Erro de aplicação); some se a task não tem itens ou o backend é antigo.
- Compatível: robô sem `maestro.item`, worker antigo e backend antigo seguem como antes. Testes: backend 6 novos (suíte 500 OK), worker 8 novos (suíte 175 OK), build do front OK (tela não conferida no navegador).
- Ordem ao publicar: backend com a migração, depois front; o worker pode ir depois (worker novo contra backend sem a rota só registra aviso).
- Falta: expor `maestro.item` no guia "como fazer" do Maestro para quem cria robôs.

## P3 — Versão fixa por agendamento (07/12/2026): não feito, por um motivo técnico

- O que já existe e cobre o rollback: a versão fixada do bot ("Release", `bots.pinned_version_id`) vale para agendamentos, tasks manuais e gatilhos, e o worker sincroniza essa mesma versão.
- Por que a fixação **por agendamento** não entra: cada máquina guarda **uma** versão de cada bot (o `bots_registry.json` tem um `bot_version_id` por bot, e `_resolve_bot_for_task` só acha o bot nessa versão). Se um agendamento fixasse uma versão diferente da instalada, a task sairia rotulada com a versão antiga mas executaria o código instalado, o que é pior que não ter o recurso.
- O que seria preciso: o worker instalar várias versões do mesmo bot lado a lado (pasta por versão) e escolher pela versão da task. Mexe na instalação de todos os bots; só vale com teste numa máquina e se aparecer um caso real (dois agendamentos do mesmo bot com versões diferentes).

## P4 (resto) — Alerta de duração fora do normal (07/12/2026, backend + front, só local)

- Novo gatilho de evento "Duração fora do normal" (`duration_anomaly`): quando uma task termina **com sucesso**, compara a duração com a média das últimas 10 execuções com sucesso da mesma automação (só as anteriores, fora de tasks de teste; precisa de pelo menos 5). Configuração: variação mínima em % (10 a 1000, padrão 50) e sentido (mais lenta, mais rápida ou qualquer; padrão mais lenta).
- Entrega pelos canais de sempre (webhook; e-mail continua descartado). Variáveis novas: `duracao_min`, `media_min`, `variacao_pct`; o texto de `erro` já vem pronto ("40.0 min contra média de 20.0 (+100%, base de 6 execuções)").
- Não muda nada existente: só dispara com regra criada para esse gatilho; sem histórico suficiente não avisa. Sem migração (usa as colunas que já existem). Consulta compilada para SQL Server conferida em teste.
- Front: campos de sentido e percentual no formulário de evento e resumo na lista.
- Testes: `tests/test_duration_alert.py` (11). Backend 511 OK; build do front OK (tela não conferida no navegador).
- Com isso o P4 fica completo (máquina offline, tela parada e duração).

## D2 (resto) — Print da máquina sem regravar imagem repetida (07/12/2026, backend, só local)

- O que mudou: quando o print que chega é idêntico ao último que a API gravou (tela parada ou robô esperando, o caso comum), o backend só avança `last_screenshot_at` e **não regrava** o blob de ~200 KB. Imagem nova, primeira vez e reinício da API gravam como sempre. O resumo só é marcado como "já gravado" depois do commit: falha no banco não faz a próxima tentativa ser pulada.
- Efeito: menos escrita no Azure SQL por máquina com tarefa ativa; nenhuma mudança visível na tela, na detecção de tela parada ou no worker. Testes: 4 novos em `tests/test_screen_watch.py`; backend 518 OK.
- Já existia: o print da máquina é **uma** linha por máquina (sobrescrita, não cresce), só sai do banco quando alguém abre a tela (`deferred`), o worker só tira print com task ativa, e a limpeza de prints de erro antigos (retenção de 3 dias) está pronta e desligada.
- Não feito, depende de decisão: (1) intervalo do print (10 s hoje): subir para 20 a 30 s deixa a tela ao vivo menos fresca; (2) "mais rápido só quando alguém abre a máquina" exige o backend avisar o worker (coluna nova ou memória compartilhada entre instâncias) e mudar o laço de prints do worker em todas as máquinas; (3) "fora do banco" (disco/armazenamento) exige armazenamento compartilhado entre instâncias da API. O ganho já obtido acima cobre o custo principal.

## D4 — Worker acordar na hora (07/12/2026): primeira análise (substituída: feito depois como opt-in, ver a seção D4 mais abaixo)

- Consulta longa (o backend segura o pedido do worker até aparecer task) tem custo real no desenho atual: as rotas são síncronas e cada pedido seguro ocupa uma thread do servidor **e** uma conexão do banco (a sessão do `get_db` fica aberta durante a espera). Com 38 máquinas isso consumiria o pool de conexões e as threads que o painel e os próprios workers usam: o risco é pior que o ganho (média de 5 s a menos na espera da primeira task).
- Conexão contínua (WebSocket) exigiria infraestrutura nova no Azure e reescrever o laço de todos os workers.
- Alavanca que já existe e não pede código: `polling_interval` por máquina (mínimo 5 s, mexe pela tela da máquina ou `PUT` da config; o worker aplica na próxima sincronização). Hoje é 10 a 15 s. Baixar para 5 s nas máquinas de fila crítica dobra a frequência de consultas dessas máquinas (cada consulta é leve) e entrega quase o mesmo efeito. Sugestão: testar numa máquina e medir a espera na fila antes de estender.

## S11 — Robô com usuário dedicado de baixo privilégio (07/12/2026): não feito, de propósito

- Não cabe no modelo foreground: o robô com foco de tela (SAP GUI, Citrix, imagem) só enxerga a área de trabalho do usuário logado na máquina. Abrir o robô com outro usuário do Windows (`CreateProcessWithLogonW`) o joga numa sessão sem a tela interativa, e todos os robôs por imagem passam a falhar. Só seria viável para robôs em segundo plano, e exigiria criar o usuário, guardar a credencial dele em cada máquina e ajustar permissões de pasta e de Git/Python por máquina, testando numa máquina de cada vez.
- "Ambiente mínimo": o ambiente do worker não carrega segredo (o token da máquina fica em arquivo de configuração, não em variável), então limpar variáveis não protege nada e arrisca tirar `PATH`, `USERPROFILE` e outras que os robôs usam.
- A exposição real é outra: o robô roda como o mesmo usuário do worker e pode ler a pasta de configuração com o token da máquina. Isso se resolve junto com o S3 (token protegido e pasta restrita), testando numa máquina só.

## S8 — Separar o banco do Regente do banco de negócio (07/12/2026): preparado, a troca é com o administrador do banco

O que foi conferido no código: a aplicação **só mexe nas tabelas dos próprios modelos** (44 tabelas, mais `alembic_version`); nenhuma tabela de negócio (`tbl_*`) é lida ou gravada por ela. Logo, mudar para um banco próprio é só trocar a conexão (`DB_*` do ambiente) e copiar os dados. Não há mudança de código.

Entregue agora (nada executa no banco): `scripts/sql_menor_privilegio.py` imprime o T-SQL do usuário de menor privilégio da aplicação (`SELECT/INSERT/UPDATE/DELETE` só nas tabelas do Regente, `SELECT` em `alembic_version`, `VIEW DATABASE STATE` para a tela de status; sem DDL, sem `db_owner`/`db_datareader`). Lista tirada dos modelos, nome de usuário validado. Testes: `tests/test_sql_menor_privilegio.py` (3).

Roteiro da troca (a fazer fora do horário de uso, com o usuário avisado; **nada disso foi feito**):
1. Criar o banco novo no mesmo servidor Azure SQL (ou outro) e dois usuários: o da aplicação (script acima) e um só de deploy para o Alembic.
2. Rodar `alembic upgrade head` no banco novo com o usuário de deploy.
3. Parar o orquestrador, copiar os dados das 44 tabelas (ordem de chaves estrangeiras; `INSERT ... SELECT` entre bancos do mesmo servidor ou BCP/Data Factory), conferir contagens tabela a tabela. Senhas do cofre continuam legíveis porque a chave de cifra é a mesma (`CREDENTIALS_ENCRYPTION_KEY`/`JWT_SECRET_KEY`).
4. Trocar `DB_*` no Azure (e no Linux) para o banco novo e subir. O banco antigo fica intacto como volta: reverter é trocar a conexão de volta.
5. Só depois de alguns dias estáveis, apagar as tabelas do Regente do banco de negócio.
- Atenção: os pools do Azure e do Linux apontam para o mesmo banco hoje; trocar um sem o outro faz dois "Regentes" com dados diferentes. Trocar os dois juntos, com tudo parado.

## M5 — Foreground paralelo por sessão do Windows (07/12/2026): pronto, desligado por padrão

Hoje a máquina (host) aceita **um** robô foreground por vez. Em Windows Server com sessões RDP simultâneas licenciadas, dá para rodar um robô por sessão. Duas chaves, ambas **desligadas**; ligadas, mudam só o que está descrito aqui.

- **Backend** (`FOREGROUND_PER_SESSION=true` no ambiente): `capacity_service.foreground_group_key` e `dispatch_service._build_host_groups` passam a contar o foreground por `host|usuário do Windows` (`os_user`, informado pelo heartbeat do worker). Runner sem `os_user` conhecido continua agrupado só pelo host (comportamento de sempre). Desligada, nada muda.
- **Worker** (`config/session_isolation.json` com `"enabled": true`): a limpeza de processos (`cleanup.kill_image`) deixa de usar `taskkill /IM` (que atinge o processo de **todas** as sessões) e encerra só processos do mesmo usuário Windows do worker, com os filhos (`kill_image_in_my_session`, via psutil). O arquivo é criado desligado na primeira leitura; valor que não seja `true` (ou arquivo quebrado) = desligado.
- **Como usar**: um worker por sessão, cada um registrado como runner próprio, com `os_user` diferente. Ligar a chave do worker **antes** do backend nessas máquinas, senão a limpeza de um worker derruba o robô da outra sessão.
- Máquinas vistas: SRVVM824 (10.0.17763, rpa.kairos01) e SRVPMW01RPA14 (10.0.26100, rpaalz.crm02). Só vale onde a licença de RDP simultâneo existir.
- **Não validado** em máquina com várias sessões. Testes: `tests/test_foreground_per_session.py` (backend, 5) e `tests/test_session_isolation.py` (worker, 8; nenhum encerra processo real). Suítes: backend 526 OK, worker 183 OK.

## P6 — Fila de entrada de itens por automação (07/12/2026): pronta (API + Maestro 1.3.0); o P5 foi feito depois (ver seção P5)

**P6 (feito).** Alguém (API, MCP, script) coloca itens na fila da automação; ao iniciar, cada task reserva até 200 e o robô lê com `maestro.queue`; o resultado de cada item volta com o `maestro.item(ref, status)` que já existia (P1).
- Tabela nova `queue_items` (migração `a6c8e0f2b4d6`, depois da `f5b7c9d1e3a4`; rodar junto do deploy do backend). Situações: `pending`, `processing`, `success`, `business_error`, `system_error`, `canceled`.
- Painel/API: `POST /automations/{id}/queue` (até 1000 itens `{ref, payload}` por chamada; `ref` repetido entre pendentes e em andamento é ignorado; 20 mil pendentes por automação; payload até 20 KB), `GET` (lista e contagem), `DELETE /{item}` (pendente vira `canceled`), `POST /{item}/retry`. Usa as permissões da automação.
- Worker: ao montar o ambiente chama `POST /worker/tasks/{id}/queue/claim`; havendo itens, grava `task_{id}_queue.json` e define `ORKAFLOW_QUEUE_FILE`. Sem fila, com backend antigo (404) ou com erro: segue exatamente como antes (falha aberta).
- Fechamento: o `maestro.item` reportado fecha o item da fila reservado pela task. Item não reportado: task com sucesso → `system_error` ("terminou sem reportar", dá para recolocar); task com erro, timeout ou parada → volta a `pending`, até 3 tentativas, depois `system_error`. Tasks encerradas por outro caminho (parada manual, watchdog) têm os itens liberados na próxima reserva da automação.
- A fila **não cria task**: quem dispara continua sendo agendamento, gatilho ou `POST /tasks`. Automação sem itens na fila não muda em nada.
- Fora desta entrega: importar Excel/CSV (hoje o cliente converte para JSON), tela no painel, e reserva por tamanho de lote por automação. Nada disso foi validado com um robô real: testar numa automação de teste antes de publicar o worker.
- Testes: `tests/test_queue.py` (backend, 12, inclui compilação para SQL Server) e `tests/test_queue_items.py` (worker, 5). Suítes: backend 538 OK, worker 188 OK.

**P5 (análise de 07/12; feito em 08/12 no desenho de permissão de aplicativo, ver seção P5).** Ler e-mail do Outlook ou arquivo do SharePoint exige permissão de **aplicativo** no Microsoft Graph (por exemplo `Mail.Read` e `Sites.Read.All` ou `Files.Read.All`) com consentimento de administrador, e um segredo ou certificado do aplicativo guardado no servidor. O login Microsoft que temos (SSO) é só de usuário e não dá isso. Sem a TI liberar e sem uma caixa de teste, não há como construir nem testar com segurança. Quando a TI entregar: (1) aplicativo com a permissão mínima, restrita à caixa ou ao site necessário; (2) segredo no ambiente do servidor; (3) um verificador em segundo plano que, ao achar mensagem/arquivo novo, chama o mesmo `enqueue` do P6 e cria a task. O P6 já é a metade de dentro desse caminho.

## S3 — Token da máquina protegido no `runner.json` (07/12/2026): pronto, desligado por padrão

- **O que faz:** com `{"enabled": true}` em `config/protect_token.json` (criado desligado na primeira gravação do `runner.json`), o worker grava o `runner_token` como `dpapi:<base64>`, com a mesma proteção do `auth.json` (vinculada à máquina). O arquivo copiado, enviado por engano ou guardado em backup deixa de servir em outra máquina. Código: `app/core/token_protection.py`, ligado em `RunnerData` (leitura) e `save_model` (gravação).
- **Compatibilidade:** a leitura entende texto puro e `dpapi:` sempre, com a chave ligada ou não. Desligada, nada muda no arquivo. Ligar a chave protege na próxima gravação do arquivo (o worker grava ao iniciar, depois do sync de bots); desligar regrava em texto. Se a proteção falhar, grava em texto e segue (nunca deixa a máquina sem autenticar). Só o `runner.json` é afetado.
- **Se o token protegido não abrir** (Windows reinstalado, arquivo levado para outra máquina) o worker não inicia e diz o motivo; caminho: desligar a chave e colocar o token em texto, ou registrar a máquina de novo.
- **Rollback de versão:** um worker anterior a este **não lê** o formato protegido. Antes de voltar a versão numa máquina, desligue a chave e espere a regravação (reinicie o worker uma vez) para o arquivo voltar a texto.
- **Limites (honestos):** não protege contra quem roda como a mesma máquina: os próprios robôs e administrador local abrem o token (a proteção é da máquina, não do usuário). Também **não** foi feita a restrição de pasta (ACL): os robôs rodam como o mesmo usuário do worker (bloquear a eles bloquearia o worker) e, nas máquinas com várias sessões (M5), outros usuários precisam da pasta. O ganho real é o arquivo não vazar em texto.
- **Como ligar:** uma máquina por vez, começando por uma de teste: criar/editar `C:\OrkaFlow\config\protect_token.json` com `"enabled": true`, reiniciar o worker, conferir que `runner.json` mostra `dpapi:` e que a máquina segue online e executando.
- Testes: `tests/test_token_protection.py` (7, incluindo DPAPI real em memória). Worker: 195 OK. Nada foi ligado em máquina real.

## Tela da fila de entrada (P6, parte do painel) — 07/12/2026

- Rota `/automations/:id/queue`, aberta pelo botão **Fila de entrada** no cabeçalho da automação. Mostra a contagem por situação (filtros), a tabela de itens (situação, referência, dados, execução ligada, tentativas, mensagem) com **Retirar** (pendente) e **Recolocar** (erro ou cancelado), e atualiza sozinha a cada 10 s.
- **Adicionar itens:** colar uma referência por linha, CSV com cabeçalho (coluna `ref`, ou a primeira; as outras viram os dados do item; separador `;` ou `,`), ou JSON (`[{"ref": "...", "payload": {...}}]`); também carrega arquivo CSV/JSON/TXT de até 5 MB. Envia em blocos de 1000 (limite do backend); mostra quantos entraram e quantos foram ignorados por já estarem pendentes. Excel (`.xlsx`) não é lido: salvar como CSV.
- Código: `src/pages/automations/automation-queue-page.tsx`, `src/lib/queue-input.ts` (leitor), `src/services/api/queue.ts`. Tipos e lint limpos; o leitor foi executado com casos de linha, CSV (com aspas), JSON e erros. **Não foi aberta no navegador contra a API** (sem backend de desenvolvimento pronto): conferir a tela na primeira vez que o backend com a fila estiver no ar.

## D1 — Medição de antes (07/12/2026): linha de base registrada; a medição de depois fica para após a publicação

O envio de logs em lote já está no código (backend e worker, commitados). Falta só provar o ganho, e isso só dá depois de publicar. Linha de base de hoje (produção, worker ainda no envio linha a linha), lida de `GET /tasks` (`execution_duration_seconds`) e do texto "Duração" que o próprio robô grava:

| Automação | Trabalho real do robô | Task inteira (início a fim) | Execuções |
|---|---|---|---|
| Insumos – vigia da fila (49) | 0,2 a 2,0 s | 21 a 24 s (média 21,8 s) | 5 |
| Insumos – busca no Salesforce (44) | 2,0 a 2,1 s | 21 a 24 s (média 22,3 s) | 3 |

Ou seja, cerca de **19 a 22 s por execução são fora do trabalho do robô**. Nos logs da task 88453 se vê o motivo: o robô terminou às 11:42:26, mas as linhas dele chegaram ao backend entre 11:42:33 e 11:42:55, uma a cada 2 a 3 s, e a task só fechou às 11:42:35. O worker manda cada linha numa chamada própria e o robô espera esse envio para fechar.

**Como medir depois** (mesma conta, mesmas automações, dois dias de dados após o worker novo): para cada task, `execution_duration_seconds` menos o "Duração" do robô na `final_message`; comparar a média com 21,8 s e 22,3 s. Esperado: queda grande (a meta é a task ficar perto de 5 a 8 s para esses robôs curtos); se não cair, o gargalo é outro (clone/sincronização de bot, criação do ambiente) e o D1 sozinho não resolve. Publicar o backend **antes** do worker (o worker volta ao envio por linha se o backend for antigo). Máquina a máquina, SRVVM824 primeiro, e medir já nela.

## D3 (resto) — Retenção de anexos das tasks (07/12/2026): pronto, desligado por padrão

Os logs de task já tinham limpeza (seção anterior). Faltavam os **anexos** (`task_attachments`: arquivos que o robô guarda com `maestro.attach`, até 5 MB cada, 10 por task, dentro do banco).
- `GET /maintenance/attachments/preview?days=` (quantos arquivos e quantos MB seriam apagados; só conta) e `POST /maintenance/attachments/purge?days=&max_batches=` (só administrador, com auditoria). Mínimo de 30 dias. Apaga só o arquivo de tasks **terminadas** há mais que isso: a task, o erro e os logs ficam; task em andamento nunca é tocada. Não tem volta.
- `scripts/limpar_anexos_antigos.py` (prévia por padrão; `--executar` apaga; `--lotes` até 50).
- Rotina de segundo plano no watchdog, **desligada**: ligar com `MAINTENANCE_ATTACHMENTS_RETENTION_DAYS=60` (por exemplo) no processo dos workers. De hora em hora, no máximo 10 lotes de 20 arquivos, um commit por lote, com pausa; erro da rotina nunca derruba o ciclo do watchdog.
- Sem migração. Testes: `tests/test_maintenance_attachments.py` (5, com compilação para SQL Server). Backend: 543 OK.
- Antes de ligar a rotina em produção: rodar a prévia e confirmar com a área que ninguém precisa de planilhas/PDFs com mais de N dias (o anexo é o único lugar onde ficam).

## P7 — Relatório de passos da execução e exportação para Excel (07/12/2026): pronto

- **Passos sem tabela nova:** o Maestro já grava no log da task "Etapa 2 de 4: texto" a cada `maestro.step`. `GET /tasks/{id}/steps` lê esses logs e devolve número, texto, início, fim e duração de cada passo (o fim é o início do próximo; o último vai até o fim da task). Task sem `maestro.step` devolve lista vazia. Limite honesto: o horário é o do log (chegada no servidor), pode diferir do robô em alguns segundos (o lote de logs do D1 aproxima), e os passos somem quando a retenção de logs apaga os logs da task.
- **Excel:** `GET /tasks/{id}/report.xlsx` devolve um `.xlsx` com quatro abas: Resumo, Passos, Itens (cada `maestro.item`) e Logs (até 5000 linhas em Itens e em Logs). Montado só com a biblioteca padrão (`zipfile`): **nenhuma dependência nova** para instalar no Azure ou no Linux. Textos entram sempre como texto, então nada vira fórmula (`=...` aparece escrito); caracteres de controle são removidos.
- **Painel:** na tela da task, botão **Exportar Excel** e a seção **Passos da execução** (barra proporcional à duração de cada passo, mesma lista que o relatório). A seção só aparece quando o robô informou passos.
- Código: `app/services/task_report_service.py`; front: `services/api/tasks.ts` e `pages/tasks/task-detail-page.tsx`. Testes: `tests/test_task_report.py` (6, incluindo abrir o zip e ler o XML). Backend 549 OK; front: tipos e lint limpos. **Não abri o `.xlsx` no Excel** nem a tela no navegador contra a API: conferir na primeira task real depois de publicar.
- Não coberto: exportar a lista de tasks inteira para Excel (hoje só a execução individual) e exportar a fila de entrada.

## S10 — Girar o token de cada máquina (07/12/2026): pronto no código; falta só testar numa máquina

Substitui o "não feito" da rodada anterior. O desenho seguro que estava descrito foi implementado:
- **Painel/API (administrador, com auditoria):** `POST /runners/{id}/token-rotation` pede a troca; `GET` mostra a situação (pedida, última troca, token antigo ainda aceito); `DELETE` cancela o pedido.
- **Worker:** o heartbeat passa a trazer `rotate_token`. Com a máquina **ociosa e sob o supervisor**, o worker gera o token novo (nele, nunca trafega do servidor para a máquina), grava em `runner.json` como `runner_token_next` (etapa guardada), envia ao servidor autenticado com o token atual, promove o novo e sai (código 0) para o supervisor reabrir com ele. Worker fora do supervisor ignora o pedido.
- **Sem deixar a máquina sem autenticar:** o servidor guarda o hash do token antigo como "ainda válido" até o worker usar o novo uma vez (o primeiro heartbeat com o novo apaga o antigo). Se o worker cair no meio, na partida seguinte ele repete o envio (idempotente) e conclui; se a rede falhar, segue com o token atual e tenta de novo em 10 min.
- **Isolamento:** tabela nova `runner_token_states` (migração `b7d9f1a3c5e7`, depois da `a6c8e0f2b4d6`); a tabela `runners` não muda. Sem a tabela ou com erro no banco, a autenticação e o heartbeat funcionam como sempre (falha aberta).
- Worker de versão antiga ignora o pedido (fica pendente no painel). Combina com o S3 (o token novo também é gravado protegido se a chave estiver ligada).
- Testes: `tests/test_token_rotation.py` no backend (7) e no worker (8). Backend 556 OK, worker 203 OK. **Falta:** pedir a troca numa máquina de teste (sob o supervisor) e conferir que ela reabre online com o token novo; ainda não há botão no painel (a troca é pela API/MCP).

## S9 — Token do Git fora do `.git/config` dos robôs (07/12/2026): pronto, desligado por padrão

- **Worker:** `config/git_auth.json` (criado desligado na primeira leitura; só `enabled: true` liga). Ligado, o endereço guardado no repositório (`remote origin`) fica **sem** o token e cada comando de rede do Git (clone, fetch, `set-head`, submódulos e a atualização automática do bot) recebe o token por cabeçalho `http.<host>.extraheader`, restrito ao host do repositório. Verificado com Git de verdade.
- Repositório já clonado perde o token do `.git/config` na próxima atualização do bot. URL sem senha, ou de outro tipo (ssh), segue como está; qualquer problema ao montar o cabeçalho usa a URL original.
- **Limites (honestos):** o token continua em `bots_registry.json` (a URL do bot vem do backend) e fica visível na linha de comando do `git` enquanto ele roda (argumento `-c`). O ganho é não ficar gravado dentro de cada pasta de robô, que os robôs e backups leem. A URL de atualização do próprio runtime do worker (`installer/runtime_setup.py`) **não** foi coberta.
- Código: `app/sync/git_auth.py`, `app/sync/bot_installer.py`, `app/runtime/task_executor.py`. Testes: `tests/test_git_auth.py` (10).
- **Falta:** ligar numa máquina, forçar uma atualização de bot e conferir que o `.git/config` ficou sem token e o clone/pull continuam funcionando.

## S6 — Cabeçalhos de segurança extras (07/12/2026): pronto, desligado por padrão

- `SECURITY_HEADERS_STRICT=true` (no processo da API) acrescenta:
  - `Content-Security-Policy: frame-ancestors 'self' <origens de CORS_ORIGINS>`: só o próprio servidor e o painel podem embutir páginas. Foi escolhido no lugar do `X-Frame-Options` porque este só aceita "mesma origem" e quebraria a tela **Database Status**, que o painel embute por iframe.
  - `Strict-Transport-Security: max-age=31536000`, **só** em resposta de requisição HTTPS (direta ou por proxy com `X-Forwarded-Proto: https`). Nunca em HTTP (o Linux ainda atende em http://), sem `includeSubDomains` e sem `preload`.
- Desligado, nada muda (os cabeçalhos `nosniff` e `Referrer-Policy` de antes continuam).
- Código: `app/core/security_headers.py` e o middleware de `app/main.py`. Testes: `tests/test_security_headers.py` (6, chamando o app pelo ASGI, sem dependência nova).
- **Falta:** ligar em produção e conferir que o Database Status continua aparecendo dentro do painel e que o navegador não reclama no console. Para desfazer o HSTS num navegador que já o recebeu é preciso esperar o `max-age` ou limpar o cache dele; por isso começar pelo teste de uma máquina/navegador.

## D4 — Espera longa na busca de task (07/12/2026): pronto, desligado nos dois lados

- **Objetivo:** a task disparada ser vista em segundos, e não só no próximo intervalo de consulta do worker (mínimo 5 s), com menos requisições vazias.
- **Backend:** `POST /worker/tasks/next` aceita `wait_seconds` (0 a 60, padrão 0). Com `LONG_POLL_MAX_SECONDS` > 0, repete a consulta de 2 em 2 s até achar task ou acabar o tempo (limitado pelo servidor). Cada espera ocupa uma thread, então há teto de esperas simultâneas (`LONG_POLL_MAX_WAITERS`, padrão 10); acima dele responde na hora. A conexão do banco não fica presa na espera (cada consulta termina com commit); se a consulta falhar, a vaga é liberada.
- **Worker:** `config/long_poll.json` (criado desligado; `enabled: true` liga; `wait_seconds` padrão 15, teto 20 para caber no tempo limite de 30 s da requisição). Só espera quando está **ocioso** (nenhuma task rodando), na **primeira** busca do ciclo e só no **último** modo da lista, para não atrasar o acompanhamento de tasks em andamento nem somar esperas.
- Os dois lados precisam estar ligados; um só desligado = comportamento de sempre. Worker antigo não envia `wait_seconds`; backend antigo ignora o campo.
- Código: `app/services/long_poll.py`, `app/api/v1/worker_tasks.py`, `app/schemas/worker.py`; worker `app/runtime/long_poll.py`, `main.py`, `task_client.py`. Testes: `tests/test_long_poll.py` (8 no backend, 7 no worker).
- **Falta:** ligar o backend com valores baixos (`LONG_POLL_MAX_SECONDS=15`, `LONG_POLL_MAX_WAITERS=10`), ligar uma máquina e medir: tempo entre disparar a task e o início, e uso de threads/conexões do banco. Atenção ao número de máquinas ociosas: cada uma ocupa uma vaga; com mais máquinas que vagas, as excedentes voltam ao comportamento normal.

## P5 — Gatilhos de entrada: e-mail do Outlook e arquivo do SharePoint (08/12/2026): pronto, parado até a TI liberar o acesso

Decisão de 08/12/2026: construir tudo agora, no desenho de **permissão de aplicativo**, e pedir à TI só no fim, depois de publicado. A configuração fica toda em variável de ambiente do servidor. (A ideia de conexão por usuário, com permissão delegada, fica como evolução futura, abaixo.)

**Como funciona**
- Em **Automação → Gatilhos de entrada** (só administrador) cadastra-se: tipo `mail` (caixa do Outlook) ou `sharepoint` (site e pasta), com filtros opcionais (remetente, assunto ou nome do arquivo).
- Um verificador no watchdog (a cada `GRAPH_POLL_SECONDS`, padrão 60, mínimo 30) lê o que chegou **depois** da criação do gatilho (o primeiro ciclo só fixa a marca d'água; **não importa histórico**).
- Cada e-mail/arquivo novo vira um item da fila da automação (P6), com assunto, remetente, data, link e `message_id` (ou nome, tamanho e link do arquivo) no `payload`, e o robô lê com `maestro.queue`. Se não houver outra task por começar, uma task é criada para consumir a fila. Se a criação falhar (automação inativa, credencial inválida), os itens ficam na fila, o motivo aparece no gatilho e a criação é tentada de novo no ciclo seguinte.
- Sem repetição: item com a mesma referência já existente na fila da automação (em qualquer situação) não entra de novo; a marca d'água só avança.
- **Testar acesso** (botão e `POST /input-triggers/{id}/test`): lê as últimas 24 h sem enfileirar nada nem mexer na marca d'água; é o jeito de a TI/usuário validar a permissão.

**O que a TI precisa entregar (depois de publicado)**
1. Registro de aplicativo no Microsoft Entra com permissão de **aplicativo** do Microsoft Graph: `Mail.Read` (e-mail) e/ou `Sites.Read.All` ou `Files.Read.All` (SharePoint), com consentimento de administrador. Recomendado pedir à TI que restrinja o aplicativo às caixas e aos sites necessários (política de acesso de aplicativo do Exchange; para sites, `Sites.Selected`).
2. Segredo do aplicativo (guardado só no servidor).
3. No ambiente do processo dos workers e da API: `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID`, `GRAPH_CLIENT_SECRET` (e, se quiser, `GRAPH_POLL_SECONDS`). Reiniciar os serviços. Sem essas três variáveis nada roda e nada muda; a tela avisa que está aguardando a TI.

**Segurança e isolamento**
- Só leitura; o segredo nunca é gravado no banco nem aparece em mensagem de erro, log ou resposta da API.
- Tabela nova `input_triggers` (migração `c8e0f2a4b6d8`, depois da `b7d9f1a3c5e7`); nenhuma tabela existente muda. Rotas só para administrador, com auditoria.
- O verificador roda por último no ciclo do watchdog; erro de um gatilho fica nele (`last_error`) e não afeta os outros nem o watchdog. Limite de 50 itens por gatilho por ciclo (o resto vem no seguinte).
- Limites honestos: só lê a **caixa de entrada** (não subpastas) e só **arquivos diretamente na pasta** indicada (não em subpastas); anexos de e-mail não são baixados (o robô recebe o link e o `message_id`); arquivo recriado com o mesmo identificador não dispara de novo. Funciona só com o acesso real da TI: **nada disso foi testado contra o Microsoft real**, só contra um Graph simulado.
- Código: `app/models/input_trigger.py`, `app/services/graph_client.py`, `app/services/input_trigger_service.py`, `app/api/v1/input_triggers.py`, `app/workers/watchdog_main.py`; front: `automation-triggers-page.tsx` e `services/api/input-triggers.ts`. Testes: `tests/test_input_triggers.py` (13). Backend 583 OK; front: tipos e lint limpos (tela não aberta no navegador).

**Evolução futura (opcional): conexão por usuário.** Em vez do aplicativo com acesso amplo, cada pessoa clicaria em "Conectar" e autorizaria só o que ela mesma vê (permissão delegada). Exige tela de login/consentimento e guardar o token de renovação de cada pessoa; o robô age como ela e a conexão cai se ela sair da empresa. Fica para quando alguém precisar.

## Decisão de 08/12/2026: token do painel continua no `localStorage`

O login do painel segue guardando o token no `localStorage` (padrão da maioria das ferramentas). Mover para cookie `HttpOnly` fica fora do escopo por decisão do responsável; deixa de ser pendência do item S6. A proteção que vale manter: não usar `dangerouslySetInnerHTML` nem montar links com dados vindos do robô ou de e-mail sem validar o esquema (conferido nas telas novas pela revisão independente de 08/12).

## Revisão independente de 08/12/2026 (testes de estresse e revisão de segurança)

Foram rodados agentes independentes: um para quebrar o backend, um de estresse com várias máquinas simuladas, um para as telas e um revisor mais forte para segurança e lacunas do orquestrador. Os relatórios são opinião de modelo; cada achado foi conferido no código antes de corrigir.

**Corrigido na 1ª rodada** (commits `ab0eacb`, worker `af9bac6`, front `96f9d20`): endereço do Git nunca vira opção do `git` (validação + `--`); credencial recusada para task encerrada (`CREDENTIALS_REQUIRE_TASK`, opt-in); varredura de itens presos na fila; troca de token só com pedido do painel e token atual (o antigo expira em 15 min); espera longa sem transação aberta; gatilhos (ref longa, paginação do SharePoint, reativar, sobra na fila).

**Corrigido na 2ª rodada:**
- Liberação de itens da fila por UPDATE guardado (`task_id` + `status='processing'`): duas liberações simultâneas nunca apagam a reserva de outra task.
- Duas pessoas enfileirando o mesmo `ref` ao mesmo tempo: índice único filtrado `uq_queue_items_open_ref` (só itens `pending`/`processing`) e uma repetição do enfileiramento; **migração nova `d9f1a3c5e7b9`** (depois da `c8e0f2a4b6d8`). Se já houver pendente duplicado, a migração apaga só o mais novo; item em andamento nunca é apagado.
- Troca de token (S10): criação simultânea da linha de estado não gera erro 500; `rotate` sem pedido não cria linha.
- E-mail em rajada (mais de uma página no mesmo segundo): segue `@odata.nextLink` até 10 páginas.
- Worker: se a resposta da troca de token se perder com o servidor já trocado, confirma na hora com o token novo e reabre.
- Testes: `tests/test_rodada_onze_backend.py` (8) e 1 no worker. Backend 623 OK; worker 232 OK.

**Itens do revisor adicionados depois (decisão do responsável em 08/12/2026), todos desligados ou sem efeito até alguém usar:**
- **A5 (segredos):** a prévia de item de credencial agora é fixa (`••••••••`), inclusive para itens antigos que guardaram os 4 últimos caracteres. Chave `MASK_SECRET_TASK_PARAMETERS=true` (padrão desligada) mascara o valor de parâmetro de task marcado como secreto na leitura; "Rodar de novo" continua funcionando (o backend recupera o valor da task original). Fora desta rodada: segredo digitado nos JSON padrão da automação e o print da máquina (já cai no módulo `runners` do S7).
- **A3 (origem do código):** `GIT_ALLOWED_HOSTS` (lista separada por vírgula de `host` ou `host/organizacao`, ex.: `dev.azure.com/alzgraos`) vale também para link com token e na hora do clone; vazio = sem restrição. Nova permissão `bots:publish` (mudar origem, entrypoint, atualização automática e versões de bot); o S7 observa e só barra com `ENFORCE_MODULE_PERMISSIONS=true`, então é preciso dar a permissão aos perfis antes de ligar. Não feito: segunda aprovação e proibir `auto_update` em produção.
- **A4 (origem do worker e CI):** workflow novo `.github/workflows/tests.yml` roda a suíte e a auditoria de dependências, só informativo (não bloqueia a publicação em produção). Não feito, por exigir decisão e passo manual em cada máquina: mover worker e Maestro para a organização da empresa e fixar o commit publicado pelo painel no `iniciar_worker.bat`.
- **F1 (alertas):** três gatilhos novos em Eventos, todos no escopo "qualquer": `task_queue_wait` (task na fila há mais de `ALERT_TASK_QUEUE_MINUTES`, padrão 30; 0 desliga), `schedule_overdue` (mesma regra de atraso da tela Health; na subida do serviço só registra o que já estava atrasado) e `credential_expiring`. Verificados a cada 5 min pelo watchdog; sem regra de evento ativa nada é enviado.
- **F2 (vencimento da credencial):** tabela nova `credential_expirations` (**migração `e0a2c4e6f8b1`**, depois da `d9f1a3c5e7b9`), rotas `GET /credentials/expirations`, `PUT` e `DELETE /credentials/{id}/expiration`, cartão "Vencimento da senha" na tela da credencial. Aviso D-7 (configurável) e no dia do vencimento, uma vez cada; trocar a data recomeça. Não feito: troca agendada e uso exclusivo do usuário SAP.
- Testes: `tests/test_rodada_doze_backend.py` (17). Backend 640 OK; front: tipos e lint limpos (tela não aberta no navegador).

**Pendentes do revisor (para decidir, nada alterado):** A6–A12 (renovação de token de login, limite de tentativas de login com `X-Forwarded-For`, cobertura de auditoria, mapa de permissões, escopo das rotas do worker, SSRF no Sync, transporte http/`python-jose`/`APP_DEBUG`) e F3–F12 de funcionalidade.

## 3ª bateria independente (08/12/2026): backend, estresse com 30 a 40 máquinas simuladas, telas e revisão

Resultado: nenhum erro 500, nenhuma task em duas máquinas, nenhuma automação com duas tasks abertas, rotação de token coerente (64 trocas), sem vazamento de conexões. Corrigido: "Rodar de novo" só recupera segredo da task original da mesma automação; refs que só mudam de caixa contam como repetidas (índice do SQL Server não diferencia); `GIT_ALLOWED_HOSTS` recusa `..`; corrida no `retry` da fila e no vencimento de credencial; aviso só conta se virou disparo; a varredura da fila espera 5 min depois da task encerrada (o resultado tardio do robô ainda chega); task encerrada não reserva itens da fila; alerta de fila sem inanição e sem perder aviso se o commit falhar; limite de login cheio não destrava quem está bloqueado; telas (escopo de eventos de sistema, cartão de vencimento, parser e arquivo da fila). Backend 651 OK, worker 232 OK.

**Conhecido e não corrigido:** dois processos de fundo ao mesmo tempo (o gatilho de entrada poderia enfileirar o mesmo e-mail duas vezes; hoje só o watchdog faz a leitura, e a documentação proíbe processo duplo); corridas reais com UPDLOCK/HOLDLOCK do SQL Server não foram reproduzidas (os testes usam SQLite). Sugestões do revisor para a próxima rodada: conferência de schema na subida, batimento dos serviços de fundo no banco, retentativa inteligente, caixa de saída do resultado no worker, escopo em tokens de integração, trava de processo único.

## Top 10 do revisor (08/12/2026, decisão do responsável: "Top 1 a 10")

Tudo abaixo vem **desligado ou sem efeito** até alguém ligar; nenhuma rota existente muda de comportamento (as telas ganham avisos novos, como o banner de saúde e os cartões de erros agrupados e de máquinas). **Nada disto foi testado num SQL Server real** (só SQLite e compilação para SQL Server): validar as migrações e as rotas `/ops` antes de publicar. Tabelas novas e isoladas (nenhuma coluna nova em tabela existente).

| # | Item | O que é | Como liga |
|---|------|---------|-----------|
| 1 | ES3 schema | Na subida e em `/health` e `/ops/status`: banco `ok`, `behind` (faltam migrações) ou `unknown`. Só avisa no log | `SCHEMA_CHECK_STRICT=true` faz o serviço recusar subir com banco atrasado |
| 2 | ES1+UX1 batimento no banco | Cada serviço de fundo grava o batimento em `background_heartbeats` (no máx. a cada 20 s); aviso vermelho no topo do painel quando um serviço para ou o banco está atrasado | Automático; servidor antigo (404) é ignorado pela tela |
| 3 | AU1 retentativa inteligente | Não retenta erro de negócio/validação; atraso dobra (teto 30 min); tenta em outra máquina livre | `SMART_RETRY=true` |
| 4 | AU2 caixa de saída (worker) | Se o robô terminou bem e a rede falha ao avisar, o aviso fica em `runtime/outbox` e é reenviado a cada batimento; recusa 4xx não fica | Ligada por padrão no worker; `ORKAFLOW_FINISH_OUTBOX=0` desliga |
| 5 | SG1 escopo de token | Token novo pode ser `full` (padrão, como sempre), `operate` (sem usuários, perfis, tokens, configurações, manutenção nem revelar segredo) ou `read` (só GET). Vale também nas ferramentas diretas do MCP | Escolha na criação; `API_TOKEN_MAX_DAYS` limita a validade dos novos |
| 6 | ES2 processo único | Concessão `background_leases`: o segundo processo de fundo espera o primeiro | `BACKGROUND_LEASE_ENABLED=true` |
| 7 | UX7 saúde da máquina | Disco livre, início do worker e recursos ligados, vindos do batimento (`runner_health_infos`); cartão na tela da máquina com **Girar token** | Automático com worker novo |
| 8 | AU4/AU3 disjuntor e quarentena | N falhas técnicas seguidas bloqueiam a automação (meia-abertura sozinha e fecha ao dar certo); N falhas em 2+ automações colocam a máquina em manutenção. Eventos `automation_breaker` e `runner_quarantine`; liberar em `/ops/protections/.../release` (admin, auditado) | `AUTOMATION_BREAKER_FAILURES`, `AUTOMATION_BREAKER_COOLDOWN_MINUTES`, `RUNNER_QUARANTINE_FAILURES`, `RUNNER_QUARANTINE_MINUTES` (0 = desligado) |
| 9 | UX2 erros agrupados | `GET /ops/errors/grouped` e cartão "Erros agrupados por causa" na tela Erros | Automático |
| 10 | SG2 + ES5 | Worker apaga `task_*` antigos de `tmp` na partida (guardam parâmetros/credenciais); `SET LOCK_TIMEOUT` opcional e repetição em deadlock 1205 no batimento | `DB_LOCK_TIMEOUT_MS` (0 = desligado) |

**Migrações para o deploy, em ordem:** `e4a6b8c0d2f3`, `f5b7c9d1e3a4`, `a6c8e0f2b4d6`, `b7d9f1a3c5e7`, `c8e0f2a4b6d8`, `d9f1a3c5e7b9`, `e0a2c4e6f8b1`, `f1b3d5a7c9e2` (batimento/concessão), `a2c4e6f8b0d3` (proteções), `b3d5f7a9c1e4` (escopo de token), `c4e6a8b0d2f5` (saúde da máquina), `d5f7b9c1e3a6` (auditoria), `e6a8c0d2f4b7` (`exit_code` em BIGINT; na produção já é, não altera nada). O código novo funciona (sem as funções novas) mesmo antes das migrações: toda leitura das tabelas novas falha aberta.

**Rotas novas** (todas com guia em `/integration`): `GET /ops/status`, `GET /ops/protections`, `POST /ops/protections/{kind}/{id}/release`, `GET /ops/errors/grouped`, `GET /ops/runner-health`.
Testes: `tests/test_rodada_quatorze_backend.py` (26) e `tests/test_rodada_quatorze_worker.py` (11).

## Auditoria automática (08/12/2026, backend + front, só local)

Pedido do responsável: registrar tudo que usuários, tokens de integração e o MCP fazem, para auditorias futuras. **Quem pode ver:** só administrador. **Por quanto tempo ficam:** para sempre (decisão do responsável: ninguém mexe na tabela; a restrição de `UPDATE`/`DELETE` no SQL Server ele configura depois). Não há rotina de apagar registros antigos de propósito.

- **O que grava:** toda requisição que altera dados (POST, PUT, PATCH, DELETE) feita por usuário identificado, as tentativas de entrada (certas e erradas, no máximo 1 recusada por minuto por IP+login, sem as barradas por excesso) e as **consultas sigilosas**: revelar senha de credencial, parâmetros de task e exportar a própria auditoria. Cada linha tem data, usuário, origem (`painel`, `token`, `mcp`, `login`), prefixo do token, rota, entidade, id, ação, resultado, IP, navegador, resumo dos dados enviados e duração. Inclui o cadastro de máquina (`/worker/registration`, que devolve token). Ferramentas diretas do MCP que alteram dados entram com nome e argumentos; `chamar_api` entra pela rota chamada, marcada como origem `mcp`. Erros 500 também entram.
- **Segredos:** campos com nome parecido com senha, token, chave, valor, credencial, cookie, auth, bearer, jwt, dsn, conexão etc. saem como `***`; padrões como `password=...`, `Bearer ...`, `ork_...` dentro de textos livres também. Textos longos são cortados. Corpo maior que 64 KB (ou sem tamanho informado) não é lido: o registro diz "corpo não gravado".
- **Nome e id do item:** para automações, bots, agendamentos, máquinas, repositórios, variáveis, credenciais e usuários, a trilha guarda o **nome** do item (lido antes de alterar/apagar, ou da resposta de criação) e o **id criado**. Outros tipos guardam só o número.
- **Limitações conhecidas:** não há valor antigo x novo; leituras comuns (GET) e rotas das máquinas (`/worker`, exceto cadastro) não entram; token inválido ou 401 anônimo não entra; o IP usa o último valor de `X-Forwarded-For` (confiável só atrás do proxy do Azure); horários em UTC no banco e no CSV (a tela mostra no fuso do computador).
- **Não atrapalha a operação:** gravação em segundo plano, executor próprio de 2 threads e fila de até 500; se a fila encher, o banco cair (5 falhas seguidas pausam 1 min) ou a tabela não existir (pausa 5 min), o evento é descartado e contado. Os contadores (`written`, `dropped`, `failed`, `pending`) aparecem em `GET /ops/status`, campo `audit`: **se `dropped`/`failed` sobem, a trilha tem buracos**. `AUDIT_EVENTS_ENABLED=false` desliga.
- **Consulta (só administrador):** `GET /api/v1/audit/events` (filtros: usuário por início do login, origem, método, entidade, id, resultado, período, texto) e `GET /api/v1/audit/events/export` (CSV com `;`, até 20 000 linhas; células que começam com `=`, `+`, `-`, `@` ganham apóstrofo contra injeção de fórmula). Tela **Administração > Auditoria**. Tokens `operate` e `read` não alcançam `/audit`, `/users`, `/profiles`, `/permissions`, `/api-tokens`, `/credentials`, `/env-variables`, `/settings`, `/maintenance` nem `/worker`.
- **Migração nova:** `d5f7b9c1e3a6` (tabela `audit_events` com coluna `entity_label` e 4 índices; se alguém já rodou a versão anterior desta migração em algum banco de teste, apague a tabela `audit_events` e rode de novo). **Ordem de deploy:** migração primeiro, backend depois (com o backend primeiro a auditoria pausa e perde o intervalo). **Rollback:** use `AUDIT_EVENTS_ENABLED=false`; voltar a migração apaga a tabela e a trilha. A tabela `audit_logs` antiga continua separada.
- **Pendências:** validar a migração no SQL Server real; combinar com a TI o arquivamento/crescimento da tabela (estimativa não medida: ~1 a 2 GB por milhão de linhas) e, quando quiser, tirar `UPDATE`/`DELETE` do usuário da aplicação; ao publicar, conferir que o proxy sobrescreve `X-Forwarded-For`.
- Testes: `tests/test_auditoria_eventos.py` (39).

### Revisão independente de 08/12/2026 (4 agentes) — o que foi ajustado
Corrigidos: cadastro de máquina sem registro; token `read` alcançava a auditoria e a administração; erro 500 sem registro; injeção de fórmula no CSV; flood anônimo de login; corpo lido sem limite e antes do login; detalhe escondido sem aviso; segredos em texto livre; filtro de texto com curingas; `date_to` só com data; origem `mcp` em `chamar_api`; índices; fila e contadores; textos e acessibilidade da tela. **Segunda rodada (mesmo dia):** nome do item e id criado na trilha; `POST/PUT /users` agora recusa `role` fora de admin/operator/viewer (antes gravava e derrubava a listagem); o "Dispensar" do banner de saúde vale 1 hora para serviço parado/banco atrasado. **Não corrigido (conhecido):** valor antigo x novo; nome do item para tipos fora da lista acima.
