# Integração da telemetria do Claude Code com o Regente

Objetivo: a tela **AI Usage** do Regente mostrar o consumo real de tokens do time (por pessoa, projeto e modelo),
a releitura de projeto e as economias possíveis. Hoje a tela usa **dados de exemplo**
(`orkaflow-frontend/src/pages/ai-usage/ai-usage-sample-data.ts`). Este documento diz como ligar os dados reais.

Estado em 09/12/2026: **backend e frontend publicados no Azure**, migração `b9d1f3a5c7e8` aplicada em produção, `TELEMETRY_INGEST_TOKEN` definido no Azure
e a tela AI Usage já lê `GET /api/v1/ai-usage/summary` (sem telemetria, mostra "Ainda não chegou telemetria", com a tela de exemplo à parte).
Falta: o Owner da conta Team colar a configuração gerenciada abaixo (o endereço já está nela) e, se quiser a rota também no Linux, atualizar o servidor.

**Achado do teste de 08/12:** o Claude Code 2.1.310 criou o cache com validade de **1 hora** (`cache_creation_1h_tokens`), não de 5 min.
A regra "cache recriado após pausa" usa 1 h quando a chamada anterior criou cache de 1 h, e 5 min no caso contrário. Os textos da tela
que falam em "pausa acima de 5 minutos" devem ser ajustados para "pausa maior que a validade do cache".

## 1. Como os dados chegam

O Claude Code tem exportação de telemetria no padrão OpenTelemetry (OTLP). Ela é opt-in e fica desligada até alguém configurar.
Quando ligada, **cada Claude Code de cada analista envia sozinho** os números ao endereço configurado. Ninguém baixa nem envia arquivo.

```
Claude Code (máquina do analista) ──OTLP/HTTP──► Regente (API) ──► banco ──► tela AI Usage
```

- **Quando envia:** métricas a cada 60 s (padrão, ajustável por `OTEL_METRIC_EXPORT_INTERVAL`); eventos a cada 5 s
  (`OTEL_LOGS_EXPORT_INTERVAL`). Os envios são em lote e só acontecem com o Claude Code aberto. A tela fica defasada em minutos, não em horas.
- **O que envia:** métricas (tokens, custo estimado, tempo ativo, sessões, linhas, commits) e eventos (cada chamada ao modelo, cada ferramenta usada,
  compactação, erros). Testado em 08/12/2026 contra um receptor local: chegaram tokens de entrada, saída, cache lido e cache criado (5 min e 1 h),
  modelo, esforço, duração, e-mail, organização, sessão e, com a opção ligada, repositório (url, dono, nome, provedor).
- **O que NÃO envia (por padrão):** o texto dos pedidos e das respostas (vem `<REDACTED>`; só o tamanho), parâmetros de ferramentas,
  conteúdo de arquivos. Não ligar `OTEL_LOG_USER_PROMPTS`, `OTEL_LOG_ASSISTANT_RESPONSES`, `OTEL_LOG_TOOL_CONTENT` nem `OTEL_LOG_RAW_API_BODIES`.

## 2. O que o dono da conta Team precisa configurar

Só o Owner/Primary Owner da organização Team consegue. Caminho: **claude.ai > Admin Settings > Claude Code > Managed settings**
(configurações gerenciadas pelo servidor; exige Claude Code 2.1.38 ou mais novo nas máquinas). Colar:

```json
{
  "env": {
    "CLAUDE_CODE_ENABLE_TELEMETRY": "1",
    "OTEL_METRICS_EXPORTER": "otlp",
    "OTEL_LOGS_EXPORTER": "otlp",
    "OTEL_EXPORTER_OTLP_PROTOCOL": "http/json",
    "OTEL_EXPORTER_OTLP_ENDPOINT": "https://orkaflow-backend-bnbybhhrbwf3fxhx.westus3-01.azurewebsites.net/api/v1/telemetry/otlp",
    "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=Bearer <token de ingestão>",
    "OTEL_METRICS_INCLUDE_REPOSITORY": "true",
    "OTEL_METRICS_INCLUDE_VERSION": "true",
    "OTEL_METRICS_INCLUDE_ENTRYPOINT": "true"
  }
}
```

Observações:
- **Endereço já definido (09/12/2026):** o backend do Regente no Azure, `https://orkaflow-backend-bnbybhhrbwf3fxhx.westus3-01.azurewebsites.net`.
  Use o endpoint acima **sem** `/v1/logs` no fim: o Claude Code acrescenta `/v1/metrics` e `/v1/logs` sozinho, e a rota do Regente aceita os dois.
- **Token de ingestão:** já está definido no Azure (`TELEMETRY_INGEST_TOKEN`). O valor **não fica neste arquivo** (o repositório é público); está em
  `runtime/TOKEN_TELEMETRIA_CLAUDE.md` na máquina do Tharles (ignorado pelo git) e pode ser lido de novo no portal do Azure
  (Web App `orkaflow-backend` > Environment variables). Passar ao Owner por canal interno. Para trocar: gerar outro, atualizar no Azure e na configuração gerenciada.
- **Alcance de rede:** o endereço do Azure é público, então as máquinas dos analistas alcançam sem VPN e sem CA interna. O servidor Linux (atrás do firewall
  com CA interna) só serviria se as máquinas confiassem na CA, como já foi resolvido para o worker; não é o caminho escolhido.
- **Como conferir:** `POST` com `{}` em `<endpoint>/v1/logs` deve dar 401 sem token (503 se o token não estiver definido no servidor).
- **O token de ingestão não é segredo:** as configurações gerenciadas ficam legíveis na máquina do usuário. Por isso o token deve só **permitir escrita**
  na rota de telemetria e poder ser trocado a qualquer momento. Nunca reutilizar um token com outros poderes.
- **Setor:** pode-se acrescentar `OTEL_RESOURCE_ATTRIBUTES` com `department=<setor>`, mas a regra do Regente é decidir o setor pelo **cadastro do e-mail**
  (cada gestor cadastra os seus). A etiqueta serve só de apoio, porque cada pessoa pode alterar a própria máquina.
- **Aviso à equipe:** o uso passa a ser medido por pessoa. Combinar antes de ligar.
- **Opção sensível (decidir):** `OTEL_LOG_TOOL_DETAILS=1` revela quais arquivos são relidos (a tela mostra "arquivos lidos repetidamente"), mas também envia
  comandos e caminhos de pasta. Fica desligada até decisão do time.
- **Fora do alcance:** uso pelo site claude.ai e sessões em nuvem não aparecem. O limite exato de cada plano também não.

## 3. Estado da construção no Regente (backend)

**Pronto (09/12/2026, commit local, não publicado)**

1. **Rota de recebimento** `POST /api/v1/telemetry/otlp/v1/logs` e `/v1/metrics` (`app/api/v1/telemetry_ingest.py`). Token próprio
   `TELEMETRY_INGEST_TOKEN` no servidor (sem ele a rota responde 503; token errado, 401). Só OTLP em JSON (protobuf recebe 415), com ou sem gzip,
   corpo até `TELEMETRY_INGEST_MAX_BYTES` (5 MB), até 20 mil registros por envio. Responde `{}` como o padrão OTLP. Fica no painel (Azure) e no servidor completo.
2. **Tabelas** (`app/models/ai_usage.py`, migração `b9d1f3a5c7e8`, validada no T-SQL offline): `ai_usage_calls` (cada chamada ao modelo, com tokens),
   `ai_usage_tool_calls` (ferramentas), `ai_usage_sessions` (nova/retomada), `ai_usage_events` (compactação, erros, subagentes, decisões) e
   `ai_usage_metrics` (linhas, commits, PRs, tempo ativo). Cada linha tem `dedupe_key`: reenvio do mesmo lote não duplica.
3. **Privacidade no recebimento** (`app/services/telemetry_ingest_service.py`): só colunas conhecidas são gravadas. Texto de pedidos e respostas,
   mensagens de erro, parâmetros e conteúdo de ferramentas são descartados mesmo que a máquina os envie; do detalhe de ferramenta só o caminho do arquivo.
   Teste automatizado confere isso. Campo ou evento novo da telemetria (beta) é ignorado sem derrubar o recebimento.
4. **Rota de leitura** `GET /api/v1/ai-usage/summary?days=30` (administrador): tokens por pessoa, projeto e modelo, sessões novas e retomadas,
   carga fixa e cache recriado após pausa, bytes lidos por Read/Glob/Grep, linhas, commits e tempo ativo.
5. Conferido com os arquivos reais enviados pelo Claude Code no teste de 08/12: 3 chamadas, 1 ferramenta, 4 sessões e 3 eventos gravados;
   o reenvio de tudo não gravou nada de novo.

**Falta**

- **Linux (opcional):** atualizar o servidor (pull e restart de `orkaflow-api` e `orkaflow-workers`) e definir `TELEMETRY_INGEST_TOKEN` lá. Azure já está pronto.
- **Cadastro de setores e pessoas** (e-mail → pessoa → setor) e o vínculo de pastas sem repositório a um projeto/centro de custo (para o rateio não perder o "sem projeto").
  Hoje o resumo mostra o e-mail e agrupa tudo por repositório.
- **Divisão em exploração e arquivo lido de novo:** exige a opção de detalhes das ferramentas (caminho do arquivo) e uma regra de comparação com a
  mediana do projeto (hoje 1,5×, configurável). O resumo já entrega carga fixa, cache recriado e bytes lidos.
- **Filtro por setor** nas rotas de leitura (o gestor vê só o seu grupo) e período por datas.
- **Retenção:** apagar o detalhado depois de 30 dias e manter o agregado; hoje nada é apagado.
- **Tela:** a divisão em exploração, arquivo lido de novo e retentativas, os cenários de plano e o detalhe por pessoa ainda existem só na tela de exemplo.
- **Escala:** o resumo agrega em memória; com muitas pessoas ou meses de dados, passar para agregação no banco.

## 4. Como testar antes de ligar para todos

1. Subir a rota de ingestão em ambiente local e apontar **uma** máquina (a do Tharles) com as variáveis de ambiente do bloco acima, só no terminal
   (`$env:...` no PowerShell). Rodar o Claude Code e conferir os números na tela.
2. Só depois pedir ao dono da conta Team que ligue nas configurações gerenciadas.

## 5. Pontos a validar com dados reais

- Se `claude_code.token.usage` e `api_request` chegam completos no uso do dia a dia (o teste foi com uma chamada curta).
- Se a telemetria registra o limite atingido (evento `api_error` com status 429 ou mensagem de limite): ainda **não** confirmado.
- Se o repositório chega em pastas com vários remotos.
- Que os cortes de "necessário/reduzível/evitável" fazem sentido: revisar com o time depois da primeira semana de dados.

Fonte da lista de métricas, eventos e variáveis: documentação oficial `code.claude.com/docs/en/monitoring-usage`
(a telemetria é beta; nomes podem mudar entre versões, então o recebimento deve tolerar campos novos).
