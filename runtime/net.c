#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <netdb.h>

// Allocate a Mingle string (length-prefixed)
extern long long mg_alloc(long long size);

long long mg_net_connect(long long host_ptr, long long port) {
    char* host = (char*)(host_ptr + 8);
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) return -1;
    
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_port = htons((int)port);
    
    struct hostent* he = gethostbyname(host);
    if (!he) {
        close(sock);
        return -1;
    }
    memcpy(&addr.sin_addr, he->h_addr, he->h_length);
    
    if (connect(sock, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        close(sock);
        return -1;
    }
    return sock;
}

long long mg_net_listen(long long port) {
    int sock = socket(AF_INET, SOCK_STREAM, 0);
    if (sock < 0) return -1;
    
    int opt = 1;
    setsockopt(sock, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
    
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof(addr));
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port = htons((int)port);
    
    if (bind(sock, (struct sockaddr*)&addr, sizeof(addr)) < 0) {
        close(sock);
        return -1;
    }
    if (listen(sock, 5) < 0) {
        close(sock);
        return -1;
    }
    return sock;
}

long long mg_net_accept(long long server_sock) {
    struct sockaddr_in client_addr;
    socklen_t len = sizeof(client_addr);
    return accept((int)server_sock, (struct sockaddr*)&client_addr, &len);
}

long long mg_net_send(long long sock, long long data_ptr) {
    char* data = (char*)(data_ptr + 8);
    long long len = *(long long*)data_ptr;
    return send((int)sock, data, len, 0);
}

long long mg_net_recv(long long sock, long long max_len) {
    char* buf = malloc(max_len);
    long long n = recv((int)sock, buf, max_len, 0);
    if (n <= 0) {
        free(buf);
        return 0;
    }
    long long result = mg_alloc(n);
    *(long long*)result = n;
    memcpy((char*)(result + 8), buf, n);
    free(buf);
    return result;
}

void mg_net_close(long long sock) {
    close((int)sock);
}