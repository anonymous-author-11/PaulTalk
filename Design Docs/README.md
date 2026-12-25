# Design notes

## Implemented features

* [Imports](../compiler/README.md#imports) gives the current syntax.
  [Namespacing](Namespacing%20Spec.md) explains how names move through
  files, package directories and re-exports.
* [Regions](../Region%20Runtime%20System.md) describes allocation and
  reclamation. [Compaction](Compaction.md#what-the-statement-does) explains
  what can move and which references have to be updated.
* [Coroutines and handlers](../Coroutine%20Design/README.md) connects
  runnable examples to the implementation and earlier experiments.
* [Forwarding](../compiler/README.md#forwarding) exposes methods of a field's
  declared type. [Delegation](Delegation-Based%20Subtyping%20Design.md)
  proposes different behavior for calls on `self` inside that field.
* The [compiler guide](../compiler/README.md#source-layout) maps the build
  and language features to their implementations. The [standard library
  guide](../lib/README.md) points to individual modules.

## Goals and proposals

[Principles](../Principles%20of%20PaulTalk%20Design.txt),
[The Zen of PaulTalk](../The%20Zen%20of%20PaulTalk),
[rationale](Rationale%20For%20Design%20Decisions.txt),
[why regions are the default](Why%20Not%20Garbage%20Collection.txt) and the
[standard library design rules](../Standard%20Library%20Design%20Rules.txt)
explain the tradeoffs behind the language.

[Language suggestions](Language%20Suggestions.md), [library suggestions](StdLib%20Suggestions.md)
and [TODO.txt](../TODO.txt) include both outstanding questions and work
completed since the notes were written. The [effect system sketch](Effect%20System.txt)
predates the current syntax. [Guidance feedback](Guidance%20Feedback.md)
records changes to contributor instructions.

## Earlier work

[Prototypes](../prototypes/README.md) preserve experiments and workloads.
[PointsToGraphs.txt](../PointsToGraphs.txt) is a sample analysis dump.
[ir_op_dependencies.txt](../ir_op_dependencies.txt) tracks the original
move from Python rewrites to PDL. For the current pass order see
[the backend](../compiler/backend/lowering.ptalk).
The [v0.8.0 release notes](../v0.8.0%20Release%20Notes.txt) describe that
release and its distribution.
