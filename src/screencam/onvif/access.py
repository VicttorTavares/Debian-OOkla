"""Registro de quem tentou acessar a câmera e por que foi aceito ou recusado.

É a resposta para "o NVR não autentica": mostra se o gravador chegou até este PC,
em qual porta, e o motivo exato da recusa. Nunca registra senhas.
"""
from __future__ import annotations

import hmac
import json
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)
MAX_ENTRIES = 60
LOGIN_VALID = 24 * 3600.0  # quanto vale, para o video, um login ONVIF aceito


class AccessLog:
    def __init__(self, path: Path | None = None):
        self.path = path
        self._entries: dict[tuple, dict] = {}
        self._lock = threading.Lock()
        self._last_flush = 0.0
        self._logins: dict[str, float] = {}  # ip -> ultimo login ONVIF aceito
        self._timer: threading.Timer | None = None

    def logged_in(self, ip: str) -> None:
        with self._lock:
            self._logins[ip] = time.monotonic()

    def has_login(self, ip: str) -> bool:
        with self._lock:
            at = self._logins.get(ip)
        return at is not None and time.monotonic() - at < LOGIN_VALID

    def record(self, ip: str, service: str, op: str, ok: bool, reason: str = "") -> None:
        key = (ip, service, ok, reason)
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with self._lock:
            e = self._entries.pop(key, None)
            first = e is None
            if first:
                e = {"ip": ip, "service": service, "ok": ok, "reason": reason, "first": now, "count": 0}
            e.update(last=now, op=op, count=e["count"] + 1)
            self._entries[key] = e  # reinserido no fim: ordem = mais recente por último
            while len(self._entries) > MAX_ENTRIES:
                del self._entries[next(iter(self._entries))]
        if first or not ok:
            log.log(logging.INFO if ok else logging.WARNING, "ACESSO %s de %s (%s): %s%s", service, ip, op,
                    "aceito" if ok else "RECUSADO", f" - {reason}" if reason else "")
        self._schedule()

    def entries(self) -> list[dict]:
        with self._lock:
            return [dict(e) for e in reversed(self._entries.values())]

    def _schedule(self) -> None:
        """Grava no máximo uma vez por segundo (o NVR faz muitas chamadas)."""
        if not self.path:
            return
        with self._lock:
            if self._timer is not None:
                return
            self._timer = threading.Timer(max(0.0, 1.0 - (time.monotonic() - self._last_flush)), self.flush)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        with self._lock:
            self._timer = None
            self._last_flush = time.monotonic()
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.entries(), ensure_ascii=False), encoding="utf-8")
        except OSError:
            log.debug("Nao foi possivel gravar %s", self.path, exc_info=True)


def video_allowed(cfg, access: AccessLog, req: dict) -> bool:
    """Decide quem pode ler ou publicar o video (consultado pelo MediaMTX a cada conexao).

    Quem ja provou a senha por ONVIF le o video a partir do mesmo IP. Motivo: firmwares Hikvision
    antigos (ex.: DS-7108NI, V3.4.96) assinam o SETUP com um endereco diferente do pedido, e o
    MediaMTX responde "authentication failed" com a senha certa. Os demais informam usuario e senha.
    """
    from .auth import refusal_reason
    ip, user, password = (str(req.get(k) or "") for k in ("ip", "user", "password"))
    local = ip in ("127.0.0.1", "::1")
    if req.get("action") != "read":
        return local and req.get("action") == "publish"
    a = cfg.auth
    if local or not a.enabled:
        return True
    if not a.password:
        return False
    if password:
        if user == a.username and hmac.compare_digest(password.encode(), a.password.encode()):
            return True
        access.record(ip, "VIDEO", "RTSP", False, refusal_reason(user, a.username, a.password))
        return False
    if access.has_login(ip):
        return True
    if user:
        access.record(ip, "VIDEO", "RTSP", False, "este equipamento ainda nao fez login por ONVIF; "
                                                  "cadastre a camera como ONVIF")
    return False
