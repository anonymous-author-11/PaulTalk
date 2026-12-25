# Forwarding

Start with [listings](examples/listings.ptalk) and [their client](examples/surface.ptalk).
Both the [PaulTalk compiler](../../compiler/classes/forwarding/methods.ptalk)
and the [Python compiler](../../forwarding.py) implement forwarding.

For the current [compiler tests](../../test_modules/cases/forwarding), run
`python tests.py --subject forwarding`. The example scripts in this folder
use PowerShell 7. Run them from the folder containing `prototypes` and `executables`.

```text
pwsh -File prototypes/forwarding/check.ps1
pwsh -File prototypes/forwarding/check.ps1 -Release
```

To build a private copy from current source and test it instead, run

```text
pwsh -File prototypes/forwarding/build.ps1
pwsh -File prototypes/forwarding/check.ps1 -Compiler artifacts/forwarding/ptalk.exe
```

## What to try

- [Named](examples/named.ptalk) takes an arbitrary implementation of an interface.
  [Pixel](examples/pixel.ptalk) uses two independent targets.
- [Listing and StaffRecord](examples/listings.ptalk) wrap the same employee. Only
  `StaffRecord` exposes `salary()`. [Calling it on Listing](reject/extra.ptalk) fails
  because the field is declared as `Named`. Neither wrapper inherits from `Named`.
- [Contact with an employee](examples/subtype.ptalk) explicitly extends `Named` and
  `Badge`. It forwards the full `Employee` interface, including `salary()`.
- [Chained wrappers](examples/chained.ptalk) forward a generic getter and override
  one overload. [Adapter](examples/adapter.ptalk) satisfies an abstract method using
  an unrelated object.
- [Series](examples/series.ptalk) forwards the full `Indexed[Element]` interface.
  Its [client](examples/indexing.ptalk) searches sorted integers, maps a function
  over them, and counts unordered elements. [Searching unordered elements](reject/indexing.ptalk)
  fails at the call to `lower_bound`.
- [Bounded overloads](examples/bounds.ptalk) show how an explicit method can override
  one conditional alternative while other types still use the forwarded fallback.
  [Ranking](examples/ranking.ptalk) also exercises a conditional parent, a compound
  type argument, and methods with type parameters of their own.
- [Contact](examples/contacts.ptalk) wraps an existing [Person](examples/people.ptalk).
  The [client](examples/references.ptalk) writes through both references and reads
  through a subclass of the wrapper.
- [Covariance](examples/covariance.ptalk) exercises the animal example. The kennel
  calls its own `pet()`, so it can rely on getting a dog even when the child returns an animal.
- [Cursor](examples/cursor.ptalk) wraps the standard library's generic iterator.
  [Factory](examples/factory.ptalk) supplies its own `copy() -> Self` and inherits a factory.
- [Rejected programs](reject) exercise field privacy, type variance, initialization,
  conflicts and region requirements.

## Forwarding rules

Write `forwards @field` or `forwards @a, @b, @c` after the fields and any class region clause.
The field's declared type determines which instance methods are visible, including
inherited ones. The actual object may be any subtype of the field type.
Only `extends` establishes subtyping. When the field also implements a declared
parent, the parent view uses the field's storage. The field remains the
receiver inside the called method. In [the dispatch example](examples/dispatch.ptalk),
`child.name()` calls the wrapped object's `id()` and returns 4, while
`child.id()` returns 5.
The wrapper supplies its own constructors. Its own methods take priority, and two
targets offering the same signature require an explicit override.

The wrapper's source and its descendants can use the target's public methods.
Direct access to inherited storage is reserved for the compiler. A target is
initialized in `init` and cannot be reassigned afterward. A target method returning
`Self` returns the declared field type through the wrapper. If an inherited method
promises the wrapper's own `Self`, supply an explicit implementation. The compiler
also requires explicit implementations for yielding methods and parameters that
depend on the original receiver.

Forwarded methods retain their `where` clauses. For example, forwarding
`Indexed[Element]` turns the condition on `lower_bound` into
`Element <: Comparable[Element]`. The compiler checks the condition at the call.
The wrapper itself can hold an indexed collection of any element type.

The [column example](../../test_modules/cases/forwarding/columns.ptalk) both
extends `Indexed[T]` and forwards to it. Its inherited `slice()` promises
`ret.source == self`. The target's `slice()` supplies `ret.source == @items`.
The class declares `regions { @items == self }` to make both promises hold.
It implements `values()` itself so that clients get the column back.
