# Tests in PaulTalk

Use `import testing;` to write tests for a PaulTalk program. For the
compiler's own tests, see the [compiler test suite](../../test_modules/suite/README.md).

A suite runs named procedures. A procedure receives a fresh `Test`. A failed
assertion ends the current procedure. The suite continues with the next test
and returns false if any test failed.

```text
import testing;

extern def exit(status : i32)

def append(test : Test) {
    values = [1, 2, 3];
    values.append(4);
    test.equal(values.size(), 4);
    test.equal(values.[-1], 4);
}

suite = Suite{};
suite.add("append", append);
if not suite.run() { exit(1); }
```

`test.equal(actual, expected)` compares integers, booleans and text.
For any `T <: Equatable[T]`, use `test.equal(actual, expected, message)`.
A text mismatch identifies the first differing line. Failures include the
assertion site when line information is available.
`test.near(actual, expected, tolerance)` checks an absolute error bound.
Use `test.at_most`, `test.contains`, `test.excludes` and `test.require` for
other assertions. `test.raises(message, action)` checks that a no-argument
procedure raises an exception whose message contains the requested text.

`test.subtest(name, action)` records a failure and lets the parent continue.
`test.subtests()` exposes each child's name, failure count and skip status.
`test.skip(reason)` skips the current case. Resources acquired with `taking`
are released when a test returns or raises.

A call to `suite.run(4)` permits four tests to be active at once. This helps
when a test waits on a subprocess or another scheduler-aware operation.
CPU work on the runner's thread remains sequential. Give concurrent cases
separate working directories. A case that needs its own state or explicit
suspension contract can implement `TestCase.name()` and `TestCase.check(test)`
and register with `suite.add(case)`. To report results yourself, extend
`TestReport` and pass the instance to `suite.run(jobs, report)`.

`Benchmark{warmups, runs}` collects one series. Use `measure(action)` to
time a procedure, or `record(ns)` to supply each measured duration when
setup and validation need to stay outside the timer. `mean_ns()` and `median_ns()` require
a complete series. Run benchmarks with no other cases active.
