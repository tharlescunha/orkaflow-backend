# Desenho: passo 2 do plano de escala do banco (claim do worker sem a trava redundante)

Criado em 16/12/2026. **Status: aguardando "Aprovado". Nada foi alterado no código nem no banco.**
Continuação de `docs/PLANO_ESCALA_BANCO_2026-12-15.md` (passo 1 medido em 16/12: caiu de 19 deadlocks em 15 min
para 17 em 60 min, mas não zerou).

## O que o código faz hoje

No `claim_task` (`app/services/worker_service.py`, linhas 921 a 926) o worker, antes de assumir uma task, pergunta:
"existe **outra** task aberta desta automação, além desta?" (`get_open_task_for_automation(..., exclude_task_id=task.id)`).
Essa consulta usa `WITH (UPDLOCK, ROWLOCK, HOLDLOCK)`: o SQL Server trava uma **faixa** da tabela `tasks`
(todas as tasks abertas daquela automação) até o fim do claim, que também adquire locks e grava a task.
Quem cria uma task nova para a mesma automação (agendador, gatilho, retentativa, manual) esbarra nessa faixa,
e duas requisições na mesma região se seguram uma à outra. O banco derruba uma (deadlock, erro 1205).

## Por que a trava é redundante

O índice único filtrado `uq_tasks_one_open_per_automation` (migração `2c8e1f4a6b90`, mantido na `b7e4c2a91f10`)
garante no banco: **no máximo uma task aberta por automação** (waiting, scheduled, ready, running,
stop_requested). A task que está sendo assumida já é essa uma. Logo "existe outra, além desta" é **sempre falso**
quando o índice existe. Em 15/12/2026 não havia nenhuma automação com duas tasks abertas.

## O que muda

Só uma linha de comportamento: no `claim_task`, a primeira consulta passa a usar `lock=False`
(parâmetro que o passo 1 já criou). Ela continua existindo como leitura de segurança, com a mesma mensagem
("Automacao ja possui outra task aberta."), mas sem travar a faixa.

```python
if self.task_repository.get_open_task_for_automation(
    task.automation_id,
    exclude_task_id=task.id,
    lock=False,          # o índice único uq_tasks_one_open_per_automation é quem garante a regra
):
```

## O que NÃO muda

- `get_reserved_task_for_exclusive_groups` no claim (linha 928) **continua com trava**. A exclusão por grupo
  exclusivo não tem índice único próprio (atravessa automações), então ela só é tratada no **passo 4**.
- Locks (`acquire_for_task`), capacidade do runner, UPDATE condicional do claim (WAITING + rowcount), reserva do
  pool de credenciais: tudo igual.
- Nenhuma migração, nenhum dado do banco, nenhuma regra de negócio.
- Todos os outros chamadores de `get_open_task_for_automation` (agendador, gatilhos, retentativa, criação manual)
  seguem com trava. Eles são o passo 3.

## Risco

- **Corrida do claim:** impossível criar duas tasks abertas para a mesma automação, porque o índice rejeita.
  O pior caso teórico seria o índice ter sido removido, e eu confiro que ele existe no REGENTE antes de publicar
  (só leitura).
- **Dois claims da mesma task:** já tratados pelo `UPDATE ... WHERE status = WAITING` + `rowcount`, que não muda.
- Risco baixo. O ganho também é modesto: remove uma das fontes de deadlock, não todas.

## Testes (antes de publicar)

1. Teste novo: `claim_task` chama `get_open_task_for_automation` com `lock=False` e chama
   `get_reserved_task_for_exclusive_groups` com o padrão (com trava).
2. Teste novo: o SQL de `get_open_task_for_automation(lock=False)` compilado para SQL Server não leva `HOLDLOCK`
   (já existe do passo 1; só confirmo que continua passando).
3. Os testes existentes de claim (`test_concurrency_watchdog`, `test_integracao_junho`,
   `test_credential_pool_claim`, `test_runner_nunca_bloqueado`) continuam passando; a regra "outra task aberta
   recusa o claim" continua coberta.
4. Suíte inteira (872 testes, uns 150 s).
5. Conferir no SQL Server (só leitura): o índice `uq_tasks_one_open_per_automation` existe e é filtrado pelos
   cinco status abertos.

## Medir depois de publicar

- Deadlocks na última hora no Database Status e o contador acumulado, em horário comercial, comparando com a
  medição de 16/12 (17 em 60 min; contador 5.123).
- Queries 491 e 533 do Query Store (espera por trava).
- Observar o painel e as filas por algumas horas: nada deve mudar para o usuário.

## Como desfazer

Voltar o commit (só código). Sem migração, sem dado.

## Alternativa (opcional, antes de implementar)

Capturar por um dia os deadlocks reais (script `deadlocks_regente.py`, sessão de eventos em memória, até 4 MB,
nenhuma tabela) para ver **quem trava quem** e confirmar que o claim é uma das fontes principais. Cria uma
definição de sessão de eventos no REGENTE, então só com seu "ok". Não é necessário para o passo 2.
