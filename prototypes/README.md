# Compiler performance prototypes

These directories preserve individual experiments. [Region paths](region_paths/README.md),
[external symbols](required_symbols/README.md) and [module output](module_output/README.md)
include their workloads. The [parser](parse/README.md) accepts a list of
source files. Those four benchmark drivers run with the current compiler.

[Import visibility](import_visibility/README.md) and [syntax views](syntax_views/README.md)
use earlier compiler interfaces. The original traces are included. See the
individual notes before trying to replay them.

[Class](class_lookup/README.md), [field](field_lookup/README.md),
[member](member_lookup/README.md) and [method](method_lookup/README.md)
lookup used local snapshots under `artifacts/` outside Git.

[Forwarding](forwarding/README.md) includes examples of an integrated feature.
The [transfer sketch](transfer/README.md) predates the library implementation.
[Passing references by address](addresses/README.md) and
[object headers](object_headers/README.md) explore alternative representations.

For current build timings, use the [suite's compiler benchmark](../test_modules/suite/README.md#performance).

## Running a new experiment

Choose a frontend phase that matters to an ordinary build. Estimate its feasible cost from the work required and controls on the target machine. Set optimized and debug budgets before writing the prototype. Design the data layout and traversal, implement them in a separate directory, and measure against those budgets.

Once a prototype meets its budgets, polish it and review the operations behind its buffers. Ask what the client actually needs to do, which existing library types already express it, and whether two pieces of code own the same responsibility. Try promising alternatives against the preserved prototype on the same workload in both modes. When a result changes, distinguish the cost of changing the representation from the cost of calling through a new interface. Record what proved worth keeping.

Integrate the chosen design, review names and ownership again, and measure the ordinary compiler build with the same inputs. Keep the standalone prototype runnable.

The [import-visibility](import_visibility/README.md) and [syntax-view](syntax_views/README.md) prototypes include comparisons from this review.
