# Validação no SQL Server antes de publicar (roteiro)

Os testes automáticos rodam em SQLite e **não pegam erro de SQL Server** (já aconteceu com `.is_(False)`). Este roteiro cobre o que falta.
Nada aqui mexe em produção. A parte 2 só roda num banco de **teste**, e o script recusa o banco do arquivo `.env`.

## Parte 1 — sem banco (pode rodar agora, qualquer máquina com o projeto)

```powershell
.venv\Scripts\python.exe scripts\validar_sql_server.py --saida-sql docs\validacao_migracoes_pendentes.sql
```

Confere: uma única cabeça de migração; gera o T-SQL de **todas as migrações ainda não publicadas** (de `d3f5a7b9c1e2` até `e6a8c0d2f4b7`); compila as consultas da auditoria para o dialeto do SQL Server; varre o código atrás de `.is_(False)` e similares.

Última execução (08/12/2026): **sem erros**. Dois avisos esperados:
- índice filtrado na migração `d9f1a3c5e7b9` (fila de entrada): quem escreve em `queue_items` precisa estar com `QUOTED_IDENTIFIER ON` (o pyodbc do Regente já usa; `sqlcmd` e ferramentas antigas podem falhar com o erro 1934);
- a mesma migração faz um `DELETE` em `queue_items` (apaga só pendente duplicado) e cria o índice sem `ONLINE`: **rodar fora do horário de pico**.

O arquivo `docs/validacao_migracoes_pendentes.sql` é o T-SQL exato: pode entregar ao DBA para ler. Todas as migrações novas só **criam tabelas e índices**, exceto `e6a8c0d2f4b7` (`exit_code` para BIGINT, que na produção já é bigint e não faz nada).

## Parte 2 — SQL Server de teste (Docker na própria máquina, sem DBA)

Feito em 08/12/2026 com SQL Server 2022 (Developer) em container. **Resultado: sem erros** (detalhes no fim desta parte).

1. Subir o container (a senha é inventada na hora; é só para este banco descartável) e criar o banco e um usuário com schema padrão `orkaflow`, como o usuário da produção:

```powershell
$pw = "Troque-Esta-Senha-1!"
docker run -d --name regente-sqlserver-teste -e ACCEPT_EULA=Y -e "MSSQL_SA_PASSWORD=$pw" -e MSSQL_PID=Developer -p 127.0.0.1:14333:1433 mcr.microsoft.com/mssql/server:2022-latest
# espere ~20 s (docker logs regente-sqlserver-teste: "ready for client connections"), depois:
docker exec regente-sqlserver-teste /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P $pw -Q "CREATE DATABASE regente_teste"
docker exec regente-sqlserver-teste /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P $pw -Q "CREATE LOGIN teste_orka WITH PASSWORD='$pw', CHECK_POLICY=OFF; USE regente_teste; EXEC('CREATE SCHEMA orkaflow'); CREATE USER teste_orka FOR LOGIN teste_orka WITH DEFAULT_SCHEMA=orkaflow; ALTER ROLE db_owner ADD MEMBER teste_orka"
```

2. Rodar a validação com as variáveis do banco de teste **na sessão** (nunca no `.env`):

```powershell
$env:DB_HOST = "127.0.0.1"; $env:DB_PORT = "14333"; $env:DB_NAME = "regente_teste"; $env:DB_USER = "teste_orka"; $env:DB_PASSWORD = $pw
.venv\Scripts\python.exe scripts/validar_sql_server.py --online --confirmar-banco regente_teste
```

O banco vazio é preparado sozinho no estado "produção de hoje" (tabelas dos modelos, menos as que as migrações pendentes criam, marcado em `d3f5a7b9c1e2`); aí roda `alembic upgrade head`, que aplica **só as migrações novas**, como na produção. Depois grava, lista (todos os filtros, `%` escapado, data só com dia), exporta CSV e chama as rotas `/ops` e os serviços novos.

3. Para parar e apagar tudo: `docker rm -f regente-sqlserver-teste`.

Alternativa sem Docker: um banco de teste que o DBA criar, com as mesmas variáveis. O script recusa o banco do `.env` e recusa se `--confirmar-banco` não bater com `DB_NAME`.

**Resultado de 08/12/2026 (SQL Server 2022 em container):**
- as 13 migrações pendentes aplicaram sem erro; `audit_events.detail` ficou `varchar(max)`; os 4 índices foram criados;
- gravação, lista com todos os filtros, CSV e as 4 rotas `/ops` funcionaram;
- API completa no ar contra esse banco: 55 rotas GET de listagem sem nenhum erro 5xx; criar e apagar item gravou o nome na auditoria; 60 criações em paralelo geraram exatamente 60 registros de auditoria, sem perda;
- **não coberto nesse teste:** volume e dados reais da produção e as telas do front contra esse banco (o front é o mesmo; só a API muda). O teste com dados reais está logo abaixo.

**Resultado de 08/12/2026 com uma cópia dos dados reais da produção (somente leitura na produção):**
- Cópia do schema `orkaflow` para o container local: 41 tabelas, 1.018.585 linhas, na revisão `d3f5a7b9c1e2` (a de hoje na produção). `task_logs` veio só com as 500 mil linhas mais recentes (na produção são cerca de 18,5 milhões); anexos (arquivos) não foram copiados.
- As 12 migrações pendentes aplicaram sem erro, uma a uma, em **cerca de 64 segundos no total**. A mais lenta foi a do índice único filtrado da fila (11 s, a tabela é nova e vazia); as demais levaram de 3 a 9 s. Nenhuma migração mexe nas tabelas grandes (`task_logs`, `tasks`), só cria tabelas e índices novos, por isso o tempo não cresce com as 18 milhões de linhas.
- API no ar contra essa cópia: 55 rotas GET de listagem, 0 erros 5xx. As mais lentas: automation-health 3,0 s, dashboard/hourly-load 1,8 s, dashboard/overview 1,7 s, runners/overview 1,5 s; as demais abaixo de 1,3 s (container local, com 500 mil linhas de log).
- Auditoria funcionando com dados reais: criar e apagar gravou os registros, filtros e CSV responderam, contadores de `/ops/status` sem perdas.
- **Descoberta, já existia antes desta entrega:** na produção `task_telemetries.exit_code` é `bigint` (há 5 linhas com código de saída do Windows 3221225786), mas o modelo declara `Integer`. Não afeta o que vai ser publicado; vale alinhar o modelo depois.
- **Ainda não coberto:** as telas do front contra esse banco e a lentidão com o volume completo de `task_logs` (18,5 milhões).

## Parte 3 — conferência manual no ambiente de teste (30 minutos)

Suba o backend e o front novos apontando para o banco de teste migrado e confira, logado como administrador:

| Onde | O que fazer | Esperado |
|---|---|---|
| Administração > Auditoria | criar e apagar uma variável de ambiente | duas linhas com o nome da variável e "Deu certo" |
| Administração > Auditoria | filtrar por usuário, período "Hoje", resultado "Deu erro", buscar `%` | sem erro; lista coerente |
| Administração > Auditoria | Exportar CSV e abrir no Excel | acentos corretos, separador `;`, sem fórmula executada |
| Credenciais | revelar uma senha | aparece "Revelou a senha" na auditoria |
| Health / Runners | abrir as telas | cartões de saúde da máquina e de erros agrupados carregam; banner sem aviso falso |
| Integração | criar um token "Operar" e outro "Somente consulta" | o "Somente consulta" recebe 403 ao tentar `/audit` e ao criar algo |
| Qualquer tela | olhar `GET /api/v1/ops/status`, campo `audit` | `written` sobe; `failed` e `dropped` ficam em 0 |

## Parte 4 — ordem na produção e como desfazer

1. **Fora do horário de pico:** rodar as migrações (`alembic upgrade head`) no banco de produção. O backend antigo continua funcionando com o banco migrado.
2. Publicar o backend; depois o front; depois o worker, uma máquina por vez (começando pela SRVVM824).
3. Depois de publicar, olhar `GET /api/v1/ops/status`: `schema.status` = `ok` e `audit.failed`/`audit.dropped` = 0.
4. Nada de novo liga sozinho, exceto a auditoria e os avisos na tela. Os recursos opcionais (retentativa inteligente, disjuntor, quarentena, concessão única, trava de espera) ficam desligados até alguém ligar a variável de ambiente correspondente.
5. **Desfazer a auditoria sem perder dados:** `AUDIT_EVENTS_ENABLED=false` e reiniciar o backend. **Não** volte a migração `d5f7b9c1e3a6`: isso apaga a tabela e a trilha.
6. A validação passou num SQL Server 2022 de teste (Docker). Falta só o ensaio com dados reais: se possível, restaurar uma cópia da produção num banco de teste e repetir a Parte 2 para medir o tempo das migrações.
