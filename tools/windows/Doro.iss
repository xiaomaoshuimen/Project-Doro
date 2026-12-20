#ifndef BuildDir
  #define BuildDir "..\.."
#endif

#ifndef DoroVersion
  #error Run build.ps1 to read the version from pyproject.toml
#endif

[Setup]
AppId={{EE7B034F-D76B-41D4-8C92-0252DFD2E110}
AppName=Doro 体验版
AppVersion={#DoroVersion}
AppVerName=Doro 体验版 {#DoroVersion}
VersionInfoVersion={#DoroVersion}.0
VersionInfoDescription=Doro 桌面伙伴安装程序
VersionInfoProductName=Doro 体验版
DefaultDirName={localappdata}\Programs\DoroPreview
DefaultGroupName=Doro 体验版
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DisableProgramGroupPage=yes
DisableDirPage=no
DisableWelcomePage=no
DisableReadyPage=no
WizardStyle=modern
SetupIconFile={#BuildDir}\Doro.ico
UninstallDisplayIcon={app}\Doro.exe
OutputDir={#BuildDir}\release
OutputBaseFilename=Doro-Setup
Compression=lzma2/normal
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
Uninstallable=not IsCheck
UsePreviousAppDir=yes
UsePreviousTasks=yes
UsePreviousGroup=no
ChangesEnvironment=no

[Languages]
Name: "chinesesimp"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Messages]
WelcomeLabel1=欢迎安装 Doro 体验版
WelcomeLabel2=即将安装 Doro 体验版 {#DoroVersion}。程序自带运行环境。重新安装时，聊天记录、长期记忆和设置仍保存在原来的位置。%n%n首次见面时可以跳过密钥配置，稍后在「设置 → 模型连接」中填写。
FinishedLabel=安装完成。单击桌面上的 Doro 就能和她打招呼。%n%n以后可以从桌面或开始菜单打开「Doro 体验版」。
SelectDirDesc=你希望把 Doro 安装在哪里？

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式「Doro 体验版」"; GroupDescription: "快捷方式"

[Files]
Source: "{#BuildDir}\dist\Doro\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#BuildDir}\notices\*"; DestDir: "{app}\notices"; Flags: ignoreversion recursesubdirs

[Icons]
Name: "{autoprograms}\Doro 体验版"; Filename: "{app}\Doro.exe"; WorkingDir: "{app}"; IconFilename: "{app}\_internal\assets\characters\doro\doro-four.ico"; Check: not IsCheck
Name: "{autodesktop}\Doro 体验版"; Filename: "{app}\Doro.exe"; WorkingDir: "{app}"; IconFilename: "{app}\_internal\assets\characters\doro\doro-four.ico"; Tasks: desktopicon; Check: not IsCheck

[Run]
Filename: "{app}\Doro.exe"; Description: "立即打开 Doro 体验版"; WorkingDir: "{app}"; Flags: nowait postinstall skipifsilent

[Code]
function IsCheck: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:DoroBuildCheck|0}') = '1');
end;
