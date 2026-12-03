/* gateway.h - wire protocol of the sensor gateway.
 *
 * Shared by the C server and every C client. The Rust side describes the same
 * bytes in ports/gateway_proto.rs; corpus/probe/layout_probe.c prints the
 * layout so the two can be compared on the target.
 */
#ifndef GATEWAY_H
#define GATEWAY_H

#include <stdint.h>
#include <sys/neutrino.h>

#define GW_NAME         "sensor_gateway"   /* name_attach / name_open */
#define GW_MAX_SENSORS  16
#define GW_MAX_WAITERS  4
#define GW_MAX_BULK     512                /* values in one GW_BULK message */
#define GW_TICK_MS      100                /* period of the timeout timer */

/* Message types. 0x100..0x1FF belong to QNX I/O messages (_IO_BASE.._IO_MAX). */
#define GW_SET          0x201   /* store one value                  -> gw_value (previous)  */
#define GW_GET          0x202   /* read the latest value            -> gw_value             */
#define GW_WAIT         0x203   /* block until the next GW_SET      -> gw_value, or timeout */
#define GW_BULK         0x204   /* store a burst of values          -> gw_bulk_reply        */
#define GW_STATS        0x205   /* counters                         -> gw_stats             */
#define GW_PRIO         0x206   /* priorities seen by the handler   -> gw_prio              */
#define GW_CALIBRATE    0x207   /* not supported on this build      -> ENOTSUP              */
#define GW_QUIT         0x208   /* stop the server                  -> empty reply          */

/* Pulses. */
#define GW_PULSE_RESET  (_PULSE_CODE_MINAVAIL + 1)   /* from a client; value = sensor */
#define GW_PULSE_TICK   (_PULSE_CODE_MINAVAIL + 2)   /* from the server's own timer   */

struct gw_hdr {
    uint16_t type;
    uint16_t flags;
    uint32_t sensor;
};

struct gw_set {
    struct gw_hdr hdr;
    int32_t value;
};

struct gw_wait {
    struct gw_hdr hdr;
    uint32_t ticks;             /* give up after this many ticks; 0 = wait for ever */
};

struct gw_bulk {
    struct gw_hdr hdr;
    uint32_t count;             /* followed by count int32_t values */
};

struct gw_value {
    int32_t value;
    uint32_t seq;               /* number of values stored for this sensor so far */
};

struct gw_bulk_reply {
    uint32_t stored;
    int32_t last;
    int64_t sum;
};

struct gw_stats {
    uint32_t sets;
    uint32_t gets;
    uint32_t waits;
    uint32_t bulk_values;
    uint32_t resets;
    uint32_t waiting;           /* clients blocked in GW_WAIT right now */
    int32_t min;
    int32_t max;
};

struct gw_prio {
    int32_t sender;             /* _msg_info.priority of the request            */
    int32_t running;            /* priority the handler thread is running at    */
};

#endif
