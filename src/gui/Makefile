# Build the SDL2 GUI into bin/.
#
# Linux (Debian/Ubuntu):
#     sudo apt install build-essential pkg-config libsdl2-dev libsdl2-ttf-dev
#     make -C src/gui
# Fedora: sudo dnf install gcc pkgconf SDL2-devel SDL2_ttf-devel
#
# Windows (MSYS2 mingw64), SDL2 already installed with pacman:
#     make -C src/gui \
#       SDL_CFLAGS="-IC:/msys64/mingw64/include/SDL2" \
#       SDL_LIBS="-LC:/msys64/mingw64/lib -lmingw32 -lSDL2main -lSDL2 -lSDL2_ttf"

CC ?= cc
PKG_CONFIG ?= pkg-config

SDL_CFLAGS ?= $(shell $(PKG_CONFIG) --cflags sdl2 SDL2_ttf 2>/dev/null)
SDL_LIBS ?= $(shell $(PKG_CONFIG) --libs sdl2 SDL2_ttf 2>/dev/null)

CFLAGS ?= -O2 -std=c11 -D_POSIX_C_SOURCE=200809L -Wall -Wextra
SRC := main.c ui.c spawn.c
HEADERS := ui.h spawn.h

ifeq ($(strip $(SDL_LIBS)),)
$(error SDL2 / SDL2_ttf not found. Install libsdl2-dev libsdl2-ttf-dev (Debian/Ubuntu) \
or pass SDL_CFLAGS and SDL_LIBS explicitly)
endif

ifeq ($(OS),Windows_NT)
BIN := ../../bin/video-maker.exe
# the native Explorer dialogs (SHBrowseForFolder / GetOpenFileName)
WIN_LIBS := -lcomdlg32 -lshell32 -lole32
else
BIN := ../../bin/video-maker
WIN_LIBS :=
endif

all: $(BIN)

$(BIN): $(SRC) $(HEADERS)
	@mkdir -p ../../bin
	$(CC) $(CFLAGS) $(SDL_CFLAGS) -o $@ $(SRC) $(SDL_LIBS) $(WIN_LIBS)

clean:
	rm -f $(BIN)

.PHONY: all clean
