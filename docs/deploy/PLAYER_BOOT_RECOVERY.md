# Recuperação do Player antes da partida — 2026-11-04

## Escopo e parecer

Implementação local para revisão e ensaio em VM Linux. Não há comprovação de boot
real neste ambiente Windows. Não liberar candidata para Raspberry antes de validar
boot, falha da recuperação, sudo e restart supervisionado em uma VM com systemd.
Esta etapa não altera DB_WAS_NEW, conteúdo web, updater ou provisionamento.

## Unidades e privilégios

O Player continua sendo serviço do gerenciador de usuário. A unidade nova
`digital-signage-player-recovery.service` pertence ao mesmo gerenciador, é
`Type=oneshot`, `Restart=no`, sem `RemainAfterExit`, sem dependência de rede e
com stdout/stderr no journal. O serviço principal declara `Requires=` e `After=`
para ela; a recovery declara `Before=digital-signage-player.service`.

Não se utiliza `ConditionPathExists`: condição falsa pode pular uma unidade sem
fazer falhar quem depende dela. Helper ausente, sudo negado ou recuperação com
erro fazem ExecStart falhar, bloqueando o Player por Requires + After. Referência:
[systemd.unit](https://www.freedesktop.org/software/systemd/man/257/systemd.unit.html).

O comando é fixo: `sudo -n /usr/local/lib/digital-signage-player/player_release.py
boot-recover --user %u`. A regra sudo autoriza somente o usuário exato, sem wildcard
para boot-recover. A unidade roda no contexto do usuário do Player; somente o
helper protegido sobe privilégio para acessar backup e destinos de sistema.
HOME é obtido no cadastro de contas. Não há EnvironmentFile nem credenciais na unit.

`After=local-fs.target` documenta a ordem local, mas um gerenciador de usuário não
ordena jobs do gerenciador de sistema. Por isso o helper também exige que o
`local-fs.target` real esteja ativo, e valida os caminhos antes de permitir partida.
Não se adicionou `RequiresMountsFor` no gerenciador errado: mounts especiais de
home/backup devem ser verificados no ensaio da VM. Caminho/helper ausente falha
fechado. Não se adicionou `network-online.target`.

A recuperação é unidade estática, ativada pela dependência explícita do Player,
não por um segundo enable independente. Catálogo contém sua cópia de pacote e
destino de usuário, modo 0644, obrigatória. Os scripts Bash continuam idênticos e
delegam a aplicação ao helper; nenhuma lista Bash foi duplicada.

## Lock e janela supervisionada de restart

Boot, deploy e rollback compartilham `/run/lock/digital-signage-player-deploy.lock`.
Lock ocupado bloqueia a recovery, sem alterar a transação. Durante aplicação de
arquivos, o lock permanece adquirido. Antes do restart, todos os destinos são
validados, o estado `awaiting_restart` é persistido e o supervisor registra PID,
instante de criação do processo no procfs e boot_id.

O deploy libera o lock somente ao chamar a aplicação/restart dos serviços. Isso
permite que a recovery, iniciada como dependência do Player, adquira o mesmo lock.
Ela permite essa janela somente se identidade do supervisor ainda corresponder,
estado for apropriado e versão/arquivos instalados e staging forem válidos.
Outro deploy ou rollback administrativo encontra a transação viva e é bloqueado.
Processo zombie/morto também é rejeitado. PID reutilizado ou reboot
não corresponde à identidade original. A janela não declara sucesso: o supervisor
retoma o lock e exige a saúde/versão antes de `committed`.

Rollback em processo vivo também persiste `rollback_ready` após restaurar os
arquivos e abre uma janela equivalente, validando a versão anterior. Uma perda
de processo ou energia não reutiliza a autorização da janela anterior.

## Decisão por estado

| Estado persistido | Decisão no boot sem supervisor vivo | Player | Evidência |
|---|---|---|---|
| Sem transação | Validar manifesto, versão e todos os destinos instalados | Libera se válido | Instalação preservada |
| preparing / backing_up | Validar instalação anterior e cópias já registradas; abortar preparação | Libera se válido | Backup parcial e journal |
| prepared (backup concluído) | Abortar antes de aplicar; validar anterior | Libera se válido | Backup e journal |
| staging / staged | Não promover staging; validar anterior e abortar preparação | Libera se válido | Staging incompleto ou completo preservado |
| installing (primeiro arquivo/parcial/completo) | Validar backup e reverter | Somente após validar restaurado | Todos os arquivos e diagnósticos |
| services_applied | Reverter arquivos e políticas de serviços | Somente após validar restaurado | Backup e journal |
| awaiting_restart | Reverter; cópia completa não comprova saúde | Somente após validar restaurado | Staging e backup |
| verifying / awaiting_verification | Reverter; versão correta sem verificação concluída não basta | Somente após validar restaurado | Tentativa interrompida |
| committed / verified | Validar versão esperada e destinos instalados | Libera se válido | Histórico mantido |
| rollback_ready | Revalidar backup e restaurar uma vez | Somente após validar restaurado | Contador e backup |
| rolling_back | Exigir intervenção; rollback anterior pode ter sido interrompido | Bloqueia | Estado e backup intactos |
| rolled_back | Validar versão anterior e destinos | Libera se válido | Backup mantido |
| rollback_incomplete | Exigir intervenção | Bloqueia | Erros, staging, backup |
| aborted_before_apply | Validar instalação anterior | Libera se válido | Preparação preservada |
| Desconhecido, JSON/catalog inválido, múltiplas pendências, diretório sem journal | Exigir intervenção | Bloqueia | Nada removido |

As aliases são reconhecidas explicitamente; estados não conhecidos não são
interpretados como concluídos. Para transação viva, apenas awaiting_restart ou
rollback_ready validado permite a partida. Outras fases bloqueiam.

## Recuperação e bloqueio

Após adquirir o lock, a recovery valida journals e catálogo. Fases aplicadas
exigem inventário de backup completo (arquivos, configurações e política gerada),
origens restritas ao backup e SHA-256. Staging inválido é diagnosticado; um backup
íntegro ainda pode recuperar a versão anterior. Backup ausente/corrompido deixa
`rollback_incomplete`, retorno não zero e instrução administrativa.

A tentativa automática é marcada duravelmente antes de restaurar. Interrupção
durante rollback deixa `rolling_back`; a execução seguinte não repete o rollback.
A restauração valida os arquivos e destinos e restaura habilitação, timers e
daemon-reload. Em modo boot, não executa start/stop das unidades de usuário que
aguardam a recovery, evitando ciclo de jobs. O Player só parte quando a recovery
termina com sucesso. Recuperação manual também exige Player parado.

No boot não é possível testar a saúde do Player antes de permitir sua partida.
A política segura é reverter toda transação aplicada que perdeu seu supervisor,
mesmo se a versão nova estiver completa. Saúde ausente/incorreta no update vivo
continua impedindo committed. Testes existentes verificam esse contrato.

player.env não é usado como configuração substituível, nem impresso. Identidade,
token, cache e dados operacionais permanecem preservados. Não há limpeza automática
de backup, staging ou journal. Falhas aparecem no journal da recovery; os detalhes
persistidos ficam no diretório da transação.

## Primeira adoção e intervenção administrativa

Uma instalação ainda sem gate não pode receber essa mudança pelo updater antigo.
Usar exclusivamente o procedimento administrativo explícito. Antes de iniciar a
primeira adoção, parar e desabilitar `digital-signage-player.service` no gerenciador
do usuário; o helper verifica essa condição. Isso impede boot do serviço antigo
durante a cópia inicial da recovery. Executar deploy com pacote confiável e
`--adopt-legacy`. A condição também vale para instalação catalogada cuja topologia
ainda não inclui a recovery. Sem a flag, a mudança de topologia é recusada.

Os arquivos da unidade antiga entram no backup pelo mesmo catálogo. Rollback
restaura sua versão anterior ou remove a unidade nova se ela não existia. Se a
instalação anterior não tinha catálogo, a recovery não declara validação de
versão impossível: bloqueia e exige revisão administrativa antes da partida.

Para falha de recuperação: manter o Player parado, examinar journal e backup,
resolver o arquivo/permissão faltante e usar `recover --backup CAMINHO --user
USUARIO` como administrador. Essa operação não é concedida via sudo sem senha.
Depois da inspeção, limpar a falha das units com reset-failed e iniciar o Player
normalmente, passando outra vez pela recovery. Não apagar journals para liberar
partida. Nenhum desses comandos foi executado em dispositivo nesta tarefa.

## Ordem de validação na VM Linux

1. Criar snapshot da VM e usuário gráfico de teste; usar dados e token sintéticos.
2. Executar systemd-analyze verify nas units; validar sudoers com visudo.
3. Instalar pacote sintético pelo helper; conferir destinos, proprietários e modos.
4. Conferir Requires/After/Before no gerenciador de usuário e journal da recovery.
5. Boot sem pendência: recovery executa uma vez, Player inicia, nenhum loop.
6. Remover o helper e negar sudo em cenários separados: Player deve ficar bloqueado.
7. Interromper aplicação em cada fase; reboot da VM; conferir decisão e versão.
8. Corromper backup/staging separadamente e conferir bloqueio ou rollback conforme tabela.
9. Interromper rollback; reboot novamente; comprovar uma única tentativa automática.
10. Exercitar restart de update vivo: ausência de deadlock, gate valida a janela,
    done somente depois da saúde correta. Repetir com versão errada e sem saúde.
11. Exercitar lock ocupado, duas atualizações concorrentes e morte do supervisor.
12. Fazer primeira adoção com serviço antigo habilitado (deve falhar), depois parado
    e desabilitado. Repetir com energia interrompida e rollback administrativo.
13. Validar home/backup em volumes separados, usuário correto e nenhum segredo no journal.
14. Somente após essas evidências avaliar candidata em Raspberry de homologação.

Sem systemd real, os testes aqui são estruturais e simulados; não comprovam
semântica de jobs, sudo, montagem ou boot do Linux.

## Inventário desta etapa e validações locais

Criados nesta etapa:

- `player/services/digital-signage-player-recovery.service`;
- `tests/test_player_boot_recovery.py`;
- `docs/deploy/PLAYER_BOOT_RECOVERY.md`.

Alterados nesta etapa (alguns já eram novos, ainda untracked, da tarefa anterior):

- `player/player_release.py`: gate, validação de estado, identidade do supervisor,
  janela de restart, recuperação sem ciclo de jobs e requisito de adoção offline;
- `player/player_files.json`: unidade obrigatória e política estática;
- `player/services/digital-signage-player.service`: Requires/After da recovery;
- `tests/test_player_release.py`: quantidade de unidades derivada do catálogo;
- `docs/deploy/PLAYER_RELEASES.md`: fluxo de boot e referência a este documento.

DB_WAS_NEW, teste Linux, updater, controlador e scripts instaladores não foram
alterados nesta etapa; hashes foram conferidos. As alterações anteriores seguem
no workspace. Não houve commit, push ou acesso a dispositivo/servidor real.

Validações locais: AST, Bash -n, LF, git diff --check, build CLI temporário,
SHA-256, extração e modos no ZIP; busca de credenciais literais e IPs internos
sem ocorrências no escopo de boot. O catálogo continua sendo a lista de payload:
a lista curta de controle em sua validação não é uma segunda lista de cópia.
Units são 0644; helper/script executável vem do modo 0755 do catálogo.
ShellCheck e systemd-analyze indisponíveis; nenhum boot real foi executado.

`git diff --stat` inclui também alterações anteriores, mas não os arquivos novos:

```text
 app.py                                         |  12 ++
 bootstrap/install_player.sh                    | 102 +++++++--------
 player/README.md                               |   7 +-
 player/install_player.sh                       | 133 ++++++++++---------
 player/local_player.py                         |  14 +-
 player/manifest.json                           |  19 ++-
 player/player_updater.py                       | 171 +++++++------------------
 player/scripts/apply_services.sh               |  38 +-----
 player/services/digital-signage-player.service |   4 +-
 tests/test_linux_deployment.py                 | 146 ++++++++++++++++++---
 10 files changed, 345 insertions(+), 301 deletions(-)
```

Estado do workspace: dez arquivos rastreados modificados e dez arquivos novos.
Saída de `git status --short`:

```text
 M app.py
 M bootstrap/install_player.sh
 M player/README.md
 M player/install_player.sh
 M player/local_player.py
 M player/manifest.json
 M player/player_updater.py
 M player/scripts/apply_services.sh
 M player/services/digital-signage-player.service
 M tests/test_linux_deployment.py
?? docs/deploy/AUDITORIA_PLAYER_RELEASE.md
?? docs/deploy/PLAYER_BOOT_RECOVERY.md
?? docs/deploy/PLAYER_RELEASES.md
?? player/player_files.json
?? player/player_release.py
?? player/services/digital-signage-player-recovery.service
?? scripts/
?? tests/test_player_boot_recovery.py
?? tests/test_player_release.py
?? tests/test_player_release_recovery.py
```

`scripts/` contém o builder criado anteriormente. Nada staged. Para eventual
commit desta etapa, revisar os oito arquivos acima como conjunto; catálogo,
helper e teste de release ainda incorporam trabalho não commitado anterior.
Não separar o helper da unit e da dependência do Player. XMLs e pacotes temporários
não devem entrar no commit. A correção de banco permanece mudança separada.
