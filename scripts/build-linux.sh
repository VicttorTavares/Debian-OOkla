#!/bin/bash
# Gera installer/Output/screencam-onvif_<versao>_amd64.deb e ScreenCamONVIF-Setup-<versao>.run
#
# Rode na distribuição MAIS ANTIGA que deve ser atendida (a glibc não é compatível para trás):
# o GitHub Actions usa Ubuntu 22.04, o que cobre também Debian 12+, Mint 21+ e mais novos.
# Requisitos: Python 3.11+ com tkinter, curl, dpkg-deb. SKIP_MEDIAMTX=1 usa o vendor/mediamtx existente.
set -euo pipefail
cd "$(dirname "$0")/.."
version=$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' src/screencam/config.py)
mtx=$(grep -oP 'MediaMtxVersion = "\K[^"]+' scripts/build.ps1)
py=${PYTHON:-python3}
out=installer/Output; stage=build/deb; app=$stage/opt/screencam-onvif
echo "==> ScreenCam ONVIF $version (Linux)"

# sem isto o PyInstaller apenas avisa e o pacote sai sem a tela de configuração
$py -c "import tkinter, numpy, PIL, cryptography, PyInstaller" || { echo "falta modulo no $py" >&2; exit 1; }
mkdir -p vendor "$out"
if [ ! -x vendor/mediamtx ]; then
    curl -fsSL --retry 5 "https://github.com/bluenviron/mediamtx/releases/download/$mtx/mediamtx_${mtx}_linux_amd64.tar.gz" |
        tar xz -C vendor mediamtx LICENSE
fi

$py scripts/make_icon.py
$py -m PyInstaller --noconfirm --clean --console --name ScreenCamONVIF --paths src \
    --collect-submodules screencam --exclude-module soundcard --exclude-module pystray scripts/launcher.py

rm -rf "$stage"
mkdir -p "$stage"/{DEBIAN,opt,usr/bin,usr/lib/systemd/system,usr/share/applications,usr/share/polkit-1/actions,usr/share/icons/hicolor/256x256/apps}
cp -a dist/ScreenCamONVIF "$app"
install -m 755 vendor/mediamtx "$app/mediamtx"
if [ -e vendor/LICENSE ]; then install -m 644 vendor/LICENSE "$app/LICENSE-mediamtx.txt"; fi
l=installer/linux
install -m 644 $l/config.template.ini "$app/"
install -m 644 $l/screencam-onvif.service "$stage/usr/lib/systemd/system/"
install -m 644 $l/screencam-onvif.desktop "$stage/usr/share/applications/"
install -m 644 $l/screencam-onvif.policy "$stage/usr/share/polkit-1/actions/com.screencam.onvif.policy"
$py -c "from PIL import Image; Image.open('installer/icon.ico').convert('RGBA').resize((256, 256)).save('$stage/usr/share/icons/hicolor/256x256/apps/screencam-onvif.png')"
printf '#!/bin/sh\nexec /opt/screencam-onvif/ScreenCamONVIF "$@"\n' > "$stage/usr/bin/screencam-onvif"
chmod 755 "$stage/usr/bin/screencam-onvif"
install -m 755 $l/postinst $l/prerm $l/postrm "$stage/DEBIAN/"
cat > "$stage/DEBIAN/control" <<CTRL
Package: screencam-onvif
Version: $version
Architecture: amd64
Maintainer: ScreenCam ONVIF <noreply@localhost>
Section: video
Priority: optional
Installed-Size: $(du -sk "$stage" | cut -f1)
Depends: libc6 (>= 2.35), ffmpeg, pulseaudio-utils, libx11-6, libxss1, libxinerama1, libxft2, fonts-dejavu-core, nftables, iproute2, util-linux, systemd, pkexec | policykit-1
Description: Tela e audio do computador como camera IP ONVIF
 Grava a tela e o audio e aparece como camera ONVIF (H.265/H.264) para
 gravadores Hikvision e Intelbras, com evento de movimento por mouse/teclado.
CTRL
deb=$out/screencam-onvif_${version}_amd64.deb
dpkg-deb --root-owner-group --build "$stage" "$deb" >/dev/null
run=$out/ScreenCamONVIF-Setup-$version.run
sum=$(sha256sum "$deb" | cut -d' ' -f1)
sed -e "s/@VERSION@/$version/g" -e "s/@SHA256@/$sum/" $l/setup.sh > "$run"
cat "$deb" >> "$run"
chmod 755 "$run"
ls -la "$out"
