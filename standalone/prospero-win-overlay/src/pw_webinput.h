/* SPDX-License-Identifier: LGPL-2.1-or-later */
#ifndef PW_WEBINPUT_H
#define PW_WEBINPUT_H
/*
 * A PC's keyboard and mouse from a web page the title serves itself, so the
 * player needs nothing installed: a browser on the LAN opens
 * http://<console>:8361/, enters the PIN the title's menu shows, goes full
 * screen and captures (TrinityXSX's tools/netinput-sender/src/web/index.html,
 * which also runs from that tool on 127.0.0.1).
 *
 * The page sends short text commands over one WebSocket:
 *
 *   on · off            capture starts / stops (stop releases everything)
 *   h                   heartbeat while capturing
 *   k <vk> <0|1>        a Windows virtual key up or down
 *   b <0|1|2> <0|1>     left, right or middle button up or down
 *   m <dx> <dy>         relative mouse motion in pixels
 *   w <detents>         wheel, up positive
 *
 * Keys keep their sides (0xa0..0xa5) on the wire and are folded here as the
 * other sources' are (pw_netinput_set). One page drives input at a time: a
 * new one takes over and the old one is closed. Everything held is released
 * when the page stops, disconnects, or a capturing page is silent for
 * PW_WEBINPUT_IDLE_NS. Only private (LAN) addresses are served; the
 * WebSocket wants the PIN (?pin=), an IPv4 Host (no DNS rebinding) and an
 * Origin that is the page's own; wrong PINs lock it out for a while.
 *
 * Sockets come through PwWebInputOps (native/pw_webinput_ps5.c on the
 * console), so all of this runs in host tests too.
 */
#include "pw_netinput.h"
#include <stddef.h>
#include <stdint.h>

enum {
    PW_WEBINPUT_PORT = 8361,
    PW_WEBINPUT_CLIENTS = 6,
    PW_WEBINPUT_HEAD = 4096,         /* a request head, and a WebSocket's unread bytes */
    PW_WEBINPUT_PAYLOAD = 256,       /* the largest command */
    PW_WEBINPUT_PIN_FREE = 5,        /* wrong PINs before a lockout */
    PW_WEBINPUT_FRAMES = 128,        /* commands read per poll at most */
};
#define PW_WEBINPUT_IDLE_NS 1500000000ull        /* a capturing page this silent is released */
#define PW_WEBINPUT_HTTP_NS 10000000000ull       /* a plain request has this long */
#define PW_WEBINPUT_LOCKOUT_NS 30000000000ull    /* first lockout; doubles, up to 10 minutes */

typedef struct PwWebInputOps {
    /* A new connection and its IPv4 address (host order), or < 0 when none waits. */
    int (*accept)(int listener, uint32_t *address);
    /* Bytes read; 0 when the peer closed or failed; < 0 when nothing waits. */
    long (*receive)(int socket, void *buffer, size_t length);
    /* Bytes sent, 0 when it would block; < 0 when the connection failed. */
    long (*send)(int socket, const void *buffer, size_t length);
    void (*close)(int socket);
    void (*log)(const char *line);
} PwWebInputOps;

typedef struct PwWebInputClient {
    int socket;                      /* -1: a free slot */
    uint32_t address;
    int websocket;
    uint64_t since_ns, last_ns;      /* accepted; its newest bytes */
    uint8_t in[PW_WEBINPUT_HEAD];
    size_t in_used;
    char head[640];                  /* a response head still to send */
    size_t head_used, head_sent;
    const char *body;                /* then its body (static), then it is closed */
    size_t body_used, body_sent;
    int close_after;
} PwWebInputClient;

typedef struct PwWebInput {
    PwWebInputOps ops;
    int listener;
    char pin[8];
    PwWebInputClient clients[PW_WEBINPUT_CLIENTS];
    int controller;                  /* the client whose page drives input, or -1 */
    int capturing;
    int udp_open;                    /* 1 when UDP TXIN listener is also open (mode=both) */
    uint8_t keys[32], buttons;       /* as the page holds them, sides kept */
    PwNetInput delivered;            /* what the game was given */
    uint32_t wrong_pins;
    uint64_t locked_until_ns;
    uint64_t pages, sockets, refused, commands;
} PwWebInput;

/* Serves on an already listening, non-blocking socket. pin: 4 to 7 digits. */
int pw_webinput_open(PwWebInput *web, const PwWebInputOps *ops, int listener, const char *pin);
/* Accepts, reads and answers what waits; input changes are added to poll. */
void pw_webinput_poll(PwWebInput *web, uint64_t now_ns, PwNetInputPoll *poll);
/* Closes every connection and the listener; releases what was held. */
void pw_webinput_close(PwWebInput *web, PwNetInputPoll *poll);

/* The page (src/pw_webinput_page.h, generated from TrinityXSX's copy). */
extern const char pw_webinput_page[];
extern const size_t pw_webinput_page_length;

/* For tests: SHA-1, base64, the WebSocket accept key, one command. */
void pw_webinput_sha1(const uint8_t *data, size_t length, uint8_t out[20]);
size_t pw_webinput_base64(const uint8_t *data, size_t length, char *out, size_t capacity);
void pw_webinput_accept_key(const char *key, size_t key_length, char out[29]);
int pw_webinput_command(PwWebInput *web, const char *text, size_t length, uint64_t now_ns, PwNetInputPoll *poll);
#endif
