"""Cadastra este PC como câmera no NVR Hikvision, pela API do próprio gravador (ISAPI).

Usa o login de ADMINISTRADOR DO GRAVADOR, que é diferente do login da câmera. Ele fica só na
memória. Cada ação faz uma única tentativa de login: o Hikvision bloqueia o acesso após
algumas senhas erradas.
"""
from __future__ import annotations

import http.client
import re
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from .nvrcheck import digest_header

CHANNELS = "/ISAPI/ContentMgmt/InputProxy/channels"
_XML = '<?xml version="1.0" encoding="UTF-8"?>\n'


class NvrError(Exception):
    pass


def _find(el: ET.Element | None, name: str) -> str:
    """Texto do primeiro elemento ``name``, ignorando o namespace (varia por firmware)."""
    if el is None:
        return ""
    return next(((e.text or "").strip() for e in el.iter() if e.tag.rsplit("}", 1)[-1] == name), "")


def _parse(text: str) -> ET.Element | None:
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        return None


class HikvisionNvr:
    def __init__(self, ip: str, port: int, user: str, password: str, timeout: float = 10):
        self.ip, self.port, self.user, self.password, self.timeout = ip, port, user, password, timeout

    def _once(self, method: str, path: str, body: str, auth: str) -> tuple[int, str, list[str]]:
        c = http.client.HTTPConnection(self.ip, self.port, timeout=self.timeout)
        try:
            headers = {"Content-Type": "application/xml; charset=UTF-8"}
            if auth:
                headers["Authorization"] = auth
            c.request(method, path, body.encode() if body else None, headers)
            r = c.getresponse()
            return r.status, r.read().decode("utf-8", "replace"), r.headers.get_all("WWW-Authenticate") or []
        except (OSError, http.client.HTTPException) as exc:
            raise NvrError(f"o gravador nao respondeu em {self.ip}:{self.port} ({exc}). Use a porta HTTP do "
                           "gravador (normalmente 80), a mesma da pagina web dele; a 8000 e de outro protocolo.") from exc
        finally:
            c.close()

    def request(self, method: str, path: str, body: str = "") -> ET.Element | None:
        # a 1a chamada, sem senha, so obtem o desafio; a 2a leva o login. Nunca ha uma 3a.
        status, text, challenges = self._once(method, path, "", "")
        if status == 401:
            ch = next((c for c in challenges if c.lower().startswith("digest")), "")
            if not ch:
                raise NvrError("o gravador nao oferece login Digest; habilite 'digest' em Seguranca > Autenticacao.")
            status, text, _ = self._once(method, path, body,
                                         digest_header(ch, method, path, self.user, self.password))
        elif body:
            raise NvrError(f"resposta inesperada do gravador (HTTP {status}); ele e um Hikvision?")
        root = _parse(text)
        if status == 401:
            left = _find(root, "retryLoginTime")
            if _find(root, "lockStatus") == "lock":
                raise NvrError("o gravador BLOQUEOU este PC por excesso de senhas erradas; aguarde "
                               f"{_find(root, 'unlockTime') or 'alguns'} segundos e tente de novo.")
            raise NvrError("usuario ou senha do GRAVADOR incorretos"
                           + (f" (restam {left} tentativas antes do bloqueio)" if left else "")
                           + ". Aqui vai o login do gravador, nao o da camera.")
        if status >= 400:
            why = _find(root, "subStatusCode") or _find(root, "statusString") or f"HTTP {status}"
            hint = {403: " (o usuario do gravador nao tem permissao de configuracao)",
                    404: " (este gravador nao oferece essa funcao; cadastre a camera pela tela dele)"}.get(status, "")
            raise NvrError(f"o gravador recusou a operacao: {why}{hint}")
        return root

    def info(self) -> str:
        r = self.request("GET", "/ISAPI/System/deviceInfo")
        if not _find(r, "model"):
            raise NvrError("o equipamento respondeu, mas nao parece ser um gravador Hikvision.")
        return f"{_find(r, 'model')} - firmware {_find(r, 'firmwareVersion')}"

    def channels(self) -> list[dict]:
        root = self.request("GET", CHANNELS)
        return [{"id": int(_find(ch, "id") or 0), "ip": _find(ch, "ipAddress"), "name": _find(ch, "name")}
                for ch in (root if root is not None else []) if ch.tag.endswith("InputProxyChannel")]

    def register(self, cam_ip: str, cam_port: int, user: str, password: str, name: str) -> tuple[int, bool]:
        """Adiciona a câmera, ou atualiza o canal que já usa este IP. Retorna (canal, criado)."""
        existing = self.channels()
        mine = next((c for c in existing if c["ip"] == cam_ip), None)
        used = {c["id"] for c in existing}
        cid = mine["id"] if mine else next(i for i in range(1, 1025) if i not in used)
        name = re.sub(r"[^A-Za-z0-9 _.-]", "", name)[:32] or "ScreenCam"
        body = (f'{_XML}<InputProxyChannel version="1.0" xmlns="http://www.hikvision.com/ver20/XMLSchema">'
                f"<id>{cid}</id><name>{escape(name)}</name><sourceInputPortDescriptor>"
                "<proxyProtocol>ONVIF</proxyProtocol><addressingFormatType>ipaddress</addressingFormatType>"
                f"<ipAddress>{escape(cam_ip)}</ipAddress><managePortNo>{cam_port}</managePortNo>"
                f"<srcInputPort>1</srcInputPort><userName>{escape(user)}</userName>"
                f"<password>{escape(password)}</password><streamType>auto</streamType>"
                "</sourceInputPortDescriptor></InputProxyChannel>")
        self.request("PUT" if mine else "POST", f"{CHANNELS}/{cid}" if mine else CHANNELS, body)
        # confirma lendo de volta: alguns firmwares escolhem outro numero de canal
        now = next((c for c in self.channels() if c["ip"] == cam_ip), None)
        if not now:
            raise NvrError("o gravador aceitou o pedido, mas a camera nao apareceu na lista de canais.")
        return now["id"], mine is None

    def status(self, cid: int) -> tuple[bool, str]:
        """(online, motivo) do canal, segundo o próprio gravador."""
        r = self.request("GET", f"{CHANNELS}/{cid}/status")
        return _find(r, "online").lower() == "true", _find(r, "chanDetectResult") or "sem detalhe"
