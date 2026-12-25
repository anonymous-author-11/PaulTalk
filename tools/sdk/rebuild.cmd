@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PTALK_HOME="
set "PTALK_PATH="
set "compiler=bin\ptalk.exe"
if not exist temp_bin mkdir temp_bin
"%compiler%" compile tools\parser_gen.ptalk --debug -o temp_bin\parser_gen.exe || goto failed
temp_bin\parser_gen.exe lib\lr\paultalk.grammar lib\lr\paultalk.messages temp_bin\scalar_tables.ptalk || goto failed
set "COMPILER_SRC=%CD%\compiler"
set "TOOLS_SRC=%CD%\tools"
set "TABLES=%CD%\temp_bin"
set "PTALK_PATH=COMPILER_SRC;TOOLS_SRC;TABLES"
"%compiler%" compile tools\sdk\paultalk.ptalk --debug -o bin\rebuilt.exe -- runtime\windows\ptalk_mlir.lib /Brepro /debug:none,symtab || goto failed
bin\rebuilt.exe --version || goto failed
popd
exit /b 0

:failed
popd
exit /b 1
