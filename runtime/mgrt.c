/* mgrt: runtime for natively compiled Mingle programs. */
#define _GNU_SOURCE
#include <errno.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <ucontext.h>
#include <unistd.h>
#include <pthread.h>

typedef int64_t word;
typedef struct { word length; char data[]; } MgString;
typedef struct { word length; word data[]; } MgArray;

/* ---------- errors ---------- */
static void flush_out(void) { fflush(stdout); }

__attribute__((noreturn, cold)) static void trap(const char *message, const char *detail) {
    flush_out();
    if (detail) fprintf(stderr, "mingle: %s%s\n", message, detail);
    else fprintf(stderr, "mingle: %s\n", message);
    _exit(1);
}
__attribute__((noreturn, cold)) void mg_trap_div_zero(void) { trap("division by zero", 0); }
__attribute__((noreturn, cold)) void mg_trap_div_overflow(void) { trap("division overflow", 0); }
__attribute__((noreturn, cold)) void mg_stack_overflow(void) { trap("call stack overflow", 0); }

/* ---------- garbage collector ---------- */
typedef struct Header {
    uint64_t size;
    uint8_t allocated, marked, atomic, pad[5];
} Header;

#define BLOCK_BYTES ((size_t)1 << 16)
#define BLOCK_HEAD 64
static const uint32_t class_sizes[] = {32, 48, 64, 96, 128, 192, 256, 384, 512, 768, 1024, 2048, 4096};
#define CLASSES (sizeof class_sizes / sizeof class_sizes[0])

typedef struct Block { uint32_t cell_size, cells; } Block;
typedef struct Free { struct Free *next; } Free;

static Block **blocks;
static size_t block_count, block_capacity;
static uintptr_t heap_lo = UINTPTR_MAX, heap_hi;
static Free *free_cells[CLASSES];

static Header **large;
static size_t large_count, large_capacity;
static uintptr_t large_lo = UINTPTR_MAX, large_hi;

static size_t bytes_since_gc, gc_threshold = 32u << 20, live_bytes;
static char *stack_top;
uintptr_t mg_stack_limit;

static Header **mark_stack;
static size_t mark_count, mark_capacity;

static void push_mark(Header *h) {
    if (mark_count == mark_capacity) {
        mark_capacity = mark_capacity ? mark_capacity * 2 : 4096;
        mark_stack = realloc(mark_stack, mark_capacity * sizeof *mark_stack);
        if (!mark_stack) trap("out of memory", 0);
    }
    mark_stack[mark_count++] = h;
}

static int by_address(const void *a, const void *b) {
    uintptr_t x = (uintptr_t)*(Header *const *)a, y = (uintptr_t)*(Header *const *)b;
    return x < y ? -1 : x > y;
}

static Block *find_block(uintptr_t base) {
    size_t lo = 0, hi = block_count;
    while (lo < hi) {
        size_t mid = (lo + hi) / 2;
        uintptr_t at = (uintptr_t)blocks[mid];
        if (at == base) return blocks[mid];
        if (at < base) lo = mid + 1; else hi = mid;
    }
    return 0;
}

static Header *find(uintptr_t a) {
    if (a >= heap_lo && a < heap_hi) {
        Block *block = find_block(a & ~(BLOCK_BYTES - 1));
        if (!block) return 0;
        uintptr_t first = (uintptr_t)block + BLOCK_HEAD;
        if (a < first) return 0;
        size_t index = (a - first) / block->cell_size;
        if (index >= block->cells) return 0;
        Header *h = (Header *)(first + index * block->cell_size);
        return h->allocated ? h : 0;
    }
    if (a >= large_lo && a < large_hi) {
        size_t lo = 0, hi = large_count;
        while (hi - lo > 1) {
            size_t mid = (lo + hi) / 2;
            if ((uintptr_t)large[mid] <= a) lo = mid; else hi = mid;
        }
        Header *h = large[lo];
        if ((uintptr_t)h <= a && a < (uintptr_t)h + sizeof(Header) + h->size) return h;
    }
    return 0;
}

static void consider(uintptr_t value) {
    Header *h = find(value);
    if (h && !h->marked) { h->marked = 1; if (!h->atomic) push_mark(h); }
}

static void scan(const void *from, const void *to) {
    uintptr_t *p = (uintptr_t *)(((uintptr_t)from + 7) & ~(uintptr_t)7);
    for (; (const void *)(p + 1) <= to; p++) consider(*p);
}

static size_t gc_runs;
static double gc_seconds;
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec * 1e-9; }

static void sweep_blocks(void) {
    memset(free_cells, 0, sizeof free_cells);
    size_t kept = 0;
    heap_lo = UINTPTR_MAX; heap_hi = 0;
    for (size_t i = 0; i < block_count; i++) {
        Block *block = blocks[i];
        char *first = (char *)block + BLOCK_HEAD;
        size_t cls = 0;
        while (class_sizes[cls] != block->cell_size) cls++;
        Free *local = 0;
        size_t live = 0;
        for (size_t c = block->cells; c-- > 0;) {
            Header *h = (Header *)(first + c * block->cell_size);
            if (h->allocated && h->marked) { h->marked = 0; live++; live_bytes += block->cell_size; }
            else {
                h->allocated = 0;
                Free *f = (Free *)(h + 1);
                f->next = local;
                local = f;
            }
        }
        if (!live) { free(block); continue; }
        blocks[kept++] = block;
        if ((uintptr_t)block < heap_lo) heap_lo = (uintptr_t)block;
        if ((uintptr_t)block + BLOCK_BYTES > heap_hi) heap_hi = (uintptr_t)block + BLOCK_BYTES;
        Free *tail = local;
        while (tail->next) tail = tail->next;
        tail->next = free_cells[cls];
        free_cells[cls] = local;
    }
    block_count = kept;
}

/* --- Thread Safety for GC --- */
static pthread_mutex_t mg_alloc_mutex = PTHREAD_MUTEX_INITIALIZER;

typedef struct ThreadStack {
    void *bottom;
    void *top;
    struct ThreadStack *next;
} ThreadStack;

static ThreadStack *thread_stacks = NULL;
static pthread_mutex_t stack_mutex = PTHREAD_MUTEX_INITIALIZER;

void mg_thread_register_stack(void *bottom, void *top) {
    pthread_mutex_lock(&stack_mutex);
    ThreadStack *ts = malloc(sizeof(ThreadStack));
    ts->bottom = bottom;
    ts->top = top;
    ts->next = thread_stacks;
    thread_stacks = ts;
    pthread_mutex_unlock(&stack_mutex);
}

void mg_thread_unregister_stack(void *bottom) {
    pthread_mutex_lock(&stack_mutex);
    ThreadStack **prev = &thread_stacks;
    while (*prev) {
        if ((*prev)->bottom == bottom) {
            ThreadStack *ts = *prev;
            *prev = ts->next;
            free(ts);
            break;
        }
        prev = &(*prev)->next;
    }
    pthread_mutex_unlock(&stack_mutex);
}

__attribute__((noinline)) static void collect(void) {
    double started = now();
    jmp_buf registers;
    setjmp(registers);
    if (large_count > 1) qsort(large, large_count, sizeof *large, by_address);
    char here;
    
    scan(&registers, (char *)&registers + sizeof registers);
    scan(&here, stack_top);
    
    pthread_mutex_lock(&stack_mutex);
    ThreadStack *ts = thread_stacks;
    while (ts) {
        scan(ts->bottom, ts->top);
        ts = ts->next;
    }
    pthread_mutex_unlock(&stack_mutex);

    while (mark_count) {
        Header *h = mark_stack[--mark_count];
        scan(h + 1, (char *)(h + 1) + h->size);
    }
    live_bytes = 0;
    sweep_blocks();
    size_t kept = 0;
    large_lo = UINTPTR_MAX; large_hi = 0;
    for (size_t i = 0; i < large_count; i++) {
        Header *h = large[i];
        if (h->marked) {
            h->marked = 0;
            large[kept++] = h;
            live_bytes += h->size + sizeof(Header);
            if ((uintptr_t)h < large_lo) large_lo = (uintptr_t)h;
            if ((uintptr_t)h + sizeof(Header) + h->size > large_hi) large_hi = (uintptr_t)h + sizeof(Header) + h->size;
        } else free(h);
    }
    large_count = kept;
    bytes_since_gc = 0;
    gc_threshold = live_bytes > (32u << 20) ? live_bytes : (32u << 20);
    gc_runs++;
    gc_seconds += now() - started;
}

static void add_block(size_t cls) {
    Block *block = aligned_alloc(BLOCK_BYTES, BLOCK_BYTES);
    if (!block) { collect(); block = aligned_alloc(BLOCK_BYTES, BLOCK_BYTES); if (!block) trap("out of memory", 0); }
    block->cell_size = class_sizes[cls];
    block->cells = (uint32_t)((BLOCK_BYTES - BLOCK_HEAD) / block->cell_size);
    char *first = (char *)block + BLOCK_HEAD;
    Free *list = free_cells[cls];
    for (size_t c = block->cells; c-- > 0;) {
        Header *h = (Header *)(first + c * block->cell_size);
        h->allocated = 0; h->marked = 0;
        Free *f = (Free *)(h + 1);
        f->next = list;
        list = f;
    }
    free_cells[cls] = list;
    if (block_count == block_capacity) {
        block_capacity = block_capacity ? block_capacity * 2 : 256;
        blocks = realloc(blocks, block_capacity * sizeof *blocks);
        if (!blocks) trap("out of memory", 0);
    }
    size_t at = block_count++;
    while (at > 0 && (uintptr_t)blocks[at - 1] > (uintptr_t)block) { blocks[at] = blocks[at - 1]; at--; }
    blocks[at] = block;
    if ((uintptr_t)block < heap_lo) heap_lo = (uintptr_t)block;
    if ((uintptr_t)block + BLOCK_BYTES > heap_hi) heap_hi = (uintptr_t)block + BLOCK_BYTES;
}

static void *allocate(size_t size, int atomic) {
    pthread_mutex_lock(&mg_alloc_mutex);
    if (bytes_since_gc >= gc_threshold) collect();
    size_t need = size + sizeof(Header);
    Header *h;
    if (need <= class_sizes[CLASSES - 1]) {
        size_t cls = 0;
        while (class_sizes[cls] < need) cls++;
        if (!free_cells[cls]) add_block(cls);
        Free *f = free_cells[cls];
        free_cells[cls] = f->next;
        h = (Header *)f - 1;
        bytes_since_gc += class_sizes[cls];
    } else {
        h = malloc(need);
        if (!h) { collect(); h = malloc(need); if (!h) trap("out of memory", 0); }
        if (large_count == large_capacity) {
            large_capacity = large_capacity ? large_capacity * 2 : 256;
            large = realloc(large, large_capacity * sizeof *large);
            if (!large) trap("out of memory", 0);
        }
        large[large_count++] = h;
        if ((uintptr_t)h < large_lo) large_lo = (uintptr_t)h;
        if ((uintptr_t)h + need > large_hi) large_hi = (uintptr_t)h + need;
        bytes_since_gc += need;
    }
    h->size = size; h->allocated = 1; h->marked = 0; h->atomic = (uint8_t)atomic;
    void *p = h + 1;
    pthread_mutex_unlock(&mg_alloc_mutex);
    return p;
}

word mg_alloc(word words) { 
    void *p = allocate((size_t)words * 8, 0); 
    memset(p, 0, (size_t)words * 8); 
    return (word)p; 
}

/* ---------- strings ---------- */
#define MAX_STRING (1 << 26)
typedef struct { word length; char data[2]; } StaticChar;
static StaticChar single[256], empty_string = {0, {0, 0}};

static MgString *new_string(size_t length) {
    MgString *s = allocate(sizeof(word) + length + 1, 1);
    s->length = (word)length;
    s->data[length] = 0;
    return s;
}

word mg_new_string(const char *data, word length) {
    if (length <= 0) return (word)&empty_string;
    if ((uint64_t)length > MAX_STRING) trap("string too long", 0);
    MgString *s = new_string((size_t)length);
    if (data) memcpy(s->data, data, (size_t)length);
    else memset(s->data, 0, (size_t)length);
    return (word)s;
}

word mg_concat(word a, word b) {
    MgString *x = (MgString *)a, *y = (MgString *)b;
    if ((uint64_t)x->length + (uint64_t)y->length > MAX_STRING) trap("string too long", 0);
    if (!y->length) return a;
    if (!x->length) return b;
    MgString *s = new_string((size_t)(x->length + y->length));
    memcpy(s->data, x->data, (size_t)x->length);
    memcpy(s->data + x->length, y->data, (size_t)y->length);
    return (word)s;
}

word mg_char_at(word s, word i) {
    MgString *x = (MgString *)s;
    if (i < 0 || i >= x->length) return (word)&empty_string;
    return (word)&single[(unsigned char)x->data[i]];
}

word mg_slice(word s, word start, word end) {
    MgString *x = (MgString *)s;
    word lo = start < 0 ? 0 : start, hi = end > x->length ? x->length : end;
    if (lo >= hi) return (word)&empty_string;
    if (lo == 0 && hi == x->length) return s;
    MgString *r = new_string((size_t)(hi - lo));
    memcpy(r->data, x->data + lo, (size_t)(hi - lo));
    return (word)r;
}

word mg_str_eq(word a, word b) {
    MgString *x = (MgString *)a, *y = (MgString *)b;
    return a == b || (x->length == y->length && memcmp(x->data, y->data, (size_t)x->length) == 0);
}

word mg_int_to_str(word n) {
    char buffer[24];
    int length = snprintf(buffer, sizeof buffer, "%lld", (long long)n);
    MgString *s = new_string((size_t)length);
    memcpy(s->data, buffer, (size_t)length);
    return (word)s;
}

word mg_new_pair(word a, word b) {
    word *tuple = (word *)allocate(2 * sizeof(word), 0);
    tuple[0] = a;
    tuple[1] = b;
    return (word)tuple;
}

/* ---------- process ---------- */
int mg_argc;
char **mg_argv;

void mg_exit(word code) {
    flush_out();
    _exit((int)code);
}

static struct { word length; char data[8]; } true_string = {4, "true"}, false_string = {5, "false"};

word mg_bool_to_str(word value) {
    return value ? (word)&true_string : (word)&false_string;
}

static int parse_int(const MgString *s, word *out) {
    const char *p = s->data, *end = s->data + s->length;
    int negative = p < end && *p == '-';
    if (negative) p++;
    if (p == end) return 0;
    uint64_t value = 0, limit = negative ? (uint64_t)1 << 63 : ((uint64_t)1 << 63) - 1;
    for (; p < end; p++) {
        if (*p < '0' || *p > '9') return 0;
        unsigned digit = (unsigned)(*p - '0');
        if (value > (limit - digit) / 10) return 0;
        value = value * 10 + digit;
    }
    *out = negative ? (word)(0 - value) : (word)value;
    return 1;
}

word mg_str_to_int(word text) {
    MgString *s = (MgString *)text;
    word value;
    if (!parse_int(s, &value)) trap("not an int: ", s->data);
    return value;
}

word mg_str_try_to_int(word text) {
    word value = 0;
    int ok = parse_int((MgString *)text, &value);
    return mg_new_pair(ok ? value : 0, ok);
}

/* ---------- arrays ---------- */
#define MAX_ARRAY (1 << 22)

word mg_arr_create(word size) {
    if (size < 0) trap("negative array size", 0);
    if ((uint64_t)size > MAX_ARRAY) trap("array too large", 0);
    MgArray *a = allocate(sizeof(word) + (size_t)size * sizeof(word), 0);
    a->length = size;
    return (word)a;
}

word mg_arr_get(word arr, word index) {
    MgArray *a = (MgArray *)arr;
    if (index < 0 || index >= a->length) trap("array index out of bounds", 0);
    return a->data[index];
}

void mg_arr_set(word arr, word index, word value) {
    MgArray *a = (MgArray *)arr;
    if (index < 0 || index >= a->length) trap("array index out of bounds", 0);
    a->data[index] = value;
}

word mg_arr_len(word arr) {
    MgArray *a = (MgArray *)arr;
    return a->length;
}

/* ---------- input and output ---------- */
void mg_write(word text) {
    MgString *s = (MgString *)text;
    fwrite(s->data, 1, (size_t)s->length, stdout);
}

word mg_read_line(void) {
    fflush(stdout);
    char *line = 0;
    size_t capacity = 0;
    ssize_t n = getline(&line, &capacity, stdin);
    int ok = n >= 0;
    if (n > 0 && line[n - 1] == '\n') n--;
    if (n < 0) n = 0;
    if (n > MAX_STRING) trap("string too long", 0);
    MgString *s = new_string((size_t)n);
    memcpy(s->data, line, (size_t)n);
    free(line);
    word *tuple = (word *)allocate(2 * sizeof(word), 0);
    tuple[0] = (word)s;
    tuple[1] = ok;
    return (word)tuple;
}

/* ---------- Concurrency Runtime ---------- */

/* Mingle function signature: env + up to 8 args (padded with 0 by compiler) */
typedef word (*mgl_fn_t)(word env, word a0, word a1, word a2, word a3, word a4, word a5, word a6, word a7);

typedef struct {
    word fn_value;       /* The Mingle closure/function wrapper pointer */
    word result;
    int result_ready;
    pthread_t thread;
    pthread_mutex_t lock;
    void *stack_addr;
    size_t stack_size;
} ThreadData;

static void *thread_start(void *arg) {
    ThreadData *data = (ThreadData *)arg;
    word fn_ptr = data->fn_value;
    
    void *stack_addr = NULL;
    size_t stack_size = 0;
    pthread_attr_t attr;
    if (pthread_getattr_np(pthread_self(), &attr) == 0) {
        pthread_attr_getstack(&attr, &stack_addr, &stack_size);
        mg_thread_register_stack(stack_addr, (char *)stack_addr + stack_size);
        pthread_attr_destroy(&attr);
    }
    
    /* CRITICAL FIX: Dereference the wrapper to get the actual executable code pointer */
    mgl_fn_t actual_fn = (mgl_fn_t)*(word *)fn_ptr;
    
    /* Call with env = fn_ptr, and 0s for the rest (matching compiler padding) */
    word res = actual_fn(fn_ptr, 0, 0, 0, 0, 0, 0, 0, 0);
    
    if (stack_addr) {
        mg_thread_unregister_stack(stack_addr);
    }
    
    pthread_mutex_lock(&data->lock);
    data->result = res;
    data->result_ready = 1;
    pthread_mutex_unlock(&data->lock);
    
    return 0;
}

word mg_thread_spawn(word fn) {
    if (!fn) return 0;
    ThreadData *data = calloc(1, sizeof(ThreadData));
    data->fn_value = fn;
    data->result_ready = 0;
    pthread_mutex_init(&data->lock, NULL);
    
    if (pthread_create(&data->thread, NULL, thread_start, data) != 0) {
        free(data);
        return 0;
    }
    return (word)data;
}

word mg_thread_join(word handle) {
    ThreadData *data = (ThreadData *)handle;
    if (!data) return 0;
    
    /* Safely wait for the thread to finish and clean up its stack */
    pthread_join(data->thread, NULL);
    
    pthread_mutex_lock(&data->lock);
    word res = data->result;
    pthread_mutex_unlock(&data->lock);
    
    pthread_mutex_destroy(&data->lock);
    free(data);
    return res;
}

void mg_thread_detach(word handle) {
    ThreadData *data = (ThreadData *)handle;
    if (data) {
        pthread_detach(data->thread);
        /* Note: ThreadData struct leaks if detached, as join won't free it. 
           The thread itself and its stack are properly cleaned up. */
    }
}

word mg_mutex_create(void) {
    pthread_mutex_t *m = malloc(sizeof(pthread_mutex_t));
    pthread_mutex_init(m, NULL);
    return (word)m;
}

void mg_mutex_lock(word m) {
    pthread_mutex_lock((pthread_mutex_t *)m);
}

void mg_mutex_unlock(word m) {
    pthread_mutex_unlock((pthread_mutex_t *)m);
}

void mg_mutex_destroy(word m) {
    pthread_mutex_destroy((pthread_mutex_t *)m);
    free((void *)m);
}

/* ---------- start up ---------- */
extern word mgl_entry(void);

static ucontext_t main_context, program_context;
#define STACK_BYTES ((size_t)1 << 28)

static void program_main(void) {
    mgl_entry();
    flush_out();
    if (getenv("MINGLE_GC_STATS")) fprintf(stderr, "gc: %zu collections, %.3fs\n", gc_runs, gc_seconds);
    _exit(0);
}

int main(int argc, char **argv) {
    mg_argc = argc > 0 ? argc - 1 : 0;
    mg_argv = argv + (argc > 0 ? 1 : 0);
    for (int i = 0; i < 256; i++) { single[i].length = 1; single[i].data[0] = (char)i; }
    static char buffer[1 << 16];
    setvbuf(stdout, buffer, _IOFBF, sizeof buffer);
    char *stack = mmap(0, STACK_BYTES, PROT_READ | PROT_WRITE,
                       MAP_PRIVATE | MAP_ANONYMOUS | MAP_NORESERVE | MAP_STACK, -1, 0);
    if (stack == MAP_FAILED) trap("cannot allocate the call stack", 0);
    stack_top = stack + STACK_BYTES;
    mg_stack_limit = (uintptr_t)stack + (1 << 16);
    getcontext(&program_context);
    program_context.uc_stack.ss_sp = stack;
    program_context.uc_stack.ss_size = STACK_BYTES;
    program_context.uc_link = &main_context;
    makecontext(&program_context, program_main, 0);
    swapcontext(&main_context, &program_context);
    flush_out();
    return 0;
}