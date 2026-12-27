@echo off
REM Установка свежего debug-APK на эмулятор/устройство и запуск. Двойной клик в Проводнике.
setlocal EnableExtensions
set "ERRORLEVEL="
if not defined ANDROID_HOME set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
set "ADB=%ANDROID_HOME%\platform-tools\adb.exe"
echo === DEVICES ===
"%ADB%" devices
if not "%ERRORLEVEL%"=="0" goto :err
echo.
echo === INSTALL ===
"%ADB%" install -r "%~dp0app\build\outputs\apk\debug\app-debug.apk"
if not "%ERRORLEVEL%"=="0" goto :err
echo.
echo === LAUNCH ===
"%ADB%" shell monkey -p com.yuldash.app -c android.intent.category.LAUNCHER 1
if not "%ERRORLEVEL%"=="0" goto :err
echo.
echo ==== DONE (exit 0) ====
pause
exit /b 0

:err
set "RESULT=%ERRORLEVEL%"
echo.
echo ==== FAILED (exit %RESULT%) ====
pause
exit /b %RESULT%
