# Player do Digital Signage

Esta pasta versiona o código-fonte do **Player** executado no **Dispositivo** Raspberry Pi. A **Tela** é o recurso operacional cadastrado no servidor; o **Display** é o monitor físico ligado ao Dispositivo. Servidor e Player pertencem ao mesmo repositório, mas têm versões e ciclos de implantação independentes.

## Entrada e arquivos

- `local_player.py`: entrada do serviço de usuário, cliente HTTP do servidor, cache, servidor HTTP local, supervisão do Firefox, heartbeat e comandos.
- `player_local.html`: interface de reprodução servida localmente; busca `/state` e envia estado de reprodução a `/playback`.
- `stability_agent.py`: fila persistente de eventos de início/reinício, incluída no heartbeat.
- `player_updater.py`: baixa uma release, confere SHA-256, faz backup/cópia e solicita reinício do serviço.
- `network_watchdog.py`: sondagem de rede, tentativas de recuperação e eventual reinício do Dispositivo.
- `install_player.sh`: provisionamento inicial e instalação do pacote validado.
- `scripts/apply_services.sh`: instala e habilita os serviços/timer Linux.
- `services/`: serviço de usuário do Player, serviço/timer de sistema do watchdog e `player.env.example`.
- `manifest.json`: modelo da candidata **3.3.0-rc.3**, alinhado ao código; hashes são preenchidos pelo build.
- `player_files.json` e `player_release.py`: catálogo central e motor de release, instalação e recuperação.

Os módulos Python copiados usam somente a biblioteca padrão. No Dispositivo, o fluxo existente exige Python 3 compatível com anotações `dict | None` (3.10+), Firefox, systemd de sistema e de usuário, `curl`, `sudo`, utilitários de rede (`ip`, `ping`; NetworkManager/`nmcli` ou `wpa_cli` quando disponíveis) e sessão gráfica funcional. O instalador também usa ferramentas POSIX comuns. Nenhum `requirements.txt` foi criado porque não há dependência Python de terceiros confirmada.

## Fluxo atual

O instalador envia `tv_id` e código de provisionamento a `POST /api/player/provision`, recebe token e referência de release, baixa o pacote com autenticação Bearer, valida SHA-256, copia os arquivos para `~/DigitalSignagePlayer`, grava `player.env` com permissão 0600 e aplica os serviços. O serviço `digital-signage-player.service` carrega opcionalmente esse arquivo e inicia `local_player.py` como o usuário do Dispositivo. `apply_services.sh` instala o watchdog como serviço de sistema em `/opt/digital-signage-player`, com configuração em `/etc/digital-signage/player.env`.

Na inicialização, o Player limpa arquivos `.part` antigos, carrega `state.json` se existir, abre o HTTP local em `DS_LOCAL_HOST:DS_LOCAL_PORT` (padrão `127.0.0.1:8765`), registra a sessão de estabilidade e inicia o worker. O Firefox em modo kiosk abre essa página local. O HTML carrega `/state`, reproduz mídia via `/media/...` e relata eventos a `/playback`; isso é telemetria de software, não confirmação física do Display.

O worker consulta a configuração publicada e o manifesto de cache, baixa mídias ausentes para `.part`, compara tamanho quando `Content-Length` existe e só promove com `os.replace` após download completo. A playlist local só muda quando todos os recursos foram obtidos. Falha de rede ou servidor mantém o último `state.json` válido e a mídia já presente. Um arquivo em cache é considerado válido apenas se existe e não está vazio; não há hash por mídia. Recursos órfãos são removidos após **24 horas contadas pelo `mtime`** do arquivo, desde que não sejam referenciados no manifesto atual.

O download de mídia usa o Bearer do Dispositivo no cabeçalho, sem token em URL.
Antes de exigir credenciais no Servidor, provisionar todos os Players e validar
download, Range, cache offline e heartbeat em um Raspberry de homologação.

O mesmo worker sequencial supervisiona o Firefox, sincroniza, envia heartbeat e busca comandos. O heartbeat inclui versão, playlist/conteúdo informado pelo navegador, estado de sincronização, CPU, RAM, temperatura, armazenamento, rede, watchdog e até 40 eventos pendentes de estabilidade; o servidor responde com IDs aceitos para retirada da fila. O Player pode receber `sync_now`, `restart_browser`, `clear_cache` (limpa `.part`), `diagnose`, `update_player`, `restart_player` e `reboot`. Esses comandos dependem do contrato e das autorizações do servidor; não devem ser testados em Dispositivos reais durante uma revisão do repositório.

## Atualização e estabilidade

O updater roda em unidade transitória separada do serviço do Player. O motor transacional valida pacote, versão, destino, espaço e catálogo; preserva a configuração; cria backup privado e staging; aplica arquivos e serviços; e só informa sucesso após confirmar saúde e versão. `stability_agent.py` participa do mesmo catálogo utilizado pelo build, instalação e rollback. Uma restauração incompleta mantém backup e diagnóstico, sem iniciar deliberadamente arquivos parcialmente restaurados. O procedimento de geração, aprovação administrativa de hashes, migração legada e recuperação está em [PLAYER_RELEASES.md](../docs/deploy/PLAYER_RELEASES.md).

`stability_agent.py` distingue novo `boot_id` de reinício de processo quando há histórico anterior, registra inícios do navegador e guarda eventos pendentes em `stability_events.json` até confirmação do servidor. O timer de sistema executa o watchdog de rede aproximadamente a cada minuto; ele testa gateway/servidor, tenta reconexão após limiar configurado e pode reiniciar a máquina após falhas prolongadas e cooldown. Seus contadores ficam em `/var/lib/digital-signage/network-watchdog.json`.

## Configuração, empacotamento e limites

`services/player.env.example` contém apenas valores de exemplo. Uma instalação real deve gerar `player.env` **fora do Git**, com token individual e permissões restritas. Não incluir `player.env`, `state.json`, `stability_events.json`, `last_update.json`, mídias, logs, cache, `packages/`, `backups/` ou perfil do Firefox em commits ou pacotes de código-fonte. Para uma release, usar um processo controlado que inclua explicitamente os arquivos obrigatórios e verifique os serviços, permissões e SHA-256; esta integração não gera pacote nem instala serviços.

**Não execute esta árvore diretamente a partir de `player/` no monorepo esperando equivalência com a instalação atual.** O código e os serviços apontam para `~/DigitalSignagePlayer`, `/opt/digital-signage-player` e `/etc/digital-signage`. Instalações sem catálogo precisam de migração administrativa explícita; não use o updater legado para introduzir este motor. Há nomes internos `chromium_*` embora o executável seja Firefox, o worker ainda pode atrasar heartbeat/comandos durante downloads e o token ainda é passado como argumento ao updater. Esses débitos não foram refatorados nesta tarefa. O novo fluxo permanece candidato, sem homologação real de systemd/sudo nesta execução e sem conteúdo web.
