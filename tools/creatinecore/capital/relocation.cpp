#include "../gpc/native_probe.h"
#include "../religion/native.h"
#include "CCore_Shared.h"

#include <algorithm>
#include <stdexcept>
#include <unordered_set>

namespace {
using gpc_probe_native::Identity;
using gpc_probe_native::World;
using state_religion_native::Read32;

constexpr DWORD triggerCarrier = 0xa307e8; // CHasCountryFlagTrigger
constexpr DWORD effectCarrier = 0xa2bae8; // CAssimilateEffect
constexpr DWORD capitalExecute = 0x47db70;
void* triggerTable[17]{};
void* effectTable[15]{};
bool ready = false;
DWORD traceTag = 0;

struct Scan {
    World world{};
    Identity identity{};
    DWORD country = 0;
    DWORD capital = 0;
    std::vector<DWORD> candidates;
};

struct Counts {
    unsigned examined = 0;
    unsigned nonColonial = 0;
    unsigned totalPassed = 0;
    unsigned capitalCultureReads = 0;
};

DWORD Province(const World& world, DWORD id, const Identity& identity) {
    if (!id || id >= world.provinceCount)
        throw std::runtime_error("province index");
    const DWORD province = Read32(world.provinces + id * 4);
    Identity owner{};
    if (!province || Read32(province + 0x58) != id ||
        !state_religion_native::Read(province + 0x128, &owner, sizeof(owner)) ||
        owner.tag != identity.tag || owner.index != identity.index)
        throw std::runtime_error("province or owner identity");
    return province;
}

struct Cultures {
    DWORD entries;
    DWORD count;

    DWORD Index(DWORD culture) const {
        if (!culture) throw std::runtime_error("missing culture");
        const DWORD index = Read32(culture + 8);
        if (index >= count || Read32(entries + index * 4) != culture)
            throw std::runtime_error("culture index");
        return index;
    }
};

Cultures ReadCultures() {
    const DWORD manager = Read32(g_base + 0xe587e8);
    const DWORD begin = Read32(manager + 0xc);
    const DWORD end = Read32(manager + 0x10);
    const DWORD count = Read32(g_base + 0xe58a20);
    if (!begin || end < begin || !count || count > 65536 || end - begin != count * 4)
        throw std::runtime_error("culture registry");
    return {begin, count};
}

DWORD Residents(DWORD array, DWORD total, DWORD culture) {
    if (!total) return 0;
    if (!array) throw std::runtime_error("missing demographic aggregate");
    const DWORD population = Read32(array + culture * 4);
    if (population > total) throw std::runtime_error("cultural population exceeds total");
    return population;
}

uint64_t CapitalResidents(const Scan& scan, DWORD capital, DWORD total, DWORD primary,
                          const Cultures& cultures) {
    if (!total) return 0;
    const DWORD array = Read32(capital + 0x1f0);
    uint64_t population = Residents(array, total, primary);
    std::unordered_set<DWORD> counted{primary};
    const DWORD count = Read32(scan.country + 0xe5c);
    DWORD node = Read32(scan.country + 0xe54), previous = 0;
    if (count > cultures.count) throw std::runtime_error("accepted culture count");
    for (DWORD n = 0; n < count; ++n) {
        DWORD fields[3]{};
        if (!state_religion_native::Read(node, fields, sizeof(fields)) || fields[1] != previous)
            throw std::runtime_error("accepted culture list");
        const DWORD index = cultures.Index(fields[0]);
        if (counted.insert(index).second) population += Residents(array, total, index);
        previous = node;
        node = fields[2];
    }
    if (node || previous != Read32(scan.country + 0xe58) || population > total)
        throw std::runtime_error("accepted culture aggregate");
    return population;
}

uint64_t MinimumPopulation(uint64_t baseline) {
    return baseline ? baseline * 10 : 1;
}

bool FindCandidates(void* context, bool firstOnly, Scan& scan) {
    const DWORD scope = reinterpret_cast<DWORD>(context);
    if (!scope || Read32(scope + 0x10) || Read32(scope + 0x18))
        return false;
    const DWORD pop = Read32(scope + 0x14);
    if (pop && pop != Read32(g_base + 0xe58a10)) return false;
    scan.identity = {Read32(scope + 8), Read32(scope + 0xc)};
    if (!scan.identity.index) return false;
    if (!gpc_probe_native::GetWorld(g_base, &scan.world))
        throw std::runtime_error("world unavailable");
    scan.country = state_religion_native::CountryAt(g_base, scan.identity.index, scan.identity.tag);
    const DWORD begin = Read32(scan.country + 0x9d8);
    const DWORD end = Read32(scan.country + 0x9dc);
    if (end < begin || (end - begin) % 4 || (end != begin && !begin) ||
        (end - begin) / 4 > scan.world.provinceCount)
        throw std::runtime_error("owned province vector");
    if ((end - begin) / 4 < 2) return false;
    scan.capital = Read32(scan.country + 0xbe4);
    if (!scan.capital) return false;

    const DWORD capital = Province(scan.world, scan.capital, scan.identity);
    const DWORD capitalTotal = Read32(capital + 0x1a8);
    const uint64_t minimumTotal = MinimumPopulation(capitalTotal);
    uint64_t minimumPrimary = 0;
    DWORD primary = 0;
    Counts counts;
    bool found = false;
    for (DWORD at = begin; at != end; at += 4) {
        const DWORD id = Read32(at);
        if (id == scan.capital) continue;
        ++counts.examined;
        const DWORD province = Province(scan.world, id, scan.identity);
        const DWORD state = Read32(province + 0x188);
        if (!state || static_cast<LONG>(Read32(state + 0x84)) > 0) continue;
        ++counts.nonColonial;
        const DWORD total = Read32(province + 0x1a8);
        if (total < minimumTotal) continue;
        ++counts.totalPassed;

        // Только после первых двух фильтров. Даже нулевая база даёт порог 1.
        if (!minimumPrimary) {
            const auto cultures = ReadCultures();
            primary = cultures.Index(Read32(scan.country + 0xe64));
            minimumPrimary = MinimumPopulation(CapitalResidents(scan, capital, capitalTotal, primary, cultures));
            ++counts.capitalCultureReads;
        }
        if (Residents(Read32(province + 0x1f0), total, primary) < minimumPrimary) continue;
        found = true;
        if (firstOnly) break;
        scan.candidates.push_back(id);
    }

    if (traceTag && traceTag == scan.identity.tag)
        Log("CapitalRelocation: scan tag=%.3s trigger=%d capital=%lu total_min=%llu primary_min=%llu "
            "capital_total_reads=1 capital_culture_reads=%u examined=%u non_colonial=%u total_passed=%u found=%d candidates=%u",
            reinterpret_cast<const char*>(&scan.identity.tag), firstOnly, scan.capital,
            minimumTotal, minimumPrimary, counts.capitalCultureReads, counts.examined,
            counts.nonColonial, counts.totalPassed, found, static_cast<unsigned>(scan.candidates.size()));
    return found;
}

DWORD Draw(DWORD& seed, DWORD count) {
    // CRandomOwnedEffect uses the LCG at scope+0x40. Its full-period state can
    // be used directly, with rejection to avoid reducing a partial interval.
    const DWORD cutoff = (0u - count) % count;
    do {
        seed = seed * 214013u + 2531011u;
    } while (seed < cutoff);
    return seed % count;
}

bool ApplyCapital(void* context, DWORD id) {
    DWORD argument[9]{};
    argument[8] = id * 1000; // Identifiers in numeric effects use fixed-point ×1000.
    using Execute = void(__thiscall*)(void*, void*, int);
    __try {
        reinterpret_cast<Execute>(g_base + capitalExecute)(argument, context, 0);
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) { return false; }
}

void ValidateCore(const Scan& scan, DWORD province, DWORD id, unsigned& present) {
    unsigned reverse = 0;
    if (!gpc_probe_native::CoreCount(scan.world, province, scan.identity.index, &present) ||
        !gpc_probe_native::ReverseCoreCount(scan.world, scan.country, id, &reverse) ||
        present != reverse || present > 1)
        throw std::runtime_error("inconsistent core links");
}

void __fastcall ExecuteRelocation(void* self, void*, void* context, int) {
    try {
        if (!Read32(reinterpret_cast<DWORD>(self) + 0x20)) return;
        Scan scan;
        if (!FindCandidates(context, false, scan)) return;
        std::sort(scan.candidates.begin(), scan.candidates.end());
        if (std::adjacent_find(scan.candidates.begin(), scan.candidates.end()) != scan.candidates.end())
            throw std::runtime_error("duplicate candidate");

        auto& currentSeed = *reinterpret_cast<DWORD*>(static_cast<char*>(context) + 0x40);
        DWORD nextSeed = currentSeed;
        const DWORD selected = scan.candidates.size() == 1 ? 0 :
            Draw(nextSeed, static_cast<DWORD>(scan.candidates.size()));
        const DWORD id = scan.candidates[selected];
        const DWORD province = Province(scan.world, id, scan.identity);
        unsigned present = 0;
        ValidateCore(scan, province, id, present);
        if (Read32(scan.country + 0xbe4) != scan.capital)
            throw std::runtime_error("capital changed during scan");

        currentSeed = nextSeed;
        if (!present && !gpc_probe_native::InvokeAddCore(g_base + 0xb61a0, province, &scan.identity, scan.country))
            throw std::runtime_error("native add_core failed");
        ValidateCore(scan, province, id, present);
        if (present != 1 || !ApplyCapital(context, id) || Read32(scan.country + 0xbe4) != id)
            throw std::runtime_error("relocation incomplete after native mutation");
        Log("CapitalRelocation: applied tag=%.3s old=%lu new=%lu candidates=%u",
            reinterpret_cast<const char*>(&scan.identity.tag), scan.capital, id,
            static_cast<unsigned>(scan.candidates.size()));
    } catch (const std::exception& error) {
        Log("CapitalRelocation: effect rejected: %s", error.what());
    }
}

bool __fastcall Evaluate(void* self, void*, void* context) {
    try {
        // The stock flag carrier retains the original scalar as a game string.
        const DWORD value = reinterpret_cast<DWORD>(self) + 0x1c;
        if (Read32(value + 0x10) != 3 || Read32(value + 0x14) >= 16 ||
            (Read32(value) & 0x00ffffff) != 0x00736579)
            return false;
        Scan scan;
        return FindCandidates(context, true, scan);
    } catch (const std::exception& error) {
        static volatile LONG logged = 0;
        if (InterlockedIncrement(&logged) <= 5)
            Log("CapitalRelocation: trigger rejected: %s", error.what());
        return false;
    }
}

void Text(void* output, const char* key) {
    if (output && !CoreLocalizeKeyToGameString(key, output)) {
        auto* text = static_cast<state_religion_native::GameString*>(output);
        state_religion_native::InitString(text);
        state_religion_native::SetString(g_base, text, key);
    }
}

void* __fastcall TriggerTooltip(void*, void*, void* output, void*, int negate, int) {
    Text(output, (negate & 0xff) ? "CC_CAPITAL_RELOCATION_CONDITION_NOT" :
        "CC_CAPITAL_RELOCATION_CONDITION");
    return output;
}

void* __fastcall EffectTooltip(void*, void*, void* output,
    uintptr_t, uintptr_t a2, uintptr_t a3, uintptr_t a4, uintptr_t a5,
    uintptr_t a6, uintptr_t a7, uintptr_t, uintptr_t) {
    DWORD argument[6] = {a2, a3, a4, a5, a6, a7};
    __try {
        Text(output, "CC_CAPITAL_RELOCATION_EFFECT");
        return output;
    } __finally {
        CoreFreeGameString(argument);
    }
}

void ParseInactiveEffect(void* self, void* edx, void* ctx, tCoreEffectFactory original) {
    auto* token = reinterpret_cast<DWORD*>(static_cast<char*>(ctx) + 0x228);
    const DWORD saved = *token;
    *token = 0;
    __try { original(self, edx, ctx, 0xa5b); }
    __finally { *token = saved; }
}
}

bool PrepareCapitalRelocation() {
    if (ready) return true;
    const unsigned char execute[] = {0x55, 0x8b, 0xec, 0x83, 0xec, 0x08,
        0x8b, 0x45, 0x08, 0x8b, 0x50, 0x08, 0x8b, 0x40, 0x0c, 0x8b, 0x49, 0x20};
    const unsigned char ret8[] = {0xc2, 0x08, 0x00};
    ready = state_religion_native::ExecutableMatches() &&
        state_religion_native::Contracts(g_base) &&
        gpc_probe_native::Contracts(g_base, true) &&
        gpc_probe_native::Signature(g_base, capitalExecute, execute, sizeof(execute)) &&
        gpc_probe_native::Signature(g_base, 0x47dc14, ret8, sizeof(ret8)) &&
        state_religion_native::Read(g_base + triggerCarrier - 4, triggerTable, sizeof(triggerTable)) &&
        state_religion_native::Read(g_base + effectCarrier - 4, effectTable, sizeof(effectTable)) &&
        triggerTable[7] == reinterpret_cast<void*>(g_base + 0x4ccb90) &&
        triggerTable[11] == reinterpret_cast<void*>(g_base + 0x4ccbf0);
    if (ready) {
        triggerTable[7] = reinterpret_cast<void*>(&Evaluate);
        triggerTable[11] = reinterpret_cast<void*>(&TriggerTooltip);
        effectTable[10] = reinterpret_cast<void*>(&EffectTooltip);
        effectTable[12] = reinterpret_cast<void*>(&ExecuteRelocation);
        char tag[4]{};
        if (GetEnvironmentVariableA("VIC2_TEST_SESSION", nullptr, 0) &&
            GetEnvironmentVariableA("VIC2_CAPITAL_TRACE_TAG", tag, sizeof(tag)) == 3)
            memcpy(&traceTag, tag, sizeof(tag));
    }
    Log("CapitalRelocation: native contracts ready=%d", ready);
    return ready;
}

bool CaptureCapitalRelocationTrigger(void* self, void* edx, void* ctx, int,
                                    tCoreEffectFactory original) {
    if (!ready || !ctx || _stricmp(static_cast<const char*>(ctx) + 0x24, "has_capital_relocation_candidate"))
        return false;
    try {
        const DWORD parent = reinterpret_cast<DWORD>(self);
        const DWORD before = Read32(parent + 0x0c);
        original(self, edx, ctx, 0x40a); // has_country_flag carrier
        const DWORD end = Read32(parent + 0x0c);
        if (!end || end == before || end <= Read32(parent + 8))
            throw std::runtime_error("trigger carrier missing");
        const DWORD trigger = Read32(end - 4);
        if (Read32(trigger) != g_base + triggerCarrier)
            throw std::runtime_error("trigger carrier class");
        *reinterpret_cast<void***>(trigger) = &triggerTable[1];
        static bool logged = false;
        if (!logged) Log("CapitalRelocation: trigger registered");
        logged = true;
    } catch (const std::exception& error) {
        Log("CapitalRelocation: trigger parse rejected: %s", error.what());
    }
    return true;
}

bool CaptureCapitalRelocationEffect(void* self, void* edx, void* ctx, int,
                                   tCoreEffectFactory original) {
    if (!ready || !ctx || _stricmp(static_cast<const char*>(ctx) + 0x24, "relocate_capital_to_eligible_province"))
        return false;
    try {
        const DWORD parent = reinterpret_cast<DWORD>(self);
        const DWORD before = Read32(parent + 0xc);
        const bool yes = !_stricmp(static_cast<const char*>(ctx) + 0x22c, "yes");
        ParseInactiveEffect(self, edx, ctx, original);
        const DWORD node = Read32(parent + 0xc);
        if (!node || node == before) throw std::runtime_error("effect carrier missing");
        const DWORD effect = Read32(node);
        if (Read32(effect) != g_base + effectCarrier)
            throw std::runtime_error("effect carrier class");
        *reinterpret_cast<void***>(effect) = &effectTable[1];
        *reinterpret_cast<DWORD*>(effect + 0x20) = yes ? 1 : 0;
        static bool logged = false;
        if (!logged) Log("CapitalRelocation: effect registered");
        logged = true;
    } catch (const std::exception& error) {
        Log("CapitalRelocation: effect parse rejected: %s", error.what());
    }
    return true;
}
