"""Simula o que o NVR faz ao adicionar a câmera: login ONVIF e leitura do vídeo por RTSP.

Usa somente a biblioteca padrão. Permite separar "a câmera recusa o login" de "o NVR não
chega até aqui" sem depender do gravador.
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import os
import re
import socket
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from urllib.parse import urlsplit

OK, WARN, FAIL = "OK", "AVISO", "FALHA"
_WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
_WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
_PROFILE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
_DEV = "http://www.onvif.org/ver10/device/wsdl"
_MED = "http://www.onvif.org/ver10/media/wsdl"


@dataclass
class Item:
    level: str
    title: str
    detail: str = ""

    def __str__(self) -> str:
        return f"[{self.level}] {self.title}" + (f" - {self.detail}" if self.detail else "")


def digest_header(challenge: str, method: str, uri: str, user: str, password: str) -> str:
    """Resposta HTTP/RTSP Digest (MD5 ou SHA-256, com ou sem qop)."""
    p = {k.lower(): a or b for k, a, b in re.findall(r'([\w-]+)=(?:"([^"]*)"|([^\s,]+))', challenge)}
    algo = p.get("algorithm", "MD5")
    fn = hashlib.sha256 if algo.upper().startswith("SHA-256") else hashlib.md5

    def h(text: str) -> str:
        return fn(text.encode()).hexdigest()

    realm, nonce = p.get("realm", ""), p.get("nonce", "")
    ha1, ha2 = h(f"{user}:{realm}:{password}"), h(f"{method}:{uri}")
    out = f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}"'
    if "auth" in [q.strip() for q in p.get("qop", "").split(",")]:
        cnonce = os.urandom(8).hex()
        out += (f', qop=auth, nc=00000001, cnonce="{cnonce}", '
                f'response="{h(f"{ha1}:{nonce}:00000001:{cnonce}:auth:{ha2}")}"')
    else:
        out += f', response="{h(f"{ha1}:{nonce}:{ha2}")}"'
    if "algorithm" in p:
        out += f", algorithm={algo}"
    if "opaque" in p:
        out += f', opaque="{p["opaque"]}"'
    return out


def soap(host: str, port: int, path: str, body: str, user: str = "", password: str = "",
         timeout: float = 8) -> tuple[int, str]:
    from xml.sax.saxutils import escape
    header = ""
    if user:
        nonce = os.urandom(16)
        created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        dig = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
        header = (f'<s:Header><Security xmlns="{_WSSE}"><UsernameToken><Username>{escape(user)}</Username>'
                  f'<Password Type="{_PROFILE}#PasswordDigest">{dig}</Password>'
                  f"<Nonce>{base64.b64encode(nonce).decode()}</Nonce>"
                  f'<Created xmlns="{_WSU}">{created}</Created></UsernameToken></Security></s:Header>')
    env = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope">'
           f"{header}<s:Body>{body}</s:Body></s:Envelope>")
    c = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        c.request("POST", path, env.encode(), {"Content-Type": "application/soap+xml; charset=utf-8"})
        r = c.getresponse()
        return r.status, r.read().decode("utf-8", "replace")
    finally:
        c.close()


def _rtsp_request(sock: socket.socket, method: str, url: str, cseq: int, auth: str = "") -> tuple[int, dict, str]:
    req = f"{method} {url} RTSP/1.0\r\nCSeq: {cseq}\r\nUser-Agent: ScreenCam-Teste\r\nAccept: application/sdp\r\n"
    sock.sendall((req + (f"Authorization: {auth}\r\n" if auth else "") + "\r\n").encode())
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise OSError("conexao RTSP fechada pelo servidor")
        data += chunk
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("utf-8", "replace").split("\r\n")
    headers: dict[str, list[str]] = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        headers.setdefault(k.strip().lower(), []).append(v.strip())
    want = int(headers.get("content-length", ["0"])[0])
    while len(body) < want:
        chunk = sock.recv(4096)
        if not chunk:
            break
        body += chunk
    return int(lines[0].split()[1]), headers, body.decode("utf-8", "replace")


def rtsp_describe(url: str, user: str, password: str, scheme: str = "digest",
                  timeout: float = 8) -> tuple[int, str, bool]:
    """DESCRIBE como o NVR faz. Retorna (status, sdp, servidor_exigiu_login)."""
    u = urlsplit(url)
    with socket.create_connection((u.hostname, u.port or 554), timeout=timeout) as s:
        status, headers, body = _rtsp_request(s, "DESCRIBE", url, 1)
        if status != 401:
            return status, body, False
        ch = next((c for c in headers.get("www-authenticate", []) if c.lower().startswith(scheme)), "")
        if not ch:
            return 401, "", True
        auth = digest_header(ch, "DESCRIBE", url, user, password) if scheme == "digest" else \
            "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()
        status, _, body = _rtsp_request(s, "DESCRIBE", url, 2, auth)
        return status, body, True


def check_camera(host: str, port: int, user: str, password: str, require_video: bool = False,
                 wait_video: float = 0,
                 reason_fn=None) -> list[Item]:
    """Executa, na ordem, os passos que o NVR faz. Para no primeiro que impede os seguintes."""
    out: list[Item] = []

    def add(level: str, title: str, detail: str = "") -> None:
        out.append(Item(level, title, detail))

    dev = "/onvif/device_service"
    try:
        st, body = soap(host, port, dev, f'<GetSystemDateAndTime xmlns="{_DEV}"/>')
    except OSError as exc:
        add(FAIL, f"Porta ONVIF {port}", f"sem resposta em {host}: {exc}")
        return out
    if st != 200 or "SystemDateAndTime" not in body:
        add(FAIL, f"Porta ONVIF {port}", f"quem responde em {host}:{port} nao e a camera (HTTP {st}); "
                                         "outro programa, como o IIS, pode estar usando essa porta")
        return out
    add(OK, f"Camera responde em {host}:{port}")

    info = f'<GetDeviceInformation xmlns="{_DEV}"/>'
    st, body = soap(host, port, dev, info, user, password)
    if st != 200:
        add(FAIL, "Login ONVIF", f"recusado para o usuario '{user}' (HTTP {st})")
        return out
    add(OK, "Login ONVIF", f"usuario '{user}' aceito")

    st, body = soap(host, port, "/onvif/media_service", f'<GetProfiles xmlns="{_MED}"/>', user, password)
    m = re.search(r'Profiles[^>]*token="([^"]+)"', body)
    if st != 200 or not m:
        add(FAIL, "Perfil de video", f"GetProfiles falhou (HTTP {st})")
        return out
    st, body = soap(host, port, "/onvif/media_service",
                    f'<GetStreamUri xmlns="{_MED}"><ProfileToken>{m[1]}</ProfileToken></GetStreamUri>', user, password)
    try:
        url = next((e.text or "" for e in ET.fromstring(body).iter() if e.tag.endswith("}Uri")), "")
    except ET.ParseError:
        url = ""
    if not url:
        add(FAIL, "Endereco do video", f"GetStreamUri falhou (HTTP {st})")
        return out
    add(OK, "Endereco do video", url)

    deadline = time.monotonic() + wait_video
    while True:
        try:
            st, sdp, asked = rtsp_describe(url, user, password)
        except OSError as exc:
            st, sdp, asked = 0, str(exc), False
        if st == 200 or st == 401 or time.monotonic() >= deadline:
            break
        time.sleep(2)
    if st == 0:
        add(FAIL, "Servidor de video (RTSP)", f"sem resposta: {sdp}")
    elif st == 401:
        add(FAIL, "Login no video (RTSP)", f"recusado para o usuario '{user}'")
    else:
        add(OK, "Login no video (RTSP)", "aceito" if asked else "liberado sem senha (acesso pelo proprio PC)")
        if st == 200 and "m=video" in sdp:
            codec = "H.265" if "H265" in sdp else "H.264" if "H264" in sdp else "codec desconhecido"
            add(OK, "Video", codec + (" com audio" if "m=audio" in sdp else " sem audio"))
        else:
            why = reason_fn() if reason_fn else ""
            add(FAIL if require_video else WARN, "Video", "nenhuma imagem sendo transmitida: "
                + (why or "precisa haver um usuario conectado, com a tela desbloqueada"))
    return out
