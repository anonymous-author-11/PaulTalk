# PaulTalk Compiler Development Guide

## Commands

```bash
# Run default correctness suites (fast + stress, excludes perf)
python tests.py --build-dir temp_build

# Run fast PR-style suite
python tests.py --suite fast --build-dir temp_build

# Run stress-only suite
python tests.py --suite stress --build-dir temp_build

# Run perf-only suite (debug + release benchmark checks)
python tests.py --suite perf --build-dir temp_build

# Run every suite including perf
python tests.py --suite all --build-dir temp_build

# Run select tests (replace TestName with specific test method)
python tests.py tests.CompilerTests.test_a tests.CompilerTests.test_b --build-dir temp_build

# Lint changed Python files for AI style rules
python tools/lint_ai_changes.py

# Lint PaulTalk (.ptalk) files for style rules
python tools/lint_ptalk_code.py core.ptalk path.ptalk

# Lint changes in specific files with AI style rules
python tools/lint_ai_changes.py parser.py test_modules/contracts.py

# Compile single file
python ptalk_compile.py input.ptalk -o out_dir/output.exe --build-dir temp_build

# Build entire project
python ptalk_build.py
```

## General Notes

- There are a fair number of random / temporary / old files in this project
- Stuff in the "Design Docs" folder is more likely to be outdated or speculative
- It should now be safe to run multiple invocations of the compiler in parallel
- Git may reject commands in this environment because of the safe-directory ownership check
	- Use command-local overrides like `git -c safe.directory=C:/Users/PaulK/OneDrive/Documents/PL/PyPL ...`
	- Do not change global Git config
- If you hit a PaulTalk compiler bug when trying to write substantive code, stop and investigate the bug
	- Don't contort your code to work around the bug
- Reuse a build directory (temp_build) so that compilation can use cached artifacts
	- Don't recompile the entire stdlib every time you want to compile a single file
	- Don't compile executables into the build dir. Compile them into an output dir.
- The "fast" test suite will take more than 120s to run, so don't set a 120s timeout
- My hard drive is not an infinite resource, so don't generate GBs of temporary garbage

## Code Style Guidelines

### General
- Always run the linter tools on code you write
- Indentation: always try to minimize indendation
	- FIRST RESORT: Avoid defensively adding try/catch to everything
	- SECOND RESORT: Use early return/break/continue
	- THIRD RESORT: Single-line conditionals: a single statement on the same line
	- LAST RESORT: Method / function outlining
- Naming: prefer short names that are full words
	- You may still use single letters ('i') for loop induction variables and the like
	- Avoid cryptic overly shortened names
	- Do not propose or implement verbose names
- DRY: abstract common functionality to minimize repetition
	- If repetition is obvious, clean it up
	- Don't leave several near-identical helpers in place once the shared structure is clear
	- Avoid parallel logic paths
- Preserve architectural layering
	- Don't create import cycles, and if you do, don't hack your way out of it, redesign
- Avoid stringly dispatch
	- Don't introduce `kind` fields, string tags, or tuple-shaped pseudo-variants when classes or methods can model the cases directly

### Python Code
- Imports: Use absolute imports, organize by standard library, third-party, local
- Only ever use unconditional imports at the top of a file
	- No imports hidden within a function or method
- Naming: snake_case for functions/variables, PascalCase for classes
- Types: Add type hints where appropriate, use Python 3.10+ features
- Error handling: Use specific exceptions, prefer context managers
- Use itertools instead of writing dumb loops
- Prefer direct names for helpers
	- Avoid bloated names for simple operations; name things by what they are, not by ceremony
- Avoid broad dynamic introspection when normal typing will do
	- Repeated `getattr(..., "type", None)` / `hasattr(...)` style branching is a smell; normalize inputs earlier or use real variants
- Don't invent parallel identity mechanisms if frozen dataclass equality already works
- Don't add compatibility behavior unless it is requested
- No using semicolons to put two statements on one line
- No using walrus := operator

### PaulTalk (.ptalk) Code
- Standard library design rules can be found in `Standard Library Design Rules.txt`
- Classes: PascalCase (e.g., `class Animal extends Organism {}`)
- Functions/Methods: snake_case (e.g., `def foo(x : T) -> U {}`)
- Variables/Fields: snake_case with @ prefix for fields (e.g., `@name : String`)
- All fields are private; use `getters @a, @b` syntax to define getters/setters
- Types: Use explicit type annotations only for parameters, fields, return types
- Imports: Use `import module;` format, semicolon-terminated
- Annotations: MINIMIZE unnecessary annotation clutter
- When the required array size is known, supply its capacity at construction.
- Do not reflexively no_export everything. Re-export is the default on purpose.

### Testing
- Keep `tests.py` as the suite entrypoint and test selector
- Add compiler behavior tests in `test_modules/compiler_negative.py` or `test_modules/compiler_positive.py`
- Add CLI/cache contract tests in `test_modules/contracts.py`
- Do not couple tests to implementation details!
- Add perf cases by creating a `.ptalk` file in `test_modules/perf_cases/` and registering it in `test_modules/perf_cases/manifest.json`
- Shared harness utilities live in `test_modules/base_case.py` (`CompilerTestCase`)
- Test both successful compilation and error cases
- Use `self.compile_and_run(code, expected_output, test_name)` for success cases
- Use `self.compile_fails(code, expected_phrase, test_name, expected_category=...)` for failure cases
- `self.run_mini_code(...)` is still available as a compatibility wrapper
- Per-test temp source files are cleaned in `tearDown()`; build/bin dirs are cleaned at process exit
- Test names: I don't know why I have to repeat this, but USE SHORT NAMES
- Put tests in the right layer
	- CLI/cache/build-system contracts belong in `contracts.py`
	- Multi-file compiler behavior belongs in compiler positive/negative suites
	- Add harness support to `base_case.py` if needed

### Project Structure
- Compiler pipeline: parse → type check → MLIR gen → optimize → LLVM gen → link
- Source code paultalk files in `lib/` directory with `.ptalk` extension
- LLVM utilities in `data_files/` with `.ll` extension
- Grammar definition in `data_files/grammar.lark`

## Communication Guidelines

### Report Length

If giving a final report on the implementation of a feature, or a set of features,
The length of your report should generally be proportional to the amount of time you worked on it
If you work on something for 3 hours, a paragraph summary is NOT SUFFICIENT
You almost certainly did more noteworthy things in 3 hours than fit in a paragraph
The user will suspect you are concealing things if you work for a long time and write a brief report

### Providing Context

If reporting an issue or dilemma to the user, provide SUFFICIENT context
The user has not been closely watching every action you took in the last 2 hours
They need to be provided relevant context so they can understand the problem
The user has no reason to be familiar with shorthand vocabulary you invented internally
Internal shorthand without proper context will come across as pure gibberish

## Decision-Making Cheat Sheet

### I was writing PaulTalk code when I encountered a compiler bug

STOP working on the PaulTalk code and investigate the compiler bug.
DO NOT contort PaulTalk code around the bug.
If the compiler bug has an easy obvious fix, fix it.
You may add a MINIMAL regression test if APPROPRIATE. Not all fixed bugs need tests.
Determine whether ACTUALLY EXISTING bitcodes are impacted by the compiler change.
If they are, regenerate the affected bitcodes.
Then RETURN to the original PaulTalk coding work.

If the compiler bug does NOT have an easy obvious fix, or requires a POLICY DECISION,
Then STOP WORK and REPORT the issue.

### I was writing PaulTalk code and I felt that (another part of) the stdlib was missing useful functionality

RECORD the missing useful functionality in `Design Docs/StdLib Suggestions.md`
RECORD what code would be written differently if you had that functionality
CONTINUE writing code without modifying the stdlib

### I was writing PaulTalk code and I felt a language feature was missing

Same procedure as above, except record in `Design Docs/Language Suggestions.md`

### I noticed that some of my instructions are contradictory or confusing

Record in `Design Docs/Guidance Feedback.md`

### I changed the compiler and now existing code is failing to type-check

DO NOT start adding annotations to existing code.
CONSIDER whether the existing code should be valid.
CORRECT your compiler change if the existing code should be fine.
STOP AND REPORT the issue if the existing code is actually problematic.

# How to write good code

The linter rules are designed to funnel you into a space where you can recognize patterns and make good abstractions.
You have to be able to recognize the patterns and make appropriate choices.

The rules on indentation and line length will tend to force you to outline code into procedures.
Often these procedures will have to operate on the same pieces of data.
Which brings us to pattern 1.

## Pattern 1: A (possibly growing) number of functions (or methods) are taking the same parameter list

```
def foo(a : A, b : B, c : C) -> Bool { ... }
def bar(a : A, b : B, c : C) -> i32 { ... }
def baz(a : A, b : B, c : C) { ... }
```

Maybe there's a missing class?

```
class CharmingName {
	@a : A
	@b : B
	@c : C

	def init(@a : A, @b : B, @c : C) {}
	def foo() -> Bool { ... }
	def bar() -> i32 { ... }
	def baz() { ... }
}
```

Data that moves together often belongs together.

## Pattern 2: Maybe the class already exists

```
def foo(a : A, an_integer : i32) -> Bool { ... }
def bar(a : A, an_array : Array[f64]) -> i32 { ... }
def baz(a : A, a_string : String) { ... }
```

Consider putting these on the common receiver

```
class A {
	...
	def foo(an_integer : i32) -> Bool { ... }
	def bar(an_array : Array[f64]) -> i32 { ... }
	def baz(a_string : String) { ... }
}
```

UNLESS class A shouldn't know about these operations or the other parameter types.
For instance, if A is String and the operations are specific to some particular domain.

## Pattern 3: A subtler case

```
def foo(a : Array[Cat], an_integer : i32) -> Bool { ... }
def bar(a : Array[Cat], an_array : Array[f64]) -> i32 { ... }
def baz(a : Array[Cat], a_string : String) { ... }
```

Might warrant a little wrapper class

```
class Cats extends Collection[Cat] {
	@cats : Array[Cat]

	def init(@cats : Array[Cat]) {}
	def foo(an_integer : i32) -> Bool { ... }
	def bar(an_array : Array[f64]) -> i32 { ... }
	def baz(a_string : String) { ... }
	def iterator() -> Iterator { return @cats.iterator(); }
	def size() -> i32 { return @cats.size(); }
}
```

Or a subclass, for less boilerplate and more functionality, if it's substitutable


```
class Cats extends Array[Cat] {

	def foo(an_integer : i32) -> Bool { ... }
	def bar(an_array : Array[f64]) -> i32 { ... }
	def baz(a_string : String) { ... }
}
```

These are appropriate if Array shouldn't already know about these operations.

And if you think about it, 'a' might not be the first parameter in all of those procedures.
And maybe those procedures aren't all written one after the other.
So try to recognize the pattern even when it's not obvious.

## Pattern 4: It's hard to fit the full signature in the line width restriction

```
def part(shape : RegionShape, key : String, laws : RegionRules, rec : NamedType) -> OutputPart? {
	...
}
```

I know that 'part' is already a short name that conveys the meaning of the operation. But the signature is too long for the linter.
I'm considering renaming it something worse like 'at' to satisfy the linter, but this is wrong.
Shortening names and creating type aliases can only take you so far. The problem is that this signature is itself bad.
You also can't split the signature onto multiple lines because the linter disallows that.
Look at what the garbage signature says about what abstractions are missing and where ownership is in the wrong spot.
Then fix the underlying design issue instead of being lazy and making the name worse to satisfy the linter.
The line width restriction is an alarm bell for when things are poorly thought out. It's not arbitrary.

## Pattern 5: A method on the wrong class

```
class A {
	@data : D

	def foo(b : B) {
		b.z() = b.x() + b.y();
	}
}
```

Why is this method on A, if all it does is manipulate B?
It doesn't touch A's data, or call A's other methods.

It is sometimes okay to not use any fields or call other methods on self.
For example, methods expecting overrides from subclasses sometimes do that.
But it can be indicative of a method on the wrong class.

## Pattern 6: Should be an operator or method

```
def array_same(a : Array[i32], b : Array[i32]) -> Bool {
	...
}
```

This should be a == method defined on Array[T].
It's fine if you write something first as a procedure and then recognize that it should be an operator.
Just make sure you recognize it, and fix it once recognized.
The same goes even if it isn't a symbolic operator

```
def same_shape(a : Matrix, b : Matrix) -> Bool { ... }
```

should be Matrix.same_shape(other : Matrix)

This is often the case if you have a signature of the form

```
def foo(a : A, b : A) -> Bool
```

or frankly even of the form

```
def foo(a : A, b : A) -> T
```

UNLESS class A shouldn't know about the operation foo or the type T.

## Pattern 7: I put more than 10 fields in a declaration

Applying the prior rules will tend to move data into classes.
That can easily produce a class with more than 10 fields after a while.
The class is probably doing too many jobs and ought to be split into multiple classes.
Again, the rule is an alarm bell for a clunky abstraction, not an arbitrary limit.