@echo off
cd /d "%~dp0"
if exist LightRecorder.exe exit /b 1
if exist mini32.exe exit /b 1
rem Keep the assembly name short to avoid an extra 512-byte PE block.
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe /platform:x64 /unsafe /optimize+ /win32icon:rec.ico /out:mini32.exe Capture.cs Media.cs Sound.cs UI.cs
if errorlevel 1 exit /b 1
ren mini32.exe LightRecorder.exe
exit /b %errorlevel%
