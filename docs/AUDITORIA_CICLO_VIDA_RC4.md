# Auditoria do ciclo de vida — Player 3.3.0-rc.4 / servidor 2.4.0-rc.4

**PENDENTE DE HOMOLOGAÇÃO REAL. Produção não aprovada.** Trabalho local em Windows, 06/11/2026. Nenhum deploy, SSH, alteração de banco remoto, commit ou push. Produção, Raspberry, laboratório antigo e VM nova não foram acessados.

## Causas e correções

| Defeito | Causa | Correção e arquivos |
|---|---|---|
| ZIP válido com SIG errada aprovado | Cadastro verificava ZIP/catálogo, mas aceitava bytes arbitrários da assinatura; transições não revalidavam | `deploy/release_validation.py` verifica RSA SHA-256 com chave local confiável, manifesto, inventário, hashes, versão, arquitetura declarada, Python mínimo e servidor mínimo. `app.py` valida cadastro, aprovação, recomendação, autorização, provisionamento e entrega. Ausência/erro de chave ou assinatura bloqueia o fluxo. |
| Serviço inexistente confundido com falha | Interpretação de texto localizado de `is-enabled` | `SystemServices.unit_state` em `player/player_release.py` consulta manager e propriedades `LoadState`, `ActiveState`, `UnitFileState`. Só aceita ausência estruturada com manager acessível. Bus/permissão/transição/máscara inesperada bloqueiam antes de alterar arquivos. Snapshot é anterior à criação do journal. |
| Recuperação ambígua | Restauração não distinguia instalação vazia, nem verificava todos os arquivos restaurados; links podiam ser removidos depois das units | Links são desabilitados antes da restauração. Hashes, ausência de arquivos novos, permissões, proprietário/grupo e estado dos serviços são verificados. Diretórios novos só são removidos se vazios e registrados, dentro de raízes gerenciadas. Backups/journals e dados de execução são preservados. `TX_EMPTY_RECOVERED` não declara Player saudável nem libera boot sem instalação. |
| Código consumido antes da falha | Troca de token antes de conferir a release/compatibilidade; nenhum estado intermediário no painel | Validação da release/arquitetura/Python antes do consumo, transação SQLite serializa consumo. Preflight do bootstrap verifica chave, manager e sessão gráfica antes de pedir o código. Estados `code_ready`, `credential_issued`, `failed`, `installed`, `online`; recibo autenticado com enum de erros. Código consumido continua irreutilizável; administrador gera nova tentativa auditada. |
| Diagnóstico insuficiente | Mensagens genéricas e sucesso confundido com recuperação | Códigos `REL_*`, `PROV_*`, `INSTALL_*`, `SYS_*`, `GUI_UNAVAILABLE`, `PLAYER_HEALTH`, `TX_*`; mensagens sem imprimir respostas de provisionamento, códigos ou tokens. Falha de entrega do recibo exige conferência no painel; não transforma instalação bem-sucedida em falha. |

O uso de propriedades estruturadas segue a interface documentada pelo [systemd v252, systemctl show](https://raw.githubusercontent.com/systemd/systemd/v252/man/systemctl.xml). A saída real do Debian não foi simulada como evidência de aprovação: o script `scripts/lifecycle_preflight.py` registra também stdout/stderr/exit code reais de `is-enabled` para uma unit inexistente de nome aleatório, sem criar serviços.

## Fluxo administrativo e segurança

O painel permite **Rejeitar** um cadastro, bloqueando novas entregas e comandos ainda pendentes. Para assinatura errada, o administrador primeiro rejeita, envia a SIG correta no próprio painel e obtém novamente estado `draft`. A assinatura anterior é preservada em `.sig.evidence-*`; hashes da chave/ZIP/SIG entram na auditoria. Nova aprovação é obrigatória. ZIP modificado não pode ser corrigido por troca de SIG: exige nova versão. Rejeitar não retira bytes já baixados nem interrompe um deploy já em execução no dispositivo.

LAB exige `DS_ENVIRONMENT=lab`, `DS_LAB_ALLOW_HTTP=1` e endereço LAN explícito no servidor, além de `DS_ENVIRONMENT=lab` e `--lab-http` no instalador. Combinação de produção com HTTP LAB aborta. APIs, releases e requisições de alteração exigem HTTPS fora de LAB. Canal desconhecido é recusado; LAB não aprova canal de produção. Produção/stable exigem manifesto estável e versão final. A chave pública é provisionada fora de HTTP, com proteção root no Debian; o servidor recebe `DS_RELEASE_TRUST_KEY`. A assinatura passou a ser obrigatória também no bootstrap HTTPS.

Não foram removidos autenticação, CSRF, hash, validação RSA, limites de arquivo, catálogo fechado, recusa de redirects, proteção de tokens, trava de deploy ou boot gate. A exceção administrativa preexistente de autorização por digest no helper permanece; o roteiro e os pacotes desta entrega usam RSA e não criam allowlist para contornar assinatura. HTTP LAB não fornece sigilo de tráfego e só é autorizado em rede isolada.

## Problemas adicionais tratados

- Reinício systemd tinha limite de 45 s, menor que a espera gráfica de 90 s. Comandos de início/parada e verificação de saúde passam a comportar a espera, com limite de 120 s; exigem versão, Firefox e telemetria recente, não apenas processo existente.
- Ausência de sessão gráfica produz diagnóstico explícito antes do consumo do código e em `wait_graphical.py`.
- Instalador empacotado e bootstrap precisam ser idênticos; o builder recusa divergência.
- Instalação nova preserva a allowlist web explicitamente fornecida em `DS_WEB_ALLOWED_ORIGINS`; entradas que não são origens HTTP(S) são recusadas. Não altera configuração de instalação existente.
- Provisionamento rejeitado por release/compatibilidade não troca token anterior. Novo provisionamento válido cancela comandos da identidade anterior. Migração do banco é aditiva.
- Downloads são autenticados, revalidados e comparados ao hash dos bytes efetivamente entregues. Pacote truncado não chega à mutação de arquivos.

## Cadeia revisada e limites

Foram inspecionados `app.py`, bootstrap, catálogo, manifesto, motor transacional, updater, units, espera gráfica, preparação Linux, helpers do servidor, templates administrativos, builders e testes. O Player continua com imagens, MP4, iframe isolado e contingência/cache/watchdog. A distinção web carregada/exibição iniciada/renderização confirmada e o teste real de 60 s da rc.2 foram preservados. A ausência de `postMessage` não é falha comprovada. A evidência de 60,3 s informada pelo responsável vale para rc.2, não homologa automaticamente rc.4.

Snapshot/restore recusam estados de units não suportados ou transitórios; não tentam reparar um systemd indisponível. `rolled_back` verifica retorno ao estado anterior; se o estado anterior era vazio, não existe Player funcional a declarar. Recuperação com `boot_mode` não inicia o Player dentro do próprio gate. `rollback_incomplete` bloqueia sucesso e exige inspeção administrativa com evidências preservadas.

Instalação, upgrade, rollback, queda de energia, reboot e visualização real não foram executados no Debian neste ambiente. WSL não está instalado; Docker não foi encontrado. Não foi criada VM nem instalado Linux. Testes com adapters simulados não substituem systemd, permissões POSIX e Firefox reais. Dependências e login gráfico/autologin precisam ser confirmados no Debian.

## Versões e estratégia de ensaio

rc.2 e rc.3 originais não são alteradas nem republicadas. A comparação de conteúdo está em `lab-artifacts/source-comparison.json`, com hashes dos ZIPs anteriores, versões internas e diferenças por arquivo. A candidata principal é **Player 3.3.0-rc.4 / servidor 2.4.0-rc.4**. **Player 3.3.0-rc.5 é exclusivamente pacote de ensaio**, com o mesmo motor corrigido, distinguido por versão/nota. Serve para rc.4 → rc.5 → rc.4 pelo painel, com a mesma chave de laboratório. Não representa outra rodada de funcionalidades ou homologação concluída.

O caminho literal rc.2 → rc.3 → rc.2 com os ZIPs antigos permanece **NOT TESTED e não recomendado para repetir a instalação defeituosa**. A regressão de autorização que usa nomes rc.2/rc.3 cria pacotes sintéticos do código atual: não é evidência sobre os binários históricos. A migração de instalação existente requer inventário e procedimento administrativo separado; o roteiro desta entrega exige instalação limpa.

Os pacotes são construídos exclusivamente pelo catálogo, sem dados, tokens ou chaves privadas. `package-validation.json` registra RSA, hashes, estrutura e comparação com o código revisado. `candidate-source-manifest.json` inventaria o bundle do servidor/código. O hash do bundle fica no arquivo externo `.sha256`; sua assinatura é `.sig`. A chave privada de laboratório é efêmera e não é distribuída.

## Critérios para produção

Bloqueiam produção: homologação real da instalação limpa; atualização e rollback pelo painel com heartbeat/telemetria; recuperação após interrupção; reboot com sessão gráfica; observação real de imagem/MP4/web; ensaio prolongado e plataforma física quando autorizada; política de chaves/canais e TLS de produção. Não promover esta candidata por aprovação de pytest ou verificação RSA somente.

Resultados executados estão em `RELATORIO_TESTES_RC4.md`; o roteiro único e checklist em `HOMOLOGACAO_CICLO_VIDA_RC4.md`.
