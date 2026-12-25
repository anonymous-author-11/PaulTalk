# Grouping values by integer ID

> **Experiment notes.** These variants use the [original resolver](../README.md). The isolated `bucket.ops` trace was local to the experiment.

The resolver records a sequence of (file, flag) values per spelling. The
variants preserve the import workload and independently vary the directory
that locates a row and the storage used for that row.

| Variant | Directory and row representation |
|---|---|
| `multimap` | The stdlib Swiss map of arrays |
| `dense` | One array per ID, growing the directory on insertion |
| `compact` | One integer per ID referring to an array for each nonempty row |
| `registered` | Register an array when the resolver assigns an ID |
| `hash_records` | A Swiss map of head indices into a shared pool of newest-first records |
| `chains` | A head and tail per ID, with values and next indices in shared arrays, traversed in insertion order |

The earlier `records` variant in [the walks](../walks/README.md) is the direct-index counterpart to `hash_records`. `lazy.ptalk` preserves the attempted nullable array directory. The current PaulTalk compiler rejects the open descriptor for `Array[Array[V]?]`.

In the shell environment described in [the parent README](../README.md), stage a variant in a fresh directory.

```powershell
python prototypes/import_visibility/buckets/prepare.py dense artifacts/bucket-run/trial
executables/ptalk.exe compile artifacts/bucket-run/trial/measure.ptalk --build-dir temp_build -o temp_bin/buckets.exe -- bcrypt.lib
temp_bin/buckets.exe prototypes/import_visibility/inputs prototypes/import_visibility/walks/requests 12
```

The resolver checks every answer for 4,489 queries and every list of defining files for 2,511 searches. The first timer includes building the name index. The second repeats the searches with prepared headers.

For the isolated operations replay, compile the staged `density.ptalk` and pass `artifacts/bucket-study/bucket.ops` and an ID spacing of 1, 16, or 64. The trace contains the ordered inserts and row reads made during the 4,489 queries. Changing the spacing preserves their contents and expected checksum.

`grammar.ptalk` compares the grammar's array-of-arrays layout with the scalar packed layout in `production_rows.ptalk`. It reads `artifacts/bucket-study/grammar.rows`, containing symbol IDs and rule-start positions from `lib/lr/paultalk.grammar`. It times construction separately from 64 full traversals. `snapshot.ptalk` checks the fixed layout after the input has changed. `examples.ptalk` and `chain_check.ptalk` exercise ordering, duplicates and retained row handles.
