# Motor A/B — contrato interno (Entrega 1)

Módulo: `player/ab/engine.py` (somente stdlib, Python ≥ 3.11).
Interface de autenticação: `player/ab/signature.py`.
Testes: `tests/test_ab_engine.py`.

O motor não usa rede, systemd, root, `player_release.py` nem `boot_recover`.

## Layout

| Caminho (produção) | Dono | Conteúdo |
|---|---|---|
| `/opt/ds-player/releases/<versão>/` | root, arquivos 0444/0555, diretórios 0555 | release imutável + `AB_SEAL.json` |
| `/opt/ds-player/current` | root | symlink relativo `releases/<versão>` |
| `/var/lib/ds-player/updater/ab_state.json` | root, 0644 | estado confirmado |
| `/var/lib/ds-player/updater/pending.json` | root, 0644 | transação em curso |
| `/var/lib/ds-player/player/` | usuário do Player | `state.json`, cache — **nunca tocado pelo motor** |
| `/etc/ds-player/` | root | configuração/token — **nunca tocado pelo motor** |

Ajuste em relação ao esboço aprovado: `pending.json` e `ab_state.json` ficam em
`/var/lib/ds-player/updater/` (root), não diretamente em `/var/lib/ds-player/`.
O motivo é que um diretório gravável pelo usuário do Player permitiria trocar ou
apagar esses arquivos. Isso abriria um canal usuário → root e permitiria
contornar a versão mínima. Quando executado como root, o motor recusa operar
(`UNTRUSTED_DIR`) se esses diretórios ou seus pais forem graváveis por outros
usuários ou não pertencerem ao root.

## Estado

`ab_state.json`: `{schema:1, active, previous, golden, min_version, rejected[]}`.
`active` é sempre a última release **confirmada**. Durante um teste,
`current` aponta para a candidata, mas `active` continua sendo a anterior.

`pending.json`: `{schema:1, txid, from, to, phase, attempts, max_attempts[, reason]}`
com `phase ∈ activating | rolling_back | committing`.

## Transições

| Operação | Ordem durável |
|---|---|
| `install_initial(src)` | sela a release → grava o estado (golden = min = active) → cria o ponteiro |
| `prepare_candidate(src)` | inventário (sem symlinks nem arquivos especiais, com limites) → confere o manifesto → copia com hash e `fsync` → grava o selo → `chmod` somente leitura → `fsync` dos diretórios → `rename` do staging para `releases/<v>` → `fsync` |
| `activate(v)` | exige STABLE e a política de versão → grava `pending(activating, attempts 0)` → troca do ponteiro |
| `record_boot_attempt()` | `reconcile` → `attempts+1` gravado **antes** de o Player iniciar → acima de `max_attempts`, faz rollback |
| `confirm_healthy(v, txid)` | exige `attempts ≥ 1` e `txid`/versão iguais → `phase=committing` → estado (active = v, previous, min_version = max) → remove o pending |
| rollback | `phase=rolling_back` → destino = primeira release válida entre `from`, `previous` e `golden` → troca → estado (`rejected += to`) → remove o pending |

Toda gravação JSON segue a mesma sequência: arquivo temporário no mesmo
diretório (`O_EXCL|O_NOFOLLOW`), `flush`, `fsync`, `os.replace` e `fsync` do
diretório. O ponteiro é trocado por um symlink temporário seguido de `rename(2)`
sobre `current` e `fsync` do diretório.

## Reconciliação (`reconcile`, executada no início de toda operação)

| Situação | Resultado |
|---|---|
| Sem estado nem releases | `EMPTY` |
| Releases sem `ab_state.json` | `STATE_MISSING` (nada é adotado) |
| `ab_state.json` inválido | `STATE_INVALID` (nenhuma ação) |
| Sem pending, ponteiro = active e release válida | `STABLE` |
| Sem pending, ponteiro ausente, divergente ou release corrompida | `RECOVERED` para active → previous → golden; se nenhuma for válida, `UNRECOVERABLE` (ponteiro intocado) |
| `activating` com ponteiro = from | `ABORTED_BEFORE_SWAP` (a candidata fica guardada e não é rejeitada) |
| `activating` com ponteiro = to e candidata válida | `TRIAL_IN_PROGRESS` |
| `activating` com ponteiro = to e candidata inválida | `ROLLED_BACK` (`candidate_invalid`) |
| `activating` com ponteiro ausente ou estranho | `ROLLED_BACK` (`pointer_lost`, sem rejeitar) |
| `rolling_back` | o rollback é concluído (idempotente) |
| `committing` | o commit é concluído se o ponteiro for to e a candidata válida; se não, rollback |
| `pending.json` inválido ou incoerente | o arquivo é preservado como `pending.invalid.json`; `PENDING_DISCARDED` se o ponteiro estiver na active, senão `RECOVERED` para a active (a candidata não é culpada) |
| Objeto que não é symlink no caminho do ponteiro | `UNRECOVERABLE`, sem apagar nada |

Tempo de relógio nunca é critério de decisão.

## Política de versão

- Gramática igual à dos pacotes existentes (`3.2.1-stable`,
  `3.2.3-cache-retention-7d`, `3.3.0-rc.4`). A versão é sempre um componente de
  caminho seguro.
- A candidata precisa ser `≥ min_version`, diferente de active e não estar em
  `rejected`.
- `min_version` sobe no commit e com `raise_min_version`, que é monotônico.
- A recuperação local para previous/golden é permitida mesmo abaixo de
  `min_version`, porque usa bits já selados no dispositivo. A versão mínima é
  mantida.

## Manifesto e selo

- `manifest.json` é obrigatório, e `version` deve coincidir com o nome da
  release.
- Se o manifesto declarar `files {path: sha256}` (formato do builder atual), o
  inventário precisa ser idêntico e os hashes precisam conferir.
- O 3.2.1-stable não declara hashes. Nesse caso o selo `AB_SEAL.json` é
  calculado na preparação, **depois** de o chamador autenticar o pacote.
- A cada `reconcile`, a release ativa ou candidata é re-hasheada contra o selo:
  inventário exato, hashes comparados com `hmac.compare_digest`, sem bits de
  escrita e, como root, dono uid 0.

## Pendências para a Entrega 2 (integração Debian / updater root)

1. **Chave de assinatura:** o contrato existente é RSA/SHA-256 destacado sobre
   o ZIP, verificado com `openssl dgst -sha256 -verify` (implementado em
   `OpenSSLRsaSha256Authenticator`). Ainda faltam o caminho da chave no layout
   novo e a forma de provisionamento (TOFU ou administrativo). O padrão é
   `UnconfiguredAuthenticator`, que recusa tudo.
2. **Ponto de contagem de tentativas:** `record_boot_attempt` precisa ser
   chamado por um componente root antes de **cada** início do Player, incluindo
   reinícios por `Restart=`. A unit e o mecanismo ainda serão definidos.
3. **Origem da confirmação de saúde:** quem chama `confirm_healthy` é o updater
   root, a partir de uma sonda própria (HTTP em `127.0.0.1:8765` com
   versão/txid). O Player nunca escreve em `updater/`.
4. **Extração do ZIP** para um diretório de staging root (limites, nomes) antes
   de `prepare_candidate`.
5. **Limpeza** de releases antigas (preservando active, previous, golden e a
   candidata). Ainda não implementada; nada é apagado.
6. **Re-download** quando todas as releases locais forem inválidas
   (`UNRECOVERABLE`).
7. Execução em Linux dos 4 testes que exigem symlink real. Neste host Windows
   eles ficam como *skipped*; os demais cenários rodam com um ponteiro de teste
   baseado em arquivo e `os.replace`.
