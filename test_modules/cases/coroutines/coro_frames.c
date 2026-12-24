typedef int (*callback)(int);

// Force a chain of C frames, each with a pointer into its caller's array.
static __attribute__((noinline)) int descend(callback fn, int depth, int value, volatile int *parent) {
    volatile int local[32];
    for (int i = 0; i < 32; i++) local[i] = value + i;
    int before = *parent;
    int result = depth ? descend(fn, depth - 1, value + 1, &local[depth % 32]) : fn(value);
    if (*parent != before) return -1;
    for (int i = 0; i < 32; i++) {
        if (local[i] != value + i) return -1;
    }
    return result;
}

int through_c(callback fn, int depth, int value) {
    volatile int root = value;
    return descend(fn, depth, value, &root);
}
