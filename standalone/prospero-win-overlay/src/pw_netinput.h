/* SPDX-License-Identifier: LGPL-2.1-or-later */
#ifndef PW_NETINPUT_H
#define PW_NETINPUT_H
/*
 * A PC's keyboard and mouse over the local network, as Wine input: a
 * sender on Windows (TrinityXSX's tools/netinput-sender) sends one UDP
 * datagram per change and a heartbeat while it captures, and each carries
 * its whole state, so a lost datagram is mended by the next one and
 * nothing stays held:
 *
 *   offset  size  field (little-endian)
 *        0     4  magic "TXIN"
 *        4     1  version (1)
 *        5     1  flags: bit 0 capturing (0: everything is released)
 *        6     2  reserved, 0
 *        8     4  session: random per sender start
 *       12     4  sequence: +1 per datagram
 *       16    32  held Windows virtual keys, bit (vk & 7) of byte vk >> 3
 *       48     1  held mouse buttons: bit 0 left, 1 right, 2 middle
 *       49     3  reserved, 0
 *       52     4  mouse motion x, total since the session began (wraps)
 *       56     4  mouse motion y, total (down positive)
 *       60     4  wheel detents, total (up positive)
 *
 * Motion is sent as totals, so motion in a lost datagram still arrives
 * with the next one. The receiver follows one sender at a time, from a
 * private (LAN) address only; another may take over once the first has
 * been silent for PW_NETINPUT_TIMEOUT_NS, which also releases whatever
 * the first held. The left and right Shift, Ctrl and Alt keys become the
 * generic ones, as the USB keyboard's do (src/pw_hid.c).
 */
#include "pw_hid.h"
#include <stddef.h>
#include <stdint.h>

enum {
    PW_NETINPUT_PORT = 9396,
    PW_NETINPUT_PACKET = 64,
    PW_NETINPUT_VERSION = 1,
    PW_NETINPUT_CAPTURING = 1u,
    /* The changes one datagram can make: every key and button. */
    PW_NETINPUT_PACKET_EVENTS = 256 + 3,
    PW_NETINPUT_EVENTS = 2 * PW_NETINPUT_PACKET_EVENTS,
    PW_NETINPUT_MAX_MOTION = 32767,       /* per datagram, either axis */
};
#define PW_NETINPUT_TIMEOUT_NS 500000000ull

typedef struct PwNetInputPacket {
    uint8_t flags;
    uint32_t session, sequence;
    uint8_t keys[32];
    uint8_t buttons;
    uint32_t motion_x, motion_y, wheel;
} PwNetInputPacket;

typedef struct PwNetInput {
    int linked;                 /* a sender was accepted */
    int released;               /* its timeout already released everything */
    int capturing;              /* the newest packet had PW_NETINPUT_CAPTURING */
    uint32_t address;           /* IPv4, host order */
    uint16_t port;
    uint32_t session, sequence;
    uint64_t last_ns;           /* its newest accepted datagram */
    uint8_t keys[32];           /* as delivered: folded, no mouse keys */
    uint8_t buttons;
    uint32_t motion_x, motion_y, wheel;
    uint64_t packets, refused, links, timeouts;
} PwNetInput;

/* What the datagrams of one poll changed. */
typedef struct PwNetInputPoll {
    int32_t dx, dy, wheel;
    size_t count;
    PwHidEvent events[PW_NETINPUT_EVENTS];
} PwNetInputPoll;

/* Reads one datagram: PW_OK, PW_ERR_TRUNCATED (short), PW_ERR_MALFORMED
 * (not TXIN) or PW_ERR_UNSUPPORTED (another version). */
int pw_netinput_parse(const uint8_t *bytes, size_t length, PwNetInputPacket *out);
/* Writes one (for the sender's tests and tools); returns PW_NETINPUT_PACKET. */
size_t pw_netinput_write(const PwNetInputPacket *packet, uint8_t out[PW_NETINPUT_PACKET]);

/* 10/8, 172.16/12, 192.168/16 and 169.254/16 (host order). */
int pw_netinput_private_address(uint32_t address);

void pw_netinput_init(PwNetInput *input);
/* One datagram from address:port at now_ns: its changes are added to poll.
 * PW_OK when it was accepted; PW_ERR_LIMIT when poll has no room for a
 * whole datagram's changes (nothing is read then); otherwise it is
 * refused and counted. */
int pw_netinput_receive(PwNetInput *input, const uint8_t *bytes, size_t length, uint32_t address,
                        uint16_t port, uint64_t now_ns, PwNetInputPoll *poll);
/* Once per poll: a sender silent for PW_NETINPUT_TIMEOUT_NS has all it
 * held released. */
void pw_netinput_tick(PwNetInput *input, uint64_t now_ns, PwNetInputPoll *poll);
/* Another source's whole state (src/pw_webinput.c): raw held virtual keys
 * and buttons, folded and compared with what was delivered, releases first. */
void pw_netinput_set(PwNetInput *input, const uint8_t raw_keys[32], uint8_t buttons, PwNetInputPoll *poll);
/* Releases whatever is held, as when the source goes away. */
void pw_netinput_release(PwNetInput *input, PwNetInputPoll *poll);
#endif
