# rc.3 — instalação HTTP, atualização e rollback no laboratório

Player 3.3.0-rc.3 / servidor 2.4.0-rc.3. Use **VM Debian 12 limpa, com sessão gráfica, exclusivamente na rede isolada**. Não use a VM já homologada, o Player 3.2.1 ou os equipamentos físicos. As instruções abaixo serão executadas pelo responsável; esta entrega não faz deploy remoto.

HTTP é uma escolha explícita do laboratório. Mantém autenticação, prompt oculto, SHA, assinatura e transação, mas **não cifra códigos, tokens ou tráfego na rede**. HTTPS continua disponível com validação normal de certificado. Não existe ativação automática ou opção `--insecure`.

## 1. Transferir e conferir

Copie do Windows para a VM limpa os arquivos `dist/digital-signage-lab-3.3.0-rc.3-20261106.zip` e `.zip.sha256`, por SCP ou pasta compartilhada. Exemplo (substitua usuário/IP):

```powershell
scp C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.3-20261106.zip C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.3-20261106.zip.sha256 USUARIO@IP_VM_LIMPA:~/
```

Na sessão gráfica da VM limpa, como usuário comum:

```bash
cd "$HOME" &&
sha256sum -c digital-signage-lab-3.3.0-rc.3-20261106.zip.sha256 &&
mkdir signage-http-rc3 &&
python3 -m zipfile -e digital-signage-lab-3.3.0-rc.3-20261106.zip signage-http-rc3 &&
cd signage-http-rc3
```

Se o diretório já existir, use outro novo. O pacote inclui a rc.2 x86_64 **original, sem alterar um byte do ZIP**, com nova assinatura exclusiva desta rodada, e as rc.3 x86_64/aarch64. Para esta VM use somente x86_64; o painel mantém uma release por versão.

## 2. Preparação administrativa, uma única vez

Na VM limpa, dentro da candidata:

```bash
sudo bash deploy/linux/prepare-player.sh "$(id -un)"
sudo apt-get install -y python3-venv
systemctl --user import-environment DISPLAY XAUTHORITY WAYLAND_DISPLAY XDG_SESSION_TYPE
sha256sum lab-artifacts/LAB-ONLY-public.pem
```

Compare o hash da chave com o relatório desta entrega, por canal confiável. Depois:

```bash
sudo install -d -o root -g root -m 0755 /etc/digital-signage
sudo install -o root -g root -m 0644 lab-artifacts/LAB-ONLY-public.pem /etc/digital-signage/player-release-public.pem
```

Não baixe chave ou instalador por HTTP. O instalador local transferido e a chave pré-instalada formam a confiança inicial. Esta chave é de laboratório; não substitua uma chave operacional. As assinaturas da rc.2 que devem ser usadas estão **neste pacote rc.3**, pois foram emitidas para a mesma chave usada pela rc.3. Não use as `.sig` do pacote de entrega antigo.

## 3. Iniciar servidor novo, sem reutilizar banco ou credenciais

Em um terminal separado, na pasta da candidata, substitua `IP_LAN_DA_VM` pelo IP da interface da rede isolada, alcançável pelo Player. Não use `127.0.0.1`, `localhost`, `0.0.0.0` ou a porta local do túnel do navegador.

```bash
LAB_ROOT="$PWD"
LAB_DATA="$HOME/signage-data-http-rc3"
LAB_SERVER_IP="IP_LAN_DA_VM"
umask 077
mkdir "$LAB_DATA" &&
python3 -m venv "$LAB_ROOT/.server-lab-venv" &&
"$LAB_ROOT/.server-lab-venv/bin/python" -m pip install -r requirements.txt &&
env -i HOME="$LAB_DATA" PATH="$PATH" \
  DS_ENVIRONMENT=lab DS_LAB_ALLOW_HTTP=1 \
  DS_PLAYER_SERVER_BASE="http://$LAB_SERVER_IP:18082" \
  DS_DB_FILE="$LAB_DATA/db.sqlite" \
  DS_MEDIA_DIR="$LAB_DATA/media" DS_RELEASE_DIR="$LAB_DATA/releases" \
  DS_UPLOAD_TEMP_DIR="$LAB_DATA/upload-tmp" \
  DS_INITIAL_CREDENTIALS_FILE="$LAB_DATA/initial-credentials.txt" \
  DS_WEB_ALLOWED_ORIGINS=http://192.0.2.10:8000 \
  "$LAB_ROOT/.server-lab-venv/bin/python" -m uvicorn app:app --host "$LAB_SERVER_IP" --port 18082
```

O banco e a credencial inicial ficam fora do código. Consulte o arquivo privado de credenciais apenas localmente, troque a senha no painel e não inclua credenciais nos relatórios. Mantenha esse terminal aberto. O painel pode ser acessado em `http://IP_LAN_DA_VM:18082` ou pelo túnel SSH do navegador. Em ambos os casos o comando para o dispositivo continuará usando `DS_PLAYER_SERVER_BASE`, **nunca `127.0.0.1:28082`**. O painel deve exibir a faixa **LABORATÓRIO**.

As três configurações são intencionais: `DS_ENVIRONMENT=lab`, `DS_LAB_ALLOW_HTTP=1` e endereço explícito. Ausência de habilitação mantém HTTPS obrigatório para o provisionamento oficial; combinação `production` + HTTP habilitado aborta a inicialização antes de abrir banco.

## 4. Instalação inicial rc.2, iniciada pelo painel

1. Em **Versões do Player**, envie `digital-signage-player-3.3.0-rc.2-x86_64.zip` e sua `.zip.sig` de `lab-artifacts`, versão `3.3.0-rc.2`, canal LAB. Clique **Aprovar candidata** e **Definir como recomendada** somente neste backend descartável.
2. Crie a TV `TV-HTTP-LAB03` pelo painel. Gere o código de provisionamento. Confira se o servidor anunciado é o endereço LAN configurado.
3. No terminal da sessão gráfica do usuário que executará o Player, dentro da candidata, habilite explicitamente o lado instalador:

   ```bash
   export DS_ENVIRONMENT=lab
   ```

4. Execute o comando exibido no painel (`bash ./bootstrap/install_player.sh --server ... --tv-id TV-HTTP-LAB03 --lab-http`). Digite o código somente no prompt oculto. Não use sudo para iniciar o script; ele solicita elevação apenas nas operações administrativas. Não há código ou token nos argumentos.
5. Aguarde conclusão da transação, Firefox e heartbeat indicando rc.2. O bootstrap consulta a habilitação no servidor antes de pedir/enviar o código e verifica assinatura antes de extrair/executar o motor da release. Se falhar, guarde o diagnóstico sem tokens; não copie arquivos manualmente.
6. Pelo painel, publique uma playlist pequena de imagem/MP4 para observar a continuidade durante os próximos passos. A allowlist web do Player é preparação local separada; este roteiro não muda a configuração da homologação web já existente.

O instalador só serve à instalação inicial. Ele recusa sobrescrever um Player/configuração existente. Os passos seguintes usam apenas o painel, sem reinstalar nem executar comandos locais de atualização/rollback.

## 5. Atualização rc.2 → rc.3 pelo painel

Envie o ZIP **x86_64 rc.3** e sua `.sig`, versão `3.3.0-rc.3`, canal LAB. Clique **Aprovar candidata**, selecione somente `TV-HTTP-LAB03` no cartão rc.3 e clique **Autorizar somente selecionados**. Aguarde heartbeat com arquitetura/Python antes de autorizar; compatibilidade desconhecida deve bloquear a ação.

Registre: ID do comando, progresso, resultado, versão rc.3 no painel e continuidade da reprodução. “Definir como recomendada” não atualiza dispositivos sozinho. `done` exige sucesso da transação e verificação local de saúde/Firefox/telemetria. Não desabilite assinatura, não cadastre allowlist de hashes para contornar assinatura e não troque a chave entre versões.

## 6. Rollback rc.3 → rc.2 pelo painel

No cartão da **rc.2**, selecione a mesma TV e clique **Autorizar somente selecionados**. Aguarde novo comando concluir e heartbeat voltar a rc.2; observe a mesma playlist e confirme que identidade/token foram mantidos, sem exibi-los. Os dois pacotes foram assinados pela mesma chave desta rodada; nenhuma troca de confiança ou execução local de `recover` é necessária para esse rollback controlado.

Registre atualização e rollback separadamente como PASS/FAIL, com horários, versões, ID dos comandos e observação visual. Se houver falha, preserve backup/journal e marque FAIL; não trate autorização no painel como prova de instalação concluída. Interrupção de energia, recuperação de falha grave e estabilidade prolongada continuam testes distintos.

Opcional, para observar novamente o dashboard sem alterar essa instalação:

```bash
python3 scripts/functional_lab.py --dashboard-url http://192.0.2.10:8000/ --duration 60 --web-timeout 30
```

Esse último comando continua criando HOME/perfil/portas próprios e não exige pytest. A evidência já informada pelo responsável — dashboard rc.2 exibido por 60,3 segundos — permanece válida para a rc.2.
