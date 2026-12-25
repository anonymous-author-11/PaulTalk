PaulTalk for Windows x64

Extract the whole folder. In a terminal, open the folder containing this file
and try these commands. The first build also compiles the libraries it uses.

    bin\ptalk.exe version
    bin\ptalk.exe run examples\helloworld.ptalk
    bin\ptalk.exe run intro.ptalk

Add this folder's bin directory to PATH if you want to call ptalk from
other projects. Keep bin, lib and runtime together. No installer is needed.
The compiler puts reusable build files in temp_build under the current
directory. It is safe to remove that folder between builds.

Writing programs

    bin\ptalk.exe run main.ptalk -- argument1 argument2
    bin\ptalk.exe compile main.ptalk --debug -o app.exe
    bin\ptalk.exe compile main.ptalk -o app.exe
    bin\ptalk.exe profile main.ptalk --all
    bin\ptalk.exe compile --help

The run command builds a temporary debug program and returns its exit code.
Omit --debug for an optimized build tuned for this computer. For other x64
Windows PCs, pass --target x86_64-pc-windows-msvc to select a baseline CPU.
The region allocator is the default. Use --backend gc or --backend bump to
compare. The profile command runs your program with region growth tracking.

Where to look

    intro.ptalk                A guided tour of the language
    lib\README.md             Standard library guide
    lib\testing\README.md     Writing and running tests
    examples\relay\README.md  A live dashboard with an HTTP server
    compiler\README.md        Imports, compiler sources and rebuilding
    licenses\                 PaulTalk and bundled component notices

This is a development build. Please keep the compiler, backend and library
from the same package together.
