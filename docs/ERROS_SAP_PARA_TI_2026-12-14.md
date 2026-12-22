# Erros de SAP nas máquinas de robôs — para a TI (14/12/2026)

> **ATUALIZAÇÃO (22/12/2026): item 1 RESOLVIDO.** A TI liberou o TCP 3200 do RPA14 para sapprd e sapqas em 14/12/2026 e as automações de SAP voltaram a rodar nele (ex.: lançamento no SAP e aprovação de pedidos em 22/12). Os itens da seção 3 (rede/certificado que não são SAP) seguem como estavam. Texto abaixo mantido como registro do pedido original.

Máquinas com SAP GUI: **SRVPMW01RPA14** (RPA14) e **SRVVM824**. A máquina Linux não usa SAP.

## 1. SRVPMW01RPA14 — não consegue abrir o SAP (principal)

**Mensagem exata do SAP GUI**, vista na tela da máquina em 14/12/2026 08:20:

> Erro de distribuição de carga trabalho no logon 88: não é possível conectar ao servidor de mensagens (rc=9)

- O SAP Logon abre, mas a máquina **não alcança o servidor de mensagens do SAP** (logon por grupo de carga, "logon 88").
- O robô espera cerca de 2 minutos por tentativa, tenta 3 vezes e falha com
  `Falha no login SAP: Tempo limite atingido sem login ou erro detectado`.
- Quando começou: no histórico listado, a falha de login já aparece em 12/12 às 22:00 (ZSDT0051 e ZSDT0060) e se repete em **toda** execução com SAP desde então (ZCONF entrada e saída, ME2L, ZSDT0051, ZSDT0060, ZMM0166). Não verifiquei antes de 12/12. Automações sem SAP (Salesforce, SharePoint) rodam normalmente na mesma máquina, então a máquina e o robô estão bem.
- Exemplos de tasks (Regente): 96759, 96747, 96733 (ZMM0166), 96731 (ZCONF saída), 96718 (ZCONF entrada), 96691 (ZSDT0060), 96680 (ZSDT0051), 96639 (ME2L).
- **Teste de rede feito hoje às 08:27 (diagnóstico do Regente, task 96778), a partir do RPA14:**
  - `sapprd` (10.100.50.100) porta **TCP 3200**: **não conectou (timed out)**.
  - `sapqas` (10.100.51.36) porta **TCP 3200**: **não conectou (timed out)**.
  - Na mesma hora, HTTPS para o Regente, DeskManager, Salesforce e Microsoft respondeu 200. Firewall do Windows desligado e proxy do Windows desligado. O SAP GUI está instalado (8000.1.2.1161) e o scripting está habilitado.
  - Conclusão: o bloqueio está **entre o RPA14 e o SAP** (firewall ou rota da rede), não na máquina.
- Pedido à TI: liberar a partir de **SRVPMW01RPA14 (10.50.157.202)** o acesso **TCP 3200 para 10.100.50.100 (sapprd) e 10.100.51.36 (sapqas)**, e conferir o acesso ao servidor de mensagens do SAP (porta 36xx) usado no logon por grupo de carga ("logon 88").

## Prova lado a lado (diagnóstico do Regente, 14/12/2026 08:27 a 08:38)

| Teste | SRVPMW01RPA14 | SRVVM824 |
|---|---|---|
| TCP 3200 para sapprd (10.100.50.100) | **falhou (timed out)** | conectou em 15 ms |
| TCP 3200 para sapqas (10.100.51.36) | **falhou (timed out)** | conectou em 9 ms |
| Acesso web (Regente, DeskManager, Salesforce, Microsoft) | ok | ok |
| SAP GUI instalado e scripting habilitado | ok (8000.1.2.1161) | ok (8000.1.0.1161) |
| Firewall e proxy do Windows | desligados | desligados |
| Resultado geral | 83 testes, **2 falhas** | 50 testes, **0 falhas** |

Mesmas portas, mesmos destinos: uma máquina conecta e a outra não. O bloqueio está na rede/firewall do **RPA14**, não no SAP.
Tasks do teste no Regente: 96778 (RPA14) e 96789 (VM824).

Teste para a TI repetir em cada máquina (PowerShell):

    Test-NetConnection 10.100.50.100 -Port 3200
    Test-NetConnection 10.100.51.36 -Port 3200

Esperado depois da liberação: `TcpTestSucceeded : True`.

## 2. SRVVM824 — rede OK; falhas pontuais são de robô, não de rede

Hoje o diagnóstico passou 50/50 (rede, SAP GUI e sessão). As falhas de ontem nessa máquina não são de conexão:

- 13/12 10:12 — ME2L: `Falha no login SAP: Tempo limite atingido` (task 95910).
- 13/12 11:04 e 11:28 — ME2L e ZSDT0060 encerradas pelo worker: 600 s sem nenhuma saída, travadas (tasks 95950 e 95962).
- 13/12 13:00 e 13:29 — ZSDT0060: o SAP **abriu normalmente** ("Sessão SAP aberta"), mas o robô falhou ao salvar o relatório na janela "Salvar como" do Windows (tasks 96025 e 96050).
- Hoje (14/12) nenhuma automação SAP rodou nesta máquina ainda (só Salesforce, Insumos e Estoque).

## 3. Outros itens de rede/certificado (não são SAP) vistos no RPA14

- 12/12 18:02–18:34: `CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain` ao chamar `api.desk.ms` (Deskmanager) e `SSLError` na API do FOB. Parece inspeção HTTPS do firewall: o certificado raiz interno provavelmente não está instalado/confiado pelo Python desta máquina (hipótese, não confirmada). Tasks 95286, 95266, 95296.
- 12/12 22:20 e 22:30: login recusado na API do FOB (`HTTP 415`) — pode ser da própria API.

### Reproduzido em 14/12/2026 às 10:35:52 (para a TI capturar no firewall)

- Origem: **SRVPMW01RPA14 (10.50.157.202)**, Python do robô "DeskManager – ETL completo" (task 96875).
- Destino: `https://api.desk.ms:443/Login/autenticar`.
- Erro: `SSLCertVerificationError: certificate verify failed: self-signed certificate in certificate chain`.
- O mesmo teste do diagnóstico (que usa o repositório de certificados do Windows) respondeu 200 para o DeskManager na mesma máquina. Ou seja, o Windows confia no certificado que chega, mas o Python do robô não: é o padrão de **inspeção HTTPS** (o firewall troca o certificado por um da CA interna).
- Dois caminhos: a TI excluir `api.desk.ms` da inspeção HTTPS, ou o robô passar a usar os certificados do Windows (já feito no robô da FOB em 12/12, que hoje funciona).
- Já resolvido: login da API da FOB (task 96876) hoje autenticou e está atualizando eixos normalmente.

## Evidências
- Print da tela do RPA14 com o erro do SAP GUI: ver task em execução no Regente (aba Runners, tela da máquina).
- Todas as tasks acima podem ser abertas no Regente pelo número.
