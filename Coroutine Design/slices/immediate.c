#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "slices.h"

const uint64_t coroutine_home = CALL_HOME;

// The handler has work on both sides of the resumption. The reply and
// the final result travel in opposite directions.
static void answer(void *receiver, Prompt *next, void *arg) {
    int *value = receiver;
    int reply = *(int *)arg + 1;
    *value = 10;
    invoke(next, &reply);
    *value += 3;
}

static void request(Prompt *task, void *args) {
    int *value = *(int **)args;
    int local = *value + 14;
    int input = *value;
    int reply;
    Binding channel = {task, {answer, value}};
    perform(&channel, &input, &reply, sizeof reply);
    *value += reply + local;
}

static int run(void *owner, int input, int deferred) {
    int *slot = &input;
    if (deferred) invoke(defer(owner, request, &slot, sizeof slot), NULL);
    else scope(owner, request, &slot);
    return input;
}

static int64_t now(void) {
    struct timespec stamp;
    if (timespec_get(&stamp, TIME_UTC) != TIME_UTC) abort();
    return (int64_t)stamp.tv_sec * 1000000000 + stamp.tv_nsec;
}

int main(int argc, char **argv) {
    runtime_init();
    void *owner = CreateRegion();
    int count = 1000000;
    int deferred = argc > 1 && argv[1][0] == 'd';
    int64_t total = 0;
    int64_t start = now();
    for (int i = 0; i < count; i++) total += run(owner, i, deferred);
    int64_t elapsed = now() - start;
    assert(total == (int64_t)count * (count + 27));
    printf("%s %.2f ns per call\n", deferred ? "deferred" : "scope", (double)elapsed / count);
    RemoveRegionExact(owner);
}
