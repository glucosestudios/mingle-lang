#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <netdb.h>
#include <errno.h>
#include <stdint.h>
#include <sys/time.h>

// Build a Mingle string (length-prefixed, NUL terminated) - defined in mgrt.c
extern long long mg_new_string(const char *data, long long length);

#define MAX_RECV (1LL << 26)

long long mg_net_connect(long long host_ptr, long long port) {
    if (port < 0 || port > 65535) return -1;
    char* host = (char*)(host_ptr + 8);
    char service[8];
    snprintf(service, sizeof service, "%d", (int)port);

    struct addrinfo hints, *found = NULL;
    memset(&hints, 0, sizeof(hints));
    hints.ai_family = AF_UNSPEC;            // IPv4 and IPv6
    hints.ai_socktype = SOCK_STREAM;
    if (getaddrinfo(host, service, &hints, &found) != 0) return -1;

    int sock = -1;
    for (struct addrinfo* a = found; a; a = a->ai_next) {
        sock = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (sock < 0) continue;
        if (connect(sock, a->ai_addr, a->ai_addrlen) == 0) break;
        close(sock);
        sock = -1;
    }
    freeaddrinfo(found);
    return sock;
}

static int listen_on(int family, int port) {
    int sock = socket(family, SOCK_STREAM, 0);
    if (sock < 0) return -1;
    int on = 1;
    setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &on, sizeof(on));
    int bound;
    if (family == AF_INET6) {
        int off = 0;                        // one socket accepts both IPv6 and IPv4 clients
        setsockopt(sock, IPPROTO_IPV6, IPV6_V6ONLY, &off, sizeof(off));
        struct sockaddr_in6 addr;
        memset(&addr, 0, sizeof(addr));
        addr.sin6_family = AF_INET6;
        addr.sin6_addr = in6addr_any;
        addr.sin6_port = htons((uint16_t)port);
        bound = bind(sock, (struct sockaddr*)&addr, sizeof(addr));
    } else {
        struct sockaddr_in addr;
        memset(&addr, 0, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_addr.s_addr = INADDR_ANY;
        addr.sin_port = htons((uint16_t)port);
        bound = bind(sock, (struct sockaddr*)&addr, sizeof(addr));
    }
    if (bound < 0 || listen(sock, 16) < 0) {
        close(sock);
        return -1;
    }
    return sock;
}

long long mg_net_listen(long long port) {
    if (port < 0 || port > 65535) return -1;
    int sock = listen_on(AF_INET6, (int)port);
    if (sock < 0) sock = listen_on(AF_INET, (int)port);   // no IPv6 on this machine
    return sock;
}

long long mg_net_accept(long long server_sock) {
    int client;
    do {
        client = accept((int)server_sock, NULL, NULL);
    } while (client < 0 && errno == EINTR);
    return client;
}

// Receive/send time limit in milliseconds (0 or less turns the limit off). Returns 1 on success.
// After a timeout net.recv gives "" (like end of stream) and net.send gives -1.
long long mg_net_set_timeout(long long sock, long long ms) {
    struct timeval tv;
    if (ms < 0) ms = 0;
    tv.tv_sec = ms / 1000;
    tv.tv_usec = (ms % 1000) * 1000;
    int a = setsockopt((int)sock, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    int b = setsockopt((int)sock, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
    return a == 0 && b == 0;
}

long long mg_net_send(long long sock, long long data_ptr) {
    char* data = (char*)(data_ptr + 8);
    long long len = *(long long*)data_ptr;
    // MSG_NOSIGNAL: a closed peer gives -1 instead of killing the program with SIGPIPE
    return send((int)sock, data, len, MSG_NOSIGNAL);
}

long long mg_net_recv(long long sock, long long max_len) {
    if (max_len <= 0) return mg_new_string(NULL, 0);
    if (max_len > MAX_RECV) max_len = MAX_RECV;
    char* buf = malloc(max_len);
    if (!buf) return mg_new_string(NULL, 0);
    long long n = recv((int)sock, buf, max_len, 0);
    // never return a null pointer: every string operation dereferences it
    long long result = mg_new_string(n > 0 ? buf : NULL, n > 0 ? n : 0);
    free(buf);
    return result;
}

void mg_net_close(long long sock) {
    close((int)sock);
}

#include <stdint.h>
#include <poll.h>
#include <fcntl.h>

typedef int64_t word;

extern long long mg_new_pair(long long a, long long b);

word mg_net_recv_try(word sock_w, word max_w) {
    int sock = (int)sock_w;
    int max = (int)max_w;
    if (max <= 0) return mg_new_pair(mg_new_string(NULL, 0), 0);
    char *buf = malloc(max);
    if (!buf) return mg_new_pair(mg_new_string(NULL, 0), 3);
    
    int r = recv(sock, buf, max, 0);
    if (r < 0) {
        if (errno == EAGAIN || errno == EWOULDBLOCK) {
            free(buf);
            return mg_new_pair(mg_new_string(NULL, 0), 1); // timeout
        }
        free(buf);
        return mg_new_pair(mg_new_string(NULL, 0), 3); // error
    }
    if (r == 0) {
        free(buf);
        return mg_new_pair(mg_new_string(NULL, 0), 2); // EOF
    }
    word str = mg_new_string(buf, r);
    free(buf);
    return mg_new_pair(str, 0); // ok
}

word mg_net_wait_readable(word sock_w, word ms_w) {
    int sock = (int)sock_w;
    int ms = (int)ms_w;
    struct pollfd pfd;
    pfd.fd = sock;
    pfd.events = POLLIN;
    int r = poll(&pfd, 1, ms);
    return r > 0 ? 1 : 0;
}

word mg_net_set_nonblocking(word sock_w) {
    int sock = (int)sock_w;
    int flags = fcntl(sock, F_GETFL, 0);
    if (flags == -1) return 0;
    return fcntl(sock, F_SETFL, flags | O_NONBLOCK) != -1 ? 1 : 0;
}
