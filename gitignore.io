# =========================================================
#  .gitignore – Robot Delta (Arduino + DeltaApp w Pythonie)
# =========================================================

# ---------- Python / DeltaApp ----------
__pycache__/
*.py[cod]
*$py.class
*.so

# Środowiska wirtualne
venv/
.venv/
env/
ENV/
.python-version

# Build PyInstallera (main.spec ZOSTAJE w repo – jest potrzebny do budowania .exe)
build/
dist/
*.manifest
!DeltaApp/src/main.spec
warn-*.txt
xref-*.html

# Narzędzia / testy
.pytest_cache/
.mypy_cache/
.ruff_cache/
.coverage
htmlcov/
.ipynb_checkpoints/

# Wykresy i logi generowane w trakcie pracy aplikacji
*.log
logs/

# ---------- Arduino / PlatformIO ----------
# Wyniki kompilacji (Arduino IDE: Sketch -> Export compiled binary)
*.hex
*.elf
*.bin
*.eep
*.map
*.lst
*.o
build-*/
.pio/
.pioenvs/
.piolibdeps/
.vscode/.browse.c_cpp.db*
.vscode/c_cpp_properties.json
.vscode/launch.json
.vscode/ipch/

# ---------- IDE / edytory ----------
.idea/
*.iml
.vscode/*
!.vscode/settings.json
!.vscode/extensions.json
*.swp
*.swo
*~

# ---------- CAD / druk 3D ----------
# Pliki STL i DXF są śledzone; ignorujemy tylko pliki pośrednie
*.gcode
*.bgcode
*.3mf.bak
*.FCStd1
*.FCBak
*.dwl
*.dwl2
*.bak

# ---------- Dokumentacja (Office) ----------
# Pliki blokady tworzone przy otwartym dokumencie Word/PowerPoint
~$*
*.tmp

# ---------- System ----------
.DS_Store
Thumbs.db
desktop.ini
ehthumbs.db

# ---------- Prywatne / lokalne ----------
.env
*.local
secrets*