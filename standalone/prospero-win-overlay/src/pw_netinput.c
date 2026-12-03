/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include "pw_netinput.h"
#include "../include/prospero_win.h"
#include <string.h>

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static void put32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

int pw_netinput_parse(const uint8_t *bytes, size_t length, PwNetInputPacket *out)
{
    if (!bytes || !out) return PW_ERR_PRECONDITION;
    if (length < PW_NETINPUT_PACKET) return PW_ERR_TRUNCATED;
    if (memcmp(bytes, "TXIN", 4)) return PW_ERR_MALFORMED;
    if (bytes[4] != PW_NETINPUT_VERSION) return PW_ERR_UNSUPPORTED;
    memset(out, 0, sizeof(*out));
    out->flags = bytes[5];
    out->session = get32(bytes + 8);
    out->sequence = get32(bytes + 12);
    memcpy(out->keys, bytes + 16, sizeof(out->keys));
    out->buttons = bytes[48] & 7u;
    out->motion_x = get32(bytes + 52);
    out->motion_y = get32(bytes + 56);
    out->wheel = get32(bytes + 60);
    return PW_OK;
}

size_t pw_netinput_write(const PwNetInputPacket *packet, uint8_t out[PW_NETINPUT_PACKET])
{
    memset(out, 0, PW_NETINPUT_PACKET);
    memcpy(out, "TXIN", 4);
    out[4] = PW_NETINPUT_VERSION;
    out[5] = packet->flags;
    put32(out + 8, packet->session);
    put32(out + 12, packet->sequence);
    memcpy(out + 16, packet->keys, sizeof(packet->keys));
    out[48] = packet->buttons & 7u;
    put32(out + 52, packet->motion_x);
    put32(out + 56, packet->motion_y);
    put32(out + 60, packet->wheel);
    return PW_NETINPUT_PACKET;
}

int pw_netinput_private_address(uint32_t a)
{
    return (a >> 24) == 10 || (a >> 20) == 0xac1 || (a >> 16) == 0xc0a8 || (a >> 16) == 0xa9fe;
}

void pw_netinput_init(PwNetInput *input)
{
    if (input) memset(input, 0, sizeof(*input));
}

static int held(const uint8_t *keys, unsigned vk) { return keys[vk >> 3] >> (vk & 7) & 1u; }
static void hold(uint8_t *keys, unsigned vk) { keys[vk >> 3] |= (uint8_t)(1u << (vk & 7)); }

/* The keys a game sees: left and right Shift, Ctrl and Alt as the generic
 * key, and no mouse-button keys (the buttons come on their own). */
static void fold(const uint8_t *raw, uint8_t *out)
{
    static const uint8_t sided[6][2] = {
        { 0xa0, 0x10 }, { 0xa1, 0x10 }, { 0xa2, 0x11 }, { 0xa3, 0x11 }, { 0xa4, 0x12 }, { 0xa5, 0x12 },
    };

    memcpy(out, raw, 32);
    for (size_t i = 0; i < 6; i++) {
        if (held(raw, sided[i][0])) hold(out, sided[i][1]);
        out[sided[i][0] >> 3] &= (uint8_t)~(1u << (sided[i][0] & 7));
    }
    out[0] &= (uint8_t)~0x77u;   /* 0 none, 1 2 4 5 6 mouse buttons; 3 VK_CANCEL stays */
    out[0xff >> 3] &= 0x7fu;     /* 0xff: no key */
}

static void put(PwNetInputPoll *poll, uint8_t kind, uint8_t down, uint16_t code)
{
    if (poll->count < PW_NETINPUT_EVENTS) poll->events[poll->count++] = (PwHidEvent){ kind, down, code };
}

/* From the delivered state to keys and buttons, releases first. */
static void change(PwNetInput *input, const uint8_t *keys, uint8_t buttons, PwNetInputPoll *poll)
{
    for (unsigned vk = 0; vk < 256; vk++)
        if (held(input->keys, vk) && !held(keys, vk)) put(poll, PW_HID_EVENT_KEY, 0, (uint16_t)vk);
    for (uint16_t b = 0; b < 3; b++)
        if ((input->buttons >> b & 1u) && !(buttons >> b & 1u)) put(poll, PW_HID_EVENT_BUTTON, 0, b);
    for (unsigned vk = 0; vk < 256; vk++)
        if (!held(input->keys, vk) && held(keys, vk)) put(poll, PW_HID_EVENT_KEY, 1, (uint16_t)vk);
    for (uint16_t b = 0; b < 3; b++)
        if (!(input->buttons >> b & 1u) && (buttons >> b & 1u)) put(poll, PW_HID_EVENT_BUTTON, 1, b);
    memcpy(input->keys, keys, sizeof(input->keys));
    input->buttons = buttons;
}

static void release_all(PwNetInput *input, PwNetInputPoll *poll)
{
    static const uint8_t none[32];
    input->capturing = 0;
    change(input, none, 0, poll);
}

static int32_t motion(uint32_t now, uint32_t before)
{
    int32_t d = (int32_t)(now - before);
    if (d > PW_NETINPUT_MAX_MOTION) return PW_NETINPUT_MAX_MOTION;
    if (d < -PW_NETINPUT_MAX_MOTION) return -PW_NETINPUT_MAX_MOTION;
    return d;
}

int pw_netinput_receive(PwNetInput *input, const uint8_t *bytes, size_t length, uint32_t address,
                        uint16_t port, uint64_t now_ns, PwNetInputPoll *poll)
{
    PwNetInputPacket packet;
    uint8_t keys[32];
    int fresh;

    if (!input || !poll) return PW_ERR_PRECONDITION;
    if (PW_NETINPUT_EVENTS - poll->count < PW_NETINPUT_PACKET_EVENTS) return PW_ERR_LIMIT;
    if (pw_netinput_parse(bytes, length, &packet) != PW_OK || !pw_netinput_private_address(address)) {
        input->refused++;
        return PW_ERR_UNSUPPORTED;
    }
    /* A new sender: the first one, one whose sender went silent, or the
     * same computer started again (another session or port). */
    fresh = !input->linked || now_ns - input->last_ns >= PW_NETINPUT_TIMEOUT_NS ||
            (address == input->address && (packet.session != input->session || port != input->port));
    if (!fresh && (address != input->address || port != input->port)) {
        input->refused++;
        return PW_ERR_STATE;
    }
    if (fresh) {
        release_all(input, poll);
        input->linked = 1;
        input->address = address;
        input->port = port;
        input->session = packet.session;
        input->links++;
    } else {
        if ((int32_t)(packet.sequence - input->sequence) <= 0) {   /* late or repeated */
            input->refused++;
            return PW_ERR_STATE;
        }
        if (packet.flags & PW_NETINPUT_CAPTURING) {
            poll->dx += motion(packet.motion_x, input->motion_x);
            poll->dy += motion(packet.motion_y, input->motion_y);
            poll->wheel += motion(packet.wheel, input->wheel);
        }
    }
    input->sequence = packet.sequence;
    input->motion_x = packet.motion_x;
    input->motion_y = packet.motion_y;
    input->wheel = packet.wheel;
    input->last_ns = now_ns;
    input->released = 0;
    input->packets++;
    if (packet.flags & PW_NETINPUT_CAPTURING) {
        input->capturing = 1;
        fold(packet.keys, keys);
        change(input, keys, packet.buttons, poll);
    } else {
        release_all(input, poll);
    }
    return PW_OK;
}

void pw_netinput_set(PwNetInput *input, const uint8_t raw_keys[32], uint8_t buttons, PwNetInputPoll *poll)
{
    uint8_t keys[32];

    if (!input || !raw_keys || !poll) return;
    fold(raw_keys, keys);
    change(input, keys, buttons & 7u, poll);
}

void pw_netinput_release(PwNetInput *input, PwNetInputPoll *poll)
{
    if (input && poll) release_all(input, poll);
}

void pw_netinput_tick(PwNetInput *input, uint64_t now_ns, PwNetInputPoll *poll)
{
    if (!input || !poll || !input->linked || input->released) return;
    if (now_ns - input->last_ns < PW_NETINPUT_TIMEOUT_NS) return;
    if (PW_NETINPUT_EVENTS - poll->count < PW_NETINPUT_PACKET_EVENTS) return;   /* next poll */
    release_all(input, poll);
    input->released = 1;
    input->timeouts++;
}
