# Relatório de testes — rc.4

Data da execução local: 09/11/2026. Nenhuma VM, servidor remoto, Raspberry ou produção foi acessado.

## Execuções

| Execução | Resultado |
|---|---|
| Suíte anterior após as primeiras correções (`test-results/rc4-regression.xml`) | 389 PASS, 4 FAIL, 0 ERROR, 0 SKIP. As quatro falhas foram corrigidas e cobertas pelos cinco testes direcionados. |
| Testes direcionados após correções (`test-results/rc4-targeted3.xml`) | 5 PASS, 0 FAIL, 4 warnings. |
| Ciclo de vida inicial (`test-results/rc4-lifecycle-first.xml`) | 165 PASS, 2 FAIL; falhas correspondentes à restauração de customização/boot adapter foram corrigidas. |
| Suíte final (`test-results/rc4-final.xml`) | **394 PASS, 0 FAIL, 0 ERROR, 0 SKIP**, 184 warnings, 911,724 s. |

Os testes cobrem RSA real com OpenSSL, par ZIP/SIG incompatível, ZIP truncado, hash, canal, release alterada após cadastro, aprovação/recomendação/entrega, compatibilidade de arquitetura/Python, código expirado/consumido, estados do painel, falha e recuperação transacional, instalação inicial vazia, consulta estruturada do systemd, HTTP LAB e recusa de produção, atualização/rollback de comandos, tokens e ausência de segredo em argumentos/logs.

## Classificação real

PASS local: validação criptográfica do servidor e do bootstrap; integridade de catálogo/hash; rejeição de releases inválidas; gates de HTTPS/HTTP LAB; prompt oculto; proteção de tokens; provisionamento transacional; diagnósticos; rollback simulado preservando arquivos e permissões; recuperação vazia `TX_EMPTY_RECOVERED`; testes sintéticos de imagem/MP4/web, contingência/cache/watchdog e teste direto sem pytest. A suíte final completa fechou em 394 PASS.

NOT TESTED: instalação real em Debian 12; `systemctl --user` real com unit ausente; permissões root/UID/GID reais; sessão gráfica/Firefox instalado; reprodução visual real da playlist; update e rollback executados pelo painel em VM; reboot; queda de energia; rede isolada; Raspberry/aarch64 físico; estabilidade prolongada. WSL e Docker não estão disponíveis no host Windows.

Não há aprovação de produção. Mocks e adapters confirmam invariantes de transação, mas não substituem os testes reais listados como NOT TESTED.

## Artefatos

Bundle: `dist/digital-signage-lab-3.3.0-rc.4-20261109-final.zip` — SHA-256 `328a6dd0f394e3ea48f4b1b83dd6ddfedd8b88e98091e480bd9cf95d5b6ed9d0` (a assinatura `.sig` foi verificada pela chave pública LAB).

Chave pública LAB: `dist/lab-artifacts-3.3.0-rc.4/LAB-ONLY-public.pem` — SHA-256 `1db190ced9c463db0a1df13664649dd26e0637a91e149ccac00134e1de3a3f97`.

Pacotes e SHA-256 estão em `dist/lab-artifacts-3.3.0-rc.4/package-validation.json`: rc.4 x86_64 `d0a571c669b9add023dab1ec66da87c7a43838d3d48c138911725234cfcdd257`, rc.4 aarch64 `71ec119d2d2d74200d7e5143392c1c35dc0db13f108286fc7d4275ee1c293c42`, rc.5 x86_64 de ensaio `c69486c3f30d338f05cd9e781baf0a6497795908d13fa08d9dc20a2e5e3fa73f`.
