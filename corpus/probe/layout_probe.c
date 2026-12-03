/* layout_probe.c - prints the size and field offsets of every struct that
 * crosses the C / Rust boundary, as the C compiler sees them.
 *
 * ports/probe.rs prints the same lines from the Rust declarations. The
 * checker runs both on the target and requires the outputs to be identical.
 */
#include <stddef.h>
#include <stdio.h>
#include <time.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>
#include <sys/siginfo.h>

#include "../gateway/gateway.h"

#define SIZE(name, type)            printf("%s size=%zu\n", name, sizeof(type))
#define OFFSET(name, type, f)       printf("%s.%s offset=%zu\n", name, #f, offsetof(type, f))
#define FIELD(name, type, label, f) printf("%s.%s offset=%zu size=%zu\n", name, label, offsetof(type, f), sizeof(((type *)0)->f))

int main(void)
{
    /* Kernel structs declared by hand in qnx-ipc/src/sys.rs. */
    SIZE("rcvid_t", rcvid_t);
    printf("_msg_info size=%zu align=%zu\n", sizeof(struct _msg_info), _Alignof(struct _msg_info));
    OFFSET("_msg_info", struct _msg_info, nd);
    OFFSET("_msg_info", struct _msg_info, srcnd);
    OFFSET("_msg_info", struct _msg_info, pid);
    OFFSET("_msg_info", struct _msg_info, tid);
    OFFSET("_msg_info", struct _msg_info, chid);
    OFFSET("_msg_info", struct _msg_info, scoid);
    OFFSET("_msg_info", struct _msg_info, coid);
    OFFSET("_msg_info", struct _msg_info, priority);
    OFFSET("_msg_info", struct _msg_info, flags);
    OFFSET("_msg_info", struct _msg_info, msglen);
    OFFSET("_msg_info", struct _msg_info, srcmsglen);
    OFFSET("_msg_info", struct _msg_info, dstmsglen);
    OFFSET("_msg_info", struct _msg_info, type_id);
    SIZE("_pulse", struct _pulse);
    OFFSET("_pulse", struct _pulse, code);
    OFFSET("_pulse", struct _pulse, value);
    OFFSET("_pulse", struct _pulse, scoid);
    SIZE("sigevent", struct sigevent);
    OFFSET("sigevent", struct sigevent, sigev_notify);
    OFFSET("sigevent", struct sigevent, sigev_coid);
    OFFSET("sigevent", struct sigevent, sigev_value);
    OFFSET("sigevent", struct sigevent, sigev_code);
    OFFSET("sigevent", struct sigevent, sigev_priority);
    OFFSET("name_attach_t", name_attach_t, chid);
    SIZE("itimerspec", struct itimerspec);

    /* Gateway messages described in ports/gateway_proto.rs. */
    SIZE("Header", struct gw_hdr);
    FIELD("Header", struct gw_hdr, "msg_type", type);
    FIELD("Header", struct gw_hdr, "flags", flags);
    FIELD("Header", struct gw_hdr, "sensor", sensor);
    SIZE("SetRequest", struct gw_set);
    FIELD("SetRequest", struct gw_set, "msg_type", hdr.type);
    FIELD("SetRequest", struct gw_set, "flags", hdr.flags);
    FIELD("SetRequest", struct gw_set, "sensor", hdr.sensor);
    FIELD("SetRequest", struct gw_set, "value", value);
    SIZE("WaitRequest", struct gw_wait);
    FIELD("WaitRequest", struct gw_wait, "msg_type", hdr.type);
    FIELD("WaitRequest", struct gw_wait, "flags", hdr.flags);
    FIELD("WaitRequest", struct gw_wait, "sensor", hdr.sensor);
    FIELD("WaitRequest", struct gw_wait, "ticks", ticks);
    SIZE("BulkRequest", struct gw_bulk);
    FIELD("BulkRequest", struct gw_bulk, "msg_type", hdr.type);
    FIELD("BulkRequest", struct gw_bulk, "flags", hdr.flags);
    FIELD("BulkRequest", struct gw_bulk, "sensor", hdr.sensor);
    FIELD("BulkRequest", struct gw_bulk, "count", count);
    SIZE("Value", struct gw_value);
    FIELD("Value", struct gw_value, "value", value);
    FIELD("Value", struct gw_value, "seq", seq);
    SIZE("BulkReply", struct gw_bulk_reply);
    FIELD("BulkReply", struct gw_bulk_reply, "stored", stored);
    FIELD("BulkReply", struct gw_bulk_reply, "last", last);
    FIELD("BulkReply", struct gw_bulk_reply, "sum", sum);
    SIZE("Stats", struct gw_stats);
    FIELD("Stats", struct gw_stats, "sets", sets);
    FIELD("Stats", struct gw_stats, "gets", gets);
    FIELD("Stats", struct gw_stats, "waits", waits);
    FIELD("Stats", struct gw_stats, "bulk_values", bulk_values);
    FIELD("Stats", struct gw_stats, "resets", resets);
    FIELD("Stats", struct gw_stats, "waiting", waiting);
    FIELD("Stats", struct gw_stats, "min", min);
    FIELD("Stats", struct gw_stats, "max", max);
    SIZE("Priority", struct gw_prio);
    FIELD("Priority", struct gw_prio, "sender", sender);
    FIELD("Priority", struct gw_prio, "running", running);
    return 0;
}
