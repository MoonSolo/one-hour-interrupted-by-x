/* spawn.h - start the python pipeline and follow its output log. */
#ifndef VIDEO_MAKER_SPAWN_H
#define VIDEO_MAKER_SPAWN_H

#include <stddef.h>

#ifdef _WIN32
typedef struct {
    void *process;      /* HANDLE */
    unsigned long pid;
    char logpath[1024];
    long read_offset;
    int exited;
    int exit_code;
} Child;
#else
typedef struct {
    int pid;
    char logpath[1024];
    long read_offset;
    int exited;
    int exit_code;
} Child;
#endif

/* Start argv (NULL terminated). stdout and stderr are redirected to logpath. */
int child_start(Child *child, char *const argv[], const char *logpath,
                char *error, size_t error_size);

/* Read newly appended bytes. Returns the number of bytes copied (0 when idle). */
int child_read_available(Child *child, char *buffer, size_t capacity);

/* Returns 1 once the process ended; exit_code is then valid. */
int child_poll_exit(Child *child);

void child_terminate(Child *child);

#endif /* VIDEO_MAKER_SPAWN_H */
