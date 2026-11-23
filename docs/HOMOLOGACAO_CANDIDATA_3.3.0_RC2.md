# Homologação isolada — Player 3.3.0-rc.2 / servidor 2.4.0-rc.2

Roteiro para 06/11/2026. Não é autorização de produção. O laboratório real anterior (rc.1) e o Player 3.2.1 devem permanecer intactos. Os comandos abaixo são para o responsável executar posteriormente; não foram executados na VM por esta entrega.

## Transferência e extração

No Windows, usando a conta de laboratório já existente:

```powershell
scp C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.2-20261105.zip C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.2-20261105.zip.sha256 arvedi@DigitalSignage-LAB:/home/arvedi/player-lab/
```

Pode copiar os mesmos dois arquivos por pasta compartilhada. Não copie por cima do checkout, do HOME ou do banco da homologação anterior.

No terminal da sessão gráfica da VM, como `arvedi`, sem sudo:

```bash
cd /home/arvedi/player-lab &&
sha256sum -c digital-signage-lab-3.3.0-rc.2-20261105.zip.sha256 &&
mkdir candidate-3.3.0-rc.2-20261105 &&
python3 -m zipfile -e digital-signage-lab-3.3.0-rc.2-20261105.zip candidate-3.3.0-rc.2-20261105 &&
cd candidate-3.3.0-rc.2-20261105
```

Se o diretório já existir, escolha outro diretório novo; não sobrescreva resultados. Pré-requisitos do teste principal: Python 3.11, Firefox ESR e sessão gráfica Debian 12. Não precisa instalar dependências Python nem aguardar pytest.

## Comando principal: dashboard real

```bash
python3 scripts/functional_lab.py --dashboard-url http://192.0.2.10:8000/ --duration 60 --web-timeout 30
```

O teste cria diretório, HOME, perfil Firefox e portas loopback próprios. Não usa tokens, banco ou playlists da homologação anterior. A URL real permanece a mesma durante toda a observação: não há substituição por endpoints sintéticos, perda de rede injetada ou encerramento proposital do Firefox durante os 60 segundos. Ao concluir, somente o Player e o perfil criados pelo teste são encerrados. A janela de laboratório pode cobrir a janela legada; isso não modifica seu serviço ou perfil.

O timeout de 30 segundos limita o carregamento inicial (inclui a sondagem e o carregamento do iframe), não espera `postMessage`. Após o início de exibição, exige pelo menos 60 segundos contínuos de telemetria recente para o mesmo item/sessão. O limite total permite inicialização, timeout e observação. A duração configurada do item evita sua troca durante esse intervalo.

Resultados em `test-results/firefox-<id>/report.md` e `report.json`; amostras e log em `functional/samples.json` e `functional/player.log`. Ausência de `postMessage` é `NOT TESTED` para confirmação opcional, nunca FAIL por si só. `web_loaded` indica evento load, `web_display_started` indica iframe revelado pelo Player e `web_confirmed` indica mensagem válida da aplicação. Nenhum desses estados aprova pixels ou dados de negócio automaticamente.

Durante a janela, observe o dashboard e registre no relatório: URL, versão rc.2, navegador, início/fim, legibilidade, dados apresentados e eventual erro. O campo visual automatizado continuará `NOT TESTED`; anexe a conclusão humana separadamente. Para observar por mais tempo, use `--duration 120` ou maior. O retorno do processo é não zero se houver FAIL ou BLOCKED.

## Teste sintético separado, somente quando necessário

```bash
python3 scripts/functional_lab.py
```

Requer também `ffmpeg` com H.264. Executa imagem → MP4 → página web de fixture → imagem e depois injeta indisponibilidade, timeout curto de 2 segundos, interrupção do Firefox de teste e indisponibilidade do servidor loopback. Mantém cache, recuperação pelo watchdog e verificações de transição. Esse comando não acessa o dashboard real. A confirmação `postMessage` continua obrigatória para a fixture criada expressamente para oferecê-la.

A homologação rc.1 já confirmou imagem, MP4, dashboard real, transições, contingência, cache e watchdog. Essa evidência não precisa ser descartada nem repetida para investigar a mensagem opcional. A execução sintética rc.2 serve à regressão posterior, sem substituir a observação real.

## Provisionamento: painel isolado

Para validar o servidor rc.2, crie banco/credenciais/mídias próprios em um diretório novo ao lado da extração (credenciais fora do código são obrigatórias). Não use o banco existente, a TV `TV-LAB-WEB01` nem seu token. Em outro terminal, dentro da candidata:

```bash
LAB_ROOT="$PWD"
LAB_DATA="$(dirname "$LAB_ROOT")/server-lab-rc2-20261106"
umask 077
mkdir "$LAB_DATA" &&
python3 -m venv "$LAB_ROOT/.server-lab-venv" &&
"$LAB_ROOT/.server-lab-venv/bin/python" -m pip install -r requirements.txt &&
env -i HOME="$LAB_DATA" PATH="$PATH" \
  DS_DB_FILE="$LAB_DATA/db.sqlite" \
  DS_MEDIA_DIR="$LAB_DATA/media" \
  DS_RELEASE_DIR="$LAB_DATA/releases" \
  DS_UPLOAD_TEMP_DIR="$LAB_DATA/upload-tmp" \
  DS_INITIAL_CREDENTIALS_FILE="$LAB_DATA/initial-credentials.txt" \
  DS_WEB_ALLOWED_ORIGINS=http://192.0.2.10:8000 \
  "$LAB_ROOT/.server-lab-venv/bin/python" -m uvicorn app:app --host 127.0.0.1 --port 18082
```

Caso a porta esteja ocupada, escolha outra livre. Esse servidor só aceita acesso local; encerre com Ctrl+C. Abra `http://127.0.0.1:18082` no navegador da VM e consulte a credencial gerada no arquivo privado indicado (não copie para relatórios). Crie uma TV nova `TV-RC2-DESCARTAVEL`.

1. Gere código pelo painel HTTP. Deve aparecer orientação para HTTPS, sem botão/comando de instalação.
2. A geração de código não provisiona nem homologa instalação. Para API em laboratório, use exclusivamente essa TV nova e não imprima o token retornado. As regressões automatizadas cobrem consumo único, invalidação do token anterior, cancelamento dos comandos antigos e rejeição de confirmação tardia.
3. Para validar o instalador oficial, use **outra VM descartável/snapshot**, com conta gráfica nova, dependências/sessão gráfica preparadas administrativamente, servidor HTTPS de laboratório e certificado já confiável no cliente. No backend descartável, cadastre o pacote **x86_64** e marque-o estável/recomendado exclusivamente nesse laboratório antes de consumir o código: o bootstrap exige uma release disponível. Se for testar em seguida a atualização rc.1 → rc.2, use como instalação inicial o pacote x86_64 rc.1 do ZIP preservado; se testar somente a instalação, pode usar rc.2. Não execute o instalador na VM que contém o Player legado: ele instala arquivos de sistema e serviços compartilhados.
4. Acesse o painel por HTTPS. Copie o comando exibido, execute no terminal da conta nova e forneça o código no prompt oculto. `--code` é recusado. Não use `-k`, `--insecure` ou alteração global da validação TLS.
5. Se não houver HTTPS confiável, marque o instalador como BLOCKED e solicite preparação do ambiente. O fluxo API anteriormente homologado não substitui esse requisito.

## Atualização centralizada e rollback — roteiro administrativo futuro

Executar somente na VM descartável preparada para instalação, sem o legado. Esta entrega não instala a chave de confiança nem qualquer serviço. O cadastro atual admite uma release por versão: use **x86_64 na VM**. O pacote aarch64 exige outro backend de laboratório ou outra versão; não substitua silenciosamente um pacote pela outra arquitetura.

1. Confira `sha256sum -c` para os ZIPs em `lab-artifacts`. Confira a assinatura com:

   ```bash
   openssl dgst -sha256 -verify lab-artifacts/LAB-ONLY-public.pem -signature lab-artifacts/digital-signage-player-3.3.0-rc.2-x86_64.zip.sig lab-artifacts/digital-signage-player-3.3.0-rc.2-x86_64.zip
   ```

2. A chave pública desta rc.2 é exclusiva deste laboratório. Um administrador deve provisioná-la no cliente descartável em `/etc/digital-signage/player-release-public.pem`, proprietário root, sem escrita por grupo/outros, e conferir o hash por canal confiável. A chave privada não acompanha a entrega. Não substitua chaves em clientes existentes.
3. Cadastre o ZIP x86_64 e sua `.sig` no painel isolado, como versão `3.3.0-rc.2`. Deve nascer draft. Aguarde heartbeat contendo arquitetura e Python da TV descartável; aprove a release e autorize somente essa TV. Não use “estável” como aprovação de produção.
4. Verifique fila, download autenticado, SHA, assinatura, progresso e resultado. Sucesso exige `/health` da nova versão, Firefox ativo e telemetria recente. Verifique backup/journal em `/var/backups/digital-signage-player/` na VM descartável.
5. Para rollback controlado, cadastre o ZIP x86_64 rc.1 preservado. Como a chave rc.1 é diferente, a infraestrutura deve aprovar explicitamente o digest exato desse pacote para o teste de retorno. Nesse caminho de allowlist, cadastre o ZIP rc.1 **sem sua antiga assinatura**: quando uma assinatura é fornecida, ela sempre será verificada contra a chave instalada. Não troque a chave no meio da transação. Autorize a versão anterior pelo painel, observe saúde e reprodução e registre o backup. A allowlist administrativa usa o mapa JSON `versão: sha256` em `/etc/digital-signage/player-release-allowlist.json`, protegido por root. Se não puder preparar essa aprovação no cliente descartável, registre rollback real como BLOCKED.
6. Não use Player 3.2.1 como alvo de rollback da playlist web. Para retornar a versões sem web é necessário publicar/sincronizar conteúdo só imagem/vídeo; o dispositivo também verifica o estado em cache.
7. Recuperação após falha/reboot e interrupção de energia exige teste próprio nessa VM descartável. Inspecione o journal antes de usar `player_release.py recover --backup CAMINHO_EXATO --user USUARIO_DO_LAB`. Nunca reutilize um backup de outro dispositivo/instalação.
8. Para reprovisionamento, utilize a TV descartável: deixe um comando pendente, gere e consuma novo código; o token anterior deve receber 401, a fila antiga deve ficar cancelada/failed e ACK tardio deve receber 409. Uma TV diferente não pode confirmar o comando alheio (404).

O bootstrap inicial continua confiando no servidor HTTPS e no SHA entregue por ele. A verificação pela chave local protege a manutenção centralizada após preparação administrativa; a assinatura não substitui confiança no bootstrap. Atualização/rollback real, instalador HTTPS e recuperação com systemd **não estão homologados pela geração desses pacotes**.
