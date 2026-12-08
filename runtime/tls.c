#include <stdint.h>
#include <string.h>
#include <stdlib.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netdb.h>
#include <arpa/inet.h>

#include <openssl/ssl.h>
#include <openssl/err.h>

typedef int64_t word;

extern word mg_new_pair(word a, word b);
extern word mg_new_string(const char *data, word length);

typedef struct {
    SSL_CTX *ctx;
    SSL *ssl;
    int fd;
} TlsConn;

word mg_tls_connect(word host_w, word port_w) {
    const char *host = (const char*)host_w + 8;
    int port = (int)port_w;
    
    SSL_CTX *ctx = SSL_CTX_new(TLS_client_method());
    if (!ctx) return 0;
    SSL_CTX_set_default_verify_paths(ctx);
    
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) { SSL_CTX_free(ctx); return 0; }
    
    struct addrinfo hints = {0}, *res;
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = SOCK_STREAM;
    char port_str[16];
    snprintf(port_str, sizeof(port_str), "%d", port);
    
    if (getaddrinfo(host, port_str, &hints, &res) != 0) {
        close(fd); SSL_CTX_free(ctx); return 0;
    }
    
    if (connect(fd, res->ai_addr, res->ai_addrlen) < 0) {
        freeaddrinfo(res); close(fd); SSL_CTX_free(ctx); return 0;
    }
    freeaddrinfo(res);
    
    SSL *ssl = SSL_new(ctx);
    SSL_set_fd(ssl, fd);
    SSL_set_tlsext_host_name(ssl, host);
    SSL_set1_host(ssl, host);
    
    if (SSL_connect(ssl) <= 0) {
        SSL_free(ssl); close(fd); SSL_CTX_free(ctx); return 0;
    }
    
    TlsConn *c = malloc(sizeof(TlsConn));
    c->ctx = ctx; c->ssl = ssl; c->fd = fd;
    return (word)c;
}

word mg_tls_send(word conn_w, word data_w) {
    TlsConn *c = (TlsConn*)conn_w;
    const char *data = (const char*)data_w + 8;
    word len = *(word*)(data_w);
    int r = SSL_write(c->ssl, data, len);
    return r < 0 ? -1 : r;
}

word mg_tls_recv(word conn_w, word max_w) {
    TlsConn *c = (TlsConn*)conn_w;
    int max = (int)max_w;
    if (max <= 0) return mg_new_string(NULL, 0);
    char *buf = malloc(max);
    if (!buf) return mg_new_string(NULL, 0);
    int r = SSL_read(c->ssl, buf, max);
    if (r <= 0) { free(buf); return mg_new_string(NULL, 0); }
    word res = mg_new_string(buf, r);
    free(buf);
    return res;
}

void mg_tls_close(word conn_w) {
    TlsConn *c = (TlsConn*)conn_w;
    SSL_shutdown(c->ssl);
    SSL_free(c->ssl);
    close(c->fd);
    SSL_CTX_free(c->ctx);
    free(c);
}
