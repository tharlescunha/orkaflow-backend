# Desenho: o Regente entrega o código do worker (passo 1)

Data: 15/12/2026. Estado: **desenho, nada escrito no código**. Depende de aprovação do Tharles.

## Problema

Hoje cada máquina busca o worker com Git (GitHub ou DevOps). Na rede da empresa o GitHub é bloqueado, o token do DevOps
precisa ser gravado em cada máquina e expira, e o `git reset --hard` falha quando o Check Point mexe num arquivo
(`iniciar_worker.bat`). Tudo isso some se a máquina só precisar falar com o Regente, que ela já alcança.

## Ideia

O Regente guarda um **pacote (.zip) do worker** na versão publicada e entrega às máquinas que se autenticam como runner.
Nada muda no jeito de publicar: continua `git push` no DevOps. Quem busca no DevOps passa a ser só o Regente.

```
git push (DevOps) -> Regente busca e monta o .zip -> máquina pede ao Regente -> confere o hash -> troca a pasta
```

## O que muda no backend (só aqui, neste passo)

1. **Montar o pacote.** Reaproveita o `GitRepoService` (cache `git-cache` já existe, já usa o token do ambiente de Git).
   Para o commit alvo: `git archive --format=zip <commit>`. O resultado é gravado em
   `runtime/worker-packages/<commit>.zip` com o `sha256`. Tamanho medido: **cerca de 250 KB** (729 KB descompactado).
2. **Qual commit é entregue.** O mesmo que o painel já mostra em Configurações > Works como "publicado"
   (`worker_latest_commit`, preenchido pelo botão Verificar). Assim, publicar no DevOps **não** espalha a versão sozinho:
   o administrador verifica e pede a atualização, como hoje. Nenhum commit arbitrário é aceito (só o publicado).
3. **Duas rotas novas**, no padrão das outras rotas do worker (corpo com `uuid` e `token` do runner):
   - `POST /api/v1/worker/package/info` devolve `{commit, sha256, tamanho_bytes}` ou 404 se a função estiver desligada.
   - `POST /api/v1/worker/package/download` devolve o `.zip` do commit publicado (transmitido como arquivo).
4. **Desligado por padrão.** Chave em `system_settings` (`worker_package_enabled`), sem migração de banco.
   Desligada: as duas rotas respondem 404 e tudo continua como hoje.
5. **Sem dependência nova.** Usa Git (já instalado no servidor) e o `zipfile`/`hashlib` da biblioteca padrão.

## Segurança

- Só runner autenticado baixa (mesma checagem de `_authenticate_runner`). Sem URL pública.
- O pacote não inclui `.git`. Já foi conferido que o histórico do worker não tem segredos (0 achados).
- O `sha256` vai junto, e o cliente (passo 2) confere antes de trocar a pasta.
- Uma montagem por vez (trava por commit), para duas máquinas pedindo juntas não gerarem o arquivo duas vezes.
- Montagem falhou (DevOps fora do ar, token vencido): devolve 503 com mensagem clara; máquinas seguem na versão atual.
- Limite de tamanho do `.zip` (5 MB) para nunca servir algo inesperado.

## Testes previstos

- Repositório Git temporário: monta o `.zip`, confere o conteúdo e o `sha256`; `.git` fora do pacote.
- Função desligada: 404 nas duas rotas. Runner inválido: 401.
- Sem commit publicado: 404 com mensagem. Montagem repetida usa o arquivo já pronto.
- Duas chamadas simultâneas: um só `git archive`.

## O que NÃO entra neste passo

- Nenhuma mudança no worker, no launcher, em `.bat` ou nas máquinas. Nenhuma máquina muda de comportamento.
- O cliente que baixa, confere e troca a pasta é o **passo 2** (launcher em Python primeiro; em Go depois).

## Como validar depois de publicar (sem risco)

Ligar a chave e, da RPA08, chamar `info` e `download` à mão, comparando o `sha256` com o do commit publicado.
Desligar a chave volta tudo ao estado de hoje, sem mexer em código ou banco.

## Pontos para decidir

- (a) Guardar o `.zip` em disco (`runtime/`) ou só montar na hora? Recomendação: disco, com remontagem se o arquivo sumir
  (se o servidor reiniciar ou trocar de instância, o próximo pedido refaz).
- (b) Entregar só o commit verificado no painel (recomendado) ou sempre a ponta da `main`.
