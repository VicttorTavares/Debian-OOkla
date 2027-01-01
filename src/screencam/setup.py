"""Aplica a configuração da câmera: config.ini, senha cifrada, firewall e serviço.

Usado pela tela "Configurar câmera e NVR" (gui.py) e pelo comando ``configure``.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from . import winapi
from .config import (_valid_ip, credential_error, default_config_path, load_config, program_data_dir,
                     protect_config_file, restrict_acl, update_config)
from .hikvision import HikvisionNvr
from .nvrcheck import FAIL, OK, Item, check_camera
from .onvif.discovery import local_ip_for


class SetupError(Exception):
    pass


def current_settings(path=None) -> dict:
    cfg = load_config(path)
    return {"nvr_ip": cfg.network.nvr_ip, "onvif_port": cfg.network.onvif_port,
            "rtsp_port": cfg.network.rtsp_port, "username": cfg.auth.username,
            "password": cfg.auth.password if cfg.path and cfg.path.exists() else "", "codec": cfg.video.codec}


def validate(s: dict) -> None:
    err = credential_error(s["username"], s["password"])
    if err:
        raise SetupError(err)
    if s["nvr_ip"] and not _valid_ip(s["nvr_ip"]):
        raise SetupError(f"IP do NVR invalido: '{s['nvr_ip']}'. Exemplo: 192.168.25.200")
    for key, label in (("onvif_port", "Porta ONVIF"), ("rtsp_port", "Porta RTSP")):
        if not 0 < int(s[key]) < 65536:
            raise SetupError(f"{label} invalida.")
    if int(s["onvif_port"]) == int(s["rtsp_port"]):
        raise SetupError("As portas ONVIF e RTSP precisam ser diferentes.")


def set_firewall(nvr_ip: str) -> None:
    """Libera a câmera no firewall só para o NVR (ou para a rede local, sem IP informado)."""
    app = Path(sys.executable).parent
    for name, exe in (("ScreenCam ONVIF", Path(sys.executable)), ("ScreenCam ONVIF RTSP", app / "mediamtx.exe")):
        base = ["netsh", "advfirewall", "firewall"]
        flags = winapi.no_window_flags()
        subprocess.run([*base, "delete", "rule", f"name={name}"], capture_output=True, creationflags=flags)
        r = subprocess.run([*base, "add", "rule", f"name={name}", "dir=in", "action=allow", f"program={exe}",
                            "enable=yes", "profile=any", f"remoteip={nvr_ip or 'localsubnet'}"],
                           capture_output=True, creationflags=flags)
        if r.returncode != 0:
            raise SetupError(f"Nao foi possivel criar a regra de firewall '{name}' (execute como administrador).")


def read_runtime(name: str):
    """Lê runtime/<name>.json gravado pelo serviço; None se não existir."""
    try:
        return json.loads((program_data_dir() / "runtime" / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def camera_address(nvr_ip: str = "") -> tuple[str, int]:
    """IP deste PC visto pelo NVR e a porta ONVIF efetiva do serviço."""
    st = read_runtime("status") or {}
    return local_ip_for(nvr_ip or "8.8.8.8"), int(st.get("onvif_port") or load_config().network.onvif_port)


def apply_settings(s: dict, step: Callable[[str], None] = print, path=None) -> None:
    validate(s)
    p = Path(path) if path else default_config_path()
    step("Gravando a configuracao...")
    update_config({("network", "nvr_ip"): s["nvr_ip"], ("network", "onvif_port"): str(s["onvif_port"]),
                   ("network", "rtsp_port"): str(s["rtsp_port"]), ("auth", "enabled"): "true",
                   ("auth", "username"): s["username"], ("auth", "password"): s["password"],
                   ("video", "codec"): s["codec"]}, p)
    protect_config_file(p)
    back = load_config(p)
    if (back.auth.username, back.auth.password) != (s["username"], s["password"]):
        raise SetupError("A senha gravada nao confere ao ser relida; nada foi reiniciado.")
    if winapi.IS_LINUX:
        from . import linux
        if not linux.installed():
            return
        warning = linux.ensure_xorg()
    else:
        step("Liberando o firewall...")
        set_firewall(s["nvr_ip"])
    restrict_acl(p)
    step("Reiniciando o servico...")
    from . import service as svc
    if svc.service_exists():
        svc.stop_service_quiet()
    else:
        svc.install_service()
    for name in ("status", "video"):
        (program_data_dir() / "runtime" / f"{name}.json").unlink(missing_ok=True)
    ok, msg = svc.start_service_wait()
    if not ok:
        raise SetupError(msg + "\n" + svc.tail_service_log(8))
    for _ in range(30):  # portas efetivas
        if read_runtime("status"):
            break
        time.sleep(1)
    if winapi.IS_LINUX:
        step("Liberando o firewall...")
        st = read_runtime("status") or {}
        try:
            linux.open_ports(s["nvr_ip"], [*(st.get("onvif_ports") or [s["onvif_port"]]),
                                           st.get("rtsp_port") or s["rtsp_port"]])
        except OSError as exc:
            raise SetupError(f"Firewall: {exc}") from exc
        if warning:
            step("ATENCAO: " + warning)


def video_reason() -> str:
    """Por que não há imagem, segundo o próprio programa de captura."""
    v = read_runtime("video") or {}
    return "" if v.get("state") in (None, "", "transmitindo") else f"{v['state']} - {v.get('detail', '')}"


def test_camera(require_video: bool = False, wait_video: float = 60) -> list[Item]:
    """Faz neste PC, pelo IP da rede, o mesmo login que o NVR fará."""
    s = current_settings()
    ip, port = camera_address(s["nvr_ip"])
    return check_camera(ip, port, s["username"], s["password"], require_video, wait_video, video_reason)


def _wait_online(nvr: HikvisionNvr, cid: int, wait: float) -> tuple[bool, str]:
    deadline = time.monotonic() + wait
    while True:
        online, why = nvr.status(cid)
        if online or time.monotonic() >= deadline:
            return online, why
        time.sleep(3)


def register_on_nvr(ip: str, port: int, user: str, password: str, say, wait: float = 45) -> bool:
    """Cadastra a câmera no Hikvision e espera o gravador dizer se conectou.

    Se ele entrar mas não abrir o vídeo em H.265 (comum em firmware antigo via ONVIF), testa H.264
    e fica com o que funcionar."""
    nvr = HikvisionNvr(ip, port, user, password)
    say(f"[{OK}] Gravador: {nvr.info()}", OK)

    def register() -> tuple[int, bool]:
        cfg = load_config()
        cam_ip, cam_port = camera_address(ip)
        return nvr.register(cam_ip, cam_port, cfg.auth.username, cfg.auth.password, cfg.device_name)

    cid, created = register()
    say(f"[{OK}] Câmera {'adicionada ao' if created else 'atualizada no'} canal {cid} do gravador", OK)
    say("Aguardando o gravador abrir o vídeo...")
    online, why = _wait_online(nvr, cid, wait)
    s = current_settings()
    if not online and s["codec"] == "h265" and (read_runtime("video") or {}).get("codec") != "h264":
        say(f"[AVISO] O gravador não abriu o vídeo em H.265 (motivo dado por ele: {why}). Testando em H.264...", "AVISO")
        apply_settings({**s, "codec": "h264"}, lambda _t: None)
        if not any(i.title == "Video" and i.level == OK for i in test_camera(True)):
            say("[AVISO] A imagem em H.264 não iniciou neste PC.", "AVISO")
        else:
            register()
            online, why = _wait_online(nvr, cid, wait)
        if online:
            say("[AVISO] Este gravador só abriu o vídeo em H.264. A compressão foi mantida em H.264.", "AVISO")
        else:
            apply_settings(s, lambda _t: None)
            say("H.264 também não abriu; a compressão voltou para H.265.")
    if online:
        say(f"[{OK}] O gravador informa a câmera ONLINE no canal {cid}", OK)
    else:
        say(f"[{FAIL}] O gravador informa a câmera offline. Motivo dado por ele: {why}", FAIL)
    return online


def _capture_tests() -> str:
    """Abre a captura nesta sessão, sem publicar, e guarda as mensagens do FFmpeg."""
    from .encoders import resolve_encoder
    from .streamer import build_ffmpeg_cmd, compute_geometry, find_binary
    winapi.enable_dpi_awareness()
    if winapi.IS_LINUX:
        from .linux import use_active_display
        use_active_display()
    ff = find_binary("ffmpeg")
    out = [f"monitores: {winapi.monitors()}"]
    cfg = load_config()
    cfg.audio.enabled = False
    wanted = cfg.video.encoder
    for label, codec, encoder in (("configurado", cfg.video.codec, wanted), ("CPU H.265", "h265", "cpu"),
                                  ("CPU H.264", "h264", "cpu")):
        cfg.video.codec, cfg.video.encoder = codec, encoder
        try:
            resolve_encoder(cfg, ff)
            cmd = build_ffmpeg_cmd(cfg, compute_geometry(cfg), "x", ff)
            cmd = cmd[:cmd.index("rtsp") - 1] + ["-t", "3", "-f", "null", "-"]
            t = time.monotonic()
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=25,
                               creationflags=winapi.no_window_flags())
            out += [f"\n== {label}: {cfg.video.codec}/{cfg.video.encoder} codigo={r.returncode} "
                    f"tempo={time.monotonic() - t:.1f}s", " ".join(cmd), r.stderr.decode("utf-8", "replace")[-3000:]]
        except Exception as exc:
            out.append(f"\n== {label}: {type(exc).__name__}: {exc}")
    return "\n".join(out)


def make_report(dest: Path | None = None) -> Path:
    """Junta logs e testes num .zip para o suporte. Nenhuma senha entra no arquivo."""
    import contextlib
    import io
    import os
    import zipfile
    from .doctor import run_doctor
    if dest is None:
        if winapi.IS_LINUX:
            from .linux import report_dir
            dest = report_dir()
        else:
            dest = Path(os.environ.get("PUBLIC", str(Path.home()))) / "Desktop"
    path = dest / time.strftime("ScreenCam-relatorio-%Y%m%d-%H%M%S.zip")
    base = program_data_dir()
    users = Path(os.environ.get("SystemDrive", "C:") + "\\Users") if winapi.IS_WINDOWS else None
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in [*(base / "logs").glob("*.log"), *(base / "runtime").glob("*.json")]:
            with contextlib.suppress(OSError):
                z.writestr(f.name, f.read_bytes()[-1_000_000:])
        for f in users.glob("*/AppData/Local/ScreenCamONVIF/logs/agent.log") if users else ():
            with contextlib.suppress(OSError):
                z.writestr(f"agente-{f.parts[2]}.log", f.read_bytes()[-1_000_000:])
        with contextlib.suppress(OSError):
            lines = default_config_path().read_text(encoding="utf-8-sig").splitlines()
            z.writestr("config-sem-senhas.txt", "\n".join(
                ln.split("=")[0] + "= (omitido)" if "=" in ln and any(
                    k in ln.split("=")[0].lower() for k in ("pass", "senha", "key", "secret")) else ln for ln in lines))
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.suppress(Exception):
            run_doctor()
        z.writestr("diagnostico.txt", buf.getvalue())
        try:
            z.writestr("teste-captura.txt", _capture_tests())
        except Exception as exc:
            z.writestr("teste-captura.txt", f"{type(exc).__name__}: {exc}")
    if winapi.IS_LINUX:
        from .linux import real_user
        if who := real_user():
            os.chown(path, who.pw_uid, who.pw_gid)
    return path
