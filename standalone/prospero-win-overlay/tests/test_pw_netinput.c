/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include "../src/pw_netinput.h"
#include "../include/prospero_win.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define LAN 0xc0a80105u            /* 192.168.1.5 */
#define LAN2 0xc0a80106u
#define MS 1000000ull

static void key(PwNetInputPacket *p, unsigned vk, int down)
{
    if (down) p->keys[vk >> 3] |= (uint8_t)(1u << (vk & 7));
    else p->keys[vk >> 3] &= (uint8_t)~(1u << (vk & 7));
}

static int deliver(PwNetInput *in, const PwNetInputPacket *p, uint32_t address, uint16_t port, uint64_t now,
                PwNetInputPoll *poll)
{
    uint8_t bytes[PW_NETINPUT_PACKET];
    memset(poll, 0, sizeof(*poll));
    pw_netinput_write(p, bytes);
    return pw_netinput_receive(in, bytes, sizeof(bytes), address, port, now, poll);
}

static void test_parse(void)
{
    PwNetInputPacket p = { 0 }, q;
    uint8_t bytes[PW_NETINPUT_PACKET];

    p.flags = PW_NETINPUT_CAPTURING; p.session = 0x11223344u; p.sequence = 7; p.buttons = 5;
    p.motion_x = (uint32_t)-3; p.motion_y = 9; p.wheel = 2;
    key(&p, 'W', 1);
    assert(pw_netinput_write(&p, bytes) == PW_NETINPUT_PACKET);
    assert(!memcmp(bytes, "TXIN\x01\x01", 6) && bytes[8] == 0x44 && bytes[11] == 0x11);
    assert(pw_netinput_parse(bytes, sizeof(bytes), &q) == PW_OK);
    assert(q.session == p.session && q.sequence == 7 && q.buttons == 5 && q.flags == 1);
    assert((int32_t)q.motion_x == -3 && q.motion_y == 9 && q.wheel == 2 && !memcmp(q.keys, p.keys, 32));
    assert(pw_netinput_parse(bytes, PW_NETINPUT_PACKET - 1, &q) == PW_ERR_TRUNCATED);
    bytes[4] = 2;
    assert(pw_netinput_parse(bytes, sizeof(bytes), &q) == PW_ERR_UNSUPPORTED);
    bytes[0] = 'X';
    assert(pw_netinput_parse(bytes, sizeof(bytes), &q) == PW_ERR_MALFORMED);
}

static void test_private(void)
{
    assert(pw_netinput_private_address(0x0a000001u) && pw_netinput_private_address(0xac1f0001u));
    assert(pw_netinput_private_address(0xc0a80001u) && pw_netinput_private_address(0xa9fe0101u));
    assert(!pw_netinput_private_address(0xac200001u) && !pw_netinput_private_address(0x08080808u));
}

static void test_keys_and_motion(void)
{
    PwNetInput in;
    PwNetInputPacket p = { 0 };
    PwNetInputPoll poll;

    pw_netinput_init(&in);
    p.flags = PW_NETINPUT_CAPTURING; p.session = 1; p.sequence = 1;
    p.motion_x = 1000; p.motion_y = 2000;              /* the first totals are the baseline */
    key(&p, 'W', 1);
    assert(deliver(&in, &p, LAN, 5000, 1 * MS, &poll) == PW_OK);
    assert(in.capturing == 1);
    assert(poll.count == 1 && poll.events[0].kind == PW_HID_EVENT_KEY && poll.events[0].down &&
           poll.events[0].code == 'W' && poll.dx == 0 && poll.dy == 0);

    /* Motion is the difference of totals, even across a lost datagram. */
    p.sequence = 3; p.motion_x = 1010; p.motion_y = 1995; p.wheel = (uint32_t)-1;
    assert(deliver(&in, &p, LAN, 5000, 2 * MS, &poll) == PW_OK);
    assert(poll.count == 0 && poll.dx == 10 && poll.dy == -5 && poll.wheel == -1);

    /* Late and repeated datagrams change nothing. */
    p.sequence = 2;
    assert(deliver(&in, &p, LAN, 5000, 3 * MS, &poll) != PW_OK);
    p.sequence = 3;
    assert(deliver(&in, &p, LAN, 5000, 3 * MS, &poll) != PW_OK && poll.count == 0);

    /* W released and A pressed with the left button: releases first. */
    p.sequence = 4; key(&p, 'W', 0); key(&p, 'A', 1); p.buttons = 1;
    assert(deliver(&in, &p, LAN, 5000, 4 * MS, &poll) == PW_OK);
    assert(poll.count == 3);
    assert(!poll.events[0].down && poll.events[0].code == 'W');
    assert(poll.events[1].down && poll.events[1].code == 'A' && poll.events[1].kind == PW_HID_EVENT_KEY);
    assert(poll.events[2].down && poll.events[2].kind == PW_HID_EVENT_BUTTON && poll.events[2].code == 0);

    /* Capture off: everything released, motion ignored. */
    p.sequence = 5; p.flags = 0; p.motion_x = 99999;
    assert(deliver(&in, &p, LAN, 5000, 5 * MS, &poll) == PW_OK);
    assert(in.capturing == 0);
    assert(poll.count == 2 && !poll.events[0].down && !poll.events[1].down && poll.dx == 0);
}

static void test_modifiers(void)
{
    PwNetInput in;
    PwNetInputPacket p = { 0 };
    PwNetInputPoll poll;

    pw_netinput_init(&in);
    p.flags = PW_NETINPUT_CAPTURING; p.session = 1; p.sequence = 1;
    key(&p, 0xa0, 1); key(&p, 0xa1, 1); key(&p, 0x01, 1);       /* both Shifts, VK_LBUTTON */
    assert(deliver(&in, &p, LAN, 5000, MS, &poll) == PW_OK);
    assert(poll.count == 1 && poll.events[0].down && poll.events[0].code == 0x10);
    p.sequence = 2; key(&p, 0xa0, 0);                             /* right Shift still held */
    assert(deliver(&in, &p, LAN, 5000, 2 * MS, &poll) == PW_OK && poll.count == 0);
    p.sequence = 3; key(&p, 0xa1, 0);
    assert(deliver(&in, &p, LAN, 5000, 3 * MS, &poll) == PW_OK);
    assert(poll.count == 1 && !poll.events[0].down && poll.events[0].code == 0x10);
}

static void test_senders_and_timeout(void)
{
    PwNetInput in;
    PwNetInputPacket p = { 0 }, other = { 0 };
    PwNetInputPoll poll;

    pw_netinput_init(&in);
    p.flags = other.flags = PW_NETINPUT_CAPTURING; p.session = 1; p.sequence = 1;
    key(&p, 'W', 1);
    assert(deliver(&in, &p, LAN, 5000, MS, &poll) == PW_OK);

    /* Not from the LAN, or another computer while the first one talks. */
    assert(deliver(&in, &other, 0x08080808u, 5000, 2 * MS, &poll) != PW_OK);
    other.session = 2; other.sequence = 1; key(&other, 'S', 1);
    assert(deliver(&in, &other, LAN2, 5000, 2 * MS, &poll) != PW_OK && poll.count == 0);

    /* Silence: W is released once. */
    memset(&poll, 0, sizeof(poll));
    pw_netinput_tick(&in, 100 * MS, &poll);
    assert(poll.count == 0);
    pw_netinput_tick(&in, MS + PW_NETINPUT_TIMEOUT_NS, &poll);
    assert(poll.count == 1 && !poll.events[0].down && poll.events[0].code == 'W' && in.timeouts == 1 &&
           in.capturing == 0);
    memset(&poll, 0, sizeof(poll));
    pw_netinput_tick(&in, 2 * PW_NETINPUT_TIMEOUT_NS, &poll);
    assert(poll.count == 0);

    /* Then the other computer may take over. */
    assert(deliver(&in, &other, LAN2, 5000, 2 * PW_NETINPUT_TIMEOUT_NS, &poll) == PW_OK);
    assert(poll.count == 1 && poll.events[0].down && poll.events[0].code == 'S' && in.links == 2);

    /* The same computer started again: what the old session held is
     * released before the new one's state. */
    p.session = 9; p.sequence = 1; memset(p.keys, 0, 32); key(&p, 'D', 1);
    assert(deliver(&in, &p, LAN2, 6000, 2 * PW_NETINPUT_TIMEOUT_NS + MS, &poll) == PW_OK);
    assert(poll.count == 2 && !poll.events[0].down && poll.events[0].code == 'S' &&
           poll.events[1].down && poll.events[1].code == 'D');
}

static void test_room(void)
{
    PwNetInput in;
    PwNetInputPacket p = { 0 };
    PwNetInputPoll poll;
    uint8_t bytes[PW_NETINPUT_PACKET];

    pw_netinput_init(&in);
    p.flags = PW_NETINPUT_CAPTURING; p.session = 1; p.sequence = 1;
    memset(p.keys, 0xff, 32); p.buttons = 7;
    pw_netinput_write(&p, bytes);
    memset(&poll, 0, sizeof(poll));
    assert(pw_netinput_receive(&in, bytes, sizeof(bytes), LAN, 1, MS, &poll) == PW_OK);
    assert(poll.count <= PW_NETINPUT_PACKET_EVENTS);
    poll.count = PW_NETINPUT_EVENTS - PW_NETINPUT_PACKET_EVENTS + 1;
    p.sequence = 2;
    pw_netinput_write(&p, bytes);
    assert(pw_netinput_receive(&in, bytes, sizeof(bytes), LAN, 1, 2 * MS, &poll) == PW_ERR_LIMIT);
    assert(in.sequence == 1);
}

int main(void)
{
    test_parse();
    test_private();
    test_keys_and_motion();
    test_modifiers();
    test_senders_and_timeout();
    test_room();
    puts("test_pw_netinput: ok");
    return 0;
}
