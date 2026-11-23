# Atualização administrativa e primeira adoção do Player

## Escopo e pré-requisitos

Procedimento futuro para execução humana em janela autorizada. Nenhum servidor
ou Raspberry foi acessado para preparar esta alteração. Não muda Nginx, DNS,
firewall, conteúdo web ou o bootstrap de banco. Homologar units/sudo e recuperação
em VM Linux antes de autorizar o Raspberry. Testes Windows não comprovam systemd.

Base revisada: `faf4511c66109e5ea63307a044ad85516370ab38`. As correções deste documento
ainda precisam integrar uma nova revisão aprovada; o SHA antigo não as contém.
Não inventar o SHA futuro nem usar alterações locais como pacote de produção.

## 1. Executor de atualização do servidor

O servidor antigo não reconhece a opção nova. Disponibilizar um checkout completo
da nova revisão aprovada em `/root/digital-signage-maintenance`, root, sem escrita
por grupo/outros, usando o canal de entrega autorizado. Não copiar código sobre
`/opt/digital-signage/app` e não trocar sua branch manualmente para contornar a
proteção. O wrapper do checkout administrativo chama seu próprio server_ops.py,
que opera sobre os caminhos canônicos da instalação existente.

Na sessão administrativa, preencher o SHA completo realmente aprovado:

```bash
TARGET_COMMIT=SHA_COMPLETO_40_HEX_DA_NOVA_REVISAO_APROVADA
sudo git -C /root/digital-signage-maintenance status --porcelain=v1
test "$(sudo git -C /root/digital-signage-maintenance rev-parse HEAD)" = "$TARGET_COMMIT"
sudo python3 /root/digital-signage-maintenance/deploy/linux/server_ops.py update --help
sudo git -C /opt/digital-signage/app branch --show-current
sudo git -C /opt/digital-signage/app rev-parse HEAD
sudo git -C /opt/digital-signage/app status --porcelain=v1 --untracked-files=all
sudo bash /root/digital-signage-maintenance/deploy/linux/preflight-server.sh --mode online
```

Esperado: ambos os checkouts limpos, ajuda contendo `--allow-branch-switch`, SHA
administrativo correto e preflight aprovado. Registrar commit anterior, estado
dos timers e health; suspender uploads/alterações e manutenção concorrente durante
a janela. O lock do helper não substitui a coordenação da retenção, que usa outro
lock. O preflight offline exige a porta 8000 livre; não usá-lo com app ativo.

Comando de atualização, excepcional e administrativo:

```bash
sudo bash /root/digital-signage-maintenance/deploy/linux/update-server.sh \
  --allow-branch-switch \
  --branch feat/dashboard-sap-web \
  --commit "$TARGET_COMMIT"
```

Sem a flag, branch diferente continua sendo recusada. A flag não autoriza outra
branch nem relaxa SHA: fetch usa `refs/heads/feat/dashboard-sap-web` e seu tip deve
ser exatamente o SHA informado. Origin deve ser HTTPS. Branch inválida, remoto
inexistente, árvore suja e SHA divergente impedem a troca. O journal com tag
`digital-signage-operations` registra branch/commit anterior, branch/SHA solicitado
e autorização da transição, sem credenciais.

Continuam sendo usados clone candidato isolado, checkout detached e venv novo.
São criados backups consistentes antes da preparação e da troca. Código e venv
anteriores permanecem preservados. server.env, banco, mídias e releases não são
substituídos pela troca de código. As migrações aditivas existentes da aplicação
continuam executando na inicialização normal.

## 2. Isolamento dos testes e evidências

Cada execução cria `/tmp/signage-update-tests-<id>` privado (0700). O executor
remove variáveis DS_* herdadas antes de definir explicitamente:

| Dados | Destino dentro da raiz |
|---|---|
| DS_DB_FILE | test.db |
| DS_MEDIA_DIR | media/ |
| DS_RELEASE_DIR | releases/ |
| DS_UPLOAD_TEMP_DIR | upload-tmp/ |
| DS_INITIAL_CREDENTIALS_FILE | credentials.txt |
| DS_RETENTION_LOCK | runtime/retention.lock |
| HOME / USERPROFILE | home/ |
| TMPDIR / TMP / TEMP | tmp/ |
| XDG cache/config/state/data/runtime | subdiretórios próprios |
| LOCALAPPDATA / APPDATA | data/ |
| PYTHONPYCACHEPREFIX / COVERAGE_FILE | cache/python e .coverage |
| pytest --basetemp | pytest/ |

PYTEST_ADDOPTS, PYTEST_PLUGINS e PYTEST_DEBUG herdados são removidos; autoload de
plugins externos é desabilitado. A senha inicial é sintética por execução. Não
se imprime o ambiente. Logs de pytest ficam em pytest.log 0600; falha preserva
essa raiz e failure.json com tipo de erro, sem mensagem/valores sensíveis.
O operador recebe somente o caminho privado. Não publicar logs/dados sintéticos
sem inspeção: falhas de testes podem conter valores gerados. Em sucesso, a raiz
é removida após verificar seu destino. Preparações concorrentes têm IDs distintos.

Nos testes atuais, APP/VENV/ENV/BACKUPS dos helpers são substituídos por caminhos
sintéticos; referências canônicas em assertions de units são somente texto. Não
há importação de app contra banco real. O teste real de upload é executado também
em subprocesso com auditoria que recusa arquivos graváveis e SQLite fora da raiz
temporária (exceto dispositivo nulo). Essa prova não autoriza executar testes
arbitrários não revisados como root.

## 3. Aceite e rollback do servidor

```bash
sudo systemctl status digital-signage.service --no-pager
sudo journalctl -t digital-signage-operations -n 100 --no-pager
sudo journalctl -u digital-signage.service -n 150 --no-pager
curl --fail --silent --show-error --noproxy '*' http://127.0.0.1:8000/health
curl --fail --silent --show-error --noproxy '*' http://signage.example.com/health
sudo bash /opt/digital-signage/app/deploy/linux/preflight-server.sh --mode online
sudo git -C /opt/digital-signage/app rev-parse HEAD
curl --fail --silent --show-error --noproxy '*' http://signage.example.com/bootstrap/install.sh \
  | grep -nE -- '--player-user|--adopt-legacy|Existing Player/configuration'
```

APP_VERSION continua 2.3.1-stability-night; confirmar o commit, não apenas a versão.
Falha capturada durante troca/health restaura o par código/venv e preserva os dados.
Se o retorno também falhar, serviço permanece parado. Não usar restore-server.sh
para falha apenas de código: ele restaura banco, mídias, releases e configuração.
Preservar o par app-before-ID/venv-before-ID e diagnósticos. Retorno manual exige
identificar esse par exato, serviço parado e lock operacional; não selecionar por
mtime, misturar IDs ou executar outro update supondo que isso seja rollback.
Queda de energia no meio das renomeações ainda exige inspeção administrativa.

## 4. Artefatos da adoção local do Player

Disponibilizar, por canal autorizado, estes dois arquivos root-owned e sem escrita
por grupo/outros, dentro de `/root/digital-signage-adoption` (diretório 0700):

- `player_release.py`: helper administrativo da **nova revisão revisada**, com a
  validação das units antes da partida;
- `player.zip`: cópia exata do ZIP Lab existente, sem reconstruí-lo nem alterá-lo.

O helper externo valida/aplica o ZIP e instala o helper protegido contido nesse
ZIP. A RC1 publicada não ganha automaticamente a alteração de validação de units;
por isso a primeira adoção deve ser conduzida pelo helper administrativo novo.
Não extrair e executar cegamente um helper antigo do ZIP para substituir esse passo.
O pacote existente conserva seus arquivos, manifesto, versão e SHA originais.

Verificações administrativas no laboratório (sem mostrar token):

```bash
sudo stat -c '%U:%G %a %n' /root/digital-signage-adoption \
  /root/digital-signage-adoption/player_release.py /root/digital-signage-adoption/player.zip
printf '%s  %s\n' \
  EC25677A2DBDC555DA37D6DE84D8B9C69A72329096266E8F0ABF4E3F76B0AA9F \
  /root/digital-signage-adoption/player.zip | sudo sha256sum --check --strict
uname -m
python3 --version
systemd-analyze --version
getent passwd arvedi
sudo test -d /home/arvedi/DigitalSignagePlayer.backup-consistente-antes-rc1
sudo cmp -s /home/arvedi/DigitalSignagePlayer/player.env \
  /home/arvedi/DigitalSignagePlayer.backup-consistente-antes-rc1/player.env
sudo grep '^DS_TV_ID=' /home/arvedi/DigitalSignagePlayer/player.env
curl --fail --silent --show-error --noproxy '*' http://signage.example.com/health
```

Esperado: hash OK, aarch64, Python 3.11.2, systemd 252, home correto e identidade
conhecida. Comparação de env divergente exige inspeção; não copiar o env do backup
sobre o atual automaticamente. O backup existente deve permanecer intacto; o
helper cria adicionalmente seu próprio backup transacional. Confirmar Firefox,
visudo, sudo, runuser e sessão gráfica/gerenciador systemd do usuário disponíveis.

## 5. Parada e comando exato de adoção

```bash
PLAYER_UID=$(id -u arvedi)
sudo -u arvedi env XDG_RUNTIME_DIR="/run/user/$PLAYER_UID" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$PLAYER_UID/bus" \
  systemctl --user disable --now digital-signage-player.service
sudo -u arvedi env XDG_RUNTIME_DIR="/run/user/$PLAYER_UID" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$PLAYER_UID/bus" \
  systemctl --user is-enabled digital-signage-player.service
sudo -u arvedi env XDG_RUNTIME_DIR="/run/user/$PLAYER_UID" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$PLAYER_UID/bus" \
  systemctl --user is-active digital-signage-player.service
```

`is-enabled` deve mostrar disabled e retornar não zero; `is-active`, inactive
também retorna não zero. Conferir a saída, não interpretar esses códigos como
sucesso de habilitação. Se o user manager não responder, interromper; não usar o
gerenciador de sistema como substituto. Então:

```bash
sudo python3 /root/digital-signage-adoption/player_release.py deploy \
  --package /root/digital-signage-adoption/player.zip \
  --sha256 EC25677A2DBDC555DA37D6DE84D8B9C69A72329096266E8F0ABF4E3F76B0AA9F \
  --version 3.2.3-rc.1 \
  --server-version 2.3.1-stability-night \
  --user arvedi \
  --adopt-legacy
```

Não fornecer --env-file, --tv-id ou código de provisionamento. O primeiro é
desnecessário para preservar o env existente; os outros não pertencem a esse
subcomando. O helper valida hash, manifesto, versão, arquitetura/Python/servidor,
inventaria o legado, cria backup, instala arquivos/units/sudoers, valida units
nos escopos user/system e só depois executa daemon-reload/habilitação/restart.
Ausência de systemd-analyze ou falha de verify impede iniciar a versão nova.
O serviço principal depende da recovery; sucesso exige retorno saudável.

## 6. Lab e identidade

O ZIP e --version selecionam **explicitamente** 3.2.3-rc.1 apenas neste dispositivo.
Não há consulta de seleção nem POST de provisionamento nessa adoção. Não promover
para stable, não alterar a recomendação global, nem disparar update em lote.
O provisionamento normal escolhe a versão recomendada primeiro (sem restringir
ao canal stable nessa consulta), e depois uma stable. Ele não oferece argumento
de versão explícita; publicar em Lab não seleciona automaticamente essa RC1.

Por padrão, preservar PCP01: env/token/identidade/cache/estado permanecem iguais.
TV-RPI-HML exige decisão explícita e procedimento separado de identidade e token
no servidor. Não basta editar DS_TV_ID mantendo o token de PCP01. Não foi adicionada
troca de identidade ao helper, nem é necessário consumir código de provisionamento
para adotar PCP01. Se a decisão for trocar identidade, suspender este procedimento
até aprovar o fluxo separado; não o simular com --env-file.

## 7. Aceite e rollback do Player

```bash
sudo -u arvedi env XDG_RUNTIME_DIR="/run/user/$PLAYER_UID" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$PLAYER_UID/bus" \
  systemctl --user status digital-signage-player.service --no-pager
sudo -u arvedi env XDG_RUNTIME_DIR="/run/user/$PLAYER_UID" \
  DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$PLAYER_UID/bus" \
  journalctl --user -u digital-signage-player-recovery.service -n 100 --no-pager
curl --fail --silent --show-error --noproxy '*' http://127.0.0.1:8765/health
sudo cmp -s /home/arvedi/DigitalSignagePlayer/player.env \
  /home/arvedi/DigitalSignagePlayer.backup-consistente-antes-rc1/player.env
```

Health deve confirmar 3.2.3-rc.1. Usar a porta efetiva do player.env se não for
8765. A recovery oneshot pode ficar inactive após sucesso; conferir Result e
journal, não exigir que permaneça ativa. Revisar identidade PCP01, cache e ciclo
local. Não atualizar outro Player até validar boot e falhas em VM Linux.

Erros capturados tentam rollback transacional. Falha na restauração deixa
rollback_incomplete, backup/staging/diagnóstico e exige intervenção. Não repetir
deploy nem apagar journal. Com Player parado e após corrigir a causa, usar o
helper administrativo externo (que continua disponível mesmo se o instalado for
removido pelo rollback):

```bash
sudo python3 /root/digital-signage-adoption/player_release.py recover \
  --backup /var/backups/digital-signage-player/ID_EXATO_DA_TRANSACAO \
  --user arvedi
```

O identificador deve vir da transação registrada, nunca ser inventado ou escolhido
somente pela data. A versão legada volta com serviço desabilitado conforme o estado
exigido antes da adoção. Inspecionar o conjunto restaurado antes de iniciar o
serviço antigo. O backup consistente anterior permanece uma segunda evidência;
não sobrepor diretórios manualmente nem restaurar token/identidade às cegas.
