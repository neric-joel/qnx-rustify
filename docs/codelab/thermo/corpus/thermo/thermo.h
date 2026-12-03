/* thermo.h - wire protocol of the thermostat server.
 *
 * Shared by the C server and the C client. The Rust port describes the same
 * bytes with wire_struct! and takes its numbers from the asserts below.
 */
#ifndef THERMO_H
#define THERMO_H

#include <stddef.h>
#include <stdint.h>

#define TH_NAME   "thermo"      /* name_attach / name_open */
#define TH_ZONES  4

/* Message types. 0x100..0x1FF belong to QNX I/O messages, so start above them. */
#define TH_SET   0x301          /* store a reading     -> th_reading (the previous one) */
#define TH_GET   0x302          /* read the latest one -> th_reading, or ENOENT         */
#define TH_QUIT  0x303          /* stop the server     -> empty reply                   */

struct th_request {
    uint16_t type;
    uint16_t zone;
    int32_t  value;             /* tenths of a degree; used by TH_SET only */
};

struct th_reading {
    int32_t  value;
    uint32_t count;             /* readings stored for this zone so far */
};

/* The layout a client and a server have to agree on, checked by the compiler. */
_Static_assert(sizeof(struct th_request) == 8, "th_request size");
_Static_assert(offsetof(struct th_request, zone) == 2, "th_request.zone");
_Static_assert(offsetof(struct th_request, value) == 4, "th_request.value");
_Static_assert(sizeof(struct th_reading) == 8, "th_reading size");
_Static_assert(offsetof(struct th_reading, count) == 4, "th_reading.count");

#endif
