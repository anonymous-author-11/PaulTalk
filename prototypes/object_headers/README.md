# An object header instead of repeated reference copies

> **Experiment notes.** The offline measurements used saved bitcode under `artifacts/debug21`. Those inputs are outside the repository.

This is an offline experiment on the LLVM IR emitted by the PaulTalk debug frontend.
It measures a change to the representation used at calls. The installed toolchain still
emits its usual ABI.

## What moves

An ordinary object allocation gains an immutable 32-byte header immediately before its
user fields. The header has the old reference layout, including the vtable, address of
the fields and region ID. The two receivers each occupy one pointer argument. An ordinary
object parameter also carries its interface's four-byte vtable offset separately.
Different views of an object can now share one address, and the caller can pass a
result on to another method directly.

The model keeps the original layout for values stored in fields, arrays and erased
generics. This means the header adds memory per object. Code that operates on the old
layout can still use it. The rewriter generates field reads to bridge the two forms.
That explains why the unoptimized IR grows even as the machine code shrinks.

A boxed integer uses the space normally occupied by an address for its value. The model
uses the built-in type tables to identify interfaces that can receive a scalar, then
passes a snapshot for those conversions. Some runtime calls and primitive factories
keep their original ABI. Dynamic methods with erased arguments also keep wide results.
Two calls to the same dispatch slot in `Text.join` used different LLVM return types
with the same physical size. Compressing just one of those signatures broke the call.

## Replay

`model.py` consumes LLVM text printed immediately after MLIR translation, before helper
linking. For example, using files from the saved sample directory, run the following
from the repository root.

```powershell
$sample = 'artifacts/debug21/thin-study/sample'
python prototypes/object_headers/model.py "$sample/builtins.ll" "$sample/original.ll" "$sample/new.ll"
python prototypes/object_headers/model.py "$sample/builtins.ll" "$sample/helpers.ll" "$sample/new_helpers.ll"
```

The first input supplies the primitive vtables in both commands. The second command
rewrites the dispatch wrappers. The headers have to agree on both sides of a call.

For the full experiment all 568 modules were rewritten. The private runtime used the
changes in `runtime.patch`. The scheduler allocates jobs outside the ordinary object
constructor. Compaction needs the allocation base, 32 bytes before the field address.
It copies the header, fixes its pointer to the moved fields, and scans only the fields.
The patch applies to private copies of the two runtime sources, with LF line endings.

## Limits

The experiment reconstructs ownership of the reference from the printed operations
and signatures of this corpus. A production implementation would have to establish
this from PaulTalk's types, particularly for mixed scalar and class implementations,
escaping inline values, coroutine payloads, return-type adapters and foreign calls.
The model is specific to this debug IR and the tested Windows x86-64 layout.

The resulting two executables compiled all 308 compiler modules to identical MLIR.
Their ordinary debug builds also produced identical machine code. Both executables
still generate the original layout for the programs they compile. The time to produce
the experimental executable itself includes an offline rewrite. The compiler build
times measure running that executable, a different question.
