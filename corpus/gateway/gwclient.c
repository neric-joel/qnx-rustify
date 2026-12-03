/* gwclient.c - test client for the sensor gateway.
 *
 * Reads a vector file (one command per line), sends each command to the
 * gateway with MsgSend or MsgSendPulse and prints one transcript line per
 * message: the request, then the reply fields or the errno name. The checker
 * runs the same vectors against the C server and the Rust server and compares
 * the transcripts. This client is never modified or rebuilt in between.
 *
 * Commands:
 *   set S V | get S | wait S TICKS | bulk S COUNT [DECLARED] | stats | prio
 *   calibrate S | raw TYPE BYTES | pulse S | quit
 *   bg wait S TICKS   run the wait on a thread; its line is printed by "join"
 *   join              wait for every background command
 *   sleep MS
 */
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#include "gateway.h"

#define MAX_BG 16

struct bg {
    pthread_t thread;
    int index;
    uint32_t sensor, ticks;
    char result[96];
};

static int coid;
static int line_no;
static struct bg bgs[MAX_BG];
static int nbg;

static const char *errname(int e)
{
    switch (e) {
    case EPERM: return "EPERM";
    case ENOENT: return "ENOENT";
    case ESRCH: return "ESRCH";
    case EINTR: return "EINTR";
    case EIO: return "EIO";
    case E2BIG: return "E2BIG";
    case EBADF: return "EBADF";
    case ENOMEM: return "ENOMEM";
    case EFAULT: return "EFAULT";
    case EINVAL: return "EINVAL";
    case ENOTSUP: return "ENOTSUP";
    case ENOSYS: return "ENOSYS";
    case EMSGSIZE: return "EMSGSIZE";
    case ETIMEDOUT: return "ETIMEDOUT";
    default: return "E?";
    }
}

static void failed(char *out, size_t size)
{
    snprintf(out, size, "error %s", errname(errno));
}

static void do_wait(uint32_t sensor, uint32_t ticks, char *out, size_t size)
{
    struct gw_wait m = { { GW_WAIT, 0, sensor }, ticks };
    struct gw_value r = { -1, 0 };

    if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) failed(out, size);
    else snprintf(out, size, "ok value=%d seq=%u", r.value, r.seq);
}

static void *bg_main(void *arg)
{
    struct bg *b = arg;

    do_wait(b->sensor, b->ticks, b->result, sizeof b->result);
    return NULL;
}

int main(int argc, char **argv)
{
    char line[160], cmd[16], sub[16], out[160];
    FILE *f;

    if (argc < 2 || (f = fopen(argv[1], "r")) == NULL) {
        printf("usage: gwclient <vector file>\n");
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    coid = name_open(GW_NAME, 0);
    if (coid == -1) {
        printf("name_open(%s) failed: %s\n", GW_NAME, errname(errno));
        return 1;
    }

    while (fgets(line, sizeof line, f) != NULL) {
        long a = 0, b = 0, c = -1;

        cmd[0] = sub[0] = '\0';
        if (line[0] == '#' || sscanf(line, "%15s", cmd) != 1) continue;

        if (strcmp(cmd, "sleep") == 0) {
            sscanf(line, "%*s %ld", &a);
            usleep(a * 1000);
            continue;
        }
        if (strcmp(cmd, "join") == 0) {
            int i;

            for (i = 0; i < nbg; i++) {
                pthread_join(bgs[i].thread, NULL);
                printf("%02d wait sensor=%u ticks=%u (background) -> %s\n",
                       bgs[i].index, bgs[i].sensor, bgs[i].ticks, bgs[i].result);
            }
            nbg = 0;
            continue;
        }
        if (strcmp(cmd, "bg") == 0) {
            if (sscanf(line, "%*s %15s %ld %ld", sub, &a, &b) == 3 && strcmp(sub, "wait") == 0 && nbg < MAX_BG) {
                bgs[nbg].index = ++line_no;
                bgs[nbg].sensor = a;
                bgs[nbg].ticks = b;
                pthread_create(&bgs[nbg].thread, NULL, bg_main, &bgs[nbg]);
                nbg++;
            }
            continue;
        }

        line_no++;
        if (strcmp(cmd, "set") == 0) {
            sscanf(line, "%*s %ld %ld", &a, &b);
            struct gw_set m = { { GW_SET, 0, a }, b };
            struct gw_value r = { -1, 0 };

            if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok previous=%d seq=%u", r.value, r.seq);
            printf("%02d set sensor=%ld value=%ld -> %s\n", line_no, a, b, out);
        } else if (strcmp(cmd, "get") == 0) {
            sscanf(line, "%*s %ld", &a);
            struct gw_hdr m = { GW_GET, 0, a };
            struct gw_value r = { -1, 0 };

            if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok value=%d seq=%u", r.value, r.seq);
            printf("%02d get sensor=%ld -> %s\n", line_no, a, out);
        } else if (strcmp(cmd, "wait") == 0) {
            sscanf(line, "%*s %ld %ld", &a, &b);
            do_wait(a, b, out, sizeof out);
            printf("%02d wait sensor=%ld ticks=%ld -> %s\n", line_no, a, b, out);
        } else if (strcmp(cmd, "bulk") == 0) {
            int n = sscanf(line, "%*s %ld %ld %ld", &a, &b, &c);
            size_t size = sizeof(struct gw_bulk) + (size_t)b * sizeof(int32_t);
            struct gw_bulk *m = calloc(1, size);
            struct gw_bulk_reply r = { 0, 0, 0 };
            int32_t *vals = (int32_t *)(m + 1);
            long i;

            m->hdr.type = GW_BULK;
            m->hdr.sensor = a;
            m->count = (n == 3) ? c : b;        /* DECLARED may differ from what is sent */
            for (i = 0; i < b; i++) vals[i] = (int32_t)((i * 37 + a * 11) % 1000) - 300;
            if (MsgSend(coid, m, size, &r, sizeof r) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok stored=%u last=%d sum=%lld", r.stored, r.last, (long long)r.sum);
            printf("%02d bulk sensor=%ld sent=%ld declared=%u -> %s\n", line_no, a, b, m->count, out);
            free(m);
        } else if (strcmp(cmd, "stats") == 0) {
            struct gw_hdr m = { GW_STATS, 0, 0 };
            struct gw_stats r;

            memset(&r, 0, sizeof r);
            if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok sets=%u gets=%u waits=%u bulk_values=%u resets=%u waiting=%u min=%d max=%d",
                          r.sets, r.gets, r.waits, r.bulk_values, r.resets, r.waiting, r.min, r.max);
            printf("%02d stats -> %s\n", line_no, out);
        } else if (strcmp(cmd, "prio") == 0) {
            struct gw_hdr m = { GW_PRIO, 0, 0 };
            struct gw_prio r = { -1, -1 };

            if (MsgSend(coid, &m, sizeof m, &r, sizeof r) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok sender=%d running=%d", r.sender, r.running);
            printf("%02d prio -> %s\n", line_no, out);
        } else if (strcmp(cmd, "calibrate") == 0) {
            sscanf(line, "%*s %ld", &a);
            struct gw_hdr m = { GW_CALIBRATE, 0, a };

            if (MsgSend(coid, &m, sizeof m, NULL, 0) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok");
            printf("%02d calibrate sensor=%ld -> %s\n", line_no, a, out);
        } else if (strcmp(cmd, "raw") == 0) {
            sscanf(line, "%*s %li %ld", &a, &b);
            unsigned char m[64];

            memset(m, 0, sizeof m);
            if (b < 0 || b > (long)sizeof m) b = sizeof m;
            m[0] = a & 0xff;
            m[1] = (a >> 8) & 0xff;
            if (MsgSend(coid, m, b, NULL, 0) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok");
            printf("%02d raw type=0x%lx bytes=%ld -> %s\n", line_no, a, b, out);
        } else if (strcmp(cmd, "pulse") == 0) {
            sscanf(line, "%*s %ld", &a);
            if (MsgSendPulse(coid, -1, GW_PULSE_RESET, a) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "sent");
            printf("%02d pulse reset sensor=%ld -> %s\n", line_no, a, out);
        } else if (strcmp(cmd, "quit") == 0) {
            struct gw_hdr m = { GW_QUIT, 0, 0 };

            if (MsgSend(coid, &m, sizeof m, NULL, 0) == -1) failed(out, sizeof out);
            else snprintf(out, sizeof out, "ok");
            printf("%02d quit -> %s\n", line_no, out);
        } else {
            printf("%02d unknown command: %s\n", line_no, cmd);
        }
    }
    fclose(f);
    name_close(coid);
    return 0;
}
