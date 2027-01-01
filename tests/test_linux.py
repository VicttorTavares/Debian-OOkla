"""Versão Linux: tela X11, atividade, som, sessões, firewall, Xorg e senha. Usa os programas reais."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="so no Linux")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from screencam import dpapi, linux, winapi  # noqa: E402
from screencam.config import Config, load_config, protect_config_file  # noqa: E402
from screencam.sessions import CannotCapture, SessionInfo, SessionManager  # noqa: E402
from screencam.streamer import build_ffmpeg_cmd, compute_geometry  # noqa: E402


def need(*programs):
    missing = [p for p in programs if not shutil.which(p)]
    if missing:
        if os.environ.get("REQUIRE_MEDIAMTX"):  # no CI nada pode ser pulado
            pytest.fail(f"faltam: {missing}")
        pytest.skip(f"faltam: {missing}")


@pytest.fixture
def screen(monkeypatch):
    """Tela X11 virtual de 1280x720."""
    need("Xvfb", "xdotool", "ffmpeg")
    r, w = os.pipe()
    p = subprocess.Popen(["Xvfb", "-noreset", "-displayfd", str(w), "-screen", "0", "1280x720x24"], pass_fds=(w,),
                         stderr=subprocess.DEVNULL)
    os.close(w)
    with os.fdopen(r) as f:  # ate o fim da linha: fechar antes disso derruba o Xvfb
        display = ":" + f.readline().strip()
    monkeypatch.setenv("DISPLAY", display)
    monkeypatch.setattr(linux, "_idle", linux.IdleClock())
    yield display
    p.terminate()
    p.wait()


def test_screen_size_monitors_and_capture(screen, tmp_path):
    assert winapi.virtual_screen() == winapi.Rect(0, 0, 1280, 720)
    assert winapi.monitors()[0].width == 1280
    cfg = Config()
    cfg.audio.enabled, cfg.video.encoder, cfg.video.codec = False, "cpu", "h264"
    for whole in (False, True):
        geo = compute_geometry(cfg)
        geo.whole = whole
        cmd = build_ffmpeg_cmd(cfg, geo, "x")
        cmd = cmd[:cmd.index("rtsp") - 1] + ["-t", "1", "-f", "null", "-"]
        r = subprocess.run(winapi.child_cmd(cmd), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=40)
        assert r.returncode == 0, r.stderr


def test_mouse_and_keyboard_count_as_activity(screen):
    first = winapi.last_input_tick()
    time.sleep(0.6)
    assert {winapi.last_input_tick() for _ in range(20)} == {first}  # parado: nao oscila
    subprocess.run(["xdotool", "mousemove", "100", "100"], check=True)
    moved = winapi.last_input_tick()
    assert moved > first
    time.sleep(0.3)
    subprocess.run(["xdotool", "key", "a"], check=True)
    assert winapi.last_input_tick() > moved


def test_no_screen_is_not_an_error(monkeypatch):
    """O servico nao tem tela: usa o tamanho padrao em vez de falhar."""
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(linux, "_idle", linux.IdleClock())
    assert winapi.virtual_screen().width == 1920 and winapi.last_input_tick() == 0


def test_system_sound_is_captured(tmp_path, monkeypatch):
    need("pulseaudio", "parec", "pactl")
    import numpy as np
    from screencam.audio import BLOCK, _mic_opener, _system_opener
    for k in ("XDG_RUNTIME_DIR", "HOME", "PULSE_RUNTIME_PATH"):
        monkeypatch.setenv(k, str(tmp_path))
    monkeypatch.setenv("PULSE_SERVER", f"unix:{tmp_path}/s")
    server = subprocess.Popen(["pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1", "--use-pid-file=no",
                               "-L", f"module-native-protocol-unix socket={tmp_path}/s auth-anonymous=1",
                               "-L", "module-null-sink sink_name=caixa"], stderr=subprocess.DEVNULL)
    tone = None
    try:
        for _ in range(50):
            if subprocess.run(["pactl", "info"], capture_output=True).returncode == 0:
                break
            time.sleep(0.2)
        tone = subprocess.Popen(["pacat", "--format=float32le", "--rate=48000", "--channels=2"],
                                stdin=subprocess.PIPE)
        t = np.arange(48000 * 4) / 48000
        tone.stdin.write(np.repeat(0.5 * np.sin(2 * np.pi * 440 * t)[:, None], 2, 1).astype("<f4").tobytes())
        tone.stdin.flush()
        with _system_opener() as rec:
            level = max(float(np.abs(rec.record(BLOCK)).max()) for _ in range(60))
        assert level > 0.3
        with pytest.raises(OSError, match="microfone"):  # a fonte padrao e o proprio som do sistema
            _mic_opener()
    finally:
        for p in (tone, server):
            if p:
                p.kill()
                p.wait()


def test_child_dies_with_parent():
    need("setpriv")
    code = ("import subprocess,time,sys;sys.path.insert(0,'src');from screencam import winapi;"
            "p=subprocess.Popen(winapi.child_cmd(['sleep','60']));print(p.pid,flush=True);time.sleep(60)")
    parent = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                              cwd=Path(__file__).resolve().parents[1])
    pid = int(parent.stdout.readline())
    time.sleep(0.3)
    parent.kill()
    parent.wait()
    time.sleep(0.5)
    stat = Path(f"/proc/{pid}/stat")
    assert not stat.exists() or stat.read_text().rsplit(")", 1)[1].split()[0] == "Z"


# ---------------------------------------------------------------- sessões

SESSIONS = {
    "1": "Id=1\nUser={uid}\nName=ana\nType=x11\nClass=user\nActive=yes\nSeat=seat0\nService=gdm-password",
    "2": "Id=2\nUser={uid}\nName=bia\nType=wayland\nClass=user\nActive=no\nSeat=seat0\nService=gdm-password",
    "c1": "Id=c1\nUser=120\nName=gdm\nType=x11\nClass=greeter\nActive=no\nSeat=seat0\nService=gdm-launch",
    "3": "Id=3\nUser={uid}\nName=ana\nType=tty\nClass=user\nActive=yes\nSeat=\nService=sshd",
}


@pytest.fixture
def logind(monkeypatch):
    def fake(*cmd, **kw):
        text = "".join(f"{s} 1000 x\n" for s in SESSIONS) if cmd[1] == "list-sessions" else \
            SESSIONS[cmd[2]].format(uid=os.getuid())
        return subprocess.CompletedProcess(cmd, 0, text, "")
    monkeypatch.setattr(linux, "_run", fake)


def test_only_graphical_user_sessions_are_listed(logind):
    got = linux.LinuxSessionBackend(lambda s: []).list_sessions()
    assert [(s.sid, s.user, s.active, s.is_console) for s in got] == [("1", "ana", True, True), ("2", "bia", False, True)]


def test_agent_enters_the_user_session(logind, monkeypatch, tmp_path):
    monkeypatch.setattr("screencam.config.program_data_dir", lambda: tmp_path)
    b = linux.LinuxSessionBackend(lambda sid: ["/bin/sh", "-c", "echo $DISPLAY $XAUTHORITY $XDG_RUNTIME_DIR; exit 3"])
    b.list_sessions()
    app = subprocess.Popen(["sleep", "30"], env={"DISPLAY": ":77", "XAUTHORITY": "/tmp/xa", "XDG_SESSION_ID": "1"})
    time.sleep(0.2)
    try:
        h = b.launch_agent("1")
        h.proc.wait()
        assert not h.is_alive() and h.exit_code == 3
        assert (tmp_path / "logs/agente-sessao-1.log").read_text() == f":77 /tmp/xa /run/user/{os.getuid()}\n"
        with pytest.raises(CannotCapture, match="Wayland"):
            b.launch_agent("2")
    finally:
        app.kill()
        app.wait()


def test_wayland_reason_is_shown_once_in_the_log(caplog):
    class B:
        def list_sessions(self):
            return [SessionInfo("2", "ana", True, True)]

        def launch_agent(self, sid):
            raise CannotCapture("a sessao usa Wayland")
    notes, now = [], [0.0]
    m = SessionManager(B(), clock=lambda: now[0], note=notes.append)
    for _ in range(30):
        m.reconcile()
        now[0] += 5
    assert notes[-1] == "a sessao usa Wayland" and caplog.text.count("Wayland") == 1


# ---------------------------------------------------------------- sistema

def test_firewall_rules_are_valid():
    rules = linux.nft_rules("192.168.25.200", [8554, 80])
    assert "tcp dport { 80, 8554 } ip saddr != 192.168.25.200 drop" in rules
    if shutil.which("nft") and os.geteuid() == 0:
        for text in (rules, linux.nft_rules("", [80])):
            r = subprocess.run(["nft", "-c", "-f", "-"], input=text, capture_output=True, text=True)
            if "not permitted" in r.stderr or "not supported" in r.stderr:
                pytest.skip(r.stderr)
            assert r.returncode == 0, r.stderr


@pytest.mark.parametrize("text", ["[daemon]\n#WaylandEnable=false\nAutomaticLogin=ana\n\n[security]\n",
                                  "[daemon]\nWaylandEnable=true\n", "", "[security]\nx=1\n"])
def test_gdm_change_is_undone_on_removal(text):
    changed = linux.gdm_without_wayland(text)
    active = [ln for ln in changed.splitlines() if ln.startswith("WaylandEnable")]
    assert active == ["WaylandEnable=false"]
    import configparser
    cp = configparser.ConfigParser(strict=False)
    cp.read_string(changed)
    assert cp["daemon"]["WaylandEnable"] == "false"
    assert linux.gdm_restored(changed).replace("[daemon]\n", "").strip() == text.replace("[daemon]\n", "").strip()


def test_password_is_encrypted_and_tied_to_this_machine(tmp_path, monkeypatch):
    pytest.importorskip("cryptography")
    monkeypatch.setenv("SCREENCAM_SYSTEM", "1")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(dpapi, "KEY_FILE", tmp_path / "secret.key")
    monkeypatch.setattr(dpapi, "MACHINE_ID", tmp_path / "id")
    (tmp_path / "id").write_text("maquina-a\n")
    ini = tmp_path / "config.ini"
    ini.write_text("[auth]\nusername = vto\npassword = Segredo_123\n")
    assert protect_config_file(ini)
    assert "Segredo_123" not in ini.read_text() and load_config(ini).auth.password == "Segredo_123"
    assert (tmp_path / "secret.key").stat().st_mode & 0o777 == 0o600 == ini.stat().st_mode & 0o777
    (tmp_path / "id").write_text("maquina-b\n")
    assert load_config(ini).auth.password == ""


def test_package_template_is_valid():
    cfg = load_config(Path(__file__).resolve().parents[1] / "installer/linux/config.template.ini")
    assert (cfg.auth.password, cfg.network.onvif_port, cfg.video.codec, cfg.network.nvr_ip) == ("", 80, "h265", "")


def test_capture_follows_a_resolution_change(screen, monkeypatch):
    """O x11grab nao acompanha a mudanca: sem reiniciar, a imagem sairia cortada ou pararia."""
    need("xrandr")
    from screencam import streamer
    real = streamer.build_ffmpeg_cmd

    def to_null(*a):
        cmd = real(*a)
        return cmd[:cmd.index("rtsp") - 1] + ["-f", "null", "-"]
    monkeypatch.setattr(streamer, "build_ffmpeg_cmd", to_null)
    cfg = Config()
    cfg.audio.enabled, cfg.video.encoder, cfg.video.codec = False, "cpu", "h264"
    p = streamer.FFmpegPublisher(cfg)
    p._encoder_resolved = True

    def wait(cond):
        end = time.monotonic() + 20
        while time.monotonic() < end and not cond():
            time.sleep(0.1)
        return cond()
    p.start()
    try:
        assert wait(lambda: p.state == "transmitindo") and p.geometry.src_w == 1280
        out = subprocess.run(["xrandr"], capture_output=True, text=True, check=True).stdout
        output = next(ln.split()[0] for ln in out.splitlines() if " connected" in ln)
        subprocess.run(["xrandr", "--newmode", "800x600", "40", "800", "840", "968", "1056", "600", "601", "605",
                        "628"], check=True)
        subprocess.run(["xrandr", "--addmode", output, "800x600"], check=True)
        for size in ("800x600", "1280x720"):  # menor e de volta a maior
            subprocess.run(["xrandr", "--output", output, "--mode", size], check=True)
            assert wait(lambda: p.geometry.src_w == int(size.split("x")[0]) and p.state == "transmitindo"), p.info()
        assert p.changes == []  # nao perdeu qualidade por causa disso
    finally:
        p.shutdown()
