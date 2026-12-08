/* ui.h - tiny immediate mode widget toolkit drawn with SDL2 + SDL2_ttf. */
#ifndef VIDEO_MAKER_UI_H
#define VIDEO_MAKER_UI_H

#if defined(__has_include)
#  if __has_include(<SDL2/SDL.h>)
#    include <SDL2/SDL.h>
#    include <SDL2/SDL_ttf.h>
#  else
#    include <SDL.h>
#    include <SDL_ttf.h>
#  endif
#else
#  include <SDL.h>
#  include <SDL_ttf.h>
#endif

#include <stddef.h>

#define UI_TEXT_MAX 256

typedef struct {
    SDL_Renderer *ren;
    TTF_Font *font;
    TTF_Font *font_bold;
    TTF_Font *font_mono;
    int mono_char_w;
    int w, h;

    int mouse_x, mouse_y;
    int mouse_pressed;
    int mouse_released;
    int mouse_down;
    int wheel;

    char text[UI_TEXT_MAX];
    int text_len;
    int key_backspace;
    int key_enter;
    int key_tab;
    int key_escape;
    const char *clipboard;

    SDL_Color bg;
    SDL_Color panel;
    SDL_Color panel_alt;
    SDL_Color text_col;
    SDL_Color dim;
    SDL_Color accent;
    SDL_Color accent_dim;
    SDL_Color border;
    SDL_Color ok;
    SDL_Color err;
} Ui;

typedef struct {
    char **lines;
    int count;
    int cap;
} Log;

void log_init(Log *log, int cap);
void log_add(Log *log, const char *fmt, ...);
void log_free(Log *log);

int ui_init(Ui *ui, SDL_Renderer *renderer);
void ui_shutdown(Ui *ui);
void ui_begin(Ui *ui);
void ui_end(Ui *ui);
void ui_resize(Ui *ui, int w, int h);

int ui_hit(Ui *ui, SDL_Rect rect);
void ui_fill(Ui *ui, SDL_Rect rect, SDL_Color color);
void ui_frame(Ui *ui, SDL_Rect rect, SDL_Color color);
void ui_text(Ui *ui, int x, int y, const char *text, SDL_Color color, TTF_Font *font);
void ui_text_in(Ui *ui, SDL_Rect box, const char *text, SDL_Color color, TTF_Font *font);
int ui_text_w(TTF_Font *font, const char *text);
int ui_line_h(TTF_Font *font);

int ui_button(Ui *ui, SDL_Rect rect, const char *label, int enabled);
int ui_text_input(Ui *ui, int id, SDL_Rect rect, char *buffer, size_t capacity,
                  int *focus, const char *placeholder);
void ui_progress(Ui *ui, SDL_Rect rect, float value, const char *label);
void ui_log_view(Ui *ui, SDL_Rect rect, Log *log, int *scroll);

#endif /* VIDEO_MAKER_UI_H */
