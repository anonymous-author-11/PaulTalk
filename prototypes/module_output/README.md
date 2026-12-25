# Writing a module for MLIR

The compiler writes a module as a stream of UTF-8 fragments. The MLIR parser accepts a pointer and length, and requires an accessible zero byte immediately beyond that length.

To run the replay from the folder containing `prototypes`:

```text
python -m zipfile -e prototypes/module_output/workload.zip artifacts/module-replay
executables\ptalk.exe compile prototypes/module_output/benchmark.ptalk --debug -o temp_bin\output.exe
temp_bin\output.exe artifacts\module-replay
```

For comparison, compile `baseline.ptalk` in the same mode and pass it the same directory. Both reproduce all 44,815,213 bytes from 37 modules and check the terminator. The reported nanoseconds exclude loading and validating the fixture. The baseline includes the final copy made by the original backend. `examples.ptalk` covers an empty module, source offsets, an embedded zero, growth, and writing after inspection.

`capture.ptalk` records the original write order and bytes. Each trace starts with the source-size estimate, followed by signed integers encoding prepare, single-byte, and range writes. Replay supplies ranges from one contiguous source per module. It preserves fragment lengths and contents; a full compiler run also measures the original locations of those fragments in memory.

`module_text.ptalk` preserves the first implementation that met both budgets. The [integrated version](../../compiler/ir/instructions.ptalk) separates contiguous byte storage from the MLIR terminator. The buffer may move on a later write.
