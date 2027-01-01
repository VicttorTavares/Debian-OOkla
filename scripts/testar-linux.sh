#!/bin/bash
# Teste de instalação do pacote Linux numa máquina DESCARTÁVEL (GitHub Actions), com login gráfico real.
# Uso: sudo bash scripts/testar-linux.sh ScreenCamONVIF-Setup-X.run
# Cria o usuário "operador", liga o autologin, mexe em rede e firewall. Não rode no seu computador.
set -u
[ "${CI:-}" = true ] || { echo "so em maquina de teste (CI=true)"; exit 1; }
run=$(readlink -f "$1"); saida=$PWD/logs-linux; mkdir -p "$saida"
U=operador; S1=Teste12345A; S2=NovaSenha_99; NVR=192.168.25.200
exec > >(tee "$saida/teste.log") 2>&1
passo() { echo; echo "=== $(date +%T) $*"; }
erros=0; fatal=1
despejo() {
    loginctl list-sessions; tail -40 /var/lib/screencam-onvif/logs/service.log
    tail -30 /var/lib/screencam-onvif/logs/agente-sessao-*.log; cat /var/lib/screencam-onvif/runtime/video.json
    cp -r /var/lib/screencam-onvif/logs "$saida/"; journalctl -u lightdm -n 20 --no-pager
}
falha() {  # depois de instalado, anota e segue, para mostrar tudo de uma vez
    echo "[FALHA] $*"; erros=$((erros + 1))
    [ $erros -gt 1 ] || despejo
    [ $fatal = 0 ] || exit 1
}
ok() { echo "[OK] $*"; }
no_usuario() { sudo -u $U env -i -C / PATH=/usr/bin:/bin HOME=/home/$U USER=$U DISPLAY=:0 XAUTHORITY=/home/$U/.Xauthority XDG_RUNTIME_DIR=/run/user/$(id -u $U) "$@"; }
espera() { local n=$1; shift; for _ in $(seq "$n"); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; return 1; }
video() { screencam-onvif test-camera --require-video; }

passo "Área de trabalho real: LightDM + Xorg + Openbox + PulseAudio"
apt-get update -q >/dev/null
apt-get install -y -q --no-install-recommends lightdm lightdm-gtk-greeter libpam-systemd dbus-x11 pulseaudio-utils xserver-xorg-input-libinput xserver-xorg-core xserver-xorg-video-dummy openbox pulseaudio xdotool x11-xserver-utils ufw >/dev/null || falha apt
useradd -m -s /bin/bash $U
cat > /etc/X11/xorg.conf <<X
Section "Device"
  Identifier "d"
  Driver "dummy"
  VideoRam 256000
EndSection
Section "Monitor"
  Identifier "m"
  HorizSync 5-1000
  VertRefresh 5-200
EndSection
Section "Screen"
  Identifier "s"
  Device "d"
  Monitor "m"
  DefaultDepth 24
  SubSection "Display"
    Depth 24
    Modes "1280x720" "1024x768"
    Virtual 1280 720
  EndSubSection
EndSection
X
mkdir -p /etc/lightdm/lightdm.conf.d
printf '[Seat:*]\nautologin-user=%s\nautologin-session=openbox\nuser-session=openbox\n' $U > /etc/lightdm/lightdm.conf.d/50-teste.conf
echo /usr/sbin/lightdm > /etc/X11/default-display-manager
systemctl restart lightdm
espera 30 no_usuario xdotool getmouselocation || falha "a área de trabalho não abriu"
loginctl list-sessions
no_usuario pactl info >/dev/null 2>&1 || no_usuario pulseaudio --start --exit-idle-time=-1
espera 10 no_usuario pactl info || { no_usuario timeout 5 pulseaudio -v 2>&1 | tail -15; falha "servidor de som do teste"; }
no_usuario pactl load-module module-null-sink sink_name=caixa
no_usuario xsetroot -solid '#c02020'

passo "Instalação silenciosa"
echo $S1 | bash "$run" --silencioso --nvr-ip $NVR --user admin --port 80 > "$saida/instalacao.log" 2>&1 || { tail -40 "$saida/instalacao.log"; falha "instalador"; }
tail -12 "$saida/instalacao.log"
screencam-onvif status || falha status
video || falha "vídeo"
grep -q $S1 /etc/screencam-onvif/config.ini && falha "senha em texto"
[ "$(stat -c '%a %U' /etc/screencam-onvif/config.ini)" = "600 root" ] || falha "permissão do config.ini"
ok "senha cifrada e arquivo só do administrador"

fatal=0
passo "A imagem é mesmo a tela do usuário"
ffmpeg -loglevel error -y -rtsp_transport tcp -i rtsp://127.0.0.1:8554/screen -t 8 -vf fps=1 -update 1 "$saida/quadro.png" < /dev/null || falha "ler o vídeo"
cor=$(ffmpeg -loglevel error -i "$saida/quadro.png" -vf crop=200:200:600:400,scale=1:1 -f rawvideo -pix_fmt rgb24 - < /dev/null | od -An -tu1)
echo "cor no centro da tela: $cor (esperado perto de 192 32 32)"
set -- $cor; { [ "$1" -gt 150 ] && [ "$2" -lt 80 ] && [ "$3" -lt 80 ]; } || falha "a imagem não é a tela"
ffprobe -loglevel error -rtsp_transport tcp -show_entries stream=codec_name,width,height -of csv rtsp://127.0.0.1:8554/screen < /dev/null

passo "Som do sistema chega ao vídeo"
ffmpeg -loglevel error -f lavfi -i "sine=frequency=440:duration=14,volume=8" -ar 48000 -ac 2 -f wav -y /tmp/tom.wav < /dev/null; chmod 644 /tmp/tom.wav
no_usuario paplay /tmp/tom.wav & sleep 3
vol=$(ffmpeg -hide_banner -rtsp_transport tcp -i rtsp://127.0.0.1:8554/screen -t 5 -vn -af volumedetect -f null - < /dev/null 2>&1 | grep max_volume); echo "$vol"
pico=$(echo "$vol" | grep -o -- '-\?[0-9.]* dB' | cut -d. -f1); [ "${pico:--99}" -gt -30 ] || falha "sem som no vídeo"

passo "Mouse gera o evento de movimento"
sleep 32; antes=$(grep -c "Atividade do usuario: INICIO" /var/lib/screencam-onvif/logs/agente-sessao-*.log)
no_usuario xdotool mousemove 300 300; sleep 2
depois=$(grep -c "Atividade do usuario: INICIO" /var/lib/screencam-onvif/logs/agente-sessao-*.log)
echo "inícios: $antes -> $depois"; [ "$depois" -gt "$antes" ] || falha "atividade"

passo "Mudança de resolução"
no_usuario xrandr -s 1024x768 && sleep 12 && { grep -h "Resolucao da tela mudou\|Iniciando FFmpeg" /var/lib/screencam-onvif/logs/agente-sessao-*.log | tail -2 | cut -c1-200; video || falha "vídeo após mudar a resolução"; }

passo "Usuário comum não para nem lê a configuração"
sudo -u $U systemctl --no-ask-password stop screencam-onvif 2>/dev/null && falha "usuário parou o serviço"
sudo -u $U cat /etc/screencam-onvif/config.ini 2>/dev/null && falha "usuário leu a configuração"
sudo -u $U pkill -9 -f "ScreenCamONVIF agent"; sleep 1
echo "ffmpeg logo após matar o agente: $(pgrep -c ffmpeg)"; [ "$(pgrep -c ffmpeg)" = 0 ] || falha "ffmpeg órfão"
sleep 8; video || falha "o agente não voltou"

passo "Serviço morto à força volta sozinho, sem sobras"
pkill -9 -f "ScreenCamONVIF service-console"; sleep 2
n="$(pgrep -c ffmpeg) $(pgrep -c mediamtx)"; echo "sobras: $n"; [ "$n" = "0 0" ] || falha "órfãos"
sleep 12; video || falha "o serviço não voltou"

passo "Só o gravador alcança a câmera (rede separada)"
ip netns add nvr; ip link add v0 type veth peer name v1 netns nvr
ip addr add 192.168.25.77/24 dev v0; ip link set v0 up
ip -n nvr link set v1 up; ip -n nvr addr add $NVR/24 dev v1; ip -n nvr addr add 192.168.25.9/24 dev v1
sleep 2
abre() {  # abre ORIGEM PORTA: 0 se a conexao TCP e aceita
    ip netns exec nvr python3 -c "import socket,sys
s=socket.create_connection(('192.168.25.77',int(sys.argv[2])),4,(sys.argv[1],0))" "$1" "$2" 2>&1 | tail -1 | tee /tmp/erro; [ ! -s /tmp/erro ]
}
rede() { nft list table inet screencam_onvif; ip -br addr; ip neigh; ip -n nvr -br addr; ip netns exec nvr ping -c1 -W2 192.168.25.77; nmcli dev 2>/dev/null; ss -ltn; }
porta() { abre "$@"; }
rtsp() { abre $NVR 8554; }
porta $NVR 80 || { falha "o gravador não alcança a porta 80"; rede; }
porta 192.168.25.9 80 && falha "outro IP alcançou a câmera"
rtsp || { falha "o gravador não alcança o vídeo"; rede; }
porta 192.168.25.9 8554 && falha "outro IP alcançou o vídeo"

passo "Com o ufw ligado, as portas são abertas para o gravador"
ufw --force enable; echo $S2 | screencam-onvif configure --password-stdin --codec h264 || falha configure
ufw status | grep "$NVR" || falha "regras do ufw"
porta $NVR 80 || { falha "ufw bloqueou o gravador"; rede; iptables -L ufw-user-input -nv; }
rtsp || falha "ufw bloqueou o vídeo"

passo "Atualização por cima mantém a configuração"
bash "$run" --silencioso < /dev/null > "$saida/atualizacao.log" 2>&1 || { tail -30 "$saida/atualizacao.log"; falha "atualização"; }
video | tee /tmp/v; grep -q "H.264" /tmp/v || falha "perdeu a configuração"
echo 'barra/12345' | screencam-onvif configure --password-stdin && falha "aceitou senha inválida"

passo "Relatório sem senhas e diagnóstico"
zip=$(screencam-onvif report | tail -1); echo "$zip"; cp "$zip" "$saida/"; rm -rf /tmp/rel; python3 -m zipfile -e "$zip" /tmp/rel; ls -la /tmp/rel
grep -rqF -e $S1 -e $S2 /tmp/rel && falha "senha no relatório"
grep -h "codigo=" /tmp/rel/teste-captura.txt; [ "$(grep -c 'codigo=0' /tmp/rel/teste-captura.txt)" = 3 ] || falha "teste de captura"
screencam-onvif doctor | cut -c1-200 | head -40

passo "Janela de configuração abre"
DISPLAY=:0 XAUTHORITY=/home/$U/.Xauthority screencam-onvif config & janela=$!
espera 20 no_usuario xdotool search --name "Configurar" || falha "janela"
kill $janela; ok "janela aberta"

passo "Desinstalação"
cp -r /var/lib/screencam-onvif/logs "$saida/"
bash "$run" --desinstalar --tudo | tail -5
sleep 2
systemctl is-active screencam-onvif; pgrep -a "ffmpeg|mediamtx|ScreenCamONVIF" && falha "sobraram processos"
for d in /etc/screencam-onvif /var/lib/screencam-onvif /opt/screencam-onvif; do [ -e $d ] && falha "sobrou $d"; done
nft list table inet screencam_onvif 2>/dev/null && falha "sobrou regra nft"
ufw status | grep "$NVR" && falha "sobrou regra do ufw"
ok "tudo removido"
echo; [ $erros = 0 ] || { echo "$erros FALHA(S)"; exit 1; }
echo "TODOS OS PASSOS OK"
