@echo off
setlocal
if not defined VIC2_LITERACY_BUILD exit /b 2
if not defined VIC2_LITERACY_VCVARS exit /b 2
call "%VIC2_LITERACY_VCVARS%" x64 >nul
if errorlevel 1 exit /b 1
pushd "%VIC2_LITERACY_BUILD%"
if errorlevel 1 exit /b 1
cl.exe /nologo /std:c++20 /utf-8 /EHsc /O2 /W4 /Fe:literacy-conquest.exe "%~dp0main.cpp"
exit /b %errorlevel%
