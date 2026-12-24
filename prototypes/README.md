# Compiler performance prototypes

Choose a frontend phase that matters to an ordinary build. Estimate its feasible cost from the work required and controls on the target machine. Set optimized and debug budgets before writing the prototype. Design the data layout and traversal, implement them in a separate directory, and measure against those budgets.

Once a prototype meets its budgets, polish it and review the operations behind its buffers. Ask what the client actually needs to do, which existing library types already express it, and whether two pieces of code own the same responsibility. Try promising alternatives against the preserved prototype on the same workload in both modes. When a result changes, distinguish the cost of changing the representation from the cost of calling through a new interface. Record what proved worth keeping.

Integrate the chosen design, review names and ownership again, and measure the ordinary compiler build with the same inputs. Keep the standalone prototype runnable.

The [import-visibility](import_visibility/README.md) and [syntax-view](syntax_views/README.md) prototypes include comparisons from this review.
