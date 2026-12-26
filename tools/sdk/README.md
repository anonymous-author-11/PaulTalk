# Building the Windows distribution

For using a downloaded SDK, see [README.txt](README.txt). These instructions
are for maintainers building the distribution from source.

## Build

Use a Windows x64 development machine with CMake 3.24 or newer, Ninja,
Clang, the normal checkout compiler and its link dependencies. Build a
matching LLVM 20 tree including MLIR, LLD and LLVMOptDriver. The 0.9.0 build
uses LLVM revision `6d6d15b626a3d6132765a75a103a773b0e45327b`. The recipe
expects the build directory at `build` under the LLVM project directory.
Build `mlir-opt` in that tree to prepare the SDK's rewrite rules.
Supply the directory containing the x64 Microsoft C++ redistributable DLLs.
Use forward slashes in CMake paths.

From the directory containing `executables` and `tools`, build the ZIP alone with

```text
cmake -Dllvm=C:/llvm-project "-Dredist=C:/path/to/x64/Microsoft.VC143.CRT" -P tools/sdk/build.cmake
```

The default output is `artifacts/sdk/dist`. Use `-Doutput=...` for a fresh
destination. The recipe refuses to overwrite an existing package. The
native build uses `temp_build/sdk-native` and writes the combined backend
to `artifacts/sdk/bin`. The checkout's compiler and backend stay in place.
Use `-Ddebug=ON` before `-P` to skip the final optimized self-build.

Each packaged compiler and backend DLL carries its own build ID. The
builder uses LLVM's `llvm-rc` to include the ID at link time. Unmarked
development builds still use file hashes. A fresh project reads the
library's declaration and module records from indexes in `prebuilt`.
The indexes contain only entries shared by two independent builds.
Changed sources use the normal project cache.

The SDK includes both editable MLIR rules and their precompiled interpreter
form. The compiler checks the source digest before loading the latter.
For debug builds, consecutive library objects can be linked in groups when
their exact order matches. Each shared call helper has its own object, so
a program can use any subset. The SDK links those objects in the same
order whether they came from the package or a local rebuild.

The builder downloads five pinned UCRT64 packages from MSYS2 and checks
their SHA-256 digests on every run. To prepare for an offline build, keep
the matching archives in `artifacts/sdk/downloads`. See [windows.cmake](windows.cmake)
for the filenames, selected library members and notice files. No downloader
runs on the user's computer.

## Release

The [release script](release.ps1) builds the optimized ZIP, packages its
contents in a per-user MSI and runs the archive checks including two
compiler rebuilds. It uses PowerShell 7 and a checksum-pinned portable
copy of WiX 3.14.1 on the build machine. Pass `-Wix` to use a directory
already containing `candle.exe` and `light.exe`. The Windows Installer
service must be accessible for MSI validation.

```text
pwsh -NoProfile -File tools/sdk/release.ps1 -Llvm C:/llvm-project -Redist "C:/path/to/x64/Microsoft.VC143.CRT"
```

By default the script only creates local files. With `-Draft` it uses
the authenticated GitHub CLI to attach the ZIP, MSI and both SHA-256
files to a draft release for the compiler's version. That option
requires clean release inputs and a commit already on `origin/main`.
Run the [Check Windows release workflow](../../.github/workflows/check-release.yaml)
on the draft's tag before publishing. The workflow exercises install,
execution and removal on a disposable Windows runner. Publication is
a separate action on GitHub.

The MSI installs to `%LOCALAPPDATA%\PaulTalk`. Its only PATH change is
an entry for the current user's `bin` directory under that folder.
The ZIP works without changing PATH.

## Verify the archive

Copy the ZIP, its adjacent SHA-256 file and [check.ps1](check.ps1) to a
Windows x64 machine. Use a new test directory. Run the verification script
with PowerShell 7. The SDK itself does not use PowerShell.

```text
pwsh -NoProfile -File check.ps1 -Archive .\paultalk-0.9.0-windows-x86_64.zip -Work .\trial -Rebuild
```

The check verifies the archive, extracts it, moves the SDK, limits PATH to
Windows directories, then compiles from a separate project. It runs the
language tour, a release build, the three allocators, region profiling and
the Relay help command. `-Rebuild` also generates fresh parser tables, rebuilds
the compiler and uses that compiler to run a program. It then checks for
byte-for-byte agreement with a second rebuild. The test directory
retains the outputs for inspection. For release qualification, repeat on
a clean, offline Windows installation without development tools. The
[installer check](check-install.ps1) changes the current user's installation
and belongs on a disposable machine.

## What goes into the SDK

[The driver](paultalk.ptalk) imports the normal compiler and the region
profiler. Its [worker commands](commands.ptalk) use the combined
[backend](../../standalone/capi/sdk.cpp). LLVM drivers that own global
options run in separate processes launched from the same executable.
[The SDK toolchain](../../compiler/backend/sdk.ptalk) selects the bundled
libraries and linker. The checkout still supports separate LLVM tools.

The [precompilation step](precompile.cmake) runs the distributed compiler
in two independent project directories. Only matching products enter the
read-only `prebuilt` directory. Separate keys cover the target, compiler,
backend, runtime and lowering configuration. Source edits and new imports
still go through the ordinary dependency checks.

Microsoft lists the release DLLs under `VC\Redist` in its
[Visual Studio 2022 distributable list](https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution).
Use unmodified files from a licensed installation under its applicable
license terms. The debug_nonredist directories are excluded.
