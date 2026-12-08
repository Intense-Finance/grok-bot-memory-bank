/* grobie-memory-bank fast client: sends one search to the always-on server
 * over its Unix domain socket and prints the reply.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Usage: gmb [options] QUERY...        (same search options as the CLI)
 *        gmb ping | gmb status | gmb reindex
 * Socket: --socket PATH, else $GROBIE_MB_SOCKET, else the default below.
 * Exit codes: 0 results, 1 no results, 2 error, 3 server not reachable.
 */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#define DEFAULT_SOCKET "/workspace/grobie/memory-bank-data/service/mb.sock"

static char req[1 << 20];
static size_t rlen = 0;

static void put(const char *s, size_t n) {
    if (rlen + n >= sizeof req) { fputs("gmb: request too large\n", stderr); exit(2); }
    memcpy(req + rlen, s, n);
    rlen += n;
}
static void puts_(const char *s) { put(s, strlen(s)); }

static void put_json_string(const char *s) {
    put("\"", 1);
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        switch (*p) {
        case '"':  puts_("\\\""); break;
        case '\\': puts_("\\\\"); break;
        case '\n': puts_("\\n"); break;
        case '\r': puts_("\\r"); break;
        case '\t': puts_("\\t"); break;
        default:
            if (*p < 0x20) { char b[8]; int n = snprintf(b, sizeof b, "\\u%04x", *p); put(b, n); }
            else put((const char *)p, 1);
        }
    }
    put("\"", 1);
}

static void usage(void) {
    fputs("usage: gmb [options] QUERY...\n"
          "       gmb ping | gmb status | gmb reindex\n"
          "options: -n N  --limit N  --path GLOB  --since DATE  --until DATE\n"
          "         --mode auto|and|or  --raw  --chunks  --json  --socket PATH\n", stderr);
}

int main(int argc, char **argv) {
    const char *sock = getenv("GROBIE_MB_SOCKET");
    if (!sock || !*sock) sock = DEFAULT_SOCKET;
    const char *op = "search";
    const char *limit = NULL, *path = NULL, *since = NULL, *until = NULL, *mode = NULL;
    int raw = 0, chunks = 0, json = 0, i = 1, saw_search_opt = 0;
    char query[65536];
    size_t qlen = 0;
    int no_more_opts = 0;

    for (; i < argc; i++) {
        const char *a = argv[i];
        if (!no_more_opts && a[0] == '-' && a[1]) {
            if (!strcmp(a, "--")) { no_more_opts = 1; continue; }
            if (!strcmp(a, "-h") || !strcmp(a, "--help")) { usage(); return 0; }
            const char *val = NULL;
            const char *eq = strchr(a, '=');
            char name[32];
            if (eq && !strncmp(a, "--", 2)) {
                size_t l = eq - a; if (l >= sizeof name) l = sizeof name - 1;
                memcpy(name, a, l); name[l] = 0; a = name; val = eq + 1;
            }
            #define NEEDVAL() do { if (!val) { if (i + 1 >= argc) { usage(); return 2; } val = argv[++i]; } } while (0)
            if (!strcmp(a, "-n") || !strcmp(a, "--limit")) { NEEDVAL(); limit = val; saw_search_opt = 1; }
            else if (!strcmp(a, "--path")) { NEEDVAL(); path = val; saw_search_opt = 1; }
            else if (!strcmp(a, "--since")) { NEEDVAL(); since = val; saw_search_opt = 1; }
            else if (!strcmp(a, "--until")) { NEEDVAL(); until = val; saw_search_opt = 1; }
            else if (!strcmp(a, "--mode")) { NEEDVAL(); mode = val; saw_search_opt = 1; }
            else if (!strcmp(a, "--socket")) { NEEDVAL(); sock = val; }
            else if (!strcmp(a, "--raw")) { raw = 1; saw_search_opt = 1; }
            else if (!strcmp(a, "--chunks")) { chunks = 1; saw_search_opt = 1; }
            else if (!strcmp(a, "--json")) json = 1;  /* applies to search and status */
            else { fprintf(stderr, "gmb: unknown option %s\n", argv[i]); usage(); return 2; }
            continue;
        }
        if (qlen == 0 && (!strcmp(a, "ping") || !strcmp(a, "status") || !strcmp(a, "reindex"))
            && i == argc - 1 && !saw_search_opt) {
            op = a; continue;
        }
        size_t l = strlen(a);
        if (qlen + l + 2 >= sizeof query) { fputs("gmb: query too long\n", stderr); return 2; }
        if (qlen) query[qlen++] = ' ';
        memcpy(query + qlen, a, l); qlen += l;
    }
    query[qlen] = 0;
    if (!strcmp(op, "search") && qlen == 0) { usage(); return 2; }

    puts_("GMB1 {\"op\":");
    put_json_string(op);
    if (!strcmp(op, "search")) {
        puts_(",\"query\":"); put_json_string(query);
        if (limit) { puts_(",\"limit\":"); puts_(limit); }
        if (path) { puts_(",\"path\":"); put_json_string(path); }
        if (since) { puts_(",\"since\":"); put_json_string(since); }
        if (until) { puts_(",\"until\":"); put_json_string(until); }
        if (mode) { puts_(",\"mode\":"); put_json_string(mode); }
        if (raw) puts_(",\"raw\":true");
        if (chunks) puts_(",\"chunks\":true");
        if (json) puts_(",\"json\":true");
    }
    puts_("}\n");

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof addr);
    addr.sun_family = AF_UNIX;
    if (strlen(sock) >= sizeof addr.sun_path) { fputs("gmb: socket path too long\n", stderr); return 2; }
    strcpy(addr.sun_path, sock);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0 || connect(fd, (struct sockaddr *)&addr, sizeof addr) < 0) {
        fprintf(stderr, "gmb: cannot reach memory-bank server at %s (%s)\n", sock, strerror(errno));
        return 3;
    }
    size_t off = 0;
    while (off < rlen) {
        ssize_t n = write(fd, req + off, rlen - off);
        if (n < 0) { if (errno == EINTR) continue; perror("gmb: write"); return 3; }
        off += n;
    }

    /* header line: "GMB1 <code> <nbytes>\n" */
    char hdr[128];
    size_t hlen = 0;
    for (;;) {
        char c;
        ssize_t n = read(fd, &c, 1);
        if (n <= 0) { fputs("gmb: server closed before reply\n", stderr); return 3; }
        if (c == '\n') break;
        if (hlen < sizeof hdr - 1) hdr[hlen++] = c;
    }
    hdr[hlen] = 0;
    int code;
    unsigned long nbytes;
    if (sscanf(hdr, "GMB1 %d %lu", &code, &nbytes) != 2) {
        fprintf(stderr, "gmb: bad reply header: %s\n", hdr); return 3;
    }
    unsigned long got = 0;
    char buf[65536];
    FILE *out = (code == 2) ? stderr : stdout;
    while (got < nbytes) {
        size_t want = nbytes - got < sizeof buf ? nbytes - got : sizeof buf;
        ssize_t n = read(fd, buf, want);
        if (n <= 0) { fputs("\ngmb: short reply\n", stderr); return 3; }
        fwrite(buf, 1, n, out);
        got += n;
    }
    fflush(out);
    close(fd);
    return code;
}
