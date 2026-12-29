# Desenho: categoria "Azure" com a tela "Serviços" (29/12/2026)

Status: **desenho para aprovação. Nada foi construído nem publicado.**

## Objetivo
Saber o que existe na assinatura do Azure, quanto custa por mês, em que plano está, para que serve e se está bem
dimensionado. Hoje isso está espalhado e ninguém tem o quadro inteiro.

## Menu
Hoje o grupo "Status" tem a tela Database (`/status/database`). Passa a existir a categoria **Azure** com:
- **Database**: como está, sem nenhuma alteração.
- **Serviços** (nova, `/azure/servicos`).

## O que a tela Serviços mostra
Topo: total estimado do mês, quantidade de recursos, quantos sem descrição, quantos novos nos últimos 7 dias.

Tabela (uma linha por recurso, com busca e filtros por tipo, grupo de recursos, pago/gratuito, sem descrição):
| Coluna | De onde vem |
|---|---|
| Nome, tipo (app web, site estático, armazenamento, cache, cofre...) | Azure (lista de recursos) |
| Grupo de recursos, região | Azure |
| Plano / nível (B1, B2, S1, Standard LRS...) | Azure (SKU do recurso ou do plano) |
| Pago ou gratuito | Azure (SKU) |
| Custo estimado por mês | tabela de preços pública do Azure (ver "Custo") |
| Uso (mini gráfico de 7 dias + "bom", "sobrando", "no limite") | Azure Monitor |
| Descrição e responsável | digitado na tela, guardado no Regente |

Clicar numa linha abre o detalhe: gráfico maior, quem usa o plano (apps que moram em cada plano), endereço.

Aplicativos web que dividem um plano aparecem agrupados sob o plano, porque quem custa é o plano, não o app.

## Custo
- **Real**: a API de custos do Azure (Cost Management). **Hoje não funciona**: a conta usada recebeu
  `RBACAccessDenied`. Para ligar, alguém com papel de Dono da assinatura precisa dar **Cost Management Reader**
  (leitor de custos) à identidade do Regente. É uma ação no Azure, fora do código.
- **Estimado (começa por aqui)**: preço de tabela por tipo e nível (API pública de preços do Azure, sem login),
  na região do recurso. Plano B1/B2/S1 = preço por hora x 730; armazenamento = por GB usado; sites estáticos Free = 0.
  Marcado na tela como "estimativa".
- Quando o custo real estiver liberado, a coluna passa a mostrar o real e a estimativa vira comparação.

## Uso (gráfico pequeno)
Pelo Azure Monitor, últimos 7 dias, por tipo:
- Plano de hospedagem: CPU e memória médias e pico. Veredito: "sobrando" (pico abaixo de 30%), "bom", "no limite" (acima de 85%).
- App web: requisições, erros 5xx, tempo de resposta.
- Armazenamento: capacidade usada e transações.
- Cache Redis: memória e conexões.
- Sem uso medível (DNS, certificado, identidade, cofre): sem gráfico, a linha só mostra o tipo.

## Descrição, responsável e novidades
- Campo "Para que serve" e "Responsável" por recurso, salvo em tabela nova do Regente (`azure_resource_notes`),
  chave = id do recurso no Azure. Recursos sem descrição ficam destacados.
- A cada dia o Regente guarda a lista e compara com a de ontem: recurso novo ou removido e custo que subiu
  viram aviso na tela (e, depois, notificação).

## Como funciona por dentro
- **Backend**: módulo novo `app/azure_inventory/` (separado de `dbstatus`, que não é tocado), rotas `GET /api/v1/azure/resources`,
  `GET /api/v1/azure/resources/{id}/usage`, `PUT /api/v1/azure/resources/{id}/note`. Só administrador.
  Usa o mesmo token do `dbstatus` (identidade gerenciada no Azure, `az` local).
- **Cache**: a lista e os custos ficam guardados e atualizam a cada hora, para a tela abrir rápido e não estourar
  o limite de pedidos do Azure (já tomei "muitos pedidos" na consulta de custo).
- **Banco**: duas tabelas novas aditivas (`azure_resource_notes`, `azure_resource_snapshots`), migração só cria, não altera nada existente.
- **Desligada por padrão**: chave `AZURE_INVENTORY_ENABLED`, como o `dbstatus`. A tela só aparece com ela ligada.
- **Front**: nova página, ícone de Azure no menu, mesmo visual da tela Database.

## Permissões do Azure necessárias
- Já temos: leitura da lista de recursos e métricas (a tela Database usa isso). **A confirmar na produção**: se a identidade do
  Regente tem Reader na assinatura inteira ou só nos bancos. Se for só nos bancos, precisa de **Reader** na assinatura.
- Falta: **Cost Management Reader** para o custo real (opcional no começo).

## Limites
- Custo real tem atraso de algumas horas e só vale por assinatura/grupo.
- "Para que serve" não existe no Azure; precisa ser preenchido uma vez (dá para pré-preencher pelo nome, como "ASP-ELO" = plano do ELO).
- Recursos sem uso medível ficam sem gráfico.

## Etapas (cada uma pode ser publicada e testada sozinha)
1. Inventário: lista, tipo, plano, pago/gratuito, descrição e responsável. Sem custo e sem gráfico.
2. Custo estimado e total do mês.
3. Gráficos de uso e veredito de dimensionamento.
4. Histórico diário e avisos de recurso novo/custo subindo.
5. Custo real, quando a permissão for dada.

## O que preciso que você decida
- Começar pela etapa 1 e 2 juntas (inventário + custo estimado)?
- Quem dá a permissão de custo real e de Reader na assinatura (Dono da assinatura)?
- Preencho as descrições iniciais por nome (você corrige) ou deixa tudo vazio?
