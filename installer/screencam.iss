; Instalador do ScreenCam ONVIF (Inno Setup 6)
; Compilar com: ISCC.exe installer\screencam.iss  (o build.ps1 faz isso)

#define AppName "ScreenCam ONVIF"
#ifndef AppVersion
  #define AppVersion "1.7.1"
#endif
#define AppExe "ScreenCamONVIF.exe"
#define DataDir "{commonappdata}\ScreenCamONVIF"

[Setup]
AppId={{B4C1E0F2-5A7D-4C8E-9F3A-2D6B8E1C4A90}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=ScreenCam
DefaultDirName={autopf}\ScreenCamONVIF
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
OutputDir=Output
OutputBaseFilename=ScreenCamONVIF-Setup-{#AppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin
WizardStyle=modern
; Nao usar "force": nos testes repetidos, maquinas paravam de responder durante a atualizacao
; com o fechamento forcado do Restart Manager. PrepareToInstall para so o que e nosso.
CloseApplications=no
MinVersion=10.0

[Languages]
Name: "ptbr"; MessagesFile: "compiler:Languages\BrazilianPortuguese.isl"

[Tasks]
Name: "firewall"; Description: "Liberar o programa no Firewall do Windows (ONVIF, RTSP e descoberta)"

[Files]
Source: "..\dist\ScreenCamONVIF\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\vendor\ffmpeg.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\vendor\mediamtx.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\vendor\LICENSE-mediamtx.txt"; DestDir: "{app}\licenses"; Flags: ignoreversion skipifsourcedoesntexist
Source: "config.template.ini"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\scripts\reparar.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "..\scripts\verificar-instalacao.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
Source: "..\docs\GUIA-DE-INSTALACAO.md"; DestDir: "{app}\docs"; Flags: ignoreversion

[Dirs]
Name: "{#DataDir}"
Name: "{#DataDir}\recordings"
Name: "{#DataDir}\runtime"; Permissions: users-readexec

[Icons]
Name: "{group}\Configurar camera e NVR"; Filename: "{app}\{#AppExe}"; Parameters: "config"
; Atalhos administrativos (o programa roda como servico; nao ha janela para o usuario comum)
Name: "{group}\Reparar e diagnosticar (admin)"; Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\tools\reparar.ps1"""
Name: "{group}\Guia de instalacao"; Filename: "{sys}\notepad.exe"; Parameters: """{app}\docs\GUIA-DE-INSTALACAO.md"""
Name: "{group}\Editar configuracao (admin)"; Filename: "{sys}\notepad.exe"; Parameters: """{#DataDir}\config.ini"""
Name: "{group}\Desinstalar {#AppName}"; Filename: "{uninstallexe}"

[Run]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""ScreenCam ONVIF"""; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""ScreenCam ONVIF RTSP"""; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""ScreenCam ONVIF"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=any remoteip={code:GetFirewallScope}"; Flags: runhidden; Tasks: firewall
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""ScreenCam ONVIF RTSP"" dir=in action=allow program=""{app}\mediamtx.exe"" enable=yes profile=any remoteip={code:GetFirewallScope}"; Flags: runhidden; Tasks: firewall
Filename: "{app}\{#AppExe}"; Parameters: "config"; Description: "Abrir a tela de configuracao (testar o login e cadastrar no NVR)"; Flags: postinstall nowait skipifsilent runascurrentuser

[UninstallRun]
Filename: "{app}\{#AppExe}"; Parameters: "uninstall-service"; Flags: runhidden waituntilterminated; RunOnceId: "SvcRemove"
Filename: "{sys}\taskkill.exe"; Parameters: "/F /IM mediamtx.exe"; Flags: runhidden; RunOnceId: "KillMtx"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""ScreenCam ONVIF"""; Flags: runhidden; RunOnceId: "Fw1"
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""ScreenCam ONVIF RTSP"""; Flags: runhidden; RunOnceId: "Fw2"

[Code]
const
  F_USER = 0;
  F_PASS = 1;
  F_CONFIRM = 2;
  F_NVRIP = 3;
  F_ONVIF = 4;

var
  CfgPage: TInputQueryWizardPage;
  ServiceOk: Boolean;
  DeviceName, RtspPort: String;  { fora da tela: /NAME= e /RTSPPORT= }

{ Le parametros de linha de comando no formato /NOME=valor (instalacao silenciosa) }
function GetCmdParam(const Name, Default: String): String;
var
  i: Integer;
  P, Prefix: String;
begin
  Result := Default;
  Prefix := UpperCase(Name) + '=';
  for i := 1 to ParamCount do
  begin
    P := ParamStr(i);
    if Pos(Prefix, UpperCase(P)) = 1 then
    begin
      Result := Copy(P, Length(Prefix) + 1, MaxInt);
      Exit;
    end;
  end;
end;

function ForceConfig: Boolean;
begin
  Result := GetCmdParam('/FORCECONFIG', '') = '1';
end;

function RunApp(const Params: String): Integer;
var
  Code: Integer;
begin
  if not Exec(ExpandConstant('{app}\{#AppExe}'), Params, ExpandConstant('{app}'), SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Log(Format('{#AppExe} %s -> codigo %d', [Params, Code]));
  Result := Code;
end;

procedure RunQuiet(const Exe, Params: String);
var
  Code: Integer;
begin
  if not Exec(Exe, Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Code := -1;
  Log(Format('%s %s -> codigo %d', [Exe, Params, Code]));
end;

function ConfigFile: String;
begin
  Result := ExpandConstant('{#DataDir}\config.ini');
end;

{ Valor atual do config.ini (atualizacao) ou o padrao }
function Current(const Section, Key, Default: String): String;
begin
  Result := Trim(GetIniString(Section, Key, Default, ConfigFile));
end;

{ Atualizacao mantendo o config.ini existente (altera so os campos da tela) }
function KeepConfig: Boolean;
begin
  Result := FileExists(ConfigFile) and (not ForceConfig);
end;

{ Escopo do firewall: so o IP do NVR, ou toda a sub-rede local se vazio }
function GetFirewallScope(Param: String): String;
begin
  if Trim(CfgPage.Values[F_NVRIP]) <> '' then
    Result := Trim(CfgPage.Values[F_NVRIP])
  else
    Result := 'localsubnet';
end;

function IsValidIPv4(S: String): Boolean;
var
  Parts: TStringList;
  i, n: Integer;
begin
  Result := False;
  Parts := TStringList.Create;
  try
    Parts.Delimiter := '.';
    Parts.StrictDelimiter := True;
    Parts.DelimitedText := S;
    if Parts.Count <> 4 then Exit;
    for i := 0 to 3 do
    begin
      if Parts[i] = '' then Exit;
      n := StrToIntDef(Parts[i], -1);
      if (n < 0) or (n > 255) then Exit;
    end;
    Result := True;
  finally
    Parts.Free;
  end;
end;

procedure InitializeWizard;
var
  Dica: String;
begin
  Dica := '';
  if KeepConfig then
    Dica := ' Ja existe uma configuracao: confira os dados; deixe a senha em branco para manter a atual.';
  CfgPage := CreateInputQueryPage(wpSelectTasks,
    'Configuracao da camera ONVIF',
    'Dados que o NVR usara para adicionar este computador',
    'Defina o usuario e a senha DESTA CAMERA (nao os do gravador). Digite os mesmos no NVR. ' +
    'Senha de 10 a 16 caracteres, sem acentos nem espacos.' + Dica);
  CfgPage.Add('Usuario da camera:', False);
  CfgPage.Add('Senha da camera:', True);
  CfgPage.Add('Confirmar senha:', True);
  CfgPage.Add('IP do NVR/gravador (opcional; libera o firewall so para ele):', False);
  CfgPage.Add('Porta ONVIF ("Porta de gerenciamento" no NVR):', False);
  { Parametros: /NAME= /USER= /PASS= /NVRIP= /ONVIFPORT= /RTSPPORT= }
  DeviceName := GetCmdParam('/NAME', Current('device', 'name', 'ScreenCam-{computer}'));
  CfgPage.Values[F_USER] := GetCmdParam('/USER', Current('auth', 'username', 'admin'));
  CfgPage.Values[F_PASS] := GetCmdParam('/PASS', '');
  CfgPage.Values[F_CONFIRM] := GetCmdParam('/PASS', '');
  CfgPage.Values[F_NVRIP] := GetCmdParam('/NVRIP', Current('network', 'nvr_ip', ''));
  CfgPage.Values[F_ONVIF] := GetCmdParam('/ONVIFPORT', Current('network', 'onvif_port', '80'));
  RtspPort := GetCmdParam('/RTSPPORT', Current('network', 'rtsp_port', '8554'));
end;

{ So caracteres que o NVR, o config.ini e o servidor de video aceitam }
function ValidCredential(const S: String): Boolean;
var
  i: Integer;
begin
  Result := S <> '';
  for i := 1 to Length(S) do
    if Pos(S[i], 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789!$()*+.<=>[]^_-{}@&') = 0 then
      Result := False;
end;

{ Mensagem de erro dos dados informados, ou vazio. Usada na tela e no modo silencioso }
function InputError: String;
var
  P1, P2: Integer;
  Pass: String;
begin
  Result := '';
  Pass := CfgPage.Values[F_PASS];
  P1 := StrToIntDef(Trim(CfgPage.Values[F_ONVIF]), 0);
  P2 := StrToIntDef(Trim(RtspPort), 0);
  if not ValidCredential(Trim(CfgPage.Values[F_USER])) then
    Result := 'Usuario invalido: use letras sem acento e numeros, sem espacos.'
  else if Pass <> CfgPage.Values[F_CONFIRM] then
    Result := 'A senha e a confirmacao nao coincidem.'
  else if ((Pass <> '') or (not KeepConfig)) and ((Length(Pass) < 10) or (Length(Pass) > 16)) then
    Result := 'A senha deve ter de 10 a 16 caracteres (parametro /PASS=).'
  else if (Pass <> '') and (not ValidCredential(Pass)) then
    Result := 'Senha invalida: use letras sem acento, numeros e ! $ ( ) * + . _ - @ & (sem espacos).'
  else if (Trim(CfgPage.Values[F_NVRIP]) <> '') and (not IsValidIPv4(Trim(CfgPage.Values[F_NVRIP]))) then
    Result := 'IP do NVR invalido. Use um IPv4 como 192.168.25.200, ou deixe em branco.'
  else if (P1 < 1) or (P1 > 65535) or (P2 < 1) or (P2 > 65535) or (P1 = P2) then
    Result := 'Portas invalidas.';
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var
  Erro: String;
begin
  Result := True;
  if CurPageID = CfgPage.ID then
  begin
    Erro := InputError;
    Result := Erro = '';
    if not Result then
      SuppressibleMsgBox(Erro, mbError, MB_OK, IDOK);
  end;
end;

{ O arquivo pode ser substituido? (um .exe em execucao recusa abertura para escrita) }
function CanReplace(const Name: String): Boolean;
var
  F: TFileStream;
begin
  Result := True;
  if not FileExists(ExpandConstant(Name)) then Exit;
  try
    F := TFileStream.Create(ExpandConstant(Name), fmOpenReadWrite or fmShareExclusive);
    F.Free;
  except
    Result := False;
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  i: Integer;
begin
  Result := InputError;
  if Result <> '' then Exit;
  { Libera os arquivos: para o servico e processos antes de atualizar/reinstalar }
  RunQuiet(ExpandConstant('{sys}\sc.exe'), 'stop ScreenCamONVIF');
  Sleep(2500);
  RunQuiet(ExpandConstant('{sys}\taskkill.exe'), '/F /IM mediamtx.exe');
  RunQuiet(ExpandConstant('{sys}\taskkill.exe'), '/F /IM {#AppExe}');
  { So o ffmpeg desta pasta: o usuario pode ter outro }
  RunQuiet(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-Process ffmpeg -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq ''' +
    ExpandConstant('{app}\ffmpeg.exe') + ''' } | Stop-Process -Force"');
  for i := 1 to 20 do
  begin
    if CanReplace('{app}\ffmpeg.exe') and CanReplace('{app}\mediamtx.exe') and CanReplace('{app}\{#AppExe}') then
      Exit;
    Sleep(500);
  end;
  Result := 'Os programas do ScreenCam ainda estao em uso. Reinicie o computador e instale de novo.';
end;

procedure WriteNewConfig;
var
  S: AnsiString;
  T: String;
begin
  if LoadStringFromFile(ExpandConstant('{app}\config.template.ini'), S) then
  begin
    T := String(S);
    StringChangeEx(T, '@NAME@', DeviceName, True);
    StringChangeEx(T, '@USER@', Trim(CfgPage.Values[F_USER]), True);
    StringChangeEx(T, '@PASS@', CfgPage.Values[F_PASS], True);
    StringChangeEx(T, '@NVR_IP@', Trim(CfgPage.Values[F_NVRIP]), True);
    StringChangeEx(T, '@ONVIF_PORT@', Trim(CfgPage.Values[F_ONVIF]), True);
    StringChangeEx(T, '@RTSP_PORT@', Trim(RtspPort), True);
    SaveStringToFile(ConfigFile, AnsiString(T), False);
  end;
end;

{ Atualizacao: aplica o que esta na tela, preservando as demais opcoes do arquivo }
procedure UpdateConfig;
begin
  SetIniString('device', 'name', DeviceName, ConfigFile);
  SetIniString('auth', 'username', Trim(CfgPage.Values[F_USER]), ConfigFile);
  if CfgPage.Values[F_PASS] <> '' then
    SetIniString('auth', 'password', CfgPage.Values[F_PASS], ConfigFile);
  SetIniString('network', 'nvr_ip', Trim(CfgPage.Values[F_NVRIP]), ConfigFile);
  SetIniString('network', 'onvif_port', Trim(CfgPage.Values[F_ONVIF]), ConfigFile);
  SetIniString('network', 'rtsp_port', Trim(RtspPort), ConfigFile);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    if KeepConfig then
      UpdateConfig
    else
      WriteNewConfig;
    { config.ini contem a senha da camera: so SYSTEM e Administradores leem }
    RunQuiet(ExpandConstant('{sys}\icacls.exe'),
      '"' + ConfigFile + '" /inheritance:r /grant:r "*S-1-5-18:F" "*S-1-5-32-544:F"');
    RunApp('protect-config');
    ServiceOk := (RunApp('install-service') = 0) and (RunApp('start') = 0);
    if ServiceOk then
      Log('Servico instalado e em execucao.')
    else
      Log('ATENCAO: o servico nao ficou em execucao.');
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and (not ServiceOk) and (not WizardSilent) then
    SuppressibleMsgBox('A instalacao terminou, mas o SERVICO nao ficou em execucao.' + #13#10 + #13#10 +
      'Abra o menu Iniciar > ScreenCam ONVIF > "Reparar e diagnosticar (admin)" ' +
      'ou consulte o guia em ' + ExpandConstant('{app}\docs\GUIA-DE-INSTALACAO.md') + '.',
      mbError, MB_OK, IDOK);
end;
