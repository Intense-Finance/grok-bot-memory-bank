/* grok-bot-memory-bank fast client: sends one search to the always-on server
 * over its Unix domain socket and prints the reply. If the server is not
 * running it starts it (service/start.sh) and retries, so just calling `gmb`
 * keeps the service alive.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Usage: gmb [options] QUERY...        (same search options as the CLI)
 *        gmb ping | gmb status | gmb reindex
 * Options: -n N  --limit N  --path GLOB  --since DATE  --until DATE
 *          --mode auto|and|or  --raw  --chunks  --json
 *          --socket PATH  --no-autostart
 * Where things are (first match wins):
 *   socket:      --socket, $MEMORY_BANK_SOCKET, <data dir>/service/mb.sock
 *   data dir:    $MEMORY_BANK_DIR, `data_dir` in the config file, /workspace/memory-bank
 *                (if /workspace exists) or ~/.local/share/memory-bank
 *   config file: $MEMORY_BANK_CONFIG, $XDG_CONFIG_HOME/memory-bank/config,
 *                ~/.config/memory-bank/config
 *   install dir for auto-start: $MEMORY_BANK_REPO or `repo` in the config file
 * Auto-start is off when $MEMORY_BANK_NO_AUTOSTART is set or with --no-autostart.
 * Exit codes: 0 results, 1 no results, 2 error, 3 server not reachable.
 */
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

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

/* ---- config ---------------------------------------------------------- */

static char cfg_data_dir[PATH_MAX], cfg_repo[PATH_MAX], cfg_path[PATH_MAX];

static void trim_copy(char *dst, size_t cap, const char *src) {
    while (*src == ' ' || *src == '\t') src++;
    size_t n = strlen(src);
    while (n && (src[n - 1] == ' ' || src[n - 1] == '\t' || src[n - 1] == '\r' || src[n - 1] == '\n')) n--;
    if (n >= 2 && (src[0] == '"' || src[0] == '\'') && src[n - 1] == src[0]) { src++; n -= 2; }
    if (n >= cap) n = cap - 1;
    memcpy(dst, src, n);
    dst[n] = 0;
}

static void expand_home(char *p, size_t cap) {
    if (p[0] == '~' && (p[1] == '/' || p[1] == 0)) {
        const char *h = getenv("HOME");
        char tmp[PATH_MAX];
        if (h) { snprintf(tmp, sizeof tmp, "%s%s", h, p + 1); snprintf(p, cap, "%s", tmp); }
    }
}

static void load_config(void) {
    const char *e = getenv("MEMORY_BANK_CONFIG"), *x = getenv("XDG_CONFIG_HOME"), *h = getenv("HOME");
    if (e && *e) snprintf(cfg_path, sizeof cfg_path, "%s", e);
    else if (x && *x) snprintf(cfg_path, sizeof cfg_path, "%s/memory-bank/config", x);
    else if (h && *h) snprintf(cfg_path, sizeof cfg_path, "%s/.config/memory-bank/config", h);
    else return;
    expand_home(cfg_path, sizeof cfg_path);
    FILE *f = fopen(cfg_path, "r");
    if (!f) return;
    char line[PATH_MAX + 64];
    while (fgets(line, sizeof line, f)) {
        char *eq = strchr(line, '=');
        if (!eq || line[0] == '#') continue;
        *eq = 0;
        char key[64];
        trim_copy(key, sizeof key, line);
        if (!strcmp(key, "data_dir")) { trim_copy(cfg_data_dir, sizeof cfg_data_dir, eq + 1); expand_home(cfg_data_dir, sizeof cfg_data_dir); }
        else if (!strcmp(key, "repo")) { trim_copy(cfg_repo, sizeof cfg_repo, eq + 1); expand_home(cfg_repo, sizeof cfg_repo); }
    }
    fclose(f);
}

static void resolve_socket(char *out, size_t cap) {
    const char *s = getenv("MEMORY_BANK_SOCKET");
    if (!s || !*s) s = getenv("GROBIE_MB_SOCKET");
    if (s && *s) { snprintf(out, cap, "%s", s); return; }
    const char *d = getenv("MEMORY_BANK_DIR");
    char data[PATH_MAX - 32];
    if (d && *d) snprintf(data, sizeof data, "%s", d);
    else if (cfg_data_dir[0]) snprintf(data, sizeof data, "%s", cfg_data_dir);
    else {
        struct stat st;
        const char *h = getenv("HOME");
        if (stat("/workspace", &st) == 0 && S_ISDIR(st.st_mode)) snprintf(data, sizeof data, "/workspace/memory-bank");
        else snprintf(data, sizeof data, "%s/.local/share/memory-bank", h ? h : ".");
    }
    snprintf(out, cap, "%s/service/mb.sock", data);
}

static int try_connect(const char *sock) {
    struct sockaddr_un addr;
    memset(&addr, 0, sizeof addr);
    addr.sun_family = AF_UNIX;
    if (strlen(sock) >= sizeof addr.sun_path) { errno = ENAMETOOLONG; return -1; }
    strcpy(addr.sun_path, sock);
    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) return -1;
    if (connect(fd, (struct sockaddr *)&addr, sizeof addr) < 0) { int e = errno; close(fd); errno = e; return -1; }
    return fd;
}

/* Start the service (idempotent script) and wait for the socket to accept. */
static int autostart_and_connect(const char *sock) {
    const char *repo = getenv("MEMORY_BANK_REPO");
    if (!repo || !*repo) repo = cfg_repo;
    char script[PATH_MAX + 32];
    if (!repo || !*repo) {
        fputs("gmb: server is down and no install dir is known; run install.sh or set MEMORY_BANK_REPO\n", stderr);
        errno = ENOENT;
        return -1;
    }
    snprintf(script, sizeof script, "%s/service/start.sh", repo);
    if (access(script, R_OK) != 0) {
        fprintf(stderr, "gmb: cannot auto-start: %s not found\n", script);
        errno = ENOENT;
        return -1;
    }
    pid_t pid = fork();
    if (pid == 0) {
        setsid();
        int dn = open("/dev/null", O_RDWR);
        if (dn >= 0) { dup2(dn, 0); dup2(dn, 1); dup2(dn, 2); }
        if (cfg_path[0]) setenv("MEMORY_BANK_CONFIG", cfg_path, 0);
        execlp("bash", "bash", script, "--no-wait", (char *)NULL);
        _exit(127);
    }
    if (pid < 0) return -1;
    int status;
    waitpid(pid, &status, 0);
    for (int i = 0; i < 400; i++) {  /* up to ~20 s */
        int fd = try_connect(sock);
        if (fd >= 0) return fd;
        struct timespec ts = {0, 50 * 1000 * 1000};
        nanosleep(&ts, NULL);
    }
    return -1;
}


/* ---- gmb looks: locked crew looks registry (handled locally, no server) ---- */
#define LOOKS_DIR "/workspace/grobie/crew-looks-master"
static const char *looks_dirs[] = {"grobie","the-boss","the-bard","the-purser","audi","visionary","the-proprietor"};
static const char *looks_names[] = {"Admiral Sir Grobie","The Boss","The Bard","The Purser","Audi","Visionary","The Proprietor"};
#define NLOOKS 7

static void norm(char *dst, size_t cap, const char *src) {
    size_t n = 0;
    for (; *src && n + 1 < cap; src++) {
        unsigned char c = (unsigned char)*src;
        if (c == ' ' || c == '_' || c == '-') continue;
        dst[n++] = (char)tolower(c);
    }
    dst[n] = 0;
}

static int looks_cmd(int argc, char **argv) {
    char want[128] = "";
    for (int i = 0; i < argc; i++) {
        if (argv[i][0] == '-' ) continue;
        strncat(want, argv[i], sizeof want - strlen(want) - 1);
    }
    char w[128]; norm(w, sizeof w, want);
    if (!w[0] || !strcmp(w, "all") || !strcmp(w, "list")) {
        printf("CREW LOOKS MASTER: %s/CREW-LOOKS-MASTER.md\n", LOOKS_DIR);
        for (int k = 0; k < NLOOKS; k++)
            printf("  %-18s gmb looks %s\n", looks_names[k], looks_dirs[k]);
        return 0;
    }
    int hit = -1;
    for (int k = 0; k < NLOOKS && hit < 0; k++) {
        char a[64], b[64];
        norm(a, sizeof a, looks_dirs[k]); norm(b, sizeof b, looks_names[k]);
        if (!strcmp(w, a) || !strcmp(w, b)) hit = k;
    }
    if (hit < 0 && (!strcmp(w, "captain") || !strcmp(w, "capn") || !strcmp(w, "cap'n") || !strcmp(w, "proprietor"))) hit = 6;
    if (hit < 0 && (!strcmp(w, "boss"))) hit = 1;
    if (hit < 0 && (!strcmp(w, "bard"))) hit = 2;
    if (hit < 0 && (!strcmp(w, "purser"))) hit = 3;
    if (hit < 0 && (!strcmp(w, "auditor"))) hit = 4;
    if (hit < 0) { fprintf(stderr, "gmb looks: unknown character '%s'. Try: gmb looks\n", want); return 2; }
    char dir[PATH_MAX]; snprintf(dir, sizeof dir, "%s/%s", LOOKS_DIR, looks_dirs[hit]);
    char look[PATH_MAX]; snprintf(look, sizeof look, "%s/LOOK.md", dir);
    FILE *f = fopen(look, "r");
    if (!f) { fprintf(stderr, "gmb looks: cannot read %s\n", look); return 2; }
    char buf[65536]; size_t n;
    while ((n = fread(buf, 1, sizeof buf, f)) > 0) fwrite(buf, 1, n, stdout);
    fclose(f);
    printf("\n## Files (absolute paths)\n- %s\n", look);
    DIR *dp = opendir(dir);
    if (dp) {
        struct dirent *e;
        char names[64][256]; int cnt = 0;
        while ((e = readdir(dp)) && cnt < 64) {
            const char *nm = e->d_name; size_t l = strlen(nm);
            if (nm[0] == '.' || !strcmp(nm, "LOOK.md")) continue;
            if ((l > 4 && (!strcasecmp(nm + l - 4, ".png") || !strcasecmp(nm + l - 4, ".jpg"))) ||
                (l > 5 && !strcasecmp(nm + l - 5, ".jpeg")))
                snprintf(names[cnt++], 256, "%s", nm);
        }
        closedir(dp);
        for (int a = 0; a < cnt; a++) for (int b = a + 1; b < cnt; b++)
            if (strcmp(names[a], names[b]) > 0) { char t[256]; strcpy(t, names[a]); strcpy(names[a], names[b]); strcpy(names[b], t); }
        for (int a = 0; a < cnt; a++) printf("- %s/%s\n", dir, names[a]);
    }
    return 0;
}

static void usage(void) {
    fputs("usage: gmb [options] QUERY...\n"
          "       gmb ping | gmb status | gmb reindex\n"
          "       gmb looks [NAME]   (locked crew looks: LOOK.md + reference stills)\n"
          "options: -n N  --limit N  --path GLOB  --since DATE  --until DATE\n"
          "         --mode auto|and|or  --raw  --chunks  --json  --socket PATH  --no-autostart\n", stderr);
}

int main(int argc, char **argv) {
    char sockbuf[PATH_MAX];
    const char *sock;
    int autostart = !(getenv("MEMORY_BANK_NO_AUTOSTART") && *getenv("MEMORY_BANK_NO_AUTOSTART"));
    const char *op = "search";
    const char *limit = NULL, *path = NULL, *since = NULL, *until = NULL, *mode = NULL;
    int raw = 0, chunks = 0, json = 0, i = 1, saw_search_opt = 0;
    char query[65536];
    size_t qlen = 0;
    int no_more_opts = 0;

    for (int k = 1; k < argc; k++) {
        if (!strcmp(argv[k], "looks") && (k == 1)) return looks_cmd(argc - 2, argv + 2);
    }

    load_config();
    resolve_socket(sockbuf, sizeof sockbuf);
    sock = sockbuf;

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
            else if (!strcmp(a, "--no-autostart")) autostart = 0;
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

    int fd = try_connect(sock);
    if (fd < 0 && autostart && (errno == ENOENT || errno == ECONNREFUSED))
        fd = autostart_and_connect(sock);
    if (fd < 0) {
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
