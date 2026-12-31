; xConsole.exe 結束後，內附的 Python（主控台與代理）要先停好模型才會跟著結束，這段時間它們的檔案還被占用。
; 不等的話，一般安裝會跳「無法開啟要寫入的檔案」，靜默安裝則會略過那些檔案、留下新舊混在一起的程式。
!macro StopAppAndWait
  !insertmacro CheckIfAppIsRunning "${MAINBINARYNAME}.exe" "${PRODUCTNAME}"
  Push $0
  Push $1
  ${If} $LANGUAGE = 1028
    DetailPrint "等 xConsole 的背景服務結束…"
  ${Else}
    DetailPrint "Waiting for xConsole background services to stop..."
  ${EndIf}
  ; 執行中的程式檔不能用寫入模式打開：打得開就代表都結束了
  StrCpy $1 0
  ${While} ${FileExists} "$INSTDIR\payload\python\python.exe"
    ClearErrors
    FileOpen $0 "$INSTDIR\payload\python\python.exe" a
    ${IfNot} ${Errors}
      FileClose $0
      ${Break}
    ${EndIf}
    ${If} $1 >= 120
      ; 一般安裝往下走，由使用者按重試；靜默安裝沒有人可以按，寧可失敗也不要裝成一半
      ${If} ${Silent}
        SetErrorLevel 2
        Quit
      ${EndIf}
      ${Break}
    ${EndIf}
    Sleep 500
    IntOp $1 $1 + 1
  ${EndWhile}
  ClearErrors
  Pop $1
  Pop $0
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro StopAppAndWait
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro StopAppAndWait
!macroend
