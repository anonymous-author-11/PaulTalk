#ifndef PAULTALK_SLICES_H
#define PAULTALK_SLICES_H

#include <stddef.h>
#include <stdint.h>

typedef struct Prompt Prompt;
typedef void (*Action)(Prompt *, void *);
typedef void (*Release)(void *);

typedef struct {
    void (*method)(void *receiver, Prompt *next, void *argument);
    void *receiver;
} Handler;

typedef struct {
    Prompt *prompt;
    Handler handler;
} Binding;

typedef struct Cleanup {
    struct Cleanup *previous;
    Release release;
    void *value;
} Cleanup;

extern Prompt *defer(void *region, Action function, const void *args, size_t size);
extern void scope(void *region, Action function, void *args);
extern void invoke(Prompt *prompt, const void *input);
extern void perform(const Binding *binding, void *request, void *reply, size_t width);
extern void cancel(Prompt *prompt);
extern _Noreturn void finish(Prompt *prompt);
extern void push(Cleanup *record, Release action, void *value);
extern void pop(void);
extern void *local_region(Cleanup *record, void *bucket);
extern void borrow(Cleanup *record, void *region);
extern size_t saved_bytes(Prompt *prompt);

extern void runtime_init(void);
extern void *CreateRegion(void);
extern void RemoveRegionExact(void *owner);
extern uint64_t RegionGeneration(void *owner);
extern void *Allocate(void *owner, size_t size);
extern void *AllocateBucket(void *owner, size_t size);

#endif
