#include <cstdio>

#include "rigfile.h"

int main() {
    const std::string good =
        "# test\n"
        "anchor head a b c 0 0 0 1 0 0 0 1 0 1 0 0 0 1 0 0 0 1\r\n"
        "spring tail head 1 2 3 190 17 1.5 0.02 1\n"
        "driver jaw\n"
        "shape vrc.blink 0 0 -0.01\n";
    int failed = 0;
    const auto check = [&](bool ok, const char* what) {
        if (!ok) std::printf("failed: %s\n", what), failed = 1;
    };
    rigfile::Rig rig;
    check(rigfile::parse(good, &rig).empty(), "a good file reads");
    check(rig.springs.size() == 1 && rig.springs[0].anchor == 0 && rig.shapes.size() == 1 && rig.shapes[0].move[0].z < 0, "its records");
    check(!rigfile::parse("spring tail nowhere 1 2 3 1 1 1 1 1\n", &rig).empty(), "an unknown anchor is refused");
    check(!rigfile::parse(good + "shape short 1\n", &rig).empty(), "a short shape is refused");
    check(!rigfile::parse("", &rig).empty(), "an empty file is refused");
    check(rigfile::parse("part hat PH_Look\n", &rig).empty() && rig.parts.size() == 1, "a part alone is a rig");
    return failed;
}
