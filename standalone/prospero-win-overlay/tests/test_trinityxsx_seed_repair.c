/* SPDX-License-Identifier: MIT */
#include "../native/trinityxsx_seed_repair.h"

#include <assert.h>

#define HEAD "WINE REGISTRY Version 2\n;; All keys relative to REGISTRY\\\\Machine\n\n#arch=win64\n\n"
#define SOUND "[Software\\\\Classes\\\\Wow6432Node\\\\CLSID\\\\{BCDE0395}\\\\InprocServer32] 1798684170\n" \
              "#time=1\n@=\"C:\\\\windows\\\\system32\\\\mmdevapi.dll\"\n\"Data\"=hex:01,\\\n  02\n\n"
#define SETUP "[Software\\\\Wow6432Node\\\\Microsoft] 1798684170\n#time=2\n\"a\"=\"seed\"\n\n"

static void put(const char *path, const char *text, size_t size) { assert(!trinityxsx_write_whole(path, text, size)); }

static int same(const char *path, const char *text)
{
    size_t size = 0;
    char *have = trinityxsx_read_whole(path, &size);
    int equal = have && size == strlen(text) && !memcmp(have, text, size);
    free(have);
    return equal;
}

static void test_registry(void)
{
    static const char seed[] = HEAD "[Software\\\\Classes\\\\CLSID\\\\{64}] 1\n@=\"64-bit\"\n\n" SOUND SETUP
                               "[Software\\\\Wow6432NodeOther] 1\n\"no\"=\"no\"\n\n";
    /* the user's own values stay, whatever the case of the key, also a value that looks like a key */
    static const char have[] = HEAD "[Software\\\\WOW6432Node\\\\Microsoft] 5\n\"a\"=\"user\"\n\"b\"=\"[x]\"\n\n"
                               "[Software\\\\GOG.com] 6\n\"path\"=\"D:\\\\\"\n\n";
    static const char want[] = HEAD "[Software\\\\WOW6432Node\\\\Microsoft] 5\n\"a\"=\"user\"\n\"b\"=\"[x]\"\n\n"
                               "[Software\\\\GOG.com] 6\n\"path\"=\"D:\\\\\"\n\n" SOUND;
    put("seed.reg", seed, sizeof(seed) - 1);
    put("have.reg", have, sizeof(have) - 1);
    assert(trinityxsx_repair_registry("seed.reg", "have.reg", "backup.reg") == 1);
    assert(same("have.reg", want) && same("backup.reg", have));
    /* a second time there is nothing to do, and the backup of the first stays */
    assert(trinityxsx_repair_registry("seed.reg", "have.reg", "backup.reg") == 0);
    assert(same("have.reg", want) && same("backup.reg", have));
    /* no newline at the end of the file */
    put("have.reg", have, sizeof(have) - 3);
    assert(trinityxsx_repair_registry("seed.reg", "have.reg", "backup.reg") == 1 && same("have.reg", want));
    /* a damaged registry is left alone */
    put("have.reg", "garbage", 7);
    errno = 0;
    assert(trinityxsx_repair_registry("seed.reg", "have.reg", "backup.reg") == -1 && errno == EINVAL);
    assert(same("have.reg", "garbage"));
    put("have.reg", "", 0);
    assert(trinityxsx_repair_registry("seed.reg", "have.reg", "backup.reg") == -1 && errno == EINVAL);
    unlink("have.reg");
    assert(trinityxsx_repair_registry("seed.reg", "have.reg", "backup.reg") == -1 && errno == ENOENT);
    unlink("seed.reg");
    unlink("backup.reg");
}

static void test_builtin(void)
{
    char dll[256] = "MZ";
    put("a.dll", dll, sizeof(dll));
    assert(trinityxsx_wine_builtin("a.dll") == 0);
    memcpy(dll + 0x40, "Wine builtin DLL", 17);
    put("a.dll", dll, sizeof(dll));
    assert(trinityxsx_wine_builtin("a.dll") == 1);
    memcpy(dll + 0x40, "Wine placeholder DLL", 21);
    put("a.dll", dll, sizeof(dll));
    assert(trinityxsx_wine_builtin("a.dll") == 1);
    put("a.dll", dll, 20);
    assert(trinityxsx_wine_builtin("a.dll") == -1);
    put("a.dll", "text", 4);
    assert(trinityxsx_wine_builtin("a.dll") == -1);
    unlink("a.dll");
    assert(trinityxsx_wine_builtin("a.dll") == -1);
}

int main(int argc, char **argv)
{
    if (argc == 4) { /* a real pair of files: seed, registry, backup */
        printf("added %d\n", trinityxsx_repair_registry(argv[1], argv[2], argv[3]));
        return 0;
    }
    test_registry();
    test_builtin();
    return 0;
}
