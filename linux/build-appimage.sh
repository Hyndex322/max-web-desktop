#!/usr/bin/env bash
# Сборка самодостаточного AppImage для MAX Web Desktop.
#
# Бандл собирается из снимка репозиториев Arch Linux (2024-06-01): Python 3.12,
# PyGObject 3.48, GTK 3.24.42, WebKit2GTK 4.1 (2.44.2), glibc 2.39.
# Такой AppImage работает на Ubuntu 24.04+, Debian 13, Fedora 40+, Arch и т.п.
#
# Требования к сборочной машине: bash, tar с zstd, python3, curl, unshare
# (util-linux), интернет. root не нужен.
set -euo pipefail

VERSION="${VERSION:-1.0.0}"
SNAPSHOT="${SNAPSHOT:-2024/06/01}"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUILD_DIR="${BUILD_DIR:-/tmp/max-web-desktop-appimage-build}"
ROOT="$BUILD_DIR/root"
APPDIR="$BUILD_DIR/AppDir"
CACHE="$BUILD_DIR/cache"
DIST="$PROJECT_DIR/dist"
OUTPUT="$DIST/MAX-Web-Desktop-${VERSION}-x86_64.AppImage"

PKGS=(
    python python-gobject webkit2gtk-4.1 gtk3 glib-networking
    bubblewrap xdg-dbus-proxy
    gst-plugins-base gst-plugins-good gst-plugins-bad gst-libav
    adwaita-icon-theme hicolor-icon-theme ttf-dejavu
)

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }

as_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    else
        unshare -r "$@"
    fi
}

# ---------------------------------------------------------------------------
# 1. Загрузка и распаковка пакетов снимка Arch Linux Archive
# ---------------------------------------------------------------------------

if [ ! -x "$ROOT/usr/bin/python3.12" ] || [ ! -x "$ROOT/usr/lib/webkit2gtk-4.1/WebKitWebProcess" ]; then
    say "Загрузка пакетов Arch Linux Archive ($SNAPSHOT)"
    rm -rf "$ROOT" "$BUILD_DIR/db" "$CACHE"
    mkdir -p "$ROOT" "$BUILD_DIR/db" "$CACHE"
    cat > "$BUILD_DIR/pacman.conf" <<EOF
[options]
Architecture = x86_64
SigLevel = Never
DBPath = $BUILD_DIR/db
CacheDir = $CACHE
LogFile = $BUILD_DIR/pacman.log
HookDir = $BUILD_DIR/hooks
[core]
Server = https://archive.archlinux.org/repos/$SNAPSHOT/core/os/x86_64
[extra]
Server = https://archive.archlinux.org/repos/$SNAPSHOT/extra/os/x86_64
EOF
    as_root pacman --config "$BUILD_DIR/pacman.conf" -Sy --noconfirm
    as_root pacman --config "$BUILD_DIR/pacman.conf" -Sw --noconfirm --needed "${PKGS[@]}"
    say "Распаковка $(ls "$CACHE"/*.pkg.tar.zst | wc -l) пакетов"
    for pkg in "$CACHE"/*.pkg.tar.zst; do
        tar --zstd --force-local -xf "$pkg" -C "$ROOT" 2>/dev/null \
            || zstd -dc "$pkg" | tar --force-local -xf - -C "$ROOT" 2>/dev/null \
            || bsdtar -xf "$pkg" -C "$ROOT"
    done
fi

# ---------------------------------------------------------------------------
# 2. Сборка AppDir
# ---------------------------------------------------------------------------

say "Формирование AppDir"
rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/lib" "$APPDIR/usr/share"

# Каталог lib-симлинков без glibc и GPU-стека: нужен, чтобы запускать ldd и
# утилиты из снимка (glibc и драйверы берутся из системы).
RUNLIBS="$BUILD_DIR/runlibs"
rm -rf "$RUNLIBS"
mkdir -p "$RUNLIBS"
python3 - "$ROOT/usr/lib" "$RUNLIBS" <<'PY'
import os, re, sys
from pathlib import Path
src, dst = Path(sys.argv[1]), Path(sys.argv[2])
skip = re.compile(
    r"^(libc|libm|libmvec|libpthread|libdl|librt|libutil|libanl|libnsl|"
    r"libBrokenLocale|libthread_db|ld-linux|libEGL|libGL|libGLES|libGLX|"
    r"libGLdispatch|libOpenGL|libgbm|libdrm|libgallium|libLLVM|libvulkan|"
    r"libglapi|libOSMesa|libGLU)[.-]"
)
for entry in src.iterdir():
    if ".so" not in entry.name or skip.match(entry.name):
        continue
    os.symlink(entry, dst / entry.name)
PY

python3 - "$ROOT" "$APPDIR" "$PROJECT_DIR" "$RUNLIBS" <<'PY'
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[1])
APPDIR = Path(sys.argv[2])
PROJECT = Path(sys.argv[3])
RUNLIBS = Path(sys.argv[4])

EXCLUDE_RE = re.compile(
    r"^(libc|libm|libmvec|libpthread|libdl|librt|libutil|libanl|libnsl|"
    r"libBrokenLocale|libthread_db|ld-linux)[.-]"
)
# GPU/EGL/DRM-стек берём из системы: он должен совпадать с драйвером видеокарты.
GPU_RE = re.compile(
    r"^(libEGL|libGL|libGLES|libGLX|libGLdispatch|libOpenGL|libgbm|libdrm|"
    r"libgallium|libLLVM|libvulkan|libglapi|libOSMesa|libGLU)[.-]"
)

def keep_lib(name: str) -> bool:
    return not (EXCLUDE_RE.match(name) or GPU_RE.match(name))

# --- корневые ELF-файлы, от которых считаем ldd-замыкание -------------------
roots = []

def add_glob(pattern):
    roots.extend(sorted(p for p in ROOT.glob(pattern) if p.is_file()))

for binary in ("usr/bin/python3.12", "usr/bin/bwrap", "usr/bin/xdg-dbus-proxy",
               "usr/bin/gdk-pixbuf-query-loaders", "usr/lib/libpython3.12.so.1.0"):
    p = ROOT / binary
    if p.exists():
        roots.append(p)
add_glob("usr/lib/webkit2gtk-4.1/*")
add_glob("usr/lib/python3.12/lib-dynload/*.so")
add_glob("usr/lib/python3.12/site-packages/gi/*.so")
add_glob("usr/lib/gio/modules/*.so")
add_glob("usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/*.so")
add_glob("usr/lib/gstreamer-1.0/*.so")
for lib in ("libwebkit2gtk-4.1.so.0", "libjavascriptcoregtk-4.1.so.0",
            "libgtk-3.so.0", "libgdk-3.so.0", "libgdk_pixbuf-2.0.so.0",
            "libsoup-3.0.so.0", "libenchant-2.so.0", "libsecret-1.so.0",
            "libmanette-0.2.so.0", "libatk-1.0.so.0", "libpango-1.0.so.0",
            "libcairo.so.2", "libgirepository-1.0.so.1"):
    p = ROOT / "usr/lib" / lib
    if p.exists():
        roots.append(p)

# ldd — это bash-скрипт, а старые библиотеки в LD_LIBRARY_PATH ломают bash,
# поэтому спрашиваем динамический загрузчик напрямую.
LOADER = next((p for p in ("/lib64/ld-linux-x86-64.so.2",
                           "/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")
               if os.path.exists(p)), None)
needed = set()
missing = set()
root_str = str(ROOT) + os.sep
for f in roots:
    try:
        out = subprocess.run(
            [LOADER, "--library-path", str(RUNLIBS), "--list", str(f)],
            capture_output=True, text=True, timeout=60,
        ).stdout
    except Exception as exc:  # noqa: BLE001
        print(f"ldd failed for {f}: {exc}", file=sys.stderr)
        continue
    for line in out.splitlines():
        if "=>" not in line:
            continue
        rhs = line.split("=>", 1)[1].strip()
        if rhs.startswith("not found"):
            missing.add(f"{f.name}: {line.strip()}")
            continue
        path = rhs.split(" (", 1)[0].strip()
        real = os.path.realpath(path)
        if not real.startswith(root_str):
            continue  # системная библиотека (glibc, GPU) — не бандлим
        base = os.path.basename(real)
        if not keep_lib(base):
            continue
        if os.path.dirname(real) == str(ROOT / "usr/lib"):
            needed.add(real)

if missing:
    print("ВНИМАНИЕ: не найдены зависимости:", file=sys.stderr)
    for item in sorted(missing)[:20]:
        print("  " + item, file=sys.stderr)

# --- копирование библиотек и symlink-ов ------------------------------------
libdst = APPDIR / "usr/lib"
libdst.mkdir(parents=True, exist_ok=True)
for real in sorted(needed):
    shutil.copy2(real, libdst / os.path.basename(real))

needed_basenames = {os.path.basename(p) for p in needed}
srclib = ROOT / "usr/lib"
for entry in srclib.iterdir():
    if not (entry.is_symlink() or entry.is_file()):
        continue
    try:
        rp = os.path.realpath(entry)
    except OSError:
        continue
    if rp not in needed:
        continue
    target = os.path.basename(rp)
    if entry.name == target:
        continue
    link = libdst / entry.name
    if link.exists() or link.is_symlink():
        link.unlink()
    os.symlink(target, link)

# --- Python stdlib + PyGObject --------------------------------------------
def ignore_pycache(_dir, names):
    return [n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))]

py_src = ROOT / "usr/lib/python3.12"
py_dst = APPDIR / "usr/lib/python3.12"
shutil.copytree(py_src, py_dst, ignore=ignore_pycache, symlinks=True)
for junk in ("test", "idlelib", "tkinter", "turtledemo", "ensurepip",
             "lib2to3", "pydoc_data"):
    shutil.rmtree(py_dst / junk, ignore_errors=True)
for entry in (py_dst / "config-3.12-x86_64-linux-gnu",):
    shutil.rmtree(entry, ignore_errors=True)
site = py_dst / "site-packages"
if site.is_dir():
    for entry in list(site.iterdir()):
        if entry.name != "gi":
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)
    for readme in site.glob("*.pth"):
        readme.unlink(missing_ok=True)
    shutil.rmtree(site / "gi" / "__pycache__", ignore_errors=True)

# --- вспомогательные бинарники --------------------------------------------
bindst = APPDIR / "usr/bin"
bindst.mkdir(parents=True, exist_ok=True)
for binary in ("python3.12", "bwrap", "xdg-dbus-proxy", "gdk-pixbuf-query-loaders"):
    src = ROOT / "usr/bin" / binary
    if src.exists():
        shutil.copy2(src, bindst / binary)
py3 = bindst / "python3"
if py3.is_symlink() or py3.exists():
    py3.unlink()
os.symlink("python3.12", py3)

# --- typelibs --------------------------------------------------------------
gir_dst = APPDIR / "usr/lib/girepository-1.0"
gir_dst.mkdir(parents=True, exist_ok=True)
for t in (ROOT / "usr/lib/girepository-1.0").glob("*.typelib"):
    shutil.copy2(t, gir_dst / t.name)

# --- WebKit helpers --------------------------------------------------------
wk_src = ROOT / "usr/lib/webkit2gtk-4.1"
wk_dst = APPDIR / "usr/lib/webkit2gtk-4.1"
shutil.copytree(wk_src, wk_dst, symlinks=True)
for junk in ("MiniBrowser", "jsc"):
    (wk_dst / junk).unlink(missing_ok=True)

# --- GIO modules -----------------------------------------------------------
gio_src = ROOT / "usr/lib/gio/modules"
gio_dst = APPDIR / "usr/lib/gio/modules"
gio_dst.mkdir(parents=True, exist_ok=True)
for f in gio_src.iterdir():
    if f.is_file() and (f.suffix == ".so" or f.name == "giomodule.cache"):
        shutil.copy2(f, gio_dst / f.name)

# --- gdk-pixbuf loaders ----------------------------------------------------
pix_src = ROOT / "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
pix_dst = APPDIR / "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
pix_dst.mkdir(parents=True, exist_ok=True)
for f in pix_src.glob("*.so"):
    shutil.copy2(f, pix_dst / f.name)

# --- GStreamer plugins -----------------------------------------------------
gst_src = ROOT / "usr/lib/gstreamer-1.0"
gst_dst = APPDIR / "usr/lib/gstreamer-1.0"
gst_dst.mkdir(parents=True, exist_ok=True)
for f in gst_src.iterdir():
    if f.is_file() and (f.name.endswith(".so") or f.name == "gst-plugin-scanner"):
        shutil.copy2(f, gst_dst / f.name)

# --- иконки и схемы GSettings ---------------------------------------------
icons_src = ROOT / "usr/share/icons"
for theme in ("Adwaita", "hicolor"):
    if (icons_src / theme).is_dir():
        shutil.copytree(icons_src / theme, APPDIR / "usr/share/icons" / theme,
                        symlinks=True)

schema_src = ROOT / "usr/share/glib-2.0/schemas"
schema_dst = APPDIR / "usr/share/glib-2.0/schemas"
schema_dst.mkdir(parents=True, exist_ok=True)
for f in schema_src.iterdir():
    if f.is_file() and f.suffix in (".xml", ".dtd", ".override"):
        shutil.copy2(f, schema_dst / f.name)

# --- файлы приложения ------------------------------------------------------
app_dst = APPDIR / "usr/share/max-web-desktop"
app_dst.mkdir(parents=True, exist_ok=True)
shutil.copy2(PROJECT / "main.py", app_dst / "main.py")
shutil.copy2(PROJECT / "icon.png", app_dst / "icon.png")
shutil.copy2(PROJECT / "icon.png", APPDIR / "max-web-desktop.png")
shutil.copy2(PROJECT / "packaging/AppRun", APPDIR / "AppRun")
os.chmod(APPDIR / "AppRun", 0o755)

desktop = """[Desktop Entry]
Type=Application
Name=MAX Web Desktop
GenericName=MAX Messenger
Comment=Unofficial MAX web client for Linux
Comment[ru]=Неофициальный клиент MAX для Linux
Exec=max-web-desktop
Icon=max-web-desktop
Terminal=false
Categories=Network;Chat;
Keywords=max;messenger;chat;мессенджер;
StartupNotify=true
StartupWMClass=max-web-desktop
"""
(APPDIR / "max-web-desktop.desktop").write_text(desktop, encoding="utf-8")
os.chmod(APPDIR / "max-web-desktop.desktop", 0o755)
(APPDIR / "usr/share/applications").mkdir(parents=True, exist_ok=True)
(APPDIR / "usr/share/applications/max-web-desktop.desktop").write_text(
    desktop.replace("Exec=max-web-desktop", "Exec=max-web-desktop %U"),
    encoding="utf-8",
)

print(f"Скопировано библиотек: {len(needed)}")
PY

# ---------------------------------------------------------------------------
# 3. Кэши gdk-pixbuf и GSettings (запускаем бинарники из снимка)
# ---------------------------------------------------------------------------

say "Генерация кэшей gdk-pixbuf и GSettings"
LOADERS_DIR="$APPDIR/usr/lib/gdk-pixbuf-2.0/2.10.0/loaders"
if LD_LIBRARY_PATH="$RUNLIBS" "$ROOT/usr/bin/gdk-pixbuf-query-loaders" \
        "$LOADERS_DIR"/*.so > "$BUILD_DIR/loaders.cache.raw" 2>/dev/null; then
    sed "s|$APPDIR|@APPDIR@|g" "$BUILD_DIR/loaders.cache.raw" \
        > "$APPDIR/usr/share/max-web-desktop/gdk-pixbuf-loaders.cache.in"
else
    echo "ВНИМАНИЕ: не удалось сгенерировать кэш gdk-pixbuf" >&2
fi

if LD_LIBRARY_PATH="$RUNLIBS" "$ROOT/usr/bin/glib-compile-schemas" \
        "$APPDIR/usr/share/glib-2.0/schemas" 2>/dev/null; then
    :
else
    glib-compile-schemas "$APPDIR/usr/share/glib-2.0/schemas"
fi

# ---------------------------------------------------------------------------
# 4. Упаковка в AppImage
# ---------------------------------------------------------------------------

mkdir -p "$DIST"
TOOL="$BUILD_DIR/appimagetool-x86_64.AppImage"
if [ ! -x "$TOOL" ]; then
    say "Загрузка appimagetool"
    curl -fsSL -o "$TOOL" \
        "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage"
    chmod +x "$TOOL"
fi

say "Упаковка $OUTPUT"
rm -f "$OUTPUT"
ARCH=x86_64 APPIMAGE_EXTRACT_AND_RUN=1 "$TOOL" --no-appstream \
    "$APPDIR" "$OUTPUT" >/dev/null
chmod +x "$OUTPUT"
say "Готово: $OUTPUT ($(du -h "$OUTPUT" | cut -f1))"
