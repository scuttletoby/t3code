# Fork only: this fork shares stock T3 Code's app id, install folder and data folder, so its installer replaces a stock
# app and its first start upgrades stock's threads. Ask before anything changes. Updates and installs over a fork build
# (its app-update.yml names another owner) are never asked. A silent install over stock stops with exit code 3.
!macro customInit
  Push $0
  Push $1
  Push $2
  Push $3
  StrCpy $2 "none"
  ClearErrors
  FileOpen $0 "$INSTDIR\resources\app-update.yml" r
  ${IfNot} ${Errors}
    StrCpy $2 "fork"
    ${Do}
      ClearErrors
      FileRead $0 $1
      ${If} ${Errors}
        ${ExitDo}
      ${EndIf}
      StrCpy $3 $1 16
      ${If} $3 == "owner: pingdotgg"
        StrCpy $2 "stock"
      ${EndIf}
    ${Loop}
    FileClose $0
  ${EndIf}
  ReadEnvStr $1 "T3CODE_HOME"
  ${If} $1 == ""
    StrCpy $1 "$PROFILE\.t3"
  ${EndIf}

  ${If} ${isUpdated}
    # An update of an installed fork build.
  ${ElseIf} $2 == "stock"
    ReadRegStr $3 HKCU "${UNINSTALL_REGISTRY_KEY}" DisplayVersion
    MessageBox MB_OKCANCEL|MB_ICONEXCLAMATION|MB_DEFBUTTON2 "You already have the original T3 Code ($3). This is a fork of it (${VERSION}).$\r$\n$\r$\nIf you continue, the fork replaces that app and uses its threads and settings in $1. It may upgrade them, and your old version can then no longer open them. If your T3 Code is newer than the version this fork is built on, the fork cannot open them.$\r$\n$\r$\nTo be safe, quit T3 Code and copy that folder first. To keep your T3 Code as it is, choose Cancel: nothing has been changed." /SD IDCANCEL IDOK +3
    SetErrorLevel 3
    Quit
  ${ElseIf} $2 == "none"
  ${AndIf} ${FileExists} "$1\userdata\*.sqlite"
    MessageBox MB_OKCANCEL|MB_ICONINFORMATION "There are already T3 Code threads and settings in $1.$\r$\n$\r$\nThis fork (${VERSION}) will use them and may upgrade them. If they come from the original T3 Code, copy that folder first. Choose Cancel to stop: nothing has been changed." /SD IDOK IDOK +3
    SetErrorLevel 3
    Quit
  ${EndIf}
  ClearErrors
  Pop $3
  Pop $2
  Pop $1
  Pop $0
!macroend
