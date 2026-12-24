# An out-of-tree dialect template for MLIR

## PaulTalk Native Lowering

PaulTalk loads the `ptalk_mlir` shared library from `executables/` to run MLIR lowering and LLVM translation in-process.
Build it from the repository root with `cmake --build standalone/build --target ptalk_mlir`.
The target writes the library directly to `executables/`; the existing release packaging includes that directory.
It links the installed MLIR C API libraries and does not require rebuilding LLVM when those libraries already exist.
Use the same LLVM build as the other bundled compiler tools.

Build the cold release LTO tool with `cmake --build standalone/build --target ptalk-lto`.
It is also placed in `executables/`. It uses LLVM's inliner and imports function bodies as calls become direct.

`native_mlir.py` owns the pass sequence and native module lifetime; `mlir_api.py` binds the C API lazily.
`data_files/lowering.mlir` contains the migrated middle-level rewrites, followed by the existing `data_files/patterns.mlir`.
Variable-length layout construction and control-flow edits live in `capi/layout.cpp`.
The library and `standalone-opt` link the same custom rewrite registration from `lib/Standalone/custom_rewrites.cpp`.

This repository contains a template for an out-of-tree [MLIR](https://mlir.llvm.org/) dialect as well as a
standalone `opt`-like tool to operate on that dialect.

## How to build

This setup assumes that you have built LLVM and MLIR in `$BUILD_DIR` and installed them to `$PREFIX`. To build and launch the tests, run
```sh
mkdir build && cd build
cmake -G Ninja .. -DMLIR_DIR=$PREFIX/lib/cmake/mlir -DLLVM_EXTERNAL_LIT=$BUILD_DIR/bin/llvm-lit
cmake --build . --target check-standalone-opt
```
To build the documentation from the TableGen description of the dialect
operations, run
```sh
cmake --build . --target mlir-doc
```
**Note**: Make sure to pass `-DLLVM_INSTALL_UTILS=ON` when building LLVM with
CMake so that it installs `FileCheck` to the chosen installation prefix.

## License

This dialect template is made available under the Apache License 2.0 with LLVM Exceptions. See the `LICENSE.txt` file for more details.
