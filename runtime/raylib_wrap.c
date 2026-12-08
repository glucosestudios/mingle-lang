#include <raylib.h>
#include <stdint.h>
#include <string.h>

typedef int64_t word;

/* Mingle strings are { length, data[] } with a trailing NUL */
typedef struct { word length; char data[]; } MgString;

static const char *cstr(word s) {
    if (!s) return "";
    return ((MgString *)s)->data;
}

static Color unpack(word c) {
    return (Color){
        (unsigned char)((c >> 24) & 0xff),
        (unsigned char)((c >> 16) & 0xff),
        (unsigned char)((c >>  8) & 0xff),
        (unsigned char)( c        & 0xff)
    };
}

void mg_rl_init_window(word w, word h, word title) {
    InitWindow((int)w, (int)h, cstr(title));
}
void mg_rl_close_window(void) { CloseWindow(); }
word mg_rl_window_should_close(void) { return WindowShouldClose() ? 1 : 0; }
void mg_rl_set_target_fps(word fps) { SetTargetFPS((int)fps); }
void mg_rl_begin_drawing(void) { BeginDrawing(); }
void mg_rl_end_drawing(void) { EndDrawing(); }
void mg_rl_clear_background(word color) { ClearBackground(unpack(color)); }
void mg_rl_draw_rectangle(word x, word y, word w, word h, word color) {
    DrawRectangle((int)x, (int)y, (int)w, (int)h, unpack(color));
}
void mg_rl_draw_text(word text, word x, word y, word size, word color) {
    DrawText(cstr(text), (int)x, (int)y, (int)size, unpack(color));
}
void mg_rl_draw_line(word x1, word y1, word x2, word y2, word color) {
    DrawLine((int)x1, (int)y1, (int)x2, (int)y2, unpack(color));
}

void mg_rl_draw_circle(word cx, word cy, word radius, word color) {
    DrawCircle((int)cx, (int)cy, (float)radius, unpack(color));
}

word mg_rl_is_key_pressed(word key) {
    return IsKeyPressed((int)key) ? 1 : 0;
}

word mg_rl_is_key_down(word key) {
    return IsKeyDown((int)key) ? 1 : 0;
}

word mg_rl_mouse_x(void) { return GetMouseX(); }
word mg_rl_mouse_y(void) { return GetMouseY(); }
word mg_rl_mouse_down(word button) { return IsMouseButtonDown((int)button) ? 1 : 0; }
word mg_rl_mouse_pressed(word button) { return IsMouseButtonPressed((int)button) ? 1 : 0; }
