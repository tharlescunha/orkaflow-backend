# Plano de escala do banco do Regente (REGENTE)

Criado em 15/12/2026. Objetivo: acabar com os deadlocks e deixar o Regente pronto para 20 ou mais máquinas,
**sem tirar a ferramenta do ar e sem mudar nenhuma regra de negócio**.

Regras deste plano:

- Um passo de cada vez. Só vai para o próximo depois de medir o anterior e de o Tharles dizer "pode".
- Cada passo é pequeno, tem teste, e tem **como desfazer** escrito aqui.
- Mudança de SQL é conferida no SQL Server (não só em SQLite) antes de publicar.
- Nada de banco é alterado sem prévia e "ok". Migração nova só aditiva.
- Este arquivo é o diário: tudo que for feito (e o que der errado) entra na seção "Diário" no fim.

## Por que o REGENTE dá deadlock (resumo)

Não é falta de capacidade do banco: a CPU fica por volta de 6% e o tempo perdido é espera por trava.
Cinco consultas usam a dica `WITH (UPDLOCK, ROWLOCK, HOLDLOCK)`, que trava uma **faixa** da tabela até o fim
da transação (nível SERIALIZABLE). Duas requisições na mesma região se seguram uma à outra e o banco derruba uma.

| Onde | O que faz | Quem chama |
|---|---|---|
| `task_repository.py` `get_open_task_for_automation` | "já existe task aberta desta automação?" | dispatcher (`queue_reasons`), claim do worker, agendador, gatilhos, retentativa, criação manual |
| `task_repository.py` `get_reserved_task_for_exclusive_groups` | "alguém do mesmo grupo exclusivo está reservado?" | dispatcher e claim |
| `task_repository.py` `has_active_lock_for_exclusive_groups` | "o grupo exclusivo tem lock ativo?" | claim |
| `lock_repository.py` `get_active_by_key` | "existe lock ativo para esta chave?" | `lock_service` |

## O que o passo 0 descobriu (só leitura, 15/12/2026)

- O banco **já lê sem travar quem escreve**: `READ_COMMITTED_SNAPSHOT = ON`. Não precisa mexer nisso.
- O banco **já garante as regras sozinho**, com índices únicos filtrados:
  - `uq_tasks_one_open_per_automation` (migração `2c8e1f4a6b90`): no máximo uma task aberta por automação
    (waiting, scheduled, ready, running, stop_requested).
  - `uq_locks_active_lock_key`: no máximo um lock ativo por chave.
- Hoje não há nenhuma automação com mais de uma task aberta. As regras estão sendo respeitadas.
- Portanto o `HOLDLOCK` dessas consultas é **trava extra, redundante**. Quem garante a regra é o índice único.
  Tirar a trava reduz os deadlocks sem enfraquecer a regra.
- Atenção (por isso o plano é em passos): onde o código faz "confere e depois cria", sem o `HOLDLOCK` a corrida
  passa a ser resolvida pelo índice único e vira um erro de duplicidade, que o código precisa tratar com a
  mesma mensagem de hoje. Isso só vale para o passo 3. Os passos 1 e 2 não têm esse efeito.
- Isolamento e índices lidos em 15/12/2026; o contador de deadlocks do SQL Server somou 4.828 (acumulado desde
  que a instância subiu, não dá para saber desde quando).

## Os passos

### Passo 1 — Parar de travar nas leituras que só informam (menor risco)
- **O quê:** `describe_wait_reason` (usado pelo dispatcher e pela fila do worker) só escreve o *motivo da espera*
  na task. Não decide nada sozinho. Passa a usar uma versão **sem trava** de `get_open_task_for_automation` e de
  `get_reserved_task_for_exclusive_groups`. As versões com trava continuam existindo, intactas, para o claim.
- **Por que é seguro:** o claim do worker continua conferindo com trava e é ele que decide quem roda.
- **Teste:** testes unitários novos (a versão sem trava não leva a dica `HOLDLOCK`; a com trava continua levando) +
  suíte inteira + conferir o SQL gerado para SQL Server.
- **Medir:** deadlocks em 15 min no Database Status e a espera por trava no Query Store, antes e depois.
- **Desfazer:** voltar o commit do passo (só código, sem banco).

### Passo 2 — Claim do worker sem a trava redundante
- Tira o `HOLDLOCK` do "já existe outra task aberta" dentro do claim, porque o índice único já impede.
- **Desfazer:** voltar o commit.

### Passo 3 — Criação de task (agendador, gatilhos, retentativa, manual)
- Tira o `HOLDLOCK` e trata o erro do índice único como "já existe task aberta", com a mesma mensagem de hoje.
- É o passo mais sensível: exige teste de concorrência e observação de um dia.
- **Desfazer:** voltar o commit.

### Passo 4 — Grupos exclusivos e locks
- `get_reserved_task_for_exclusive_groups`, `has_active_lock_for_exclusive_groups` e `get_active_by_key`.
- O índice único de locks já protege a aquisição. Só mexe depois de os passos 1 a 3 estarem medidos.

### Passo 5 — Tentar de novo quando der deadlock
- Nas rotas do worker (claim, heartbeat, status), repetir 1 a 3 vezes com espera curta quando o SQL Server
  devolver o erro 1205, em vez de devolver erro ao worker.

### Passo 6 — Tirar o print do banco (para crescer)
- Hoje cada print vira um UPDATE de imagem na linha da máquina (cerca de 6.300 por dia com 3 máquinas).
  Com 20 máquinas seriam mais de 40 mil. Levar para arquivo/Blob ou cache. Desenho próprio antes de mexer.

### Passo 7 — Gravar em lote e dimensionar
- Heartbeat, linhas de log e histórico em lote; só então reavaliar o tamanho do banco (hoje S1, 20 DTU).

## O que não vamos fazer
- Trocar de banco: o problema é de padrão de consulta, iria junto.
- Mexer em regra de negócio (uma task aberta por automação, grupos exclusivos, uma por vez no SAP).

## Diário (o que foi feito, na ordem)

- **15/12/2026 — Passo 0 (só leitura).** Conferido no REGENTE: RCSI ligado; índices únicos de task aberta por
  automação e de lock ativo por chave existem; zero automações com task aberta duplicada; 4 tasks abertas;
  93.426 linhas em tasks. Nada foi alterado no banco nem no código.
  Script usado: pasta temporária da sessão (`escala_passo0.py`), só consultas SELECT.
- **15/12/2026 — Passo 1 (código, PUBLICADO na main: `710cd16..bb624d2`).** Antes de publicar, o contador de
  deadlocks do SQL Server estava em 4.828 (acumulado) e o Database Status mostrava 19 em 15 min. Medir de novo
  depois que a API subir.
  - `task_repository.py`: `get_open_task_for_automation`, `get_reserved_task_for_exclusive_groups` e
    `has_active_lock_for_exclusive_groups` ganharam o parâmetro `lock` (só por nome, padrão `True`).
    Com o padrão, o SQL é idêntico ao de antes (continua `WITH (UPDLOCK, ROWLOCK, HOLDLOCK)`).
    Com `lock=False`, a leitura sai sem dica de trava.
  - `queue_reasons.py`: `describe_wait_reason` passa `lock=False` nas três leituras. É a única mudança de
    comportamento. Quem chama: dispatcher (`dispatch_service.py:98`) e next-task do worker (`worker_service.py:842`).
  - O claim do worker (`worker_service.py:921` e `:928`) e todos os outros chamadores **não mudaram** e seguem com trava.
  - Testes novos: `tests/test_leitura_sem_trava.py` (7 testes). Compilam o SQL para SQL Server e provam que a
    dica aparece no padrão e some só com `lock=False`, e que `describe_wait_reason` só lê sem trava.
  - **Como desfazer:** voltar o commit do passo (só código; nenhuma migração, nenhum dado do banco mexido).
  - **Como medir depois de publicar:** deadlocks em 15 min no Database Status; espera por trava no Query Store
    (consultas 491 e 533 devem cair).
- **16/12/2026 — Medição do passo 1 (só leitura).** Contador acumulado do SQL Server: 5.123 (eram 4.828 antes de
  publicar; +295 em cerca de 32 h, média de ~9 por hora). Database Status, última hora (Azure Monitor, 17h):
  **17 deadlocks em 60 min** (antes: 19 em 15 min), com CPU média de 6,6% e DTU média de 9%. Noite de 15 para 16
  (17h30 às 4h50): 40 deadlocks em 11 h, entre 1 e 7 por hora. Leitura: caiu, mas **não zerou**; ainda sobram os
  deadlocks do claim, da criação de task e dos locks (passos 2 a 4). Ressalva: uma só amostra de cada lado e
  horários diferentes; o contador acumulado não tem data de início, então serve só como delta.
  Script: `ia\medir_deadlocks.py` na pasta temporária (só SELECT, login do `az`, sem senha).
- **17/12/2026 — Passo 2 (código, PUBLICADO na main: `049cb05..1029f54`, deploy ok às 08:49 Brasília).**
  `worker_service.py` (`claim_task`): a conferência "outra task aberta da automação" passa `lock=False`; a de grupo
  exclusivo segue com trava. Índice `uq_tasks_one_open_per_automation` conferido no REGENTE (único, filtrado pelos
  5 status abertos, ativo; 0 automações com 2 tasks abertas). Testes novos: `tests/test_claim_sem_trava.py`
  (2). Suíte: 874 OK.
  **Ponto de partida da medição:** contador acumulado **5.314** em 17/12 11:51 UTC (08:51 Brasília), logo depois
  do deploy. Medir de novo em horário comercial (1 h ou mais) e comparar: taxa por hora = (contador novo − 5.314)
  ÷ horas. Referência anterior: 17 por hora (16/12, 17h) e ~9 por hora de média em 32 h.
  **Como desfazer:** voltar o commit `1029f54` (só código).
  Leituras parciais do contador no mesmo dia (UTC): 11:51 = 5.314; 12:18 = 5.324; 12:29 = 5.324 (+10 em 38 min,
  janela curta demais para concluir; o pico comercial ainda não tinha chegado).
- **17/12/2026 — Passo 3 (código IMPLEMENTADO E TESTADO, NÃO publicado).** Desenho aprovado em
  `docs/DESENHO_PASSO3_CRIACAO_DE_TASK_2026-12-17.md`. `TaskRepository.create_guarded` (savepoint) +
  `OpenTaskAlreadyExists`; as cinco criações (agendador, manual/API, retentativa, gatilho de sucesso, gatilho de
  entrada) conferem com `lock=False` e respondem como sempre à corrida (mesma mensagem). Testes novos em
  `tests/test_criacao_task_sem_trava.py` (15). Suíte: 889 OK. **Só publicar depois de medir o passo 2 em horário
  comercial e do "pode" do Tharles.**
