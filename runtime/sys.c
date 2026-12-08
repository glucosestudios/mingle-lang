/* sys: files, command-line arguments and environment for natively compiled Mingle programs.
 * Strings are { length, data[] } with a trailing NUL (see mgrt.c). */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef int64_t word;

extern word mg_new_string(const char *data, word length);
extern word mg_new_pair(word a, word b);
extern int mg_argc;
extern char **mg_argv;

#define MAX_FILE (1LL << 26)          /* same limit as any other string */

static const char *cstr(word s) { return ((const char *)s) + 8; }
static word empty(void) { return mg_new_string(NULL, 0); }

/* ---------- files ---------- */

/* (contents, ok). Binary safe. Fails (and gives "") if the file is missing, unreadable or too big. */
word mg_fs_read(word path) {
    FILE *f = fopen(cstr(path), "rb");
    if (!f) return mg_new_pair(empty(), 0);
    size_t capacity = 4096, length = 0;
    char *buffer = malloc(capacity);
    int ok = buffer != NULL;
    while (ok) {
        if (length == capacity) {
            if (capacity >= (size_t)MAX_FILE) { ok = 0; break; }
            capacity *= 2;
            char *bigger = realloc(buffer, capacity);
            if (!bigger) { ok = 0; break; }
            buffer = bigger;
        }
        size_t got = fread(buffer + length, 1, capacity - length, f);
        length += got;
        if (got == 0) { ok = !ferror(f); break; }
    }
    fclose(f);
    word text = ok && length <= (size_t)MAX_FILE ? mg_new_string(buffer, (word)length) : empty();
    if (!(ok && length <= (size_t)MAX_FILE)) ok = 0;
    free(buffer);
    return mg_new_pair(text, ok);
}

static word write_file(word path, word data, const char *mode) {
    FILE *f = fopen(cstr(path), mode);
    if (!f) return 0;
    word length = *(word *)data;
    int ok = length == 0 || fwrite(cstr(data), 1, (size_t)length, f) == (size_t)length;
    if (fclose(f) != 0) ok = 0;
    return ok;
}

word mg_fs_write(word path, word data) { return write_file(path, data, "wb"); }
word mg_fs_append(word path, word data) { return write_file(path, data, "ab"); }
word mg_fs_exists(word path) { return access(cstr(path), F_OK) == 0; }
word mg_fs_remove(word path) { return remove(cstr(path)) == 0; }

/* ---------- arguments and environment ---------- */

word mg_os_argc(void) { return mg_argc; }

/* (argument, ok); ok is false when i is out of range */
word mg_os_arg(word i) {
    if (i < 0 || i >= mg_argc) return mg_new_pair(empty(), 0);
    const char *a = mg_argv[i];
    return mg_new_pair(mg_new_string(a, (word)strlen(a)), 1);
}

/* (value, ok); ok is false when the variable is not set */
word mg_os_env(word name) {
    const char *v = getenv(cstr(name));
    if (!v) return mg_new_pair(empty(), 0);
    return mg_new_pair(mg_new_string(v, (word)strlen(v)), 1);
}
