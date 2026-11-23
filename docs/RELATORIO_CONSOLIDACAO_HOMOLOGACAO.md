# Consolidação da homologação — 05/11/2026

Entrega local destinada a laboratório, sem aprovação de produção. Player **3.3.0-rc.2**, servidor **2.4.0-rc.2**; mínimo de servidor do Player mantido em 2.4.0-rc.1. Manifesto, constante do Player e identificação da candidata estão alinhados. Nenhum commit, push, deploy ou acesso à VM, servidor físico ou Raspberry foi executado.

## Estado inicial e preservação

Branch `feat/dashboard-sap-web`, base `8e83f22`, com alterações acumuladas e arquivos novos da implementação anterior. A retomada encontrou 19 arquivos rastreados modificados e 16 novos, incluindo as oito correções pendentes descritas pelo responsável. Não houve reset, limpeza destrutiva ou descarte de código. O diff acumulado foi revisado junto aos testes e aos catálogos.

O ZIP rc.1 permanece preservado em `dist/digital-signage-lab-3.3.0-rc.1-20261105.zip`, SHA-256 `ec4eaa8202af2e394e02ed82621dc46293f85b2fd34c67fb6a38218360d6ebd2`. Pacotes e chave pública anteriores não foram sobrescritos.

Evidência informada pelo responsável, em 05/11/2026: servidor 2.4.0-rc.1 e Player 3.3.0-rc.1 na VM Debian 12 Hyper-V, TV `TV-LAB-WEB01`; painel, cadastro, código, provisionamento API, token, sincronização, `sync_ok=true`, Firefox, publicação e repetição de playlist imagem/MP4/dashboard real funcionaram. Homologação anterior: 10 PASS, 1 FAIL pela exigência inadequada de mensagem no dashboard externo, 1 NOT TESTED. Essa evidência pertence à rc.1; não prova execução da rc.2 nem homologação do instalador oficial.

## Correções anteriores preservadas e validadas

- `iframe.onload` registra carregamento, seguido de exibição iniciada; não comprova pixels, JavaScript ou dados de negócio.
- Mensagem `digital-signage-ready` é confirmação adicional, aceitando somente origem e janela esperadas. Sua ausência não equivale a falha.
- Contingência para indisponibilidade, erro, bloqueio e timeout; limpeza do iframe, listeners e callbacks na troca do item.
- Observação real separada dos cenários sintéticos: URL invariável, mínimo de 60 segundos contínuos após exibição iniciada, timeout padrão de 30 segundos, sem encerramento proposital do navegador durante a observação.
- Diretórios e HOME absolutos; tokens e variáveis DS anteriores não são herdados; perfil Firefox próprio.
- CLI funcional direta sem pytest/pip. Cenários sintéticos de indisponibilidade, timeout de 2 segundos, cache e watchdog continuam disponíveis separadamente.
- Conteúdo web aditivo, allowlist de origens, iframe isolado, mídia de contingência e publicação imutável; imagens e MP4 preservados.
- Catálogo de release, validação de arquitetura/Python/versão, SHA, assinatura, atualização transacional, backup, exigência de saúde e recuperação preservados.

## Defeitos reproduzidos e novas correções

Quatro regressões adicionadas falharam antes da correção (evidência `test-results/rc2-provision-before.xml`):

1. Painel HTTP oferecia comando rejeitado pelo instalador. Agora orienta configurar HTTPS confiável e não mostra comando/botão de instalação.
2. Mesmo em HTTPS, o comando incluía o código em argv. Agora baixa o script com TLS validado para arquivo temporário privado, só executa após download bem-sucedido e deixa o terminal disponível para o prompt oculto. Entradas interpoladas são escapadas para shell. `--code` é explicitamente recusado pelos dois instaladores idênticos.
3. Um ACK para ID de comando de outra TV podia alterar seu job de atualização mesmo sem alterar o comando. Agora exige atualização válida do comando pertencente à TV autenticada e restringe também o job à mesma TV; retorna 404 quando não pertence ao dispositivo.
4. ACK tardio podia mudar comando cancelado por reprovisionamento para done/running. Agora estados terminais não reabrem: retorna 409. O cancelamento já existente e a invalidação do token anterior foram preservados e exercitados.

Servidor identificado como 2.4.0-rc.2 por conter essas correções. O empacotador lê sua versão diretamente do código, sem importar/inicializar o servidor. README do Player atualizado para rc.2.

## Testes efetivamente executados

Regressões finais: **269 testes distintos PASS**, 0 FAIL, 0 SKIP. Rodada principal: 265 PASS em 652.394 s; transporte: 4 PASS. Evidências: `test-results/rc2-regression.xml` e `test-results/rc2-transport.xml`, também distribuídas em `lab-artifacts/`. Cobertura: provisionamento/ACK entre TVs, autenticação e permissões, heartbeat/saúde, conteúdo web/publicação/cache, ciclo JS, observação real simulada, releases centralizadas, assinatura, catálogo, atualização/rollback/boot recovery e migração aditiva. Avisos de depreciação FastAPI não foram tratados como falhas.

- Primeira validação das correções pendentes: **28 PASS**, 0 FAIL; `test-results/resume-rc2-web.xml`. Dashboard funcional simulado, ciclo de vida JS, conteúdo web, releases centralizadas, assinatura RSA real com OpenSSL e catálogo.
- Reprodução dos quatro defeitos acima: **4 FAIL antes da correção**, preservados como evidência histórica; não são resultados finais da candidata.
- Transporte/instalador com stubs sem rede: **4 PASS**, 0 FAIL; `test-results/rc2-transport.xml`. Download mantém token na origem configurada; redirecionamentos de download/ACK recusados; HTTP e código em argv recusados antes de qualquer chamada de rede.
- Sintaxe Python 3.11: **PASS** nos 11 arquivos Python do Player e entradas afetadas, usando `ast.parse(feature_version=(3,11))`; `test-results/rc2-syntax.json`. Não equivale a execução do runtime Debian.
- `bash -n bootstrap/install_player.sh`: **PASS**, sem executar o instalador. Os instaladores bootstrap e empacotado são byte a byte iguais, verificados pelo build.
- `git diff --check`: sem erros de whitespace (avisos de normalização CRLF/LF não indicam falha).
- A suíte completa anterior de rc.1 registrou 315 PASS. Esse número é histórico e não foi reaproveitado como aprovação da rc.2. Nesta retomada executaram-se regressões afetadas, incluindo autenticação, sincronização/publicação, saúde, transação e recuperação.

## Bloqueios e testes não executados

- A interrupção anterior ocorreu durante revisão automática da execução e limite de uso da sessão; não foi resultado do pytest. Nesta retomada, a execução isolada com permissão do ambiente foi aceita e os testes realmente rodaram. Nenhum controle foi contornado.
- **BLOCKED:** CLI Firefox real executada no Windows parou no pré-requisito Linux/Firefox ESR/sessão gráfica. Relatório `test-results/rc2-firefox-windows/report.json`. Não acessou o dashboard nem abriu navegador; essa execução não valida a imagem.
- **NOT TESTED nesta rc.2:** pixels/dados do dashboard no Firefox Debian, regressão sintética com Firefox/MP4 real, instalador oficial com certificado HTTPS confiável, atualização centralizada real com systemd, rollback real, interrupção de energia, estabilidade prolongada e hardware aarch64/armv7l.
- Testes de transação escrevem árvores descartáveis e simulam serviços. Assinatura OpenSSL é real, mas conta/permissões root são simuladas nos testes. Nenhum teste local equivale a instalação em Raspberry.

## Revisão do fluxo de atualização e riscos restantes

Autorização explícita de release e dispositivo, validação de compatibilidade, download autenticado sem redirecionamento e checksums foram revisados. O helper usa chave pública local protegida ou aprovação administrativa de digest, nunca chave enviada pelo servidor. Backup/journal, restauração de serviços e estado compatível e recuperação na inicialização têm cobertura sintética. ACK terminal/por TV foi corrigido conforme reprodução acima.

O cadastro atual aceita uma release por versão: os pacotes x86_64 e aarch64 têm a mesma versão lógica, portanto não podem ser cadastrados simultaneamente no mesmo banco. A compatibilidade impede autorizar pacote da arquitetura errada; não foi criada nova gestão multiarquitetura. A chave de laboratório rc.2 é diferente da rc.1 e não deve substituir confiança operacional. O bootstrap inicial depende do servidor HTTPS confiável e do SHA recebido; a assinatura local protege a manutenção após preparação administrativa.

Bloqueios de produção: executar o roteiro rc.2 no Debian, homologar instalador HTTPS e manutenção/rollback real em ambiente descartável, preparar certificados/chave operacional, validar estabilidade/hardware, aprovar migração inicial e revisão/release. Continua proibido usar a instalação legada como ambiente de teste. `postMessage` não comprova correção dos dados da aplicação e o load de iframe cross-origin não comprova renderização.

## Arquivos e artefatos

Candidata `dist/digital-signage-lab-3.3.0-rc.2-20261105.zip` e `.zip.sha256`; código completo, testes, roteiro e evidências. Pacotes por arquitetura e assinaturas em `dist/lab-artifacts-3.3.0-rc.2/` (copiados para `lab-artifacts/` no ZIP principal). Os hashes individuais e a assinatura RSA de cada pacote foram verificados com OpenSSL; os arquivos internos passaram pelo validador de catálogo/manifesto.

| Pacote | SHA-256 |
|---|---|
| digital-signage-player-3.3.0-rc.2-x86_64.zip | `2d3dbe407dccca5d4c186aab0b36e128d832c9f27aa7ddf8294748e9746542f6` |
| digital-signage-player-3.3.0-rc.2-aarch64.zip | `4465766f49853fc0a003a7f9b141e0affbd0ff7fd9fab06c7c1b2f5cb8791e0a` |

Chave pública exclusiva de laboratório: `LAB-ONLY-public.pem`, SHA-256 `93b240b4197515380c245d85e9213bc9c411c37abb19cabdce66be6ede144c29`. Chave privada efêmera removida após assinatura, não distribuída. A assinatura comprova integridade dos pacotes de laboratório, não autorização de produção. O hash do ZIP principal fica no arquivo lateral `.sha256` para evitar autorreferência.

Alterações desta retomada sobre o trabalho preservado: `app.py`, `templates/provision_code.html`, `bootstrap/install_player.sh`, `player/install_player.sh`, `player/README.md`, `scripts/build_candidate_bundle.py`, `tests/test_player_release_recovery.py`; novos `tests/test_provisioning_candidate.py`, `tests/test_candidate_transport.py` e os dois documentos rc.2. As oito alterações anteriores permanecem no conjunto entregue.

Inventário acumulado da entrega (inclui trabalho anterior preservado):

```text
 M app.py
 M bootstrap/install_player.sh
 M deploy/linux/server_ops.py
 M player/README.md
 M player/install_player.sh
 M player/local_player.py
 M player/manifest.json
 M player/player_files.json
 M player/player_local.html
 M player/player_release.py
 M player/player_updater.py
 M player/services/digital-signage-player.service
 M player/services/player.env.example
 M scripts/build_player_release.py
 M templates/gallery.html
 M templates/playlists.html
 M templates/provision_code.html
 M templates/releases.html
 M tests/test_linux_deployment.py
 M tests/test_player_release.py
 M tests/test_player_release_recovery.py
?? deploy/linux/prepare-player.sh
?? docs/HOMOLOGACAO_CANDIDATA_3.3.0.md
?? docs/HOMOLOGACAO_CANDIDATA_3.3.0_RC2.md
?? docs/RELATORIO_CONSOLIDACAO_HOMOLOGACAO.md
?? player/wait_graphical.py
?? player/web_content.py
?? scripts/build_candidate_bundle.py
?? scripts/functional_lab.py
?? scripts/homologate.py
?? scripts/run_lab.sh
?? tests/test_additive_migration.py
?? tests/test_candidate_transport.py
?? tests/test_central_releases.py
?? tests/test_functional_dashboard.py
?? tests/test_provisioning_candidate.py
?? tests/test_release_signatures.py
?? tests/test_web_content.py
?? tests/test_web_lifecycle.js
?? tests/test_web_lifecycle.py
?? tests/test_web_rollback.py
```

## Procedimento exato para 06/11/2026

Use [HOMOLOGACAO_CANDIDATA_3.3.0_RC2.md](HOMOLOGACAO_CANDIDATA_3.3.0_RC2.md): contém transferência, checksum, extração nova, servidor com banco/credenciais isolados, orientação HTTP/HTTPS, validação de provisionamento e roteiro administrativo de atualização/rollback em outra VM descartável.

Dentro da extração nova, na sessão gráfica do usuário comum da VM, o comando principal é:

```bash
python3 scripts/functional_lab.py --dashboard-url http://192.0.2.10:8000/ --duration 60 --web-timeout 30
```

Registre observação visual humana junto ao relatório. Para falhas sintéticas, rode separadamente `python3 scripts/functional_lab.py`. Não há exigência de aguardar pytest para executar nenhum desses dois comandos.
