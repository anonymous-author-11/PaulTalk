#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include "slices.h"

const uint64_t coroutine_home = CALL_HOME;
static void *owner;
static int logbook[32];
static int used;

static void record(int n) {
    assert(used < 32);
    logbook[used++] = n;
}

static void expect(const int *events, int count) {
    assert(count == used);
    for (int i = 0; i < count; i++) assert(events[i] == logbook[i]);
    used = 0;
}

static void save(void *receiver, Prompt *next, void *arg) {
    (void)arg;
    Prompt **slot = receiver;
    assert(!*slot);
    *slot = next;
}

static void stop(void *receiver, Prompt *next, void *arg) {
    (void)receiver;
    (void)arg;
    record(10);
    cancel(next);
    record(11);
}

static void decline(void *receiver, Prompt *next, void *arg) {
    (void)receiver;
    (void)next;
    (void)arg;
    record(13);
}

static void release(void *arg) {
    record(-*(int *)arg);
}

static void unused(Prompt *prompt, void *args) {
    (void)prompt;
    (void)args;
    record(999);
}

static void holding(Prompt *prompt, void *args) {
    Binding step = {prompt, *(Handler *)args};
    Cleanup first, second;
    int a = 1, b = 2;
    push(&first, release, &a);
    push(&second, release, &b);
    perform(&step, NULL, NULL, 0);
    record(12);
    pop();
    pop();
}

static void cancellation(void) {
    cancel(defer(owner, unused, NULL, 0));
    Handler immediate = {stop, NULL};
    invoke(defer(owner, holding, &immediate, sizeof immediate), NULL);
    expect((int[]){10, -2, -1, 11}, 4);
    scope(owner, holding, &immediate);
    expect((int[]){10, -2, -1, 11}, 4);
    Handler drop = {decline, NULL};
    scope(owner, holding, &drop);
    expect((int[]){13}, 1);

    Prompt *pending = NULL;
    Handler delayed = {save, &pending};
    Prompt *a = defer(owner, holding, &delayed, sizeof delayed);
    Prompt *b = defer(owner, holding, &delayed, sizeof delayed);
    invoke(a, NULL);
    assert(pending == a);
    pending = NULL;
    invoke(b, NULL);
    assert(pending == b);
    cancel(a);
    invoke(b, NULL);
    expect((int[]){-2, -1, 12, -2, -1}, 5);
}

enum { DEPTH = 8192 };
static int remaining;

static void count_down(void *value) {
    assert(*(int *)value == --remaining);
}

static void many(Prompt *prompt, void *args) {
    Binding step = {prompt, *(Handler *)args};
    Cleanup scopes[DEPTH];
    int values[DEPTH];
    for (int i = 0; i < DEPTH; i++) {
        values[i] = i;
        push(&scopes[i], count_down, &values[i]);
    }
    perform(&step, NULL, NULL, 0);
    abort();
}

static void deep_cancel(void) {
    Prompt *pending = NULL;
    Handler delayed = {save, &pending};
    remaining = DEPTH;
    invoke(defer(owner, many, &delayed, sizeof delayed), NULL);
    cancel(pending);
    assert(!remaining);
}

typedef struct {
    Prompt *pending;
    int cancel_second;
} Pair;

static void twice(void *receiver, Prompt *first, void *arg) {
    (void)arg;
    Pair *pair = receiver;
    invoke(first, NULL);
    Prompt *second = pair->pending;
    assert(second);
    pair->pending = NULL;
    if (pair->cancel_second) cancel(second);
    else invoke(second, NULL);
    record(4);
}

static void two_steps(Prompt *prompt, void *arg) {
    Pair *pair = *(Pair **)arg;
    Binding first = {prompt, {twice, pair}};
    Binding second = {prompt, {save, &pair->pending}};
    record(1);
    perform(&first, NULL, NULL, 0);
    record(2);
    perform(&second, NULL, NULL, 0);
    record(3);
}

static void reentry(void) {
    Pair state = {0};
    Pair *pair = &state;
    invoke(defer(owner, two_steps, &pair, sizeof pair), NULL);
    expect((int[]){1, 2, 3, 4}, 4);
    state.cancel_second = 1;
    invoke(defer(owner, two_steps, &pair, sizeof pair), NULL);
    expect((int[]){1, 2, 4}, 3);
}

typedef struct {
    Handler handler;
    int value;
} Request;

typedef struct {
    double number;
    int sequence[13];
    int *reference;
} Answer;

static void ask(Prompt *prompt, void *args) {
    Request *request = args;
    Binding channel = {prompt, request->handler};
    Answer answer;
    record(request->value);
    perform(&channel, &request->value, &answer, sizeof answer);
    assert(answer.number == 0.25);
    for (int i = 0; i < 13; i++) assert(answer.sequence[i] == i * 7);
    record(*answer.reference);
}

static Prompt *make(Handler handler) {
    Request request = {handler, 7};
    Prompt *result = defer(owner, ask, &request, sizeof request);
    request.value = 999;
    return result;
}

static void reply(Prompt *pending, int *reference) {
    Answer answer = {.number = 0.25, .reference = reference};
    for (int i = 0; i < 13; i++) answer.sequence[i] = i * 7;
    invoke(pending, &answer);
}

static void binding(void) {
    Prompt *left = NULL, *right = NULL;
    Prompt *first = make((Handler){save, &left});
    Prompt *second = make((Handler){save, &right});
    assert(!left && !right && used == 0);
    invoke(second, NULL);
    invoke(first, NULL);
    assert(left == first && right == second);
    int *value = Allocate(owner, sizeof *value);
    *value = 37;
    reply(left, value);
    *value = 42;
    reply(right, value);
    expect((int[]){7, 7, 37, 42}, 4);
}

static void inner(Prompt *prompt, void *args) {
    Binding *outer = args;
    Cleanup cleanup;
    int id = 2;
    push(&cleanup, release, &id);
    record(2);
    perform(outer, NULL, NULL, 0);
    record(3);
    finish(prompt);
}

typedef struct {
    Handler handler;
    int scoped;
} Nested;

static void outer(Prompt *prompt, void *args) {
    Nested *nested = args;
    Binding binding = {prompt, nested->handler};
    Cleanup cleanup;
    int id = 1;
    push(&cleanup, release, &id);
    record(1);
    if (nested->scoped) scope(owner, inner, &binding);
    else invoke(defer(owner, inner, &binding, sizeof binding), NULL);
    record(4);
    pop();
}

static void delimiters(int scoped) {
    Prompt *pending = NULL;
    Nested nested = {{save, &pending}, scoped};
    invoke(defer(owner, outer, &nested, sizeof nested), NULL);
    record(5);
    invoke(pending, NULL);
    expect((int[]){1, 2, 5, 3, -2, 4, -1}, 7);
    pending = NULL;
    invoke(defer(owner, outer, &nested, sizeof nested), NULL);
    cancel(pending);
    expect((int[]){1, 2, -2, -1}, 4);
}

static void pause_release(void *value) {
    record(20);
    perform(value, NULL, NULL, 0);
    record(21);
}

static void abort_release(void *value) {
    Binding *caller = value;
    record(30);
    finish(caller->prompt);
}

typedef struct {
    Handler step;
    Binding caller;
    Release action;
} Held;

static void held(Prompt *prompt, void *args) {
    Held *item = args;
    Binding step = {prompt, item->step};
    Cleanup first, second;
    int id = 1;
    push(&first, release, &id);
    push(&second, item->action, &item->caller);
    perform(&step, NULL, NULL, 0);
    record(999);
}

static void canceller(Prompt *prompt, void *args) {
    Held item = *(Held *)args;
    item.caller.prompt = prompt;
    Prompt *saved = NULL;
    item.step = (Handler){save, &saved};
    invoke(defer(owner, held, &item, sizeof item), NULL);
    cancel(saved);
    record(22);
}

static void cleanup_control(void) {
    Prompt *next = NULL;
    Held item = {.caller.handler = {save, &next}, .action = pause_release};
    invoke(defer(owner, canceller, &item, sizeof item), NULL);
    record(19);
    invoke(next, NULL);
    expect((int[]){20, 19, 21, -1, 22}, 5);
    item.action = abort_release;
    invoke(defer(owner, canceller, &item, sizeof item), NULL);
    expect((int[]){30, -1}, 2);
}

typedef struct {
    void *region;
    int *value;
} Loan;

static void observe(void *receiver, Prompt *next, void *args) {
    Loan loan = *(Loan *)args;
    Cleanup keep;
    borrow(&keep, loan.region);
    uint64_t generation = RegionGeneration(loan.region);
    cancel(next);
    assert(RegionGeneration(loan.region) == generation);
    *(int *)receiver = *loan.value;
    pop();
    assert(RegionGeneration(loan.region) != generation);
}

static void lend(Prompt *prompt, void *args) {
    Cleanup cleanup;
    void *bucket = AllocateBucket(owner, sizeof(uint64_t));
    void *region = local_region(&cleanup, bucket);
    int *value = Allocate(region, sizeof *value);
    *value = 42;
    Loan loan = {region, value};
    Binding handler = {prompt, *(Handler *)args};
    perform(&handler, &loan, NULL, 0);
    record(999);
}

int main(void) {
    runtime_init();
    owner = CreateRegion();
    binding();
    cancellation();
    deep_cancel();
    reentry();
    delimiters(0);
    delimiters(1);
    cleanup_control();
    int result = 0;
    Handler handler = {observe, &result};
    invoke(defer(owner, lend, &handler, sizeof handler), NULL);
    assert(result == 42 && used == 0);
    RemoveRegionExact(owner);
    puts("passed");
}
