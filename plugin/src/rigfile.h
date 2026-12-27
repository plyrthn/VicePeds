#pragma once
// A character's .rig file (beside its .character): which bones jiggle and which move the face. One record a line:
//   anchor <name> <bone0> <bone1> <bone2> <9 rest positions> <9 parent bone axes>
//   spring <bone> <anchor> <x y z> <stiffness> <damping> <gravity> <limit> <gain>
//   driver <bone>                          (face bones, moved against the anchor called "head")
//   shape <name> <x y z for every driver>  ("vrc.blink" and "vrc.v_*" are blinked and spoken)
// Positions are in the model's space, metres. Lines starting with # are comments.
#include <sstream>
#include <string>
#include <vector>

namespace rigfile {

struct Vec {
    float x = 0, y = 0, z = 0;
};
struct Anchor {
    std::string name, bone[3];
    Vec rest[3], axes[3];
};
struct Spring {
    std::string bone;
    int anchor;
    Vec rest;
    float stiff, damp, gravity, limit, gain;
};
struct Shape {
    std::string name;
    std::vector<Vec> move;  // one per driver
};
struct Part {
    std::string name, bone;  // a toggle: hidden by shrinking the bone its mesh hangs on
};
struct Rig {
    std::vector<Part> parts;
    std::vector<Anchor> anchors;
    std::vector<Spring> springs;
    std::vector<std::string> drivers;
    std::vector<Shape> shapes;
    int anchor(const std::string& name) const {
        for (size_t i = 0; i < anchors.size(); i++)
            if (anchors[i].name == name) return static_cast<int>(i);
        return -1;
    }
};

inline std::istream& operator>>(std::istream& in, Vec& v) { return in >> v.x >> v.y >> v.z; }

// "" when the text reads as a rig, else what is wrong and on which line.
inline std::string parse(const std::string& text, Rig* out) {
    Rig rig;
    std::istringstream lines(text);
    std::string line;
    for (int number = 1; std::getline(lines, line); number++) {
        std::istringstream in(line);
        std::string kind;
        if (!(in >> kind) || kind[0] == '#') continue;
        const auto bad = [&](const char* why) { return "line " + std::to_string(number) + ": " + why; };
        if (kind == "anchor") {
            Anchor a;
            in >> a.name >> a.bone[0] >> a.bone[1] >> a.bone[2];
            for (Vec& v : a.rest) in >> v;
            for (Vec& v : a.axes) in >> v;
            if (!in) return bad("an anchor needs a name, 3 bones and 18 numbers");
            rig.anchors.push_back(a);
        } else if (kind == "spring") {
            Spring s{};
            std::string at;
            in >> s.bone >> at >> s.rest >> s.stiff >> s.damp >> s.gravity >> s.limit >> s.gain;
            s.anchor = rig.anchor(at);
            if (!in || s.anchor < 0 || s.limit <= 0) return bad("a spring needs a bone, a known anchor and 8 numbers, limit above 0");
            rig.springs.push_back(s);
        } else if (kind == "driver") {
            std::string bone;
            if (!(in >> bone) || !rig.shapes.empty()) return bad("drivers need a bone and come before the shapes");
            rig.drivers.push_back(bone);
        } else if (kind == "shape") {
            Shape s;
            in >> s.name;
            s.move.resize(rig.drivers.size());
            for (Vec& v : s.move) in >> v;
            if (!in) return bad("a shape needs 3 numbers for every driver");
            rig.shapes.push_back(s);
        } else if (kind == "part") {
            Part p;
            if (!(in >> p.name >> p.bone)) return bad("a part needs a name and a bone");
            rig.parts.push_back(p);
        } else {
            return bad("unknown record");
        }
    }
    if (!rig.drivers.empty() && rig.anchor("head") < 0) return "drivers need an anchor called head";
    if (rig.springs.empty() && rig.drivers.empty() && rig.parts.empty()) return "nothing to move";
    *out = std::move(rig);
    return "";
}

}  // namespace rigfile
