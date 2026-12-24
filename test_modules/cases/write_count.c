#include <stdint.h>

/* Linked after LTO so a checkpoint observes precisely the preceding phase. */
static int64_t writes;

void record_ir_write(void) {
    ++writes;
}

int64_t take_write_count(void) {
    int64_t result = writes;
    writes = 0;
    return result;
}
