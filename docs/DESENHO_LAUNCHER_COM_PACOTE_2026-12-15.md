# Desenho: o launcher atualiza o worker pelo pacote do Regente (passo 2)

Data: 15/12/2026. Estado: **desenho, nada escrito**. Depende de aprovação do Tharles.
Pré-requisito já pronto e testado na RPA08: rotas `POST /worker/package/info` e `/download` (backend `b002d96`).

## Objetivo

A máquina atualiza o código do worker falando só com o Regente. Sem Git, sem token do DevOps, sem GitHub e sem o
`git reset --hard` que falha na RPA08. O Git continua como reserva.

## Como o ciclo do launcher fica

```
1. Pergunta ao Regente o commit publicado (info).
2. Igual ao da máquina?  -> não baixa nada, sobe o worker.
3. Diferente?            -> baixa o .zip, confere o sha256, confere os nomes dos arquivos,
                            monta numa pasta ao lado, troca, grava o marcador do commit.
4. Qualquer falha ou chave desligada (404/503/rede/hash) -> faz o git de hoje, sem mudar nada.
5. Instala requirements se mudou e sobe o supervisor (igual a hoje).
```

## O que muda

**Worker (`orkaflow-worker`)**
- Módulo novo `app/runtime/package_update.py` (usa `requests` e as funções que o worker já tem para ler o `runner.json`
  e o token). O launcher o chama como subprocesso antes do passo do Git: o launcher continua só com biblioteca padrão.
  Saída: 0 = código em dia (atualizou ou já estava); qualquer outra = "use o Git".
- Troca da pasta: extrai em `worker-runtime.novo` ao lado, apaga tudo da pasta atual **menos o `.git`**, move o novo
  para dentro e grava `runtime/package_commit.json` com `{commit, commits}`. Se algo falhar no meio, volta o que tinha
  (a pasta antiga só é apagada depois de a nova estar completa e conferida).
- Validações antes de extrair: `sha256` igual ao do `info`; tamanho até 5 MB; nenhum nome com `..`, caminho absoluto
  ou `.git`; precisa conter `app/runtime/supervisor.py` e `requirements.txt`.
- `self_update.current_commit()` e `display_version()` passam a ler o marcador quando existir (sem Git na pasta ou com
  Git desatualizado, o painel continua mostrando commit e versão certos). Sem marcador, comportamento de hoje.
- O launcher não troca arquivos enquanto o worker roda: o passo acontece só no início de cada ciclo, com o worker parado.

**Backend**
- Pequeno acréscimo no pacote: um arquivo `.regente-package.json` com `{commit, commits}` (contagem de commits do
  Git, usada na versão mostrada no painel). Pacotes já gerados sem o arquivo continuam válidos; a versão cai no número
  base até o próximo commit publicado.

## O que NÃO muda

- Quem publica: `git push` no DevOps, "Verificar" no painel, "Atualizar" para pedir. O Regente só entrega o commit
  verificado (hoje o Git leva a ponta da `main`; passa a ser o verificado, mais controlado).
- Máquinas que usam o `.bat` ou o Linux continuam como estão até o passo 3 (launcher em Go). Este passo vale só para
  quem roda o launcher Python (RPA08, RPA14 se usar).
- O fluxo de "Atualizar" do painel: o worker sai, o launcher reinicia o ciclo e já puxa o pacote novo.

## Segurança

- Só baixa do Regente, autenticado com o runner da própria máquina.
- Hash conferido antes de tocar em qualquer arquivo; extração recusa caminhos fora da pasta.
- Mesmo que o Regente fosse comprometido, o trecho é o mesmo de confiança de hoje (o código vem de lá ou do Git
  configurado pelo painel).

## Testes previstos (com servidor HTTP local de mentira)

- Atualiza quando o commit é diferente; não baixa quando é igual; grava e lê o marcador.
- Hash errado, zip corrompido, nome com `..`, zip sem `supervisor.py`: recusa e **mantém a pasta antiga intacta**.
- 404 (chave desligada), 503 e rede fora: launcher cai no Git (teste do launcher existente continua passando).
- Falha no meio da troca: pasta volta como estava; `.git` nunca é tocado.
- `current_commit()` com e sem marcador. Suíte do worker inteira (401 testes) e do backend.

## Entrega e como desfazer

1. Backend: acréscimo do `.regente-package.json` (publicar primeiro, é compatível).
2. Worker: publicar nos três lugares de sempre (GitHub, `worker-url` e DevOps).
3. As máquinas pegam o launcher novo pelo Git no próximo ciclo; na RPA08 o `git reset` ainda falha por causa do
   Check Point, então ela precisa de uma atualização manual única (`git fetch` e `git reset --hard`, como já fizemos).
4. Teste na RPA08: subir um commit novo, "Verificar", "Atualizar" e ver o launcher.log dizer que veio pelo pacote.

Desfazer: desligar a chave do Regente (volta ao Git na hora, sem mexer em máquina) ou reverter o commit do worker.

## Riscos

- Troca de pasta com arquivo travado no Windows (antivírus segurando): a troca falha, volta o antigo e cai no Git.
- Pasta do worker com arquivos locais não versionados: hoje `git clean -fd` já os apaga; na troca por pacote valem as
  mesmas regras (só o `.git` é preservado).
- Primeira vez em cada máquina precisa do launcher novo, que chega pelo Git: o passo não ajuda máquina que já não
  consegue falar com nenhum Git (por isso o Go launcher vem depois).
