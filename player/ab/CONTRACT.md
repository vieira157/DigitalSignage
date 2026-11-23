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

`prune()` (Entrega 2) remove releases seladas que não sejam active, previous,
golden ou o alvo de `current`, e só roda em estado STABLE. Nomes desconhecidos
nunca são apagados.

# Entrega 2 — integração Debian, updater root e runtime

## Componentes

| Componente | Local no repositório | Instalado em | Executa como |
|---|---|---|---|
| Runtime do Player (derivado do 3.2.1-stable; navegador padrão Firefox ESR, Chromium como alternativa) | `player/ab/release/` | `/opt/ds-player/releases/<v>/` (pacote `ab-1`) | usuário do Player |
| Updater | `player/ds_updater.py` + `player/ab/{engine,package,signature}.py` | `/usr/local/lib/ds-updater/` | root (unit de sistema) |
| Formato de pacote `ab-1` | `player/ab/package.py` | idem | root / servidor |
| Units | `player/ab/systemd/{user,system}/` | `/etc/systemd/{user,system}/` | — |
| Instalador | `bootstrap/install_player.sh` | — | root (administrador) |

## Pacote `ab-1`

ZIP só com arquivos regulares. O `manifest.json` declara `package_format`,
`version`, `channel`/`status`, `min_server_version`, `target`
(os/arquiteturas/python_min), `entrypoint` e o inventário
`files {caminho: sha256}`.

Ficam fora do pacote, e são recusados na construção e na extração:
- `player.env`, `sudoers`, `.service`, `.timer`, `.path`, `.env`;
- `media/`, `cache/`, `logs/`, `etc/`, `systemd/`, `state*`;
- `AB_SEAL.json`.

O updater e o servidor aplicam as mesmas regras (`safe_extract`):
- recusam traversal, caminhos absolutos, `\`, symlinks, FIFOs/dispositivos,
  diretórios, duplicatas (sem distinção de maiúsculas), membros cifrados e
  membros fora do inventário;
- conferem o SHA-256 de cada membro;
- limitam 256 membros, 32 MiB por membro, 64 MiB no total e razão de
  compressão 200.

Construção: `python -m player.ab.package build player/ab/release <saída.zip> <versão>`.
A assinatura segue o contrato existente:
`openssl dgst -sha256 -sign <privada.pem> -out <saída.zip.sig> <saída.zip>`.

**Mudança no servidor (necessária):** `deploy/release_validation.py` (e a
validação estrutural do upload em `app.py`) passam a chamar `unpack_any`.
Pacotes `ab-1` seguem as regras acima. Pacotes RC continuam em
`player_release.unpack`, sem alteração.

Sem essa mudança, o servidor só aceitaria pacotes que declarassem o contrato
RC (`generated: sudoers`, `player_release.py` obrigatório). Rotas, banco,
painel e autenticação não mudaram.

## Contrato com o servidor (existente, sem endpoint novo)

O updater consome a fila de comandos já existente:
- `GET /api/player/{tv}/commands`
- `POST /api/player/{tv}/commands/{id}/ack`
- `GET /api/player/{tv}/release/{arquivo}[.sig]`

A autenticação é `Authorization: Bearer <token do dispositivo>`.

Ele trata somente `update_player` e `reboot`; o runtime ignora esses dois
comandos e não os confirma.

Os `args` de `update_player` são produzidos por `release_command_args`:
`version`, `url`, `sha256`, `filename`, `signature_url`.

O updater só aceita:
- `url == /api/player/<TV>/release/<arquivo>.zip`;
- `signature_url == url + ".sig"`, que é obrigatório;
- `sha256` com 64 caracteres hexadecimais;
- versão válida, acima da mínima, diferente da ativa e não rejeitada.

Essa política é checada **antes** do download. Redirects são recusados e o
download é limitado a 64 MiB.

O heartbeat do runtime passa a incluir `architecture` e `python_version`,
exigidos pelo gate `release_command_args` do servidor, além de `ab_release`.

## Chave pública (sem TOFU)

- Fica em `/etc/ds-player/trust/release-public.pem` (root 0644), instalada pelo
  administrador.
- O instalador exige `--release-key-fingerprint`: o SHA-256 do DER da chave
  pública, informado fora de banda. A instalação é recusada se não conferir.
- O pacote inicial é verificado com essa chave antes de qualquer gravação.
- Sem chave instalada, o updater usa `UnconfiguredAuthenticator` e recusa toda
  ativação com `KEY_NOT_PROVISIONED`, sem baixar nada.
- A chave nunca vem do servidor nem do pacote.

## Contagem de tentativas, saúde e reinício

1. `ds-updater-boot.service` (root, offline, `Before=systemd-user-sessions.service`)
   reconcilia e, se houver candidata em teste, conta a tentativa do boot
   **antes** de qualquer sessão de usuário, portanto antes do Player.
   - O primeiro início observado nesse boot já está pago e não é contado de novo.
2. Reinícios dentro da sessão (`Restart=always`, reinício pela path unit) são
   contados pelo `ds-updater.timer`. Ele observa `InvocationID`/`NRestarts`
   da unit de usuário com `systemctl --user -M <usuário>@`, só leitura.
   - Isso exige systemd 248 ou mais novo e linger.
   - Essa contagem é **posterior** ao início (no máximo um ciclo do timer).
   - `StartLimitBurst=5` interrompe laços de falha rápidos entre ciclos.
   - Sem user manager, o resultado é explícito: nenhuma confirmação acontece,
     e as tentativas passam a ser contadas apenas no boot.
3. A sonda root é independente da GUI e só confirma quando **todas** estas
   condições valem:
   - a unit está `active/running`;
   - o `MainPID` pertence ao usuário do Player e tem `cwd` igual a
     `releases/<candidata>` (lido de `/proc`);
   - o `/health` informa a versão e o `release_dir` da candidata;
   - `pid` e `invocation_id` do `/health` coincidem com os da unit;
   - `self_check.ok` é verdadeiro;
   - `worker_ticks` está crescendo.

   A confirmação ocorre após `DS_AB_HEALTHY_PROBES` sondas consecutivas
   (padrão 3), contadas por sonda e não por relógio.
4. O root nunca reinicia o Player. `ds-player-restart.path` (usuário) observa
   `/opt/ds-player/current` e reinicia o Player. Como fallback, o runtime lê
   `readlink(current)` a cada 15 s e encerra de forma controlada se o alvo
   mudar.

## Runtime

- `current` é resolvido **uma vez**, em `Path(__file__).resolve()`, e o
  `sys.path[0]` é fixado na release concreta.
- `cwd` é a release concreta; `player_local.html` é lido uma vez para a
  memória.
- Durante a sessão, nada é aberto através de `current/`. O teste com audit
  hook comprova isso.
- Os dados ficam em `/var/lib/ds-player/player`. A importação não cria
  diretórios; `prepare_runtime()` cria.
- O `/health` traz seções separadas: `http`, `gui`, `playback_status`,
  `release` e `self_check`.
- O `state.json` usa `state_schema` e `state_min_reader`, e é gravado com
  `fsync` do arquivo e do diretório.
  - O formato legado (3.2.1, sem schema) é aceito.
  - Um arquivo de schema mais novo é aceito quando `state_min_reader ≤ 1`.
  - Caso contrário, o arquivo é preservado como
    `state.json.unsupported-<schema>`, e o estado é reconstruído na próxima
    sincronização.

## Separação de privilégios

- O Player nunca executa nada como root. Não há sudo, sudoers nem `apply_services`.
- O root nunca lê o diretório de dados do Player nem aceita caminho, URL ou
  comando dele.
- O que o root lê do Player é observação: o estado da unit, `/proc` e
  `/health`. Isso só influencia confirmar ou reverter **releases já assinadas
  e seladas**.
  - Um Player comprometido poderia, no máximo, provocar rollback para uma
    release anterior confiável ou manter a candidata em teste.
- `/var/lib/ds-player/updater` é root 0700.
- Os scripts executados como root (`/usr/local/lib/ds-updater`) são root 0644,
  e as units são root 0644.
- O instalador executa o Python embutido com `cd /` e caminhos absolutos, para
  que nenhum módulo plantado no diretório corrente seja importado.

## Pendências conhecidas

- Validar em instalação limpa na VM Debian 12 (Entrega 3):
  - `systemctl --user -M` sob `ProtectSystem=full`/`PrivateTmp`;
  - o disparo de `PathChanged` na troca do symlink;
  - linger;
  - `--global enable` com `ConditionUser`.
- O ownership aplicado pelo instalador real só é verificável na instalação
  real. `tests/test_ab_root.py` cobre motor, updater e permissões como UID 0.
- O updater não se autoatualiza: atualizá-lo exige reinstalação administrativa.
- Re-download automático quando o resultado for `UNRECOVERABLE` ainda não
  existe.
- O builder RC (`scripts/build_player_release.py`) passa a recusar a geração
  de pacotes RC por sua trava de igualdade, porque o bootstrap agora é o
  instalador A/B.
