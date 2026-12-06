#define _POSIX_C_SOURCE 200809L
#define _FILE_OFFSET_BITS 64

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

int main(int argc, char **argv)
{
    static const char *const fields[] = {"identity", "uid", "mode", "snapshot", "size"};
    struct stat st;
    int field, written;

    if (argc != 3)
        return 2;
    for (field = 0; field < 5; ++field)
        if (strcmp(argv[1], fields[field]) == 0)
            break;
    if (field == 5)
        return 2;

    if ((field == 0 ? stat(argv[2], &st) : lstat(argv[2], &st)) != 0) {
        /* Имя может появиться снова до следующей shell-проверки. */
        int status = errno == ENOENT ? 3 : 1;
        perror(argv[2]);
        return status;
    }

    switch (field) {
    case 0:
        written = printf("%" PRIuMAX ":%" PRIuMAX "\n", (uintmax_t)st.st_dev,
                         (uintmax_t)st.st_ino);
        break;
    case 1:
        written = printf("%" PRIuMAX "\n", (uintmax_t)st.st_uid);
        break;
    case 2:
        written = printf("%" PRIuMAX ":%o\n", (uintmax_t)st.st_uid,
                         (unsigned)(st.st_mode & 07777));
        break;
    case 3:
        written = printf("%" PRIuMAX ":%o:%" PRIdMAX "\n", (uintmax_t)st.st_uid,
                         (unsigned)(st.st_mode & 07777), (intmax_t)st.st_size);
        break;
    default:
        written = printf("%" PRIdMAX "\n", (intmax_t)st.st_size);
        break;
    }
    return written < 0 || fflush(stdout) == EOF;
}
