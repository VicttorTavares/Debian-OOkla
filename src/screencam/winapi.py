"""Chamadas à API do Windows via ctypes (sem dependências extras).

Em outras plataformas as funções retornam valores neutros, o que permite
executar os testes automatizados no Linux.
"""
from __future__ import annotations

import ctypes
import sys
import time
from dataclasses import dataclass

IS_WINDOWS = sys.platform == "win32"
IS_LINUX = sys.platform.startswith("linux")


@dataclass
class Rect:
    left: int
    top: int
    width: int
    height: int


def enable_dpi_awareness() -> None:
    """Faz o processo enxergar a resolução física (sem escala de DPI)."""
    if not IS_WINDOWS:
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def last_input_tick() -> int:
    """Tick (ms) do último evento de mouse/teclado na sessão.

    Usa GetLastInputInfo: detecta qualquer movimento do mouse ou tecla
    pressionada SEM registrar o conteúdo digitado (não é keylogger).
    """
    if IS_LINUX:
        from .linux import last_input_tick as linux_tick
        return linux_tick()
    if not IS_WINDOWS:
        return 0
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0
    return int(info.dwTime)


def tick_count() -> int:
    if not IS_WINDOWS:
        return int(time.monotonic() * 1000) & 0xFFFFFFFF
    return int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF


def virtual_screen() -> Rect:
    if IS_LINUX:
        from .linux import screen_size
        try:
            return Rect(0, 0, *screen_size())
        except OSError:  # servico: sem tela (o agente mede a real)
            return Rect(0, 0, 1920, 1080)
    if not IS_WINDOWS:
        return Rect(0, 0, 1920, 1080)
    u = ctypes.windll.user32
    # SM_XVIRTUALSCREEN=76, SM_YVIRTUALSCREEN=77, SM_CXVIRTUALSCREEN=78, SM_CYVIRTUALSCREEN=79
    return Rect(u.GetSystemMetrics(76), u.GetSystemMetrics(77), u.GetSystemMetrics(78), u.GetSystemMetrics(79))


def monitors() -> list[Rect]:
    """Lista os monitores; o primário vem primeiro."""
    if IS_LINUX:
        from .linux import screens
        try:
            return [Rect(*s) for s in screens()] or [virtual_screen()]
        except OSError:
            return [virtual_screen()]
    if not IS_WINDOWS:
        return [Rect(0, 0, 1920, 1080)]
    from ctypes import wintypes

    result: list[tuple[bool, Rect]] = []

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    proc_type = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                                   ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def _cb(hmon, _hdc, _rect, _lp):
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        r = mi.rcMonitor
        result.append((bool(mi.dwFlags & 1), Rect(r.left, r.top, r.right - r.left, r.bottom - r.top)))
        return 1

    ctypes.windll.user32.EnumDisplayMonitors(None, None, proc_type(_cb), 0)
    result.sort(key=lambda item: (not item[0], item[1].left, item[1].top))
    return [r for _, r in result] or [virtual_screen()]


def capture_rect(monitor: str) -> Rect:
    if str(monitor).strip().lower() in ("all", "todos", "0", ""):
        return virtual_screen()
    mons = monitors()
    idx = int(monitor) - 1
    if 0 <= idx < len(mons):
        return mons[idx]
    return mons[0]


_mutex_handle = None


def single_instance(name: str) -> bool:
    """Retorna False se já existe outra instância rodando nesta máquina."""
    global _mutex_handle
    if not IS_WINDOWS:
        return True
    kernel32 = ctypes.windll.kernel32
    _mutex_handle = kernel32.CreateMutexW(None, False, f"Global\\{name}")
    return kernel32.GetLastError() != 183  # ERROR_ALREADY_EXISTS


def no_window_flags() -> int:
    return 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW


def ensure_admin(args: list[str]) -> bool:
    """True se já é administrador; senão reabre o programa pedindo elevação e retorna False."""
    if IS_LINUX:
        from .linux import elevate
        return elevate(args)
    if not IS_WINDOWS or ctypes.windll.shell32.IsUserAnAdmin():
        return True
    import subprocess
    params = args if getattr(sys, "frozen", False) else ["-m", "screencam", *args]
    ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, subprocess.list2cmdline(params), None, 1)
    return False


def hide_console() -> None:
    """Solta a janela preta quando o programa (de console) abre uma tela."""
    if IS_WINDOWS:
        ctypes.windll.kernel32.FreeConsole()
        sys.stdout = sys.stderr = None  # sem console, escrever neles daria erro


def child_cmd(cmd: list[str]) -> list[str]:
    """Linha de comando de um programa filho que deve terminar junto com este (no Windows o mesmo é
    feito depois de abrir, por ``die_with_parent``)."""
    if IS_LINUX:
        from .linux import with_parent
        return with_parent(cmd)
    return cmd


_job = None


def die_with_parent(proc) -> None:
    """Faz o processo filho (ffmpeg, mediamtx) terminar junto com este, mesmo se este for morto à
    força. Sem isso sobravam ffmpeg órfãos disputando o canal de vídeo com o agente novo."""
    global _job
    if not IS_WINDOWS:
        return
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [w.LPVOID, w.LPCWSTR]
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD]
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    if _job is None:
        class Basic(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("IoInfo", ctypes.c_uint64 * 6), ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]
        job = k.CreateJobObjectW(None, None)
        info = Extended()
        info.Basic.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not job or not k.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return
        _job = job  # mantido aberto: o Windows o fecha quando este processo termina
    k.AssignProcessToJobObject(_job, int(proc._handle))
