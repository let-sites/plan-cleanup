#!/bin/bash
# Builds the Windows download (PlanCleanup-Windows.zip) on any Linux or Mac: no Windows machine and no GitHub
# build minutes needed. Python comes from python-build-standalone; the libraries are the Windows wheels from PyPI.
# Usage: tools/windows/build_windows.sh OUTDIR
set -e
OUT=${1:?output folder}; REPO=$(cd "$(dirname "$0")/../.." && pwd); PY=3.12.8; TAG=20241206
mkdir -p "$OUT/PlanCleanup/app" "$OUT/wheels"; cd "$OUT"
curl -sSL -o py.tgz "https://github.com/astral-sh/python-build-standalone/releases/download/$TAG/cpython-$PY+$TAG-x86_64-pc-windows-msvc-install_only.tar.gz"
tar xzf py.tgz -C PlanCleanup
(cd PlanCleanup/python && find . -name '*.pdb' -delete && rm -rf include libs Scripts Lib/test Lib/idlelib Lib/tkinter Lib/turtledemo tcl)
W="--platform win_amd64 --python-version 3.12 --implementation cp --only-binary=:all:"
pip download -q -d wheels --no-deps $W -r "$REPO/tools/windows/wheels.txt"
pip install -q --no-index --no-deps --target PlanCleanup/python/Lib/site-packages $W wheels/*.whl
python3 "$REPO/tools/windows/trim_pyside.py" PlanCleanup/python/Lib/site-packages/PySide6
cd "$REPO"
cp run_plancleanup.py pc_update.py requirements.txt "$OUT/PlanCleanup/app/"
git ls-files planclean assets | while read f; do mkdir -p "$OUT/PlanCleanup/app/$(dirname "$f")"; cp "$f" "$OUT/PlanCleanup/app/$f"; done
cp tools/windows/*.vbs "tools/windows/READ ME FIRST.txt" "$OUT/PlanCleanup/"
python3 -c "import json,time,sys; sys.path.insert(0,'.'); import pc_update; json.dump({'stamp':time.strftime('%Y%m%d-%H%M%S',time.gmtime()),'version':pc_update._version(pc_update.HERE),'notes':'First download'},open('$OUT/PlanCleanup/app/BUILD.json','w'))"
cd "$OUT" && zip -qr -9 PlanCleanup-Windows.zip PlanCleanup && ls -la PlanCleanup-Windows.zip
