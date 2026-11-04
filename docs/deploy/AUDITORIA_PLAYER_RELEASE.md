# Auditoria do mecanismo de release do Player — 2026-11-03

## 1. Diagnóstico e base

Continuação do trabalho existente, sem reiniciar a implementação. Branch:
`feat/dashboard-sap-web`. Commit-base:
`03e7cad487fada6677d7738a76be5eb89ecbb5d4`.

O diagnóstico inicial encontrou listas divergentes de arquivos, possibilidade de
omitir `stability_agent.py`, erros de aplicação de serviços sem propagação suficiente
e conclusão de update antes de comprovar o retorno saudável. Nesta continuação,
testes também demonstraram falhas de durabilidade/cópia no Windows e uma consulta
de habilitação de serviço com erro de permissão interpretada como sucesso de
rollback. A consulta agora exige o estado anterior exato.

O inventário apresentado antes de novas alterações continha seis arquivos
modificados e cinco novos (1.593 adições e 281 remoções, contando novos arquivos).
O ajuste institucional do login já pertence ao commit-base e permanece separado.
Nenhuma alteração em `app.py`, templates administrativos ou login foi feita aqui.
O stash anterior permanece preservado. Não houve commit, push, reset, restore ou clean.

## 2. Arquitetura e responsabilidades

| Arquivo | Estado | Responsabilidade |
|---|---|---|
| `player/player_files.json` | Novo | Catálogo de arquivos, destinos, unidades e dados preservados |
| `player/player_release.py` | Novo | Validação, instalação, backup, journal, recuperação e rollback |
| `scripts/build_player_release.py` | Novo | Entrada oficial de build e compatibilidade do alvo |
| `tests/test_player_release.py` | Novo | Pacotes, instalação, serviços e rollback sintéticos |
| `tests/test_player_release_recovery.py` | Novo | Interrupções, concorrência, legado, permissões e supervisão |
| `docs/deploy/PLAYER_RELEASES.md` | Novo | Contrato e operação administrativa |
| `docs/deploy/AUDITORIA_PLAYER_RELEASE.md` | Novo | Evidências, limites e parecer desta auditoria |
| `bootstrap/install_player.sh` | Alterado | Bootstrap com usuário explícito e helper central |
| `player/install_player.sh` | Alterado | Mesmo bootstrap dentro do pacote |
| `player/player_updater.py` | Alterado | Download validado e chamada do helper privilegiado |
| `player/local_player.py` | Alterado | Versão candidata e supervisor independente do serviço reiniciado |
| `player/manifest.json` | Alterado | Contrato de versão, canal, status e plataforma |
| `player/scripts/apply_services.sh` | Alterado | Recusa do fluxo antigo de serviços isolados |
| `player/README.md` | Alterado | Referência ao novo fluxo e suas limitações |

São 14 arquivos: sete novos e sete modificados. Os novos arquivos aparecem em
`git status` como untracked; não estão no `git diff --stat` convencional.
Não há alterações não relacionadas misturadas no diff desta tarefa.

## 3. Catálogo definitivo

O catálogo central é consumido pelo build, validação, instalação inicial, update,
backup, aplicação, rollback e verificação posterior. A tabela completa de cada
entrada e classificação está em [PLAYER_RELEASES.md](PLAYER_RELEASES.md).

São 13 arquivos obrigatórios e dois opcionais. Inclui controlador, HTML local,
updater, stability agent, watchdog, helper, catálogo, manifesto, dois scripts,
dois serviços e um timer. README e exemplo de configuração são opcionais.
O stability agent é módulo importado; não existe unidade ou timer próprio.
`player.env` é configuração preservada do dispositivo e nunca membro do ZIP.
Identidade, token, URL, cache e estado operacional não são substituídos pelo update.

## 4. Build e compatibilidade

O builder verifica igualdade dos instaladores, manifesto, versão declarada no
código, canal, status, versão mínima do servidor, política de restart e plataforma.
Seleciona arquivos pelo catálogo e calcula hashes de membros e SHA-256 externo.
O ZIP não pode conter caminhos inseguros, links, duplicatas ou arquivos estranhos;
arquivos executáveis/configuração não catalogados na fonte bloqueiam o build.
O hash externo cobre o manifesto; o manifesto não contém um hash circular de si.
Windows é suportado somente para build e testes puros, nunca para deploy real.

## 5. Instalação

Ambos os scripts usam o mesmo helper e são idênticos. O usuário é resolvido pelo
cadastro de contas, sem confiar em HOME fornecido no ambiente. Usuário ausente,
home inválido, pacote incompleto, espaço/permissões insuficientes e serviços com
falha impedem conclusão. Instalação existente não é reprovisionada pelo bootstrap.
Instalação limpa provisiona antes da transação local; rollback local não desfaz
esse efeito remoto. Nenhum provisionamento remoto foi executado nesta auditoria.

## 6. Update e restart

Validação precede mutações; lock impede concorrência; backup identificável contém
journal durável, arquivos, hashes, metadados e estado dos serviços. Staging é
revalidado. A transação aplica arquivos e unidades, executa daemon-reload e persiste
`awaiting_restart` antes da aplicação dos serviços. Depois registra `verifying`.
O updater roda em unidade transitória independente do serviço do Player.
Somente três observações consecutivas de saúde e versão esperada permitem
`committed` e ACK `done`. Agendar o supervisor não significa sucesso do update.

O helper root não é o script editável pelo usuário no home. Deploy sem senha exige
aprovação administrativa de versão/hash em allowlist root; configuração e adoção
legada não são permitidas por esse caminho. SHA-256 depende de hash confiável e
não equivale a assinatura de release.

## 7. Rollback

Restaura arquivos substituídos/removidos, remove arquivos exclusivos da versão
nova, restaura configuração preservada, unidades, habilitação, atividade e linger.
Verifica checksums do backup e do conjunto restaurado. Serviços não são iniciados
deliberadamente depois de falha de restauração de arquivos. Quando aplicável,
verifica saúde/versão anterior. Erros deixam `rollback_incomplete`, backup e
diagnóstico intactos; nunca são convertidos em sucesso.

## 8. Interrupções e recuperação

Testes injetam interrupção antes/durante/depois de backup, durante staging,
antes/depois de substituições, aplicação de unidades, antes/depois de reload,
antes/depois de restart, verificação e rollback. Uma nova instância consulta o
journal; não pressupõe sobrevivência da memória do processo anterior. Há também
teste com subprocesso terminado e lock real do host.

Na próxima invocação, fases sem mutações são abortadas; fases aplicadas são
revertidas. Uma recuperação automática no máximo; recuperação interrompida ou
incompleta exige intervenção explícita. A nova atualização não começa na mesma
invocação que encontrou uma transação pendente.

**Limite pendente:** não há serviço novo de recuperação automática no boot. Os
testes não demonstram que um reboot real impedirá todo início do serviço antes
de `resume`. Essa garantia de boot, especialmente na primeira migração, permanece
pendente de revisão e ensaio em VM Linux; não deve ser tratada como concluída.

## 9. Instalações legadas

Sem catálogo, não há fallback silencioso para updater antigo. A adoção exige
comando administrativo específico `deploy --adopt-legacy`. O inventário registra
arquivos presentes, hashes e obrigatórios novos ausentes; valida Python/imports
críticos. Ausência de import legado obrigatório bloqueia a migração.
O backup inclui arquivos de código legados desconhecidos, que também permanecem
intactos no dispositivo. Dados operacionais preservados não são copiados como
conteúdo substituível. Isso não constitui uma imagem integral do sistema ou do
microSD. `recover --backup ... --user ...` restaura a situação anterior registrada;
backup/journal devem permanecer disponíveis, inclusive se o helper for removido.
Os comandos e pré-requisitos estão na documentação operacional.

## 10. Evidências e limitações de testes

Todos os dados de testes são temporários/sintéticos; serviços são simulados.
Não foram acessados Raspberry, servidor Linux, banco operacional nem endpoints
internos. Nenhum update remoto ou pacote de produção foi emitido. O smoke de
build CLI criou ZIP temporário e verificou extração, SHA-256 e modos dos membros.

Validações estáticas: AST de oito arquivos Python; LF nos 20 arquivos fonte e
documentação inspecionados; `bash -n` nos três scripts; `git diff --check`;
busca por inventários duplicados e omissões silenciosas; busca de IPs internos
sem ocorrências. Referências a credenciais encontradas são variáveis de shell
ou dados sintéticos de testes. O teste JavaScript de versão do Player passou.

Bits executáveis do pacote vêm do catálogo e foram conferidos no ZIP. No índice
Git, os scripts do Player já são 100755; bootstrap permanece 100644 e é invocado
via bash. Não foi alterado o índice apenas para ajustar modos no Windows.

ShellCheck não está instalado. Não há Linux temporário/WSL instalado nem Docker
disponível para ensaiar systemd/sudo/linger. Não foram testados serviço real
ausente, boot real, falha física de armazenamento ou migração em dispositivo.
Testes de `--player-user`/HOME usam conta simulada e bootstrap com getent fake;
não são instalação ponta a ponta em Linux.

Falha preexistente comprovada em arquivo exportado do commit-base com `git archive`:

```text
tests/test_linux_deployment.py::test_generated_credentials_exclusive
RuntimeError: Banco existente sem usuários: recuperação administrativa explícita necessária.
```

O teste chama `ensure_initial_admin` com conexão vazia depois de inicializar a
aplicação. A hipótese é inconsistência do cenário de banco novo no teste, mas não
foi alterado teste nem aplicação para ocultar o problema. A reprodução na base
terminou com um teste reprovado e duas advertências. Por envolver banco novo e
credenciais, bloqueia o parecer de release conforme o critério solicitado.

Uma rodada intermediária também apresentou `PermissionError: [WinError 5] Acesso
negado` em `tests/test_recovery_operations.py::test_health_proxy_uses_loopback_and_host_header`,
na operação `stage.rename(final)` de `deploy/linux/server_ops.py:201`. Não foi
demonstrada reprodução dessa falha no commit-base; não é classificada como
preexistente comprovada. Não se alterou código do servidor para contorná-la.

## 11. Resultado final, Git e plano de commits (não executado)

Regressão completa final: **214 aprovados, um reprovado, zero erros de setup e
zero skipped**, em 499,41 segundos (124 advertências). São 215 casos coletados.
A única reprovação foi `test_generated_credentials_exclusive`, descrita acima.
O erro de rename do Windows não se repetiu nessa execução; isso não demonstra
que sua causa tenha sido eliminada. Evidência local em
`test-results/player-release-audit.xml` (ignorado pelo Git, não sugerido para commit).

Não executadas: duas categorias de validação externa — ShellCheck e integração
real Linux/systemd, incluindo instalação, restart, migração e boot. Não existe
contagem de casos Linux aprovados: os casos correspondentes foram simulados,
não executados em Linux. Raspberry real permanece fora do escopo por restrição.

Resultado das suítes novas após a última correção: **92 aprovados, zero reprovados**
em 277,81 segundos. Os testes existentes não foram modificados.

`git diff --stat` (somente arquivos já rastreados):

```text
 bootstrap/install_player.sh      | 102 +++++++++++------------
 player/README.md                 |   7 +-
 player/install_player.sh         | 133 +++++++++++++++++-------------
 player/local_player.py           |  14 +++-
 player/manifest.json             |  19 ++++-
 player/player_updater.py         | 171 ++++++++++-----------------------------
 player/scripts/apply_services.sh |  38 +--------
 7 files changed, 200 insertions(+), 284 deletions(-)
```

`git status --short`:

```text
 M bootstrap/install_player.sh
 M player/README.md
 M player/install_player.sh
 M player/local_player.py
 M player/manifest.json
 M player/player_updater.py
 M player/scripts/apply_services.sh
?? docs/deploy/AUDITORIA_PLAYER_RELEASE.md
?? docs/deploy/PLAYER_RELEASES.md
?? player/player_files.json
?? player/player_release.py
?? scripts/
?? tests/test_player_release.py
?? tests/test_player_release_recovery.py
```

`scripts/` contém somente o novo `build_player_release.py`. Todos os 14 arquivos
da tabela são sugeridos para revisão e eventual commit, após resolver os bloqueios.

1. Catálogo, helper, builder, ambos os instaladores, manifest, updater,
   local_player e bloqueio do apply_services antigo como mudança coerente.
2. Duas suítes novas de testes sintéticos e recuperação.
3. README e dois documentos de operação/auditoria.

Não incluir resultados XML, ZIPs temporários, credenciais, arquivos operacionais
ou artefatos de visualização. O ajuste institucional do login permanece em seu
commit anterior.

## 12. Parecer

**Pronto para revisão, mas não para release.** O mecanismo possui contrato único,
validação estrita e transação testável. Permanecem a falha de credenciais/banco
novo, a comprovação em VM Linux e a garantia de recuperação antes de retomar
serviços após boot. Suporte futuro a conteúdo web deve ser outra tarefa depois
desses critérios; nada de iframe ou tipo web foi implementado aqui.
