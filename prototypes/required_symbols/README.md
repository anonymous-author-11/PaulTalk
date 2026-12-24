# Required external symbols

Each module can define a symbol locally or request its external declaration. The first mention wins. The benchmark replays 94,828 requests and 144 definitions from 37 compiler modules and checks the complete ordered output of 1,685 external declarations. An encoded negative ID denotes a definition.

`KnownSymbols` snapshots the UTF-8 bytes when a name first appears. Its probe compares the hash, length and bytes. The directory holds offsets directly, so determining whether a name has been seen needs no generic collection lookup. The compiler keeps its ordered output separately. `examples.mini` forces growth and tests duplicate, empty, Unicode and embedded-zero spellings and a full equal-length hash collision.

```powershell
python -m zipfile -e prototypes/required_symbols/workload.zip artifacts/symbol-replay
executables/paultalk.exe compile prototypes/required_symbols/benchmark.mini --build-dir temp_build -o temp_bin/symbol-replay.exe
temp_bin/symbol-replay.exe artifacts/symbol-replay/externals
```

Rows give nanoseconds for registration across the entire capture. Loading the trace and checking the order happen outside the timers. Add `--debug` for the development backend.
