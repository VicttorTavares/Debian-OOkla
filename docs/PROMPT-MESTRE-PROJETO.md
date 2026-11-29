# PROMPT MESTRE — ScreenCam ONVIF (do zero até a v1.6.0 e além)

Use este documento como prompt inicial de um agente (Claude Code) para **reconstruir o projeto do zero** ou
**continuá-lo** a partir do estado atual. Ele reúne o pedido original, as decisões do usuário, a arquitetura,
cada etapa com critérios de aceite, os valores técnicos, os testes e os erros que já custaram tempo.
Nenhum segredo está aqui: use os placeholders `{{...}}` e peça os valores ao usuário.

---

## 1. Papel e objetivo
Você é um engenheiro de software sênior. Entregue um **software para Windows** que transforma o computador em uma
**câmera IP ONVIF**: grava a **tela com áudio**, acionado pelo **movimento do mouse ou pela primeira tecla**, e é
**cadastrado em um NVR** (Hikvision e Intelbras) como uma câmera comum. Entregue também **instalador, testes,
documentação e um caminho de reparo**, e prove o funcionamento em **Windows real** (esteira de CI), não só em Linux.

## 2. Pedido original e decisões do usuário (requisitos)
**Pedido:** *"Software que se instale no Windows, grave a tela a cada movimento do mouse ou primeira tecla digitada,
com imagem e áudio, registrado como câmera IP em um NVR que aceite ONVIF."* O usuário autorizou perguntas e sugestões.

| # | Requisito / decisão | Origem |
|---|---|---|
| R1 | Tela + **áudio dos dois**: som do sistema **e** microfone | resposta do usuário |
| R2 | NVRs: **Hikvision** e **Intelbras** (todos com H.265) | resposta |
| R3 | **Menor consumo de armazenamento** → compressão **H.265** | pedido |
| R4 | Usuário comum **não pode fechar** o programa; oculto; só **administrador** para/remove | resposta |
| R5 | Máquinas com **vários usuários**: **todos** gravados, no **mesmo canal** (um por vez, segue a sessão ativa) | resposta |
| R6 | Senha da câmera com **10 caracteres** (limitação dos gravadores), com confirmação | pedido |
| R7 | Senha **cifrada** no disco (**DPAPI**) | "vamos adotar o DPAPI" |
| R8 | Instalador com campos: **IP do NVR, usuário, senha, portas** (como cadastrar câmera IP no NVR) | pedido |
| R9 | Hikvision no ambiente do usuário: NVR `{{NVR_IP}}`, porta de comunicação `8000`, **porta ONVIF das outras câmeras = 80**, mesma sub-rede | informado |
| R10 | Só comandos de início/controle bastam (sem GUI por ora) | resposta |
| R11 | Documento passo a passo para **instalações futuras** em outras máquinas | pedido |
| R12 | Não gravar **o que é digitado** (só detectar atividade); LGPD tratada na documentação | decisão de projeto |

## 3. Como trabalhar (regras do processo)
1. **Reproduza antes de corrigir** e escreva **teste de regressão** para cada bug.
2. **Honestidade sobre o que foi provado:** diga o que rodou em Linux, o que rodou em Windows real (CI) e o que
   **nunca** foi testado (NVR físico, GPU, placa de som). Não apresente simulação como prova.
3. Use a **esteira do GitHub Actions (Windows real, administrador)** como bancada de testes quando não houver
   acesso ao PC do usuário. Cada ciclo: commit → push → acompanhar o run → ler os logs → corrigir.
4. **Segredos:** nunca em repositório, commit, log ou relatório. Senhas coladas pelo usuário no chat valem ser rotacionadas.
5. Trabalhe em **branch de desenvolvimento**; só avance o `main` (fast-forward) com o build verde; **PR/merge só se o usuário pedir**.
6. Valide contra a **especificação** quando existir (ex.: respostas ONVIF contra o `onvif.xsd`) e contra **cliente real** (`onvif-zeep-async`).
7. Quando algo depender do PC/NVR do usuário e você não puder alcançá-lo, entregue **script de reparo + prompt** para uma sessão rodando lá.
8. Pergunte só quando bloqueado por decisão do usuário; caso contrário escolha o padrão sensato e documente.

## 4. Arquitetura-alvo
```
Sessão do usuário (João, Maria...)            Serviço Windows (SYSTEM, oculto)
┌──────── Agente de captura ───────┐          ┌──────────── ServerCore ─────────────┐
│ gdigrab (tela) ─┐                │          │ MediaMTX (RTSP :8554) ◄─────────────┼─ NVR
│ áudio WASAPI  ──┼► FFmpeg H.265 ─┼─RTSP────►│ Servidor ONVIF (Device/Media/Media2/ │ ◄─ NVR :{{ONVIF_PORT}}
│ GetLastInputInfo┼► atividade ────┼─loopback►│   Events) + WS-Discovery UDP 3702    │
└──────────────────────────────────┘          │ EventBroker (movimento) · Gravação   │
        ▲ injetado/reiniciado pelo serviço     │ SessionManager (WTS) · Controle      │
        └──────────────────────────────────────┴──────────────────────────────────────┘
```
- **Python 3.12** (PyInstaller, console), **FFmpeg** (captura/encode), **MediaMTX v1.21.3** (RTSP), servidor **ONVIF próprio** (SOAP 1.2).
- O serviço (sessão 0) **não enxerga a tela**: um **agente** é lançado em cada sessão ativa com
  `WTSEnumerateSessions` + `WTSQueryUserToken` + `CreateProcessAsUser` (`winsta0\default`), com **stdout/stderr
  redirecionado para arquivo** e **reinício com backoff exponencial** (3 s → 60 s).
- Agente e serviço conversam por **HTTP em 127.0.0.1:8099 com token**; o serviço agrega a atividade de todas as sessões.
  O agente recebe configuração **sem senhas** (`runtime\agent.json`).
- **Layout do repositório:** `src/screencam/` (`app, service, sessions, agent, control, activity, audio, streamer, encoders,
  recorder, snapshot, winapi, dpapi, netutil, doctor, autoregister, config, __main__`, `onvif/{server,events,discovery,auth,xml}`),
  `installer/` (Inno Setup + `config.template.ini`), `scripts/` (`build.ps1`, `reparar.ps1`, `verificar-instalacao.ps1`),
  `tests/`, `docs/`, `.github/workflows/build-windows.yml`.

## 5. Etapas (cada uma com critério de aceite)

**E0 — Descoberta.** Repositório vazio; Linux de desenvolvimento, alvo Windows. Defina a arquitetura acima e faça as perguntas
da seção 2 (NVRs, áudio, ocultação, multiusuário). *Aceite:* requisitos R1–R5 confirmados.

**E1 — v1.0 núcleo.** Captura de tela (`gdigrab`, DPI-aware, multi-monitor), áudio (WASAPI loopback + microfone, mixados a 48 kHz
estéreo, relógio real, silêncio quando não há dispositivo), atividade por `GetLastInputInfo` (idle padrão 30 s), RTSP via MediaMTX,
ONVIF Profile S (Device/Media/Events PullPoint **e** Notify), WS-Discovery, snapshot JPEG, gravação local opcional com retenção,
ícone na bandeja, instalador Inno Setup, `build.ps1`, workflow. *Aceite:* cliente ONVIF real lê perfis, `GetStreamUri`, eventos
de movimento (long-poll); RTSP entrega H.264+AAC/G.711.

**E2 — v1.1 H.265 e armazenamento.** Implementar **Media2** (o Media1 não tem `H265`); scope `Profile/T`; `encoders.py` com detecção
automática **NVENC → QSV → AMF → CPU (x265) → H.264**; VBR por qualidade (CRF 28 no x265), teto de bitrate, **GOP 4 s**, lookahead
~1 s, preset x265 `faster`. Valide as respostas Media2 contra o **`onvif.xsd` oficial** (use `xmlschema` XSD 1.1; o `lxml` rejeita o
esquema). *Medição de referência (tela de escritório 1080p, SSIM ≥ 0,999):* v1.0 H.264 GOP 2 s ≈ **920 kbps**; H.265 ajustado ≈ **425 kbps**
(~190 MB/h). **Honestidade:** o ganho do H.265 sozinho foi pequeno (5–20 %); a maior parte veio de GOP maior + VBR.

**E3 — v1.2 serviço + agente + multiusuário (R4, R5).** Serviço LocalSystem (auto-start, *failure actions* de reinício), `SessionManager`
(canal único: console físico tem prioridade; entre RDP, menor ID), canal de controle, `ServerCore`/`CaptureAgent`/`ConsoleApp`,
subcomandos (`console`, `service-run`, `service-console`, `agent`, `install-service`, `uninstall-service`, `start`, `stop`, `status`).
`config.ini` só para SYSTEM/Administradores (`icacls`). *Aceite:* usuário comum não para o serviço; troca de usuário move o agente.
**Armadilha:** o MediaMTX aceita **um** publicador por caminho — não publique várias sessões ao mesmo tempo.

**E4 — v1.3 DPAPI (R7).** `CryptProtectData` com **escopo de máquina** (serviço SYSTEM e instalador administrador precisam decifrar),
formato `enc:v1:<base64>`, falha segura (senha vazia) se o arquivo vier de outro PC, `protect-config`, auto-cifra no start,
reescrita preservando comentários. Testar com **cifrador falso** no Linux.

**E5 — v1.4 senha de 10 caracteres + IP do NVR (R6, R8).** Instalador exige 10 caracteres + confirmação; `[network] nvr_ip` restringe
**firewall** (`remoteip`) e a **leitura RTSP** (usuário de leitura do MediaMTX só aceito desse IP; localhost sempre liberado).
Explique o modelo: **a câmera é passiva, o NVR conecta nela**. Aviso se `nvr_ip` não estiver na mesma /24 do PC.

**E6 — v1.5 campos do NVR e registro ativo (experimental).** Página extra do instalador; `[autoregister]` com túnel reverso
(o dispositivo conecta no NVR e liga ao ONVIF local), preâmbulo `deviceID:<id>`, reconexão com backoff. **Aviso:** é modelo
Intelbras/Dahua; o **Hikvision usa ISUP/EHome**, que **não** é suportado. Para Hikvision use **adição manual por IP**.

**E7 — Resiliência do build.** O download do FFmpeg (gyan.dev) deu **503**: usar **BtbN (GitHub) como fonte primária + gyan como
alternativa, com retry/backoff**, e **cache** de `vendor/` no Actions. PyInstaller **`--console`** (comandos de admin precisam imprimir),
`--collect-submodules screencam`, *hidden imports* do pywin32 e `pywin32_postinstall`.

**E8 — v1.6 teste real no Windows e correções.** Instalador **silencioso** (`/NVRIP /USER /PASS /ONVIFPORT /RTSPPORT /NAME /FORCECONFIG=1`,
validado em `PrepareToInstall`), parada prévia do serviço, serviço instalado/iniciado com **verificação** e aviso se falhar,
`doctor`, `reparar.ps1`, `verificar-instalacao.ps1`, e o job **`install-test-windows`** (instala, verifica, atualiza por cima,
repara, desinstala). *Aceite:* todo o ciclo verde com `-RequireStream`.

**E9 — Documentação (R11).** `README.md`, `docs/GUIA-DE-INSTALACAO.md` (passo a passo, instalação em massa, cadastro Hikvision/Intelbras,
verificação, reparo, problemas comuns, checklist, registro do que foi testado, LGPD) embutido no instalador, e este prompt.

## 6. Especificações técnicas (valores a respeitar)
- **ONVIF:** SOAP 1.2; serviços `device_service`, `media_service`, `media2_service`, `events_service`, `/onvif/snapshot.jpg`.
  Auth: **WS-UsernameToken PasswordDigest** (aceita texto), **HTTP Digest/Basic** no snapshot. Operações públicas:
  `GetSystemDateAndTime, GetCapabilities, GetServices, GetServiceCapabilities, GetHostname, GetEndpointReference, GetWsdlUrl`.
  Eventos: tópicos `tns1:RuleEngine/CellMotionDetector/Motion` (`IsMotion`) e `tns1:VideoSource/MotionAlarm` (`State`).
  Perfil `Profile_1`, tokens `VS_1/VSC_1/VEC_1/AS_1/ASC_1/AEC_1`. Media2: áudio `mpeg4-generic` (AAC) ou `PCMU` (G.711).
- **RTSP:** `rtsp://<IP>:8554/screen`; MediaMTX gerado em runtime; `publish` só de `127.0.0.1/::1`; `read` do usuário da câmera restrito ao `nvr_ip`.
- **Portas:** ONVIF `{{ONVIF_PORT}}` (preferida 80; **fallback automático 8000 → 8080 → 8899 → 8001** se ocupada, ex.: IIS/http.sys),
  RTSP 8554 (alternativas 8555/8556/18554), controle 8099, descoberta UDP 3702. **Porta efetiva** em `runtime\status.json`
  e em `status`. No Windows **não use `SO_REUSEADDR`** nos servidores HTTP (permite dividir porta com outro programa).
- **Vídeo:** 15 fps, máx. 1920×1080, H.265 `hevc/libx265 Main`, `gop_seconds=4`. **Áudio:** AAC 96 kbps/48 kHz (ou G.711). Carimbo com PC/usuário/data-hora.
- **FFmpeg:** **não** use `-thread_queue_size` em entradas (o FFmpeg novo o trata como opção de saída e o `gdigrab` falha); use `-ch_layout stereo` no PCM.
- **Config (`config.ini`):** seções `device, auth, network(nvr_ip), video, audio, activity, recording, service(mode, capture_scope,
  visible_indicator, control_port), autoregister`. Senha em `[auth]`/`[autoregister]` cifrada `enc:v1:`.
- **Instalador (Inno Setup 6):** `PrivilegesRequired=admin`, x64, `SuppressibleMsgBox` (nunca `MsgBox` — trava no modo silencioso),
  `CloseApplications=force`, atalhos "Reparar e diagnosticar (admin)" e "Guia", firewall por IP do NVR, `[UninstallRun]` remove serviço/regras.
- **Locais:** `C:\Program Files\ScreenCamONVIF`; `C:\ProgramData\ScreenCamONVIF\{config.ini, logs\service.log, logs\agente-sessao-N.log, runtime\{agent.json,status.json}}`.

## 7. Testes e CI (o mínimo exigido)
- **Linux (≈41 testes):** integração com **cliente ONVIF real**, login errado recusado, PullPoint long-poll, snapshot digest/basic,
  Media2/H.265, WS-Discovery, restrição por IP do NVR, DPAPI com cifrador falso, controle/agregação de sessões, `SessionManager`
  (troca de usuário, canal único, backoff, código de saída), túnel reverso, **porta ocupada → fallback**, geometria sem monitor,
  ausência de opções frágeis do FFmpeg, `doctor`. Cuidado: `httpd.shutdown()` **trava** se `serve_forever` nunca rodou — o `stop()` deve checar.
- **Windows real (Actions):** `tests-linux` → `installer-windows` (build) → `install-test-windows`: instalar silencioso → `verificar-instalacao.ps1
  -RequireStream` → `status`/`doctor` → **atualizar por cima** (`/FORCECONFIG=1`) → `reparar.ps1` → desinstalar e conferir limpeza.
  Esperado: `Stream publicado pelo agente de captura: video + audio (H.265)` e `RESULTADO: tudo funcionando`. Use `shell: powershell` (5.1) para testar o que o usuário tem.
- O verificador testa **senha correta aceita e errada recusada**, `GetProfiles` Media1/Media2, RTSP `OPTIONS` e `DESCRIBE`, e lê os logs.
- Scripts `.ps1` em **ASCII puro** (PowerShell 5.1 lê UTF-8 sem BOM como ANSI).

## 8. Erros que já custaram tempo (não reintroduzir; cada um tem teste)
1. Serviço (sessão 0) vê monitor 0×0 → `compute_geometry` dividia por zero → serviço morria. *Fallback 1920×1080.*
2. Porta ONVIF 80 ocupada pelo IIS (`WinError 10013`) → serviço morria. *Fallback de portas + status.json + aviso.*
3. `MsgBox` no instalador travava o modo silencioso. *`SuppressibleMsgBox` e nada no modo silencioso.*
4. `-thread_queue_size` rejeitado pelo FFmpeg novo → câmera cadastrava **sem imagem**. *Removido.*
5. Agente morria sem pista → *stdout/stderr em arquivo, código de saída, backoff exponencial.*
6. `uninstall-service` abortava com serviço parado; `install-service` falhava se já existisse → *idempotentes.*
7. Verificador tratava a mensagem ERROR do fallback de porta como falha → *só Traceback/"Erro fatal" falham.*
8. Download do FFmpeg 503 → *espelho + retry + cache.*
9. Busca automática do NVR não acha a câmera (multicast, Hikvision SADP) → *cadastro manual por IP.*
10. Hora do PC ≠ hora do NVR quebra o digest → *`reparar.ps1` ressincroniza; documentar.*

## 9. Estado atual e backlog
**Estado:** v1.6.0 no `main`; ciclo completo verde em Windows real (instalação, serviço, ONVIF autenticado, Media2 H.265, RTSP,
vídeo+áudio do agente, atualização por cima, reparo, desinstalação).
**Nunca validado:** cadastro em **NVR Hikvision/Intelbras físico**; captura com **GPU** e **placa de áudio** reais; eventos de movimento ponta a ponta no gravador.
**Backlog sugerido:** senha da câmera com prazo/rotação; sub-stream de baixa resolução para mosaico; GUI de configuração; captura DXGI/ddagrab
(menos CPU); GOP adaptativo; pré-buffer local; máscara de privacidade; assinatura digital do instalador; vários canais ONVIF para RDP simultâneo;
informar ao ONVIF a resolução real do agente (hoje o serviço anuncia 1920×1080 por não ter monitor).

## 10. Dados do ambiente (preencher; **não versionar**)
| Item | Valor |
|---|---|
| IP do NVR | `{{NVR_IP}}` (conferir erro de digitação e a mesma sub-rede do PC) |
| Marca/modelo/firmware do NVR | `{{NVR_MODELO}}` |
| Portas do NVR | comunicação `8000`; ONVIF das outras câmeras `80` |
| Usuário / senha da câmera (10 caracteres) | `{{USUARIO}}` / `{{SENHA}}` — peça ao usuário; trocar a de teste depois |
| Interface do NVR | login `{{NVR_ADMIN}}` — **só peça se for indispensável** |

## 11. O que entregar ao final de cada rodada
1. Resumo do que foi feito **e do que foi provado onde** (Linux / Windows CI / nunca testado).
2. Commits em branch de trabalho, build verde e **link do instalador** (artefato do run).
3. Instruções curtas para o usuário aplicar (comando de instalação/atualização, o que conferir, o que enviar se falhar).
4. Pendências e perguntas, só as que bloqueiam.
