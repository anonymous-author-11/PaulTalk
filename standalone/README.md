# PaulTalk's native LLVM and MLIR tools

## PaulTalk Native Lowering

PaulTalk loads the `ptalk_mlir` shared library from `executables/` to run MLIR lowering and LLVM translation in-process.
[capi](capi) builds this library. Windows builds also write its import library, `ptalk_mlir.lib`.
It links the installed MLIR C API libraries and does not require rebuilding LLVM when those libraries already exist.
Use the same LLVM build as the other bundled compiler tools.

The [ptalk-lto](lto) executable handles link-time optimization for release builds.
It uses LLVM's inliner and imports function bodies as calls become direct.

The [PaulTalk backend](../compiler/backend/lowering.ptalk) drives the bridge.
[Module passes](../compiler/backend/module_passes.ptalk) and
[release passes](../compiler/backend/release_passes.ptalk) describe the optimization pipelines.
The Python compiler uses [native_mlir.py](../native_mlir.py) and [mlir_api.py](../mlir_api.py).
`data_files/lowering.mlir` contains the migrated middle-level rewrites, followed by the existing `data_files/patterns.mlir`.
Variable-length layout construction and control-flow edits live in `capi/layout.cpp`.
The library and `standalone-opt` link the same custom rewrite registration from `lib/Standalone/custom_rewrites.cpp`.

This repository contains a template for an out-of-tree [MLIR](https://mlir.llvm.org/) dialect as well as a
standalone `opt`-like tool to operate on that dialect.

## How to build

The Windows distribution already includes both tools. To rebuild them,
use a development environment with Clang, CMake, Ninja, the platform SDK
and matching LLVM and MLIR development libraries. The bridge links the
native and NVPTX targets. In the folder containing `standalone`, replace
`C:/llvm-project/build` below with your LLVM build directory.

```text
cmake -S standalone -B temp_build/native -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=clang -DCMAKE_CXX_COMPILER=clang++ -DMLIR_DIR=C:/llvm-project/build/lib/cmake/mlir -DLLVM_DIR=C:/llvm-project/build/lib/cmake/llvm
cmake --build temp_build/native --target ptalk_mlir ptalk-lto
```

These targets write directly to [executables](../executables). Rebuilding
them replaces the copies used by both compilers. Use a separate CMake
build directory for each toolchain. The absolute paths in an existing
CMake cache belong to the machine that generated it.

## Standalone dialect tests and generated documentation

This setup assumes that you have built LLVM and MLIR in `$BUILD_DIR` and installed them to `$PREFIX`. To build and launch the tests, run
```sh
cmake -S standalone -B temp_build/dialect -G Ninja -DMLIR_DIR=$PREFIX/lib/cmake/mlir -DLLVM_EXTERNAL_LIT=$BUILD_DIR/bin/llvm-lit
cmake --build temp_build/dialect --target check-standalone-opt
```
To build the documentation from the TableGen description of the dialect
operations, run
```sh
cmake --build temp_build/dialect --target mlir-doc
```
**Note**: Make sure to pass `-DLLVM_INSTALL_UTILS=ON` when building LLVM with
CMake so that it installs `FileCheck` to the chosen installation prefix.

## License

This dialect template is made available under the Apache License 2.0 with LLVM Exceptions. See the `LICENSE.txt` file for more details.
