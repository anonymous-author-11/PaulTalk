# Building the portable Windows SDK

For **using** a downloaded SDK, see [README.txt](README.txt). The tools below
are for building the distribution from the source repository.

## Build

Use a Windows x64 development machine with CMake 3.24 or newer, Ninja,
Clang, the normal checkout compiler and its link dependencies. Build a
matching LLVM 20 tree including MLIR, LLD and LLVMOptDriver. The recipe
expects the build directory at `build` under the LLVM project directory.
Supply the directory containing the x64 Microsoft C++ redistributable DLLs.
Use forward slashes in CMake paths.

In the directory containing `executables` and `tools`, for example,

```text
cmake -Dllvm=C:/llvm-project "-Dredist=C:/path/to/x64/Microsoft.VC143.CRT" -P tools/sdk/build.cmake
```

The default output is `artifacts/sdk/dist`. Use `-Doutput=...` for a fresh
destination. The recipe refuses to overwrite an existing package. The
native build uses `temp_build/sdk-native` and writes the combined backend
to `artifacts/sdk/bin`. The checkout's compiler and backend stay in place.
Use `-Ddebug=ON` before `-P` to skip the final optimized self-build.

The builder downloads five pinned UCRT64 packages from MSYS2 and checks
their SHA-256 digests on every run. To prepare for an offline build, keep
the matching archives in `artifacts/sdk/downloads`. See [windows.cmake](windows.cmake)
for the filenames, selected library members and notice files. No downloader
runs on the user's computer.

## Verify the archive

Copy the ZIP, its adjacent SHA-256 file and [check.ps1](check.ps1) to a
Windows x64 machine. Use a new test directory. Run the verification script
with PowerShell 7. The SDK itself does not use PowerShell.

```text
pwsh -NoProfile -File check.ps1 -Archive .\paultalk-0.9.0-dev-windows-x86_64.zip -Work .\trial -Rebuild
```

The check verifies the archive, extracts it, moves the SDK, limits PATH to
Windows directories, then compiles from a separate project. It runs the
language tour, a release build, the three allocators, region profiling and
the Relay help command. `-Rebuild` also generates fresh parser tables, rebuilds
the compiler and uses that compiler to run a program. It then checks for
byte-for-byte agreement with a second rebuild. The test directory
retains the outputs for inspection. For release qualification, repeat on
a clean, offline Windows installation without development tools.

## What goes into the SDK

[The driver](paultalk.ptalk) imports the normal compiler and the region
profiler. Its [worker commands](commands.ptalk) use the combined
[backend](../../standalone/capi/sdk.cpp). LLVM drivers that own global
options run in separate processes launched from the same executable.
[The SDK toolchain](../../compiler/backend/sdk.ptalk) selects the bundled
libraries and linker. The checkout still supports separate LLVM tools.

Before publishing, review the third-party notices and the
[Microsoft runtime redistribution terms](https://learn.microsoft.com/en-us/cpp/windows/determining-which-dlls-to-redistribute?view=msvc-170)
for the release builder. The recipe creates local artifacts only.
