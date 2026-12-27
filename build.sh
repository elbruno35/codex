#!/bin/bash
# Construit les livrables à partir des sources du dépôt :
#  - dist/codex-<version>.tgz : app Splunk (search heads, tout-en-un, Splunk Cloud) ;
#  - dist/TA-codex-<version>.tgz : collecteur (heavy forwarders, indexeurs) ;
#  - dist/codex-cli-<version>.zip : script autonome + moteur.
# Le moteur (src/codex) est l'unique source : copié en entier dans l'app et le script, et pour le TA
# seulement les modules du collecteur (instantanés, rôle, syntaxe des .conf, configuration, journaux).
set -euo pipefail
python3 -m unittest discover -s "$(dirname "$0")/tests" -q
cd "$(dirname "$0")"
VERSION=$(sed -n 's/^version = //p' splunk-app/codex/default/app.conf | head -1)
TAV=$(sed -n 's/^version = //p' splunk-ta/TA-codex/default/app.conf | head -1)
[ "$VERSION" = "$TAV" ] || { echo "versions différentes : app $VERSION, TA $TAV"; exit 1; }
rm -rf build dist && mkdir -p build dist
# App
cp -r splunk-app/codex build/codex
cp -r src/codex build/codex/bin/codex
python3 tools/genlibs.py build/codex build/codex/libraries.manifest "$VERSION"
# TA : modules du collecteur seulement
cp -r splunk-ta/TA-codex build/TA-codex
mkdir -p build/TA-codex/bin/codex
cp src/codex/snapshot.py src/codex/role.py src/codex/confsyntax.py src/codex/collector_conf.py src/codex/logs.py \
   build/TA-codex/bin/codex/
printf '"""Modules du collecteur TA-codex (copiés depuis le moteur codex)."""\n' \
   > build/TA-codex/bin/codex/__init__.py
python3 tools/genlibs.py build/TA-codex build/TA-codex/libraries.manifest "$VERSION"
find build -name __pycache__ -prune -exec rm -rf {} +
(cd build && tar --owner=0 --group=0 -czf "../dist/codex-$VERSION.tgz" codex)
(cd build && tar --owner=0 --group=0 -czf "../dist/TA-codex-$VERSION.tgz" TA-codex)
# Script autonome
mkdir -p build/codex-cli && cp -r src/codex src/codex_cli.py build/codex-cli/ && cp src/README-cli.md build/codex-cli/README.md
python3 tools/genlibs.py build/codex-cli build/codex-cli/libraries.manifest "$VERSION"
find build -name __pycache__ -prune -exec rm -rf {} +
(cd build && zip -qr "../dist/codex-cli-$VERSION.zip" codex-cli)
echo "Livrables : $(ls dist)"
echo "AppInspect : splunk-appinspect inspect dist/<paquet>.tgz --mode precert --included-tags private_app"
