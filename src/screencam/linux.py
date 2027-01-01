"""Integração com o Linux: tela X11, sessões (logind), serviço (systemd), firewall e Xorg.

Equivale ao que ``winapi``/``sessions``/``service`` fazem com as APIs do Windows. Só a biblioteca
padrão; X11 é chamado por ctypes.
"""
from __future__ import annotations

import contextlib
import ctypes
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

try:
    import pwd
except ImportError:  # Windows: os outros modulos so consultam installed()
    pwd = None

from .sessions import CannotCapture, SessionInfo

log = logging.getLogger(__name__)

UNIT = "screencam-onvif"
CONFIG_DIR = Path("/etc/screencam-onvif")
DATA_DIR = Path("/var/lib/screencam-onvif")
NFT_TABLE = "screencam_onvif"
PRIVATE_NETS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16")
GDM_FILES = (Path("/etc/gdm3/custom.conf"), Path("/etc/gdm3/daemon.conf"), Path("/etc/gdm/custom.conf"))
GDM_MARK = "# ScreenCam ONVIF: a gravacao da tela exige Xorg"


def installed() -> bool:
    """True no programa instalado pelo pacote (usa /etc e /var/lib em vez da pasta do usuário)."""
    return sys.platform.startswith("linux") and (getattr(sys, "frozen", False)
                                                 or os.environ.get("SCREENCAM_SYSTEM") == "1")


def _run(*cmd: str, **kw) -> subprocess.CompletedProcess:
    kw.setdefault("timeout", 60)
    return subprocess.run(cmd, capture_output=True, text=True, env={**os.environ, "LC_ALL": "C"}, **kw)


# ---------------------------------------------------------------- tela e atividade (X11)

class _XSSInfo(ctypes.Structure):
    _fields_ = [("window", ctypes.c_ulong), ("state", ctypes.c_int), ("kind", ctypes.c_int),
                ("since", ctypes.c_ulong), ("idle", ctypes.c_ulong), ("mask", ctypes.c_ulong)]


class _Screen(ctypes.Structure):
    _fields_ = [("n", ctypes.c_int), ("x", ctypes.c_short), ("y", ctypes.c_short),
                ("w", ctypes.c_short), ("h", ctypes.c_short)]


def _xlib():
    x = ctypes.CDLL("libX11.so.6")
    x.XOpenDisplay.restype = ctypes.c_void_p
    x.XOpenDisplay.argtypes = [ctypes.c_char_p]
    x.XCloseDisplay.argtypes = x.XFree.argtypes = [ctypes.c_void_p]
    x.XDefaultRootWindow.restype = ctypes.c_ulong
    x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
    return x


@contextlib.contextmanager
def _display():
    x = _xlib()
    d = x.XOpenDisplay(None)
    if not d:
        raise OSError(f"nao foi possivel abrir a tela X11 '{os.environ.get('DISPLAY', '')}'")
    try:
        yield x, d
    finally:
        x.XCloseDisplay(d)


def screen_size() -> tuple[int, int]:
    with _display() as (x, d):
        root, px, py = ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int()
        w, h, b, depth = (ctypes.c_uint() for _ in range(4))
        x.XGetGeometry(ctypes.c_void_p(d), ctypes.c_ulong(x.XDefaultRootWindow(d)), ctypes.byref(root),
                       ctypes.byref(px), ctypes.byref(py), ctypes.byref(w), ctypes.byref(h),
                       ctypes.byref(b), ctypes.byref(depth))
        return w.value, h.value


def screens() -> list[tuple[int, int, int, int]]:
    """Monitores (x, y, largura, altura); o primário vem primeiro."""
    with _display() as (x, d):
        xi = ctypes.CDLL("libXinerama.so.1")
        xi.XineramaQueryScreens.restype = ctypes.POINTER(_Screen)
        xi.XineramaQueryScreens.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
        n = ctypes.c_int()
        p = xi.XineramaQueryScreens(d, ctypes.byref(n))
        if not p:
            return []
        out = [(p[i].x, p[i].y, p[i].w, p[i].h) for i in range(n.value)]
        x.XFree(ctypes.cast(p, ctypes.c_void_p))
        return out


class IdleClock:
    """Momento (ms) do último uso de mouse/teclado, pela extensão XScreenSaver.

    Só lê há quanto tempo o usuário está parado; não enxerga o que é digitado."""

    def __init__(self):
        self._x = None
        self._last = 0

    def tick(self) -> int:
        if self._x is None:
            self._x = _xlib()
            self._xss = ctypes.CDLL("libXss.so.1")
            self._xss.XScreenSaverQueryInfo.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XSSInfo)]
            self._d = self._x.XOpenDisplay(None)
            if not self._d:
                self._x = None
                raise OSError("nao foi possivel abrir a tela X11")
            self._info = _XSSInfo()
        if not self._xss.XScreenSaverQueryInfo(self._d, self._x.XDefaultRootWindow(self._d),
                                               ctypes.byref(self._info)):
            return self._last
        at = int(time.monotonic() * 1000) - self._info.idle
        if at > self._last + 100:  # a diferenca entre os dois relogios oscila alguns ms
            self._last = at
        return self._last


_idle = IdleClock()


def last_input_tick() -> int:
    try:
        return _idle.tick()
    except OSError as exc:
        log.debug("Atividade indisponivel: %s", exc)
        return 0


def with_parent(cmd: list[str]) -> list[str]:
    """Faz o filho terminar junto com este programa, mesmo se este for morto à força."""
    exe = shutil.which("setpriv")
    return [exe, "--pdeathsig", "KILL", *cmd] if exe else cmd


# ---------------------------------------------------------------- sessões de usuário (logind)

def _environ(pid: str) -> dict[str, str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    return dict(p.split("=", 1) for p in raw.decode("utf-8", "replace").split("\0") if "=" in p)


def session_display(uid: int, sid: str) -> dict[str, str]:
    """DISPLAY/XAUTHORITY da sessão, lidos dos programas que o usuário já tem abertos nela."""
    best: dict[str, str] = {}
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != uid:
                continue
            group = (p / "cgroup").read_text()
        except OSError:
            continue
        env = _environ(p.name)
        if not re.fullmatch(r":\d+(\.\d+)?", env.get("DISPLAY", "")):  # "localhost:10" = X pelo SSH
            continue
        if f"/session-{sid}.scope" in group or env.get("XDG_SESSION_ID") == sid:
            if env.get("XAUTHORITY"):
                return env
            best = env
        elif "/session-" not in group and not env.get("XDG_SESSION_ID"):
            best = best or env
    return best


class LinuxAgent:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.exit_code = None

    def is_alive(self) -> bool:
        self.exit_code = self.proc.poll()
        return self.exit_code is None

    def terminate(self) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=5)


class LinuxSessionBackend:
    KEYS = ("Id", "User", "Name", "Type", "Class", "Active", "Seat", "Service")

    def __init__(self, agent_argv_fn):
        self.agent_argv_fn = agent_argv_fn
        self._info: dict[str, dict[str, str]] = {}

    def list_sessions(self) -> list[SessionInfo]:
        r = _run("loginctl", "list-sessions", "--no-legend", timeout=15)
        if r.returncode:
            raise RuntimeError(f"loginctl: {r.stderr.strip()}")
        out, seen = [], {}
        for line in r.stdout.splitlines():
            sid = (line.split() or [""])[0]
            if not sid:
                continue
            s = parse_show(_run("loginctl", "show-session", sid, *(f"-p{k}" for k in self.KEYS), timeout=15).stdout)
            if not s.get("Class", "").startswith("user") or s.get("Service") in ("sshd", "ssh", "cron", "su", "sudo"):
                continue
            if s.get("Type") not in ("x11", "wayland", "mir"):  # xrdp e afins aparecem como "tty"/"unspecified"
                if s.get("Seat") or not session_display(int(s.get("User") or 0), sid):
                    continue
            seen[sid] = s
            out.append(SessionInfo(sid=sid, user=s.get("Name", ""), active=s.get("Active") == "yes",
                                   is_console=s.get("Seat") == "seat0"))
        self._info = seen
        return out

    def environment(self, sid: str) -> tuple[pwd.struct_passwd, dict[str, str]]:
        """Usuário e variáveis de ambiente para entrar na sessão."""
        s = self._info[sid]
        who = pwd.getpwuid(int(s["User"]))
        if s.get("Type") == "wayland":
            raise CannotCapture("a sessao do usuario usa Wayland, que nao permite gravar a tela. "
                                + ("Reinicie o computador para entrar com Xorg" if has_xorg() else
                                   "Instale uma sessao Xorg (ex.: pacote xfce4) e escolha-a na tela de login"))
        found = session_display(who.pw_uid, sid)
        if not found:
            raise CannotCapture("a area de trabalho do usuario ainda esta abrindo")
        run_dir = f"/run/user/{who.pw_uid}"
        env = {"HOME": who.pw_dir, "USER": who.pw_name, "LOGNAME": who.pw_name, "SHELL": who.pw_shell,
               "PATH": "/usr/local/bin:/usr/bin:/bin", "LANG": found.get("LANG", "C.UTF-8"),
               "DISPLAY": found["DISPLAY"], "XDG_RUNTIME_DIR": run_dir,
               "XAUTHORITY": found.get("XAUTHORITY") or f"{who.pw_dir}/.Xauthority"}
        for k in ("PULSE_SERVER", "TZ", "SCREENCAM_SYSTEM", "PYTHONPATH"):
            v = found.get(k) if k == "PULSE_SERVER" else os.environ.get(k)
            if v:
                env[k] = v
        return who, env

    def launch_agent(self, sid: str) -> LinuxAgent:
        who, env = self.environment(sid)
        from .config import program_data_dir
        logs = program_data_dir() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / f"agente-sessao-{sid}.log"
        if path.exists() and path.stat().st_size > 2_000_000:
            path.unlink()
        as_user = {} if os.geteuid() == who.pw_uid else {
            "user": who.pw_uid, "group": who.pw_gid, "extra_groups": os.getgrouplist(who.pw_name, who.pw_gid)}
        with open(path, "ab") as out:
            return LinuxAgent(subprocess.Popen(self.agent_argv_fn(sid), env=env, cwd="/", stdin=subprocess.DEVNULL,
                                               stdout=out, stderr=out, start_new_session=True, **as_user))


def parse_show(text: str) -> dict[str, str]:
    return dict(ln.split("=", 1) for ln in text.splitlines() if "=" in ln)


def use_active_display() -> None:
    """Num comando sem tela (sudo, SSH), aponta este processo para a tela do usuário conectado."""
    if os.environ.get("DISPLAY"):
        return
    b = LinuxSessionBackend(lambda sid: [])
    with contextlib.suppress(Exception):
        for s in sorted(b.list_sessions(), key=lambda s: not (s.active and s.is_console)):
            _, env = b.environment(s.sid)
            os.environ.update(DISPLAY=env["DISPLAY"], XAUTHORITY=env["XAUTHORITY"])
            return


# ---------------------------------------------------------------- Xorg no lugar do Wayland

def has_xorg() -> bool:
    return any(Path("/usr/share/xsessions").glob("*.desktop")) and bool(
        shutil.which("Xorg") or Path("/usr/lib/xorg/Xorg").exists())


def gdm_without_wayland(text: str) -> str:
    """Conteúdo do custom.conf/daemon.conf com o Wayland desligado (e o valor antigo guardado)."""
    out, done = [], False
    for ln in text.splitlines():
        if re.match(r"\s*WaylandEnable\s*=", ln):
            out.append("#antes: " + ln)
            continue
        out.append(ln)
        if ln.strip().lower() == "[daemon]" and not done:
            out += [GDM_MARK, "WaylandEnable=false"]
            done = True
    if not done:
        out += ["[daemon]", GDM_MARK, "WaylandEnable=false"]
    return "\n".join(out) + "\n"


def gdm_restored(text: str) -> str:
    out, skip = [], False
    for ln in text.splitlines():
        if ln == GDM_MARK:
            skip = True
            continue
        if skip and ln == "WaylandEnable=false":
            skip = False
            continue
        out.append(ln.removeprefix("#antes: "))
    return "\n".join(out) + "\n"


def ensure_xorg() -> str:
    """Pede ao GDM (login do GNOME) que use Xorg. Devolve o aviso a mostrar, ou vazio."""
    current = [s for s in _session_types() if s == "wayland"]
    for f in GDM_FILES:
        if not f.exists():
            continue
        text = f.read_text(encoding="utf-8")
        if re.search(r"^\s*WaylandEnable\s*=\s*false", text, re.M):
            break
        if not has_xorg():
            return ("Este Linux so oferece sessao Wayland, que nao permite gravar a tela. "
                    "Instale uma sessao Xorg (ex.: sudo apt install xfce4) e escolha-a na tela de login.")
        f.write_text(gdm_without_wayland(text), encoding="utf-8")
        return "Login ajustado de Wayland para Xorg. REINICIE O COMPUTADOR para a gravacao da tela comecar."
    if current:
        return ("A sessao atual e Wayland, que nao permite gravar a tela. " +
                ("Saia e escolha a opcao 'Xorg'/'X11' na tela de login (ou reinicie o computador)."
                 if has_xorg() else "Instale uma sessao Xorg (ex.: sudo apt install xfce4)."))
    return ""


def ensure_xorg_hint() -> str:
    return ("nao permite gravar a tela; " + ("reinicie o computador para entrar com Xorg" if has_xorg()
                                             else "instale uma sessao Xorg (ex.: sudo apt install xfce4)"))


def restore_wayland() -> None:
    for f in GDM_FILES:
        with contextlib.suppress(OSError):
            text = f.read_text(encoding="utf-8")
            if GDM_MARK in text:
                f.write_text(gdm_restored(text), encoding="utf-8")


def _session_types() -> list[str]:
    with contextlib.suppress(Exception):
        r = _run("loginctl", "list-sessions", "--no-legend", timeout=15)
        return [parse_show(_run("loginctl", "show-session", ln.split()[0], "-pType", timeout=15).stdout).get("Type", "")
                for ln in r.stdout.splitlines() if ln.split()]
    return []


# ---------------------------------------------------------------- firewall

def nft_rules(nvr_ip: str, ports: list[int]) -> str:
    allowed = nvr_ip or "{ " + ", ".join(PRIVATE_NETS) + " }"
    dports = "{ " + ", ".join(str(p) for p in sorted(set(ports))) + " }"
    return (f"table inet {NFT_TABLE} {{}}\ndelete table inet {NFT_TABLE}\n"
            f"table inet {NFT_TABLE} {{\n  chain input {{\n"
            "    type filter hook input priority -5; policy accept;\n"
            '    iif "lo" accept\n'
            f"    tcp dport {dports} ip saddr != {allowed} drop\n"
            f"    tcp dport {dports} meta nfproto ipv6 drop\n  }}\n}}\n")


def restrict_ports(nvr_ip: str, ports: list[int]) -> None:
    """Só o NVR (ou a rede local, sem IP informado) alcança a câmera. Tabela própria do nftables: não
    mexe nas regras que já existem e vale enquanto o serviço roda."""
    nft = shutil.which("nft") or "/usr/sbin/nft"
    try:
        r = _run(nft, "-f", "-", input=nft_rules(nvr_ip, ports), timeout=20)
        if r.returncode == 0:
            log.info("Firewall: portas %s liberadas so para %s", ports, nvr_ip or "a rede local")
            return
        err = r.stderr.strip()
    except OSError as exc:
        err = str(exc)
    log.error("Nao foi possivel restringir as portas ao NVR (a senha continua valendo): %s", err)


def unrestrict_ports() -> None:
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        _run(shutil.which("nft") or "/usr/sbin/nft", "delete", "table", "inet", NFT_TABLE, timeout=20)


def _opened_file() -> Path:
    return DATA_DIR / "firewall.json"


def open_ports(nvr_ip: str, tcp: list[int]) -> None:
    """Se houver ufw ou firewalld ligado, abre as portas para o NVR (e desfaz o que abriu antes)."""
    close_ports()
    sources = [nvr_ip] if nvr_ip else list(PRIVATE_NETS)
    rules = [(s, p, "tcp") for s in sources for p in sorted(set(tcp))] + [(s, 3702, "udp") for s in sources]
    undo: list[list[str]] = []
    if shutil.which("ufw") and "Status: active" in _run("ufw", "status").stdout:
        for src, port, proto in rules:
            rule = ["allow", "proto", proto, "from", src, "to", "any", "port", str(port)]
            if _run("ufw", *rule).returncode:
                raise OSError(f"o ufw recusou liberar a porta {port}")
            undo.append(["ufw", "--force", "delete", *rule])
    elif shutil.which("firewall-cmd") and _run("firewall-cmd", "--state").returncode == 0:
        for src, port, proto in rules:
            rich = f'rule family="ipv4" source address="{src}" port port="{port}" protocol="{proto}" accept'
            for perm in ([], ["--permanent"]):
                if _run("firewall-cmd", *perm, f"--add-rich-rule={rich}").returncode:
                    raise OSError(f"o firewalld recusou liberar a porta {port}")
                undo.append(["firewall-cmd", *perm, f"--remove-rich-rule={rich}"])
    _opened_file().write_text(json.dumps(undo), encoding="utf-8")


def close_ports() -> None:
    try:
        undo = json.loads(_opened_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for cmd in undo:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            _run(*cmd)
    _opened_file().unlink(missing_ok=True)


# ---------------------------------------------------------------- serviço (systemd)

def service_state() -> str:
    """active, inactive, failed, activating... ou vazio se não instalado."""
    s = parse_show(_run("systemctl", "show", UNIT, "-pLoadState", "-pActiveState").stdout)
    return s.get("ActiveState", "") if s.get("LoadState") == "loaded" else ""


def start_service() -> tuple[bool, str]:
    _run("systemctl", "enable", UNIT)
    _run("systemctl", "reset-failed", UNIT)
    r = _run("systemctl", "restart", UNIT, timeout=90)
    time.sleep(2)  # Type=simple: o systemd responde antes de o programa carregar
    state = service_state()
    if r.returncode == 0 and state == "active":
        return True, "Servico em execucao."
    return False, f"O servico nao ficou em execucao (estado={state or 'nao instalado'}): {r.stderr.strip()}"


def stop_service() -> None:
    _run("systemctl", "stop", UNIT, timeout=90)


def uninstall() -> None:
    """Desfaz o que a configuração mudou no sistema (chamado pelo pacote ao ser removido)."""
    _run("systemctl", "disable", "--now", UNIT, timeout=90)
    close_ports()
    unrestrict_ports()
    restore_wayland()


# ---------------------------------------------------------------- administrador

def elevate(args: list[str]) -> bool:
    """True se já é root; senão reabre o programa pela janela de senha do sistema (pkexec)."""
    if os.geteuid() == 0:
        return True
    pkexec = shutil.which("pkexec")
    if not pkexec:
        print("Execute com sudo: sudo screencam-onvif " + " ".join(args))
        return False
    os.execv(pkexec, [pkexec, sys.executable, *args])


def real_user() -> pwd.struct_passwd | None:
    """Quem abriu o programa com sudo/pkexec."""
    uid = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    try:
        return pwd.getpwuid(int(uid)) if uid else None
    except (KeyError, ValueError):
        return None


def report_dir() -> Path:
    who = real_user()
    home = Path(who.pw_dir) if who else Path.home()
    with contextlib.suppress(OSError):
        m = re.search(r'^XDG_DESKTOP_DIR="\$HOME/(.+)"', (home / ".config/user-dirs.dirs").read_text(), re.M)
        if m and (home / m[1]).is_dir():
            return home / m[1]
    for name in ("Desktop", "Área de Trabalho", "Área de trabalho"):
        if (home / name).is_dir():
            return home / name
    return home
