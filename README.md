# PaulTalk Programming Language

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

This README was written by a human, not an LLM.

## Background

This is the repository for the PaulTalk programming language. PaulTalk is an experimental, statically-typed, **unabashedly object-oriented**  programming language.

## What's Interesting About It?

PaulTalk has a highly opinionated design and innovates on several axes.

*	**Compiles via MLIR to LLVM IR:** Highly portable and well-optimized codegen pipeline
*	**Non-monomorphized unboxed generics:** High-performance generics fully compatible with separate and incremental compilation
*	**Stack-slicing coroutines:** Full stackful semantics with the optimization-friendliness of stackless coroutines
*	**Multimethods via dispatch automata:** Fully modular method dispatch based on concrete argument types 
*	**Flow-sensitive local type inference:** Only need to annotate parameters, fields, and return types
*	**Full multiple inheritance:** The fatptr-based object model upcasts via a perfect hash to offset a view into a vtable
*	**Region-inference memory management:** Semi-automatic memory management assigns allocations into may-alias regions

## Show Me The Code

Take a look at the source code files in [lib](https://github.com/anonymous-author-11/PaulTalk/blob/main/lib) such as the stdlib UTF8 string module, [lib/string.mini](https://github.com/anonymous-author-11/PaulTalk/blob/main/lib/string.mini) or any other stdlib files.

## What's not to like?

If you like functional programming, this is not the language for you. This is not a multi-paradigm language. It is an object-oriented language. PaulTalk reflects the view that OO has been significantly overhated due to inessential implementation shortcomings in other OO languages.

## Syntax Nuts and Bolts

*   **Object-Oriented:** Classes, multiple inheritance, Ruby-like `@field` syntax, `init` constructors.
*   **[Forwarding](compiler/README.md#forwarding)** exposes the instance methods of one or more fields with `forwards @a, @b, @c`.
*   **Multiple Dispatch:** Method dispatch automata constructed at compile time. Especially useful for operator overloading.
*   **Generics:** Parameterized types (`Map[K, V]`), type bounds (`where K <: Hashable`).
*   **First-Class Functions:** Anonymous functions with `(a : i32, b : i32) => ( a*b; )` syntax. No closures yet.
*   **Coroutines:** Asymmetric cooperative coroutines with stackful semantics and `yield(x)` syntax
*   **Type System:** Static typing, local flow-sensitive inference, Unions (`T | U`), `Nil`, `Any`, `if x is T` type checks.
*   **Iteration:** `for..in` loops, range literals (`start...end`), `Iterable`/`Iterator` protocols.
*   **FFI:** `extern def` to link C functions, `Buffer[T]` for raw memory access.
*   **Operator Overloading:** Define custom behavior for operators like `+`, `-`, `*`, `/`, `[]`.

## Status: Experimental (v0.8.0)

Not 1.0 yet! Things that should be completed before 1.0 include:

*	Changing the source-code file extension from .mini to .ptk or something similar
*	Error-handling facilities (which may involve a condition-handler system)
*	Dogfooding the compiler (the current compiler written in Python is absurdly slow)
*	Generic bounds (being able to call .hash() on instance of type parameter K where K <: Hashable)
*	A stable well-defined ABI

You can find an extremely disorganized but informative roadmap in [TODO.txt](https://github.com/anonymous-author-11/PaulTalk/blob/main/TODO.txt).

## Further-Future Work

Things which don't necessarily need to be in 1.0 but are on the roadmap:

*	Multithreading (shared-memory, not data-race safe)
*	Precompiled AST-based macros
*	Use-site struct types (stack allocated, value semantics, possible !T syntax)
*	Delegates (an alternative to inheritance; uses open recursion in contrast to forwarding)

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
*	**Smalltalk:** For the name, mostly. Also the original *ergonomic* OO language

## Install Prerequisites

*	**0install:** A cross-platform package manager that can be downloaded [here](https://get.0install.net/#windows)
*   **OS:** Windows x86_64 (as of version v0.8.0)
*   **Sublime Text [Optional]:** If you want syntax highlighting for PaulTalk. Can be downloaded [here](https://www.sublimetext.com/download)

## How to Install

As of the latest version (v0.8.0), PaulTalk is only built for Windows x86_64. This will change in future versions.

*	First, install [0install](https://get.0install.net/#windows), a portable package manager.
*	Run the command `0install add ptalk https://raw.githubusercontent.com/anonymous-author-11/PaulTalk/refs/heads/main/ptalk.xml` in your command prompt
*	This will download the ptalk executable and add it to your PATH as `ptalk`
*	You can use it in the command line with `ptalk compile [args]` or `ptalk build`
*	You can check the version with `ptalk version`
*	To update to the latest version, run `ptalk upgrade` or `ptalk update`
*	For more information on the command line usage, run `ptalk --help` or `ptalk -h`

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

*	Write a PaulTalk program, and save it with the extension .mini, such as hello_world.mini
*	From the directory where the program is located, run `ptalk compile hello_world.mini -o hello.exe --build-dir [build directory]` in your command prompt
*	This will compile `hello_world.mini` and all its dependencies into a `hello.exe` executable, storing intermediate files in `--build-dir` (if specified)
*	If `--build-dir` is not specified, it will default to the current directory
*	If you want hello.exe to be created in its own folder, use `-o folder_name/hello.exe` or any variation thereof
*	Run the executable by entering `hello.exe` (or `"folder_name/hello.exe"`) in your command prompt
*	Incremental Recompilation: When recompiling a file, the compiler will used cached results in the build directory and only recompile what it needs to

## Build Tool

*	With the command `ptalk build` you can build an entire project, making use of information specified in your `manifest.yaml` file
*	`ptalk build` expects to find a `manifest.yaml` file at the root of your project which specifies build options
*	Take a look at the [manifest.yaml](https://github.com/anonymous-author-11/PaulTalk/blob/main/manifest.yaml) in this repo for an example of a manifest file
*	Dependencies and versions can also be specified in the manifest, which will automatically be installed, cached, and used when building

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
