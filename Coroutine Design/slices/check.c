#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "slices.h"

const uint64_t coroutine_home = CALL_HOME;

extern int through_c(int (*)(int), int, int);

static void *owner;
static Prompt *pending;
static Prompt *current;
static int stage;

static void reached(int expected) {
    assert(stage == expected);
    stage++;
}

static void save(void *receiver, Prompt *next, void *arg) {
    (void)arg;
    Prompt **slot = receiver;
    assert(!*slot);
    *slot = next;
}

static void advance(uintptr_t input) {
    Prompt *next = pending;
    assert(next);
    pending = NULL;
    invoke(next, &input);
}

static uintptr_t pause_for_input(Prompt *prompt) {
    uintptr_t value;
    Binding step = {prompt, {save, &pending}};
    perform(&step, NULL, &value, sizeof value);
    return value;
}

static int leaf(int value) {
    reached(0);
    uintptr_t first = pause_for_input(current);
    assert(first == 17);
    reached(1);
    uintptr_t second = pause_for_input(current);
    assert(second == 31);
    reached(2);
    return value + first + second;
}

static void work(Prompt *prompt, void *arg) {
    current = prompt;
    int depth = *(int *)arg;
    int result = through_c(leaf, depth, 10);
    assert(result == depth + 58);
    reached(3);
}

static int nested(int value) {
    advance(17);
    return value;
}

static int answer_from_c(int value) {
    reached(1);
    invoke(pending, &value);
    reached(3);
    return value;
}

static void answer(void *receiver, Prompt *next, void *arg) {
    (void)receiver;
    pending = next;
    int value = *(int *)arg;
    assert(through_c(answer_from_c, 52, value) == value + 52);
    pending = NULL;
}

static int ask_from_c(int value) {
    reached(0);
    int reply;
    Binding step = {current, {answer, NULL}};
    perform(&step, &value, &reply, sizeof reply);
    reached(2);
    return reply;
}

static void round_trip(Prompt *prompt, void *arg) {
    current = prompt;
    int depth = *(int *)arg;
    assert(through_c(ask_from_c, depth, 10) == depth + 62);
}

static void now(void *receiver, Prompt *next, void *arg) {
    (void)receiver;
    reached(0);
    invoke(next, &arg);
    reached(2);
}

static void immediate(Prompt *prompt, void *arg) {
    void *first;
    Binding step = {prompt, {now, NULL}};
    perform(&step, arg, &first, sizeof first);
    assert(first == arg);
    reached(1);
    uintptr_t second = pause_for_input(prompt);
    assert(second == 9);
    reached(3);
}

static void repeat(Prompt *prompt, void *arg) {
    uintptr_t count = *(uintptr_t *)arg;
    for (uintptr_t i = 0; i < count; i++) {
        uintptr_t value = pause_for_input(prompt);
        assert(value == i);
    }
}

static int64_t nanoseconds(void) {
    struct timespec now;
    if (timespec_get(&now, TIME_UTC) != TIME_UTC) abort();
    return (int64_t)now.tv_sec * 1000000000 + now.tv_nsec;
}

static void measure(void) {
    const uintptr_t count = 500000;
    uintptr_t rounds = count + 1;
    Prompt *prompt = defer(owner, repeat, &rounds, sizeof rounds);
    invoke(prompt, NULL);
    int64_t begin = nanoseconds();
    for (uintptr_t i = 0; i < count; i++) advance(i);
    int64_t elapsed = nanoseconds() - begin;
    assert(pending == prompt);
    printf("%zu bytes per slice, %.1f ns per resume and yield\n",
           saved_bytes(prompt), (double)elapsed / count);
    advance(count);
    assert(!pending);
}

int main(void) {
    runtime_init();
    owner = CreateRegion();
    for (int depth = 0; depth <= 64; depth += 16) {
        stage = 0;
        Prompt *prompt = defer(owner, work, &depth, sizeof depth);
        invoke(prompt, NULL);
        assert(stage == 1);
        size_t bytes = saved_bytes(prompt);
        int result = through_c(nested, 52, 1);
        assert(result == 53);
        assert(stage == 2);
        advance(31);
        assert(stage == 4 && !pending);
        printf("depth %d, saved %zu bytes\n", depth, bytes);
        stage = 0;
        scope(owner, round_trip, &depth);
        assert(stage == 4 && !pending);
    }
    stage = 0;
    invoke(defer(owner, immediate, &stage, sizeof stage), NULL);
    assert(stage == 3);
    advance(9);
    assert(stage == 4 && !pending);
    puts("passed");
    measure();
    RemoveRegionExact(owner);
}
