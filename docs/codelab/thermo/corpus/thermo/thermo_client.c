/* thermo_client.c - test client for the thermostat server.
 *
 * Reads a command file, sends each command with MsgSend and prints one line
 * per message: the request, then the reply fields or the errno name. The
 * checker runs the same files against the C server and the Rust server and
 * compares what this client printed. The client itself is never changed.
 *
 *   set ZONE VALUE | get ZONE | raw TYPE | quit
 */
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#include "thermo.h"

static const char *errname(int e)
{
    switch (e) {
    case ENOENT: return "ENOENT";
    case EIO: return "EIO";
    case EINVAL: return "EINVAL";
    case ENOSYS: return "ENOSYS";
    default: return "E?";
    }
}

/* Sends one request and describes the answer in `out`. */
static void ask(int coid, uint16_t type, long zone, long value, const char *first, char *out, size_t size)
{
    struct th_request m = { type, (uint16_t)zone, (int32_t)value };
    struct th_reading r = { 0, 0 };

    if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1)
        snprintf(out, size, "error %s", errname(errno));
    else if (first == NULL)
        snprintf(out, size, "ok");
    else
        snprintf(out, size, "ok %s=%d count=%u", first, r.value, r.count);
}

int main(int argc, char **argv)
{
    char line[128], cmd[16], out[96];
    FILE *in;
    int coid, n = 0;

    setvbuf(stdout, NULL, _IOLBF, 0);
    if (argc != 2 || (in = fopen(argv[1], "r")) == NULL) {
        printf("usage: thermo_client <command file>\n");
        return 2;
    }
    coid = name_open(TH_NAME, 0);
    if (coid == -1) {
        printf("name_open(%s) failed: %s\n", TH_NAME, errname(errno));
        return 1;
    }
    while (fgets(line, sizeof line, in)) {
        long a = 0, b = 0;

        if (sscanf(line, "%15s %li %li", cmd, &a, &b) < 1 || cmd[0] == '#') continue;
        n++;
        if (strcmp(cmd, "set") == 0) {
            ask(coid, TH_SET, a, b, "previous", out, sizeof out);
            printf("%02d set zone=%ld value=%ld -> %s\n", n, a, b, out);
        } else if (strcmp(cmd, "get") == 0) {
            ask(coid, TH_GET, a, 0, "value", out, sizeof out);
            printf("%02d get zone=%ld -> %s\n", n, a, out);
        } else if (strcmp(cmd, "raw") == 0) {
            ask(coid, (uint16_t)a, 0, 0, NULL, out, sizeof out);
            printf("%02d raw type=0x%lx -> %s\n", n, a, out);
        } else if (strcmp(cmd, "quit") == 0) {
            ask(coid, TH_QUIT, 0, 0, NULL, out, sizeof out);
            printf("%02d quit -> %s\n", n, out);
        } else {
            printf("%02d unknown command %s\n", n, cmd);
        }
    }
    fclose(in);
    name_close(coid);
    return 0;
}
