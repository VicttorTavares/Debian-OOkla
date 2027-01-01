"""Serviço (SYSTEM no Windows, root/systemd no Linux) + gerenciamento das sessões de usuário.

O serviço roda o ServerCore (RTSP/ONVIF/descoberta/gravação/controle) e um
SessionManager que injeta o agente de captura em cada sessão que deve ser
gravada, reiniciando-o caso o usuário tente encerrá-lo.

No Linux o systemd executa ``service-console`` (run_service_console); a parte do sistema está em linux.py.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path

from .app import ServerCore, setup_logging
from .config import APP_NAME, Config, agent_payload, load_config, program_data_dir

log = logging.getLogger("screencam.service")


def agent_base_argv() -> list[str]:
    """Começo da linha de comando para lançar o agente (frozen ou python -m)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "agent"]
    return [sys.executable, "-m", "screencam", "agent"]


def write_agent_payload(cfg: Config) -> Path:
    """Grava o payload não-sensível (sem senhas) num local legível pelos usuários."""
    runtime = program_data_dir() / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    payload = agent_payload(cfg)
    payload["visible_indicator"] = cfg.service.visible_indicator
    path = runtime / "agent.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def agent_args(endpoint: str, token: str, sid: int, payload: Path) -> list[str]:
    """Usa ``--opcao=valor``: um valor iniciado por "-" seria lido como outra opção e o agente
    encerraria (câmera com login correto e sem vídeo)."""
    return [f"--control={endpoint}", f"--token={token}", f"--session={sid}", f"--payload={payload}"]


class ServiceRunner:
    """Une ServerCore + SessionManager. Reutilizável pelo serviço e pelo modo console do serviço."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.core = ServerCore(cfg)
        self.manager = None

    def start(self) -> None:
        # cifra a senha no disco (DPAPI) caso tenha sido deixada em texto claro
        try:
            from .config import protect_config_file
            if self.cfg.path:
                protect_config_file(self.cfg.path)
        except Exception:
            log.debug("Falha ao cifrar a senha no config", exc_info=True)
        self.core.start()
        payload_path = write_agent_payload(self.cfg)
        endpoint = f"http://127.0.0.1:{self.core.control.port}"
        token = self.core.control_token

        def agent_argv(sid: int) -> list[str]:
            return agent_base_argv() + agent_args(endpoint, token, sid, payload_path)\
                + (["--safe"] if self.manager.failures(sid) >= 2 else [])

        from .sessions import SessionManager
        if sys.platform == "win32":
            from .sessions import make_windows_backend
            backend = make_windows_backend(agent_argv)
        else:
            from . import linux
            backend = linux.LinuxSessionBackend(agent_argv)
            if linux.installed():
                st = read_status_file()
                linux.restrict_ports(self.cfg.network.nvr_ip, [*(st.get("onvif_ports") or [self.cfg.network.onvif_port]),
                                                               self.cfg.network.rtsp_port])
        self.manager = SessionManager(backend, self.cfg.service.capture_scope,
                                      note=lambda t: self.core.on_video({"state": "sem captura", "detail": t}))
        self.manager.start()
        log.info("Gerenciador de sessoes ativo (scope=%s)", self.cfg.service.capture_scope)

    def stop(self) -> None:
        if self.manager:
            self.manager.stop()
        self.core.stop()
        if sys.platform != "win32":
            from . import linux
            if linux.installed():
                linux.unrestrict_ports()


def run_service_console(cfg: Config) -> int:
    """Executa o serviço em primeiro plano (depuração no Windows; é o serviço do systemd no Linux)."""
    import signal
    runner = ServiceRunner(cfg)
    runner.start()
    done = threading.Event()
    for sig in (getattr(signal, "SIGINT", None), getattr(signal, "SIGTERM", None)):
        if sig is not None:
            try:
                signal.signal(sig, lambda *_: done.set())
            except (ValueError, OSError):
                pass
    try:
        while not done.wait(1):
            pass
    finally:
        runner.stop()
    return 0


# ======================================================================
# Integração com o Gerenciador de Serviços do Windows (pywin32)
# ======================================================================

def _load_pywin32():
    import servicemanager  # noqa: F401
    import win32service
    import win32serviceutil
    return win32serviceutil, win32service, servicemanager


def _event_log(write, text: str) -> None:
    """Anota no Visualizador de Eventos. É só informativo: o Windows às vezes recusa (acesso negado)
    e isso não pode derrubar o serviço."""
    try:
        write(text)
    except Exception as exc:
        log.warning("Visualizador de Eventos indisponivel: %s", exc)


def build_service_class(config_path: str | None = None):
    win32serviceutil, win32service, servicemanager = _load_pywin32()

    class ScreenCamService(win32serviceutil.ServiceFramework):
        _svc_name_ = "ScreenCamONVIF"
        _svc_display_name_ = "ScreenCam ONVIF"
        _svc_description_ = ("Transmite a tela e o audio deste computador como camera IP ONVIF "
                             "para gravacao em NVR, com um agente de captura por sessao de usuario.")

        def __init__(self, args):
            win32serviceutil.ServiceFramework.__init__(self, args)
            import win32event
            self._stop_evt = win32event.CreateEvent(None, 0, 0, None)
            self.runner = None

        def SvcStop(self):
            import win32event
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
            if self.runner:
                self.runner.stop()
            win32event.SetEvent(self._stop_evt)

        def SvcDoRun(self):
            import win32event
            setup_logging(component="service", to_programdata=True)
            try:
                cfg = load_config(config_path)
                if cfg.auth.enabled and cfg.auth.password in ("admin", ""):
                    log.warning("ATENCAO: senha padrao em uso; altere [auth] password.")
                self.runner = ServiceRunner(cfg)
                self.runner.start()
                _event_log(servicemanager.LogInfoMsg, f"{APP_NAME} iniciado.")
                win32event.WaitForSingleObject(self._stop_evt, win32event.INFINITE)
            except Exception:
                log.exception("Erro fatal no servico")
                _event_log(servicemanager.LogErrorMsg, "Falha no ScreenCam ONVIF; veja o log.")
                # sair sem avisar "parado" e o que faz o Windows reiniciar o servico sozinho
                logging.shutdown()
                os._exit(1)

    return ScreenCamService, win32serviceutil


SERVICE_NAME = "ScreenCamONVIF"


def service_log_path() -> Path:
    return program_data_dir() / "logs" / "service.log"


def tail_service_log(lines: int = 25) -> str:
    try:
        text = service_log_path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "(log do servico ainda nao existe em %s)" % service_log_path()
    return "\n".join(text.splitlines()[-lines:])


def read_status_file() -> dict:
    """Portas efetivas gravadas pelo servico (runtime/status.json); vazio se nao existir."""
    import json
    try:
        return json.loads((program_data_dir() / "runtime" / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def read_runtime_video() -> dict:
    try:
        return json.loads((program_data_dir() / "runtime" / "video.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def service_exists() -> bool:
    if sys.platform != "win32":
        from . import linux
        return linux.service_state() != ""
    import win32service
    import win32serviceutil
    try:
        win32serviceutil.QueryServiceStatus(SERVICE_NAME)
        return True
    except win32service.error:
        return False


def stop_service_quiet(timeout: int = 20) -> None:
    """Para o servico se estiver rodando; nao falha se ja estiver parado/inexistente."""
    if sys.platform != "win32":
        from . import linux
        linux.stop_service()
        return
    import win32service
    import win32serviceutil
    try:
        state = win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1]
        if state != win32service.SERVICE_STOPPED:
            win32serviceutil.StopService(SERVICE_NAME)
            win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_STOPPED, timeout)
    except Exception as exc:
        log.debug("stop_service_quiet: %s", exc)


def remove_service() -> None:
    if sys.platform != "win32":
        from . import linux
        linux.uninstall()
        return
    import time
    import win32serviceutil
    stop_service_quiet()
    if service_exists():
        win32serviceutil.RemoveService(SERVICE_NAME)
        for _ in range(20):  # o SCM remove de forma assincrona
            if not service_exists():
                break
            time.sleep(0.5)


def start_service_wait(timeout: int = 30) -> tuple[bool, str]:
    """Inicia o servico e espera ficar em execucao. Retorna (ok, mensagem)."""
    if sys.platform != "win32":
        from . import linux
        return linux.start_service()
    import win32service
    import win32serviceutil
    try:
        win32serviceutil.StartService(SERVICE_NAME)
        win32serviceutil.WaitForServiceStatus(SERVICE_NAME, win32service.SERVICE_RUNNING, timeout)
        return True, "Servico em execucao."
    except Exception as exc:
        try:
            state = win32serviceutil.QueryServiceStatus(SERVICE_NAME)[1]
        except Exception:
            state = "?"
        return False, f"O servico nao ficou em execucao (estado={state}): {exc}"


def install_service(config_path: str | None = None) -> int:
    """Instala o servico (idempotente: se ja existir, remove e reinstala)."""
    if sys.platform != "win32":
        from . import linux
        linux.start_service()  # a unidade vem no pacote
        return 0
    cls, win32serviceutil = build_service_class(config_path)
    import subprocess
    import win32service
    if service_exists():
        print("Servico ja existe; reinstalando...")
        remove_service()
    frozen = getattr(sys, "frozen", False)
    # Em executavel empacotado (PyInstaller), o SCM roda "<exe> service-run";
    # fora dele, o PythonService.exe do pywin32 localiza a classe pelo modulo.
    kwargs = dict(startType=win32service.SERVICE_AUTO_START, description=cls._svc_description_)
    if frozen:
        kwargs["exeName"] = sys.executable
        kwargs["exeArgs"] = "service-run"
    win32serviceutil.InstallService(
        f"{cls.__module__}.{cls.__name__}", cls._svc_name_, cls._svc_display_name_, **kwargs)
    # reinicia sozinho caso o processo caia
    subprocess.run(["sc", "failure", cls._svc_name_, "reset=", "86400",
                    "actions=", "restart/5000/restart/5000/restart/10000"],
                   check=False, capture_output=True, creationflags=0x08000000)
    print(f"Servico '{cls._svc_name_}' instalado.")
    return 0


def service_dispatch() -> None:
    """Ponto de entrada quando o SCM inicia o executável do serviço."""
    cls, _ = build_service_class()
    import servicemanager
    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(cls)
    servicemanager.StartServiceCtrlDispatcher()
