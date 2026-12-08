#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <openssl/sha.h>
#include <openssl/md5.h>

extern long long mg_alloc(long long size);

long long mg_crypto_sha256(long long data_ptr) {
    char* data = (char*)(data_ptr + 8);
    long long len = *(long long*)data_ptr;
    
    unsigned char hash[SHA256_DIGEST_LENGTH];
    SHA256((unsigned char*)data, len, hash);
    
    char hex[65];
    for (int i = 0; i < 32; i++) {
        sprintf(hex + i * 2, "%02x", hash[i]);
    }
    
    long long result = mg_alloc(64);
    *(long long*)result = 64;
    memcpy((char*)(result + 8), hex, 64);
    return result;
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
    
    long long result = mg_alloc(32);
    *(long long*)result = 32;
    memcpy((char*)(result + 8), hex, 32);
    return result;
}

long long mg_crypto_random_bytes(long long n) {
    long long result = mg_alloc(n);
    *(long long*)result = n;
    FILE* f = fopen("/dev/urandom", "rb");
    fread((char*)(result + 8), 1, n, f);
    fclose(f);
    return result;
}