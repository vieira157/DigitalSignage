# Instalação do zero — Servidor e Player A/B

Este roteiro instala o Digital Signage em **máquinas novas**: um servidor
Debian 12 (ou Ubuntu 24.04) e um ou mais Players (Debian 12 com desktop ou
Raspberry Pi OS Bookworm 64-bit). Tudo vem de um único **kit de instalação**
gerado a partir de um commit exato (`scripts/build_ab_kit.py`).

Estado: **PENDENTE DE HOMOLOGAÇÃO REAL** até ser executado e validado numa
máquina limpa. Não use em produção antes da aprovação da homologação.

## 0. O kit

| Arquivo | Uso |
|---|---|
| `KIT.json` | commit, branch, versões do servidor e do Player, SHA-256 do pacote |
| `SHA256SUMS` | conferência de todos os arquivos do kit |
| `digital-signage-<servidor>-<commit>.bundle` | código para o **servidor** (`git clone`; o backup e a atualização leem o commit) |
| `digital-signage-<servidor>-<commit>.tar.gz` | mesmo commit, sem Git, para o **Player** |
| `pacotes/digital-signage-player-<versão>.zip` + `.sha256` | release A/B do Player |
| `pacotes/digital-signage-player-<versão>.zip.sig` | assinatura RSA/SHA-256 do pacote (**somente no kit final assinado**) |
| `chave/release-public.pem` | chave **pública** de releases do ambiente (somente no kit final) |

O **fingerprint** da chave pública **não** está no kit: ele é enviado por outro
canal (mensagem, ticket, telefone) e digitado na instalação. A chave **privada**
nunca vai para o kit, o servidor ou o Player. Como assinar e o que pode ser
distribuído: [`ASSINATURA_DO_PLAYER.md`](ASSINATURA_DO_PLAYER.md).

Um kit **preliminar** (`"signed": false` no `KIT.json`) serve apenas para
conferência: sem `.sig` e sem chave pública, o instalador do Player recusa a
instalação e o painel recusa o cadastro da release.

### Cópia segura para a máquina

O instalador do Player roda como root e copia para `/usr/local/lib` código que
executará como root. Logo no início ele copia o pacote, a assinatura, a chave
pública e as fontes do updater e das units para um diretório privado (root,
0700, removido ao final, inclusive em falha ou interrupção) e confere
fingerprint, assinatura, extração e instalação **somente sobre essas cópias**.
As fontes do updater não são assinadas: o instalador recusa fontes (ou
diretórios acima delas) que pertençam a outro usuário, que grupo/outros possam
gravar ou que sejam links simbólicos. Por isso o kit deve ficar num diretório
que **somente root** pode alterar. Nunca execute a partir de uma pasta do
usuário do Player ou de `/tmp` copiada por outro usuário.

Transfira o kit (ex.: `scp -r kit usuario@IP:ds-kit-transferencia`) e, como root:

```bash
install -d -o root -g root -m 0700 /root/ds-kit && cp -R ~usuario/ds-kit-transferencia/. /root/ds-kit/ && chown -R root:root /root/ds-kit && chmod -R go-w /root/ds-kit
```

Confira **a cópia de root** (não a de transferência):

```bash
cd /root/ds-kit && sha256sum SHA256SUMS && sha256sum -c SHA256SUMS && cat KIT.json
```

O SHA-256 do próprio `SHA256SUMS` (primeira linha) deve ser igual ao recebido
**por outro canal**, junto com o fingerprint da chave. Só o pacote do Player é
assinado; o bundle e o `.tar.gz` (código do servidor, do instalador e do
updater) são protegidos por esse valor conferido fora do kit.

```bash
openssl pkey -pubin -in chave/release-public.pem -outform DER | sha256sum
```

```bash
openssl dgst -sha256 -verify chave/release-public.pem -signature pacotes/digital-signage-player-*.zip.sig pacotes/digital-signage-player-*.zip
```

Esperado: todas as linhas `OK`, o fingerprint igual ao recebido por fora e
`Verified OK`. Qualquer divergência: **pare**.

### Dependências externas

O kit leva o código, o pacote do Player e a chave pública. A instalação
**não é offline**: ainda depende de:

| Tipo | Servidor | Player |
|---|---|---|
| Pacotes apt (repositório Debian/Ubuntu ou espelho interno) | `python3 python3-venv git curl sqlite3 ffmpeg nginx` | `python3 firefox-esr openssl` |
| Pacotes pip (PyPI por HTTPS, ou espelho/proxy corporativo) | `requirements.txt` + `requirements-constraints.txt`: versões fixadas, **sem hash**; rodas para a arquitetura do servidor | nenhum |
| Downloads do servidor Digital Signage | — | `/health` e `/api/player/provision` na instalação; playlists, mídias e releases depois |
| DNS / rede | nome `<SERVIDOR>` resolvido por navegadores e Players; HTTP TCP 80 até o Nginx | acesso a `http://<SERVIDOR>` |
| Certificados | nenhum no transporte HTTP interno (sem TLS) | nenhum |
| Infraestrutura corporativa | proxy para apt/PyPI, se houver; cofre para a senha inicial | login automático; política de rede cabeada |
| Atualização futura do servidor | `origin` HTTPS no GitHub e PyPI (`update-server.sh` também instala `requirements-dev.txt` para validar o candidato) | — |

O código-fonte do servidor e do Player **não** é baixado da Internet: vem do
bundle e do `.tar.gz` do kit.

---

## Parte 1 — Servidor (Debian 12 / Ubuntu 24.04, como root)

Use `su -` (ou `sudo -i`) apenas nos passos indicados. Defina antes o nome DNS
(ou IP fixo) pelo qual navegadores e Players acessarão o servidor; abaixo,
`<SERVIDOR>`.

### 1.1 Pacotes do sistema

```bash
apt-get update && apt-get install -y python3 python3-venv git curl sqlite3 ffmpeg nginx
```

`ffmpeg` (ffprobe) é obrigatório para aceitar vídeos MP4. A instalação baixa
as dependências Python do PyPI: a máquina precisa de acesso HTTPS ao PyPI
durante a instalação.

### 1.2 Código no caminho canônico, pertencente a root

```bash
git clone -b "$(python3 -c 'import json;print(json.load(open("/root/ds-kit/KIT.json"))["branch"])')" /root/ds-kit/digital-signage-*.bundle /opt/digital-signage/app
```

```bash
cd /opt/digital-signage/app && git rev-parse HEAD && python3 -c 'import json;print(json.load(open("/root/ds-kit/KIT.json"))["commit"])'
```

Os dois valores devem ser iguais. Depois:

```bash
chown -R root:root /opt/digital-signage/app && chmod -R go-w /opt/digital-signage/app
```

```bash
git -C /opt/digital-signage/app remote set-url origin https://github.com/vieira157/DigitalSignage.git
```

(O `origin` HTTPS é exigido por `update-server.sh` em atualizações futuras.)

### 1.3 Instalação e primeiro início

```bash
cd /opt/digital-signage/app && bash deploy/linux/complete-install.sh --start-new --transport http --host <SERVIDOR>
```

O script cria o usuário de serviço `digital-signage`, os diretórios em
`/var/lib/digital-signage`, o venv, as units systemd, o `server.env`
(root:root 0600) e o site Nginx, e inicia o serviço. Ele mostra **uma vez** a
senha inicial do `admin`: guarde-a no cofre corporativo.

### 1.4 Chave de releases e páginas web

```bash
install -o root -g root -m 0644 /root/ds-kit/chave/release-public.pem /etc/digital-signage-trust/player-release-public.pem && runuser -u digital-signage -- test -r /etc/digital-signage-trust/player-release-public.pem && echo "serviço lê a chave"
```

A chave fica em `/etc/digital-signage-trust/` (criado pelo `complete-install.sh`),
**não** em `/etc/digital-signage`, que é 0700 e o serviço não consegue ler.

Edite `/etc/digital-signage/server.env` (`nano /etc/digital-signage/server.env`):

- `DS_RELEASE_TRUST_KEY=/etc/digital-signage-trust/player-release-public.pem` (já vem no exemplo);
- `DS_ENVIRONMENT=production` (releases candidatas no canal `pilot`; finais no `production`); num servidor de **homologação** com a chave de homologação, `DS_ENVIRONMENT=lab` (canal `lab`);
- `DS_WEB_ALLOWED_ORIGINS=` com as origens dos dashboards, ex.: `http://192.0.2.10:8000`;
- `DS_REQUIRE_DEVICE_TOKEN=1` (já vem no exemplo).

```bash
systemctl restart digital-signage.service && curl -s http://127.0.0.1:8000/health && curl -s http://<SERVIDOR>/health
```

Esperado: `"status":"ok"`, `"app_version"` igual ao `server_version` do `KIT.json`
e `"transport":"http"`.

### 1.5 Primeiro acesso e conclusão

1. Abra `http://<SERVIDOR>` no navegador, entre como `admin` com a senha
   inicial e troque a senha em **Usuários**.
2. Conclua (remove a senha inicial do `server.env`, faz backup e liga os timers):

```bash
cd /opt/digital-signage/app && bash deploy/linux/complete-install.sh --finish
```

```bash
systemctl is-enabled digital-signage.service nginx.service digital-signage-backup.timer && systemctl is-active digital-signage.service nginx.service
```

### 1.6 Cadastrar a release do Player

No painel, **Versões do Player**:

1. Envie `pacotes/digital-signage-player-<versão>.zip` e o `.zip.sig`; versão
   igual à do `KIT.json`; canal **pilot** para versão candidata
   (`3.4.0-ab.N`) ou **production** para versão final. Num servidor de
   homologação com `DS_ENVIRONMENT=lab`, o único canal aceito é **lab**.
2. **Aprovar candidata** e **Definir como recomendada**.

Um par ZIP/SIG errado é recusado (`REL_SIGNATURE`): não contorne, gere o kit de novo.

---

## Parte 2 — Player A/B (Debian 12 desktop ou Raspberry Pi OS Bookworm 64-bit)

Pré-requisitos (política local da máquina, não feitos pelo instalador):

- usuário comum do Player (abaixo `<USUARIO>`) com **login gráfico automático**
  (LightDM: `autologin-user=<USUARIO>` em `/etc/lightdm/lightdm.conf`);
- rede cabeada com acesso a `http://<SERVIDOR>`;
- no Raspberry Pi: cópia da imagem do cartão antes de instalar.

### 2.1 Pacotes (como root)

```bash
apt-get update && apt-get install -y python3 firefox-esr openssl
```

Requisitos verificados pelo instalador: Python ≥ 3.11, systemd ≥ 248, OpenSSL.

### 2.2 Código do kit

```bash
install -d -o root -g root -m 0700 /root/ds-src && tar -xzf /root/ds-kit/digital-signage-*.tar.gz -C /root/ds-src && ls /root/ds-src
```

### 2.3 Cadastro da TV no painel

1. **Telas** → nova Tela com o identificador (abaixo `<TV_ID>`, ex. `TV01`).
2. **Gerar código de provisionamento** (válido por 1 hora, uso único). O painel
   mostra o comando do instalador com marcadores; use o comando abaixo.

### 2.4 Instalação (como root, na raiz do código extraído)

```bash
cd /root/ds-src/digital-signage-* && bash ./bootstrap/install_player.sh --server http://<SERVIDOR> --tv-id <TV_ID> --player-user <USUARIO> --package /root/ds-kit/pacotes/digital-signage-player-<VERSAO>.zip --signature /root/ds-kit/pacotes/digital-signage-player-<VERSAO>.zip.sig --release-public-key /root/ds-kit/chave/release-public.pem --release-key-fingerprint <FINGERPRINT_RECEBIDO_POR_FORA> --http
```

O instalador confere o fingerprint e a assinatura **antes** de gravar qualquer
coisa, confirma em `/health` que o servidor declara `DS_TRANSPORT=http` e só
então pede o código de provisionamento (digitação oculta). Instala:

- `/opt/ds-player/releases/<versão>/` + `current` (root, somente leitura);
- `/etc/ds-player/player.env` (root:`<USUARIO>` 0640, contém o token) e `/etc/ds-player/trust/`;
- `/usr/local/lib/ds-updater/` + `ds-updater-boot.service`, `ds-updater.timer` (root);
- `ds-player.service` e `ds-player-restart.path` (usuário) e linger.

### 2.5 Verificação (como `<USUARIO>`)

```bash
systemctl --user status ds-player.service --no-pager && curl -s http://127.0.0.1:8765/health | python3 -m json.tool | head -40
```

Esperado: unit `active (running)`; `player_version` igual ao do `KIT.json`;
`capabilities` contém `web_direct`; `sync_ok: true` após a primeira playlist;
Firefox em tela cheia. No painel, a Tela aparece **online** com a mesma versão.

Reinicie a máquina (`systemctl reboot`, como root) e repita 2.5: o Player deve
voltar sozinho após o login automático.

---

## Parte 3 — Checklist de aceite da instalação

Checklist completo de homologação (servidor, Player, segurança e testes que só
rodam em Linux): [`CHECKLIST_HOMOLOGACAO_AB.md`](CHECKLIST_HOMOLOGACAO_AB.md).

| Item | Como confirmar |
|---|---|
| Kit íntegro | `sha256sum -c SHA256SUMS`, fingerprint por fora, `Verified OK` |
| Servidor como serviço | `systemctl is-active digital-signage nginx`; `/health` ok após reboot |
| Senha inicial removida | `complete-install.sh --finish` concluído |
| Release cadastrada | aparece aprovada e recomendada; SIG errada é recusada |
| Player instalado | `ds-player.service` ativo; versão e `web_direct` no `/health` |
| Reprodução | imagem, vídeo MP4 e página web exibidos **na tela** (observação humana) |
| Reboot | servidor e Player voltam sem intervenção |

Testes de atualização, rollback, queda de rede e falha do navegador seguem o
roteiro de homologação do projeto (documento interno, fora do kit).

## Parte 4 — Problemas comuns

| Sintoma | Causa provável | Ação |
|---|---|---|
| `REL_TRUST` ao enviar release | chave pública ausente ou `DS_RELEASE_TRUST_KEY` errado | 1.4 |
| `REL_VALIDATION: pacote recusado` (auditoria: `PermissionError`) | o serviço não lê a chave (ex.: chave dentro de `/etc/digital-signage`, que é 0700) | mover para `/etc/digital-signage-trust/` e ajustar `DS_RELEASE_TRUST_KEY` (1.4) |
| `REL_SIGNATURE` | ZIP e SIG de origens diferentes | conferir 0; nunca forçar |
| `REL_CHANNEL` | canal incompatível com `DS_ENVIRONMENT` | candidata → `pilot`; final → `production` |
| Página web não pode ser cadastrada | `DS_WEB_ALLOWED_ORIGINS` vazio ou sem a origem | 1.4 |
| Vídeo recusado ("ffprobe obrigatório") | pacote `ffmpeg` ausente | 1.1 |
| Instalador: "servidor não declara DS_TRANSPORT=http" | servidor sem transporte HTTP interno | 1.3 com `--transport http` |
| Instalador: "impressão digital ... não confere" | chave diferente da informada | parar; conferir a chave e o canal |
| URL sem contingência bloqueada (409, `web_direct`) | Player sem a capacidade (versão anterior) | atualizar o Player pela release do kit |
| Player sem imagem após reboot | login automático não configurado | pré-requisitos da Parte 2 |

## O que nunca fazer

- Copiar a chave **privada** para servidor, Player ou kit.
- Usar a chave de homologação em produção.
- Editar o SQLite, os releases ou `/opt/ds-player` manualmente.
- Desativar a verificação de assinatura ou usar `--lab-http` em produção.
- Executar o instalador a partir de um diretório que outro usuário possa
  alterar (pasta do usuário do Player, `/tmp`, pendrive montado para todos).
- Instalar um kit cujo `SHA256SUMS` ou fingerprint não tenha sido conferido
  com o valor recebido por outro canal.
