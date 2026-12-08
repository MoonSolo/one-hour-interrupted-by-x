/* main.c - video maker GUI (SDL2 + SDL2_ttf).
 *
 * The window collects the metadata, then starts the python pipeline in
 * src/video/main.py and mirrors its @@STATUS / @@DEBUG / @@PROGRESS lines in
 * the debug panel and in the terminal that launched this program.
 */

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef _WIN32
#  include <direct.h>
#  include <windows.h>
#  include <shlobj.h>
#else
#  include <dirent.h>
#  include <fcntl.h>
#  include <limits.h>
#  include <sys/stat.h>
#  include <sys/types.h>
#  include <sys/wait.h>
#  include <unistd.h>
#endif

#include "spawn.h"
#include "ui.h"

#define APP_W 1120
#define APP_H 880
#define PAD 24
#define MAX_ENTRIES 512
#define EFFECT_COUNT 32
#define FIELD_TITLE 1
#define FIELD_LENGTH 2
#define FIELD_EVENTS 3
#define FIELD_LIMIT 4
#define FIELD_SPECIALS 5
#define FIELD_OVERRIDES 6
#define FIELD_IMAGE 7
#define FIELD_SEED 8
#define FIELD_KEYWORDS 9
#define FIELD_COLOR 10
#define FIELD_LAST FIELD_COLOR

/* Must stay in sync with EFFECT_NAMES in src/video/effects.py. */
static const char *EFFECT_NAMES[EFFECT_COUNT] = {
    "reverb", "pitch", "speed", "delay", "echo", "distortion", "eq",
    "compression", "limiter", "filter", "low-pass", "high-pass", "chorus",
    "flanger", "phaser", "tremolo", "vibrato", "auto-tune", "bitcrusher",
    "saturation", "noise-gate", "de-esser", "stereo-widening", "panning",
    "sidechain", "ducking", "reverse", "granular", "ring-modulation",
    "formant-shifting", "time-stretch", "pitch-shift",
};

typedef struct {
    char folder[1024];
    char image[1024];
    char title[256];
    char length[32];
    char events[16];
    char limit[16];
    char specials[512];
    char overrides[512];
    char seed[32];
    char keywords[512];
    char color[16];
} Form;

typedef struct {
    char names[MAX_ENTRIES][256];
    int is_dir[MAX_ENTRIES];
    int count;
} Listing;

typedef struct {
    int active;
    int mode; /* 0 = sound folder, 1 = image file */
    char dir[1024];
    Listing list;
    int selected;
    int scroll;
} Browser;

typedef struct {
    SDL_Window *window;
    SDL_Renderer *renderer;
    Ui ui;
    Form form;
    Browser browser;
    Log log;
    int log_scroll;
    int focus;
    int encoder;              /* 0 = cpu, 1 = gpu 0, 2 = gpu 1 */

    int effects[EFFECT_COUNT];
    int effects_open;
    SDL_Window *fx_window;
    SDL_Renderer *fx_renderer;
    Ui fx_ui;
    Uint32 main_wid;
    Uint32 fx_wid;

    Child child;
    int running;
    int had_error;
    float progress;
    char progress_label[256];
    char result[1024];
    char carry[8192];

    char root[1024];
    char script[1024];
    char output_dir[1024];
} App;

static void effects_argument(App *app, char *out, size_t size);

/* ----------------------------------------------------------- file utils -- */

static int path_is_dir(const char *path)
{
#ifdef _WIN32
    DWORD attributes = GetFileAttributesA(path);
    return attributes != INVALID_FILE_ATTRIBUTES && (attributes & FILE_ATTRIBUTE_DIRECTORY);
#else
    struct stat info;
    return stat(path, &info) == 0 && S_ISDIR(info.st_mode);
#endif
}

static int path_is_file(const char *path)
{
#ifdef _WIN32
    DWORD attributes = GetFileAttributesA(path);
    return attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_DIRECTORY);
#else
    struct stat info;
    return stat(path, &info) == 0 && S_ISREG(info.st_mode);
#endif
}

static void make_dir(const char *path)
{
#ifdef _WIN32
    _mkdir(path);
#else
    mkdir(path, 0755);
#endif
}

/* out may alias path: everything is measured on a private copy. */
static void path_dirname(const char *path, char *out, size_t size)
{
    char buffer[1024];
    const char *slash;
    const char *backslash;
    const char *cut;

    snprintf(buffer, sizeof(buffer), "%s", path);
    slash = strrchr(buffer, '/');
    backslash = strrchr(buffer, '\\');
    cut = slash;
    if (backslash != NULL && (cut == NULL || backslash > cut)) {
        cut = backslash;
    }
    if (cut == NULL) {
        snprintf(out, size, ".");
        return;
    }
    if (cut == buffer) {
        snprintf(out, size, "/");
        return;
    }
    snprintf(out, size, "%.*s", (int)(cut - buffer), buffer);
}

static void join_path(char *out, size_t size, const char *left, const char *right)
{
    size_t length = strlen(left);
    if (length > 0 && (left[length - 1] == '/' || left[length - 1] == '\\')) {
        snprintf(out, size, "%s%s", left, right);
    } else {
        snprintf(out, size, "%s/%s", left, right);
    }
}

static int make_dirs(const char *path)
{
    char buffer[1024];
    size_t index;
    snprintf(buffer, sizeof(buffer), "%s", path);
    for (index = 1; index < strlen(buffer); ++index) {
        if (buffer[index] == '/' || buffer[index] == '\\') {
            char saved = buffer[index];
            buffer[index] = '\0';
            if (buffer[0] != '\0' && !path_is_dir(buffer)) {
                make_dir(buffer);
            }
            buffer[index] = saved;
        }
    }
    if (!path_is_dir(buffer)) {
        make_dir(buffer);
    }
    return path_is_dir(path);
}

static void executable_dir(char *out, size_t size)
{
#ifdef _WIN32
    char buffer[1024];
    DWORD got = GetModuleFileNameA(NULL, buffer, (DWORD)sizeof(buffer));
    buffer[got < sizeof(buffer) ? got : sizeof(buffer) - 1] = '\0';
    path_dirname(buffer, out, size);
#else
    char buffer[PATH_MAX];
    ssize_t got = readlink("/proc/self/exe", buffer, sizeof(buffer) - 1);
    if (got <= 0) {
        if (getcwd(buffer, sizeof(buffer)) == NULL) {
            snprintf(out, size, ".");
            return;
        }
        got = (ssize_t)strlen(buffer);
    }
    buffer[got] = '\0';
    path_dirname(buffer, out, size);
#endif
}

static int command_exists(const char *name)
{
    const char *path_env;
    const char *cursor;
    char candidate[1200];

    if (strchr(name, '/') != NULL || strchr(name, '\\') != NULL) {
        return path_is_file(name);
    }
    path_env = getenv("PATH");
    if (path_env == NULL) {
        return 0;
    }
    cursor = path_env;
    while (*cursor != '\0') {
        const char *separator = strchr(cursor, ':');
        size_t length;
#ifdef _WIN32
        separator = strchr(cursor, ';');
#endif
        length = separator != NULL ? (size_t)(separator - cursor) : strlen(cursor);
        if (length > 0 && length < sizeof(candidate) - 32) {
            snprintf(candidate, sizeof(candidate), "%.*s/%s", (int)length, cursor, name);
#ifdef _WIN32
            {
                char with_ext[1200];
                snprintf(with_ext, sizeof(with_ext), "%s.exe", candidate);
                if (path_is_file(with_ext)) {
                    return 1;
                }
            }
#endif
            if (path_is_file(candidate)) {
                return 1;
            }
        }
        if (separator == NULL) {
            break;
        }
        cursor = separator + 1;
    }
    return 0;
}

#ifndef _WIN32
/* Run a graphical picker and copy its stdout into out.
 * 1 = a path was chosen, 0 = cancelled, -2 = the program is not installed. */
static int run_picker(const char *program, char *const argv[], char *out, size_t size)
{
    int fds[2];
    pid_t pid;
    int status = 0;
    size_t used = 0;
    char buffer[1200];

    if (!command_exists(program)) {
        return -2;
    }
    if (pipe(fds) != 0) {
        return -2;
    }
    pid = fork();
    if (pid < 0) {
        close(fds[0]);
        close(fds[1]);
        return -2;
    }
    if (pid == 0) {
        int devnull;
        close(fds[0]);
        if (dup2(fds[1], STDOUT_FILENO) < 0) {
            _exit(127);
        }
        if (fds[1] != STDOUT_FILENO) {
            close(fds[1]);
        }
        devnull = open("/dev/null", O_WRONLY);
        if (devnull >= 0) {
            dup2(devnull, STDERR_FILENO);
            close(devnull);
        }
        execvp(program, argv);
        _exit(127);
    }
    close(fds[1]);
    while (used + 1 < sizeof(buffer)) {
        ssize_t got = read(fds[0], buffer + used, sizeof(buffer) - 1 - used);
        if (got <= 0) {
            break;
        }
        used += (size_t)got;
    }
    close(fds[0]);
    waitpid(pid, &status, 0);

    buffer[used] = '\0';
    while (used > 0) {
        char last = buffer[used - 1];
        if (last != '\n' && last != '\r' && last != ' ') {
            break;
        }
        buffer[--used] = '\0';
    }
    if (used == 0) {
        return 0;
    }
    snprintf(out, size, "%s", buffer);
    return 1;
}
#endif

/* 1 = chosen, 0 = cancelled, -1 = no file dialog on this system
 * (the caller then opens the built-in browser). */
static int native_pick_folder(const char *initial, char *out, size_t size)
{
#ifdef _WIN32
    /* The standard Windows folder picker (the Explorer dialog). */
    BROWSEINFOA info;
    LPITEMIDLIST pidl;
    char buffer[1024];
    HRESULT com;

    (void)initial;
    com = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    memset(&info, 0, sizeof(info));
    info.hwndOwner = NULL;
    info.lpszTitle = "Choose the sound folder";
    info.ulFlags = BIF_RETURNONLYFSDIRS | BIF_NEWDIALOGSTYLE | BIF_EDITBOX;
    pidl = SHBrowseForFolderA(&info);
    if (pidl == NULL) {
        if (SUCCEEDED(com)) {
            CoUninitialize();
        }
        return 0;
    }
    if (!SHGetPathFromIDListA(pidl, buffer)) {
        CoTaskMemFree(pidl);
        if (SUCCEEDED(com)) {
            CoUninitialize();
        }
        return 0;
    }
    CoTaskMemFree(pidl);
    if (SUCCEEDED(com)) {
        CoUninitialize();
    }
    snprintf(out, size, "%s", buffer);
    return 1;
#else
    char start[1024];
    char start_arg[1200];
    char *argv[6];
    int result;

    if (initial != NULL && initial[0] != '\0') {
        snprintf(start, sizeof(start), "%s", initial);
    } else if (getenv("HOME") != NULL) {
        snprintf(start, sizeof(start), "%s", getenv("HOME"));
    } else {
        snprintf(start, sizeof(start), ".");
    }

    argv[0] = (char *)"kdialog";
    argv[1] = (char *)"--getexistingdirectory";
    argv[2] = start;
    argv[3] = NULL;
    result = run_picker("kdialog", argv, out, size);
    if (result != -2) {
        return result;
    }

    snprintf(start_arg, sizeof(start_arg), "--filename=%s/", start);
    argv[0] = (char *)"zenity";
    argv[1] = (char *)"--file-selection";
    argv[2] = (char *)"--directory";
    argv[3] = (char *)"--title=Choose the sound folder";
    argv[4] = start_arg;
    argv[5] = NULL;
    result = run_picker("zenity", argv, out, size);
    return result == -2 ? -1 : result;
#endif
}

static int native_pick_file(const char *initial, char *out, size_t size)
{
#ifdef _WIN32
    /* The standard Windows file picker (the Explorer dialog). */
    OPENFILENAMEA ofn;
    char buffer[1024];

    (void)initial;
    buffer[0] = '\0';
    memset(&ofn, 0, sizeof(ofn));
    ofn.lStructSize = sizeof(ofn);
    ofn.hwndOwner = NULL;
    ofn.lpstrFile = buffer;
    ofn.nMaxFile = (DWORD)sizeof(buffer);
    ofn.lpstrFilter = "Images\0*.png;*.jpg;*.jpeg;*.bmp;*.webp;*.gif\0All files\0*.*\0";
    ofn.nFilterIndex = 1;
    ofn.lpstrTitle = "Choose the image";
    ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR;
    if (!GetOpenFileNameA(&ofn)) {
        return 0;
    }
    snprintf(out, size, "%s", buffer);
    return 1;
#else
    char start[1024];
    char start_arg[1200];
    char *argv[6];
    int result;

    if (initial != NULL && initial[0] != '\0') {
        path_dirname(initial, start, sizeof(start));
    } else if (getenv("HOME") != NULL) {
        snprintf(start, sizeof(start), "%s", getenv("HOME"));
    } else {
        snprintf(start, sizeof(start), ".");
    }

    snprintf(start_arg, sizeof(start_arg), "--filename=%s/", start);
    argv[0] = (char *)"zenity";
    argv[1] = (char *)"--file-selection";
    argv[2] = (char *)"--title=Choose the image";
    argv[3] = start_arg;
    argv[4] = NULL;
    result = run_picker("zenity", argv, out, size);
    if (result != -2) {
        return result;
    }

    argv[0] = (char *)"kdialog";
    argv[1] = (char *)"--getopenfilename";
    argv[2] = start;
    argv[3] = (char *)"*.png *.jpg *.jpeg *.bmp *.webp *.gif|Images";
    argv[4] = NULL;
    result = run_picker("kdialog", argv, out, size);
    return result == -2 ? -1 : result;
#endif
}

static int find_python(char *out, size_t size, int *needs_dash3)
{
    static const char *candidates[] = {"python3", "python", "py"};
    const char *env = getenv("VIDEO_MAKER_PYTHON");
    size_t index;

    if (env != NULL && env[0] != '\0') {
        snprintf(out, size, "%s", env);
        *needs_dash3 = 0;
        return 1;
    }
    for (index = 0; index < sizeof(candidates) / sizeof(candidates[0]); ++index) {
        if (command_exists(candidates[index])) {
            snprintf(out, size, "%s", candidates[index]);
            *needs_dash3 = (strcmp(candidates[index], "py") == 0);
            return 1;
        }
    }
    return 0;
}

static int path_is_absolute(const char *path)
{
#ifdef _WIN32
    if (isalpha((unsigned char)path[0]) && path[1] == ':') {
        return 1;
    }
    if (path[0] == '\\' && path[1] == '\\') {
        return 1;
    }
#endif
    return path[0] == '/';
}

static int absolute_path(const char *path, char *out, size_t size)
{
    char cwd[1024];

    if (path_is_absolute(path)) {
        snprintf(out, size, "%s", path);
        return 1;
    }
    if (getcwd(cwd, sizeof(cwd)) == NULL) {
        return 0;
    }
    join_path(out, size, cwd, path);
    return 1;
}

/* Locate src/video/main.py by walking up from the executable, then from the
 * working directory. Fills app->root (the project root) and app->script. */
static int find_project(App *app)
{
    char dir[1024];
    char parent[1024];
    char candidate[1200];
    int level;

    executable_dir(dir, sizeof(dir));
    for (level = 0; level < 8; ++level) {
        snprintf(candidate, sizeof(candidate), "%s/src/video/main.py", dir);
        if (path_is_file(candidate)) {
            snprintf(app->root, sizeof(app->root), "%s", dir);
            snprintf(app->script, sizeof(app->script), "%s", candidate);
            return 1;
        }
        path_dirname(dir, parent, sizeof(parent));
        if (strcmp(parent, dir) == 0) {
            break;
        }
        snprintf(dir, sizeof(dir), "%s", parent);
    }

    if (path_is_file("src/video/main.py") &&
        absolute_path("src/video/main.py", candidate, sizeof(candidate))) {
        snprintf(app->script, sizeof(app->script), "%s", candidate);
        path_dirname(candidate, dir, sizeof(dir));          /* <root>/src/video */
        path_dirname(dir, parent, sizeof(parent));          /* <root>/src */
        path_dirname(parent, app->root, sizeof(app->root)); /* <root> */
        return 1;
    }
    return 0;
}

/* -------------------------------------------------------------- browser -- */

static void list_directory(const char *path, Listing *out)
{
    out->count = 0;
#ifdef _WIN32
    {
        char pattern[1200];
        WIN32_FIND_DATAA data;
        HANDLE handle;
        snprintf(pattern, sizeof(pattern), "%s/*", path);
        handle = FindFirstFileA(pattern, &data);
        if (handle != INVALID_HANDLE_VALUE) {
            do {
                if (strcmp(data.cFileName, ".") == 0 || strcmp(data.cFileName, "..") == 0) {
                    continue;
                }
                if (data.cFileName[0] == '.') {
                    continue;
                }
                if (out->count < MAX_ENTRIES) {
                    snprintf(out->names[out->count], sizeof(out->names[0]), "%s", data.cFileName);
                    out->is_dir[out->count] = (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) ? 1 : 0;
                    out->count += 1;
                }
            } while (FindNextFileA(handle, &data));
            FindClose(handle);
        }
    }
#else
    {
        DIR *directory = opendir(path);
        struct dirent *entry;
        if (directory == NULL) {
            return;
        }
        while ((entry = readdir(directory)) != NULL && out->count < MAX_ENTRIES) {
            char full[1400];
            if (entry->d_name[0] == '.' && strcmp(entry->d_name, "..") != 0) {
                continue;
            }
            if (strcmp(entry->d_name, ".") == 0) {
                continue;
            }
            snprintf(full, sizeof(full), "%s/%s", path, entry->d_name);
            snprintf(out->names[out->count], sizeof(out->names[0]), "%s", entry->d_name);
            out->is_dir[out->count] = path_is_dir(full) ? 1 : 0;
            out->count += 1;
        }
        closedir(directory);
    }
#endif
}

static void browser_load(Browser *browser)
{
    list_directory(browser->dir, &browser->list);
    /* sort: directories first, then alphabetical (simple insertion sort) */
    {
        int i;
        for (i = 1; i < browser->list.count; ++i) {
            char name[256];
            int is_dir = browser->list.is_dir[i];
            int j = i - 1;
            snprintf(name, sizeof(name), "%s", browser->list.names[i]);
            while (j >= 0) {
                int before;
                if (browser->list.is_dir[j] != is_dir) {
                    before = browser->list.is_dir[j] > is_dir;
                } else {
                    before = strcmp(browser->list.names[j], name) > 0;
                }
                if (!before) {
                    break;
                }
                snprintf(browser->list.names[j + 1], sizeof(browser->list.names[0]), "%s",
                         browser->list.names[j]);
                browser->list.is_dir[j + 1] = browser->list.is_dir[j];
                j -= 1;
            }
            snprintf(browser->list.names[j + 1], sizeof(browser->list.names[0]), "%s", name);
            browser->list.is_dir[j + 1] = is_dir;
        }
    }
    if (browser->selected >= browser->list.count) {
        browser->selected = -1;
    }
}

static int equals_ignore_case(const char *left, const char *right)
{
    while (*left != '\0' && *right != '\0') {
        if (tolower((unsigned char)*left) != tolower((unsigned char)*right)) {
            return 0;
        }
        left += 1;
        right += 1;
    }
    return *left == *right;
}

static int extension_is_image(const char *name)
{
    const char *dot = strrchr(name, '.');
    if (dot == NULL) {
        return 0;
    }
    return equals_ignore_case(dot, ".png") || equals_ignore_case(dot, ".jpg") ||
           equals_ignore_case(dot, ".jpeg") || equals_ignore_case(dot, ".bmp") ||
           equals_ignore_case(dot, ".webp") || equals_ignore_case(dot, ".gif");
}

static void browser_open(App *app, int mode);

static void request_folder(App *app)
{
    char chosen[1200];
    int picked = native_pick_folder(app->form.folder, chosen, sizeof(chosen));

    if (picked == 1) {
        snprintf(app->form.folder, sizeof(app->form.folder), "%s", chosen);
    } else if (picked < 0) {
        browser_open(app, 0);
    }
}

static void request_image(App *app)
{
    char chosen[1200];
    int picked = native_pick_file(app->form.image, chosen, sizeof(chosen));

    if (picked == 1) {
        snprintf(app->form.image, sizeof(app->form.image), "%s", chosen);
    } else if (picked < 0) {
        browser_open(app, 1);
    }
}

static void browser_open(App *app, int mode)
{
    Browser *browser = &app->browser;
    char base[1024];

    browser->mode = mode;
    browser->active = 1;
    browser->selected = -1;
    browser->scroll = 0;

    if (mode == 0 && app->form.folder[0] != '\0') {
        snprintf(base, sizeof(base), "%s", app->form.folder);
    } else if (mode == 1 && app->form.image[0] != '\0') {
        path_dirname(app->form.image, base, sizeof(base));
    } else if (app->form.folder[0] != '\0') {
        snprintf(base, sizeof(base), "%s", app->form.folder);
    } else {
        const char *home = getenv("HOME");
        if (home == NULL) {
            home = getenv("USERPROFILE");
        }
        snprintf(base, sizeof(base), "%s", home != NULL ? home : ".");
    }
    snprintf(browser->dir, sizeof(browser->dir), "%s", base);
    browser_load(browser);
}

static void draw_browser(App *app)
{
    Ui *ui = &app->ui;
    Browser *browser = &app->browser;
    int w = ui->w;
    int h = ui->h;
    int row_h = 26;
    int list_y = 96;
    int list_h = h - list_y - 96;
    int visible = list_h / row_h;
    int index;
    SDL_Rect list_rect = {PAD, list_y, w - 2 * PAD, list_h};
    SDL_Rect previous;
    SDL_bool had_clip;

    ui_text(ui, PAD, 26, browser->mode == 0 ? "CHOOSE A SOUND FOLDER" : "CHOOSE AN IMAGE",
            ui->text_col, ui->font_bold);
    ui_text_in(ui, (SDL_Rect){PAD, 58, w - 2 * PAD, 22}, browser->dir, ui->dim, ui->font);

    ui_fill(ui, list_rect, ui->panel);
    ui_frame(ui, list_rect, ui->border);

    if (ui->wheel != 0 && ui_hit(ui, list_rect)) {
        browser->scroll -= ui->wheel * 3;
    }
    if (browser->scroll < 0) {
        browser->scroll = 0;
    }
    if (browser->scroll > browser->list.count - 1) {
        browser->scroll = browser->list.count > 0 ? browser->list.count - 1 : 0;
    }
    if (visible < 1) {
        visible = 1;
    }

    SDL_RenderGetClipRect(ui->ren, &previous);
    had_clip = (previous.w > 0 && previous.h > 0) ? SDL_TRUE : SDL_FALSE;
    SDL_RenderSetClipRect(ui->ren, &list_rect);

    for (index = 0; index < browser->list.count && index < visible; ++index) {
        int item = index + browser->scroll;
        SDL_Rect row = {list_rect.x + 2, list_rect.y + 2 + index * row_h, list_rect.w - 4, row_h};
        char label[300];
        if (item >= browser->list.count) {
            break;
        }
        if (item == browser->selected) {
            ui_fill(ui, row, ui->accent_dim);
        } else if (ui_hit(ui, row)) {
            ui_fill(ui, row, ui->panel_alt);
        }
        snprintf(label, sizeof(label), "%s%s",
                 browser->list.is_dir[item] ? "[ ] " : "    ", browser->list.names[item]);
        ui_text_in(ui, (SDL_Rect){row.x + 8, row.y, row.w - 16, row.h},
                   label, browser->list.is_dir[item] ? ui->accent : ui->text_col, ui->font);
        if (ui->mouse_pressed && ui_hit(ui, row)) {
            char full[1400];
            join_path(full, sizeof(full), browser->dir, browser->list.names[item]);
            if (browser->list.is_dir[item]) {
                snprintf(browser->dir, sizeof(browser->dir), "%s", full);
                browser->selected = -1;
                browser->scroll = 0;
                browser_load(browser);
            } else {
                browser->selected = item;
            }
        }
    }

    SDL_RenderSetClipRect(ui->ren, had_clip ? &previous : NULL);

    {
        SDL_Rect up = {PAD, h - 70, 120, 40};
        SDL_Rect cancel = {w - PAD - 130 - 140, h - 70, 130, 40};
        SDL_Rect confirm = {w - PAD - 140, h - 70, 140, 40};

        if (ui_button(ui, up, "UP", 1)) {
            char parent[1024];
            path_dirname(browser->dir, parent, sizeof(parent));
            snprintf(browser->dir, sizeof(browser->dir), "%s", parent);
            browser->selected = -1;
            browser->scroll = 0;
            browser_load(browser);
        }
        if (ui_button(ui, cancel, "CANCEL", 1)) {
            browser->active = 0;
        }
        if (browser->mode == 0) {
            if (ui_button(ui, confirm, "USE THIS FOLDER", 1)) {
                snprintf(app->form.folder, sizeof(app->form.folder), "%s", browser->dir);
                browser->active = 0;
            }
        } else {
            char chosen[1400];
            int valid = 0;
            if (browser->selected >= 0 && browser->selected < browser->list.count &&
                !browser->list.is_dir[browser->selected] &&
                extension_is_image(browser->list.names[browser->selected])) {
                join_path(chosen, sizeof(chosen), browser->dir, browser->list.names[browser->selected]);
                valid = 1;
            }
            if (ui_button(ui, confirm, "CHOOSE IMAGE", valid)) {
                snprintf(app->form.image, sizeof(app->form.image), "%s", chosen);
                browser->active = 0;
            }
        }
    }
}

/* -------------------------------------------------------------- process -- */

static void consume_line(App *app, char *line)
{
    char *tag;
    char *payload;

    printf("%s\n", line);
    fflush(stdout);

    if (strncmp(line, "@@", 2) != 0) {
        log_add(&app->log, "%s", line);
        return;
    }
    tag = line + 2;
    payload = strchr(tag, ' ');
    if (payload != NULL) {
        *payload = '\0';
        payload += 1;
    } else {
        payload = tag + strlen(tag);
    }
    if (strcmp(tag, "PROGRESS") == 0) {
        float value = 0.0f;
        char label[200];
        label[0] = '\0';
        sscanf(payload, "%f %199[^\n]", &value, label);
        app->progress = value;
        snprintf(app->progress_label, sizeof(app->progress_label), "%s", label);
    } else if (strcmp(tag, "STATUS") == 0) {
        log_add(&app->log, "%s", payload);
    } else if (strcmp(tag, "DEBUG") == 0) {
        log_add(&app->log, "%s", payload);
    } else if (strcmp(tag, "WARN") == 0) {
        log_add(&app->log, "warning: %s", payload);
    } else if (strcmp(tag, "ERROR") == 0) {
        log_add(&app->log, "ERROR: %s", payload);
        app->had_error = 1;
    } else if (strcmp(tag, "DONE") == 0) {
        snprintf(app->result, sizeof(app->result), "%s", payload);
        log_add(&app->log, "output: %s", payload);
    } else {
        log_add(&app->log, "%s", line);
    }
}

static void pump_child(App *app)
{
    char buffer[8192];
    int got;

    while ((got = child_read_available(&app->child, buffer, sizeof(buffer) - 1)) > 0) {
        size_t carry_len = strlen(app->carry);
        buffer[got] = '\0';
        if (carry_len + (size_t)got >= sizeof(app->carry) - 1) {
            app->carry[0] = '\0';
            carry_len = 0;
        }
        memcpy(app->carry + carry_len, buffer, (size_t)got + 1);
        for (;;) {
            char *newline = strchr(app->carry, '\n');
            if (newline == NULL) {
                break;
            }
            *newline = '\0';
            consume_line(app, app->carry);
            memmove(app->carry, newline + 1, strlen(newline + 1) + 1);
        }
    }
}

static void flush_carry(App *app)
{
    if (app->carry[0] != '\0') {
        consume_line(app, app->carry);
        app->carry[0] = '\0';
    }
}

static void start_render(App *app)
{
    char error[512];
    char log_path[1200];
    char python[1024];
    char effects_arg[512];
    char *argv[40];
    int count = 0;
    int needs_dash3 = 0;

    if (app->running) {
        return;
    }
    if (app->form.folder[0] == '\0') {
        log_add(&app->log, "choose a sound folder first");
        return;
    }
    if (app->form.image[0] == '\0') {
        log_add(&app->log, "choose an image first");
        return;
    }
    if (!find_python(python, sizeof(python), &needs_dash3)) {
        log_add(&app->log, "python3 was not found in PATH");
        return;
    }
    if (app->script[0] == '\0') {
        log_add(&app->log, "src/video/main.py was not found next to this executable");
        return;
    }
    if (!make_dirs(app->output_dir)) {
        log_add(&app->log, "cannot create the output folder: %s", app->output_dir);
        return;
    }
    log_add(&app->log, "output folder: %s", app->output_dir);
    effects_argument(app, effects_arg, sizeof(effects_arg));

    argv[count++] = python;
    if (needs_dash3) {
        argv[count++] = "-3";
    }
    argv[count++] = app->script;
    argv[count++] = "--folder";
    argv[count++] = app->form.folder;
    argv[count++] = "--image";
    argv[count++] = app->form.image;
    argv[count++] = "--title";
    argv[count++] = app->form.title;
    argv[count++] = "--length";
    argv[count++] = app->form.length;
    argv[count++] = "--events";
    argv[count++] = app->form.events;
    argv[count++] = "--limit";
    argv[count++] = app->form.limit;
    argv[count++] = "--specials";
    argv[count++] = app->form.specials;
    argv[count++] = "--overrides";
    argv[count++] = app->form.overrides;
    argv[count++] = "--effects";
    argv[count++] = effects_arg;
    argv[count++] = "--seed";
    argv[count++] = app->form.seed;
    argv[count++] = "--keywords";
    argv[count++] = app->form.keywords;
    argv[count++] = "--text-color";
    argv[count++] = app->form.color;
    argv[count++] = "--output-dir";
    argv[count++] = app->output_dir;
    argv[count++] = "--gpu";
    argv[count++] = app->encoder == 0 ? "cpu" : (app->encoder == 1 ? "0" : "1");
    argv[count] = NULL;

    join_path(log_path, sizeof(log_path), app->output_dir, ".pipeline.log");
    app->carry[0] = '\0';
    app->progress = 0.0f;
    app->progress_label[0] = '\0';
    app->result[0] = '\0';
    app->had_error = 0;
    app->log_scroll = 0;

    if (child_start(&app->child, argv, log_path, error, sizeof(error)) != 0) {
        log_add(&app->log, "cannot start the pipeline: %s", error);
        return;
    }
    app->running = 1;
    log_add(&app->log, "--- pipeline started ---");
}

/* ----------------------------------------------------------------- form -- */

/* A button that stays highlighted while it is the selected option. */
static int encoder_toggle(Ui *ui, SDL_Rect rect, const char *label, int active)
{
    int clicked = ui_button(ui, rect, label, 1);
    if (active) {
        ui_frame(ui, rect, ui->accent);
        ui_frame(ui, (SDL_Rect){rect.x + 1, rect.y + 1, rect.w - 2, rect.h - 2}, ui->accent);
    }
    return clicked;
}

static int count_effects(App *app)
{
    int index;
    int count = 0;
    for (index = 0; index < EFFECT_COUNT; ++index) {
        count += app->effects[index] ? 1 : 0;
    }
    return count;
}

static int ui_checkbox(Ui *ui, SDL_Rect box, const char *label, int *value)
{
    int hovered = ui_hit(ui, box);
    SDL_Rect mark = {box.x, box.y + (box.h - 16) / 2, 16, 16};

    if (hovered) {
        ui_fill(ui, box, ui->panel_alt);
    }
    ui_fill(ui, mark, *value ? ui->accent : ui->panel);
    ui_frame(ui, mark, *value ? ui->accent : ui->border);
    ui_text_in(ui, (SDL_Rect){mark.x + 24, box.y, box.w - 24, box.h}, label,
               *value ? ui->text_col : ui->dim, ui->font);
    if (hovered && ui->mouse_pressed) {
        *value = !*value;
        return 1;
    }
    return 0;
}

static void effects_argument(App *app, char *out, size_t size)
{
    size_t used = 0;
    int index;

    out[0] = '\0';
    for (index = 0; index < EFFECT_COUNT; ++index) {
        int wrote;
        if (!app->effects[index]) {
            continue;
        }
        if (used + 2 >= size) {
            break;
        }
        wrote = snprintf(out + used, size - used, "%s%s",
                         used > 0 ? "," : "", EFFECT_NAMES[index]);
        if (wrote < 0) {
            break;
        }
        used += (size_t)wrote;
    }
}

static void draw_effects_window(App *app)
{
    Ui *ui = &app->fx_ui;
    int w = ui->w;
    int h = ui->h;
    int row_h = 26;
    int top = 78;
    int col_w = (w - 3 * PAD) / 2;
    int index;
    char line[128];

    ui_text(ui, PAD, 22, "EFFECTS", ui->text_col, ui->font_bold);
    snprintf(line, sizeof(line), "%d of %d selected, picked at random per event",
             count_effects(app), EFFECT_COUNT);
    ui_text(ui, PAD, 48, line, ui->dim, ui->font);

    if (col_w < 120) {
        col_w = 120;
    }
    for (index = 0; index < EFFECT_COUNT; ++index) {
        int column = index / 16;
        int row = index % 16;
        SDL_Rect box = {PAD + column * (col_w + PAD), top + row * row_h, col_w, row_h - 4};
        ui_checkbox(ui, box, EFFECT_NAMES[index], &app->effects[index]);
    }

    {
        SDL_Rect all = {PAD, h - PAD - 36, 110, 36};
        SDL_Rect none = {PAD + 120, h - PAD - 36, 110, 36};
        SDL_Rect close = {w - PAD - 130, h - PAD - 36, 130, 36};

        if (ui_button(ui, all, "ALL", 1)) {
            for (index = 0; index < EFFECT_COUNT; ++index) {
                app->effects[index] = 1;
            }
        }
        if (ui_button(ui, none, "NONE", 1)) {
            for (index = 0; index < EFFECT_COUNT; ++index) {
                app->effects[index] = 0;
            }
        }
        if (ui_button(ui, close, "CLOSE", 1)) {
            app->effects_open = 0;
            SDL_HideWindow(app->fx_window);
        }
    }
}

static void effects_open(App *app)
{
    if (app->fx_window != NULL) {
        app->effects_open = 1;
        SDL_ShowWindow(app->fx_window);
        SDL_RaiseWindow(app->fx_window);
        return;
    }
    app->fx_window = SDL_CreateWindow("Effects - Video Maker",
                                      SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED,
                                      600, 600, SDL_WINDOW_RESIZABLE);
    if (app->fx_window == NULL) {
        log_add(&app->log, "cannot open the effects window: %s", SDL_GetError());
        return;
    }
    app->fx_renderer = SDL_CreateRenderer(app->fx_window, -1,
                                          SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC);
    if (app->fx_renderer == NULL) {
        app->fx_renderer = SDL_CreateRenderer(app->fx_window, -1, SDL_RENDERER_SOFTWARE);
    }
    if (app->fx_renderer == NULL) {
        log_add(&app->log, "cannot draw the effects window: %s", SDL_GetError());
        SDL_DestroyWindow(app->fx_window);
        app->fx_window = NULL;
        return;
    }
    if (ui_init(&app->fx_ui, app->fx_renderer) != 0) {
        log_add(&app->log, "cannot load the fonts for the effects window");
        SDL_DestroyRenderer(app->fx_renderer);
        app->fx_renderer = NULL;
        SDL_DestroyWindow(app->fx_window);
        app->fx_window = NULL;
        return;
    }
    app->fx_wid = SDL_GetWindowID(app->fx_window);
    app->effects_open = 1;
}

static void effects_close(App *app)
{
    app->effects_open = 0;
    if (app->fx_window != NULL) {
        SDL_HideWindow(app->fx_window);
    }
}

static void draw_field(App *app, SDL_Rect rect, const char *label, int id,
                       char *buffer, size_t capacity, const char *placeholder)
{
    Ui *ui = &app->ui;
    int line_h = ui_line_h(ui->font);
    int entered = ui_text_input(ui, id, rect, buffer, capacity, &app->focus, placeholder);
    ui_text(ui, rect.x, rect.y - line_h - 4, label, ui->dim, ui->font);
    if (entered) {
        start_render(app);
    }
}

static void draw_form(App *app)
{
    Ui *ui = &app->ui;
    int w = ui->w;
    int h = ui->h;
    int row_h = 34;
    int gap = 22;
    int y = 24;
    int button_y = h - PAD - 40;
    int bar_y = button_y - 30;
    int log_top;

    ui_text(ui, PAD, y, "VIDEO MAKER", ui->text_col, ui->font_bold);
    y += 30;

    {
        char folder_text[1200];
        if (app->form.folder[0] != '\0') {
            snprintf(folder_text, sizeof(folder_text), "sounds: %s", app->form.folder);
        } else {
            snprintf(folder_text, sizeof(folder_text), "no sound folder selected");
        }
        ui_text_in(ui, (SDL_Rect){PAD, y, w - 2 * PAD, 20}, folder_text, ui->dim, ui->font);
        y += 34;
    }

    if (app->form.folder[0] == '\0') {
        SDL_Rect big = {w / 2 - 190, h / 2 - 50, 380, 88};
        if (ui_button(ui, big, "CHOOSE FOLDER", 1)) {
            request_folder(app);
        }
        ui_text(ui, w / 2 - 190, h / 2 + 56,
                "the folder containing the mp3 / wav sounds", ui->dim, ui->font);
    } else {
        int label_column = PAD + 140;
        SDL_Rect title_rect = {label_column, y + 18, w - PAD - label_column, row_h};

        draw_field(app, title_rect, "TITLE", FIELD_TITLE,
                   app->form.title, sizeof(app->form.title), "untitled");
        y += row_h + gap + 18;

        {
            SDL_Rect length_rect = {label_column, y + 18, 120, row_h};
            SDL_Rect events_rect = {label_column + 120 + 120, y + 18, 90, row_h};
            SDL_Rect limit_rect = {label_column + 120 + 120 + 90 + 120, y + 18, 80, row_h};
            SDL_Rect seed_rect = {limit_rect.x + 80 + 120, y + 18, 110, row_h};

            draw_field(app, length_rect, "LENGTH", FIELD_LENGTH,
                       app->form.length, sizeof(app->form.length), "1h");
            draw_field(app, events_rect, "EVENTS", FIELD_EVENTS,
                       app->form.events, sizeof(app->form.events), "100");
            draw_field(app, limit_rect, "LIMIT", FIELD_LIMIT,
                       app->form.limit, sizeof(app->form.limit), "1");
            draw_field(app, seed_rect, "SEED", FIELD_SEED,
                       app->form.seed, sizeof(app->form.seed), "random");
            y += row_h + gap + 18;
        }

        {
            int image_column = label_column;
            int browse_w = 110;
            SDL_Rect image_rect = {image_column, y + 18, w - PAD - image_column - browse_w - 8, row_h};
            SDL_Rect browse = {image_rect.x + image_rect.w + 8, y + 18, browse_w, row_h};
            draw_field(app, image_rect, "IMAGE", FIELD_IMAGE,
                       app->form.image, sizeof(app->form.image), "/path/to/cover.png");
            if (ui_button(ui, browse, "BROWSE", 1)) {
                request_image(app);
            }
            y += row_h + gap + 18;
        }

        {
            /* Thumbnail caption: "interrupted by <keywords>" and the hex colour. */
            int color_w = 110;
            SDL_Rect keywords_rect = {label_column, y + 18,
                                      w - PAD - label_column - color_w - 16, row_h};
            SDL_Rect color_rect = {keywords_rect.x + keywords_rect.w + 16, y + 18,
                                   color_w, row_h};
            draw_field(app, keywords_rect, "THUMBNAIL KEYWORDS", FIELD_KEYWORDS,
                       app->form.keywords, sizeof(app->form.keywords),
                       "rain, thunder, footsteps");
            draw_field(app, color_rect, "TEXT COLOR", FIELD_COLOR,
                       app->form.color, sizeof(app->form.color), "#ffffff");
            y += row_h + gap + 18;
        }

        {
            SDL_Rect specials = {label_column, y + 18, w - PAD - label_column, row_h};
            SDL_Rect overrides = {label_column, y + 18 + row_h + gap + 18, w - PAD - label_column, row_h};
            draw_field(app, specials, "SPECIALS", FIELD_SPECIALS,
                       app->form.specials, sizeof(app->form.specials),
                       "boom.wav=reverb, click.wav=none");
            draw_field(app, overrides, "OVERRIDES", FIELD_OVERRIDES,
                       app->form.overrides, sizeof(app->form.overrides),
                       "kick.wav=3, hat.wav=0");
            y += 2 * (row_h + gap + 18);
        }

        {
            int label_y = y + 18 - ui_line_h(ui->font) - 4;
            SDL_Rect cpu_rect = {label_column, y + 18, 76, row_h};
            SDL_Rect gpu0_rect = {cpu_rect.x + 82, y + 18, 96, row_h};
            SDL_Rect gpu1_rect = {gpu0_rect.x + 102, y + 18, 96, row_h};
            SDL_Rect fx_rect = {gpu1_rect.x + 102 + 32, y + 18, 190, row_h};
            char fx_label[64];

            ui_text(ui, label_column, label_y, "ENCODER", ui->dim, ui->font);
            if (encoder_toggle(ui, cpu_rect, "CPU", app->encoder == 0)) {
                app->encoder = 0;
            }
            if (encoder_toggle(ui, gpu0_rect, "GPU 0", app->encoder == 1)) {
                app->encoder = 1;
            }
            if (encoder_toggle(ui, gpu1_rect, "GPU 1", app->encoder == 2)) {
                app->encoder = 2;
            }
            snprintf(fx_label, sizeof(fx_label), "EFFECTS %d/%d",
                     count_effects(app), EFFECT_COUNT);
            if (ui_button(ui, fx_rect, fx_label, app->running ? 0 : 1)) {
                effects_open(app);
            }
            y += row_h + gap + 18;
        }
    }

    log_top = y;
    if (button_y - 70 - log_top > 60) {
        SDL_Rect log_rect = {PAD, log_top, w - 2 * PAD, button_y - 70 - log_top};
        ui_log_view(ui, log_rect, &app->log, &app->log_scroll);
    }

    ui_text(ui, PAD, bar_y - 22, app->progress_label[0] != '\0' ? app->progress_label : "idle",
            ui->dim, ui->font);
    {
        SDL_Rect bar = {PAD, bar_y, w - 2 * PAD, 14};
        ui_progress(ui, bar, app->progress, NULL);
    }

    {
        SDL_Rect folder_button = {PAD, button_y, 180, 40};
        SDL_Rect process_button = {w - PAD - 200, button_y, 200, 40};
        if (ui_button(ui, folder_button, "CHOOSE FOLDER", app->running ? 0 : 1)) {
            request_folder(app);
        }
        if (ui_button(ui, process_button, app->running ? "PROCESSING..." : "PROCESS",
                      app->running ? 0 : 1)) {
            start_render(app);
        }
    }
}

/* ----------------------------------------------------------------- main -- */

int main(int argc, char **argv)
{
    App app;
    int running = 1;
    int index;
    const char *clipboard = NULL;
    (void)argc;
    (void)argv;

    memset(&app, 0, sizeof(app));
    snprintf(app.form.length, sizeof(app.form.length), "1h");
    snprintf(app.form.events, sizeof(app.form.events), "100");
    snprintf(app.form.limit, sizeof(app.form.limit), "1");
    app.form.seed[0] = '\0';
    snprintf(app.form.color, sizeof(app.form.color), "%s", "#ffffff");
    for (index = 0; index < EFFECT_COUNT; ++index) {
        app.effects[index] = 1;
    }
    app.encoder = 0;
    app.focus = -1;
    app.browser.selected = -1;

    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        fprintf(stderr, "SDL_Init failed: %s\n", SDL_GetError());
        return 1;
    }
    if (TTF_Init() != 0) {
        fprintf(stderr, "TTF_Init failed: %s\n", TTF_GetError());
        SDL_Quit();
        return 1;
    }
    app.window = SDL_CreateWindow("Video Maker",
                                  SDL_WINDOWPOS_CENTERED, SDL_WINDOWPOS_CENTERED,
                                  APP_W, APP_H,
                                  SDL_WINDOW_RESIZABLE | SDL_WINDOW_ALLOW_HIGHDPI);
    if (app.window == NULL) {
        fprintf(stderr, "SDL_CreateWindow failed: %s\n", SDL_GetError());
        TTF_Quit();
        SDL_Quit();
        return 1;
    }
    app.renderer = SDL_CreateRenderer(app.window, -1,
                                      SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC);
    if (app.renderer == NULL) {
        app.renderer = SDL_CreateRenderer(app.window, -1, SDL_RENDERER_SOFTWARE);
    }
    if (app.renderer == NULL) {
        fprintf(stderr, "SDL_CreateRenderer failed: %s\n", SDL_GetError());
        TTF_Quit();
        SDL_Quit();
        return 1;
    }
    if (ui_init(&app.ui, app.renderer) != 0) {
        TTF_Quit();
        SDL_Quit();
        return 1;
    }
    app.main_wid = SDL_GetWindowID(app.window);

    log_init(&app.log, 4000);
    if (!find_project(&app)) {
        log_add(&app.log, "warning: src/video/main.py not found, build from the project");
    } else {
        join_path(app.output_dir, sizeof(app.output_dir), app.root, "output");
        log_add(&app.log, "project: %s", app.root);
        log_add(&app.log, "pipeline: %s", app.script);
    }
    if (app.output_dir[0] == '\0') {
        snprintf(app.output_dir, sizeof(app.output_dir), "output");
    }

    while (running) {
        SDL_Event event;
        SDL_Rect size;
        SDL_GetRendererOutputSize(app.renderer, &size.w, &size.h);
        ui_resize(&app.ui, size.w, size.h);

        ui_begin(&app.ui);
        if (app.effects_open && app.fx_renderer != NULL) {
            int fx_width = 0;
            int fx_height = 0;
            SDL_GetRendererOutputSize(app.fx_renderer, &fx_width, &fx_height);
            ui_resize(&app.fx_ui, fx_width, fx_height);
            ui_begin(&app.fx_ui);
        }
        clipboard = NULL;
        while (SDL_PollEvent(&event)) {
            switch (event.type) {
            case SDL_QUIT:
                running = 0;
                break;
            case SDL_WINDOWEVENT:
                if (app.effects_open && event.window.windowID == app.fx_wid) {
                    if (event.window.event == SDL_WINDOWEVENT_CLOSE) {
                        effects_close(&app);
                    }
                    break;
                }
                if (event.window.windowID != app.main_wid) {
                    break;
                }
                if (event.window.event == SDL_WINDOWEVENT_CLOSE) {
                    running = 0;
                } else if (event.window.event == SDL_WINDOWEVENT_SIZE_CHANGED) {
                    int width = 0;
                    int height = 0;
                    SDL_GetRendererOutputSize(app.renderer, &width, &height);
                    ui_resize(&app.ui, width, height);
                }
                break;
            case SDL_MOUSEMOTION:
                if (app.effects_open && event.motion.windowID == app.fx_wid) {
                    app.fx_ui.mouse_x = event.motion.x;
                    app.fx_ui.mouse_y = event.motion.y;
                } else {
                    app.ui.mouse_x = event.motion.x;
                    app.ui.mouse_y = event.motion.y;
                }
                break;
            case SDL_MOUSEBUTTONDOWN:
                if (app.effects_open && event.button.windowID == app.fx_wid) {
                    if (event.button.button == SDL_BUTTON_LEFT) {
                        app.fx_ui.mouse_x = event.button.x;
                        app.fx_ui.mouse_y = event.button.y;
                        app.fx_ui.mouse_pressed = 1;
                        app.fx_ui.mouse_down = 1;
                    }
                } else if (event.button.button == SDL_BUTTON_LEFT) {
                    app.ui.mouse_x = event.button.x;
                    app.ui.mouse_y = event.button.y;
                    app.ui.mouse_down = 1;
                    app.ui.mouse_pressed = 1;
                }
                break;
            case SDL_MOUSEBUTTONUP:
                if (app.effects_open && event.button.windowID == app.fx_wid) {
                    if (event.button.button == SDL_BUTTON_LEFT) {
                        app.fx_ui.mouse_down = 0;
                        app.fx_ui.mouse_released = 1;
                    }
                } else if (event.button.button == SDL_BUTTON_LEFT) {
                    app.ui.mouse_down = 0;
                    app.ui.mouse_released = 1;
                }
                break;
            case SDL_MOUSEWHEEL:
                if (app.effects_open && app.fx_window != NULL &&
                    SDL_GetMouseFocus() == app.fx_window) {
                    app.fx_ui.wheel += event.wheel.y;
                } else {
                    app.ui.wheel += event.wheel.y;
                }
                break;
            case SDL_TEXTINPUT:
                if (SDL_GetKeyboardFocus() != app.window) {
                    break;
                }
                if (app.ui.text_len + (int)strlen(event.text.text) < UI_TEXT_MAX - 1) {
                    strncat(app.ui.text, event.text.text,
                            sizeof(app.ui.text) - strlen(app.ui.text) - 1);
                    app.ui.text_len = (int)strlen(app.ui.text);
                }
                break;
            case SDL_KEYDOWN:
                if (event.key.keysym.sym == SDLK_ESCAPE && app.effects_open) {
                    effects_close(&app);
                    break;
                }
                if (SDL_GetKeyboardFocus() != app.window) {
                    break;
                }
                switch (event.key.keysym.sym) {
                case SDLK_BACKSPACE:
                    app.ui.key_backspace = 1;
                    break;
                case SDLK_RETURN:
                case SDLK_KP_ENTER:
                    app.ui.key_enter = 1;
                    break;
                case SDLK_TAB:
                    app.ui.key_tab = 1;
                    break;
                case SDLK_ESCAPE:
                    app.ui.key_escape = 1;
                    if (app.browser.active) {
                        app.browser.active = 0;
                    }
                    break;
                case SDLK_v:
                    if ((event.key.keysym.mod & KMOD_CTRL) != 0) {
                        clipboard = SDL_GetClipboardText();
                        app.ui.clipboard = clipboard;
                    }
                    break;
                default:
                    break;
                }
                break;
            default:
                break;
            }
        }

        if (app.ui.key_tab) {
            app.focus += 1;
            if (app.focus > FIELD_LAST) {
                app.focus = FIELD_TITLE;
            }
        }
        if (app.browser.active) {
            draw_browser(&app);
        } else {
            draw_form(&app);
        }
        if (app.effects_open && app.fx_renderer != NULL) {
            draw_effects_window(&app);
        }

        if (app.running) {
            pump_child(&app);
            if (child_poll_exit(&app.child)) {
                pump_child(&app);
                flush_carry(&app);
                app.running = 0;
                if (app.child.exit_code == 0 && app.result[0] != '\0') {
                    app.progress = 1.0f;
                    snprintf(app.progress_label, sizeof(app.progress_label), "finished");
                    log_add(&app.log, "--- pipeline finished ---");
                } else {
                    snprintf(app.progress_label, sizeof(app.progress_label), "failed");
                    log_add(&app.log, "--- pipeline failed (exit %d) ---", app.child.exit_code);
                }
            }
        }

        if (clipboard != NULL) {
            SDL_free((void *)clipboard);
            clipboard = NULL;
            app.ui.clipboard = NULL;
        }
        SDL_RenderPresent(app.renderer);
        if (app.effects_open && app.fx_renderer != NULL) {
            SDL_RenderPresent(app.fx_renderer);
        }
        SDL_Delay(8);
    }

    if (app.running) {
        child_terminate(&app.child);
    }
    if (app.fx_window != NULL) {
        ui_shutdown(&app.fx_ui);
        SDL_DestroyRenderer(app.fx_renderer);
        SDL_DestroyWindow(app.fx_window);
    }
    log_free(&app.log);
    ui_shutdown(&app.ui);
    SDL_DestroyRenderer(app.renderer);
    SDL_DestroyWindow(app.window);
    TTF_Quit();
    SDL_Quit();
    return 0;
}
