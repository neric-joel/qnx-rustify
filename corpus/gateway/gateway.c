/* gateway.c - sensor gateway: a QNX message-passing server in C.
 *
 * Clients find it with name_open("sensor_gateway") and talk to it with
 * MsgSend. It keeps the latest value of each sensor, lets clients block until
 * a sensor changes (deferred replies with a timeout driven by a timer pulse),
 * accepts bursts of values that are longer than its receive buffer (MsgRead),
 * and handles the unblock and disconnect pulses that name_attach turns on.
 *
 * This is the "before" program of the QNX Rustify corpus. It is written the
 * way such services usually are, and it contains one seeded fault of the kind
 * a migration is meant to surface: see the GW_WAIT handler.
 */
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>
#include <sys/siginfo.h>

#include "gateway.h"

typedef union {
    uint16_t type;
    struct gw_hdr hdr;
    struct gw_set set;
    struct gw_wait wait;
    struct gw_bulk bulk;
    struct _pulse pulse;
} gw_msg_t;

struct waiter {
    int used;
    rcvid_t rcvid;
    int scoid;
    uint32_t sensor;
    uint32_t ticks;             /* 0 = no timeout */
};

static int32_t value[GW_MAX_SENSORS];
static uint32_t seq[GW_MAX_SENSORS];
static int have[GW_MAX_SENSORS];
static struct waiter waiters[GW_MAX_WAITERS];
static struct gw_stats stats;

static void store(uint32_t sensor, int32_t v)
{
    value[sensor] = v;
    seq[sensor]++;
    have[sensor] = 1;
    if (stats.sets + stats.bulk_values == 0 || v < stats.min) stats.min = v;
    if (stats.sets + stats.bulk_values == 0 || v > stats.max) stats.max = v;
}

/* Answer every client that is waiting for this sensor. */
static void wake(uint32_t sensor)
{
    struct gw_value reply;
    int i;

    for (i = 0; i < GW_MAX_WAITERS; i++) {
        if (waiters[i].used && waiters[i].sensor == sensor) {
            reply.value = value[sensor];
            reply.seq = seq[sensor];
            MsgReply(waiters[i].rcvid, EOK, &reply, sizeof reply);
            waiters[i].used = 0;
            stats.waiting--;
        }
    }
}

static void tick(void)
{
    int i;

    for (i = 0; i < GW_MAX_WAITERS; i++) {
        if (waiters[i].used && waiters[i].ticks > 0 && --waiters[i].ticks == 0) {
            MsgError(waiters[i].rcvid, ETIMEDOUT);
            waiters[i].used = 0;
            stats.waiting--;
            printf("gateway: wait on sensor %u timed out\n", waiters[i].sensor);
        }
    }
}

static void handle_pulse(const struct _pulse *p)
{
    int i;

    switch (p->code) {
    case GW_PULSE_TICK:
        tick();
        break;
    case GW_PULSE_RESET:
        if ((uint32_t)p->value.sival_int < GW_MAX_SENSORS) {
            value[p->value.sival_int] = 0;
            have[p->value.sival_int] = 0;
            stats.resets++;
            printf("gateway: reset sensor %d\n", p->value.sival_int);
        }
        break;
    case _PULSE_CODE_UNBLOCK:
        /* A blocked client was signalled or killed. The kernel keeps it
         * blocked until we answer, so give its rcvid back. */
        for (i = 0; i < GW_MAX_WAITERS; i++) {
            if (waiters[i].used && waiters[i].rcvid == p->value.sival_long) {
                MsgError(waiters[i].rcvid, EINTR);
                waiters[i].used = 0;
                stats.waiting--;
                printf("gateway: unblocked a waiter on sensor %u\n", waiters[i].sensor);
            }
        }
        break;
    case _PULSE_CODE_DISCONNECT:
        for (i = 0; i < GW_MAX_WAITERS; i++) {
            if (waiters[i].used && waiters[i].scoid == p->scoid) {
                waiters[i].used = 0;
                stats.waiting--;
            }
        }
        ConnectDetach(p->scoid);
        break;
    default:
        break;
    }
}

static int start_tick_timer(int chid)
{
    struct sigevent ev;
    struct itimerspec it;
    timer_t id;
    int coid;

    coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) return -1;
    SIGEV_PULSE_INIT(&ev, coid, SIGEV_PULSE_PRIO_INHERIT, GW_PULSE_TICK, 0);
    if (timer_create(CLOCK_MONOTONIC, &ev, &id) == -1) return -1;
    it.it_value.tv_sec = 0;
    it.it_value.tv_nsec = GW_TICK_MS * 1000000L;
    it.it_interval = it.it_value;
    return timer_settime(id, 0, &it, NULL);
}

int main(void)
{
    name_attach_t *att;
    struct _msg_info info;
    struct sched_param sp;
    gw_msg_t msg;
    rcvid_t rcvid;
    int policy, i, running = 1;

    setvbuf(stdout, NULL, _IOLBF, 0);
    att = name_attach(NULL, GW_NAME, 0);
    if (att == NULL) {
        printf("gateway: name_attach failed: %s\n", strerror(errno));
        return 1;
    }
    if (start_tick_timer(att->chid) == -1) {
        printf("gateway: timer failed: %s\n", strerror(errno));
        return 1;
    }
    printf("gateway: ready\n");

    while (running) {
        rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            printf("gateway: MsgReceive failed: %s\n", strerror(errno));
            break;
        }
        if (rcvid == 0) {
            handle_pulse(&msg.pulse);
            continue;
        }
        if (msg.type == _IO_CONNECT) {          /* sent by name_open on some setups */
            MsgReply(rcvid, EOK, NULL, 0);
            continue;
        }
        if (msg.type >= _IO_BASE && msg.type <= _IO_MAX) {
            MsgError(rcvid, ENOSYS);
            continue;
        }
        if (info.msglen < (ssize_t)sizeof msg.hdr) {
            MsgError(rcvid, EINVAL);
            continue;
        }

        switch (msg.type) {
        case GW_SET: {
            struct gw_value reply;

            if (info.msglen < (ssize_t)sizeof msg.set || msg.hdr.sensor >= GW_MAX_SENSORS) {
                MsgError(rcvid, EINVAL);
                break;
            }
            reply.value = have[msg.hdr.sensor] ? value[msg.hdr.sensor] : 0;
            store(msg.hdr.sensor, msg.set.value);
            stats.sets++;
            reply.seq = seq[msg.hdr.sensor];
            MsgReply(rcvid, EOK, &reply, sizeof reply);
            printf("gateway: set sensor %u = %d\n", msg.hdr.sensor, msg.set.value);
            wake(msg.hdr.sensor);
            break;
        }
        case GW_GET: {
            struct gw_value reply;

            if (msg.hdr.sensor >= GW_MAX_SENSORS) {
                MsgError(rcvid, EINVAL);
                break;
            }
            stats.gets++;
            if (!have[msg.hdr.sensor]) {
                MsgError(rcvid, ENOENT);
                break;
            }
            reply.value = value[msg.hdr.sensor];
            reply.seq = seq[msg.hdr.sensor];
            MsgReply(rcvid, EOK, &reply, sizeof reply);
            break;
        }
        case GW_WAIT:
            if (info.msglen < (ssize_t)sizeof msg.wait || msg.hdr.sensor >= GW_MAX_SENSORS) {
                MsgError(rcvid, EINVAL);
                break;
            }
            for (i = 0; i < GW_MAX_WAITERS; i++) {
                if (!waiters[i].used) break;
            }
            if (i == GW_MAX_WAITERS) {
                /* SEEDED FAULT: no MsgReply and no MsgError on this path.
                 * The client stays REPLY-blocked until the server exits. */
                printf("gateway: waiter table full, request dropped\n");
                break;
            }
            waiters[i].used = 1;
            waiters[i].rcvid = rcvid;
            waiters[i].scoid = info.scoid;
            waiters[i].sensor = msg.hdr.sensor;
            waiters[i].ticks = msg.wait.ticks;
            stats.waits++;
            stats.waiting++;
            break;
        case GW_BULK: {
            struct gw_bulk_reply reply;
            int32_t *vals;
            size_t need;
            uint32_t n;

            if (info.msglen < (ssize_t)sizeof msg.bulk || msg.hdr.sensor >= GW_MAX_SENSORS) {
                MsgError(rcvid, EINVAL);
                break;
            }
            if (msg.bulk.count > GW_MAX_BULK) {
                MsgError(rcvid, E2BIG);
                break;
            }
            need = msg.bulk.count * sizeof(int32_t);
            vals = malloc(need ? need : 1);
            if (vals == NULL) {
                MsgError(rcvid, ENOMEM);
                break;
            }
            /* The values did not fit in msg; fetch them from the sender. */
            if (MsgRead(rcvid, vals, need, sizeof msg.bulk) != (ssize_t)need) {
                free(vals);
                MsgError(rcvid, EINVAL);
                break;
            }
            reply.stored = msg.bulk.count;
            reply.last = 0;
            reply.sum = 0;
            for (n = 0; n < msg.bulk.count; n++) {
                store(msg.hdr.sensor, vals[n]);
                stats.bulk_values++;
                reply.sum += vals[n];
                reply.last = vals[n];
            }
            free(vals);
            MsgReply(rcvid, EOK, &reply, sizeof reply);
            printf("gateway: bulk sensor %u, %u values\n", msg.hdr.sensor, reply.stored);
            if (reply.stored > 0) wake(msg.hdr.sensor);
            break;
        }
        case GW_STATS:
            MsgReply(rcvid, EOK, &stats, sizeof stats);
            break;
        case GW_PRIO: {
            struct gw_prio reply;

            pthread_getschedparam(pthread_self(), &policy, &sp);
            reply.sender = info.priority;
            reply.running = sp.sched_curpriority;
            MsgReply(rcvid, EOK, &reply, sizeof reply);
            break;
        }
        case GW_CALIBRATE:
            MsgError(rcvid, ENOTSUP);
            break;
        case GW_QUIT:
            MsgReply(rcvid, EOK, NULL, 0);
            printf("gateway: quit\n");
            running = 0;
            break;
        default:
            MsgError(rcvid, ENOSYS);
            break;
        }
    }

    /* Nobody may be left blocked on a server that is going away. */
    for (i = 0; i < GW_MAX_WAITERS; i++) {
        if (waiters[i].used) MsgError(waiters[i].rcvid, ESRCH);
    }
    name_detach(att, 0);
    return 0;
}
