"""Leave only the parts of Qt that Plan Cleanup uses (QtCore, QtGui, QtWidgets): about 320 MB down to 70 MB."""
import re, shutil, sys
from pathlib import Path
d = Path(sys.argv[1])
keep = re.compile(r'^(__init__\.py|_config\.py|_git_.*|.*\.json|Qt(Core|Gui|Widgets)\.(pyd|pyi)|Qt6(Core|Gui|Widgets|Svg|Network|OpenGL)\.dll|'
                  r'pyside6\.abi3\.dll|opengl32sw\.dll|(msvcp|vcruntime|concrt|ucrtbase|api-ms).*\.dll|plugins|py\.typed)$', re.I)
for f in list(d.iterdir()):
    if not keep.match(f.name): shutil.rmtree(f) if f.is_dir() else f.unlink()
for f in list((d / 'plugins').iterdir()):
    if f.name not in ('platforms', 'imageformats', 'styles', 'iconengines', 'generic', 'platforminputcontexts'): shutil.rmtree(f)
