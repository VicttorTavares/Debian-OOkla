# ScreenCam ONVIF — Instalação no Linux

Mesmas funções e mesma tela de configuração da versão Windows. O cadastro no gravador é igual: veja as
seções 0, 3 e 7 do [guia principal](GUIA-DE-INSTALACAO.md).

## Onde funciona

Computadores de 64 bits (Intel/AMD) com **Debian 12+, Ubuntu 22.04+, Linux Mint 21+** e derivados que usam `apt`.

> **A tela precisa usar Xorg (X11), não Wayland.** O Wayland não deixa nenhum programa gravar a tela sem o usuário autorizar.
>
> | Sistema | O que acontece |
> |---|---|
> | Linux Mint, Xubuntu, Lubuntu, Ubuntu MATE, XFCE | Costumam usar Xorg: nada a fazer |
> | Debian 12/13 e Ubuntu 22.04/24.04 (GNOME) | Ao salvar a configuração, o programa troca o login para Xorg. **Reinicie o computador uma vez** |
> | KDE Plasma | Escolha "Plasma (X11)" na tela de login |
> | Ubuntu 26.04 e outros com GNOME 49 ou mais novo | O GNOME não tem mais Xorg. Instale outra área de trabalho (`sudo apt install xfce4`) e escolha-a na tela de login |
>
> Para saber qual está em uso: `echo $XDG_SESSION_TYPE`

## Instalar

No terminal, na pasta do arquivo baixado:

```bash
sudo bash ScreenCamONVIF-Setup-1.9.0.run
```

O instalador baixa do próprio sistema o que faltar (precisa de internet) e abre a janela **Configurar câmera e NVR**.
Preencha o IP do gravador e a senha da câmera e clique em **Salvar e testar**. O esperado é
`[OK] Video - H.265 com audio, imagem recebida`. Depois, **Cadastrar no gravador**.

Para abrir a janela de novo: menu de aplicativos → **Configurar câmera e NVR** (pede a senha de administrador).

Outras formas:

```bash
sudo bash ScreenCamONVIF-Setup-1.9.0.run --texto            # perguntas no terminal (servidor, SSH)

# várias máquinas, sem perguntas; a senha vem da entrada e não aparece na lista de processos
echo 'SENHA-DA-CAMERA' | sudo bash ScreenCamONVIF-Setup-1.9.0.run --silencioso --nvr-ip 192.168.25.200 --user admin --port 80
```

O arquivo `.deb` instala com dois cliques; depois abra **Configurar câmera e NVR** no menu.
**Atualizar:** rode o instalador novo por cima; a configuração é mantida.

## Comandos do administrador

| Comando | Para quê |
|---|---|
| `sudo screencam-onvif status` | Serviço, portas em uso e situação da imagem |
| `sudo screencam-onvif test-camera` | Faz o mesmo caminho do gravador até receber a imagem |
| `sudo screencam-onvif doctor` | Diagnóstico completo |
| `sudo screencam-onvif report` | Gera o `.zip` de suporte, sem senhas |
| `sudo screencam-onvif register-nvr` | Cadastra no gravador Hikvision pelo terminal |
| `sudo screencam-onvif stop` / `start` | Para / inicia |

| O quê | Onde |
|---|---|
| Configuração (só root lê; senha cifrada) | `/etc/screencam-onvif/config.ini` |
| Logs | `/var/lib/screencam-onvif/logs/` |
| Serviço | `systemctl status screencam-onvif` |

## Como fica protegido

- Roda como serviço do sistema, inicia com o computador e volta sozinho. O usuário comum não consegue pará-lo.
- Quem tem `sudo` consegue. Para impedir, o usuário do dia a dia não pode ser administrador.
- As portas da câmera só aceitam o IP do gravador (regra própria no nftables, ativa enquanto o serviço roda). Se o ufw ou
  o firewalld estiver ligado, a liberação também é feita nele.
- A senha é cifrada com uma chave que só o root lê; o arquivo copiado para outro computador não abre.
- Não há ícone indicador no Linux: avise os usuários de que a tela é gravada (seção 11 do guia principal).
- O programa não registra o que é digitado, só há quanto tempo mouse e teclado estão parados.

## Problemas comuns

| Mensagem ou sintoma | O que fazer |
|---|---|
| "a sessao do usuario usa Wayland" | Veja o quadro do início. No GNOME, reinicie o computador |
| "nenhum usuario conectado neste computador" | A gravação começa quando alguém entra; a tela de login não é gravada |
| Sem som | `pactl info` precisa responder na sessão do usuário (PulseAudio ou PipeWire) |
| Processador alto | H.265 na CPU é pesado: troque para H.264 na tela ou use uma placa NVIDIA |

## Remover

```bash
sudo bash ScreenCamONVIF-Setup-1.9.0.run --desinstalar          # mantém a configuração
sudo bash ScreenCamONVIF-Setup-1.9.0.run --desinstalar --tudo   # apaga tudo
```

As mudanças feitas no firewall e no login (Xorg) são desfeitas.

## O que foi testado

A cada versão, mudança de resolução da tela (numa tela virtual) e, em máquinas do GitHub com login gráfico (Ubuntu 22.04 e 24.04): instalação, imagem conferida pela cor da
tela, som, evento do mouse, usuário tentando parar o programa, serviço morto à força, acesso de outro IP bloqueado,
ufw, atualização, relatório sem senhas e remoção. No Debian 12, Debian 13 e Ubuntu 26.04: instalação e vídeo numa tela virtual.

**Ainda não testado:** gravador físico com a versão Linux, a troca automática de Wayland para Xorg num GNOME real,
placa NVIDIA, firewalld e troca entre dois usuários conectados.
