# PaulTalk Programming Language

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

**PaulTalk 0.9.0 for Windows x64** · [Installer][msi] · [Portable ZIP][zip] · [How to install](#how-to-install)

This README was handwritten by a human, not an LLM.

## Background

PaulTalk is a compiled, **unabashedly object-oriented** programming language built on LLVM and MLIR.

It exists for its own sake.

## Seven Open Problems in Programming Language Design

See e.g. [What Next For Compiled Languages?](http://graydon2.dreamwidth.org/253769.html) by Graydon Hoare

*	**Error Handling:** Are we forced to choose between exceptions and result codes?
*	**Concurrency and Coroutines:** Can sync / async code compose and still be optimizable?
*	**Modules:**  What are the right units of compilation, distribution, encapsulation, and namespacing?
*	**Memory Management:** Is there a tenable middle ground between manually and fully managed memory?
*	**Ergonomics:** Does a language have to be dynamically typed to be a joy to write?
*	**Separate Compilation:** Can you get nice features without assuming a closed world?
*	**The Expression Problem:** How can operations and types both be extensible?

## PaulTalk Has Opinions

PaulTalk can innovate on several axes because it is opinionated. It is not designed by committee or by fashion.

*	**Error Handling:** Errors can be handled with resuming-or-nonresuming dynamically-scoped statically-typed handlers.
*	**Coroutines:** Coroutines maintain colorless stackful semantics (via stack-slicing) while being as optimizable as stackless coroutines.
*	**Modules:** Classes are for dynamic encapsulation. Files and folders are for static encapsulation.
*	**Memory Management:** [Region-inference memory management](Region%20Runtime%20System.md) allows for freely aliasing mutable object graphs and deterministic memory use by assigning allocations into may-alias regions at compile time
*	**Ergonomics:** Flow-sensitive local type inference with union and intersection types, generics with variance, etc.
*	**Separate Compilation:** Non-monomorphized generics, modular multiple dispatch, incremental and parallel compilation
*	**The Expression Problem:** Multimethods efficiently and deterministically dispatch on the concrete types of arguments

## Even Heretical Opinions

*	**Full multiple inheritance:** The fatptr-based object model upcasts via a perfect hash to offset a view into a vtable
*	**No interfaces:** There are only classes. A class with unimplemented abstract methods can't be constructed.
*	**No enums or pattern-matching:** This is an object-oriented language, not a functional language

If you like functional programming, this is not the language for you. This is not a multi-paradigm language. It is an object-oriented language. PaulTalk reflects the view that OO has been significantly overhated due to inessential implementation shortcomings in other OO languages.

## How Do We Do It?

*	**Compiles via MLIR and LLVM IR:** Highly portable and well-optimized codegen pipeline
*	**Self-Hosted Compiler:** The [PaulTalk compiler](compiler/README.md) is written in pure PaulTalk. It used to be written in Python.

## Show Me The Code

The [compiler itself](compiler/README.md) is written in PaulTalk, and uses the [standard library](lib/README.md). Those are good places to start.

## Status: Experimental

Not 1.0 yet! Things that should be completed before 1.0 include:

*	A stable well-defined ABI
*	Fully worked-out FFI

You can find schizophrenic and utterly disorganized design ramblings and musings in [TODO.txt](TODO.txt). See also the [design notes](Design%20Docs/README.md).

## Further-Future Work

Things which don't necessarily need to be in 1.0 but are on the roadmap:

*	Multithreading (shared-memory, not data-race safe)
*	Precompiled AST-based macros
*	Use-site struct types (stack allocated, limited subtyping, value semantics, possible !T syntax)

## Language Inspirations

PaulTalk has been influenced strongly by previous languages. Foremost among them are:

*	**Crystal:** Flow-sensitive type inference, union types, multiple dispatch, Fibers
*	**Ceylon:** Especially its generic type system, with unions, intersections, and variance
*	**Eiffel:** Multiple inheritance, generics with dynamic dispatch, design by contract
*	**Lua:** Stackful coroutines, elegant simple language, great interoperability with C
*	**Swift:** Non-monomorphized generics, aspiration towards 'progressive disclosure of complexity'
*	**Simula:** The original object-oriented language, statically typed and with coroutines
*	**Cyclone:** Region-based memory management in a procedural language
*	**CLOS/Dylan:** Multiple dispatch, C3 linearization, condition handlers
*	**Smalltalk:** For the name, mostly. Also the original ergonomic OO language

## Install Prerequisites

*   **OS:** Windows x86_64. The 0.9.0 download includes the compiler, standard library and linker.
*   **Sublime Text [Optional]:** If you want syntax highlighting for PaulTalk. Can be downloaded [here](https://www.sublimetext.com/download)

## How to Install

[msi]: https://github.com/anonymous-author-11/PaulTalk/releases/download/v0.9.0/paultalk-0.9.0-windows-x86_64.msi
[zip]: https://github.com/anonymous-author-11/PaulTalk/releases/download/v0.9.0/paultalk-0.9.0-windows-x86_64.zip

The [Windows installer][msi] adds `ptalk` to your user PATH. Open a new terminal and run `ptalk version`.

For the [portable version][zip], extract the entire ZIP. From the extracted folder, run `.\bin\ptalk.exe run examples\helloworld.ptalk`. The expected output is `hello world!`. Use the full path to `ptalk.exe` from another folder, or add the extracted `bin` folder to PATH.

For work on the compiler itself, the [source checkout](compiler/README.md#building-the-compiler-with-paultalk) uses the x64 MSVC libraries and Windows SDK. See the [test suite README](test_modules/suite/README.md) to run the tests.

## Syntax Highlighting

If you use [Sublime Text](https://www.sublimetext.com/download), you can configure syntax highlighting for PaulTalk.

Once Sublime Text is installed, do the following:

*	In Sublime Text, go to `Tools` and select `Install Package Control` (if not already installed)
*	Go to `Preferences` > `Package Control` > `Add Repository`
*	Enter in this URL: `https://raw.githubusercontent.com/anonymous-author-11/PaulTalk/refs/heads/main/paultalk-package.json`
*	You may need to close and reopen Sublime Text for the available packages list to update
*	Go to `Preferences` > `Package Control` > `Install Package` > select `PaulTalkSyntax`
*	Open any PaulTalk source code file
*	Go to `View` > `Syntax` > `PaulTalk`
*	You should then be able to enjoy luxurious syntax highlighting like the following:
	<br>
	<br>
	<img src="syntax_highlighting.png" width="600">

This is using the [Visual Studio Code Plus](https://packagecontrol.io/packages/Visual%20Studio%20Code%20Plus%20Scheme) Dark+ color scheme.

## How to compile

*	Write a PaulTalk program, and save it with the extension .ptalk, such as hello_world.ptalk
*	From the folder containing that file, `ptalk run hello_world.ptalk` compiles and runs it. `ptalk hello_world.ptalk` is shorthand for the same command.
*	To keep the executable, run `ptalk compile hello_world.ptalk -o hello.exe`. Without `-o` the Windows compiler writes `hello_world.exe`.
*	This will compile `hello_world.ptalk` and all its dependencies into a `hello.exe` executable
*	Use `--debug` for quicker builds during development. By default the compiler optimizes the program for your CPU
*	Use `--build-dir directory_name` to specify where to store intermediate files. The default is `temp_build`
*	If you want hello.exe to be created in its own folder, use `-o folder_name/hello.exe` or any variation thereof
*	Run the executable by entering `.\hello.exe` (or `.\folder_name\hello.exe`) in your command prompt
*	Incremental Recompilation: When recompiling a file, the compiler will use cached results in the build directory and only recompile what it needs to

To try the example in this repository:

```text
executables\ptalk.exe compile intro.ptalk --debug -o temp_bin\intro.exe
temp_bin\intro.exe
```

## Build Tool

The current compiler discovers dependencies from imports. Use [`ptalk batch`](compiler/README.md#building-independent-programs) to compile several programs together.

## License

This project is intended to be released under the MIT License.

```
MIT License

Copyright (c) 2026 Paul Keenan

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Contributing

Contributions are not currently being accepted due to the early and rapidly changing state of the project. This may change in the future.
