"""Caminho de autenticação NVR -> câmera, e cadastro da câmera no gravador (ISAPI simulado)."""
from __future__ import annotations

import hashlib
import http.client
import os
import re
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from screencam import nvrcheck, streamer  # noqa: E402
from screencam.config import Config, credential_error, load_config, update_config  # noqa: E402
from screencam.control import ActivityAggregator, ControlServer  # noqa: E402
from screencam.hikvision import CHANNELS, HikvisionNvr, NvrError  # noqa: E402
from screencam.netutil import udp_pair  # noqa: E402
from screencam.onvif.access import AccessLog, video_allowed  # noqa: E402
from screencam.onvif.events import EventBroker  # noqa: E402
from screencam.onvif.server import VS, VSC, OnvifContext, OnvifServer  # noqa: E402

PW = "Teste12345"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def cam():
    cfg = Config()
    cfg.auth.password = PW
    cfg.network.bind_ip, cfg.network.onvif_port, cfg.network.rtsp_port = "127.0.0.1", free_port(), free_port()
    geo = streamer.VideoGeometry(0, 0, 1920, 1080, 1920, 1080)
    ctx = OnvifContext(cfg, lambda: geo, lambda: b"", EventBroker(VS, VSC), AccessLog())
    srv = OnvifServer(ctx)
    srv.add_port(free_port())
    srv.start()
    yield srv
    srv.stop()


INFO = '<GetDeviceInformation xmlns="http://www.onvif.org/ver10/device/wsdl"/>'
DEV = "/onvif/device_service"


def test_login_works_on_every_port_and_urls_follow_the_port(cam):
    assert len(cam.ports) == 2
    for port in cam.ports:
        assert nvrcheck.soap("127.0.0.1", port, DEV, INFO, "admin", PW)[0] == 200
        _, caps = nvrcheck.soap("127.0.0.1", port, DEV,
                                '<GetCapabilities xmlns="http://www.onvif.org/ver10/device/wsdl"/>')
        assert f"http://127.0.0.1:{port}/onvif/media_service" in caps


def test_refusals_explain_why(cam):
    p = cam.port
    assert nvrcheck.soap("127.0.0.1", p, DEV, INFO, "admin", "outraSenha1")[0] == 400
    assert nvrcheck.soap("127.0.0.1", p, DEV, INFO, "root", PW)[0] == 400
    reasons = [e["reason"] for e in cam.ctx.access.entries() if not e["ok"]]
    assert any("senha incorreta" in r for r in reasons) and any("usuario 'root'" in r for r in reasons)
    assert PW not in str(cam.ctx.access.entries()) and "outraSenha1" not in str(cam.ctx.access.entries())


def test_missing_password_never_grants_access(cam):
    """Senha que nao pode ser decifrada vira vazia: login com senha vazia NAO pode ser aceito."""
    cam.ctx.cfg.auth.password = ""
    assert nvrcheck.soap("127.0.0.1", cam.port, DEV, INFO, "admin", "")[0] == 400
    cam.ctx.access.logged_in("192.168.25.200")
    assert not video_allowed(cam.ctx.cfg, cam.ctx.access, {"ip": "192.168.25.200", "action": "read"})


def test_non_ascii_password_is_refused_not_an_error(cam):
    assert nvrcheck.soap("127.0.0.1", cam.port, DEV, INFO, "admin", "senhação12")[0] == 400


def test_http_digest_login_for_soap(cam):
    env = f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>{INFO}</s:Body></s:Envelope>'

    def call(auth=None):
        c = http.client.HTTPConnection("127.0.0.1", cam.port, timeout=5)
        c.request("POST", DEV, env, {"Authorization": auth} if auth else {})
        r = c.getresponse()
        r.read()
        return r
    r = call()
    assert r.status == 401
    ch = r.headers["WWW-Authenticate"]
    assert call(nvrcheck.digest_header(ch, "POST", DEV, "admin", PW)).status == 200
    assert call(nvrcheck.digest_header(ch, "POST", DEV, "admin", "errada1234")).status == 401


def test_chunked_request_body(cam):
    env = (f'<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"><s:Body>'
           '<GetSystemDateAndTime xmlns="http://www.onvif.org/ver10/device/wsdl"/></s:Body></s:Envelope>').encode()
    c = http.client.HTTPConnection("127.0.0.1", cam.port, timeout=5)
    c.request("POST", DEV, iter([env[:40], env[40:]]), encode_chunked=True, headers={"Transfer-Encoding": "chunked"})
    r = c.getresponse()
    assert r.status == 200 and b"UTCDateTime" in r.read()


def test_rtp_port_is_always_even():
    """O MediaMTX recusa RTP em porta impar: a alternativa 8555 (+2446 = 11001) derrubava o video."""
    for start in (11000, 11001):
        rtp, rtcp = udp_pair(start)
        assert rtp % 2 == 0 and rtcp == rtp + 1
    cfg = Config()
    cfg.auth.password, cfg.network.rtsp_port = PW, 8555
    assert int(re.search(r"rtpAddress: :(\d+)", streamer.build_mediamtx_config(cfg, "http://x"))[1]) % 2 == 0


@pytest.mark.parametrize("pw,ok", [("1234567890", True), ("Abc_123-@!x", True), ("curta", False),
                                   ("com espaco1", False), ("acentuação1", False), ("percent%123", False),
                                   ("barra/12345", False), ("ponto;12345", False), ("x" * 17, False)])
def test_credential_rules(pw, ok):
    assert (credential_error("admin", pw) == "") is ok


def test_update_config_keeps_comments_and_other_values(tmp_path):
    p = tmp_path / "config.ini"
    p.write_text("; topo\n[auth]\n; dica\nusername = admin\npassword = velha12345\n\n[video]\nfps = 7\n", "utf-8")
    update_config({("auth", "password"): "Nova_12345", ("network", "nvr_ip"): "192.168.25.200",
                   ("video", "codec"): "h264"}, p)
    text = p.read_text("utf-8")
    assert "; topo" in text and "; dica" in text and "velha12345" not in text
    cfg = load_config(p)
    assert (cfg.auth.password, cfg.network.nvr_ip, cfg.video.codec, cfg.video.fps) == \
        ("Nova_12345", "192.168.25.200", "h264", 7)


# ---------------------------------------------------------------- NVR Hikvision simulado

class FakeHik(BaseHTTPRequestHandler):
    NS = 'xmlns="http://www.hikvision.com/ver20/XMLSchema"'

    def log_message(self, *a):
        pass

    def _reply(self, code, body, extra=()):
        data = body.encode()
        self.send_response(code)
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _serve(self):
        srv = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        hdr = self.headers.get("Authorization")
        if not hdr:
            return self._reply(401, "", [("WWW-Authenticate", f'Digest realm="DS-7608", nonce="n1", {srv.extra}')])
        d = dict(re.findall(r'(\w+)="?([^",]+)', hdr))
        fn = hashlib.sha256 if "SHA-256" in srv.extra else hashlib.md5
        h = lambda t: fn(t.encode()).hexdigest()  # noqa: E731
        mid = f'n1:{d["nc"]}:{d["cnonce"]}:auth' if "qop" in d else "n1"
        good = h(f'{h("admin:DS-7608:NvrSenha99")}:{mid}:{h(self.command + ":" + self.path)}')
        srv.logins += 1
        if d["response"] != good:
            return self._reply(401, f"<userCheck {self.NS}><statusValue>401</statusValue>"
                                    "<lockStatus>unlock</lockStatus><retryLoginTime>4</retryLoginTime></userCheck>")
        if self.path.endswith("deviceInfo"):
            return self._reply(200, f"<DeviceInfo {self.NS}><model>DS-7608NI</model>"
                                    "<firmwareVersion>V4.1</firmwareVersion></DeviceInfo>")
        if self.path.endswith("/status"):
            return self._reply(200, f"<InputProxyChannelStatus {self.NS}><id>2</id><online>true</online>"
                                    "<chanDetectResult>connect</chanDetectResult></InputProxyChannelStatus>")
        if self.command in ("POST", "PUT"):
            srv.writes.append((self.command, self.path, body))
            cid, ip = re.search(r"<id>(\d+)", body)[1], re.search(r"<ipAddress>([^<]+)", body)[1]
            srv.chans[int(cid)] = ip
            return self._reply(200, f"<ResponseStatus {self.NS}><statusCode>1</statusCode></ResponseStatus>")
        items = "".join(f"<InputProxyChannel><id>{i}</id><name>c</name><sourceInputPortDescriptor>"
                        f"<ipAddress>{ip}</ipAddress></sourceInputPortDescriptor></InputProxyChannel>"
                        for i, ip in sorted(srv.chans.items()))
        self._reply(200, f"<InputProxyChannelList {self.NS}>{items}</InputProxyChannelList>")

    do_GET = do_POST = do_PUT = _serve


@pytest.fixture(params=['qop="auth"', 'qop="auth", algorithm=SHA-256', "stale=false"])
def hik(request):
    s = ThreadingHTTPServer(("127.0.0.1", 0), FakeHik)
    s.extra, s.chans, s.writes, s.logins = request.param, {1: "192.168.25.50"}, [], 0
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s
    s.shutdown()


def test_register_adds_once_then_updates(hik):
    nvr = HikvisionNvr("127.0.0.1", hik.server_port, "admin", "NvrSenha99")
    assert "DS-7608NI" in nvr.info()
    assert nvr.register("192.168.25.197", 80, "admin", "a&b<c>d1234", "ScreenCam-PC") == (2, True)
    assert nvr.register("192.168.25.197", 8000, "admin", PW, "ScreenCam-PC") == (2, False)  # sem duplicar
    assert [w[0] for w in hik.writes] == ["POST", "PUT"] and hik.writes[1][1] == f"{CHANNELS}/2"
    assert "<managePortNo>80<" in hik.writes[0][2] and "a&amp;b&lt;c&gt;d1234" in hik.writes[0][2]
    assert hik.chans[1] == "192.168.25.50"  # a camera que ja existia nao foi tocada
    assert nvr.status(2) == (True, "connect")


def test_wrong_nvr_password_is_tried_only_once(hik):
    with pytest.raises(NvrError, match="GRAVADOR incorretos.*restam 4"):
        HikvisionNvr("127.0.0.1", hik.server_port, "admin", "errada").info()
    assert hik.logins == 1


# ---------------------------------------------------------------- MediaMTX real (CI)

@pytest.fixture()
def video(cam, tmp_path, monkeypatch):
    """Sobe o MediaMTX real e publica um video de teste."""
    try:
        streamer.find_binary("mediamtx")
        ffmpeg = streamer.find_binary("ffmpeg")
    except FileNotFoundError:
        if os.environ.get("REQUIRE_MEDIAMTX"):
            raise
        pytest.skip("mediamtx/ffmpeg ausentes")
    cfg = cam.ctx.cfg
    cfg.network.nvr_ip = "192.168.26.200"  # IP errado de proposito: nao pode virar erro de senha
    # publicacao so por 127.0.0.1; o "NVR" le por outro IP local, como na rede real
    cfg.network.bind_ip = "0.0.0.0"
    monkeypatch.setattr(streamer, "user_runtime_dir", lambda: tmp_path)
    ctl = ControlServer(0, "t", ActivityAggregator(lambda a: None),
                        video_auth=lambda r: video_allowed(cfg, cam.ctx.access, r))
    ctl.start()
    m = streamer.MediaMTX(cfg, cam.ctx.access, ctl.video_auth_url)
    m.start()
    for _ in range(50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", cfg.network.rtsp_port)) == 0:
                break
        time.sleep(0.2)
    else:
        pytest.fail(f"MediaMTX nao abriu a porta RTSP: {m.last_error}")
    pub = subprocess.Popen([ffmpeg, "-v", "error", "-re", "-f", "lavfi", "-i", "testsrc=s=320x240:r=10",
                            "-c:v", "libx264", "-preset", "ultrafast", "-g", "10", "-f", "rtsp",
                            "-rtsp_transport", "tcp", f"rtsp://127.0.0.1:{cfg.network.rtsp_port}/screen"])
    yield cam
    pub.kill()
    pub.wait()
    m.shutdown()
    ctl.stop()


def lan_ip() -> str:
    from screencam.onvif.discovery import local_ip_for
    return local_ip_for("8.8.8.8")


def test_real_rtsp_login(video):
    port = video.ctx.cfg.network.rtsp_port
    url = f"rtsp://{lan_ip()}:{port}/screen"
    for _ in range(40):
        st, sdp, asked = nvrcheck.rtsp_describe(url, "admin", PW)
        if st == 200:
            break
        time.sleep(0.5)
    assert (st, asked) == (200, True) and "m=video" in sdp
    assert nvrcheck.rtsp_describe(url, "admin", "senhaErrada1")[0] == 401
    assert nvrcheck.rtsp_play(url, "admin", "senhaErrada1") == ("DESCRIBE", 401)
    assert nvrcheck.rtsp_play(url, "admin", PW) == ("", 200)
    # cliente RTSP independente (ffmpeg) lendo o video com login
    r = subprocess.run([streamer.find_binary("ffmpeg"), "-v", "error", "-rtsp_transport", "tcp", "-i",
                        url.replace("rtsp://", f"rtsp://admin:{PW}@"), "-frames:v", "3", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=40)
    assert r.returncode == 0, r.stderr
    time.sleep(1)
    log = video.ctx.access.entries()
    assert any(e["service"] == "VIDEO" and e["ok"] for e in log), log
    assert any(e["service"] == "VIDEO" and "senha incorreta" in e["reason"] for e in log), log


def test_agent_accepts_token_starting_with_dash(tmp_path, capsys):
    """Token "-abc" fazia o agente sair com erro de argumento: login ok no NVR, mas sem video."""
    from pathlib import Path
    from screencam.agent import run_agent
    from screencam.service import agent_args
    # passa pela leitura dos argumentos e para no payload inexistente (codigo 2, sem mensagem de uso)
    assert run_agent(agent_args("http://127.0.0.1:1", "-abc", 2, Path(tmp_path / "nao-existe.json"))) == 2
    assert "expected one argument" not in capsys.readouterr().err


def test_configure_reads_password_with_powershell_bom(tmp_path, monkeypatch):
    import io
    import types
    from screencam import __main__ as cli, setup
    got = {}
    monkeypatch.setattr(setup, "current_settings", lambda: {"nvr_ip": "", "onvif_port": 80, "rtsp_port": 8554,
                                                            "username": "admin", "password": "x", "codec": "h265"})
    monkeypatch.setattr(setup, "apply_settings", got.update)
    monkeypatch.setattr(setup, "test_camera", lambda *a: [])
    stdin = types.SimpleNamespace(buffer=io.BytesIO(b"\xef\xbb\xbfNovaSenha_99\r\n"))
    monkeypatch.setattr(sys, "stdin", stdin)
    assert cli.main(["configure", "--password-stdin", "--port", "8000"]) == 0
    assert (got["password"], got["onvif_port"]) == ("NovaSenha_99", 8000)


def test_old_hikvision_that_signs_setup_with_another_address(video, caplog):
    """Caso real (DS-7108NI-Q1/M V3.4.96): DESCRIBE aceito e SETUP recusado com a senha certa."""
    import logging
    caplog.set_level(logging.INFO)
    ip, port = lan_ip(), video.ctx.cfg.network.rtsp_port
    url = f"rtsp://{ip}:{port}/screen"

    def old_nvr(uri):
        """Assina tudo com ``uri``, usando digest mesmo que o servidor so ofereca basic."""
        sign = lambda m: nvrcheck.digest_header('Digest realm="x", nonce="y"', m, uri, "admin", PW)  # noqa: E731
        with socket.create_connection((ip, port), timeout=8) as s:
            nvrcheck._rtsp_request(s, "OPTIONS", url, 1)
            st, _, sdp = nvrcheck._rtsp_request(s, "DESCRIBE", url, 2, sign("DESCRIBE"))
            if st != 200:
                return st
            track = re.search(r"m=video.*?a=control:(\S+)", sdp, re.S)[1]
            track = track if track.startswith("rtsp") else f"{url}/{track}"
            return nvrcheck._rtsp_request(s, "SETUP", track, 3, sign("SETUP"),
                                          "Transport: RTP/AVP/TCP;unicast;interleaved=0-1\r\n")[0]

    for _ in range(40):
        if nvrcheck.rtsp_describe(url, "admin", PW)[0] == 200:
            break
        time.sleep(0.5)
    uris = (url, f"rtsp://{ip}/screen", "/screen/outra", f"rtsp://{ip}:{port}/")
    assert old_nvr(uris[0]) == 401  # antes do login ONVIF continua bloqueado
    video.ctx.access.logged_in(ip)
    assert [old_nvr(u) for u in uris] == [200] * 4
    assert nvrcheck.rtsp_play(url, "admin", "senhaErrada1")[1] in (200, 401)
    time.sleep(1)
    assert "SETUP" in caplog.text and "-> 200 OK" in caplog.text, caplog.text[-3000:]
    assert PW not in caplog.text and "YWRtaW46" not in caplog.text  # nem a senha, nem ela em base64


def test_video_access_rules():
    cfg, log = Config(), AccessLog()
    cfg.auth.username, cfg.auth.password = "vto", PW
    nvr, other = "192.168.25.200", "192.168.25.9"

    def ask(ip, action="read", user="", password=""):
        return video_allowed(cfg, log, {"ip": ip, "action": action, "user": user, "password": password})
    log.logged_in(nvr)
    assert ask(nvr) and ask(nvr, user="vto")               # ja provou a senha por ONVIF
    assert not ask(other) and not ask(other, user="vto")   # outro IP nao aproveita o login
    assert ask(other, user="vto", password=PW) and not ask(other, user="vto", password="errada1234")
    assert not ask(nvr, "publish") and ask("127.0.0.1", "publish") and not ask("127.0.0.1", "api")


def test_onvif_login_opens_the_video_only_when_password_is_right(cam):
    nvrcheck.soap("127.0.0.1", cam.port, DEV, INFO, "admin", "errada12345")
    nvrcheck.soap("127.0.0.1", cam.port, DEV, '<GetSystemDateAndTime xmlns="http://www.onvif.org/ver10/device/wsdl"/>')
    assert not cam.ctx.access.has_login("127.0.0.1")
    nvrcheck.soap("127.0.0.1", cam.port, DEV, INFO, "admin", PW)
    assert cam.ctx.access.has_login("127.0.0.1")
