#!/bin/bash
# ScreenCam ONVIF @VERSION@ - instalador para Debian, Ubuntu, Linux Mint e derivados (64 bits)
#
#   sudo bash ScreenCamONVIF-Setup-@VERSION@.run                instala e abre a tela de configuração
#   ... --texto                                              pergunta tudo no terminal
#   echo SENHA | sudo bash ... --silencioso --nvr-ip 192.168.25.200 --user admin [--port 80]
#        [--rtsp-port 8554] [--codec h265|h264]              sem perguntas (a senha vem da entrada)
#   ... --desinstalar                                        remove (acrescente --tudo para apagar a config)
set -u
falha() { echo; echo "[FALHA] $*" >&2; exit 1; }

modo=""; remover=""; purge=""; args=(); nvr_dado=""
original=("$@")
while [ $# -gt 0 ]; do
    case "$1" in
        --texto) modo=texto ;;
        --silencioso) modo=silencioso ;;
        --desinstalar) remover=1 ;;
        --tudo) purge=1 ;;
        --nvr-ip|--user|--port|--rtsp-port|--codec)
            [ $# -ge 2 ] || falha "falta o valor de $1"
            args+=("$1" "$2"); shift ;;
        -h|--help|--ajuda) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) falha "opção desconhecida: $1 (use --ajuda)" ;;
    esac
    shift
done

if [ "$(id -u)" -ne 0 ]; then
    echo "A instalação precisa da senha de administrador."
    eu=$(readlink -f "$0")
    if command -v sudo >/dev/null && { [ -t 0 ] || sudo -n true 2>/dev/null; }; then
        exec sudo env DISPLAY="${DISPLAY:-}" XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}" \
            bash "$eu" ${original[@]+"${original[@]}"}
    elif command -v pkexec >/dev/null; then
        exec pkexec env DISPLAY="${DISPLAY:-}" XAUTHORITY="${XAUTHORITY:-$HOME/.Xauthority}" \
            bash "$eu" ${original[@]+"${original[@]}"}
    fi
    falha "execute como root: su -c 'bash $eu'"
fi
# "su" puro deixa /sbin fora do PATH e o dpkg se recusa a instalar
export PATH="$PATH:/usr/local/sbin:/usr/sbin:/sbin"

command -v apt-get >/dev/null || falha "este instalador é para Debian, Ubuntu, Linux Mint e derivados (usa apt)."
export DEBIAN_FRONTEND=noninteractive
if [ -n "$remover" ]; then
    if [ -n "$purge" ]; then exec apt-get purge -y screencam-onvif; fi
    exec apt-get remove -y screencam-onvif
fi
[ "$(dpkg --print-architecture)" = amd64 ] || falha "este computador não é de 64 bits Intel/AMD (amd64)."

tmp=$(mktemp -d) || falha "sem espaço temporário"
trap 'rm -rf "$tmp"' EXIT
linha=$(awk '/^__PACOTE__$/ {print NR + 1; exit}' "$0")
tail -n +"$linha" "$0" > "$tmp/screencam-onvif.deb"
echo "@SHA256@  $tmp/screencam-onvif.deb" | sha256sum -c --quiet - || falha "arquivo incompleto; baixe de novo."
chmod 755 "$tmp"; chmod 644 "$tmp/screencam-onvif.deb"

echo "==> Instalando (baixa do sistema o que faltar; pode levar alguns minutos)"
instalar() { apt-get install -y -q --reinstall --allow-downgrades "$tmp/screencam-onvif.deb" < /dev/null; }
apt-get update -q < /dev/null || echo "[AVISO] não foi possível atualizar a lista de pacotes; tentando assim mesmo"
instalar || falha "o apt não conseguiu instalar. Veja a mensagem acima (internet e repositórios do sistema)."

app=/usr/bin/screencam-onvif
if [ "$modo" = silencioso ]; then
    if [ -t 0 ]; then "$app" configure ${args[@]+"${args[@]}"}
    else
        IFS= read -r senha || true
        if [ -n "$senha" ]; then printf '%s\n' "$senha" | "$app" configure --password-stdin ${args[@]+"${args[@]}"}
        else "$app" configure ${args[@]+"${args[@]}"}; fi
    fi || falha "a configuração não foi concluída. Rode: sudo screencam-onvif doctor"
    echo "==> Instalado e configurado."
    exit 0
fi

if [ "$modo" != texto ] && [ -n "${DISPLAY:-}" ] && "$app" config --check 2>/dev/null; then
    echo "==> Instalado. Preencha os dados na janela \"Configurar câmera e NVR\"."
    "$app" config
    exit 0
fi

echo
echo "==> Configuração (Enter mantém o valor entre colchetes)"
atual() { sed -n "s/^$1 *= *\([^ ;]*\).*/\1/p" /etc/screencam-onvif/config.ini | head -1; }
while :; do
    v=$(atual nvr_ip);     read -r -p "IP do gravador (NVR) [$v]: " ip || exit 1;  ip=${ip:-$v}
    v=$(atual onvif_port); read -r -p "Porta ONVIF [$v]: " porta || exit 1;        porta=${porta:-$v}
    v=$(atual username);   read -r -p "Usuário da câmera [$v]: " usuario || exit 1; usuario=${usuario:-$v}
    while :; do
        read -r -s -p "Senha da câmera (10 a 16 caracteres; vazio mantém a atual): " s1 || exit 1; echo
        [ -z "$s1" ] && break
        read -r -s -p "Repita a senha: " s2 || exit 1; echo
        [ "$s1" = "$s2" ] && break
        echo "As senhas não são iguais."
    done
    opcoes=(--nvr-ip "$ip" --port "$porta" --user "$usuario")
    if [ -n "$s1" ]; then printf '%s\n' "$s1" | "$app" configure --password-stdin "${opcoes[@]}"
    else "$app" configure "${opcoes[@]}"; fi && break
    read -r -p "Corrigir os dados e tentar de novo? [S/n] " r || exit 1
    case "$r" in n|N) exit 1 ;; esac
done
echo "==> Pronto. Cadastre no gravador ou rode: sudo screencam-onvif register-nvr"
exit 0
__PACOTE__
