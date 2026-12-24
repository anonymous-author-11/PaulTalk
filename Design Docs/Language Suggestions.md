# Language Suggestions

## Receiver capture in function literals

Inside an instance method, an error handler such as
`with err (e : Exception) => { @probe = true; };` can refer to a field of
the enclosing receiver in the Python frontend. The PaulTalk frontend currently
captures type arguments but has no receiver for that field access. The closure
design needs to settle how long a callback can retain the receiver and how that
relationship is expressed. Directory lookup could then update a field directly
when enumeration fails.

## Narrowing Inherited Contracts

An explicit relationship list is added to inherited method relationships. Only
`no_alias` suppresses inheritance, and it cannot be combined with `ret == self`.
Consequently String.extend cannot express that it returns its receiver but copies
the input's characters without retaining them: the List.extend retention fact is
still included. A way to replace an inherited contract while retaining selected
relationships would let String.join advertise an independently owned result.
The build example's generated option help currently groups its temporary strings
with its returned String; it does not retain the Options object.

## Nullable Native Function Parameters

Direct extern calls accept `nil` for a `Buffer[T]` parameter. Calls through a native
address cast to a function type do not: that cast produces the same function type
as an ordinary PaulTalk callable, whose Buffer parameter is nonnullable.

For example, a dynamically loaded `gai_suspend` with signature
`(Buffer[i64], i32, Buffer[i64]) -> i32 uses ()` cannot receive `nil` for its timeout.
Supporting this needs a sound way to express nullable native pointer parameters,
without silently allowing nil through ordinary nonnullable function parameters
or passing PaulTalk's tagged union representation to C.

The resolver now waits through its existing notification descriptor and fallback
timeout, so it does not require `gai_suspend`. Other dynamically loaded native APIs
with nullable pointer parameters would benefit from this capability.

## Extending Inherited Overloads

A subclass currently cannot add a same-arity overload outside its parent's parameter
domain. This is an intentional rule, covered by `test_override_invalid_param_type`.
Independent overload extension would allow `EventLoop.run(Timer)` alongside inherited
`QueueScheduler.run(i32)`. The library uses `run_until(Timer)` under the current rule;
changing it would require a language decision, including preservation of parent calls.

## Returning references from callbacks

What relationships can a caller rely on for an unannotated function type such as
`(T, T) -> T`? For example, a reduction promises that its result shares the initial
accumulator's region. Its combining function can return the second operand.
With mutable objects a client can observe which argument it received.

The Python compiler rejects a direct return of the second parameter in a function
declared `ret == first`. It accepts an indirect call to a function returning the
second parameter under the same declaration. The executable returns the second
object, including mutations made through its original reference. Should an
unconstrained callback require the caller to accommodate either argument, or can
a callback parameter specify which argument supplies its result region?

## Contracts on overlapping iterator and iterable overloads

`Writer.write_from(source : Iterable[T])` promises that the writer may retain
`source.$elems`. It forwards `source` to the two-argument overload. When the
object also implements `Iterator[T]`, dispatch can select the overload that
permits retaining `source.$nxt`. The iterator contract says that `$nxt` holds
`$elems`. It allows `next()` to construct additional objects in `$nxt`.

A native control passed an object declared `Both extends Iterator[Item],
Iterable[Item]` through an `Iterable[Item]` parameter. Its `iterator()`
supplied an item numbered 1, and its own `next()` supplied an item numbered 2.
The writer received 2. Should the iterable entry explicitly request the cursor
from `source.iterator()`, or should its contract permit retaining the cursor
region of an argument that implements both protocols?

## Local capture in predicates

A search such as `params.find_index((p : Variable) => { p.name() == name; })`
needs to capture the enclosing method's parameter `name`. PaulTalk currently
only brings type parameters into scope for this function literal. With local
capture the caller could omit the explicit key argument to the predicate.

## Overloads with one callable parameter

When one overload accepts an object and another accepts a function, the
function signature can sometimes be determined before resolving the call.
For example, given `start(work : Operation[T])` and `start(work : () -> T)`,
the call `group.start(fetch)` with a named function has one possible callback
signature. Today PaulTalk reports different callback signatures even in this
case. Resolving it would remove the explicit `Callback[T]{fetch}` adapter.

## Suspending callbacks

An ordinary function value cannot currently carry a contract saying that
its suspended continuation retains an argument. For example, a function
that waits for a build needs `cont holds (project, err)`. Passing that
function to a parameter of type `(Test, Project)` loses the constraint.
An explicit contract on the callback type could let a suite register
`suite.add("import edit", import_edit)` while enforcing the same lifetimes
as the current `Scenario.check` method.
