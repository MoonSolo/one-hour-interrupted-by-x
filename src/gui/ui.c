/* ui.c - immediate mode widgets for the video maker window. */

#include "ui.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#  include <direct.h>
#else
#  include <unistd.h>
#endif

static const char *FONT_CANDIDATES[] = {
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu-R.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
};

static const char *MONO_CANDIDATES[] = {
    "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/dejavu/DejaVuSansMono.ttf",
    "/usr/share/fonts/TTF/DejaVuSansMono.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    "/usr/share/fonts/liberation/LiberationMono-Regular.ttf",
    "C:/Windows/Fonts/consola.ttf",
    "C:/Windows/Fonts/cour.ttf",
};

static int file_readable(const char *path)
{
#ifdef _WIN32
    FILE *handle = fopen(path, "rb");
    if (handle != NULL) {
        fclose(handle);
        return 1;
    }
    return 0;
#else
    return access(path, R_OK) == 0;
#endif
}

static const char *first_existing(const char *const *list, size_t count)
{
    size_t index;
    for (index = 0; index < count; ++index) {
        if (list[index] != NULL && file_readable(list[index])) {
            return list[index];
        }
    }
    return NULL;
}

/* ------------------------------------------------------------------ log -- */

void log_init(Log *log, int cap)
{
    log->lines = NULL;
    log->count = 0;
    log->cap = cap > 0 ? cap : 1;
}

void log_add(Log *log, const char *fmt, ...)
{
    char buffer[2048];
    va_list args;

    va_start(args, fmt);
    vsnprintf(buffer, sizeof(buffer), fmt, args);
    va_end(args);

    if (log->count == log->cap) {
        free(log->lines[0]);
        memmove(log->lines, log->lines + 1, sizeof(char *) * (size_t)(log->cap - 1));
        log->count -= 1;
    }
    if (log->count == 0) {
        log->lines = (char **)realloc(log->lines, sizeof(char *) * (size_t)log->cap);
        if (log->lines == NULL) {
            return;
        }
    }
    log->lines[log->count] = strdup(buffer);
    if (log->lines[log->count] != NULL) {
        log->count += 1;
    }
}

void log_free(Log *log)
{
    int index;
    for (index = 0; index < log->count; ++index) {
        free(log->lines[index]);
    }
    free(log->lines);
    log->lines = NULL;
    log->count = 0;
    log->cap = 0;
}

/* ----------------------------------------------------------------- init -- */

int ui_init(Ui *ui, SDL_Renderer *renderer)
{
    const char *regular;
    const char *mono;
    const char *env_font = getenv("VIDEO_MAKER_FONT");

    memset(ui, 0, sizeof(*ui));
    ui->ren = renderer;
    ui->w = 1120;
    ui->h = 800;

    ui->bg = (SDL_Color){18, 20, 26, 255};
    ui->panel = (SDL_Color){27, 30, 38, 255};
    ui->panel_alt = (SDL_Color){38, 43, 55, 255};
    ui->text_col = (SDL_Color){230, 232, 238, 255};
    ui->dim = (SDL_Color){139, 147, 167, 255};
    ui->accent = (SDL_Color){79, 163, 255, 255};
    ui->accent_dim = (SDL_Color){45, 78, 120, 255};
    ui->border = (SDL_Color){52, 58, 72, 255};
    ui->ok = (SDL_Color){88, 192, 138, 255};
    ui->err = (SDL_Color){255, 107, 107, 255};

    regular = (env_font != NULL && env_font[0] != '\0' && file_readable(env_font))
                  ? env_font
                  : first_existing(FONT_CANDIDATES, sizeof(FONT_CANDIDATES) / sizeof(FONT_CANDIDATES[0]));
    if (regular == NULL) {
        fprintf(stderr, "no usable font found, set VIDEO_MAKER_FONT to a .ttf file\n");
        return -1;
    }
    mono = first_existing(MONO_CANDIDATES, sizeof(MONO_CANDIDATES) / sizeof(MONO_CANDIDATES[0]));
    if (mono == NULL) {
        mono = regular;
    }

    ui->font = TTF_OpenFont(regular, 16);
    ui->font_bold = TTF_OpenFont(regular, 19);
    ui->font_mono = TTF_OpenFont(mono, 14);
    if (ui->font == NULL || ui->font_bold == NULL || ui->font_mono == NULL) {
        fprintf(stderr, "cannot load fonts: %s\n", TTF_GetError());
        return -1;
    }
    ui->mono_char_w = 8;
    if (ui_text_w(ui->font_mono, "MMMMMMMMMM") > 0) {
        ui->mono_char_w = ui_text_w(ui->font_mono, "MMMMMMMMMM") / 10;
        if (ui->mono_char_w < 4) {
            ui->mono_char_w = 4;
        }
    }
    SDL_SetRenderDrawBlendMode(ui->ren, SDL_BLENDMODE_BLEND);
    return 0;
}

void ui_shutdown(Ui *ui)
{
    if (ui->font != NULL) {
        TTF_CloseFont(ui->font);
    }
    if (ui->font_bold != NULL) {
        TTF_CloseFont(ui->font_bold);
    }
    if (ui->font_mono != NULL) {
        TTF_CloseFont(ui->font_mono);
    }
    ui->font = NULL;
    ui->font_bold = NULL;
    ui->font_mono = NULL;
}

void ui_resize(Ui *ui, int w, int h)
{
    ui->w = w > 100 ? w : 100;
    ui->h = h > 100 ? h : 100;
}

void ui_begin(Ui *ui)
{
    ui->mouse_pressed = 0;
    ui->mouse_released = 0;
    ui->wheel = 0;
    ui->text_len = 0;
    ui->text[0] = '\0';
    ui->key_backspace = 0;
    ui->key_enter = 0;
    ui->key_tab = 0;
    ui->key_escape = 0;
    SDL_SetRenderDrawColor(ui->ren, ui->bg.r, ui->bg.g, ui->bg.b, 255);
    SDL_RenderClear(ui->ren);
}

void ui_end(Ui *ui)
{
    (void)ui;
}

/* ---------------------------------------------------------------- draw -- */

int ui_hit(Ui *ui, SDL_Rect rect)
{
    return ui->mouse_x >= rect.x && ui->mouse_x < rect.x + rect.w &&
           ui->mouse_y >= rect.y && ui->mouse_y < rect.y + rect.h;
}

void ui_fill(Ui *ui, SDL_Rect rect, SDL_Color color)
{
    SDL_SetRenderDrawColor(ui->ren, color.r, color.g, color.b, color.a);
    SDL_RenderFillRect(ui->ren, &rect);
}

void ui_frame(Ui *ui, SDL_Rect rect, SDL_Color color)
{
    SDL_SetRenderDrawColor(ui->ren, color.r, color.g, color.b, color.a);
    SDL_RenderDrawRect(ui->ren, &rect);
}

int ui_text_w(TTF_Font *font, const char *text)
{
    int width = 0;
    int height = 0;
    if (font == NULL || text == NULL || text[0] == '\0') {
        return 0;
    }
    if (TTF_SizeUTF8(font, text, &width, &height) != 0) {
        return 0;
    }
    return width;
}

int ui_line_h(TTF_Font *font)
{
    return font != NULL ? TTF_FontLineSkip(font) : 16;
}

void ui_text(Ui *ui, int x, int y, const char *text, SDL_Color color, TTF_Font *font)
{
    SDL_Surface *surface;
    SDL_Texture *texture;
    SDL_Rect target;

    if (text == NULL || text[0] == '\0' || font == NULL) {
        return;
    }
    surface = TTF_RenderUTF8_Blended(font, text, color);
    if (surface == NULL) {
        return;
    }
    texture = SDL_CreateTextureFromSurface(ui->ren, surface);
    target.x = x;
    target.y = y;
    target.w = surface->w;
    target.h = surface->h;
    SDL_FreeSurface(surface);
    if (texture != NULL) {
        SDL_RenderCopy(ui->ren, texture, NULL, &target);
        SDL_DestroyTexture(texture);
    }
}

void ui_text_in(Ui *ui, SDL_Rect box, const char *text, SDL_Color color, TTF_Font *font)
{
    SDL_Rect previous;
    SDL_bool had_clip;
    int line_h = ui_line_h(font);

    SDL_RenderGetClipRect(ui->ren, &previous);
    had_clip = (previous.w > 0 && previous.h > 0) ? SDL_TRUE : SDL_FALSE;
    SDL_RenderSetClipRect(ui->ren, &box);
    ui_text(ui, box.x, box.y + (box.h - line_h) / 2, text, color, font);
    SDL_RenderSetClipRect(ui->ren, had_clip ? &previous : NULL);
}

/* -------------------------------------------------------------- widgets -- */

int ui_button(Ui *ui, SDL_Rect rect, const char *label, int enabled)
{
    int hovered = enabled && ui_hit(ui, rect);
    SDL_Color fill = enabled ? (hovered ? ui->accent_dim : ui->panel_alt) : ui->panel;
    SDL_Color text_color = enabled ? ui->text_col : ui->dim;
    int text_w = ui_text_w(ui->font_bold, label);
    int text_h = ui_line_h(ui->font_bold);

    ui_fill(ui, rect, fill);
    ui_frame(ui, rect, enabled ? ui->border : ui->panel_alt);
    ui_text(ui, rect.x + (rect.w - text_w) / 2, rect.y + (rect.h - text_h) / 2,
            label, text_color, ui->font_bold);

    return hovered && ui->mouse_pressed;
}

int ui_text_input(Ui *ui, int id, SDL_Rect rect, char *buffer, size_t capacity,
                  int *focus, const char *placeholder)
{
    int hovered = ui_hit(ui, rect);
    int active;
    size_t length;
    int entered = 0;

    if (ui->mouse_pressed) {
        if (hovered) {
            *focus = id;
        } else if (*focus == id) {
            *focus = -1;
        }
    }
    active = (*focus == id);

    ui_fill(ui, rect, ui->panel);
    ui_frame(ui, rect, active ? ui->accent : ui->border);

    length = strlen(buffer);
    if (active) {
        int index;
        if (ui->key_backspace && length > 0) {
            buffer[--length] = '\0';
        }
        if (ui->clipboard != NULL) {
            const char *source = ui->clipboard;
            while (*source != '\0' && length + 1 < capacity) {
                unsigned char c = (unsigned char)*source++;
                if (c >= 32 && c < 127) {
                    buffer[length++] = (char)c;
                }
            }
            buffer[length] = '\0';
        }
        for (index = 0; index < ui->text_len && length + 1 < capacity; ++index) {
            buffer[length++] = ui->text[index];
        }
        buffer[length] = '\0';
        if (ui->key_enter) {
            entered = 1;
        }
    }

    {
        SDL_Rect text_box = {rect.x + 8, rect.y + 2, rect.w - 16, rect.h - 4};
        const char *shown = buffer[0] != '\0' ? buffer : (active ? "" : placeholder);
        SDL_Color color = buffer[0] != '\0' ? ui->text_col : ui->dim;
        ui_text_in(ui, text_box, shown != NULL ? shown : "", color, ui->font);
        if (active && ((SDL_GetTicks() / 500) % 2) == 0) {
            int caret_x = text_box.x + ui_text_w(ui->font, buffer);
            SDL_Rect caret = {caret_x + 1, rect.y + 6, 2, rect.h - 12};
            ui_fill(ui, caret, ui->accent);
        }
    }
    return entered;
}

void ui_progress(Ui *ui, SDL_Rect rect, float value, const char *label)
{
    int inner;
    int filled;

    (void)label;
    ui_fill(ui, rect, ui->panel_alt);
    ui_frame(ui, rect, ui->border);
    inner = rect.w - 4;
    if (value < 0.0f) {
        value = 0.0f;
    }
    if (value > 1.0f) {
        value = 1.0f;
    }
    filled = (int)(inner * value);
    if (filled > 0) {
        SDL_Rect bar = {rect.x + 2, rect.y + 2, filled, rect.h - 4};
        ui_fill(ui, bar, ui->accent);
    }
}

void ui_log_view(Ui *ui, SDL_Rect rect, Log *log, int *scroll)
{
    int line_h = ui_line_h(ui->font_mono);
    int columns = (rect.w - 20) / (ui->mono_char_w > 0 ? ui->mono_char_w : 8);
    int bottom;
    int index;
    int skip;
    SDL_Rect previous;
    SDL_bool had_clip;

    if (columns < 8) {
        columns = 8;
    }

    ui_fill(ui, rect, (SDL_Color){14, 16, 21, 255});
    ui_frame(ui, rect, ui->border);

    if (ui->mouse_pressed && ui_hit(ui, rect)) {
        *scroll = 0;
    }
    if (ui->wheel != 0 && ui_hit(ui, rect)) {
        *scroll -= ui->wheel * 3;
        if (*scroll < 0) {
            *scroll = 0;
        }
    }

    SDL_RenderGetClipRect(ui->ren, &previous);
    had_clip = (previous.w > 0 && previous.h > 0) ? SDL_TRUE : SDL_FALSE;
    SDL_RenderSetClipRect(ui->ren, &rect);

    skip = *scroll;
    bottom = rect.y + rect.h - line_h - 6;
    for (index = log->count - 1; index >= 0 && bottom + line_h > rect.y + 4; --index) {
        const char *text = log->lines[index];
        size_t length = strlen(text);
        int segments = (int)((length + (size_t)columns - 1) / (size_t)columns);
        int segment;

        if (segments <= 0) {
            segments = 1;
        }
        for (segment = segments - 1; segment >= 0; --segment) {
            char buffer[1024];
            size_t start = (size_t)segment * (size_t)columns;
            size_t take = length > start ? length - start : 0;
            if (skip > 0) {
                skip -= 1;
                continue;
            }
            if (take > sizeof(buffer) - 1) {
                take = sizeof(buffer) - 1;
            }
            memcpy(buffer, text + start, take);
            buffer[take] = '\0';
            ui_text(ui, rect.x + 8, bottom, buffer, ui->text_col, ui->font_mono);
            bottom -= line_h;
            if (bottom + line_h <= rect.y + 4) {
                break;
            }
        }
    }
    SDL_RenderSetClipRect(ui->ren, had_clip ? &previous : NULL);
}
