#!/usr/bin/env bash
# Run only inside the extracted laboratory candidate. No system services touched.
set -euo pipefail
LAB_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$LAB_ROOT"
[[ "$(id -u)" != 0 ]] || { echo "Execute como arvedi, na sessão gráfica; não use sudo." >&2; exit 1; }
[[ -f candidate-source-manifest.json ]] || { echo "Extraia o pacote de laboratório em um diretório novo." >&2; exit 1; }
python3 - <<'VERIFY'
import hashlib,json,pathlib,sys
assert sys.version_info >= (3,11), 'Python 3.11 ou superior necessário'
root=pathlib.Path.cwd()
manifest=json.loads((root/'candidate-source-manifest.json').read_text())
for name, expected in manifest['files'].items():
    path=root/name
    if path.is_symlink() or not path.resolve().is_relative_to(root) or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        raise SystemExit('Integridade da candidata inválida: '+name)
print('Integridade da candidata verificada.')
VERIFY
[[ ! -L .lab-venv ]] || { echo "Ambiente virtual simbólico recusado." >&2; exit 1; }
if [[ ! -d .lab-venv ]]; then
  python3 -m venv .lab-venv || { echo "Dependência ausente: solicite python3-venv ao administrador." >&2; exit 1; }
fi
.lab-venv/bin/python -m pip install -r requirements-dev.txt
exec .lab-venv/bin/python scripts/homologate.py --functional
