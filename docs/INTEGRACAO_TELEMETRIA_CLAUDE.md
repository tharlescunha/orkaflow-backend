# Integração da telemetria do Claude Code com o Regente

Objetivo: a tela **AI Usage** do Regente mostrar o consumo real de tokens do time (por pessoa, projeto e modelo),
a releitura de projeto e as economias possíveis. Hoje a tela usa **dados de exemplo**
(`orkaflow-frontend/src/pages/ai-usage/ai-usage-sample-data.ts`). Este documento diz como ligar os dados reais.

Estado em 08/12/2026: tela pronta com dados de exemplo; integração **não** ligada (falta a configuração no painel
de administração do Claude e a rota de recebimento no backend).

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
    "OTEL_EXPORTER_OTLP_ENDPOINT": "https://<endereço do Regente>/api/v1/telemetry/otlp",
    "OTEL_EXPORTER_OTLP_HEADERS": "Authorization=Bearer <token de ingestão>",
    "OTEL_METRICS_INCLUDE_REPOSITORY": "true",
    "OTEL_METRICS_INCLUDE_VERSION": "true",
    "OTEL_METRICS_INCLUDE_ENTRYPOINT": "true"
  }
}
```

Observações:
- O endpoint recebe `/v1/metrics` e `/v1/logs` por baixo (o Claude Code acrescenta o sufixo). A rota do Regente precisa aceitar os dois.
- **Alcance de rede:** a máquina de cada analista precisa alcançar o endereço do Regente (a API fica no Linux atrás do firewall com CA interna;
  as máquinas precisam confiar na CA, como já foi resolvido para o worker).
- **O token de ingestão não é segredo:** as configurações gerenciadas ficam legíveis na máquina do usuário. Por isso o token deve só **permitir escrita**
  na rota de telemetria e poder ser trocado a qualquer momento. Nunca reutilizar um token com outros poderes.
- **Setor:** pode-se acrescentar `OTEL_RESOURCE_ATTRIBUTES` com `department=<setor>`, mas a regra do Regente é decidir o setor pelo **cadastro do e-mail**
  (cada gestor cadastra os seus). A etiqueta serve só de apoio, porque cada pessoa pode alterar a própria máquina.
- **Aviso à equipe:** o uso passa a ser medido por pessoa. Combinar antes de ligar.
- **Opção sensível (decidir):** `OTEL_LOG_TOOL_DETAILS=1` revela quais arquivos são relidos (a tela mostra "arquivos lidos repetidamente"), mas também envia
  comandos e caminhos de pasta. Fica desligada até decisão do time.
- **Fora do alcance:** uso pelo site claude.ai e sessões em nuvem não aparecem. O limite exato de cada plano também não.

## 3. O que falta construir no Regente (backend)

1. **Rota de ingestão** `POST /api/v1/telemetry/otlp/v1/metrics` e `.../v1/logs`, autenticada por token próprio de escrita, aceitando OTLP JSON.
   Resposta rápida (200 `{}`), com limite de tamanho do corpo e de taxa.
2. **Tabelas** (migração Alembic, validada no SQL Server antes de publicar): eventos de chamada à API (`api_request`) e de ferramenta (`tool_result`)
   agregados por hora, pessoa (e-mail), projeto (repositório), modelo e tipo; sessões (nova/retomada, início, fim); mapa e-mail → pessoa → setor;
   mapa repositório/pasta → projeto → centro de custo.
3. **Cálculo dos tipos de consumo** (os mesmos da tela): carga fixa (1ª chamada da sessão), exploração (Read/Glob/Grep no início), arquivo lido de novo
   (exige detalhes de ferramenta), cache recriado após pausa (intervalo > 5 min entre chamadas da mesma sessão), retentativas, trabalho.
   O corte entre "necessário" e "reduzível" é a mediana da equipe no mesmo projeto (hoje 1,5×); deve ficar configurável.
4. **Rotas de leitura** para a tela, filtradas pelo setor do usuário (o gestor vê só o seu grupo) e período.
5. **Cadastro de setores e pessoas** e o vínculo de pastas sem repositório a um projeto (para o rateio não perder o "sem projeto").
6. **Retenção:** guardar o detalhado por 30 dias e o agregado por hora por mais tempo; sem texto de conversa.
7. Trocar a fonte da tela: `ai-usage-sample-data.ts` → chamadas à API, e remover o aviso "Dados de exemplo".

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
