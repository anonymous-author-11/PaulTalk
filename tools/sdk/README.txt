PaulTalk 0.9.0 for Windows x64

The installer adds ptalk to your user PATH. In a new terminal, run
ptalk version. Windows Settings > Apps can remove PaulTalk.

For the portable ZIP, extract the entire folder. From the directory
containing this file, the following commands should print the version
and "hello world!".

    .\bin\ptalk.exe version
    .\bin\ptalk.exe run examples\helloworld.ptalk

Keep bin, lib, runtime and prebuilt together. To use the ZIP from another
folder, add bin to PATH or use the full path to bin\ptalk.exe.
The compiler puts reusable build files in temp_build under the current
directory. It is safe to remove that folder between builds.

Writing programs

    ptalk main.ptalk
    ptalk run main.ptalk -- argument1 argument2
    ptalk compile main.ptalk --debug -o app.exe
    ptalk compile main.ptalk -o app.exe
    ptalk profile main.ptalk --all
    ptalk compile --help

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

The supplied library objects cover common imports. The compiler builds
additional modules from source and caches them in the project.
