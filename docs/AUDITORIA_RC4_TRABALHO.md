# Auditoria em andamento — 06/11/2026

Solicitação: anexo 61a2d6fc-ca9e-4334-b50e-94e36e056f8b. Não acessar produção, Raspberry, DigitalSignage-LAB ou DigitalSignage-TESTE. Somente código, testes e artefatos locais. rc.2/rc.3 imutáveis.

Constatações iniciais: upload aceita bytes SIG sem RSA; approve/promote/download não revalidam; snapshot/restore systemd interpretam stderr localizado; recuperação inicial exige instalação prévia em boot_recover; rollback inicial remove sudoers/helper antes de terminar restauração; código é consumido antes de validar a release selecionada e não há estado de instalação no painel. Saúde espera 45 s enquanto inicialização gráfica pode esperar 90 s. Bootstrap precisa diferenciar preflight e falhas após consumo.

Ambiente: Windows; `wsl --list --quiet` informa WSL não instalado; Docker não encontrado. Nenhum acesso remoto autorizado. Systemd real, reboot, Firefox Debian e manutenção real devem permanecer PENDENTES. Referência primária consultada: https://raw.githubusercontent.com/systemd/systemd/v252/man/systemctl.xml (show para propriedades estruturadas).

Direção de correção: validação RSA obrigatória com chave local confiável no servidor e revalidação em cada transição/download; rejeição administrativa preservando arquivos e trilha, substituição de par só por upload validado e nova aprovação; consulta estruturada LoadState/ActiveState/UnitFileState com verificação de manager; journals e recuperação inicial distinguindo estado vazio; status de instalação/token emitido/falha/online e nova tentativa administrativa auditada sem reutilizar código; preflight antes de consumir código. Novas versões pretendidas 3.3.0-rc.4 / servidor 2.4.0-rc.4; segundo pacote de ensaio inequívoco rc.5 para exercitar atualização/rollback com motor corrigido. rc.2 → rc.3 antigas não serão declaradas homologadas nem consertadas retroativamente.

Este arquivo é registro de progresso, não relatório de aprovação.
