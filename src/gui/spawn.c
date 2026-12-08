/* spawn.c - cross platform subprocess helper (POSIX fork/exec, Win32 CreateProcess). */

#include "spawn.h"

#include <stdio.h>
#include <string.h>

#ifdef _WIN32
#include <windows.h>
#else
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>
#endif

/* Create every directory that leads to the log file (mkdir -p, ignoring
 * failures: the open below reports them properly). */
static void make_parent_dirs(const char *path)
{
    char buffer[1024];
    size_t index;

    snprintf(buffer, sizeof(buffer), "%s", path);
    for (index = 1; buffer[index] != '\0'; ++index) {
        if (buffer[index] == '/' || buffer[index] == '\\') {
            char saved = buffer[index];
            buffer[index] = '\0';
#ifdef _WIN32
            CreateDirectoryA(buffer, NULL);
#else
            mkdir(buffer, 0755);
#endif
            buffer[index] = saved;
        }
    }
}

int child_start(Child *child, char *const argv[], const char *logpath,
                char *error, size_t error_size)
{
    memset(child, 0, sizeof(*child));
    snprintf(child->logpath, sizeof(child->logpath), "%s", logpath);
    child->read_offset = 0;
    make_parent_dirs(logpath);

#ifdef _WIN32
    {
        HANDLE file;
        HANDLE nul_input;
        STARTUPINFOA start;
        PROCESS_INFORMATION info;
        char command[8192];
        size_t used = 0;
        int i;

        file = CreateFileA(logpath, GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
        if (file == INVALID_HANDLE_VALUE) {
            snprintf(error, error_size, "cannot open %s", logpath);
            return -1;
        }
        SetHandleInformation(file, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);

        command[0] = '\0';
        for (i = 0; argv[i] != NULL && used + 2 < sizeof(command); ++i) {
            const char *arg = argv[i];
            int need_quotes = strchr(arg, ' ') != NULL || arg[0] == '\0';
            if (need_quotes && used + 1 < sizeof(command)) {
                command[used++] = '"';
            }
            while (*arg && used + 1 < sizeof(command)) {
                if (*arg == '"' && used + 1 < sizeof(command)) {
                    command[used++] = '\\';
                }
                command[used++] = *arg++;
            }
            if (need_quotes && used + 1 < sizeof(command)) {
                command[used++] = '"';
            }
            if (used + 1 < sizeof(command)) {
                command[used++] = ' ';
            }
        }
        command[used] = '\0';

        nul_input = CreateFileA("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                                NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
        if (nul_input != INVALID_HANDLE_VALUE) {
            SetHandleInformation(nul_input, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
        }

        memset(&start, 0, sizeof(start));
        start.cb = sizeof(start);
        start.dwFlags = STARTF_USESTDHANDLES | STARTF_USESHOWWINDOW;
        start.wShowWindow = SW_HIDE;
        start.hStdOutput = file;
        start.hStdError = file;
        start.hStdInput = nul_input;

        memset(&info, 0, sizeof(info));
        if (!CreateProcessA(NULL, command, NULL, NULL, TRUE, CREATE_NO_WINDOW,
                            NULL, NULL, &start, &info)) {
            snprintf(error, error_size, "cannot start the pipeline (error %lu)",
                     (unsigned long)GetLastError());
            if (nul_input != INVALID_HANDLE_VALUE) {
                CloseHandle(nul_input);
            }
            CloseHandle(file);
            return -1;
        }
        CloseHandle(info.hThread);
        if (nul_input != INVALID_HANDLE_VALUE) {
            CloseHandle(nul_input);
        }
        CloseHandle(file);
        child->process = (void *)info.hProcess;
        child->pid = (unsigned long)info.dwProcessId;
        return 0;
    }
#else
    {
        pid_t pid;
        int fd;

        fd = open(logpath, O_WRONLY | O_CREAT | O_TRUNC, 0644);
        if (fd < 0) {
            snprintf(error, error_size, "cannot open %s: %s", logpath, strerror(errno));
            return -1;
        }
        pid = fork();
        if (pid < 0) {
            snprintf(error, error_size, "fork failed: %s", strerror(errno));
            close(fd);
            return -1;
        }
        if (pid == 0) {
            int devnull = open("/dev/null", O_RDONLY);
            if (devnull >= 0) {
                dup2(devnull, STDIN_FILENO);
                close(devnull);
            }
            dup2(fd, STDOUT_FILENO);
            dup2(fd, STDERR_FILENO);
            if (fd > STDERR_FILENO) {
                close(fd);
            }
            execvp(argv[0], argv);
            _exit(127);
        }
        close(fd);
        child->pid = (int)pid;
        return 0;
    }
#endif
}

int child_read_available(Child *child, char *buffer, size_t capacity)
{
    FILE *handle;
    size_t got;
    long position;

    if (capacity == 0) {
        return 0;
    }
    handle = fopen(child->logpath, "rb");
    if (handle == NULL) {
        return 0;
    }
    if (fseek(handle, child->read_offset, SEEK_SET) != 0) {
        fclose(handle);
        return 0;
    }
    got = fread(buffer, 1, capacity, handle);
    position = ftell(handle);
    if (position >= 0) {
        child->read_offset = position;
    }
    fclose(handle);
    return (int)got;
}

int child_poll_exit(Child *child)
{
    if (child->exited) {
        return 1;
    }
#ifdef _WIN32
    {
        DWORD code = 0;
        if (child->process == NULL) {
            child->exited = 1;
            child->exit_code = -1;
            return 1;
        }
        if (WaitForSingleObject((HANDLE)child->process, 0) == WAIT_OBJECT_0) {
            GetExitCodeProcess((HANDLE)child->process, &code);
            CloseHandle((HANDLE)child->process);
            child->process = NULL;
            child->exited = 1;
            child->exit_code = (int)code;
        }
        return child->exited;
    }
#else
    {
        int status = 0;
        pid_t result;
        if (child->pid <= 0) {
            child->exited = 1;
            child->exit_code = -1;
            return 1;
        }
        result = waitpid((pid_t)child->pid, &status, WNOHANG);
        if (result == 0) {
            return 0;
        }
        child->exited = 1;
        if (WIFEXITED(status)) {
            child->exit_code = WEXITSTATUS(status);
        } else if (WIFSIGNALED(status)) {
            child->exit_code = 128 + WTERMSIG(status);
        } else {
            child->exit_code = -1;
        }
        return 1;
    }
#endif
}

void child_terminate(Child *child)
{
    if (child->exited) {
        return;
    }
#ifdef _WIN32
    if (child->process != NULL) {
        TerminateProcess((HANDLE)child->process, 1);
        CloseHandle((HANDLE)child->process);
        child->process = NULL;
    }
#else
    if (child->pid > 0) {
        kill((pid_t)child->pid, SIGTERM);
    }
#endif
    child->exited = 1;
    child->exit_code = -1;
}
