# Desenho: passo 3 do plano de escala do banco (criação de task sem a trava redundante)

Criado em 17/12/2026. **Status: aguardando "Aprovado". Nada foi alterado no código nem no banco.**
Continuação de `docs/PLANO_ESCALA_BANCO_2026-12-15.md`. Este é o passo mais sensível do plano: só implementar
depois de medir o passo 2 e de o Tharles dizer "pode".

## O que o código faz hoje

Cinco lugares criam task seguindo o mesmo padrão "confere e depois cria":

| Onde | Arquivo e linha | Se já existe task aberta |
|---|---|---|
| Agendador | `scheduler_engine_service.py:427` (`_create_task`) | devolve `OUTCOME_RETRY` ("nova execução aguardando"); tenta de novo no próximo ciclo |
| Criação manual / API | `task_service.py:538` (`create_manual_task`) | `ValidationException("Ja existe task aberta para esta automacao ...")` |
| Retentativa | `retry_service.py:121` | `_skip(...)` ("já existe a task #N aberta para a automação") |
| Gatilho de sucesso | `automation_trigger_service.py:176` | grava aviso no log da task mãe e não cria |
| Gatilho de entrada (fila) | `input_trigger_service.py:246` | marca `needs_task` e cria a próxima quando a atual terminar; a criação em si passa pelo item "manual" |

A conferência usa `WITH (UPDLOCK, ROWLOCK, HOLDLOCK)`, que trava uma **faixa** de `tasks` (todas as tasks abertas
da automação) até o fim da transação. É o que se enrosca com o claim do worker e com outras criações.
O passo 2 já tirou essa trava do claim.

## Por que dá para tirar

O índice único `uq_tasks_one_open_per_automation` (único, filtrado pelos 5 status abertos, conferido no REGENTE em
17/12/2026) já impede duas tasks abertas por automação, **mesmo sem a trava**. Hoje a trava só serve para a
conferência amigável vir antes do erro do índice.

## O ponto de atenção (por isso é um passo à parte)

Hoje **nenhum** dos cinco lugares trata o erro do índice único. Sem a trava, se duas requisições passarem juntas
pela conferência, a segunda falha no `INSERT` com `IntegrityError` e viraria erro 500 (manual) ou exceção solta
(agendador, retentativa, gatilho). Por isso é preciso tratar o erro, **com a mesma mensagem e o mesmo resultado de
hoje**.

O projeto já usa exatamente esse padrão nos locks (`lock_service.py`, linhas 74 a 89): `begin_nested()` (savepoint)
e, no `IntegrityError`, devolve a mesma mensagem de negócio.

## O que muda

1. **`TaskRepository`** ganha um método novo, `create_guarded(data)`, que cria a task dentro de um savepoint e, se o
   banco recusar por causa do índice `uq_tasks_one_open_per_automation`, levanta `OpenTaskAlreadyExists`
   (exceção nova e pequena). Qualquer outro `IntegrityError` é relançado como está (não escondemos outros erros).
   O método `create` atual **não muda** (outros fluxos continuam usando).
2. Nos cinco lugares:
   - a conferência passa a `lock=False` (parâmetro do passo 1);
   - a criação da task passa a `create_guarded`;
   - ao receber `OpenTaskAlreadyExists`, cada lugar devolve **o mesmo resultado de hoje**:
     - agendador: `OUTCOME_RETRY`, com a mesma mensagem (relê a task aberta para citar o número);
     - manual: `ValidationException` com a mesma mensagem;
     - retentativa: `_skip(...)` com a mesma mensagem;
     - gatilho de sucesso: mesmo aviso no log da task mãe, sem criar;
     - gatilho de entrada: já cai no `except` de `_ensure_task` e marca `needs_task = True` (sem mudança).
3. Nada de migração, nada de dado, nenhuma regra de negócio nova.

## O que NÃO muda

- Claim do worker (passo 2), grupos exclusivos (`get_reserved_task_for_exclusive_groups`, `has_active_lock_for_exclusive_groups`)
  e locks (passo 4), repetição em deadlock (passo 5).
- O método `TaskRepository.create` e todos os outros chamadores dele.
- A conferência amigável continua existindo (só sem trava): no caso normal, a mensagem sai dela, como hoje.

## Riscos e como os cubro

| Risco | Cobertura |
|---|---|
| Corrida passa a gerar erro do índice em vez de esperar | Tratado em cada um dos 5 lugares, com teste de cada um |
| Capturar um `IntegrityError` que não é desse índice | Só trata se a mensagem citar `uq_tasks_one_open_per_automation` (ou a coluna, no SQLite); o resto é relançado |
| Savepoint no SQL Server | Já usado em produção nos locks, tarefa de telemetria e rotação de token |
| A task criada pela metade ficar na sessão | O `begin_nested()` desfaz o savepoint e remove o objeto pendente |
| Gatilho cria filho e depois falha | O savepoint cobre só o `INSERT` da task; o resto do fluxo continua como hoje |

## Testes (antes de publicar)

1. `create_guarded`: com índice único de verdade criado no SQLite dos testes (o SQLite aceita índice único
   filtrado), a segunda criação para a mesma automação levanta `OpenTaskAlreadyExists` e a primeira continua intacta.
2. `create_guarded`: outro `IntegrityError` (por exemplo, chave estrangeira) **não** vira `OpenTaskAlreadyExists`.
3. Um teste por lugar (5), simulando a corrida (conferência diz "livre" e o `INSERT` é recusado): o resultado e a
   mensagem são os de hoje.
4. As conferências dos cinco lugares chamam `get_open_task_for_automation(..., lock=False)`.
5. Teste de concorrência com duas sessões na mesma automação: no máximo uma task aberta no final, sem exceção solta.
6. Suíte inteira (874 testes e os novos).
7. SQL compilado para SQL Server: sem `HOLDLOCK` nas conferências desses lugares.

## Medir e observar

- Deadlocks por hora (contador acumulado e Database Status) em horário comercial, comparando com o passo 2.
- Observar **um dia útil** antes de seguir: erros 500 em `POST /tasks`, mensagens "Já existe task aberta" no log
  das tasks, execuções do agendador com `RETRY`, e se os agendamentos seguem disparando no horário.
- Atenção especial ao vigia do Insumos (cria task a cada 2 minutos pela RPA14).

## Como desfazer

Voltar o commit (só código, sem migração, sem dado).

## O que preciso do Tharles

1. "Aprovado" neste desenho.
2. Medir o passo 2 antes (o plano manda). Primeira leitura em 17/12: contador 5.314 às 08:51 e 5.324 às 09:18
   (10 em 27 min, janela curta demais). Falta a medição de horário comercial, por 4 a 6 horas.
