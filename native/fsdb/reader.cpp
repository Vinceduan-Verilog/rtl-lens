// One request per process. The Linux caller installs resource limits before exec.
#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cstddef>
#include <memory>
#include <new>
#include <optional>
#include <string>
#include <string_view>
#include <vector>
#include <fcntl.h>
#ifdef RTL_LENS_BOUNDED_PORTS
#include <sys/stat.h>
#endif
#include <unistd.h>
#ifdef _WIN32
#include <io.h>
#endif

// Some Reader releases use these macros in the public header.
#ifndef TRUE
#define TRUE true
#endif
#ifndef FALSE
#define FALSE false
#endif
#include <ffrAPI.h>

namespace {
using Time = std::uint64_t;
using View = std::string_view;
constexpr unsigned max_signals = 16, max_width = 4096, max_changes = 256;
constexpr size_t max_scope = 384, max_leaf = 128;
constexpr unsigned output_bytes = 8u << 20;

struct Error { const char *code; int detail = -1; }; // Request index or mapping_limit mask.

Time number(View s) {
    Time n = 0;
    if (s.empty() || s.size() > 20) throw Error{"range"};
    for (char c : s) {
        if (c < '0' || c > '9' || n > (UINT64_MAX - (c - '0')) / 10)
            throw Error{"range"};
        n = n * 10 + (c - '0');
    }
    return n;
}

std::string timescale(const char *raw) {
    if (!raw) throw Error{"timescale"};
    std::string s;
    for (; *raw; ++raw) {
        unsigned char c = *raw;
        if (c == ' ' || c == '\t') continue;
        if (s.size() >= 5) throw Error{"timescale"};
        s += static_cast<char>(std::tolower(c));
    }
    auto i = s.find_first_not_of("0123456789");
    if (i != std::string::npos) {
        auto n = s.substr(0, i), u = s.substr(i);
        if ((n == "1" || n == "10" || n == "100") &&
            (u == "s" || u == "ms" || u == "us" || u == "ns" || u == "ps" || u == "fs"))
            return s;
    }
    throw Error{"timescale"};
}

// SDK releases may declare fsdbTag64 and fsdbHLTag as distinct types.
template<typename DigitalTag>
Time ticks(const DigitalTag &t) {
    static_assert(sizeof(t.H) == 4 && sizeof(t.L) == 4, "Expected two 32-bit tag fields");
    return (Time(t.H) << 32) | static_cast<std::uint32_t>(t.L);
}

fsdbTag64 digital_tag(Time n) {
    fsdbTag64 t{};
    t.H = static_cast<std::uint32_t>(n >> 32);
    t.L = static_cast<std::uint32_t>(n);
    return t;
}

fsdbXTag xtag(Time n) {
    // Assign named halves, independent of their in-memory order.
    const auto t = digital_tag(n);
    fsdbXTag x{};
    static_assert(sizeof(x.hltag) == 8, "Check the Reader tag ABI");
    x.hltag.H = t.H;
    x.hltag.L = t.L;
    return x;
}

struct Bounds {
    fsdbTag64 lo{}, hi{};
    bool known_lo, known_hi;

    explicit Bounds(ffrObject &db)
        : known_lo(db.ffrGetMinFsdbTag64(&lo) == FSDB_RC_SUCCESS),
          known_hi(db.ffrGetMaxFsdbTag64(&hi) == FSDB_RC_SUCCESS) {
        if (known_lo && known_hi && ticks(lo) > ticks(hi)) throw Error{"range"};
    }
};

// The dump-off list belongs to the whole file. Inspect it before selecting
// signals or installing a view window. Never carry an observation across a gap.
std::optional<Time> last_pause(ffrObject &db, const Bounds &bounds, Time first, Time last) {
    if (!db.ffrHasDumpOffRange()) return std::nullopt;
    uint_T count = 0;
    fsdbDumpOffRange *ranges = nullptr;
    if (!bounds.known_lo || !bounds.known_hi ||
        db.ffrGetDumpOffRange(count, ranges) != FSDB_RC_SUCCESS || !count || !ranges)
        throw Error{"dump_off"};

    std::optional<Time> resume;
    for (uint_T i = 0; i < count; ++i) {
        Time begin = ticks(ranges[i].begin.hltag);
        Time end = ticks(ranges[i].end.hltag);
        if (begin > end || begin < ticks(bounds.lo) || end > ticks(bounds.hi) ||
            (first <= end && begin <= last)) throw Error{"dump_off"};
        if (end < first && (!resume || end > *resume)) resume = end;
    }
    return resume;
}

bool digits(View s) {
    return !s.empty() && s.size() <= 10 && s.find_first_not_of("0123456789") == View::npos;
}

bool part(View s, bool leaf) {
    auto letter = [](char c) { return c == '_' || ('A' <= c && c <= 'Z') || ('a' <= c && c <= 'z'); };
    if (s.empty() || !letter(s.front())) return false;
    size_t i = 1;
    while (i < s.size() && s[i] != '[') {
        char c = s[i++];
        if (!letter(c) && c != '$' && !(c >= '0' && c <= '9')) return false;
    }
    while (i < s.size()) {
        if (s[i++] != '[') return false;
        auto j = s.find(']', i);
        if (j == View::npos) return false;
        View index = s.substr(i, j - i);
        auto colon = index.find(':');
        if (colon != View::npos)
            return leaf && j + 1 == s.size() && digits(index.substr(0, colon)) &&
                   digits(index.substr(colon + 1));
        if (!digits(index)) return false;
        i = j + 1;
    }
    return true;
}

bool scope_path(View s) {
    if (s.size() > max_scope) return false;
    for (;;) {
        auto dot = s.find('.');
        if (!part(s.substr(0, dot), false)) return false;
        if (dot == View::npos) return true;
        s.remove_prefix(dot + 1);
    }
}

bool below(View path, View prefix) {
    return prefix.empty() || path == prefix ||
           (path.size() > prefix.size() && path[prefix.size()] == '.' &&
            path.substr(0, prefix.size()) == prefix);
}

size_t packed_at(View text) {
    auto at = text.rfind('[');
    return at == View::npos || text.find(':', at) == View::npos ? text.size() : at;
}

View declared_base(View name) {
    auto base = name.substr(0, packed_at(name));
    while (!base.empty() && base.back() == ' ') base.remove_suffix(1);
    return base;
}

// A printed packed range is optional only when it agrees with the declaration.
// Keep array indices intact. Never turn a bit-select into a whole-bus query.
bool matches(View leaf, const fsdbTreeCBDataVar &v) {
    if (!v.name) return false;
    View name(v.name);
    if (name == leaf && leaf.find(':') == View::npos) return true;
    size_t a = packed_at(name), b = packed_at(leaf);
    if (a == name.size() && b == leaf.size()) return false;
    if (declared_base(name) != leaf.substr(0, b)) return false;
    auto range = "[" + std::to_string(v.lbitnum) + ":" + std::to_string(v.rbitnum) + "]";
    return (a == name.size() || name.substr(a) == range) &&
           (b == leaf.size() || leaf.substr(b) == range);
}

bool digital(const fsdbTreeCBDataVar &v) {
    if (v.bytes_per_bit != FSDB_BYTES_PER_BIT_1B) return false;
    // Do not strip computed-variable flags or load transaction streams.
    switch (static_cast<unsigned>(v.type)) {
        case FSDB_VT_VCD_REG: case FSDB_VT_VCD_REG2: case FSDB_VT_VCD_INTEGER:
        case FSDB_VT_VCD_WIRE: case FSDB_VT_VCD_WAND: case FSDB_VT_VCD_WOR:
        case FSDB_VT_VCD_TRI: case FSDB_VT_VCD_TRIAND: case FSDB_VT_VCD_TRIOR:
        case FSDB_VT_VCD_TRI0: case FSDB_VT_VCD_TRI1: case FSDB_VT_VCD_TRIREG:
        case FSDB_VT_VCD_SUPPLY0: case FSDB_VT_VCD_SUPPLY1: case FSDB_VT_VCD_PARAMETER:
            return true;
        default:
            return false;
    }
}

struct Signal {
    View scope;
    std::string leaf; // Callback names expire when the SDK advances.
    fsdbVarIdcode id = 0;
    unsigned width = 0;
    std::int64_t left = 0, right = 0;
    bool seen = false;
    const char *error = "missing";

    void observe(const fsdbTreeCBDataVar &v) {
        if (seen) {
            if (id != v.u.idcode || left != v.lbitnum || right != v.rbitnum || !digital(v))
                error = "ambiguous";
            return;
        }
        seen = true;
        id = v.u.idcode;
        left = v.lbitnum;
        right = v.rbitnum;
        auto bits = 1 + (left < right ? right - left : left - right);
        if (!id || !digital(v)) error = "unsupported";
        else if (bits > max_width) error = "width";
        else { width = static_cast<unsigned>(bits); error = nullptr; }
    }
};

// Some older SDKs omit module. Never retain the vendor callback's strings.
template<typename T> auto module_name(const T &s, int) -> decltype(static_cast<const char *>(s.module)) {
    return s.module;
}
template<typename T> const char *module_name(const T &, long) { return nullptr; }

// Traverse all declarations to detect duplicate paths. Retain only the current
// scope and at most sixteen request records or scope candidates.
struct Tree {
    std::vector<Signal> signals;
    View find_leaf, prefix, element_base, owner;
    enum class Owner { yes, no, unknown };
    std::vector<Owner> owners;
    bool untyped = false;
    std::vector<std::string> candidates;
    std::string scope;
    size_t skipped = 0, nested = 0;
    bool truncated = false, failed = false;

    bool candidate(const fsdbTreeCBDataVar &v) {
        if (!below(scope, prefix)) return false;
        if (owner.empty()) return matches(find_leaf, v);
        if (owners.empty() || owners.back() == Owner::no || !v.name) return false;
        if (!matches(find_leaf, v)) {
            // Discover a base with concrete unpacked words. Do not conflate
            // bit selects or a packed declaration with an unpacked index.
            View leaf = declared_base(v.name);
            auto n = find_leaf.size();
            if (find_leaf.find('[') != View::npos || leaf.size() <= n ||
                leaf.size() > max_leaf || leaf[n] != '[' || leaf.substr(0, n) != find_leaf ||
                !part(leaf, false) || !matches(leaf, v)) return false;
        }
        if (owners.back() == Owner::unknown) untyped = true;
        return true;
    }

    void element(const fsdbTreeCBDataVar &v) {
        if (scope != prefix || !v.name) return;
        View leaf = declared_base(v.name);
        auto n = element_base.size();
        if (leaf.size() <= n || leaf.size() > max_leaf || leaf[n] != '[' ||
            leaf.substr(0, n) != element_base || !part(leaf, false) || !matches(leaf, v)) return;
        // The same scope can reappear later, even after reaching the result cap.
        for (auto &s : signals) {
            if (s.leaf == leaf) { s.observe(v); return; }
        }
        if (truncated) return;
        Signal item{prefix, std::string(leaf)};
        item.observe(v);
        if (item.error) return;
        if (signals.size() == max_signals) truncated = true;
        else signals.push_back(item);
    }

    void visit(fsdbTreeCBType kind, void *p) {
        switch (kind) {
        case FSDB_TREE_CBT_BEGIN_TREE:
        case FSDB_TREE_CBT_END_TREE:
            scope.clear();
            owners.clear();
            skipped = nested = 0;
            break;
        case FSDB_TREE_CBT_STRUCT_BEGIN:
        case FSDB_TREE_CBT_RECORD_BEGIN:
            ++nested; // Never flatten a field into an enclosing module.
            break;
        case FSDB_TREE_CBT_STRUCT_END:
        case FSDB_TREE_CBT_RECORD_END:
            if (!nested) throw Error{"tree"};
            --nested;
            break;
        case FSDB_TREE_CBT_SCOPE: {
            if (skipped) { ++skipped; break; }
            auto *s = static_cast<fsdbTreeCBDataScope *>(p);
            if (!s || !s->name) throw Error{"tree"};
            View name(s->name);
            if (scope.size() + !scope.empty() + name.size() > max_scope || !part(name, false)) {
                ++skipped;
                break;
            }
            if (!scope.empty()) scope += '.';
            scope += name;
            if (!owner.empty()) {
                const char *m = module_name(*s, 0);
                owners.push_back(!m || !*m ? Owner::unknown : owner == m ? Owner::yes : Owner::no);
            }
            break;
        }
        case FSDB_TREE_CBT_UPSCOPE: {
            if (skipped) { --skipped; break; }
            if (!owner.empty()) {
                if (owners.empty()) throw Error{"tree"};
                owners.pop_back();
            }
            auto dot = scope.rfind('.');
            scope.resize(dot == std::string::npos ? 0 : dot);
            break;
        }
        case FSDB_TREE_CBT_VAR: {
            if (skipped || nested || scope.empty() || (truncated && element_base.empty())) break;
            if (!p) throw Error{"tree"};
            auto &v = *static_cast<fsdbTreeCBDataVar *>(p);
            if (!element_base.empty()) {
                element(v);
            } else if (find_leaf.empty()) {
                for (auto &s : signals)
                    if (s.scope == scope && matches(s.leaf, v)) s.observe(v);
            } else if (candidate(v) &&
                       std::find(candidates.begin(), candidates.end(), scope) == candidates.end()) {
                if (candidates.size() == max_signals) truncated = true;
                else candidates.push_back(scope);
            }
            break;
        }
        default:
            break;
        }
    }

    static bool_T callback(fsdbTreeCBType kind, void *opaque, void *data) noexcept {
        auto &tree = *static_cast<Tree *>(opaque);
        try {
            if (!tree.failed) tree.visit(kind, data);
        } catch (...) {
            tree.failed = true; // Never unwind through the vendor library.
        }
        return tree.failed ? FALSE : TRUE;
    }

    void scan(ffrObject &db) {
        if (db.ffrSetTreeCBFunc(callback, this) != FSDB_RC_SUCCESS ||
            db.ffrReadScopeVarTree() != FSDB_RC_SUCCESS || failed) throw Error{"tree"};
    }
};

struct Cursor {
    ffrVCIterOne *h;
    int index;
    unsigned width;
    ~Cursor() { if (h) h->ffrFree(); }

    std::string value() {
        byte_T *raw = nullptr;
        if (h->ffrGetVC(&raw) != FSDB_RC_SUCCESS || !raw) throw Error{"read", index};
        std::string result(width, 'x');
        for (unsigned i = 0; i < width; ++i) {
            switch (raw[i]) {
            case FSDB_BT_VCD_0: result[i] = '0'; break;
            case FSDB_BT_VCD_1: result[i] = '1'; break;
            case FSDB_BT_VCD_Z: result[i] = 'z'; break;
            case FSDB_BT_VCD_X: break;
            default: throw Error{"unsupported", index};
            }
        }
        return result;
    }

    void emit(FILE *out, Time start, Time end, unsigned limit, std::optional<Time> resume) {
        if (!h) throw Error{"read", index};
        std::string initial = "-";
        bool header = false, truncated = false;
        auto write_header = [&] {
            std::fprintf(out, "S\t%d\t%u\t%s\n", index, width, initial.c_str());
            header = true;
        };
        if (h->ffrHasIncoreVC()) {
            if (unsigned(h->ffrGetBitSize()) != width || unsigned(h->ffrGetByteCount()) != width ||
                h->ffrGetBytesPerBit() != FSDB_BYTES_PER_BIT_1B) throw Error{"width", index};
            // Seek to the last VC at or before START. A signal first dumped
            // later can have events but no known initial value.
            auto at = digital_tag(start);
            auto seek = h->ffrGotoXTag(&at);
            if (seek != FSDB_RC_SUCCESS && seek != FSDB_RC_FAILURE) throw Error{"read", index};
            if ((seek == FSDB_RC_FAILURE || ticks(at) > start) &&
                h->ffrGotoTheFirstVC() != FSDB_RC_SUCCESS) throw Error{"read", index};
            Time previous = 0;
            unsigned count = 0;
            for (;;) {
                fsdbTag64 tag{};
                if (h->ffrGetXTag(&tag) != FSDB_RC_SUCCESS) throw Error{"read", index};
                Time now = ticks(tag);
                if (now < previous) throw Error{"read", index};
                if (now > end) break;
                previous = now;
                if (now <= start) {
                    // A timestamp clamped to the window's left edge cannot on
                    // its own prove the recorded value was refreshed after resume.
                    if (!resume || (now > *resume && (now < start || initial != "-")))
                        initial = value();
                } else {
                    if (!header) write_header();
                    if (count == limit) { truncated = true; break; }
                    std::fprintf(out, "V\t%d\t%llu\t%s\n", index,
                                 static_cast<unsigned long long>(now), value().c_str());
                    ++count;
                }
                auto rc = h->ffrGotoNextVC();
                if (rc == FSDB_RC_FAILURE) break;
                if (rc != FSDB_RC_SUCCESS) throw Error{"read", index};
            }
        }
        if (!header) write_header();
        std::fprintf(out, "E\t%d\t%d\n", index, int(truncated));
    }
};

void query(ffrObject &db, Tree &tree, FILE *out, const std::string &unit,
           Time first, Time last, unsigned limit, std::optional<Time> resume,
           [[maybe_unused]] bool allow_alias) {
    tree.scan(db);
    std::vector<fsdbVarIdcode> ids;
    unsigned row_bytes = 0;
    int index = 0;
    for (auto &s : tree.signals) {
        if (s.error) throw Error{s.error, index};
        row_bytes += s.width + 32;
        if (std::find(ids.begin(), ids.end(), s.id) == ids.end()) ids.push_back(s.id);
        ++index;
    }
    if (ids.empty() || ids.size() > max_signals) throw Error{"unsupported"};
    if (db.ffrResetSignalList() != FSDB_RC_SUCCESS) throw Error{"load"};
    // Some physical FSDBs store an input port under the driving signal's ID.
    // A successful explicit Add may only appear under that ID after loading.
#ifdef RTL_LENS_BOUNDED_PORTS
    std::vector<fsdbVarIdcode> deferred;
    const auto max_id = db.ffrGetMaxVarIdcode();
#ifdef RTL_LENS_BOUNDED_DEPS
    static_assert(max_signals <= 16, "mapping_limit has one bit per request");
    unsigned mapping_mask = 0;
#endif
#endif
    for (auto id : ids) {
        if (db.ffrAddToSignalList(id) != FSDB_RC_SUCCESS) throw Error{"load"};
        if (!db.ffrIsInSignalList(id)) {
#ifdef RTL_LENS_BOUNDED_PORTS
            if (!allow_alias || !max_id || !id || id > max_id) throw Error{"load"};
            if (max_id > 4096) {
#ifdef RTL_LENS_BOUNDED_DEPS
                // Mark all request positions sharing this ID. Finish only the
                // explicit adds so a real SDK failure still takes precedence.
                for (size_t i = 0; i < tree.signals.size(); ++i)
                    if (tree.signals[i].id == id) mapping_mask |= 1u << i;
                continue;
#else
                throw Error{"load"};
#endif
            }
            if (db.ffrIsMiddleOrComputedVar(id)) throw Error{"load"};
            deferred.push_back(id);
#else
            throw Error{"load"};
#endif
        }
    }
#if defined(RTL_LENS_BOUNDED_PORTS) && defined(RTL_LENS_BOUNDED_DEPS)
    if (mapping_mask) throw Error{"mapping_limit", static_cast<int>(mapping_mask)};
#endif
    auto a = xtag(first), b = xtag(last);
    if (db.ffrIsViewWindowSet() || db.ffrSetViewWindow(&a, &b) != FSDB_RC_SUCCESS ||
        !db.ffrIsViewWindowSet()) throw Error{"window"};
    if (db.ffrLoadSignals() != FSDB_RC_SUCCESS) throw Error{"load"};
    if (!db.ffrIsViewWindowSet()) throw Error{"window"};

#ifdef RTL_LENS_BOUNDED_PORTS
    Cursor pending[max_signals]{};
    if (!deferred.empty()) {
        // Only the explicit dependency build accepts wider mappings. Keep
        // the small-file guard, selected-ID limit and logical VC checks.
#ifdef RTL_LENS_BOUNDED_DEPS
        constexpr auto budget = max_signals;
        constexpr auto overflow = "dependency_limit";
#else
        const auto budget = std::min<size_t>(max_signals, ids.size() + deferred.size());
        constexpr auto overflow = "load";
#endif
        size_t selected = 0;
        for (fsdbVarIdcode id = 1; id <= max_id; ++id)
            if (db.ffrIsInSignalList(id) && ++selected > budget) throw Error{overflow};
        if (!selected) throw Error{"load"};
        for (auto id : ids)
            if (std::find(deferred.begin(), deferred.end(), id) == deferred.end() &&
                !db.ffrIsInSignalList(id)) throw Error{"load"};
        // Confirm every deferred logical port before emitting even the header.
        // Retain its handle for the normal read; do not load the signal twice.
        for (size_t i = 0; i < tree.signals.size(); ++i) {
            auto id = tree.signals[i].id;
            if (std::find(deferred.begin(), deferred.end(), id) == deferred.end()) continue;
            auto *h = pending[i].h = db.ffrCreateVCTrvsHdl(id);
            if (!h || !h->ffrHasIncoreVC()) throw Error{"read", static_cast<int>(i)};
        }
    }
#endif
    // Reserve space for all start and end records. Share the rest fairly.
    limit = std::min(limit, (output_bytes - 80u * 1024) / row_bytes);
    std::fprintf(out, "RTLENS_FSDB_1\t%s\n", unit.c_str());
    index = 0;
    for (auto &s : tree.signals) {
        Cursor cursor{nullptr, index++, s.width};
#ifdef RTL_LENS_BOUNDED_PORTS
        std::swap(cursor.h, pending[cursor.index].h);
#endif
        if (!cursor.h) cursor.h = db.ffrCreateVCTrvsHdl(s.id);
        cursor.emit(out, first, last, limit, resume);
    }
    if (db.ffrUnloadSignals() != FSDB_RC_SUCCESS) throw Error{"read"};
    std::fputs("DONE\n", out);
}

void run(int argc, char **argv, FILE *out) {
    if (argc < 3) throw Error{"unsupported"};
    bool info = View(argv[2]) == "info", scopes = View(argv[2]) == "scopes";
    bool elements = View(argv[2]) == "elements";
    bool owners = View(argv[2]) == "owners";
    Tree tree;
    Time first = 0, last = 0, limit = 0;
    if (info) {
        if (argc != 3) throw Error{"unsupported"};
    } else if (owners) {
        if (argc != 5) throw Error{"unsupported"};
        tree.owner = argv[3];
        View key(argv[4]);
        auto dot = key.rfind('.');
        if (dot != View::npos) {
            tree.prefix = key.substr(0, dot);
            if (!scope_path(tree.prefix)) throw Error{"unsupported"};
            key.remove_prefix(dot + 1);
        }
        tree.find_leaf = key;
        if (!part(tree.owner, false) || tree.owner.size() > 255 ||
            tree.owner.find('[') != View::npos || key.size() > max_leaf || !part(key, true))
            throw Error{"unsupported"};
    } else if (scopes) {
        if (argc != 4 && argc != 5) throw Error{"unsupported"};
        tree.find_leaf = argv[3];
        if (argc == 5) tree.prefix = argv[4];
        if (tree.find_leaf.size() > max_leaf || !part(tree.find_leaf, true) ||
            (argc == 5 && !scope_path(tree.prefix))) throw Error{"unsupported"};
    } else if (elements) {
        if (argc != 5) throw Error{"unsupported"};
        tree.prefix = argv[3];
        tree.element_base = argv[4];
        if (!scope_path(tree.prefix) || tree.element_base.size() > max_leaf ||
            !part(tree.element_base, false) || tree.element_base.find('[') != View::npos)
            throw Error{"unsupported"};
    } else {
        if (argc < 6 || argc > 5 + int(max_signals)) throw Error{"unsupported"};
        first = number(argv[2]);
        last = number(argv[3]);
        limit = number(argv[4]);
        if (first > last || !limit || limit > max_changes) throw Error{"range"};
        for (int i = 5; i < argc; ++i) {
            View path(argv[i]);
            auto dot = path.rfind('.');
            if (dot == View::npos) throw Error{"unsupported", i - 5};
            View scope = path.substr(0, dot), leaf = path.substr(dot + 1);
            if (!scope_path(scope) || leaf.size() > max_leaf || !part(leaf, true))
                throw Error{"unsupported", i - 5};
            tree.signals.push_back({scope, std::string(leaf)});
        }
    }
    if (!ffrObject::ffrIsFSDB(argv[1])) throw Error{"open"};
    auto close = [](ffrObject *db) { db->ffrClose(); };
    std::unique_ptr<ffrObject, decltype(close)> db(ffrObject::ffrOpen3(argv[1]), close);
    if (!db) throw Error{"open"};
    if (elements) {
        tree.scan(*db);
        for (auto &s : tree.signals)
            if (s.error) throw Error{s.error};
        std::fputs("RTLENS_FSDB_ELEMENTS_1\n", out);
        for (auto &s : tree.signals)
            std::fprintf(out, "E\t%s.%s\n", argv[3], s.leaf.c_str());
        std::fprintf(out, "DONE\t%d\n", int(tree.truncated));
        return;
    }
    if (scopes || owners) {
        tree.scan(*db);
        std::fputs(owners && !tree.untyped ? "RTLENS_FSDB_OWNERS_1\n" : "RTLENS_FSDB_SCOPES_1\n", out);
        for (auto &scope : tree.candidates) std::fprintf(out, "S\t%s\n", scope.c_str());
        std::fprintf(out, "DONE\t%d\n", int(tree.truncated));
        return;
    }
    if (!info && !db->ffrHasScopeTree()) throw Error{"window"};
    auto type = db->ffrGetXTagType();
    if (type != FSDB_XTAG_TYPE_HL && type != FSDB_XTAG_TYPE_L) throw Error{"timescale"};
    if (type == FSDB_XTAG_TYPE_L && offsetof(fsdbTag64, L) != 0) throw Error{"timescale"};
    auto unit = timescale(db->ffrGetScaleUnit());
    Bounds bounds(*db);
    if (info) {
        std::fprintf(out, "RTLENS_FSDB_INFO_1\t%s\t%s\t%s\n", unit.c_str(),
                     bounds.known_lo ? std::to_string(ticks(bounds.lo)).c_str() : "-",
                     bounds.known_hi ? std::to_string(ticks(bounds.hi)).c_str() : "-");
        return;
    }
    if ((bounds.known_lo && first < ticks(bounds.lo)) ||
        (bounds.known_hi && last > ticks(bounds.hi)) ||
        (type == FSDB_XTAG_TYPE_L && last > UINT32_MAX)) throw Error{"range"};
    auto resume = last_pause(*db, bounds, first, last);
    bool allow_alias = false;
#ifdef RTL_LENS_BOUNDED_PORTS
    struct stat info_file {};
    allow_alias = stat(argv[1], &info_file) == 0 && S_ISREG(info_file.st_mode) &&
                  info_file.st_size > 0 && info_file.st_size <= (64LL << 20);
#endif
    query(*db, tree, out, unit, first, last, static_cast<unsigned>(limit), resume, allow_alias);
}
} // namespace

int main(int argc, char **argv) {
    // Keep SDK banners and diagnostics (which may contain paths) off both pipes.
#ifdef _WIN32
    _setmode(1, _O_BINARY);
    _setmode(2, _O_BINARY);
    int sink = open("NUL", O_WRONLY);
#else
    int sink = open("/dev/null", O_WRONLY);
#endif
    FILE *out = fdopen(dup(1), "wb"), *err = fdopen(dup(2), "wb");
    if (!out || !err || sink < 0 || dup2(sink, 1) < 0 || dup2(sink, 2) < 0) return 2;
    close(sink);
    try {
        run(argc, argv, out);
        if (std::fflush(out) || std::ferror(out)) throw Error{"output"};
        return 0;
    } catch (Error ex) {
        if (ex.detail >= 0) std::fprintf(err, "%s\t%d\n", ex.code, ex.detail);
        else std::fprintf(err, "%s\n", ex.code);
    } catch (const std::bad_alloc &) {
        std::fputs("memory\n", err);
    } catch (...) {
        std::fputs("read\n", err);
    }
    return 1;
}
