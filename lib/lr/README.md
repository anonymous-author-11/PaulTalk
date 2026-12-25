# LR Parser Generator

This is an independent canonical LR(1) parser generator written in PaulTalk.
It does not replace the compiler's Lark parser.

`generator.ptalk` constructs the automaton and emits PaulTalk tables.
`parser.ptalk` supplies the shared runtime and concrete syntax tree types.
An internal builder owns the unfinished tables. `Automaton` contains only the
completed parser, item sets, and diagnostic contexts. Finished productions,
tables, and syntax-tree children expose indexed sequences, not mutable arrays.
`Automaton.parser(messages)` returns a parser with the supplied diagnostic text;
it does not change previously returned parsers. `Report{automaton, messages}`
owns the examples used by both reports. Source emission can also use
`emit(automaton.parser(messages), output)` without searching for examples.
The command-line program is `lib/exhibits/parser_gen.ptalk`:

```text
parser_gen grammar-file messages-file output.ptalk
```

The output module exports `make_parser()`. The accompanying `output.ptalk.states`
lists each state's grammar items, assigned diagnostic, and generated error
example. Items at the same rule position share one line listing their lookaheads.
`output.ptalk.errors` groups states into diagnostic contexts and reports
custom-message coverage.
Generated source and state numbering are deterministic for the same inputs.

## Grammar

Declarations before the productions specify the start symbol and terminals.
There must be one `%start` declaration; `%token` declarations can span several
lines, each beginning with `%token`.
Each following line defines one named production. An empty right-hand side is
an empty production. Lines beginning with `#` are comments.
Fields are separated by ASCII whitespace. Line splitting accepts the standard
line endings; grammar errors retain the input line number. Names and production
fields are views of the grammar text rather than copies of each word.

```text
%start statement
%token IDENT INT EQUAL SEMI
assign : statement -> IDENT EQUAL expression SEMI
name : expression -> IDENT
number : expression -> INT
```

`EOF` is reserved and implicitly numbered zero. It is not written in productions.
All other symbols must be declared terminals or have a production. Labels must
be unique. There is no implicit conflict resolution. Express precedence through
grammar levels, as in `test_modules/cases/lr/expression.grammar`.

An explicit `%shift LABEL TOKEN...` directive prefers shifting those tokens over
reducing the named production. For example, `%shift class_value LBRACE` allows
an opening brace to continue a constructor expression rather than finishing a
bare class expression. This resolves only the specified shift/reduce conflicts;
all other conflicts, including every reduce/reduce conflict, reject generation.
Shift directives can follow the declarations. Unknown labels or tokens are errors.

## Messages

An entry consists of a token sequence on its first line and diagnostic text on
the following lines. Separate entries with a blank line.

```text
IDENT EQUAL SEMI
Expected an expression after '='.
```

Generation replays each sequence through the parser. It must fail exactly on its
last token. A valid sequence, incomplete prefix, earlier error, or duplicate error
state rejects the messages file. State numbers are derived from these examples,
not stored in the input file. Changing the grammar therefore rechecks the mapping.

The text applies to every input failing in that state, not just the example.
Prefix an example with `%context` to share its text among states with the same
grammar-rule positions, ignoring their lookahead sets:

```text
%context ID ASSIGN SEMI
Expected an expression after '='.
```

This covers the corresponding assignment error inside functions and nested
blocks without repeating the message. Plain examples remain exact-state
overrides, independent of their order relative to shared examples. Duplicate
shared assignments to one context, or duplicate exact assignments to one state,
are errors.

Sharing a message does not merge parser states or their actions. The `.errors`
report shows each context's rule positions, member states, tokens expected in
every member, and tokens expected in only some members. Use wording valid for
the whole context, or supply an exact override when the surrounding syntax
matters. Uncovered and partially covered contexts are identified explicitly.
For example, a state containing only `ident -> ID .` does not say whether that
identifier is a parameter, a loop binding, or a handler name. The supplied
messages use exact-state examples for those cases instead of assigning an
incorrect message to every use of an identifier.
The coverage count describes custom messages, not acceptance of invalid input.
Unmapped errors report the unexpected token and, when short enough, its expected
token set.

## Generated Examples

Generation now adds a token-sequence example to each witnessed state in `.states`
and selects a short representative for each diagnostic context in `.errors`.
For example:

```text
  example in state 369: ID ASSIGN EOF
```

Use the token sequence as the first line of a message entry, followed by the
diagnostic text. Prefix it with `%context` only when the wording applies to the
whole group. The numbers in the report help inspect this particular automaton;
message entries continue to identify states by replaying examples, not by number.

`Examples{parser}` computes the examples once and discards its search state.
`get(state)` returns an indexed sequence including the final rejected token,
or nil when no example was found. `examples.[state]` raises for a missing example.
`count()` reports how many states have examples. A `Report` constructs one such
collection and reuses it for both `describe(output)` and `diagnostics(output)`.

The search first computes short terminal derivations of grammar symbols, then
short paths through the automaton using their token counts as costs. It checks
initial and terminal-shift states by appending a rejected token and replaying the
whole sequence with the parser's existing table engine. An example is kept only
if its first error occurs on that final token in the intended state. Message-file
validation uses the same replay routine.

Explicit shift preferences can invalidate a shortest derivation. For states
still missing examples, the search tries replacing a path component with the
shortest derivation beginning with each possible terminal. This handles cases
such as a bare dictionary whose identifier key would instead start a declaration.
Nullable rules and unproductive symbols are handled without enumerating arbitrary
token strings.

This is a finite candidate search, not a completeness or global-minimality proof.
It retains one shortest path per state and tries one component replacement at a
time. `<none found>` does not prove that the state is unreachable. The output is
token sequences, not source text; spelling identifiers and literals belongs to
the language's lexer. The search does not write diagnostic wording or change any
parser actions or assigned messages.

For the current PaulTalk grammar, the search finds 6,243 verified error examples
and selects representatives for 233 of its 470 contexts. These cover every
initial/terminal-entry candidate in that automaton. The other contexts have no
generated example; the listing still includes their items and message coverage.

## Runtime

`Parser.parse` consumes a `Tokenizer`, including one final EOF token, and returns
`Syntax`. Before each token it calls `Tokenizer.next(context)`. The context's
`allows(terminal)` query says whether that terminal is available in the current
state. The existing state machine implements this interface; there is no new
context allocation per token. The lexer can choose contextual keywords and token
boundaries before reductions without seeing the whole parser or expanding a row.

`Parser.parse_tokens` accepts an already-classified `Iterator[Token]` through a
small adapter into the same parsing loop. Contextual tokenizers are separate from
ordinary iterators, because their token boundaries depend on parser state.
`Token` holds a terminal number, `Text`,
and start/end byte offsets.
The example lexer supplies text views, so a tree retains its source text without
copying every token. Do not mutate the source while using those views.
`Tree` holds the production label, children, and their enclosing span. Empty
productions have a zero-width span at the lookahead token. The parser performs no
recovery or user semantic actions; a caller can process the returned tree.

Rejected tokens raise `ParseError`, retaining the parser, state, and token with
its byte span. `expected()` returns terminal IDs. Diagnostic wording is captured
when the error is created; `detail()` returns that wording and `message()` renders
it with its location. Callers can inspect the structured failure without
extracting a position from its text.

`Tokenizer.source()` returns `Source?`. When a source is available, parser errors show a filename, one-based line and column, source excerpt,
and caret or range underline. Tokenizers without source text retain byte-offset
messages. Source context is requested only on failure and is not stored in each
token. `ParseError` and the PaulTalk lexer's failures share the `SourceError`
base, with `start()`, `end()`, `source()`, and `location()` accessors. Offsets are
half-open UTF-8 byte ranges; `location()` is nil when no source was supplied.

The table engine and message-example checker use the same single-action state
machine. Example replay keeps only the state stack, with no tokens or syntax tree.
Tables use zero for error, positive target-plus-one for shift/goto, negative
rule-minus-one for reduction, and `i32.max()` for accept; `Action` centralizes that
encoding. Each `(production, dot position)` has a dense numeric ID. A state
stores sorted position IDs with their lookahead sets in contiguous 64-bit words.
The number of words follows the grammar's terminal count; there is no 128-token
limit. This groups lookaheads within each state without merging states.

`Catalog` interns immutable kernels before closure, so an existing state's
closure is not computed again. Closure uses a reusable workspace indexed by
position ID. Adding new lookahead bits queues a position for propagation unless
it is already queued; processing it clears that flag, allowing a later addition
to queue it again. FIRST sets and nullability of production suffixes are computed
once, and productions are indexed by their left-hand symbol. A bitmap records
populated positions; enumerating its set bits produces sorted position IDs
without a comparison sort. Completed states copy only populated rows from the
workspace. `states.ptalk` contains this storage and work queue.

One traversal groups a state's advanced positions by their next symbol.
Successor kernels preserve position order, and nonempty groups are visited in
symbol order to preserve deterministic state numbering. States with different
lookahead sets remain distinct. The automaton is canonical LR(1), with no default
reductions. Interned grammar names and production labels are materialized once
as Strings so reporting does not repeatedly traverse prefixes of source views.

Source emission keeps PaulTalk quoting local to the generator and writes runs of
unescaped text together. The human-readable reports use `TextWriter.number()`
for decimal integers. `number()` is deliberately separate from raw byte writing:
the underlying byte writer emits bytes, while `number(i8)` emits decimal text.
The command-line program scopes a 64 KiB `BufferedWriter` around each destination
so small fragments are batched across formatting calls. Releasing that adapter
flushes it without closing the destination. It is a single-writer object; an
interrupted flush is never retried, since the destination may have written a prefix.

## Packed Tables

`TableBuilder` in `packing.ptalk` reuses one dense row while resolving conflicts.
Each completed row is split into blocks of 16 actions, with zero padding at the
end. Equal blocks are interned in encounter order. Untouched blocks reuse the
zero-block ID without constructing and comparing another block. `Table`
stores two flat integer arrays: the block ID for each row segment and the contents
of each distinct block. Lookup indexes the first array, then the second. Zeros
remain exact errors; there are no default reductions or state merges.
Block indices accumulate as states are discovered; completed dense rows are not
retained. The final value array is allocated at its known size. Block keys own 16
integers and a cached hash; comparing them does not go through the generic
indexed-collection interface.

The emitted module contains a small `make_parser()` function calling
`Parser.from_data` with one constant string. It contains no large array initializer
expressions and needs no external data file. The decoder builds the two compact
arrays once; it never expands them back into the dense matrix. Rules, symbol
names, and messages use the same data stream. Repeated messages share one text
entry, with a per-state index.

String literals of at least 4 KiB of UTF-8 data use the compiler's constant-source
copy path. Their bytes are copied into the usual mutable String buffer. Smaller
literals and ordinary array assignments keep their existing lowering. This
avoids representing the encoded table as a vector with hundreds of thousands
of lanes during LLVM optimization.

`Parser.encode()` and `Parser.from_data()` keep the two directions together.
The private stream format contains the symbol texts, terminal count, rules
(label, left symbol, right-symbol array), block IDs, block contents, message texts,
and message IDs, in that order. Arrays and text lists start with their lengths;
individual texts start with their UTF-8 byte lengths. Signed integers use zigzag
encoding and five payload bits per ASCII character. Bit 5 indicates continuation,
and adding 63 maps each group into printable characters. PaulTalk quoting escapes
the resulting string where necessary. Text values are views into that string,
which remains live with the parser. Regenerate emitted modules when this private
format changes.

The arithmetic example lexer and generated-parser driver live in
`test_modules/cases/lr`. They handle ASCII identifiers, integers, and that
example's punctuation.

## PaulTalk Grammar

`paultalk.grammar` and `PaulTalkLexer` in `paultalk.ptalk` cover the syntactic forms
in the compiler's `data_files/grammar.lark`: declarations, classes and methods,
generic parameters and bounds, region contracts, functions and function types,
collections, vector forms, loops, handler installation, and resource scopes.
`paultalk.messages` supplies shared example-based diagnostics for common mistakes.

Create one `Lexicon` per grammar and reuse it across files. It resolves fixed
terminal names and builds keyword/punctuation lookup tables once. Token creation
uses those cached IDs rather than looking up names such as `INT` again.
Each `PaulTalkLexer`
holds its own source, cursor, interpolation state, and cached source length.
It accepts either a named `Source` or a String, labelled `<input>`.
Do not mutate the source while lexing or while using its token views.
Identifiers and punctuation are ASCII, so their views use the known character
count directly. Identifier lookup and token construction reuse the same view;
Unicode string and character tokens retain Unicode-aware slicing.

The lexer supplies source views and byte offsets. It recognizes comments,
decimal, hexadecimal, binary and floating-point literals, character literals, and interpolated
strings. A dollar sign is literal unless it opens `${`. Write `\${` for the
literal two-character sequence. The lexer tracks brace depth so nested strings
and constructors can occur inside an interpolation. Token text preserves escapes.
Parser context distinguishes a keyword from an identifier, identifies qualified
type names, and handles adjacent tokens such as `Tuple[4xi8]` and `1andtrue`.
Setter names keep their adjacency requirement: `name=` is one token in a method
declaration, while `name =` is not a setter name. The operator names `[]` and
`[]=` must also be adjacent. The existing grammar's higher-priority `Self`
token is preserved, including its priority over longer type names beginning
with `Self` where that token is allowed.

Generate this parser with the same command-line program:

```text
parser_gen lib/lr/paultalk.grammar lib/lr/paultalk.messages generated.ptalk
```

Code importing that generated module can call:

```text
parser = make_parser();
lexicon = Lexicon{parser.grammar()};
document = Source{"example.ptalk", source};
tree = parser.parse(PaulTalkLexer{document, lexicon});
```

The result is still a concrete syntax tree, not the compiler's typed AST.
No semantic validation, error recovery, or compiler parser replacement is involved.
Disambiguation follows the existing parser, including its preference for a
declaration in an ambiguous standalone `{name: ...}` block. Dictionary expressions
such as `value = {name: expression};` are supported. Extern varargs follow the
declared grammar; the existing Lark parser currently rejects the nonempty varargs
form because of its parameter-list shift conflict.

The language regression parses the generator, parser runtime, lexer, and selected
library sources, as well as a syntax fixture and malformed inputs. It builds one
automaton for all inputs and emits its tables. Compilation of generated source is
covered by the smaller arithmetic fixture. The complete grammar currently
produces 11,745 states. Compact emission uses 13,095 distinct blocks and stores
350,460 integers instead of 2,149,335. Generated source occupies about 0.5 MiB
instead of the former 7,288,985 bytes. The full emitted parser has also been
compiled and checked against the existing parser on 416 inputs, including
malformed programs. Every decoded
table entry, rule, symbol, and message was compared with the saved dense tables.

Those states form 470 diagnostic contexts. The supplied 50 examples currently
cover 886 states in 48 contexts: 47 shared messages and three exact-state
overrides. Most contexts still use the generic diagnostic. Review the `.errors`
report when adding messages; its groups organize the work without requiring
a separate hand-written message for every canonical LR(1) state.

```text
py tests.py CompilerTests.test_lr --build-dir temp_build
py tests.py CompilerTests.test_lr_language --build-dir temp_build
```
