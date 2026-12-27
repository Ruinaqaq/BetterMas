@echo off
setlocal
cd /d "%~dp0"
if not exist "..\..\bin" mkdir "..\..\bin"
"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:exe /platform:x64 /unsafe /optimize+ /win32icon:rec.ico /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:"..\..\bin\LightRecorderCli.exe" Capture.cs Media.cs Sound.cs Headless.cs
exit /b %errorlevel%