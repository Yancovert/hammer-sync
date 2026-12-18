#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SHELL_WND_NAME "Worldcraft_ShellMessageWnd"
#define CMD_TIMEOUT_MS 7000
#define LINE_BUF_SIZE 16384

static HWND find_hammer_window(void) {
    return FindWindowA(SHELL_WND_NAME, SHELL_WND_NAME);
}

static int send_hammer_command(HWND hwnd, const char *cmd) {
    COPYDATASTRUCT cds;
    DWORD_PTR result = 0;
    LRESULT ok;

    if (!hwnd) {
        fprintf(stdout, "ERR no_window\n");
        fflush(stdout);
        return 2;
    }

    cds.dwData = 0;
    cds.cbData = (DWORD)(strlen(cmd) + 1);
    cds.lpData = (PVOID)cmd;

    SetLastError(0);
    ok = SendMessageTimeoutA(
        hwnd,
        WM_COPYDATA,
        0,
        (LPARAM)&cds,
        SMTO_ABORTIFHUNG,
        CMD_TIMEOUT_MS,
        &result
    );
    if (!ok) {
        fprintf(stdout, "ERR send_failed %lu\n", (unsigned long)GetLastError());
        fflush(stdout);
        return 3;
    }
    if (!result) {
        fprintf(stdout, "ERR rejected\n");
        fflush(stdout);
        return 4;
    }

    fprintf(stdout, "OK\n");
    fflush(stdout);
    return 0;
}

static void strip_eol(char *s) {
    size_t n = strlen(s);
    while (n > 0 && (s[n - 1] == '\n' || s[n - 1] == '\r')) {
        s[--n] = '\0';
    }
}

int main(int argc, char **argv) {
    HWND hwnd = find_hammer_window();

    if (argc >= 2 && strcmp(argv[1], "--ping") == 0) {
        if (!hwnd) {
            fprintf(stdout, "ERR no_window\n");
            return 2;
        }
        fprintf(stdout, "OK %p\n", (void *)hwnd);
        return 0;
    }

    if (argc >= 3 && strcmp(argv[1], "--cmd") == 0) {
        return send_hammer_command(hwnd, argv[2]);
    }

    char line[LINE_BUF_SIZE];
    int exit_code = 0;
    while (fgets(line, sizeof(line), stdin) != NULL) {
        strip_eol(line);
        if (line[0] == '\0') {
            continue;
        }
        if (strcmp(line, "PING") == 0) {
            hwnd = find_hammer_window();
            if (!hwnd) {
                fprintf(stdout, "ERR no_window\n");
                fflush(stdout);
                return 2;
            }
            fprintf(stdout, "OK %p\n", (void *)hwnd);
            fflush(stdout);
            continue;
        }
        if (strncmp(line, "CMD ", 4) == 0) {
            if (!hwnd) {
                hwnd = find_hammer_window();
            }
            int rc = send_hammer_command(hwnd, line + 4);
            if (rc != 0 && exit_code == 0) {
                exit_code = rc;
            }
            continue;
        }
        fprintf(stdout, "ERR unknown_directive\n");
        fflush(stdout);
        if (exit_code == 0) {
            exit_code = 5;
        }
    }

    return exit_code;
}
