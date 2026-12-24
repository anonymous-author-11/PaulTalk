# Region path lookup

Given a sequence of region paths, find the first slot with a specified name. A query ending in a dot asks for the first path with that prefix. Duplicate names, empty names and arbitrary input order are supported.

`index.mini` stores the spellings in one byte buffer. A chain entry contains the original slot, the prefix length and a link to the next candidate. Construction visits the slots in reverse so the earliest match is first in its chain. Lookup checks both the length and the bytes. `examples.mini` exercises ordering, duplicates, Unicode, embedded zeros and misses.

`workload.zip` contains the eight-module trace. The benchmark checks all 30,749 answers before timing five fresh constructions and lookups across 189 layouts.

```powershell
python -m zipfile -e prototypes/region_paths/workload.zip artifacts/path-replay
executables/paultalk.exe compile prototypes/region_paths/benchmark.mini --build-dir temp_build -o temp_bin/path-replay.exe
temp_bin/path-replay.exe artifacts/path-replay/slots
```

Each row reports the layout count, construction nanoseconds, lookup nanoseconds and checksum. The expected checksum is 9483109. Add `--debug` to measure the development pipeline.

The original map took 115/144 ms to build/query in optimized code and 283/339 ms in debug on the December 10 baseline. The chained index took 2.18/5.04 ms optimized and 3.15/7.21 ms debug. In a separate interleaved comparison, factoring the spelling storage into `PackedStrings` cost 0.44 ms optimized and 0.48 ms debug across the complete trace. The compiler uses that version. A generic `Chains[T]` backed by separate arrays of values and links cost 9.44 ms optimized and 14.78 ms debug over the fused version. Those measurements include the costs of the representations as well as the calls.
