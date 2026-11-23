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
| `pacotes/digital-signage-player-<versão>.zip` + `.sig` + `.sha256` | release A/B do Player, assinada |
| `chave/release-public.pem` | chave **pública** de releases do ambiente |

O **fingerprint** da chave pública **não** está no kit: ele é enviado por outro
canal (mensagem, ticket, telefone) e digitado na instalação. A chave **privada**
nunca vai para o kit, o servidor ou o Player.

Copie o kit para a máquina (ex.: `scp -r kit usuario@IP:/tmp/ds-kit`) e confira:

```bash
cd /tmp/ds-kit && sha256sum -c SHA256SUMS && cat KIT.json
```

```bash
openssl pkey -pubin -in chave/release-public.pem -outform DER | sha256sum
```

```bash
openssl dgst -sha256 -verify chave/release-public.pem -signature pacotes/digital-signage-player-*.zip.sig pacotes/digital-signage-player-*.zip
```

Esperado: todas as linhas `OK`, o fingerprint igual ao recebido por fora e
`Verified OK`. Qualquer divergência: **pare**.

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
git clone -b "$(python3 -c 'import json;print(json.load(open("/tmp/ds-kit/KIT.json"))["branch"])')" /tmp/ds-kit/digital-signage-*.bundle /opt/digital-signage/app
```

```bash
cd /opt/digital-signage/app && git rev-parse HEAD && python3 -c 'import json;print(json.load(open("/tmp/ds-kit/KIT.json"))["commit"])'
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
install -o root -g root -m 0644 /tmp/ds-kit/chave/release-public.pem /etc/digital-signage/player-release-public.pem
```

Edite `/etc/digital-signage/server.env` (`nano /etc/digital-signage/server.env`):

- `DS_RELEASE_TRUST_KEY=/etc/digital-signage/player-release-public.pem` (já vem no exemplo);
- `DS_ENVIRONMENT=production` (releases candidatas no canal `pilot`; finais no `production`);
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
   (`3.4.0-ab.N`) ou **production** para versão final.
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
mkdir -p /tmp/ds-src && tar -xzf /tmp/ds-kit/digital-signage-*.tar.gz -C /tmp/ds-src && ls /tmp/ds-src
```

### 2.3 Cadastro da TV no painel

1. **Telas** → nova Tela com o identificador (abaixo `<TV_ID>`, ex. `TV01`).
2. **Gerar código de provisionamento** (válido por 1 hora, uso único). O painel
   mostra o comando do instalador com marcadores; use o comando abaixo.

### 2.4 Instalação (como root, na raiz do código extraído)

```bash
cd /tmp/ds-src/digital-signage-* && bash ./bootstrap/install_player.sh --server http://<SERVIDOR> --tv-id <TV_ID> --player-user <USUARIO> --package /tmp/ds-kit/pacotes/digital-signage-player-<VERSAO>.zip --signature /tmp/ds-kit/pacotes/digital-signage-player-<VERSAO>.zip.sig --release-public-key /tmp/ds-kit/chave/release-public.pem --release-key-fingerprint <FINGERPRINT_RECEBIDO_POR_FORA> --http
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
