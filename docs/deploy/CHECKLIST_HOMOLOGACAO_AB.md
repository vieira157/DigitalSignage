# Checklist de homologação — instalação do zero (Servidor + Player A/B)

Uso: marcar cada item numa **máquina Linux limpa**, com o kit final assinado
(`"signed": true`). Todo item começa **PENDENTE** e só passa a **OK** com
evidência (saída de comando, captura de tela ou observação registrada).
Simulação no Windows não substitui nenhum item.

Roteiros: [`INSTALACAO_DO_ZERO.md`](INSTALACAO_DO_ZERO.md) e
[`ASSINATURA_DO_PLAYER.md`](ASSINATURA_DO_PLAYER.md).

Registro: commit do `KIT.json`: ______  SHA-256 do `SHA256SUMS`: ______
fingerprint DER da chave: ______  data: ______  responsável: ______

## Kit e chave

| # | Item | Evidência esperada | Status |
|---|---|---|---|
| K1 | Kit copiado para `/root/ds-kit` (root 0700) | `ls -ld /root/ds-kit` | PENDENTE |
| K2 | `SHA256SUMS` conferido e seu hash igual ao recebido por outro canal | todas as linhas `OK` | PENDENTE |
| K3 | Fingerprint DER da chave pública igual ao recebido por outro canal | `openssl pkey … \| sha256sum` | PENDENTE |
| K4 | Assinatura válida | `Verified OK` | PENDENTE |
| K5 | Kit sem chave privada nem segredo | `grep -rl "PRIVATE KEY"` vazio; nenhum `.env` real | PENDENTE |

## Servidor

| # | Item | Evidência esperada | Status |
|---|---|---|---|
| S1 | Debian 12 ou Ubuntu 24.04 instalado, rede e DNS de `<SERVIDOR>` | `cat /etc/os-release`; `getent hosts <SERVIDOR>` | PENDENTE |
| S2 | Pacotes apt instalados | `apt-get install` sem erro | PENDENTE |
| S3 | Clone do bundle em `/opt/digital-signage/app`, commit igual ao `KIT.json` | `git rev-parse HEAD` | PENDENTE |
| S4 | Código pertence a root, sem escrita para grupo/outros; `origin` HTTPS | `stat`, `git remote -v` | PENDENTE |
| S5 | `complete-install.sh --start-new --transport http --host <SERVIDOR>` concluído | saída do script; senha inicial no cofre | PENDENTE |
| S6 | Dependências pip instaladas (PyPI ou espelho) | log do venv | PENDENTE |
| S7 | Chave pública em `/etc/digital-signage-trust/player-release-public.pem` (root 0644) e `server.env` (root 0600) com `DS_RELEASE_TRUST_KEY`, `DS_ENVIRONMENT`, `DS_WEB_ALLOWED_ORIGINS`, `DS_REQUIRE_DEVICE_TOKEN=1` | `stat`; conteúdo revisado sem expor segredos | PENDENTE |
| S8 | Serviço e Nginx ativos | `systemctl is-active digital-signage nginx` | PENDENTE |
| S9 | Health local e pelo nome | `"status":"ok"`, `app_version` do kit, `"transport":"http"` | PENDENTE |
| S10 | Painel acessível; login admin; troca da senha inicial | observação | PENDENTE |
| S11 | `complete-install.sh --finish`: senha inicial removida, backup e timers | `systemctl is-enabled digital-signage-backup.timer` | PENDENTE |
| S12 | Backup manual e restauração em teste | arquivo de backup; restore com health ok | PENDENTE |
| S13 | Release do Player cadastrada (canal `lab` no LAB, `pilot` em produção), aprovada e recomendada | tela de Versões | PENDENTE |
| S14 | Par ZIP/SIG errado recusado (`REL_SIGNATURE`) | mensagem do painel | PENDENTE |
| S15 | Reboot do servidor: serviço volta sozinho | health após reboot | PENDENTE |

## Player

| # | Item | Evidência esperada | Status |
|---|---|---|---|
| P1 | Debian 12 desktop ou Raspberry Pi OS Bookworm 64-bit; arquitetura `x86_64`/`aarch64` | `uname -m` | PENDENTE |
| P2 | Usuário do Player com login gráfico automático | reboot cai na sessão | PENDENTE |
| P3 | Pacotes apt (`python3 firefox-esr openssl`); Python ≥ 3.11; systemd ≥ 248 | versões | PENDENTE |
| P4 | Tela cadastrada e código de provisionamento gerado | painel | PENDENTE |
| P5 | Instalador com `--http` a partir de `/root/ds-src` e `/root/ds-kit` | saída do instalador | PENDENTE |
| P5a | Instalador recusa fonte gravável por grupo/outros (ex.: cópia em pasta do usuário) sem gravar nada | mensagem "pode ser alterada por outro usuário"; `/etc/ds-player` inexistente | PENDENTE |
| P5b | Nenhum `ds-install.*` restante em `/tmp` após sucesso ou falha | `ls -d /tmp/ds-install.*` vazio | PENDENTE |
| P6 | Fingerprint errado recusado sem gravar nada | mensagem do instalador; `/etc/ds-player` inexistente | PENDENTE |
| P7 | Chave instalada: `/etc/ds-player/trust/release-public.pem` root 0644; `player.env` root:usuário 0640 | `stat` | PENDENTE |
| P8 | `ds-player.service` ativo; `ds-updater.timer` e `ds-updater-boot.service` habilitados; linger | `systemctl` | PENDENTE |
| P9 | `/health`: `player_version` do kit e `capabilities` com `web_direct` | `curl 127.0.0.1:8765/health` | PENDENTE |
| P10 | Tela **online** no painel com a mesma versão | painel | PENDENTE |
| P11 | Exibição real de imagem, vídeo MP4 e página web (com e sem contingência) | observação humana na TV | PENDENTE |
| P12 | Reboot: Player volta sozinho | `/health` após reboot | PENDENTE |
| P13 | Atualização para uma versão posterior assinada | painel `done`; nova versão no `/health` | PENDENTE |
| P14 | Rollback A/B real: release que falha na saúde volta à anterior | estado `ab_state.json`; versão anterior ativa | PENDENTE |
| P15 | Downgrade abaixo da versão mínima recusado | `DOWNGRADE` no painel | PENDENTE |
| P16 | Pacote adulterado ou assinado por outra chave recusado; release ativa mantida | `PKG_SIGNATURE` | PENDENTE |
| P17 | Queda de rede e retorno; falha do navegador e recuperação | logs e `/health` | PENDENTE |
| P18 | Logs sem token nem senha | `journalctl` revisado | PENDENTE |

## Testes automatizados que só rodam em Linux/root

Ignorados na estação Windows; devem ser executados no Linux de homologação
(`python3 -m pytest tests -rs`) e só então marcados como aprovados.

| Testes | Motivo | Status |
|---|---|---|
| `test_ab_engine.py` (4) | symlinks reais | PENDENTE |
| `test_ab_runtime.py` (3) | symlinks reais | PENDENTE |
| `test_ab_install.py` (14) | instalador em root de teste (Linux, bash, openssl), inclusive cópia protegida, troca da origem após a verificação, fontes alteráveis, limpeza em sucesso/falha/interrupção e ZIP traversal | PENDENTE |
| `test_ab_root.py` (5) | UID 0 | PENDENTE |
| `test_ab_updater.py` (1) | identidade real em `/proc` | PENDENTE |
| `test_ab_signature_audit.py` (1) | chave de confiança como symlink | PENDENTE |
