# Candidata rc.3 — HTTP explícito em laboratório

Data: 06/11/2026. Servidor 2.4.0-rc.3 / Player 3.3.0-rc.3. Branch `feat/dashboard-sap-web`, sem commit, push, deploy ou acesso remoto. A implementação acumulada e os pacotes rc.1/rc.2 foram preservados.

## Evidência anterior preservada

O responsável confirmou no Debian a exibição do dashboard real por **60,3 segundos**, inicialização do servidor rc.2 e bloqueio correto do instalador HTTP. A mudança desta rodada decorre da decisão explícita de homologar instalação/manutenção em HTTP isolado; não invalida essa evidência nem altera o ciclo web já homologado.

ZIP rc.2 preservado: SHA-256 `1d0aafa3a4b543ee48130bcfc21412cbdd3e1699d6c280c30ef663822fcfb490`. O pacote Player rc.2 x86_64 de referência tem SHA-256 `2d3dbe407dccca5d4c186aab0b36e128d832c9f27aa7ddf8294748e9746542f6`; a cópia entregue para rollback mantém exatamente esse conteúdo.

## Implementação

- Servidor: `DS_ENVIRONMENT=lab` + `DS_LAB_ALLOW_HTTP=1` + `DS_PLAYER_SERVER_BASE` explícito. Default é produção/HTTP desabilitado. Configuração conflitante ou inválida aborta antes de abrir banco. O provisionamento HTTP também exige `lab_http: true` do instalador; recusas não consomem código nem alteram token.
- Instalador: exige `--lab-http` e `DS_ENVIRONMENT=lab`; consulta a habilitação do servidor antes de solicitar/enviar código. Sem ambas as autorizações o HTTP é recusado. HTTPS continua com verificação normal de certificado.
- Painel: faixa de laboratório em todas as páginas administrativas; endereço de dispositivo independente do túnel SSH. Loopback/wildcard não é aceito como endereço anunciado. Não oferece `127.0.0.1:28082` ao Raspberry. Em HTTP sem Clipboard API, o botão seleciona o comando e orienta copiar com Ctrl+C.
- Bootstrap HTTP usa script local transferido, chave pública local protegida por root, SHA e assinatura RSA **antes de executar código da release**. Nenhum instalador/chave é obtido automaticamente por HTTP. Autenticação de downloads, segredo no prompt oculto, arquivos privados, validação de catálogo/compatibilidade e aplicação transacional permanecem ativos.
- Provisionamento expõe a referência da assinatura da release e não seleciona uma release recomendada que ainda esteja em draft. A decisão de aprovar/selecionar dispositivos continua administrativa.
- Para testar exclusivamente pelo painel, esta entrega inclui a rc.2 x86_64 original com **nova assinatura de laboratório**, emitida pela mesma chave dos pacotes rc.3. Isso permite instalar rc.2, atualizar rc.3 e voltar rc.2 sem trocar chaves, desabilitar assinatura ou copiar arquivos manualmente. Pacotes/assinaturas originais em `dist/lab-artifacts-3.3.0-rc.2` não foram alterados.
- Não houve mudança de reprodução, timeout, postMessage, cache ou watchdog; somente versão do Player, bootstrap e política de provisionamento/painel.

HTTP não oferece confidencialidade do transporte. Proteção de tokens nesta implementação significa autenticação, ausência em argv/logs e arquivos privados; não é criptografia do tráfego. Uso restrito à rede isolada expressamente escolhida pelo responsável. Assinatura protege o pacote e não cifra códigos/tokens.

## Testes e limites da evidência

**305 PASS, 0 FAIL, 0 SKIP** na regressão final, em 653.714 segundos. Evidência: `test-results/rc3-regression.xml`, também incluída em `lab-artifacts/`. Cobertura: HTTP explícito/recusas e startup em produção; endereço anunciado/painel; Bash com rede/contas/serviços simulados; RSA real e tampering; provisionamento, autenticação entre TVs e comandos cancelados; fluxo do painel rc.2 → rc.3 → rc.2; catálogo, compatibilidade, saúde, transações, rollback e boot recovery; regressões web, mídia, permissões e migração aditiva. Avisos FastAPI de depreciação não são falhas.

Verificações adicionais: sintaxe Python 3.11; Bash `-n`; JavaScript `node --check`; instaladores idênticos com LF; comparação dos componentes de reprodução/manutenção com a rc.2 sem alterações (processo principal: apenas versão); `git diff --check`. A sintaxe Python foi verificada no Windows, não em runtime Debian.

Após ajustar o fallback de cópia em HTTP, os dois testes de renderização do comando HTTP/HTTPS foram reexecutados: **2 PASS**, sem somá-los novamente ao total de 305 testes distintos; `lab-artifacts/rc3-panel-final.xml`.

A primeira rodada de política/painel teve **34 PASS**. O teste do Bash inicialmente expôs duas diferenças da simulação Windows: resolução de executável e saída CRLF do Python. A fixture foi corrigida para interceptar explicitamente rede/serviços e produzir saída Linux; as tentativas anteriores não foram contadas como aprovação. Depois, **10 PASS** no bootstrap, incluindo verificação RSA real, falta de autorização nos dois lados, hash inválido, assinatura inválida/ausente e proteção da chave. Bancos, pacotes, contas, rede e systemd são fixtures descartáveis; nenhum serviço foi instalado pelo teste.

O ciclo de rotas do painel exercita upload, aprovação/recomendação, provisionamento HTTP autenticado, download de ZIP/assinatura, autorização da atualização rc.3 e do rollback rc.2 e ACKs. Isso **não comprova aplicação real pelo systemd**, nem reprodução visual da rc.3. Os testes de transação/rollback utilizam serviços simulados.

**NOT TESTED nesta entrega:** instalação HTTP numa VM Debian real, atualização/rollback reais pelo painel com systemd, visual rc.3, interrupção de energia, estabilidade prolongada e Raspberry físico. Nenhum acesso remoto foi realizado. A homologação rc.2 no Debian foi informada pelo responsável, não executada novamente pelo agente.

## Artefatos

`dist/digital-signage-lab-3.3.0-rc.3-20261106.zip` e seu `.zip.sha256`; pacotes em `dist/lab-artifacts-3.3.0-rc.3/`.

| Pacote | SHA-256 |
|---|---|
| digital-signage-player-3.3.0-rc.3-x86_64.zip | `3cef1f49022d2f1e04b72a709edd23c0ddff81c15678fe65dc5ab2a3dc1f152e` |
| digital-signage-player-3.3.0-rc.3-aarch64.zip | `ec9e370b80765b9c4cb6e59cd34cdaf0755c167d5e43167fa60552cd85cee294` |
| digital-signage-player-3.3.0-rc.2-x86_64.zip | `2d3dbe407dccca5d4c186aab0b36e128d832c9f27aa7ddf8294748e9746542f6` |

SHA-256 da chave pública exclusiva desta rodada: `ad581bd395251d930e58adfc6310d519a7eef79717209905a42be5e7b9a77473`. Catálogos, hashes internos e assinaturas de todos os pacotes foram verificados. Chave privada efêmera removida após assinatura; não distribuída. Hash do ZIP principal no arquivo lateral, evitando autorreferência.

O ZIP principal inclui código de servidor/Player, catálogo, manifestos, pacotes, checksums, assinaturas, chave pública de laboratório, evidência XML/JSON e roteiro. A chave privada efêmera não é distribuída. A rc.3 exige preparação administrativa de confiança somente na VM limpa; não deve substituir chaves existentes.

## Arquivos desta rodada

`app.py`, `deploy/lab_transport.py`, `templates/base_admin.html`, `templates/provision_code.html`, `bootstrap/install_player.sh`, `player/install_player.sh`, `player/local_player.py` (versão), `player/manifest.json`, `player/README.md`; `tests/test_provisioning_candidate.py` (reprovisionamento seguro passa a usar HTTPS), novos `tests/test_http_lab.py`, `tests/test_http_lab_installer.py`; este relatório e `docs/HOMOLOGACAO_RC3_HTTP_LAB.md`. Todo o restante do trabalho anterior foi mantido.

## Próxima execução

Siga [HOMOLOGACAO_RC3_HTTP_LAB.md](HOMOLOGACAO_RC3_HTTP_LAB.md) em VM limpa: preparar dependências/chave, iniciar servidor isolado com as três configurações, instalar rc.2 pelo código/comando do painel, autorizar rc.3 e depois rc.2 pelo painel. Registre as duas transações e a observação visual. A candidata não está aprovada para produção; homologação real de manutenção e estabilidade ainda é necessária.
