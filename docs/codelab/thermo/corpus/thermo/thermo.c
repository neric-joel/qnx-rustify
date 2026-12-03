/* thermo.c - a small QNX message-passing server: the latest reading per zone.
 *
 * Written for the codelab. It has one deliberate bug, marked SEEDED FAULT.
 */
#include <errno.h>
#include <stdio.h>
#include <sys/dispatch.h>
#include <sys/iomsg.h>
#include <sys/neutrino.h>

#include "thermo.h"

typedef union {
    uint16_t type;
    struct _pulse pulse;
    struct th_request req;
} th_msg_t;

int main(void)
{
    static int32_t value[TH_ZONES];
    static uint32_t count[TH_ZONES];
    name_attach_t *att;
    struct _msg_info info;
    th_msg_t msg;
    rcvid_t rcvid;
    int running = 1;

    setvbuf(stdout, NULL, _IOLBF, 0);
    att = name_attach(NULL, TH_NAME, 0);
    if (att == NULL) {
        printf("thermo: name_attach failed\n");
        return 1;
    }
    printf("thermo: ready\n");

    while (running) {
        rcvid = MsgReceive(att->chid, &msg, sizeof msg, &info);
        if (rcvid == -1) {
            if (errno == EINTR) continue;
            break;
        }
        if (rcvid == 0) {                               /* a pulse */
            if (msg.pulse.code == _PULSE_CODE_DISCONNECT)
                ConnectDetach(msg.pulse.scoid);
            continue;
        }
        if (msg.type == _IO_CONNECT) {                  /* sent by name_open on some setups */
            MsgReply(rcvid, EOK, NULL, 0);
            continue;
        }
        if (msg.type >= _IO_BASE && msg.type <= _IO_MAX) {
            MsgError(rcvid, ENOSYS);
            continue;
        }
        if (info.msglen < (ssize_t)sizeof msg.req) {
            MsgError(rcvid, EINVAL);
            continue;
        }

        switch (msg.type) {
        case TH_SET: {
            struct th_reading previous;

            if (msg.req.zone >= TH_ZONES) {
                MsgError(rcvid, EINVAL);
                break;
            }
            previous.value = value[msg.req.zone];
            previous.count = count[msg.req.zone];
            value[msg.req.zone] = msg.req.value;
            count[msg.req.zone]++;
            MsgReply(rcvid, EOK, &previous, sizeof previous);
            break;
        }
        case TH_GET: {
            struct th_reading reading;

            if (msg.req.zone >= TH_ZONES)
                break;                                  /* SEEDED FAULT: no reply on this path */
            if (count[msg.req.zone] == 0) {
                MsgError(rcvid, ENOENT);
                break;
            }
            reading.value = value[msg.req.zone];
            reading.count = count[msg.req.zone];
            MsgReply(rcvid, EOK, &reading, sizeof reading);
            break;
        }
        case TH_QUIT:
            MsgReply(rcvid, EOK, NULL, 0);
            running = 0;
            break;
        default:
            MsgError(rcvid, ENOSYS);
            break;
        }
    }
    printf("thermo: stopped\n");
    name_detach(att, 0);
    return 0;
}
