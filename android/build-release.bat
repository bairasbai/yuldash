@echo off
REM Build release APK and copy artifact to the project root.
setlocal EnableExtensions
set "ERRORLEVEL="
set "JAVA_HOME=C:\Program Files\Android\Android Studio\jbr"
set "ROOT=%~dp0.."
set "OUT=%~dp0app\build\outputs\apk\release\app-release.apk"
set "STAMP="
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd-HHmm"') do set "STAMP=%%i"
if not defined STAMP goto :artifactErr
set "DEST=%ROOT%\yuldash-release-%STAMP%.apk"

cd /d "%~dp0"
echo === YULDASH BUILD (assembleRelease) ===
echo JAVA_HOME=%JAVA_HOME%
echo.
call gradlew.bat :app:assembleRelease --no-daemon
if not "%ERRORLEVEL%"=="0" goto :err

if exist "%DEST%\" goto :artifactErr
copy /Y "%OUT%" "%DEST%" >nul
if not "%ERRORLEVEL%"=="0" goto :err
if not exist "%DEST%" goto :artifactErr
if exist "%DEST%\" goto :artifactErr
echo.
echo APK: "%DEST%"
echo ==== BUILD OK ====
pause
exit /b 0

:err
set "RESULT=%ERRORLEVEL%"
goto :failed

:artifactErr
set "RESULT=1"
echo Could not write the release APK to the expected file.

:failed
echo.
echo ==== BUILD FAILED (exit %RESULT%) ====
pause
exit /b %RESULT%
