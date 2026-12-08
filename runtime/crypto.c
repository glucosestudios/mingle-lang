#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <openssl/sha.h>
#include <openssl/md5.h>

extern long long mg_new_string(const char *data, long long length);

long long mg_crypto_sha256(long long data_ptr) {
    char* data = (char*)(data_ptr + 8);
    long long len = *(long long*)data_ptr;
    
    unsigned char hash[SHA256_DIGEST_LENGTH];
    SHA256((unsigned char*)data, len, hash);
    
    char hex[65];
    for (int i = 0; i < 32; i++) {
        sprintf(hex + i * 2, "%02x", hash[i]);
    }
    
    return mg_new_string(hex, 64);
}

long long mg_crypto_md5(long long data_ptr) {
    char* data = (char*)(data_ptr + 8);
    long long len = *(long long*)data_ptr;
    
    unsigned char hash[MD5_DIGEST_LENGTH];
    MD5((unsigned char*)data, len, hash);
    
    char hex[33];
    for (int i = 0; i < 16; i++) {
        sprintf(hex + i * 2, "%02x", hash[i]);
    }
    
    return mg_new_string(hex, 32);
}

long long mg_crypto_random_bytes(long long n) {
    long long result = mg_new_string(NULL, n);   // empty for n <= 0, traps if too long
    char* out = (char*)(result + 8);
    long long len = *(long long*)result;
    FILE* f = len > 0 ? fopen("/dev/urandom", "rb") : NULL;
    if (len > 0 && (!f || fread(out, 1, (size_t)len, f) != (size_t)len)) {
        fprintf(stderr, "mingle: cannot read /dev/urandom\n");
        exit(1);
    }
    if (f) fclose(f);
    return result;
}
