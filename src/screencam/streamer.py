"""Gerencia os processos externos: MediaMTX (servidor RTSP) e FFmpeg (captura + encode)."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from . import winapi
from .config import Config, user_runtime_dir
from .netutil import udp_pair
from .encoders import encoder_args, resolve_encoder

log = logging.getLogger(__name__)

STREAM_PATH = "screen"


def find_binary(name: str) -> str:
    exe = name + (".exe" if sys.platform == "win32" else "")
    candidates = []
    if getattr(sys, "frozen", False):
        base = Path(sys.executable).resolve().parent
        candidates += [base / exe, base / "bin" / exe]
    root = Path(__file__).resolve().parents[2]
    candidates += [root / "vendor" / exe, root / "bin" / exe]
    for c in candidates:
        if c.exists():
            return str(c)
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"{exe} nao encontrado (procurado em {', '.join(map(str, candidates))} e no PATH)")


@dataclass
class VideoGeometry:
    src_x: int
    src_y: int
    src_w: int
    src_h: int
    out_w: int
    out_h: int
    whole: bool = False  # captura a area de trabalho inteira, com o tamanho medido pelo proprio FFmpeg


def _font_option(font: str) -> str:
    """No Windows aponta o arquivo da fonte: a busca por nome (fontconfig) nao tem configuracao la e pode
    varrer todas as fontes do PC antes do primeiro quadro."""
    if not winapi.IS_WINDOWS:
        return f"font='{font}'"
    fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in (font, "arial", "segoeui", "tahoma"):
        f = fonts / f"{name}.ttf"
        if f.exists():
            return "fontfile='" + f.as_posix().replace(":", "\\:") + "'"
    return f"font='{font}'"


def compute_geometry(cfg: Config) -> VideoGeometry:
    if cfg.video.source == "test":
        r = winapi.Rect(0, 0, 1920, 1080)
    else:
        try:
            r = winapi.capture_rect(cfg.video.monitor)
        except Exception:  # sem sessao interativa (ex.: servico na sessao 0)
            r = winapi.Rect(0, 0, 0, 0)
    # O servico roda na sessao 0, que nao tem monitor: o Windows devolve 0x0.
    # Usa um tamanho padrao (o agente de captura define o real na sessao do usuario).
    if r.width < 16 or r.height < 16:
        r = winapi.Rect(0, 0, 1920, 1080)
    w, h = r.width - r.width % 2, r.height - r.height % 2
    f = min(1.0, cfg.video.max_width / w, cfg.video.max_height / h)
    ow = int(w * f) // 2 * 2
    oh = int(h * f) // 2 * 2
    return VideoGeometry(r.left, r.top, w, h, ow, oh)


def _sanitize_overlay(text: str) -> str:
    # remove caracteres com significado especial no filtro drawtext
    return re.sub(r"[\\':%,;\[\]=]", "", text)


def build_ffmpeg_cmd(cfg: Config, geo: VideoGeometry, rtsp_url: str, ffmpeg: str = "ffmpeg") -> list[str]:
    v, a = cfg.video, cfg.audio
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats"]

    # ---- entrada de vídeo
    if v.source == "test":
        cmd += ["-re", "-f", "lavfi", "-i",
                f"testsrc2=size={geo.src_w}x{geo.src_h}:rate={v.fps}"]
    elif winapi.IS_LINUX:
        cmd += ["-f", "x11grab", "-framerate", str(v.fps), "-draw_mouse", "1" if v.draw_mouse else "0"]
        display = os.environ.get("DISPLAY", ":0")
        if geo.whole:
            cmd += ["-i", display]
        else:
            cmd += ["-video_size", f"{geo.src_w}x{geo.src_h}", "-i", f"{display}+{geo.src_x},{geo.src_y}"]
    else:
        # Sem -thread_queue_size: nas versoes novas do FFmpeg ele passou a ser opcao de SAIDA e
        # fazia o gdigrab falhar ("cannot be applied to input url desktop").
        cmd += ["-f", "gdigrab",
                "-framerate", str(v.fps),
                "-draw_mouse", "1" if v.draw_mouse else "0"]
        if not geo.whole:
            cmd += ["-offset_x", str(geo.src_x), "-offset_y", str(geo.src_y),
                    "-video_size", f"{geo.src_w}x{geo.src_h}"]
        cmd += ["-i", "desktop"]

    # ---- entrada de áudio (PCM vindo do mixer via stdin)
    if a.enabled:
        cmd += ["-f", "s16le", "-ar", "48000", *(("-ac", "2") if winapi.IS_LINUX else ("-ch_layout", "stereo")), "-i", "pipe:0"]

    # ---- filtros de vídeo
    filters = []
    if geo.whole or (geo.out_w, geo.out_h) != (geo.src_w, geo.src_h):
        filters.append(f"scale={geo.out_w}:{geo.out_h}:flags=bicubic")
    if v.overlay:
        label = _sanitize_overlay(cfg.overlay_text)
        size = max(14, geo.out_h // 40)
        filters.append(
            f"drawtext={_font_option(v.font)}:text='{label}  %{{localtime\\:%d/%m/%Y %H\\\\\\:%M\\\\\\:%S}}'"
            f":x=10:y=10:fontsize={size}:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=6"
        )
    filters.append("format=yuv420p")
    cmd += ["-map", "0:v"]
    if a.enabled:
        cmd += ["-map", "1:a"]
    cmd += ["-vf", ",".join(filters)]

    # ---- encoder de vídeo (H.265/H.264, GOP de 2 s para o NVR sincronizar rápido)
    cmd += encoder_args(cfg)

    # ---- encoder de áudio
    if a.enabled:
        if a.codec == "g711":
            cmd += ["-c:a", "pcm_mulaw", "-ar", "8000", "-ac", "1"]
        else:
            cmd += ["-c:a", "aac", "-b:a", f"{a.bitrate_kbps}k", "-ar", "48000", "-ac", "2"]

    cmd += ["-f", "rtsp", "-rtsp_transport", "tcp", rtsp_url]
    return cmd


def build_mediamtx_config(cfg: Config, auth_url: str) -> str:
    """Gera o mediamtx.yml (compatível com MediaMTX v1.21.x). Quem pode ler ou publicar é decidido
    pelo serviço em ``auth_url`` (onvif.access.video_allowed)."""
    n = cfg.network
    if cfg.auth.enabled and not cfg.auth.password:
        log.error("Senha da camera ausente: a leitura RTSP pela rede fica bloqueada ate configurar uma.")
    rtp, rtcp = udp_pair(min(n.rtsp_port + 2446, 65000), n.bind_ip)
    lines = [
        "logLevel: debug",  # mostra cada passo RTSP; _pipe_log aproveita so o resumo
        "logDestinations: [stdout]",
        "readTimeout: 10s",
        "writeTimeout: 10s",
        "authMethod: http",
        f"authHTTPAddress: {auth_url}",
        "api: false",
        "metrics: false",
        "pprof: false",
        "playback: false",
        "rtsp: true",
        "rtspTransports: [tcp, udp]",
        f"rtspAddress: {_listen(n.bind_ip, n.rtsp_port)}",
        f"rtpAddress: {_listen(n.bind_ip, rtp)}",
        f"rtcpAddress: {_listen(n.bind_ip, rtcp)}",
        "rtspAuthMethods: [basic]",
        "rtmp: false",
        "hls: false",
        "webrtc: false",
        "srt: false",
        "moq: false",
        "paths:",
        f"  {STREAM_PATH}:",
        "    source: publisher",
    ]
    return "\n".join(lines) + "\n"


def _listen(ip: str, port: int) -> str:
    return f"{'' if ip in ('0.0.0.0', '') else ip}:{port}"


class _ManagedProcess:
    """Mantém um processo externo vivo, reiniciando com backoff."""

    def __init__(self, name: str):
        self.name = name
        self.proc: subprocess.Popen | None = None
        self._want = False
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error = ""

    # sobrescrever
    def _spawn(self) -> subprocess.Popen:  # pragma: no cover
        raise NotImplementedError

    def _on_started(self, proc: subprocess.Popen) -> None:
        pass

    def _on_stopped(self) -> None:
        pass

    def _exited(self, code: int, lived: float) -> float | None:
        """Chamado quando o processo termina sozinho; pode devolver a espera ate o proximo inicio."""
        return None

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        self._want = True
        if not self._thread:
            self._thread = threading.Thread(target=self._supervise, name=f"sup-{self.name}", daemon=True)
            self._thread.start()

    def pause(self):
        """Para o processo mas mantém o supervisor (usado no modo on_activity)."""
        self._want = False
        self._kill()

    def shutdown(self):
        self._want = False
        self._stop.set()
        self._kill()

    def _kill(self):
        with self._lock:
            p, self.proc = self.proc, None
        if p and p.poll() is None:
            try:
                p.terminate()
                p.wait(timeout=5)
            except Exception:
                p.kill()
            # so depois: com o mixer preso escrevendo num FFmpeg parado, fechar antes travava para sempre
            if p.stdin:
                try:
                    p.stdin.close()
                except (OSError, ValueError):
                    pass
        if p:
            self._on_stopped()

    def _pipe_log(self, stream, level=logging.INFO):
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if line:
                self.last_error = line
                log.log(level, "[%s] %s", self.name, line)

    def _supervise(self):
        backoff = 1.0
        while not self._stop.is_set():
            if not self._want:
                self._stop.wait(0.2)
                continue
            try:
                proc = self._spawn()
            except Exception as exc:
                self.last_error = str(exc)
                log.error("Nao foi possivel iniciar %s: %s", self.name, exc)
                self._stop.wait(backoff)
                backoff = min(backoff * 2, 30)
                continue
            winapi.die_with_parent(proc)
            with self._lock:
                self.proc = proc
            err_thread = threading.Thread(target=self._pipe_log, args=(proc.stderr, logging.WARNING),
                                          daemon=True)
            err_thread.start()
            if proc.stdout:
                threading.Thread(target=self._pipe_log, args=(proc.stdout,), daemon=True).start()
            self._on_started(proc)
            started = time.monotonic()
            code = proc.wait()
            self._on_stopped()
            with self._lock:
                if self.proc is proc:
                    self.proc = None
            if self._stop.is_set() or not self._want:
                continue
            lived = time.monotonic() - started
            if lived > 30:
                backoff = 1.0
            err_thread.join(timeout=2)  # le as ultimas mensagens antes de decidir o que fazer
            wait = self._exited(code, lived)
            if wait is not None:
                self._stop.wait(wait)
                continue
            log.warning("%s terminou (codigo %s); reiniciando em %.0fs", self.name, code, backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 30)


_LOG_START = re.compile(r"\d{4}/\d\d/\d\d \d\d:\d\d:\d\d ")
_RTSP_REQUEST = re.compile(r"\[RTSP\] \[conn ((.+):\d+)\] \[c->s\] ([A-Z_]+) (rtsp\S*)")
_RTSP_RESPONSE = re.compile(r"\[RTSP\] \[conn (.+:\d+)\] \[s->c\] RTSP/1.0 (\d+ [^\r\n]*)")
_RTSP_CONN = re.compile(r"\[RTSP\] \[conn ([^\]]+):\d+\] closed: (.*)")
_RTSP_CREATED = re.compile(r"\[RTSP\] \[session (\w+)\] created by (.+):\d+")
_RTSP_READING = re.compile(r"\[RTSP\] \[session (\w+)\] is reading from path")


class MediaMTX(_ManagedProcess):
    def __init__(self, cfg: Config, access=None, auth_url: str = ""):
        super().__init__("mediamtx")
        self.cfg = cfg
        self.access = access
        self.auth_url = auth_url
        self._sessions: dict[str, str] = {}
        self._request: list[str] | None = None  # pedido RTSP em leitura: [ip, conexao, resumo]
        self._pending: dict[str, tuple[str, str]] = {}
        self._steps: set[str] = set()
        self.conf_path = user_runtime_dir() / "mediamtx.yml"

    def _pipe_log(self, stream, level=logging.INFO):
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if not line:
                continue
            self._track(line)
            # linhas DEB e suas continuacoes (sem data) podem conter credenciais: nunca vao para o log
            if not _LOG_START.match(line) or " DEB " in line:
                continue
            if " INF " in line and "[RTSP] [" in line:
                log.debug("[mediamtx] %s", line)
            else:
                self.last_error = line
                log.log(level, "[mediamtx] %s", line)

    def _trace(self, line: str) -> None:
        """Resume o diálogo RTSP com o NVR (passo, endereço, transporte e resposta), uma vez cada."""
        if m := _RTSP_REQUEST.search(line):
            self._request = [m[2].strip("[]"), m[1], f"{m[3]} {m[4]}"]
        elif _LOG_START.match(line):
            self._request = None
            if (m := _RTSP_RESPONSE.search(line)) and (req := self._pending.pop(m[1], None)):
                step = f"RTSP de {req[0]}: {req[1]} -> {m[2]}"
                if req[0] not in ("127.0.0.1", "::1") and step not in self._steps and len(self._steps) < 300:
                    self._steps.add(step)
                    log.info(step)
        elif self._request and line.lower().startswith(("transport:", "user-agent:")):
            self._request[2] += f" [{line[:120]}]"
        if self._request:
            if len(self._pending) > 200:
                self._pending.clear()
            self._pending[self._request[1]] = (self._request[0], self._request[2])

    def _track(self, line: str) -> None:
        """Converte o log do MediaMTX em registros de acesso (quem leu o vídeo ou foi recusado)."""
        self._trace(line)
        if not self.access:
            return
        if m := _RTSP_CREATED.search(line):
            if len(self._sessions) > 500:
                self._sessions.clear()
            self._sessions[m[1]] = m[2].strip("[]")
        elif m := _RTSP_READING.search(line):
            ip = self._sessions.get(m[1], "?")
            if ip not in ("127.0.0.1", "::1"):
                self.access.record(ip, "VIDEO", "RTSP", True, "recebendo video")
        elif m := _RTSP_CONN.search(line):
            ip, why = m[1].strip("[]"), m[2]
            if "no stream is available" in why or "no one is publishing" in why:
                self.access.record(ip, "VIDEO", "RTSP", False,
                                   "login correto, mas sem imagem neste PC (veja o motivo em Resultado)")

    def _spawn(self):
        self.conf_path.write_text(build_mediamtx_config(self.cfg, self.auth_url), encoding="utf-8")
        exe = find_binary("mediamtx")
        log.info("Iniciando MediaMTX (RTSP na porta %s)", self.cfg.network.rtsp_port)
        return subprocess.Popen(winapi.child_cmd([exe, str(self.conf_path)]), cwd=str(user_runtime_dir()),
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=winapi.no_window_flags())


STALL_SECONDS = 25.0
_NOISE = ("fontconfig", "not enough frames to estimate", "deprecated", "conversion failed", "task finished")
_NO_SERVER = ("connection refused", "error number -138", "error number -10061", "connection reset", "broken pipe",
              "401 unauthorized", "server returned 4")


class FFmpegPublisher(_ManagedProcess):
    """Captura a tela e publica. Se a captura falhar, troca sozinho o que costuma dar problema (carimbo,
    placa de video, area de captura, codec, audio) em vez de repetir o mesmo comando para sempre."""

    def __init__(self, cfg: Config, mixer=None, on_state=None):
        super().__init__("ffmpeg")
        self.cfg = cfg
        self.mixer = mixer
        self.on_state = on_state
        self.geometry = compute_geometry(cfg)
        self._encoder_resolved = False
        self._original = (cfg.video.overlay, cfg.video.codec, cfg.video.encoder, cfg.audio.enabled)
        self._whole = False
        self._errors: deque[str] = deque(maxlen=15)
        self._frames = 0
        self._last_frame = 0.0
        self._stalled = False
        self._resumed = self._resized = False
        self._progress = None
        self.state, self.detail = "iniciando", "a captura da tela esta iniciando"
        self.changes: list[str] = []

    def resolve_encoder(self) -> str:
        """Escolhe o encoder (GPU/CPU, H.265/H.264) uma única vez, antes de publicar."""
        name = resolve_encoder(self.cfg, find_binary("ffmpeg"))
        self._encoder_resolved = True
        return name

    @property
    def local_url(self) -> str:
        return f"rtsp://127.0.0.1:{self.cfg.network.rtsp_port}/{STREAM_PATH}"

    def info(self) -> dict:
        """Situação do vídeo, enviada ao serviço e mostrada na tela de configuração."""
        return {"state": self.state, "detail": self.detail, "codec": self.cfg.video.codec,
                "encoder": self.cfg.video.encoder, "changes": list(self.changes)}

    def _set_state(self, state: str, detail: str) -> None:
        if (state, detail) == (self.state, self.detail):
            return
        self.state, self.detail = state, detail
        log.log(logging.INFO if state == "transmitindo" else logging.WARNING, "Video: %s - %s", state, detail)
        if self.on_state:
            threading.Thread(target=self.on_state, daemon=True).start()

    def _spawn(self):
        self._errors.clear()
        self._frames, self._stalled, self._last_frame = 0, False, time.monotonic()
        if not self._encoder_resolved:
            self.resolve_encoder()
        self.geometry = compute_geometry(self.cfg)
        self.geometry.whole = self._whole
        cmd = build_ffmpeg_cmd(self.cfg, self.geometry, self.local_url, find_binary("ffmpeg"))
        at = cmd.index("-nostats") + 1
        cmd[at:at] = ["-progress", "pipe:1", "-stats_period", "1"]
        log.info("Iniciando FFmpeg: %s", " ".join(cmd))
        proc = subprocess.Popen(winapi.child_cmd(cmd), stdin=subprocess.PIPE if self.cfg.audio.enabled else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=winapi.no_window_flags())
        self._progress = proc.stdout
        return proc

    def _pipe_log(self, stream, level=logging.INFO):
        progress = stream is self._progress
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip()
            if not progress:
                if line:
                    self._errors.append(line)
                    self.last_error = line
                    log.log(level, "[ffmpeg] %s", line)
            elif line.startswith("frame=") and line[6:].strip().isdigit():
                n = int(line[6:])
                if n > self._frames:
                    self._frames, self._last_frame = n, time.monotonic()
                    self._set_state("transmitindo", "imagem sendo transmitida")

    def _on_started(self, proc):
        if self.mixer and proc.stdin:
            stdin = proc.stdin

            def sink(data: bytes, _s=stdin):
                _s.write(data)
                _s.flush()
            self.mixer.set_sink(sink)
        threading.Thread(target=self._watch, args=(proc,), name="ffmpeg-watch", daemon=True).start()

    def _watch(self, proc) -> None:
        """Derruba um FFmpeg aberto que nao produz imagem; o supervisor inicia outro."""
        last = check = time.monotonic()
        while proc.poll() is None and not self._stop.wait(1):
            now = time.monotonic()
            if now - last > 30:  # o PC dormiu: o relogio do video saltou
                self._resumed = True
                log.info("Computador voltou da suspensao; reiniciando a captura")
                proc.kill()
                return
            last = now
            if winapi.IS_LINUX and now >= check:
                check = now + 4
                if self._screen_changed():  # o x11grab nao acompanha a mudanca de resolucao
                    self._resized = True
                    log.info("A resolucao da tela mudou; reiniciando a captura")
                    proc.kill()
                    return
            if time.monotonic() - self._last_frame > STALL_SECONDS:
                self._stalled = True
                log.warning("FFmpeg sem gerar imagem ha %.0fs; reiniciando", STALL_SECONDS)
                proc.kill()
                return

    def _screen_changed(self) -> bool:
        if self.cfg.video.source == "test":
            return False
        g, n = self.geometry, compute_geometry(self.cfg)
        return (g.src_x, g.src_y, g.src_w, g.src_h) != (n.src_x, n.src_y, n.src_w, n.src_h)

    def _on_stopped(self):
        if self.mixer:
            self.mixer.set_sink(None)

    # ------------------------------------------------------------ recuperacao
    def _exited(self, code, lived):
        text = "\n".join(self._errors).lower()
        useful = [e for e in self._errors if not any(n in e.lower() for n in _NOISE)]
        reason = re.sub(r" @ [0-9a-fx]+", "", useful[0])[:200] if useful else f"o FFmpeg encerrou (codigo {code})"
        if self._resumed:
            self._resumed = False
            self._set_state("iniciando", "o computador voltou da suspensao; a captura esta reiniciando")
            return 1.0
        # ao diminuir a tela o x11grab cai antes da verificacao periodica: nao e defeito de configuracao
        if self._resized or (winapi.IS_LINUX and self._frames and self._screen_changed()):
            self._resized = False
            self._set_state("iniciando", "a resolucao da tela mudou; a captura esta reiniciando")
            return 0.5
        if self._stalled:
            reason = f"a captura abriu, mas nao gerou imagem em {STALL_SECONDS:.0f} s" + (f": {reason}" if useful else "")
        elif "failed to capture image" in text:
            self._set_state("falhou", "o sistema nao permitiu copiar a tela (tela bloqueada ou janela de seguranca)")
            return 3.0
        elif any(k in text for k in _NO_SERVER):
            self._set_state("falhou", f"o servidor de video deste PC nao aceitou a conexao: {reason}")
            return 2.0
        if self._frames and lived > 60:  # funcionava: mesma configuracao
            self._set_state("falhou", reason)
            return 1.0
        change = self._next_change(text)
        self._set_state("falhou", reason + (f" | tentando {change}" if change else " | recomecando as tentativas"))
        return 1.0 if change else 20.0

    def _next_change(self, text: str) -> str:
        """Aplica a proxima troca (a indicada pelo erro primeiro). Vazio = acabaram; volta ao original."""
        v, a = self.cfg.video, self.cfg.audio
        steps = {
            "sem o carimbo de texto": (v.overlay, ("drawtext", "cannot find a valid font")),
            "a area de trabalho inteira": (not self._whole and v.source != "test"
                                           and str(v.monitor).strip().lower() in ("all", "todos", "0", ""),
                                           ("outside window area", "capture area")),
            "a CPU no lugar da placa de video": (v.encoder not in ("cpu", "auto"),
                                                 ("_qsv", "_nvenc", "_amf", "mfx", "nvenc", "amf")),
            "sem audio": (a.enabled, ("pipe:0", "aac", "pcm_mulaw")),
            "H.264": (v.codec == "h265", ("libx265", "hevc")),
        }
        possible = [k for k, (ok, _) in steps.items() if ok]
        if not possible:
            v.overlay, v.codec, v.encoder, a.enabled = self._original
            self._whole, self.changes = False, []
            return ""
        pick = next((k for k in possible if any(w in text for w in steps[k][1])), None)
        if pick is None:  # sem pista: da causa mais comum para a menos
            order = ("a CPU no lugar da placa de video", "sem o carimbo de texto", "a area de trabalho inteira",
                     "H.264", "sem audio")
            pick = next(k for k in order if k in possible)
        if pick == "sem o carimbo de texto":
            v.overlay = False
        elif pick == "a area de trabalho inteira":
            self._whole = True
        elif pick == "a CPU no lugar da placa de video":
            v.encoder = "cpu"
        elif pick == "sem audio":
            a.enabled = False
        else:
            v.codec, v.encoder = "h264", "cpu"
        self.changes.append(pick)
        return pick


def env_info() -> str:  # pragma: no cover - diagnóstico
    return f"python={sys.version.split()[0]} platform={sys.platform} cwd={os.getcwd()}"
