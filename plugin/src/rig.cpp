#include "rig.h"

#include <mmdeviceapi.h>
#include <audioclient.h>

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstdlib>

#include "natives.h"
#include "rigfile.h"
#include "util.h"

namespace rig {

Settings settings;

namespace {

int partOf(const std::string& bone) {
    if (bone.find("Breast") != std::string::npos) return 0;
    return bone.find("Waist") != std::string::npos ? 1 : 2;
}

using rigfile::Vec;

Vec operator+(Vec a, Vec b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
Vec operator-(Vec a, Vec b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
Vec operator*(Vec a, float s) { return {a.x * s, a.y * s, a.z * s}; }
float dot(Vec a, Vec b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
float len(Vec a) { return std::sqrt(dot(a, a)); }
Vec norm(Vec a) {
    const float l = len(a);
    return l > 1e-6f ? a * (1 / l) : Vec{};
}
Vec cross(Vec a, Vec b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
struct Mat {
    Vec c[3];
};
Vec mul(const Mat& m, Vec v) { return m.c[0] * v.x + m.c[1] * v.y + m.c[2] * v.z; }
Vec tmul(const Mat& m, Vec v) { return {dot(m.c[0], v), dot(m.c[1], v), dot(m.c[2], v)}; }
Mat basis(Vec a, Vec b, Vec c) {
    const Vec x = norm(b - a), z = norm(cross(x, c - a));
    return {{x, cross(z, x), z}};
}

using BoneSet = BOOL (*)(Entity, int, float, float, float, float, float, float);
using BoneClear = void (*)(Entity, int);
BoneSet boneSet;
BoneClear boneClear;

int tagOf(const std::string& name) {
    uint32_t h = 0;
    for (char ch : name) {
        const char c = ch >= 'a' && ch <= 'z' ? static_cast<char>(ch - 32) : ch;
        h = (h << 4) + static_cast<uint8_t>(c);
        const uint32_t g = h & 0xF0000000u;
        if (g) h ^= g >> 24;
        h &= ~g;
    }
    return static_cast<int>(h % 0xFE8F + 0x170);
}

// ---- microphone: loudness and a rough spectrum, only while switched on ----
std::atomic<bool> g_wantMic{false}, g_quit{false}, g_micFailed{false};
std::atomic<float> g_level{0}, g_bright{0};
HANDLE g_micThread;

DWORD WINAPI micThread(LPVOID) {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    IAudioClient* client = nullptr;
    IAudioCaptureClient* capture = nullptr;
    WAVEFORMATEX* format = nullptr;
    while (!g_quit) {
        if (g_wantMic && !client) {
            IMMDeviceEnumerator* all = nullptr;
            IMMDevice* device = nullptr;
            const bool ok = SUCCEEDED(CoCreateInstance(__uuidof(MMDeviceEnumerator), nullptr, CLSCTX_ALL, __uuidof(IMMDeviceEnumerator), reinterpret_cast<void**>(&all)))
                && SUCCEEDED(all->GetDefaultAudioEndpoint(eCapture, eCommunications, &device))
                && SUCCEEDED(device->Activate(__uuidof(IAudioClient), CLSCTX_ALL, nullptr, reinterpret_cast<void**>(&client)))
                && SUCCEEDED(client->GetMixFormat(&format))
                && SUCCEEDED(client->Initialize(AUDCLNT_SHAREMODE_SHARED, 0, 2000000, 0, format, nullptr))
                && SUCCEEDED(client->GetService(__uuidof(IAudioCaptureClient), reinterpret_cast<void**>(&capture)))
                && SUCCEEDED(client->Start()) && format->wBitsPerSample == 32;
            if (device) device->Release();
            if (all) all->Release();
            if (!ok) g_micFailed = true, g_wantMic = false;
        }
        if (!g_wantMic && client) {
            client->Stop();
            if (capture) capture->Release();
            client->Release();
            CoTaskMemFree(format);
            client = nullptr, capture = nullptr, format = nullptr;
            g_level = 0;
        }
        UINT32 n = 0;
        while (client && capture && SUCCEEDED(capture->GetNextPacketSize(&n)) && n) {
            BYTE* data;
            DWORD flags;
            if (FAILED(capture->GetBuffer(&data, &n, &flags, nullptr, nullptr))) break;
            const float* s = reinterpret_cast<const float*>(data);
            const int step = format->nChannels;
            double sum = 0, diff = 0;
            float last = 0;
            for (UINT32 i = 0; i < n && !(flags & AUDCLNT_BUFFERFLAGS_SILENT); ++i) {
                const float v = s[i * step];
                sum += v * v;
                diff += (v - last) * (v - last);
                last = v;
            }
            g_level = n ? static_cast<float>(std::sqrt(sum / n)) : 0.f;
            g_bright = sum > 1e-9 ? static_cast<float>(std::sqrt(diff / sum)) : 0.f;  // rises with the pitch of the energy
            capture->ReleaseBuffer(n);
        }
        Sleep(10);
    }
    CoUninitialize();
    return 0;
}

// ---- the loaded rig and its motion ----
struct Motion {
    Vec p, v;          // offset from the target
    Vec last, vt;      // previous target and its smoothed velocity
    bool live = false;
};
struct Frame {
    Vec origin;
    Mat toWorld;
    bool ok;
};

rigfile::Rig g_rig;
std::wstring g_path;
std::vector<Motion> g_motion;
std::vector<float> g_weight;
std::vector<bool> g_hidden;   // by part
int g_expression = -1;        // the shape held as an expression, or none
std::vector<Frame> g_frames;  // one read per anchor per frame
Ped g_ped{};                  // the ped whose bones are being driven
double g_clock = 0, g_nextBlink = 3;

void release() {
    if (!g_ped.valid() || !boneClear || !ENTITY::DOES_ENTITY_EXIST(g_ped)) {
        g_ped = Ped{};
        return;
    }
    for (const rigfile::Spring& s : g_rig.springs) boneClear(g_ped, tagOf(s.bone));
    for (const std::string& d : g_rig.drivers) boneClear(g_ped, tagOf(d));
    for (const rigfile::Part& p : g_rig.parts) boneClear(g_ped, tagOf(p.bone));
    g_ped = Ped{};
}

}  // namespace

bool swings(int part) {
    for (const rigfile::Spring& s : g_rig.springs)
        if (partOf(s.bone) == part) return true;
    return false;
}

namespace {

void load(const std::wstring& path) {
    release();
    g_path = path;
    g_rig = rigfile::Rig{};
    if (path.empty()) return;
    FILE* f = nullptr;
    if (_wfopen_s(&f, path.c_str(), L"rb") || !f) return;  // a character without a rig
    std::string text;
    char buffer[4096];
    for (size_t n; text.size() < (1u << 20) && (n = fread(buffer, 1, sizeof buffer, f)) > 0;) text.append(buffer, n);
    fclose(f);
    const std::string why = rigfile::parse(text, &g_rig);
    if (!why.empty()) notifyf("Rig file not used, %s", why.c_str());
    g_motion.assign(g_rig.springs.size(), Motion{});
    g_weight.assign(g_rig.shapes.size(), 0.f);
    g_hidden.assign(g_rig.parts.size(), false);
    g_expression = -1;
    if (settings.hold > static_cast<int>(g_rig.shapes.size())) settings.hold = 0;
}

Vec boneWorld(Ped ped, int index) {
    const Vector3 v = vh::invoke<Vector3>(0xCB97E35A7D305AF1ull, ped, index);  // GET_WORLD_POSITION_OF_ENTITY_BONE
    return {v.x, v.y, v.z};
}

const Frame& frameOf(Ped ped, int anchor) {
    Frame& f = g_frames[anchor];
    if (f.ok) return f;
    const rigfile::Anchor& a = g_rig.anchors[anchor];
    Vec w[3];
    for (int i = 0; i < 3; ++i) {
        const int k = vh::invoke<int>(0x41A551CEC0BD72F7ull, ped, tagOf(a.bone[i]));  // GET_PED_BONE_INDEX
        if (k < 0) return f;
        w[i] = boneWorld(ped, k);
    }
    const Mat world = basis(w[0], w[1], w[2]), model = basis(a.rest[0], a.rest[1], a.rest[2]);
    for (int i = 0; i < 3; ++i) {  // model direction -> world direction
        const Vec e{i == 0 ? 1.f : 0.f, i == 1 ? 1.f : 0.f, i == 2 ? 1.f : 0.f};
        f.toWorld.c[i] = mul(world, tmul(model, e));
    }
    f.origin = w[0] - mul(f.toWorld, a.rest[0]);  // world = origin + toWorld * model
    f.ok = true;
    return f;
}

void place(Ped ped, const std::string& bone, int anchor, Vec model) {
    const Vec* a = g_rig.anchors[anchor].axes;
    const auto clamp = [](float v) { return std::clamp(v, -0.9f, 0.9f); };
    boneSet(ped, tagOf(bone), clamp(dot(a[0], model)), clamp(dot(a[1], model)), clamp(dot(a[2], model)), 1, 1, 1);
}

void jiggle(Ped ped, float dt) {
    for (size_t n = 0; n < g_rig.springs.size(); ++n) {
        const rigfile::Spring& s = g_rig.springs[n];
        Motion& m = g_motion[n];
        const Frame& f = frameOf(ped, s.anchor);
        if (!f.ok) continue;
        const Vec target = f.origin + mul(f.toWorld, s.rest);
        if (!m.live || len(target - m.last) > 0.6f) m = Motion{{}, {}, target, {}, true};
        // only the smoothed acceleration drives the offset: game positions step unevenly, chasing them buzzes
        const Vec was = m.vt;
        if (dt > 1e-4f) m.vt = m.vt + ((target - m.last) * (1 / dt) - m.vt) * std::min(1.0f, dt * 12);
        m.last = target;
        Vec push = dt > 1e-4f ? (m.vt - was) * (1 / dt) : Vec{};
        const float hard = len(push);
        if (hard > 25) push = push * (25 / hard);
        const int part = partOf(s.bone);
        const float firm = settings.firm[part] / 100.0f;
        const float stiff = s.stiff * firm;
        // damping follows the stiffness, so firmness alone doesn't change how long it bounces
        const float damp = s.damp * std::sqrt(firm) * 100.0f / settings.bounce[part];
        for (int i = 0; i < 4; ++i) {
            const float h = dt / 4;
            const Vec accel = m.p * -stiff - m.v * damp - push + Vec{0, 0, -s.gravity};
            m.v = m.v + accel * h;
            m.p = m.p + m.v * h;
        }
        const float reach = len(m.p);
        const Vec lag = reach > 1e-6f ? m.p * (s.limit * std::tanh(reach / s.limit) / reach) : Vec{};  // soft stop
        place(ped, s.bone, s.anchor, tmul(f.toWorld, lag) * (s.gain * settings.jiggle / 100.0f));
    }
}

void face(Ped ped, float dt) {
    const int head = g_rig.anchor("head");
    if (head < 0 || g_rig.drivers.empty() || !frameOf(ped, head).ok) return;
    const float level = g_level.load(), bright = g_bright.load();
    const char* spoken = bright < 0.12f ? "vrc.v_ou" : bright < 0.22f ? "vrc.v_oh" : bright < 0.40f ? "vrc.v_aa"
                         : bright < 0.65f ? "vrc.v_ee" : bright < 0.95f ? "vrc.v_ih" : "vrc.v_ss";
    const double since = g_clock - g_nextBlink;
    const float blink = since < 0 ? 0.f : since < 0.07 ? static_cast<float>(since / 0.07) : std::max(0.0f, static_cast<float>(1 - (since - 0.1) / 0.1));
    if (since > 0.2) g_nextBlink = g_clock + 2 + rand() % 40 / 10.0;
    std::vector<Vec> sum(g_rig.drivers.size());
    for (size_t i = 0; i < g_rig.shapes.size(); ++i) {
        const rigfile::Shape& shape = g_rig.shapes[i];
        const bool blinks = shape.name == "vrc.blink";
        float want = blinks && g_expression < 0 ? blink : 0.f;  // an expression has its own lids
        if (settings.mic && level > 0.008f && shape.name == spoken) want = std::min(1.0f, (level - 0.008f) * 14);
        if (static_cast<int>(i) == g_expression) want = 1.f;
        if (settings.hold > 0) want = static_cast<int>(i) == settings.hold - 1 ? 1.f : 0.f;
        float& w = g_weight[i];
        w = blinks ? want : w + (want - w) * std::min(1.0f, dt * 18);
        for (size_t d = 0; d < sum.size(); ++d) sum[d] = sum[d] + shape.move[d] * (w * (blinks ? 1.5f : 1.0f));
    }
    for (size_t d = 0; d < sum.size(); ++d) place(ped, g_rig.drivers[d], head, sum[d]);
}

}  // namespace

std::string shapeName() {
    if (settings.hold <= 0 || settings.hold > static_cast<int>(g_rig.shapes.size())) return "Auto";
    return g_rig.shapes[settings.hold - 1].name;
}

std::vector<Choice> expressions() {
    std::vector<Choice> out;
    for (size_t i = 0; i < g_rig.shapes.size(); ++i)
        if (g_rig.shapes[i].name.rfind("vrc.x_", 0) == 0)
            out.push_back({static_cast<int>(i), g_rig.shapes[i].name.substr(6), static_cast<int>(i) == g_expression});
    return out;
}

void toggleExpression(int id) { g_expression = g_expression == id ? -1 : id; }

std::vector<Choice> parts() {
    std::vector<Choice> out;
    for (size_t i = 0; i < g_rig.parts.size(); ++i) out.push_back({static_cast<int>(i), g_rig.parts[i].name, !g_hidden[i]});
    return out;
}

void togglePart(int id) {
    if (id < 0 || id >= static_cast<int>(g_hidden.size())) return;
    g_hidden[id] = !g_hidden[id];
    if (!g_hidden[id] && g_ped.valid() && boneClear) boneClear(g_ped, tagOf(g_rig.parts[id].bone));
}

void nextShape() { settings.hold = (settings.hold + 1) % (static_cast<int>(g_rig.shapes.size()) + 1); }

void tick(const std::wstring& path) {
    if (!boneSet) {
        const HMODULE hook = GetModuleHandleW(L"ViceHook.dll");
        boneSet = reinterpret_cast<BoneSet>(GetProcAddress(hook, "pedBoneTransformSet"));
        boneClear = reinterpret_cast<BoneClear>(GetProcAddress(hook, "pedBoneTransformClear"));
        if (!boneSet || !boneClear) return;
    }
    if (path != g_path) load(path);
    const bool loaded = !g_rig.springs.empty() || !g_rig.drivers.empty() || !g_rig.parts.empty();
    const bool active = settings.on && loaded;

    g_wantMic = active && settings.mic;
    if (g_wantMic && !g_micThread) g_micThread = CreateThread(nullptr, 0, micThread, nullptr, 0, nullptr);
    if (g_micFailed.exchange(false)) settings.mic = false, notifyf("The microphone could not be opened");


    static LARGE_INTEGER freq, then;
    LARGE_INTEGER at;
    if (!freq.QuadPart) QueryPerformanceFrequency(&freq), QueryPerformanceCounter(&then);
    QueryPerformanceCounter(&at);
    const float dt = std::min(0.05f, static_cast<float>(at.QuadPart - then.QuadPart) / freq.QuadPart);
    then = at;
    g_clock += dt;

    if (!active) {
        release();
        for (Motion& m : g_motion) m.live = false;
        return;
    }
    const Ped ped = PLAYER::PLAYER_PED_ID();
    if (!ped.valid()) return;
    if (ped.a != g_ped.a || ped.b != g_ped.b) {
        release();
        for (Motion& m : g_motion) m.live = false;
        g_ped = ped;
    }
    g_frames.assign(g_rig.anchors.size(), Frame{});
    jiggle(ped, dt);
    face(ped, dt);
    for (size_t i = 0; i < g_rig.parts.size(); ++i)
        if (g_hidden[i]) boneSet(ped, tagOf(g_rig.parts[i].bone), 0, 0, 0, 0.001f, 0.001f, 0.001f);
}

void shutdown() {
    g_quit = true;
    g_wantMic = false;
    if (g_micThread) {
        WaitForSingleObject(g_micThread, 500);
        CloseHandle(g_micThread);
        g_micThread = nullptr;
    }
}

}  // namespace rig

// ViceHook calls this before it unloads a plugin for a reload.
extern "C" __declspec(dllexport) void vhShutdown() { rig::shutdown(); }
