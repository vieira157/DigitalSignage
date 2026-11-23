# Candidata de laboratório — Player 3.3.0-rc.1 / servidor 2.4.0-rc.1

Esta entrega é para homologação isolada. Não está aprovada para produção. Não execute instaladores, `prepare-player.sh`, atualizações de serviços ou migração da instalação 3.2.1 para testar a reprodução.

## Transferir do Windows

No PowerShell, transfira o ZIP principal e seu checksum para o diretório de laboratório já existente:

```powershell
scp C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.1-20261105.zip C:\DigitalSignage\dist\digital-signage-lab-3.3.0-rc.1-20261105.zip.sha256 arvedi@DigitalSignage-LAB:/home/arvedi/player-lab/
```

Também é possível copiar os dois arquivos por pasta compartilhada. Não copie sobre `/home/arvedi/DigitalSignagePlayer` nem sobre o checkout existente.

Na VM, em um terminal da sessão gráfica do usuário `arvedi`:

```bash
cd /home/arvedi/player-lab
sha256sum -c digital-signage-lab-3.3.0-rc.1-20261105.zip.sha256
mkdir candidate-3.3.0-rc.1-20261105
python3 -m zipfile -e digital-signage-lab-3.3.0-rc.1-20261105.zip candidate-3.3.0-rc.1-20261105
cd candidate-3.3.0-rc.1-20261105
```

O `mkdir` deve criar um diretório novo. Se ele já existir, escolha outro nome, preservando a execução anterior.

## Comando principal

```bash
bash scripts/run_lab.sh
```

O comando verifica a integridade dos arquivos extraídos, cria `.lab-venv` dentro da candidata, instala as dependências Python nesse ambiente e executa a suíte e o teste funcional. A instalação das dependências requer acesso ao índice Python configurado. Não usa `sudo`.

Requisitos: Debian 12, Python 3.11 com `venv`, Firefox ESR, `ffmpeg` com encoder H.264 e sessão gráfica funcional. OpenSSL executa o teste criptográfico; Node.js é opcional para os testes sintéticos de JavaScript. Dependências ausentes devem ser providenciadas pelo administrador separadamente. O script não instala pacotes do sistema.

## Isolamento e evidências

- Cada execução cria `test-results/qualification-<identificador>/` e preserva os resultados.
- O teste funcional usa um HOME próprio dentro desse diretório, perfil Firefox próprio, mídia sintética e duas portas locais escolhidas dinamicamente.
- O servidor de conteúdo do teste responde somente em `127.0.0.1`; não distribui comandos operacionais nem tokens.
- A playlist inicial é **imagem → vídeo MP4 H.264 → página web com JavaScript → imagem**. Depois são simulados HTTP 503 e timeout da página, perda do servidor de laboratório e encerramento do Firefox de teste.
- A recuperação é feita pelo watchdog real do Player de laboratório. Somente processos com o caminho exato do perfil isolado são encerrados.
- O Firefox de laboratório pode aparecer sobre o Player legado na tela. O serviço, o perfil, as mídias e a configuração da instalação legada não são modificados.
- Relatórios: `report.md`, `report.json`, `pytest.xml`, `pytest.log`. Se a etapa funcional executar: `functional/samples.json` e `functional/player.log`.

`PASS` significa execução aprovada; `FAIL`, execução reprovada; `BLOCKED`, dependência/ambiente impeditivo; `NOT TESTED`, verificação não executada. O comando retorna erro se houver FAIL ou BLOCKED. A etapa funcional dura aproximadamente dois minutos, além da suíte Python.

O teste de vídeo exige progresso real de `currentTime`, ausência de erro informado pelo decoder, reprodução muda e eventos de término/repetição. O teste web distingue acessibilidade HTTP, iframe carregado sem confirmação e confirmação do JavaScript pelo fixture. Nenhum resultado sintético equivale à aprovação visual no Firefox.

## Conferência visual acompanhada

Observe enquadramento, nitidez, transições, fluidez do MP4 e retorno às imagens. Registre a observação junto ao relatório. O teste automatizado não aprova sozinho a qualidade visual, estabilidade prolongada, uso de memória ou Raspberry aarch64. O dashboard IIS/SAP não é acessado por padrão e ainda exige homologação opcional de leitura na VM.

## Conteúdo da entrega

O ZIP principal contém código do servidor e Player, templates, scripts, catálogo, manifestos, serviços, migração aditiva e testes. `lab-artifacts/` contém os pacotes específicos x86_64 e aarch64, checksums, assinaturas e chave pública **exclusivamente de laboratório**, além dos resultados do Windows. A existência do pacote aarch64 não comprova sua execução no Raspberry.

Os dois pacotes possuem a mesma versão lógica; o cadastro atual do servidor mantém uma release por versão. Use x86_64 no backend isolado de laboratório e aarch64 no ambiente de Raspberry quando houver aprovação. Não cadastre ambos com a mesma versão no mesmo banco.

## Operação após homologação e autorização futura

**Raspberry novo:** preparação administrativa única com `sudo bash deploy/linux/prepare-player.sh arvedi`, sessão gráfica configurada pela infraestrutura, certificado HTTPS confiável e chave pública de releases instalada em `/etc/digital-signage/player-release-public.pem` (diretório root:root sem escrita por outros; chave 0644). Na sessão gráfica, usar `bash bootstrap/install_player.sh --server https://SERVIDOR --tv-id TV-LAB --player-user arvedi`; o código de provisionamento é digitado em prompt oculto. Esse instalador recusa uma instalação existente. Não executar esse fluxo na VM legada para esta homologação.

**Player legado:** primeira adoção administrativa com backup e serviço anterior parado/desabilitado, usando o motor novo e `deploy --adopt-legacy`. Isso continua exigindo uma janela própria e autorização; não é feito pelo teste. As atualizações normais são solicitadas pelo usuário operacional, com helper root restrito para arquivos/serviços privilegiados. O helper exige assinatura confiável ou hash previamente autorizado pela infraestrutura. Não foi substituído por sudo arbitrário.

**Atualização centralizada:** enviar ZIP e `.sig` em Releases, aprovar a candidata, selecionar uma única TV canário e autorizar. Aguardar resultado e telemetria antes de selecionar outro conjunto. O cadastro não atualiza TVs automaticamente. O backend confere manifesto, checksum e arquitetura/Python informados; o dispositivo valida assinatura, compatibilidade, backup, arquivos, serviços, Firefox e telemetria recente antes de confirmar. Dispositivos antigos sem a nova telemetria precisam da primeira migração administrativa.

**Assinatura:** a chave privada de produção deve permanecer fora do servidor e dos Players. Assinar com `python3 scripts/build_player_release.py --output PACOTE.zip --server-version 2.4.0-rc.1 --architecture aarch64 --signing-key CHAVE_PRIVADA`. A chave pública distribuída nesta entrega é de laboratório e não deve ser instalada como confiança de produção. HTTPS confiável também é necessário para proteger credenciais; o servidor físico atual em HTTP não foi alterado.

**Páginas web:** autorizar origens exatas por `DS_WEB_ALLOWED_ORIGINS` no servidor e Player, por exemplo `http://192.0.2.10:8000`. Na Biblioteca, abrir “Adicionar Página Web / editar”, informar nome, URL e imagem de contingência. Adicionar à playlist e configurar duração por ocorrência. Publicar somente para Players compatíveis. O backend não busca a URL. O Player realiza a verificação de acessibilidade sem token e aplica política de iframe, sandbox e ausência de Referer. `onload` é registrado como renderização não confirmada; apenas mensagem explícita da página confirma seu JavaScript, sem comprovar a validade dos dados SAP. Páginas com restrições de incorporação permanecem na contingência.

**Servidor:** o procedimento existente permanece `sudo bash deploy/linux/update-server.sh --commit SHA_COMPLETO_APROVADO --branch BRANCH_APROVADA`. Prepara checkout/venv isolados, backup verificável, testes e migração em cópia do banco antes de ativar. Alteração/remoção de dados ou colunas bloqueia o caminho de rollback automático. A candidata local ainda não tem commit autorizado; o ZIP serve à homologação, não a esse comando de produção.

**Rollback:** pelo painel, autorizar uma release anterior aprovada e compatível. Antes de voltar para Player sem web, publicar e sincronizar uma playlist só de imagens/vídeos. O dispositivo também bloqueia downgrade com estado web incompatível. Falha de transação restaura arquivos e serviços; se necessário, restaura a cópia anterior do estado compatível. Recuperação administrativa usa `player_release.py recover --backup /var/backups/digital-signage-player/IDENTIFICADOR --user arvedi`, após inspeção e com o Player parado. Para servidor, o código/venv anterior é recuperado quando seguro; restauração de banco é explícita e exige backup compatível, sem sobrescrever dados novos automaticamente.

## Bloqueios de produção

Reprodução real e observação visual na VM, instalação/recuperação real com systemd, estabilidade prolongada e hardware aarch64 permanecem requisitos. Também faltam a chave/certificados de produção, a migração administrativa inicial dos legados e a aprovação de commit/release. Nenhum commit, push, publicação ou deploy faz parte desta entrega.
