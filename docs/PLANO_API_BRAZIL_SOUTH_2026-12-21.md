# Plano: levar a API do Regente para Brazil South (desenho, 21/12/2026)

Estado: **só desenho**. Nada foi criado nem alterado no Azure. Cada passo no Azure pede prévia e "ok" do Tharles.

## Por que
A API de produção (`orkaflow-backend`, plano B2) roda em **West US 3** e o banco (`alzbdsqlbi`, banco `REGENTE`) está em **Brazil South**.
Cada comando SQL é uma ida e volta entre os Estados Unidos e o Brasil.

Medido em 21/12/2026 (5 chamadas cada, a partir do computador do Tharles):

| Chamada | API nos EUA | App antigo no Brasil (`orkaflow-backend-br`) |
|---|---|---|
| `/api/v1/version` (sem banco) | ~0,75 s | ~0,29 s |
| `/api/v1/health` (com banco) | ~1,7 s | ~0,28 s |
| custo da checagem de banco | ~0,95 s | ~0,01 s |

Amostra de bloqueios (13 min + 5 min, só leitura): as sessões que seguram a fila de espera são transações do backend
abertas por 12 a 20 s, paradas entre um comando e o próximo. Espera por trava: 6.203 s em 24 h (85% da espera total).
Não é falha de código: é o tempo de ida e volta multiplicado pelos comandos de cada transação.

Esperado depois: ida e volta de ~190 ms para ~2 ms; transações de segundos viram dezenas de milissegundos.
O ganho exato só se vê medindo depois (Query Store: espera por trava, heartbeat, deadlocks).

## O que existe hoje (lido do Azure, 21/12/2026)
- `orkaflow-backend`: West US 3, plano ASP-BDSQLBI-9c52 (B2), v3.16.5.0, banco REGENTE, ENABLE_WORKER_API=true.
  Sem domínio próprio: só `orkaflow-backend-bnbybhhrbwf3fxhx.westus3-01.azurewebsites.net`.
  Comando de inicialização: sobe `app.workers.main` (despachante, vigia, agendador) junto com o uvicorn.
- `orkaflow-backend-br`: Brazil South, plano ASP-BDSQLBI-brs (B1), **v3.9.7 (18/11)**, modo só painel,
  banco antigo DW-ALZ, ENABLE_WORKER_API=false. Instalação velha, não serve como está.
- Deploy: GitHub Actions `main_orkaflow-backend.yml` publica em `orkaflow-backend` com um publish profile (secret).
- O endereço da API está gravado: no `auth.json` de cada máquina (worker, sem troca pelo servidor), no
  `VITE_API_URL` do front (fixado no build), nos conectores MCP e na telemetria do Claude Code.

## Fases
1. **App novo em Brazil South (reversível, nada aponta para ele).**
   Plano ASP-BDSQLBI-brs de B1 para B2 (mesma classe da produção) e app novo no plano, Python 3.12 Linux,
   mesmas configurações da produção copiadas pelo `az` sem mostrar valores, mas **só uvicorn, sem `app.workers.main`**
   (o despachante tem trava de liderança, mas não vamos arriscar dois). Deploy do mesmo código (retarget do workflow
   ou `az webapp deploy`). Conferir `/health`, `/version`, login e uma tela.
2. **Worker: troca de endereço pelo servidor (nova versão, desligada por padrão).**
   O heartbeat devolve o endereço novo; o worker testa `/health` nele, grava no `auth.json` e passa a usá-lo; se falhar, fica no antigo.
   Entrega pelo pacote do Regente (RPA14 já; VM824 e Linux dependem do Git; RPA08 em quarentena).
   Alternativa sem código: editar o `auth.json` das 4 máquinas à mão.
3. **Corte (com o Tharles presente).**
   Parar os serviços de fundo na API dos EUA, ligar no Brasil, empurrar o endereço novo às máquinas, publicar o front com
   `VITE_API_URL` novo, ajustar CORS, MCP e telemetria. A API dos EUA continua de pé como porta de entrada para as máquinas que ainda não trocaram.
4. **Depois de 1 semana estável:** desligar a API dos EUA e apagar o plano B2 de lá (o custo líquido fica parecido com o de hoje).

## Volta atrás
Até a fase 3, nada muda para os usuários. No corte: religar os serviços de fundo na API dos EUA e empurrar o endereço antigo.

## Riscos e pontos em aberto
- Máquinas offline no corte (RPA08) ou presas ao Git (VM824, Linux) precisam de ajuste manual.
- Secret novo no GitHub (publish profile) ou deploy manual.
- Custo de B2 em Brazil South não confirmado; confirmar no preço do Azure antes da fase 1.
- Domínio próprio para a API (ex.: `api.` do domínio da empresa) evitaria nova troca de endereço no futuro; exige DNS e certificado e é um pedido à TI.

## Medição antes e depois
Query Store 24 h: espera por trava (hoje 6.203 s), heartbeat (17,8 mil execuções, 1.931 s), log de task e de máquina, contador de deadlocks.
Amostra de bloqueios: `ia\raiz_bloqueios.py` e `ia\amostrar_bloqueios2.py` (pasta temporária da sessão).

## Diário
- **21/12/2026 — Fase 1 feita (autorizada pelo Tharles).** Plano `ASP-BDSQLBI-brs` de B1 para B2. App `orkaflow-regente-br`
  (Brazil South, Python 3.12 Linux, always on, HTTPS) com as configurações da produção copiadas por arquivo temporário
  (apagado) e `ENABLE_WORKER_API=false`; só uvicorn, sem `app.workers.main`. Código 3.16.5.0 (commit `1e43ff8`) por
  `az webapp deploy` (zip). Conferido: `/version` 3.16.5.0, `/health` com banco `ok`, modo `panel_only`.
  Medido (5 chamadas): `/health` ~0,27 s no Brasil contra ~1,7 s nos EUA; `/version` ~0,29 s contra ~0,74 s.
  Produção, máquinas, painel e MCP não foram tocados. Falta: login e uma tela na cópia (precisa de usuário), fase 2 em diante.

## Fase 2 — desenho da troca de endereço pelo servidor (21/12/2026, só desenho)
Molde: `app/runtime/token_rotation.py` do worker (troca de token pelo heartbeat, com etapa guardada em disco).
- **Onde o endereço mora na máquina:** só em `auth.json` (`base_url`). O launcher, o pacote e o envio de logs leem dele.
- **Backend (sem migração):** chave em `system_settings` com JSON `{url, runner_ids}`, rota de administrador
  `PUT /settings/workers/api-url` com prévia, e o heartbeat devolve `api_base_url` só às máquinas listadas.
  Desligado por padrão (chave vazia = nada muda).
- **Worker (novo módulo `api_url_switch.py`):** com o worker ocioso e sob o supervisor, ao receber `api_base_url` diferente do atual:
  1. testa o endereço novo pela própria máquina (`/health` e autenticar com o token do runner); se falhar, nada muda e tenta de novo em 10 min;
  2. grava em `auth.json` o novo `base_url` e guarda o antigo em `previous_base_url` (etapa em disco);
  3. sai (código 0) e o supervisor reabre já no endereço novo.
  **Rede de segurança:** na partida com `previous_base_url`, se os 3 primeiros heartbeats falharem em 5 min, volta ao endereço antigo sozinho.
- **Ordem no corte (só um conjunto de serviços de fundo de cada vez):**
  1. na cópia do Brasil, ligar `ENABLE_WORKER_API=true` com serviços de fundo ainda desligados (as duas APIs falam com o mesmo banco);
  2. empurrar o endereço novo à RPA14 (já no worker com o recurso), conferir heartbeat, tasks e logs;
  3. demais máquinas: VM824 e Linux (worker antigo, sem o recurso) por edição manual do `auth.json`; RPA08 quando sair da quarentena;
  4. com todas no Brasil: parar os serviços de fundo na API dos EUA e ligar na do Brasil (cerca de 1 min sem despacho);
  5. front (`VITE_API_URL`), CORS, MCP e telemetria.
- **Testes:** worker (endereço igual, sonda falha, sonda ok, queda no meio, volta automática, sem supervisor, task em andamento)
  e backend (heartbeat devolve só às máquinas listadas; chave vazia não devolve).
- **Esforço:** meio a um dia de código e testes, mais a entrega do worker. Nada vale antes de o worker novo chegar às máquinas.
