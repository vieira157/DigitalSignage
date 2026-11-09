# Roteiro único — homologação rc.4 no Debian 12

**PENDENTE DE HOMOLOGAÇÃO REAL.** Execute somente em VM descartável limpa, com Debian 12 x86_64 e desktop, usuário `arvedi`, rede isolada. Endereço previsto: `172.29.223.202`. Não executar em produção, Raspberry ou DigitalSignage-LAB. Não reaproveitar diretórios/banco/chave/Player da rc.3. Se já houver instalação, chave ou porta ocupada, **pare e prepare outra VM/snapshot limpo**, sem apagar nem sobrescrever o ambiente existente. Este documento não autoriza o agente a executar comandos remotos.

## 1. Windows — transferir a entrega íntegra

No PowerShell, confira o SHA-256 publicado em `dist\digital-signage-lab-3.3.0-rc.4-20261106.zip.sha256`:

```powershell
Get-FileHash C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.4-20261106.zip -Algorithm SHA256
scp C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.4-20261106.zip C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.4-20261106.zip.sha256 C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.4-20261106.zip.sig C:\DigitalSignage\dist\lab-artifacts-3.3.0-rc.4\LAB-ONLY-public.pem arvedi@172.29.223.202:~/
```

Compare também o fingerprint da chave com `lab-artifacts-3.3.0-rc.4/package-validation.json`, obtido no Windows por canal confiável. Não buscar chave/instalador via HTTP.

## 2. Debian — conferir e extrair em diretório novo

Terminal comum, sem sudo:

```bash
cd "$HOME" &&
sha256sum -c digital-signage-lab-3.3.0-rc.4-20261106.zip.sha256 &&
openssl dgst -sha256 -verify LAB-ONLY-public.pem -signature digital-signage-lab-3.3.0-rc.4-20261106.zip.sig digital-signage-lab-3.3.0-rc.4-20261106.zip &&
mkdir signage-http-rc4 &&
python3 -m zipfile -e digital-signage-lab-3.3.0-rc.4-20261106.zip signage-http-rc4 &&
cd signage-http-rc4 &&
(cd lab-artifacts && sha256sum -c digital-signage-player-3.3.0-rc.4-x86_64.zip.sha256 && sha256sum -c digital-signage-player-3.3.0-rc.5-x86_64.zip.sha256)
```

Esperado: `OK` e `Verified OK`. Qualquer divergência: pare; não tente instalar. As SIGs das duas versões devem ser as desta mesma entrega.

## 3. Debian — pré-requisitos e chave de laboratório

Na raiz da candidata:

```bash
test "$(id -un)" = arvedi &&
test ! -e "$HOME/DigitalSignagePlayer/player.env" &&
test ! -e /etc/digital-signage/player-release-public.pem &&
test -z "$(ss -H -ltn 'sport = :18082')" &&
sudo bash deploy/linux/prepare-player.sh arvedi &&
sudo apt-get install -y python3-venv ffmpeg &&
sudo install -d -o root -g root -m 0755 /etc/digital-signage &&
sudo install -o root -g root -m 0644 lab-artifacts/LAB-ONLY-public.pem /etc/digital-signage/player-release-public.pem
```

Qualquer `test` que falhar é critério de parada, não instrução para remover arquivos. O usuário precisa poder usar sudo. Login gráfico/autologin é política local da VM: configure-o no desktop antes do teste de reboot. O preparo instala autostart que importa DISPLAY/XAUTHORITY/Wayland no manager; não troca senha nem configura autologin.

## 4. Debian servidor — iniciar banco e servidor novos

Em terminal separado, execute:

```bash
cd "$HOME/signage-http-rc4" &&
umask 077 &&
mkdir "$HOME/signage-data-http-rc4" &&
python3 -m venv .server-lab-venv &&
.server-lab-venv/bin/python -m pip install -r requirements.txt
```

Depois inicie (e mantenha o terminal aberto):

```bash
cd "$HOME/signage-http-rc4" &&
env -i HOME="$HOME/signage-data-http-rc4" PATH="$PATH" \
  DS_ENVIRONMENT=lab DS_LAB_ALLOW_HTTP=1 \
  DS_PLAYER_SERVER_BASE=http://172.29.223.202:18082 \
  DS_RELEASE_TRUST_KEY=/etc/digital-signage/player-release-public.pem \
  DS_REQUIRE_DEVICE_TOKEN=1 \
  DS_DB_FILE="$HOME/signage-data-http-rc4/db.sqlite" \
  DS_MEDIA_DIR="$HOME/signage-data-http-rc4/media" \
  DS_RELEASE_DIR="$HOME/signage-data-http-rc4/releases" \
  DS_UPLOAD_TEMP_DIR="$HOME/signage-data-http-rc4/upload-tmp" \
  DS_INITIAL_CREDENTIALS_FILE="$HOME/signage-data-http-rc4/initial-credentials.txt" \
  DS_WEB_ALLOWED_ORIGINS=http://10.4.250.83:82 \
  "$HOME/signage-http-rc4/.server-lab-venv/bin/python" -m uvicorn app:app --host 172.29.223.202 --port 18082
```

Abra `http://172.29.223.202:18082`. Leia a credencial inicial apenas no arquivo privado local, entre e troque a senha. Confirme servidor **2.4.0-rc.4** e faixa **LABORATÓRIO**. `/health` deve indicar `status=ok` e `lab_http_enabled=true`. Se usar túnel no navegador, o comando do Player deve continuar apontando para **172.29.223.202:18082**, nunca `127.0.0.1:28082`.

## 5. Terminal gráfico Debian — preflight real, sem consumir código

Abra o terminal dentro do desktop de `arvedi`:

```bash
cd "$HOME/signage-http-rc4" &&
systemctl --user import-environment DISPLAY XAUTHORITY WAYLAND_DISPLAY XDG_SESSION_TYPE &&
python3 scripts/lifecycle_preflight.py --output "$HOME/lifecycle-preflight-rc4.json"
```

Esperado: checks `system_missing_unit`, `user_missing_unit`, `graphical_connection` em PASS. O JSON contém o retorno real de `is-enabled` para uma unit inexistente. Isso não aprova instalação/Firefox. Em `SYS_MANAGER`/GUI FAIL, pare e corrija a sessão/dependências. Não gere código enquanto o preflight falhar.

## 6. Painel + terminal gráfico — instalação inicial rc.4

1. Em **Versões do Player**, envie `lab-artifacts/digital-signage-player-3.3.0-rc.4-x86_64.zip` e a correspondente `.zip.sig`. Versão `3.3.0-rc.4`, canal LAB. Clique **Aprovar candidata** e **Definir como recomendada**. O cadastro precisa rejeitar assinatura errada; não avance se isso falhar.
2. Crie `TV-AUDIT-RC4` no painel. Gere código de provisionamento. Não cole código em terminal como argumento, relatório ou histórico.
3. No terminal gráfico, na raiz da candidata:

   ```bash
   export DS_ENVIRONMENT=lab
   export DS_WEB_ALLOWED_ORIGINS=http://10.4.250.83:82
   bash ./bootstrap/install_player.sh --server http://172.29.223.202:18082 --tv-id TV-AUDIT-RC4 --player-user arvedi --lab-http
   ```

   O painel deve apresentar comando equivalente. Digite o código no prompt oculto. O script solicita sudo para operações administrativas.
4. Confirme Firefox, serviço ativo e TV online com versão **3.3.0-rc.4**. Aguarde o heartbeat; `credential_issued` sozinho não é sucesso. Preserve o ID do journal/horários, sem copiar token. Em falha, siga a seção 10.

## 7. Painel — imagem, vídeo e página web

Cadastre imagem, MP4 pequeno e página `http://10.4.250.83:82/` com timeout **30 s**; publique playlist **imagem → MP4 → página web → imagem**. Observe a execução real, transições, progresso do MP4 e dashboard. Não exija `postMessage` da página externa. Registre separadamente carregamento, exibição iniciada e confirmação visual humana; telemetria de iframe não prova fidelidade visual.

Para o teste automatizado direto do dashboard, sem pytest e sem substituir a URL por falhas sintéticas, execute este **comando principal de observação**:

```bash
python3 "$HOME/signage-http-rc4/scripts/functional_lab.py" --dashboard-url http://10.4.250.83:82/ --duration 60 --web-timeout 30
```

Ele cria HOME/perfil/portas próprios e imprime o caminho do relatório. Faça essa observação separada da avaliação visual do Player instalado para não confundir as janelas. Depois execute o cenário sintético, também isolado, que mantém indisponibilidade/timeout/cache/watchdog:

```bash
python3 "$HOME/signage-http-rc4/scripts/functional_lab.py"
```

Esses comandos não instalam nem fazem update/rollback. Guarde `report.json`, `report.md` e amostras. Confirmação visual depende de observação no Firefox real.

## 8. Painel — atualizar rc.4 → rc.5 e voltar rc.5 → rc.4

Envie `digital-signage-player-3.3.0-rc.5-x86_64.zip` e sua `.zip.sig`, versão `3.3.0-rc.5`, canal LAB; aprove. Selecione **somente TV-AUDIT-RC4** e **Autorizar somente selecionados**. Não reinstale, não execute updater manualmente, não troque chave. Registre comando, estado final, heartbeat rc.5 e continuidade da playlist. A rc.5 é pacote de ensaio do mesmo motor corrigido.

Para rollback, no cartão **rc.4**, selecione a mesma TV e autorize pelo painel. Exija comando concluído, heartbeat **3.3.0-rc.4**, reprodução e identidade preservadas. Não reutilize código de provisionamento. A recomendação de versão, sozinha, não dispara atualização.

## 9. Debian — reboot e recuperação por interrupção, ensaios distintos

Após update/rollback bem-sucedidos, registre as versões e execute `sudo reboot` na VM descartável. Entre na sessão gráfica de `arvedi` (ou confirme autologin configurado). Reinicie o **servidor de laboratório** com o comando da seção 4, sem repetir `mkdir`, venv ou criação do banco. O servidor deste roteiro roda em terminal e não foi instalado como serviço persistente. O Player deve iniciar pelo autostart/systemd, reproduzir cache durante ausência do servidor e voltar a reportar rc.4 quando o backend estiver disponível.

Interrupção durante deploy é ensaio destrutivo da VM descartável: use snapshot externo antes, preserve journals e tenha console. Autorize rc.5 pelo painel e interrompa a energia da VM pelo hypervisor enquanto o journal estiver em fase de aplicação; registre a fase exata. Após ligar, o gate deve recuperar a rc.4 ou bloquear com diagnóstico explícito se as evidências forem insuficientes. Não classifique como PASS uma interrupção antes do início ou depois do commit. Não execute esse ensaio em VM com dados a preservar. Esta entrega não o executou.

## 10. Recuperação segura — critérios de parada

- `REL_SIGNATURE/REL_TRUST/REL_HASH`: não tente novamente com arquivos misturados. No painel, rejeite o cadastro; envie SIG correta pelo formulário de correção, confira auditoria, aprove novamente. Se o ZIP mudou, use nova versão. Não edite SQLite nem substitua arquivos manualmente.
- `PROV_CODE`: código expirado/consumido não é reutilizável. Resolva primeiro a causa; gere **nova tentativa** no painel. Não reprovisione um Player funcional para corrigir update.
- `PROV_RELEASE_COMPAT`: confira release recomendada, arquitetura x86_64 e Python 3.11. Não force a compatibilidade.
- `SYS_*` ou `GUI_UNAVAILABLE`: confira login gráfico, manager de usuário, permissões, dependências e preflight. Não apague units para esconder a falha.
- `rolled_back`/`aborted_before_apply`: veja `previous_version`, `recovery_errors` e inventário no journal. Se era instalação inicial, estado vazio é esperado e não equivale a Player instalado. Só gere novo código depois de confirmar restauração e ausência de instalação ativa.
- `rollback_incomplete`, backup inválido, múltiplas transações ou `TX_RECOVERED_RETRY`: **pare**; preserve `/var/backups/digital-signage-player`, journals e logs locais. Esses backups contêm configuração privada: não publique nem anexe seu conteúdo bruto.

Para inspeção local, sem tokens:

```bash
systemctl --user status digital-signage-player.service digital-signage-player-recovery.service --no-pager
journalctl --user -u digital-signage-player.service -u digital-signage-player-recovery.service --since today --no-pager
sudo find /var/backups/digital-signage-player -maxdepth 2 -name transaction.json -print
```

Depois de inspecionar um journal específico, com supervisor encerrado e Player parado, um administrador pode executar a recuperação usando o **motor rc.4 transferido e verificado**, inclusive quando a primeira instalação removeu o helper durante rollback. Substitua `ID_EXATO_INSPECIONADO`; não escolha um diretório por tentativa e erro:

```bash
sudo python3 "$HOME/signage-http-rc4/player/player_release.py" recover --backup /var/backups/digital-signage-player/ID_EXATO_INSPECIONADO --user arvedi
```

Não execute esse comando durante atualização em andamento. Ele preserva o journal; recusa destinos/evidências inválidos. Após restauração confirmada de instalação anterior, use `systemctl --user start digital-signage-player.service`, que passa pelo gate. Se o estado anterior era vazio, refaça preflight e gere novo código; não tente iniciar arquivos inexistentes. Se continuar incompleto, mantenha bloqueado e encaminhe diagnóstico sanitizado. Nenhuma instrução deste roteiro requer excluir banco, backup, unit, chave ou configuração existente.

## 11. Checklist de aprovação real

Todos os itens começam **NOT TESTED** nesta entrega; preencha PASS/FAIL, horário e evidência após executar:

| Item | Evidência exigida |
|---|---|
| Assinaturas/ZIPs/chave | SHA-256 e Verified OK de cada par; rejeição de SIG errada no painel |
| Instalação limpa e unit ausente | preflight real, journal committed, serviço ativo |
| systemd/GUI indisponíveis | recusa clara antes do consumo do código |
| Heartbeat | versão/arquitetura/Python/estado online corretos |
| Imagem, MP4, web | playlist no Firefox; dashboard observado por >=60 s; confirmação visual separada |
| Sintéticos | relatório de indisponibilidade, timeout, contingência, cache e watchdog |
| Upgrade rc.4 → rc.5 | comando do painel concluído, versão rc.5, reprodução |
| Rollback rc.5 → rc.4 | comando do painel concluído, versão rc.4, identidade/configuração preservadas |
| Interrupção durante update | fase registrada, journal, recuperação verificada ou bloqueio seguro |
| Reboot | início automático após sessão gráfica; cache e reconexão/heartbeat |
| Segurança | prompt oculto; nenhum token em argv/log; produção HTTP recusado; chave protegida |

Não marcar produção aprovada por resultado unitário. A transição literal rc.2 → rc.3 e retorno com os ZIPs históricos **não foi homologada** e não faz parte da nova instalação corrigida. Nenhum artefato histórico foi alterado.
