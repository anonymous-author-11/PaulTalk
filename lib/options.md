# Command-Line Options

Import `options` explicitly. `Options` declares flags and value-taking options;
`parse` accepts an `Iterable[String]` or an `Iterator[String]`. `ProgramArgs{}`
supplies the process arguments without its program name. Iterators are consumed
from their current position through the first nil and are not closed by the parser.

```text
import options, program_args, array;

options = Options{}.flag("debug", 'd').value("output", 'o')
    .value("build-dir", "build").value("backend", "region").value("jobs", 'j', "1");
args = options.parse(ProgramArgs{});
output = args.["output"];
directory = args.["build-dir"];
backend = args.["backend"];
jobs = args.["jobs"] into i32;
debug = args.has("debug");
inputs = args.positionals();
```

Here `--output` is required because `args.["output"]` reads it unconditionally.
The `array` import makes the return type of `positionals()` visible.

Register names without leading dashes. Long names are case-sensitive, nonempty,
and cannot contain `=`. A Character argument is a short alias: one printable
ASCII character other than `-`. A String argument supplies a default value;
the three-argument form supplies both an alias and a default.
Declarations copy their names; changing the supplied String afterward does not
change the schema. Invalid or conflicting declarations are rejected before
either spelling is registered.

Flags accept `--debug` and `-d`. Value options accept `--output file`,
`--output=file`, `-o file`, and `-ofile`. An attached value may be empty:
`--output=` supplies an empty String. The first `=` separates a long option from
its value; subsequent `=` characters belong to the value. For short options,
everything after the alias is the value, so `-o=file` supplies `=file`.

A required value consumes the next argument even if it starts with a dash:
`--jobs -1` supplies `-1`, and `--output --` supplies `--`. Otherwise `--` ends
option recognition and is omitted from the result. A lone `-` is positional.
Options and positional arguments may be interleaved until the end marker.
Positionals retain their input order. Values and positionals may contain Unicode,
spaces, quotes, or empty text; the parser performs no shell splitting or unquoting.

The returned `Arguments` uses canonical long names for all queries, even when a
short alias was supplied. `has(name)` checks the presence of either kind of
option. `get(name)` returns a value or nil; flags have no String value.
`args.[name]` requires a value and raises if it is absent or names a flag.
`get_or(name, fallback)` supplies a fallback when no String value is present.
`positionals()` returns the positional String array. Separate values and
positionals retain their input Strings; attached values are copied out of their
token. Results also retain the schema's canonical names.

Unknown options, missing required values, values supplied to flags, duplicate
occurrences (including long/short aliases of the same option), and invalid or
conflicting declarations raise `ArgErr` through the current `err` handler.
Parsing creates a fresh result each time and does not change the schema.
Defaults are copied into the result only for omitted value options; an explicit
empty value overrides a default. Defaults count as present for `has()` and do
not suppress missing-value or repeated-option errors.

Call `describe(text)` after a flag or value declaration to describe that option.
`help()` returns option lines in declaration order, including short aliases,
value markers, descriptions, and defaults. It neither prints nor handles a help
flag automatically; the application chooses its usage line and where to write it.

```text
import options, program_args, io;

options = Options{}.value("jobs", 'j', "2").describe("Maximum concurrent jobs")
    .flag("help", 'h').describe("Show help");
args = options.parse(ProgramArgs{});
if args.has("help") { IO.print(options.help()); }
```

The application decides which options or positional arguments are required,
which values are allowed, and which numeric ranges make sense. Use existing
Text conversions such as `into i32` for numeric values. The parser does not support
short-flag clusters, abbreviated names, repeatable options, automatic help handling,
subcommands, response files, or environment/configuration defaults.
