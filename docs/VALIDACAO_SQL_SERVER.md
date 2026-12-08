# Validação no SQL Server antes de publicar (roteiro)

Os testes automáticos rodam em SQLite e **não pegam erro de SQL Server** (já aconteceu com `.is_(False)`). Este roteiro cobre o que falta.
Nada aqui mexe em produção. A parte 2 só roda num banco de **teste**, e o script recusa o banco do arquivo `.env`.

## Parte 1 — sem banco (pode rodar agora, qualquer máquina com o projeto)

```powershell
.venv\Scripts\python.exe scripts\validar_sql_server.py --saida-sql docs\validacao_migracoes_pendentes.sql
```

Confere: uma única cabeça de migração; gera o T-SQL de **todas as migrações ainda não publicadas** (de `d3f5a7b9c1e2` até `d5f7b9c1e3a6`); compila as consultas da auditoria para o dialeto do SQL Server; varre o código atrás de `.is_(False)` e similares.

Última execução (08/12/2026): **sem erros**. Dois avisos esperados:
- índice filtrado na migração `d9f1a3c5e7b9` (fila de entrada): quem escreve em `queue_items` precisa estar com `QUOTED_IDENTIFIER ON` (o pyodbc do Regente já usa; `sqlcmd` e ferramentas antigas podem falhar com o erro 1934);
- a mesma migração faz um `DELETE` em `queue_items` (apaga só pendente duplicado) e cria o índice sem `ONLINE`: **rodar fora do horário de pico**.

O arquivo `docs/validacao_migracoes_pendentes.sql` é o T-SQL exato: pode entregar ao DBA para ler. Todas as migrações novas só **criam tabelas e índices**; nenhuma altera coluna de tabela existente.

## Parte 2 — banco de teste (precisa de um banco SQL Server de teste)

1. Peça ao DBA um banco de **teste** (vazio, ou cópia da produção restaurada) e um usuário com permissão de criar tabelas nele.
2. Defina as variáveis do banco de teste **na sessão do PowerShell** (não grave em arquivo, não use o `.env`):

```powershell
$env:DB_HOST = "servidor-de-teste"
$env:DB_NAME = "NOME_DO_BANCO_DE_TESTE"
$env:DB_USER = "usuario_de_teste"
$env:DB_PASSWORD = "senha_de_teste"
.venv\Scripts\python.exe scripts\validar_sql_server.py --online --confirmar-banco NOME_DO_BANCO_DE_TESTE
```

3. O script: roda `alembic upgrade head` no banco de teste; confere `alembic_version`; confere o tipo da coluna `audit_events.detail` e os índices; grava, lista (todos os filtros, inclusive `%` e data só com dia) e exporta um evento de auditoria marcado `validacao-sql-server` (e apaga no fim); chama as rotas `/ops/status`, `/ops/protections`, `/ops/errors/grouped`, `/ops/runner-health` e os serviços de batimento, concessão e proteção.
4. Resultado esperado: `RESULTADO: sem erros.` Se aparecer `ERRO`, **não publique**: mande a linha para ajuste.

Trava de segurança: o script recusa se `--confirmar-banco` não for igual ao banco configurado ou se o banco for o do `.env` (testado em `tests/test_validar_sql_server.py`, sem conexão).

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
6. Esta validação ainda **não** foi feita num SQL Server real. Até ela passar, o estado é "pronto para testar", não "pronto para publicar".
