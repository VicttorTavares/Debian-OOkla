"""Captura da tela: recuperação automática, motivo real da falha e troca de codec no cadastro."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import zipfile
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
sys.path.insert(0, os.path.dirname(__file__))

from screencam import control, setup, streamer  # noqa: E402
from screencam.config import Config  # noqa: E402
from screencam.sessions import SessionInfo, SessionManager  # noqa: E402
from test_auth_nvr import FakeHik  # noqa: E402

# imita o FFmpeg: falha conforme as opcoes recebidas; senao, informa quadros
FAKE = """
import sys, time
a = " ".join(sys.argv[1:])
for word, msg in RULES:
    if word in a:
        if msg == "TRAVA":
            time.sleep(60)
        print("Fontconfig error: Cannot load default config file", file=sys.stderr)
        print(msg, file=sys.stderr)
        sys.exit(1)
n = 0
while True:
    n += 15
    print("frame=" + str(n), flush=True)
    time.sleep(0.1)
"""


@pytest.fixture()
def publisher(tmp_path, monkeypatch):
    monkeypatch.setattr("screencam.winapi.IS_LINUX", False)  # as falhas simuladas sao as do Windows
    made = []

    def make(rules, **video):
        script = tmp_path / "fake.py"
        script.write_text("RULES = " + repr(rules) + FAKE, encoding="utf-8")
        cfg = Config()
        cfg.audio.enabled = False
        for k, v in {"encoder": "qsv", "codec": "h265", "monitor": "all", **video}.items():
            setattr(cfg.video, k, v)
        real = streamer.build_ffmpeg_cmd
        monkeypatch.setattr(streamer, "find_binary", lambda n: sys.executable)
        monkeypatch.setattr(streamer, "build_ffmpeg_cmd",
                            lambda *a: [sys.executable, str(script), *real(*a)[1:]])
        p = streamer.FFmpegPublisher(cfg)
        p._encoder_resolved = True
        made.append(p)
        p.start()
        return p
    yield make
    for p in made:
        p.shutdown()


def wait_for(cond, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_gpu_failure_falls_back_to_cpu(publisher):
    p = publisher([("hevc_qsv", "[hevc_qsv @ 0x1f] Error initializing the encoder: unsupported (-3)")])
    assert wait_for(lambda: p.state == "transmitindo"), p.info()
    assert (p.cfg.video.codec, p.cfg.video.encoder) == ("h265", "cpu")
    assert p.cfg.video.overlay and p.changes == ["a CPU no lugar da placa de video"]


def test_each_failure_changes_only_what_failed(publisher):
    p = publisher([("drawtext", "[Parsed_drawtext_0 @ 0x1] Cannot find a valid font"),
                   ("-video_size", "Capture area (0,0),(3286,1080) extends outside window area (0,0),(3000,1080)"),
                   ("libx265", "[libx265 @ 0x2] Cannot open libx265 encoder.")], encoder="cpu")
    assert wait_for(lambda: p.state == "transmitindo"), p.info()
    assert p.cfg.video.codec == "h264" and p._whole and not p.cfg.video.overlay


def test_hung_capture_is_detected(publisher, monkeypatch):
    monkeypatch.setattr(streamer, "STALL_SECONDS", 1.5)
    p = publisher([("hevc_qsv", "TRAVA")])
    assert wait_for(lambda: p.state == "falhou") and "nao gerou imagem" in p.detail
    assert wait_for(lambda: p.state == "transmitindo") and p.cfg.video.encoder == "cpu"


@pytest.mark.parametrize("msg,expected", [
    ("Connection to tcp://127.0.0.1:554 failed: Error number -138 occurred", "servidor de video"),
    ("[gdigrab @ 0x1] Failed to capture image (error 5)", "tela bloqueada")])
def test_temporary_problems_do_not_reduce_quality(publisher, msg, expected):
    p = publisher([("gdigrab", msg)])
    assert wait_for(lambda: p.state == "falhou") and expected in p.detail
    time.sleep(2.5)
    assert p.changes == [] and p.cfg.video.encoder == "qsv"


def test_all_attempts_failed_restores_the_original(publisher):
    p = publisher([])
    p.shutdown()
    p.cfg.audio.enabled, p._original = True, (True, "h265", "qsv", True)
    n = 0
    while p._next_change(""):
        n += 1
    assert n == 5 and (p.cfg.video.codec, p.cfg.video.encoder, p.cfg.video.overlay, p.cfg.audio.enabled) \
        == ("h265", "qsv", True, True)


def test_agent_reports_video_even_with_a_proxy_configured(monkeypatch):
    for k in ("http_proxy", "HTTP_PROXY"):
        monkeypatch.setenv(k, "http://127.0.0.1:9")
    for k in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(k, raising=False)
    got = []
    srv = control.ControlServer(0, "t", control.ActivityAggregator(lambda a: None), on_video=got.append)
    srv.start()
    try:
        c = control.ControlClient(f"http://127.0.0.1:{srv.port}", "t", "2")
        c.video_fn = lambda: {"state": "transmitindo"}
        assert c.report_activity(True) and got == [{"state": "transmitindo"}]
    finally:
        srv.stop()


def test_session_manager_says_why_there_is_no_capture():
    notes = []

    class Dead:
        exit_code = 0xC0000005

        def is_alive(self):
            return False

        def terminate(self):
            pass

    class Backend:
        sessions = []

        def list_sessions(self):
            return self.sessions

        def launch_agent(self, sid):
            return Dead()
    b, clock = Backend(), [0.0]
    m = SessionManager(b, clock=lambda: clock[0], note=notes.append)
    m.reconcile()
    assert "nenhum usuario conectado" in notes[-1]
    b.sessions = [SessionInfo(1, "ana", True, True)]
    for _ in range(4):
        m.reconcile()
        clock[0] += 20
    assert "0xC0000005" in notes[-1] and m.failures(1) >= 2  # proximo inicio em modo seguro


class OnlyH264(FakeHik):
    """Gravador antigo: entra por ONVIF, mas so abre o video em H.264."""

    def _reply(self, code, body, extra=()):
        if "<online>" in body and self.server.codec() != "h264":
            body = body.replace("<online>true", "<online>false").replace(">connect<", ">ipcStreamFail<")
        super()._reply(code, body, extra)


@pytest.mark.parametrize("works", [True, False])
def test_register_switches_to_h264_only_if_it_helps(monkeypatch, works):
    s = {"nvr_ip": "127.0.0.1", "onvif_port": 80, "rtsp_port": 554, "username": "vto",
         "password": "Teste12345", "codec": "h265"}
    monkeypatch.setattr(setup, "current_settings", lambda: dict(s))
    monkeypatch.setattr(setup, "apply_settings", lambda new, step=None: s.update(new))
    monkeypatch.setattr(setup, "camera_address", lambda ip: ("192.168.25.77", 80))
    monkeypatch.setattr(setup, "read_runtime", lambda n: {"state": "transmitindo", "codec": s["codec"]})
    monkeypatch.setattr(setup, "test_camera", lambda *a: [setup.Item(setup.OK, "Video", "ok")])
    srv = ThreadingHTTPServer(("127.0.0.1", 0), OnlyH264)
    srv.extra, srv.chans, srv.writes, srv.logins = 'qop="auth"', {1: "192.168.25.50"}, [], 0
    srv.codec = (lambda: s["codec"]) if works else (lambda: "nenhum")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    said = []
    try:
        ok = setup.register_on_nvr("127.0.0.1", srv.server_port, "admin", "NvrSenha99",
                                   lambda t, tag="": said.append(t), wait=0)
    finally:
        srv.shutdown()
    assert ok is works and s["codec"] == ("h264" if works else "h265")
    assert any("ipcStreamFail" in t for t in said)


def test_report_has_no_passwords(tmp_path, monkeypatch):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "service.log").write_text("linha", encoding="utf-8")
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime" / "video.json").write_text(json.dumps({"state": "falhou"}), encoding="utf-8")
    ini = tmp_path / "config.ini"
    ini.write_text("[auth]\nusername = vto\npassword = SegredoX123\n[video]\nfps = 15\n", encoding="utf-8")
    monkeypatch.setattr(setup, "program_data_dir", lambda: tmp_path)
    monkeypatch.setattr(setup, "default_config_path", lambda: ini)
    monkeypatch.setattr(setup, "_capture_tests", lambda: "ok")
    out = setup.make_report(tmp_path)
    with zipfile.ZipFile(out) as z:
        text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist())
        assert {"service.log", "video.json", "diagnostico.txt", "teste-captura.txt"} <= set(z.namelist())
    assert "SegredoX123" not in text and "fps = 15" in text


def test_audio_never_falls_behind_the_clock():
    """Audio atrasado fazia o FFmpeg segurar o video e a imagem congelar depois de alguns minutos."""
    from screencam.audio import BLOCK, SAMPLE_RATE, AudioMixer
    sent, slow = [0], [True]

    def sink(data):
        sent[0] += len(data) // 4
        if slow[0]:
            slow[0] = False
            time.sleep(1.2)  # PC engasgado
    m = AudioMixer(False, False, sources=[])
    m.start()
    t = time.monotonic()
    m.set_sink(sink)
    time.sleep(2)
    lag = (time.monotonic() - t) - sent[0] / SAMPLE_RATE
    m.stop()
    assert abs(lag) < 0.15 + BLOCK / SAMPLE_RATE, f"atraso de {lag:.2f}s"


def test_stopping_does_not_hang_when_ffmpeg_stopped_reading_audio(tmp_path, monkeypatch):
    """O agente dizia "encerrando" e ficava vivo: o mixer estava preso escrevendo no FFmpeg."""
    import subprocess
    from screencam.audio import AudioMixer
    cfg = Config()
    mixer = AudioMixer(False, False, sources=[])
    p = streamer.FFmpegPublisher(cfg, mixer)
    monkeypatch.setattr(p, "_spawn", lambda: subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE))
    mixer.start()
    p.start()
    time.sleep(3)  # o canal (64 KB) enche em menos de 1 s de audio
    t = threading.Thread(target=p.shutdown, daemon=True)
    t.start()
    t.join(10)
    mixer.stop()
    assert not t.is_alive()


def test_event_log_refusal_does_not_stop_the_service():
    from screencam.service import _event_log

    def refuse(_text):
        raise OSError(5, "Access is denied")
    _event_log(refuse, "iniciado")
