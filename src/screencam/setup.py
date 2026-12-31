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
    if not winapi.IS_WINDOWS:
        return
    restrict_acl(p)
    step("Liberando o firewall...")
    set_firewall(s["nvr_ip"])
    step("Reiniciando o servico...")
    from . import service as svc
    if svc.service_exists():
        svc.stop_service_quiet()
    else:
        svc.install_service()
    (program_data_dir() / "runtime" / "status.json").unlink(missing_ok=True)
    ok, msg = svc.start_service_wait()
    if not ok:
        raise SetupError(msg + "\n" + svc.tail_service_log(8))
    for _ in range(30):  # portas efetivas
        if read_runtime("status"):
            break
        time.sleep(1)


def test_camera(require_video: bool = False, wait_video: float = 20) -> list[Item]:
    """Faz neste PC, pelo IP da rede, o mesmo login que o NVR fará."""
    s = current_settings()
    ip, port = camera_address(s["nvr_ip"])
    return check_camera(ip, port, s["username"], s["password"], require_video, wait_video)


def register_on_nvr(ip: str, port: int, user: str, password: str, say, wait: float = 30) -> bool:
    """Cadastra a câmera no Hikvision e espera o gravador dizer se conectou."""
    nvr = HikvisionNvr(ip, port, user, password)
    say(f"[{OK}] Gravador: {nvr.info()}", OK)
    cfg = load_config()
    cam_ip, cam_port = camera_address(ip)
    cid, created = nvr.register(cam_ip, cam_port, cfg.auth.username, cfg.auth.password, cfg.device_name)
    say(f"[{OK}] Câmera {'adicionada ao' if created else 'atualizada no'} canal {cid} do gravador", OK)
    deadline = time.monotonic() + wait
    while True:
        online, why = nvr.status(cid)
        if online or time.monotonic() >= deadline:
            break
        time.sleep(3)
    if online:
        say(f"[{OK}] O gravador informa a câmera ONLINE no canal {cid}", OK)
    else:
        say(f"[{FAIL}] O gravador informa a câmera offline. Motivo dado por ele: {why}", FAIL)
    return online
