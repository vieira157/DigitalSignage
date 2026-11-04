# Releases transacionais do Player

## Escopo e estado

Esta alteração trata somente de empacotamento, instalação, atualização, backup e
rollback. Não adiciona conteúdo web, não muda o motor de imagens/vídeos e não
publica nenhuma release. A versão de trabalho é `3.2.3-rc.1`, canal `candidate`,
estado `draft`. O servidor continua com sua recomendação anterior.

O catálogo único é `player/player_files.json`. Ele declara arquivos obrigatórios,
opcionais, modos, destinos adicionais dos serviços, configuração preservada e
unidades gerenciadas. `player/player_release.py` é o motor compartilhado pelo
gerador, pelos dois instaladores idênticos e pelo updater. Não existem mais
listas independentes de arquivos para instalação/backup/rollback. O antigo
`scripts/apply_services.sh` recusa aplicação isolada: os serviços pertencem à
transação, não a uma segunda rotina de cópia.

Obrigatórios incluem `stability_agent.py`, importado pelo Player, o HTML, updater,
watchdog, motor de release, catálogo, manifesto, instalador e unidades systemd.
README e exemplo de ambiente são opcionais. O ambiente real, mídias, estado,
cookies, logs e pacotes anteriores nunca entram no ZIP.

### Catálogo definitivo

| Entrada | Classificação |
|---|---|
| `local_player.py` | Obrigatório; controlador |
| `player_local.html` | Obrigatório; interface local existente |
| `player_updater.py` | Obrigatório; script |
| `stability_agent.py` | Obrigatório; módulo importado, sem unidade systemd própria |
| `network_watchdog.py` | Obrigatório; script, também instalado no diretório de sistema |
| `player_release.py` | Obrigatório; motor/script, também instalado como helper root |
| `player_files.json` | Obrigatório; catálogo |
| `manifest.json` | Obrigatório; metadados e hashes |
| `install_player.sh` | Obrigatório; script |
| `scripts/apply_services.sh` | Obrigatório; script de recusa do fluxo antigo |
| `services/digital-signage-player.service` | Obrigatório; serviço de usuário |
| `services/digital-signage-player-recovery.service` | Obrigatório; oneshot de usuário que bloqueia a partida até validar/recuperar |
| `services/digital-signage-network-watchdog.service` | Obrigatório; serviço de sistema one-shot |
| `services/digital-signage-network-watchdog.timer` | Obrigatório; timer do watchdog |
| `services/player.env.example` | Opcional; exemplo de configuração, nunca configuração ativa |
| `README.md` | Opcional; documentação |

`configuration` descreve `player.env` já existente ou fornecido somente na instalação
limpa e sua cópia protegida para o watchdog. O arquivo não entra no ZIP. Atualização
rejeita configuração diferente da existente: `DS_SERVER_BASE`, `DS_TV_ID`,
`DS_DEVICE_TOKEN` e demais campos permanecem byte a byte. `preserved` registra estado,
cache, mídia, logs e outros dados do dispositivo que não são conteúdo de release.
`generated` descreve a política sudo gerada e incluída no backup. Não há serviço
ou timer separado de `stability_agent.py`: ele executa dentro do Player.

## Geração

Na raiz do repositório:

```text
python scripts/build_player_release.py --server-version VERSAO_DO_SERVIDOR --output releases/digital-signage-player-3.2.3-rc.1.zip
```

O comando não promove nem publica o pacote. Recusa saída já existente e diferenças
entre `bootstrap/install_player.sh` e `player/install_player.sh`. Valida arquivos,
sintaxe Python, imports locais críticos e igualdade entre `PLAYER_VERSION` e o
manifesto. O manifesto do ZIP recebe SHA-256 de cada arquivo, exceto de si mesmo;
o hash externo do ZIP cobre também o manifesto. O arquivo `.zip.sha256` acompanha
o resultado. O manifesto do checkout é um modelo, não um pacote instalável: seus
hashes são preenchidos durante a geração.

O gerador exige a versão do servidor alvo; o alvo padrão é Linux/aarch64/Python
3.10, ajustável com `--target-os`, `--architecture` e `--python-version`. Alvos
incompatíveis são rejeitados antes de criar o ZIP. O instalador repete a validação
contra o sistema real; a declaração de build não substitui essa verificação.

O contrato exige `restart_required=true`, canal/status reconhecidos e destino
Linux/Python 3.10+, nas arquiteturas declaradas. `deploy --server-version` compara
a versão informada com `min_server_version`; o bootstrap obtém essa informação de
`/health` e o Player a obtém do estado sincronizado. Windows executa somente build
e testes puros. Executáveis/configuração real não catalogados no diretório fonte
fazem o build falhar; não são silenciosamente incluídos ou ignorados.

O formato novo aceita somente arquivos catalogados na raiz do ZIP, sem pasta
externa. Recusa duplicatas, traversal, links, arquivos desconhecidos, inventário
incompleto, divergência de versão/hash e tamanho extraído superior a 64 MiB.
Alterar `stability_agent` para opcional não torna sua ausência aceitável quando
o Player o importa.

SHA-256 atesta integridade em relação a um hash confiável; não substitui assinatura
nem autenticação do canal de distribuição. A implantação inicial continua sendo
uma ação administrativa e deve usar servidor/pacote confiáveis.

## Instalação inicial e migração

Pré-requisitos: Linux com Python 3.10+, Firefox e sessão gráfica do usuário do
Player; manager systemd do usuário acessível; `runuser`, `systemctl`, `loginctl`,
`visudo`, curl e conta administrativa. Os caminhos de serviço atuais pressupõem
um Player por dispositivo. O instalador não instala pacotes do sistema operacional.

O bootstrap provisiona, baixa o pacote da mesma origem do servidor sem seguir
redirecionamentos com token e confere seu SHA-256. Depois invoca o motor do pacote
em diretório temporário. O motor valida novamente todo o pacote antes de alterar
arquivos ou serviços do Player. Configurações opcionais de reconexão Wi-Fi são
aplicadas somente depois da transação bem-sucedida; não integram seu rollback.

Para instalação ou configuração existente, o bootstrap recusa reprovisionamento
antes de solicitar novo token, mesmo quando chamado com `--adopt-legacy`. O caminho
normal é o updater transacional. A adoção legada deve usar o comando administrativo
`player_release.py deploy --adopt-legacy` com pacote local aprovado e configuração
existente. O catálogo novo delimita os caminhos substituídos; um inventário legado
adicional valida Python/imports críticos, registra hashes dos arquivos presentes e
lista obrigatórios da release nova ainda ausentes. Arquivos legados desconhecidos
são copiados para backup e permanecem intactos; dados operacionais explicitamente
preservados não são substituídos. Ausência de import obrigatório da versão legada
bloqueia a migração, orientando reparar/restaurar primeiro.

**Não enviar esta candidata ao updater antigo.** Ele ainda pode omitir módulos
novos e não oferece as garantias da transação. A primeira instalação deste motor
precisa usar o bootstrap administrativo novo ou seu comando `deploy`, após
validação do hash. Reprovisionar gira o token no servidor antes da instalação;
rollback local não desfaz essa operação remota. Preferir migração administrativa
com o `player.env` existente quando a identidade do dispositivo deve permanecer.

Exemplo administrativo de migração local (não executado por esta tarefa):

```text
sudo python3 /caminho/confiavel/player_release.py deploy --package /caminho/candidata.zip --sha256 HASH --version 3.2.3-rc.1 --server-version VERSAO_DO_SERVIDOR --user USUARIO --adopt-legacy
```

O motor confiável usado nesse exemplo deve vir da mesma revisão validada. Sem
`--env-file`, preserva a configuração existente. Na instalação nova é necessário
fornecer configuração, como faz o bootstrap.

O procedimento completo para `arvedi`, identidade existente e seleção local da
RC1 Lab está em [ATUALIZACAO_E_ADOCAO_CONTROLADA.md](ATUALIZACAO_E_ADOCAO_CONTROLADA.md).
O helper administrativo revisado executa `systemd-analyze verify` nos dois escopos
antes de habilitar/iniciar serviços. Ausência da ferramenta ou unit inválida
impede a partida e provoca rollback. O bootstrap público continua recusando uma
instalação existente. Não promover a RC1 para stable nem torná-la recomendação global.

## Atualização e autorização

O Player inicia o updater em unidade transitória independente via
`systemd-run --user --collect`. Reiniciar o serviço do Player não encerra o
supervisor da atualização. O updater importa o motor local, valida o download e
chama o motor administrativo instalado em
`/usr/local/lib/digital-signage-player/player_release.py`.

O helper administrativo e seu catálogo são instalados com propriedade root.
A política sudo gerada deixa de autorizar um script editável no home do Player.
Para não transformar a manutenção em execução arbitrária como root, atualizações
sem senha exigem aprovação prévia de **versão e hash exatos** em:

```text
/etc/digital-signage/player-release-allowlist.json
```

Formato do arquivo mantido pela infraestrutura:

```json
{"3.2.3-rc.2": "sha256_de_64_caracteres_da_release_aprovada"}
```

Esse arquivo deve pertencer a root e não permitir escrita por grupo/outros. Sua
ausência ou divergência bloqueia a atualização antes de alterar o Player. Não é
gerado pelo pacote nem modificado durante rollback. O usuário do Player não pode
usar essa autorização para migrar outra conta ou substituir a configuração por
um arquivo arbitrário. A aprovação administrativa do hash continua necessária
para cada candidata futura; a validação do ZIP pelo servidor, sozinha, não a substitui.

## Transação e rollback

1. Bloqueio exclusivo por dispositivo; cópia do ZIP para diretório privado root.
2. Validação de catálogo, manifesto, versão, hashes, configuração, HOME da conta,
   permissões de destino e espaço para cópias/staging/backup com reserva de 16 MiB.
3. Se existe instalação catalogada, validação de sua integridade antes de atualizar.
4. Plano derivado da união dos catálogos anterior e novo: arquivos novos, alterados,
   opcionais removidos e cópias externas dos serviços.
5. Backup privado em `/var/backups/digital-signage-player/<id>` de conteúdo,
   presença/ausência, modos, dono/grupo e timestamps; configuração local/sistema,
   sudoers e unidades também são cobertos.
6. Snapshot de habilitação/atividade dos serviços e de linger. Recusa estados
   transitórios, unidades mascaradas e watchdog one-shot ainda em execução;
   aguardar e repetir é mais seguro que presumir um estado recuperável.
7. Journal persistente nas fases `backing_up`, `staging`, `prepared` e `installing`;
   staging durável validado novamente; parada das unidades, substituição por arquivo
   temporário e rename, remoção de opcionais obsoletos. Arquivos de backup/journal
   são sincronizados; em Linux, os diretórios envolvidos em rename também.
8. Verificação de hashes de todos os destinos, incluindo cópias do sistema;
   estado `awaiting_restart` antes de daemon-reload/habilitação/restart; estado
   `verifying` antes de três leituras consecutivas de `/health`
   com a versão esperada, dentro de 45 segundos.
9. Apenas então registrar `committed` e enviar ACK `done`.

Qualquer erro capturado provoca restauração dos arquivos anteriores, exclusão
dos arquivos introduzidos, restauração dos serviços/linger e registro
`rolled_back`. Não se usa `copy_if_exists` para omitir obrigatórios e não se
transforma falha de serviço ou restart em aviso de sucesso.

Se a restauração de algum arquivo falhar, os serviços não são religados sobre
uma mistura de versões. Se a restauração dos serviços falhar, o erro também é
explícito. O estado é `rollback_incomplete`, o backup é mantido e novas implantações
são bloqueadas. Isso não significa que seja possível garantir recuperação apesar
de disco quebrado, permissões irrecuperáveis ou backup corrompido; significa que
tais falhas não serão anunciadas como sucesso.

Mídias, perfis de navegador e estado operacional não são revertidos. Arquivos
gerenciados recuperam bytes e metadados básicos; esta versão não promete preservar
ACLs estendidas/SELinux personalizados. Homologar separadamente ambientes que
dependam desses metadados.

## Interrupção e recuperação explícita

Queda de energia ou encerramento forçado pode deixar `installing` no journal.
Não existe alegação de atomicidade entre vários arquivos diante de perda de
energia. Na próxima invocação, o mecanismo identifica transações pendentes antes
de iniciar outra. Fases anteriores à aplicação viram `aborted_before_apply`, sem
restaurar arquivos que não foram alterados. Para aplicação/restart/verificação,
há uma tentativa automática de rollback; a nova implantação não prossegue no
mesmo comando. `rolling_back`, `rollback_incomplete` e uma tentativa automática já
interrompida exigem intervenção explícita. Não há loop de recuperação.

Um administrador pode acionar a mesma decisão sem fornecer novo pacote:

```text
sudo /usr/local/lib/digital-signage-player/player_release.py resume --user USUARIO
```

Para inspecionar e repetir explicitamente a restauração de um backup:

```text
sudo /usr/local/lib/digital-signage-player/player_release.py recover --backup /var/backups/digital-signage-player/ID --user USUARIO
```

`recover` não está autorizado na regra sudo sem senha. Valida os destinos e os
checksums do backup; confirma o estado dos serviços e, para uma instalação
catalogada anteriormente ativa, a saúde e versão restauradas. Permite também
rollback explícito de uma transação `committed`. Se o helper instalado estiver
indisponível, usar a cópia confiável dessa revisão com Python como administrador.
Não apagar journals pendentes para contornar o bloqueio.

A recuperação agora também é uma dependência obrigatória da partida do Player.
O helper `boot-recover` adquire o lock, valida a instalação e resolve transações
interrompidas antes de liberar a unidade principal. A primeira adoção exige parar
e desabilitar o serviço antigo antes do deploy administrativo explícito.
Arquitetura, estados, janela supervisionada de restart e roteiro de VM estão em
[PLAYER_BOOT_RECOVERY.md](PLAYER_BOOT_RECOVERY.md). Os testes simulam perda do
processo/estado volátil; não comprovam boot real nem falhas físicas de microSD.

O backup inclui arquivos sensíveis e permanece privado (diretório 0700, cópias
0600). Definir retenção operacional depois da homologação; não foi adicionada
remoção automática de backups nesta tarefa.

## Validação e limite de liberação

`tests/test_player_release.py` usa exclusivamente diretórios, pacotes e serviços
sintéticos. Cobre obrigatórios/ opcionais, pacote incompleto, versão/hash,
duplicatas/traversal, cópia parcial, falha de aplicação/restart/saúde, rollback
integral e incompleto, configuração e unidades customizadas, recuperação explícita
e propagação de erros do adaptador systemd. Nenhum teste executa serviços reais.

Também validar sintaxe dos três scripts Bash, o comando real de geração e a
extração/validação do ZIP gerado. A suíte de regressão do projeto deve ser
executada com banco/mídias/releases temporários.

O bloqueio de `test_generated_credentials_exclusive` foi corrigido em etapa
separada, com 224 testes aprovados antes da implementação do gate de boot.
Permanece necessária a execução real de systemd/sudo/linger,
migração administrativa e falha/recuperação em VM Linux. O sucesso do
protótipo de iframe não valida esse mecanismo de atualização. Nenhum Raspberry
real deve ser acessado para realizar os testes desta tarefa.
