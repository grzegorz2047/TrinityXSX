/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include "../native/pw_netinput_ps5.h"
#include "../include/prospero_win.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

#define MS 1000000ull

static struct { uint8_t bytes[PW_NETINPUT_PACKET]; uint32_t address; uint16_t port; } queue[200];
static int queued, taken, open_result, opened_port;
static char last_line[160];
static int lines;

static int fake_open(uint16_t port) { opened_port = port; return open_result; }

static long fake_receive(int s, void *buffer, size_t length, uint32_t *address, uint16_t *port)
{
    assert(s == 7 && length >= PW_NETINPUT_PACKET);
    if (taken == queued) return -1;
    memcpy(buffer, queue[taken].bytes, PW_NETINPUT_PACKET);
    *address = queue[taken].address;
    *port = queue[taken].port;
    taken++;
    return PW_NETINPUT_PACKET;
}

static void fake_log(const char *line)
{
    snprintf(last_line, sizeof(last_line), "%s", line);
    lines++;
}

static int closed_socket = -1;
static void fake_close(int s) { closed_socket = s; }
static const PwNetInputPs5Ops ops = { fake_open, fake_receive, fake_log, fake_close };

static void push(uint32_t sequence, unsigned vk, int down, uint32_t mx, uint32_t address)
{
    PwNetInputPacket p = { 0 };
    p.flags = PW_NETINPUT_CAPTURING; p.session = 0xabcd; p.sequence = sequence; p.motion_x = mx;
    if (down) p.keys[vk >> 3] |= (uint8_t)(1u << (vk & 7));
    pw_netinput_write(&p, queue[queued].bytes);
    queue[queued].address = address;
    queue[queued].port = 50000;
    queued++;
}

int main(void)
{
    static PwNetInputPs5 net;
    static PwNetInputPoll poll;

    open_result = -1;
    assert(pw_netinput_ps5_open(&net, &ops, PW_NETINPUT_PORT) == PW_ERR_NOT_FOUND && net.socket == -1);
    assert(opened_port == PW_NETINPUT_PORT && strstr(last_line, "socket=-1"));
    pw_netinput_ps5_poll(&net, MS, &poll);              /* closed: nothing, no crash */
    assert(poll.count == 0);

    open_result = 7;
    assert(pw_netinput_ps5_open(&net, &ops, PW_NETINPUT_PORT) == PW_OK);

    /* Several datagrams in one tick: the newest state, the summed motion. */
    push(1, 'W', 1, 0, 0xc0a80105u);
    push(2, 'W', 1, 5, 0xc0a80105u);
    push(3, 'W', 0, 12, 0xc0a80105u);
    push(1, 'S', 1, 0, 0x08080808u);                  /* not from the LAN */
    lines = 0;
    pw_netinput_ps5_poll(&net, 2 * MS, &poll);
    assert(taken == 4 && poll.dx == 12 && poll.count == 2);
    assert(poll.events[0].down && poll.events[0].code == 'W' && !poll.events[1].down);
    assert(lines == 2 && strstr(last_line, "refused #1 from 8.8.8.8:50000"));

    /* Many datagrams: every one is read within the per-poll limit. */
    for (uint32_t s = 4; s < 4 + 100; s++) push(s, 'A', s & 1, 12, 0xc0a80105u);
    pw_netinput_ps5_poll(&net, 3 * MS, &poll);
    assert(taken == 4 + PW_NETINPUT_PS5_DATAGRAMS);
    pw_netinput_ps5_poll(&net, 4 * MS, &poll);
    assert(taken == queued);

    /* Silence releases what is held, and says so. */
    push(200, 'D', 1, 12, 0xc0a80105u);
    pw_netinput_ps5_poll(&net, 5 * MS, &poll);
    assert(poll.count >= 1);
    pw_netinput_ps5_poll(&net, 5 * MS + PW_NETINPUT_TIMEOUT_NS, &poll);
    assert(poll.count == 1 && !poll.events[0].down && poll.events[0].code == 'D');
    assert(strstr(last_line, "sender silent"));

    /* Closing releases what is held and stops listening. */
    push(201, 'D', 1, 12, 0xc0a80105u);
    pw_netinput_ps5_poll(&net, 6 * MS + PW_NETINPUT_TIMEOUT_NS, &poll);
    pw_netinput_ps5_close(&net, &poll);
    assert(closed_socket == 7 && net.socket == -1 && poll.count == 1 && !poll.events[0].down && poll.events[0].code == 'D');
    pw_netinput_ps5_poll(&net, 7 * MS + PW_NETINPUT_TIMEOUT_NS, &poll);
    assert(poll.count == 0);
    puts("test_pw_netinput_ps5: ok");
    return 0;
}
