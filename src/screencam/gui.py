"""Tela "Configurar câmera e NVR" (tkinter), para o administrador do PC."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from . import setup
from .config import APP_VERSION
from .hikvision import NvrError
from .nvrcheck import FAIL, OK
from .winapi import IS_WINDOWS

BLUE, GREEN, RED, AMBER = "#1f4e79", "#1b7f3b", "#b3261e", "#8a5a00"


class ConfigWindow:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.busy = False
        root.title(f"ScreenCam ONVIF {APP_VERSION} - Configurar câmera e NVR")
        root.minsize(900, 640)
        s = setup.current_settings()
        self._has_password = bool(s["password"])
        self.v = {k: tk.StringVar(value=str(s[k])) for k in ("nvr_ip", "onvif_port", "rtsp_port", "username")}
        self.v["password"] = tk.StringVar()
        self.v["codec"] = tk.StringVar(value="H.265" if s["codec"] == "h265" else "H.264")
        self.v["nvr_port"] = tk.StringVar(value="80")
        self.v["nvr_user"] = tk.StringVar(value="admin")
        self.v["nvr_pass"] = tk.StringVar()
        self.show = tk.BooleanVar()
        self.address = tk.StringVar()
        self._build()
        self._refresh_address()
        self._poll()
        self._load_access()

    # ------------------------------------------------------------ layout
    def _field(self, box, row: int, label: str, key: str, secret: bool = False, hint: str = "") -> ttk.Entry:
        ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", padx=(10, 6), pady=4)
        e = ttk.Entry(box, textvariable=self.v[key], width=24, show="•" if secret else "")
        e.grid(row=row, column=1, sticky="ew", padx=(0, 10), pady=4)
        if hint:
            ttk.Label(box, text=hint, foreground="#555", wraplength=330).grid(
                row=row + 1, column=0, columnspan=2, sticky="w", padx=10)
        return e

    def _build(self) -> None:
        r = self.root
        r.columnconfigure((0, 1), weight=1, uniform="c")
        r.rowconfigure(2, weight=1)

        cam = ttk.LabelFrame(r, text=" 1. Câmera (este PC) ")
        cam.grid(row=0, column=0, sticky="nsew", padx=(12, 6), pady=(12, 6))
        cam.columnconfigure(1, weight=1)
        self._field(cam, 0, "IP do NVR", "nvr_ip")
        self._field(cam, 1, "Porta ONVIF", "onvif_port")
        self._field(cam, 2, "Usuário da câmera", "username")
        pw = self._field(cam, 3, "Senha da câmera", "password", True,
                         "10 a 16 caracteres, sem acentos nem espaços."
                         + (" Em branco mantém a atual." if self._has_password else ""))
        ttk.Checkbutton(cam, text="Mostrar senha", variable=self.show,
                        command=lambda: pw.config(show="" if self.show.get() else "•")).grid(
            row=5, column=1, sticky="w")
        self._field(cam, 6, "Porta RTSP (vídeo)", "rtsp_port")
        ttk.Label(cam, text="Compressão").grid(row=7, column=0, sticky="w", padx=(10, 6), pady=4)
        ttk.Combobox(cam, textvariable=self.v["codec"], values=("H.265", "H.264"), state="readonly",
                     width=8).grid(row=7, column=1, sticky="w")
        row = ttk.Frame(cam)
        row.grid(row=8, column=0, columnspan=2, sticky="ew", padx=10, pady=10)
        self.b_save = ttk.Button(row, text="Salvar e testar", command=self.save)
        self.b_test = ttk.Button(row, text="Só testar", command=self.test)
        self.b_save.pack(side="left")
        self.b_test.pack(side="left", padx=8)
        self.b_report = ttk.Button(row, text="Gerar relatório", command=self.report)
        self.b_report.pack(side="left")

        nvr = ttk.LabelFrame(r, text=" 2. Gravador (NVR) ")
        nvr.grid(row=0, column=1, sticky="nsew", padx=(6, 12), pady=(12, 6))
        nvr.columnconfigure(1, weight=1)
        ttk.Label(nvr, text="Para cadastrar pela tela do gravador, use:").grid(
            row=0, column=0, columnspan=2, sticky="w", padx=10, pady=(6, 0))
        ttk.Label(nvr, textvariable=self.address, foreground=BLUE, font=("Consolas" if IS_WINDOWS else "DejaVu Sans Mono", 10), justify="left").grid(
            row=1, column=0, columnspan=2, sticky="w", padx=10, pady=4)
        ttk.Separator(nvr).grid(row=2, column=0, columnspan=2, sticky="ew", padx=10, pady=6)
        ttk.Label(nvr, text="Ou cadastre daqui (Hikvision), com o login do gravador:").grid(
            row=3, column=0, columnspan=2, sticky="w", padx=10)
        self._field(nvr, 4, "Porta HTTP do NVR", "nvr_port")
        self._field(nvr, 5, "Usuário do NVR", "nvr_user")
        self._field(nvr, 6, "Senha do NVR", "nvr_pass", True,
                    "Não é gravada. É diferente da senha da câmera; muitos erros seguidos bloqueiam o gravador.")
        self.b_reg = ttk.Button(nvr, text="Cadastrar no gravador", command=self.register)
        self.b_reg.grid(row=8, column=0, columnspan=2, sticky="w", padx=10, pady=10)

        self.state = ttk.Label(r, text="", foreground=BLUE)
        self.state.grid(row=1, column=0, columnspan=2, sticky="w", padx=14)

        tabs = ttk.Notebook(r)
        tabs.grid(row=2, column=0, columnspan=2, sticky="nsew", padx=12, pady=(4, 12))
        res = ttk.Frame(tabs)
        self.out = tk.Text(res, height=12, wrap="word", state="disabled", font=("Segoe UI", 10) if IS_WINDOWS else "TkDefaultFont", padx=8, pady=6)
        self.out.pack(fill="both", expand=True)
        for tag, color in ((OK, GREEN), (FAIL, RED), ("AVISO", AMBER), ("info", BLUE)):
            self.out.tag_configure(tag, foreground=color)
        tabs.add(res, text="Resultado")
        acc = ttk.Frame(tabs)
        cols = (("last", "Última vez", 160), ("ip", "Origem", 110), ("service", "Serviço", 65),
                ("result", "Resultado", 85), ("reason", "Motivo", 360), ("count", "Vezes", 50))
        self.tree = ttk.Treeview(acc, columns=[c[0] for c in cols], show="headings", height=10)
        for key, title, width in cols:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, stretch=key == "reason")
        self.tree.tag_configure("bad", foreground=RED)
        self.tree.tag_configure("good", foreground=GREEN)
        self.tree.pack(fill="both", expand=True)
        tabs.add(acc, text="Tentativas de acesso do NVR")

    # ------------------------------------------------------------ saída
    def write(self, text: str, tag: str = "") -> None:
        self.out.config(state="normal")
        self.out.insert("end", text + "\n", tag)
        self.out.see("end")
        self.out.config(state="disabled")

    def clear(self) -> None:
        self.out.config(state="normal")
        self.out.delete("1.0", "end")
        self.out.config(state="disabled")

    def _refresh_address(self) -> None:
        ip, port = setup.camera_address(self.v["nvr_ip"].get().strip())
        self.my_ip = ip
        self.address.set(f"IP da câmera : {ip}\nProtocolo    : ONVIF\nPorta        : {port}\n"
                         f"Usuário      : {self.v['username'].get()}\nSenha        : a senha da câmera")

    def _load_access(self) -> None:
        rows = setup.read_runtime("acessos") or []
        mine = ("127.0.0.1", "::1", self.my_ip)
        self.tree.delete(*self.tree.get_children())
        for e in rows:
            origin = "este PC" if e["ip"] in mine else e["ip"]
            self.tree.insert("", "end", tags=("good" if e["ok"] else "bad",), values=(
                e["last"], origin, e["service"], "aceito" if e["ok"] else "RECUSADO", e["reason"], e["count"]))
        if not rows:
            self.tree.insert("", "end", values=("", "", "", "", "Nenhum acesso até agora: o NVR ainda não chegou a este PC.", ""))
        self.root.after(3000, self._load_access)

    # ------------------------------------------------------------ tarefas (fora da thread da tela)
    def _run(self, title: str, work) -> None:
        if self.busy:
            return
        self.busy = True
        for b in (self.b_save, self.b_test, self.b_reg, self.b_report):
            b.state(["disabled"])
        self.clear()
        self.state.config(text=title)

        def job():
            try:
                work(lambda text, tag="info": self.events.put(("line", text, tag)))
            except (setup.SetupError, NvrError) as exc:
                self.events.put(("line", f"[{FAIL}] {exc}", FAIL))
            except Exception as exc:
                self.events.put(("line", f"[{FAIL}] erro inesperado: {type(exc).__name__}: {exc}", FAIL))
            self.events.put(("done", title.startswith("Cadastrando")))
        threading.Thread(target=job, daemon=True).start()

    def _poll(self) -> None:
        while not self.events.empty():
            ev = self.events.get()
            if ev[0] == "line":
                self.write(ev[1], ev[2])
            else:
                self.busy = False
                self.state.config(text="")
                for b in (self.b_save, self.b_test, self.b_reg, self.b_report):
                    b.state(["!disabled"])
                self._refresh_address()
                if ev[1]:  # o cadastro pode ter trocado a compressao
                    self.v["codec"].set("H.265" if setup.current_settings()["codec"] == "h265" else "H.264")
        self.root.after(100, self._poll)

    def _settings(self) -> dict | None:
        s = {k: self.v[k].get().strip() for k in ("nvr_ip", "username")}
        s["password"] = self.v["password"].get() or setup.current_settings()["password"]
        s["codec"] = "h265" if self.v["codec"].get() == "H.265" else "h264"
        try:
            s["onvif_port"], s["rtsp_port"] = int(self.v["onvif_port"].get()), int(self.v["rtsp_port"].get())
            setup.validate(s)
        except (ValueError, setup.SetupError) as exc:
            text = str(exc) if isinstance(exc, setup.SetupError) else "As portas devem ser números."
            messagebox.showerror("Confira os dados", text, parent=self.root)
            return None
        return s

    @staticmethod
    def _report(say, require_video: bool = False) -> bool:
        say("Testando a câmera (até 1 minuto)...")
        items = setup.test_camera(require_video)
        for i in items:
            say(str(i), i.level)
        ok = not any(i.level == FAIL for i in items)
        if any(i.title == "Video" and i.level != OK for i in items):
            say("O login está certo, mas este PC não está gerando imagem. O gravador só fica online com imagem.")
        elif ok:
            say("A câmera aceita o login e transmite a imagem. Se o NVR ainda recusar, veja a aba \"Tentativas de acesso do NVR\".")
        return ok

    def save(self) -> None:
        s = self._settings()
        if s:
            def work(say):
                setup.apply_settings(s, say)
                self._report(say)
            self._run("Aplicando...", work)

    def test(self) -> None:
        self._run("Testando como se fosse o NVR...", lambda say: self._report(say))

    def register(self) -> None:
        ip = self.v["nvr_ip"].get().strip()
        user, pw, port = self.v["nvr_user"].get().strip(), self.v["nvr_pass"].get(), self.v["nvr_port"].get().strip()
        if not (ip and user and pw and port.isdigit()):
            messagebox.showerror("Confira os dados", "Informe o IP do NVR, a porta HTTP, o usuário e a senha do gravador.",
                                 parent=self.root)
            return

        def work(say):
            if not self._report(say, True):
                raise setup.SetupError("corrija a câmera antes de cadastrar no gravador. "
                                       "Se não conseguir, use \"Gerar relatório\".")
            setup.register_on_nvr(ip, int(port), user, pw, say)
        self._run("Cadastrando no gravador...", work)

    def report(self) -> None:
        def work(say):
            path = setup.make_report()
            say(f"[{OK}] Relatório salvo: {path}", OK)
            say("Ele não contém senhas. Inclui nome do PC, usuário e IPs da rede.")
        self._run("Gerando o relatório (até 2 minutos)...", work)


def main() -> int:
    root = tk.Tk()
    try:
        ttk.Style(root).theme_use("vista" if IS_WINDOWS else "clam")
    except tk.TclError:
        pass
    ConfigWindow(root)
    root.mainloop()
    return 0
