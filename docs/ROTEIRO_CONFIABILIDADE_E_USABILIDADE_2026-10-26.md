# OrkaFlow — ficar online sempre, usabilidade e o que falta (26/10/2026)

Complemento da análise de segurança (`ANALISE_SEGURANCA_E_MELHORIAS_2026-10-26.md`, que fica para depois por ser ferramenta interna). Aqui o foco é o que você pediu: **o orquestrador não parar**, as telas serem mais fáceis de usar, e o que um orquestrador de RPA deveria ter e o OrkaFlow ainda não tem.

---

## 1. Ficar online e funcionando sempre

### 1.1 Onde ele para hoje (pontos únicos de falha)

| Peça | Como está | O que acontece se cair |
|---|---|---|
| Servidor Linux | API + dispatcher + scheduler + watchdog + front, tudo numa máquina | Nenhuma task é criada nem distribuída; as máquinas ficam ociosas (as que já estão rodando terminam a task e guardam os logs localmente, isso está bem feito) |
| Azure App Service **F1** | Cópia "só painel" | Plano gratuito: **dorme sem tráfego, tem cota de 60 min de CPU por dia e nenhum SLA**. Não serve como "painel sempre online"; o timeout de login que você viu é isso |
| Azure SQL | Banco único | Backup automático pela Azure (ok). Se cair, a API responde 500 e os serviços de fundo entram em loop de erro |
| Worker em cada máquina | Janela do `.bat` aberta na sessão do usuário | Reboot (Windows Update, energia) → **nada relança**; se alguém fecha a janela, o robô que estava rodando fica órfão |

### 1.2 O que fazer, em ordem

**A. Os serviços voltarem sozinhos (1 dia)**
1. No Linux, conferir as units `orkaflow-api` e `orkaflow-workers`: `Restart=always`, `RestartSec=5`, `StartLimitIntervalSec=0` e `WantedBy=multi-user.target` (hoje o guia só mostra `enable`/`restart`; se faltar `Restart=always`, uma exceção fatal derruba o serviço até alguém reiniciar na mão).
2. Nas máquinas, registrar o worker em **tarefa agendada ao logon** (`schtasks /SC ONLOGON /RL HIGHEST`) no `configurar_worker.bat`, mais uma tarefa de 5 em 5 minutos que relança se o supervisor sumiu. Nas máquinas de foreground, autologon configurado e documentado.
3. Job Object no worker, para o robô morrer junto quando o worker morre (evita a task "finalizada" que ainda está rodando no SAP).

**B. O orquestrador se vigiar e avisar (2 a 3 dias)**
Hoje ele só avisa quando um agendamento falha N vezes. Falta o resto, e é o que mais dá "não parou, mas ninguém viu":
4. **Alerta de máquina offline** há mais de X minutos (o dado já existe: `last_heartbeat`).
5. **Alerta de serviço de fundo parado** (dispatcher, scheduler, watchdog em `stale`; o `/health` já calcula isso, mas só responde se alguém perguntar).
6. **Alerta de fila parada**: task em `waiting` há mais de X minutos sem máquina livre, ou automação com agendamento que não gerou task no horário.
7. **Alerta de task travada** quando o watchdog mata por inatividade/timeout (hoje ele mata e só grava no log).
8. **Canal de aviso simples**: além do webhook atual (que é bom para abrir chamado), um envio por e-mail/Teams com texto curto. É o que a equipe vai ler às 7h da manhã.
9. **Monitor externo** batendo no `/health` (Azure Monitor, UptimeRobot ou um script no outro servidor) para avisar quando o Linux inteiro cair, porque aí o próprio OrkaFlow não consegue avisar.

**C. Não cair quando o banco ou a rede oscilam (1 a 2 dias)**
10. `/health/live` (só o processo) separado de `/health/ready` (banco). Hoje um serviço de fundo atrasado devolve 503 na API inteira e faz o balanceador reiniciar uma API saudável.
11. Backoff nos serviços de fundo e no worker quando o banco/backend some: hoje é tentativa a cada ciclo com traceback completo no log (o supervisor de threads já reinicia, isso está bom).
12. `UPDATE` condicional na finalização (watchdog × worker) para uma task boa não virar "timeout".
13. Paginação em todas as listas e o `runners/overview` em poucas queries: as lentidões no Azure vêm daí.

**D. Painel sempre acessível (decisão)**
14. **Sair do F1**: B1 com *Always On* custa pouco e tira o sono do app. Ou aceitar que o painel "oficial" é o do Linux e o Azure é só uma cópia para olhar de fora.
15. Se quiser redundância de verdade para a API (não só painel): duas instâncias da API atrás do mesmo endereço é simples; os **serviços de fundo** precisam de "um líder por vez" (lock no banco com expiração) para não ter dois dispatchers. Dá para fazer, mas só vale depois de A e B.

**E. Operação do dia a dia**
16. **Modo manutenção global**: botão "pausar tudo" (parar de criar e distribuir tasks, deixar as que estão rodando terminarem) para janela de deploy e para incidente no SAP. Hoje só existe por máquina (`status=maintenance`) e por agendamento.
17. **Drenar máquina**: antes de reiniciar uma máquina, marcar "não aceitar novas tasks" e esperar as atuais terminarem. O status `maintenance` já faz a primeira parte; falta o aviso "ainda tem 1 task rodando" e o botão na tela.
18. **Rotina de atualização**: hoje o deploy é `git pull` + restart na mão em cada ambiente e cada máquina. Um `deploy.sh` no Linux e o auto-update do worker (checar `origin/main` quando ocioso) tiram o erro humano.
19. **Backup do que não está no banco**: `C:\OrkaFlow\config` de cada máquina (token e registro) e o `.env` do servidor. Perder isso significa reconfigurar máquina por máquina.

---

## 2. O que um orquestrador deveria ter e o OrkaFlow não tem

Por ordem do que mais faz falta no uso diário:

| # | O que falta | Por que importa | Esforço |
|---|---|---|---|
| 2.1 | **Retry automático por automação** ("se der erro, tentar de novo N vezes com intervalo X", só para erros marcados como `is_retryable`) | Metade dos erros de RPA é tela que não abriu, rede, sessão. Hoje alguém tem que ver e criar a task de novo | Médio |
| 2.2 | **Botão "Rodar de novo"** na task (mesmos parâmetros, modo `reprocess`, link para a original) | Existe o modo no enum, não existe a rota nem o botão | Baixo |
| 2.3 | **Alertas de operação** (item 1.2-B): máquina offline, fila parada, task travada, serviço parado; e-mail/Teams | Sem isso o orquestrador "funciona" e ninguém sabe que parou | Médio |
| 2.4 | **Calendário**: feriados (não rodar), janela permitida (ex.: 6h–22h) e blackout por período | Agendamento cron não sabe que dia 15/11 é feriado; robô roda no SAP em janela de fechamento | Médio |
| 2.5 | **Fila de itens (work items) dentro da task** | Hoje a unidade é a task inteira. Um robô que processa 300 pedidos e falha no 250 perde a visão de quais foram; `items_processed/failed` é só um contador. Uma tabela de itens (pendente/ok/erro/retry) por task permite reprocessar só os que falharam e dá o relatório que a área pede | Alto |
| 2.6 | **Gatilho por falha e encadeamento** | Existe "ao terminar com sucesso dispara X"; falta "ao falhar dispara Y" (ex.: robô de contingência) e esperar duas automações terminarem para rodar a terceira | Médio |
| 2.7 | **SLA por automação** ("tem que terminar até 8h") com cor no Health e alerta | O Health mostra atraso da última execução; falta o "prazo" declarado para saber se o atraso importa | Baixo |
| 2.8 | **Relatórios e exportação** (CSV/Excel de tasks, erros e tempo por automação por período) | A gerência pede "quantas vezes rodou e quanto tempo economizou" e hoje é consulta no banco | Baixo |
| 2.9 | **Auditoria visível** (quem criou/parou task, quem mudou agendamento, quem revelou credencial) | A tabela existe e está vazia | Baixo |
| 2.10 | **Gráficos no dashboard** (tendência de sucesso/erro por dia, duração média, top erros) | O dashboard é tabela; tendência é o que mostra que algo está degradando antes de quebrar | Baixo |
| 2.11 | **Documentação por automação** (campo rico: o que faz, dono, contato, o que fazer quando falha) | Quando dá erro às 6h, quem está de plantão precisa saber de quem é e o que fazer | Baixo |
| 2.12 | **Teste de agendamento** ("próximas 5 execuções" ao digitar o cron) e **teste de credencial/variável** ("este robô vai receber estes valores") | Evita descobrir erro de cron no dia seguinte | Baixo |
| 2.13 | **Anexos/evidências da task** (arquivo gerado, print no erro já existe) | Robô de nota fiscal gera PDF; hoje fica na máquina | Médio |
| 2.14 | **Múltiplas filas por máquina com prioridade real** (hoje a prioridade é um número e a fila é FIFO por prioridade) e **reserva de máquina** para uma automação crítica | Robô urgente esperando robô de 2 horas | Médio |

Sugestão de ordem: 2.2 → 2.1 → 2.3 → 2.10 → 2.4 → 2.7 → 2.9 → 2.8 → 2.6 → 2.5 → o resto.

---

## 3. Usabilidade das telas: o que melhorar e otimizar

Pensando em quem opera o dia inteiro: abrir, ver se está tudo bem, agir no que deu errado, voltar.

### 3.1 A tela inicial deve responder "está tudo bem?" em 3 segundos
Hoje `/` manda para o Health (cards por automação) e o login manda para o Dashboard (tabelas). Juntar numa **home de operação**:
- faixa de status: máquinas online/offline, tasks rodando, na fila, erros nas últimas 24h, serviços de fundo;
- lista "precisa de ação" (erros não vistos, máquinas offline, fila parada), cada item com o botão da ação (rodar de novo, ver log, abrir máquina);
- gráfico de tendência de 7 dias;
- Health como está, abaixo.
O "visto/resolvido" num erro tira ele da lista: hoje o banner vermelho "9 com erro" fica para sempre até o número mudar.

### 3.2 Ações onde a pessoa está, sem trocar de tela
- **Executar agora** no card da automação (Health e lista) e **Rodar de novo** na task: 90% das execuções manuais são "roda aquela de novo". A Nova Task com 1273 linhas vira caso de exceção.
- **Pausar/retomar** agendamento direto na lista, com o chip de "próxima execução".
- **Parar** e **ver log** na lista de tasks (hoje só no detalhe).
- Menu de ações por linha (já existe em algumas telas, copiado 4 vezes; virar um componente).

### 3.3 Menos cliques para achar a causa de um erro
- Lista de erros agrupada por automação e por tipo de erro ("TimeoutError ME2L: 7 vezes esta semana"), não uma linha por ocorrência.
- No erro, a primeira coisa na tela é a linha da exceção e o print; stacktrace e logs recolhidos abaixo (a tela da task já ficou assim; a de Erros não).
- Link do erro para a task, da task para a máquina, da máquina para o log ao vivo (parte existe, parte não).
- Busca global (Ctrl+K): digitar o nome da automação, id da task ou nome da máquina e ir direto.

### 3.4 Listas e filtros iguais em todas as telas
- Mesmo componente de tabela: ordenar por coluna, densidade igual, cabeçalho fixo, "nenhum resultado" com ação, paginação no servidor.
- Filtros que **ficam salvos** (ao voltar da task para a lista, o filtro continua) e aparecem na URL (dá para mandar o link "tasks com erro de hoje da automação X" no Teams).
- "Só ativos" por padrão já existe; faltam "últimos 7 dias" por padrão em tasks/erros e um seletor de período único.
- Nomes longos: truncar com tooltip em todas as tabelas (hoje em algumas).

### 3.5 Formulários
- Nova Task em 2 colunas com resumo à direita e JSON validado ao digitar; mostrar os **parâmetros declarados** como campos (select, data, texto) e deixar o JSON cru como "avançado".
- Agendamento: ao digitar o cron, mostrar "próximas 5 execuções" em horário de Brasília; presets ("dias úteis às 6h", "a cada 30 min das 7 às 18").
- Automação/Bot: salvar com Ctrl+S, aviso de "alterações não salvas" ao sair, e o form não pode ser sobrescrito quando a aba ganha foco (bug atual).
- Confirmações destrutivas num diálogo padrão, com o nome do alvo e, na parada forçada, digitar o id.

### 3.6 Feedback e estado
- Toast único no canto (apagar os 19 locais) e mensagens de erro que dizem o que fazer ("Já existe task aberta #43119. Abrir?").
- Tela de "Conectando…" no boot e página de erro/404 do próprio painel.
- Indicador de "atualizado há Xs" discreto, sem contador por segundo re-renderizando a tela.
- Sidebar no celular (hoje não há navegação abaixo de 768 px) para olhar o painel do telefone de manhã.

### 3.7 Menu
```
Início        Visão geral (home nova) · Health
Operação      Tasks · Erros · Logs ao vivo
Automação     Automações · Agendamentos · Bots (aba Versões) · Repositórios
Máquinas      Runners (abas Config e Guia de instalação)
Configuração  Variáveis · Credenciais · Notificações · Integração (MCP/API)
Admin         Usuários · Perfis · Auditoria
```
"Perfil" no menu do usuário (canto superior), "Nova Task" como botão, ambiente real no rodapé.

### 3.8 Visual (resumo do que está no outro documento)
Uma só linguagem (quadrada, que já é maioria), componentes base reutilizados, fonte self-hosted, cores de status num lugar só, dark mode depois disso, login simples, dashboard com gráfico.

---

## 4. Por onde começar (sugestão)

1. **Semana 1 — não parar:** units com `Restart=always` conferidas, tarefa agendada do worker ao logon, Job Object, `/health/live` e `/ready`, alertas de máquina offline e serviço parado com e-mail/Teams, monitor externo do `/health`, sair do F1.
2. **Semana 2 — operar mais rápido:** Rodar de novo, Executar agora no card, retry automático por automação, erros agrupados, home de operação com "precisa de ação".
3. **Semana 3 — telas:** componentes comuns (tabela, diálogo, toast, formatação), filtros na URL, Nova Task em 2 colunas, cron com prévia, menu novo.
4. **Depois:** calendário de feriados/janelas, SLA, relatórios, auditoria visível, work items.
