# Assinatura do pacote do Player A/B

Procedimento para a TI assinar o pacote do Player gerado pelo kit
(`scripts/build_ab_kit.py`). A assinatura é feita **pela pessoa responsável
pela chave privada, na máquina onde a chave está protegida**. O repositório, o
gerador do kit, o servidor e o Player nunca recebem a chave privada.

Assinatura do Player **não é** o certificado HTTPS do servidor: ela prova que o
pacote foi produzido por quem tem a chave privada e não foi alterado. Ela não
cifra o tráfego; no transporte HTTP interno, senhas, cookies e tokens
continuam trafegando sem TLS.

## 1. O mecanismo implementado

| Etapa | Onde | O que acontece |
|---|---|---|
| Geração | `scripts/build_ab_kit.py` | Monta `pacotes/digital-signage-player-<versão>.zip` (formato `ab-1`) a partir do commit; o ZIP é determinístico (mesmo commit → mesmos bytes) e seu SHA-256 vai para `KIT.json` e `.zip.sha256`. O gerador **nunca assina**. |
| Assinatura | máquina da chave privada | `openssl dgst -sha256 -sign` gera uma assinatura RSA (PKCS#1 v1.5) com SHA-256 sobre **os bytes exatos do ZIP**, num arquivo separado `.zip.sig` (máx. 16 KiB). |
| Kit final | `build_ab_kit.py --signature --public-key` | Recompila o ZIP do mesmo commit, confere com `openssl dgst -sha256 -verify` que a assinatura vale para ele e só então inclui `.sig` e a chave pública. Recusa arquivos que pareçam chave privada. |
| Servidor | upload em **Versões do Player** | Confere o par ZIP/SIG com a chave pública local `DS_RELEASE_TRUST_KEY` no upload e na aprovação; recusa `REL_TRUST` (sem chave), `REL_SIGNATURE` (par inválido) e `REL_CHANNEL` (canal incompatível com `DS_ENVIRONMENT`: `lab` só aceita o canal `lab`). Na entrega aos Players, só serve ZIP e SIG cujos SHA-256 são os registrados no upload. |
| Instalação do Player | `bootstrap/install_player.sh` | Antes de gravar qualquer coisa: copia pacote, assinatura, chave pública e fontes do updater/units para um diretório privado (root 0700) e, sobre essas cópias, confere o fingerprint SHA-256 (DER) da chave pública com o valor digitado pelo administrador e verifica a assinatura do pacote inicial. Extrai o pacote verificado e instala em `/etc/ds-player/trust/release-public.pem` (root:root 0644) a mesma cópia da chave cujo fingerprint foi conferido; os arquivos de origem não são relidos. |
| Atualização | `ds_updater.py` (root) | Recusa tudo sem chave provisionada (`KEY_NOT_PROVISIONED`) ou sem assinatura (`SIG_MISSING`); baixa ZIP e SIG num diretório root 0700; confere o SHA-256 com o registro do servidor (`PKG_SHA256`), depois a RSA com a chave local (`PKG_SIGNATURE`), depois extrai com `safe_extract` (versão do manifesto igual à pedida). Só então o motor A/B sela e ativa; downgrade e versões rejeitadas são recusados; falha de saúde volta à release anterior. |

A chave pública do Player é **local e administrativa**: nunca é baixada do
servidor nem lida do pacote. O updater recusa chave que seja symlink, que não
pertença a root ou que seja gravável por grupo/outros.

O que a assinatura protege: um servidor comprometido, um espelho ou alguém na
rede **não consegue** fazer um Player instalar código que não foi assinado
pela chave privada do ambiente — mesmo que o servidor registre o SHA-256 do
pacote alterado (coberto por `tests/test_ab_signature_audit.py`).

O que ela **não** protege: o código do servidor, do instalador e do updater
(bundle e `.tar.gz` do kit) não é assinado; sua integridade depende do
`SHA256SUMS` cujo hash é conferido por outro canal (seção 4).

## 2. Chaves por ambiente

| Chave | Uso | Onde fica |
|---|---|---|
| Privada de **homologação** | assina pacotes do LAB (canal `lab`) | somente com o responsável pela homologação, fora do repositório |
| Privada de **produção** | assina pacotes `pilot`/`production` | cofre corporativo; acesso restrito e registrado |
| Pública de cada ambiente | servidor (`/etc/digital-signage-trust/player-release-public.pem`) e Players (`/etc/ds-player/trust/release-public.pem`) do mesmo ambiente | pode ser distribuída |

- Nunca use a mesma chave privada nos dois ambientes; nunca instale a chave
  pública de homologação num servidor ou Player de produção.
- Um Player só aceita pacotes da chave com que foi instalado. Levar um Player
  da homologação para a produção exige reinstalação administrativa com a chave
  de produção.
- Trocar uma chave exige assinar de novo as releases e reinstalar a chave
  pública no servidor e em todos os Players do ambiente.
- Este procedimento **não cria chaves**. Use a chave RSA já existente e
  aprovada para o ambiente.

Fingerprint: o instalador do Player usa o **SHA-256 da chave pública em DER**:

```bash
openssl pkey -pubin -in release-public.pem -outform DER | sha256sum
```

(O painel registra também `key_sha256`, que é o hash do **arquivo PEM**; são
valores diferentes. Para o instalador, use sempre o fingerprint DER acima.)

## 3. Antes de assinar

Trabalhe numa cópia do kit preliminar, na máquina da chave privada.

1. O kit é o **preliminar do commit final** (`"signed": false`, `"dirty": false`
   no `KIT.json`) e o commit é o aprovado para homologação.
2. Integridade do kit:

   ```bash
   sha256sum -c SHA256SUMS
   ```

3. O pacote a assinar é o do `KIT.json`:

   ```bash
   sha256sum pacotes/digital-signage-player-<VERSAO>.zip && cat pacotes/digital-signage-player-<VERSAO>.zip.sha256
   ```

   O valor deve ser igual a `package.sha256` do `KIT.json`.
4. A chave privada é a do ambiente certo: o fingerprint da pública derivada
   dela deve ser o fingerprint oficial do ambiente:

   ```bash
   openssl pkey -in <CHAVE_PRIVADA.pem> -pubout | openssl pkey -pubin -outform DER | sha256sum
   ```

5. A chave privada fica num diretório que só você lê (`chmod 0600` no arquivo,
   `0700` no diretório), de preferência protegida por senha; não a copie para
   a pasta do kit.

## 4. Assinar

Na pasta `pacotes/` do kit preliminar:

```bash
openssl dgst -sha256 -sign <CHAVE_PRIVADA.pem> -out digital-signage-player-<VERSAO>.zip.sig digital-signage-player-<VERSAO>.zip
```

- Lê o ZIP, calcula SHA-256 e assina o resumo com a chave privada RSA.
- Cria **somente** `digital-signage-player-<VERSAO>.zip.sig` (binário, ~256 a
  512 bytes conforme o tamanho da chave). O ZIP não é alterado.
- Se a chave tiver senha, o OpenSSL a pede no terminal.

Verifique com a chave **pública** oficial:

```bash
openssl dgst -sha256 -verify <release-public.pem> -signature digital-signage-player-<VERSAO>.zip.sig digital-signage-player-<VERSAO>.zip
```

Esperado: `Verified OK`. Confira que o ZIP não mudou: o `sha256sum` do passo 3
deve continuar igual ao `KIT.json`.

## 5. Kit final

Entregue ao responsável pelo kit **somente**:

- `digital-signage-player-<VERSAO>.zip.sig`;
- `release-public.pem` (chave pública) — ou indique que é a mesma já entregue;
- por outro canal: o fingerprint DER da chave pública.

O kit final é gerado do **mesmo commit**, num diretório novo:

```bash
python scripts/build_ab_kit.py --output <DIRETORIO_NOVO> --candidate --public-key <release-public.pem> --signature <digital-signage-player-VERSAO.zip.sig>
```

O gerador recompila o ZIP (mesmos bytes) e recusa o kit se a assinatura não
conferir. Depois, envie por outro canal o SHA-256 do `SHA256SUMS` do kit final
(`sha256sum SHA256SUMS`) junto com o fingerprint.

## 6. O que guardar, distribuir e nunca distribuir

| Guardar em local seguro | Pode ser distribuído | Nunca entra no kit |
|---|---|---|
| chave privada e sua senha; registro de quem assinou, quando, qual commit e qual SHA-256 | ZIP, `.zip.sha256`, `.zip.sig`, chave pública, `KIT.json`, `SHA256SUMS`, bundle, `.tar.gz`, `LEIA-ME.md` | chave privada ou senha; `server.env`; `player.env`; tokens de dispositivo; banco SQLite; backups; documentos internos de projeto |

## 7. Riscos conhecidos e mitigação

| Risco | Situação | Mitigação |
|---|---|---|
| Até `da362e6`, o instalador conferia assinatura e fingerprint sobre os arquivos de origem e depois os relia (extração do pacote, cópia da chave para `/etc/ds-player/trust`, cópia do updater e das units): uma troca entre a conferência e o uso instalaria pacote, chave ou código root não verificados | corrigido no instalador (cópia protegida 0700 antes de qualquer conferência; uso exclusivo das cópias; fontes alteráveis por outro usuário recusadas); testes de comportamento em `tests/test_ab_install.py` **pendentes de execução em Linux** | até a validação em Linux, executar somente a partir de `/root/ds-kit` e `/root/ds-src` (root 0700), como em `INSTALACAO_DO_ZERO.md` |
| Instalação interrompida depois da criação de diretórios (passos 3 a 5) deixa a instalação parcial | por desenho; o diretório protegido é removido | corrigir a causa e executar o instalador de novo, ou remover a instalação parcial manualmente |
| Bundle e `.tar.gz` sem assinatura própria | por desenho | conferir o hash do `SHA256SUMS` por outro canal |
| Verificação depende do código de saída do `openssl dgst -verify` | correto no OpenSSL 3 (Debian 12, Raspberry Pi OS Bookworm) | manter o OpenSSL do sistema; não substituir por binário de terceiros |
| pip sem hash no servidor | dependência do PyPI na instalação | espelho/proxy corporativo confiável; versões fixadas em `requirements*.txt` |
